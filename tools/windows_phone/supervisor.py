"""One private worker per prepared phone reception; no shell or discovery."""
import os
import secrets
import threading
import time
import traceback
from .worker_link import CLEANUP_WAIT_SECONDS, OwnedWorker, PhonePeer, StandbyStopped


# Covers the worker reaper plus bounded peer/stop propagation after retire.
SESSION_JOIN_SECONDS = CLEANUP_WAIT_SECONDS + 10
# A server-side stop precedes the reception's own record of why it stopped.
VERDICT_WAIT_SECONDS = 3
# The worker reports the call it left before its (longer) release finishes.
REPORT_WAIT_SECONDS = 8


def reception_failed(raised, user_stopped, console, *, wait=VERDICT_WAIT_SECONDS):
    """True when an answered call's reception stopped because of a failure.

    The call is never hung up for it; the worker only reports whether it is
    still connected, so the person can be told. A stop the person asked for is
    not a failure. raised: the phone exchange itself ended with an error.
    """
    def kept():
        # Read again after every wait: it can happen while we look.
        return user_stopped.is_set()
    if kept():
        return False
    judge = getattr(console, "phone_fault_verdict", None)
    if not callable(judge):
        return raised  # The reception never attached to this call.
    until = time.monotonic() + wait
    while True:
        verdict = judge()
        if verdict == "user" or kept():
            return False
        if verdict == "fault":
            return not kept()
        if raised or verdict == "normal" or time.monotonic() >= until:
            return raised and not kept()
        time.sleep(.02)


class Session:
    def claim_connection(self):
        """Called under the setup lock immediately before the connector.

        This is not a budget reservation. A failed attempt still consumes the
        one connection for this accepted worker; never retry another call on it.
        """
        if (self.connection_claimed or not self.admitted.is_set() or self.stopping.is_set()
                or self.retire.is_set() or self.finished.is_set() or self.owner is None
                or self.owner.child.poll() is not None):
            raise ValueError("phone connection is no longer available")
        self.connection_claimed = True

    def bind(self, capability, port, console):
        if self.peer is not None or not self.admitted.is_set():
            raise ValueError("unexpected phone binding")
        self.binding = {"call_record_id": console.call_record_id,
                        "connection_generation": console.generation}
        def current():
            return (not self.retire.is_set() and
                    (not self.stopping.is_set() or self.peer.ready) and
                    console.call_record_id == self.binding["call_record_id"] and
                    console.generation == self.binding["connection_generation"])
        self.peer = PhonePeer(port, self.binding, current, capability=capability)
        self.console = console
        self.bound.set()

    def __init__(self, launch, call_seconds, stopping):
        self.retire, self.finished = threading.Event(), threading.Event()
        self.admitted, self.bound = threading.Event(), threading.Event()
        self.idle_route = threading.Event()
        self.route_can = None  # Latest idle CanRouteToLocalDevice (True/False), display only.
        self.finish_decided = threading.Event()
        self.finish_token = None
        self.stopping, self.peer, self.binding = stopping, None, None
        self.failed = False
        self.error = None
        # Set by the owner before it stops this reception on a person's request.
        self.user_stop = threading.Event()
        # (random identity, monotonic time) once an answered call's reception failed.
        self.failure = None
        self.console = None
        # Local timing trace (seconds since launch); no identifiers or audio.
        self.trace = {}
        started = time.monotonic()
        def mark(name):
            self.trace.setdefault(name, round(time.monotonic() - started, 3))
        self.start_failed = False
        self.connection_claimed = False
        self.owner = None
        class Gate:
            def idle_route_observed(gate):
                self.idle_route.set()
            def idle_route_ended(gate):
                self.idle_route.clear()
            def idle_route_state(gate, can):
                self.route_can = bool(can)
            def live(gate):
                if self.peer is not None:
                    self.peer.live()
                elif self.retire.is_set() or stopping.is_set():
                    raise StandbyStopped()
            def attach(gate):
                mark("admitted")
                self.admitted.set()
                until=time.monotonic()+10
                while not self.bound.wait(.02):
                    gate.live()
                    if time.monotonic()>=until:
                        raise TimeoutError("phone reception unavailable")
                mark("bound")
                self.peer.attach()
                mark("peer-attached")
            def output_opened(gate):
                mark("output-ready")
                self.peer.output_opened()
            def close(gate):
                mark("closed")
                if self.peer is not None:
                    self.peer.close()
            def reception_failed(gate, raised):
                try:
                    failed = reception_failed(raised, self.user_stop, self.console)
                except Exception:
                    failed = False  # Unknown reason: leave the call alone.
                if failed:
                    self.failure = (secrets.token_hex(8), time.monotonic())
                    mark("reception-failed")
                return failed
            def finish_packet(gate):
                if self.finish_decided.wait(5) and not stopping.is_set() and not self.retire.is_set() and self.finish_token:
                    return b"E"+self.finish_token.encode("ascii")
                return b""
            def __getattr__(gate, name):
                return getattr(self.peer,name)

        def run():
            try:
                if stopping.is_set():
                    return
                try:
                    child = launch()
                    self.owner = OwnedWorker(child)
                except Exception:
                    self.start_failed = True
                    raise
                self.owner.run(Gate(), float("inf"), call_seconds=call_seconds)
            except Exception as error:
                self.failed = True
                # Local display only: exception type, its own message and the
                # raising source location. No call identifiers are formatted here.
                def describe(item):
                    frame = (traceback.extract_tb(item.__traceback__) or [None])[-1]
                    return {"type": type(item).__name__, "message": str(item)[:200],
                            "where": (f"{os.path.basename(frame.filename)}:{frame.lineno} {frame.name}"
                                      if frame else None)}
                mark("failed")
                self.error = describe(error)
                # A cleanup error can hide the first failure; keep that one too.
                first = error.__context__
                if first is not None and first is not error:
                    self.error["during"] = describe(first)
                self.error["trace"] = dict(self.trace)
                counts = getattr(self.peer, "input_counts", None)
                if isinstance(counts, dict):
                    self.error["input"] = dict(counts)
            finally:
                self.finished.set()

        self.thread = threading.Thread(target=run, name="denwamate-phone-session", daemon=True)
        self.thread.start()

    def hangup_result(self):
        """None unless the answered call's reception failed; what became of the call."""
        if self.failure is None:
            return None
        return getattr(self.owner, "hangup", None) or "state-unknown"

    def live_hangup_result(self):
        """The same while the worker is still being released; None until it is known."""
        if self.failure is None:
            return None
        if (getattr(self.owner, "hangup", None) is None and not self.finished.is_set() and
                time.monotonic() - self.failure[1] < REPORT_WAIT_SECONDS):
            return None
        return self.hangup_result()

    def finalize(self, *, end_saved=False):
        if end_saved and self.peer is not None:
            receipt=getattr(self.console,"phone_finish_receipt",None)
            if (isinstance(receipt,tuple) and len(receipt)==3 and
                    receipt[:2]==(self.binding["call_record_id"],self.binding["connection_generation"]) and
                    self.console.call_record_id==receipt[0] and self.console.generation==receipt[1]):
                self.finish_token=receipt[2]
        self.finish_decided.set()
        # Give an admitted peer the opportunity to observe the server's stop
        # acknowledgment; never admit the next call based on this timeout.
        if not self.finished.wait(2):
            self.retire.set()
        self.thread.join(SESSION_JOIN_SECONDS)
        return (not self.thread.is_alive() and self.owner is not None and
                self.owner.exit_confirmed and self.owner.completed and not self.failed)
