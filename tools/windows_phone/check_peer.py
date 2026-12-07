import json
import os
import struct
import sys
import time
import unittest
from unittest.mock import Mock, patch

from phone_peer import Clock, PhonePeer
from standby import Standby
import threading
import types
from worker_link import OwnedWorker, StandbyStartFailed, decode_media_outcome, exchange, late_outcome


def outcome_packet():
    return (struct.pack("<BBBBIIIII", 4, 3, 3, 0, 0, 1000, 4000, 480000, 35500)
            + b"stream".ljust(24, b"\0") + b"authorization-stopped".ljust(24, b"\0")
            + struct.pack("<IIIIIIIII", 5000, 25000, 200, 100, 300, 960000, 30000, 2, 12)
            + struct.pack("<7I", 65, 3, 1500, 0, 48, 1400, 7))


def outcome_packet_v5():
    # Worker 0.0.6.0: quiet AI frames skipped, frames left unread, longest wait.
    return b"\5" + outcome_packet()[1:] + struct.pack("<3I", 210, 173, 180)


class PhonePeerTest(unittest.TestCase):
    def test_media_outcome_v4(self):
        packet = outcome_packet()
        result = decode_media_outcome(packet)
        self.assertEqual(result["version"], 4)
        self.assertEqual(result["elapsed_ms"], 35500)
        self.assertEqual(result["stream_ms"], 30000)
        self.assertEqual(result["write_completed_bytes"], 960000)
        self.assertEqual(result["write_empty_refills"], 2)
        self.assertEqual(result["write_poll_gap_max_ms"], 12)
        # Where caller audio can be lost on this PC, and AI frames dropped here.
        self.assertEqual((result["read_gap_max_ms"], result["read_late"], result["frames_sent"],
                          result["frames_refused"], result["frame_age_max_ms"],
                          result["output_played"], result["output_expired"]), (65, 3, 1500, 0, 48, 1400, 7))
        # No silent acceptance of an old, truncated or extended packet.
        for bad in (packet[:108], packet[:-1], packet + b"\0", b"\3" + packet[1:],
                    b"\5" + packet[1:], outcome_packet_v5()[:-1], b"\4" + outcome_packet_v5()[1:]):
            with self.subTest(length=len(bad), version=bad[0]):
                with self.assertRaises(ValueError):
                    decode_media_outcome(bad)
        result = decode_media_outcome(outcome_packet_v5())
        self.assertEqual((result["version"], result["output_played"], result["output_trimmed"],
                          result["output_left"], result["output_age_max_ms"]), (5, 1400, 210, 173, 180))

    def test_phone_audio_history_record(self):
        # Counts kept with the call's history record: numbers only, both parts checked.
        from reception_history import ReceptionHistory
        summary = ReceptionHistory.phone_audio_summary(
            decode_media_outcome(outcome_packet()),
            {"received": 3, "sent": 2, "stale": 1, "future": 0, "early": 0, "repeat": 0},
            {"age_max_ms": 250, "aged_100ms": 2, "loop_gap_max_ms": 300},
            {"received": 1500, "sent": 1490, "stale": 4, "dropped": 6})
        ReceptionHistory._validate_phone_audio(summary)
        self.assertEqual((summary["worker"]["frames_sent"], summary["worker"]["samples"]), (1500, 480000))
        self.assertEqual((summary["wsl"]["stale"], summary["wsl"]["loop_gap_max_ms"]), (1, 300))
        self.assertEqual((summary["version"], summary["output"]["received"], summary["output"]["dropped"]), (2, 1500, 6))
        # Records of v0.2.12-v0.2.13 (version 1, no AI-voice part) stay valid.
        ReceptionHistory._validate_phone_audio({k: summary[k] for k in ("worker", "wsl")} | {"version": 1})
        ReceptionHistory._validate_phone_audio({**summary, "output": None})
        for bad in ({**summary, "extra": 1}, {**summary, "worker": None, "wsl": None},
                    {**summary, "worker": {**summary["worker"], "frames_sent": -1}},
                    {**summary, "wsl": {**summary["wsl"], "stale": True}},
                    {**summary, "wsl": {**summary["wsl"], "audio": 1}},
                    {**summary, "output": {**summary["output"], "sent": -1}},
                    {**summary, "version": 1}, {**summary, "version": True},
                    {k: summary[k] for k in ("worker", "wsl")} | {"version": 2}):
            with self.assertRaises(ValueError):
                ReceptionHistory._validate_phone_audio(bad)
        # Worker 0.0.6.0 adds the skipped, unread and longest-wait AI counts.
        v5 = ReceptionHistory.phone_audio_summary(
            decode_media_outcome(outcome_packet_v5()), {"received": 3, "sent": 2, "stale": 1, "future": 0, "early": 0,
                                                        "repeat": 0},
            {"age_max_ms": 250, "aged_100ms": 2, "loop_gap_max_ms": 300},
            {"received": 1574, "sent": 1574, "stale": 0, "dropped": 0})
        ReceptionHistory._validate_phone_audio(v5)
        self.assertEqual((v5["worker"]["output_trimmed"], v5["worker"]["output_left"]), (210, 173))
        with self.assertRaises(ValueError):
            ReceptionHistory._validate_phone_audio({**v5, "worker": {**v5["worker"], "output_left": None}})
        # An older worker outcome or missing reader counts are simply not kept.
        self.assertIsNone(ReceptionHistory.phone_audio_summary({"version": 3}, None, None))

    def setUp(self):
        self.bound = True
        self.now = 41.
        self.clock = Clock(40., 700., 40.01)
        self.ws = Mock()
        self.ws.recv.return_value = '{"type":"ready","rate":8000,"frame_samples":160}'
        self.peer = PhonePeer(1234, {"call_record_id": "synthetic", "connection_generation": 2},
                              lambda: self.bound, now=lambda: self.now)
        self.peer.attach(connect=lambda *a, **k: self.ws)

    def test_input(self):
        with self.assertRaises(ValueError):
            self.peer.capture(self.clock, 700.95, bytes(320))
        self.peer.output_opened()
        self.assertFalse(self.peer.capture(self.clock, 700.5, bytes(320)))
        self.assertTrue(self.peer.capture(self.clock, 700.95, bytes(320)))
        data = self.ws.send.call_args.args[0]
        self.assertAlmostEqual(struct.unpack("!d", data[:8])[0], 40.95)
        self.assertFalse(self.peer.capture(self.clock, 700.95, bytes(320)))
        self.bound = False
        with self.assertRaises(ValueError):
            self.peer.capture(self.clock, 700.98, bytes(320))
        self.ws.close.assert_called_once()

    def test_stop_waiting_behind_a_closed_send_is_not_a_failure(self):
        self.peer.output_opened()
        self.ws.send.side_effect = OSError("closed")
        self.ws.recv.side_effect = [bytes(328), '{"type":"stopped"}']
        self.assertFalse(self.peer.capture(self.clock, 700.95, bytes(320)))
        self.assertTrue(self.peer.stopped)

    def test_closed_send_without_a_stop_stays_a_failure(self):
        self.peer.output_opened()
        self.ws.send.side_effect = OSError("closed")
        self.ws.recv.side_effect = OSError("closed")
        with self.assertRaisesRegex(OSError, "closed"):
            self.peer.capture(self.clock, 700.95, bytes(320))

    def test_reply(self):
        self.peer.output_opened()
        enqueue, closing = Mock(return_value=True), Mock()
        self.ws.recv.return_value = struct.pack("!d", 40.8 - .001) + bytes(320)
        self.peer.receive(self.clock, enqueue, closing)
        enqueue.assert_not_called()
        self.ws.recv.return_value = struct.pack("!d", 40.95) + bytes(320)
        self.peer.receive(self.clock, enqueue, closing)
        self.assertAlmostEqual(enqueue.call_args.args[0], 701.14)
        # The AI's voice is counted on its way to the worker.
        self.assertEqual(self.peer.output_counts, {"received": 2, "sent": 1, "stale": 1, "dropped": 0})
        self.peer.note_output_dropped()
        self.assertEqual(self.peer.output_counts, {"received": 2, "sent": 0, "stale": 1, "dropped": 1})
        token = "a"*32
        self.ws.recv.return_value = json.dumps({"type":"fixed-closing","token":token})
        self.peer.receive(self.clock, enqueue, closing)
        closing.assert_called_once_with("fixed-closing",token)
        with self.assertRaises(ValueError): self.peer.closing_result(token,"played")
        self.peer.closing_result(token,"playing")
        self.peer.closing_result(token,"played")
        with self.assertRaises(ValueError): self.peer.closing_result(token,"played")
        self.ws.recv.return_value = '{"type":"stopped"}'
        self.peer.receive(self.clock, enqueue, closing)
        self.assertTrue(self.peer.stopped)

    def test_slow_clock(self):
        with self.assertRaises(ValueError): Clock(1., 800., 1.5)

    def test_frame_younger_than_clock_reply_is_forwarded(self):
        # The clock reply took 40 ms. A 20 ms old frame cannot be from the
        # future even though the reply bound (latest) is still ahead of now.
        clock = Clock(40., 700., 40.04)
        self.peer.output_opened()
        self.assertTrue(self.peer.capture(clock, 700.98, bytes(320)))
        self.assertAlmostEqual(struct.unpack("!d", self.ws.send.call_args.args[0][:8])[0], 40.98)
        self.assertFalse(self.peer.capture(clock, 701.01, bytes(320)))
        self.assertFalse(self.peer.capture(clock, 700.70, bytes(320)))
        self.assertFalse(self.peer.capture(clock, 699.99, bytes(320)))
        self.assertFalse(self.peer.capture(clock, 700.98, bytes(320)))
        self.assertEqual(self.peer.input_counts, {"received": 5, "sent": 1, "stale": 1, "future": 1,
                                                  "early": 1, "repeat": 1})

    def test_slewed_reception_clock_does_not_age_caller_frames(self):
        # 12/07 v0.2.12 real call: after the clock ping, chrony moved WSL's
        # time.monotonic 4.3 s ahead of the worker's (unslewed) tick. Frames are
        # judged on the raw clock, then stamped on the reception's clock.
        raw = [41.]
        peer = PhonePeer(1234, {"call_record_id": "synthetic", "connection_generation": 2}, lambda: True,
                         now=lambda: raw[0] + 4.321, raw=lambda: raw[0])
        peer.attach(connect=lambda *a, **k: self.ws)
        peer.output_opened()
        self.assertTrue(peer.capture(self.clock, 700.95, bytes(320)))
        self.assertAlmostEqual(struct.unpack("!d", self.ws.send.call_args.args[0][:8])[0], 40.95 + 4.321)
        self.assertIn(peer.input_timing["age_max_ms"], (49, 50))
        self.assertFalse(peer.capture(self.clock, 700.75, bytes(320)))  # Really 250 ms old.
        enqueue = Mock(return_value=True)
        self.ws.recv.return_value = struct.pack("!d", 40.95 + 4.321) + bytes(320)
        peer.receive(self.clock, enqueue, Mock())
        self.assertAlmostEqual(enqueue.call_args.args[0], 701.14)  # On the worker's tick.

    def test_busy_interpreter_does_not_age_caller_frames(self):
        # 12/07 real call: the reader shares the reception's interpreter. Its busy
        # threads delayed every pipe read and WebSocket send, the reader fell
        # behind and 1,581 of 3,882 caller frames were dropped as stale (>200 ms).
        from websockets.sync.server import serve
        seconds, hogs = 4, 3
        forwarded = []
        def handler(ws):
            ws.recv()
            ws.send(json.dumps({"type": "ready", "rate": 8000, "frame_samples": 160}))
            while True:
                try:
                    message = ws.recv(timeout=.005)
                except TimeoutError:
                    continue
                except Exception:
                    return
                if isinstance(message, bytes):
                    forwarded.append(len(message))
        server = serve(handler, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        peer = PhonePeer(server.socket.getsockname()[1], {"call_record_id": "synthetic", "connection_generation": 1},
                         lambda: True)
        finished = threading.Event()
        class Owner:
            def __getattr__(owner, name):
                return getattr(peer, name)
            @property
            def stopped(owner):
                return finished.is_set() or peer.stopped
        rd, native_out = os.pipe()
        native_in, wr = os.pipe()
        def native():
            os.write(native_out, b"H")
            os.read(native_in, 1)
            os.write(native_out, b"T" + struct.pack("<d", time.monotonic()) + b"I")
            os.read(native_in, 1)
            os.write(native_out, b"R")
            due = time.monotonic()
            for _ in range(int(seconds / .02)):
                due += .02
                time.sleep(max(0, due - time.monotonic()))
                # A completed 30 ms capture block: its first sample is ~30 ms old.
                os.write(native_out, b"A" + struct.pack("<d", time.monotonic() - .03) + bytes(320))
            finished.set()
        stop = threading.Event()
        def busy():
            value = 0
            while not stop.is_set():
                for i in range(1000):
                    value += i * i
        default = sys.getswitchinterval()
        sys.setswitchinterval(.005)  # CPython's default, as in the reception process.
        threads = [threading.Thread(target=busy, daemon=True) for _ in range(hogs)]
        try:
            for thread in threads:
                thread.start()
            threading.Thread(target=native, daemon=True).start()
            with os.fdopen(rd, "rb", buffering=0) as reader, os.fdopen(wr, "wb", buffering=0) as writer:
                self.assertEqual(exchange(Owner(), reader, writer, time.monotonic() + seconds + 10), "stopped")
            self.assertEqual(sys.getswitchinterval(), .005)  # Restored after the call.
        finally:
            stop.set()
            for thread in threads:
                thread.join()
            sys.setswitchinterval(default)
            server.shutdown()
            os.close(native_out)
            os.close(native_in)
        counts = peer.input_counts
        self.assertGreaterEqual(counts["received"], int(seconds / .02) * 9 // 10, counts)
        self.assertLessEqual(counts["stale"], counts["received"] // 20, (counts, peer.input_timing))
        self.assertEqual(counts["sent"] + counts["stale"] + counts["future"] + counts["early"] + counts["repeat"],
                         counts["received"])

    def test_backlog_is_drained_before_the_return_direction(self):
        rd, native_out = os.pipe()
        native_in, wr = os.pipe()
        peer = Mock(stopped=False)
        captured = []
        def capture(clock, tick, pcm):
            captured.append(tick)
        def live():
            # A briefly descheduled reader: every check is slower than the
            # 50 ms bound of one message. Data that already arrived is whole.
            if peer.output_opened.called:
                time.sleep(.06)
        def receive(clock, enqueue, closing, timeout):
            peer.stopped = True
        peer.capture.side_effect = capture
        peer.live.side_effect = live
        peer.receive.side_effect = receive
        peer.finish_packet.return_value = b""
        try:
            start = time.monotonic()
            frames = b"".join(b"A" + struct.pack("<d", start + i * .02) + bytes(320) for i in range(20))
            os.write(native_out, b"HT" + struct.pack("<d", start) + b"IR" + frames)
            with os.fdopen(rd, "rb") as reader, os.fdopen(wr, "wb") as writer:
                self.assertEqual(exchange(peer, reader, writer, time.monotonic()+5), "stopped")
            self.assertEqual(len(captured), 20)
            self.assertEqual(peer.receive.call_count, 1)
        finally:
            os.close(native_out)
            os.close(native_in)

    def test_late_media_outcome_is_kept_after_wsl_stop(self):
        packet = outcome_packet()
        frame = b"A" + bytes(328)
        buffer = bytearray(frame + b"K" + bytes(33) + b"O" + packet + frame[:10])
        outcome, parsable = late_outcome(buffer)
        self.assertTrue(parsable)
        self.assertEqual(outcome["version"], 4)
        self.assertEqual(bytes(buffer), frame[:10])
        self.assertEqual(late_outcome(bytearray(b"?" + frame)), (None, False))
        # Worker 0.0.6.0's longer outcome, and an unknown outcome version.
        v5 = outcome_packet_v5()
        buffer = bytearray(b"O" + v5 + frame[:10])
        outcome, parsable = late_outcome(buffer)
        self.assertEqual((outcome["version"], outcome["output_left"], bytes(buffer)), (5, 173, frame[:10]))
        self.assertEqual(late_outcome(bytearray(b"O\6" + v5[1:])), (None, False))
        buffer = bytearray(b"O")
        self.assertEqual(late_outcome(buffer), (None, True))  # The version byte has not arrived yet.
        child = Mock()
        child.poll.return_value = None
        child.phone_retention = Mock(pending_outcome=None)
        owner = OwnedWorker(child)
        scan = owner._late(bytearray(frame[:100]), frame[100:] + b"O" + packet[:50])
        self.assertIsNone(child.phone_retention.pending_outcome)
        self.assertIsNone(owner._late(scan, packet[50:] + b"?"))
        self.assertEqual(child.phone_retention.pending_outcome["version"], 4)
        self.assertEqual(owner.late_outcome["version"], 4)

    def test_owned_worker_failure_requests_stop_and_preserves_decisions(self):
        for packets, commands, attached, waiting, error, result in (
                (b"X", b"PS", False, False, StandbyStartFailed, None),
                (b"WX", b"PS", False, True, StandbyStartFailed, None),
                (b"BX", b"PS", False, True, StandbyStartFailed, None),
                (b"W", b"PS", False, True, EOFError, None),
                (b"B", b"PS", False, True, TimeoutError, None),
                (b"IX", b"PGS", True, False, RuntimeError, None),
                (b"WIX", b"PGS", True, True, RuntimeError, None),
                (b"BIX", b"PGS", True, True, RuntimeError, None),
                (b"", b"PS", False, False, EOFError, None),
                (b"", b"PS", False, False, TimeoutError, None),
                (b"?", b"PS", False, False, ValueError, None),
                (b"N", b"PS", False, False, None, "not-admitted"),
                (b"WN", b"PS", False, True, None, "not-admitted"),
                (b"BN", b"PS", False, True, None, "not-admitted"),
                (b"Q", b"PS", False, False, None, "route-unavailable")):
            with self.subTest(packets=packets):
                rd, child_write = os.pipe()
                child_read, wr = os.pipe()
                peer = Mock()
                try:
                    os.write(child_write, b"HT" + struct.pack("<d", time.monotonic()) + packets)
                    if error is not TimeoutError:
                        os.close(child_write)
                        child_write = None
                    with os.fdopen(rd, "rb", buffering=0) as reader, \
                         os.fdopen(wr, "wb", buffering=0) as writer:
                        if error:
                            with self.assertRaises(error) as caught:
                                exchange(peer, reader, writer, time.monotonic()+
                                         (.1 if error is TimeoutError else 1))
                            if issubclass(error, RuntimeError):
                                self.assertEqual(str(caught.exception), "phone worker operation unconfirmed")
                                self.assertIs(type(caught.exception), error)
                            elif error is EOFError:
                                self.assertEqual(str(caught.exception), "worker disconnected")
                            elif error is ValueError:
                                self.assertEqual(str(caught.exception), "no accepted phone call")
                        else:
                            self.assertEqual(exchange(peer, reader, writer, time.monotonic()+1), result)
                    self.assertEqual(os.read(child_read, len(commands)), commands)
                    self.assertEqual(peer.attach.called, attached)
                    self.assertEqual(peer.idle_route_observed.called, waiting)
                    self.assertEqual(peer.idle_route_ended.called, waiting)
                    peer.close.assert_called_once()
                finally:
                    if child_write is not None:
                        os.close(child_write)
                    os.close(child_read)

    def test_full_audio_pipe_keeps_receiving_until_native_end(self):
        rd, native_out = os.pipe()
        native_in, wr = os.pipe()
        peer = Mock(stopped=False)
        end_frame = struct.pack("<BBBBIIIII", 4, 3, 0, 0, 0, 0, 0, 0, 0) + bytes(112)
        peer.finish_packet.return_value = b""
        def receive(clock, enqueue, closing, timeout):
            if peer.remote_ended.called:
                self.assertTrue(enqueue(clock.native + .2, bytes(320)))  # not written after O
                peer.stopped = True
                return
            self.assertEqual(os.read(native_in, 2), b"PG")
            size = 0
            for chunk in (bytes(4096), b"x"):
                while True:
                    try: size += os.write(wr, chunk)
                    except BlockingIOError: break
            self.assertTrue(enqueue(clock.native + .2, bytes(320)))  # EAGAIN; cannot block O
            os.read(native_in, size)
            self.assertTrue(enqueue(clock.native + .2, bytes([17])*320))
            self.assertEqual(os.read(native_in, 329)[9:], bytes([17])*320)
            os.write(native_out, b"O" + end_frame)
        peer.receive.side_effect = receive
        try:
            os.write(native_out, b"HT" + struct.pack("<d", time.monotonic()) + b"IR")
            with os.fdopen(rd, "rb") as reader, os.fdopen(wr, "wb") as writer:
                self.assertEqual(exchange(peer, reader, writer, time.monotonic()+2), "stopped")
            self.assertEqual(os.read(native_in, 512), b"S")
            peer.remote_ended.assert_called_once_with()
            # The frame refused by the full pipe and the one after the end are counted.
            self.assertEqual(peer.note_output_dropped.call_count, 2)
        finally:
            os.close(native_out)
            os.close(native_in)

    def test_control_backpressure_retries_without_duplicating_commands(self):
        rd, native_out = os.pipe()
        native_in, wr = os.pipe()
        peer = Mock(stopped=False)
        token = "a"*32
        peer.finish_packet.return_value = b"E" + token.encode()
        def receive(clock, enqueue, closing, timeout):
            closing("fixed-closing", token)
            closing("fixed-closing-cancel", token)
            peer.stopped = True
        peer.receive.side_effect = receive
        write = os.write
        blocked = set()
        def once(fd, packet):
            if fd == wr and packet not in blocked:
                blocked.add(packet)
                raise BlockingIOError()
            return write(fd, packet)
        try:
            write(native_out, b"HT" + struct.pack("<d", time.monotonic()) + b"IR")
            with os.fdopen(rd, "rb") as reader, os.fdopen(wr, "wb") as writer, patch("worker_link.os.write", once):
                self.assertEqual(exchange(peer, reader, writer, time.monotonic()+2), "stopped")
            t = token.encode()
            self.assertEqual(os.read(native_in, 512), b"PGF"+t+b"C"+t+b"SE"+t)
        finally:
            os.close(native_out)
            os.close(native_in)

    def test_sustained_audio_backpressure_is_not_success(self):
        rd, native_out = os.pipe()
        native_in, wr = os.pipe()
        peer = Mock(stopped=False)
        tick = [10.]
        def receive(clock, enqueue, closing, timeout):
            enqueue(clock.native + .2, bytes(320))
            tick[0] += 4
        peer.receive.side_effect = receive
        write = os.write
        def full(fd, packet):
            if fd == wr and packet.startswith(b"A"):
                raise BlockingIOError()
            return write(fd, packet)
        try:
            write(native_out, b"HT" + struct.pack("<d", tick[0]) + b"IR")
            with os.fdopen(rd, "rb") as reader, os.fdopen(wr, "wb") as writer, patch("worker_link.os.write", full):
                with self.assertRaisesRegex(TimeoutError, "audio pipe remained full"):
                    exchange(peer, reader, writer, 40, now=lambda: tick[0])
            self.assertEqual(os.read(native_in, 512), b"PGS")
            peer.remote_ended.assert_not_called()
            peer.finish_packet.assert_not_called()
        finally:
            os.close(native_out)
            os.close(native_in)

    def test_only_a_failure_is_reported_for_the_answered_call(self):
        try:
            from windows_phone.supervisor import reception_failed
        except ImportError:
            from supervisor import reception_failed
        def console(verdict):
            return types.SimpleNamespace(phone_fault_verdict=lambda: verdict)
        quiet, stopped = threading.Event(), threading.Event()
        stopped.set()
        for raised, user, seen, expected in (
                (True, quiet, None, True),            # the reception never attached
                (False, quiet, None, False),
                (False, quiet, console("fault"), True),
                (True, quiet, console(None), True),
                (False, quiet, console(None), False),
                (False, quiet, console("normal"), False),
                (True, quiet, console("normal"), True),
                (True, quiet, console("user"), False),
                (True, stopped, console("fault"), False)):  # a person's stop
            with self.subTest(raised=raised, user=user.is_set(), console=seen):
                self.assertIs(reception_failed(raised, user, seen, wait=.05), expected)
        # The person's stop can arrive while the verdict is still being read.
        for first, last in ((None, "fault"), (None, None)):
            user = threading.Event()
            answers = iter((first,))
            def verdict():
                value = next(answers, "end")
                if value == "end":
                    user.set()
                    return last
                return value
            seen = console(None)
            seen.phone_fault_verdict = verdict
            with self.subTest(stopped_while=(first, last)):
                self.assertIs(reception_failed(False, user, seen, wait=.05), False)

    def test_the_left_call_is_shown_before_the_worker_is_released(self):
        try:
            from windows_phone import supervisor
        except ImportError:
            import supervisor
        session = supervisor.Session.__new__(supervisor.Session)
        session.failure, session.finished = None, threading.Event()
        session.owner = types.SimpleNamespace(hangup=None)
        self.assertIsNone(session.hangup_result())
        self.assertIsNone(session.live_hangup_result())
        session.failure = ("test", time.monotonic())
        self.assertIsNone(session.live_hangup_result())  # the report may still arrive
        session.owner.hangup = "left-connected"
        self.assertEqual(session.live_hangup_result(), "left-connected")
        session.owner.hangup = None
        session.failure = ("test", time.monotonic() - supervisor.REPORT_WAIT_SECONDS)
        self.assertEqual(session.live_hangup_result(), "state-unknown")
        session.failure = ("test", time.monotonic())
        session.finished.set()
        self.assertEqual(session.live_hangup_result(), "state-unknown")
        try:
            from api_setup import TrialSetup
        except ImportError:
            self.skipTest("reception runtime unavailable")
        setup = TrialSetup.__new__(TrialSetup)
        setup.lock = threading.RLock()
        setup.phone_session, setup.phone_hangup, setup.phone_left_call = session, None, None
        session.finished.clear()
        self.assertIsNone(setup.tray_left_call())
        session.owner.hangup = "left-connected"
        self.assertEqual(setup.tray_left_call(), {"id": "test", "result": "left-connected"})
        self.assertEqual((setup.phone_hangup["result"], setup.phone_hangup["recorded"]),
                         ("left-connected", None))

    def test_the_persons_end_request_wins_over_a_later_cleanup_failure(self):
        try:
            from incoming_trial import IncomingConsole
        except ImportError:
            self.skipTest("reception runtime unavailable")
        def verdict(source, reason="local-end", precedes=False):
            console = types.SimpleNamespace(media_diagnostic_lock=threading.Lock(), media_faults=[],
                runner_failed=True, media_fault_precedes_finish=lambda: precedes,
                finish_request={"source": source, "reason": reason, "trigger": None})
            return IncomingConsole.phone_fault_verdict(console)
        self.assertEqual(verdict("console-action"), "user")
        self.assertEqual(verdict("console-action", precedes=True), "fault")
        self.assertEqual(verdict("console-action", reason="media-fault"), "fault")
        self.assertEqual(verdict("incoming-runner"), "fault")

    def test_failed_reception_asks_about_the_call_and_keeps_the_report(self):
        rd, native_out = os.pipe()
        native_in, wr = os.pipe()
        peer = Mock(stopped=False)
        peer.reception_failed.return_value = True
        peer.receive.side_effect = RuntimeError("synthetic reception failure")
        try:
            os.write(native_out, b"HT" + struct.pack("<d", time.monotonic()) + b"IR")
            with os.fdopen(rd, "rb") as reader, os.fdopen(wr, "wb") as writer:
                with self.assertRaisesRegex(RuntimeError, "synthetic reception failure"):
                    exchange(peer, reader, writer, time.monotonic()+2)
            self.assertEqual(os.read(native_in, 512), b"PGSU")
            peer.reception_failed.assert_called_once_with(True)
            peer.finish_packet.assert_not_called()
        finally:
            os.close(native_out)
            os.close(native_in)
        found = []
        buffer = bytearray(b"A" + bytes(328) + b"U\x03")
        self.assertEqual(late_outcome(buffer, found), (None, True))
        self.assertEqual(found, ["taken-over"])
        for code, result in ((5, "state-unknown"), (6, "left-connected")):
            found = []
            late_outcome(bytearray([ord("U"), code]), found)
            self.assertEqual(found, [result])
        with self.assertRaises(ValueError):
            late_outcome(bytearray(b"U\x09"), found)

    def test_permission_spans_only_confirmed_calls(self):
        arm=Standby()
        epoch=arm.arm(audio=True,charges=True)
        binding={"call_record_id":"test","connection_generation":1}
        human=arm.bind(epoch,binding)
        self.assertTrue(arm.release(human,resources_released=True,saved=False,phone_ended=False))
        first=arm.bind(epoch,binding)
        arm.accept(epoch,first)
        with self.assertRaises(ValueError):arm.accept(epoch,first)
        self.assertTrue(arm.release(first,resources_released=True,saved=True,phone_ended=True))
        second=arm.bind(epoch,binding)
        self.assertFalse(arm.current(epoch,first))
        arm.accept(epoch,second)
        self.assertFalse(arm.release(second,resources_released=True,saved=True,phone_ended=False))
        with self.assertRaises(ValueError):arm.arm(audio=True,charges=True)

    def test_manual_stop_invalidates_permission(self):
        arm=Standby()
        with self.assertRaises(ValueError):arm.arm(audio=True,charges=False)
        epoch=arm.arm(audio=True,charges=True)
        pending=arm.bind(epoch,{"call_record_id":"test","connection_generation":2})
        arm.stop()
        with self.assertRaises(ValueError):arm.accept(epoch,pending)
        self.assertTrue(arm.release(pending,resources_released=True,saved=False,phone_ended=False))
        self.assertNotEqual(epoch,arm.arm(audio=True,charges=True))


if __name__ == "__main__":
    unittest.main()
