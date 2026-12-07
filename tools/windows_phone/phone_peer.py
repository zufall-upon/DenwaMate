"""One WSL-local /external-caller connection for an owned Windows phone call.

No enrollment, discovery, billing, microphone, default endpoint or file I/O.
The supervisor supplies the binding captured for this call, never /status's
latest call. Both clocks below use seconds from monotonic clocks, not UTC.
"""
import json
import math
import re
import struct
import time


_RAW = getattr(time, "CLOCK_MONOTONIC_RAW", None)


def raw_monotonic():
    """WSL seconds that NTP never slews, for comparing with the worker's tick.

    The worker stamps audio with GetTickCount64, which Windows does not slew.
    WSL's CLOCK_MONOTONIC (time.monotonic) is slewed by chrony: after a WSL
    boot it gained 4.3 s on the worker's tick, so every caller frame of the
    12/07 v0.2.12 call looked 4.3 s old and was dropped as stale.
    """
    return time.clock_gettime(_RAW) if _RAW is not None else time.monotonic()


class Clock:
    def __init__(self, sent, native_tick, received):
        # Owner ping: native tick was sampled between WSL sent and received.
        # All three are in the raw (unslewed) WSL clock of PhonePeer.raw.
        if not all(math.isfinite(t) and t >= 0 for t in (sent, native_tick, received)):
            raise ValueError("invalid clock observation")
        if not 0 <= received - sent <= .050:
            raise ValueError("clock observation too slow")
        self.native = native_tick
        self.earliest = sent
        self.latest = received

    def stamp(self, native_tick, now):
        return self.judge(native_tick, now)[0]

    def judge(self, native_tick, now):
        """(earliest WSL time, None) for a fresh frame, else (None, reason)."""
        delta = native_tick - self.native
        earliest = self.earliest + delta
        # Never turn backlogged or pre-ownership audio into a fresh frame.
        if delta < 0:
            return None, "early"
        if earliest < now - .200:
            return None, "stale"
        # The frame was captured no later than the clock reply arrived plus
        # delta, but that bound includes the ping's return latency. Requiring
        # it to be in the past discarded every frame younger than that latency.
        # The stamp sent is the earliest bound, which must not be in the future.
        if earliest > now:
            return None, "future"
        return earliest, None


class PhonePeer:
    def __init__(self, port, binding, current, *, now=time.monotonic, raw=None, capability=None):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid local port")
        if not isinstance(binding, dict) or set(binding) != {"call_record_id", "connection_generation"}:
            raise ValueError("missing owned call binding")
        identity, generation = binding["call_record_id"], binding["connection_generation"]
        if not isinstance(identity, str) or not identity or type(generation) is not int or generation < 0:
            raise ValueError("invalid call binding")
        self.port, self.binding, self.current, self.now = port, dict(binding), current, now
        # now: the reception's clock, used for every stamp it sends or receives.
        # raw: the clock compared with the worker's tick (see Clock). A test
        # that supplies its own now uses it for both.
        self.raw = raw if raw is not None else (raw_monotonic if now is time.monotonic else now)
        self.ws = None
        self.used = self.ready = self.stopped = False
        self.last_input = -math.inf
        self.capability = capability
        self.closing_token = None
        self.closing_state = None
        self.cancel_requested = False
        # Local counts only (no audio or identifiers): phone frames from the
        # worker, and why any were not forwarded to the reception.
        self.input_counts = {"received": 0, "sent": 0, "stale": 0, "future": 0, "early": 0, "repeat": 0}
        # Where a frame was delayed (milliseconds, no audio or identifiers): its
        # largest age when judged here, how many were 100 ms or older, and the
        # longest pause of this reader between two passes over the worker pipe.
        self.input_timing = {"age_max_ms": 0, "aged_100ms": 0, "loop_gap_max_ms": 0}
        # The AI's voice on its way to the phone (counts only): frames from the
        # reception, written to the worker, too old here, or not written
        # (worker pipe full, or the caller already hung up).
        self.output_counts = {"received": 0, "sent": 0, "stale": 0, "dropped": 0}
        self.media_outcome = None

    def note_media_outcome(self, outcome):
        # The worker's own media counts, kept even without a phone record.
        self.media_outcome = outcome if isinstance(outcome, dict) else None

    def note_output_dropped(self):
        # Called by the worker link for a counted frame it could not write.
        if self.output_counts["sent"] > 0:
            self.output_counts["sent"] -= 1
        self.output_counts["dropped"] += 1

    def note_loop_gap(self, seconds):
        if math.isfinite(seconds) and seconds > 0:
            gap = int(seconds * 1000)
            if gap > self.input_timing["loop_gap_max_ms"]:
                self.input_timing["loop_gap_max_ms"] = gap

    def live(self):
        try:
            valid = not self.stopped and self.current() is True
        except Exception:
            valid = False
        if not valid:
            self.close()
            raise ValueError("phone call retired")

    def attach(self, *, connect=None):
        self.live()
        if self.used:
            raise ValueError("phone call already attached")
        self.used = True
        if connect is None:
            from websockets.sync.client import connect
        host = f"127.0.0.1:{self.port}"
        try:
            self.ws = connect("ws://" + host + "/external-caller", origin="http://" + host,
                              proxy=None, open_timeout=3, close_timeout=1)
            self.live()
            hello = {"type": "external-pcm", **self.binding}
            if self.capability is not None:
                hello["phone_capability"] = self.capability
            self.ws.send(json.dumps(hello))
            if json.loads(self.ws.recv(timeout=3)) != {"type": "ready", "rate": 8000, "frame_samples": 160}:
                raise ValueError("phone media handshake rejected")
            self.live()
        except BaseException:
            self.close()
            raise

    def output_opened(self):
        # Called only on the native worker's acknowledgment for the retained
        # call, after both phone pins reached RUN, not merely on socket attach.
        self.live()
        if self.ws is None or self.ready:
            raise ValueError("unexpected phone output readiness")
        self.ws.send('{"type":"duplex-ready"}')
        self.ready = True

    def remote_ended(self):
        # The owned phone call ended on the far side; no further input follows.
        self.live()
        if self.ws is None or not self.ready:
            raise ValueError("unexpected phone end")
        self.ws.send('{"type":"remote-ended"}')

    def capture(self, clock, first_native_sample_tick, pcm):
        self.live()
        if not self.ready or not isinstance(pcm, bytes) or len(pcm) != 320:
            raise ValueError("unbound or malformed phone frame")
        now, raw = self.now(), self.raw()
        stamp, reason = clock.judge(first_native_sample_tick, raw)
        if stamp is not None:
            stamp += now - raw  # The same age, expressed on the reception's clock.
        self.input_counts["received"] += 1
        age = raw - (clock.earliest + first_native_sample_tick - clock.native)
        if reason not in ("early", "future") and math.isfinite(age):
            age_ms = int(age * 1000)
            if age_ms > self.input_timing["age_max_ms"]:
                self.input_timing["age_max_ms"] = age_ms
            if age_ms >= 100:
                self.input_timing["aged_100ms"] += 1
        if reason is None and stamp <= self.last_input:
            reason = "repeat"
        if reason is not None:
            self.input_counts[reason] += 1
            return False
        try:
            self.ws.send(struct.pack("!d", stamp) + pcm)
        except Exception:
            if not self._stop_pending():
                raise
            return False
        self.last_input = stamp
        self.input_counts["sent"] += 1
        return True

    def _stop_pending(self):
        """A send can find the socket closed before the server's stop is read.

        Without this an ordinary stop looks like a failed reception.
        """
        try:
            for _ in range(64):
                message = self.ws.recv(timeout=.05)
                if isinstance(message, str) and json.loads(message) == {"type": "stopped"}:
                    self.close()
                    return True
        except Exception:
            pass
        return False

    def receive(self, clock, enqueue, closing, timeout=.02):
        """Single owner loop; enqueue receives an absolute native expiry."""
        self.live()
        if not self.ready or not 0 <= timeout <= .1:
            raise ValueError("invalid phone receiver state")
        try:
            message = self.ws.recv(timeout=timeout)
        except TimeoutError:
            return
        self.live()
        if isinstance(message, bytes):
            if len(message) != 328:
                raise ValueError("invalid phone output")
            stamp, = struct.unpack("!d", message[:8])
            now = self.now()
            self.output_counts["received"] += 1
            if 0 <= now - stamp <= .2:
                # From the reception's clock to the raw clock, then the worker's tick.
                expiry = clock.native + stamp + (self.raw() - now) + .2 - clock.latest
                self.output_counts["sent"] += 1
                if not enqueue(expiry, message[8:]):
                    raise ValueError("phone output unavailable")
            else:
                self.output_counts["stale"] += 1
            return
        command = json.loads(message)
        if command == {"type": "stopped"}:
            self.close()
            return
        if not isinstance(command, dict) or set(command) != {"type", "token"}:
            raise ValueError("unexpected phone control")
        token = command["token"]
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError("invalid closing token")
        if command["type"] == "fixed-closing" and (self.closing_token is None or self.closing_state == "played"):
            if token == self.closing_token:
                raise ValueError("duplicate closing request")
            self.closing_token = token
            self.closing_state = "sent"
            self.cancel_requested = False
        elif command["type"] != "fixed-closing-cancel" or self.closing_token != token:
            raise ValueError("stale closing request")
        else:
            self.cancel_requested = True
        closing(command["type"], token)

    def closing_result(self, token, state):
        self.live()
        if self.cancel_requested and token == self.closing_token and state in {"playing","played"}:
            return
        allowed = {"sent": ("playing", "interrupted", "failed"),
                   "playing": ("played", "interrupted", "failed"), "played": ("interrupted",)}
        if (not self.ready or not token or token != self.closing_token
                or state not in allowed.get(self.closing_state, ())):
            raise ValueError("stale phone closing result")
        self.ws.send(json.dumps({"type": "fixed-closing-result", "token": token, "state": state}))
        self.closing_state = state
        if state in {"failed","interrupted"}:
            self.closing_token = None

    def close(self):
        self.stopped = True
        self.closing_token = None
        self.closing_state = None
        ws, self.ws = self.ws, None
        if ws is not None:
            ws.close()
