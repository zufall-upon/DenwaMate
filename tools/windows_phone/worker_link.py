"""Private pipes of one already-owned Windows process; no device discovery.

WSL sends P (ping), A+little-endian expiry/PCM, F/C+32-byte closing token,
S (stop). A normal worker also receives a private run binding and a V
acknowledgment after the parent has rechecked its retained record. After S for
an answered call the parent sends at most one decision: E+closing token (hang
up after the played closing), U (the reception failed: hang up that call if it
is still this reception's) or N (leave the call). Only U is answered, with
U+one result byte.
Windows returns H (started), T+little-endian monotonic seconds, I (accepted),
R (both pins running), X (operation unconfirmed), A+native timestamp/PCM,
K+state byte+closing token.
Exit 21 confirms cleanup after a pre-admission X; neither alone is sufficient.
An end-of-file is not a confirmed stop. No raw bytes are logged.
"""
import os
import re
import select
import struct
import sys
import time
import subprocess

if __package__:
    from .phone_peer import Clock, PhonePeer, raw_monotonic
    from .package_status import PROXY_FAILURE_EXITS
else:
    from phone_peer import Clock, PhonePeer, raw_monotonic
    from package_status import PROXY_FAILURE_EXITS


class StandbyStopped(Exception):
    """Owner requested stop before receiving an admission decision."""


class StandbyStartFailed(RuntimeError):
    """The worker reported X before admitting a call."""


# Native cleanup has one 30s budget, plus cancellation, media retirement and
# finish-handshake bounds. Allow additional time for process/pipe propagation.
CLEANUP_WAIT_SECONDS = 50
# One bulk pipe read, and the most whole worker messages handled per duplex pass.
READ_CHUNK = 65536
DRAIN_MESSAGES = 64
# Whole messages the worker can still send after it answered the call.
_LATE_SIZES = {b"A": 328, b"K": 33, b"M": 61, b"R": 0, b"X": 0, b"U": 1}
# O (media outcome) body by its first byte, the version: 4 from workers 0.0.4.0
# and 0.0.5.0, 5 from 0.0.6.0 (AI frames trimmed, left unread, oldest played).
OUTCOME_SIZES = {4: 136, 5: 148}
# What the worker saw of the answered call after a failed reception (native
# HangUp). A failed reception never ends the call: the pinned worker reports
# 2, 5 or 6. 1, 3 and 4 name older outcomes and are only displayed.
HANGUP_RESULTS = {1: "ended", 2: "already-ended", 3: "taken-over", 4: "other-call", 5: "state-unknown",
                  6: "left-connected"}


def decode_failure_detail(packet):
    """Decode authenticated native numbers; no call identifiers or exception text."""
    version, stage, kind, reason, flags, hr, status, rows, seen, direction, operation = struct.unpack("<5BIiIIii", packet)
    if (version != 1 or not 1 <= stage <= 22 or kind not in (0, 1, 2, 3) or flags & ~63 or
            (kind == 2 and not 1 <= reason <= 9) or (kind != 2 and reason != 0) or
            bool(flags & 1) != (kind == 1)):
        raise ValueError("invalid native failure classification")
    values = (hr, status, rows, seen, direction, operation)
    if any(not flags & (1 << i) and value != 0 for i, value in enumerate(values)):
        raise ValueError("unexpected native observation")
    if flags & 12 == 12 and seen > rows:
        raise ValueError("inconsistent native observation counts")
    detail = {"version": 1, "stage": stage,
              "kind": ("unspecified", "winrt_exception", "condition_rejected", "unknown_exception")[kind]}
    if kind == 2:
        detail["condition"] = reason
    for i, name in enumerate(("hresult", "call_status", "row_count", "nonended_seen", "direction", "operation_status")):
        if flags & (1 << i):
            detail[name] = f"0x{hr:08X}" if i == 0 else values[i]
    return detail


def decode_media_detail(packet):
    """Post-acceptance, pre-output native detail: numbers and fixed code literals only."""
    version, stage, flags, hr, seen, audio, error = struct.unpack("<BBBIBBI", packet[:13])
    step, status = (packet[13:37].rstrip(b"\0"), packet[37:61].rstrip(b"\0"))
    if (version != 1 or flags & ~7 or (not flags & 1 and hr) or (not flags & 2 and seen) or
            (not flags & 4 and audio) or seen > 5 or audio > 3 or
            any(re.fullmatch(rb"[A-Za-z0-9_-]*", s) is None for s in (step, status))):
        raise ValueError("invalid native media detail")
    detail = {"version": 1, "stage": stage, "media_step": step.decode(), "media_status": status.decode(),
              "media_error": error}
    if flags & 1:
        detail["hresult"] = f"0x{hr:08X}"
    if flags & 2:
        detail["seen"] = seen
    if flags & 4:
        detail["audio"] = audio
    return detail


def decode_media_outcome(packet):
    """Post-readiness native media end: numbers and fixed code literals only."""
    if not packet or OUTCOME_SIZES.get(packet[0]) != len(packet):
        raise ValueError("invalid native media outcome length")
    version, seen, audio, reserved, error, reads, writes, samples, elapsed = struct.unpack("<BBBBIIIII", packet[:24])
    step, status = packet[24:48].rstrip(b"\0"), packet[48:72].rstrip(b"\0")
    loops, wait_ms, auth_ms, receive_ms, render_ms = struct.unpack("<IIIII", packet[72:92])
    completed_bytes, stream_ms, empty_refills, poll_gap_ms = struct.unpack("<IIII", packet[92:108])
    # v4: capture block spacing, caller frames written to WSL or not, the oldest
    # frame age at write, and AI frames played or dropped as expired by the worker.
    read_gap_ms, read_late, frames_sent, frames_refused, frame_age_ms, played, expired = struct.unpack(
        "<7I", packet[108:136])
    if (reserved or seen > 5 or audio > 3 or
            any(re.fullmatch(rb"[A-Za-z0-9_-]*", s) is None for s in (step, status))):
        raise ValueError("invalid native media outcome")
    # v5: quiet AI frames skipped to keep the delay down (the phone pins take
    # fewer samples than real time), AI frames still unread in the pipe when
    # this outcome was written, and the largest delay of a played AI frame.
    extra = {}
    if version == 5:
        trimmed, left, age_ms = struct.unpack("<3I", packet[136:148])
        extra = {"output_trimmed": trimmed, "output_left": left, "output_age_max_ms": age_ms}
    return {"version": version, **extra, "media_step": step.decode(), "media_status": status.decode(), "media_error": error,
            "reads": reads, "writes": writes, "samples": samples, "elapsed_ms": elapsed,
            "loops": loops, "wait_ms": wait_ms, "auth_ms": auth_ms, "receive_ms": receive_ms, "render_ms": render_ms,
            "write_completed_bytes": completed_bytes, "stream_ms": stream_ms,
            "write_empty_refills": empty_refills, "write_poll_gap_max_ms": poll_gap_ms,
            "read_gap_max_ms": read_gap_ms, "read_late": read_late, "frames_sent": frames_sent,
            "frames_refused": frames_refused, "frame_age_max_ms": frame_age_ms,
            "output_played": played, "output_expired": expired,
            **({"seen": seen} if seen else {}), **({"audio": audio} if audio else {})}


def late_outcome(buffer, hangup=None):
    """Parse whole messages left after the exchange stopped; keep O and U.

    Returns (outcome or None, parsable) and appends a hang-up result to the
    hangup list. An unknown tag ends parsing rather than guessing a boundary.
    """
    outcome = None
    while buffer:
        if buffer[:1] == b"O":
            if len(buffer) < 2:
                break
            size = OUTCOME_SIZES.get(buffer[1])
        else:
            size = _LATE_SIZES.get(bytes(buffer[:1]))
        if size is None:
            return outcome, False
        if len(buffer) < size + 1:
            break
        if buffer[:1] == b"O":
            outcome = decode_media_outcome(bytes(buffer[1:size + 1]))
        elif buffer[:1] == b"U" and hangup is not None:
            if buffer[1] not in HANGUP_RESULTS:
                raise ValueError("invalid native hang-up result")
            hangup.append(HANGUP_RESULTS[buffer[1]])
        del buffer[:size + 1]
    return outcome, True


# The reader shares one interpreter with the reception (Live AI, the reception
# backend, the screen). With CPython's default 5 ms switch interval a few busy
# threads delay every pipe read and WebSocket send by milliseconds; the reader
# then handled fewer than the 50 caller frames a second, they aged past the
# 200 ms freshness bound and were dropped (12/07 real call: 1,581 of 3,882).
# A shorter interval while a worker is owned keeps this reader on time.
READER_SWITCH_INTERVAL = 0.0005


def exchange(peer, reader, writer, deadline, now=time.monotonic, **options):
    """Owned worker exchange with a responsive interpreter; restores the interval after."""
    previous = sys.getswitchinterval()
    lowered = previous > READER_SWITCH_INTERVAL
    if lowered:
        sys.setswitchinterval(READER_SWITCH_INTERVAL)
    try:
        return _exchange(peer, reader, writer, deadline, now, **options)
    finally:
        # Only undo our own change; another owner may have set its own value.
        if lowered and sys.getswitchinterval() == READER_SWITCH_INTERVAL:
            sys.setswitchinterval(previous)


def _exchange(peer, reader, writer, deadline, now=time.monotonic, *, call_seconds=None, retention=None,
              on_start_failed=None, tail=None):
    """Does not own the process. Caller must reap it before admitting another.

    tail, when a list, receives the unread bytes at a message boundary (or
    None) so the owner can still observe a late native media outcome.
    """
    rd, wr = reader.fileno(), writer.fileno()
    os.set_blocking(rd, False)
    os.set_blocking(wr, False)
    pending = bytearray()

    def check():
        peer.live()
        if now() >= deadline:
            raise TimeoutError("owned worker deadline exceeded")

    def write_once(packet):
        # Largest message < POSIX PIPE_BUF: all-or-nothing on a nonblocking pipe.
        if os.write(wr, packet) != len(packet):
            raise OSError("short worker pipe write")

    def send(packet, *, cleanup=False):
        # Control is never dropped. S/E must still be deliverable after stop.
        until = now() + .5
        while True:
            if not cleanup:
                check()
            try:
                write_once(packet)
                return
            except BlockingIOError:
                remaining = until - now()
                if remaining <= 0:
                    raise TimeoutError("worker control pipe remained full") from None
                select.select([], [wr], [], min(.02, remaining))

    def fill(timeout):
        # Bulk read: one 20 ms frame per system call falls behind whenever this
        # process is briefly busy, and the frames already queued then age past
        # the freshness bound before they are read.
        if select.select([rd], [], [], timeout)[0]:
            chunk = os.read(rd, READ_CHUNK)
            if not chunk:
                raise EOFError("worker disconnected")
            pending.extend(chunk)
            return True
        return False

    def read(n, until):
        while len(pending) < n:
            check()
            remaining = until - now()
            # Take bytes that already arrived before judging the deadline: a
            # reader that was descheduled past it has not seen a short message.
            if not fill(max(0, min(.02, remaining))) and remaining <= 0:
                raise TimeoutError("incomplete worker message")
        packet = bytes(pending[:n])
        del pending[:n]
        return packet

    remote_end_at = blocked_since = None
    aligned = answered = False

    def enqueue(expiry, pcm):
        nonlocal blocked_since
        check()
        dropped = getattr(peer, "note_output_dropped", None)
        if remote_end_at is not None:
            if callable(dropped):
                dropped()
            return True  # Consume trailing PCM; the ended call cannot play it.
        try:
            write_once(b"A" + struct.pack("<d", expiry) + pcm)
            blocked_since = None
        except BlockingIOError:
            # Drop only this 20 ms frame, never queue stale speech. Return to the
            # duplex loop so capture and O (native end) are still serviced.
            if callable(dropped):
                dropped()
            tick = now()
            if blocked_since is None:
                blocked_since = tick
            elif tick - blocked_since >= 8:
                raise TimeoutError("worker audio pipe remained full") from None
        return True

    def closing(kind, token):
        send((b"F" if kind == "fixed-closing" else b"C") + token.encode("ascii"))

    def body(n, until):
        # The tag is consumed: aligned again only once its whole body is.
        nonlocal aligned
        data = read(n, until)
        aligned = True
        return data

    stopped_by_peer = False
    try:
        hello_timeout = 30 if retention is not None else 5
        if read(1, min(deadline, now()+hello_timeout)) != b"H":
            raise ValueError("worker handshake missing")
        # The worker's tick is compared on the raw (unslewed) clock, chosen as
        # PhonePeer chooses it: the peer may not exist yet at this ping.
        # Deadlines here stay on now.
        raw = raw_monotonic if now is time.monotonic else now
        asked, sent = now(), raw()
        send(b"P")
        reply = read(9, min(deadline, asked+.05))
        if reply[:1] != b"T":
            raise ValueError("worker clock missing")
        clock = Clock(sent, struct.unpack("<d", reply[1:])[0], raw())
        if retention is not None:
            send(b"J" + retention.binding.encode("ascii"))
        try:
            decision = read(1, deadline)
            if retention is not None:
                if decision != b"V":
                    raise ValueError("phone record confirmation missing")
                retention.confirm()
                send(b"V")
                decision = read(1, deadline)
            elif decision == b"V":
                raise ValueError("unexpected phone record confirmation")
            if decision == b"Q":
                return "route-unavailable"
            if decision in (b"W", b"B"):
                notify=getattr(peer,"idle_route_observed",None)
                if callable(notify): notify()
                state=getattr(peer,"idle_route_state",None)
                try:
                    if callable(state): state(decision == b"W")
                    decision=read(1,deadline)
                    # Idle route changes (another headset connected/disconnected).
                    while decision in (b"W", b"B"):
                        if callable(state): state(decision == b"W")
                        decision=read(1,deadline)
                finally:
                    notify=getattr(peer,"idle_route_ended",None)
                    if callable(notify): notify()
        except StandbyStopped:
            return "standby-stopped"
        if decision == b"Y" and retention is not None:
            reason, route, seen = read(3, min(deadline, now()+2))
            if not 1 <= reason <= 3 or route > 4 or seen > 5:
                raise ValueError("invalid native skip detail")
            decision = read(1, min(deadline, now()+2))
            if decision != b"N":
                raise ValueError("native skip terminal marker missing")
            retention.pending_skip = {"reason": ("route-unavailable", "user-or-end", "other")[reason-1],
                                      "route": route, "seen": seen}
        if decision == b"Z" and retention is not None:
            detail = decode_failure_detail(read(29, min(deadline, now()+2)))
            decision = read(1, min(deadline, now()+2))
            if decision != b"X":
                raise ValueError("native failure terminal marker missing")
            retention.pending_failure = detail
        if decision == b"L" and retention is not None:
            stage, has_hresult, value = struct.unpack("<BBI", read(6, min(deadline, now()+2)))
            if not 1 <= stage <= 18 or has_hresult not in (0, 1) or (not has_hresult and value):
                raise ValueError("invalid native failure detail")
            retention.pending_failure = {"stage": stage}
            if has_hresult:
                retention.pending_failure["hresult"] = f"0x{value:08X}"
            decision = read(1, min(deadline, now()+2))
            if decision != b"X":
                retention.pending_failure = None
                raise ValueError("native failure terminal marker missing")
        if decision == b"X":
            if on_start_failed is not None:
                on_start_failed()
            raise StandbyStartFailed("phone worker operation unconfirmed")
        if decision == b"N":
            return "not-admitted"
        if decision != b"I":
            raise ValueError("no accepted phone call")
        answered = aligned = True
        if call_seconds is not None:
            deadline=min(deadline,now()+call_seconds)
        peer.attach()
        send(b"G")
        ready = read(1, min(deadline, now()+8))
        if ready == b"M" and retention is not None:
            aligned = False
            retention.pending_media = decode_media_detail(body(61, min(deadline, now()+2)))
            ready = read(1, min(deadline, now()+2))
        aligned = ready in (b"R", b"X")
        if ready == b"X":
            raise RuntimeError("phone worker operation unconfirmed")
        if ready != b"R":
            raise ValueError("worker output unavailable")
        peer.output_opened()
        # Longest pause between passes: a reader held off here (not the pipe)
        # is what ages queued caller frames past the freshness bound.
        note_gap = getattr(peer, "note_loop_gap", None)
        last_pass = None
        while not peer.stopped:
            started = now()
            if last_pass is not None and callable(note_gap):
                note_gap(started - last_pass)
            last_pass = started
            check()
            if remote_end_at is not None and now() - remote_end_at > 20:
                raise RuntimeError("reception did not finish after caller hang-up")
            if not pending:
                fill(.002)
            # Handle every complete message already received, not one per pass,
            # so a backlog drains instead of being discarded as stale audio.
            # Bounded, so the return direction below is still serviced.
            for _ in range(DRAIN_MESSAGES):
                if not pending or peer.stopped:
                    break
                until = min(deadline, now()+.05)
                aligned = False
                kind = read(1, until)
                if kind == b"A":
                    data = body(328, until)
                    peer.capture(clock, struct.unpack("<d", data[:8])[0], data[8:])
                elif kind == b"O":
                    # Native media ended after output readiness. The worker now
                    # waits for S. A positively ended call is the caller hanging
                    # up: let the reception finish normally instead of a fault.
                    until = min(deadline, now()+2)
                    version = read(1, until)
                    if version[0] not in OUTCOME_SIZES:
                        raise ValueError("invalid native media outcome")
                    outcome = decode_media_outcome(version + body(OUTCOME_SIZES[version[0]] - 1, until))
                    if retention is not None:
                        retention.pending_outcome = outcome
                    keep = getattr(peer, "note_media_outcome", None)
                    if callable(keep):
                        keep(outcome)
                    if outcome.get("seen") != 3 or remote_end_at is not None:
                        raise RuntimeError("phone media ended")
                    remote_end_at = now()
                    peer.remote_ended()
                elif kind == b"K":
                    data = body(33, until)
                    states = {b"B":"playing", b"D":"played", b"I":"interrupted", b"E":"failed"}
                    peer.closing_result(data[1:].decode("ascii"), states[data[:1]])
                else:
                    raise ValueError("invalid worker message")
            if peer.stopped:
                break
            peer.receive(clock, enqueue, closing, timeout=.002)
        stopped_by_peer = True
        return "stopped"
    finally:
        try:
            # S releases this worker only; it is never itself a phone hang-up.
            judge=getattr(peer,"reception_failed",None)
            failed=None
            try:
                send(b"S", cleanup=True)
            finally:
                # Judged even when the worker is already gone, so that is shown.
                if answered and callable(judge):
                    failed=judge(not stopped_by_peer)
            if failed is True:
                send(b"U", cleanup=True)
            else:
                decide=getattr(peer,"finish_packet",None)
                packet=decide() if stopped_by_peer and callable(decide) else None
                if packet:
                    send(packet, cleanup=True)
                elif answered and failed is False:
                    send(b"N", cleanup=True)
        finally:
            if tail is not None:
                tail.append(bytes(pending) if aligned else None)
            peer.close()


class OwnedWorker:
    """Never replace a worker whose exit is unknown. One session, no retries."""
    def __init__(self, child):
        self.retention = getattr(child, "phone_retention", None)
        try:
            code = child.poll()
            if child.stdin is None or child.stdout is None or code is not None:
                if self.retention is not None:
                    self.retention.finish(code is not None, code, False, None)
                raise ValueError("no running private pipe worker")
        except BaseException:
            if self.retention is not None:
                self.retention.close()
            raise
        self.child = child
        self.used = self.exit_confirmed = self.completed = False
        self.proxy_failure = False
        self.outcome = None
        self.phone_ended = False
        self.late_outcome = None
        self.hangup = None  # Native report after a failed reception, if any.

    def run(self, peer, deadline, *, call_seconds=None):
        if self.used:
            raise ValueError("phone worker already consumed")
        self.used = True
        stopped = False
        start_failed = False
        code = None
        tail = []
        try:
            try:
                def note_start_failed():
                    self.outcome = "startup-failed"

                self.outcome = exchange(peer, self.child.stdout, self.child.stdin, deadline,
                                        call_seconds=call_seconds, retention=self.retention,
                                        on_start_failed=note_start_failed, tail=tail)
                stopped = True
            except StandbyStartFailed:
                start_failed = True
                self.outcome = "startup-failed"
        finally:
            try:
                self.child.stdin.close()
                # In-flight capture can precede the native stop. Drain and discard
                # until exit rather than breaking its pipe before it sees S. The
                # native media outcome can follow a WSL-side stop; keep it so a
                # failed reception still records how the phone audio ended.
                end = time.monotonic()+CLEANUP_WAIT_SECONDS
                scan = bytearray(tail[0]) if tail and tail[0] is not None else None
                if scan is not None:
                    scan = self._late(scan, b"")
                try:
                    fd = self.child.stdout.fileno()
                    while self.child.poll() is None and time.monotonic()<end:
                        if select.select([fd], [], [], .02)[0]:
                            chunk = os.read(fd, 4096)
                            if not chunk:
                                break
                            if scan is not None:
                                scan = self._late(scan, chunk)
                    code = self.child.wait(timeout=max(0,end-time.monotonic()))
                    # The last report can still be in the pipe of an exited worker.
                    drained = time.monotonic()+.5
                    while (scan is not None and time.monotonic()<drained and
                           select.select([fd], [], [], .02)[0]):
                        chunk = os.read(fd, 4096)
                        if not chunk:
                            break
                        scan = self._late(scan, chunk)
                    self.exit_confirmed = True
                    self.proxy_failure = code in PROXY_FAILURE_EXITS
                    self.phone_ended = stopped and self.outcome == "stopped" and code == 20
                    self.completed = ((stopped and (code == 0 or self.phone_ended)) or
                                      (start_failed and code == 21))
                except subprocess.TimeoutExpired as error:
                    # Remain the owner. Do not kill/relaunch or declare standby.
                    raise RuntimeError("phone worker exit unconfirmed") from error
                finally:
                    self.child.stdout.close()
            finally:
                if self.retention is not None:
                    try:
                        self.retention.finish(self.exit_confirmed, code, self.completed, self.outcome)
                    except Exception:
                        self.completed = False
                        raise RuntimeError("phone worker result retention unconfirmed") from None
                    finally:
                        self.retention.close()
        if not self.completed:
            raise RuntimeError("phone worker cleanup unconfirmed")

    def _late(self, scan, chunk):
        scan.extend(chunk)
        hangup = []
        try:
            outcome, parsable = late_outcome(scan, hangup)
        except ValueError:
            return None
        finally:
            if hangup:
                self.hangup = hangup[-1]
        if outcome is not None and self.retention is not None and self.retention.pending_outcome is None:
            self.retention.pending_outcome = outcome
        if outcome is not None:
            self.late_outcome = outcome
        return scan if parsable else None
