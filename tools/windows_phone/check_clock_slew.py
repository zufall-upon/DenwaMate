"""The built worker's tick against a WSL clock that chrony slewed; no phone or AI.

The worker stamps caller audio with GetTickCount64, which Windows never slews.
In WSL, chrony slews CLOCK_MONOTONIC (time.monotonic). After the v0.2.12
update restarted WSL, it gained 4.3 s on the worker's tick between the clock
ping at standby start and the call: every caller frame looked 4.3 s old, was
dropped as stale, and the AI reception never started (12/07 real call).

Here the Windows process is lifecycle_peer.exe, built from the worker's own
WorkerLink, CallInput and CallOutput. This process's time.monotonic is
replaced before the reception modules are imported, and moves 4.321 s ahead
(the offset measured in the test WSL) while the worker waits for a call: after
the ping, before the call is admitted. The loopback server stands for the
reception and judges stamps on that same slewed clock.

The second run is the AI's voice the other way, on the same slewed clock: the
worker is paced like the phone pins (a 30 ms packet every 30 ms) and the
reception's sender stalls, as a busy reception does: three times for 120 ms
and once for 250 ms, longer than the 200 ms a frame may wait. On the 12/07
v0.2.13 call the worker played 54 and dropped 828 AI frames as expired: after
one expired frame the worker answered the rest of that render packet with
silence, so it took 33 frames a second while WSL sent 50, and every later
frame waited longer and expired too.
"""
import json
import struct
import subprocess
import sys
import threading
import time
from collections import deque

SLEW = 4.321
_monotonic = time.monotonic
_offset = [0.0]
_steps = [0]


def slewed():
    return _monotonic() + _offset[0]


time.monotonic = slewed

from websockets.sync.server import serve  # noqa: E402
from phone_peer import PhonePeer  # noqa: E402
from worker_link import OwnedWorker  # noqa: E402


class WaitingPeer(PhonePeer):
    def idle_route_observed(self):
        # Standby waits for a call; meanwhile chrony slews WSL's clock.
        _offset[0] += SLEW
        _steps[0] += 1


def main(exe):
    binding = {"call_record_id": "synthetic", "connection_generation": 4}
    fresh, errors = [], []
    finished = threading.Event()

    def handle(ws):
        try:
            assert json.loads(ws.recv(timeout=2)) == {"type": "external-pcm", **binding}
            ws.send(json.dumps({"type": "ready", "rate": 8000, "frame_samples": 160}))
            assert json.loads(ws.recv(timeout=2)) == {"type": "duplex-ready"}
            for _ in range(8):
                payload = ws.recv(timeout=2)
                assert len(payload) == 328
                # The reception's own freshness bound, on its own clock.
                age = time.monotonic() - struct.unpack("!d", payload[:8])[0]
                fresh.append(round(age * 1000))
                assert 0 <= age <= .2, f"caller frame {age:.3f} s old on the reception clock"
                ws.send(struct.pack("!d", time.monotonic()) + struct.pack("<160h", *([1700] * 160)))
            ws.send('{"type":"stopped"}')
            finished.set()
        except Exception as error:
            errors.append(repr(error))
            raise

    peer = owned = None
    with serve(handle, "127.0.0.1", 0, compression=None) as server:
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        worker = None
        try:
            peer = WaitingPeer(server.socket.getsockname()[1], binding, lambda: True)
            worker = subprocess.Popen([exe, "exchange"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
            owned = OwnedWorker(worker)
            try:
                # 20 s on the slewed clock: the 4.321 s step must not eat the budget.
                owned.run(peer, time.monotonic() + 20)
            except Exception as error:
                errors.append(repr(error))
        finally:
            if worker:
                worker.stdin.close()
                worker.stdout.close()
                if worker.poll() is None:
                    worker.wait(timeout=4)
            server.shutdown()
            server_thread.join(3)
    print(json.dumps({"slew_s": round(_offset[0], 3), "input": peer.input_counts, "timing": peer.input_timing,
                      "reception_age_ms": fresh, "exit_confirmed": owned.exit_confirmed,
                      "completed": owned.completed, "errors": errors}))
    # The worker exits 0 only after it played the reception's reply (1700).
    if (_steps[0] != 1 or errors or not finished.is_set() or not owned.exit_confirmed
            or not owned.completed or peer.input_counts["stale"] or peer.input_timing["age_max_ms"] >= 200):
        raise RuntimeError("slewed WSL clock: caller audio or reply lost")
    print("slewed WSL clock (+4.321 s): built worker's frames stay fresh and its reply plays")


# (seconds after the reply starts, length): the sender holds its frames.
STALLS = ((1.0, .12), (2.0, .25), (3.5, .12), (5.0, .12))
REPLY = struct.pack("<160h", *([1700] * 160))


def paced(exe):
    binding = {"call_record_id": "synthetic-paced", "connection_generation": 5}
    caller_ages, sent, errors = [], [0], []
    finished = threading.Event()

    def handle(ws):
        try:
            assert json.loads(ws.recv(timeout=2)) == {"type": "external-pcm", **binding}
            ws.send(json.dumps({"type": "ready", "rate": 8000, "frame_samples": 160}))
            assert json.loads(ws.recv(timeout=2)) == {"type": "duplex-ready"}
            # The reception's AI frames arrive every 20 ms, stamped on arrival,
            # and are sent at once unless the sender is stalled.
            start = time.monotonic()
            made, queued, stalls, resume = 0, deque(), list(STALLS), 0.
            while True:
                now = time.monotonic()
                while start + made * .02 <= now:
                    queued.append(start + made * .02)
                    made += 1
                if stalls and now - start >= stalls[0][0]:
                    resume = now + stalls.pop(0)[1]
                if now >= resume:
                    while queued:
                        ws.send(struct.pack("!d", queued.popleft()) + REPLY)
                        sent[0] += 1
                try:
                    message = ws.recv(timeout=.002)
                except TimeoutError:
                    continue
                if isinstance(message, bytes):
                    assert len(message) == 328
                    caller_ages.append(time.monotonic() - struct.unpack("!d", message[:8])[0])
                elif json.loads(message) == {"type": "remote-ended"}:
                    break
                else:
                    raise AssertionError("unexpected reception message")
            ws.send('{"type":"stopped"}')
            finished.set()
        except Exception as error:
            errors.append(repr(error))
            raise

    peer = owned = worker = None
    with serve(handle, "127.0.0.1", 0, compression=None) as server:
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            peer = WaitingPeer(server.socket.getsockname()[1], binding, lambda: True)
            worker = subprocess.Popen([exe, "paced-reply"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
            owned = OwnedWorker(worker)
            try:
                owned.run(peer, time.monotonic() + 30)
            except Exception as error:
                errors.append(repr(error))
        finally:
            if worker:
                worker.stdin.close()
                worker.stdout.close()
                if worker.poll() is None:
                    worker.wait(timeout=4)
            server.shutdown()
            server_thread.join(3)
    outcome = peer.media_outcome or {}
    played, expired = outcome.get("output_played", 0), outcome.get("output_expired", 0)
    stale_caller = sum(age > .2 for age in caller_ages)
    print(json.dumps({"slew_s": round(_offset[0], 3), "reply_sent": sent[0], "wsl_output": peer.output_counts,
                      "worker_played": played, "worker_expired": expired, "caller_frames": len(caller_ages),
                      "caller_stale": stale_caller, "input": peer.input_counts, "exit": worker.returncode,
                      "errors": errors}))
    # 267 packets of 30 ms take 400 AI frames; the stalls leave about 30 of
    # them silent and a few more too old to play.
    if (_steps[0] != 2 or errors or not finished.is_set() or worker.returncode != 20 or
            played < 320 or expired > 40 or not caller_ages or stale_caller > len(caller_ages) // 50):
        raise RuntimeError("slewed WSL clock: the AI's voice did not reach the phone")
    print(f"slewed WSL clock: the built worker played {played} AI frames, dropped {expired} (sender stalls up to 250 ms)")


if __name__ == "__main__":
    main(sys.argv[1])
    paced(sys.argv[1])