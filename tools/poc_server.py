#!/usr/bin/env python3
"""Loopback-only browser console for real Asterisk/Rust with synthetic SIP.

The browser headset is an experimental WebAudio endpoint, not a real phone.
The default is non-billing mock; the separate setup requires explicit Live
conditions and never enables a trunk, registration or audio recording.
"""
import sys
sys.dont_write_bytecode = True
import argparse
import base64
import copy
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
import uuid

from websockets.sync.server import serve
from websockets.http11 import Response
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed

import check_poc as lab
import media_diagnostics as md
from voice_ai import OpenAILiveAdapter, encode_ulaw, decode_ulaw
from live_transport import BoundedWebSocketTransport
from speech_media import ClipCycle, load_clip

WEB = lab.ROOT / "web"
_UNCONFIRMED_COMPILERS = []


def prebuilt_bridge():
    """An installer-provided bridge built from this exact src/main.rs, if any.

    A fresh Ubuntu has no C toolchain for rustc to link with. The installer
    ships a bridge built from the same source; a stale or unlabelled binary
    is ignored and the bridge is compiled as before.
    """
    path = os.environ.get("DENWAMATE_BRIDGE")
    if not path:
        return None
    binary = Path(path)
    try:
        label = Path(path + ".source-sha256").read_text(encoding="ascii").strip()
        source = hashlib.sha256((lab.ROOT / "src/main.rs").read_bytes()).hexdigest()
    except (OSError, UnicodeError):
        return None
    return binary if label == source and binary.is_file() else None


def compiler_workspace_held(directory):
    directory = Path(directory)
    return any(workspace == directory or directory in workspace.parents
               for _process, workspace in _UNCONFIRMED_COMPILERS)


MEDIA_DISCARD_CAUSES = {"input_dropped": "入力queue上限超過", "output_dropped": "出力queue上限超過",
                        "output_expired_bytes": "早着音声の期限切れ",
                        "output_cleared_bytes": "交代または停止時のqueue破棄",
                        "input_cleared": "交代または停止時のqueue破棄"}


class BrowserPeer:
    """Bounded in-memory human endpoint. Audio is never written to disk."""
    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.lock = threading.RLock()
        self.owner = None
        self.mode = None
        self.ready = False
        self.epoch = 0
        self.inputs = deque(maxlen=5)
        self.outputs = queue.Queue(maxsize=8)
        self.reset_ack = threading.Event()
        self.last_input = 0
        self.received = self.sent = self.played = 0
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.sock.getsockname()[1]

    def attach(self, owner, mode):
        with self.lock:
            if self.owner is not None:
                raise ValueError("音声端点は別の画面で使用中です")
            self.owner, self.mode = owner, mode
            self.ready = False
            self.inputs.clear()

    def detach(self, owner):
        with self.lock:
            if self.owner is owner:
                self.owner, self.mode, self.ready = None, None, False
                self.inputs.clear()
                self.flush_outputs()

    def flush_outputs(self):
        while True:
            try:
                self.outputs.get_nowait()
            except queue.Empty:
                return

    def input(self, message):
        if len(message) != 324:
            raise ValueError("expected epoch + 160 PCM16 samples")
        epoch = struct.unpack("!I", message[:4])[0]
        with self.lock:
            if epoch == self.epoch and self.ready:
                self.inputs.append(message[4:])
                self.last_input = time.monotonic()

    def prepare(self, timeout=2):
        with self.lock:
            if not self.ready or self.owner is None or time.monotonic() - self.last_input > 1:
                return False
            self.epoch += 1
            self.inputs.clear()
            self.flush_outputs()
            self.received = self.sent = self.played = 0
            self.reset_ack.clear()
        if not self.reset_ack.wait(timeout):
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if self.ready and self.inputs and time.monotonic() - self.last_input < 0.5:
                    return True
            time.sleep(0.01)
        return False

    def run(self):
        while not self.stopped.is_set():
            try:
                data, address = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            with self.lock:
                if len(data) != 320:
                    continue
                self.received += 1
                try:
                    self.outputs.put_nowait(struct.pack("!I", self.epoch) + data)
                except queue.Full:
                    self.flush_outputs()
                has_input = bool(self.ready and self.inputs and time.monotonic() - self.last_input < 0.5)
                reply = self.inputs.popleft() if has_input else bytes(320)
                self.sock.sendto(reply, address)
                # Silent PCM is valid media; fallback silence is not an input.
                if has_input:
                    self.sent += 1

    def status(self):
        with self.lock:
            return {"ready": self.ready and time.monotonic() - self.last_input < 1,
                    "mode": self.mode, "epoch": self.epoch, "to_browser": self.received,
                    "from_browser": self.sent, "played_frames": self.played}

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=1)
        self.sock.close()


class MockLiveTransport:
    """In-process, non-billing Live wire peer with an independent output clock."""
    def __init__(self, fixture=None):
        self.clip = ClipCycle(fixture) if fixture is not None else None
        self.events = queue.Queue(maxsize=64)
        self.inputs = deque(maxlen=500)
        self.stop = threading.Event()
        self.position = 0
        self.dropped = 0
        self.overflow = threading.Event()
        self.thread = None

    def emit(self, event):
        try:
            self.events.put_nowait(json.dumps(event))
        except queue.Full:
            self.dropped += 1
            self.overflow.set()
            self.stop.set()

    def send(self, message):
        event = json.loads(message)
        kind = event["type"]
        if kind == "session.start":
            self.emit({"type": "session.started", "session": {"id": "loopback-mock"}})
            self.thread = threading.Thread(target=self.produce, daemon=True)
            self.thread.start()
        elif kind == "session.input_audio.append":
            self.inputs.append((time.monotonic(), decode_ulaw(base64.b64decode(event["audio"], validate=True))))
        elif kind == "session.close":
            # Deliberately late events exercise the real adapter's local audio
            # gate and keep text associated with its originating AI segment.
            self.stop.set()
            self.emit({"type": "session.output_audio.delta", "delta": base64.b64encode(bytes([0x80]) * 160).decode()})
            self.emit({"type": "session.output_transcript.delta", "delta": "遅着の模擬文字", "start_ms": 10, "end_ms": 20})
            self.emit({"type": "session.usage.updated", "usage": {"seconds": 1}})
            self.emit({"type": "session.closed", "usage": {"seconds": 2}})

    def produce(self):
        import math
        # Each cycle includes split, combined and delayed deltas while the
        # average remains 160 samples per 20 ms clock tick.
        sizes = (160, 320, 0)
        tick = 0
        deadline = time.monotonic()
        while not self.stop.is_set():
            count = sizes[tick % len(sizes)]
            samples = self.clip.take(count) if self.clip else [
                round(9000 * math.sin(2 * math.pi * 660 * (self.position + i) / 8000))
                for i in range(count)]
            self.position += count
            pcm = struct.pack("<" + "h" * count, *samples)
            encoded = encode_ulaw(pcm)
            parts = (encoded[:80], encoded[80:]) if count == 160 else (encoded,)
            for part in parts:
                if part:
                    self.emit({"type": "session.output_audio.delta", "delta": base64.b64encode(part).decode()})
            tick += 1
            deadline += 0.02
            self.stop.wait(max(0, deadline - time.monotonic()))

    def recv(self, timeout):
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("mock Live event timeout") from None

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=1)


class LoopbackLiveServer:
    """A per-call Live fixture speaking actual WebSocket on literal loopback."""
    def __init__(self, fixture=None):
        self.engine = MockLiveTransport(fixture)
        self.commands = deque(maxlen=1000)
        self.sent = deque(maxlen=1000)
        self.connection = None
        self.handler_thread = None
        self.sender = None
        self.finished = threading.Event()
        self.closed_sent = threading.Event()
        self.closing = threading.Event()
        self.after_close = deque(maxlen=64)
        self.server = serve(self.handle, "127.0.0.1", 0, compression=None,
                            max_size=262144, close_timeout=0.5)
        self.port = self.server.socket.getsockname()[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def handle(self, ws):
        self.handler_thread = threading.current_thread()
        self.connection = ws
        def output():
            try:
                while not self.finished.is_set():
                    try:
                        message = self.engine.recv(0.05)
                    except TimeoutError:
                        continue
                    kind = json.loads(message)["type"]
                    ws.send(message)
                    self.sent.append(kind)
                    if self.closing.is_set():
                        self.after_close.append(kind)
                    if kind == "session.closed":
                        self.closed_sent.set()
                        return
            except (OSError, ConnectionClosed):
                pass
        self.sender = threading.Thread(target=output, daemon=True)
        self.sender.start()
        try:
            while not self.finished.is_set():
                if self.engine.overflow.is_set():
                    # Never silently lose an audio or final event.
                    self.abort()
                    break
                try:
                    message = ws.recv(timeout=0.05)
                except TimeoutError:
                    continue
                event = json.loads(message)
                self.commands.append(event["type"])
                if event["type"] == "session.close":
                    self.closing.set()
                self.engine.send(message)
                if event["type"] == "session.close":
                    self.closed_sent.wait(1)
                    break
        except (OSError, ConnectionClosed, ValueError, KeyError):
            pass
        finally:
            self.finished.set()
            self.engine.close()
            if self.sender:
                self.sender.join(timeout=1)

    def abort(self):
        self.finished.set()
        if self.connection:
            try:
                self.connection.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        self.abort()
        self.engine.close()
        self.server.shutdown()
        self.thread.join(timeout=2)
        if self.sender:
            self.sender.join(timeout=1)
        if self.handler_thread and self.handler_thread is not threading.current_thread():
            self.handler_thread.join(timeout=2)


class LiveMediaPeer:
    """Shared bounded Live/PCM relay; a mock is only one possible transport."""
    # A trial watchdog can end this wait earlier at its absolute deadline.
    # The old one-second wait discarded delayed, otherwise receivable closed
    # events despite the incoming runner reserving time for finalization.
    FINALIZATION_WAIT_SECONDS = 3.0
    # One 1.5s attach, one 1s WebSocket close and the relay's bounded 2s
    # receiver join can overlap retirement of the primary receiver.
    SIDEBAND_RETIRE_WAIT_SECONDS = 5.0
    FINALIZER_JOIN_SECONDS = 14.0
    DIALOGUE_OBSERVATION_WAIT_SECONDS = 5.0
    def __init__(self, fixture=None, transport_mode="memory", transport_factory=None, wait_started=True,
                 adapter_factory=None, model="gpt-live-1", voice="marin", backend_model=None, sock=None,
                 live_greeting=None, transcript_archive=None, private_proxy_enabled=False,
                 synthetic_dialogue_observation=False, reconnect_factory=None):
        if type(synthetic_dialogue_observation) is not bool:
            raise ValueError("invalid synthetic dialogue observation")
        if synthetic_dialogue_observation and wait_started:
            raise ValueError("synthetic dialogue observation requires deferred startup")
        self.server = None
        self.transport = None
        self.ai = None
        self.sock = sock
        try:
            if adapter_factory:
                self.ai = adapter_factory()
                self.transport = self.ai.transport
            elif transport_factory:
                self.transport = transport_factory()
                self.ai = OpenAILiveAdapter(self.transport)
            elif transport_mode == "websocket":
                self.server = LoopbackLiveServer(fixture)
                self.ai = OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{self.server.port}/v1/live/sessions")
                self.transport = BoundedWebSocketTransport(self.ai.transport)
                self.ai.transport = self.transport
            elif transport_mode == "memory":
                self.transport = MockLiveTransport(fixture)
                self.ai = OpenAILiveAdapter(self.transport)
            else:
                raise ValueError("unknown mock transport")
            self.ai.transcript_archive = transcript_archive
            self.live_greeting = adapter_factory is not None if live_greeting is None else live_greeting
            self.ai.start(model=model, voice=voice, backend_model=backend_model, live_greeting=self.live_greeting,
                          private_proxy_enabled=private_proxy_enabled)
            if wait_started and self.ai.receive().kind != "started":
                raise RuntimeError("mock Live startup failed")
        except Exception:
            try:
                if self.transport:
                    self.transport.close()
                elif self.ai:
                    self.ai.transport.close()
            finally:
                if self.sock:
                    self.sock.close()
                if self.server:
                    self.server.close()
            raise
        self.lock = threading.RLock()
        # Captured at startup, never switched back to primary within this AI
        # segment. Ordinary calls without an admitted factory are unchanged.
        self.reflection_selected = callable(self.ai._private_reflection_connect)
        # One automatic reconnection of an answered call whose Live session
        # became unusable (connection lost, session ended, repeated errors):
        # a new session continues the same AI segment, transcript and reception.
        self._reconnect_factory = (reconnect_factory if callable(reconnect_factory) and not self.reflection_selected
                                   and not synthetic_dialogue_observation else None)
        self._start_options = {'model': model, 'voice': voice, 'backend_model': backend_model,
                               'private_proxy_enabled': private_proxy_enabled}
        self._reconnect_lock = threading.Lock()
        self.reconnects_left = 1 if self._reconnect_factory else 0
        self.live_recovery = None
        self.retired_ais = []
        # Installed by the incoming console: the reception's current fields as
        # text, given to the new session together with the conversation.
        self.reconnect_context = None
        self.reflection = None
        self.packets = 0
        self.input_sent = 0
        self.active = True
        self.address = None
        self.error = None
        self.route_error = None
        self.first_route_fault = None
        self.last_input_received = None
        self.last_input_sent = None
        self.stopped = threading.Event()
        self.receive_stopped = threading.Event()
        self.finalizer = None
        self.input_queue = queue.Queue(maxsize=25)
        self.input_queue_created = md.clock()
        self.input_dropped = 0
        self.input_cleared = 0
        self.input_highwater = 0
        self.input_max_wait_ms = 0.0
        self.pre_address_dropped_bytes = 0
        self.pre_address_audio = bytearray()
        self.first_voiced_output = False
        self.output_audio_bytes = 0
        self.output_to_bridge_bytes = 0
        self.output_tracking = False
        self.output_sequence = 0
        # Local receive/send order, not a provider utterance ID or proof that
        # the remote caller heard the audio. Old entries are simply unavailable.
        self.output_timeline = deque(maxlen=8192)
        # Opted in only by the in-process synthetic caller. Hashes are bounded,
        # never persisted, and do not claim human hearing or ASR recognition.
        self.dialogue_output_anchors = synthetic_dialogue_observation
        self.dialogue_anchors = deque(maxlen=8192)
        # Only the in-process synthetic dialogue may defer its receiver until
        # the bound reception and output observers have been installed.
        self._dialogue_receive_ready = threading.Event() if synthetic_dialogue_observation else None
        self.delivery_health = None
        self.input_speech_epoch = 0
        self.last_input_speech = 0.0
        self.last_output_send = 0.0
        self.output_voice_epoch = 0
        self.last_output_voice = 0.0
        self.live_input_voiced_frames = 0
        self.live_input_last_voiced = None
        self.sender_stopped = threading.Event()
        self.primary_started = threading.Event()
        self.startup_ready = threading.Event()
        if self.ai.state == "active":
            self.primary_started.set()
            self.startup_ready.set()
        self.initialized = threading.Event()
        self.sender = threading.Thread(target=self.send_input, daemon=True)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.receiver = threading.Thread(target=self.receive, daemon=True)
        try:
            if self.sock is None:
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                self.sock.bind(("127.0.0.1", 0))
            self.sock.settimeout(0.1)
            if self.reflection_selected and self.ai.state == 'active':
                self._attach_reflection()
            for thread in (self.sender, self.thread, self.receiver):
                thread.start()
            self.initialized.set()
        except Exception:
            self.stopped.set(); self.sender_stopped.set(); self.receive_stopped.set()
            self.initialized.set()
            for thread in (self.sender, self.thread, self.receiver):
                if thread.ident is not None:
                    thread.join(timeout=1)
            if self.sock:
                self.sock.close()
            if self.reflection is not None:
                self.reflection.close()
            try:
                self.ai.close(timeout=0.5)
            except (OSError, ValueError, RuntimeError, ConnectionClosed, KeyError, TypeError):
                pass
            finally:
                if self.server:
                    self.server.close()
            raise

    @property
    def port(self):
        return self.sock.getsockname()[1]

    def output_dropped(self):
        if self.server:
            return self.server.engine.dropped
        return getattr(self.transport, "dropped", None)

    def enable_output_tracking(self, delivery_health=None):
        with self.lock:
            self.delivery_health = delivery_health
            self.output_tracking = True
            self.ai.transcript_observer = self._observe_transcript

    def release_dialogue_observation(self):
        if self._dialogue_receive_ready is not None:
            with self.lock:
                if not self.output_tracking:
                    raise ValueError("synthetic dialogue observation unavailable")
                self._dialogue_receive_ready.set()

    def _observe_transcript(self, event):
        with self.lock:
            if self.output_tracking and not event.received_after_gate:
                self.output_timeline.append(("caller" if event.kind == "caller_text" else "assistant",
                                             event.arrival_sequence, event.text, self._delivery_health(), time.monotonic()))

    def _delivery_health(self):
        return self.delivery_health() if self.delivery_health else {"kind": "not-applicable"}

    def _send_output(self, data, address):
        # Called under the route lock. Tagged packets keep their individual
        # identity even when Rust merges or splits them into 20 ms frames.
        voiced = len(data) % 2 == 0 and sum(1 for (sample,) in struct.iter_unpack('<h', data) if abs(sample) >= 1200) >= 8
        if self.output_tracking:
            sequence = self.output_sequence + 1
            self.sock.sendto(b"DMO1" + struct.pack("!Q", sequence) + data, address)
            self.output_sequence = sequence
            anchor = None
            if self.dialogue_output_anchors and voiced:
                sent_at = time.monotonic()
                # One complete voiced 32-sample anchor; callers match this
                # digest against actual received PCM, including frame joins.
                flags = [abs(value) >= 1200 for (value,) in struct.iter_unpack("<h", data)]
                count = sum(flags[:32])
                for start in range(len(flags) - 31):
                    if count >= 8:
                        anchor = hashlib.sha256(data[start * 2:start * 2 + 64]).digest()
                        break
                    if start + 32 < len(flags):
                        count += flags[start + 32] - flags[start]
            self.output_timeline.append(("audio", sequence, self._delivery_health(), voiced))
            if anchor is not None:
                self.dialogue_anchors.append((sequence, sent_at, anchor))
        else:
            self.sock.sendto(data, address)
        self.output_to_bridge_bytes += len(data)
        self.last_output_send = time.monotonic()
        if voiced:
            self.output_voice_epoch += 1
            self.last_output_voice = self.last_output_send

    def _deliver_output(self, audio):
        """Feed a single selected source into the existing bounded UDP relay."""
        self.output_audio_bytes += len(audio)
        if not self.first_voiced_output and any(abs(sample) >= 500 for (sample,) in struct.iter_unpack('<h', audio)):
            self.first_voiced_output = True
        for offset in range(0, len(audio), 4096):
            with self.lock:
                stopped = self.ai._managed_response_stop
                if not (self.active and self.address and not (stopped and stopped.stop_event.is_set())):
                    if self.active and not self.address:
                        if self.live_greeting:
                            remaining = audio[offset:]
                            if len(self.pre_address_audio) + len(remaining) > 32000:
                                raise ValueError('Live pre-address output capacity exceeded')
                            self.pre_address_audio.extend(remaining)
                        else:
                            self.pre_address_dropped_bytes += len(audio) - offset
                    break
                self._send_output(audio[offset:offset + 4096], self.address)

    def _attach_reflection(self):
        from private_audio import ReflectedRelay
        self.ai.startup_diagnostic.sideband_begin()
        try:
            connection = self.ai._private_reflection_connect(self.ai.session_id)
        except Exception as error:
            self.ai.startup_diagnostic.sideband_end(error)
            raise
        self.ai.startup_diagnostic.sideband_end()
        relay = ReflectedRelay(connection, self._deliver_output,
                               lambda: self.gate('reflected Live route unavailable', fault_code='live-receive'),
                               observe_managed=self.ai.observe_managed_response)
        with self.lock:
            accepted = self.active and self.reflection is None
            if accepted:
                self.reflection = relay
        if not accepted:
            relay.close()
            raise RuntimeError('reflected Live route retired')

    def completion_observation(self):
        with self.lock:
            return {"active": self.active, "output_sequence": self.output_sequence,
                    "last_output_send": self.last_output_send, "input_speech_epoch": self.input_speech_epoch,
                    "last_input_speech": self.last_input_speech, "timeline": list(self.output_timeline),
                    "output_voice_epoch": self.output_voice_epoch, "last_output_voice": self.last_output_voice,
                    "live_input_voiced_frames": self.live_input_voiced_frames,
                    "live_input_last_voiced": self.live_input_last_voiced,
                    "delivery": self._delivery_health()}

    def dialogue_audio_observation(self):
        """In-process, bounded PCM anchors paired with the existing timeline."""
        with self.lock:
            return {"timeline": list(self.output_timeline), "anchors": list(self.dialogue_anchors)}

    @staticmethod
    def text_output_context(text, events):
        """Bound a quoted text span to following local output, not earlier speech.

        This is a conservative receive/send association, not a provider text/PCM
        alignment. In particular, audio preceding the last quoted delta cannot
        by itself establish that a later text-only suffix was sent.
        """
        parts = [(index, item) for index, item in enumerate(events) if item[0] == "assistant"]
        joined = "".join(item[2] for _, item in parts)
        if not text or joined.count(text) != 1:
            return None
        start, end, position, spans, indices = joined.index(text), joined.index(text) + len(text), 0, [], []
        for index, item in parts:
            left, right = max(start, position), min(end, position + len(item[2]))
            if left < right:
                spans.append({"sequence": item[1], "start": left - position, "end": right - position})
                indices.append(index)
            position += len(item[2])
        stop = next((index for index, _ in parts if index > indices[-1]), len(events))
        audio = [(index, item) for index, item in enumerate(events)
                 if indices[0] < index < stop and item[0] == "audio"]
        if not audio or audio[-1][0] < indices[-1]:
            return None
        return {"text_spans": spans, "output_first": audio[0][1][1], "output_last": audio[-1][1][1],
                "delivery_before": audio[0][1][2]}

    def confirmation_context(self, question, spans, diagnostic=None):
        """Locate a single question and the bounded local output interval at reply time."""
        def rejected(stage):
            if diagnostic is not None:
                diagnostic["stage"] = stage
            return None
        with self.lock:
            events = list(self.output_timeline)
            first = spans[0][0]
            answer = next((i for i, item in enumerate(events)
                           if item[0] == "caller" and item[1] == first), None)
            if answer is None:
                return rejected("answer-not-retained")
            last_answer = next((item for item in events[answer:] if item[0] == "caller" and item[1] == spans[-1][0]), None)
            if last_answer is None:
                return rejected("answer-end-not-retained")
            # A provider may split a single caller turn across many deltas;
            # the quoted evidence can begin in a later delta. Do not mistake
            # an earlier delta of that same turn for the previous caller turn.
            answer_start = answer
            while True:
                previous = next((i for i in range(answer_start - 1, -1, -1)
                                 if events[i][0] in {"caller", "assistant"}), None)
                if (previous is None or events[previous][0] != "caller" or
                        events[previous][1] + 1 != events[answer_start][1]):
                    break
                answer_start = previous
            preceding = next((i for i in range(answer_start - 1, -1, -1) if events[i][0] == "caller"), -1)
            section = events[preceding + 1:answer_start]
            parts = [item for item in section if item[0] == "assistant"]
            text = "".join(item[2] for item in parts)
            if diagnostic is not None:
                # References only: never persist the model-supplied question or
                # arbitrary text. A candidate interval is not delivery proof.
                diagnostic["assistant_spans"] = [
                    {"sequence": item[1], "start": 0, "end": len(item[2])}
                    for item in parts[:100] if item[2]]
                diagnostic["assistant_spans_truncated"] = len(parts) > 100
                diagnostic["question_spans"] = []
            if not question or text.count(question) != 1:
                return rejected("question-not-unique")
            if diagnostic is not None:
                start, end, position = text.index(question), text.index(question) + len(question), 0
                question_spans = []
                for item in parts:
                    left, right = max(start, position), min(end, position + len(item[2]))
                    if left < right:
                        question_spans.append({"sequence": item[1], "start": left - position, "end": right - position})
                    position += len(item[2])
                diagnostic["question_spans"] = question_spans[:100]
                diagnostic["question_spans_truncated"] = len(question_spans) > 100
                candidate = self.text_output_context(question, section)
                if candidate is not None:
                    diagnostic["output_candidate"] = {"first": candidate["output_first"], "last": candidate["output_last"]}
            # Two different questions in the same assistant turn cannot share
            # an unqualified yes. This is intentionally not an ASR assertion.
            if len(re.findall(r"(?:か(?=[。．、,\s?？]|$)[。．\s]*[?？]*|[?？]+)", text)) > 1:
                return rejected("multiple-questions")
            # An affirmative shared recap followed by a different question is
            # not the target of an unqualified reply, even when the recap has
            # no question mark and the later question is the only one counted.
            if re.search(r'という(?:こと|内容)ですね', question) and re.search(
                    r'(?:か(?=[。．、,\s?？]|$)[。．\s]*[?？]*|[?？]+)', text):
                return rejected("recap-followed-by-question")
            output = self.text_output_context(question, section)
            if output is None:
                return rejected("output-interval-unavailable")
            before, after = output["delivery_before"], events[answer][3]
            if before.get("kind") == "external-pcm" or after.get("kind") == "external-pcm":
                if not (before.get("healthy") and after.get("healthy")):
                    return rejected("delivery-unhealthy")
                if before.get("discard") != after.get("discard") or after.get("output_forwarded", 0) <= before.get("output_forwarded", 0):
                    return rejected("delivery-changed")
            # The backend may quote only the recap. Rust must also see later
            # statements from this actual assistant turn, not a cropped quote
            # that could hide a correction. Output/spans still bind the quote.
            return {"question_context": text, "question_spans": output["text_spans"], "answer_spans": [
                         {"sequence": seq, "start": start, "end": stop} for seq, start, stop in spans],
                    "output_first": output["output_first"], "output_last": output["output_last"],
                    "delivery_before": before, "delivery_at_reply": after,
                    "answer_observed_at": last_answer[4]}

    def run(self):
        self.initialized.wait()
        while not self.stopped.is_set():
            try:
                data, address = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError as error:
                if not self.stopped.is_set():
                    self.gate(f"mock peer receive: {md.exception_class(error)}", fault_code='input-udp-receive', fault_exception=error)
                return
            try:
                with self.lock:
                    if self.active:
                        self.packets += 1
                        self.last_input_received = time.monotonic()
                        self.address = address
                        if len(data) % 2 == 0 and sum(1 for (sample,) in struct.iter_unpack("<h", data) if abs(sample) >= 1200) >= 8:
                            self.input_speech_epoch += 1
                            self.last_input_speech = time.monotonic()
                        # Live may speak before the bridge learns its return
                        # address. Release the bounded prefix in wire order.
                        if self.pre_address_audio:
                            for offset in range(0, len(self.pre_address_audio), 4096):
                                part = self.pre_address_audio[offset:offset+4096]
                                self._send_output(part, address)
                            self.pre_address_audio.clear()
                        try:
                            self.input_queue.put_nowait((time.monotonic(), data))
                            self.input_highwater = max(self.input_highwater, self.input_queue.qsize())
                        except queue.Full as error:
                            self.input_dropped += 1
                            self.gate("mock Live input queue overflow", fault_code='input-queue-overflow', fault_exception=error)
                            return
            except (OSError, ValueError, RuntimeError, ConnectionClosed, KeyError, TypeError) as error:
                self.gate(f"mock peer input: {md.exception_class(error)}", fault_code='input-queue-or-udp', fault_exception=error)
                return

    def send_input(self):
        self.initialized.wait()
        next_send = 0.0
        while not self.sender_stopped.is_set():
            try:
                queued_at, data = self.input_queue.get(timeout=0.05)
            except queue.Empty:
                continue
            if self.sender_stopped.is_set():
                self.input_cleared += 1
                return
            try:
                if not self.startup_ready.is_set():
                    remaining = max(0, queued_at + 0.5 - time.monotonic())
                    if not self.startup_ready.wait(remaining):
                        self.input_max_wait_ms = max(self.input_max_wait_ms, (time.monotonic() - queued_at) * 1000)
                        self.input_dropped += 1
                        self.gate("mock Live session startup input wait exceeded 500ms", fault_code='startup-input-timeout')
                        return
                if self.sender_stopped.is_set():
                    self.input_cleared += 1
                    return
                if self.sender_stopped.wait(max(0, next_send - time.monotonic())):
                    self.input_cleared += 1
                    return
                sent_at = time.monotonic()
                wait = sent_at - queued_at
                self.input_max_wait_ms = max(self.input_max_wait_ms, wait * 1000)
                if wait > 0.5:
                    self.input_dropped += 1
                    self.gate("mock Live input queue latency exceeded 500ms", fault_code='input-queue-stale')
                    return
                current = self.ai
                try:
                    accepted = current.append_audio(data)
                except (OSError, ValueError, RuntimeError, ConnectionClosed, KeyError, TypeError):
                    if self.sender_stopped.is_set() or not self._reconnect(current, 'live-input-send'):
                        raise
                    self._drop_input_after_reconnect()
                    next_send = 0.0
                    continue
                if not accepted:
                    if self.sender_stopped.is_set():
                        self.input_cleared += 1
                        return
                    if self.ai is not current or (current.state != 'active' and
                                                  self._reconnect(current, 'live-input-send')):
                        self._drop_input_after_reconnect()
                        next_send = 0.0
                        continue
                    self.input_dropped += 1
                    self.gate("mock Live rejected captured input", fault_code='input-rejected')
                    return
                # The same threshold as the incoming activity observer, but at
                # the actual Live send boundary after queue/drop decisions.
                if len(data) % 2 == 0 and sum(1 for (sample,) in struct.iter_unpack('<h', data) if abs(sample) >= 1200) >= 8:
                    with self.lock:
                        self.live_input_voiced_frames += 1
                        self.live_input_last_voiced = sent_at
                self.input_sent += 1
                self.last_input_sent = time.monotonic()
                # A blocked send can complete long after sent_at. Pace from its
                # completion too, so the next queued frame cannot follow at once.
                next_send = max(next_send + 0.02, time.monotonic() + 0.019)
            except (OSError, ValueError, RuntimeError, ConnectionClosed, KeyError, TypeError) as error:
                self.gate(f"Live input send: {md.exception_class(error)}", fault_code='live-input-send', fault_exception=error)
                return

    def receive(self):
        self.initialized.wait()
        if self._dialogue_receive_ready is not None:
            deadline = time.monotonic() + self.DIALOGUE_OBSERVATION_WAIT_SECONDS
            while not self._dialogue_receive_ready.wait(max(0, min(.05, deadline - time.monotonic()))):
                if self.receive_stopped.is_set():
                    return
                if time.monotonic() >= deadline:
                    self.ai.startup_diagnostic.fail(code="timeout")
                    self.gate("synthetic dialogue observation timeout", fault_code="startup-input-timeout")
                    return
            if self.receive_stopped.is_set():
                return
        while not self.receive_stopped.is_set():
            failed = self.ai
            try:
                event = failed.receive(0.05)
            except TimeoutError:
                continue
            except (OSError, ValueError, RuntimeError, ConnectionClosed, KeyError, TypeError) as error:
                detail = getattr(error, '_denwamate_receive_diagnostic', None)
                # A lost connection, an ended session or recurring errors: one
                # new session continues the call. An unusable account stops it.
                if (getattr(error, '_denwamate_disposition', None) != 'stop' and
                        self._reconnect(failed, 'live-receive')):
                    continue
                # Preserve a known local classification, never an exception or
                # provider message from an unrelated receive/callback failure.
                label = (detail['branch'] if md.valid_live_receive(detail) else 'unknown')
                code = (detail['server_code'] if label == 'server_error' else None)
                description = f"Live receive: {label}" + (f" ({code})" if code else '')
                self.gate(description, fault_code='live-receive', fault_exception=error)
                return
            if event.kind == "started":
                self.primary_started.set()
                if self.reflection_selected:
                    try:
                        # One factory invocation only, for this session ID. The
                        # sideband receiver ignores duplicated tool/usage events.
                        self._attach_reflection()
                    except Exception:
                        # An attachment retired by an earlier gate is not a
                        # provider failure. Never retain an exception message.
                        with self.lock:
                            active = self.active
                            if active:
                                self.ai.startup_diagnostic.fail(code='sideband_unavailable')
                        if active:
                            self.gate('reflected Live route unavailable', fault_code='live-receive')
                        return
                self.startup_ready.set()
            if event.kind == "closed":
                if self._reconnect(failed, 'live-closed-active'):
                    continue
                self.gate("mock Live closed while audio route was active", fault_code='live-closed-active')
                return
            if event.kind == "audio" and event.audio:
                if self.reflection_selected:
                    # Never play primary alongside or after the reflected route.
                    continue
                try:
                    self._deliver_output(event.audio)
                except (OSError, ValueError) as error:
                    self.gate(f"mock peer send: {md.exception_class(error)}", fault_code='output-udp-send', fault_exception=error)
                    return

    def _drop_input_after_reconnect(self):
        # Caller audio queued while the session was replaced is stale; the new
        # session starts from current audio rather than tripping the 500 ms check.
        while True:
            try:
                self.input_queue.get_nowait()
                self.input_cleared += 1
            except queue.Empty:
                break

    def total_usage_seconds(self):
        """Live usage of this call over every session; None while any is unknown."""
        values = [ai.usage_seconds for ai in (*self.retired_ais, self.ai)]
        return None if any(value is None for value in values) else sum(values)

    def _reconnect_instructions(self, old):
        lines = []
        with old._transcript_lock:
            items = list(old._frozen_transcripts if old._frozen_transcripts is not None else old.transcripts)
        for item in items:
            speaker = "相手" if item.kind == "caller_text" else "AI"
            if lines and lines[-1][0] == speaker:
                lines[-1][1].append(item.text)
            else:
                lines.append((speaker, [item.text]))
        conversation = "\n".join(f"{speaker}: {''.join(parts)}" for speaker, parts in lines)[-3000:]
        context = ""
        if callable(self.reconnect_context):
            try:
                value = self.reconnect_context()
                context = value if isinstance(value, str) else ""
            except Exception:
                context = ""
        return ("通信の都合で、同じ電話の受付を新しい接続で続けています。もう一度挨拶したり名乗り直したりせず、"
                "接続のことには触れずに、直前の話の続きから自然に応対してください。"
                + ("\nこれまでの会話（最後が最新）:\n" + conversation if conversation else "")
                + ("\n" + context if context else ""))

    def _reconnect(self, failed, cause):
        """Replace an unusable Live session once, during an answered call. True if self.ai works."""
        with self._reconnect_lock:
            if self.ai is not failed:
                return True  # Another thread already replaced it.
            if (not self.active or self.reconnects_left <= 0 or self._reconnect_factory is None or
                    not self.primary_started.is_set() or self.receive_stopped.is_set()):
                return False
            self.reconnects_left -= 1
            at = md.clock()
            new = None
            try:
                new = self._reconnect_factory()
                for name in ('reception_fragment', 'reception_proposal', 'reception_complete_hook',
                             'transcript_observer', 'transcript_archive', 'reception_diagnostic_observer',
                             'pc_fixed_reception'):
                    if hasattr(failed, name):
                        setattr(new, name, getattr(failed, name))
                # The same AI segment continues: its transcript, numbering and
                # recorded errors and observations carry over.
                new.ai_segment_id = failed.ai_segment_id
                with failed._transcript_lock:
                    new.transcripts.extend(failed.transcripts)
                    new.transcript_count = failed.transcript_count
                    new.transcript_after_gate_count = failed.transcript_after_gate_count
                    new.transcript_revision = failed.transcript_revision
                new.live_errors = failed.live_errors
                new._live_error_count = 0
                with failed._observation_lock:
                    new._observation_counts = dict(failed._observation_counts)
                    new._observation_rejections = dict(failed._observation_rejections)
                    new._observation_pending_reasons = dict(failed._observation_pending_reasons)
                new.start(live_greeting=False, **self._start_options)
                deadline = time.monotonic() + 10
                while True:
                    try:
                        event = new.receive(max(0.01, min(0.5, deadline - time.monotonic())))
                    except TimeoutError:
                        if time.monotonic() >= deadline or not self.active:
                            raise RuntimeError("replacement Live session did not start") from None
                        continue
                    if event.kind == "started":
                        break
                new.append_instructions(self._reconnect_instructions(failed), "denwamate_reconnect_context")
            except Exception:
                self.live_recovery = {**at, 'cause': cause, 'result': 'failed'}
                if new is not None:
                    try:
                        new.transport.close()
                    except Exception:
                        pass
                return False
            with self.lock:
                if not self.active:
                    try:
                        new.transport.close()
                    except Exception:
                        pass
                    return False
                # Its connection was lost or its session ended: its own close is
                # not awaited by the call's finalization (its usage stays unknown).
                failed.retired_by_reconnect = True
                self.retired_ais.append(failed)
                self.ai = new
                self.transport = new.transport
                self.live_recovery = {**at, 'cause': cause, 'result': 'reconnected'}
            failed.stop_audio(resolve_pending=False)
            def retire():
                # Best effort: the old session's final usage, if it still answers.
                try:
                    failed.close(timeout=2)
                except Exception:
                    try:
                        failed.transport.close()
                    except Exception:
                        pass
            threading.Thread(target=retire, daemon=True).start()
            return True

    def finalize(self):
        if self.reflection is not None:
            self.reflection.close()
        self.sender.join(timeout=0.7)
        if self.sender.is_alive() and hasattr(self.transport, "abort"):
            self.transport.abort()
            self.sender.join(timeout=1)
        # The receiver may still be retiring an attachment and its relay.
        # Wait within the bounded cleanup window before abandoning the primary
        # close/usage drain; the trial watchdog remains the outer deadline.
        self.receiver.join(timeout=self.SIDEBAND_RETIRE_WAIT_SECONDS)
        if self.sender.is_alive():
            self.error = self.error or "mock Live sender did not stop"
            self.ai.state = "finalization-unconfirmed"
            try:
                self.transport.close()
            finally:
                if self.server:
                    self.server.close()
            return
        if self.receiver.is_alive():
            self.error = self.error or "mock Live receiver did not stop"
            self.ai.state = "finalization-unconfirmed"
            try:
                if hasattr(self.transport, "abort"):
                    self.transport.abort()
                self.transport.close()
            finally:
                if self.server:
                    self.server.close()
            return
        try:
            self.ai.close(timeout=self.FINALIZATION_WAIT_SECONDS)
        except (OSError, ValueError, RuntimeError, ConnectionClosed, KeyError, TypeError) as error:
            self.error = self.error or f"Live finalization: {md.exception_class(error)}"
            self.ai.state = "finalization-unconfirmed"
        finally:
            if self.server:
                self.server.close()

    def media_queue_snapshot(self):
        with self.lock:
            return {**md.clock(), 'created_at_ms': self.input_queue_created['at_ms'],
                    'created_monotonic_ms': self.input_queue_created['monotonic_ms'],
                    'queued': self.input_queue.qsize(), 'capacity': self.input_queue.maxsize,
                    'dropped': self.input_dropped, 'cleared': self.input_cleared,
                    'packets': self.packets, 'input_sent': self.input_sent,
                    'last_input_received_ms': md.millis(self.last_input_received),
                    'last_input_sent_ms': md.millis(self.last_input_sent),
                    'last_output_sent_ms': md.millis(self.last_output_send)}

    def gate(self, error=None, *, fault_code='route-unspecified', fault_exception=None):
        with self.lock:
            if error is not None:
                self.error = self.error or str(error)
            if not self.active:
                return
            if error is not None and self.first_route_fault is None:
                self.first_route_fault = {**md.fault('live-peer', fault_code, fault_exception),
                                          'live_queue': self.media_queue_snapshot()}
            # Only a failure of the active route can end the current call.
            # Retired in-flight sends and finalization may fail independently
            # while the human route is already carrying media.
            self.route_error = self.error
            self.active = False
            self.gated_at_ns = time.monotonic_ns()
            self.ai.startup_diagnostic.sideband_retire()
            if self.reflection is not None:
                self.reflection.stopped.set()
            self.pre_address_audio.clear()
            # Do not wait for a proposal callback while holding route/owner
            # locks. The receiver/finalizer retires pending results after the
            # immediate local gate, before session.close.
            self.ai.stop_audio(resolve_pending=False)
            self.primary_started.set()
            self.startup_ready.set()
            self.receive_stopped.set()
            self.sender_stopped.set()
            while True:
                try:
                    self.input_queue.get_nowait()
                    self.input_cleared += 1
                except queue.Empty:
                    break
            self.finalizer = threading.Thread(target=self.finalize, daemon=True)
            self.finalizer.start()

    def close(self):
        self.gate()
        self.stopped.set()
        self.thread.join(timeout=1)
        if self.finalizer:
            self.finalizer.join(timeout=self.FINALIZER_JOIN_SECONDS)
            if self.finalizer.is_alive():
                if hasattr(self.transport, "abort"):
                    self.transport.abort()
                if self.server:
                    self.server.abort()
                self.finalizer.join(timeout=1)
        self.sock.close()


# Preserve the existing injection seam and its callers; actual trials use the
# transport-neutral name and never publish this engine through the mock UI.
MockPeer = LiveMediaPeer


class Console:
    public_mock_only = True

    def opening_note(self):
        return "ローカル専用。電話回線・OpenAIには接続しません。"

    def transport_mode(self):
        return self.mock_transport

    def make_peer(self, scenario, mode):
        return MockPeer("prompt" if scenario == "speech" else None, transport_mode=mode, wait_started=False)

    def ai_label(self, mode, scenario):
        return f"Live契約mock・{'実ローカルWebSocket' if mode == 'websocket' else 'メモリ内'}・{'固定合成発話' if scenario == 'speech' else '合成トーン'}（非課金）"

    def ai_event_kind(self):
        return "模擬AI応対"

    def ai_description(self):
        return "模擬AI応対"

    def human_observation_note(self):
        return "双方向媒体とWorklet再生を観測。有人区間は録音・文字起こししません。"

    def result_interpretation(self):
        return "合成媒体・別投入テキストの試験結果。認識・理解・聴取品質の証明ではありません。"

    def phone_label(self):
        return "模擬SIP（実Asterisk）"

    def __init__(self, workspace, mock_transport="memory", human_factory=None):
        self.workspace = workspace
        if mock_transport not in {"memory", "websocket"}:
            raise ValueError("unknown mock transport")
        self.mock_transport = mock_transport
        self.lock = threading.RLock()
        self.action_lock = threading.Lock()
        self.cancel = threading.Event()
        self.human = (BrowserPeer if human_factory is None else human_factory)()
        self.call = None
        self.state = "idle"
        self.handoff = "未要求"
        self.ending = None
        self.scenario = "tone"
        self.summary = None
        self.events = deque(maxlen=60)
        self.fields = {"name": "未取得", "purpose": "未取得", "callback": "未取得"}
        self.serial = 0
        self.closed = False
        self.pending_processes = []
        self.binary = workspace / "bridge"
        try:
            prebuilt = prebuilt_bridge()
            if prebuilt is not None:
                shutil.copyfile(prebuilt, self.binary)
                self.binary.chmod(0o700)
            else:
                args = [str(lab.RUSTC), "--edition=2021", str(lab.ROOT / "src/main.rs"), "-o", str(self.binary)]
                compiler = subprocess.Popen(args, env=lab.ENV)
                try:
                    code = compiler.wait(timeout=90)
                except subprocess.TimeoutExpired:
                    _UNCONFIRMED_COMPILERS.append((compiler, workspace))
                    print("compiler exit unconfirmed; held pid=" + str(compiler.pid) + " workspace=" + str(workspace), file=sys.stderr)
                    raise
                if code:
                    raise subprocess.CalledProcessError(code, args)
        except BaseException:
            self.human.close()
            raise
        self.event("待機", self.opening_note())

    def event(self, kind, text):
        with self.lock:
            self.serial += 1
            self.events.append({"id": self.serial, "time": time.strftime("%H:%M:%S"), "kind": kind, "text": text})

    def status(self):
        with self.lock:
            call = self.call
            mode = call["mock_transport"] if call else self.transport_mode()
            scenario = call["scenario"] if call else self.scenario
            return {"state": self.state, "handoff": self.handoff, "end_reason": self.ending,
                     "phone": self.phone_label(), "ai": self.ai_label(mode, scenario),
                     "mock_transport": mode,
                      "scenario": scenario, "summary": copy.deepcopy(self.summary),
                     "mobile_observation": call["mobile_binding"].snapshot() if call and call.get("mobile_binding") else None,
                    "human": self.human.status(), "fields": dict(self.fields), "events": copy.deepcopy(list(self.events)),
                    "asterisk": bool(call and call["asterisk"].poll() is None),
                    "rust": bool(call and call["bridge"].poll() is None),
                      "ai_packets": call["ai"].packets if call else 0,
                        "ai_input_dropped": call["ai"].input_dropped if call else 0,
                       "ai_input_cleared": call["ai"].input_cleared if call else 0,
                       "ai_input_highwater": call["ai"].input_highwater if call else 0,
                       "ai_input_max_wait_ms": round(call["ai"].input_max_wait_ms, 2) if call else 0,
                       "ai_pre_address_dropped_bytes": call["ai"].pre_address_dropped_bytes if call else 0,
                       "ai_error": call["ai"].error if call else None,
                       "ai_output_dropped": call["ai"].output_dropped() if call else 0,
                     "old_ai_gated": bool(call and not call["ai"].active),
                     "ai_finalization": call["ai"].ai.state if call else None,
                    "scope": "実電話・実AI・実ヘッドセット品質・Windows/WSL2は未検証"}

    def start_call(self, scenario="tone"):
        if self.call or self.state == "starting":
            raise ValueError("試験通話は既に進行中です")
        if scenario not in {"tone", "speech"}:
            raise ValueError("unknown synthetic audio scenario")
        self.scenario, self.summary = scenario, None
        self.state, self.ending, self.handoff = "starting", None, "未要求"
        self.fields = {key: "未取得" for key in self.fields}
        self.event("着信", "架空SIP端点から模擬着信を開始")
        mode = self.transport_mode()
        directory = Path(tempfile.mkdtemp(prefix="call-", dir=self.workspace))
        processes = []
        self.pending_processes = processes
        caller = sip = log = media = ai = None
        try:
            ai, bridge, audio_port, control_port = self.prepare_media(directory, scenario, processes)
            sip_port = lab.reserve_port(socket.SOCK_DGRAM)
            rtp_port = 20000 + (lab.reserve_port(socket.SOCK_DGRAM) % 18000) * 2
            lab.config(directory, sip_port, rtp_port, audio_port)
            log_path = directory / "asterisk.log"
            log = log_path.open("w", encoding="utf-8")
            asterisk = lab.start_asterisk(directory, log)
            processes.append(asterisk)
            lab.wait_for(lambda: self.cancel.is_set() or "Asterisk Ready." in log_path.read_text(errors="replace") or asterisk.poll() is not None, 15, "Asterisk startup timed out")
            if self.cancel.is_set():
                raise InterruptedError("test stop requested")
            lab.check(asterisk.poll() is None, "Asterisk exited")
            media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            media.bind(("127.0.0.1", 0))
            observation = {}
            sip, local_port, call_id, to, ast_rtp = lab.start_sip(sip_port, media, cancel=self.cancel, observation=observation)
            lab.require_loopback_udp(asterisk.pid, sip_port)
            lab.require_loopback_udp(asterisk.pid, ast_rtp)
            caller = lab.RtpCaller(media, ("127.0.0.1", ast_rtp), source=ClipCycle("caller") if scenario == "speech" else None)
            if not ai.startup_ready.wait(2) or ai.ai.state != "active" or ai.route_error:
                raise RuntimeError("mock Live session startup failed or timed out")
            if self.cancel.is_set():
                raise InterruptedError("test stop requested")
            # Diagnostic signal only. Retain at most 10 seconds, never a recording.
            caller.received = deque(maxlen=500)
            self.call = {"asterisk": asterisk, "bridge": bridge, "ai": ai, "caller": caller,
                         "call_record_id": str(uuid.uuid4()),
                         "mock_transport": mode, "scenario": scenario,
                         "sip": sip, "local_port": local_port, "call_id": call_id, "to": to,
                         "sip_port": sip_port, "control_port": control_port, "log": log,
                         "directory": directory, "since": time.monotonic(), "observation": observation}
            self.state = "greeting"
            self.event("応答", "SIP 200/ACK。Liveの挨拶・発声・聴取は未確認。" if getattr(self, "live_mode", False)
                       else "SIP 200/ACK。入力取得後にRustから固定挨拶を送出します。聴取は未確認。")
            self.event("試験素材", "架空の日本語合成発話を媒体として反復。受付文字は別投入です。" if scenario == "speech" else "530/660/900 Hzの合成トーンで媒体を診断")
            threading.Thread(target=self.monitor, args=(self.call,), daemon=True).start()
        except Exception:
            if caller:
                caller.close()
            elif media:
                media.close()
            if sip:
                sip.close()
            for process in reversed(processes):
                self.terminate(process)
                if process.stdout is not None:
                    process.stdout.close()
            if ai:
                ai.close()
                if ai.input_dropped or ai.input_cleared or ai.route_error:
                    self.event("媒体破棄", f"起動中 input_dropped={ai.input_dropped} input_cleared={ai.input_cleared} "
                               f"max_wait_ms={ai.input_max_wait_ms:.1f} 原因={ai.route_error or '起動中断'}")
            if log:
                log.close()
            import shutil
            shutil.rmtree(directory)
            self.state = "ended" if self.cancel.is_set() else "fault"
            self.ending = "test-stop" if self.cancel.is_set() else "startup-fault"
            self.event("試験停止" if self.cancel.is_set() else "障害", "模擬通話の起動を終了。端点は解放しました。")
            raise
        finally:
            self.pending_processes = []

    def prepare_media(self, directory, scenario, processes, audio_uuid=None, deferred_ai_port=None):
        """Common bounded media/session preparation, independent of telephony."""
        ai, bridge = None, None
        try:
            if deferred_ai_port is None:
                ai = self.make_peer(scenario, self.transport_mode())
            live = getattr(self, "live_greeting", getattr(self, "live_mode", False) or self.transport_mode() == "runner-injected")
            greeting = "--live-audio" if live else str(lab.ROOT / "fixtures/greeting.wav")
            args = [str(self.binary), "0", "0", str(ai.port if ai else deferred_ai_port), str(self.human.port), greeting]
            if audio_uuid is not None:
                args.append(audio_uuid)
            bridge = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            processes.append(bridge)
            startup = bridge.stdout.readline().strip()
            lab.check(startup == "READY", "Rust did not start: " + startup)
            ports = bridge.stdout.readline().strip().split()
            lab.check(len(ports) == 3 and ports[0] == "PORTS", "Rust listener ports were not announced")
            audio_port, control_port = map(int, ports[1:])
            lab.check(0 < audio_port <= 65535 and 0 < control_port <= 65535 and audio_port != control_port,
                      "Rust listener ports were invalid")
            return ai, bridge, audio_port, control_port
        except BaseException:
            if bridge:
                self.terminate(bridge)
                bridge.stdout.close()
            if ai:
                ai.close()
            raise

    def telephony_end_reason(self, call):
        return None

    def media_failure_reason(self, call):
        return "media-fault"

    def end_channel(self, call):
        lab.sip_bye(call["sip"], call["local_port"], call["call_id"], call["to"], call["sip_port"])
        return True

    def expect_channel_end(self, call):
        lab.send_control(call["control_port"], "EXPECT_BYE")

    def control(self, call, command):
        return lab.send_control(call["control_port"], command)

    def local_end_reason(self):
        return "local-bye"

    def response_owner_changed(self, call, owner):
        pass

    def before_ai_gate(self, call):
        pass

    def before_finish(self, call):
        pass

    def note_finish_request(self, call, reason, source, trigger=None):
        pass

    def note_media_monitor(self, call, telephony_reason):
        pass

    def request_finish(self, reason, source, trigger=None):
        if self.call:
            self.note_finish_request(self.call, reason, source, trigger)
        self.finish(reason)

    def after_bridge_stopped(self, call):
        pass

    def release_telephony(self, call):
        call["caller"].close()
        call["sip"].close()
        self.terminate(call["asterisk"])

    def release_call_files(self, call):
        call["log"].close()
        import shutil
        shutil.rmtree(call["directory"])

    def telephony_summary(self, call):
        return None

    def end_note(self, call, reason, confirmed):
        return f"{reason} / SIP BYE応答: {'200確認' if confirmed else '未確認'}"

    def restart_caller(self, call):
        call["caller"].restart_source()

    @staticmethod
    def terminate(process):
        if process.poll() is None:
            process.terminate()
        # Do not turn a bounded graceful shutdown into SIGKILL. The caller
        # must retain dependent resources if this wait is unconfirmed.
        process.wait(timeout=3)

    def monitor(self, call):
        while self.call is call:
            time.sleep(0.1)
            if self.call is not call:
                return
            telephony_reason = self.telephony_end_reason(call)
            if call["bridge"].poll() is None:
                try:
                    media = dict(item.split("=", 1) for item in lab.send_control(call["control_port"], "MEDIA").split())
                    previous = call["observation"]
                    for key, cause in MEDIA_DISCARD_CAUSES.items():
                        if int(media.get(key, "0")) > int(previous.get(key, "0")):
                            self.event("媒体破棄", f"{key}: {media[key]}（{cause}）")
                    call["observation"].update(media)
                    with self.lock:
                        live = getattr(self, "live_greeting", getattr(self, "live_mode", False) or self.transport_mode() == "runner-injected")
                        if (self.call is call and self.state == "greeting" and
                                (live or media.get("greeting_done") == "true") and not self.mobile_media_interrupted(call)):
                            self.state = "mock-ai"
                            first = int(media["first_input_ms"])
                            logs = (call["directory"] / "asterisk.log").read_text(errors="replace")
                            match = re.search(r"DENWAMATE_ANSWER_MS=(\d{13})", logs)
                            if match:
                                call["observation"]["asterisk_answer_ms"] = int(match.group(1))
                                gap = f"{first - int(match.group(1))}ms"
                            else:
                                gap = "未観測"
                            if live:
                                self.event(self.ai_event_kind(), "Liveセッション開始。挨拶の発声・再生・聴取は未確認。")
                            else:
                                self.event(self.ai_event_kind(), f"固定挨拶の媒体送出完了。Asterisk応答直後→初回取得 {gap}（取得前は未保全）。相手の聴取は未確認。")
                        if live and call["ai"].first_voiced_output and not call.get("live_voiced_observed"):
                            call["live_voiced_observed"] = True
                            self.event("Live音声観測", "Liveから有音PCMを受信。挨拶内容・再生・聴取は未確認。")
                except (OSError, ValueError):
                    pass
            if telephony_reason or call["bridge"].poll() is not None or call["asterisk"].poll() is not None or call["ai"].route_error:
                if self.action_lock.acquire(blocking=False):
                    try:
                        if self.call is call:
                            self.note_media_monitor(call, telephony_reason)
                            self.request_finish(telephony_reason or self.media_failure_reason(call), 'media-monitor')
                    finally:
                        self._release_action_lock()
                    return
                continue
            time_limit = call.get("time_limit", 120)
            if time_limit is not None and time.monotonic() - call["since"] > time_limit:
                if self.action_lock.acquire(blocking=False):
                    try:
                        if self.call is call:
                            self.request_finish("time-limit", 'time-limit-monitor')
                    finally:
                        self._release_action_lock()
                    return
                continue
            with self.lock:
                if self.call is call and self.state == "human" and not self.human.status()["ready"]:
                    self.handoff = "媒体切断・AIへ自動復帰しない"

    def handover(self):
        with self.lock:
            if not self.call or self.state != "mock-ai":
                raise ValueError(f"{self.ai_description()}中に交代できます")
            call = self.call
            if self.mobile_media_interrupted(call):
                return
            self.state, self.handoff = "preparing", "準備中"
        self.event("交代準備", "ブラウザ音声の準備・キュー破棄の応答を待機")
        prepared = self.human.prepare()
        with self.lock:
            if self.mobile_media_interrupted(call):
                return
            if not prepared:
                self.state, self.handoff = "mock-ai", "準備失敗・元応対を維持"
                self.event("交代失敗", f"人側音声を確認できず、{self.ai_description()}を維持")
                return
        try:
            lab.check(self.control(call, "PREPARE") == "prepared:human", "Rust preparation failed")
        except (OSError, ValueError, AssertionError):
            # PREPARE only marks the human endpoint ready; it does not freeze
            # reception, gate AI, or switch the route, even if its reply is
            # lost after being applied. Do not strand the controls in preparing
            # or claim that media is healthy when the response is unknown.
            with self.lock:
                if self.call is call and not self.mobile_media_interrupted(call):
                    self.state, self.handoff = "mock-ai", "準備未確認・交代は実行していません"
                    self.event("交代準備未確認", "Rustの準備応答を確認できません。通話状態を確認して再試行または終話してください。")
            raise
        # All preparation has succeeded. Gate and discard the old AI output
        # before the bridge switches. Failure after this point never auto-resumes AI.
        try:
            self.before_ai_gate(call)
        except (OSError, AssertionError, ValueError):
            # A possibly failed freeze cannot safely be treated as an intact
            # old route. Stop this relay and never auto-resume the old AI.
            call["ai"].gate()
            self.terminate(call["bridge"])
            with self.lock:
                self.state, self.handoff = "handoff-failed", "受付凍結未確認・AI停止を維持"
            return
        call["ai"].gate()
        try:
            lab.check(self.control(call, "HANDOFF") == "route:human", "Rust handoff failed")
            if self.scenario == "speech":
                self.restart_caller(call)
            self.event("旧AI経路停止", "旧入力を停止し、待機音声を破棄。session終了は別に確認します。")
            lab.wait_for(lambda: self.cancel.is_set() or self.mobile_media_interrupted(call) or (self.human.status()["to_browser"] >= 3 and self.human.status()["from_browser"] >= 3 and self.human.status()["played_frames"] >= 3),
                         4, "browser bidirectional media/playback was not observed")
            if self.cancel.is_set():
                raise InterruptedError("test stop requested")
        except InterruptedError:
            raise
        except Exception:
            with self.lock:
                if self.mobile_media_interrupted(call):
                    return
                self.state, self.handoff = "handoff-failed", "切替後の媒体未確認・AI停止を維持"
                self.event("交代未成立", "媒体観測を確認できません。AIへ自動復帰せず終話操作を待ちます。")
            return
        with self.lock:
            if self.mobile_media_interrupted(call):
                return
            self.state, self.handoff = "human", "成功（媒体観測・聴取品質未検証）"
            if call.get("mobile_binding"):
                call["mobile_binding"].owner = "human"
            self.response_owner_changed(call, "human")
            self.event("人側応対" if getattr(self, "live_mode", False) else "模擬人間応対", self.human_observation_note())

    def mobile_media_interrupted(self, call):
        with self.lock:
            if self.call is not call:
                return False
            binding = call.get("mobile_binding")
            if binding and not binding.healthy:
                self.state, self.handoff = "mobile-media-lost", "媒体断・通話継続未確認・AIへ自動復帰しない"
                return True
            return False

    def gate_mobile_media(self, binding):
        """Local engine only; no hangup/restore claim about the cellular call."""
        call = binding.call
        call["ai"].gate()
        binding.gate_confirmed = False
        try:
            lab.check(lab.send_control(call["control_port"], "MEDIA_LOST") == "gated:media", "media gate not acknowledged")
            binding.gate_confirmed = True
        except (AssertionError, OSError):
            # If the queue gate cannot be confirmed, stop our local relay. This
            # still says nothing about a phone's cellular call or audio fallback.
            self.terminate(call["bridge"])
        self.human.ready = False
        with self.human.lock:
            self.human.inputs.clear()
            self.human.flush_outputs()
        self.mobile_media_interrupted(call)
        self.event("携帯境界の媒体停止", "正規化イベントで共通媒体を停止。実HFP・携帯網終話・本体復帰は未確認。")

    def reception(self, scenario):
        if self.state != "mock-ai" or not self.call:
            raise ValueError("模擬受付イベントは模擬AI応対中のみです")
        scripts = {
            "example": [("SET name 架空の青木", "name", "確認待ち: 架空の青木"),
                        ("CONFIRM name", "name", "確認済み（架空）: 架空の青木"),
                        ("SET purpose 見積もりの相談", "purpose", "確認待ち: 見積もりの相談"),
                        ("CONFIRM purpose", "purpose", "確認済み（架空）: 見積もりの相談"),
                        ("REFUSE callback", "callback", "辞退")],
            "correction": [("SET name 架空の春野", "name", "訂正・確認待ち: 架空の春野")],
        }
        if scenario not in scripts:
            raise ValueError("unknown synthetic reception scenario")
        for command, field, label in scripts[scenario]:
            answer = lab.send_control(self.call["control_port"], command)
            lab.check(not answer.startswith("error:"), "reception control rejected")
            self.fields[field] = label
            self.event("架空テキストイベント", f"{field}: {label}（音声認識ではありません）")

    def finish(self, reason="local-bye"):
        with self.lock:
            call = self.call
            if call:
                self.before_finish(call)
            self.call = None
        if not call:
            return
        self.state = "ending"
        self.human.ready = False
        confirmed = False
        try:
            if reason != "media-fault":
                self.expect_channel_end(call)
            confirmed = self.end_channel(call)
            lab.check(confirmed, "target channel end was not observed")
            if reason != "media-fault":
                # Release both a still-pending accept and a connected media loop.
                if call["bridge"].poll() is None:
                    try:
                        self.control(call, "STOP")
                    except OSError:
                        pass  # It may have exited on the correlated EOF already.
                call["bridge"].wait(timeout=4)
                lab.check(call["bridge"].returncode == 0, "Rust ended abnormally")
        except (AssertionError, OSError, subprocess.SubprocessError):
            reason = "media-fault" if reason == "media-fault" else "end-unconfirmed"
        finally:
            self.release_telephony(call)
            self.terminate(call["bridge"])
            call["relay_diagnostic"] = call["bridge"].stdout.read(8192)
            call["bridge"].stdout.close()
            self.after_bridge_stopped(call)
            call["ai"].close()
            self.release_call_files(call)
            self.human.inputs.clear()
            self.human.flush_outputs()
        self.before_terminal_summary(call)
        self.state = "fault" if reason in {"media-fault", "end-unconfirmed"} else "ended"
        self.ending = reason
        adapter = call["ai"].ai
        fragments = [{"call_record_id": call["call_record_id"], **fragment}
                     for fragment in adapter.transcript_snapshot()]
        received_count = adapter.transcript_count
        if call.get("mobile_binding"):
            call["mobile_binding"].local_resources_released = True
        self.summary = {"scenario": call["scenario"], "end_reason": reason, "sip_bye_confirmed": confirmed if not call.get("incoming") else None,
                        "channel_observation": self.telephony_summary(call),
                        "mobile_observation": call["mobile_binding"].snapshot() if call.get("mobile_binding") else None,
                        "identifiers": {"call_record_id": call["call_record_id"], "sip_call_id": call.get("call_id"),
                                        "live_session_id": adapter.session_id, "ai_segment_id": adapter.ai_segment_id},
                        "transcript_fragments": fragments,
                        "transcript_window": {"capacity": adapter.transcripts.maxlen,
                                              "received_count": received_count,
                                              "retained_count": len(fragments),
                                              "discarded_count": received_count - len(fragments)},
                        "fields": dict(self.fields), "human_media": self.human.status(),
                         "old_ai_gated": not call["ai"].active,
                         "ai_finalization": call["ai"].ai.state,
                         "ai_usage_seconds": call["ai"].ai.usage_seconds,
                          "backend_usage": list(adapter.backend_usage),
                          "delegation_diagnostics": list(adapter.delegation_diagnostics),
                           "reception_audit": list(adapter.reception_audit),
                           "reception_diagnostics": list(adapter.reception_diagnostics),
                           "delegation_observation": adapter.delegation_observation(),
                           "structured_reception": "responses" if adapter.delegation_mode == "responses" else "not-connected-client-mode",
                          "mock_transport": call["mock_transport"],
                            "ai_input_dropped": call["ai"].input_dropped,
                           "ai_input_cleared": call["ai"].input_cleared,
                           "ai_input_highwater": call["ai"].input_highwater,
                           "ai_input_max_wait_ms": round(call["ai"].input_max_wait_ms, 2),
                           "ai_pre_address_dropped_bytes": call["ai"].pre_address_dropped_bytes,
                           "ai_error": call["ai"].error,
                           "ai_output_dropped": call["ai"].output_dropped(),
                          # Compatibility alias: all retained AI-segment text,
                          # not a late-arrival classification or full history.
                          "ai_late_text": [part["text"] for part in fragments if part["segment"] == "ai"],
                         "media_observation": dict(call["observation"]),
                          "interpretation": self.result_interpretation()}
        self.after_finish(call)
        self.event("終話" if self.state == "ended" else "障害終了", self.end_note(call, reason, confirmed))

    def after_finish(self, call):
        pass  # Incoming overrides this only after the actual terminal summary exists.

    def before_terminal_summary(self, call):
        pass

    def validate_browser_action(self, command):
        pass  # Ordinary mock console keeps its existing control contract.

    def private_proxy_action(self, command):
        raise ValueError("private proxy unavailable")

    def _release_action_lock(self):
        # Stop is accepted under self.lock. Either retain the action lock and
        # finish its attached target, or release before another stop can be
        # accepted and delegated to this action. Never finish under self.lock:
        # finish may need the pending/media locks in their existing order.
        with self.lock:
            finish_cancelled_call = self.cancel.is_set() and self.call is not None
            if not finish_cancelled_call:
                self.action_lock.release()
        if finish_cancelled_call:
            try:
                self.request_finish("test-stop", 'console-cancel')
            finally:
                self.action_lock.release()

    def action(self, command, *, browser=False):
        if command.get("action") == "stop":
            with self.lock:
                if browser:
                    self.validate_browser_action(command)
                self.cancel.set()
            if not self.action_lock.acquire(blocking=False):
                self.event("停止要求", "処理中の操作を中断後、試験端点を解放します。")
                return
            try:
                self.request_finish("test-stop", 'console-stop')
            finally:
                self.action_lock.release()
            return
        if not self.action_lock.acquire(blocking=False):
            raise ValueError("操作処理中です。少し待ってください。")
        try:
            if browser:
                with self.lock:
                    self.validate_browser_action(command)
            action = command.get("action")
            # Cancellation belongs to the admitted call. Only a new explicit
            # mock start may reset it; a pending handoff must not erase a stop
            # accepted on the independent control connection.
            if action == "start" and self.call is None and self.state != "starting":
                self.cancel.clear()
            elif self.cancel.is_set():
                raise InterruptedError("test stop requested")
            if action == "start":
                self.start_call(command.get("scenario", "tone"))
            elif action == "handoff":
                self.handover()
            elif action in {"hangup", "stop"}:
                self.request_finish("test-stop" if action == "stop" else self.local_end_reason(), 'console-action')
            elif action == "reception":
                self.reception(command.get("scenario"))
            elif action in {"proxy-stage", "proxy-send", "proxy-hold", "proxy-cancel"}:
                self.private_proxy_action(command)
            else:
                raise ValueError("unknown action")
        except InterruptedError:
            if not self.cancel.is_set():
                raise
            # A requested stop is a terminal control outcome, not a media error.
            # start_call has already released its partially created endpoints.
        finally:
            self._release_action_lock()

    def close(self):
        with self.lock:
            self.closed = True
        with self.action_lock:
            self.request_finish("test-stop", 'console-close')
        self.human.close()


def run_server(console, port, *, setup_connector=None, setup_observer=None, setup_key_store=None, setup_history_store=None,
               personal_browser_capability=None):
    if personal_browser_capability is not None and (port == 8765 or not isinstance(personal_browser_capability, str) or
            re.fullmatch(r'[A-Za-z0-9_-]{43}', personal_browser_capability) is None):
        raise ValueError("personal browser requires a separate, capability-bound server")
    if not console.public_mock_only:
        raise ValueError("a trial media engine cannot be exposed through the mock WebUI")
    from api_setup import ConsoleSwitch, TrialSetup
    from external_audio import ExternalAudio
    from reception_history import ReceptionHistory
    history_store = setup_history_store if setup_history_store is not None else ReceptionHistory()
    audio = ExternalAudio(lab.PRIVATE / "runs" / f"dots-audio-{port}.json")
    setup = TrialSetup(console, connector=setup_connector, observer=setup_observer, key_store=setup_key_store,
                       audio=audio, port=port, history_store=history_store,
                       personal_browser_capability=personal_browser_capability)
    server = _serve_console(ConsoleSwitch(setup), port, setup=setup, history_store=history_store)
    # The listener must be bound before touching a port-specific prior journal.
    audio.recover()
    server.setup = setup
    shutdown = server.shutdown
    def close_setup():
        try:
            setup.close()
        finally:
            shutdown()
    server.shutdown = close_setup
    return server


def run_incoming_server(console, port):
    # This separate host never changes the public mock guard. It cannot publish
    # an injected Live connector or any other trial engine.
    from incoming_trial import IncomingConsole
    main_console = getattr(sys.modules.get("__main__"), "IncomingConsole", IncomingConsole)
    if not isinstance(console, (IncomingConsole, main_console)) or console.adapter_factory is not None:
        raise ValueError("incoming browser hosting requires the mock-only incoming receiver")
    return _serve_console(console, port, history_store=console.history_store)


def run_authorized_incoming_server(console, port):
    # This host is reachable only through the explicit Live runner. The public
    # mock hosts above keep their original guards and cannot start a Live call.
    from incoming_trial import IncomingConsole
    main_console = getattr(sys.modules.get("__main__"), "IncomingConsole", IncomingConsole)
    if not isinstance(console, (IncomingConsole, main_console)) or console.adapter_factory is None:
        raise ValueError("authorized incoming host requires its single Live receiver")
    return _serve_console(console, port, history_store=console.history_store)


def _serve_console(console, port, setup=None, history_store=None):
    def trusted(connection, request):
        # Exact numeric loopback host and browser Origin; None is never accepted
        # for setup or for control of a UI-started Live trial.
        try:
            return (connection.remote_address[0] == "127.0.0.1" and
                    request.headers.get("Host") == f"127.0.0.1:{port}" and
                    request.headers.get("Origin") == f"http://127.0.0.1:{port}")
        except Exception:
            return False

    def request(connection, request):
        parsed = urlsplit(request.path)
        if parsed.path == "/history-control":
            if parsed.query or not trusted(connection, request):
                return Response(403, "Forbidden", Headers({"Content-Length": "0", "Cache-Control": "no-store"}), b"")
            return None
        if parsed.path == "/reception-history" or parsed.path.startswith("/reception-transcript/"):
            origin = request.headers.get("Origin")
            if (connection.remote_address[0] != "127.0.0.1" or
                    request.headers.get("Host") != f"127.0.0.1:{port}" or parsed.query or
                    origin not in (None, f"http://127.0.0.1:{port}")):
                return Response(403, "Forbidden", Headers({"Content-Length": "0", "Cache-Control": "no-store"}), b"")
            try:
                if history_store is None: raise ValueError("history unavailable")
                records = history_store.read()
                if parsed.path == "/reception-history":
                    result = {"records": records, "last_write_status": history_store.last_write_status}
                else:
                    from reception_history import TranscriptArchive
                    identity = parsed.path[len('/reception-transcript/'):]
                    if not any(record['call_record_id'] == identity for record in records):
                        raise ValueError('unknown call')
                    result = TranscriptArchive.read(history_store.directory, identity)
                body = json.dumps(result, ensure_ascii=False).encode()
                code, text = 200, "OK"
            except (OSError, ValueError, TypeError, UnicodeError):
                body = b'{"error":"history-unavailable"}'
                code, text = 503, "Service Unavailable"
            return Response(code, text, Headers({"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(body)),
                                                  "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                                  "Cross-Origin-Resource-Policy": "same-origin"}), body)
        if setup and setup.live_origin_required() and parsed.path == "/status":
            # A browser's same-origin GET may omit Origin. Still reject DNS
            # rebinding, foreign Origin and queries before exposing Live text.
            origin = request.headers.get("Origin")
            if (connection.remote_address[0] != "127.0.0.1" or
                    request.headers.get("Host") != f"127.0.0.1:{port}" or parsed.query or
                    origin not in (None, f"http://127.0.0.1:{port}")):
                return Response(403, "Forbidden", Headers({"Content-Length": "0", "Cache-Control": "no-store"}), b"")
        if parsed.path in {"/setup", "/trial-audio", "/external-caller"} or (setup and setup.live_origin_required() and parsed.path in {"/control", "/audio"}):
            if setup is None or parsed.query or not trusted(connection, request):
                return Response(403, "Forbidden", Headers({"Content-Length": "0", "Cache-Control": "no-store"}), b"")
            if parsed.path in {"/setup", "/trial-audio", "/external-caller"}:
                return None
        if parsed.path in {"/control", "/audio"}:
            return None
        if parsed.path == "/tray-status":
            # The Windows tray application only: no browser Origin, no details.
            if (connection.remote_address[0] != "127.0.0.1" or parsed.query or
                    request.headers.get("Host") != f"127.0.0.1:{port}" or
                    request.headers.get("Origin") is not None or setup is None):
                return Response(403, "Forbidden", Headers({"Content-Length": "0", "Cache-Control": "no-store"}), b"")
            body = json.dumps({"state": setup.tray_state(console.status().get("state")),
                               "left_call": setup.tray_left_call(),
                               "enable_phone": setup.tray_phone_enable(),
                               "enable_fixed_line": setup.tray_fixed_network()}).encode()
            return Response(200, "OK", Headers({"Content-Type": "application/json; charset=utf-8",
                "Content-Length": str(len(body)), "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "same-origin"}), body)
        files = {"/": ("index.html", "text/html; charset=utf-8"),
                 "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                 "/audio-worklet.js": ("audio-worklet.js", "text/javascript; charset=utf-8"),
                 "/style.css": ("style.css", "text/css; charset=utf-8"),
                 # Generated by tools/windows_tray/make_icons.py from docs/images/denwamate-icon.png.
                 "/favicon.ico": ("favicon.ico", "image/x-icon"),
                 "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png")}
        if parsed.path == "/status":
            body = json.dumps(console.status(), ensure_ascii=False).encode()
            mime = "application/json; charset=utf-8"
        elif parsed.path == "/fixtures/operator.pcm":
            # Fixed synthetic fixture only, not an arbitrary file/recording API.
            body = load_clip("operator").tobytes()
            if sys.byteorder != "little":
                import array
                data = array.array("h", load_clip("operator")); data.byteswap(); body = data.tobytes()
            mime = "application/octet-stream"
        elif parsed.path == "/fixtures/reception-closing.wav":
            # This is the checked-in fixed closing, never a recording endpoint.
            body = (lab.ROOT / "fixtures/reception-closing.wav").read_bytes()
            mime = "audio/wav"
        elif parsed.path in files:
            name, mime = files[parsed.path]
            body = (WEB / name).read_bytes()
        else:
            return Response(404, "Not Found", Headers(), b"Not Found")
        headers = Headers({"Content-Type": mime, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                           "X-Content-Type-Options": "nosniff", "Cross-Origin-Resource-Policy": "same-origin"})
        if parsed.path == "/" and setup and setup.personal_browser_capability is not None:
            # Public instance identity, not a grant. The launcher checks this
            # through Windows before handing the private fragment to Edge.
            headers["X-DenwaMate-Personal-Instance"] = hashlib.sha256(
                setup.personal_browser_capability.encode("ascii")).hexdigest()
        return Response(200, "OK", headers, body)

    def handler(ws):
        path = urlsplit(ws.request.path).path
        if path == "/history-control":
            from reception_history import HistoryConflict
            try:
                command = json.loads(ws.recv(timeout=5))
                if (history_store is None or not isinstance(command, dict) or
                        set(command) != {"action", "call_record_id", "status", "expected_revision"} or
                        command["action"] != "set-handling"):
                    raise ValueError("invalid history action")
                record = history_store.set_handling(command["call_record_id"], command["status"], command["expected_revision"])
                reply = {"ok": True, "record": record}
            except HistoryConflict:
                reply = {"ok": False, "error": "conflict"}
            except (ValueError, TypeError, KeyError, OSError, UnicodeError):
                # A failure after replace can still have committed; the client
                # must read the store again before offering another change.
                reply = {"ok": False, "error": "unconfirmed"}
            ws.send(json.dumps(reply, ensure_ascii=False))
        elif path == "/setup" and setup is not None:
            import secrets
            token = secrets.token_urlsafe(32)
            ws.send(json.dumps({"type": "ready", "token": token, **setup.snapshot(owner=token)}))
            try:
                while not console.closed:
                    try:
                        command = json.loads(ws.recv(timeout=0.2))
                    except TimeoutError:
                        continue
                    try:
                        if not isinstance(command, dict) or not secrets.compare_digest(str(command.get("token", "")), token):
                            raise ValueError("invalid token")
                        action = command.get("action")
                        if setup.synthetic_authorization is not None:
                            if action not in {"prepare", "start", "start-test", "cancel", "status"}:
                                raise ValueError("operation unavailable in synthetic trial")
                            owner = setup.synthetic_authorization.owner
                            if action in {"start", "start-test", "cancel"} and owner is not None and token != owner:
                                raise ValueError("synthetic setup owner required")
                        candidates = None
                        if action in {"audio-prepare", "audio-scan", "audio-route", "audio-confirm", "audio-release"}:
                            candidates = setup.audio_action(token, action, command.get("settings"))
                        elif action == "confirm-phone-release":
                            if set(command) != {"token", "action"}:
                                raise ValueError("unexpected recovery parameters")
                            setup.request_phone_release(token)
                        elif action == "enable-phone-reception":
                            if set(command) != {"token", "action"}:
                                raise ValueError("unexpected registration parameters")
                            setup.request_phone_enable(token)
                        elif action == "claim-personal-browser":
                            setup.claim_personal_browser(token, command.get("capability"))
                        elif action == "prepare":
                            setup.prepare(token, command.get("settings"))
                        elif action == "save-key":
                            setup.save_key(command.get("settings"))
                        elif action == "save-fixed-line":
                            setup.save_fixed_line(command.get("settings"))
                        elif action == "enable-fixed-line-network":
                            if set(command) != {"token", "action"}:
                                raise ValueError("unexpected network parameters")
                            setup.request_fixed_network(token)
                        elif action in {"fixed-handset", "fixed-handset-cancel", "fixed-hangup"}:
                            if set(command) != {"token", "action"}:
                                raise ValueError("unexpected fixed-line call parameters")
                            setup.fixed_line_call_action(action)
                        elif action in {"delete-fixed-line", "check-fixed-line"}:
                            if set(command) != {"token", "action"}:
                                raise ValueError("unexpected fixed-line parameters")
                            (setup.delete_fixed_line if action == "delete-fixed-line" else setup.check_fixed_line)()
                        elif action == "delete-key":
                            setup.delete_key(command.get("settings"))
                        elif action in {"reconcile-budget", "register-budget-plan"}:
                            # Keep historical records intact; the public workflow
                            # no longer accepts or calculates financial data.
                            raise ValueError("financial reconciliation is external")
                        elif action == "start":
                            setup.start(token, nonce=command.get("nonce"))
                        elif action == "start-test":
                            setup.start(token, nonbilling=True, nonce=command.get("nonce"))
                        elif action == "cancel":
                            setup.cancel(token, nonce=command.get("nonce"))
                        elif action == "reset":
                            setup.reset()
                        elif action == "clear-transcript":
                            setup.clear_transcript(command.get("binding"))
                        elif action != "status":
                            raise ValueError("invalid action")
                        ws.send(json.dumps({"type": "setup", "action": action, "ok": True,
                                            **({"candidates": candidates} if candidates is not None else {}), **setup.snapshot(owner=token)}))
                    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError, RuntimeError) as error:
                        name = command.get("action") if isinstance(command, dict) else None
                        if name not in ("confirm-phone-release", "enable-phone-reception", "claim-personal-browser", "prepare", "save-key", "delete-key",
                                        "save-fixed-line", "delete-fixed-line", "check-fixed-line",
                                        "fixed-handset", "fixed-handset-cancel", "fixed-hangup", "enable-fixed-line-network", "reconcile-budget", "register-budget-plan", "start", "start-test", "cancel", "reset", "clear-transcript", "status", "audio-prepare", "audio-scan", "audio-route", "audio-confirm", "audio-release"):
                            name = None
                        phone_reason = None
                        settings = command.get("settings") if isinstance(command, dict) else None
                        if name == "prepare" and isinstance(settings, dict) and settings.get("source") == "windows-phone":
                            phone_reason = {"separate phone consent unavailable": "phone-consent-required",
                                            "phone worker unavailable": "phone-worker-unavailable",
                                            "normal phone reception is not yet supported": "normal-phone-unsupported"}.get(str(error))
                        ws.send(json.dumps({"type": "setup", "action": name, "ok": False,
                                            **setup.snapshot(owner=token),
                                            **({"phone_reason": phone_reason} if phone_reason else {})}))
                    finally:
                        # In particular do not retain a submitted key in the loop.
                        command = None
            finally:
                setup.disconnected(token)
        elif path == "/trial-audio" and setup is not None:
            if setup.synthetic_authorization is not None:
                raise ValueError("synthetic trial does not permit other media")
            hello = json.loads(ws.recv(timeout=3))
            with setup.lock:
                target = setup.current
                caller = getattr(target, "local_caller", None)
                if (setup.phase != "running" or caller is None or caller.source != "phone-free" or hello.get("type") != "listen" or
                        not target.browser_binding_current(hello) or hello.get("owner") != "ai" or
                        target.browser_owner() != "ai"):
                    raise ValueError("no current private caller to listen to")
            ws.send(json.dumps({"type": "ready", "epoch": 0}))
            while not console.closed and not caller.stop.is_set():
                if not target.browser_binding_current(hello) or target.browser_owner() != "ai":
                    break
                try:
                    ws.send(struct.pack("!I", 0) + caller.playback.get(timeout=0.1))
                except queue.Empty:
                    pass
        elif path == "/external-caller" and setup is not None:
            hello = json.loads(ws.recv(timeout=3))
            with setup.lock:
                target = setup.current
                caller = getattr(target, "local_caller", None)
                if (setup.phase not in {"starting", "running"} or caller is None or
                        hello.get("type") != "external-pcm" or
                        (hello.get("clock") == "browser-v1") != setup.browser_audio):
                    raise ValueError("external caller unavailable")
                synthetic = setup.synthetic_authorization
                if setup.phone_capability is not None or "phone_capability" in hello:
                    import secrets
                    supplied = hello.pop("phone_capability", None)
                    if (setup.phone_capability is None or not isinstance(supplied,str) or
                            re.fullmatch(r"[A-Za-z0-9_-]{43}",supplied) is None or
                            not secrets.compare_digest(supplied,setup.phone_capability)):
                        raise ValueError("phone caller unavailable")
                if setup.personal_browser_active:
                    import secrets
                    capability = hello.get("personal_browser_capability")
                    if (hello.get("clock") != "browser-v1" or not isinstance(capability, str) or
                            re.fullmatch(r'[A-Za-z0-9_-]{43}', capability) is None or
                            setup.personal_browser_capability is None or
                            not secrets.compare_digest(capability, setup.personal_browser_capability)):
                        raise ValueError("personal browser caller unavailable")
                if synthetic is None:
                    caller.attach_external(hello)
                    if setup.phone_capability is not None:
                        caller.phone_closing_ack = True
                else:
                    with target.lock:
                        synthetic.attach(setup, target, caller, hello)
            try:
                ready = {"type": "ready", "rate": 8000, "frame_samples": 160}
                # A Windows browser and WSL do not share a monotonic clock.
                # Expose this connection's server clock only for the browser
                # adapter; existing native adapters retain their exact contract.
                if hello.get("clock") == "browser-v1":
                    ready["server_monotonic"] = time.monotonic()
                ws.send(json.dumps(ready))
                last_input, admitted, next_output = time.monotonic(), False, time.monotonic()
                input_seen = output_ready = False
                while not console.closed and not caller.stop.is_set() and not caller.external_gated:
                    if synthetic is not None:
                        with setup.lock, target.lock:
                            synthetic.current(setup, target, caller, hello)
                    if not target.browser_binding_current(hello):
                        break
                    now = time.monotonic()
                    if target.call is not None and not admitted:
                        admitted, last_input = True, now
                    # A phone worker stops capture at a far-side hang-up and reports
                    # it only after releasing its audio pins (a few seconds).
                    input_gap = 10.0 if caller.phone_closing_ack else 1.0
                    if admitted and not caller.remote_ended and now - last_input > input_gap:
                        raise ValueError("external input stopped")
                    try:
                        message = ws.recv(timeout=0.005)
                        if isinstance(message, str):
                            control = json.loads(message)
                            if control == {"type": "duplex-ready"} and not output_ready:
                                output_ready = True
                            elif control == {"type": "remote-ended"} and output_ready and synthetic is None:
                                caller.remote_hangup()
                            elif (output_ready and isinstance(control, dict) and
                                  set(control) == {"type", "token", "state"} and
                                  control["type"] == "fixed-closing-result" and
                                  isinstance(control["token"], str) and
                                  control["state"] in {"playing", "played", "interrupted", "failed"}):
                                # A stale or duplicate reply cannot revive a
                                # different call or a retired closing.
                                caller.fixed_closing_reply(control["token"], control["state"])
                            else:
                                raise ValueError("invalid external readiness")
                        else:
                            try:
                                if synthetic is None:
                                    fresh = caller.external_receive(message)
                                else:
                                    with setup.lock, target.lock:
                                        synthetic.check_frame(setup, target, caller, hello, message)
                                        fresh = caller.external_receive(message)
                            except ValueError:
                                # Stop can gate the caller after recv but before
                                # this frame acquires its lock. Discard the frame
                                # and deliver the existing stop acknowledgement.
                                if caller.external_gated:
                                    break
                                raise
                            if fresh:
                                input_seen = True
                                last_input = time.monotonic()
                        if (input_seen and output_ready and time.monotonic() - last_input <= caller.MAX_AGE and
                                not caller.external_ready.is_set()):
                            try:
                                caller.mark_external_ready()
                            except ValueError:
                                # Readiness can lose the same race to stop as a
                                # received frame; never admit it after the gate.
                                if caller.external_gated:
                                    break
                                raise
                    except TimeoutError:
                        pass
                    now = time.monotonic()
                    closing_message = caller.fixed_closing_message() if output_ready else None
                    if closing_message:
                        ws.send(json.dumps(closing_message))
                    if now >= next_output:
                        frame = caller.external_next_output()
                        if frame:
                            ws.send(struct.pack("!d", frame[0]) + frame[1])
                            with caller.external_lock:
                                caller.external_counts["output_forwarded"] += 1
                                caller.last_external_output = time.monotonic()
                            # Keep the 20 ms schedule. Asterisk delivers output at
                            # exactly 20 ms; resetting to "now + 19 ms" after every
                            # late iteration discarded that lateness, so sending
                            # drifted below real time and the 8-frame queue
                            # overflowed. Catch up at most 100 ms, then resync.
                            next_output = max(next_output + 0.02, time.monotonic() - 0.1)
                if caller.external_gated:
                    ws.send(json.dumps({"type": "stopped"}))
            except Exception as error:
                caller.detach_external(error)
                raise
            finally:
                caller.detach_external()
        elif path == "/control":
            while not console.closed:
                # A mock connection may predate the Live transition. Recheck on
                # every iteration rather than inheriting its None-Origin grant.
                if setup and setup.live_origin_required() and not trusted(ws, ws.request):
                    break
                ws.send(json.dumps({"type": "status", **console.status()}, ensure_ascii=False))
                try:
                    command = json.loads(ws.recv(timeout=0.2))
                except TimeoutError:
                    continue
                try:
                    if setup and setup.live_origin_required() and not trusted(ws, ws.request):
                        break
                    if setup and setup.synthetic_authorization is not None and setup.phase in {"starting", "running", "stopping"}:
                        raise ValueError("synthetic trial accepts no control input")
                    if setup:
                        console.action(command, browser=True, trusted_browser=trusted(ws, ws.request))
                    else:
                        console.action(command, browser=True)
                    ws.send(json.dumps({"type": "result", "ok": True}))
                except (ValueError, OSError, AssertionError, RuntimeError, ConnectionClosed, KeyError, TypeError) as error:
                    detail = "操作を拒否しました。通話の状態と接続を確認してください。" if getattr(console, "live_mode", False) else str(error)
                    reply = {"type": "result", "ok": False, "error": detail}
                    if str(error) == "backend busy; private instruction not sent":
                        # Transient: the reception backend is still working. Safe to say so.
                        reply["retry"] = "backend-busy"
                    ws.send(json.dumps(reply, ensure_ascii=False))
        elif path == "/audio":
            if setup and setup.synthetic_authorization is not None:
                raise ValueError("synthetic trial does not permit other media")
            if setup and (setup.snapshot()["phase"] == "finished" or setup.retained_result()):
                return
            peer = console.human
            hello = json.loads(ws.recv(timeout=3))
            if hello.get("type") != "ready" or hello.get("mode") not in {"synthetic", "speech", "microphone"} or hello.get("rate") != 8000:
                raise ValueError("invalid audio handshake")
            with console.lock:
                if hasattr(console, "validate_browser_audio"):
                    console.validate_browser_audio(hello)
                peer.attach(ws, hello["mode"])
                with peer.lock:
                    peer.ready = True
                    epoch = peer.epoch
            ws.send(json.dumps({"type": "ready", "epoch": epoch}))
            try:
                while not console.closed:
                    if setup and setup.live_origin_required() and not trusted(ws, ws.request):
                        break
                    if hasattr(console, "browser_binding_current") and not console.browser_binding_current(hello):
                        break
                    with peer.lock:
                        current_epoch = peer.epoch
                    if epoch != current_epoch:
                        epoch = current_epoch
                        ws.send(json.dumps({"type": "reset", "epoch": epoch}))
                    try:
                        message = ws.recv(timeout=0.005)
                        if isinstance(message, bytes):
                            peer.input(message)
                        else:
                            event = json.loads(message)
                            if event.get("epoch") == epoch:
                                if event.get("type") == "reset_ack":
                                    peer.reset_ack.set()
                                elif event.get("type") == "played":
                                    peer.played += int(event.get("frames", 0))
                    except TimeoutError:
                        pass
                    try:
                        ws.send(peer.outputs.get_nowait())
                    except queue.Empty:
                        pass
            finally:
                peer.detach(ws)

    def safe_handler(ws):
        try:
            handler(ws)
        except (ConnectionClosed, ValueError, OSError, json.JSONDecodeError):
            pass

    # Basic local-only boundary, not a production authorization design.
    origins = [None, f"http://127.0.0.1:{port}", f"http://localhost:{port}"]
    # Call-control frames can contain private instructions even without setup.
    # Do not inherit ambient websocket DEBUG loggers for any local connection.
    import logging
    logger = logging.Logger("denwamate.local.control", level=logging.WARNING)
    logger.addHandler(logging.NullHandler())
    logger.propagate = False
    max_message_bytes = 8192
    if setup is not None:
        from api_budget import MAX_BYTES
        # Reconciliation carries evidence for all retained attempts, including
        # multibyte text. Accept any ledger-sized submission plus its command
        # envelope; field validation and the durable ledger limit still apply.
        max_message_bytes += MAX_BYTES
        # Setup frames contain keys. Never attach this host's connections to
        # ambient DEBUG loggers, which log received WebSocket frame payloads.
        logger = logging.Logger("denwamate.local.setup", level=logging.WARNING)
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
    return serve(safe_handler, "127.0.0.1", port, process_request=request, origins=origins,
                 compression=None, max_size=max_message_bytes, close_timeout=1, logger=logger)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--mock-transport", choices=("memory", "websocket"), default="websocket",
                        help="non-billing Live mock: actual loopback websocket (default) or in-process memory")
    parser.add_argument("--adopt-prepared-desktop", action="store_true",
                        help="arm a verified, unused port-owned preparation before a manual Dots start")
    parser.add_argument("--personal-browser-grant", action="store_true",
                        help="isolated, capability-bound one-time personal browser grant")
    args = parser.parse_args()
    if args.personal_browser_grant and (args.port == 8765 or args.adopt_prepared_desktop):
        parser.error("personal browser grant requires a separate browser-only server")
    if args.personal_browser_grant:
        import secrets
        personal_browser_capability = secrets.token_urlsafe(32)
    else:
        personal_browser_capability = None
    for path in (lab.PRIVATE / "runs", lab.PRIVATE / "logs"):
        path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="console-", dir=lab.PRIVATE / "runs") as temp:
        console = Console(Path(temp), mock_transport=args.mock_transport)
        try:
            with run_server(console, args.port, personal_browser_capability=personal_browser_capability) as server:
                if not args.adopt_prepared_desktop and personal_browser_capability is None:
                    from windows_phone.normal_policy import configure
                    configure(server.setup)
                if args.adopt_prepared_desktop:
                    if server.setup.audio.phase != "prepared" or server.setup.phase != "idle":
                        raise RuntimeError("verified prepared audio required")
                    server.setup.audio.arm_desktop()
                for signum in (signal.SIGINT, signal.SIGTERM):
                    signal.signal(signum, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
                if personal_browser_capability is not None:
                    print(f"Personal browser URL: http://127.0.0.1:{args.port}/#personal-browser={personal_browser_capability}", flush=True)
                else:
                    print(f"DenwaMate local PoC http://127.0.0.1:{args.port} / Ctrl-C to stop", flush=True)
                server.serve_forever()
        finally:
            console.close()


if __name__ == "__main__":
    main()
