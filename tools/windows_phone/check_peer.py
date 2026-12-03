import json
import os
import struct
import time
import unittest
from unittest.mock import Mock, patch

from phone_peer import Clock, PhonePeer
from standby import Standby
from worker_link import StandbyStartFailed, decode_media_outcome, exchange


class PhonePeerTest(unittest.TestCase):
    def test_media_outcome_v3(self):
        packet = (struct.pack("<BBBBIIIII", 3, 3, 3, 0, 0, 1000, 4000, 480000, 35500)
                  + b"stream".ljust(24, b"\0") + b"authorization-stopped".ljust(24, b"\0")
                  + struct.pack("<IIIIIIIII", 5000, 25000, 200, 100, 300, 960000, 30000, 2, 12))
        result = decode_media_outcome(packet)
        self.assertEqual(result["version"], 3)
        self.assertEqual(result["elapsed_ms"], 35500)
        self.assertEqual(result["stream_ms"], 30000)
        self.assertEqual(result["write_completed_bytes"], 960000)
        self.assertEqual(result["write_empty_refills"], 2)
        self.assertEqual(result["write_poll_gap_max_ms"], 12)
        # No silent acceptance of an old, truncated or extended packet.
        for bad in (packet[:92], packet[:-1], packet + b"\0", b"\2" + packet[1:]):
            with self.subTest(length=len(bad), version=bad[0]):
                with self.assertRaises(ValueError):
                    decode_media_outcome(bad)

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

    def test_reply(self):
        self.peer.output_opened()
        enqueue, closing = Mock(return_value=True), Mock()
        self.ws.recv.return_value = struct.pack("!d", 40.8 - .001) + bytes(320)
        self.peer.receive(self.clock, enqueue, closing)
        enqueue.assert_not_called()
        self.ws.recv.return_value = struct.pack("!d", 40.95) + bytes(320)
        self.peer.receive(self.clock, enqueue, closing)
        self.assertAlmostEqual(enqueue.call_args.args[0], 701.14)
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
        end_frame = struct.pack("<BBBBIIIII", 3, 3, 0, 0, 0, 0, 0, 0, 0) + bytes(84)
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
