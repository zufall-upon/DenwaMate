"""One private Local-channel caller, with fixed or explicitly supplied PCM."""
import queue
import math
from collections import deque
from contextlib import nullcontext
import socket
import struct
import threading
import time
import uuid

from asterisk_ami import AMI
import media_diagnostics as md
from speech_media import load_clip


class LocalCaller:
    FRAME = 320
    MAX_AGE = 0.20

    def __init__(self, console, source="phone-free"):
        if source not in {"phone-free", "external-pcm"}:
            raise ValueError("invalid private caller source")
        self.console = console
        self.source = source
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(1)
        self.socket.settimeout(0.1)
        self.port = self.socket.getsockname()[1]
        self.uuid = str(uuid.uuid4())
        self.stop = threading.Event()
        self.connected = threading.Event()
        self.playback = queue.Queue(maxsize=8)
        # Reuse the existing bytes-only playback queue for the return direction;
        # timestamps are separate metadata and never alter its frame type.
        self.external_input = queue.Queue(maxsize=8)
        self.external_output_times = deque()
        self.external_lock = threading.RLock()
        self.external_ready = threading.Event()
        self.external_attached = False
        self.external_used = False
        self.external_gated = False
        self.external_gated_at_ns = None
        self.synthetic_guard = None
        self.external_failed = False
        self.remote_ended = False
        self.remote_hangup_sent = False
        self.fixed_closing = None
        self.phone_closing_ack = False
        self.first_external_fault = None
        self.last_external_input = None
        self.last_external_output = None
        self.external_counts = {name: 0 for name in ("input_overflow", "output_overflow", "input_stale", "output_stale",
                                                      "input_before_admission", "input_forwarded", "output_forwarded")}
        self.external_queues_created = md.clock()
        self.connection = None
        self.manager = None
        self.error = None
        self.sent_frames = 0
        self.first_speech_at = self.last_speech_at = None
        self.received_frames = 0
        self.speech_complete = False
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def attach_external(self, binding):
        with self.external_lock:
            if (self.source != "external-pcm" or self.external_used or self.external_gated or
                    not isinstance(binding, dict) or binding.get("call_record_id") != self.console.call_record_id or
                    type(binding.get("connection_generation")) is not int or
                    binding.get("connection_generation") != self.console.generation):
                raise ValueError("external caller binding unavailable")
            self.external_used = self.external_attached = True

    def mark_external_ready(self):
        with self.external_lock:
            if not self.external_attached or self.external_gated:
                raise ValueError("external caller is gated")
            self.external_ready.set()

    def external_queue_snapshot(self):
        with self.external_lock:
            return {**md.clock(), 'created_at_ms': self.external_queues_created['at_ms'],
                    'created_monotonic_ms': self.external_queues_created['monotonic_ms'],
                    'input_queued': self.external_input.qsize(),
                    'output_queued': self.playback.qsize(), 'capacity': self.external_input.maxsize,
                    'counts': dict(self.external_counts),
                    'last_input_sent_ms': md.millis(self.last_external_input),
                    'last_output_sent_ms': md.millis(self.last_external_output)}

    def remote_hangup(self):
        """The external phone call ended remotely: hang up like a caller would."""
        with self.external_lock:
            if self.source != "external-pcm" or not self.external_attached or self.external_failed:
                raise ValueError("external caller unavailable")
            self.remote_ended = True

    def detach_external(self, error=None):
        with self.external_lock:
            if (self.external_attached and not self.external_gated and not self.stop.is_set() and
                    not self.remote_ended):
                self.external_failed = True
                if self.first_external_fault is None:
                    self.first_external_fault = {**md.fault('external-pcm', 'external-disconnected', error),
                                                 'external_queue': self.external_queue_snapshot()}
            self.external_attached = False
            self._clear_external()

    def _clear_external(self):
        queues = (self.external_input, self.playback) if self.source == "external-pcm" else (self.external_input,)
        for frames in queues:
            while True:
                try: frames.get_nowait()
                except queue.Empty: break
        self.external_output_times.clear()

    def gate_external(self):
        with self.external_lock:
            if not self.external_gated:
                self.external_gated_at_ns = time.monotonic_ns()
            self.external_gated = True
            if self.fixed_closing and self.fixed_closing["state"] not in {"played", "interrupted", "failed"}:
                self.fixed_closing["state"] = "interrupted"
            self._clear_external()

    def request_fixed_closing(self):
        with self.external_lock:
            if (self.source != "external-pcm" or not self.external_attached or self.external_gated or
                    self.external_failed or self.fixed_closing is not None):
                raise ValueError("fixed closing unavailable")
            token = uuid.uuid4().hex
            self.fixed_closing = {"token": token, "state": "requested", "cancel_sent": False}
            return token

    def fixed_closing_message(self):
        with self.external_lock:
            closing = self.fixed_closing
            if not closing:
                return None
            if closing["state"] == "requested":
                closing["state"] = "sent"
                return {"type": "fixed-closing", "token": closing["token"]}
            if closing["state"] == "interrupted" and not closing["cancel_sent"]:
                closing["cancel_sent"] = True
                return {"type": "fixed-closing-cancel", "token": closing["token"]}
            return None

    def fixed_closing_reply(self, token, state):
        with self.external_lock:
            closing = self.fixed_closing
            if not closing or token != closing["token"]:
                return False
            previous = closing["state"]
            if (self.phone_closing_ack and previous == "interrupted" and state == "interrupted"
                    and closing["cancel_sent"]):
                closing["cancel_confirmed"] = True
                return True
            if state == "playing" and previous == "sent":
                closing["state"] = "playing"
            elif state == "played" and previous == "playing":
                closing["state"] = "played"
            elif state in {"interrupted", "failed"} and previous in {"sent", "playing", "played"}:
                closing["state"] = state
            else:
                return False
            return True

    def cancel_fixed_closing(self, token):
        with self.external_lock:
            closing = self.fixed_closing
            if closing and closing["token"] == token and closing["state"] not in {"interrupted", "failed"}:
                if self.phone_closing_ack and closing["state"] == "requested":
                    # Nothing was dispatched: do not send a cancel for a token
                    # that the Windows worker cannot have seen.
                    closing["cancel_sent"] = closing["cancel_confirmed"] = True
                closing["state"] = "interrupted"

    def fixed_closing_state(self, token):
        with self.external_lock:
            closing = self.fixed_closing
            return closing["state"] if closing and closing["token"] == token else None

    def clear_fixed_closing(self, token):
        with self.external_lock:
            if self.fixed_closing and self.fixed_closing["token"] == token:
                if (self.phone_closing_ack and self.fixed_closing["state"] == "interrupted"
                        and not self.fixed_closing.get("cancel_confirmed")):
                    return False
                if (self.fixed_closing["state"] == "interrupted" and
                        self.external_attached and not self.fixed_closing["cancel_sent"]):
                    return False
                self.fixed_closing = None
            return True

    def _enqueue_external(self, frames, stamp, pcm, direction):
        if frames.full():
            try: frames.get_nowait()
            except queue.Empty: pass
            if direction == "output": self.external_output_times.popleft()
            self.external_counts[direction + "_overflow"] += 1
        frames.put_nowait(pcm if direction == "output" else (stamp, pcm))
        if direction == "output": self.external_output_times.append(stamp)

    def external_receive(self, message):
        if not isinstance(message, bytes) or len(message) != self.FRAME + 8:
            raise ValueError("invalid external PCM frame")
        stamp = struct.unpack("!d", message[:8])[0]
        now = time.monotonic()
        if not math.isfinite(stamp) or stamp > now + 0.05:
            raise ValueError("invalid external PCM timestamp")
        with self.external_lock:
            if not self.external_attached or self.external_gated:
                raise ValueError("external caller is gated")
            fresh = now - stamp <= self.MAX_AGE
            if not fresh:
                self.external_counts["input_stale"] += 1
            elif self.console.call is None or self.console.state not in {"greeting", "mock-ai", "preparing", "human", "handoff-failed"}:
                self.external_counts["input_before_admission"] += 1
            else:
                self._enqueue_external(self.external_input, stamp, message[8:], "input")
            return fresh

    def _take_external(self, frames, direction):
        with self.external_lock:
            while not self.external_gated:
                try: item = frames.get_nowait()
                except queue.Empty: return None
                stamp, pcm = (self.external_output_times.popleft(), item) if direction == "output" else item
                if time.monotonic() - stamp <= self.MAX_AGE:
                    return stamp, pcm
                self.external_counts[direction + "_stale"] += 1
            return None

    def external_next_output(self):
        return self._take_external(self.playback, "output")

    def originate(self):
        self.manager = AMI(self.console.manager_port, "local-fixture", self.console.fixture_secret)
        response = self.manager.action("Originate", Channel="Local/s@denwamate-local-in/n",
                                       Application="Dial",
                                       Data=f"AudioSocket/127.0.0.1:{self.port}/{self.uuid}",
                                       Async="true", Codecs="slin")
        if response.get("Response") != "Success":
            raise RuntimeError("private Local caller origination refused")

    def run(self):
        try:
            while not self.stop.is_set():
                try:
                    self.connection, address = self.socket.accept()
                    if address[0] != "127.0.0.1":
                        raise ValueError("caller peer is not loopback")
                    break
                except socket.timeout:
                    continue
            if self.connection is None:
                return
            connection = self.connection
            connection.settimeout(0.004)
            clip = load_clip("caller") if self.source == "phone-free" else None
            position, buffer, next_frame, identified = 0, b"", time.monotonic(), False
            while not self.stop.is_set():
                if self.remote_ended and not self.remote_hangup_sent:
                    # AudioSocket hangup (kind 0): Asterisk ends this caller leg,
                    # and the reception observes an ordinary channel end.
                    connection.settimeout(0.5)
                    connection.sendall(b"\x00\x00\x00")
                    self.remote_hangup_sent = True
                # This owned fixture has no caller speech to preserve before
                # admission. Send no PCM (including silence) until AI readiness;
                # real incoming callers retain the common bounded capture rule.
                if not self.remote_hangup_sent and time.monotonic() >= next_frame and identified and self.console.state in {
                        "greeting", "mock-ai", "preparing", "human", "handoff-failed"}:
                    guard = self.synthetic_guard() if self.synthetic_guard is not None else nullcontext()
                    with guard:
                        if self.source == "external-pcm":
                            frame = self._take_external(self.external_input, "input")
                            pcm = frame[1] if frame else bytes(320)
                        elif identified and self.console.state == "mock-ai" and position < len(clip):
                            pcm = struct.pack("<160h", *clip[position:position + 160])
                            position += 160
                            stamp = time.monotonic()
                            if self.first_speech_at is None:
                                self.first_speech_at = stamp
                            self.last_speech_at = stamp
                            self.sent_frames += 1
                            self.speech_complete = position == len(clip)
                        else:
                            pcm = bytes(320)
                        # recv may have used a shorter deadline-specific timeout;
                        # retain the original send timeout for the next frame.
                        connection.settimeout(0.004)
                        connection.sendall(b"\x10\x01\x40" + pcm)
                        if self.source == "external-pcm" and frame:
                            with self.external_lock:
                                self.external_counts["input_forwarded"] += 1
                                self.last_external_input = time.monotonic()
                    next_frame = max(next_frame + 0.02, time.monotonic() + 0.019)
                # Do not let a fixed recv timeout repeatedly overshoot the
                # next 20 ms send deadline. Even a small overshoot on every
                # frame eventually fills the bounded external-input queue.
                if identified and self.console.state in {"greeting", "mock-ai", "preparing", "human", "handoff-failed"}:
                    remaining = next_frame - time.monotonic()
                    if remaining <= 0:
                        continue
                    connection.settimeout(min(0.004, remaining))
                else:
                    connection.settimeout(0.004)
                try:
                    data = connection.recv(16384)
                except socket.timeout:
                    continue
                if not data:
                    return
                buffer += data
                if len(buffer) > 65536:
                    raise ValueError("caller frame buffer exceeded")
                while len(buffer) >= 3:
                    kind, length = buffer[0], int.from_bytes(buffer[1:3], "big")
                    if len(buffer) < length + 3:
                        break
                    payload, buffer = buffer[3:3 + length], buffer[3 + length:]
                    if kind == 1:
                        if payload != uuid.UUID(self.uuid).bytes:
                            raise ValueError("caller UUID mismatch")
                        identified = True
                        self.connected.set()
                    elif kind == 0:
                        return
                    elif kind == 16:
                        if not identified or length != 320:
                            raise ValueError("invalid caller audio")
                        self.received_frames += 1
                        if self.source == "external-pcm":
                            with self.external_lock:
                                if self.external_attached and not self.external_gated and self.console.call is not None:
                                    self._enqueue_external(self.playback, time.monotonic(), payload, "output")
                        else:
                            try:
                                self.playback.put_nowait(payload)
                            except queue.Full:
                                try: self.playback.get_nowait()
                                except queue.Empty: pass
                                self.playback.put_nowait(payload)
        except (OSError, ValueError) as error:
            # After our own AudioSocket hangup, the PBX closing this leg is expected.
            if not self.stop.is_set() and not (self.remote_hangup_sent and isinstance(error, OSError)):
                self.error = type(error).__name__
                with self.external_lock:
                    if not self.external_gated and self.first_external_fault is None:
                        self.first_external_fault = {**md.fault('local-caller', 'caller-socket', error),
                                                     'external_queue': self.external_queue_snapshot()}

    def close(self):
        self.stop.set()
        self.gate_external()
        self.socket.close()
        if self.connection:
            try: self.connection.shutdown(socket.SHUT_RDWR)
            except OSError: pass
            self.connection.close()
        self.thread.join(timeout=2)
        if self.manager:
            self.manager.close()
