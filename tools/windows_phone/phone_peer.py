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


class Clock:
    def __init__(self, sent, native_tick, received):
        # Owner ping: native tick was sampled between WSL sent and received.
        if not all(math.isfinite(t) and t >= 0 for t in (sent, native_tick, received)):
            raise ValueError("invalid clock observation")
        if not 0 <= received - sent <= .050:
            raise ValueError("clock observation too slow")
        self.native = native_tick
        self.earliest = sent
        self.latest = received

    def stamp(self, native_tick, now):
        delta = native_tick - self.native
        earliest, latest = self.earliest + delta, self.latest + delta
        # Never turn backlogged or pre-ownership audio into a fresh frame.
        if not (delta >= 0 and now - .200 <= earliest <= latest <= now):
            return None
        return earliest


class PhonePeer:
    def __init__(self, port, binding, current, *, now=time.monotonic, capability=None):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("invalid local port")
        if not isinstance(binding, dict) or set(binding) != {"call_record_id", "connection_generation"}:
            raise ValueError("missing owned call binding")
        identity, generation = binding["call_record_id"], binding["connection_generation"]
        if not isinstance(identity, str) or not identity or type(generation) is not int or generation < 0:
            raise ValueError("invalid call binding")
        self.port, self.binding, self.current, self.now = port, dict(binding), current, now
        self.ws = None
        self.used = self.ready = self.stopped = False
        self.last_input = -math.inf
        self.capability = capability
        self.closing_token = None
        self.closing_state = None
        self.cancel_requested = False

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
        stamp = clock.stamp(first_native_sample_tick, self.now())
        if stamp is None or stamp <= self.last_input:
            return False
        self.ws.send(struct.pack("!d", stamp) + pcm)
        self.last_input = stamp
        return True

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
            if 0 <= self.now() - stamp <= .2:
                expiry = clock.native + stamp + .2 - clock.latest
                if not enqueue(expiry, message[8:]):
                    raise ValueError("phone output unavailable")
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
