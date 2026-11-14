#!/usr/bin/env python3
"""Explicit two-target PipeWire PCM adapter. Dry-run unless separately enabled."""
import argparse
from collections import deque
import http.client
import json
import os
import re
import select
import signal
import struct
import subprocess
import sys
import threading
import time

FRAME = 320
MAX_AGE = 0.20


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True, help="this trial's numeric loopback UI port")
    parser.add_argument("--capture-target", required=True, help="dedicated caller-output sink monitor name")
    parser.add_argument("--playback-target", required=True, help="different dedicated return sink name")
    parser.add_argument("--max-seconds", type=float, default=60)
    parser.add_argument("--execute", action="store_true", help="open the two explicitly named PipeWire streams")
    parser.add_argument("--confirm-audio", action="store_true", help="explicit permission for this audio operation")
    args = parser.parse_args(argv)
    capture, playback = args.capture_target, args.playback_target
    if (not 1 <= args.port <= 65535 or not 0 < args.max_seconds <= 420 or
            not capture.endswith(".monitor") or capture in {".monitor", "0.monitor"} or
            not playback or playback.lower() in {"0", "auto", "default"} or playback.endswith(".monitor") or
            playback == capture or playback == capture[:-8] or
            not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", target) for target in (capture, playback))):
        parser.error("explicit distinct dedicated monitor and return sink targets are required")
    # The Pulse-compatible interface names a sink's monitor explicitly; asking
    # pw-cat for the sink node alone can address the wrong port on PipeWire.
    common = ["--rate=8000", "--channels=1", "--format=s16le", "--raw", "--latency-msec=20", "--process-time-msec=20"]
    record = ["parec", "--record", "--device=" + capture, *common]
    play = ["pacat", "--playback", "--device=" + playback, *common]
    if not args.execute:
        print("dry-run: no socket or PipeWire stream opened; distinct explicit targets required")
        return 0
    if not args.confirm_audio:
        parser.error("--execute requires separately authorized --confirm-audio")

    # The exact same-origin loopback host exposes a per-call binding. Do not log
    # status, transcript, audio, raw exceptions, process output or credentials.
    from websockets.sync.client import connect
    from websockets.exceptions import ConnectionClosedOK
    base = f"http://127.0.0.1:{args.port}"
    stop = threading.Event()
    counts = {"capture_overflow": 0, "capture_stale": 0, "playback_stale": 0, "playback_blocked": 0}
    reader = writer = sender = ws = None
    failure = threading.Event()
    result = 1
    try:
        connection = http.client.HTTPConnection("127.0.0.1", args.port, timeout=3)
        try:
            connection.request("GET", "/status")
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError("external caller status unavailable")
            status = json.loads(response.read())
        finally:
            connection.close()
        binding = status.get("binding") or {}
        if not (status.get("external_caller") or {}).get("available"):
            raise ValueError("external caller unavailable")
        reader = subprocess.Popen(record, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        writer = subprocess.Popen(play, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        os.set_blocking(reader.stdout.fileno(), False)
        os.set_blocking(writer.stdin.fileno(), False)
        ws = connect(f"ws://127.0.0.1:{args.port}/external-caller", origin=base, proxy=None, open_timeout=3, close_timeout=1)
        ws.send(json.dumps({"type": "external-pcm", "call_record_id": binding.get("call_record_id"),
                            "connection_generation": binding.get("connection_generation")}))
        ready = json.loads(ws.recv(timeout=3))
        if ready != {"type": "ready", "rate": 8000, "frame_samples": 160}:
            raise ValueError("external caller handshake failed")
        # A successful pipe write is readiness, not proof that a listener heard
        # it. Together with the first captured frame it gates connector startup.
        if reader.poll() is not None or writer.poll() is not None or os.write(writer.stdin.fileno(), bytes(FRAME)) != FRAME:
            raise OSError("one audio direction unavailable")
        ws.send(json.dumps({"type": "duplex-ready"}))

        def send_capture():
            pending = b""
            partial_stamp = None
            frames = deque()
            next_frame = time.monotonic()
            try:
                while not stop.is_set():
                    if reader.poll() is not None or writer.poll() is not None:
                        raise OSError("audio stream stopped")
                    wait = min(0.02, max(0, next_frame - time.monotonic())) if frames else 0.02
                    readable, _, _ = select.select([reader.stdout], [], [], wait)
                    if readable:
                        data = os.read(reader.stdout.fileno(), 8192)
                        if not data:
                            raise OSError("capture ended")
                        observed = time.monotonic()
                        first_stamp = partial_stamp if pending else observed
                        pending += data
                        complete = len(pending) // FRAME
                        for index in range(complete):
                            if len(frames) == 8:
                                frames.popleft()
                                counts["capture_overflow"] += 1
                            # Preserve the first byte's local read time across
                            # partial reads; this is not the device capture time.
                            stamp = first_stamp if index == 0 else observed
                            frames.append((stamp, pending[index * FRAME:(index + 1) * FRAME]))
                        pending = pending[complete * FRAME:]
                        partial_stamp = (first_stamp if complete == 0 else observed) if pending else None
                    now = time.monotonic()
                    while frames and now - frames[0][0] > MAX_AGE:
                        frames.popleft()
                        counts["capture_stale"] += 1
                    if frames and now >= next_frame and not stop.is_set():
                        # Pipe chunks are not PCM frames. Drain the fresh FIFO
                        # on its own clock, even without another readable event.
                        stamp, pcm = frames.popleft()
                        ws.send(struct.pack("!d", stamp) + pcm)
                        next_frame = max(next_frame + 0.02, time.monotonic() + 0.019)
            except ConnectionClosedOK:
                # The peer may close immediately after sending "stopped" while
                # this thread is sending. The receiver must still observe that
                # acknowledgement; a close alone never makes the run succeed.
                pass
            except Exception:
                if not stop.is_set(): failure.set()
            finally:
                frames.clear()
                pending = b""

        sender = threading.Thread(target=send_capture, daemon=True)
        sender.start()
        deadline = time.monotonic() + args.max_seconds
        stopped = False
        while time.monotonic() < deadline and not failure.is_set():
            if reader.poll() is not None or writer.poll() is not None:
                raise OSError("audio stream stopped")
            try:
                frame = ws.recv(timeout=0.1)
            except TimeoutError:
                continue
            if isinstance(frame, str) and json.loads(frame) == {"type": "stopped"}:
                stopped = True
                break
            if not isinstance(frame, bytes) or len(frame) != FRAME + 8:
                raise ValueError("invalid return frame")
            stamp = struct.unpack("!d", frame[:8])[0]
            age = time.monotonic() - stamp
            if not 0 <= age <= MAX_AGE:
                counts["playback_stale"] += 1
                continue
            try:
                if os.write(writer.stdin.fileno(), frame[8:]) != FRAME:
                    raise OSError("partial audio write")
            except BlockingIOError:
                counts["playback_blocked"] += 1
                if counts["playback_blocked"] >= 25:
                    raise OSError("playback blocked")
        if failure.is_set():
            raise OSError("capture stopped")
        if not stopped:
            raise TimeoutError("adapter time limit reached without a stop confirmation")
        result = 0
    except KeyboardInterrupt:
        result = 130
    except Exception:
        print("external PCM adapter stopped: connection or one audio direction failed", file=sys.stderr)
    finally:
        previous_signals = {}
        if threading.current_thread() is threading.main_thread():
            # A second shutdown request must not interrupt the bounded child
            # waits and orphan a recorder during cleanup.
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous_signals[sig] = signal.signal(sig, signal.SIG_IGN)
        stop.set()
        cleanup_failed = False
        held_processes = []
        if ws is not None:
            try: ws.close()
            except Exception: cleanup_failed = True
        for process in (reader, writer):
            if process is not None:
                try:
                    if process.poll() is None: process.terminate()
                except Exception:
                    cleanup_failed = True
        for process in (reader, writer):
            if process is not None:
                try:
                    process.wait(timeout=2)
                except Exception:
                    cleanup_failed = True
                    held_processes.append(process)
                    print("owned PCM process exit unconfirmed; held pid=" + str(getattr(process, "pid", "unknown")), file=sys.stderr)
                    continue
                for stream in (process.stdout, process.stdin):
                    if stream:
                        try: stream.close()
                        except Exception: cleanup_failed = True
        if sender is not None:
            sender.join(timeout=2)
            if sender.is_alive(): cleanup_failed = True
        if cleanup_failed:
            print("external PCM adapter cleanup unconfirmed", file=sys.stderr)
            result = 1
        if held_processes:
            # The supervisor has a bounded wait and will report unconfirmed.
            # Remain the owner of any unreaped children instead of orphaning
            # them or taking away their devices while they may still run.
            for process in held_processes:
                try:
                    process.wait()
                except Exception:
                    # No identity/exit acknowledgement: stay available for
                    # inspection rather than pretend the cleanup succeeded.
                    threading.Event().wait()
        for sig, handler in previous_signals.items():
            signal.signal(sig, handler)
    if result == 0:
        print("external PCM adapter stopped; counts:", json.dumps(counts, sort_keys=True))
    return result


if __name__ == "__main__":
    sys.exit(main())
