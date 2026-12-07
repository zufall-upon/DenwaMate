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
"""
import json
import struct
import subprocess
import sys
import threading
import time

SLEW = 4.321
_monotonic = time.monotonic
_offset = [0.0]


def slewed():
    return _monotonic() + _offset[0]


time.monotonic = slewed

from websockets.sync.server import serve  # noqa: E402
from phone_peer import PhonePeer  # noqa: E402
from worker_link import OwnedWorker  # noqa: E402


class WaitingPeer(PhonePeer):
    def idle_route_observed(self):
        # Standby waits for a call; meanwhile chrony slews WSL's clock.
        _offset[0] = SLEW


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
    print(json.dumps({"slew_s": _offset[0], "input": peer.input_counts, "timing": peer.input_timing,
                      "reception_age_ms": fresh, "exit_confirmed": owned.exit_confirmed,
                      "completed": owned.completed, "errors": errors}))
    # The worker exits 0 only after it played the reception's reply (1700).
    if (_offset[0] != SLEW or errors or not finished.is_set() or not owned.exit_confirmed
            or not owned.completed or peer.input_counts["stale"] or peer.input_timing["age_max_ms"] >= 200):
        raise RuntimeError("slewed WSL clock: caller audio or reply lost")
    print("slewed WSL clock (+4.321 s): built worker's frames stay fresh and its reply plays")


if __name__ == "__main__":
    main(sys.argv[1])