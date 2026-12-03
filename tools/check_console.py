#!/usr/bin/env python3
"""Public WebSocket controls + real Asterisk/Rust + synthetic browser peer."""
import sys
sys.dont_write_bytecode = True
from collections import deque
import json
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
import wave
from urllib.request import urlopen
from websockets.sync.client import connect
from websockets.sync.server import serve
import poc_server as app
import check_poc as lab
from speech_media import anchors
from reception_history import ReceptionHistory


def status(port):
    with urlopen(f"http://127.0.0.1:{port}/status", timeout=2) as response:
        return json.load(response)


def action(ws, command, expect_ok=True):
    ws.send(json.dumps(command))
    end = time.monotonic() + 20
    while time.monotonic() < end:
        event = json.loads(ws.recv(timeout=20))
        if event["type"] == "result":
            lab.check(event["ok"] == expect_ok, event.get("error", "unexpected action result"))
            return
    raise AssertionError("control result timed out")


class SyntheticBrowser:
    """A protocol test peer, not an AudioWorklet or proof of human hearing."""
    def __init__(self, port, frequency=900, report_played=True):
        self.frequency = frequency
        self.report_played = report_played
        self.ws = connect(f"ws://127.0.0.1:{port}/audio", proxy=None, close_timeout=1)
        self.ws.send(json.dumps({"type": "ready", "mode": "synthetic", "rate": 8000}))
        self.epoch = json.loads(self.ws.recv())["epoch"]
        self.stop = threading.Event()
        self.samples = deque(maxlen=16000)
        self.thread = threading.Thread(target=self.run, daemon=True); self.thread.start()

    def run(self):
        position, next_send = 0, time.monotonic()
        while not self.stop.is_set():
            if time.monotonic() >= next_send:
                pcm = struct.pack("<" + "h" * 160, *lab.tone(self.frequency, 160, position))
                self.ws.send(struct.pack("!I", self.epoch) + pcm)
                position += 160; next_send += 0.02
            try:
                message = self.ws.recv(timeout=0.005)
            except TimeoutError:
                continue
            if isinstance(message, str):
                event = json.loads(message)
                if event["type"] == "reset":
                    self.epoch = event["epoch"]; self.samples.clear()
                    self.ws.send(json.dumps({"type": "reset_ack", "epoch": self.epoch}))
            elif struct.unpack("!I", message[:4])[0] == self.epoch:
                self.samples.extend(struct.unpack("<" + "h" * ((len(message) - 4) // 2), message[4:]))
                if self.report_played:
                    self.ws.send(json.dumps({"type": "played", "epoch": self.epoch, "frames": 1}))

    def close(self):
        self.stop.set(); self.thread.join(timeout=2); self.ws.close()


def check_silent_input_accounting():
    lab.check("期限" in app.MEDIA_DISCARD_CAUSES["output_expired_bytes"] and
              "交代" in app.MEDIA_DISCARD_CAUSES["input_cleared"] and
              "交代" in app.MEDIA_DISCARD_CAUSES["output_cleared_bytes"] and
              "上限" in app.MEDIA_DISCARD_CAUSES["input_dropped"], "discard causes are mislabeled")
    peer = app.BrowserPeer()
    owner = object()
    try:
        peer.attach(owner, "synthetic")
        peer.ready = True
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as bridge:
            bridge.settimeout(2)
            peer.input(struct.pack("!I", peer.epoch) + bytes(320))
            bridge.sendto(bytes(320), ("127.0.0.1", peer.port))
            lab.check(bridge.recv(4096) == bytes(320), "silent input changed")
            lab.wait_for(lambda: peer.status()["from_browser"] == 1, 1, "valid silent browser frame was not counted")
            bridge.sendto(bytes(320), ("127.0.0.1", peer.port))
            lab.check(bridge.recv(4096) == bytes(320), "missing-input silence changed")
            lab.check(peer.status()["from_browser"] == 1, "missing input was counted as a browser frame")
    finally:
        peer.detach(owner)
        peer.close()


def check_mock_peer_io_failure_propagates():
    class FailedSocket:
        def __init__(self, sock, operation):
            self.sock, self.operation = sock, operation

        def __getattr__(self, name):
            return getattr(self.sock, name)

        def recvfrom(self, *args):
            if self.operation == "receive":
                raise OSError("injected receive failure")
            return self.sock.recvfrom(*args)

        def sendto(self, *args):
            if self.operation == "send":
                raise OSError("injected send failure")
            return self.sock.sendto(*args)

    for operation in ("send", "receive"):
        peer = app.MockPeer()
        peer.sock = FailedSocket(peer.sock, operation)
        try:
            if operation == "send":
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
                    client.sendto(bytes(320), ("127.0.0.1", peer.port))
                    lab.wait_for(lambda: peer.error is not None, 2, "mock peer send error was lost")
            else:
                lab.wait_for(lambda: peer.error is not None, 2, "mock peer receive error was lost")
            lab.wait_for(lambda: not peer.active, 2, "mock peer I/O failure did not gate old audio")
            lab.check(operation in peer.error, "mock peer I/O failure was misclassified")
        finally:
            peer.close()
    print("PASS: mock peer send/receive failures gate audio and propagate to the console monitor")


def check_large_live_delta_packetization():
    peer = app.MockPeer()
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.bind(("127.0.0.1", 0)); receiver.settimeout(0.1)
    try:
        # Stop only the synthetic producer, not the adapter receiver. An early
        # half-frame must be discarded without constraining later delta sizes.
        peer.transport.stop.set(); peer.transport.thread.join(timeout=1)
        early = struct.pack("<" + "h" * 80, *([12000] * 80))
        peer.transport.emit({"type": "session.output_audio.delta", "delta": app.base64.b64encode(app.encode_ulaw(early)).decode()})
        peer.transport.emit({"type": "session.usage.updated", "usage": {"seconds": 0.125}})
        lab.wait_for(lambda: peer.ai.usage_seconds == 0.125, 2, "early half-frame was not consumed before media startup")
        receiver.sendto(bytes(320), ("127.0.0.1", peer.port))
        lab.wait_for(lambda: peer.packets >= 1, 2, "mock peer did not learn the media address")
        try:
            receiver.recvfrom(65535)
        except socket.timeout:
            pass
        else:
            raise AssertionError("discarded pre-address audio was replayed at media startup")
        for sample_count in (3200, 35200):
            pcm = struct.pack("<" + "h" * sample_count, *([8000, -12000, 2000, -4000] * (sample_count // 4)))
            expected = app.decode_ulaw(app.encode_ulaw(pcm))
            peer.transport.emit({"type": "session.output_audio.delta", "delta": app.base64.b64encode(app.encode_ulaw(pcm)).decode()})
            received, sizes = bytearray(), []
            deadline = time.monotonic() + 2
            while len(received) < len(expected) and time.monotonic() < deadline:
                try: data, _ = receiver.recvfrom(65535)
                except socket.timeout: continue
                sizes.append(len(data)); received.extend(data)
            lab.check(not peer.error, f"legal large Live delta caused media failure: {peer.error}")
            lab.check(sizes and max(sizes) <= 4096, f"Live delta was not packetized: {sizes}; received {len(received)}/{len(expected)} bytes after early half-frame")
            lab.check(bytes(received) == expected, f"Live delta PCM lost/reordered: {len(received)}/{len(expected)} bytes")
        peer.gate()
        peer.transport.emit({"type": "session.output_audio.delta", "delta": app.base64.b64encode(app.encode_ulaw(early)).decode()})
        try:
            receiver.recvfrom(65535)
        except socket.timeout:
            pass
        else:
            raise AssertionError("gated Live audio reached the old route")
        print("PASS: early half-frame discarded without suppressing later 6400/70400-byte Live PCM; complete ordered packetization and post-gate rejection")
    finally:
        peer.close(); receiver.close()


def check_actual_live_websocket_packetization_and_gate():
    peer = app.MockPeer(transport_mode="websocket")
    server = peer.server
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.bind(("127.0.0.1", 0)); receiver.settimeout(0.1)
    try:
        lab.check(peer.ai.state == "active" and server.connection.socket.getsockname()[0] == "127.0.0.1", "real local mock did not start")
        server.engine.stop.set(); server.engine.thread.join(timeout=1)
        early = struct.pack("<" + "h" * 80, *([12000] * 80))
        server.engine.emit({"type": "session.output_audio.delta", "delta": app.base64.b64encode(app.encode_ulaw(early)).decode()})
        server.engine.emit({"type": "session.usage.updated", "usage": {"seconds": 0.125}})
        lab.wait_for(lambda: peer.ai.usage_seconds == 0.125, 2, "early wire event not consumed")
        receiver.sendto(bytes(320), ("127.0.0.1", peer.port))
        lab.wait_for(lambda: peer.packets >= 1 and "session.input_audio.append" in server.commands, 2, "real wire input missing")
        try:
            receiver.recvfrom(65535)
        except socket.timeout:
            pass
        else:
            raise AssertionError("early wire audio replayed after address acquisition")
        for count in (3200, 35200):
            pcm = struct.pack("<" + "h" * count, *([8000, -12000, 2000, -4000] * (count // 4)))
            expected = app.decode_ulaw(app.encode_ulaw(pcm))
            server.engine.emit({"type": "session.output_audio.delta", "delta": app.base64.b64encode(app.encode_ulaw(pcm)).decode()})
            received, sizes = bytearray(), []
            deadline = time.monotonic() + 3
            while len(received) < len(expected) and time.monotonic() < deadline:
                try: data, _ = receiver.recvfrom(65535)
                except socket.timeout: continue
                sizes.append(len(data)); received.extend(data)
            lab.check(bytes(received) == expected and max(sizes, default=0) <= 4096,
                      f"actual WebSocket PCM lost or reordered: {len(received)}/{len(expected)}")
        peer.gate()
        peer.finalizer.join(timeout=4)
        lab.check(not peer.finalizer.is_alive() and peer.ai.state == "closed" and peer.ai.usage_seconds == 2,
                  f"wire finalization failed: {peer.ai.state} / {peer.error}")
        lab.check(all(kind in server.after_close for kind in ("session.output_audio.delta", "session.output_transcript.delta", "session.usage.updated", "session.closed")),
                  "gate/final events bypassed real WebSocket")
        lab.check(any(event.segment == "ai" and event.text == "遅着の模擬文字" for event in peer.ai.transcripts), "late wire text lost AI segment")
        try:
            receiver.recvfrom(65535)
        except socket.timeout:
            pass
        else:
            raise AssertionError("post-gate wire audio reached old UDP route")
    finally:
        peer.close(); receiver.close()
    lab.check(not server.thread.is_alive() and not server.handler_thread.is_alive() and not server.sender.is_alive() and not peer.transport.thread.is_alive(), "per-call wire threads leaked")
    print("PASS: actual loopback Live WebSocket early/large PCM, input, post-gate audio rejection, AI text, cumulative usage and close")


def check_actual_live_websocket_disconnect_and_start_failure():
    # Normal WebSocket close during an active route is not a successful call.
    peer = app.MockPeer(transport_mode="websocket")
    server = peer.server
    try:
        server.connection.close()
        lab.wait_for(lambda: peer.error is not None and not peer.active, 3, "normal wire close did not fault and gate active route")
        peer.gate()  # Synchronize with the thread that published the gate.
        peer.finalizer.join(timeout=4)
        lab.check(peer.ai.state == "finalization-unconfirmed" and not peer.ai.finalized, "wire close without final event claimed success")
    finally:
        peer.close()
    lab.check(not server.thread.is_alive(), "disconnected mock server leaked")

    # A malformed peer event must not kill the receiver thread while leaving
    # the public media route apparently active.
    for event in ({"type": "session.output_audio.delta"}, None, [],
                  {"type": "error", "error": None},
                  {"type": "session.usage.updated", "usage": None},
                  {"type": "session.usage.updated", "usage": {"seconds": 10**400}}):
        peer = app.MockPeer(transport_mode="websocket")
        server = peer.server
        try:
            server.connection.send(json.dumps(event))
            lab.wait_for(lambda: peer.error is not None and not peer.active, 3, "malformed wire event left route active")
            peer.gate()
            peer.finalizer.join(timeout=4)
            lab.check(not peer.receiver.is_alive() and not peer.finalizer.is_alive(), "malformed wire event leaked receiver/finalizer")
        finally:
            peer.close()
        lab.check(not server.thread.is_alive() and not server.sender.is_alive() and
                  not server.handler_thread.is_alive() and not peer.transport.thread.is_alive(),
                  "malformed-event mock server/writer leaked")

    # Receive cumulative usage over the real wire, then disconnect before the
    # terminal notification. It is not equivalent to session.closed.
    peer = app.MockPeer(transport_mode="websocket")
    server = peer.server
    original = server.engine.send
    def omit_closed(message):
        if json.loads(message)["type"] == "session.close":
            server.engine.stop.set()
            server.engine.emit({"type": "session.usage.updated", "usage": {"seconds": 7}})
        else:
            original(message)
    server.engine.send = omit_closed
    try:
        peer.gate(); peer.finalizer.join(timeout=4)
        lab.check(peer.ai.state == "finalization-unconfirmed" and not peer.ai.finalized and peer.ai.usage_seconds == 7,
                  f"wire missing-final outcome lost: {peer.ai.state}/{peer.ai.usage_seconds}")
    finally:
        peer.close()
    lab.check(not server.thread.is_alive(), "unconfirmed mock server leaked")

    class RejectingServer(app.LoopbackLiveServer):
        instances = []
        def __init__(self, fixture=None):
            super().__init__(fixture); self.instances.append(self)
        def handle(self, ws):
            self.handler_thread = threading.current_thread()
            self.connection = ws
            json.loads(ws.recv(timeout=2))
            ws.send(json.dumps({"type": "error", "error": {"code": "startup_rejected"}}))

    saved = app.LoopbackLiveServer
    app.LoopbackLiveServer = RejectingServer
    try:
        try:
            app.MockPeer(transport_mode="websocket")
        except RuntimeError as error:
            # Server codes outside the known list are recorded only as "other".
            lab.check("Live rejected command: other" in str(error), "startup failure misclassified")
        else:
            raise AssertionError("rejected startup was treated as active")
    finally:
        app.LoopbackLiveServer = saved
    lab.check(len(RejectingServer.instances) == 1 and not RejectingServer.instances[0].thread.is_alive(), "rejected startup leaked mock server")
    class ObservedServer(app.LoopbackLiveServer):
        instances = []
        def __init__(self, fixture=None):
            super().__init__(fixture); self.instances.append(self)
    real_socket = socket.socket
    def fail_udp(family=socket.AF_INET, kind=socket.SOCK_STREAM, *args, **kwargs):
        if family == socket.AF_INET and kind == socket.SOCK_DGRAM:
            raise OSError("injected UDP startup failure")
        return real_socket(family, kind, *args, **kwargs)
    app.LoopbackLiveServer = ObservedServer
    socket.socket = fail_udp
    try:
        try:
            app.MockPeer(transport_mode="websocket")
        except OSError as error:
            lab.check("UDP startup" in str(error), "post-handshake startup failure was masked")
        else:
            raise AssertionError("failed media socket startup succeeded")
    finally:
        socket.socket = real_socket
        app.LoopbackLiveServer = saved
    lab.check(len(ObservedServer.instances) == 1 and not ObservedServer.instances[0].thread.is_alive() and
              not ObservedServer.instances[0].sender.is_alive(), "post-handshake startup leaked server or producer")
    print("PASS: actual WebSocket normal disconnect, missing final notification and rejected startup stay fault/unconfirmed and clean up")


def check_actual_live_websocket_backpressure_does_not_block_gate():
    release = threading.Event()
    def held_reader(ws):
        ws.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        lab.check(json.loads(ws.recv(timeout=2))["type"] == "session.start", "pressure fixture startup")
        ws.send(json.dumps({"type": "session.started", "session": {"id": "held-reader"}}))
        release.wait(5)

    with serve(held_reader, "127.0.0.1", 0, max_queue=1, max_size=262144, close_timeout=0.5, compression=None) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        port = server.socket.getsockname()[1]
        def transport():
            connection = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{port}/v1/live/sessions").transport
            connection.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            return app.BoundedWebSocketTransport(connection, timeout=1)
        peer = app.MockPeer(transport_factory=transport)
        feed_stop = threading.Event()
        def feed():
            while not feed_stop.is_set() and peer.active:
                try: peer.input_queue.put((time.monotonic(), bytes(4096)), timeout=0.05)
                except app.queue.Full: pass
        feeder = threading.Thread(target=feed); feeder.start()
        try:
            # Observe the very same native WebSocket send still in progress,
            # rather than treating a mocked sleep as TCP backpressure.
            deadline, blocked = time.monotonic() + 4, False
            while time.monotonic() < deadline and peer.active:
                if peer.transport.in_flight.wait(0.05):
                    time.sleep(0.12)
                    if peer.transport.in_flight.is_set():
                        blocked = True
                        break
            lab.check(blocked, "did not induce a blocked actual WebSocket send")
            start = time.monotonic(); peer.gate(); elapsed = time.monotonic() - start
            lab.check(elapsed < 0.2 and not peer.active, f"backpressure blocked gate: {elapsed:.3f}s")
            stop_start = time.monotonic(); peer.close(); stop_elapsed = time.monotonic() - stop_start
            lab.check(stop_elapsed < 2.5, f"backpressure blocked peer stop: {stop_elapsed:.3f}s")
            lab.check(not peer.finalizer.is_alive() and not peer.sender.is_alive(), "blocked send prevented finalizer or sender cleanup")
            lab.check(peer.ai.state == "finalization-unconfirmed" and not peer.ai.finalized, "aborted stalled wire claimed successful finalization")
        finally:
            feed_stop.set(); release.set(); feeder.join(timeout=2); peer.close(); server.shutdown(); thread.join(timeout=3)
        lab.check(not peer.transport.thread.is_alive() and not thread.is_alive() and not feeder.is_alive(), "backpressure fixture leaked threads")
    print(f"PASS: real WebSocket backpressure bounded/aborted; audio gate {elapsed:.3f}s, peer stop {stop_elapsed:.3f}s")


def check_explicit_live_queue_overflow():
    engine = app.MockLiveTransport()
    try:
        for _ in range(65): engine.emit({"type": "session.usage.updated", "usage": {"seconds": 1}})
        lab.check(engine.dropped == 1 and engine.overflow.is_set() and engine.stop.is_set(), "mock event overflow was silent")
    finally:
        engine.close()
    peer = app.MockPeer()
    entered, release = threading.Event(), threading.Event()
    original = peer.ai.append_audio
    def held_append(data):
        entered.set(); release.wait(3); return original(data)
    peer.ai.append_audio = held_append
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        client.sendto(bytes(320), ("127.0.0.1", peer.port))
        lab.check(entered.wait(1), "overflow fixture did not hold sender")
        for _ in range(120):
            client.sendto(bytes(320), ("127.0.0.1", peer.port))
            time.sleep(0.001)
            if peer.input_dropped:
                break
        lab.wait_for(lambda: peer.input_dropped and not peer.active, 2, "input overflow was not counted and gated")
        lab.check("overflow" in peer.error, "input overflow was not a fault")
    finally:
        release.set(); client.close(); peer.close()
    # A non-cancellable injected transport is not the real WS implementation;
    # even that test seam must leave finalization unconfirmed and stop its mock.
    peer = app.MockPeer()
    entered, release = threading.Event(), threading.Event()
    def stuck_append(data):
        entered.set(); release.wait(3)
    peer.ai.append_audio = stuck_append
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        client.sendto(bytes(320), ("127.0.0.1", peer.port))
        lab.check(entered.wait(1), "held sender fixture did not start")
        peer.gate(); peer.finalizer.join(timeout=2)
        lab.check(not peer.finalizer.is_alive() and peer.ai.state == "finalization-unconfirmed" and
                  peer.error == "mock Live sender did not stop" and peer.transport.stop.is_set() and not peer.transport.thread.is_alive(),
                  "stalled injected sender did not release mock/mark finalization unconfirmed")
    finally:
        release.set(); client.close(); peer.close(); peer.sender.join(timeout=1)
    lab.check(not peer.sender.is_alive(), "released sender was not reclaimed")
    print("PASS: bounded Live mock event queue overflow is counted and faults/stops production")


def check_live_sender_does_not_burst_after_stall():
    for mode in ("memory", "websocket"):
        peer = app.MockPeer(transport_mode=mode)
        connection = peer.transport.connection if peer.server else peer.transport
        original = connection.send
        held = []
        def delayed(message):
            if json.loads(message)["type"] == "session.input_audio.append" and not held:
                held.append(True)
                time.sleep(0.08)
            return original(message)
        connection.send = delayed
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            frames = [struct.pack("<" + "h" * 160, *([1000 + 1000*i] * 160)) for i in range(10)]
            trace = peer.server.engine.inputs if peer.server else peer.transport.inputs
            for frame in frames:
                client.sendto(frame, ("127.0.0.1", peer.port)); time.sleep(0.02)
            lab.wait_for(lambda: len(trace) == len(frames), 2, "stalled input queue did not drain")
            sent = list(trace)
            # Measure the receiving end, not entry to a call that can block.
            gaps = [b[0]-a[0] for a, b in zip(sent, sent[1:])]
            lab.check(all(gap >= 0.015 for gap in gaps), f"stalled {mode} Live sender burst audio: {gaps}")
            lab.check([data for _, data in sent] == [app.decode_ulaw(app.encode_ulaw(frame)) for frame in frames],
                      f"stalled {mode} input lost, duplicated or reordered PCM")
            lab.check(not peer.error and not peer.input_dropped and peer.input_max_wait_ms > 40,
                      "sender delay was not reported or caused unexpected loss")
        finally:
            client.close(); peer.close()
    peer = app.MockPeer()
    entered = threading.Event()
    original = peer.ai.append_audio
    def long_stall(data):
        entered.set(); time.sleep(0.65); return original(data)
    peer.ai.append_audio = long_stall
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        client.sendto(bytes(320), ("127.0.0.1", peer.port))
        lab.check(entered.wait(1), "long-stall sender did not start")
        client.sendto(bytes(320), ("127.0.0.1", peer.port))
        lab.wait_for(lambda: not peer.active, 2, "stale input was not faulted and gated")
        lab.check(peer.input_dropped == 1 and peer.input_max_wait_ms > 500 and "latency" in peer.route_error,
                  "stale input loss or fault was not explicit")
    finally:
        client.close(); peer.close()
    peer = app.MockPeer()
    peer.ai.append_audio = lambda data: False
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        client.sendto(bytes(320), ("127.0.0.1", peer.port))
        lab.wait_for(lambda: not peer.active, 2, "rejected input did not gate")
        lab.check(peer.input_dropped == 1 and "rejected captured input" in peer.route_error,
                  "rejected captured input was silently lost")
    finally:
        client.close(); peer.close()
    print("PASS: stalled Live sender reports input queue latency; memory/actual WS receive preserves ordered PCM without a catch-up burst")


def check_prestarted_capture_buffer_is_bounded_and_paced():
    for scenario in ("resume", "overflow", "timeout"):
        release = threading.Event()
        class HeldStartup(app.LoopbackLiveServer):
            def handle(self, ws):
                release.wait(3)
                super().handle(ws)
        server = HeldStartup()
        def local_transport():
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{server.port}/v1/live/sessions")
            return app.BoundedWebSocketTransport(ai.transport)
        peer = app.MockPeer(transport_factory=local_transport, wait_started=False)
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            frames = [struct.pack("<" + "h" * 160, *([1000 + 1000*i] * 160)) for i in range(4)]
            for i in range(50 if scenario == "overflow" else 1 if scenario == "timeout" else len(frames)):
                client.sendto(frames[i % len(frames)], ("127.0.0.1", peer.port))
                time.sleep(0.001 if scenario == "overflow" else 0.02)
                if scenario == "overflow" and peer.input_dropped:
                    break
            if scenario == "overflow":
                lab.wait_for(lambda: not peer.active, 2, "pre-start overflow did not gate")
                lab.check(peer.input_dropped == 1 and "overflow" in peer.route_error, "pre-start overflow was silent")
            elif scenario == "timeout":
                lab.wait_for(lambda: not peer.active, 2, "pre-start timeout did not gate")
                lab.check(peer.input_dropped == 1 and peer.input_max_wait_ms >= 500 and "startup input wait" in peer.route_error,
                          "pre-start timeout was silent")
            else:
                lab.wait_for(lambda: peer.packets == len(frames), 1, "pre-start frames were not captured")
                lab.check(peer.ai.state == "starting" and not server.engine.inputs, "audio was sent before session.started")
                release.set()
                lab.check(peer.startup_ready.wait(2) and peer.ai.state == "active", "delayed session did not start")
                lab.wait_for(lambda: len(server.engine.inputs) >= len(frames), 2, "pre-start frames were not delivered")
                sent = list(server.engine.inputs)[:len(frames)]
                expected = [app.decode_ulaw(app.encode_ulaw(frame)) for frame in frames]
                lab.check([data for _, data in sent] == expected, "pre-start frames lost, duplicated or reordered")
                gaps = [b[0]-a[0] for a, b in zip(sent, sent[1:])]
                lab.check(all(gap >= 0.015 for gap in gaps) and not peer.input_dropped and peer.input_max_wait_ms >= 40,
                          f"pre-start backlog was burst or hidden: {gaps}/{peer.input_max_wait_ms}")
        finally:
            release.set(); client.close(); peer.close(); server.close()
    print("PASS: pre-session capture is bounded, ordered and paced; timeout/overflow are counted and fault")


def check_public_delayed_session_start(console, port, ws, timeout=False):
    release = threading.Event()
    failures = []
    old_server, old_peer = app.LoopbackLiveServer, app.MockPeer
    old_mode = console.mock_transport
    class HeldStartup(old_server):
        def handle(self, connection):
            release.wait(4)
            super().handle(connection)
    class ObservedPeer(old_peer):
        instances = []
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.instances.append(self)
    def start():
        try:
            with connect(f"ws://127.0.0.1:{port}/control", proxy=None, close_timeout=1) as other:
                action(other, {"action": "start"}, expect_ok=not timeout)
        except Exception as error:
            failures.append(error)
    app.LoopbackLiveServer, app.MockPeer = HeldStartup, ObservedPeer
    console.mock_transport = "websocket"
    thread = threading.Thread(target=start)
    try:
        thread.start()
        lab.wait_for(lambda: ObservedPeer.instances and ObservedPeer.instances[0].packets >= 5 and
                     ObservedPeer.instances[0].input_queue.qsize() < ObservedPeer.instances[0].packets,
                     10, "public delayed startup did not capture Asterisk media")
        peer = ObservedPeer.instances[0]
        with peer.input_queue.mutex:
            pending = [data for _, data in list(peer.input_queue.queue)]
        lab.check(peer.ai.state == "starting" and pending and not peer.server.engine.inputs,
                  "pre-start public media was not held before session.started")
        if timeout:
            lab.wait_for(lambda: not peer.active, 2, "public startup delay did not fault")
        release.set()
        thread.join(timeout=8)
        lab.check(not thread.is_alive() and not failures, f"delayed public startup failed: {failures}")
        if timeout:
            current = status(port)
            lab.check(current["state"] == "fault" and any(
                event["kind"] == "媒体破棄" and "input_dropped=1" in event["text"] and
                "startup input wait" in event["text"] for event in current["events"]),
                "public startup timeout lost its captured-input drop and cause")
        else:
            lab.wait_for(lambda: len(peer.server.engine.inputs) >= len(pending) + 1, 3, "buffered public media was not delivered")
            observed = [data for _, data in list(peer.server.engine.inputs)]
            expected = [app.decode_ulaw(app.encode_ulaw(data)) for data in pending]
            lab.check(observed[1:1+len(expected)] == expected and not peer.input_dropped,
                      "buffered Asterisk media was lost or reordered during public startup")
            lab.check(peer.input_max_wait_ms > 0, "pre-start queue delay was not reported")
            action(ws, {"action": "stop"})
            lab.check(status(port)["end_reason"] == "test-stop", "delayed public startup did not stop cleanly")
    finally:
        release.set()
        thread.join(timeout=8)
        if console.call:
            console.action({"action": "stop"})
        app.LoopbackLiveServer, app.MockPeer = old_server, old_peer
        console.mock_transport = old_mode
    print("PASS: delayed public session startup " + ("reports captured-input timeout and fault" if timeout else
          "buffers real-Asterisk audio and preserves its order"))


def check_retired_live_failures_keep_public_human(console, port, ws):
    for failure in ("sender-disconnect", "finalization-event"):
        action(ws, {"action": "start"})
        lab.wait_for(lambda: console.state == "mock-ai", 12, "retired-failure call did not start")
        peer = console.call["ai"]
        browser = SyntheticBrowser(port)
        entered, release = threading.Event(), threading.Event()
        releaser, failures = None, []
        try:
            lab.wait_for(lambda: console.human.status()["ready"], 3, "retired-failure browser not ready")
            if failure == "sender-disconnect":
                original_send = peer.transport.connection.send
                def held_write(message):
                    if json.loads(message)["type"] == "session.input_audio.append":
                        entered.set()
                        if not release.wait(3):
                            raise OSError("retired sender fixture timed out")
                        peer.transport.connection.socket.shutdown(socket.SHUT_RDWR)
                    return original_send(message)
                peer.transport.connection.send = held_write
                lab.check(entered.wait(2), "retired sender did not enter writer")
                def release_after_gate():
                    try:
                        lab.wait_for(lambda: not peer.active, 2, "handoff did not gate held sender")
                    except Exception as error:
                        failures.append(error)
                    finally:
                        release.set()
                releaser = threading.Thread(target=release_after_gate)
                releaser.start()
            else:
                original_send = peer.server.engine.send
                def invalid_final_usage(message):
                    if json.loads(message)["type"] == "session.close":
                        peer.server.engine.stop.set()
                        peer.server.engine.emit({"type": "session.usage.updated", "usage": None})
                    else:
                        original_send(message)
                peer.server.engine.send = invalid_final_usage
            action(ws, {"action": "handoff"})
            if releaser:
                releaser.join(timeout=3)
                lab.check(not releaser.is_alive() and not failures, f"retired sender fixture failed: {failures}")
            peer.finalizer.join(timeout=4)
            lab.check(not peer.finalizer.is_alive(), "retired failure finalizer stalled")
            time.sleep(0.3)  # Let the public monitor observe the old AI error.
            lab.check(status(port)["state"] == "human", f"{failure} ended the established human route: {console.state}")
            lab.check(peer.ai.state == "finalization-unconfirmed" and not peer.ai.finalized and peer.error,
                      "retired failure lost its unconfirmed finalization/error")
            lab.check(peer.route_error is None and status(port)["ai_error"] == peer.error,
                      "retired failure was promoted to an active-route fault or lost from status")
            lab.wait_for(lambda: lab.strength(console.call["caller"].samples(time.monotonic() - 0.4), 900) > 1800,
                         3, "retired AI failure interrupted human-to-caller media")
            lab.wait_for(lambda: len(browser.samples) > 4000, 3, "retired AI failure interrupted caller-to-human media")
            action(ws, {"action": "hangup"})
            lab.check(console.ending == "local-bye" and console.summary["ai_finalization"] == "finalization-unconfirmed",
                      "retired AI failure replaced the confirmed SIP hangup result")
            lab.check(console.summary["ai_error"] == peer.error, "terminal summary lost the retired AI error")
            lab.check(not peer.server.thread.is_alive() and not peer.server.sender.is_alive() and
                      not peer.server.handler_thread.is_alive() and not peer.sender.is_alive() and
                      not peer.receiver.is_alive() and not peer.transport.thread.is_alive(),
                      "retired AI failure leaked per-call threads")
        finally:
            release.set()
            if releaser:
                releaser.join(timeout=3)
            browser.close()
    print("PASS: public handoff keeps both human media directions after retired writer disconnect/finalization failure; finalization stays unconfirmed")


class GreetingMarker:
    """Three non-overlapping caller markers, sent only during the greeting."""
    def __init__(self):
        self.position = 0

    def take(self, count):
        frame = self.position // 160
        frequency = 1100 if 25 <= frame < 45 else 1400 if 45 <= frame < 65 else 1800 if 65 <= frame < 85 else 530
        samples = lab.tone(frequency, count, self.position)
        self.position += count
        return samples


def check_greeting_preservation_and_async_output(console):
    call = console.call
    ai, caller = call["ai"], call["caller"]
    lab.check(ai.server is not None, "greeting measurement must use the actual local WebSocket")
    trace = ai.server.engine.inputs
    lab.wait_for(lambda: len(trace) >= 100, 5, "concurrent input did not reach the Live mock")
    inputs = [struct.unpack("<" + "h" * (len(pcm) // 2), pcm) for _, pcm in list(trace)]
    markers, marker_times = [], []
    for (at, _), samples in zip(list(trace), inputs):
        strengths = [(lab.strength(samples, f), f) for f in (1100, 1400, 1800)]
        strength, frequency = max(strengths)
        if strength > 6500:
            markers.append(frequency)
            marker_times.append(at)
    groups = [(frequency, markers.count(frequency)) for frequency in (1100, 1400, 1800)]
    lab.check(all(18 <= count <= 22 for _, count in groups), f"missing/duplicated greeting input markers: {groups}")
    lab.check(markers == sorted(markers), f"greeting input marker order changed: {groups}")
    pace = (marker_times[-1] - marker_times[0]) / (len(marker_times) - 1)
    lab.check(0.016 < pace < 0.027, f"greeting input was replayed without media pacing: {pace}")
    gaps = [b - a for a, b in zip(marker_times, marker_times[1:])]
    lab.check(all(0.008 < gap < 0.080 for gap in gaps), f"individual marker pacing gap: {min(gaps):.3f}/{max(gaps):.3f}")
    sent_markers = [(at, 1100 if 25 <= ts // 160 < 45 else 1400 if 45 <= ts // 160 < 65 else 1800)
                    for at, ts, _ in list(caller.sent) if 25 <= ts // 160 < 85]
    lab.check(len(sent_markers) == len(markers) == 60 and [f for _, f in sent_markers] == markers,
              f"RTP/WS marker frames missing, duplicated or reordered: {len(sent_markers)}/{groups}")
    delays = [received - sent for (sent, _), received in zip(sent_markers, marker_times)]
    lab.check(all(-0.02 < delay < 0.5 for delay in delays), f"RTP to Live mock delay retained a backlog: {min(delays):.3f}/{max(delays):.3f}")
    with wave.open(str(lab.ROOT / "fixtures/greeting.wav"), "rb") as wav:
        reference = struct.unpack("<" + "h" * wav.getnframes(), wav.readframes(wav.getnframes()))
    received = [samples for _, samples in list(caller.received) if len(samples) == 160]
    counts = [sum(lab.similarity(frame, samples) > 0.985 for samples in received) for _, frame in anchors(reference)]
    lab.check(all(count == 1 for count in counts), f"greeting missing or duplicated in caller RTP: {counts}")
    leaks = {f: sum(lab.strength(samples, f) > 6500 for samples in received) for f in (1100, 1400, 1800)}
    lab.check(not any(leaks.values()), f"caller markers leaked back toward caller: {leaks}")
    media = dict(part.split("=", 1) for part in lab.send_control(call["control_port"], "MEDIA").split())
    lab.check("asterisk_answer_ms" in call["observation"], "Asterisk post-Answer timestamp was not observed")
    gap = int(media["first_input_ms"]) - call["observation"]["asterisk_answer_ms"]
    sip_gap = int(media["first_input_ms"]) - call["observation"]["answer_ms"]
    lab.check(gap >= 0 and sip_gap >= -50, f"invalid answer-to-capture clock: {gap}/{sip_gap}ms")
    lab.check(int(media["first_forward_ms"]) < int(media["greeting_sent_ms"]), "AI input did not precede greeting completion")
    lab.check(int(media["first_forward_ms"]) - int(media["first_input_ms"]) < 250, f"first captured input was delayed: {media}")
    lab.check(int(media["input_dropped"]) == 0, f"greeting input overflow was hidden: {media}")
    lab.check(ai.input_dropped == 0 and int(media["input_max_wait_ms"]) < 500,
              f"input queue loss or sustained delay: {media}, peer drops={ai.input_dropped}")
    greeting_end = int(media["greeting_sent_ms"]) / 1000 - (time.time() - time.monotonic())
    before_end = [samples for at, samples in list(caller.received) if at < greeting_end and len(samples) == 160]
    lab.check(not any(lab.strength(samples, 660) > 6500 for samples in before_end), "early mock AI audio leaked during greeting")
    def ai_frames():
        return [at for at, samples in list(caller.received) if at >= greeting_end and len(samples) == 160 and lab.strength(samples, 660) > 6500]
    lab.wait_for(ai_frames, 2, "first mock AI media did not reach caller after greeting")
    ai_rtp = ai_frames()
    lab.check(ai_rtp, "first mock AI media did not reach caller after greeting")
    wall_offset = time.time() - time.monotonic()
    first_capture = int(media["first_input_ms"])
    first_ws_delay = (list(trace)[0][0] + wall_offset) * 1000 - first_capture
    first_ai_delay = (ai_rtp[0] + wall_offset) * 1000 - first_capture
    lab.check(-20 < first_ws_delay < 500, f"capture to first WS input retained latency: {first_ws_delay}")
    caller.paused.set()
    try:
        def queue_empty():
            values = dict(part.split("=", 1) for part in lab.send_control(call["control_port"], "MEDIA").split())
            return values["queued_input"] == "0"
        lab.wait_for(queue_empty, 7, "input queue did not drain after caller RTP stopped")
        time.sleep(0.25)
        packets, start = ai.packets, time.monotonic()
        time.sleep(0.6)
        lab.check(ai.packets == packets, "test did not actually stop caller input to the mock")
        samples = caller.samples(start)
        lab.check(len(samples) >= 3000 and lab.strength(samples, 660) > 1800,
                  "independent mock output did not reach SIP/RTP without caller input")
    finally:
        caller.paused.clear()
    print("PASS: real RTP greeting once, early caller markers retained in order without direction leak, independent Live-mock output after input stops")
    print("GREETING_OBSERVATION:", {"asterisk_answer_to_first_capture_ms": gap, "sip200_to_first_capture_ms": sip_gap, "capture_to_first_bridge_send_ms": int(media["first_forward_ms"]) - first_capture, "capture_to_first_ws_input_ms": round(first_ws_delay, 2), "capture_to_first_ai_rtp_ms": round(first_ai_delay, 2), "rtp_to_ws_marker_ms_min_max": [round(min(delays)*1000, 2), round(max(delays)*1000, 2)], "first_ai_rtp_after_greeting_ms": round((ai_rtp[0]-greeting_end)*1000, 2), "marker_frames": groups, "marker_pace_ms": round(pace * 1000, 2), "marker_gap_ms_min_max": [round(min(gaps)*1000, 2), round(max(gaps)*1000, 2)], "greeting_anchor_counts": counts, "queue_highwater": media["input_highwater"], "queue_max_wait_ms": media["input_max_wait_ms"], "queued_input": media["queued_input"], "dropped_input_frames": media["input_dropped"], "expired_output_bytes": media["output_expired_bytes"]})


def check_public_malformed_live_events(console, port, ws):
    for event in (None, {"type": "session.usage.updated", "usage": {"seconds": 10**400}}):
        action(ws, {"action": "start"})
        lab.wait_for(lambda: status(port)["state"] == "mock-ai", 12, "malformed-wire public call failed to start")
        peer = console.call["ai"]
        peer.server.connection.send(json.dumps({"type": "session.usage.updated", "usage": {"seconds": 1}}))
        lab.wait_for(lambda: peer.ai.usage_seconds == 1, 2, "prior public cumulative usage was not received")
        peer.server.connection.send(json.dumps(event))
        lab.wait_for(lambda: status(port)["state"] == "fault", 8, "malformed wire event left the public call active")
        lab.check(console.ending == "media-fault" and console.summary["old_ai_gated"] and console.summary["ai_error"],
                  "malformed wire event was not a diagnosed, gated media fault")
        lab.check(console.summary["ai_usage_seconds"] == 2, "malformed event lost cumulative usage or rejected valid final usage")
        lab.check(not peer.receiver.is_alive() and not peer.finalizer.is_alive() and
                  not peer.server.thread.is_alive() and not peer.server.sender.is_alive() and
                  not peer.server.handler_thread.is_alive() and not peer.transport.thread.is_alive(),
                  "malformed wire fault leaked resources")
    print("PASS: public malformed-object/overflowing-usage events fault and gate, retain cumulative usage and reclaim WS threads")


def main():
    check_silent_input_accounting()
    check_mock_peer_io_failure_propagates()
    check_large_live_delta_packetization()
    check_actual_live_websocket_packetization_and_gate()
    check_actual_live_websocket_disconnect_and_start_failure()
    check_actual_live_websocket_backpressure_does_not_block_gate()
    check_explicit_live_queue_overflow()
    check_live_sender_does_not_burst_after_stall()
    check_prestarted_capture_buffer_is_bounded_and_paced()
    for path in (lab.PRIVATE / "runs", lab.PRIVATE / "logs"):
        path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="console-check-", dir=lab.PRIVATE / "runs") as directory:
        console = app.Console(Path(directory))
        port = lab.reserve_port(socket.SOCK_STREAM)
        browser = None
        old_peer = None
        try:
            with app.run_server(console, port, setup_history_store=ReceptionHistory(Path(directory) / "history")) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                try:
                    with urlopen(f"http://127.0.0.1:{port}/", timeout=2) as response:
                        lab.check('非課金の模擬体験' in response.read().decode(), "public UI missing")
                    with connect(f"ws://127.0.0.1:{port}/control", proxy=None, close_timeout=1) as ws:
                        class RejectingLive(app.LoopbackLiveServer):
                            instances = []
                            response = {"type": "error", "error": {"code": "startup_rejected"}}
                            def __init__(self, fixture=None):
                                super().__init__(fixture); self.instances.append(self)
                            def handle(self, connection):
                                self.handler_thread = threading.current_thread()
                                self.connection = connection
                                json.loads(connection.recv(timeout=2))
                                connection.send(json.dumps(self.response))
                        saved_server = app.LoopbackLiveServer
                        console.mock_transport = "websocket"
                        app.LoopbackLiveServer = RejectingLive
                        try:
                            for response in ({"type": "error", "error": {"code": "startup_rejected"}}, {"type": "session.started"}, None):
                                RejectingLive.response = response
                                action(ws, {"action": "start", "scenario": "speech"}, expect_ok=False)
                                lab.check(status(port)["state"] == "fault" and status(port)["end_reason"] == "startup-fault", "wire startup failure was reported as success")
                                lab.check(not list(Path(directory).glob("call-*")) and not RejectingLive.instances[-1].thread.is_alive(), "wire startup failure leaked resources")
                        finally:
                            app.LoopbackLiveServer = saved_server
                            console.mock_transport = "memory"
                        check_public_delayed_session_start(console, port, ws)
                        check_public_delayed_session_start(console, port, ws, timeout=True)
                        original_peer = app.MockPeer
                        for error in [ValueError("speech fixture receipt mismatch"), OSError("speech fixture missing")]:
                            def unavailable_fixture(*args, error=error, **kwargs):
                                raise error
                            app.MockPeer = unavailable_fixture
                            try:
                                action(ws, {"action": "start", "scenario": "speech"}, expect_ok=False)
                                lab.check(status(port)["state"] == "fault", "unavailable speech fixture left startup active")
                                lab.check(not list(Path(directory).glob("call-*")), "unavailable speech fixture leaked workspace")
                            finally:
                                app.MockPeer = original_peer
                        original_caller = lab.RtpCaller
                        lab.RtpCaller = lambda sock, target, source=None: original_caller(sock, target, source=GreetingMarker())
                        console.mock_transport = "websocket"
                        try:
                            action(ws, {"action": "start"})
                        finally:
                            lab.RtpCaller = original_caller
                            console.mock_transport = "memory"  # affects the next call, not the captured one
                        lab.wait_for(lambda: status(port)["state"] == "mock-ai", 12, "mock AI media missing")
                        lab.check(console.mock_transport == "memory" and status(port)["mock_transport"] == "websocket", "current setting overwrote retained call mode")
                        check_greeting_preservation_and_async_output(console)
                        first_call = console.call
                        original_fragments = [
                            ("session.input_transcript.delta", " 架空の青木 ", 120, 190),
                            ("session.output_transcript.delta", " はい ", 110, 200),
                            ("session.input_transcript.delta", " 架空の青木 ", 120, 190)]
                        for kind, text, start, end in original_fragments:
                            first_call["ai"].server.connection.send(json.dumps(
                                {"type": kind, "delta": text, "start_ms": start, "end_ms": end}))
                        lab.wait_for(lambda: len(first_call["ai"].ai.transcripts) == 3, 2,
                                     "public call did not receive original text fragments")
                        before = status(port)["ai_packets"]
                        action(ws, {"action": "handoff"})
                        lab.check(status(port)["state"] == "mock-ai", "failed preparation interrupted AI")
                        lab.wait_for(lambda: status(port)["ai_packets"] > before + 5, 2, "AI not maintained")
                        action(ws, {"action": "reception", "scenario": "example"})
                        lab.check(status(port)["fields"]["callback"] == "辞退", "refusal missing")
                        action(ws, {"action": "reception", "scenario": "correction"})
                        lab.check("確認待ち" in status(port)["fields"]["name"], "correction incorrectly confirmed")
                        browser = SyntheticBrowser(port)
                        lab.wait_for(lambda: status(port)["human"]["ready"], 3, "synthetic browser not ready")
                        action(ws, {"action": "handoff"})
                        lab.check(status(port)["state"] == "human", "handoff not observed")
                        old_ai = console.call["ai"]
                        old_peer, old_address = old_ai.sock.dup(), old_ai.address
                        lab.wait_for(lambda: old_ai.ai.state in {"closed", "finalization-unconfirmed"}, 3, "asynchronous AI finalization did not finish")
                        lab.check(old_ai.ai.state == "closed" and old_ai.ai.usage_seconds == 2, "mock final usage/closed missing")
                        lab.check(any(event.text == "遅着の模擬文字" and event.segment == "ai" for event in old_ai.ai.transcripts), "late transcript lost its AI segment")
                        count = status(port)["ai_packets"]
                        lab.wait_for(lambda: len(browser.samples) > 4000, 3, "caller PCM not delivered")
                        lab.check(lab.strength(list(browser.samples), 530) > 1800, "wrong caller payload at browser")
                        lab.wait_for(lambda: lab.strength(console.call["caller"].samples(time.monotonic() - 0.5), 900) > 1800,
                                     3, "browser PCM not received through SIP/RTP")
                        lab.check(status(port)["ai_packets"] == count, "old AI still receives media")
                        action(ws, {"action": "hangup"})
                        lab.check(status(port)["state"] == "ended" and status(port)["end_reason"] == "local-bye", "normal BYE misclassified")
                        lab.check(console.summary["mock_transport"] == "websocket", "terminal result lost captured call mode")
                        first_summary = console.summary
                        identifiers = first_summary["identifiers"]
                        lab.check(identifiers == {"call_record_id": first_call["call_record_id"],
                                                  "sip_call_id": first_call["call_id"],
                                                  "live_session_id": "loopback-mock",
                                                  "ai_segment_id": old_ai.ai.ai_segment_id}, "terminal ID correspondence changed")
                        fragments = status(port)["summary"]["transcript_fragments"]
                        detached = console.status()
                        detached["summary"]["transcript_fragments"].clear()
                        detached["events"][-1]["text"] = "mutated"
                        lab.check(len(console.summary["transcript_fragments"]) == 4,
                                  "mutating a status result changed the retained console summary")
                        lab.check(console.events[-1]["text"] != "mutated", "mutating status changed a retained event")
                        expected_text = [part[1] for part in original_fragments] + ["遅着の模擬文字"]
                        lab.check([part["text"] for part in fragments] == expected_text and
                                  [part["speaker"] for part in fragments] == ["caller", "assistant", "caller", "assistant"] and
                                  [(part["start_ms"], part["end_ms"]) for part in fragments] == [(120, 190), (110, 200), (120, 190), (10, 20)] and
                                  [part["arrival_sequence"] for part in fragments] == [1, 2, 3, 4] and
                                  [part["received_after_gate"] for part in fragments] == [False, False, False, True],
                                  "terminal snapshot lost original text, speakers, session timing, arrival order or local gate observation")
                        lab.check(all(part["segment"] == "ai" and part["call_record_id"] == identifiers["call_record_id"] and
                                      part["ai_segment_id"] == identifiers["ai_segment_id"] and
                                      part["live_session_id"] == identifiers["live_session_id"] for part in fragments),
                                  "gate-after text was moved to a human or different call/AI segment")
                        lab.check(first_summary["ai_late_text"] == expected_text and first_summary["transcript_window"] ==
                                  {"capacity": 100, "received_count": 4, "retained_count": 4, "discarded_count": 0},
                                  "compatibility alias or bounded-window accounting changed")
                        old_ai.ai.transcripts[0].text = "mutated retired ring"
                        lab.check(first_summary["transcript_fragments"][0]["text"] == expected_text[0],
                                  "terminal snapshot shares mutable event state with the retired adapter")
                        browser.close(); browser = None
                        action(ws, {"action": "start"})
                        lab.wait_for(lambda: status(port)["state"] == "mock-ai", 12, "second call failed")
                        lab.check(status(port)["summary"] is None and
                                  console.call["call_record_id"] != identifiers["call_record_id"] and
                                  console.call["ai"].ai.ai_segment_id != identifiers["ai_segment_id"] and
                                  console.call["ai"].ai.session_id == identifiers["live_session_id"] and
                                  not console.call["ai"].ai.transcripts,
                                  "new call reused local IDs or inherited prior transcript/summary; provider ID must remain unchanged")
                        lab.wait_for(lambda: lab.strength(console.call["caller"].samples(time.monotonic() - 0.4), 660) > 1800,
                                     3, "new call had no mock output before late-audio test")
                        late_at = time.monotonic()
                        late = struct.pack("<" + "h" * 160, *lab.tone(2100, 160))
                        for _ in range(30):
                            old_peer.sendto(late, old_address)
                            time.sleep(0.02)
                        lab.check(lab.strength(console.call["caller"].samples(late_at), 2100) < 500,
                                  "late audio from previous call contaminated the next call")
                        old_peer.close(); old_peer = None
                        browser = SyntheticBrowser(port, frequency=0)
                        lab.wait_for(lambda: status(port)["human"]["ready"], 3, "silent browser not ready")
                        second_ai = console.call["ai"]
                        original_send = second_ai.transport.send
                        def close_without_final_event(message):
                            if json.loads(message)["type"] == "session.close":
                                second_ai.transport.stop.set()
                                second_ai.transport.emit({"type": "session.usage.updated", "usage": {"seconds": 7}})
                            else:
                                original_send(message)
                        second_ai.transport.send = close_without_final_event
                        action(ws, {"action": "handoff"})
                        lab.check(status(port)["state"] == "human", "valid silent browser input caused handoff failure")
                        lab.check(status(port)["human"]["from_browser"] >= 3, "silent browser media not observed")
                        lab.wait_for(lambda: second_ai.ai.state == "finalization-unconfirmed", 3, "missing closed event was not marked unconfirmed")
                        lab.check(second_ai.ai.usage_seconds == 7 and not second_ai.ai.finalized,
                                  "close timeout lost usage or claimed a confirmed close")
                        lab.check(status(port)["old_ai_gated"] and status(port)["ai_finalization"] == "finalization-unconfirmed",
                                  "old route and unconfirmed session were not exposed separately")
                        action(ws, {"action": "hangup"})
                        lab.check(status(port)["end_reason"] == "local-bye", "silent call BYE unconfirmed")
                        lab.check(console.summary["ai_finalization"] == "finalization-unconfirmed", "close timeout lost in terminal summary")
                        lab.check(not console.summary["transcript_fragments"] and not console.summary["ai_late_text"] and
                                  console.summary["identifiers"]["call_record_id"] != identifiers["call_record_id"] and
                                  first_summary["transcript_fragments"] == fragments,
                                  "next call contaminated the retained first snapshot")
                        browser.close(); browser = None
                        action(ws, {"action": "start"})
                        lab.wait_for(lambda: status(port)["state"] == "mock-ai", 12, "third call failed")
                        console.call["bridge"].terminate()
                        lab.wait_for(lambda: status(port)["state"] == "fault", 8, "unexpected Rust loss was not a fault")
                        lab.check(status(port)["end_reason"] == "media-fault", "media fault misclassified as normal BYE")
                        action(ws, {"action": "start"})
                        lab.wait_for(lambda: status(port)["state"] == "mock-ai", 12, "mock disconnect call failed")
                        console.call["ai"].transport.emit({"type": "error", "error": {"code": "fixture_disconnect"}})
                        lab.wait_for(lambda: status(port)["state"] == "fault", 8, "mock disconnect did not stop the call")
                        lab.check(status(port)["end_reason"] == "media-fault", "mock disconnect was not a media fault")
                        console.mock_transport = "websocket"
                        action(ws, {"action": "start"})
                        lab.wait_for(lambda: status(port)["state"] == "mock-ai", 12, "first wire call failed")
                        wire_peer = console.call["ai"]
                        lab.check(wire_peer.server is not None and status(port)["mock_transport"] == "websocket", "current call did not capture wire mode")
                        lab.wait_for(lambda: wire_peer.address is not None, 3, "first wire call did not acquire media address")
                        old_peer, old_address = wire_peer.sock.dup(), wire_peer.address
                        browser = SyntheticBrowser(port)
                        lab.wait_for(lambda: status(port)["human"]["ready"], 3, "wire handoff browser not ready")
                        action(ws, {"action": "handoff"})
                        lab.wait_for(lambda: wire_peer.ai.state == "closed", 3, "first wire session did not close")
                        lab.check("session.output_audio.delta" in wire_peer.server.after_close, "first wire session did not send late audio")
                        action(ws, {"action": "hangup"})
                        browser.close(); browser = None
                        action(ws, {"action": "start"})
                        lab.wait_for(lambda: status(port)["state"] == "mock-ai", 12, "second wire call failed")
                        lab.wait_for(lambda: lab.strength(console.call["caller"].samples(time.monotonic() - 0.4), 660) > 1800,
                                     3, "second wire call had no AI output")
                        late_at = time.monotonic()
                        late = struct.pack("<" + "h" * 160, *lab.tone(2100, 160))
                        for _ in range(30):
                            old_peer.sendto(late, old_address); time.sleep(0.02)
                        lab.check(lab.strength(console.call["caller"].samples(late_at), 2100) < 500,
                                  "late media from the previous wire call contaminated the next call")
                        old_peer.close(); old_peer = None
                        wire_peer = console.call["ai"]
                        wire_peer.server.connection.close()
                        lab.wait_for(lambda: status(port)["state"] == "fault", 8, "wire disconnect did not stop public call")
                        lab.check(status(port)["end_reason"] == "media-fault" and console.summary["mock_transport"] == "websocket" and console.summary["ai_finalization"] == "finalization-unconfirmed", "wire disconnect was misclassified")
                        lab.check(not wire_peer.server.thread.is_alive(), "public fault leaked the wire server")
                        check_public_malformed_live_events(console, port, ws)
                        check_retired_live_failures_keep_public_human(console, port, ws)
                        console.mock_transport = "memory"
                        race_start = console.serial
                        action(ws, {"action": "start"})
                        lab.wait_for(lambda: status(port)["state"] == "mock-ai", 12, "race call failed")
                        lab.check(console.call["ai"].server is None and status(port)["mock_transport"] == "memory", "next call did not use new memory mode")
                        browser = SyntheticBrowser(port, report_played=False)
                        lab.wait_for(lambda: status(port)["human"]["ready"], 3, "race browser not ready")
                        errors = []
                        def pending_handoff():
                            try:
                                with connect(f"ws://127.0.0.1:{port}/control", proxy=None, close_timeout=1) as other:
                                    action(other, {"action": "handoff"})
                            except Exception as error:
                                errors.append(error)
                        pending = threading.Thread(target=pending_handoff); pending.start()
                        lab.wait_for(lambda: console.call and not console.call["ai"].active, 5, "handoff did not gate AI before race")
                        action(ws, {"action": "stop"})
                        pending.join(timeout=8)
                        lab.check(not pending.is_alive() and not errors, f"handoff/stop stalled: {errors}")
                        lab.wait_for(lambda: status(port)["state"] == "ended", 5, "handoff/stop race did not terminate")
                        lab.check(status(port)["end_reason"] == "test-stop", "handoff/stop race misclassified")
                        lab.check(sum(e["kind"] == "終話" for e in status(port)["events"] if e["id"] > race_start) == 1, "handoff/stop race ended more than once")
                        browser.close(); browser = None
                        print("PASS: public console controls, failed preparation preserves AI, synthetic WebSocket bidirectional payloads, valid silent input versus missing frames, queue epoch, reception correction/refusal, BYE versus media fault")
                finally:
                    server.shutdown(); thread.join(timeout=3)
        finally:
            if browser: browser.close()
            if old_peer: old_peer.close()
            console.close()
        lab.check(not list(Path(directory).glob("call-*")), "call intermediate files remain")


if __name__ == "__main__":
    main()
