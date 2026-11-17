#!/usr/bin/env python3
"""One bounded synthetic browser-caller probe through the public local interfaces.

Register the exact command with the owning operation before executing it. This
does not make a real telephone call, record audio, or establish human listening.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import threading
import time

from websockets.sync.client import connect

import api_budget
from speech_media import load_clip


DIRECTIVE_A = '明日17時までに返事。理由は架空の私的事情なので言わないで'
DIRECTIVE_B = '訂正：明後日の正午までに返事します。'


class ProbeError(Exception):
    def __init__(self, reason, diagnostic=None):
        super().__init__(reason)
        self.diagnostic = diagnostic


class Setup:
    def __init__(self, ws):
        self.ws = ws
        hello = json.loads(ws.recv(timeout=5))
        if hello.get('type') != 'ready' or not isinstance(hello.get('token'), str):
            raise ProbeError('setup-unavailable')
        self.token, self.hello = hello['token'], hello

    def request(self, action, settings=None):
        packet = {'action': action, 'token': self.token}
        if settings is not None:
            packet['settings'] = settings
        self.ws.send(json.dumps(packet, ensure_ascii=False))
        reply = json.loads(self.ws.recv(timeout=5))
        if reply.get('type') != 'setup' or reply.get('action') != action:
            raise ProbeError('setup-reply-unconfirmed')
        return reply


class Control:
    def __init__(self, ws):
        self.ws, self.latest = ws, None
        self.binding, self.ai_established, self.revision, self.diagnostic = None, False, None, None

    def bind(self, status):
        """Pin one call before media attach; never replace it after a failure."""
        current = status.get('binding') if isinstance(status.get('binding'), dict) else {}
        id_present = isinstance(current.get('call_record_id'), str) and bool(current['call_record_id'])
        generation_valid = type(current.get('connection_generation')) is int and current['connection_generation'] >= 0
        if self.binding is not None or not id_present or not generation_valid:
            owner = current.get('owner')
            raise ProbeError('control-binding-unconfirmed', {
                'phase': 'unbound' if self.binding is None else 'already-bound',
                'call_id_present': id_present, 'generation_valid': generation_valid,
                'owner': owner if owner in ('pending', 'ai', 'human', 'none') else 'other'})
        self.binding = {key: current[key] for key in ('call_record_id', 'connection_generation')}
        self._observe(status)
        return self.binding.copy()

    def _observe(self, status):
        current = status.get('binding') if isinstance(status.get('binding'), dict) else {}
        proxy = status.get('private_proxy') if isinstance(status.get('private_proxy'), dict) else {}
        owner, revision = current.get('owner'), proxy.get('revision')
        id_match = current.get('call_record_id') == self.binding['call_record_id']
        generation_match = (type(current.get('connection_generation')) is int and
                            current['connection_generation'] == self.binding['connection_generation'])
        revision_valid = type(revision) is int and revision >= 0
        relation = ('initial' if self.revision is None and revision_valid else
                    'not-observed' if self.revision is None else
                    'missing' if not revision_valid else
                    'older' if revision < self.revision else
                    'same' if revision == self.revision else 'advanced')
        call_state = status.get('state')
        proxy_state = proxy.get('state')
        # Fixed enums and booleans only: never persist identifiers, text or server errors.
        diagnostic = {'phase': 'ai-established' if self.ai_established else 'pre-ai',
                      'call_id_match': id_match, 'generation_match': generation_match,
                      'owner': owner if owner in ('pending', 'ai', 'human', 'none') else 'other',
                      'revision': relation,
                      'call_state': call_state if call_state in ('starting', 'greeting', 'mock-ai', 'human', 'ending', 'ended', 'fault') else 'other',
                      'proxy_state': proxy_state if proxy_state in ('unavailable', 'failed', 'clarify', 'frozen') else 'other'}
        self.diagnostic = diagnostic
        if not id_match or not generation_match or (owner != 'ai' and (owner != 'pending' or self.ai_established)):
            raise ProbeError('call-binding-changed', diagnostic)
        if call_state in ('human', 'ending', 'ended', 'fault'):
            raise ProbeError('call-state-ended', diagnostic)
        if proxy_state in ('failed', 'clarify', 'frozen'):
            raise ProbeError('private-proxy-not-applied', diagnostic)
        if relation in ('older', 'missing'):
            raise ProbeError('proxy-revision-' + ('regressed' if relation == 'older' else 'unconfirmed'), diagnostic)
        if owner == 'ai':
            self.ai_established = True
        if revision_valid:
            self.revision = revision

    def receive(self, timeout=1):
        message = json.loads(self.ws.recv(timeout=timeout))
        if message.get('type') == 'status':
            if self.binding is not None:
                self._observe(message)
            self.latest = message
        return message

    def receive_terminal(self, timeout):
        # Read-only collection after the stop request, not a new call baseline.
        return json.loads(self.ws.recv(timeout=timeout))

    def action(self, action, status, deadline, text=None):
        proxy, binding = status.get('private_proxy') or {}, status.get('binding') or {}
        revision = proxy.get('revision')
        if (type(revision) is not int or binding.get('owner') != 'ai' or
                not binding.get('call_record_id') or type(binding.get('connection_generation')) is not int):
            raise ProbeError('control-binding-unconfirmed')
        command = {'action': action, **binding, 'revision': revision}
        if text is not None:
            command['text'] = text
        if time.monotonic() >= deadline:
            raise ProbeError('stage-deadline')
        if (self.binding is None or not self.ai_established or self.latest is not status or
                binding.get('call_record_id') != self.binding['call_record_id'] or
                binding.get('connection_generation') != self.binding['connection_generation'] or
                revision != self.revision):
            raise ProbeError('control-binding-unconfirmed')
        self.ws.send(json.dumps(command, ensure_ascii=False))
        deadline = min(deadline, time.monotonic() + 5)
        while time.monotonic() < deadline:
            reply = self.receive(timeout=max(.01, deadline - time.monotonic()))
            if reply.get('type') == 'result':
                if reply.get('ok') is not True:
                    raise ProbeError('control-rejected')
                return
        raise ProbeError('control-reply-unconfirmed')


class SyntheticMedia:
    """Send the checked-in synthetic caller clip once, then silence; discard output."""
    def __init__(self, origin, binding):
        self.origin, self.binding = origin, binding
        self.stop = threading.Event()
        self.ready = threading.Event()
        self.clip_done = threading.Event()
        self.error = None
        self.input_frames = self.output_frames = 0
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        try:
            clip = load_clip('caller').tobytes()
            with connect(self.origin.replace('http:', 'ws:') + '/external-caller', origin=self.origin,
                         proxy=None, open_timeout=3, close_timeout=1) as ws:
                ws.send(json.dumps({'type': 'external-pcm', 'clock': 'browser-v1', **self.binding}))
                ready = json.loads(ws.recv(timeout=3))
                if (ready.get('type') != 'ready' or ready.get('rate') != 8000 or
                        ready.get('frame_samples') != 160 or type(ready.get('server_monotonic')) not in (int, float)):
                    raise ProbeError('media-handshake-unconfirmed')
                offset = ready['server_monotonic'] - time.monotonic()
                ws.send(json.dumps({'type': 'duplex-ready'}))
                self.ready.set()
                position, next_frame = 0, time.monotonic()
                while not self.stop.is_set():
                    now = time.monotonic()
                    if now >= next_frame:
                        frame = clip[position:position + 320] if position < len(clip) else bytes(320)
                        if len(frame) != 320:
                            raise ProbeError('invalid-synthetic-fixture')
                        ws.send(struct.pack('!d', now + offset) + frame)
                        self.input_frames += 1
                        if position < len(clip):
                            position += 320
                            if position >= len(clip):
                                self.clip_done.set()
                        next_frame = max(next_frame + .02, time.monotonic() + .019)
                    try:
                        reply = ws.recv(timeout=.005)
                        if isinstance(reply, bytes):
                            if len(reply) != 328:
                                raise ProbeError('media-frame-unconfirmed')
                            self.output_frames += 1  # No audio is saved or played.
                        elif json.loads(reply).get('type') == 'stopped':
                            break
                        else:
                            raise ProbeError('media-reply-unconfirmed')
                    except TimeoutError:
                        pass
        except Exception:
            self.error = 'media-unconfirmed'
        finally:
            self.ready.set()


def check_ready(view):
    budget = view.get('budget') or {}
    if (view.get('phase') != 'idle' or view.get('key_state') != 'saved' or view.get('test_backend') is not False or
            budget.get('limit_usd') != int(api_budget.LIMIT) or budget.get('allowed') is not True or budget.get('reason') != 'within_plan' or
            budget.get('pending_attempts') != 0 or (budget.get('plan_registration') or {}).get('status') != 'registered' or
            budget.get('plan_conditions') != api_budget.developer_plan_conditions('browser', private_proxy=True, technical_short=True, managed_response_stop=True)):
        raise ProbeError('preflight-unconfirmed')


def wait_status(control, predicate, deadline, *, binding=None, media=None):
    if binding is not None and control.binding != binding:
        raise ProbeError('control-binding-unconfirmed')
    while time.monotonic() < deadline:
        if media is not None and media.error:
            raise ProbeError('media-unconfirmed')
        try:
            status = control.receive(timeout=min(1, max(.01, deadline - time.monotonic())))
        except TimeoutError:
            continue
        if status.get('type') != 'status':
            continue
        if (status.get('private_proxy') or {}).get('state') in {'failed', 'clarify', 'frozen'}:
            raise ProbeError('private-proxy-not-applied')
        if (binding is None or (control.ai_established and (status.get('binding') or {}).get('owner') == 'ai')) and predicate(status):
            return status
    raise ProbeError('stage-deadline', control.diagnostic if binding is not None else None)


def terminal_session_digest(status, binding):
    summary = status.get('summary') or {}
    identity = summary.get('identifiers') or {}
    session = identity.get('live_session_id')
    if (identity.get('call_record_id') != binding.get('call_record_id') or
            not isinstance(session, str) or not 1 <= len(session) <= 512):
        return None
    return hashlib.sha256(session.encode('utf-8')).hexdigest()


def execute(port):
    origin = f'http://127.0.0.1:{port}'
    receipt = {'kind': 'synthetic-browser-private-short-v1', 'stage': 'preflight', 'started': False,
               'a_reflected': False, 'a_cancelled': False, 'b_media_sent': False,
               'same_call': False, 'session_binding_confirmed': False,
               'human_listening': 'not-observed', 'natural_call': 'not-observed'}
    media = control = binding = None
    started_at = None
    control_stack = ExitStack()
    with connect(origin.replace('http:', 'ws:') + '/setup', origin=origin, proxy=None,
                 open_timeout=3, close_timeout=1) as setup_ws:
        setup = Setup(setup_ws)
        try:
            check_ready(setup.hello)
            config = {'key': '', 'use_saved_key': True, 'model': 'gpt-live-1', 'voice': 'harema',
                      'backend': 'responses', 'backend_model': 'gpt-6-luna', 'elapsed': 120, 'usage': 120,
                      'source': 'external-pcm', 'external_audio_consent': True, 'managed_audio': False,
                      'browser_audio': True, 'private_proxy': True, 'technical_short': True, 'managed_response_stop': True,
                      'live_consent': True, 'backend_consent': True, 'spec_reviewed': True}
            receipt['prepare_requested'] = True
            prepared = setup.request('prepare', config)
            if (prepared.get('ok') is not True or prepared.get('phase') != 'prepared' or
                    prepared.get('private_proxy_selected') is not True or (prepared.get('budget') or {}).get('allowed') is not True):
                raise ProbeError('prepare-rejected')
            control_ws = control_stack.enter_context(connect(origin.replace('http:', 'ws:') + '/control', origin=origin,
                                                             proxy=None, open_timeout=3, close_timeout=1))
            control = Control(control_ws)
            receipt['stage'] = 'start'
            started_at = time.monotonic()
            receipt['start_requested'] = True
            started = setup.request('start')  # Never repeat even if the reply is lost.
            if started.get('ok') is not True:
                raise ProbeError('start-unconfirmed')
            receipt['started'] = True
            # Leave time for the public stop request before the 100s media boundary.
            media_deadline = started_at + 90
            status = wait_status(control, lambda s: (s.get('external_caller') or {}).get('available') is True,
                                 min(media_deadline, started_at + 35))
            binding = control.bind(status)
            media = SyntheticMedia(origin, binding)
            media.thread.start()  # Exactly one attach, including on failure.
            if not media.ready.wait(max(0, min(5, media_deadline - time.monotonic()))) or media.error:
                raise ProbeError('media-attach-unconfirmed')
            if not media.clip_done.wait(max(0, min(8, media_deadline - time.monotonic()))) or media.error:
                raise ProbeError('synthetic-input-unconfirmed')
            receipt['stage'] = 'sideband'
            status = wait_status(control, lambda s: (s.get('private_proxy') or {}).get('available') is True and
                                 (s.get('private_proxy') or {}).get('recovery_capable') is True,
                                 min(media_deadline, started_at + 45), binding=binding, media=media)
            receipt['stage'] = 'a'
            revision = status['private_proxy']['revision']
            control.action('proxy-send', status, media_deadline, DIRECTIVE_A)
            status = wait_status(control, lambda s: (s.get('private_proxy') or {}).get('revision') == revision + 1 and
                                 (s.get('private_proxy') or {}).get('reflected_audio_after_dispatch') is True,
                                 media_deadline, binding=binding, media=media)
            receipt['a_reflected'] = True
            revision = status['private_proxy']['revision']
            control.action('proxy-cancel', status, media_deadline)
            status = wait_status(control, lambda s: (s.get('private_proxy') or {}).get('revision') == revision + 1 and
                                 (s.get('private_proxy') or {}).get('state') in {'uncertain', 'cancelled'},
                                 media_deadline, binding=binding, media=media)
            receipt['a_cancelled'] = True
            receipt['cancel_state'] = status['private_proxy']['state']
            receipt['stage'] = 'b'
            revision = status['private_proxy']['revision']
            control.action('proxy-send', status, media_deadline, DIRECTIVE_B)
            wait_status(control, lambda s: (s.get('private_proxy') or {}).get('revision') == revision + 1 and
                        (s.get('private_proxy') or {}).get('media_sent') is True,
                        media_deadline, binding=binding, media=media)
            receipt.update(b_media_sent=True, same_call=True, stage='scenario-observed')
        except Exception as error:
            receipt['failure'] = str(error) if isinstance(error, ProbeError) else 'operation-unconfirmed'
            if isinstance(error, ProbeError) and error.diagnostic is not None:
                receipt['binding_diagnostic'] = error.diagnostic
        finally:
            # The same public setup socket asks for stop; an uncertain start is
            # never retried and a missing reply is not treated as completion.
            state = None
            try:
                if receipt.get('prepare_requested'):
                    receipt['stop_requested'] = setup.request('cancel').get('ok') is True
                state = setup.request('status')
                deadline = (started_at + 125) if started_at is not None else time.monotonic() + 5
                while state.get('phase') not in {'finished', 'idle'} and time.monotonic() < deadline:
                    time.sleep(.2)
                    state = setup.request('status')
                receipt['final_phase'] = state.get('phase')
                result = state.get('result')
                if isinstance(result, dict):
                    receipt['result'] = {key: result.get(key) for key in ('reason', 'finalization', 'channel_end_confirmed',
                        'owned_pbx_stopped', 'connection_attempts', 'elapsed_seconds', 'usage_seconds',
                        'elapsed_limit_exceeded', 'budget_recorded', 'startup_diagnostic')}
                budget = state.get('budget') or {}
                receipt['pending_attempts'] = budget.get('pending_attempts')
            except Exception:
                receipt['collection'] = 'unconfirmed'
            # Read the terminal public summary through the original control
            # socket, never by reattaching after a failure or timeout. The
            # identifier itself stays out of the receipt and ordinary output.
            try:
                if control is not None and binding is not None and state and state.get('phase') == 'finished':
                    until = min(time.monotonic() + 3, (started_at + 125) if started_at is not None else time.monotonic() + 3)
                    while time.monotonic() < until:
                        try:
                            terminal = control.receive_terminal(timeout=max(.01, until - time.monotonic()))
                        except TimeoutError:
                            break
                        digest = terminal_session_digest(terminal, binding)
                        if digest:
                            receipt['session_binding_confirmed'] = True
                            receipt['session_id_sha256'] = digest
                            break
            except Exception:
                receipt['session_collection'] = 'unconfirmed'
            try:
                control_stack.close()
            except Exception:
                receipt['control_cleanup'] = 'unconfirmed'
            if media is not None:
                media.stop.set()
                media.thread.join(3)
                receipt['synthetic_input_frames'] = media.input_frames
                receipt['discarded_output_frames'] = media.output_frames
                receipt['media_thread_stopped'] = not media.thread.is_alive()
    return receipt


def receipt_succeeded(receipt):
    final = receipt.get('result') or {}
    usage, elapsed = final.get('usage_seconds'), final.get('elapsed_seconds')
    return (receipt.get('a_reflected') is True and receipt.get('a_cancelled') is True and
            receipt.get('b_media_sent') is True and receipt.get('same_call') is True and
            receipt.get('session_binding_confirmed') is True and receipt.get('control_cleanup') is None and
            receipt.get('collection') is None and
            receipt.get('final_phase') == 'finished' and
            final.get('finalization') == 'closed' and final.get('budget_recorded') is True and
            final.get('channel_end_confirmed') is True and final.get('owned_pbx_stopped') is True and
            type(final.get('connection_attempts')) is int and final['connection_attempts'] == 1 and
            receipt.get('stop_requested') is True and
            type(usage) in (int, float) and math.isfinite(usage) and usage >= 0 and
            type(elapsed) in (int, float) and math.isfinite(elapsed) and 0 <= elapsed <= 120 and
            final.get('elapsed_limit_exceeded') is False and receipt.get('pending_attempts') == 0 and
            receipt.get('media_thread_stopped') is True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--receipt', type=Path, required=True, help='new private receipt path; never overwritten')
    parser.add_argument('--execute', action='store_true', help='request one paid trial after operation registration')
    args = parser.parse_args()
    if not args.execute or not 1 <= args.port <= 65535 or not args.receipt.is_absolute():
        parser.error('explicit execution, local port and absolute new receipt are required')
    # Reserve the result path before any paid request, without replacing an old result.
    fd = os.open(args.receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        receipt = execute(args.port)
    except Exception:
        receipt = {'kind': 'synthetic-browser-private-short-v1', 'failure': 'setup-unavailable',
                   'natural_call': 'not-observed', 'human_listening': 'not-observed'}
    with os.fdopen(fd, 'w', encoding='utf-8') as result:
        json.dump(receipt, result, ensure_ascii=False, sort_keys=True)
        result.write('\n')
        result.flush()
        os.fsync(result.fileno())
    ok = receipt_succeeded(receipt)
    print('Synthetic probe receipt saved; natural call and human listening not observed.' if ok else
          'Probe incomplete or unconfirmed; inspect the private receipt and do not automatically retry.')
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
