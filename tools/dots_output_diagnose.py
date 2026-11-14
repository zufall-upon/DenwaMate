#!/usr/bin/env python3
"""Single-use, metadata-only diagnosis of the observed Dots desktop call.

This does not start a Live/Responses request, a test runner, an audio bridge,
or a recorder, and sends no speech or other audio to Dots. Screens are inspected
in memory and are not retained. Dots service charges, if any, are unknown.
"""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import time

from PyQt6.QtGui import QImage
from websockets.sync.client import connect

import desktop_dots as desktop
import desktop_dots_trial as dt
from external_audio import ExternalAudio


RUN = Path('/home/user/_temp/DenwaMate/runs/dots-output-diagnose-20261112')
TARGET = (0x100000d, 2705517, 18801945, (641, 968))


def camera(args):
    """Inspect the current target without saving its conversation to a file."""
    desktop.point(args.window, args.pid, args.start_ticks, 26, 202, args.size, False)
    info = desktop.inspect(args.window, args.pid, args.start_ticks)
    if desktop.active() != args.window:
        raise RuntimeError('target is not active')
    image_bytes = subprocess.run(
        ['spectacle', '-b', '-n', '-a', '-o', '/dev/stdout'],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=5).stdout
    if desktop.active() != args.window or desktop.inspect(args.window, args.pid, args.start_ticks) != info:
        raise RuntimeError('target changed during image observation')
    image = QImage.fromData(image_bytes)
    if image.isNull() or (image.width(), image.height()) != tuple(args.size):
        raise RuntimeError('target image unavailable')
    return image


def stream_metadata(row, device):
    """Only stream identity and state; never keep media names or audio."""
    props = row.get('properties') or {}
    return {'index': row.get('index'), 'serial': props.get('object.serial'),
            'pid': props.get('application.process.id'),
            'binary': props.get('application.process.binary'),
            device: row.get(device), 'corked': row.get('corked'), 'mute': row.get('mute')}


def run(args):
    if (args.window, args.pid, args.start_ticks, tuple(args.size)) != TARGET:
        raise ValueError('previously observed desktop identity and geometry required')
    if RUN.exists():
        raise ValueError('single-use diagnosis already exists')
    if not dt.audio_restored() or not dt.ready_for_trial(dt.public_setup_snapshot(), 8):
        raise RuntimeError('initial audio or public trial state changed')
    if not dt.phone_visible(camera(args)):
        raise RuntimeError('current Dots call control not confirmed')

    RUN.mkdir(mode=0o700)
    owner = object.__new__(dt.Trial)
    owner.args, owner.output_dir, owner.image_prefix = args, RUN, RUN.name
    owner.image_counter, owner.called, owner.meters = 0, False, []
    owner.camera = lambda: camera(args)
    owner.ws = owner.token = None
    owner.result = {'started_at': dt.stamp(), 'events': [], 'samples': [],
                    'api_start_calls': 0, 'audio_sent': False, 'audio_recorded': False,
                    'quality': 'not-evaluated'}
    devices = mic = caller = returned = target_process = None
    routed_serial = None
    stage = 'setup'
    outcome = 'not-started'
    cleanup_errors = []
    started = None

    def interrupted(_signum, _frame):
        raise InterruptedError('diagnosis interrupted')

    previous_sigterm = signal.signal(signal.SIGTERM, interrupted)

    def sample(label):
        nonlocal target_process
        captures = dt.chatgpt_recorders()
        outputs = [r for r in dt.pactl(['list', 'sink-inputs'])
                   if (r.get('properties') or {}).get('application.process.binary') == 'ChatGPT']
        if len(captures) == 1:
            props = captures[0].get('properties') or {}
            identity = ExternalAudio._process_identity(props.get('application.process.id'))
            if identity and identity['binary'] == 'ChatGPT' and target_process is None:
                target_process = identity
        paired = [r for r in outputs if target_process and
                  (r.get('properties') or {}).get('application.process.id') == target_process['pid']]
        owner.result['samples'].append({
            'at': dt.stamp(), 'elapsed': round(time.monotonic() - started, 3) if started else None,
            'label': label, 'capture_count': len(captures),
            'captures': [stream_metadata(r, 'source') for r in captures],
            'target_process': target_process,
            'same_process_playback_count': len(paired) if target_process else None,
            'same_process_playback': [stream_metadata(r, 'sink') for r in paired],
            # Before the recorder appears, retain only the identities of this
            # application's playback streams so they can be paired afterwards.
            'chatgpt_playback_before_pairing': [stream_metadata(r, 'sink') for r in outputs]
                if not target_process else []})
        return captures, paired

    def verify_input(captures):
        sources = dt.pactl(['list', 'sources'])
        physical = ExternalAudio._physical_sources(sources)
        current = [s for s in sources if s.get('name') == devices['mic']]
        if (len(current) != 1 or current[0].get('index') != mic['index'] or
                dt.pactl(['info']).get('default_source_name') != devices['mic'] or
                not physical or any(s['mute'] is not True for s in physical)):
            raise RuntimeError('dedicated microphone isolation changed')
        if len(captures) > 1 or (captures and (captures[0].get('source') != mic['index'] or
                not target_process or ExternalAudio._process_identity(target_process['pid']) != target_process or
                (captures[0].get('properties') or {}).get('application.process.id') != target_process['pid'])):
            raise RuntimeError('desktop recording identity changed')
        streams = dt.pactl(['list', 'sink-inputs'])
        if any(s.get('sink') == returned['index'] for s in streams):
            raise RuntimeError('unexpected input to dedicated return')
        at_caller = [s for s in streams if s.get('sink') == caller['index']]
        if routed_serial is None:
            if at_caller:
                raise RuntimeError('unexpected input to dedicated caller')
        elif (len(at_caller) != 1 or
              (at_caller[0].get('properties') or {}).get('object.serial') != routed_serial):
            raise RuntimeError('dedicated output isolation changed')

    try:
        owner.ws = connect('ws://127.0.0.1:8767/setup', origin=dt.BASE, proxy=None,
                           open_timeout=3, close_timeout=1)
        ready = json.loads(owner.ws.recv(timeout=3))
        owner.token = ready['token']
        if not dt.ready_for_trial(ready, 8):
            raise RuntimeError('public trial state changed')
        stage = 'audio-prepare'
        devices = owner.action('audio-prepare')['external_audio']['devices']
        sources, sinks = dt.pactl(['list', 'sources']), dt.pactl(['list', 'sinks'])
        mic = next(s for s in sources if s['name'] == devices['mic'])
        caller = next(s for s in sinks if s['name'] == devices['caller'])
        returned = next(s for s in sinks if s['name'] == devices['return'])
        captures, _ = sample('before-start')
        verify_input(captures)
        if captures or not dt.phone_visible(owner.camera()):
            raise RuntimeError('desktop start conditions changed')

        stage = 'dots-call'
        # The click might take effect even if its response fails.
        owner.called = True
        owner.click(613, 120)
        started = time.monotonic()
        owner.event('dots-start')
        timer_at = None
        next_image = started
        stable_identity = None
        stable_since = None
        routed_at = None
        while time.monotonic() - started < 15:
            captures, paired = sample('call')
            verify_input(captures)
            if timer_at is not None and not captures:
                outcome = 'recording-ended-after-timer'
                break
            if timer_at is not None and len(paired) > 1:
                outcome = 'multiple-playback-candidates'
                break
            if timer_at is not None and len(paired) == 1:
                stream = stream_metadata(paired[0], 'sink')
                identity = (stream['index'], stream['serial'], stream['pid'])
                if (not isinstance(stream['index'], int) or not isinstance(stream['serial'], str) or
                        not stream['serial'].isdigit()):
                    outcome = 'playback-identity-unavailable'
                    break
                if identity != stable_identity:
                    stable_identity, stable_since = identity, time.monotonic()
                if routed_serial is None and time.monotonic() - stable_since >= .7:
                    stage = 'isolated-route'
                    candidates = owner.action('audio-scan').get('candidates', [])
                    owner.event('candidate-scan', count=len(candidates))
                    if (len(candidates) != 1 or candidates[0].get('serial') != stream['serial'] or
                            candidates[0].get('pid') != target_process['pid']):
                        outcome = 'public-candidate-mismatch'
                        break
                    owner.action('audio-route', {'serial': stream['serial'], 'isolated': True})
                    routed_serial, routed_at = stream['serial'], time.monotonic()
                    owner.action('audio-confirm', {'manual_steps': True})
                    stage = 'dots-call'
            else:
                stable_identity = stable_since = None
                if routed_serial is not None:
                    outcome = 'routed-playback-disappeared'
                    break
            if routed_at is not None and time.monotonic() - routed_at >= 1.5:
                outcome = 'isolated-playback-observed'
                break
            if timer_at is not None and time.monotonic() - timer_at >= 8:
                outcome = 'playback-not-identifiable-within-eight-seconds'
                break
            if time.monotonic() >= next_image:
                image = owner.camera()
                timer = dt.timer_text(image) if dt.hangup_visible(image) else None
                if timer is not None and timer_at is None:
                    timer_at = time.monotonic()
                    owner.event('dots-timer', value=timer)
                    captures, _ = sample('timer-observed')
                    verify_input(captures)
                next_image = time.monotonic() + .5
            time.sleep(.15)
        else:
            outcome = 'bounded-call-timeout'
    except Exception as error:
        owner.result['failure_class'] = type(error).__name__
        owner.event('diagnosis-failed', stage=stage)
        outcome = 'failed'
    finally:
        # Once cleanup begins, a second SIGTERM must not interrupt recovery.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        if owner.called:
            try:
                sample('before-hangup')
            except Exception:
                cleanup_errors.append('pre-hangup-sample')
            owner.hangup_dots()
            try:
                sample('after-hangup')
            except Exception:
                cleanup_errors.append('post-hangup-sample')
        if owner.ws is not None:
            try:
                current = owner.action('status')
                if current['external_audio']['phase'] != 'idle':
                    owner.action('audio-release')
                current = owner.action('status')
                owner.result['final_audio_phase'] = current['external_audio']['phase']
                if current['external_audio']['phase'] != 'idle':
                    cleanup_errors.append('audio-release')
            except Exception:
                cleanup_errors.append('audio-release')
            finally:
                try:
                    owner.ws.close()
                except Exception:
                    cleanup_errors.append('setup-close')
        try:
            owner.result['audio_restored'] = dt.audio_restored()
            owner.result['public_final'] = dt.public_setup_snapshot()
        except Exception:
            owner.result['audio_restored'] = False
            cleanup_errors.append('final-state')
        owner.result.update(outcome=outcome, cleanup_errors=cleanup_errors, ended_at=dt.stamp())
        path = RUN / 'result.json'
        with path.open('x', encoding='utf-8') as result:
            json.dump(owner.result, result, ensure_ascii=False, indent=2)
        os.chmod(path, 0o600)
        signal.signal(signal.SIGTERM, previous_sigterm)
    print(json.dumps({'result': str(RUN / 'result.json'), 'outcome': outcome,
                      'audio_restored': owner.result['audio_restored'],
                      'ui_hangup_observed': any(e['kind'] == 'dots-hangup' for e in owner.result['events']),
                      'cleanup_errors': cleanup_errors, 'api_start_calls': 0}, ensure_ascii=False))
    unconfirmed = any(k.endswith('_unconfirmed') and v for k, v in owner.result.items())
    return 0 if (outcome == 'isolated-playback-observed' and not cleanup_errors and
                 any(e['kind'] == 'dots-hangup' for e in owner.result['events']) and
                 not unconfirmed and owner.result['audio_restored']) else 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--execute', action='store_true', required=True)
    parser.add_argument('--window', type=lambda value: int(value, 0), required=True)
    parser.add_argument('--pid', type=int, required=True)
    parser.add_argument('--start-ticks', type=int, required=True)
    parser.add_argument('--size', nargs=2, type=int, required=True)
    return run(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
