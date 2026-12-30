#!/usr/bin/env python3
"""Single incoming-channel trial; standalone CLI defaults to passive mock-only.

The CLI doesn't originate a caller, load chan_mobile or enable a real API.
An explicitly selected local-UI trial may use one fixed private Local caller;
other sources remain separately authorized. Local tests never pretend Mobile.
"""
import sys
sys.dont_write_bytecode = True
import argparse
import copy
import hashlib
from collections import deque
from contextlib import ExitStack
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unicodedata
import uuid

import check_poc as lab
import api_budget
import media_diagnostics as md
import poc_server as app
import voice_ai
from asterisk_ami import AMI, INCOMING_CONTEXTS, admission_dialplan, verify_owned_manager
from voice_ai import StartupDiagnostics, clean_startup_diagnostic
from reception_history import ReceptionHistory, TranscriptArchive
from datetime import datetime, timezone

NO_RESPONSE_IDLE_SECONDS = 18.0  # Provisional consultation value, not a user deadline.
NO_RESPONSE_SEND_SECONDS = 12.0  # Existing announcement-observation window.


def recipient_name_in_evidence(name, spans, caller_snapshot):
    """Distinguish quoted self-identification from a same-name recipient."""
    name = name.strip()
    if not name or not spans:
        return False
    pattern = re.compile(re.escape(name) +
        r"\s*(?:さん|様|さま|氏|殿|に|へ|宛(?:て)?)")
    self_name = re.compile(
        r"(?:^|[。！？!?、\s])(?:私は|(?:私の)?(?:名前|氏名|名字|姓)(?:は|を))\s*"
        r"(?P<name>" + re.escape(name) + r")\s*"
        r"(?:です|と(?:申します|いいます)|に(?:訂正|変更)します)")
    groups, group = [], []
    for part in caller_snapshot:
        if group and part["arrival_sequence"] != group[-1]["arrival_sequence"] + 1:
            groups.append(group)
            group = []
        group.append(part)
    if group:
        groups.append(group)
    recipient = False
    for group in groups:
        offsets, size = {}, 0
        for part in group:
            offsets[part["arrival_sequence"]] = size
            size += len(part["text"])
        evidence = [(offsets[seq] + start, offsets[seq] + end)
                    for seq, start, end in spans if seq in offsets]
        if not evidence:
            continue
        text = "".join(part["text"] for part in group)
        for match in self_name.finditer(text):
            start, end = match.span("name")
            # Only the self-identifying name actually touched by the quote can
            # override a recipient marker, never an unquoted same-name caller.
            if any(start < right and end > left for left, right in evidence):
                return False
        for match in pattern.finditer(text):
            name_end = match.start() + len(name)
            if any(match.start() < end and name_end > start for start, end in evidence):
                recipient = True
    return recipient


def callback_in_caller_quote(value, quote):
    """Require the numeric candidate to come from the matched caller quote."""
    if not isinstance(value, str) or not isinstance(quote, str):
        return False
    if len(value) not in (10, 11) or not all("0" <= char <= "9" for char in value):
        return False
    observed = "".join(char for char in unicodedata.normalize("NFKC", quote) if "0" <= char <= "9")
    return observed == value


# Real phone calls acknowledged session.start in 0.9-1.4 s, then once not
# within 2 s, and on 2026-12-05 not within 8 s (the WebSocket itself took
# 2.96 s to open). The call has already been answered and this is its only
# Live connection, so wait well beyond that spread. Connect (at most 5 s) plus
# this wait stays inside the runner's 60 s startup grace. A stop, the end of
# the call or a Live route failure ends the wait at once.
PRIMARY_STARTUP_WAIT_SECONDS = 30
STARTUP_POLL_SECONDS = 0.05


def _wait_startup_event(peer, event, seconds, abandoned):
    """True once event is set; False on timeout, a gated route or abandonment."""
    until = time.monotonic() + seconds
    while True:
        remaining = until - time.monotonic()
        if event.wait(max(0, min(STARTUP_POLL_SECONDS, remaining))):
            return True
        if getattr(peer, 'route_error', None) is not None:
            return False
        if abandoned is not None and abandoned():
            return False
        if remaining <= 0:
            return None


def wait_for_peer_startup(peer, abandoned=None):
    """Bound primary start and the one optional attachment separately.

    abandoned, when given, is polled while waiting: True means the standby was
    stopped or the call ended, so no timeout is recorded for this Live start.
    """
    if getattr(peer, 'reflection_selected', False):
        started = _wait_startup_event(peer, peer.primary_started, PRIMARY_STARTUP_WAIT_SECONDS, abandoned)
        if not started:
            if started is None:
                peer.ai.startup_diagnostic.fail(code='primary_start_timeout')
            return False
        ready = _wait_startup_event(peer, peer.startup_ready, 2, abandoned)
        if not ready:
            if ready is None:
                peer.ai.startup_diagnostic.fail(code='sideband_start_timeout')
            return False
        return True
    ready = _wait_startup_event(peer, peer.startup_ready, PRIMARY_STARTUP_WAIT_SECONDS, abandoned)
    if not ready:
        if ready is None:
            peer.ai.startup_diagnostic.fail(code='timeout')
        return False
    return True


class NoResponseWatch:
    """Per-call observation, not an assertion that the caller is silent or heard us."""
    def __init__(self, observation):
        self.state = 'question'
        self.input_epoch = observation['input_speech_epoch']
        self.caller_sequence = max((e[1] for e in observation['timeline'] if e[0] == 'caller'), default=0)
        self.assistant_floor = 0
        self.output_floor = 0
        self.output_voice_epoch = observation['output_voice_epoch']
        self.since = None
        self.sent = None
        self.prompt = 'not-requested'
        self.ending = 'not-requested'

    @staticmethod
    def events_after(observation, assistant_floor, output_floor):
        return [e for e in observation['timeline'] if
                (e[0] == 'assistant' and e[1] > assistant_floor) or
                (e[0] == 'audio' and e[1] > output_floor)]

    def observe(self, now, observation, busy, delivered):
        events = observation['timeline']
        caller_sequence = max((e[1] for e in events if e[0] == 'caller'), default=0)
        if observation['input_speech_epoch'] != self.input_epoch or caller_sequence > self.caller_sequence:
            # Speech-like PCM is enough to defer the watchdog, even without STT.
            self.input_epoch, self.caller_sequence = observation['input_speech_epoch'], caller_sequence
            self.assistant_floor = max((e[1] for e in events if e[0] == 'assistant'), default=0)
            self.output_floor = observation['output_sequence']
            self.state, self.since, self.sent = 'question', None, None
            self.prompt, self.ending = 'not-requested', 'not-requested'
            self.output_voice_epoch = observation['output_voice_epoch']
            return None
        voiced = observation['output_voice_epoch'] != self.output_voice_epoch
        self.output_voice_epoch = observation['output_voice_epoch']
        if self.state == 'question':
            section = self.events_after(observation, self.assistant_floor, self.output_floor)
            text = ''.join(e[2] for e in section if e[0] == 'assistant')
            question = (bool(re.search(r'[?？]|(?:です|ます|でしょう)か(?:[。\s]|$)', text)) or
                        bool(re.search(r'(?:用件|名前|お名前|連絡先|番号|伺|お聞かせ|教え).*ください', text)) or
                        bool(re.search(r'(?:用件|お名前|連絡先|番号).{0,48}(?:お伺いします|伺います|お聞きします)', text)))
            if question and not busy and delivered(text, section, observation):
                self.state, self.since = 'waiting', now
            return None
        if self.state in {'waiting', 'after-prompt'}:
            if voiced or busy:
                self.since = now
            if not busy and now - self.since >= NO_RESPONSE_IDLE_SECONDS:
                return 'prompt' if self.state == 'waiting' else 'ending'
            return None
        if self.state in {'prompt-sending', 'ending-sending'}:
            section = self.events_after(observation, self.sent['assistant_floor'], self.sent['output_sequence'])
            text = ''.join(e[2] for e in section if e[0] == 'assistant')
            expected = (('もしもし' in text or '聞こえ' in text) if self.state == 'prompt-sending'
                        else ('応答' in text and '確認' in text))
            if expected and delivered(text, section, observation):
                if self.state == 'prompt-sending':
                    self.prompt, self.state, self.since = 'sent', 'after-prompt', now
                    return None
                self.ending, self.state = 'sent', 'finish'
                return 'finish'
            # Don't cut a currently speaking caller, output, or required
            # backend work just to satisfy the observation window. The call's
            # existing overall deadline still bounds a stuck operation.
            if (not busy and not voiced and now - observation.get('last_output_voice', 0) >= 0.8 and
                    now - observation.get('last_input_speech', 0) >= 0.4 and
                    now - self.sent['at'] >= NO_RESPONSE_SEND_SECONDS):
                if self.state == 'prompt-sending':
                    self.prompt = 'unconfirmed'
                else:
                    self.ending = 'unconfirmed'
                self.state = 'finish'
                return 'finish'
        return None

    def requested(self, action, now, observation):
        self.sent = {'at': now, 'output_sequence': observation['output_sequence'],
                     'assistant_floor': max((e[1] for e in observation['timeline'] if e[0] == 'assistant'), default=0)}
        self.state = action + '-sending'
        if action == 'prompt':
            self.prompt = 'requested'
        else:
            self.ending = 'requested'

    def snapshot(self):
        return {'state': self.state, 'prompt': self.prompt, 'ending': self.ending,
                'interpretation': 'local-output-observation-not-listening'}


def save_short_live_output(capture_dir, captured):
    """Save only the opted-in bounded output, never overwrite an earlier run."""
    from api_setup import valid_live_capture_directory
    if not valid_live_capture_directory(capture_dir):
        raise OSError("capture directory changed")
    directory = os.open(capture_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("capture directory identity changed")
        for name, data in zip(("live-output.pcmu", "live-output.s16le"), captured):
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            with os.fdopen(fd, "wb") as output:
                output.write(data)
    finally:
        os.close(directory)


class IncomingConsole(app.Console):
    public_mock_only = False

    def __init__(self, workspace, technology="Local", wait_seconds=10, adapter_factory=None, mobile_profile=None,
                 model="gpt-live-1", voice="marin", sip_profile=None, backend_model=None,
                  human_factory=None, connector_kind=None, local_caller=False, caller_source="phone-free",
                  fixed_test_greeting=False, history_store=None, conversation_seconds=None,
                  unlimited_conversation=False,
                  reception_audit=False, private_proxy_admitted=False, fixed_line=None):
        if technology not in INCOMING_CONTEXTS or not math.isfinite(wait_seconds) or wait_seconds <= 0:
            raise ValueError("explicit supported technology and finite wait required")
        if fixed_line is not None and (technology != "PJSIP" or sip_profile is None):
            raise ValueError("fixed-line standby requires a registered PJSIP profile")
        # One fixed-line standby cycle (fixed_line.StandbyCycle) or None.
        self.fixed_line = fixed_line
        # Fixed line: the house phone leg ("受話器に回す"), a call kept after
        # the AI stopped, and the person's request to end that kept call.
        self.handset = None
        self.fixed_hold = False
        self.fixed_release = threading.Event()
        self.technology, self.wait_seconds, self.adapter_factory = technology, wait_seconds, adapter_factory
        if local_caller and technology != "Local":
            raise ValueError("fixed caller requires the private Local channel")
        self.local_caller_enabled = local_caller
        self.caller_source = caller_source
        self.local_caller = None
        # An in-process synthetic caller may arm this one console before its
        # external-pcm handshake. It is not a public setup or UI setting.
        self._synthetic_dialogue_observation = False
        self.managed_audio_failed = False
        self.media_faults = []
        self.runner_failed = False
        self.media_diagnostic_lock = threading.Lock()
        self.finish_request = None
        self.media_diagnostic = None
        if mobile_profile is not None:
            mobile_profile.validate()
            if technology != "Mobile": raise ValueError("Mobile profile requires Mobile technology")
        self.mobile_profile = mobile_profile
        if sip_profile is not None:
            sip_profile.validate()
            if technology != "PJSIP": raise ValueError("SIP registration profile requires PJSIP technology")
        self.sip_profile = sip_profile
        self.model, self.voice = model, voice
        self.live_mode = adapter_factory is not None
        self.live_greeting = self.live_mode and not fixed_test_greeting
        self.connector_kind = connector_kind or ("authorized-live-request" if self.live_mode else "mock-websocket")
        # The production capability exists only after a matching plan and
        # durable paid intent. Local injected adapters keep their own fixture.
        self._private_proxy_enabled = bool(adapter_factory is not None and backend_model is not None and
                                           (private_proxy_admitted or self.connector_kind == "injected-test"))
        # The fixture's label isn't a real Responses model or billing consent.
        self.backend_model = backend_model if adapter_factory else "local-mock-backend"
        self.reception_identity = None
        self.proxy_busy = False
        # A cancelled interpretation may still finish; do not allow unbounded
        # background jobs or count their cancellation as a cancelled API call.
        self.proxy_slots = threading.BoundedSemaphore(4)
        # Submitted directives only, bounded and in memory. They are never
        # status, caller evidence, ordinary transcript, or reception history.
        self._proxy_private_context = deque(maxlen=8)
        self.reception_snapshot = None
        self.reception_audit_enabled = reception_audit is True
        self.reception_confirmations = {}
        self.reception_provenance = {}
        self.reception_snapshot_kind = 'unavailable'
        self.history_store = history_store if history_store is not None else ReceptionHistory()
        self.history_save = 'not-attempted'
        self.reception_saved_live = False
        self.reception_closing = "idle"
        self.reception_finish_serial = 0
        self.reception_finish_request = None
        self.reception_finish_thread = None
        self.reception_finish_attempt = None
        self.no_response = {'state': 'not-started', 'prompt': 'not-requested', 'ending': 'not-requested',
                            'interpretation': 'local-output-observation-not-listening'}
        self.context = INCOMING_CONTEXTS[technology]
        self.generation = secrets.randbelow(2**31 - 1) + 1
        self.transcript_generation = self.generation
        self.transcript_admitted = False
        self.transcript_archive = None
        self.call_record_id = str(uuid.uuid4())
        self.ami = None
        self.endpoint = None
        self.resources = None
        self.ready = threading.Event()
        self.rejected_events = 0
        self.recent_ends = deque(maxlen=256)
        self.event_lock = threading.RLock()
        self.started_once = False
        self.conversation_seconds = conversation_seconds
        self.unlimited_conversation = unlimited_conversation
        self.conversation_started_at = None
        self.conversation_ended_at = None
        self.pbx_stopped = False
        self.mobile_module_prepared = None
        super().__init__(workspace, mock_transport="websocket", human_factory=human_factory)

    def opening_note(self):
        return "単回着信受入。実イベントとUUIDを照合。実HGW/Mobile/HFP・実AIは未検証。"

    def phone_label(self):
        label = "ローカル模擬着信" if self.technology == "Local" else f"{self.technology}着信"
        return f"実Asterisk {label}入口（実HGW/Mobile/HFP未検証）"

    def transport_mode(self):
        return "runner-injected" if self.live_mode else self.mock_transport

    def ai_label(self, mode, scenario):
        if self.live_mode:
            return ("Live入口・ローカル試験connector（非課金）" if self.connector_kind == "injected-test"
                    else "Live入口・実API接続要求（課金あり得る）") + "・品質未評価"
        return super().ai_label(mode, scenario)

    def ai_event_kind(self):
        return "AI応対" if self.live_mode else super().ai_event_kind()

    def ai_description(self):
        return "AI応対" if self.live_mode else super().ai_description()

    def browser_binding_current(self, binding):
        with self.lock:
            return (isinstance(binding.get("call_record_id"), str) and
                    binding.get("call_record_id") == self.call_record_id and
                    type(binding.get("connection_generation")) is int and
                    binding.get("connection_generation") == self.generation and not self.closed)

    def browser_target_attached(self):
        # Call only while holding self.lock: process liveness does not prove
        # whether the single admitted target is still attached to this console.
        call, endpoint = self.call, self.endpoint
        return bool(not self.closed and call is not None and endpoint is not None and
                    call.get("endpoint") is endpoint and
                    call.get("call_record_id") == self.call_record_id and
                    endpoint.get("connection_generation") == self.generation and
                    endpoint.get("owner") in {"ai", "human"})

    def browser_owner(self):
        return self.endpoint["owner"] if self.endpoint is not None else "pending"

    def validate_browser_audio(self, hello):
        if not self.browser_binding_current(hello) or hello.get("owner") != self.browser_owner():
            raise ValueError("stale incoming audio binding")

    def validate_browser_action(self, command):
        with self.lock:
            if (not self.browser_binding_current(command) or not self.browser_target_attached() or
                    command.get("owner") != self.browser_owner() or
                    command.get("action") not in {"handoff", "hangup", "stop", "proxy-stage", "proxy-send", "proxy-hold", "proxy-cancel"}):
                raise ValueError("stale or unsupported incoming control binding")
            if command.get("action") in {"handoff", "proxy-stage", "proxy-send", "proxy-hold", "proxy-cancel"} and self.browser_owner() != "ai":
                raise ValueError("incoming AI is not the current owner")

    def proxy_status(self, call, peer):
        available = bool(call and peer and peer.ai.delegation_mode == "responses" and
                         getattr(peer.ai, "private_proxy_enabled", False) and
                         callable(getattr(peer.ai, "_private_response_create", None)) and self.reception_identity)
        result = {"available": available, "selected": bool(getattr(self, "_private_proxy_enabled", False)),
                  "revision": None, "state": "unavailable", "held": True, "uncertain": False,
                  "media_sent": False,
                  "reflected_audio_after_dispatch": False,
                  "direct": bool(available and peer.ai.review_private_proposals and not peer.ai.review_private_audio),
                  "recovery_capable": bool(available and getattr(peer, 'reflection_selected', False) and
                                           getattr(peer, 'reflection', None) is not None and
                                           not peer.reflection.stopped.is_set())}
        if available and peer.ai.review_private_audio and not result['recovery_capable']:
            result['available'] = False
        if not result['available'] or call["bridge"].poll() is not None:
            return result
        try:
            parts = lab.send_control(call["control_port"], "RPROXYSTATUS " + self.reception_identity).split(":")
            if (len(parts) not in {5, 6} or parts[0] != "proxy" or parts[2] not in
                    {"idle", "pending", "sent", "ready", "requested", "holding", "clarify", "failed", "cancelled", "uncertain", "waiting", "reviewing", "not-sent", "media-sent", "frozen", "resumed"} or
                    parts[3] not in {"0", "1"} or parts[4] not in {"0", "1"} or
                    (len(parts) == 6 and parts[5] not in {"0", "1"})):
                raise ValueError("invalid proxy state")
            result.update(revision=int(parts[1]), state=parts[2], held=parts[3] == "1", uncertain=parts[4] == "1",
                          media_sent=len(parts) == 6 and parts[5] == '1')
            if result['recovery_capable']:
                result['reflected_audio_after_dispatch'] = peer.reflection.audio_observed_after_dispatch(result['revision'])
        except (OSError, ValueError, UnicodeError):
            result["available"] = False
        return result

    def private_proxy_action(self, command):
        revision, action = command.get("revision"), command.get("action")
        if type(revision) is not int or revision < 0:
            raise ValueError("invalid private proxy revision")
        call = self.call
        peer = call.get("ai") if call else None
        if not peer:
            raise ValueError("private proxy unavailable")
        adapter = peer.ai
        # Same order as reception callbacks. No private text enters status,
        # events, caller evidence, audit, or the ordinary transcript archive.
        with adapter._pending_lock, self.lock:
            if (self.call is not call or self.state != "mock-ai" or self.browser_owner() != "ai" or
                    self.cancel.is_set() or not peer.active or adapter.state != "active" or adapter._audio_gated or
                    not adapter.private_proxy_enabled or not callable(adapter._private_response_create) or
                    adapter.delegation_mode != "responses" or not self.reception_identity or
                    self.reception_identity.split()[-1] != adapter.ai_segment_id):
                raise ValueError("private proxy unavailable")
            prefix = self.reception_identity + " "
            control = lambda value: lab.send_control(call["control_port"], value)
            if action in {"proxy-stage", "proxy-send"}:
                if adapter.review_private_audio and not self.proxy_status(call, peer)['recovery_capable']:
                    raise ValueError("private review unavailable")
                if action == "proxy-send" and (adapter._pending_reception or
                        any(state["response"] is not None for state in adapter.delegations.values())):
                    raise ValueError("backend busy; private instruction not sent")
                text = command.get("text", "")
                if not isinstance(text, str):
                    raise ValueError("invalid private proxy text")
                try:
                    encoded = text.encode("utf-8")
                except UnicodeError:
                    raise ValueError("invalid private proxy text") from None
                if len(encoded) > 1024:
                    raise ValueError("invalid private proxy text")
                if action == "proxy-stage" or text.strip():
                    if not text.strip():
                        raise ValueError("empty private proxy text")
                    answer = control("RPROXYSET " + prefix + str(revision) + " " + encoded.hex())
                    if answer != "proxy:pending:" + str(revision + 1):
                        raise ValueError("private proxy stage rejected")
                    revision += 1
                    if getattr(peer, 'reflection', None) is not None:
                        peer.reflection.cancel()
                    self.proxy_busy = True
                    self.reception_finish_request = None
                    if self.reception_closing in {"pending", "announcing"}:
                        self.reception_closing = "interrupted"
                if action == "proxy-stage":
                    return
                if not self.proxy_slots.acquire(blocking=False):
                    raise ValueError("private interpretation capacity unavailable")
                try:
                    reply = control("RPROXYREASON " + prefix + str(revision))
                    if not reply.startswith("proxy:sent:"):
                        raise ValueError("private proxy send rejected")
                    instruction = bytes.fromhex(reply[len("proxy:sent:"):]).decode("utf-8")
                    self._proxy_private_context.append({'revision': revision, 'instruction': instruction})
                    transcript = adapter.visible_transcript_view()["fragments"]
                    request = voice_ai.private_proxy_request(adapter.private_response_model, revision, instruction, transcript)
                    worker = threading.Thread(target=self._private_proxy_interpret,
                                              args=(adapter, call, self.reception_identity, revision, request), daemon=True)
                    worker.start()
                except Exception:
                    self.proxy_slots.release()
                    try:
                        control("RPROXYFAIL " + prefix + str(revision))
                    except (OSError, ValueError, RuntimeError):
                        pass
                    raise ValueError("private proxy delivery unconfirmed") from None
                return
            verb = "RPROXYHOLD " if action == "proxy-hold" else "RPROXYCANCEL "
            answer = control(verb + prefix + str(revision))
            if not answer.startswith("proxy:"):
                raise ValueError("private proxy operation rejected")
            if getattr(peer, 'reflection', None) is not None:
                peer.reflection.cancel()
                if answer.startswith('proxy:uncertain:'):
                    # This is context repair, not a cancellation acknowledgement
                    # or evidence that previously sent audio was recalled.
                    try:
                        with adapter._transcript_lock:
                            adapter.send({'type': 'session.instructions.append', 'event_id': 'proxy_cancel_' + uuid.uuid4().hex,
                                'delegation_id': None, 'content':
                                '直前の代理指示の続きをいったん止め、次の指示があればその外向け内容に従ってください。'
                                '停止した音声は相手に届いていない場合があり、送出済みの部分は取り消せません。'})
                    except Exception:
                        pass  # The local Rust gate remains closed.
            self.proxy_busy = True
            self.reception_finish_request = None

    def _private_proxy_interpret(self, adapter, call, identity, revision, request):
        """Interpret off the Live receiver thread; Rust rejects stale revisions."""
        try:
            response = adapter._private_response_create(request)
            proposal = voice_ai.private_proxy_result(response, revision)
            if proposal['action'] == 'say' and adapter.review_private_proposals:
                # Check the proposed public words before they can become Live
                # context (and thus input to ordinary reception tools).
                with self.lock:
                    if self.call is not call or self.cancel.is_set() or self.reception_identity != identity:
                        return
                    state = self.proxy_status(call, call['ai'])
                    if (state['revision'] != revision or state['state'] != 'sent' or
                            (adapter.review_private_audio and not state['recovery_capable'])):
                        return
                    directives = list(self._proxy_private_context)
                speech = proposal['speech']
                if any(d['instruction'].strip() == speech.strip() for d in directives):
                    raise ValueError('private instruction echoed')
                version = hashlib.sha256(speech.encode('utf-8')).hexdigest()
                review = voice_ai.private_audio_review_request(adapter.private_response_model, revision, 1, version,
                    speech, speech, adapter.visible_transcript_view()['fragments'], directives)
                review['instructions'] += (' これはLiveに渡す前の発言案です。案自体ではなくcurrentの本人指示を基準に、'
                                           '意思・条件・期限・約束の欠落や追加、指示文や私的理由の混入があればdiscard。')
                decision = voice_ai.private_audio_review_result(adapter._private_response_create(review), revision, 1, version)
                if decision != 'allow':
                    raise ValueError('private proposal withheld')
            with adapter._pending_lock:
                if adapter.private_proxy_proposal is not None:
                    adapter.private_proxy_proposal(proposal)
        except Exception:
            # No exception text, request, or model output is made public. This
            # does not assert that a remote call was free or cancelled.
            try:
                with adapter._pending_lock, self.lock:
                    if self.call is call and self.reception_identity == identity:
                        lab.send_control(call['control_port'], f"RPROXYFAIL {identity} {revision}")
            except Exception:
                pass
        finally:
            self.proxy_slots.release()

    def make_peer(self, scenario, mode, sock=None):
        # Capture the call binding before the receiver thread starts. Later UI
        # setting changes or a subsequent call must not relabel these events.
        archive = TranscriptArchive(self.history_store.directory, self.call_record_id, self.transcript_generation)
        self.transcript_archive = archive
        try:
            if self.adapter_factory:
                factory = self.adapter_factory
                if self.pc_fixed_reception():
                    def factory():
                        adapter = self.adapter_factory()
                        adapter.pc_fixed_reception = True
                        return adapter
                return app.LiveMediaPeer(adapter_factory=factory, wait_started=False, model=self.model, voice=self.voice,
                                         backend_model=self.backend_model, sock=sock, live_greeting=self.live_greeting,
                                         transcript_archive=archive,
                                         private_proxy_enabled=self._private_proxy_enabled,
                                         synthetic_dialogue_observation=self._synthetic_dialogue_observation,
                                         reconnect_factory=getattr(self.adapter_factory, "reconnect", None))
            return app.LiveMediaPeer("prompt" if scenario == "speech" else None, transport_mode=mode,
                                     wait_started=False, backend_model=self.backend_model, transcript_archive=archive,
                                     synthetic_dialogue_observation=self._synthetic_dialogue_observation)
        except BaseException:
            archive.finish(False, 0)
            raise

    def status(self):
        status = super().status()
        status["entrypoint"] = "incoming"
        status["incoming_technology"] = self.technology
        status["incoming_mode"] = "live" if self.live_mode else "mock"
        status["connector_kind"] = self.connector_kind
        status["history_save"] = self.history_save
        archive = getattr(self, 'transcript_archive', None)
        status["transcript_save"] = archive.status if archive else 'not-attempted'
        status["transcript_coverage"] = archive.coverage_snapshot() if archive else None
        status["reception_closing"] = self.reception_closing
        status["no_response"] = dict(self.no_response)
        status["local_caller"] = self.local_caller_enabled
        if self.local_caller_enabled and getattr(self, "caller_source", "phone-free") == "external-pcm":
            caller = self.local_caller
            status["external_caller"] = {"ready": bool(caller and caller.external_attached),
                                         "available": bool(caller and not caller.external_used and not caller.external_gated),
                                         "counts": dict(caller.external_counts) if caller else {}}
        with self.lock:
            call = self.call
            status["binding"] = {"call_record_id": self.call_record_id,
                                 "connection_generation": self.generation, "owner": self.browser_owner()}
            status["target_attached"] = self.browser_target_attached()
            retained_peer = (self.resources or {}).get("ai")
            status["private_proxy"] = self.proxy_status(call, retained_peer)
            status["reception_mode"] = (retained_peer.ai.delegation_mode if retained_peer else
                                        ("responses" if self.backend_model else "client"))
            status["delegation_observation"] = (retained_peer.ai.delegation_observation() if retained_peer else
                                                {"availability": "not_observed", "counts": None,
                                                 "rejections": None, "stages": None})
            if status["summary"]:
                # The opt-in setup result is the only diagnostic projection;
                # ordinary status must not expose its callback numbers.
                status["summary"] = {k: v for k, v in status["summary"].items() if k != "reception_diagnostics"}
            if retained_peer:
                activity = retained_peer.completion_observation()
                status['live_input_activity'] = {'voiced_frames_sent': activity['live_input_voiced_frames'],
                                                 'last_voiced_sent': activity['live_input_last_voiced']}
            if self.live_mode:
                status["ai_error"] = "経路の障害を観測" if status["ai_error"] else None
                if status["summary"]:
                    status["summary"] = {k: v for k, v in status["summary"].items()
                                         if k not in {"transcript_fragments", "ai_late_text", "reception_audit", "reception_diagnostics",
                                                      "delegation_diagnostics", "ai_error", "backend_usage"}}
                peer = (self.resources or {}).get("ai")
                if peer is not None and (call is not None or self.transcript_admitted):
                    view = peer.ai.visible_transcript_view()
                    view["call_record_id"] = self.call_record_id
                    view["connection_generation"] = self.transcript_generation
                    view["fragments"] = [{"call_record_id": self.call_record_id,
                                          "connection_generation": self.transcript_generation, **part}
                                         for part in view["fragments"] if not part["received_after_gate"]]
                    status["transcript"] = view
            if call and call["bridge"].poll() is None:
                try:
                    self.reception_snapshot = self.read_reception(call["control_port"])
                except (OSError, ValueError, KeyError, UnicodeError):
                    # The relay can exit between poll() and the control connection.
                    # Keep the last real snapshot until its terminal one is read.
                    pass
            if self.reception_snapshot is not None:
                status["fields"] = dict(self.reception_snapshot["labels"])
                status["field_revisions"] = dict(self.reception_snapshot["revisions"])
                status["candidate_provenance"] = self.candidate_provenance(self.reception_snapshot)
        return status

    def clear_transcript(self, binding):
        if (not isinstance(binding, dict) or type(binding.get("connection_generation")) is not int or
                binding.get("call_record_id") != self.call_record_id or
                binding.get("connection_generation") != self.transcript_generation):
            raise ValueError("stale transcript binding")
        # Serialize with finish/handoff and pending-proposal callbacks. The
        # latter take _pending_lock before the console lock as well.
        self.action_lock.acquire()
        try:
            peer = (self.resources or {}).get("ai")
            if peer is None:
                raise ValueError("no retained transcript")
            adapter = peer.ai
            with adapter._pending_lock, self.lock:
                if (binding.get("call_record_id") != self.call_record_id or
                        binding.get("connection_generation") != self.transcript_generation):
                    raise ValueError("stale transcript binding")
                try:
                    adapter._retry_pending_reception(retired=True)
                except Exception:
                    raise ValueError("pending reception retirement unconfirmed") from None
                bridge = (self.resources or {}).get("bridge")
                if bridge is not None and bridge.poll() is None:
                    try:
                        cleared = lab.send_control(self.resources["control_port"], "RCLEAR " + self.reception_identity)
                    except OSError:
                        raise ValueError("reception evidence clear unconfirmed") from None
                    if cleared != "reception:cleared":
                        raise ValueError("reception evidence clear failed")
                adapter.clear_transcripts()
                caller_evidence = getattr(self, "_reception_caller_evidence", None)
                if caller_evidence is not None:
                    caller_evidence.clear()
                    self._reception_caller_omitted_through = 0
                adapter.reception_audit.clear()
                adapter.reception_diagnostics.clear()
                if self.summary is not None:
                    self.summary["transcript_fragments"] = []
                    self.summary["ai_late_text"] = []
                    self.summary["reception_audit"] = []
                    self.summary["reception_diagnostics"] = []
                    self.summary["transcript_window"]["retained_count"] = 0
                    self.summary["transcript_window"]["discarded_count"] = self.summary["transcript_window"]["received_count"]
        finally:
            self._release_action_lock()

    @staticmethod
    def read_reception(port):
        return IncomingConsole.parse_reception(lab.send_control(port, "RSNAPSHOT"))

    def candidate_provenance(self, snapshot):
        """Only project metadata still bound to this call, segment and Rust value."""
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get('fields'), dict):
            return {}
        identity = getattr(self, 'reception_identity', None)
        segment = identity.split()[-1] if isinstance(identity, str) and identity else None
        result = {}
        for field, item in getattr(self, 'reception_provenance', {}).items():
            current = snapshot['fields'].get(field)
            if (current and current['state'] in {'pending', 'confirmed'} and
                    item['call_record_id'] == self.call_record_id and
                    item['connection_generation'] == self.generation and item['ai_segment_id'] == segment and
                    item['revision'] == current['revision'] and item['_value'] == current['value']):
                result[field] = {key: item[key] for key in
                    ('origin', 'quote_alignment', 'revision', 'connection_generation', 'ai_segment_id')}
        return result

    def pc_fixed_reception(self):
        return bool(getattr(self, "local_caller_enabled", False) and
                    getattr(self, "caller_source", None) == "external-pcm" and
                    ((getattr(self, "unlimited_conversation", False) and not getattr(self, "normal_phone", False)) or
                     getattr(getattr(self,"local_caller",None),"phone_closing_ack",False)))

    def reception_ready(self, port):
        try:
            if self.pc_fixed_reception():
                if not self.reception_snapshot or not isinstance(self.reception_snapshot.get("fields"), dict):
                    return False
                provenance = self.candidate_provenance(self.reception_snapshot)
                for field in ("name", "purpose"):
                    item = self.reception_snapshot["fields"][field]
                    confirmed = self.reception_confirmations.get(field, {})
                    if (provenance.get(field, {}).get("quote_alignment") != "matched" and
                            not (item["state"] == "confirmed" and confirmed.get("revision") == item["revision"])):
                        return False
                command = "RREADYPC"
            else:
                command = "RREADY"
            return lab.send_control(port, f"{command} {self.reception_identity}") == 'reception:ready'
        except (OSError, UnicodeError):
            return False

    @staticmethod
    def parse_reception(snapshot):
        parts = snapshot.split()
        if len(parts) != 3: raise ValueError("invalid Rust reception snapshot")
        labels, revisions, fields = {}, {}, {}
        for field, item in zip(("name", "purpose", "callback"), parts):
            state, revision, encoded = item.split(":", 2)
            value = "" if encoded == "-" else bytes.fromhex(encoded).decode("utf-8")
            labels[field] = {"missing": "未取得", "refused": "辞退", "pending": "確認待ち: " + value,
                             "confirmed": "確認済み: " + value}[state]
            revisions[field] = int(revision)
            fields[field] = {"state": state, "value": value, "revision": int(revision)}
        return {"labels": labels, "revisions": revisions, "fields": fields}

    def setup_reception(self, ai, control_port):
        segment = ai.ai.ai_segment_id
        identity = f"{self.call_record_id} {self.generation} {segment}"
        self.reception_identity = identity
        # Mirror only caller fragments that Rust actually retained. Assistant
        # deltas must not evict them merely because the display window is full.
        self._reception_caller_evidence = deque(maxlen=100)
        self._reception_caller_omitted_through = 0
        # Capture the call's mode here, rather than a later mutable setting.
        retain_diagnostics = self.reception_audit_enabled
        before_by_tool = {}
        output_failure_by_tool = {}
        def state_only(snapshot):
            return {field: {"state": entry["state"], "revision": entry["revision"]}
                    for field, entry in snapshot["fields"].items()}
        def caller_spans(text):
            # Only references into already-retained caller text may be saved;
            # never copy a free-form model argument into diagnostics.
            if not text or len(text) > 1024:
                return []
            groups, group = [], []
            for part in ai.ai.transcript_snapshot():
                if part["speaker"] != "caller" or part["received_after_gate"]:
                    if group: groups.append(group); group = []
                    continue
                if group and part["arrival_sequence"] != group[-1][0] + 1:
                    groups.append(group); group = []
                group.append((part["arrival_sequence"], part["text"]))
            if group: groups.append(group)
            matches = []
            for group in groups:
                view = "".join(part for _, part in group)
                start = 0
                while (at := view.find(text, start)) >= 0:
                    spans, pos = [], 0
                    for seq, part in group:
                        left, right = max(at, pos), min(at + len(text), pos + len(part))
                        if left < right:
                            spans.append({"sequence": seq, "start": left - pos, "end": right - pos})
                        pos += len(part)
                    matches.append(spans)
                    if len(matches) > 1: return []
                    start = at + 1
            return matches[0] if len(matches) == 1 else []
        def diagnostic(tool, args, result):
            with self.lock:
                before = before_by_tool.pop(tool, None)
                after = state_only(self.reception_snapshot) if self.reception_snapshot else None
                callback = (self.reception_snapshot["fields"]["callback"]["value"]
                            if self.reception_snapshot else "")
                callback_after = (callback if args["field"] == "callback" and
                                  re.fullmatch(r"[0-9]{10,11}", callback) else None)
            candidates = result.get("candidates", [])
            spans = candidates[0] if isinstance(candidates, list) and len(candidates) == 1 else []
            if not isinstance(spans, list) or len(spans) > 100 or any(
                    not isinstance(s, dict) or set(s) != {"sequence", "start", "end"} or
                    any(type(s[k]) is not int or s[k] < 0 for k in ("sequence", "start", "end")) or
                    s["sequence"] == 0 or s["start"] >= s["end"] for s in spans):
                spans = []
            quote, value = args["evidence"], args["value"]
            at = quote.find(value) if value else -1
            if spans and at >= 0 and quote.find(value, at + 1) < 0:
                value_ref = {"kind": "evidence-offset", "start": at, "end": at + len(value)}
            elif args["field"] == "callback" and re.fullmatch(r"[0-9]{10,11}", value):
                # A callback proposal is the one non-transcript value retained.
                value_ref = {"kind": "callback-digits", "value": value}
            elif args.get('_semantic') is True and len(value) <= 4096:
                value_ref = {"kind": "llm-summary", "value": value}
            elif (value_spans := caller_spans(value)):
                value_ref = {"kind": "caller-spans", "spans": value_spans}
            else:
                value_ref = {"kind": "not-retained"}
            code = result.get("result")
            if result.get("status") == "applied":
                outcome = "applied"
            elif result.get("status") == "pending":
                outcome = "pending"
            elif code in {"error:evidence", "error:evidence-order", "error:revision", "error:frozen",
                           "error:confirmation-evidence", "error:purpose-context", "error:not-pending",
                           "error:audio-pending", "error:audio-discarded", "error:context", "error:value"}:
                outcome = code
            else:
                outcome = "rejected"
            reason = result.get("reason")
            if reason not in {"caller evidence timeout", "caller evidence ambiguous", "AI segment retired",
                              "question or output interval ambiguous", "pending capacity exceeded",
                              "ambiguous delegation", "reception not connected", "caller material not yet available",
                              "current reception context required"}:
                reason = None
            # Existing raw receipts are private memory; only these selected
            # references and local output-range observations leave the runner.
            receipt = next((r for r in reversed(ai.ai.reception_audit) if r.get("tool_call_id") == tool), None)
            confirmation = receipt.get("confirmation") if receipt else None
            output = ({k: confirmation[k] for k in ("question_spans", "output_first", "output_last", "output_state")}
                      if isinstance(confirmation, dict) else None)
            ai.ai.reception_diagnostics.append({"field": args["field"], "operation": args["operation"],
                "tool_call_id": tool, "response_id": (ai.ai.tool_calls.get(tool) or (None, None))[1],
                "context_version_proposed": args.get("context_version"),
                "context_version_returned": result.get("context", {}).get("version"),
                "proposal_revision": args["revision"], "value": value_ref,
                "value_in_evidence": (value in quote) if value else None, "evidence_spans": copy.deepcopy(spans),
                "evidence_match": "unique" if spans else ("ambiguous" if len(candidates) > 1 else "unmatched"),
                "evidence_elsewhere": caller_spans(quote) if not spans else [],
                "outcome": outcome, "reason": reason, "before": before, "after": after,
                "callback_after": callback_after,
                "output": output, "output_diagnostic": output_failure_by_tool.pop(tool, None),
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "transcript_received_count": ai.ai.transcript_count})
        if retain_diagnostics:
            ai.ai.reception_diagnostic_observer = diagnostic
        lab.check(lab.send_control(control_port, "RINIT " + identity) == "reception:ready", "reception identity failed")
        if hasattr(ai, "enable_output_tracking"):
            lab.check(lab.send_control(control_port, "RTRACK " + identity) == "tracking:ready", "output tracking failed")
            def delivery_health():
                caller = self.local_caller
                if not caller or caller.source != "external-pcm":
                    return {"kind": "not-applicable"}
                with caller.external_lock:
                    counts = caller.external_counts
                    return {"kind": "external-pcm",
                            "healthy": bool(caller.connected.is_set() and caller.external_attached and
                                            not caller.external_gated and not caller.external_failed and not caller.error),
                            "discard": tuple(counts[key] for key in ("input_overflow", "output_overflow", "input_stale", "output_stale")),
                            "input_forwarded": counts["input_forwarded"], "output_forwarded": counts["output_forwarded"]}
            ai.enable_output_tracking(delivery_health)
            # Live may answer naturally without spawning a backend update (as
            # in trial 17). Remind it once per question when a caller begins
            # answering; this is not a confirmation or evidence of speech.
            # Rust still requires the original question, output and reply.
            reminded_question = [0]
            missing_reminded_turn = [None]
            # Each caller fragment could re-send both reminders (paired bursts
            # in a real test); allow each kind at most once per few seconds.
            reminder_at = {'missing': 0.0, 'confirm': 0.0}
            def observe_with_confirmation_reminder(event):
                ai._observe_transcript(event)
                if (event.kind == 'caller_text' and not event.received_after_gate and
                        ai.ai.review_private_proposals and not ai.ai.review_private_audio):
                    # A failed, cancelled or interrupted instruction must not
                    # leave the AI silent: the caller speaking resumes replies.
                    try:
                        lab.send_control(control_port, "RPROXYRESUME " + identity)
                    except (OSError, ValueError, UnicodeError):
                        pass
                if event.kind != 'caller_text' or event.received_after_gate or ai.ai.delegation_mode != 'responses':
                    return
                with ai.lock:
                    timeline = list(ai.output_timeline)
                answer = next((i for i in range(len(timeline) - 1, -1, -1)
                               if timeline[i][0] == 'caller' and timeline[i][1] == event.arrival_sequence), None)
                if answer is None:
                    return
                previous = next((i for i in range(answer - 1, -1, -1) if timeline[i][0] == 'caller'), -1)
                question_parts = [item for item in timeline[previous + 1:answer] if item[0] == 'assistant']
                question = ''.join(item[2] for item in question_parts)
                if self.pc_fixed_reception():
                    previous_assistant = next((item[1] for item in reversed(timeline[:answer])
                                               if item[0] == 'assistant'), 0)
                    with self.lock:
                        snapshot = self.reception_snapshot
                        missing = (not snapshot or any(snapshot["fields"][field]["state"] == "missing"
                                                       for field in ("name", "purpose")))
                        if (missing and missing_reminded_turn[0] != previous_assistant and self.call and
                                time.monotonic() - reminder_at['missing'] >= 4.0 and
                                self.call.get('ai') is ai and self.browser_owner() == 'ai'):
                            with ai.ai._transcript_lock:
                                if not ai.ai._audio_gated and ai.ai.state == 'active':
                                    try:
                                        ai.ai.append_instructions(
                                            '発信者の発話が終わったら、発信者本人の氏名と用件に新情報があるか確認し、'
                                            '必要な受付更新を委譲してください。第三者名を発信者名にせず、'
                                            '発話に根拠のない内容や番号を作らないでください。',
                                            'reception_missing_' + uuid.uuid4().hex)
                                        missing_reminded_turn[0] = previous_assistant
                                        reminder_at['missing'] = time.monotonic()
                                    except (OSError, ValueError, RuntimeError):
                                        ai.ai.delegation_diagnostics.append('missing reception reminder send failed')
                # The backend decides whether this is a confirmation, a new
                # request, or small talk; punctuation is not a semantic gate.
                if not question_parts:
                    return
                question_id = question_parts[-1][1]
                if question_id <= reminded_question[0] or time.monotonic() - reminder_at['confirm'] < 4.0:
                    return
                with self.lock:
                    if (not self.call or self.call.get('ai') is not ai or self.browser_owner() != 'ai' or
                            not self.reception_snapshot or not any(field['state'] == 'pending'
                                for field in self.reception_snapshot['fields'].values())):
                        return
                    with ai.ai._transcript_lock:
                        if ai.ai._audio_gated or ai.ai.state != 'active':
                            return
                        reminded_question[0] = question_id
                        reminder_at['confirm'] = time.monotonic()
                        try:
                            ai.ai.append_instructions(
                                '直前の確認質問への発信者の返答が終わったら、対象が明確な肯定・訂正・辞退を受付更新へ委譲してください。'
                                '曖昧な相槌や複数項目への不明瞭な肯定は確認済みにせず、更新結果と保存前に受付完了を断言しないでください。',
                                'reception_reminder_' + uuid.uuid4().hex)
                        except (OSError, ValueError, RuntimeError):
                            ai.ai.delegation_diagnostics.append('confirmation reminder send failed')
            ai.ai.transcript_observer = observe_with_confirmation_reminder
        def fragment(seq, text):
            if not isinstance(text, str): raise ValueError("invalid caller fragment")
            with self.lock:
                # A clear may have won between adapter insertion and callback.
                part = next((part for part in ai.ai.transcript_snapshot()
                             if part["arrival_sequence"] == seq and part["speaker"] == "caller" and
                             not part["received_after_gate"] and part["text"] == text), None)
                if part is None:
                    return
                reply = lab.send_control(control_port, f"RFRAG {identity} {seq} {text.encode().hex() or '-'}")
                if reply not in {"fragment:retained", "error:frozen"}:
                    raise ValueError("caller fragment not retained: " + reply)
                if reply == "fragment:retained":
                    if len(self._reception_caller_evidence) == self._reception_caller_evidence.maxlen:
                        self._reception_caller_omitted_through = (
                            self._reception_caller_evidence[0]["arrival_sequence"])
                    self._reception_caller_evidence.append({key: part[key] for key in
                        ("arrival_sequence", "speaker", "text", "start_ms", "end_ms")})
        def propose(delegation, tool, args):
            quote = args["evidence"]
            semantic = args.get('_semantic') is True
            hx = lambda value: value.encode("utf-8").hex() or "-"
            # Serialize observation with status/finalization so an older status
            # read cannot overwrite the state already returned to the backend.
            # This is only a cache of Rust output, never a Python reducer.
            with self.lock:
                snapshot = self.read_reception(control_port)
                self.reception_snapshot = snapshot
                prior_provenance = self.candidate_provenance(snapshot)
                needs_candidate_target = bool(semantic and args['operation'] == 'confirm' and
                    prior_provenance.get(args['field'], {}).get('quote_alignment') == 'unverified')
                if retain_diagnostics and tool not in before_by_tool and len(before_by_tool) < 512:
                    before_by_tool[tool] = state_only(snapshot)
                scope = lab.send_control(control_port, f"RSCOPE {identity} {args['field']}")
                revision, boundary_seq, boundary_offset = (int(n) for n in scope.split(":"))
                transcript = ai.ai.transcript_snapshot()
                caller_snapshot = list(self._reception_caller_evidence)
                # Return the same retained caller material that may support
                # an update, alongside the recent assistant display window.
                # Only Rust-retained caller fragments are eligible. Times are
                # the original event times, never reconstructed for old text.
                context_by_sequence = {
                    part['arrival_sequence']: {key: part[key] for key in
                        ('arrival_sequence', 'speaker', 'text', 'start_ms', 'end_ms')}
                    for part in transcript
                    if part['speaker'] == 'assistant' and not part['received_after_gate']}
                context_by_sequence.update({part['arrival_sequence']: part for part in caller_snapshot})
                context_parts, size = [], 0
                for seq in sorted(context_by_sequence, reverse=True):
                    part = context_by_sequence[seq]
                    if size + len(part['text']) > 8192: break
                    context_parts.append(part)
                    size += len(part['text'])
                context_parts.reverse()
                returned_caller = {part['arrival_sequence'] for part in context_parts if part['speaker'] == 'caller'}
                def application_context(current):
                    version, latest, frozen = (int(n) for n in lab.send_control(control_port, f"RCONTEXT {identity}").split(':'))
                    # Bounded text actually returned by this app, not a claim
                    # about managed Responses' otherwise unobserved input.
                    result = {'version': version, 'caller_sequence': latest, 'frozen': bool(frozen),
                            'call_record_id': self.call_record_id, 'ai_segment_id': segment,
                            'fields': copy.deepcopy(current['fields']), 'transcript': copy.deepcopy(context_parts),
                            'retained_window_only': True, 'backend_input_visibility': 'unknown'}
                    provenance = self.candidate_provenance(current)
                    if provenance:
                        result['candidate_provenance'] = provenance
                    return result
                context = {"revision": revision, "fields": snapshot["labels"], "candidates": []}
                if semantic:
                    context['context'] = application_context(snapshot)
                    if context['context']['frozen']:
                        return {"status": "rejected", "result": "error:frozen", **context}
                if args["revision"] != revision:
                    return {"status": "rejected", "result": "error:revision", **context}
                if semantic and ((args['operation'] in {'confirm', 'review', 'finish'} or args.get('context_version') is not None) and
                                 (args.get('context_version') != context['context']['version'] or
                                  args['operation'] in {'confirm', 'review', 'finish'} and
                                  ai.ai._reception_context_delivered !=
                                      (self.call_record_id, segment, context['context']['version']))):
                    return {"status": "rejected", "result": "error:context",
                             "reason": "current reception context required", "retry_required": True, **context}
                if semantic and args['operation'] == 'finish' and self.pc_fixed_reception():
                    # A review only stamps structured data. A distinct semantic
                    # finish request must refer to the current caller turn and
                    # the already reviewed, still-live call. It is a model
                    # judgment, not proof of speech playback or caller consent.
                    latest = context['context']['caller_sequence']
                    last_part = next((part for part in transcript if part['speaker'] == 'caller' and
                                      not part['received_after_gate'] and part['arrival_sequence'] == latest), None)
                    valid_evidence = bool(last_part and quote in last_part['text'])
                    if (args['value'] or not valid_evidence or not self.call or self.call.get('ai') is not ai or
                            self.reception_identity != identity or not ai.active or ai.ai._audio_gated or
                            not self.reception_ready(control_port)):
                        return {"status": "rejected", "reason": "current reviewed caller turn required", **context}
                    return {"status": "applied", "revision": revision, "fields": snapshot['labels'],
                            "candidates": [], "history_save": self.history_save,
                            "reception_complete": True, "review_required": False,
                            "context": application_context(snapshot)}
                def material_expired():
                    return args.get('_deadline') is not None and time.monotonic() >= args['_deadline']
                if semantic and (args.get('_material_timeout') or material_expired()):
                    return {"status": "pending", "reason": "caller material not yet available", **context}

                # Legacy clients keep contiguous speaker views. Semantic
                # references may bridge assistant delivery, never manufacture
                # or alter the retained caller fragments/times/sequences.
                groups, group = [], []
                # A semantic review acknowledges the returned app context, not
                # unused evidence for its arbitrary field. It does not change
                # that field or advance its evidence boundary.
                semantic_review = args.get('_semantic') is True and args['operation'] == 'review'
                if semantic_review:
                    boundary_seq, boundary_offset = 0, 0
                for part in transcript:
                    seq, text = part["arrival_sequence"], part["text"]
                    if part["speaker"] != "caller" or part["received_after_gate"] or not isinstance(text, str):
                        if not semantic and group: groups.append(group); group = []
                        continue
                    if seq < boundary_seq: continue
                    offset = boundary_offset if seq == boundary_seq else 0
                    if offset >= len(text): continue
                    if not semantic and group and seq != group[-1][0] + 1:
                        groups.append(group); group = []
                    group.append((seq, offset, text[offset:]))
                if group: groups.append(group)
                def find_matches(search_groups):
                    found = []
                    for group in search_groups:
                        view = "".join(text for _, _, text in group)
                        start = 0
                        while True:
                            at = view.find(quote, start)
                            if at < 0: break
                            spans, position = [], 0
                            for seq, offset, text in group:
                                left, right = max(at, position), min(at + len(quote), position + len(text))
                                if left < right:
                                    spans.append((seq, offset + left - position, offset + right - position))
                                position += len(text)
                            found.append(spans)
                            if len(found) >= 2: return found
                            start = at + 1
                    return found
                matches = find_matches(groups)
                if len(matches) < 2 and args["operation"] in {"set", "append"}:
                    # Candidate updates can also use the longer caller-only
                    # window. Check it even when the display window matched:
                    # a second occurrence must remain ambiguous. Confirm,
                    # refuse and review retain their recent conversation scope.
                    # Join only contiguous caller deltas, never across an
                    # omitted assistant turn.
                    retained_groups, retained_group = [], []
                    for part in caller_snapshot:
                        seq, text = part["arrival_sequence"], part["text"]
                        if seq < boundary_seq:
                            continue
                        offset = boundary_offset if seq == boundary_seq else 0
                        if offset >= len(text):
                            continue
                        if retained_group and seq != retained_group[-1][0] + 1:
                            retained_groups.append(retained_group)
                            retained_group = []
                        retained_group.append((seq, offset, text[offset:]))
                    if retained_group:
                        retained_groups.append(retained_group)
                    for retained_match in find_matches(retained_groups):
                        if retained_match not in matches:
                            matches.append(retained_match)
                            if len(matches) >= 2:
                                break
                # A current context does not establish which question a
                # repeated quote answers. Keep all matches and reject
                # ambiguity rather than attributing an unrelated latest reply.
                context["candidates"] = [[{"sequence": seq, "start": start, "end": end}
                                          for seq, start, end in spans] for spans in matches]
                if len(matches) > 1:
                    return {"status": "rejected", "reason": "caller evidence ambiguous", **context}
                omitted = bool(args["operation"] in {"set", "append"} and
                               self._reception_caller_omitted_through and
                               self._reception_caller_omitted_through >= boundary_seq)
                outside = bool(semantic and matches and
                               any(seq not in returned_caller for seq, _, _ in matches[0]))
                name_not_quoted = bool(self.pc_fixed_reception() and semantic and
                    args["field"] == "name" and args["operation"] == "set" and
                    args["value"] not in quote)
                unverified = bool(semantic and args["operation"] in {"set", "append"} and
                                  (not matches or omitted or outside or name_not_quoted))
                if unverified:
                    # An assistant-only quote is known not to be caller proof.
                    # It is not a safe basis even for this candidate fallback.
                    assistant_text = ''.join(part['text'] for part in transcript
                                             if part['speaker'] == 'assistant' and not part['received_after_gate'])
                    audio_observed = False
                    if not context['context']['caller_sequence']:
                        observe_audio = getattr(ai, 'completion_observation', None)
                        if callable(observe_audio):
                            try:
                                observation = observe_audio()
                                audio_observed = (observation.get('active') is True and
                                    type(observation.get('live_input_voiced_frames')) is int and
                                    observation['live_input_voiced_frames'] > 0)
                            except (OSError, RuntimeError, ValueError, TypeError, KeyError):
                                pass
                    if (not matches and quote in assistant_text) or not (context['context']['caller_sequence'] or audio_observed):
                        return {"status": "pending", "reason": "caller evidence not yet retained", **context}
                    old_caller = ''.join(part['text'] if part['arrival_sequence'] < boundary_seq else
                        part['text'][:boundary_offset] if part['arrival_sequence'] == boundary_seq else ''
                        for part in caller_snapshot)
                    if not matches and boundary_seq and quote in old_caller:
                        return {"status": "rejected", "result": "error:evidence-order", **context}
                    before = snapshot['fields'][args['field']]
                    if before['state'] != 'missing' or revision > 0 or boundary_seq > 0:
                        delivered = (self.call_record_id, segment, context['context']['version'])
                        if args.get('context_version') != context['context']['version'] or ai.ai._reception_context_delivered != delivered:
                            return {"status": "rejected", "result": "error:context",
                                    "reason": "current reception context required", "retry_required": True, **context}
                        changed = args['operation'] == 'append' or args['value'] != before['value']
                        if (changed or before['state'] in {'confirmed', 'refused'}) and context['context']['caller_sequence'] <= boundary_seq:
                            return {"status": "rejected", "result": "error:evidence-order", **context}
                    context["candidates"] = []
                elif not matches:
                    return {"status": "pending", "reason": "caller evidence not yet retained", **context}
                elif omitted or outside:
                    context["candidates"] = []
                    return {"status": "pending", "reason": "caller material not yet available", **context}
                if not semantic and args.get("_deadline") is not None and time.monotonic() >= args["_deadline"]:
                    return {"status": "rejected", "result": "error:evidence", "reason": "caller evidence timeout", **context}
                spans = [] if unverified else matches[0]
                if (self.pc_fixed_reception() and semantic and args["field"] == "callback" and
                        args["operation"] == "set" and
                        (not spans or not callback_in_caller_quote(args["value"], quote))):
                    return {"status": "rejected", "reason": "callback requires caller digits", **context}
                if (self.pc_fixed_reception() and semantic and
                        args["field"] == "name" and args["operation"] == "set"):
                    # A verbatim quote may name the recipient rather than the
                    # caller. Examine the retained caller fragment, not just a
                    # model-selected crop that can omit the recipient marker.
                    # If the quote is unverified, no caller span can identify a
                    # different same-name speaker, so do not turn an observed
                    # recipient into an unverified caller candidate either.
                    name_spans = spans or [(part["arrival_sequence"], 0, len(part["text"]))
                                           for part in caller_snapshot if part["text"]]
                    if recipient_name_in_evidence(args["value"], name_spans, caller_snapshot):
                        return {"status": "rejected", "reason": "recipient is not caller", **context}
                confirmation = None
                closed_refusal = False
                observed_question = ""
                question = args.get("question", "")
                if semantic:
                    if args['operation'] == 'confirm':
                        if not question.strip():
                            return {"status": "rejected", "result": "error:confirmation-evidence", **context}
                        at = next(i for i, part in enumerate(transcript)
                                   if part['arrival_sequence'] == spans[0][0])
                        preceding = []
                        for part in reversed(transcript[:at]):
                            if part['speaker'] != 'assistant' or part['received_after_gate']:
                                break
                            preceding.append(part)
                        preceding.reverse()
                        raw_question = ''.join(part['text'] for part in preceding)
                        if needs_candidate_target and (not raw_question or len(raw_question) > 2048):
                            return {"status": "rejected", "result": "error:confirmation-evidence", **context}
                        question_spans = [{'sequence': part['arrival_sequence'], 'start': 0,
                                           'end': len(part['text'])} for part in preceding if part['text']]
                        if raw_question and len(raw_question) <= 2048:
                            question = raw_question
                            observed_question = raw_question
                        else:
                            # This remains the model's interpretation when the
                            # raw question is outside the retained window.
                            question_spans = []
                        confirmation = {'question_spans': question_spans,
                            'answer_spans': [{'sequence': seq, 'start': start, 'end': end}
                                             for seq, start, end in spans],
                            'output_first': None, 'output_last': None, 'output_state': 'llm-semantic',
                            'connection_generation': int(identity.split()[1]), 'ai_segment_id': segment}
                if not semantic and ((args["operation"] == "confirm" and question) or (args["operation"] == "refuse" and args["field"] == "callback")):
                    # A backend can quote only part of an answer. Once the next
                    # assistant text has actually arrived, pass the *retained*
                    # complete caller run to Rust instead of letting that crop
                    # hide a correction. Keep the proposed spans in candidates
                    # for diagnostics and the full spans as confirmation proof.
                    answer_closed = False
                    for group in groups:
                        if not (group[0][0] <= spans[0][0] <= spans[-1][0] <= group[-1][0]):
                            continue
                        following = next((part for part in transcript
                                          if part["arrival_sequence"] == group[-1][0] + 1), None)
                        answer_closed = bool(following and following["speaker"] == "assistant" and
                                             not following["received_after_gate"] and
                                             not any(part["speaker"] == "caller" and not part["received_after_gate"] and
                                                     part["arrival_sequence"] > group[-1][0] for part in transcript))
                        full_spans = [(seq, offset, offset + len(text)) for seq, offset, text in group]
                        full_quote = "".join(text for _, _, text in group)
                        if (args["operation"] == "confirm" and args["field"] == "name" and args["value"] and
                                (args["value"] in quote or (quote == "はい" and full_quote.startswith("はい"))) and
                                spans != full_spans and answer_closed and len(full_spans) <= 100 and len(full_quote) <= 1024):
                            spans, quote = full_spans, full_quote
                        # A partial proposal may refer to the explicitly
                        # recorded no-callback clause. Bind it to the entire
                        # latest, closed caller run, not the model's crop.
                        if args["operation"] == "refuse" and not args["value"]:
                            target = "折り返しはなしで構いません"
                            text = full_quote.rstrip("。！! ")
                            at = full_quote.find(quote)
                            target_at = len(text) - len(target)
                            if text.endswith(target) and at >= 0 and at < len(text) and at + len(quote) > target_at:
                                if not answer_closed or len(full_spans) > 100 or len(full_quote) > 1024:
                                    return {"status": "rejected", "result": "error:evidence", **context}
                                spans, quote, closed_refusal = full_spans, full_quote, True
                        break
                if not semantic and args["operation"] == "confirm" and question:
                    detail = {} if retain_diagnostics else None
                    confirmation = ai.confirmation_context(question, spans, diagnostic=detail) if hasattr(ai, "confirmation_context") else None
                    if confirmation is None:
                        if detail and len(output_failure_by_tool) < 512:
                            output_failure_by_tool[tool] = detail
                        return {"status": "rejected", "result": "error:confirmation-evidence",
                                "reason": "question or output interval ambiguous", **context}
                    # A provider delta is not the end of a caller turn. Leave a
                    # short nonblocking window for an immediately following
                    # correction to arrive before Rust checks the whole run.
                    if time.monotonic() - confirmation["answer_observed_at"] < 0.35:
                        return {"status": "pending", "reason": "caller reply still settling", **context}
                    confirmation_id = uuid.uuid4().hex
                    response = lab.send_control(control_port,
                        f"RQUESTION {identity} {hx(confirmation_id)} {args['field']} {revision} "
                        f"{confirmation['output_first']} {confirmation['output_last']} {spans[0][0]} {hx(confirmation['question_context'])} {hx(question)}" +
                        (" closed" if answer_closed else ""))
                    if response == "error:audio-pending":
                        return {"status": "pending", "result": response, "reason": "output interval not yet confirmed", **context}
                    if response != "confirmation:ready":
                        if detail is not None and len(output_failure_by_tool) < 512:
                            detail.update(stage="rust-rejected", rust_result=response)
                            output_failure_by_tool[tool] = detail
                        ai.ai.observe_rust_result(response)
                        return {"status": "rejected", "result": response, **context}
                    confirmation.update({"id": confirmation_id, "question": question, "field": args["field"],
                                          "value": args["value"], "revision": revision, "call_record_id": self.call_record_id,
                                          "connection_generation": int(identity.split()[1]), "ai_segment_id": segment,
                                          "output_state": "sent-to-audiosocket"})
                # Matching/material work can itself cross the pending deadline.
                # Recheck at dispatch as well as after waiting for the console.
                if semantic and material_expired():
                    return {"status": "pending", "reason": "caller material not yet available", **context}
                encoded_spans = "-" if unverified else ",".join(f"{seq}:{start}:{end}" for seq, start, end in spans)
                verb = "RAPPLYL" if semantic else "RAPPLYQ" if confirmation else "RAPPLYC" if closed_refusal else "RAPPLYS"
                encoded_quote = "-" if unverified else hx(quote)
                version = context['context']['version'] if unverified else args.get('context_version')
                audio_marker = unverified and not context['context']['caller_sequence'] and audio_observed
                command = (f"{verb} {identity} {hx(delegation)} {hx(tool)} {args['field']} {args['operation']} "
                            f"{revision} {encoded_spans} {encoded_quote} {hx(args['value'])}" +
                             (f" {version if version is not None else '-'}" if semantic else "") +
                            (" audio" if audio_marker else "") +
                            (f" {hx(observed_question)}" if observed_question else "") +
                            (f" {hx(confirmation_id)}" if confirmation and not semantic else ""))
                if not unverified:
                    ai.ai._observe("evidence_matched")
                try:
                    reply = lab.send_control(control_port, command)
                    # EOF returns an empty string rather than an exception.
                    # Only an actual Rust outcome can become a tool receipt;
                    # an unknown reply must not be fabricated as a rejection.
                    if not isinstance(reply, str) or not re.fullmatch(
                            r'applied:[0-9]+:(?:(?:pending|confirmed):.+|refused|missing)|error:[a-z][a-z0-9-]*',
                            reply, re.DOTALL):
                        raise RuntimeError('Rust reception result unavailable')
                except Exception:
                    ai.ai._observe("rust_result_unknown")
                    raise
                ai.ai.observe_rust_result(reply)
                snapshot = self.read_reception(control_port)
                self.reception_snapshot = snapshot
                if reply.startswith('applied:'):
                    if semantic and args['operation'] in {'set', 'append'}:
                        field = args['field']
                        alignment = 'unverified' if unverified else 'matched'
                        if args['operation'] == 'append' and prior_provenance.get(field, {}).get('quote_alignment') != 'matched':
                            alignment = 'unverified'
                        if not hasattr(self, 'reception_provenance'):
                            self.reception_provenance = {}
                        self.reception_provenance[field] = {
                            'origin': 'ai', 'quote_alignment': alignment,
                            'revision': snapshot['fields'][field]['revision'],
                            'connection_generation': self.generation, 'ai_segment_id': segment,
                            'call_record_id': self.call_record_id, '_value': snapshot['fields'][field]['value']}
                    self.reception_confirmations = {
                        field: evidence for field, evidence in self.reception_confirmations.items()
                        if snapshot['fields'][field]['state'] == 'confirmed' and
                        snapshot['fields'][field]['revision'] == evidence['revision']}
                    if confirmation is not None and args['operation'] == 'confirm':
                        self.reception_confirmations[args['field']] = {
                            'revision': revision, 'question': question, 'answer': quote,
                            'question_spans': confirmation['question_spans'],
                            'answer_spans': confirmation['answer_spans'],
                            'output_first': confirmation['output_first'], 'output_last': confirmation['output_last'],
                            'output_state': confirmation['output_state'],
                            'connection_generation': confirmation['connection_generation'], 'ai_segment_id': segment}
                # Rust owns both the field states and whether a later caller
                # turn has superseded the evidence for the callback.
                # An unknown readiness response must never imply completion.
                complete = self.reception_ready(control_port)
                if (not self.pc_fixed_reception() and reply.startswith('applied:') and
                        (complete or self.reception_saved_live or unverified)):
                    # The persisted snapshot is explicitly still in a call;
                    # finalization later replaces it under the same identity.
                    record = {'call_record_id': self.call_record_id,
                              'observed_at': datetime.now(timezone.utc).isoformat(),
                              'source': ('mock' if not self.live_mode else
                                         'injected-test' if self.connector_kind == 'injected-test' else 'authorized-live-request'),
                               'end_reason': ReceptionHistory.ACTIVE_REASON, 'end_status': 'unconfirmed',
                               'snapshot': 'last-observed', 'fields': snapshot['fields']}
                    provenance = self.candidate_provenance(snapshot)
                    if provenance:
                        record['candidate_provenance'] = provenance
                    if self.reception_confirmations:
                        record['confirmations'] = copy.deepcopy(self.reception_confirmations)
                    # A failed write can be unconfirmed after replacement. Any
                    # subsequent correction must therefore refresh the record,
                    # even when the first save did not report success.
                    self.reception_saved_live = True
                    try:
                        self.history_store.save(record)
                        self.history_save = 'saved'
                    except (OSError, ValueError, TypeError, UnicodeError):
                        self.history_save = 'failed'
                history_save = self.history_save
                returned_context = application_context(snapshot) if semantic else None
            if not unverified:
                seq, start, _ = spans[0]
                end = spans[-1][2]
                ai.ai.reception_audit.append({"call_record_id": self.call_record_id, "connection_generation": int(identity.split()[1]),
                    "ai_segment_id": segment, "delegation_id": delegation, "tool_call_id": tool, "field": args["field"],
                    "operation": args["operation"], "value": args["value"], "revision": args["revision"],
                    "caller_sequence": seq, "start": start, "end": end, "spans": context["candidates"][0],
                    "evidence": quote, "rust_result": reply, "confirmation": confirmation})
            result = {"status": "applied" if reply.startswith("applied:") else "rejected",
                      "result": reply, "revision": snapshot["revisions"][args["field"]],
                      "fields": snapshot["labels"], "candidates": context["candidates"],
                      "history_save": history_save,
                       "reception_complete": complete and not self.pc_fixed_reception() and history_save == 'saved'}
            if semantic:
                result['context'] = returned_context
                result['review_required'] = not (semantic_review and reply.startswith('applied:'))
                if args['field'] in self.candidate_provenance(snapshot):
                    result['candidate_provenance'] = self.candidate_provenance(snapshot)[args['field']]
            if reply == "error:purpose-context":
                result["reason"] = "既存の用件を残すため追加条件はappend、明示された訂正はその根拠を含めてsetしてください。"
            elif (not semantic and reply == "error:evidence" and args["field"] in {"name", "purpose"} and
                  args["operation"] in {"set", "append"} and args["value"] not in quote):
                # Rust remains the authority: this hint describes the observed
                # mismatch, not a replacement for its evidence decision.
                result["reason"] = "候補を言い換えず、発信者の根拠に含まれる文字どおりの部分を使ってください。"
                if (args["field"] == "purpose" and args["operation"] == "append" and
                        snapshot["fields"]["purpose"]["state"] == "missing"):
                    result["reason"] += "未取得の用件はまずsetしてください。"
            elif (reply == "error:not-pending" and args["field"] == "purpose" and
                  args["operation"] == "append" and snapshot["fields"]["purpose"]["state"] == "missing"):
                result["reason"] = "未取得の用件はまずsetし、追加条件をappendしてください。"
            return result
        ai.ai.reception_fragment = fragment
        ai.ai.reception_proposal = propose
        ai.ai.reception_complete_hook = lambda: self.request_reception_finish(ai)
        if hasattr(ai, "reconnect_context"):
            ai.reconnect_context = self.reconnect_context_text
        def proxy_proposal(args):
            with self.lock:
                call = self.call
                if (not call or call.get("ai") is not ai or self.state != "mock-ai" or
                        self.browser_owner() != "ai" or self.cancel.is_set() or not ai.active or
                        ai.ai._audio_gated or self.reception_identity != identity):
                    return {"status": "rejected", "reason": "AI segment retired"}
                revision = args["revision"]
                reply = lab.send_control(control_port, f"RPROXYAPPLY {identity} {revision} {args['action']}")
                if args["action"] == "say" and reply == "proxy:waiting":
                    # An interpretation is not proof that old Live audio has
                    # drained. Do not forward the text or release the gate.
                    return {"status": "accepted", "state": "waiting-for-audio-recovery"}
                expected = {"say": "proxy:ready", "hold": "proxy:holding", "clarify": "proxy:clarify"}[args["action"]]
                if reply != expected:
                    return {"status": "rejected", "reason": "stale or unavailable"}
                if args["action"] != "say":
                    return {"status": "accepted", "state": args["action"]}
                dispatching = False
                reflected = getattr(ai, 'reflection', None)
                control = lambda command: lab.send_control(control_port, command.split(' ', 1)[0] + ' ' + identity + ' ' + command.split(' ', 1)[1])
                recovering = reflected is not None
                context = ai.ai.visible_transcript_view()['fragments'] if recovering else []
                private_context = list(self._proxy_private_context) if recovering else []
                def review(rev, candidate_id, text_version, intent, candidate_text, transcript):
                    if not self.proxy_slots.acquire(blocking=False):
                        return 'discard'
                    try:
                        request = voice_ai.private_audio_review_request(ai.ai.private_response_model, rev, candidate_id,
                            text_version, intent, candidate_text, transcript, private_context)
                        response = ai.ai._private_response_create(request)
                        return voice_ai.private_audio_review_result(response, rev, candidate_id, text_version)
                    finally:
                        self.proxy_slots.release()
                try:
                    if recovering:
                        reflected.begin(revision, args['speech'], context, control, review,
                                        ai.ai.record_written_proxy if ai.ai.review_private_audio else None)
                    with ai.ai._transcript_lock:
                        if ai.ai._audio_gated or ai.ai.state != "active":
                            raise ValueError("AI segment retired")
                        if lab.send_control(control_port, f"RPROXYDISPATCH {identity} {revision}") != "proxy:dispatching":
                            raise ValueError("private proxy dispatch rejected")
                        dispatching = True
                        if ai.ai.review_private_audio:
                            ai.ai.private_output_pending = True
                        ai.ai.send({"type": "session.commentary.append", "event_id": "proxy_" + uuid.uuid4().hex,
                                     "delegation_id": None, "content": voice_ai.proxy_speech_request(args["speech"])})
                        if reflected is not None:
                            # Mark after the Live send returns: earlier reflected
                            # PCM cannot count as a post-request observation.
                            reflected.mark_dispatch(revision)
                        released = lab.send_control(control_port, f"RPROXYRELEASE {identity} {revision}")
                        if released != ('proxy:reviewing' if recovering else 'proxy:requested'):
                            raise ValueError("private proxy release unconfirmed")
                    if recovering:
                        reflected.activate(revision)
                except Exception:
                    if recovering:
                        reflected.cancel()
                    if dispatching:
                        # A failed send/release may still have reached its peer.
                        # Re-hold the Rust queue rather than treating it as an
                        # unsent instruction or silently reopening playback.
                        try:
                            held = lab.send_control(control_port, f"RPROXYHOLD {identity} {revision}")
                            if not held.startswith("proxy:uncertain:"):
                                self.cancel.set()
                        except Exception:
                            self.cancel.set()  # Stop this call when the gate cannot be confirmed.
                    return {"status": "rejected", "reason": "delivery unconfirmed"}
                self.proxy_busy = recovering
                return {"status": "accepted", "state": "recovery-review" if recovering else "speech-requested"}
        ai.ai.private_proxy_proposal = proxy_proposal
        release = getattr(ai, "release_dialogue_observation", None)
        if callable(release):
            release()

    def request_reception_finish(self, peer):
        """Only a delivered successful receipt may request an announcement."""
        with self.lock:
            call = self.call
            if call and call.get('ai') is peer and self.proxy_busy:
                state = self.proxy_status(call, peer)
                if state['state'] in {'not-sent', 'media-sent'}:
                    self.proxy_busy = False
            if (not call or call["ai"] is not peer or getattr(self, "proxy_busy", False) or not self.reception_snapshot or
                    (not self.pc_fixed_reception() and self.history_save != "saved") or
                    not self.reception_ready(call['control_port'])):
                return
            # A repeated receipt for unchanged caller input and fields must not
            # request another closing, even if the first announcement was
            # unconfirmed. A new caller turn may supersede it.
            observation = peer.completion_observation()
            caller_sequence = max((event[1] for event in observation["timeline"] if event[0] == "caller"), default=0)
            attempt = (self.reception_identity, copy.deepcopy(self.reception_snapshot["fields"]), caller_sequence)
            if self.reception_finish_attempt == attempt:
                return
            self.reception_finish_attempt = attempt
            self.reception_finish_serial += 1
            self.reception_finish_request = {"serial": self.reception_finish_serial, "call": call,
                "fields": attempt[1], "transcript_count": peer.ai.transcript_count}
            self.reception_closing = "pending"
            if self.reception_finish_thread and self.reception_finish_thread.is_alive():
                return
            self.reception_finish_thread = threading.Thread(target=self._finish_reception_worker, daemon=True)
            self.reception_finish_thread.start()

    def _no_response_worker(self, call):
        peer = call['ai']
        watch = NoResponseWatch(peer.completion_observation())

        def delivered(text, events, observation):
            # A requested instruction or its text alone is not an announcement.
            if not text or time.monotonic() - observation['last_output_send'] < 0.8:
                return False
            interval = peer.text_output_context(text, events)
            if not interval:
                return False
            first, last = interval['output_first'], interval['output_last']
            if not any(e[0] == 'audio' and first <= e[1] <= last and len(e) > 3 and e[3] for e in events):
                return False
            before, after = interval['delivery_before'], observation['delivery']
            if before.get('kind') == 'external-pcm' or after.get('kind') == 'external-pcm':
                if not (before.get('healthy') and after.get('healthy') and
                        before.get('discard') == after.get('discard') and
                        after.get('output_forwarded', 0) > before.get('output_forwarded', 0)):
                    return False
            try:
                return lab.send_control(call['control_port'], f'ROUTPUT {self.reception_identity} {first} {last}') == 'output:sent'
            except OSError:
                return False

        while not self.cancel.wait(0.1):
            if not self.action_lock.acquire(blocking=False):
                continue
            finish = False
            try:
                # Match the existing proposal lock order; handoff/cancel and
                # the final input check cannot race the local gate.
                with peer.ai._pending_lock:
                    busy = bool(peer.ai._pending_reception or any(s['response'] is not None for s in peer.ai.delegations.values()))
                    with self.lock, peer.lock:
                        if (self.call is not call or self.cancel.is_set() or self.state not in {'greeting', 'mock-ai'} or
                                call['endpoint']['owner'] != 'ai' or call['endpoint']['ended'] or
                                call['endpoint']['media_lost'] or not peer.active):
                            return
                        observation = peer.completion_observation()
                        busy = busy or getattr(self, "proxy_busy", False) or self.reception_finish_request is not None or self.history_save == 'failed'
                        action = watch.observe(time.monotonic(), observation, busy, delivered)
                        if action in {'prompt', 'ending'}:
                            content = ('相手の応答を確認できません。もしもし、お聞こえでしょうか、と短く一度だけ呼びかけてください。'
                                       if action == 'prompt' else
                                       '応答を確認できないため失礼します、と短く案内してください。受付完了とは言わないでください。')
                            try:
                                peer.ai.send({'type': 'session.commentary.append', 'event_id': 'no_response_' + uuid.uuid4().hex,
                                              'delegation_id': None, 'content': content})
                                watch.requested(action, time.monotonic(), observation)
                            except Exception:
                                if action == 'prompt': watch.prompt = 'unconfirmed'
                                else: watch.ending = 'unconfirmed'
                                watch.state, action = 'finish', 'finish'
                        self.no_response = watch.snapshot()
                        if action == 'finish' and not self.cancel.is_set():
                            peer.gate()
                            finish = True
                if finish:
                    self.request_finish('no-response', 'no-response-worker')
                    return
            finally:
                self._release_action_lock()

    def _finish_pc_reception_worker(self):
        """End only after the bound browser reports the fixed clip rendered."""
        while True:
            with self.lock:
                request = self.reception_finish_request
                if request is None:
                    self.reception_finish_thread = None
                    return
            call, peer = request["call"], request["call"]["ai"]
            caller, token = self.local_caller, None
            outcome, announced, played_at = "unconfirmed", False, None
            deadline = time.monotonic() + 20
            initial = peer.completion_observation()
            try:
                while time.monotonic() < deadline:
                    with self.lock:
                        valid_request = (self.reception_finish_request is request and self.call is call and
                            self.state in {"greeting", "mock-ai"} and self.reception_snapshot and
                            self.reception_snapshot["fields"] == request["fields"] and
                            call["endpoint"]["owner"] == "ai" and not call["endpoint"]["ended"] and
                            not call["endpoint"]["media_lost"] and caller is self.local_caller)
                    observation = peer.completion_observation()
                    if (not valid_request or not observation["active"] or
                            observation["input_speech_epoch"] != initial["input_speech_epoch"] or
                            any(item[0] == "caller" and item[1] > request["transcript_count"]
                                for item in observation["timeline"])):
                        outcome = "interrupted"
                        break
                    if token is None:
                        if observation["last_input_speech"] and time.monotonic() - observation["last_input_speech"] < 0.4:
                            time.sleep(0.05)
                            continue
                        if not self.reception_ready(call["control_port"]):
                            outcome = "interrupted"
                            break
                        token = caller.request_fixed_closing()
                    state = caller.fixed_closing_state(token)
                    if state in {"interrupted", "failed", None}:
                        outcome = "interrupted" if state == "interrupted" else "unconfirmed"
                        break
                    if state in {"playing", "played"} and not announced:
                        # Existing Live context is notified only after the
                        # browser has muted old output and started the clip.
                        peer.ai.send({"type": "session.commentary.append",
                            "event_id": "reception_end_" + uuid.uuid4().hex,
                            "delegation_id": None,
                            "content": "アプリの固定音声で短く締めています。発話を重ねず、追加の用件があれば聞いてください。"})
                        announced = True
                        with self.lock:
                            if self.reception_finish_request is request:
                                self.reception_closing = "announcing"
                    if state == "played":
                        if played_at is None:
                            played_at = time.monotonic()
                        # Allow already-captured browser frames to reach the
                        # ordinary speech guard before retiring the call.
                        if time.monotonic() - played_at >= 0.5 and self.action_lock.acquire(blocking=False):
                            try:
                                self.poll_events()
                                with self.lock, peer.lock:
                                    latest = peer.completion_observation()
                                    delivery = latest["delivery"]
                                    valid = (self.reception_finish_request is request and self.call is call and
                                        self.state in {"greeting", "mock-ai"} and self.reception_snapshot and
                                        self.reception_snapshot["fields"] == request["fields"] and
                                        call["endpoint"]["owner"] == "ai" and not call["endpoint"]["ended"] and
                                        not call["endpoint"]["media_lost"] and latest["active"] and
                                        caller.fixed_closing_state(token) == "played" and
                                        delivery.get("kind") == "external-pcm" and delivery.get("healthy") and
                                        delivery.get("discard") == initial["delivery"].get("discard") and
                                        latest["input_speech_epoch"] == initial["input_speech_epoch"] and
                                        self.reception_ready(call["control_port"]) and
                                        not any(item[0] == "caller" and item[1] > request["transcript_count"]
                                                for item in latest["timeline"]))
                                    if valid:
                                        peer.gate()
                                        self.reception_closing = "announcement-sent"
                                        if getattr(caller,"phone_closing_ack",False):
                                            self.phone_finish_receipt = (self.call_record_id,self.generation,token)
                                if valid:
                                    self.request_finish("reception-complete", "reception-worker")
                                    outcome = "ended" if self.ending == "reception-complete" else "unconfirmed"
                                    break
                            finally:
                                self._release_action_lock()
                    time.sleep(0.05)
            except (OSError, ValueError, RuntimeError):
                outcome = "unconfirmed"
            finally:
                if token is not None:
                    if outcome != "ended":
                        caller.cancel_fixed_closing(token)
                    until = time.monotonic() + 1
                    while not caller.clear_fixed_closing(token) and time.monotonic() < until:
                        time.sleep(0.01)
            with self.lock:
                if self.reception_finish_request is request:
                    self.reception_finish_request = None
                    self.reception_closing = outcome
                    self.reception_finish_thread = None
                    return

    def _finish_reception_worker(self):
        if self.pc_fixed_reception():
            self._finish_pc_reception_worker()
            return
        while True:
            with self.lock:
                request = self.reception_finish_request
                if request is None:
                    self.reception_finish_thread = None
                    return
            call, serial = request["call"], request["serial"]
            peer = call["ai"]
            deadline = time.monotonic() + 12
            sent = None
            outcome = "unconfirmed"
            while time.monotonic() < deadline:
                with self.lock:
                    current = self.reception_finish_request
                    if current is not request:
                        outcome = "superseded"
                        break
                    if (self.call is not call or self.state not in {"greeting", "mock-ai"} or self.history_save != "saved" or
                            not self.reception_snapshot or self.reception_snapshot["fields"] != request["fields"] or
                            call["endpoint"]["owner"] != "ai" or call["endpoint"]["ended"] or
                            call["endpoint"]["media_lost"]):
                        outcome = "interrupted"
                        break
                observation = peer.completion_observation()
                if not observation["active"]:
                    outcome = "interrupted"
                    break
                if any(item[0] == "caller" and item[1] > request["transcript_count"] for item in observation["timeline"]):
                    outcome = "interrupted"
                    break
                if sent is None:
                    if observation["last_input_speech"] and time.monotonic() - observation["last_input_speech"] < 0.4:
                        time.sleep(0.05)
                        continue
                    if not self.reception_ready(call['control_port']):
                        outcome = "interrupted"
                        break
                    sent = observation
                    try:
                        peer.ai.send({"type": "session.commentary.append", "event_id": "reception_end_" + uuid.uuid4().hex,
                                      "delegation_id": None, "content": "受付を承りました。お電話ありがとうございました。と短く案内してください。"})
                    except Exception:
                        outcome = "unconfirmed"
                        break
                    with self.lock:
                        if self.reception_finish_request is request:
                            self.reception_closing = "announcing"
                else:
                    if observation["input_speech_epoch"] != sent["input_speech_epoch"]:
                        outcome = "interrupted"
                        break
                    events = [item for item in observation["timeline"] if
                              (item[0] == "assistant" and item[1] > request["transcript_count"]) or
                              (item[0] == "audio" and item[1] > sent["output_sequence"])]
                    text = "".join(item[2] for item in events if item[0] == "assistant")
                    interval = peer.text_output_context(text, events)
                    if ("承りました" in text and "ありがとう" in text and interval is not None and
                            time.monotonic() - observation["last_output_send"] >= 1.2):
                        first, last = interval["output_first"], interval["output_last"]
                        try:
                            output = lab.send_control(call["control_port"], f"ROUTPUT {self.reception_identity} {first} {last}")
                        except OSError:
                            break
                        if output.startswith("output:discarded:"):
                            break
                        before, after = sent["delivery"], observation["delivery"]
                        delivery_ok = (before.get("kind") != "external-pcm" and after.get("kind") != "external-pcm") or (
                            before.get("healthy") and after.get("healthy") and before.get("discard") == after.get("discard") and
                            after.get("output_forwarded", 0) > before.get("output_forwarded", 0))
                        if output == "output:sent" and delivery_ok and self.action_lock.acquire(blocking=False):
                            try:
                                self.poll_events()
                                with self.lock, peer.lock:
                                    latest = peer.completion_observation()
                                    latest_delivery = latest["delivery"]
                                    final_delivery_ok = (latest_delivery.get("kind") != "external-pcm" or
                                        (latest_delivery.get("healthy") and
                                         latest_delivery.get("discard") == before.get("discard") and
                                         latest_delivery.get("output_forwarded", 0) > before.get("output_forwarded", 0)))
                                    valid = (self.reception_finish_request is request and self.call is call and
                                             self.state in {"greeting", "mock-ai"} and self.history_save == "saved" and
                                             self.reception_snapshot and self.reception_snapshot["fields"] == request["fields"] and
                                             call["endpoint"]["owner"] == "ai" and not call["endpoint"]["ended"] and
                                             not call["endpoint"]["media_lost"] and latest["active"] and
                                             final_delivery_ok and
                                              latest["input_speech_epoch"] == sent["input_speech_epoch"] and
                                              latest["output_sequence"] == last and
                                              self.reception_ready(call['control_port']) and
                                              not any(item[0] == "caller" and item[1] > request["transcript_count"]
                                                     for item in latest["timeline"]))
                                    if valid:
                                        # Gate under the same lock as the last input check;
                                        # finish retains its target-channel and freeze checks.
                                        peer.gate()
                                        self.reception_closing = "announcement-sent"
                                if valid:
                                    self.request_finish("reception-complete", 'reception-worker')
                                    outcome = "ended" if self.ending == "reception-complete" else "unconfirmed"
                                    break
                            finally:
                                self._release_action_lock()
                time.sleep(0.05)
            with self.lock:
                if self.reception_finish_request is request:
                    self.reception_finish_request = None
                    self.reception_closing = outcome
                    self.reception_finish_thread = None
                    return
                # A newer successful save superseded the request; reuse this
                # one bounded worker rather than spawning one per tool call.

    def before_ai_gate(self, call):
        lab.check(lab.send_control(call["control_port"], "RFREEZE " + self.reception_identity) == "reception:frozen",
                  "reception freeze failed")
        self._proxy_private_context.clear()

    def _media_queues(self, call):
        peer = call.get('ai') if call else (self.resources or {}).get('ai')
        caller = self.local_caller
        return (peer.media_queue_snapshot() if peer else None,
                caller.external_queue_snapshot() if caller and caller.source == 'external-pcm' else None)

    def reconnect_context_text(self):
        """The reception's fields as text for a replacement Live session."""
        snapshot = self.reception_snapshot
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get("fields"), dict):
            return ""
        states = {"confirmed": "相手が確認済み", "pending": "相手の確認待ち", "missing": "まだ聞いていない",
                  "refused": "相手が辞退"}
        parts = []
        for field, label in (("name", "氏名"), ("purpose", "用件"), ("callback", "折り返し")):
            item = snapshot["fields"].get(field)
            if not isinstance(item, dict):
                continue
            value = item.get("value") if isinstance(item.get("value"), str) else ""
            parts.append(f"{label}: {value or '（なし）'}（{states.get(item.get('state'), 'その他')}）")
        return ("受付で記録済みの内容（もう一度聞き直さないこと）: " + "、".join(parts)) if parts else ""

    def note_media_failure(self, source, code, error=None):
        event = md.fault(source, code, error)
        event['live_queue'], event['external_queue'] = self._media_queues(self.call)
        with self.media_diagnostic_lock:
            # There is only one call; retain the earliest observation, not an
            # unbounded event log or later errors caused by teardown.
            if not self.media_faults or event['monotonic_ns'] < self.media_faults[0]['monotonic_ns']:
                self.media_faults[:] = [event]

    def note_media_monitor(self, call, telephony_reason):
        if telephony_reason == 'channel-ended':
            return  # A correlated Hangup is not itself evidence of a fault.
        peer = call['ai']
        if peer.first_route_fault:
            return  # Its gate records the actual earlier boundary and queue.
        failures = []
        if telephony_reason == 'media-fault': failures.append('ami-control-lost')
        if call['bridge'].poll() is not None: failures.append('relay-exited')
        if call['asterisk'].poll() is not None: failures.append('pbx-exited')
        if peer.route_error: failures.append('live-route')
        if failures:
            self.note_media_failure('media-monitor', failures[0] if len(failures) == 1 else 'multiple-observed')

    def note_finish_request(self, call, reason, source, trigger=None):
        reasons = {'media-fault', 'channel-ended', 'time-limit', 'test-stop', 'local-end', 'local-bye',
                   'mobile-channel-ended', 'reception-complete', 'no-response', 'handset'}
        triggers = {'incoming-timeout', 'elapsed-limit', 'usage-limit', 'media-fault', 'interrupted',
                    'incoming-fault', 'cleanup-unconfirmed'}
        with self.media_diagnostic_lock:
            if self.finish_request is None:
                self.finish_request = {**md.clock(), 'source': source,
                                       'reason': reason if reason in reasons else 'other',
                                       'trigger': trigger if trigger in triggers or trigger is None else 'other'}

    def _active_media_faults(self, events):
        caller = self.local_caller
        peer = (self.call or self.resources or {}).get('ai')
        gated_at = (getattr(caller, 'external_gated_at_ns', None) if caller else
                    getattr(peer, 'gated_at_ns', None))
        # The managed adapter belongs to the caller route when present.
        # Without it, use the actual Live gate. Keep unknown timestamps and
        # all peer/caller faults, which are recorded only on active routes.
        return [event for event in events if
                event.get('source') != 'managed-audio' or
                type(event.get('monotonic_ns')) is not int or
                type(gated_at) is not int or event['monotonic_ns'] <= gated_at]

    def media_fault_precedes_finish(self):
        """Only actual media retirement, not a request, excludes a fault."""
        with self.media_diagnostic_lock:
            request = copy.deepcopy(self.finish_request)
            events = list(self.media_faults)
        caller = self.local_caller
        caller_fault = getattr(caller, 'first_external_fault', None) if caller else None
        if caller_fault:
            events.append(caller_fault)
        peer = (self.call or self.resources or {}).get('ai')
        peer_fault = getattr(peer, 'first_route_fault', None) if peer else None
        if peer_fault:
            events.append(peer_fault)
        # A fault flag without its timestamp cannot prove it followed teardown.
        if ((self.managed_audio_failed and not any(e.get('source') == 'managed-audio' for e in events)) or
                (caller and getattr(caller, 'external_failed', False) and not caller_fault)):
            return True
        if request is None:
            return True
        # Caller/peer faults are recorded under their media locks only while
        # active. Managed observations are filtered against the actual PCM
        # or Live gate, so none can be dropped merely by request time.
        return bool(self._active_media_faults(events))

    RUNNER_FAILURES = frozenset({'incoming-fault', 'incoming-timeout', 'cleanup-unconfirmed', 'error'})

    def phone_fault_verdict(self):
        """Why this reception stopped: "fault", "user", "normal", or None while open."""
        with self.media_diagnostic_lock:
            request = copy.deepcopy(self.finish_request)
            faults = bool(self.media_faults) or self.runner_failed
        if request is None:
            caller = self.local_caller
            peer = (self.call or self.resources or {}).get('ai')
            faults = (faults or getattr(caller, 'first_external_fault', None) or
                      getattr(peer, 'first_route_fault', None))
            return "fault" if faults else None
        media = (request['reason'] == 'media-fault' or request['trigger'] == 'media-fault' or
                 self.media_fault_precedes_finish())
        # The person ended the conversation first: a later cleanup failure is
        # not a reason to hang up their call.
        if request['source'] == 'console-action' and not media:
            return "user"
        if self.runner_failed or media:
            return "fault"
        return "normal"

    def request_finish(self, reason, source, trigger=None):
        # The runner also reports a start that failed before any call existed.
        if source == 'incoming-runner' and trigger in self.RUNNER_FAILURES:
            self.runner_failed = True
        call = self.call
        if call:
            self.note_finish_request(call, reason, source, trigger)
            # Retire both routes before clearing the call binding or doing
            # slower Rust/channel cleanup. Active faults in the request/gate
            # window still win; retired routes cannot manufacture new faults.
            caller = self.local_caller
            if caller is not None:
                caller.gate_external()
            call['ai'].gate()
            if reason != 'media-fault' and self.media_fault_precedes_finish():
                reason = 'media-fault'
        self.finish(reason)

    def _prepare_media_diagnostic(self, call):
        live, external = self._media_queues(call)
        peer_fault = copy.deepcopy(call['ai'].first_route_fault)
        transport_fault = copy.deepcopy(getattr(call['ai'].transport, 'first_write_fault', None))
        caller = self.local_caller
        caller_fault = copy.deepcopy(caller.first_external_fault) if caller else None
        with self.media_diagnostic_lock:
            events = list(self.media_faults)
            if peer_fault: events.append(peer_fault)
            # Writer errors after AI handoff/finalization are not faults of an
            # already-retired route. Only use the earlier writer event when an
            # active-route gate actually observed that failure.
            if (transport_fault and peer_fault and
                    transport_fault['monotonic_ns'] <= peer_fault['monotonic_ns']):
                events.append(transport_fault)
            if caller_fault: events.append(caller_fault)
            events = self._active_media_faults(events)
            first = min(events, key=lambda item: item['monotonic_ns']) if events else None
            # Prefer the snapshot captured at the error boundary, before gate
            # clears a queue. Each snapshot has its own observation time.
            live = ((first or {}).get('live_queue') or (peer_fault or {}).get('live_queue') or live)
            external = ((first or {}).get('external_queue') or (caller_fault or {}).get('external_queue') or external)
            self.media_diagnostic = {'version': 1, 'connection_generation': self.transcript_generation,
                                     'first_error': first, 'end_request': copy.deepcopy(self.finish_request),
                                     'live_queue': live, 'external_queue': external}
            # Live errors the call went on after (a rejected backend continuation).
            survived = copy.deepcopy(getattr(getattr(call['ai'], 'ai', None), 'live_errors', None))
            if isinstance(survived, list) and md.valid_live_errors(survived):
                self.media_diagnostic['live_errors'] = survived
            # The call's one automatic Live reconnection, if it was attempted.
            recovery = copy.deepcopy(getattr(call['ai'], 'live_recovery', None))
            if md.valid_live_recovery(recovery):
                self.media_diagnostic['live_recovery'] = recovery

    def before_finish(self, call):
        if self.finish_request is None:
            self.note_finish_request(call, 'other', 'unknown')
        self._prepare_media_diagnostic(call)
        if self.conversation_started_at is not None and self.conversation_ended_at is None:
            self.conversation_ended_at = time.monotonic()
        try:
            self.before_ai_gate(call)
            self.reception_snapshot = self.read_reception(call["control_port"])
            self.reception_snapshot_kind = 'frozen'
            self.fields = dict(self.reception_snapshot["labels"])
        except (OSError, ValueError, KeyError, UnicodeError, AssertionError):
            # Preserve the last actual Rust snapshot, never invent a result.
            if self.reception_snapshot:
                self.reception_snapshot_kind = 'last-observed'
                self.fields = dict(self.reception_snapshot["labels"])

    def after_bridge_stopped(self, call):
        for line in call["relay_diagnostic"].splitlines():
            if line.startswith("RECEPTION "):
                try:
                    self.reception_snapshot = self.parse_reception(line[len("RECEPTION "):])
                    self.reception_snapshot_kind = 'terminal'
                    self.fields = dict(self.reception_snapshot["labels"])
                except (ValueError, KeyError, UnicodeError):
                    pass
        call["relay_diagnostic"] = "\n".join(line for line in call["relay_diagnostic"].splitlines()
                                              if not line.startswith("RECEPTION "))

    def before_terminal_summary(self, call):
        # The earlier 'saved' receipt can still describe an active call. Do not
        # let a newly visible terminal summary imply that it is already updated.
        self.history_save = 'saving'

    def after_finish(self, call):
        summary = self.summary
        diagnostic = getattr(self, 'media_diagnostic', None)
        if diagnostic is not None:
            summary['media_diagnostic'] = copy.deepcopy(diagnostic)
        reason = summary['end_reason']
        end_status = ('fault' if reason == 'media-fault' else
                      'unconfirmed' if reason == 'end-unconfirmed' or not summary['channel_observation']['ended'] else 'ended')
        record = {'call_record_id': call['call_record_id'], 'observed_at': datetime.now(timezone.utc).isoformat(),
                  'source': ('mock' if not self.live_mode else
                             'injected-test' if self.connector_kind == 'injected-test' else 'authorized-live-request'),
                  'end_reason': reason, 'end_status': end_status, 'snapshot': self.reception_snapshot_kind,
                  'fields': self.reception_snapshot['fields'] if self.reception_snapshot is not None else None}
        provenance = self.candidate_provenance(self.reception_snapshot)
        if provenance:
            record['candidate_provenance'] = provenance
        if diagnostic is not None:
            record['media_diagnostic'] = copy.deepcopy(diagnostic)
        if record['fields'] is not None:
            confirmations = {field: evidence for field, evidence in self.reception_confirmations.items()
                             if record['fields'][field]['state'] == 'confirmed' and
                             record['fields'][field]['revision'] == evidence['revision']}
            if confirmations:
                record['confirmations'] = copy.deepcopy(confirmations)
        try:
            self.history_store.save(record)
            self.history_save = 'saved'
        except (OSError, ValueError, TypeError, UnicodeError):
            self.history_save = 'failed'
        archive = getattr(self, 'transcript_archive', None)
        if archive is not None:
            peer = call['ai']
            stopped = not peer.receiver.is_alive() and (peer.finalizer is None or not peer.finalizer.is_alive())
            same_call = (archive.call_record_id == call['call_record_id'] and
                         archive.generation == self.transcript_generation and
                         getattr(peer.ai, 'transcript_archive', None) is archive)
            observation = summary.get('delegation_observation') if same_call else None
            archive.finish(stopped, peer.ai.transcript_count, observation)

    def reception(self, scenario):
        raise ValueError("incoming受付は模擬backend提案のみ。手動SETは使えません")

    def result_interpretation(self):
        return "実Asteriskイベント/媒体の単回受入。loopback検査は実HGW/Mobile/HFP/SCO/実AI/聴取の証明ではありません。"

    def restart_caller(self, call):
        pass  # An external caller isn't a synthetic RTP source owned by us.

    def human_observation_note(self):
        return "共通の人側端点の双方向媒体処理を観測。実ヘッドセット・人の聴取は未確認。"

    def response_owner_changed(self, call, owner):
        call["endpoint"]["owner"] = owner

    def control(self, call, command):
        archive = getattr(self, 'transcript_archive', None)
        handoff = (command == 'HANDOFF' and archive is not None and
                   call.get('call_record_id') == archive.call_record_id)
        if handoff:
            # An unacknowledged switch may still have taken effect; retain the
            # conservative boundary even if the control request fails.
            archive.handoff_started()
        result = lab.send_control(call["control_port"], command + " " + call["endpoint"]["audio_uuid"])
        if handoff and result == 'route:human':
            archive.handoff_confirmed()
        return result

    def resource_control(self, command):
        return lab.send_control(self.resources["control_port"], command + " " + self.endpoint["audio_uuid"])

    def local_end_reason(self):
        return "local-end"

    def configure(self, directory, audio_port, manager_port, sip_profile=...):
        if self.technology == "PJSIP":
            profile = self.sip_profile if sip_profile is ... else sip_profile
            self.sip_bind_address = profile.network()[2] if profile is not None else "127.0.0.1"
            if profile is not None and profile.sip_port is not None:
                self.sip_port = profile.sip_port
            else:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.bind((self.sip_bind_address, 0))
                    self.sip_port = sock.getsockname()[1]
            rtp_port = (profile.rtp_port if profile is not None and profile.rtp_port is not None else
                        20000 + (lab.reserve_port(socket.SOCK_DGRAM) % 18000) * 2)
            lab.config(directory, self.sip_port, rtp_port, audio_port)
            path = directory / "etc/pjsip.conf"
            path.write_text(path.read_text().replace("context=poc\n", f"context={self.context}\n"))
            if profile is not None:
                from sip_registration import append_registration, configure_network
                configure_network(directory, self.sip_port, profile)
                append_registration(directory, profile)
                if self.fixed_line is not None and self.fixed_line.handset is not None:
                    from fixed_line import append_handset
                    append_handset(directory, self.fixed_line.handset, profile)
        else:
            lab.config(directory, 19000, 21000, audio_port)
        modules = ["pbx_config", "func_strings", "func_channel", "func_uuid", "app_userevent",
                   "res_audiosocket", "app_audiosocket", "bridge_simple"]
        if self.technology == "PJSIP": modules.append("func_global")
        if self.local_caller_enabled:
            # The private fixed caller must be able to wait without sending PCM.
            # AudioSocket's application ends an idle leg after two seconds;
            # the channel driver keeps this synthetic Local bridge open instead.
            modules.extend(("app_dial", "chan_audiosocket"))
        module_path = directory / "etc/modules.conf"
        existing = module_path.read_text() if self.technology == "PJSIP" else "[modules]\nautoload=no\nnoload=chan_mobile.so\n"
        module_path.write_text(existing + "".join(f"load={m}.so\n" for m in modules if f"load={m}.so\n" not in existing))
        self.operator_secret, self.fixture_secret = secrets.token_hex(24), secrets.token_hex(24)
        # Calling the house phone needs Originate; nothing else does.
        manager_write = "call,originate" if self.handset_available() else "call"
        manager = f"""[general]
enabled=yes
webenabled=no
bindaddr=127.0.0.1
port={manager_port}
displayconnects=no
[receiver]
secret={self.operator_secret}
read=call,user,system
write={manager_write}
deny=0.0.0.0/0.0.0.0
permit=127.0.0.1/255.255.255.255
"""
        if self.technology == "Local":
            manager += f"""[local-fixture]
secret={self.fixture_secret}
read=call,user
write=originate,call,user
deny=0.0.0.0/0.0.0.0
permit=127.0.0.1/255.255.255.255
"""
        (directory / "etc/manager.conf").write_text(manager)
        (directory / "etc/manager.conf").chmod(0o600)
        fixed = self.fixed_line
        contexts = admission_dialplan(audio_port, self.call_record_id, self.generation, self.context,
                                      **({"ring_seconds": fixed.ring_seconds, "aliases": fixed.aliases}
                                         if fixed is not None else {}))
        if self.local_caller_enabled:
            application = f"AudioSocket(${{DENWAMATE_AUDIO_UUID}},127.0.0.1:{audio_port})"
            channel = f"Dial(AudioSocket/127.0.0.1:{audio_port}/${{DENWAMATE_AUDIO_UUID}})"
            lab.check(contexts.count(application) == 1, "private Local audio application missing")
            contexts = contexts.replace(application, channel, 1)
        if self.technology == "Local":
            contexts += "[unrelated-local]\n exten => s,1,Answer()\n same => n,Wait(90)\n same => n,Hangup()\n"
        if self.handset_available():
            from fixed_line import handset_dialplan
            contexts += handset_dialplan(self.call_record_id)
        (directory / "etc/extensions.conf").write_text(contexts)
        if self.mobile_profile is not None:
            files = self.mobile_profile.incoming_files(audio_port, self.call_record_id, self.generation)
            for name in ("chan_mobile.conf", "extensions.conf"):
                (directory / "etc" / name).write_text(files[name])
            from mobile_profile import prepare_private_module_directory
            self.mobile_module_prepared = prepare_private_module_directory(directory)

    def start_call(self, scenario="speech"):
        if self.started_once:
            raise ValueError("one incoming session per receiver; prepare a fresh receiver")
        self.started_once = True
        sip_profile = self.sip_profile  # A later setting change belongs to a different session.
        self.scenario, self.summary, self.state = scenario, None, "starting"
        directory = Path(tempfile.mkdtemp(prefix="incoming-", dir=self.workspace))
        processes = self.pending_processes = []
        ai, bridge, log, pbx, reserved = None, None, None, None, None
        self.resources = {"directory": directory}
        try:
            # Reserve the actual UDP endpoint, but do not contact a billable
            # connector until a matching channel and its media are admitted.
            if self.live_mode:
                reserved = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                reserved.bind(("127.0.0.1", 0))
            ai, bridge, audio_port, control_port = self.prepare_media(
                directory, scenario, processes, "pending", reserved.getsockname()[1] if reserved else None)
            self.resources.update(ai=ai, bridge=bridge, audio_port=audio_port, control_port=control_port)
            if ai:
                self.setup_reception(ai, control_port)
            manager_port = lab.reserve_port(socket.SOCK_STREAM)
            self.manager_port = manager_port
            self.configure(directory, audio_port, manager_port, sip_profile)
            log_path = directory / "asterisk.log"
            log = log_path.open("w")
            pbx = lab.start_asterisk(directory, log)
            processes.append(pbx)
            self.resources.update(asterisk=pbx, log=log)
            lab.wait_for(lambda: self.cancel.is_set() or pbx.poll() is not None or
                         "Asterisk Ready." in log_path.read_text(errors="replace"), 15, "private incoming PBX startup timed out")
            if self.cancel.is_set(): raise InterruptedError("incoming wait cancelled")
            lab.check(pbx.poll() is None, "private incoming PBX exited")
            verify_owned_manager(pbx.pid, manager_port)
            if self.technology == "PJSIP":
                from sip_registration import require_owned_udp
                require_owned_udp(pbx.pid, self.sip_bind_address, self.sip_port)
            self.ami = AMI(manager_port, "receiver", self.operator_secret)
            if self.technology == "PJSIP":
                response = self.ami.action("Setvar", Variable="GLOBAL(DENWAMATE_RECEIVER_READY)", Value=self.call_record_id)
                lab.check(response.get("Response") == "Success", "incoming AMI readiness was not acknowledged")
            self.ready.set()
            self.state = "waiting-incoming"
            fixed = self.fixed_line
            if fixed is not None:
                # Wait for any number of calls the person answers first; only
                # an answered call (or the end of this cycle) ends the wait.
                fixed.begin()
                deadline = time.monotonic() + fixed.cycle_seconds
            else:
                deadline = time.monotonic() + self.wait_seconds
            if self.local_caller_enabled:
                from local_caller import LocalCaller
                self.local_caller = LocalCaller(self, source=self.caller_source)
                self.resources["local_caller"] = self.local_caller
                self.local_caller.originate()
            while self.endpoint is None:
                if self.cancel.is_set(): raise InterruptedError("incoming wait cancelled")
                if self.local_caller and self.local_caller.error: raise OSError("private Local caller failed")
                if self.ami.fault: raise OSError("private incoming AMI failed")
                if time.monotonic() >= deadline: raise TimeoutError("no correlated incoming channel")
                if fixed is not None:
                    fixed.check()
                for event in self.ami.drain():
                    if event.get("Event") == "Registry":
                        if fixed is not None:
                            fixed.registry(event)
                    elif event.get("Event") == "Hangup":
                        self.recent_ends.append(event.get("Uniqueid"))
                        ended = fixed.hangup(event.get("Uniqueid")) if fixed is not None else None
                        if ended == "person-answered":
                            self.event("本人が応答", "AIが出る前に呼び出しが終わりました。AIは応答していません。")
                        elif ended == "ended-at-answer":
                            self.event("応答直後に終了", "DenwaMateが出た直後に回線側で通話が終わりました。AIは応答していません。")
                    elif event.get("UserEvent") == "DenwaMateRinging":
                        if fixed is not None:
                            fixed.ring(event, self.call_record_id)
                    elif event.get("UserEvent") == "DenwaMateIncoming":
                        if fixed is not None:
                            fixed.answering(event)
                        candidate = self.identify(event)
                        if candidate is not None:
                            with self.lock:
                                self.endpoint = candidate
                            break
                        self.rejected_events += 1
                # Fixed-line standby lasts for hours: wake less often.
                self.cancel.wait(0.05 if fixed is not None else 0.01)
            endpoint = self.endpoint
            if fixed is not None:
                # The answered call has its own bounded media admission.
                fixed.found()
                deadline = time.monotonic() + FIXED_LINE_MEDIA_WAIT_SECONDS
            lab.check(lab.send_control(control_port, "EXPECT_UUID " + endpoint["audio_uuid"]) == "expected:identity",
                      "audio identity binding failed")
            while True:
                self.poll_events()
                if self.cancel.is_set(): raise InterruptedError("incoming media wait cancelled")
                if endpoint["ended"] or self.ami.fault: raise OSError("incoming channel ended before media admission")
                if time.monotonic() >= deadline: raise TimeoutError("correlated AudioSocket did not arrive")
                media = self.media()
                if media["uuid_verified"] == "true": break
                self.cancel.wait(0.01)
            lab.check(self.channel_matches(endpoint), "incoming channel identity changed before admission")
            if self.local_caller:
                while not self.local_caller.connected.is_set():
                    if self.cancel.is_set(): raise InterruptedError("caller admission cancelled")
                    if self.local_caller.error: raise OSError("private caller media failed")
                    if time.monotonic() >= deadline: raise TimeoutError("private caller media not connected")
                    self.cancel.wait(0.01)
                if self.caller_source == "external-pcm":
                    while not self.local_caller.external_ready.is_set():
                        if self.cancel.is_set(): raise InterruptedError("external caller wait cancelled")
                        if self.local_caller.external_failed: raise OSError("external caller disconnected")
                        if time.monotonic() >= deadline: raise TimeoutError("external caller not connected")
                        self.cancel.wait(0.01)
                    if self.local_caller.external_failed:
                        raise OSError("external caller disconnected")
            if reserved:
                ai = self.make_peer(scenario, self.transport_mode(), sock=reserved)
                reserved = None  # The peer now owns this socket.
                self.resources["ai"] = ai
                self.setup_reception(ai, control_port)
            # The primary session and its one optional sideband attachment
            # have separate bounded startup phases. The enclosing media and
            # cleanup deadlines still bound the complete trial.
            def startup_abandoned():
                self.poll_events()
                caller = self.local_caller
                return bool(self.cancel.is_set() or endpoint["ended"] or self.ami.fault or
                            (caller and (caller.error or caller.external_failed or caller.remote_ended)))
            startup_ready = wait_for_peer_startup(ai, abandoned=startup_abandoned)
            if not startup_ready and ai.route_error is None:
                if self.cancel.is_set(): raise InterruptedError("incoming startup cancelled")
                if endpoint["ended"] or self.ami.fault: raise OSError("incoming channel ended during AI startup")
            if startup_ready and (ai.route_error or ai.ai.state != "active"):
                ai.ai.startup_diagnostic.fail(code="unknown")
            if not startup_ready or ai.route_error or ai.ai.state != "active":
                raise RuntimeError("incoming AI media not ready")
            # Do not release captured media into the bounded 500 ms startup
            # queue before session.started. Recheck the same target after the
            # potentially slow connector/startup, not just before it.
            self.poll_events()
            if self.cancel.is_set(): raise InterruptedError("incoming startup cancelled")
            if endpoint["ended"] or self.ami.fault: raise OSError("incoming channel ended during AI startup")
            lab.check(self.channel_matches(endpoint), "incoming channel identity changed during AI startup")
            lab.check(lab.send_control(control_port, "AUTHORIZE " + endpoint["audio_uuid"]) == "authorized:identity",
                      "channel/media identity authorization failed")
            if getattr(ai, 'reflection_selected', False):
                lab.check(ai.reflection is not None and not ai.reflection.stopped.is_set(), 'reflected Live route unavailable')
                lab.check(lab.send_control(control_port, 'RPROXYREFLECT ' + self.reception_identity) == 'proxy:reflected',
                          'reflected Live route binding failed')
            elif ai.ai.review_private_proposals and not ai.ai.review_private_audio:
                lab.check(lab.send_control(control_port, 'RPROXYDIRECT ' + self.reception_identity) == 'proxy:direct',
                          'private proxy route binding failed')
            with self.lock:
                self.call = {**self.resources, "caller": None, "incoming": True, "endpoint": endpoint,
                             "call_record_id": self.call_record_id, "mock_transport": self.transport_mode(),
                             "scenario": scenario, "since": time.monotonic(), "observation": {},
                             "call_id": endpoint.get("sip_call_id")}
                self.conversation_started_at = self.call["since"]
                if self.conversation_seconds is not None:
                    # The incoming runner controls the exact media deadline. This
                    # independent watchdog must not preempt that deadline.
                    self.call["time_limit"] = self.conversation_seconds + 5
                elif self.unlimited_conversation:
                    self.call["time_limit"] = None
                self.transcript_admitted = True
                self.state = "greeting"
            self.event("着信受入", f"実Asterisk {endpoint['technology']} channelと音声UUIDを照合。HFP/携帯網は未確認。")
            threading.Thread(target=self.monitor, args=(self.call,), daemon=True).start()
            if self.live_greeting:
                threading.Thread(target=self._no_response_worker, args=(self.call,), daemon=True).start()
        except BaseException:
            if ai: ai.gate()
            self.state = "ended" if self.cancel.is_set() else "fault"
            self.ending = "test-stop" if self.cancel.is_set() else "incoming-unconfirmed"
            raise
        finally:
            if reserved:
                reserved.close()
            self.pending_processes = []

    # ----- Fixed line: never hang up on an AI error; hand over to the house phone -----
    # The AI may end the call only after its closing words; the person may end it
    # with "電話を切る"; otherwise the call is kept (AI stopped) until the caller
    # hangs up. "受話器に回す" rings the house phone from the second extension and
    # bridges it inside the private PBX: nothing more reaches the AI or the text.
    FIXED_LINE_HANGUP_REASONS = frozenset({"reception-complete", "no-response", "channel-ended",
                                           "mobile-channel-ended"})

    def handset_available(self):
        fixed = getattr(self, "fixed_line", None)
        return bool(fixed is not None and getattr(fixed, "handset", None) is not None)

    def handset_status(self):
        with self.lock:
            if getattr(self, "fixed_line", None) is None:
                return None
            view = {"state": "idle"} if self.handset is None else {
                key: self.handset[key] for key in ("state", "at") if key in self.handset}
            view["available"] = self.handset_available()
            view["hold"] = self.fixed_hold
            return view

    def fixed_line_may_hang_up(self):
        request = self.finish_request or {}
        return (request.get("reason") in self.FIXED_LINE_HANGUP_REASONS or
                (request.get("reason") in {"local-end", "local-bye"} and request.get("source") == "console-action") or
                self.fixed_release.is_set())

    def release_fixed_call(self):
        """The person ends a call that was kept after the AI stopped."""
        with self.lock:
            if self.fixed_line is None or not self.fixed_hold:
                raise ValueError("no kept fixed-line call")
            self.fixed_release.set()

    def handset_call(self):
        from fixed_line import HANDSET_RING_SECONDS
        with self.lock:
            endpoint = self.endpoint
            ai_call = (self.call is not None and self.state in {"greeting", "mock-ai"} and endpoint is not None and
                       endpoint.get("owner") == "ai")
            if not self.handset_available() or endpoint is None or endpoint.get("ended") or not (ai_call or self.fixed_hold):
                raise ValueError("handset handoff unavailable")
            if self.handset is not None and self.handset["state"] in {"calling", "connecting", "connected"}:
                raise ValueError("the house phone is already called")
            channel_id = str(uuid.uuid4())
            self.handset = {"state": "calling", "channel_id": channel_id, "channel": None, "cancel": False,
                            "at": time.strftime("%H:%M:%S")}
        seconds = getattr(self.fixed_line, "handset_ring_seconds", HANDSET_RING_SECONDS)
        try:
            response = self.ami.action("Originate", Channel=f"PJSIP/{self.fixed_line.handset.handset_extension}@hgw-handset",
                                       Context="denwamate-handset", Exten="s", Priority="1",
                                       Timeout=str(int(seconds * 1000)), Async="true", ChannelId=channel_id,
                                       CallerID=f'"DenwaMate" <{self.fixed_line.handset.caller_extension}>')
            queued = response.get("Response") == "Success"
        except (OSError, TimeoutError, ValueError):
            queued = False
        with self.lock:
            if not queued:
                self.handset.update(state="failed", at=time.strftime("%H:%M:%S"))
        if queued:
            self.event("受話器を呼び出し中", "家の電話機を呼び出しています。出るまでAIが応対を続けます。")
        else:
            self.event("交代未成立", "受話器を呼び出せませんでした。AIが応対を続けます。")
        return queued

    def handset_cancel(self):
        with self.lock:
            handset = self.handset
            if handset is None or handset["state"] != "calling":
                raise ValueError("the house phone is not being called")
            handset["cancel"] = True
        try:
            self.ami.action("Hangup", Channel=handset["channel_id"])
        except (OSError, TimeoutError, ValueError):
            pass

    def _handset_event(self, event):
        """Called from poll_events for the house phone leg's AMI events."""
        handset = self.handset
        if handset is None:
            return
        kind = event.get("Event")
        if (kind == "UserEvent" and event.get("UserEvent") == "DenwaMateHandsetAnswered" and
                event.get("CallRecordId") == self.call_record_id and
                event.get("ChannelUniqueid") == handset["channel_id"] and handset["state"] == "calling"):
            handset["channel"] = event.get("ChannelName")
            threading.Thread(target=self._handset_answered, args=(handset,), daemon=True).start()
        elif kind == "OriginateResponse" and event.get("Response") == "Failure" and handset["state"] == "calling" and (
                event.get("Uniqueid") in {handset["channel_id"], "", "<null>", None}):
            self._handset_not_connected(handset)
        elif kind == "Hangup" and event.get("Uniqueid") == handset["channel_id"]:
            if handset["state"] == "calling":
                self._handset_not_connected(handset)
            elif handset["state"] == "connected":
                handset["state"] = "ended"
                # The house phone hung up: end the outside call as well.
                endpoint = self.endpoint
                if endpoint is not None and not endpoint.get("ended"):
                    try:
                        self.ami.action("Hangup", Channel=endpoint["uniqueid"])
                    except (OSError, TimeoutError, ValueError):
                        pass

    def _handset_not_connected(self, handset):
        handset["state"] = "cancelled" if handset.get("cancel") else "no-answer"
        handset["at"] = time.strftime("%H:%M:%S")
        if self.fixed_line is not None:
            self.fixed_line.status.note("handset-cancelled" if handset.get("cancel") else "handset-no-answer")
        self.event("交代未成立", "受話器は出ませんでした。" + ("呼び出しを取り消しました。" if handset.get("cancel") else "") +
                   ("電話は保持したままです。" if self.fixed_hold else "AIが応対を続けます。"))

    def _handset_bridge(self, handset):
        endpoint = self.endpoint
        try:
            response = self.ami.action("Bridge", Channel1=endpoint["channel_name"], Channel2=handset["channel"], Tone="no")
            return response.get("Response") == "Success"
        except (OSError, TimeoutError, ValueError, KeyError):
            return False

    def _handset_answered(self, handset):
        with self.lock:
            held = self.fixed_hold
        if not held and not self.action_lock.acquire(timeout=5):
            self._handset_hangup(handset)
            return
        try:
            with self.lock:
                call = self.call
                current = self.handset is handset and handset["state"] == "calling"
                ai_call = call is not None and self.state in {"greeting", "mock-ai"} and not self.fixed_hold
                if current and (ai_call or self.fixed_hold):
                    handset["state"] = "connecting"
                    if ai_call:
                        self.state, self.handoff = "handset", "受話器へ交代中"
            if not current or not (ai_call or held or self.fixed_hold):
                self._handset_hangup(handset)
                return
            if ai_call:
                # The AI leaves the call before the bridge: nothing more reaches it.
                call["ai"].gate()
                try:
                    self.control(call, "EXPECT_CHANNEL_END")
                except OSError:
                    pass
            bridged = self._handset_bridge(handset)
            with self.lock:
                handset["state"] = "connected" if bridged else "failed"
                handset["at"] = time.strftime("%H:%M:%S")
            if bridged:
                self.fixed_line.status.note("handset")
                self.fixed_line.status.set("handset")
                self.event("受話器に交代", "家の電話機で通話中です。これ以降の音声はAIにも文字起こしにも送りません。")
            else:
                self._handset_hangup(handset)
                self.event("交代未成立", "受話器につなげませんでした。AIは止めたまま、電話は保持します。")
            if ai_call:
                # Ends the AI part; the call itself is kept (see end_channel).
                self.request_finish("handset", "handset")
        finally:
            if not held:
                self.action_lock.release()

    def _handset_hangup(self, handset):
        try:
            self.ami.action("Hangup", Channel=handset["channel_id"])
        except (OSError, TimeoutError, ValueError):
            pass

    def keep_unadmitted_fixed_call(self):
        """An answered fixed-line call whose AI never started is kept as well."""
        endpoint = self.endpoint
        pbx = (self.resources or {}).get("asterisk")
        if (self.fixed_line is None or endpoint is None or endpoint.get("ended") or self.summary is not None or
                self.ami is None or pbx is None or pbx.poll() is not None):
            return None
        return self._hold_fixed_line_call({"endpoint": endpoint, "asterisk": pbx})

    def _hold_fixed_line_call(self, call):
        """Keep the caller connected (AI stopped) until they or the person end it."""
        endpoint = call["endpoint"]
        try:
            self.gate_incoming_media()
        except Exception:
            pass  # An AI that never started has nothing to gate.
        with self.lock:
            self.fixed_hold = True
            connected = (self.handset or {}).get("state") == "connected"
        self.fixed_line.status.set("handset" if connected else "hold")
        if not connected:
            self.event("通話を保持", "AIは止まりました。電話は切らずに、相手が切るのを待ちます。" +
                       ("「受話器に回す」で家の電話機に回せます。" if self.handset_available() else ""))
        released_at = None
        try:
            while True:
                self.poll_events()
                if endpoint["ended"]:
                    return True
                if call["asterisk"].poll() is not None or self.ami.fault or self.ami.stopped.is_set():
                    return False
                if self.fixed_release.is_set() and released_at is None:
                    released_at = time.monotonic()
                    try:
                        endpoint["hangup_requested"] = self.ami.action("Hangup", Channel=endpoint["uniqueid"]).get("Response") == "Success"
                    except (OSError, TimeoutError, ValueError):
                        pass
                if released_at is not None and time.monotonic() - released_at > 5:
                    return False
                if (self.handset or {}).get("state") == "connected":
                    self.fixed_line.status.set("handset")
                time.sleep(0.05)
        finally:
            handset = self.handset
            if handset is not None and handset["state"] in {"calling", "connecting", "connected"}:
                self._handset_hangup(handset)
            with self.lock:
                self.fixed_hold = False
    def identify(self, event):
        if (event.get("CallRecordId") != self.call_record_id or event.get("Generation") != str(self.generation) or
                event.get("Technology") != self.technology or event.get("ContextName") != self.context):
            return None
        name, uniqueid, audio_uuid = event.get("ChannelName", ""), event.get("ChannelUniqueid", ""), event.get("AudioUUID", "")
        if (not re.fullmatch(re.escape(self.technology) + r"/[A-Za-z0-9_@;./-]{1,200}", name) or
                not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", uniqueid) or uniqueid in self.recent_ends):
            return None
        try:
            if str(uuid.UUID(audio_uuid)) != audio_uuid: return None
        except (ValueError, TypeError):
            return None
        candidate = {"channel_name": name, "uniqueid": uniqueid, "audio_uuid": audio_uuid,
                     "technology": self.technology, "connection_generation": self.generation,
                     "ended": False, "media_lost": False, "hangup_requested": False, "owner": "ai"}
        if self.technology == "PJSIP":
            sip_id = event.get("SipCallId", "")
            if not 1 <= len(sip_id) <= 255 or any(ord(c) < 33 or ord(c) > 126 for c in sip_id): return None
            candidate["sip_call_id"] = sip_id
        return candidate if self.channel_matches(candidate) else None

    def channel_matches(self, endpoint):
        if endpoint["connection_generation"] != self.generation or self.ami.fault or self.ami.stopped.is_set():
            return False
        # Getvar/Hangup resolve uniqueid in this exact target source version.
        expected = {"UNIQUEID": endpoint["uniqueid"], "CHANNEL(name)": endpoint["channel_name"],
                    "CHANNEL(channeltype)": self.technology, "DENWAMATE_CALL_ID": self.call_record_id,
                    "DENWAMATE_GENERATION": str(self.generation), "DENWAMATE_AUDIO_UUID": endpoint["audio_uuid"]}
        if self.technology == "PJSIP": expected["CHANNEL(pjsip,call-id)"] = endpoint["sip_call_id"]
        return all(self.ami.variable(endpoint["uniqueid"], key) == value for key, value in expected.items())

    def media(self):
        return dict(item.split("=", 1) for item in lab.send_control(self.resources["control_port"], "MEDIA").split())

    def poll_events(self):
        with self.event_lock:
            if not self.ami or not self.endpoint: return
            for event in self.ami.drain():
                if (event.get("Event") == "Hangup" and event.get("Uniqueid") == self.endpoint["uniqueid"] and
                        event.get("Channel") == self.endpoint["channel_name"]):
                    with self.lock:
                        self.endpoint["ended"] = True
                        self.gate_incoming_media()
                    try: self.resource_control("EXPECT_CHANNEL_END")
                    except OSError: pass
                elif event.get("UserEvent") == "DenwaMateIncoming":
                    self.rejected_events += 1  # Single admission; never rebind.
                elif event.get("Event") == "Registry" and self.fixed_line is not None:
                    self.fixed_line.registry(event)
                if self.handset is not None and event.get("Event") in {"UserEvent", "OriginateResponse", "Hangup"}:
                    self._handset_event(event)

    def telephony_end_reason(self, call):
        if self.call is not call: return None
        self.poll_events()
        if call["endpoint"]["ended"]: return "channel-ended"
        if self.ami.fault or self.ami.stopped.is_set():
            with self.lock:
                if not call["endpoint"].get("control_lost"):
                    call["endpoint"]["control_lost"] = True
                    self.generation += 1
                    self.gate_incoming_media()
            return "media-fault"
        return None

    def gate_incoming_media(self):
        with self.lock:
            if "media_gate_confirmed" in self.endpoint: return
            if getattr(self, "local_caller", None) and getattr(self, "caller_source", None) == "external-pcm":
                self.local_caller.gate_external()
            self.endpoint["media_lost"], self.endpoint["owner"] = True, "none"
            self.resources["ai"].gate()
            self.endpoint["media_gate_confirmed"] = False
            try:
                self.endpoint["media_gate_confirmed"] = self.resource_control("MEDIA_LOST") == "gated:media"
            except OSError:
                pass
            if not self.endpoint["media_gate_confirmed"]:
                self.terminate(self.resources["bridge"])
            with self.human.lock:
                self.human.ready = False
                self.human.inputs.clear()
                self.human.flush_outputs()

    def media_failure_reason(self, call):
        deadline = time.monotonic() + 0.5
        while time.monotonic() < deadline:
            reason = self.telephony_end_reason(call)
            if reason: return reason
            time.sleep(0.01)
        return "media-fault"

    def mobile_media_interrupted(self, call):
        if call.get("incoming") and call["endpoint"]["media_lost"]:
            if self.call is call:
                self.state, self.handoff = "incoming-media-lost", "媒体断・AIへ自動復帰しない"
            return True
        return super().mobile_media_interrupted(call)

    def end_channel(self, call):
        endpoint = call["endpoint"]
        if self.fixed_line is not None and not endpoint["ended"] and not self.fixed_line_may_hang_up():
            return self._hold_fixed_line_call(call)
        self.gate_incoming_media()
        self.poll_events()
        if endpoint["ended"]: return True
        if not self.channel_matches(endpoint): return False
        response = self.ami.action("Hangup", Channel=endpoint["uniqueid"])
        endpoint["hangup_requested"] = response.get("Response") == "Success"
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            self.poll_events()
            if endpoint["ended"]: return True
            time.sleep(0.01)
        return False

    def expect_channel_end(self, call):
        if call["bridge"].poll() is None:
            try: self.control(call, "EXPECT_CHANNEL_END")
            except OSError:
                if not call["endpoint"]["ended"]: raise

    def release_telephony(self, call):
        pass  # Target end is separate from owned PBX shutdown; other channels live.

    def release_call_files(self, call):
        pass  # Receiver.close owns the private PBX/log/directory lifecycle.

    def telephony_summary(self, call):
        return {**call["endpoint"], "call_record_id": self.call_record_id,
                "current_connection_generation": self.generation,
                "relay_exit_code": call["bridge"].returncode, "relay_diagnostic": call.get("relay_diagnostic", ""),
                "rejected_events": self.rejected_events, "sip_bye_used": False,
                "sip_bye_observation": "not-observed-by-receiver" if self.technology == "PJSIP" else "not-applicable",
                "hgw_compatibility": "not-tested",
                "cellular_call_end": "unconfirmed", "phone_local_audio_restored": "unconfirmed"}

    def end_note(self, call, reason, confirmed):
        return f"{reason} / 対象channel Hangup観測: {'確認' if confirmed else '未確認'}。PBX回収/携帯網終話は別。"

    def close(self):
        resources = self.resources or {}
        try:
            # All cleanup callbacks run even if endpoint finalization or a
            # caller-provided measurement hook failed. PBX ownership is local.
            with ExitStack() as cleanup:
                directory = resources.get("directory")
                if directory:
                    def remove_directory():
                        if any(resources.get(key) and resources[key].poll() is None
                               for key in ("bridge", "asterisk")):
                            raise RuntimeError("owned process exit unconfirmed; directory retained: " + str(directory))
                        if directory.exists(): shutil.rmtree(directory)
                    cleanup.callback(remove_directory)
                if resources.get("log"): cleanup.callback(resources["log"].close)
                if self.ami: cleanup.callback(self.ami.close)
                if resources.get("local_caller"): cleanup.callback(resources["local_caller"].close)
                for key in ("bridge", "asterisk"):
                    if resources.get(key):
                        if resources[key].stdout:
                            def close_pipe_after_exit(process):
                                if process.poll() is None:
                                    raise RuntimeError("owned process pipe retained: " + str(process.pid))
                                process.stdout.close()
                            cleanup.callback(close_pipe_after_exit, resources[key])
                        cleanup.callback(self.terminate, resources[key])
                # Startup may fail before a call reaches after_finish. Close
                # the peer first, then leave its archive explicitly incomplete.
                archive = getattr(self, 'transcript_archive', None)
                if archive is not None:
                    def close_unfinished_archive():
                        if archive.status == 'open': archive.finish(False, 0)
                    cleanup.callback(close_unfinished_archive)
                if resources.get("ai"): cleanup.callback(resources["ai"].close)
                cleanup.callback(self.human.close)
                # A pre-admission stop has no call for finish() to gate. Gate
                # its owned peer before close() invalidates the binding, so the
                # public handler can acknowledge media shutdown in that case too.
                caller = resources.get("local_caller")
                if caller is not None and caller.source == "external-pcm":
                    caller.gate_external()
                super().close()
        finally:
            self.pbx_stopped = bool(resources.get("asterisk") and resources["asterisk"].poll() is not None)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--accept", action="store_true", help="start one owned private PBX with mock AI; never originates a caller")
    p.add_argument("--technology", choices=tuple(INCOMING_CONTEXTS), default="Local")
    p.add_argument("--wait-seconds", type=float, default=10)
    p.add_argument("--max-elapsed", type=float, default=30)
    p.add_argument("--mobile-profile", help="explicit JSON profile; generates noload config, never enables Bluetooth")
    p.add_argument("--sip-profile", help="explicit SIP registration JSON; --accept starts registration to its configured target")
    p.add_argument("--browser-port", type=int, help="explicit loopback mock-incoming browser port")
    return p


def run(args, *, observer=None, stop_event=None, adapter_factory=None, model="gpt-live-1", voice="marin",
        media_deadline=None, max_usage_seconds=None, backend_model=None, human_factory=None,
        browser_server_factory=None, connector_kind=None, local_caller=False, startup_diagnostic=None,
        caller_source="phone-free", fixed_test_greeting=False, history_store=None,
        conversation_seconds=None, on_connected=None, reception_audit=False, private_proxy_admitted=False,
        cleanup_deadline=None, unlimited_conversation=False):
    phone_settings = getattr(args, "normal_phone_settings", None)
    normal_phone = phone_settings is not None
    if normal_phone and (not api_budget.phone_settings_approved(phone_settings) or
                         connector_kind != "authorized-live-request" or
                         (args.wait_seconds, args.max_elapsed, max_usage_seconds) !=
                         (30, phone_settings.max_elapsed, phone_settings.max_usage_seconds)):
        raise ValueError("phone timing differs from preparation")
    if (not math.isfinite(args.wait_seconds) or args.wait_seconds <= 0 or
            (unlimited_conversation and (args.max_elapsed is not None or conversation_seconds is not None or
                                         (max_usage_seconds is not None and not normal_phone) or media_deadline is None)) or
            (not unlimited_conversation and
             (type(args.max_elapsed) not in (int, float) or not math.isfinite(args.max_elapsed) or args.max_elapsed <= 0))):
        raise ValueError("finite positive bounds required")
    if not args.accept:
        return {"mode": "dry-run", "network_connections": 0, "pbx_started": False}
    browser_port = getattr(args, "browser_port", None)
    if browser_port is not None and (type(browser_port) is not int or not 1 <= browser_port <= 65535):
        raise ValueError("explicit loopback browser port required")
    if browser_port is not None and adapter_factory is not None and browser_server_factory is None:
        raise ValueError("Live browser hosting requires the authorized incoming runner")
    mobile_profile = None
    if args.mobile_profile:
        from mobile_profile import MobileProfile
        mobile_profile = MobileProfile(**json.loads(Path(args.mobile_profile).read_text()))
        mobile_profile.validate()
        if args.technology != "Mobile": raise ValueError("Mobile profile requires Mobile technology")
    sip_profile = None
    if getattr(args, "sip_profile", None):
        from sip_registration import RegistrationProfile
        # The UI owns an immutable per-trial profile in memory; the existing
        # standalone CLI retains its explicit protected-file entrypoint.
        sip_profile = (args.sip_profile if isinstance(args.sip_profile, RegistrationProfile) else
                       RegistrationProfile(**json.loads(Path(args.sip_profile).read_text())))
        sip_profile.validate()
        if args.technology != "PJSIP": raise ValueError("SIP registration profile requires PJSIP technology")
    stop_event = stop_event if stop_event is not None else threading.Event()
    def join_budget(seconds):
        return min(seconds, max(0, cleanup_deadline - time.monotonic())) if cleanup_deadline is not None else seconds
    result = {"mode": "incoming", "technology_requested": args.technology, "reason": "error",
              "channel_end_confirmed": False, "cellular_call_end": "unconfirmed",
              "real_ai_quality": "not-evaluated", "real_hfp_sco": "not-tested", "hgw_compatibility": "not-tested"}
    lab.PRIVATE.joinpath("runs").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="incoming-trial-", dir=lab.PRIVATE / "runs") as temp:
        began = time.monotonic()
        console = IncomingConsole(Path(temp), args.technology, args.wait_seconds, adapter_factory, mobile_profile, model, voice,
                                  sip_profile=sip_profile, backend_model=backend_model,
                                  human_factory=human_factory, connector_kind=connector_kind, local_caller=local_caller,
                                  caller_source=caller_source, fixed_test_greeting=fixed_test_greeting,
                                   history_store=history_store,
                                   conversation_seconds=args.max_elapsed if normal_phone else conversation_seconds,
                                  unlimited_conversation=unlimited_conversation,
                                   reception_audit=reception_audit, private_proxy_admitted=private_proxy_admitted,
                                   fixed_line=getattr(args, "fixed_line", None))
        console.normal_phone = normal_phone
        fixed = getattr(args, "fixed_line", None)
        try:
            host = browser_server_factory or app.run_incoming_server
            browser_server = host(console, browser_port) if browser_port is not None else None
        except BaseException:
            console.close()
            raise
        browser_thread = threading.Thread(target=browser_server.serve_forever, daemon=True) if browser_server else None
        if browser_thread: browser_thread.start()
        failures = []
        def start():
            try: console.action({"action": "start", "scenario": "speech"})
            except Exception as error:
                failures.append(type(error).__name__)
                if startup_diagnostic is not None and not console.cancel.is_set():
                    diagnostic = startup_diagnostic()
                    if diagnostic.snapshot()["stage"] not in {None, "session_started"}:
                        diagnostic.fail(error)
        thread = None
        readiness_reported = False
        thread_started = False
        try:
            try:
                thread = threading.Thread(target=start)
                thread.start()
                thread_started = True
            except Exception:
                if startup_diagnostic is not None:
                    startup_diagnostic().fail(code="thread_start")
                result["reason"] = "incoming-fault"
            limit = (media_deadline if unlimited_conversation else
                     min(began + args.max_elapsed, media_deadline) if media_deadline is not None else began + args.max_elapsed)
            connected_reported = False
            while thread_started:
                connected_at = console.conversation_started_at
                if connected_at is not None and (conversation_seconds is not None or unlimited_conversation):
                    limit = None if unlimited_conversation else connected_at + conversation_seconds
                    if not connected_reported:
                        connected_reported = True
                        if on_connected:
                            on_connected(connected_at)
                if fixed is not None and connected_at is None and fixed.found_at is not None:
                    # A fixed-line call answered late in a long standby cycle
                    # keeps the normal bounded startup after its own answer.
                    limit = min(limit, fixed.found_at + api_budget.STARTUP_GRACE_SECONDS)
                if limit is not None and time.monotonic() >= limit:
                    result["reason"] = "incoming-timeout" if (conversation_seconds is not None or unlimited_conversation) and connected_at is None else "elapsed-limit"
                    break
                if console.ready.is_set() and not readiness_reported:
                    readiness_reported = True
                    sip_address = getattr(console, "sip_bind_address", None)
                    sip_port = getattr(console, "sip_port", None)
                    print(json.dumps({"event": "incoming-ready", "status": "waiting-incoming",
                                       "sip_loopback_port": sip_port if sip_address and ipaddress.IPv4Address(sip_address).is_loopback else None,
                                       "sip_listen_address": sip_address, "sip_listen_port": sip_port,
                                      "browser_url": f"http://127.0.0.1:{browser_port}/" if browser_port else None,
                                      "technology": console.technology, "call_record_id": console.call_record_id,
                                       "connection_generation": console.generation,
                                       "mobile_module_prepared": console.mobile_module_prepared,
                                      "owned_pbx_pid": console.resources["asterisk"].pid,
                                      "private_config": str(console.resources["directory"] / "etc/asterisk.conf")}, ensure_ascii=False), flush=True)
                if observer: observer("poll", console)
                if console.managed_audio_failed or (console.local_caller and console.local_caller.external_failed):
                    if console.managed_audio_failed and not console.media_faults:
                        console.note_media_failure('managed-audio', 'managed-audio-failed')
                    if console.media_fault_precedes_finish():
                        result["reason"] = "media-fault"
                        break
                if max_usage_seconds is not None and console.resources and console.resources.get("ai"):
                    peer = console.resources["ai"]
                    usage = peer.total_usage_seconds() if hasattr(peer, "total_usage_seconds") else peer.ai.usage_seconds
                    if usage is not None and usage >= max_usage_seconds:
                        result["reason"] = "usage-limit"
                        break
                if stop_event.is_set():
                    result["reason"] = "interrupted"
                    break
                if not thread.is_alive():
                    if failures:
                        result["reason"] = "incoming-timeout" if failures[-1] == "TimeoutError" else "incoming-fault"
                        break
                    if console.call is None:
                        if console.state == "ending":
                            stop_event.wait(0.01)
                            continue
                        result["reason"] = console.summary["end_reason"] if console.summary else "incoming-fault"
                        break
                stop_event.wait(0.05 if fixed is not None and console.ready.is_set() and console.endpoint is None else 0.01)
        except KeyboardInterrupt:
            result["reason"] = "interrupted"
        finally:
            # Publish closing before gating or releasing any media. A watcher
            # must not interpret the runner's own teardown as a route failure.
            if observer:
                try:
                    observer("stopping", console)
                except Exception:
                    result["reason"] = "cleanup-unconfirmed"
            console.cancel.set()
            # Gate Live immediately, before waiting for SIP/startup cleanup.
            # The peer owns session.close/finalization and remains single-use.
            peer = console.resources.get("ai") if console.resources else None
            if peer is not None:
                try:
                    peer.gate()
                except Exception:
                    result["reason"] = "cleanup-unconfirmed"
            if thread_started:
                thread.join(timeout=join_budget(args.wait_seconds + 18))
            if thread_started and thread.is_alive():
                result["reason"] = "cleanup-unconfirmed"
                for process in reversed(list(console.pending_processes)):
                    console.terminate(process)
                if console.ami: console.ami.close()
                thread.join(timeout=join_budget(5))
            else:
                with console.action_lock:
                    console.request_finish("media-fault" if result["reason"] == "media-fault" else "local-end",
                                           'incoming-runner', result['reason'])
            try:
                if observer: observer("finished", console)
                if console.summary:
                    result["identifiers"] = dict(console.summary["identifiers"])
                    result["channel_observation"] = dict(console.summary["channel_observation"])
                    result["channel_end_confirmed"] = console.summary["channel_observation"]["ended"]
                    result["end_reason"] = console.summary["end_reason"]
                    result["finalization"] = console.summary["ai_finalization"]
                    result["media_observation"] = dict(console.summary["media_observation"])
                    result["reception_fields"] = dict(console.summary["fields"])
                    result["structured_reception"] = console.summary["structured_reception"]
                    result["backend_usage"] = list(console.summary["backend_usage"])
                    result["no_response"] = dict(console.no_response)
                    result["media_diagnostic"] = copy.deepcopy(console.summary.get("media_diagnostic"))
                if console.resources and console.resources.get("bridge") and console.resources["bridge"].poll() is None:
                    result["media_observation"] = console.media()
            finally:
                if fixed is not None and not (thread_started and thread.is_alive()):
                    # AIがエラーで止まっても電話は切らない: an answered call whose AI
                    # failed to start is kept until the caller or the person ends it.
                    try:
                        console.keep_unadmitted_fixed_call()
                    except Exception:
                        result["reason"] = "cleanup-unconfirmed"
                if browser_server:
                    browser_server.shutdown()
                    browser_thread.join(timeout=join_budget(3))
                console.close()
                result["owned_pbx_stopped"] = console.pbx_stopped
                result["mobile_module_prepared"] = console.mobile_module_prepared
                result["rejected_events"] = console.rejected_events
                result["elapsed_seconds"] = round(time.monotonic() - began, 3)
                if conversation_seconds is not None or unlimited_conversation:
                    start_at = console.conversation_started_at
                    end_at = console.conversation_ended_at
                    result["conversation_seconds"] = (round(max(0, end_at - start_at), 3)
                        if start_at is not None and end_at is not None else None)
    return result


# Post-admission wait for the phone media path (the previous fixed value).
NORMAL_PHONE_MEDIA_WAIT_SECONDS = 30
# Fixed line: media admission after DenwaMate answered the ringing extension.
FIXED_LINE_MEDIA_WAIT_SECONDS = 30

def run_authorized(args, key, connector, *, observer=None, stop_event=None, connector_kind="authorized-live-request", history_store=None, private_budget=None, managed_stop=None, personal_browser_grant=False, browser_user_operation=False):
    """Only called after live_trial validates all explicit Live conditions.

    The standalone receiver CLI remains mock-only. Injected local tests use the
    same existing public Live runner; a boolean isn't actual user permission.
    """
    if (type(personal_browser_grant) is not bool or
            getattr(args, 'personal_browser_grant', False) is not personal_browser_grant):
        raise ValueError("personal browser runner mismatch")
    captured_mode = getattr(args, 'budget_mode', None)
    if (type(browser_user_operation) is not bool or
            browser_user_operation is not (captured_mode == api_budget.BROWSER_USER_OPERATION)):
        raise ValueError("browser user runner mismatch")
    if getattr(args, "incoming_fixed_test_greeting", False) and connector_kind != "injected-test":
        raise ValueError("fixed diagnostic greeting requires an injected test connector")
    if browser_user_operation and not api_budget.browser_user_settings_approved(args):
        raise ValueError('normal browser settings unavailable')
    normal_phone = captured_mode == api_budget.PHONE_USER_OPERATION
    if normal_phone:
        # incoming_wait is the user's unanswered delay (whole seconds 1-60), applied natively.
        if (not api_budget.phone_settings_approved(args) or type(args.incoming_wait) not in (int, float) or
                not 1 <= args.incoming_wait <= 60 or int(args.incoming_wait) != args.incoming_wait or
                connector_kind != "authorized-live-request" or not callable(connector) or
                connector is not getattr(args, "incoming_authorized_phone_connector", None)):
            raise ValueError("bound normal phone connector required")
    elif not browser_user_operation and not all(type(value) in (int, float) and
            math.isfinite(value) and value > 0 for value in (args.max_elapsed, args.max_usage_seconds)):
        raise ValueError("positive finite incoming Live limits required")
    unlimited = browser_user_operation or (normal_phone and args.max_elapsed is None)
    short = getattr(args, 'incoming_technical_short', False) is True
    entered = time.monotonic()
    started = getattr(args, 'incoming_started_at', entered) if short else entered
    if (short and (type(started) not in (int, float) or not math.isfinite(started) or started > entered or
                   (args.max_elapsed, args.max_usage_seconds) != (api_budget.TECHNICAL_SECONDS, api_budget.TECHNICAL_USAGE_SECONDS))):
        raise ValueError('invalid short technical timing')
    conversation_timed = getattr(args, "incoming_conversation_timed", False) is True
    if short and conversation_timed:
        raise ValueError('incompatible incoming timing modes')
    startup_grace, close_grace = api_budget.STARTUP_GRACE_SECONDS, api_budget.CLOSE_GRACE_SECONDS
    deadline = (None if unlimited else started + args.max_elapsed + startup_grace + close_grace
                if conversation_timed else started + args.max_elapsed)
    # Reserve time for gating, session.close, channel end and owned cleanup.
    # This is headroom, not a real-time scheduler or a guarantee of completion.
    media_deadline = (started + startup_grace if conversation_timed or unlimited else
                      deadline - close_grace if short else deadline - min(10, args.max_elapsed / 4))
    # A fixed-line standby cycle may wait hours for its call. Its first Live
    # connection is bounded from DenwaMate's answer, not from the cycle start.
    fixed_cycle = getattr(args, "incoming_fixed_cycle", None) if normal_phone else None
    if fixed_cycle is not None:
        media_deadline = started + fixed_cycle.cycle_seconds + startup_grace
    def answered_media_deadline():
        if fixed_cycle is not None and fixed_cycle.found_at is not None:
            return min(media_deadline, fixed_cycle.found_at + startup_grace)
        return media_deadline
    stop_event = stop_event if stop_event is not None else threading.Event()
    box, adapters, watchdogs = [key], [], []
    attempts = 0
    diagnostic = StartupDiagnostics()
    failed_diagnostic = None
    capture_dir = getattr(args, "incoming_live_capture_directory", None)
    del key
    def abort():
        # Every session of this call, including one that replaced a lost one.
        for adapter in list(adapters):
            if hasattr(adapter.transport, "abort"):
                try: adapter.transport.abort()
                except Exception: pass  # An unconfirmed abort is never a successful close.
    console_box = [None]
    def stop_short_media():
        stop_event.set()
        console = console_box[0]
        if console is not None:
            console.cancel.set()
            resources = getattr(console, 'resources', None) or {}
            peer, caller = resources.get('ai'), resources.get('local_caller')
            for obj, method in ((peer, 'gate'), (caller, 'gate_external')):
                if obj is not None:
                    try: getattr(obj, method)()
                    except Exception: pass  # Teardown records unconfirmed separately.
    if managed_stop is not None:
        if not short or managed_stop.stop_event is not stop_event:
            raise ValueError('managed observation stop differs from runner')
        managed_stop.on_stop = stop_short_media
    def observe_short(stage, console):
        console_box[0] = console
        if stop_event.is_set():
            console.cancel.set()
        if observer:
            observer(stage, console)
    def connected(at):
        if not (conversation_timed or unlimited) or not watchdogs:
            return
        old = watchdogs.pop()
        old.cancel()
        if unlimited:
            return
        timer = threading.Timer(max(0, at + args.max_elapsed + close_grace - time.monotonic()), abort)
        timer.daemon = True
        timer.start()
        watchdogs.append(timer)
    def factory(reconnect=False):
        nonlocal attempts, diagnostic, failed_diagnostic
        # One connection per call, and one replacement of it during the call
        # when that session became unusable (LiveMediaPeer._reconnect).
        # The replacement must leave the same headroom before the call's limit
        # as the first connection's media deadline does.
        reconnect_limit = None if deadline is None else deadline - min(close_grace, args.max_elapsed / 4)
        if reconnect:
            if (attempts != 1 or not adapters or stop_event.is_set() or
                    (reconnect_limit is not None and time.monotonic() >= reconnect_limit)):
                raise RuntimeError("replacement incoming Live connection unavailable")
        elif attempts or stop_event.is_set() or time.monotonic() >= answered_media_deadline():
            raise RuntimeError("single incoming Live connection unavailable")
        if (getattr(args, 'budget_mode', None) != captured_mode or
                (browser_user_operation and
                 (not api_budget.browser_user_settings_approved(args) or
                  api_budget._runtime_fingerprint() != api_budget._LOADED_FINGERPRINT)) or
                (personal_browser_grant and
                 (getattr(args, 'personal_browser_grant', None) is not True or
                  getattr(args, 'budget_mode', None) != api_budget.EXTERNAL_SELF_CONFIRMATION)) or
                (getattr(args, 'budget_mode', None) == api_budget.EXTERNAL_SELF_CONFIRMATION and
                (api_budget.external_price_status() != 'valid' or not api_budget.external_settings_approved(args) or
                 api_budget._runtime_fingerprint() != api_budget._LOADED_FINGERPRINT))):
            raise RuntimeError("external price or settings unavailable")
        attempts += 1
        if reconnect:
            # The first connection's startup record stays as it was.
            own_diagnostic = StartupDiagnostics()
        else:
            own_diagnostic = diagnostic
        own_diagnostic.mark("connect_attempt")
        limit = (reconnect_limit if reconnect_limit is not None else time.monotonic() + 5) if reconnect else answered_media_deadline()
        try:
            # Kept for the call's one replacement connection; cleared at the end.
            api_key = box[0]
            adapter = connector(api_key=api_key, allow_network=True,
                                open_timeout=min(5, max(0.001, limit - time.monotonic())))
            adapters.append(adapter)
            adapter.managed_response_stop = managed_stop
            if private_budget is not None:
                # The normal entries review the outward words as text only. On
                # the real API, reflected-audio review held nearly every segment
                # (transcript deltas do not cover every voiced frame), so the
                # AI went silent. Live never receives the private instruction.
                adapter.configure_private_services(api_key, private_budget, managed_stop,
                                                   allow_sideband=connector_kind != 'injected-test' and
                                                   not (normal_phone or browser_user_operation))
            if (normal_phone or browser_user_operation) and args.incoming_private_proxy:
                if not callable(adapter.private_response_create):
                    raise ValueError('private review route unavailable')
                adapter.review_private_proposals = True
            del api_key
        except Exception as error:
            if reconnect:
                raise
            try:
                safe = clean_startup_diagnostic(getattr(error, "startup_diagnostic", None))
            except Exception:
                safe = None
            if safe and safe["stage"] is not None and safe["failure"] is not None:
                failed_diagnostic = safe
            else:
                diagnostic.fail(error)
            raise
        if reconnect:
            adapter.startup_diagnostic = own_diagnostic
            own_diagnostic.mark("ws_established")
            if capture_dir is not None:
                adapter.enable_short_output_capture()
            return adapter
        existing = getattr(adapter, "startup_diagnostic", None)
        if type(existing) is StartupDiagnostics and existing.snapshot()["stage"] is not None:
            diagnostic = existing
        else:
            adapter.startup_diagnostic = diagnostic
        diagnostic.mark("ws_established")
        if stop_event.is_set() or time.monotonic() >= media_deadline:
            abort()
            raise RuntimeError("incoming Live connection completed after stop")
        if capture_dir is not None:
            from api_setup import valid_live_capture_directory
            if not valid_live_capture_directory(capture_dir):
                raise RuntimeError("private Live capture unavailable")
            adapter.enable_short_output_capture()
        if not short:
            try:
                watchdog_deadline = media_deadline + close_grace if unlimited else deadline
                timer = threading.Timer(max(0, watchdog_deadline - time.monotonic()), abort)
                timer.daemon = True
                timer.start()
            except Exception:
                diagnostic.fail(code="thread_start")
                raise
            watchdogs.append(timer)
        return adapter
    factory.reconnect = lambda: factory(reconnect=True)
    result = {"mode": "live", "media_mode": "incoming", "reason": "error", "finalization": "unconfirmed",
              "channel_end_confirmed": False}
    try:
        if short:
            # Arm both limits before any startup, not after a connector returns.
            for when, callback in ((media_deadline, stop_short_media), (deadline, abort)):
                timer = threading.Timer(max(0, when - time.monotonic()), callback)
                timer.daemon = True
                timer.start()
                watchdogs.append(timer)
            if time.monotonic() >= media_deadline:
                stop_short_media()
        options = SimpleNamespace(accept=True, technology=args.incoming_technology,
                                  # Normal phone: the answer delay is enforced by the native worker; the
                                  # post-admission media connection keeps its original 30-second bound.
                                  wait_seconds=NORMAL_PHONE_MEDIA_WAIT_SECONDS if normal_phone else
                                      args.incoming_wait if unlimited else min(args.incoming_wait, args.max_elapsed),
                                  normal_phone_settings=args if normal_phone else None,
                                  max_elapsed=args.max_elapsed, mobile_profile=args.incoming_profile,
                                  sip_profile=args.incoming_sip_profile,
                                  fixed_line=fixed_cycle,
                                  browser_port=getattr(args, "incoming_browser_port", None))
        def receive_call():
            return run(options, observer=observe_short if short else observer, stop_event=stop_event, adapter_factory=factory,
                       model=args.model, voice=args.voice, media_deadline=media_deadline,
                       max_usage_seconds=args.max_usage_seconds, backend_model=getattr(args, "backend_model", None),
                       browser_server_factory=app.run_authorized_incoming_server, connector_kind=connector_kind,
                       local_caller=getattr(args, "incoming_local_caller", False), startup_diagnostic=lambda: diagnostic,
                       caller_source=getattr(args, "incoming_caller_source", "phone-free"),
                       fixed_test_greeting=getattr(args, "incoming_fixed_test_greeting", False), history_store=history_store,
                       conversation_seconds=args.max_elapsed if conversation_timed else None,
                       on_connected=connected if conversation_timed or unlimited else None,
                       unlimited_conversation=unlimited,
                       reception_audit=getattr(args, "incoming_reception_audit", False) is True,
                       private_proxy_admitted=(private_budget is not None or (normal_phone and args.incoming_private_proxy) or
                           (connector_kind == 'injected-test' and managed_stop is not None)),
                       cleanup_deadline=deadline if short else None)
        if short:
            # Some owned cleanup APIs can block independently of their nominal
            # timeout. Never hold the public runner past its total deadline or
            # pretend that a still-running cleanup has reclaimed its resources.
            completed, outcome = threading.Event(), []
            def supervised():
                try:
                    outcome.append((True, receive_call()))
                except BaseException as error:
                    outcome.append((False, error))
                finally:
                    completed.set()
            worker = threading.Thread(target=supervised, daemon=True)
            worker.start()
            if not completed.wait(max(0, deadline - time.monotonic())):
                stop_event.set()
                abort()
                result = {'reason': 'cleanup-unconfirmed', 'cleanup_running': True,
                          'finalization': 'unconfirmed', 'channel_end_confirmed': False,
                          'owned_pbx_stopped': False}
            elif outcome[0][0]:
                result = outcome[0][1]
            else:
                raise outcome[0][1]
        else:
            result = receive_call()
    except KeyboardInterrupt:
        result["reason"] = "interrupted"
    except Exception:
        # Never expose connector/credential-bearing exceptions in a CLI receipt.
        result["reason"] = "error"
    finally:
        box.clear()
        if adapters and not result.get('cleanup_running'):
            for adapter in list(adapters):
                if result.get('cleanup_running'):
                    break
                if getattr(adapter, 'retired_by_reconnect', False):
                    continue  # Lost; LiveMediaPeer already tried to close it.
                if not adapter.finalized and adapter.state in {"new", "starting", "active"}:
                    if short:
                        closed = threading.Event()
                        def close_adapter(adapter=adapter):
                            try: adapter.close(timeout=max(0, deadline - time.monotonic()))
                            except Exception: abort()
                            finally: closed.set()
                        closer = threading.Thread(target=close_adapter, daemon=True)
                        closer.start()
                        if not closed.wait(max(0, deadline - time.monotonic())):
                            stop_event.set(); abort()
                            result.update(reason='cleanup-unconfirmed', cleanup_running=True)
                    else:
                        try: adapter.close(timeout=close_grace if unlimited else max(0, deadline - time.monotonic()))
                        except Exception: abort()
            # A replaced session's usage counts too; unknown if any is unknown.
            usages = [adapter.usage_seconds for adapter in adapters]
            result["usage_seconds"] = None if any(value is None for value in usages) else sum(usages)
            result["backend_usage"] = [item for adapter in adapters for item in adapter.backend_usage]
            adapter = adapters[0]
            result["structured_reception"] = "responses" if adapter.delegation_mode == "responses" else "not-connected-client-mode"
            # A session replaced after its connection was lost cannot confirm its
            # own close; the call's finalization is that of the session in use.
            result["finalization"] = ("closed" if adapters[-1].finalized and
                                      all(a.finalized or getattr(a, 'retired_by_reconnect', False) for a in adapters)
                                      and not result.get('cleanup_running') else "unconfirmed")
            if capture_dir is not None:
                captured = adapter.short_output_capture()
                result["diagnostic_audio"] = {"saved": False, "pcmu_bytes": len(captured[0]) if captured else 0,
                                              "pcm_bytes": len(captured[1]) if captured else 0}
                if captured is not None:
                    try:
                        save_short_live_output(capture_dir, captured)
                        result["diagnostic_audio"]["saved"] = True
                    except OSError:
                        pass  # A partial diagnostic is not a successful capture.
        elif not attempts and not result.get('cleanup_running'):
            result["finalization"] = "not-started"
        for timer in watchdogs:
            timer.cancel()
            timer.join(timeout=max(0, min(1, deadline - time.monotonic())) if short else 1)
        elapsed = time.monotonic() - started
        result.update(mode="live", media_mode="incoming", connection_attempts=attempts,
                       monetary_cap_guaranteed=False, real_ai_quality="not-evaluated",
                       call_end_reason=result.get("end_reason"), elapsed_seconds=round(elapsed, 3),
                       elapsed_limit_exceeded=bool(result.get('cleanup_running')) or (not unlimited and elapsed > (args.max_elapsed + startup_grace + close_grace if conversation_timed else args.max_elapsed)),
                       startup_diagnostic=failed_diagnostic or diagnostic.snapshot())
    return result


def main(argv=None, **hooks):
    old_term = None
    if threading.current_thread() is threading.main_thread():
        old_term = signal.getsignal(signal.SIGTERM)
        def interrupted(*_): raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, interrupted)
    try:
        result = run(parser().parse_args(argv), **hooks)
    finally:
        if old_term is not None: signal.signal(signal.SIGTERM, old_term)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if result["mode"] == "dry-run": return 0
    return 0 if (result.get("channel_end_confirmed") and result.get("end_reason") not in {"media-fault", "end-unconfirmed"}
                 and result.get("finalization") == "closed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
