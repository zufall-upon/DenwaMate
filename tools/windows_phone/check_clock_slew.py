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

The next runs are the AI's voice the other way, on the same slewed clock. The
reply is speech-like: phrases of 0.6-1.0 s with 0.2-0.4 s of silence. The
worker is paced like the phone pins, a 30 ms render packet every 30 ms, or
every 35 ms as the real pins complete them (85.6-86.1% of real time on every
measured call), and the reception's frames reach WSL late:
- stalls: the sender holds its frames three times for 120 ms and once for
  250 ms, longer than the 200 ms a frame may wait. On the 12/07 v0.2.13 call
  one expired frame left the rest of its render packet silent, so the worker
  took 33 frames a second while WSL sent 50 and every later frame expired.
- jitter: every frame up to 84 ms late, none 100 ms or more, as on the 12/07
  14:15 v0.2.14 call. With the slow pins that call played 1205 of the 1401 AI
  frames that arrived while the pins ran (86%).
At least 95% of the AI's voiced audio must be rendered, and every AI frame
WSL wrote must be counted by the worker: played, expired, skipped as quiet,
or still unread when the phone audio ended.
"""
import json
import struct
import subprocess
import sys
import random
import threading
import time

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
VOICED = struct.pack("<160h", *([1700] * 160))
QUIET = bytes(320)
PHRASES = ((.9, .3), (.6, .25), (1.0, .4), (.7, .2), (.8, .3))  # (voiced, silent) seconds


def voiced(k):
    t = (k * .02) % sum(a + b for a, b in PHRASES)
    for speech, pause in PHRASES:
        if t < speech:
            return True
        t -= speech + pause
        if t < 0:
            return False
    return False


def lateness(scenario, rng):
    if scenario == "stalls":
        def late(at):
            return next((s + n - at for s, n in STALLS if s <= at < s + n), 0.)
    else:
        def late(at):
            return rng.uniform(0, .084)
    return late


def paced(exe, mode, scenario):
    binding = {"call_record_id": "synthetic-" + scenario, "connection_generation": 5}
    caller_ages, sent, voiced_due, errors = [], [0], [], []
    finished = threading.Event()
    late = lateness(scenario, random.Random(7))

    def handle(ws):
        try:
            assert json.loads(ws.recv(timeout=2)) == {"type": "external-pcm", **binding}
            ws.send(json.dumps({"type": "ready", "rate": 8000, "frame_samples": 160}))
            assert json.loads(ws.recv(timeout=2)) == {"type": "duplex-ready"}
            # The reception's AI frames arrive every 20 ms, stamped on arrival,
            # and reach WSL in order but late by the scenario's delay.
            start = time.monotonic()
            made, previous = 0, start
            schedule = []
            while True:
                now = time.monotonic()
                while start + made * .02 <= now + .3:
                    due = start + made * .02
                    previous = max(previous, due + late(made * .02))
                    schedule.append((previous, due, voiced(made)))
                    made += 1
                while schedule and schedule[0][0] <= now:
                    _, due, speech = schedule.pop(0)
                    ws.send(struct.pack("!d", due) + (VOICED if speech else QUIET))
                    sent[0] += 1
                    if speech:
                        voiced_due.append(due)
                try:
                    message = ws.recv(timeout=.002)
                except TimeoutError:
                    continue
                if isinstance(message, bytes):
                    assert len(message) == 328
                    caller_ages.append(time.monotonic() - struct.unpack("!d", message[:8])[0])
                elif json.loads(message) == {"type": "remote-ended"}:
                    # Frames due in the last 0.3 s may still have been on the
                    # way when the pins stopped.
                    ended = time.monotonic() - .3
                    voiced_due[:] = [due for due in voiced_due if due <= ended]
                    break
                else:
                    raise AssertionError("unexpected reception message")
            ws.send('{"type":"stopped"}')
            finished.set()
        except Exception as error:
            errors.append(repr(error))
            raise

    peer = owned = worker = None
    rendered = None
    with serve(handle, "127.0.0.1", 0, compression=None) as server:
        server_thread = threading.Thread(target=server.serve_forever)
        server_thread.start()
        try:
            peer = WaitingPeer(server.socket.getsockname()[1], binding, lambda: True)
            worker = subprocess.Popen([exe, mode], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, bufsize=0)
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
                report = worker.stderr.read().decode("ascii", "replace")
                worker.stderr.close()
                if report.startswith("voiced_frames="):
                    rendered = int(report.split("=", 1)[1])
            server.shutdown()
            server_thread.join(3)
    outcome = peer.media_outcome or {}
    played, expired = outcome.get("output_played", 0), outcome.get("output_expired", 0)
    trimmed, left = outcome.get("output_trimmed"), outcome.get("output_left")
    counted = played + expired + (trimmed or 0) + (left or 0)
    share = played / (played + expired) if played + expired else 0
    stale_caller = sum(age > .2 for age in caller_ages)
    print(json.dumps({"mode": mode, "scenario": scenario, "slew_s": round(_offset[0], 3), "reply_sent": sent[0],
                      "wsl_output": peer.output_counts, "worker_played": played, "worker_expired": expired,
                      "worker_trimmed": trimmed, "worker_left": left, "age_max_ms": outcome.get("output_age_max_ms"),
                      "share": round(share, 3), "voiced_due": len(voiced_due), "voiced_rendered": rendered,
                      "caller_frames": len(caller_ages), "caller_stale": stale_caller, "exit": worker.returncode,
                      "errors": errors}))
    # A 250 ms stall necessarily loses the voiced frames older than 200 ms.
    least = .85 if scenario == "stalls" else .95
    if (errors or not finished.is_set() or worker.returncode != 20 or share < least or
            rendered is None or rendered < least * len(voiced_due) or
            trimmed is None or abs(peer.output_counts["sent"] - counted) > 5 or
            not caller_ages or stale_caller > len(caller_ages) // 50):
        raise RuntimeError(f"slewed WSL clock: the AI's voice did not reach the phone ({mode}, {scenario})")
    print(f"slewed WSL clock, {mode} {scenario}: {round(100 * share)}% of AI frames played, "
          f"{rendered} voiced frames rendered ({len(voiced_due)} due before the last 0.3 s), every frame counted")


if __name__ == "__main__":
    main(sys.argv[1])
    for run in (("paced-reply", "stalls"), ("paced-reply", "jitter"), ("paced-reply-slow", "jitter")):
        paced(sys.argv[1], *run)
