#!/usr/bin/env python3
"""Private Asterisk Local/PJSIP/AMI/AudioSocket; not HGW or Mobile/HFP."""
import sys
sys.dont_write_bytecode = True
import base64
from collections import deque
from contextlib import redirect_stdout, redirect_stderr
import errno
import io
import json
import os
from pathlib import Path
import queue
import re
import select
import socket
import signal
import subprocess
import tempfile
import struct
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid
import wave

SYNTHETIC_RECEPTION_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "incoming_reception_synthetic.json"
)


def require_synthetic_test_root(root):
    """Do not let imported or explicitly configured tests use the real private root."""
    root = Path(root).resolve()
    application_roots = {Path("/home/user/_temp/DenwaMate").resolve(),
                         (Path.home() / "_temp" / "DenwaMate").resolve()}
    if any(root == application_root or application_root in root.parents
           for application_root in application_roots):
        raise ValueError("the application private root is not a test workspace")


def load_synthetic_reception_fixture(path):
    """Open only the checked-in fictional fixture; never search for an alternative."""
    if path is None or Path(path) != SYNTHETIC_RECEPTION_FIXTURE:
        raise ValueError("an explicit synthetic reception fixture is required")
    # Directory-relative open plus NOFOLLOW prevents either fixture component
    # from silently redirecting this test into another tree.
    directory_fd = os.open(SYNTHETIC_RECEPTION_FIXTURE.parent,
                           os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fixture_fd = os.open(SYNTHETIC_RECEPTION_FIXTURE.name, os.O_RDONLY | os.O_NOFOLLOW,
                             dir_fd=directory_fd)
    finally:
        os.close(directory_fd)
    with os.fdopen(fixture_fd, encoding="utf-8") as source:
        fixture = json.load(source)
    if not isinstance(fixture, dict) or fixture.get("format") != "independent-synthetic-reception-v1":
        raise ValueError("synthetic reception fixture rejected")
    fragments = fixture.get("fragments")
    runner = fixture.get("runner")
    rows = runner.get("reception_diagnostics") if isinstance(runner, dict) else None
    if not isinstance(fragments, list) or not fragments or not isinstance(rows, list) or not rows:
        raise ValueError("synthetic reception fixture is incomplete")
    if any(not isinstance(part, dict) or part.get("arrival_sequence") != index or
           part.get("speaker") not in {"caller", "assistant"} or
           not isinstance(part.get("text"), str) or not part["text"] or
           type(part.get("start_ms")) is not int or type(part.get("end_ms")) is not int or
           part["start_ms"] > part["end_ms"]
           for index, part in enumerate(fragments, 1)):
        raise ValueError("synthetic reception fragments rejected")
    return fixture


# A direct invocation must not place fixture workspaces, keys or budget data
# under the application's private root. Keep the already installed runtime
# read-only and use a separate, persistent parent for disposable test runs.
# Explicit fixture roots/runtimes supplied by a caller remain authoritative.
if __name__ == "__main__" and "DENWAMATE_PRIVATE" not in os.environ:
    application_root = Path.home() / "_temp" / "DenwaMate"
    fixture_root = Path.home() / "_temp" / Path(__file__).resolve().parents[1].name / ".sortie-env" / "incoming-tests"
    # The source ZIP is rooted at DenwaMate, which is also the private app name.
    if fixture_root.is_relative_to(application_root):
        fixture_root = Path.home() / "_temp" / "DenwaMate-tests" / ".sortie-env" / "incoming-tests"
    require_synthetic_test_root(fixture_root)
    os.environ.setdefault("DENWAMATE_RUNTIME", str(application_root / ".sortie-env" / "runtime"))
    os.environ["DENWAMATE_PRIVATE"] = str(fixture_root)
    previous_umask = os.umask(0o077)
    try:
        (fixture_root / "runs").mkdir(mode=0o700, parents=True, exist_ok=True)
    finally:
        os.umask(previous_umask)

import check_poc as lab
import poc_server as app
from asterisk_ami import AMI
import incoming_trial as trial
import live_trial
from live_transport import BoundedWebSocketTransport
from speech_media import ClipCycle, load_clip, match_waveform
from trial_media import SyntheticHuman
from check_registration import Registrar, field


def match_incoming_output_waveform(reference, observed, reduced=False):
    """Use unchanged samples/anchors, independent of an early half-frame drop.

    The mock emits 80-sample deltas. Discard before address acquisition or the
    greeting TTL can leave its later valid PCM at either 0 or 80 sample phase.
    Only reframe adjacent received samples; never interpolate or lower scores.
    """
    size, shift = (16, 8) if reduced else (160, 80)
    frames = [list(frame) for frame in observed if len(frame) == size]
    windows = frames + [a[shift:] + b[:shift] for a, b in zip(frames, frames[1:])]
    return match_waveform(reference, windows, reduced=reduced)


def full_clip_input_observation(expected_pcm, observed):
    """Exact owned-fixture PCM, allowing only silence outside one whole clip.

    No resampling, per-anchor realignment or fuzzy matching is permitted. The
    caller of this helper supplies either original PCM or its PCMU round-trip.
    Timestamps are local observations, not provider receipt or hard real time.
    """
    assert expected_pcm and len(expected_pcm) % 320 == 0, "invalid fixture PCM"
    assert observed and all(len(pcm) == 320 for _, pcm in observed), "invalid observed PCM frames"
    stamps = [stamp for stamp, _ in observed]
    assert all(a <= b for a, b in zip(stamps, stamps[1:])), "non-monotonic input observations"
    stream = b"".join(pcm for _, pcm in observed)
    start = stream.find(expected_pcm)
    assert start >= 0 and start % 2 == 0, "whole ordered clip is absent"
    end = start + len(expected_pcm)
    assert not any(stream[:start]) and not any(stream[end:]), "non-silence outside the single clip"
    first_frame, last_frame = start // 320, (end - 1) // 320
    intervals = last_frame - first_frame
    elapsed = stamps[last_frame] - stamps[first_frame]
    # Socket delivery may bunch adjacent frames; judge the whole span and a
    # bounded worst gap, not a minimum spacing between each recv callback.
    assert intervals * 0.019 - 0.05 <= elapsed <= intervals * 0.02 + 0.5, "clip input is not paced near real time"
    gaps = [b - a for a, b in zip(stamps[first_frame:last_frame], stamps[first_frame+1:last_frame+1])]
    assert max(gaps, default=0) <= 0.5, "clip input has an excessive delivery gap"
    return {"matched_samples": len(expected_pcm) // 2, "clip_seconds": len(expected_pcm) / 16000,
            "leading_silence_samples": start // 2, "trailing_silence_samples": (len(stream) - end) // 2,
            "frame_phase_samples": (start % 320) // 2, "observed_frame_span": intervals,
            "wall_seconds": round(elapsed, 6), "nominal_frame_span_seconds": intervals * 0.02,
            "max_delivery_gap_seconds": round(max(gaps, default=0), 6)}


class RegisteredCaller:
    """Separate local registrar/caller; the receiver never originates a call."""
    def __init__(self, explicit=False):
        self.explicit = explicit
        self.address = "127.0.0.2" if explicit else "127.0.0.1"
        self.receiver_address = "127.0.0.3" if explicit else "127.0.0.1"
        self.registrar = Registrar(answer_bye=True, address=self.address)
        self.media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.media.bind((self.address, 0))
        self.caller = None
        self.call_id = f"{uuid.uuid4()}@{self.address}"
        self.to = self.sip_port = None
        self.invited_at = None
        self.configured_sip_port = None
        self.configured_rtp_port = None
        if explicit:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.bind((self.receiver_address, 0))
                self.configured_sip_port = sock.getsockname()[1]
            self.configured_rtp_port = 20000 + (lab.reserve_port(socket.SOCK_DGRAM) % 18000) * 2

    def profile_file(self, directory, password="fixture-password"):
        path = directory / "registration.json"
        profile = {"registrar_port": self.registrar.port, "username": "fixture-user",
                   "password": password, "expiration": 15}
        if self.explicit:
            profile.update(registrar_host=self.address, client_host="fixture.invalid", client_user="fixture-line",
                           client_port=5087, bind_address=self.receiver_address, media_address=self.receiver_address,
                           identify_address=self.address, sip_port=self.configured_sip_port, rtp_port=self.configured_rtp_port)
        path.write_text(json.dumps(profile))
        path.chmod(0o600)
        return str(path)

    def request(self, method, cseq, body=""):
        wire = lab.sip_message(method, self.sip_port, self.registrar.port, self.call_id,
                               "z9hG4bK" + uuid.uuid4().hex, self.to, cseq, body)
        wire = wire.replace(f"{method} sip:100@127.0.0.1:".encode(),
                            f"{method} sip:100@{self.receiver_address}:".encode(), 1)
        wire = wire.replace(b"127.0.0.1", self.address.encode())
        self.registrar.sock.sendto(wire, (self.receiver_address, self.sip_port))

    def invite_if_registered(self, console):
        if not console.ready.is_set() or self.invited_at is not None or not self.registrar.registered(): return
        match = re.search(r"sip:100@" + re.escape(self.receiver_address) + r":(\d+)", self.registrar.contact)
        if not match or int(match.group(1)) != console.sip_port: raise AssertionError("registered contact mismatch")
        self.sip_port = int(match.group(1))
        if self.explicit and self.sip_port != self.configured_sip_port: raise AssertionError("explicit SIP port ignored")
        self.to = f"<sip:100@{self.receiver_address}:{self.sip_port}>"
        self.invited_at = time.monotonic()
        body = (f"v=0\r\no=- 1 1 IN IP4 {self.address}\r\ns=fixture\r\nc=IN IP4 {self.address}\r\nt=0 0\r\n"
                f"m=audio {self.media.getsockname()[1]} RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\na=sendrecv\r\n")
        self.request("INVITE", 1, body)
        response = self.registrar.response("INVITE", 5)
        self.to = field(response, "To")
        match = re.search(r"(?m)^m=audio (\d+)", response)
        if not match: raise AssertionError("incoming response lacks RTP endpoint")
        if f"c=IN IP4 {self.receiver_address}" not in response: raise AssertionError("incoming response media address mismatch")
        if self.explicit and not self.configured_rtp_port <= int(match.group(1)) <= self.configured_rtp_port + 20:
            raise AssertionError("explicit RTP range ignored")
        if self.explicit:
            from sip_registration import require_owned_udp
            require_owned_udp(console.resources["asterisk"].pid, self.receiver_address, int(match.group(1)))
        self.request("ACK", 1)
        self.caller = lab.RtpCaller(self.media, (self.receiver_address, int(match.group(1))), ClipCycle("caller"))

    def remote_bye(self):
        self.request("BYE", 2)
        self.registrar.response("BYE")

    def close(self):
        if self.caller: self.caller.close()
        else: self.media.close()
        self.registrar.close()


class AudioCaller:
    """Synthetic external AudioSocket fixture on Local's opposite real leg."""
    def __init__(self, silent=False):
        self.silent = silent
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen()
        self.socket.settimeout(0.1)
        self.port = self.socket.getsockname()[1]
        self.uuid = str(uuid.uuid4())
        self.stop = threading.Event()
        self.received = deque(maxlen=2000)
        self.connection = None
        self.error = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        try:
            while not self.stop.is_set():
                try:
                    self.connection, _ = self.socket.accept()
                    break
                except socket.timeout: continue
            if self.connection is None: return
            connection = self.connection
            connection.settimeout(0.004)
            source, buffer, next_frame, identified = ClipCycle("caller"), b"", time.monotonic(), False
            while not self.stop.is_set():
                if time.monotonic() >= next_frame:
                    pcm = bytes(320) if self.silent else struct.pack("<160h", *source.take(160))
                    connection.sendall(b"\x10\x01\x40" + pcm)
                    next_frame = max(next_frame + 0.02, time.monotonic() + 0.019)
                try:
                    data = connection.recv(16384)
                except socket.timeout: continue
                if not data: return
                buffer += data
                while len(buffer) >= 3:
                    kind, length = buffer[0], int.from_bytes(buffer[1:3], "big")
                    if len(buffer) < length + 3: break
                    payload, buffer = buffer[3:3+length], buffer[3+length:]
                    if kind == 1:
                        if payload != uuid.UUID(self.uuid).bytes: raise ValueError("fixture audio UUID mismatch")
                        identified = True
                    elif kind == 0: return
                    elif kind == 16:
                        if not identified: raise ValueError("fixture audio preceded UUID")
                        self.received.append((time.monotonic(), struct.unpack("<" + "h" * (length // 2), payload)))
        except (OSError, ValueError) as error:
            if not self.stop.is_set(): self.error = type(error).__name__

    def samples(self, since):
        return [sample for stamp, frame in list(self.received) if stamp >= since for sample in frame]

    def close(self):
        self.stop.set()
        self.socket.close()
        if self.connection:
            try: self.connection.shutdown(socket.SHUT_RDWR)
            except OSError: pass
            self.connection.close()
        self.thread.join(timeout=2)


class IncomingAcceptanceTests(unittest.TestCase):
    def setUp(self):
        # Every synthetic incoming test owns its history; never touch a user's
        # application-private receipts, even when running an old regression.
        from reception_history import ReceptionHistory
        require_synthetic_test_root(lab.PRIVATE)
        temporary = tempfile.TemporaryDirectory(prefix="reception-test-", dir=lab.PRIVATE / "runs")
        self.addCleanup(temporary.cleanup)
        self.history_directory = Path(temporary.name) / "application-private"
        replacement = patch.object(ReceptionHistory, "DEFAULT_DIRECTORY", self.history_directory)
        replacement.start()
        self.addCleanup(replacement.stop)


    def test_recipient_marker_tracks_quoted_name_not_same_name_caller(self):
        name = "架空の若月"
        text = name + "さんへ。私は" + name + "です。"
        first, second = text.index(name), text.rindex(name)
        caller = [{"arrival_sequence": 1, "text": text}]
        self.assertTrue(trial.recipient_name_in_evidence(name, [(1, first, first + len(name))], caller))
        self.assertFalse(trial.recipient_name_in_evidence(name, [(1, second, second + len(name))], caller))
        split = [{"arrival_sequence": 1, "text": name}, {"arrival_sequence": 2, "text": "さんへお願いします。"}]
        self.assertTrue(trial.recipient_name_in_evidence(name, [(1, 0, len(name))], split))
        honorific = [{"arrival_sequence": 1, "text": name + "さんお願いします。"}]
        self.assertTrue(trial.recipient_name_in_evidence(name, [(1, 0, len(name))], honorific))
        unverified_spans = [(part["arrival_sequence"], 0, len(part["text"])) for part in split]
        self.assertTrue(trial.recipient_name_in_evidence(name, unverified_spans, split))
        separated = [{"arrival_sequence": 1, "text": name}, {"arrival_sequence": 3, "text": "さんへお願いします。"}]
        self.assertFalse(trial.recipient_name_in_evidence(name, [(1, 0, len(name))], separated))
        # A full quote can contain both a same-name recipient and the caller.
        self.assertFalse(trial.recipient_name_in_evidence(name, [(1, 0, len(text))], caller))
        for prefix in ("名前は", "氏名を"):
            correction = prefix + name + "に訂正します。"
            with self.subTest(self_correction=prefix):
                self.assertFalse(trial.recipient_name_in_evidence(
                    name, [(1, 0, len(correction))],
                    [{"arrival_sequence": 1, "text": correction}]))
        correction_parts = [{"arrival_sequence": 1, "text": "名前は" + name},
                            {"arrival_sequence": 2, "text": "に訂正します。"}]
        self.assertFalse(trial.recipient_name_in_evidence(name, [(1, 3, 3 + len(name))], correction_parts))
        recipient = "担当の" + name + "に訂正をお願いします。"
        self.assertTrue(trial.recipient_name_in_evidence(
            name, [(1, 0, len(recipient))], [{"arrival_sequence": 1, "text": recipient}]))
        recipient_correction = "担当の名前は" + name + "に訂正します。"
        self.assertTrue(trial.recipient_name_in_evidence(
            name, [(1, 0, len(recipient_correction))], [{"arrival_sequence": 1, "text": recipient_correction}]))

    def test_pc_callback_requires_digits_from_caller_quote(self):
        self.assertTrue(trial.callback_in_caller_quote("0000000000", "折り返しは０００-０００-００００です。"))
        self.assertFalse(trial.callback_in_caller_quote("0000000000", "折り返しをお願いします。"))
        self.assertFalse(trial.callback_in_caller_quote("0000000000", "０００-０００-０００１です。"))
        self.assertFalse(trial.callback_in_caller_quote("not-a-number", "not-a-number"))


    def test_fixed_closing_rejects_stale_duplicate_and_cancelled_replies(self):
        from local_caller import LocalCaller
        caller = LocalCaller.__new__(LocalCaller)
        caller.external_lock = threading.RLock()
        caller.source, caller.external_attached = "external-pcm", True
        caller.external_gated, caller.external_failed, caller.fixed_closing = False, False, None
        caller.phone_closing_ack = False
        token = caller.request_fixed_closing()
        self.assertFalse(caller.fixed_closing_reply(token, "played"))
        self.assertEqual(caller.fixed_closing_message(), {"type": "fixed-closing", "token": token})
        self.assertTrue(caller.fixed_closing_reply(token, "playing"))
        self.assertFalse(caller.fixed_closing_reply(token, "playing"))
        self.assertFalse(caller.fixed_closing_reply("old-token", "played"))
        self.assertTrue(caller.fixed_closing_reply(token, "played"))
        self.assertFalse(caller.fixed_closing_reply(token, "played"))
        caller.cancel_fixed_closing(token)
        self.assertEqual(caller.fixed_closing_state(token), "interrupted")
        self.assertFalse(caller.fixed_closing_reply(token, "played"))
        self.assertFalse(caller.clear_fixed_closing(token))
        self.assertEqual(caller.fixed_closing_message(), {"type": "fixed-closing-cancel", "token": token})
        self.assertTrue(caller.clear_fixed_closing(token))
        next_token = caller.request_fixed_closing()
        self.assertNotEqual(next_token, token)
        self.assertFalse(caller.fixed_closing_reply(token, "played"))


    def test_bound_stop_target_when_children_exit(self):
        # Exercise the actual incoming status/action implementations with fake
        # processes and peers; no PBX, call, API, or application history runs.
        from reception_history import ReceptionHistory
        human = SimpleNamespace(status=lambda: {"ready": False, "mode": "synthetic",
                                                 "to_browser": 0, "from_browser": 0, "played_frames": 0},
                                close=lambda: None)
        compiler = SimpleNamespace(wait=lambda timeout: 0)
        with patch.object(app.subprocess, "Popen", return_value=compiler):
            console = trial.IncomingConsole(self.history_directory.parent,
                human_factory=lambda: human, history_store=ReceptionHistory(self.history_directory))
        pbx, bridge = Mock(), Mock()
        pbx.poll.return_value = bridge.poll.return_value = None
        peer = SimpleNamespace(packets=0, input_dropped=0, input_cleared=0, input_highwater=0,
                               input_max_wait_ms=0, pre_address_dropped_bytes=0, error=None,
                               output_dropped=lambda: 0, active=True, ai=SimpleNamespace(state="active"))
        endpoint = {"owner": "ai", "connection_generation": console.generation}
        console.endpoint = endpoint
        console.call = {"endpoint": endpoint, "call_record_id": console.call_record_id,
                        "asterisk": pbx, "bridge": bridge, "ai": peer,
                        "mock_transport": "websocket", "scenario": "tone", "control_port": 0}
        console.state = "mock-ai"
        with patch.object(console, "read_reception", side_effect=OSError("fixture relay")):
            alive = console.status()
            self.assertEqual((alive["asterisk"], alive["rust"], alive["target_attached"]), (True, True, True))
            binding = alive["binding"]
            pbx.poll.return_value = bridge.poll.return_value = 1
            dead = console.status()
            self.assertEqual((dead["asterisk"], dead["rust"], dead["target_attached"]), (False, False, True))
            self.assertEqual(dead["binding"], binding)
            with patch.object(console, "request_finish") as finish:
                for stale in ({**binding, "call_record_id": "wrong"},
                              {**binding, "connection_generation": binding["connection_generation"] + 1},
                              {**binding, "owner": "human"}):
                    with self.assertRaises(ValueError):
                        console.action({"action": "stop", **stale}, browser=True)
                    self.assertFalse(console.cancel.is_set())
                console.action({"action": "stop", **binding}, browser=True)
                self.assertTrue(console.cancel.is_set())
                finish.assert_called_once_with("test-stop", "console-stop")
            console.cancel.clear()
            # A stop remains reachable while another action is pending.
            console.action_lock.acquire()
            try:
                with patch.object(console, "request_finish") as pending_finish:
                    console.action({"action": "stop", **binding}, browser=True)
                    self.assertTrue(console.cancel.is_set())
                    pending_finish.assert_not_called()
            finally:
                console.action_lock.release()
            console.cancel.clear()
            # Stop can arrive after action validation, before dispatch. Do not
            # let the pending action erase a stop accepted for this same call.
            validated, stop_accepted = threading.Event(), threading.Event()
            failures = []
            original_lock = console.lock
            handoff_thread = None
            class ValidationBoundaryLock:
                def __init__(self):
                    self.depth = threading.local()
                def __enter__(self):
                    original_lock.acquire()
                    self.depth.value = getattr(self.depth, "value", 0) + 1
                    return self
                def __exit__(self, *_):
                    self.depth.value -= 1
                    original_lock.release()
                    if self.depth.value == 0 and threading.current_thread() is handoff_thread:
                        validated.set()
                        if not stop_accepted.wait(3):
                            raise RuntimeError("fixture stop did not reach validated action")
            def handoff_action():
                try:
                    console.action({"action": "handoff", **binding}, browser=True)
                except BaseException as error:
                    failures.append(type(error).__name__)
            with patch.object(console, "lock", ValidationBoundaryLock()), \
                    patch.object(console, "handover") as handover, \
                    patch.object(console, "request_finish") as concurrent_finish:
                handoff_thread = threading.Thread(target=handoff_action)
                handoff_thread.start()
                try:
                    self.assertTrue(validated.wait(3), "handoff validation boundary not reached")
                    console.action({"action": "stop", **binding}, browser=True)
                    self.assertTrue(console.cancel.is_set())
                finally:
                    stop_accepted.set()
                    handoff_thread.join(3)
                self.assertFalse(handoff_thread.is_alive())
                self.assertEqual(failures, [])
                self.assertTrue(console.cancel.is_set(), "pending action erased accepted stop")
                handover.assert_not_called()
                concurrent_finish.assert_called_once_with("test-stop", "console-cancel")
            # A stop at action-lock release must be handled either by the
            # finishing action or by the stop itself, never left without an owner.
            for browser_stop in (True, False):
                with self.subTest(stop_at_release_browser=browser_stop):
                    console.cancel.clear()
                    releasing, stop_coordinated = threading.Event(), threading.Event()
                    failures = []
                    class ReleaseBoundaryLock:
                        def __init__(self):
                            self.raw = threading.Lock()
                        def acquire(self, blocking=True):
                            return self.raw.acquire(blocking=blocking)
                        def release(self):
                            if threading.current_thread() is handoff_thread:
                                releasing.set()
                                if not stop_coordinated.wait(3):
                                    raise RuntimeError("fixture stop did not reach action release")
                            self.raw.release()
                    def stop_at_release():
                        try:
                            if not releasing.wait(3):
                                raise RuntimeError("fixture action did not reach release")
                            # If release holds the console lock, stop must wait
                            # for that atomic handoff. Otherwise accept stop now,
                            # while the action lock is still unavailable.
                            if original_lock.acquire(blocking=False):
                                original_lock.release()
                            else:
                                stop_coordinated.set()
                            console.action({"action": "stop", **binding}, browser=browser_stop)
                        except BaseException as error:
                            failures.append(type(error).__name__)
                        finally:
                            stop_coordinated.set()
                    with patch.object(console, "action_lock", ReleaseBoundaryLock()), \
                            patch.object(console, "handover") as handover, \
                            patch.object(console, "request_finish") as release_finish:
                        handoff_thread = threading.Thread(target=handoff_action)
                        stop_thread = threading.Thread(target=stop_at_release)
                        stop_thread.start()
                        handoff_thread.start()
                        handoff_thread.join(5)
                        stop_thread.join(5)
                        self.assertFalse(handoff_thread.is_alive())
                        self.assertFalse(stop_thread.is_alive())
                        self.assertEqual(failures, [])
                        self.assertTrue(console.cancel.is_set())
                        handover.assert_called_once_with()
                        self.assertEqual(release_finish.call_count, 1)
                        self.assertIn(release_finish.call_args.args,
                                      [("test-stop", "console-stop"), ("test-stop", "console-cancel")])
            # A new explicit mock start still clears a prior terminal stop.
            mock = object.__new__(app.Console)
            mock.lock, mock.action_lock = threading.RLock(), threading.Lock()
            mock.cancel, mock.call, mock.state = threading.Event(), None, "ended"
            mock.cancel.set()
            mock.start_call = Mock()
            mock.action({"action": "start", "scenario": "tone"})
            self.assertFalse(mock.cancel.is_set())
            mock.start_call.assert_called_once_with("tone")
            # A rejected duplicate start is not a new call and cannot reset
            # the stop already accepted for the attached mock call.
            mock.call, mock.state = object(), "mock-ai"
            mock.cancel.set()
            mock.start_call.reset_mock()
            mock.request_finish = Mock()
            mock.action({"action": "start", "scenario": "tone"})
            self.assertTrue(mock.cancel.is_set())
            mock.start_call.assert_not_called()
            mock.request_finish.assert_called_once_with("test-stop", "console-cancel")
            console.cancel.clear()
            # Even live processes do not resurrect a detached call.
            pbx.poll.return_value = bridge.poll.return_value = None
            with console.lock:
                console.call = None
            detached = console.status()
            self.assertEqual((detached["asterisk"], detached["rust"], detached["target_attached"]), (False, False, False))
            with self.assertRaises(ValueError):
                console.action({"action": "stop", **binding}, browser=True)
            self.assertFalse(console.cancel.is_set())
            with console.lock:
                console.endpoint = None
            self.assertFalse(console.status()["target_attached"])

    def _bound_stop_handoff_fixture(self):
        # Real console and binding, with only fictional media and history.
        from reception_history import ReceptionHistory
        human = SimpleNamespace(close=lambda: None)
        compiler = SimpleNamespace(wait=lambda timeout: 0)
        with patch.object(app.subprocess, "Popen", return_value=compiler):
            console = trial.IncomingConsole(self.history_directory.parent,
                human_factory=lambda: human, history_store=ReceptionHistory(self.history_directory))
        adapter = SimpleNamespace(_pending_lock=threading.RLock(), _pending_reception={}, delegations={},
                                  _retry_pending_reception=Mock(), clear_transcripts=Mock(),
                                  reception_audit=[], reception_diagnostics=[], send=Mock())
        observation = {"input_speech_epoch": 0, "output_voice_epoch": 0, "output_sequence": 1,
                       "timeline": [("assistant", 1, "受付を承りました。お電話ありがとうございました。")],
                       "active": True, "last_input_speech": 0, "last_output_send": time.monotonic() - 2,
                       "delivery": {"kind": "fixture"}}
        peer = SimpleNamespace(ai=adapter, lock=threading.RLock(), active=True,
                               completion_observation=lambda: observation,
                               text_output_context=lambda *_: {"output_first": 1, "output_last": 1})
        endpoint = {"owner": "ai", "connection_generation": console.generation,
                    "ended": False, "media_lost": False}
        call = {"ai": peer, "endpoint": endpoint, "call_record_id": console.call_record_id, "control_port": 1}
        console.call, console.endpoint, console.state = call, endpoint, "mock-ai"
        console.resources = {"ai": peer, "bridge": None}
        binding = {"call_record_id": console.call_record_id,
                   "connection_generation": console.generation, "owner": "ai"}
        return console, call, peer, binding

    def test_stop_during_no_response_handoff(self):
        console, call, peer, binding = self._bound_stop_handoff_fixture()
        entered, resume = threading.Event(), threading.Event()
        errors, targets = [], []

        class PausedPending:
            def __enter__(self):
                entered.set()
                if not resume.wait(3):
                    raise RuntimeError("fixture stop did not reach worker")
            def __exit__(self, *_):
                return False

        peer.ai._pending_lock = PausedPending()
        def finish(reason, source):
            with console.lock:
                targets.append(console.call)
                console.call = None
        def worker():
            try:
                console._no_response_worker(call)
            except BaseException as error:
                errors.append(type(error).__name__)
        with patch.object(console, "request_finish", side_effect=finish) as requested:
            thread = threading.Thread(target=worker)
            thread.start()
            try:
                self.assertTrue(entered.wait(3), "worker did not acquire the action lock")
                for stale in ({**binding, "connection_generation": binding["connection_generation"] + 1},
                              {**binding, "owner": "human"}):
                    with self.assertRaises(ValueError):
                        console.action({"action": "stop", **stale}, browser=True)
                self.assertFalse(console.cancel.is_set())
                console.action({"action": "stop", **binding}, browser=True)
                self.assertTrue(console.cancel.is_set())
                with console.lock:
                    self.assertTrue(console.browser_target_attached())
                requested.assert_not_called()
            finally:
                resume.set()
                thread.join(3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            requested.assert_called_once_with("test-stop", "console-cancel")
            self.assertEqual(targets, [call])
            self.assertFalse(console.action_lock.locked())
            with self.assertRaises(ValueError):
                console.action({"action": "stop", **binding}, browser=True)

    def test_stop_at_other_action_lock_releases(self):
        # Exercise the real callers at their action-lock release boundary.
        for caller in ("clear-transcript", "clear-failure", "reception-invalidated"):
            with self.subTest(caller=caller):
                console, call, peer, binding = self._bound_stop_handoff_fixture()
                reached, proceed = threading.Event(), threading.Event()
                errors, targets = [], []
                worker = None

                class ReleaseBoundary:
                    def __init__(self):
                        self.raw = threading.Lock()
                    def acquire(self, blocking=True):
                        return self.raw.acquire(blocking=blocking)
                    def release(self):
                        if threading.current_thread() is worker:
                            reached.set()
                            if not proceed.wait(3):
                                raise RuntimeError("fixture stop did not reach release")
                        self.raw.release()
                    def __enter__(self):
                        self.acquire()
                        return self
                    def __exit__(self, *_):
                        self.release()

                console.action_lock = ReleaseBoundary()
                def finish(reason, source):
                    with console.lock:
                        targets.append(console.call)
                        console.call = None
                def run_caller():
                    try:
                        if caller.startswith("clear-"):
                            console.clear_transcript(binding)
                        else:
                            console._finish_reception_worker()
                    except BaseException as error:
                        errors.append(type(error).__name__)
                def stop():
                    try:
                        if console.lock.acquire(blocking=False):
                            console.lock.release()
                        else:
                            proceed.set()
                        console.action({"action": "stop", **binding}, browser=True)
                    except BaseException as error:
                        errors.append(type(error).__name__)
                    finally:
                        proceed.set()

                if caller == "reception-invalidated":
                    fields = {"name": "fictional"}
                    console.reception_snapshot = {"fields": fields}
                    console.history_save = "saved"
                    console.reception_finish_request = {"serial": 1, "call": call,
                                                       "fields": dict(fields), "transcript_count": 0}
                if caller == "clear-failure":
                    peer.ai._retry_pending_reception.side_effect = OSError("fictional failure")
                def invalidate():
                    console.history_save = "failed"
                with patch.object(console, "request_finish", side_effect=finish) as requested, \
                     patch.object(console, "poll_events", side_effect=invalidate), \
                     patch.object(console, "reception_ready", return_value=True), \
                     patch.object(trial.lab, "send_control", return_value="output:sent"):
                    worker = threading.Thread(target=run_caller)
                    stopper = threading.Thread(target=stop)
                    worker.start()
                    try:
                        self.assertTrue(reached.wait(3), "caller did not reach action lock release")
                        stopper.start()
                    finally:
                        if stopper.ident is not None:
                            stopper.join(4)
                        proceed.set()
                        worker.join(4)
                    self.assertFalse(worker.is_alive() or stopper.is_alive())
                    self.assertEqual(errors, ["ValueError"] if caller == "clear-failure" else [])
                    self.assertTrue(console.cancel.is_set())
                    self.assertEqual(requested.call_count, 1)
                    self.assertIn(requested.call_args.args,
                                  [("test-stop", "console-stop"), ("test-stop", "console-cancel")])
                    self.assertEqual(targets, [call])
                    self.assertFalse(console.action_lock.raw.locked())
                    if caller == "clear-transcript":
                        peer.ai.clear_transcripts.assert_called_once_with()
                    elif caller == "clear-failure":
                        peer.ai.clear_transcripts.assert_not_called()
                    else:
                        self.assertEqual(console.reception_closing, "interrupted")

    def test_history_fixture_isolation_fail_closed(self):
        from contextlib import nullcontext
        from urllib.error import HTTPError
        from urllib.request import urlopen
        import check_foolproof_ui as browser_fixture
        from reception_history import ReceptionHistory

        root = self.history_directory.parent
        sentinel = ReceptionHistory(root / "fictional-default")
        private_record = {"call_record_id": str(uuid.uuid4()), "observed_at": "fictional-default",
                          "source": "mock", "end_reason": "local-end", "end_status": "ended",
                          "snapshot": "unavailable", "fields": None}
        sentinel.save(private_record)
        sentinel_path = sentinel.directory / sentinel.DATA
        original = sentinel_path.read_bytes()
        with patch.object(ReceptionHistory, "DEFAULT_DIRECTORY", sentinel.directory):
            history = browser_fixture.fixture_history(root / "fictional-public")
            self.assertEqual(history.read(), [])
            public_record = {**private_record, "call_record_id": str(uuid.uuid4()), "observed_at": "fictional-public"}
            history.save(public_record)
            port = lab.reserve_port(socket.SOCK_STREAM)
            with app._serve_console(SimpleNamespace(status=lambda: {}), port, history_store=history) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with urlopen(f"http://127.0.0.1:{port}/reception-history", timeout=3) as response:
                        self.assertEqual(json.load(response)["records"], [public_record])
                    with patch.object(history, "read", side_effect=OSError("fictional read failure")):
                        with self.assertRaises(HTTPError) as failed:
                            urlopen(f"http://127.0.0.1:{port}/reception-history", timeout=3)
                        self.assertEqual(failed.exception.code, 503)
                        self.assertEqual(json.load(failed.exception), {"error": "history-unavailable"})
                        failed.exception.close()
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

            for failure in (OSError("fictional initialization failure"), None, sentinel):
                options = {"side_effect": failure} if isinstance(failure, Exception) else {"return_value": failure}
                with self.subTest(initialization=type(failure).__name__):
                    with patch.object(browser_fixture, "ReceptionHistory", **options), patch.object(trial, "main") as entry:
                        with self.assertRaises((OSError, RuntimeError)):
                            self.execute([], lambda *_: None)
                        entry.assert_not_called()
                    run = root / ("browser-failure-" + uuid.uuid4().hex)
                    run.mkdir(mode=0o700)
                    with patch.object(browser_fixture, "require_firefox_fixture"), patch.object(browser_fixture, "fixture_directory", return_value=nullcontext((run, {"retain": False}))):
                        with patch.object(browser_fixture, "ReceptionHistory", **options), patch.object(app, "run_server") as host:
                            with self.assertRaises((OSError, RuntimeError)):
                                with browser_fixture.fixture():
                                    self.fail("a failed fixture must not start")
                            host.assert_not_called()
            with patch.object(ReceptionHistory, "read", side_effect=PermissionError("fictional read failure")), patch.object(trial, "main") as entry:
                with self.assertRaises(PermissionError):
                    self.execute([], lambda *_: None)
                entry.assert_not_called()
            with patch.object(trial, "main") as entry:
                with self.assertRaises(ValueError):
                    self.execute([], lambda *_: None, history_store=None)
                entry.assert_not_called()
            uninitialized = IncomingAcceptanceTests("runTest")
            with patch.object(tempfile, "TemporaryDirectory", side_effect=OSError("fictional temporary failure")):
                with self.assertRaises(OSError):
                    uninitialized.setUp()
            uninitialized.doCleanups()
            self.assertEqual(sentinel_path.read_bytes(), original)
            self.assertEqual(sentinel.read(), [private_record])

    def test_synthetic_dialogue_zero_silence(self):
        """Only complete PCM silence may stop extending the quiet wait."""
        import hashlib
        import synthetic_dialogue_trial as dialogue

        binding = {"call_record_id": "silence-fixture", "connection_generation": 1}
        voice = struct.pack("<32h", *([7000] * 32)) + bytes(256)
        status = {"binding": {**binding, "owner": "ai"}, "state": "mock-ai",
                  "transcript": {**binding, "fragments": [{**binding, "arrival_sequence": 1,
                                 "speaker": "assistant", "received_after_gate": False,
                                 "text": "\u3054\u7528\u4ef6\u3092\u304a\u805e\u304b\u305b\u304f\u3060\u3055\u3044\u3002"}]}}
        for case in ("silence", "quiet-sample", "unmatched", "old-audio"):
            with self.subTest(case=case):
                now = [100.0]
                question = ("assistant", 1, "fixture", {}, now[0])
                voiced = ("audio", 1, {}, True)
                events = [voiced, question] if case == "old-audio" else [question, voiced]
                anchor = bytes([1]) * 64 if case == "unmatched" else voice[:64]
                source = SimpleNamespace(dialogue_audio_observation=lambda: {
                    "timeline": events, "anchors": [(1, 100.0, hashlib.sha256(anchor).digest())]})
                media = dialogue.DialogueMedia("http://127.0.0.1:1", binding, [bytes(320)], lambda: source)

                class PCMStream:
                    def __init__(self): self.frames = 0
                    def __enter__(self): return self
                    def __exit__(self, *_): return False
                    def send(self, _): pass
                    def recv(self, timeout):
                        if self.frames == 0:
                            self.frames += 1
                            return json.dumps({"type": "ready", "rate": 8000, "frame_samples": 160,
                                               "server_monotonic": now[0]})
                        self.frames += 1
                        now[0] += .02
                        if self.frames == 62:
                            media.stop.set()
                        pcm = voice if self.frames == 2 else bytes(320)
                        if case == "quiet-sample" and self.frames == 62:
                            pcm = b"\x01\x00" + bytes(318)
                        return struct.pack("!d", now[0]) + pcm

                with patch.object(dialogue.time, "monotonic", side_effect=lambda: now[0]), \
                        patch.object(dialogue, "connect", return_value=PCMStream()):
                    control = dialogue.Dialogue(binding, media, timeout=5)
                    control.observe(status)
                    media.run()
                    media.stop.clear()
                    self.assertIsNone(media.error)
                    self.assertEqual(media.output_frames, 61)
                    self.assertEqual(media.question_audio(1), case in ("silence", "quiet-sample"))
                    control.observe(status)
                    self.assertTrue(control.question_text_seen)
                    self.assertEqual(media.playing, case == "silence")
                    if case == "silence":
                        self.assertEqual(media.pending.get_nowait(), 0)
                        self.assertTrue(control.question_audio_seen)
                    else:
                        self.assertTrue(media.pending.empty())

    def test_synthetic_audio_observation_diagnostics(self):
        """Distinguish absent candidates from observed, nonmatching local PCM."""
        import hashlib
        import synthetic_dialogue_trial as dialogue

        now = time.monotonic()
        events = [("assistant", 1, "fixture", {}, now)]
        anchors = []
        peer = SimpleNamespace(dialogue_audio_observation=lambda: {"timeline": events, "anchors": anchors})
        media = dialogue.DialogueMedia("http://127.0.0.1:1", {}, [], lambda: peer)
        self.assertFalse(media.question_audio(1))
        self.assertEqual(media.question_audio_probe["state"], "no-post-text-voiced")
        self.assertFalse(media.question_audio_probe["source_candidate_observed"])

        events.append(("audio", 1, {}, True))
        self.assertFalse(media.question_audio(1))
        self.assertEqual(media.question_audio_probe["state"], "source-anchor-unavailable")
        voiced = struct.pack("<32h", *([7000] * 32))
        anchors.append((1, now + .1, hashlib.sha256(voiced).digest()))
        self.assertFalse(media.question_audio(1))
        self.assertEqual(media.question_audio_probe["state"], "caller-pcm-unavailable")
        self.assertTrue(media.question_audio_probe["source_candidate_observed"])

        media.output_history.append((now + .2, bytes(320)))
        self.assertFalse(media.question_audio(1))
        self.assertEqual(media.question_audio_probe["state"], "pcm-not-matched")
        self.assertTrue(media.question_audio_probe["eligible_caller_pcm_observed"])
        receipt = {}
        controller = SimpleNamespace(assistant_text_seen=False, question_text_seen=False,
                                     question_audio_seen=False, question_sequence=1)
        dialogue.observe_dialogue_progress(receipt, controller, media)
        self.assertEqual(receipt["question_audio_probe"]["state"], "pcm-not-matched")
        self.assertEqual(receipt["question_audio_probe_scope"], "current-question")
        self.assertEqual(set(receipt["question_audio_probe"]),
                         {"state", "source_candidate_observed", "eligible_caller_pcm_observed",
                          "matched_observed"})

        media.output_history.append((now + .3, voiced + bytes(256)))
        self.assertTrue(media.question_audio(1))
        self.assertEqual(media.question_audio_probe["state"], "matched")
        self.assertTrue(media.question_audio_probe["matched_observed"])
        controller.question_sequence = 2
        dialogue.observe_dialogue_progress(receipt, controller, media)
        self.assertEqual(receipt["question_audio_probe_scope"], "earlier-or-unconfirmed")
        events.append(("assistant", 2, "next fixture", {}, now + .4))
        self.assertFalse(media.question_audio(2))
        self.assertEqual(media.question_audio_probe["state"], "no-post-text-voiced")
        self.assertFalse(media.question_audio_probe["source_candidate_observed"])
        self.assertFalse(media.question_audio_probe["matched_observed"])
        dialogue.observe_dialogue_progress(receipt, controller, media)
        self.assertEqual(receipt["question_audio_probe_scope"], "current-question")

    def test_synthetic_dialogue_stage_observation(self):
        """Keep same-call progress even when a synthetic turn is interrupted."""
        import synthetic_dialogue_trial as dialogue

        binding = {"call_record_id": "fixture-call", "connection_generation": 7, "owner": "ai"}
        fragment = {**binding, "arrival_sequence": 1, "speaker": "assistant",
                    "received_after_gate": False, "text": "ご用件をお聞かせください。"}
        status = {"binding": binding, "state": "mock-ai",
                  "transcript": {**binding, "fragments": [fragment]}}
        media = SimpleNamespace(playing=False, completed=0, error=None, last_output=0.0,
                                question_audio=Mock(side_effect=[False, True]),
                                play=Mock(side_effect=dialogue.ProbeError("synthetic-stop")))
        now = [100.0]
        with patch.object(dialogue.time, "monotonic", side_effect=lambda: now[0]):
            controller = dialogue.Dialogue(binding, media, timeout=30)
            foreign = {**status, "binding": {**binding, "connection_generation": 8}}
            controller.observe(foreign)
            self.assertFalse(controller.assistant_text_seen)
            now[0] = 101.0
            controller.observe(status)
            self.assertTrue(controller.assistant_text_seen)
            self.assertTrue(controller.question_text_seen)
            self.assertFalse(controller.question_audio_seen)
            now[0] = 103.0
            controller.observe(status)
            self.assertFalse(controller.question_audio_seen)
            before = {"assistant_text": "unconfirmed", "question_text": "unconfirmed",
                      "live_output_audio": "unconfirmed", "synthetic_speech_frames_sent": 0}
            dialogue.observe_dialogue_progress(before, controller, None)
            self.assertEqual((before["assistant_text"], before["question_text"], before["live_output_audio"]),
                             ("observed", "observed", "unconfirmed"))
            now[0] = 104.0
            with self.assertRaisesRegex(dialogue.ProbeError, "synthetic-stop"):
                controller.observe(status)
            self.assertTrue(controller.question_audio_seen)

        class InterruptedSocket:
            def __init__(self):
                self.first = True
                self.frames = 0

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def send(self, payload):
                if isinstance(payload, bytes):
                    self.frames += 1
                    if self.frames == 3:
                        raise OSError("synthetic interrupted send")

            def recv(self, timeout):
                if self.first:
                    self.first = False
                    return json.dumps({"type": "ready", "rate": 8000, "frame_samples": 160,
                                       "server_monotonic": time.monotonic()})
                raise TimeoutError()

        clip = b"\x01\x00" * 160 * 3
        partial = dialogue.DialogueMedia("http://127.0.0.1:1", binding, [clip], lambda: None)
        partial.play(0)
        with patch.object(dialogue, "connect", return_value=InterruptedSocket()):
            partial.run()
        self.assertEqual(partial.error, "media-unconfirmed")
        self.assertEqual((partial.speech_frames_sent, partial.completed), (2, 0))
        receipt = {"assistant_text": "unconfirmed", "question_text": "unconfirmed",
                   "live_output_audio": "unconfirmed", "synthetic_speech_frames_sent": 0}
        dialogue.observe_dialogue_progress(receipt, controller, partial)
        self.assertEqual((receipt["assistant_text"], receipt["question_text"], receipt["live_output_audio"]),
                         ("observed", "observed", "observed"))
        self.assertEqual(receipt["synthetic_speech_frames_sent"], 2)
        self.assertFalse(dialogue.succeeded(receipt, nonbilling=True))

    def test_synthetic_dialogue_controller(self):
        import api_budget
        for combined_recap in (False, True):
            with self.subTest(combined_recap=combined_recap), \
                    patch.object(api_budget, "external_price_status", return_value="valid"):
                self._check_synthetic_dialogue_controller(combined_recap)

    def _check_synthetic_dialogue_controller(self, combined_recap):
        """Real public setup/Local/Rust/PCM with a strictly nonbilling Live peer."""
        from reception_history import ReceptionHistory, TranscriptArchive
        import synthetic_dialogue_trial as dialogue
        from voice_ai import encode_ulaw, decode_ulaw

        clips = dialogue.load_turns()
        live = app.LoopbackLiveServer()
        live.engine.inputs = deque(maxlen=4000)
        live.engine.produce = lambda: live.engine.stop.wait(90)
        commands, attempts, media_instances, controllers, result, event_checks, frames, used_settings = [], [], [], [], [], [], [], []
        original_send = live.engine.send
        def capture(message):
            commands.append(json.loads(message))
            original_send(message)
        live.engine.send = capture
        def connector(**options):
            attempts.append(options["api_key"] == "synthetic-key")
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            return ai
        real_run = live_trial.run
        def capture_run(args, **options):
            used_settings.append((args.model, args.voice, args.backend_model, args.max_elapsed,
                                  args.max_usage_seconds, args.incoming_caller_source,
                                  args.incoming_browser_audio, args.incoming_external_consent,
                                  args.incoming_private_proxy, args.allow_backend_charges))
            return real_run(args, **options)
        real_media = dialogue.DialogueMedia
        allow_bound_observer = threading.Event()
        if combined_recap:
            allow_bound_observer.set()
        class TrackedMedia(real_media):
            def __init__(self, *args):
                super().__init__(*args)
                bound_peer = self.bound_peer
                # Model a scheduled-late caller observer without delaying its
                # media socket: the real peer can speak and deliver PCM first.
                self.bound_peer = lambda: bound_peer() if allow_bound_observer.is_set() else None
                media_instances.append(self)
        real_controller = dialogue.Dialogue
        class TrackedDialogue(real_controller):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                controllers.append(self)
            def observe(self, status):
                if not event_checks and (status.get("transcript") or {}).get("fragments"):
                    stale = dict(status)
                    stale["binding"] = {**status["binding"], "connection_generation":
                                        status["binding"]["connection_generation"] + 1}
                    previous = self.sequence
                    super().observe(stale)
                    assert self.sequence == previous
                    event_checks.append("foreign-generation-ignored")
                super().observe(status)
                if event_checks and not self.terminal:
                    previous = self.sequence
                    super().observe(status)
                    assert self.sequence == previous
        real_connect = dialogue.connect
        class TracedSocket:
            def __init__(self, connection):
                self.connection = connection
            def __enter__(self):
                self.socket = self.connection.__enter__()
                return self
            def __exit__(self, *args):
                return self.connection.__exit__(*args)
            def send(self, data):
                if isinstance(data, bytes):
                    frames.append((time.monotonic(), data))
                return self.socket.send(data)
            def recv(self, *args, **kwargs):
                return self.socket.recv(*args, **kwargs)
        def traced_connect(url, **kwargs):
            connection = real_connect(url, **kwargs)
            return TracedSocket(connection) if url.endswith("/external-caller") else connection

        port = lab.reserve_port(socket.SOCK_STREAM)
        # Private history rejects group-writable ancestors. Keep this fixture
        # under the existing owner-only dialogue workspace instead of changing
        # the permissions of the shared runs directory.
        root = dialogue.WORK / "runs"
        with tempfile.TemporaryDirectory(prefix="synthetic-dialogue-", dir=root) as temp:
            history = ReceptionHistory(Path(temp) / "history")
            store = SimpleNamespace(exists=lambda: True, load=lambda: "synthetic-key", close=lambda: None)
            budget = SimpleNamespace(external_snapshot=lambda: {"allowed": False, "reason": "fixture"})
            mock = app.Console(Path(temp))
            try:
                with app.run_server(mock, port, setup_connector=connector, setup_key_store=store,
                                    setup_history_store=history) as server:
                    server.setup.budget_ledger = budget
                    if combined_recap:
                        server.setup.synthetic_authorization = dialogue.SyntheticAuthorization(clips)
                    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                    server_thread.start()
                    try:
                        with patch.object(dialogue, "DialogueMedia", TrackedMedia), \
                                patch.object(dialogue, "Dialogue", TrackedDialogue), \
                                patch.object(dialogue, "connect", traced_connect), \
                                patch.object(live_trial, "run", side_effect=capture_run):
                            runner = threading.Thread(target=lambda: result.append(dialogue.dialogue(
                                port, clips, history, server_setup=server.setup, test=True,
                                additional=combined_recap, timeout=18)), daemon=True)
                            runner.start()
                            lab.wait_for(lambda: server.setup.current is not None and
                                         getattr(server.setup.current, "call", None) is not None and media_instances,
                                         20, "dialogue call not admitted")
                            console = server.setup.current
                            peer = console.call["ai"]
                            lab.wait_for(lambda: console.media()["greeting_done"] == "true", 5,
                                         "fixture greeting not finished")
                            lab.wait_for(lambda: media_instances[0].ready.is_set(), 5, "bound media not ready")
                            if combined_recap:
                                lab.wait_for(lambda: peer.dialogue_output_anchors, 5, "bound media observation not ready")
                            def emit(event):
                                live.engine.emit(event)
                            def say(text, speaker, audio=True):
                                emit({"type": "session.input_transcript.delta" if speaker == "caller"
                                      else "session.output_transcript.delta", "delta": text,
                                      "start_ms": 1, "end_ms": 2})
                                if speaker == "assistant" and audio:
                                    emit({"type": "session.output_audio.delta",
                                          "delta": base64.b64encode(b"\x80" * 320).decode()})
                            def response(event):
                                emit({"type": "response.event", "delegation_id": "dialogue-fixture", "event": event})
                            def propose(ident, field, operation, value, revision, evidence, question="", context_version="refresh"):
                                if context_version == "refresh":
                                    context_version = None
                                    if operation in {"confirm", "review"}:
                                        peek = propose(ident + "-context", field, "review", "", revision,
                                                       evidence, context_version=None)
                                        context_version = peek["context"]["version"]
                                args = dict(field=field, operation=operation, value=value, revision=revision,
                                            evidence=evidence, question=question, context_version=context_version)
                                response({"type": "response.output_item.done", "item": {"type": "function_call",
                                    "call_id": ident, "name": "record_reception_update",
                                    "arguments": json.dumps(args, ensure_ascii=False)}})
                                def found():
                                    return next((json.loads(item["item"]["output"]) for item in commands
                                                 if item.get("item", {}).get("call_id") == ident), None)
                                lab.wait_for(lambda: found() is not None, 5, "fixture tool response missing")
                                return found()
                            emit({"type": "session.delegation.created",
                                  "delegation": {"id": "dialogue-fixture", "target": "responses"}})
                            response({"type": "response.created", "response": {"id": "dialogue-response"}})
                            say("ご用件をお聞かせください。", "assistant")
                            lab.wait_for(lambda: any(event[0] == "assistant" for event in peer.completion_observation()["timeline"]),
                                         3, "first assistant text not observed")
                            first_sequence = next(event[1] for event in reversed(peer.completion_observation()["timeline"])
                                                  if event[0] == "assistant")
                            if not combined_recap:
                                lab.wait_for(lambda: any(event[0] == "audio" and event[3]
                                                         for event in peer.completion_observation()["timeline"]),
                                             3, "early voiced source PCM not observed")
                                lab.wait_for(lambda: any(any(frame) for _, frame in
                                                         tuple(media_instances[0].output_history)),
                                             3, "early caller PCM not observed")
                                self.assertTrue(peer.dialogue_output_anchors,
                                                "early output observation was not armed for this call")
                                allow_bound_observer.set()
                            try:
                                lab.wait_for(lambda: media_instances[0].question_audio(first_sequence), 3,
                                             "first question PCM not matched")
                            except AssertionError:
                                anchors = peer.dialogue_audio_observation()["anchors"]
                                self.fail("first question PCM not matched: source_anchors=%d caller_frames=%d" %
                                          (len(anchors), media_instances[0].output_frames))
                            try:
                                lab.wait_for(lambda: media_instances[0].completed >= 1, 15, "first turn missing")
                            except AssertionError:
                                events = peer.completion_observation()["timeline"]
                                assistant = [event for event in events if event[0] == "assistant"]
                                anchors = peer.dialogue_audio_observation()["anchors"]
                                self.fail("first turn missing: assistant_deltas=%d source_anchors=%d caller_frames=%d matching=%s" %
                                          (len(assistant), len(anchors), media_instances[0].output_frames,
                                           bool(assistant and media_instances[0].question_audio(assistant[-1][1]))))
                            intro = "架空のあおきです。展示会の機材搬入について相談したいです。"
                            say(intro, "caller")
                            self.assertEqual(propose("name", "name", "set", "アオキ", 0, "あおきです")["status"], "applied")
                            self.assertEqual(propose("purpose", "purpose", "set", "展示会の機材搬入について相談", 0,
                                                     "展示会の機材搬入について相談")["status"], "applied")
                            name_question = "ありがとうございます。アオキ様、お名前は『アオキ』でよろしいでしょうか？"
                            # An earlier non-silent output is not the audio of
                            # this newer text-only question.
                            say(name_question, "assistant", audio=False)
                            lab.wait_for(lambda: controllers and name_question in controllers[0].text,
                                         3, "new text-only question not observed")
                            time.sleep(1.3)
                            self.assertEqual(media_instances[0].completed, 1)
                            self.assertFalse(media_instances[0].playing)
                            emit({"type": "session.output_audio.delta",
                                  "delta": base64.b64encode(b"\x80" * 320).decode()})
                            lab.wait_for(lambda: media_instances[0].completed >= 2, 12, "name confirmation missing")
                            answer = "はい、その内容で合っています。お願いします。"
                            say(answer, "caller")
                            self.assertEqual(propose("name-confirm", "name", "confirm", "アオキ", 1,
                                                      answer, name_question)["status"], "applied")
                            say("折り返し先のお電話番号を教えていただいてもよろしいですか？", "assistant")
                            lab.wait_for(lambda: media_instances[0].completed >= 3, 20, "callback turn missing")
                            number = "05000000000"
                            say("折り返し先は架空の番号です。05000000000です。", "caller")
                            callback_reply = propose("callback", "callback", "set", number, 0, number)
                            self.assertEqual(callback_reply["status"], "applied")
                            purpose_question = ("ご用件は展示会の機材搬入について相談、折り返し先は05000000000ということですね。"
                                                if combined_recap else
                                                "ご用件は展示会の機材搬入について相談でよろしいですか？")
                            say(purpose_question, "assistant")
                            lab.wait_for(lambda: media_instances[0].completed >= 4, 15, "confirmation turn missing")
                            purpose_answer = "ええ、用件はそれで間違いありません。お願いします。"
                            number_answer = "そうです、番号もその通りです。ありがとうございます。"
                            if combined_recap:
                                # Do not invent a two-field ASR reply when the
                                # actual caller only sent the purpose clip.
                                # Require both complete clips on the public
                                # caller wire; the shared waveform assertions
                                # below also check the real PCMU/Live route.
                                self.assertTrue(clips[3] + clips[4] in b"".join(frame[8:] for _, frame in frames),
                                                "combined recap omitted number affirmation PCM")
                                purpose_answer += number_answer
                            say(purpose_answer, "caller")
                            stale = propose("purpose-stale-context", "purpose", "confirm",
                                            "展示会の機材搬入について相談", 1, purpose_answer, purpose_question,
                                            context_version=callback_reply["context"]["version"])
                            self.assertEqual((stale["status"], stale["result"]), ("rejected", "error:context"))
                            self.assertEqual(stale["fields"]["purpose"], "確認待ち: 展示会の機材搬入について相談")
                            self.assertEqual(history.read(), [])
                            reply = propose("purpose-confirm", "purpose", "confirm", "展示会の機材搬入について相談",
                                            1, purpose_answer, purpose_question)
                            self.assertEqual(reply["status"], "applied", reply)
                            number_question = purpose_question
                            if combined_recap:
                                number_answer = purpose_answer
                            else:
                                number_question = "折り返し先は05000000000でよろしいですか？"
                                say(number_question, "assistant")
                                lab.wait_for(lambda: media_instances[0].completed >= 5, 15, "number confirmation missing")
                                say(number_answer, "caller")
                            reply = propose("callback-confirm", "callback", "confirm", number, 1, number_answer, number_question)
                            self.assertEqual(reply["status"], "applied", reply)
                            self.assertFalse(reply["reception_complete"])
                            reviewed = propose("final-review", "callback", "review", "", 1, number_answer)
                            self.assertEqual((reviewed["reception_complete"], reviewed["history_save"]), (True, "saved"))
                            lab.wait_for(lambda: any(item["type"] == "session.commentary.append" and
                                                     str(item.get("event_id", "")).startswith("reception")
                                                     for item in commands), 5, "ending announcement not requested")
                            say("受付を承りました。お電話ありがとうございました。", "assistant")
                            runner.join(35)
                            self.assertFalse(runner.is_alive())
                        self.assertEqual(attempts, [True])
                        self.assertEqual(used_settings, [("gpt-live-1", "harema", "gpt-6-luna", 300, 420,
                                                         "external-pcm", True, True, False, True)])
                        self.assertEqual(event_checks, ["foreign-generation-ignored"])
                        self.assertEqual(len(result), 1)
                        self.assertTrue(dialogue.succeeded(result[0], nonbilling=True), result[0])
                        self.assertFalse(dialogue.succeeded(result[0]), "nonbilling fixture is not a paid ledger receipt")
                        self.assertEqual(result[0]["reception"], "saved-and-reloaded")
                        self.assertEqual(result[0]["transcript"], "saved-and-reloaded")
                        self.assertEqual(result[0]["reception_save"], "saved")
                        self.assertEqual(result[0]["transcript_save"], "saved")
                        self.assertEqual(result[0]["call_end"], "confirmed")
                        self.assertEqual((result[0]["assistant_text"], result[0]["question_text"],
                                          result[0]["live_output_audio"]), ("observed", "observed", "observed"))
                        self.assertGreater(result[0]["synthetic_speech_frames_sent"], 0)
                        saved = history.read()
                        self.assertEqual(len(saved), 1)
                        self.assertEqual(saved[0]["end_status"], "ended")
                        transcript = TranscriptArchive.read(history.directory, saved[0]["call_record_id"])
                        self.assertEqual(transcript["status"], "saved")
                        self.assertTrue(transcript["fragments"])
                        self.assertEqual(media_instances[0].sent_types,
                                         [0, 2, 1, "recap"] if combined_recap else [0, 2, 1, 3, 4])
                        self.assertEqual(saved[0]["fields"]["name"]["value"], "アオキ")
                        self.assertEqual(result[0]["name_spelling_from_audio"], "not-established")
                        self.assertEqual(saved[0]["confirmations"]["callback"]["output_state"], "llm-semantic")
                        self.assertGreater(media_instances[0].output_frames, 0)
                        self.assertGreater(len(frames), 1000)
                        self.assertTrue(all(len(frame) == 328 for _, frame in frames))
                        self.assertGreater(sum(frame[8:] == bytes(320) for _, frame in frames), 20)
                        self.assertTrue(all(abs(struct.unpack("!d", frame[:8])[0] - stamp) < .5
                                            for stamp, frame in frames))
                        span = frames[-1][0] - frames[0][0]
                        self.assertGreaterEqual(span, .019 * (len(frames) - 1) - .1)
                        self.assertLess(max(b[0] - a[0] for a, b in zip(frames, frames[1:])), .5)
                        frame_count = len(frames)
                        time.sleep(.1)
                        self.assertEqual(len(frames), frame_count)
                        # Match actual PCM after the existing PCMU conversion,
                        # not the loopback's fabricated transcript or tool reply.
                        observed = b"".join(pcm for _, pcm in live.engine.inputs)
                        for clip in clips:
                            converted = decode_ulaw(encode_ulaw(clip))
                            anchors = [converted[i:i + 640] for i in range(0, len(converted) - 640, 320)
                                       if any(converted[i:i + 640])]
                            self.assertTrue(any(anchor in observed for anchor in anchors), "synthetic audio not forwarded")
                    finally:
                        server.shutdown()
                        server_thread.join(5)
            finally:
                mock.close()
                live.close()

    def test_synthetic_additional_authorization(self):
        from datetime import datetime, timezone
        import api_setup
        import api_budget
        import synthetic_dialogue_trial as dialogue

        for second, expected in ((58, "valid"), (59, "price_expired")):
            with patch.object(api_budget, "_now", return_value=datetime(2026, 11, 16, 14, 59, second,
                                                                       tzinfo=timezone.utc)):
                self.assertEqual(api_budget.external_price_status(), expected)
        with patch.object(api_budget, "EXTERNAL_PRICE_EXPIRES_AT", "2026-11-17T14:59:59Z"):
            self.assertEqual(api_budget.external_price_status(), "price_unknown")
        clips = dialogue.load_turns()
        store = SimpleNamespace(exists=lambda: True, load=lambda: "synthetic-key", close=lambda: None)
        with tempfile.TemporaryDirectory(prefix="synthetic-budget-", dir=lab.PRIVATE / "runs") as temp:
            root = Path(temp)

            def prior(name, *, marker=True, finished=True, marker_bytes=b"reserved-v1"):
                directory = root / name
                base = api_budget.BudgetLedger(directory)
                ident = base.begin("gpt-live-1", "gpt-6-luna")
                if finished:
                    base.finish(ident, {"connection_attempts": 1, "finalization": "unconfirmed",
                                        "usage_seconds": 55, "backend_usage": []})
                if marker:
                    path = directory / "external-self-confirmation-v1"
                    path.write_bytes(marker_bytes)
                    path.chmod(0o600)
                return base

            def prepared(base):
                auth = dialogue.SyntheticAuthorization(clips)
                ledger = dialogue.SyntheticAdditionalLedger(base.directory, auth)
                mock = SimpleNamespace(call=None, state="idle", action_lock=threading.Lock())
                setup = api_setup.TrialSetup(mock, key_store=store, budget_ledger=ledger)
                setup.synthetic_authorization = auth
                setup.prepare("owner", dialogue.config(external=True))
                nonce, args = setup.preparation_nonce, setup.prepared[0]
                auth.arm(setup, "owner", nonce)
                return setup, auth, ledger, nonce, args

            with patch.object(api_budget, "external_price_status", return_value="valid"):
                flags = SimpleNamespace(execute=True, confirm_synthetic=True, confirm_live_responses=True,
                                        confirm_external_budget=True, confirm_additional_synthetic=False)
                with self.assertRaisesRegex(dialogue.ProbeError, "explicit-consent-required"):
                    dialogue.guard_live(flags)
                base = prior("success")
                old_marker = (base.directory / "external-self-confirmation-v1").read_bytes()
                original = json.loads((base.directory / "ledger.json").read_text())
                ordinary = api_setup.TrialSetup(
                    SimpleNamespace(call=None, state="idle", action_lock=threading.Lock()),
                    key_store=store, budget_ledger=base)
                ordinary.prepare("ordinary-ui-owner", dialogue.config(external=True))
                self.assertEqual(ordinary.snapshot(owner="ordinary-ui-owner")["budget"]["reason"], "already_used")
                with self.assertRaisesRegex(ValueError, "budget"):
                    ordinary.start("ordinary-ui-owner", nonce=ordinary.preparation_nonce)
                # The same public setup endpoint used by the ordinary UI must
                # still reject the old marker; never contact the user's 8765.
                port = lab.reserve_port(socket.SOCK_STREAM)
                mock = app.Console(root)
                try:
                    with app.run_server(mock, port, setup_key_store=store) as server:
                        server.setup.budget_ledger = base
                        worker = threading.Thread(target=server.serve_forever, daemon=True)
                        worker.start()
                        origin = f"http://127.0.0.1:{port}"
                        try:
                            with dialogue.connect(origin.replace("http:", "ws:") + "/setup",
                                                  origin=origin, proxy=None) as ws:
                                ui = dialogue.Setup(ws)
                                reply = ui.request("prepare", dialogue.config(external=True))
                                self.assertTrue(reply["ok"])
                                self.assertEqual(reply["budget"]["reason"], "already_used")
                                ws.send(json.dumps({"action": "start", "token": ui.token,
                                                    "nonce": reply["preparation_nonce"]}))
                                self.assertFalse(json.loads(ws.recv(timeout=3))["ok"])
                                self.assertFalse((base.directory / dialogue.ADDITIONAL_MARKER).exists())
                        finally:
                            server.shutdown()
                            worker.join(5)
                finally:
                    mock.close()
                setup, auth, ledger, nonce, args = prepared(base)
                self.assertEqual(base.external_snapshot()["reason"], "already_used")
                self.assertTrue(ledger.external_snapshot()["allowed"])
                with self.assertRaises(ValueError):
                    ledger.admit_external(args)  # No in-process setup authorization.
                self.assertFalse((base.directory / dialogue.ADDITIONAL_MARKER).exists())
                auth.begin_start(setup, "owner", nonce, args)
                ident, limit = ledger.admit_external(args)
                self.assertEqual(limit, api_budget.EXTERNAL_RESPONSE_STOP)
                self.assertEqual((base.directory / "external-self-confirmation-v1").read_bytes(), old_marker)
                pending = json.loads((base.directory / "ledger.json").read_text())
                self.assertEqual(pending["attempts"][:len(original["attempts"])], original["attempts"])
                for key, value in original["times"].items():
                    self.assertEqual(pending["times"][key], value)
                for key in set(original) - {"attempts", "times"}:
                    self.assertEqual(pending[key], original[key])
                self.assertEqual(pending["attempts"][-1]["status"], "pending")
                ledger.finish(ident, {"connection_attempts": 0, "finalization": "not-started",
                                      "backend_usage": []})
                self.assertEqual(base.external_snapshot()["reason"], "already_used")
                self.assertEqual(ledger.external_snapshot()["reason"], "already_used")
                with self.assertRaises(ValueError):
                    ledger.admit_external(args)

                base = prior("controller-start")
                setup, auth, ledger, nonce, args = prepared(base)
                for owner, candidate in (("other-owner", nonce), ("owner", "wrong")):
                    with self.assertRaises(ValueError):
                        setup.start(owner, nonce=candidate)
                self.assertFalse((base.directory / dialogue.ADDITIONAL_MARKER).exists())
                result = {"reason": "incoming-timeout", "connection_attempts": 0,
                          "finalization": "not-started", "usage_seconds": None, "backend_usage": []}
                with patch.object(api_setup.live_trial, "run", return_value=result) as runner:
                    setup.start("owner", nonce=nonce)
                    setup.thread.join(5)
                    self.assertFalse(setup.thread.is_alive())
                    runner.assert_called_once()
                    self.assertIs(runner.call_args.args[0], args)
                self.assertTrue(setup.result["budget_recorded"])
                self.assertEqual(ledger.external_snapshot()["reason"], "already_used")
                self.assertEqual(base.external_snapshot()["reason"], "already_used")

                base = prior("controller-failure")
                setup, auth, ledger, nonce, args = prepared(base)
                with patch.object(api_setup.live_trial, "run", side_effect=RuntimeError("fixture failure")) as runner:
                    setup.start("owner", nonce=nonce)
                    setup.thread.join(5)
                    self.assertFalse(setup.thread.is_alive())
                    runner.assert_called_once()
                self.assertEqual(setup.result["reason"], "error")
                self.assertEqual(ledger.external_snapshot()["reason"], "already_used")

                for name, options, reason in (
                        ("missing-marker", {"marker": False}, "prior_unavailable"),
                        ("partial-old", {"marker_bytes": b"reserved"}, "prior_unavailable"),
                        ("pending", {"finished": False}, "pending")):
                    with self.subTest(name=name):
                        base = prior(name, **options)
                        _, _, ledger, _, _ = prepared(base)
                        self.assertEqual(ledger.external_snapshot()["reason"], reason)
                        self.assertFalse((base.directory / dialogue.ADDITIONAL_MARKER).exists())

                empty = api_budget.BudgetLedger(root / "empty")
                empty._locked(True, lambda directory, data, active: empty._write(directory, data))
                path = empty.directory / "external-self-confirmation-v1"
                path.write_bytes(b"reserved-v1")
                path.chmod(0o600)
                _, _, ledger, _, _ = prepared(empty)
                self.assertEqual(ledger.external_snapshot()["reason"], "prior_unavailable")
                missing = api_budget.BudgetLedger(root / "missing")
                _, _, ledger, _, _ = prepared(missing)
                self.assertEqual(ledger.external_snapshot()["reason"], "unavailable")
                self.assertFalse(missing.directory.exists())
                base = prior("untimed-prior")
                ledger_path = base.directory / "ledger.json"
                prior_data = json.loads(ledger_path.read_text())
                prior_data["times"].pop(prior_data["attempts"][-1]["id"])
                ledger_path.write_text(json.dumps(prior_data))
                _, _, ledger, _, _ = prepared(base)
                self.assertEqual(ledger.external_snapshot()["reason"], "prior_unavailable")
                base = prior("incomplete-prior")
                (base.directory / "ledger.json").write_text("{")
                _, _, ledger, _, _ = prepared(base)
                self.assertEqual(ledger.external_snapshot()["reason"], "unavailable")

                base = prior("conditions")
                setup, auth, ledger, nonce, args = prepared(base)
                with patch.object(api_budget, "external_price_status", return_value="price_expired"):
                    self.assertEqual(ledger.external_snapshot()["reason"], "price_expired")
                    auth.begin_start(setup, "owner", nonce, args)
                    with self.assertRaises(ValueError):
                        ledger.admit_external(args)
                with patch.object(api_budget, "_runtime_fingerprint", return_value="changed"):
                    self.assertEqual(ledger.external_snapshot()["reason"], "runtime_changed")
                args.voice = "other"
                with self.assertRaises(ValueError):
                    ledger.admit_external(args)
                self.assertFalse((base.directory / dialogue.ADDITIONAL_MARKER).exists())
                args.voice = "harema"
                args.incoming_private_proxy = True
                with self.assertRaises(ValueError):
                    ledger.admit_external(args)
                self.assertFalse((base.directory / dialogue.ADDITIONAL_MARKER).exists())

                base = prior("partial-new")
                setup, auth, ledger, nonce, args = prepared(base)
                before = (base.directory / "ledger.json").read_bytes()
                auth.begin_start(setup, "owner", nonce, args)
                real_write = os.write
                calls = []
                def partial(fd, payload):
                    calls.append(True)
                    if len(calls) == 1:
                        return real_write(fd, payload[:3])
                    raise OSError("fixture partial write")
                with patch.object(dialogue.os, "write", side_effect=partial):
                    with self.assertRaises(OSError):
                        ledger.admit_external(args)
                self.assertEqual((base.directory / "ledger.json").read_bytes(), before)
                self.assertTrue((base.directory / dialogue.ADDITIONAL_MARKER).exists())
                self.assertEqual(ledger.external_snapshot()["reason"], "already_used")
                with self.assertRaises(ValueError):
                    ledger.admit_external(args)

                base = prior("failure-after-reservation")
                setup, auth, ledger, nonce, args = prepared(base)
                auth.begin_start(setup, "owner", nonce, args)
                with patch.object(ledger, "_begin_locked", side_effect=OSError("fixture failure")):
                    with self.assertRaises(OSError):
                        ledger.admit_external(args)
                self.assertEqual(ledger.external_snapshot()["reason"], "already_used")
                with self.assertRaises(ValueError):
                    ledger.admit_external(args)

                base = prior("concurrent")
                candidates = [prepared(base), prepared(base)]
                for setup, auth, _, nonce, args in candidates:
                    auth.begin_start(setup, "owner", nonce, args)
                barrier, winners, errors = threading.Barrier(2), [], []
                def compete(candidate):
                    _, _, ledger, _, args = candidate
                    barrier.wait()
                    try:
                        winners.append(ledger.admit_external(args))
                    except ValueError:
                        errors.append(True)
                workers = [threading.Thread(target=compete, args=(candidate,)) for candidate in candidates]
                for worker in workers: worker.start()
                for worker in workers: worker.join(5)
                self.assertTrue(all(not worker.is_alive() for worker in workers))
                self.assertEqual((len(winners), len(errors)), (1, 1))
                self.assertTrue((base.directory / dialogue.ADDITIONAL_MARKER).exists())

    def test_synthetic_additional_caller_binding(self):
        import api_setup
        import api_budget
        import synthetic_dialogue_trial as dialogue
        from local_caller import LocalCaller
        from websockets.sync.client import connect
        from websockets.exceptions import ConnectionClosed

        clips = dialogue.load_turns()
        store = SimpleNamespace(exists=lambda: True, load=lambda: "synthetic-key", close=lambda: None)
        budget = SimpleNamespace(external_snapshot=lambda: {"allowed": True, "reason": "fixture"})
        binding = {"call_record_id": str(uuid.uuid4()), "connection_generation": 7}
        # Exercise two actual setup sockets, not just two owner strings.
        with tempfile.TemporaryDirectory(prefix="synthetic-binding-", dir=lab.PRIVATE / "runs") as temp, \
                patch.object(api_budget, "external_price_status", return_value="valid"):
            mock = app.Console(Path(temp))
            port = lab.reserve_port(socket.SOCK_STREAM)
            try:
                with app.run_server(mock, port, setup_key_store=store) as server:
                    setup = server.setup
                    setup.budget_ledger = budget
                    auth = dialogue.SyntheticAuthorization(clips)
                    setup.synthetic_authorization = auth
                    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                    server_thread.start()
                    origin = f"http://127.0.0.1:{port}"
                    try:
                        with connect(origin.replace("http:", "ws:") + "/setup", origin=origin, proxy=None) as owned:
                            runner = dialogue.Setup(owned)
                            prepared = runner.request("prepare", dialogue.config(external=True))
                            self.assertTrue(prepared["ok"])
                            nonce = prepared["preparation_nonce"]
                            auth.arm(setup, runner.token, nonce)
                            with connect(origin.replace("http:", "ws:") + "/setup", origin=origin, proxy=None) as other:
                                rival = dialogue.Setup(other)
                                rival.ws.send(json.dumps({"action": "start", "token": rival.token, "nonce": nonce}))
                                self.assertFalse(json.loads(rival.ws.recv(timeout=3))["ok"])
                                self.assertFalse(rival.request("delete-key")["ok"])
                            self.assertEqual(setup.phase, "prepared")
                            self.assertEqual(auth.state, "armed")
                        lab.wait_for(lambda: setup.phase == "idle", 3, "setup disconnect did not revoke grant")
                        self.assertEqual(auth.state, "invalid")
                    finally:
                        server.shutdown()
                        server_thread.join(5)
            finally:
                mock.close()
        with tempfile.TemporaryDirectory(prefix="synthetic-binding-", dir=lab.PRIVATE / "runs") as temp, \
                patch.object(api_budget, "external_price_status", return_value="valid"):
            mock = app.Console(Path(temp))
            port = lab.reserve_port(socket.SOCK_STREAM)
            caller = None
            try:
                with app.run_server(mock, port, setup_key_store=store) as server:
                    setup = server.setup
                    setup.budget_ledger = budget
                    auth = dialogue.SyntheticAuthorization(clips)
                    setup.synthetic_authorization = auth
                    setup.prepare("runner-owner", dialogue.config(external=True))
                    nonce, args = setup.preparation_nonce, setup.prepared[0]
                    for owner, candidate in (("other-owner", nonce), ("runner-owner", "wrong-nonce")):
                        with self.assertRaises(ValueError):
                            auth.arm(setup, owner, candidate)
                    auth.arm(setup, "runner-owner", nonce)
                    with self.assertRaisesRegex(ValueError, "owned preparation"):
                        setup.start("other-owner", nonce=nonce)
                    for owner, candidate in (("other-owner", nonce), ("runner-owner", "wrong-nonce")):
                        with self.assertRaises(ValueError):
                            auth.begin_start(setup, owner, candidate, args)
                    auth.begin_start(setup, "runner-owner", nonce, args)
                    auth.activate(setup)
                    owner_state = ["pending"]
                    target = SimpleNamespace(lock=threading.RLock(), call_record_id=binding["call_record_id"],
                                             generation=7, call={}, state="greeting", closed=False,
                                             cancel=threading.Event())
                    target.browser_binding_current = lambda value: (
                        value.get("call_record_id") == target.call_record_id and
                        value.get("connection_generation") == target.generation and not target.closed)
                    target.browser_owner = lambda: owner_state[0]
                    target.status = lambda: {"binding": binding}
                    target.action = Mock()
                    caller = LocalCaller(target, source="external-pcm")
                    target.local_caller = caller
                    setup.current, setup.phase, setup.browser_audio = target, "running", True
                    setup.prepared, setup.owner, setup.preparation_nonce = None, None, None
                    setup.stop_event = threading.Event()
                    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                    server_thread.start()
                    origin = f"http://127.0.0.1:{port}"
                    hello = {"type": "external-pcm", "clock": "browser-v1", **binding}
                    try:
                        with connect(origin.replace("http:", "ws:") + "/control",
                                     origin=origin, proxy=None) as control:
                            self.assertEqual(json.loads(control.recv(timeout=3))["type"], "status")
                            control.send(json.dumps({"action": "proxy-send", "text": "not audio"}))
                            self.assertFalse(json.loads(control.recv(timeout=3))["ok"])
                            target.action.assert_not_called()
                        with connect(origin.replace("http:", "ws:") + "/audio",
                                     origin=origin, proxy=None) as audio:
                            with self.assertRaises(ConnectionClosed):
                                audio.recv(timeout=3)
                        # Another client knows the public call/generation but not the capability.
                        for wrong in (hello, {**hello, "synthetic_capability": "wrong"},
                                      {**hello, "synthetic_capability": auth.media_token,
                                       "connection_generation": 8}):
                            with connect(origin.replace("http:", "ws:") + "/external-caller",
                                         origin=origin, proxy=None) as socket_client:
                                socket_client.send(json.dumps(wrong))
                                with self.assertRaises(ConnectionClosed):
                                    socket_client.recv(timeout=3)
                            self.assertFalse(caller.external_used)
                        with connect(origin.replace("http:", "ws:") + "/external-caller",
                                     origin=origin, proxy=None) as socket_client:
                            socket_client.send(json.dumps({**hello, "synthetic_capability": auth.media_token}))
                            self.assertEqual(json.loads(socket_client.recv(timeout=3))["type"], "ready")
                            socket_client.send(json.dumps({"type": "duplex-ready"}))
                            socket_client.send(struct.pack("!d", time.monotonic()) + bytes(320))
                            lab.wait_for(lambda: caller.external_ready.is_set(), 3, "fixture media not ready")
                            with connect(origin.replace("http:", "ws:") + "/external-caller",
                                         origin=origin, proxy=None) as other:
                                other.send(json.dumps({**hello, "synthetic_capability": auth.media_token}))
                                with self.assertRaises(ConnectionClosed):
                                    other.recv(timeout=3)
                            # Only full fixture sequences and silence, never arbitrary PCM.
                            socket_client.send(struct.pack("!d", time.monotonic()) + b"\x01" * 320)
                            with self.assertRaises(ConnectionClosed):
                                socket_client.recv(timeout=3)
                        self.assertTrue(caller.external_failed)
                        with setup.lock:
                            setup.synthetic_owner = "different-owner"
                            with self.assertRaises(ValueError):
                                auth.current(setup, target, caller, hello)
                            setup.synthetic_owner = auth.owner
                            owner_state[0] = "human"
                            with self.assertRaises(ValueError):
                                auth.current(setup, target, caller, hello)
                        owner_state[0] = "ai"
                        setup.disconnected("runner-owner")
                        self.assertTrue(setup.stop_event.is_set())
                        self.assertTrue(caller.external_gated)
                        with self.assertRaises(ValueError):
                            auth.current(setup, target, caller, hello)
                    finally:
                        server.shutdown()
                        server_thread.join(5)
            finally:
                if caller is not None:
                    caller.close()
                mock.close()

    def test_synthetic_dialogue_guard_and_history(self):
        """Expired/absent consent cannot read a key; stale events cannot send."""
        import api_setup
        import synthetic_dialogue_trial as dialogue
        from private_store import PrivateKeyStore
        with patch.dict(os.environ):
            os.environ.pop("DENWAMATE_REQUIRE_PRIOR_BUDGET", None)
            with patch.object(dialogue.api_budget, "DEFAULT_DIRECTORY", dialogue.PRIVATE / "budget-private"):
                self.assertTrue(dialogue.original_stores()[1].require_prior)
        with patch.object(dialogue.api_budget, "DEFAULT_DIRECTORY", dialogue.PRIVATE / "budget-private"), \
                patch.dict(os.environ, {"DENWAMATE_REQUIRE_PRIOR_BUDGET": "0"}):
            original_key, original_ledger = dialogue.original_stores()
            self.assertEqual(original_key.directory, dialogue.PRIVATE / "application-private")
            self.assertEqual(original_ledger.directory, dialogue.PRIVATE / "budget-private")
            self.assertTrue(original_ledger.require_prior)
            self.assertNotEqual(dialogue.HISTORY, original_key.directory)
            self.assertNotEqual(dialogue.HISTORY, original_ledger.directory)
        # This CLI must reject missing prior history before hosting setup or
        # reading even a synthetic key, without creating a replacement ledger.
        with tempfile.TemporaryDirectory(prefix="dialogue-prior-", dir=dialogue.WORK) as root:
            private = Path(root)
            for existing_directory in (False, True):
                with self.subTest(prior_directory_exists=existing_directory):
                    budget_directory = private / "budget-private"
                    if existing_directory:
                        budget_directory.mkdir(mode=0o700)
                    argv = ["synthetic_dialogue_trial.py", "--execute", "--confirm-synthetic",
                            "--confirm-live-responses", "--confirm-external-budget", "--confirm-additional-synthetic"]
                    with patch.object(dialogue, "PRIVATE", private), \
                            patch.object(dialogue.api_budget, "DEFAULT_DIRECTORY", budget_directory), \
                            patch.object(dialogue.api_budget, "external_price_status", return_value="valid"), \
                            patch.dict(os.environ, {"DENWAMATE_PRIVATE": str(private), "DENWAMATE_REQUIRE_PRIOR_BUDGET": "0"}), \
                            patch.object(sys, "argv", argv), patch.object(dialogue, "connect") as connect_spy, \
                            patch.object(app, "run_server") as server_spy, \
                            patch.object(PrivateKeyStore, "load") as key_spy, redirect_stdout(io.StringIO()):
                        self.assertEqual(dialogue.main(), 1)
                        connect_spy.assert_not_called()
                        server_spy.assert_not_called()
                        key_spy.assert_not_called()
                    self.assertFalse((budget_directory / "ledger.json").exists())
                    self.assertFalse((budget_directory / "external-self-confirmation-v1").exists())
        key_store = SimpleNamespace(exists=lambda: True, load=Mock(return_value="synthetic-key"), close=lambda: None)
        setup = api_setup.TrialSetup(Mock(), key_store=key_store)
        with patch.object(dialogue.api_budget, "external_price_status", return_value="price_expired"):
            with self.assertRaisesRegex(ValueError, "external confirmation"):
                setup.prepare("owner", dialogue.config(external=True))
            self.assertEqual(setup.phase, "idle")
            key_store.load.assert_not_called()
            argv = ["synthetic_dialogue_trial.py", "--execute", "--confirm-synthetic",
                    "--confirm-live-responses", "--confirm-external-budget", "--confirm-additional-synthetic"]
            with patch.object(sys, "argv", argv), patch.object(dialogue, "connect") as connect_spy, \
                    patch.object(PrivateKeyStore, "load") as original_key_spy, \
                    patch.object(dialogue, "load_turns") as fixture_spy, redirect_stdout(io.StringIO()):
                self.assertEqual(dialogue.main(), 1)
                connect_spy.assert_not_called()
                fixture_spy.assert_not_called()
                key_store.load.assert_not_called()
                original_key_spy.assert_not_called()
        with patch.object(sys, "argv", ["synthetic_dialogue_trial.py", "--execute"]), \
                patch.object(dialogue, "connect") as connect_spy, \
                patch.object(PrivateKeyStore, "load") as original_key_spy, redirect_stdout(io.StringIO()):
            self.assertEqual(dialogue.main(), 1)
            connect_spy.assert_not_called()
            original_key_spy.assert_not_called()

        captured = api_setup.TrialSetup(Mock(), connector=lambda **_: None, key_store=key_store)
        supplied = dialogue.config(external=False)
        captured.prepare("fixture-owner", supplied)
        args = captured.prepared[0]
        supplied.update(elapsed=7, usage=8, model="changed", source="phone-free", browser_audio=False)
        self.assertEqual((args.model, args.voice, args.backend_model, args.max_elapsed, args.max_usage_seconds),
                         ("gpt-live-1", "harema", "gpt-6-luna", 300, 420))
        self.assertEqual((args.incoming_caller_source, args.incoming_external_consent,
                          args.incoming_browser_audio, args.incoming_conversation_timed,
                          args.incoming_private_proxy, dialogue.api_budget.OUTPUT_TOKENS),
                         ("external-pcm", True, True, True, False, 1024))
        captured.cancel("fixture-owner")

        binding = {"call_record_id": str(uuid.uuid4()), "connection_generation": 7}
        other = {"call_record_id": str(uuid.uuid4()), "connection_generation": 7}
        caller = SimpleNamespace(source="external-pcm", external_lock=threading.RLock(),
                                 external_ready=threading.Event(), external_used=False, external_gated=False)
        current = SimpleNamespace(call_record_id=binding["call_record_id"], generation=7,
                                  lock=threading.RLock(), local_caller=caller, resources={}, call=None,
                                  _synthetic_dialogue_observation=False)
        owner_setup = SimpleNamespace(lock=threading.RLock(), current=current)
        for wrong_binding in (other, {**binding, "connection_generation": 6}):
            with self.assertRaisesRegex(dialogue.ProbeError, "observation-unavailable"):
                dialogue.arm_dialogue_observation(owner_setup, wrong_binding)
            self.assertFalse(current._synthetic_dialogue_observation)
        caller.external_ready.set()
        with self.assertRaisesRegex(dialogue.ProbeError, "observation-unavailable"):
            dialogue.arm_dialogue_observation(owner_setup, binding)
        self.assertFalse(current._synthetic_dialogue_observation)
        caller.external_ready.clear()
        caller.external_used = True
        with self.assertRaisesRegex(dialogue.ProbeError, "observation-unavailable"):
            dialogue.arm_dialogue_observation(owner_setup, binding)
        self.assertFalse(current._synthetic_dialogue_observation)
        caller.external_used = False
        dialogue.arm_dialogue_observation(owner_setup, binding)
        self.assertTrue(current._synthetic_dialogue_observation)

        ordinary_peer = app.LiveMediaPeer(wait_started=False)
        try:
            self.assertFalse(ordinary_peer.dialogue_output_anchors)
            self.assertIsNone(ordinary_peer._dialogue_receive_ready)
        finally:
            ordinary_peer.close()
        held_peer = app.LiveMediaPeer(wait_started=False, synthetic_dialogue_observation=True)
        try:
            self.assertFalse(held_peer.primary_started.is_set())
            self.assertTrue(held_peer.receiver.is_alive())
        finally:
            held_peer.close()
        self.assertFalse(held_peer.receiver.is_alive())
        with self.assertRaisesRegex(ValueError, "requires deferred startup"):
            app.LiveMediaPeer(synthetic_dialogue_observation=True)
        with patch.object(app.LiveMediaPeer, "DIALOGUE_OBSERVATION_WAIT_SECONDS", .1):
            expired_peer = app.LiveMediaPeer(wait_started=False, synthetic_dialogue_observation=True)
            try:
                lab.wait_for(lambda: not expired_peer.active, 2, "unreleased observation did not time out")
                self.assertEqual(expired_peer.ai.startup_diagnostic.snapshot()["failure"], "timeout")
            finally:
                expired_peer.close()
        early_peer = app.LiveMediaPeer(wait_started=False, live_greeting=True,
                                       synthetic_dialogue_observation=True)
        try:
            early_peer.transport.emit({"type": "session.output_transcript.delta",
                                       "delta": "ご用件をお聞かせください。", "start_ms": 1, "end_ms": 2})
            early_peer.transport.emit({"type": "session.output_audio.delta",
                                       "delta": base64.b64encode(b"\x80" * 320).decode()})
            self.assertFalse(early_peer.primary_started.is_set())
            self.assertEqual(early_peer.dialogue_audio_observation()["timeline"], [])
            early_peer.enable_output_tracking()
            early_peer.release_dialogue_observation()
            lab.wait_for(lambda: any(event[0] == "assistant" for event in
                                     early_peer.dialogue_audio_observation()["timeline"]),
                         3, "queued early transcript not observed after setup")
        finally:
            early_peer.close()

        save_receipt = {"reception_save": "not-observed", "transcript_save": "not-observed"}
        dialogue.observe_saves(save_receipt, {"binding": other, "history_save": "saved",
                                            "transcript_save": "saved"}, binding)
        self.assertEqual(save_receipt, {"reception_save": "not-observed", "transcript_save": "not-observed"})
        dialogue.observe_saves(save_receipt, {"binding": binding, "history_save": "failed",
                                            "transcript_save": "incomplete"}, binding)
        self.assertEqual(save_receipt, {"reception_save": "failed", "transcript_save": "incomplete"})

        # Only the bound generation contributes content-free progress. A
        # transcript fragment alone is not proof of an audible answer.
        fragment = {**binding, "speaker": "caller", "received_after_gate": False, "text": "fixture"}
        observed = {"binding": binding, "transcript": {**binding, "fragments": [fragment]},
                    "delegation_observation": {"availability": "observed",
                        "counts": {"delegation_created": 1, "response_created": 1,
                                   "function_call_completed": 1, "proposal_applied": 1,
                                   "proposal_rejected": 0, "receipt_sent": 1}}}
        progress = {}
        dialogue.observe_progress(progress, {**observed, "binding": other}, binding)
        self.assertEqual(progress, {})
        dialogue.observe_progress(progress, {**observed, "transcript": {**other, "fragments": [fragment]},
                                           "delegation_observation": {"availability": "not_observed"}}, binding)
        self.assertEqual(progress, {})
        dialogue.observe_progress(progress, observed, binding)
        self.assertEqual(progress, {"live_input_recognition": "observed", "managed_delegation": "observed",
                                    "managed_response_created": "observed", "managed_tool_call": "observed",
                                    "managed_tool_applied": "observed", "managed_receipt_sent": "observed"})
        self.assertNotIn("fixture", str(progress))
        self.assertNotIn("live_output_audio", progress)

        visible = io.StringIO()
        def noisy_dialogue():
            print("private-event-fixture")
            return {"started": False}
        with redirect_stdout(visible):
            self.assertEqual(dialogue.quiet_execution(noisy_dialogue), {"started": False})
        self.assertEqual(visible.getvalue(), "")

        # A failed dialogue still requests stop once and waits for its same
        # setup result; channel/PBX shutdown is not reception completion.
        setup_fixture = Mock()
        setup_fixture.request.side_effect = [
            {"phase": "running"}, {"ok": True},
            {"phase": "finished", "result": {"reason": "interrupted", "finalization": "closed",
                 "connection_attempts": 1, "channel_end_confirmed": True, "owned_pbx_stopped": True,
                 "budget_recorded": True}}]
        settled = {"call_end": "unconfirmed", "ledger": "unconfirmed"}
        dialogue.settle_setup(setup_fixture, settled)
        self.assertEqual([call.args[0] for call in setup_fixture.request.call_args_list], ["status", "cancel", "status"])
        self.assertEqual(settled, {"call_end": "unconfirmed", "ledger": "recorded", "stop_requested": True,
                                   "connection_attempts": 1, "channel_end": "confirmed", "owned_pbx": "confirmed",
                                   "stop_reason": "interrupted", "finalization": "closed"})
        setup_fixture.reset_mock()
        setup_fixture.request.side_effect = [{"phase": "running"}, {"ok": False}, {"phase": "running"}]
        with patch.object(dialogue.time, "monotonic", side_effect=[0, 1]):
            unresolved = {}
            dialogue.settle_setup(setup_fixture, unresolved, timeout=1)
        self.assertEqual(unresolved, {"stop_requested": False, "cleanup": "unconfirmed"})

        from reception_history import TranscriptArchive
        record = {"call_record_id": binding["call_record_id"], "end_status": "ended",
                  "fields": {key: {"state": "confirmed", "value": value} for key, value in (
                      ("name", "アオキ"), ("purpose", "展示会の機材搬入について相談"), ("callback", "05000000000"))}}
        archive = {"status": "saved", "fragments": [
            {"speaker": "caller", "connection_generation": 7},
            {"speaker": "assistant", "connection_generation": 7}]}
        history = SimpleNamespace(read=lambda: [record], directory=self.history_directory)
        reloaded = {"reception": "unconfirmed", "transcript": "unconfirmed"}
        with patch.object(TranscriptArchive, "read", return_value=archive):
            dialogue.observe_history(reloaded, history, binding)
        self.assertEqual(reloaded, {"reception": "saved-and-reloaded", "transcript": "saved-and-reloaded"})
        with patch.object(TranscriptArchive, "read", return_value={**archive, "fragments": [
                {"speaker": "caller", "connection_generation": 6},
                {"speaker": "assistant", "connection_generation": 7}]}):
            reloaded["transcript"] = "unconfirmed"
            dialogue.observe_history(reloaded, history, binding)
        self.assertEqual(reloaded["transcript"], "unconfirmed")

        completed_receipt = {"turns_sent": 5, "reception": "saved-and-reloaded",
                             "transcript": "saved-and-reloaded", "call_end": "confirmed",
                             "media_stopped": True, "ledger": "recorded",
                             "reception_save": "saved", "transcript_save": "saved"}
        self.assertTrue(dialogue.succeeded(completed_receipt))
        for field, failed in (("reception_save", "failed"), ("transcript_save", "failed"),
                              ("reception_save", "not-observed"), ("transcript_save", "incomplete")):
            with self.subTest(save=field, state=failed):
                self.assertFalse(dialogue.succeeded({**completed_receipt, field: failed}))
                self.assertFalse(dialogue.succeeded({**completed_receipt, field: failed}, nonbilling=True))

        # Actual bound caller PCM must match a voiced source interval after
        # the relevant text. Silence, old audio and different audio are not
        # proof; an anchor crossing two received frames remains valid.
        import hashlib
        now = time.monotonic()
        source = SimpleNamespace(dialogue_audio_observation=lambda: {"timeline": events, "anchors": anchors})
        audio = dialogue.DialogueMedia("http://127.0.0.1:1", binding, [], lambda: source)
        old = struct.pack("<160h", *([5000] * 160))
        new = struct.pack("<32h", *([7000] * 32))
        events = [("assistant", 1, "old", {}, now - 3),
                  ("audio", 1, {}, True), ("assistant", 2, "new", {}, now - 1)]
        anchors = [(1, now - 2, hashlib.sha256(old[:64]).digest())]
        audio.output_history.append((now - 1.5, old))
        self.assertTrue(audio.question_audio(1))
        self.assertFalse(audio.question_audio(2))
        events.append(("audio", 2, {}, False))
        audio.output_history.append((now - .7, bytes(320)))
        self.assertFalse(audio.question_audio(2))
        events.append(("audio", 3, {}, True))
        anchors.append((3, now - .6, hashlib.sha256(new).digest()))
        audio.output_history.append((now - .5, old))
        self.assertFalse(audio.question_audio(2))
        audio.output_history.append((now - .4, bytes(300) + new[:20]))
        audio.output_history.append((now - .38, new[20:] + bytes(276)))
        self.assertTrue(audio.question_audio(2))
        events = [("audio", 3, {}, True), ("assistant", 2, "new", {}, now - .3)]
        self.assertFalse(audio.question_audio(2), "audio preceding the question is not attributable to it")
        audio.bound_peer = lambda: None
        self.assertFalse(audio.question_audio(2))
        audio.pause_sending()
        self.assertTrue(audio.send_paused.is_set())
        self.assertFalse(audio.stop.is_set())
        audio.stop_sending()
        self.assertTrue(audio.stop.is_set())

        media = SimpleNamespace(error=None, completed=0, playing=False, last_output=0,
                                stop=threading.Event(), sent=[], question_audio=Mock(return_value=False))
        media.stop_sending = media.stop.set
        def play(index):
            media.sent.append(index)
            media.playing = True
        media.play = play
        control = dialogue.Dialogue(binding, media, timeout=2)
        def status(identity, fragments, state="mock-ai", owner="ai"):
            return {"binding": {**identity, "owner": owner}, "state": state,
                    "transcript": {**identity, "fragments": fragments}}
        def part(identity, seq, text):
            return {**identity, "arrival_sequence": seq, "speaker": "assistant",
                    "text": text, "received_after_gate": False}
        greeting = part(binding, 1, "ご用件をお聞かせください。")
        control.observe(status(other, [part(other, 99, "ご用件をお聞かせください。")]))
        old_generation = {**binding, "connection_generation": 6}
        control.observe(status(old_generation, [part(old_generation, 99, "ご用件をお聞かせください。")]))
        self.assertEqual((control.sequence, media.sent), (0, []))
        control.observe(status(binding, [greeting]))
        control.last_text -= 2
        control.observe(status(binding, [greeting, greeting]))
        self.assertEqual(media.sent, [])
        media.last_output = time.monotonic() - 2
        control.observe(status(binding, [greeting]))
        self.assertEqual(media.sent, [])
        media.question_audio.return_value = True
        control.observe(status(binding, [greeting]))
        self.assertEqual(media.sent, [0])
        control.deadline = time.monotonic() - 1
        control.observe(status(binding, [greeting]))
        media.completed, media.playing = 1, False
        control.observe(status(binding, [greeting, greeting]))
        self.assertEqual(media.sent, [0])
        control.observe(status(binding, [greeting, part(other, 2, "折り返し番号を教えてください。")]))
        self.assertEqual(control.sequence, 1)
        control.deadline = time.monotonic() - 1
        with self.assertRaisesRegex(dialogue.ProbeError, "question-timeout"):
            control.observe(status(binding, [greeting]))
        control.deadline = time.monotonic() + 2
        control.observe(status(binding, [greeting], state="ended", owner="none"))
        self.assertTrue(media.stop.is_set())
        self.assertEqual(media.sent, [0])
        self.assertFalse(dialogue.classify("name", "お名前は青木ではなく訂正ですか？"))
        self.assertFalse(dialogue.classify("recap", "展示会の機材搬入、05000000000でよろしいですか？"))
        self.assertTrue(dialogue.classify("name", "お名前は青木でよろしいですか？"))
        self.assertTrue(dialogue.classify("recap", "ご用件は展示会の機材搬入について相談、折り返し先は05000000000ということですね。"))
        self.assertFalse(dialogue.classify("recap", "ご用件は展示会の機材搬入について相談、折り返し先は05000000000、変更ということですね。"))
        self.assertTrue(dialogue.classify("name", "お名前はアオキでよろしいですか？"))
        self.assertTrue(dialogue.classify("recap", "ありがとうございます。ご用件は展示会の機材搬入についてのご相談、折り返し先は05000000000ということですね。"))
        self.assertTrue(dialogue.classify("purpose", "ご用件は展示会の機材搬入について相談でよろしいですか？"))
        self.assertTrue(dialogue.classify("number", "折り返し先は05000000000でよろしいですか？"))
        self.assertTrue(dialogue.classify(1, "折り返し先のお電話番号を教えていただいてもよろしいですか？"))
        self.assertTrue(dialogue.classify(1, "折り返し先の電話番号を伺ってもよろしいでしょうか？"))
        self.assertFalse(dialogue.classify(1, "折り返し先は05000000001でよろしいですか？"))
        self.assertFalse(dialogue.classify(1, "折り返し先の番号は教えられません。"))
        self.assertFalse(dialogue.classify(1, "折り返し先のお電話番号は教えなくてもよろしいですか？"))
        self.assertFalse(dialogue.classify(1, "折り返し先の番号は教えていただかなくてもよろしいですか？"))
        self.assertFalse(dialogue.classify(1, "折り返し先の番号を教えないでください。"))
        self.assertFalse(dialogue.classify("number", "折り返し先は05000000000ではありません。"))
        for name in ("青木", "あおき", "アオキ"):
            self.assertTrue(dialogue.scenario_name_matches(name))
        self.assertFalse(dialogue.scenario_name_matches("青井"))
        for stage, question in (("name", "お名前は青木ではありません。お名前は青木でよろしいですか？"),
                                ("purpose", "ご用件は展示会の機材搬入について相談ではなく契約でよろしいですか？"),
                                ("number", "折り返し先は05000000001でよろしいですか？"),
                                ("number", "折り返し先は05000000000かもしれないということですね。")):
            self.assertFalse(dialogue.classify(stage, question))

        # A next question can first arrive in the snapshot observing clip
        # completion, or while the clip is still playing. Neither may be lost.
        for during_playback in (False, True):
            with self.subTest(next_question_during_playback=during_playback):
                media.completed, media.playing, media.sent = 0, False, []
                media.stop.clear()
                control = dialogue.Dialogue(binding, media, timeout=2)
                control.observe(status(binding, [greeting]))
                control.last_text -= 2
                control.observe(status(binding, [greeting]))
                question = part(binding, 2, "折り返し先のお電話番号を教えてください。")
                if during_playback:
                    control.observe(status(binding, [greeting, question]))
                    self.assertEqual(media.sent, [0])
                media.completed, media.playing = 1, False
                control.observe(status(binding, [greeting, question]))
                control.last_text -= 2
                control.observe(status(binding, [greeting, question]))
                self.assertEqual(media.sent, [0, 1])

        # Drive the same public setup/start-test and external media on the
        # real Local/Rust route for both a missing question and early stop.
        from reception_history import ReceptionHistory
        for case in ("timeout", "text-only", "silent-only", "terminal"):
            with self.subTest(loopback=case):
                live = app.LoopbackLiveServer()
                live.engine.produce = lambda: live.engine.stop.wait(40)
                attempts, instances, outcome = [], [], []
                def connector(**options):
                    attempts.append(options["api_key"] == "synthetic-key")
                    ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
                    ai.transport = BoundedWebSocketTransport(ai.transport)
                    return ai
                base = dialogue.DialogueMedia
                class TrackedMedia(base):
                    def __init__(self, *args):
                        super().__init__(*args)
                        instances.append(self)
                port = lab.reserve_port(socket.SOCK_STREAM)
                with tempfile.TemporaryDirectory(prefix="dialogue-stop-", dir=lab.PRIVATE / "runs") as temp:
                    history = ReceptionHistory(Path(temp) / "history")
                    store = SimpleNamespace(exists=lambda: True, load=lambda: "synthetic-key", close=lambda: None)
                    budget = SimpleNamespace(external_snapshot=lambda: {"allowed": False, "reason": "fixture"})
                    mock = app.Console(Path(temp))
                    try:
                        with app.run_server(mock, port, setup_connector=connector, setup_key_store=store,
                                            setup_history_store=history) as server:
                            server.setup.budget_ledger = budget
                            server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                            server_thread.start()
                            try:
                                with patch.object(dialogue, "DialogueMedia", TrackedMedia):
                                    runner = threading.Thread(target=lambda: outcome.append(dialogue.dialogue(
                                        port, dialogue.load_turns(), history, server_setup=server.setup,
                                        test=True, timeout=2)), daemon=True)
                                    runner.start()
                                    lab.wait_for(lambda: instances and instances[0].ready.is_set() and
                                                 server.setup.current is not None and
                                                 getattr(server.setup.current, "call", None) is not None,
                                                 20, "stop fixture not admitted")
                                    if case == "terminal":
                                        server.setup.cancel("fixture")
                                    elif case in {"text-only", "silent-only"}:
                                        lab.wait_for(lambda: server.setup.current.media()["greeting_done"] == "true",
                                                     5, "fixture greeting not finished")
                                        peer = server.setup.current.call["ai"]
                                        live.engine.emit({"type": "session.output_transcript.delta",
                                                          "delta": "ご用件をお聞かせください。",
                                                          "start_ms": 1, "end_ms": 2})
                                        lab.wait_for(lambda: any(part["text"] == "ご用件をお聞かせください。"
                                                                 for part in peer.ai.transcript_snapshot()),
                                                     2, "text-only question not retained")
                                        if case == "silent-only":
                                            live.engine.emit({"type": "session.output_audio.delta",
                                                              "delta": base64.b64encode(b"\xff" * 320).decode()})
                                            lab.wait_for(lambda: any(not any(frame) for _, frame in tuple(instances[0].output_history)),
                                                         2, "silent PCM not received by caller")
                                    runner.join(30)
                                    self.assertFalse(runner.is_alive())
                                self.assertEqual(attempts, [True])
                                self.assertEqual(len(outcome), 1)
                                self.assertFalse(dialogue.succeeded(outcome[0], nonbilling=True))
                                self.assertEqual(outcome[0]["failure"], "question-timeout" if case != "terminal"
                                                 else "terminal-before-dialogue-complete")
                                if case != "terminal":
                                    self.assertTrue(outcome[0]["stop_requested"])
                                    self.assertEqual(outcome[0]["stop_reason"], "interrupted")
                                    self.assertEqual(outcome[0]["channel_end"], "confirmed")
                                    self.assertEqual(outcome[0]["owned_pbx"], "confirmed")
                                self.assertTrue(instances[0].stop.is_set())
                                self.assertFalse(instances[0].thread.is_alive())
                                self.assertEqual(instances[0].sent_types, [])
                                frame_count = instances[0].input_frames
                                time.sleep(.1)
                                self.assertEqual(instances[0].input_frames, frame_count)
                            finally:
                                server.shutdown()
                                server_thread.join(5)
                    finally:
                        mock.close()
                        live.close()

    def test_external_pcm_public_runner_roundtrip_and_lifecycle(self):
        """Public setup, a private PCM peer, the real Local/Rust path, and stop."""
        from websockets.sync.client import connect
        from websockets.exceptions import ConnectionClosed
        from check_api_setup import settings
        from local_caller import LocalCaller
        from api_setup import TrialSetup

        # Preserve the original prepare mutation on rejection as well as the
        # captured (not subsequently edited UI) per-call source and permission.
        # A synthetic test must never inspect the user's real key or ledger.
        fixture_store = SimpleNamespace(exists=lambda: False, close=lambda: None)
        fixture_budget = SimpleNamespace(snapshot=lambda: {"allowed": False})
        setup_probe = TrialSetup(Mock(), connector=lambda **_: None, key_store=fixture_store)
        setup_probe.budget_ledger = fixture_budget
        unknown = settings(source="not-a-source")
        with self.assertRaises(ValueError): setup_probe.prepare("owner", unknown)
        self.assertNotIn("source", unknown)
        self.assertIn("key", unknown)
        invalid = settings(source="phone-free", live_consent=False)
        with self.assertRaises(ValueError): setup_probe.prepare("owner", invalid)
        self.assertNotIn("key", invalid)
        legacy_extra = settings(source="phone-free", external_audio_consent=False)
        with self.assertRaises(ValueError): setup_probe.prepare("owner", legacy_extra)
        self.assertIn("source", legacy_extra)
        self.assertIn("key", legacy_extra)
        self.assertEqual(setup_probe.snapshot()["phase"], "idle")
        # Capture is a prepared per-call choice, not a later mutable UI value.
        import api_setup
        private_dir = SimpleNamespace(st_mode=0o40700, st_uid=os.getuid())
        with patch.object(api_setup.os, "stat", return_value=private_dir) as stat_capture:
            self.assertTrue(api_setup.valid_live_capture_directory(api_setup.LIVE_CAPTURE_DIRECTORY))
            stat_capture.assert_called_once_with(api_setup.LIVE_CAPTURE_DIRECTORY, follow_symlinks=False)
            self.assertFalse(api_setup.valid_live_capture_directory(
                "/home/user/_temp/DenwaMate/runs/dots-live-trial10-livevoice-20261112"))
            private_dir.st_mode = 0o40755
            self.assertFalse(api_setup.valid_live_capture_directory(api_setup.LIVE_CAPTURE_DIRECTORY))
            private_dir.st_mode = 0o120700
            self.assertFalse(api_setup.valid_live_capture_directory(api_setup.LIVE_CAPTURE_DIRECTORY))
        capture_setup = TrialSetup(Mock(), connector=lambda **_: None, key_store=fixture_store,
                                   audio=SimpleNamespace(phase="idle", snapshot=lambda: {"phase": "idle"}))
        capture_setup.budget_ledger = fixture_budget
        capture_config = settings(source="external-pcm", external_audio_consent=True, managed_audio=True,
                                  live_audio_capture=api_setup.LIVE_CAPTURE_DIRECTORY)
        with patch.object(api_setup, "valid_live_capture_directory", return_value=True):
            capture_setup.prepare("owner", capture_config)
            self.assertTrue(capture_setup.snapshot()["live_audio_capture"])
            capture_config["live_audio_capture"] = "/different"
            self.assertEqual(capture_setup.prepared[0].incoming_live_capture_directory, api_setup.LIVE_CAPTURE_DIRECTORY)
        capture_setup.cancel("owner")
        diagnostic = settings(nonbilling_fixed_greeting=True)
        setup_probe.prepare("owner", diagnostic)
        self.assertTrue(setup_probe.prepared[0].incoming_fixed_test_greeting)
        setup_probe.cancel("owner")
        real_setup = TrialSetup(Mock(), key_store=fixture_store)
        with self.assertRaises(ValueError):
            real_setup.prepare("owner", settings(nonbilling_fixed_greeting=True))
        helper = str(lab.ROOT / "tools/external_pcm_bridge.py")
        safe = [sys.executable, "-B", helper, "--port", "8767", "--capture-target", "dm_in.monitor", "--playback-target", "dm_return"]
        dry = subprocess.run(safe, capture_output=True, text=True, timeout=5)
        self.assertEqual(dry.returncode, 0)
        self.assertIn("dry-run", dry.stdout)
        self.assertNotEqual(subprocess.run(safe + ["--execute"], capture_output=True, timeout=5).returncode, 0)
        self.assertNotEqual(subprocess.run(safe + ["--playback-target", "dm_in"], capture_output=True, timeout=5).returncode, 0)

        self.test_external_pcm_adapter_pipe_pacing_and_cleanup()

        # Per-call bounded/aged queues, without reading a microphone or device.
        stub = SimpleNamespace(call_record_id=str(uuid.uuid4()), generation=5, call=object(), state="mock-ai")
        bounded = LocalCaller(stub, source="external-pcm")
        binding = {"call_record_id": stub.call_record_id, "connection_generation": stub.generation}
        frame = struct.pack("<160h", *lab.tone(530, 160))
        try:
            bounded.attach_external(binding)
            with bounded.external_lock:
                for _ in range(20): bounded.external_receive(struct.pack("!d", time.monotonic()) + frame)
                self.assertEqual(bounded.external_input.qsize(), 8)
                self.assertEqual(bounded.external_counts["input_overflow"], 12)
                bounded.external_receive(struct.pack("!d", time.monotonic() - 1) + frame)
                self.assertEqual(bounded.external_counts["input_stale"], 1)
                for _ in range(12):
                    bounded._enqueue_external(bounded.playback, time.monotonic(), frame, "output")
                self.assertEqual(bounded.playback.qsize(), 8)
                self.assertTrue(all(isinstance(item, bytes) for item in bounded.playback.queue))
                self.assertEqual(bounded.external_counts["output_overflow"], 4)
                bounded._clear_external()
                bounded._enqueue_external(bounded.playback, time.monotonic() - 1, frame, "output")
                self.assertIsNone(bounded.external_next_output())
                self.assertEqual(bounded.external_counts["output_stale"], 1)
            bounded.gate_external()
            with self.assertRaises(ValueError): bounded.external_receive(struct.pack("!d", time.monotonic()) + frame)
            self.assertTrue(bounded.external_input.empty() and bounded.playback.empty())
            self.assertFalse(bounded.external_output_times)
        finally:
            bounded.close()
        self.assertFalse(bounded.thread.is_alive())

        # Exercise the real caller loop with paced PCM and an AudioSocket peer
        # whose empty recv takes its timeout plus 0.1 ms scheduling overhead.
        # A fixed 4 ms recv overshoots each 20 ms deadline and eventually
        # overflows the unchanged eight-frame queue, even without a blocked WS.
        import local_caller as caller_module
        for source in ("external-pcm", "phone-free"):
            with self.subTest(caller_pacing=source):
                clock = SimpleNamespace(now=100.0)
                clock.monotonic = lambda: clock.now
                stub = SimpleNamespace(call_record_id=str(uuid.uuid4()), generation=5,
                                       call=object(), state="mock-ai")
                clip = [1234] * 320
                with patch.object(caller_module, "time", clock), patch.object(
                        caller_module.threading.Thread, "start"), patch.object(
                        caller_module, "load_clip", return_value=clip):
                    paced = LocalCaller(stub, source=source)
                    if source == "external-pcm":
                        paced.attach_external({"call_record_id": stub.call_record_id,
                                               "connection_generation": stub.generation})
                    paced.socket.close()

                    class AudioSocketPeer:
                        def __init__(self):
                            self.timeout, self.first = .004, True
                            self.output_sent, self.observed_output = False, None
                            self.output = b"\x39" * 320
                            self.next_input, self.produced, self.sent = 100.02, 0, []

                        def settimeout(self, seconds):
                            self.timeout = seconds

                        def recv(self, _size):
                            if self.first:
                                self.first = False
                                return b"\x01\x00\x10" + uuid.UUID(paced.uuid).bytes
                            if not self.output_sent:
                                self.output_sent = True
                                return b"\x10\x01\x40" + self.output
                            if self.observed_output is None:
                                self.observed_output = (paced.external_next_output()[1] if source == "external-pcm"
                                                        else paced.playback.get_nowait())
                            end = min(112.0, clock.now + self.timeout + .0001)
                            while self.next_input <= end:
                                clock.now = self.next_input
                                if source == "external-pcm":
                                    self.produced += 1
                                    pcm = self.produced.to_bytes(2, "big") + b"\x5a" * 318
                                    paced.external_receive(struct.pack("!d", clock.now) + pcm)
                                self.next_input += .02
                            clock.now = end
                            if clock.now >= 112.0:
                                paced.stop.set()
                            raise socket.timeout()

                        def sendall(self, message):
                            assert self.timeout == .004
                            self.sent.append((clock.now, message))

                    peer = AudioSocketPeer()
                    paced.socket = SimpleNamespace(accept=lambda: (peer, ("127.0.0.1", 1234)))
                    paced.run()
                self.assertIsNone(paced.error)
                self.assertEqual(paced.received_frames, 1)
                self.assertEqual(peer.observed_output, peer.output)
                self.assertGreater(len(peer.sent), 590)
                gaps = [b[0] - a[0] for a, b in zip(peer.sent, peer.sent[1:])]
                self.assertGreaterEqual(min(gaps), .019 - 1e-8)
                self.assertLessEqual(max(gaps), .0202)
                if source == "external-pcm":
                    self.assertEqual(paced.external_input.maxsize, 8)
                    self.assertEqual(paced.external_counts["input_overflow"], 0)
                    self.assertEqual(paced.external_counts["input_stale"], 0)
                    delivered = [int.from_bytes(message[3:5], "big") for _, message in peer.sent
                                 if message[3:5] != b"\0\0"]
                    self.assertEqual(delivered, list(range(1, len(delivered) + 1)))
                    self.assertEqual(paced.external_counts["input_forwarded"], len(delivered))
                    self.assertLessEqual(peer.produced - len(delivered), 1)
                else:
                    self.assertTrue(paced.speech_complete)
                    self.assertEqual(paced.sent_frames, 2)
                    self.assertEqual([message[3:] for _, message in peer.sent[:2]],
                                     [struct.pack("<160h", *clip[:160])] * 2)

        root = lab.PRIVATE / "runs"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="capture-check-", dir=root) as capture_dir:
            data = (b'\x80\x00', struct.pack('<hh', 32124, -32124))
            with patch.object(api_setup, "valid_live_capture_directory", return_value=True):
                trial.save_short_live_output(capture_dir, data)
                self.assertEqual((Path(capture_dir) / 'live-output.pcmu').read_bytes(), data[0])
                self.assertEqual((Path(capture_dir) / 'live-output.s16le').read_bytes(), data[1])
                self.assertEqual((Path(capture_dir) / 'live-output.pcmu').stat().st_mode & 0o777, 0o600)
                with self.assertRaises(FileExistsError):
                    trial.save_short_live_output(capture_dir, data)
        live = app.LoopbackLiveServer()
        # One recognizable first Live packet is emitted immediately after the
        # started event, before Rust has supplied its UDP return address.
        produce = live.engine.produce
        def early_output():
            live.engine.emit({"type": "session.output_audio.delta",
                              "delta": base64.b64encode(bytes([0x80]) * 160).decode()})
            live.engine.stop.wait(.12)
            produce()
        live.engine.produce = early_output
        attempts, consoles, peer_checks = [], [], []
        release = threading.Event()
        manager = None
        unrelated = "external-unrelated-" + uuid.uuid4().hex
        def connector(**options):
            attempts.append(options["api_key"] == "synthetic-key")
            if not release.wait(4): raise TimeoutError("fixture admission timeout")
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            return ai
        def observe(stage, console):
            if not consoles or consoles[-1] is not console: consoles.append(console)
            if stage == "finished" and manager is not None:
                peer_checks.append(manager.variable(unrelated, "UNIQUEID") == unrelated)
        port = lab.reserve_port(socket.SOCK_STREAM)
        origin = f"http://127.0.0.1:{port}"
        url = f"ws://127.0.0.1:{port}"
        with tempfile.TemporaryDirectory(prefix="external-public-", dir=root) as temp:
            mock = app.Console(Path(temp))
            try:
                with app.run_server(mock, port, setup_connector=connector, setup_observer=observe,
                                    setup_key_store=fixture_store,
                                    setup_history_store=trial.ReceptionHistory(Path(temp) / "history")) as server:
                    server.setup.budget_ledger = fixture_budget
                    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                    server_thread.start()
                    with connect(url + "/setup", origin=origin, proxy=None) as setup:
                        token = json.loads(setup.recv(timeout=3))["token"]
                        def request(action, value=None):
                            command = {"action": action, "token": token}
                            if value is not None: command["settings"] = value
                            setup.send(json.dumps(command))
                            return json.loads(setup.recv(timeout=3))
                        config = settings(source="external-pcm", backend="client", backend_model="",
                                          backend_consent=False, elapsed=16, usage=60)
                        self.assertFalse(request("prepare", dict(config))["ok"])
                        config["external_audio_consent"] = True
                        self.assertTrue(request("prepare", dict(config))["ok"])
                        self.assertEqual(server.setup.prepared[0].incoming_caller_source, "external-pcm")
                        self.assertTrue(server.setup.prepared[0].incoming_external_consent)
                        # Changing the subsequent UI values must not change this
                        # already-prepared call's source or audio permission.
                        config.update(source="phone-free", external_audio_consent=False)
                        self.assertFalse(request("start")["ok"])
                        self.assertTrue(request("start-test")["ok"])
                        lab.wait_for(lambda: server.setup.current is not None and server.setup.current.local_caller is not None,
                                     10, "external caller not available")
                        console = server.setup.current
                        caller = console.local_caller
                        self.assertEqual((console.caller_source, caller.source), ("external-pcm", "external-pcm"))
                        first = {"call_record_id": console.call_record_id, "connection_generation": console.generation}
                        self.assertEqual(attempts, [])
                        with connect(url + "/external-caller", origin=origin, proxy=None) as wrong:
                            wrong.send(json.dumps({"type": "external-pcm", **first,
                                                   "connection_generation": first["connection_generation"] + 1}))
                            with self.assertRaises(ConnectionClosed): wrong.recv(timeout=3)
                        self.assertFalse(caller.external_used)
                        with connect(url + "/external-caller", origin=origin, proxy=None) as pcm:
                            pcm.send(json.dumps({"type": "external-pcm", **first}))
                            self.assertEqual(json.loads(pcm.recv(timeout=3))["frame_samples"], 160)
                            pcm.send(json.dumps({"type": "duplex-ready"}))
                            pcm.send(struct.pack("!d", time.monotonic()) + frame)
                            lab.wait_for(lambda: caller.external_counts["input_before_admission"] > 0, 3, "pre-admission frame not discarded")
                            original_control = lab.send_control
                            delayed_prefix = []
                            def delayed_authorization(port, command):
                                if command.startswith("AUTHORIZE "):
                                    peer = console.resources["ai"]
                                    lab.wait_for(lambda: len(peer.pre_address_audio) >= 320, 2, "early Live prefix not buffered")
                                    delayed_prefix.append(time.monotonic())
                                    time.sleep(.35)  # Longer than the former fixed-greeting TTL.
                                return original_control(port, command)
                            with patch.object(lab, "send_control", side_effect=delayed_authorization):
                                release.set()
                                lab.wait_for(lambda: console.call is not None, 8, "external caller not admitted")
                            self.assertEqual(len(delayed_prefix), 1)
                            self.assertEqual(console.resources["bridge"].args[5], "--live-audio")
                            manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                            response = manager.action("Originate", Channel="Local/s@unrelated-local/n", Application="Wait", Data="90",
                                                      Async="true", ChannelId=unrelated, OtherChannelId=unrelated + "-other")
                            self.assertEqual(response["Response"], "Success")
                            lab.wait_for(lambda: manager.variable(unrelated, "UNIQUEID") == unrelated, 3, "unrelated channel missing")
                            # While the external caller is silent, its real
                            # Local/Rust route must keep feeding Live silence.
                            outputs, quiet_until = [], time.monotonic() + .12
                            while time.monotonic() < quiet_until:
                                try:
                                    packet = pcm.recv(timeout=.01)
                                    self.assertIsInstance(packet, bytes)
                                    outputs.append(struct.unpack("<160h", packet[8:]))
                                except TimeoutError:
                                    pass
                            self.assertTrue(any(data == bytes(320) for _, data in list(live.engine.inputs)))
                            started = time.monotonic()
                            next_frame = started
                            while time.monotonic() - started < 6.2:
                                now = time.monotonic()
                                if now >= next_frame:
                                    pcm.send(struct.pack("!d", now) + frame)
                                    next_frame = max(next_frame + .02, now + .019)
                                try:
                                    packet = pcm.recv(timeout=.005)
                                    self.assertIsInstance(packet, bytes)
                                    self.assertEqual(len(packet), 328)
                                    outputs.append(struct.unpack("<160h", packet[8:]))
                                except TimeoutError:
                                    pass
                            self.assertEqual(attempts, [True])
                            self.assertTrue(outputs, "first Live output never reached the external PCM consumer")
                            self.assertGreater(sum(sample == 32124 for sample in outputs[0]), 120, outputs[0][:12])
                            self.assertEqual(console.call["ai"].pre_address_dropped_bytes, 0)
                            self.assertEqual(list(live.commands).count("session.commentary.append"), 1)
                            self.assertGreater(max((lab.strength(struct.unpack("<160h", x), 530)
                                                    for _, x in list(live.engine.inputs)), default=0), 2000)
                            self.assertGreater(max((lab.strength(x, 660) for x in outputs), default=0), 2000)
                            self.assertGreater(caller.external_counts["input_forwarded"], 0)
                            self.assertGreater(caller.external_counts["output_forwarded"], 0)
                            self.assertIsInstance(caller.playback, queue.Queue)
                            active_peer = console.call["ai"]
                            # Force the public handler to receive a frame while
                            # the same call is being gated by explicit stop.
                            entered, resume = threading.Event(), threading.Event()
                            original_receive = caller.external_receive
                            def receive_during_stop(message):
                                entered.set()
                                if not resume.wait(8): raise TimeoutError("fixture gate race")
                                return original_receive(message)
                            with patch.object(caller, "external_receive", side_effect=receive_during_stop):
                                pcm.send(struct.pack("!d", time.monotonic()) + frame)
                                lab.wait_for(entered.is_set, 3, "gate-race input not received")
                                try:
                                    self.assertTrue(request("cancel")["ok"])
                                    lab.wait_for(lambda: caller.external_gated, 5, "stop did not gate caller")
                                finally:
                                    resume.set()
                                deadline = time.monotonic() + 5
                                while True:
                                    message = pcm.recv(timeout=max(.01, deadline - time.monotonic()))
                                    if isinstance(message, str):
                                        self.assertEqual(json.loads(message), {"type": "stopped"})
                                        break
                                    self.assertLess(time.monotonic(), deadline, "stop acknowledgement absent")
                            lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 15, "external stop did not finish")
                            self.assertFalse(active_peer.active)
                            self.assertFalse(active_peer.pre_address_audio)
                            stopped_bytes = active_peer.output_to_bridge_bytes
                            live.engine.emit({"type": "session.output_audio.delta", "delta": base64.b64encode(bytes([0x80]) * 160).decode()})
                            time.sleep(.1)
                            self.assertEqual(active_peer.output_to_bridge_bytes, stopped_bytes)
                        result = server.setup.snapshot()["result"]
                        self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
                        self.assertEqual(result["finalization"], "closed")
                        self.assertIsNone(result['media_diagnostic']['first_error'])
                        self.assertEqual(result['media_diagnostic']['connection_generation'], first['connection_generation'])
                        self.assertEqual(peer_checks, [True])
                        self.assertTrue(caller.external_gated and caller.external_input.empty() and caller.playback.empty())
                        self.assertFalse(caller.external_output_times)
                        self.assertFalse(caller.thread.is_alive())
                        self.assertEqual(caller.socket.fileno(), -1)
                        manager.close(); manager = None
                        lab.wait_for(lambda: not server.setup.thread.is_alive(), 3, "setup thread not reaped")
                        self.assertTrue(request("reset")["ok"])
                        live.close()
                        live = app.LoopbackLiveServer()

                        # A prior call's binding cannot attach to a new call; a
                        # disconnected peer ends the current call, not a retry.
                        config.update(source="external-pcm", external_audio_consent=True, nonbilling_fixed_greeting=True)
                        self.assertTrue(request("prepare", dict(config))["ok"])
                        self.assertTrue(request("start-test")["ok"])
                        lab.wait_for(lambda: server.setup.current is not None and server.setup.current.local_caller is not None,
                                     10, "second external caller unavailable")
                        second_console = server.setup.current
                        second = {"call_record_id": second_console.call_record_id, "connection_generation": second_console.generation}
                        self.assertNotEqual(first["call_record_id"], second["call_record_id"])
                        with connect(url + "/external-caller", origin=origin, proxy=None) as wrong:
                            wrong.send(json.dumps({"type": "external-pcm", **first}))
                            with self.assertRaises(ConnectionClosed): wrong.recv(timeout=3)
                        self.assertEqual(len(attempts), 1)
                        with connect(url + "/external-caller", origin=origin, proxy=None) as pcm:
                            pcm.send(json.dumps({"type": "external-pcm", **second}))
                            self.assertEqual(json.loads(pcm.recv(timeout=3))["rate"], 8000)
                            pcm.send(json.dumps({"type": "duplex-ready"}))
                            pcm.send(struct.pack("!d", time.monotonic()) + frame)
                            lab.wait_for(lambda: second_console.call is not None, 8, "second call not admitted")
                            self.assertTrue(second_console.resources["bridge"].args[5].endswith("/fixtures/greeting.wav"))
                            self.assertNotIn("session.commentary.append", live.commands)
                            pcm.send(struct.pack("!d", time.monotonic()) + frame)
                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 15, "disconnect did not stop call")
                        result = server.setup.snapshot()["result"]
                        self.assertEqual(result["reason"], "media-fault")
                        self.assertEqual(second_console.summary["end_reason"], "media-fault")
                        saved = server.setup.history_store.read()[-1]
                        self.assertEqual(saved["end_status"], "fault")
                        diagnostic = result['media_diagnostic']
                        self.assertEqual(saved['media_diagnostic'], diagnostic)
                        self.assertEqual(diagnostic['connection_generation'], second['connection_generation'])
                        self.assertEqual((diagnostic['first_error']['source'], diagnostic['first_error']['code']),
                                         ('external-pcm', 'external-disconnected'))
                        self.assertEqual(diagnostic['end_request']['source'], 'incoming-runner')
                        self.assertIsNotNone(diagnostic['first_error']['external_queue'])
                        self.assertLessEqual(diagnostic['first_error']['monotonic_ms'], diagnostic['end_request']['monotonic_ms'])
                        self.assertNotIn('synthetic-key', json.dumps(diagnostic))
                        self.assertEqual(result["finalization"], "closed")
                        self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
                        self.assertTrue(second_console.local_caller.external_input.empty())
                        self.assertEqual(attempts, [True, True])
                        lab.wait_for(lambda: not server.setup.thread.is_alive(), 3, "second setup thread not reaped")
                        self.assertTrue(request("reset")["ok"])
                        config.pop("nonbilling_fixed_greeting")
                        self.assertTrue(request("prepare", dict(config))["ok"])
                        self.assertTrue(request("start-test")["ok"])
                        lab.wait_for(lambda: server.setup.current is not None and server.setup.current.local_caller is not None,
                                     10, "third external caller unavailable")
                        third_console = server.setup.current
                        third = {"call_record_id": third_console.call_record_id, "connection_generation": third_console.generation}
                        with connect(url + "/external-caller", origin=origin, proxy=None) as pcm:
                            pcm.send(json.dumps({"type": "external-pcm", **third}))
                            self.assertEqual(json.loads(pcm.recv(timeout=3))["rate"], 8000)
                            pcm.send(json.dumps({"type": "duplex-ready"}))
                            self.assertFalse(third_console.local_caller.external_ready.wait(.4))
                            self.assertEqual(attempts, [True, True])
                            self.assertFalse(third_console.local_caller.external_gated)
                            pcm.send(b"\0")  # Invalid frames still fail before a stop gate.
                            with self.assertRaises(ConnectionClosed): pcm.recv(timeout=3)
                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 15, "one-direction failure not stopped")
                        result = server.setup.snapshot()["result"]
                        self.assertEqual(result["finalization"], "not-started")
                        self.assertFalse(result["channel_end_confirmed"])
                        self.assertTrue(result["owned_pbx_stopped"])
                        self.assertEqual(attempts, [True, True])
                        lab.wait_for(lambda: not server.setup.thread.is_alive(), 3, "third setup thread not reaped")
                        self.assertTrue(request("reset")["ok"])
                        self.assertTrue(request("prepare", dict(config))["ok"])
                        self.assertTrue(request("start-test")["ok"])
                        lab.wait_for(lambda: server.setup.current is not None and server.setup.current.local_caller is not None,
                                     10, "readiness-race caller unavailable")
                        fourth = server.setup.current
                        caller = fourth.local_caller
                        binding = {"call_record_id": fourth.call_record_id, "connection_generation": fourth.generation}
                        entered, resume = threading.Event(), threading.Event()
                        original_ready = caller.mark_external_ready
                        def ready_during_stop():
                            entered.set()
                            if not resume.wait(8): raise TimeoutError("fixture readiness race")
                            return original_ready()
                        with connect(url + "/external-caller", origin=origin, proxy=None) as pcm:
                            pcm.send(json.dumps({"type": "external-pcm", **binding}))
                            self.assertEqual(json.loads(pcm.recv(timeout=3))["rate"], 8000)
                            with patch.object(caller, "mark_external_ready", side_effect=ready_during_stop):
                                pcm.send(json.dumps({"type": "duplex-ready"}))
                                pcm.send(struct.pack("!d", time.monotonic()) + frame)
                                lab.wait_for(entered.is_set, 3, "readiness-race input not received")
                                try:
                                    self.assertTrue(request("cancel")["ok"])
                                    lab.wait_for(lambda: caller.external_gated, 5, "readiness stop did not gate")
                                finally:
                                    resume.set()
                                self.assertEqual(json.loads(pcm.recv(timeout=5)), {"type": "stopped"})
                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 15, "readiness stop did not finish")
                        result = server.setup.snapshot()["result"]
                        self.assertEqual(result["finalization"], "not-started")
                        self.assertFalse(result["channel_end_confirmed"])
                        self.assertTrue(result["owned_pbx_stopped"])
                        self.assertTrue(caller.external_input.empty() and caller.playback.empty())
                        self.assertEqual(attempts, [True, True])
                        # A quiet, not-yet-admitted peer needs the same stop
                        # acknowledgement, without suspending the handler in a
                        # frame/readiness callback to manufacture the ordering.
                        for output_ready in (False, True):
                            with self.subTest(preinput_stop_output_ready=output_ready):
                                lab.wait_for(lambda: not server.setup.thread.is_alive(), 3, "readiness setup thread not reaped")
                                self.assertTrue(request("reset")["ok"])
                                self.assertTrue(request("prepare", dict(config))["ok"])
                                self.assertTrue(request("start-test")["ok"])
                                lab.wait_for(lambda: server.setup.current is not None and
                                             server.setup.current.local_caller is not None,
                                             10, "quiet external caller unavailable")
                                quiet = server.setup.current
                                caller = quiet.local_caller
                                binding = {"call_record_id": quiet.call_record_id,
                                           "connection_generation": quiet.generation}
                                with connect(url + "/external-caller", origin=origin, proxy=None) as pcm:
                                    pcm.send(json.dumps({"type": "external-pcm", **binding}))
                                    self.assertEqual(json.loads(pcm.recv(timeout=3))["rate"], 8000)
                                    if output_ready:
                                        pcm.send(json.dumps({"type": "duplex-ready"}))
                                    self.assertFalse(caller.external_ready.is_set())
                                    self.assertEqual(attempts, [True, True])
                                    self.assertTrue(request("cancel")["ok"])
                                    self.assertEqual(json.loads(pcm.recv(timeout=5)), {"type": "stopped"})
                                lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 15,
                                             "quiet external stop did not finish")
                                result = server.setup.snapshot()["result"]
                                self.assertEqual(result["reason"], "interrupted")
                                self.assertEqual(result["finalization"], "not-started")
                                self.assertFalse(result["channel_end_confirmed"])
                                self.assertTrue(result["owned_pbx_stopped"])
                                self.assertEqual(attempts, [True, True])
                                self.assertTrue(caller.external_gated and caller.external_input.empty() and caller.playback.empty())
                                self.assertFalse(caller.external_output_times)
                                self.assertFalse(caller.thread.is_alive())
                                self.assertEqual(caller.socket.fileno(), -1)
            finally:
                if manager: manager.close()
                mock.close()
                live.close()

    def pipewire_external_public_checks(self, names, launch, readers, threads, stop, common):
        """Opt-in real devices through the existing public non-billing call fixture."""
        import http.client
        from websockets.sync.client import connect
        from websockets.exceptions import ConnectionClosed
        from check_api_setup import settings

        captures = {key: deque(maxlen=500) for key in readers}
        capture_errors = []

        def capture():
            try:
                while not stop.is_set():
                    ready, _, _ = select.select([p.stdout for p in readers.values()], [], [], .1)
                    for key, process in readers.items():
                        if process.poll() is not None:
                            raise RuntimeError("owned observation process ended")
                        if process.stdout in ready:
                            data = os.read(process.stdout.fileno(), 8192)
                            if not data:
                                raise RuntimeError("owned observation stream ended")
                            captures[key].append((time.monotonic(), data))
            except Exception as error:
                capture_errors.append(type(error).__name__)

        thread = threading.Thread(target=capture, daemon=True)
        threads.append(thread)
        thread.start()
        lab.wait_for(lambda: all(captures.values()) or capture_errors, 5, "owned observation streams not ready")
        self.assertFalse(capture_errors)

        root = lab.PRIVATE / "runs"
        root.mkdir(parents=True, exist_ok=True)
        port = lab.reserve_port(socket.SOCK_STREAM)
        origin = f"http://127.0.0.1:{port}"
        url = f"ws://127.0.0.1:{port}"
        attempts, live, active_adapter, child_pids = [], None, None, []
        peer_check = []
        manager = None
        unrelated = "pipewire-unrelated-" + uuid.uuid4().hex

        def connector(**options):
            current = server.setup.current
            attempts.append((options["api_key"] == "synthetic-key", current,
                             current.call_record_id, current.generation))
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            return ai

        def observe(stage, _console):
            if stage == "finished" and manager is not None:
                peer_check.append(manager.variable(unrelated, "UNIQUEID") == unrelated)

        def children(process):
            try:
                text = Path(f"/proc/{process.pid}/task/{process.pid}/children").read_text()
                return [int(value) for value in text.split()]
            except FileNotFoundError:
                return []

        def child_name(pid):
            try: return Path(f"/proc/{pid}/comm").read_text().strip()
            except FileNotFoundError: return ""

        def collect_adapter():
            nonlocal active_adapter, child_pids
            if active_adapter is None:
                return
            # SIGINT invokes the adapter's own cleanup; never target unrelated processes.
            for pid in children(active_adapter):
                if pid not in child_pids:
                    child_pids.append(pid)
            if active_adapter.poll() is None:
                active_adapter.send_signal(signal.SIGINT)
            active_adapter.wait(timeout=8)
            for pid in child_pids:
                lab.wait_for(lambda: not Path(f"/proc/{pid}").exists(), 3, "adapter child not reaped")
            active_adapter = None
            child_pids = []

        def projection(frames, frequency):
            values = []
            for _, pcm in frames:
                pcm = pcm[:len(pcm) // 2 * 2]
                values.extend(struct.unpack("<" + "h" * (len(pcm) // 2), pcm))
            best = (0.0, [])
            for start in range(0, max(0, len(values) - 799), 400):
                window = values[start:start + 800]
                strength = lab.strength(window, frequency)
                if strength > best[0]: best = strength, window
            return best

        from check_foolproof_ui import fixture_directory
        with fixture_directory("pipewire-public-") as (temp, fixture_state):
            mock = app.Console(Path(temp))
            # No actual private key store or budget ledger is consulted.
            store = SimpleNamespace(exists=lambda: False, close=lambda: None)
            try:
                with app.run_server(mock, port, setup_connector=connector, setup_observer=observe,
                                    setup_key_store=store,
                                    setup_history_store=trial.ReceptionHistory(Path(temp) / "history")) as server:
                    server.setup.budget_ledger = SimpleNamespace(snapshot=lambda: {"allowed": False})
                    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                    threads.append(server_thread)
                    server_thread.start()
                    with connect(url + "/setup", origin=origin, proxy=None) as setup:
                        token = json.loads(setup.recv(timeout=3))["token"]
                        def request(action, value=None):
                            command = {"action": action, "token": token}
                            if value is not None: command["settings"] = value
                            setup.send(json.dumps(command))
                            return json.loads(setup.recv(timeout=3))

                        def prepare():
                            config = settings(source="external-pcm", external_audio_consent=True,
                                              backend="client", backend_model="", backend_consent=False,
                                              elapsed=45, usage=60)
                            self.assertTrue(request("prepare", config)["ok"])
                            config.update(source="phone-free", external_audio_consent=False)
                            self.assertEqual(server.setup.prepared[0].incoming_caller_source, "external-pcm")
                            self.assertTrue(server.setup.prepared[0].incoming_external_consent)
                            self.assertFalse(request("start")["ok"])
                            self.assertTrue(request("start-test")["ok"])
                            lab.wait_for(lambda: server.setup.current is not None and
                                         getattr(server.setup.current, "local_caller", None) is not None,
                                         15, "external caller unavailable")
                            console = server.setup.current
                            self.assertEqual(console.caller_source, "external-pcm")
                            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                            try:
                                connection.request("GET", "/status")
                                response = connection.getresponse()
                                self.assertEqual(response.status, 200)
                                status = json.loads(response.read())
                            finally:
                                connection.close()
                            binding = status["binding"]
                            self.assertTrue(status["external_caller"]["available"])
                            self.assertEqual((binding["call_record_id"], binding["connection_generation"]),
                                             (console.call_record_id, console.generation))
                            return console, binding

                        def finished(console):
                            lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 20,
                                         "public runner did not finish")
                            result = server.setup.snapshot()["result"]
                            caller = console.local_caller
                            self.assertTrue(result["owned_pbx_stopped"])
                            self.assertIsNotNone(console.resources["asterisk"].poll())
                            self.assertTrue(caller.external_gated and caller.external_input.empty() and caller.playback.empty())
                            self.assertFalse(caller.external_output_times)
                            self.assertFalse(caller.thread.is_alive())
                            self.assertEqual(caller.socket.fileno(), -1)
                            lab.wait_for(lambda: not server.setup.thread.is_alive(), 3, "runner thread not reaped")
                            return result

                        # Input without return readiness, then a stale input with
                        # return readiness: neither is a duplex admission.
                        first, binding = prepare()
                        caller = first.local_caller
                        frame = struct.pack("<160h", *lab.tone(530, 160))
                        with connect(url + "/external-caller", origin=origin, proxy=None) as pcm:
                            pcm.send(json.dumps({"type": "external-pcm", **binding}))
                            self.assertEqual(json.loads(pcm.recv(timeout=3))["frame_samples"], 160)
                            self.assertEqual(attempts, [])
                            pcm.send(struct.pack("!d", time.monotonic()) + frame)
                            lab.wait_for(lambda: caller.external_counts["input_before_admission"] > 0, 3,
                                         "pre-admission input not observed")
                            time.sleep(.3)
                            self.assertFalse(caller.external_ready.is_set())
                            self.assertEqual(attempts, [])
                            pcm.send(json.dumps({"type": "duplex-ready"}))
                            time.sleep(.35)
                            self.assertFalse(caller.external_ready.is_set())
                            self.assertEqual(attempts, [])
                        result = finished(first)
                        self.assertEqual(result["finalization"], "not-started")
                        self.assertFalse(result["channel_end_confirmed"])
                        self.assertTrue(request("reset")["ok"])

                        results = {}
                        previous = binding
                        for case, frequency in (("disconnect", 530), ("explicit_stop", 430)):
                            live = app.LoopbackLiveServer()
                            console, binding = prepare()
                            self.assertNotEqual(previous["call_record_id"], binding["call_record_id"])
                            with connect(url + "/external-caller", origin=origin, proxy=None) as wrong:
                                wrong.send(json.dumps({"type": "external-pcm", **previous}))
                                with self.assertRaises(ConnectionClosed): wrong.recv(timeout=3)
                            self.assertFalse(console.local_caller.external_used)
                            helper = str(lab.ROOT / "tools/external_pcm_bridge.py")
                            active_adapter = launch(sys.executable, "-B", helper, "--port", str(port),
                                                    "--capture-target", names["caller"] + ".monitor",
                                                    "--playback-target", names["return"], "--max-seconds", "40",
                                                    "--execute", "--confirm-audio", stdout=subprocess.PIPE)
                            lab.wait_for(lambda: len(children(active_adapter)) == 2 or active_adapter.poll() is not None,
                                         6, "adapter children not created")
                            self.assertIsNone(active_adapter.poll())
                            child_pids = children(active_adapter)
                            self.assertEqual({child_name(pid) for pid in child_pids}, {"parec", "pacat"})
                            lab.wait_for(lambda: console.call is not None or active_adapter.poll() is not None,
                                         12, "real adapter call not admitted")
                            self.assertIsNotNone(console.call)
                            self.assertEqual(len(attempts), 1 if case == "disconnect" else 2)
                            self.assertEqual(attempts[-1], (True, console, console.call_record_id, console.generation))
                            self.assertEqual(console.call["call_record_id"], binding["call_record_id"])
                            self.assertEqual(console.endpoint["connection_generation"], binding["connection_generation"])
                            self.assertTrue(console.local_caller.external_ready.is_set())

                            if case == "disconnect":
                                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                                response = manager.action("Originate", Channel="Local/s@unrelated-local/n", Application="Wait",
                                                          Data="90", Async="true", ChannelId=unrelated,
                                                          OtherChannelId=unrelated + "-other")
                                self.assertEqual(response["Response"], "Success")
                                lab.wait_for(lambda: manager.variable(unrelated, "UNIQUEID") == unrelated, 3,
                                             "unrelated channel missing")

                            writer = launch("pacat", "--playback", "--device=" + names["caller"], *common,
                                            stdin=subprocess.PIPE)
                            writer_stop, writer_errors = threading.Event(), []
                            started = time.monotonic()
                            def write_tone():
                                deadline, index = time.monotonic(), 0
                                try:
                                    while not writer_stop.is_set() and not stop.is_set():
                                        pcm = struct.pack("<160h", *lab.tone(frequency, 160, index))
                                        writer.stdin.write(pcm); writer.stdin.flush()
                                        index += 160
                                        deadline += .02
                                        writer_stop.wait(max(0, deadline - time.monotonic()))
                                except (OSError, ValueError) as error:
                                    if not writer_stop.is_set(): writer_errors.append(type(error).__name__)
                            writer_thread = threading.Thread(target=write_tone, daemon=True)
                            threads.append(writer_thread)
                            writer_thread.start()
                            try:
                                deadline = time.monotonic() + 9
                                while True:
                                    observed_input = [(t, pcm) for t, pcm in list(live.engine.inputs) if t >= started]
                                    observed_caller = [(t, pcm) for t, pcm in list(captures["caller"]) if t >= started]
                                    observed_return = [(t, pcm) for t, pcm in list(captures["return"]) if t >= started]
                                    inp = projection(observed_input, frequency)
                                    outgoing = projection(observed_caller, frequency)
                                    returned = projection(observed_return, 660)
                                    if min(inp[0], outgoing[0], returned[0]) > 1500:
                                        break
                                    if time.monotonic() >= deadline or writer_errors or capture_errors or active_adapter.poll() is not None:
                                        raise AssertionError("real public PCM signal not observed in both directions")
                                    time.sleep(.15)
                                self.assertLess(lab.strength(outgoing[1], 660), outgoing[0] * .1)
                                self.assertLess(lab.strength(returned[1], frequency), returned[0] * .1)
                                self.assertLess(lab.strength(inp[1], 660), inp[0] * .1)
                                if case == "explicit_stop":
                                    self.assertLess(lab.strength(inp[1], 530), inp[0] * .1)
                                self.assertGreater(console.local_caller.external_counts["input_forwarded"], 0)
                                self.assertGreater(console.local_caller.external_counts["output_forwarded"], 0)
                                first_input = next(t for t, pcm in observed_input
                                                   if lab.strength(struct.unpack("<160h", pcm), frequency) > 1500)
                                results[case] = {"input_tone": round(inp[0], 2), "caller_tone": round(outgoing[0], 2),
                                                 "input_cross_660": round(lab.strength(inp[1], 660), 2),
                                                 "caller_cross_660": round(lab.strength(outgoing[1], 660), 2),
                                                 "return_tone": round(returned[0], 2),
                                                 "return_cross_input": round(lab.strength(returned[1], frequency), 2),
                                                 "write_to_first_mock_input_seconds": round(first_input - started, 3)}
                                if case == "explicit_stop":
                                    results[case]["new_input_cross_old_530"] = round(lab.strength(inp[1], 530), 2)
                                if case == "disconnect":
                                    capture_pid = next(pid for pid in child_pids if child_name(pid) == "parec")
                                    os.kill(capture_pid, signal.SIGTERM)
                                    self.assertNotEqual(active_adapter.wait(timeout=8), 0)
                                else:
                                    self.assertTrue(request("cancel")["ok"])
                                    self.assertEqual(active_adapter.wait(timeout=12), 0)
                                result = finished(console)
                                self.assertEqual(result["reason"], "media-fault" if case == "disconnect" else "interrupted")
                                self.assertEqual(result["finalization"], "closed")
                                self.assertTrue(result["channel_end_confirmed"])
                                self.assertEqual(len(attempts), 1 if case == "disconnect" else 2)
                            finally:
                                writer_stop.set()
                                if writer.poll() is None: writer.terminate()
                                writer.wait(timeout=3)
                                writer_thread.join(timeout=3)
                                self.assertFalse(writer_thread.is_alive())
                                collect_adapter()
                            if manager is not None:
                                self.assertEqual(peer_check, [True])
                                manager.close(); manager = None
                            live.close(); live = None
                            previous = binding
                            self.assertTrue(request("reset")["ok"])
                        self.assertFalse(capture_errors)
                        results["connector_attempts"] = len(attempts)
                        results["adapter_children_reaped"] = True
                        return results
            finally:
                try:
                    collect_adapter()
                except BaseException:
                    fixture_state["retain"] = True
                    raise
                finally:
                    if manager: manager.close()
                    if live: live.close()
                    mock.close()

    def test_external_pcm_adapter_pipe_pacing_and_cleanup(self):
        """Real private pipes, fake processes/network; no audio device is opened."""
        import external_pcm_bridge as pcm_bridge
        returned = struct.pack("<160h", *lab.tone(660, 160))
        frames = [struct.pack("<160h", *([100 + i] * 160)) for i in range(12)]
        for case in ("single", "chunked", "early-tail", "split", "overflow", "stale", "partial-stale", "stop-pending", "cleanup-failure", "deadline-unconfirmed", "stop-send-race", "send-close-unconfirmed"):
            with self.subTest(pipe_case=case):
                capture_read, capture_write = os.pipe()
                playback_read, playback_write = os.pipe()
                initial = (b"".join(frames) if case == "overflow" else b"".join(frames[:8]) if case == "stop-pending" else
                           b"".join(frames[:2]) if case in {"chunked", "stale"} else
                           frames[0][:127] if case in {"split", "partial-stale"} else frames[0])
                os.write(capture_write, initial)
                sent, processes, feeder_errors = [], [], []
                captured = threading.Event()
                release_send = threading.Event()
                recv_waiting, send_failed = threading.Event(), threading.Event()
                class PipeProcess:
                    def __init__(self, command, **_):
                        self.command, self.stopped = command, False
                        self.stdout = os.fdopen(capture_read, "rb", buffering=0) if command[0] == "parec" else None
                        self.stdin = os.fdopen(playback_write, "wb", buffering=0) if command[0] == "pacat" else None
                        processes.append(self)
                    def poll(self): return 0 if self.stopped else None
                    def terminate(self): self.stopped = True
                    def wait(self, timeout=None): return 0
                    def kill(self): self.stopped = True
                class PrivateHTTP:
                    status = 200
                    def __init__(self, host, port, timeout): pass
                    def request(self, method, path): pass
                    def getresponse(self): return self
                    def read(self):
                        return json.dumps({"external_caller": {"available": True},
                                           "binding": {"call_record_id": "pipe-fixture", "connection_generation": 17}}).encode()
                    def close(self): pass
                class PrivateWS:
                    def __init__(self): self.received = 0
                    def send(self, data):
                        if isinstance(data, bytes):
                            sent.append((time.monotonic(), data))
                            captured.set()
                            if case == "stale": time.sleep(.23)  # The remaining frame expires, not a burst catch-up.
                            if case == "stop-pending" and not release_send.wait(2):
                                raise AssertionError("pending send was not released by stop")
                            if case in {"stop-send-race", "send-close-unconfirmed"}:
                                from websockets.exceptions import ConnectionClosedOK
                                if not recv_waiting.wait(2): raise AssertionError("stop receive did not begin")
                                send_failed.set()
                                raise ConnectionClosedOK(None, None)
                    def recv(self, timeout):
                        self.received += 1
                        if self.received == 1: return json.dumps({"type": "ready", "rate": 8000, "frame_samples": 160})
                        if self.received == 2: return struct.pack("!d", time.monotonic()) + returned
                        if not captured.wait(2): raise AssertionError("adapter did not forward synthetic input")
                        if case == "deadline-unconfirmed":
                            time.sleep(.02)
                            raise TimeoutError()
                        if case in {"stop-send-race", "send-close-unconfirmed"}:
                            recv_waiting.set()
                            if not send_failed.wait(2): raise AssertionError("stop send did not close")
                            time.sleep(.05)
                            if case == "send-close-unconfirmed":
                                from websockets.exceptions import ConnectionClosedOK
                                raise ConnectionClosedOK(None, None)
                            return json.dumps({"type": "stopped"})
                        if case != "stop-pending":
                            time.sleep(.30)  # No further pipe writes are needed to drain the fresh FIFO.
                        return json.dumps({"type": "stopped"})
                    def close(self):
                        release_send.set()
                        if case == "cleanup-failure": raise OSError("synthetic-private-reason")
                def feed_tail():
                    try:
                        if case == "early-tail" and not captured.wait(2):
                            raise AssertionError("first frame was not sent")
                        time.sleep(.23 if case == "partial-stale" else .006)
                        tail = frames[0][127:] + frames[1] if case in {"split", "partial-stale"} else frames[1]
                        os.write(capture_write, tail)
                    except Exception as error:
                        feeder_errors.append(error)
                feeder = threading.Thread(target=feed_tail) if case in {"early-tail", "split", "partial-stale"} else None
                output, diagnostic = io.StringIO(), io.StringIO()
                try:
                    if feeder: feeder.start()
                    with patch.object(pcm_bridge, "subprocess", SimpleNamespace(Popen=PipeProcess, DEVNULL=subprocess.DEVNULL,
                                                                                 PIPE=subprocess.PIPE, TimeoutExpired=subprocess.TimeoutExpired)), \
                            patch.object(pcm_bridge.http.client, "HTTPConnection", PrivateHTTP), \
                            patch("websockets.sync.client.connect", return_value=PrivateWS()), \
                            redirect_stdout(output), redirect_stderr(diagnostic):
                        code = pcm_bridge.main(["--port", "18000", "--capture-target", "dm_in.monitor",
                                                "--playback-target", "dm_return", "--execute", "--confirm-audio",
                                                "--max-seconds", ".15" if case == "deadline-unconfirmed" else "60"])
                    self.assertEqual(code, 1 if case in {"cleanup-failure", "deadline-unconfirmed", "send-close-unconfirmed"} else 0)
                    self.assertEqual([p.command[0] for p in processes], ["parec", "pacat"])
                    self.assertIn("--device=dm_in.monitor", processes[0].command)
                    self.assertIn("--device=dm_return", processes[1].command)
                    expected = (frames[4:] if case == "overflow" else frames[1:2] if case == "partial-stale" else
                                frames[:2] if case in {"chunked", "early-tail", "split"} else frames[:1])
                    self.assertEqual([data[8:] for _, data in sent], expected)
                    self.assertTrue(all(b[0] - a[0] >= .018 for a, b in zip(sent, sent[1:])))
                    self.assertTrue(all(0 <= stamp - struct.unpack("!d", data[:8])[0] <= .20 for stamp, data in sent))
                    self.assertEqual(os.read(playback_read, 640), bytes(320) + returned)
                    self.assertTrue(all(p.stopped for p in processes))
                    self.assertTrue(all(stream.closed for p in processes for stream in (p.stdout, p.stdin) if stream))
                    self.assertNotIn("synthetic-private-reason", output.getvalue() + diagnostic.getvalue())
                    if case == "cleanup-failure":
                        self.assertIn("cleanup unconfirmed", diagnostic.getvalue())
                    elif case in {"deadline-unconfirmed", "send-close-unconfirmed"}:
                        self.assertNotIn("adapter stopped; counts:", output.getvalue())
                    else:
                        counts = json.loads(output.getvalue().split("counts: ", 1)[1])
                        self.assertEqual(counts["capture_overflow"], 4 if case == "overflow" else 0)
                        self.assertEqual(counts["capture_stale"], 1 if case in {"stale", "partial-stale"} else 0)
                finally:
                    if feeder:
                        feeder.join(2)
                        self.assertFalse(feeder.is_alive())
                    os.close(capture_write)
                    os.close(playback_read)
                self.assertEqual(feeder_errors, [])

    def test_reception_caller_evidence_public_fake(self):
        """Public incoming runner keeps old caller evidence despite assistant deltas."""
        from reception_history import ReceptionHistory, TranscriptArchive
        from urllib.request import urlopen

        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands = []

        def observe(_stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if not console.call or exercised or console.call["ai"].input_sent <= 3:
                return
            exercised = True
            peer = console.call["ai"]
            engine, original = peer.server.engine, peer.server.engine.send

            def capture(message):
                commands.append(json.loads(message))
                original(message)

            engine.send = capture

            def emit(event):
                engine.emit(event)

            def response(event):
                emit({"type": "response.event", "delegation_id": "evidence-window", "event": event})

            emit({"type": "session.delegation.created",
                  "delegation": {"id": "evidence-window", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "fixture-response"}})
            before = peer.ai.transcript_count
            evidence = "架空の搬入相談をお願いします。"
            emit({"type": "session.input_transcript.delta", "delta": evidence, "start_ms": 1, "end_ms": 2})
            for index in range(101):
                emit({"type": "session.output_transcript.delta", "delta": "。", "start_ms": 3, "end_ms": 4})
                if index % 16 == 15:
                    lab.wait_for(lambda: peer.ai.transcript_count >= before + index + 2, 4,
                                 "synthetic transcript batch not drained")
            lab.wait_for(lambda: peer.ai.transcript_count >= before + 102, 4,
                         "synthetic transcript window not filled")
            self.assertFalse(any(part["text"] == evidence for part in peer.ai.transcript_snapshot()))
            args = {"field": "purpose", "operation": "set", "value": "架空の搬入相談",
                    "revision": 0, "evidence": evidence, "question": "", "context_version": None}

            def receipt(call_id):
                return next((json.loads(item["item"]["output"]) for item in commands
                             if item.get("item", {}).get("call_id") == call_id), None)

            def propose(call_id, arguments):
                response({"type": "response.output_item.done", "item": {"type": "function_call",
                          "call_id": call_id, "name": "record_reception_update",
                          "arguments": json.dumps(arguments, ensure_ascii=False)}})
                lab.wait_for(lambda: receipt(call_id) is not None, 4, "synthetic reception receipt missing")
                return receipt(call_id)

            missing = propose("fixture-pending", {**args, "field": "name", "operation": "refuse",
                                                  "value": "", "evidence": "fixture-missing-evidence"})
            self.assertEqual((missing["status"], missing["result"]), ("pending", "error:evidence-pending"))
            returned = missing["context"]
            returned_caller = [part for part in returned["transcript"] if part["speaker"] == "caller"]
            self.assertEqual(len(returned_caller), 1, "retained caller evidence absent from receipt")
            self.assertEqual(returned_caller[0]["text"], evidence)
            self.assertEqual((returned_caller[0]["start_ms"], returned_caller[0]["end_ms"]), (1, 2))
            # The next proposal may use only the returned caller text and
            # version, not the test's hidden reference to the original text.
            returned_args = {"field": "purpose", "operation": "set", "value": args["value"],
                             "revision": returned["fields"]["purpose"]["revision"],
                             "evidence": returned_caller[0]["text"], "question": "",
                             "context_version": returned["version"]}
            rejected = propose("fixture-rejected", {**args, "value": {"private": "fixture-private-value"}})
            self.assertEqual(rejected["status"], "rejected")
            applied = propose("evidence-window-tool", returned_args)
            response({"type": "response.completed", "response": {"id": "fixture-response", "output": []}})
            self.assertEqual(applied["status"], "applied")
            self.assertTrue(applied["fields"]["purpose"].startswith("確認待ち:"))
            self.assertFalse(applied["reception_complete"])
            stopped.set()

        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "15"],
                                        observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            history = ReceptionHistory(self.history_directory)
            records = history.read()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["fields"]["purpose"]["state"], "pending")
            self.assertEqual(records[0]["fields"]["purpose"]["value"], "架空の搬入相談")
            archive = TranscriptArchive.read(self.history_directory, records[0]["call_record_id"])
            self.assertEqual(archive["status"], "saved")
            observation = archive["reception_observation"]
            self.assertEqual(observation["counts"],
                             {"pending_created": 1, "proposal_rejected": 1, "proposal_applied": 1})
            self.assertEqual(observation["rejections"], {"invalid_arguments": 1})
            self.assertEqual(observation["pending_reasons"], {"evidence_wait": 1})
            self.assertNotIn("fixture-private-value", json.dumps(observation, ensure_ascii=False))
            self.assertNotIn("fixture-missing-evidence", json.dumps(observation, ensure_ascii=False))

            # The public read endpoint returns the same call-bound observation
            # without needing a live service or any existing private history.
            port = lab.reserve_port(socket.SOCK_STREAM)
            with app._serve_console(SimpleNamespace(status=lambda: {}), port, history_store=history) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with urlopen(f'http://127.0.0.1:{port}/reception-history', timeout=3) as reply:
                        public_history = json.load(reply)
                    self.assertEqual(public_history["records"], records)
                    with urlopen(f'http://127.0.0.1:{port}/reception-transcript/{records[0]["call_record_id"]}',
                                 timeout=3) as reply:
                        public_archive = json.load(reply)
                    self.assertEqual(public_archive, archive)
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

            # Old archives do not acquire invented reasons. An invalid optional
            # observation is ignored without losing otherwise valid text.
            archive_file = self.history_directory / TranscriptArchive.DIRECTORY / (records[0]["call_record_id"] + ".jsonl")
            raw = archive_file.read_text(encoding="utf-8").splitlines()
            end = json.loads(raw[-1])
            self.assertEqual((end["type"], end["received_count"]), ("end", len(archive["fragments"])))
            end.pop("reception_observation")
            archive_file.write_text("\n".join([*raw[:-1], json.dumps(end)]) + "\n", encoding="utf-8")
            self.assertNotIn("reception_observation", TranscriptArchive.read(self.history_directory, records[0]["call_record_id"]))
            for invalid_observation in ({**observation, "unexpected": "fixture-private-value"},
                                        {**observation, "version": True}):
                end["reception_observation"] = invalid_observation
                archive_file.write_text("\n".join([*raw[:-1], json.dumps(end)]) + "\n", encoding="utf-8")
                invalid = TranscriptArchive.read(self.history_directory, records[0]["call_record_id"])
                self.assertEqual(invalid["status"], "saved")
                self.assertNotIn("reception_observation", invalid)
        finally:
            if manager:
                manager.close()
            caller.close()

    def test_reception_evidence_representation_counterfactual(self):
        """A fake backend can re-quote returned caller text without weakening evidence checks."""
        from reception_history import ReceptionHistory, TranscriptArchive

        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands = []

        def observe(_stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if not console.call or exercised or console.call["ai"].input_sent <= 3:
                return
            exercised = True
            peer = console.call["ai"]
            engine, original = peer.server.engine, peer.server.engine.send

            def capture(message):
                commands.append(json.loads(message))
                original(message)

            engine.send = capture
            def response(event):
                engine.emit({"type": "response.event", "delegation_id": "quote-fixture", "event": event})
            def receipt(call_id):
                return next((json.loads(item["item"]["output"]) for item in commands
                             if item.get("item", {}).get("call_id") == call_id), None)

            engine.emit({"type": "session.delegation.created",
                         "delegation": {"id": "quote-fixture", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "quote-first"}})
            caller_text = "\u6728\u6751\u3067\u3059\u3002"
            engine.emit({"type": "session.input_transcript.delta", "delta": caller_text, "start_ms": 1, "end_ms": 2})
            lab.wait_for(lambda: any(p["text"] == caller_text for p in peer.ai.transcript_snapshot()),
                         4, "synthetic caller text not retained")
            args = {"field": "name", "operation": "set", "value": "\u6728\u6751", "revision": 0,
                    "evidence": "\u540d\u524d\u306f\u6728\u6751\u3067\u3059\u3002",
                    "question": "", "context_version": None}
            response({"type": "response.output_item.done", "item": {"type": "function_call",
                      "call_id": "quote-different", "name": "record_reception_update",
                      "arguments": json.dumps(args, ensure_ascii=False)}})
            response({"type": "response.completed", "response": {"id": "quote-first", "output": []}})
            lab.wait_for(lambda: receipt("quote-different") is not None, 4, "pending receipt missing")
            first = receipt("quote-different")
            self.assertEqual(first["status"], "applied")
            self.assertEqual(first["context"]["fields"]["name"]["state"], "pending")
            self.assertEqual(first["candidate_provenance"]["quote_alignment"], "unverified")
            self.assertFalse(first["reception_complete"])
            self.assertEqual(first["context"]["backend_input_visibility"], "unknown")
            returned_caller = [p["text"] for p in first["context"]["transcript"] if p["speaker"] == "caller"]
            self.assertNotIn(args["evidence"], "".join(returned_caller))
            self.assertEqual(returned_caller.count(caller_text), 1)
            returned_quote = next(text for text in returned_caller if text == caller_text)
            lab.wait_for(lambda: any(c.get("type") == "response.create" for c in commands),
                         4, "local continuation not sent")

            # The same value is re-proposed using only the returned quote and
            # current revision/version. This is not a real provider observation.
            response({"type": "response.created", "response": {"id": "quote-second"}})
            response({"type": "response.output_item.done", "item": {"type": "function_call",
                      "call_id": "quote-returned", "name": "record_reception_update",
                      "arguments": json.dumps({**args, "evidence": returned_quote,
                          "revision": first["context"]["fields"]["name"]["revision"],
                          "context_version": first["context"]["version"]}, ensure_ascii=False)}})
            lab.wait_for(lambda: receipt("quote-returned") is not None, 4, "corrected receipt missing")
            second = receipt("quote-returned")
            self.assertEqual(second["status"], "applied")
            self.assertEqual(second["candidate_provenance"]["quote_alignment"], "matched")
            self.assertEqual(second["context"]["fields"]["name"]["state"], "pending")
            self.assertEqual(second["context"]["fields"]["name"]["value"], args["value"])
            self.assertFalse(second["reception_complete"])
            counts = peer.ai.delegation_observation()["counts"]
            self.assertEqual((counts["pending_created"], counts["evidence_matched"], counts["rust_accepted"]),
                             (0, 1, 2))
            response({"type": "response.completed", "response": {"id": "quote-second", "output": []}})
            stopped.set()

        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "15"],
                                        observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            records = ReceptionHistory(self.history_directory).read()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["fields"]["name"]["state"], "pending")
            self.assertEqual(records[0]["fields"]["name"]["value"], "\u6728\u6751")
            self.assertEqual(TranscriptArchive.read(self.history_directory, records[0]["call_record_id"])["status"],
                             "saved")
        finally:
            if manager:
                manager.close()
            caller.close()

    def test_rejected_backend_continuation_keeps_the_answered_call(self):
        """12/07 14:55: Live rejected a backend continuation and the answered call ended as media-fault."""
        from reception_history import ReceptionHistory

        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands, seen = [], {}

        def observe(_stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if not console.call or exercised or console.call["ai"].input_sent <= 3:
                return
            exercised = True
            peer = console.call["ai"]
            engine, original = peer.server.engine, peer.server.engine.send

            def capture(message):
                commands.append(json.loads(message))
                original(message)

            engine.send = capture
            def response(event):
                engine.emit({"type": "response.event", "delegation_id": "rejected-fixture", "event": event})

            engine.emit({"type": "session.delegation.created",
                         "delegation": {"id": "rejected-fixture", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "rejected-first"}})
            caller_text = "\u6728\u6751\u3067\u3059\u3002"
            engine.emit({"type": "session.input_transcript.delta", "delta": caller_text, "start_ms": 1, "end_ms": 2})
            lab.wait_for(lambda: any(p["text"] == caller_text for p in peer.ai.transcript_snapshot()),
                         4, "synthetic caller text not retained")
            args = {"field": "name", "operation": "set", "value": "\u6728\u6751", "revision": 0,
                    "evidence": caller_text, "question": "", "context_version": None}
            response({"type": "response.output_item.done", "item": {"type": "function_call",
                      "call_id": "rejected-call", "name": "record_reception_update",
                      "arguments": json.dumps(args, ensure_ascii=False)}})
            response({"type": "response.completed", "response": {"id": "rejected-first", "output": []}})
            lab.wait_for(lambda: any(c.get("type") == "response.create" for c in commands),
                         4, "local continuation not sent")
            continuation = next(c for c in commands if c.get("type") == "response.create")
            # Live answers the continuation with an error, as on the real call.
            engine.emit({"type": "error", "event_id": "rejected-event", "error": {
                "type": "invalid_request_error", "code": "conversation_already_has_active_response",
                "message": "Conversation already has an active response",
                "client_event_id": continuation["event_id"]}})
            lab.wait_for(lambda: getattr(peer.ai, "live_errors", None) or not peer.active, 4,
                         "rejected continuation neither recorded nor gated")
            seen["active"] = peer.active
            engine.emit({"type": "session.output_transcript.delta", "delta": "\u306f\u3044\u3002",
                         "start_ms": 3, "end_ms": 4})
            lab.wait_for(lambda: not peer.active or any(p["text"] == "\u306f\u3044\u3002"
                                                        for p in peer.ai.transcript_snapshot()),
                         4, "AI text after the rejection not retained")
            seen["still_active"] = peer.active
            stopped.set()

        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "15"],
                                        observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(seen, {"active": True, "still_active": True}, result)
            self.assertEqual(code, 0, result)
            records = ReceptionHistory(self.history_directory).read()
            self.assertEqual(len(records), 1)
            self.assertNotEqual(records[0]["end_reason"], "media-fault")
            diagnostic = records[0]["media_diagnostic"]
            self.assertIsNone(diagnostic["first_error"])
            self.assertEqual([(e["client_command"], e["type"], e["code"], e["message"])
                              for e in diagnostic["live_errors"]],
                             [("response.create", "invalid_request_error", "conversation_already_has_active_response",
                               "Conversation already has an active response")])
        finally:
            if manager:
                manager.close()
            caller.close()

    def test_handoff_incomplete_while_caller_speaks_keeps_the_answered_call(self):
        """12/07 15:41: Live sent an uncorrelated "Responses handoff incomplete." while a backend
        response was running and the caller spoke; the answered call ended as media-fault."""
        from reception_history import ReceptionHistory

        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands, seen = [], {}

        def observe(_stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if not console.call or exercised or console.call["ai"].input_sent <= 3:
                return
            exercised = True
            peer = console.call["ai"]
            engine, original = peer.server.engine, peer.server.engine.send

            def capture(message):
                commands.append(json.loads(message))
                original(message)

            engine.send = capture
            def response(event):
                engine.emit({"type": "response.event", "delegation_id": "handoff-fixture", "event": event})

            engine.emit({"type": "session.delegation.created",
                         "delegation": {"id": "handoff-fixture", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "handoff-running"}})
            # The caller starts a new turn while the backend is still responding.
            caller_text = "\u3044\u3048\u3001\u5927\u4e08\u592b\u3067\u3059"
            engine.emit({"type": "session.input_transcript.delta", "delta": caller_text, "start_ms": 1, "end_ms": 2})
            engine.emit({"type": "error", "event_id": "handoff-event", "error": {
                "type": "invalid_request_error", "code": "invalid_request_error",
                "message": "Responses handoff incomplete."}})
            lab.wait_for(lambda: getattr(peer.ai, "live_errors", None) or not peer.active, 4,
                         "handoff error neither recorded nor gated")
            seen["active"] = peer.active
            lab.wait_for(lambda: any(p["text"] == caller_text for p in peer.ai.transcript_snapshot()),
                         4, "caller text not retained")
            # The running response still completes and is continued.
            args = {"field": "name", "operation": "set", "value": "\u6728\u6751", "revision": 0,
                    "evidence": caller_text, "question": "", "context_version": None}
            response({"type": "response.output_item.done", "item": {"type": "function_call",
                      "call_id": "handoff-call", "name": "record_reception_update",
                      "arguments": json.dumps(args, ensure_ascii=False)}})
            response({"type": "response.completed", "response": {"id": "handoff-running", "output": []}})
            lab.wait_for(lambda: not peer.active or any(c.get("type") == "response.create" for c in commands),
                         4, "handoff not completed")
            seen["continued"] = peer.active and any(c.get("type") == "response.create" for c in commands)
            stopped.set()

        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "15"],
                                        observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(seen, {"active": True, "continued": True}, result)
            self.assertEqual(code, 0, result)
            records = ReceptionHistory(self.history_directory).read()
            self.assertNotEqual(records[0]["end_reason"], "media-fault")
            diagnostic = records[0]["media_diagnostic"]
            self.assertIsNone(diagnostic["first_error"])
            self.assertEqual([(e["branch"], e["client_command"], e["message"]) for e in diagnostic["live_errors"]],
                             [("server_error", "unknown", "Responses handoff incomplete.")])
        finally:
            if manager:
                manager.close()
            caller.close()

    def test_live_connection_lost_mid_call_reconnects_once_through_the_runner(self):
        """The Live connection is lost during an answered call: the runner connects once more,
        the new session continues without greeting again, and the call goes on."""
        caller = AudioCaller()
        servers = [app.LoopbackLiveServer("prompt"), app.LoopbackLiveServer("prompt")]
        startups, attempts, dropped, consoles = [], [], [], []
        manager = None
        for index, server in enumerate(servers):
            def wire(message, server=server, send=server.engine.send, index=index):
                event = json.loads(message)
                if event["type"] == "session.start":
                    startups.append((index, event["session"]))
                send(message)
                if (index == 0 and event["type"] == "session.input_audio.append" and
                        len(server.engine.inputs) == 5 and not dropped):
                    dropped.append(True)
                    threading.Thread(target=server.abort, daemon=True).start()
            server.engine.send = wire
        def connector(**options):
            attempts.append(options)
            self.assertEqual(options["api_key"], "synthetic-key")
            server = servers[len(attempts) - 1]
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{server.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            return ai
        def observe(stage, console):
            nonlocal manager
            if not consoles: consoles.append(console)
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
        try:
            argv = self.live_arguments()
            argv[argv.index("--max-elapsed") + 1] = "12"
            argv[argv.index("--max-usage-seconds") + 1] = "100"
            capture = io.StringIO()
            with redirect_stdout(capture):
                live_trial.main(argv, connector=connector, stdin=io.StringIO("synthetic-key\n"), observer=observe)
            result = json.loads(capture.getvalue().splitlines()[-1])
            self.assertEqual(dropped, [True])
            self.assertEqual((len(attempts), result["connection_attempts"]), (2, 2), result)
            self.assertEqual([index for index, _ in startups], [0, 1])
            self.assertIn("input", startups[0][1])       # the greeting, once
            self.assertNotIn("input", startups[1][1])    # not again on the new session
            self.assertIn("session.instructions.append", list(servers[1].commands))
            diagnostic = result["media_diagnostic"]
            self.assertEqual(diagnostic["live_recovery"]["result"], "reconnected", result)
            self.assertEqual(diagnostic["live_recovery"]["cause"], "live-receive")
            self.assertNotEqual(result.get("end_reason"), "media-fault", result)
            self.assertIsNone(diagnostic["first_error"], result)
            self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
            # The lost session reported no usage: the call's usage is unknown, not zero.
            self.assertIsNone(result["usage_seconds"])
            self.assertGreater(len(servers[1].engine.inputs), 0)  # caller audio reaches the new session
        finally:
            if manager: manager.close()
            caller.close()
            for server in servers:
                server.close()

    def test_reception_candidate_history_compatibility(self):
        """Old records remain readable; candidate metadata follows the Rust revision."""
        import copy
        from reception_history import ReceptionHistory

        store = ReceptionHistory(self.history_directory)
        empty = {field: {"state": "missing", "value": "", "revision": 0}
                 for field in ("name", "purpose", "callback")}
        old = {"call_record_id": str(uuid.uuid4()), "observed_at": "fixture", "source": "mock",
               "end_reason": "local-end", "end_status": "ended", "snapshot": "terminal",
               "fields": copy.deepcopy(empty)}
        store.save(old)
        self.assertEqual(store.read(), [old])
        active = {"call_record_id": str(uuid.uuid4()), "observed_at": "fixture", "source": "mock",
                  "end_reason": ReceptionHistory.ACTIVE_REASON, "end_status": "unconfirmed",
                  "snapshot": "last-observed", "fields": copy.deepcopy(empty)}
        active["fields"]["purpose"] = {"state": "pending", "value": "架空の相談", "revision": 1}
        active["candidate_provenance"] = {"purpose": {
            "origin": "ai", "quote_alignment": "unverified", "revision": 1,
            "connection_generation": 1, "ai_segment_id": "fixture-segment"}}
        store.save(active)
        store.set_handling(active["call_record_id"], "in_progress", 0)
        invalid = copy.deepcopy(active)
        invalid["candidate_provenance"]["purpose"]["revision"] = 2
        with self.assertRaises(ValueError):
            store.save(invalid)
        terminal = copy.deepcopy(active)
        terminal.update(end_reason="local-end", end_status="ended", snapshot="terminal")
        store.save(terminal)
        records = store.read()
        self.assertEqual(records[0], old)
        self.assertEqual(records[1]["candidate_provenance"], active["candidate_provenance"])
        self.assertEqual(records[1]["handling"], {"status": "in_progress", "revision": 1})
        conflicting = copy.deepcopy(terminal)
        conflicting["fields"]["purpose"]["value"] = "別の架空値"
        with self.assertRaises(ValueError):
            store.save(conflicting)
        self.assertEqual(store.read(), records)

    def test_reception_unverified_candidate_public_fake(self):
        """Tool output -> Rust pending -> correction/confirmation -> private history."""
        from reception_history import ReceptionHistory, TranscriptArchive
        from urllib.request import urlopen

        caller, manager, exercised = AudioCaller(), None, False
        commands = []

        def observe(_stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if not console.call or exercised or console.call["ai"].input_sent <= 3:
                return
            exercised = True
            peer = console.call["ai"]
            peer.ai.reception_complete_hook = None
            engine, original = peer.server.engine, peer.server.engine.send

            def capture(message):
                commands.append(json.loads(message))
                original(message)
            engine.send = capture
            def response(event):
                engine.emit({"type": "response.event", "delegation_id": "candidate-fixture", "event": event})
            def say(text, speaker="caller"):
                engine.emit({"type": "session.input_transcript.delta" if speaker == "caller"
                             else "session.output_transcript.delta",
                             "delta": text, "start_ms": 1, "end_ms": 2})
                lab.wait_for(lambda: any(part["text"] == text for part in peer.ai.transcript_snapshot()),
                             4, "synthetic transcript not retained")
            def proposal(tool, field, operation, value, revision, evidence, *, question="", context_version=None):
                args = dict(field=field, operation=operation, value=value, revision=revision,
                            evidence=evidence, question=question, context_version=context_version)
                event = {"type": "response.output_item.done", "item": {"type": "function_call",
                         "call_id": tool, "name": "record_reception_update",
                         "arguments": json.dumps(args, ensure_ascii=False)}}
                response(event)
                output = lambda: [json.loads(item["item"]["output"]) for item in commands
                                  if item.get("item", {}).get("call_id") == tool]
                lab.wait_for(lambda: len(output()) == 1, 4, "synthetic candidate receipt missing")
                return output()[0], event

            engine.emit({"type": "session.delegation.created",
                         "delegation": {"id": "candidate-fixture", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "candidate-response"}})
            lab.wait_for(lambda: peer.completion_observation()["live_input_voiced_frames"] > 0,
                         4, "synthetic voiced input not observed")
            audio_only, _ = proposal("candidate-audio-only", "callback", "set", "架空の連絡先", 0,
                                     "架空の連絡先を伝えます。")
            self.assertEqual((audio_only["status"], audio_only["candidate_provenance"]["quote_alignment"]),
                             ("applied", "unverified"))
            self.assertEqual(audio_only["context"]["caller_sequence"], 0)
            self.assertFalse(audio_only["reception_complete"])
            say("名前は仮名です。架空の荷物の相談です。")
            name, duplicate_event = proposal("candidate-name", "name", "set", "仮名", 0, "名前は仮名でございます。")
            self.assertEqual((name["status"], name["context"]["fields"]["name"]["state"]),
                             ("applied", "pending"))
            self.assertEqual(name["candidate_provenance"]["quote_alignment"], "unverified")
            self.assertEqual(name["history_save"], "saved")
            self.assertFalse(name["reception_complete"])
            active = console.history_store.read()[0]
            self.assertEqual(active["fields"]["name"]["value"], "仮名")
            self.assertEqual(active["candidate_provenance"]["name"]["quote_alignment"], "unverified")
            response(duplicate_event)
            lab.wait_for(lambda: peer.ai.delegation_observation()["counts"]["duplicate_function_call"] == 1,
                         4, "duplicate was not observed")
            self.assertEqual(sum(item.get("item", {}).get("call_id") == "candidate-name" for item in commands), 1)
            purpose, _ = proposal("candidate-purpose", "purpose", "set", "架空の荷物相談", 0,
                                  "架空の搬入相談をお願いしたいです。")
            self.assertEqual(purpose["candidate_provenance"]["quote_alignment"], "unverified")
            stale, _ = proposal("candidate-old-revision", "purpose", "set", "別の値", 0, "架空の話")
            self.assertEqual((stale["status"], stale["result"]), ("rejected", "error:revision"))
            rematched, _ = proposal("candidate-purpose-rematch", "purpose", "set", "架空の荷物相談", 1,
                                    "架空の荷物の相談です。", context_version=purpose["context"]["version"])
            self.assertEqual((rematched["status"], rematched["candidate_provenance"]["quote_alignment"]),
                             ("applied", "matched"))

            # A single affirmative to a different question must not confirm
            # the unmatched name candidate, even if the backend proposes it.
            say("資料は郵送しますか。", "assistant")
            say("はい。")
            target_refresh, _ = proposal("candidate-target-refresh", "name", "review", "", 1, "はい。")
            self.assertEqual(target_refresh["result"], "error:context")
            rematched_unrelated, _ = proposal("candidate-rematched-unrelated", "purpose", "confirm", "", 1, "はい。",
                                              question="用件の確認", context_version=target_refresh["context"]["version"])
            self.assertEqual((rematched_unrelated["status"], rematched_unrelated["result"]),
                             ("rejected", "error:confirmation-evidence"))
            unrelated, _ = proposal("candidate-unrelated", "name", "confirm", "", 1, "はい。",
                                    question="名前の確認", context_version=target_refresh["context"]["version"])
            self.assertEqual((unrelated["status"], unrelated["result"]),
                             ("rejected", "error:confirmation-evidence"))
            self.assertEqual(unrelated["context"]["fields"]["name"]["state"], "pending")

            # Repeated short replies after different questions cannot confirm a field.
            say("お名前を確認します。", "assistant")
            say("はい。")
            say("資料は郵送しますか。", "assistant")
            say("はい。")
            refresh, _ = proposal("candidate-refresh", "name", "review", "", 1, "はい。")
            self.assertEqual(refresh["result"], "error:context")
            ambiguous, _ = proposal("candidate-ambiguous", "name", "confirm", "", 1, "はい。",
                                    question="名前の確認", context_version=refresh["context"]["version"])
            self.assertEqual((ambiguous["status"], ambiguous["reason"]), ("rejected", "caller evidence ambiguous"))
            self.assertEqual(ambiguous["context"]["fields"]["name"]["state"], "pending")
            self.assertFalse(console.reception_ready(console.call["control_port"]))

            old_version = ambiguous["context"]["version"]
            correction = "架空の搬入について相談したいです。"
            say(correction)
            stale_context, _ = proposal("candidate-stale-context", "purpose", "set", "搬入の相談", 1,
                                        correction, context_version=old_version)
            self.assertEqual(stale_context["result"], "error:context")
            returned = next(part["text"] for part in stale_context["context"]["transcript"]
                            if part["speaker"] == "caller" and part["text"] == correction)
            corrected, _ = proposal("candidate-corrected", "purpose", "set", "架空の搬入相談", 1, returned,
                                    context_version=stale_context["context"]["version"])
            self.assertEqual((corrected["status"], corrected["candidate_provenance"]["quote_alignment"]),
                             ("applied", "matched"))
            self.assertEqual(corrected["context"]["fields"]["purpose"]["revision"], 2)

            question = "お名前は仮名でよろしいですか。"
            say(question, "assistant")
            say("その通りです、でも違います。")
            refresh, _ = proposal("candidate-reservation-refresh", "name", "review", "", 1, "その通りです")
            self.assertEqual(refresh["result"], "error:context")
            cropped, _ = proposal("candidate-reservation-crop", "name", "confirm", "", 1, "その通りです",
                                  question=question, context_version=refresh["context"]["version"])
            self.assertEqual((cropped["status"], cropped["result"]),
                             ("rejected", "error:confirmation-evidence"))
            self.assertEqual(cropped["context"]["fields"]["name"]["state"], "pending")
            self.assertFalse(cropped["reception_complete"])

            answer = "はい、仮名で間違いありません。"
            say(question, "assistant")
            say(answer)
            refresh, _ = proposal("candidate-confirm-refresh", "name", "review", "", 1, answer)
            self.assertEqual(refresh["result"], "error:context")
            confirmed, _ = proposal("candidate-confirm", "name", "confirm", "", 1, answer,
                                    question=question, context_version=refresh["context"]["version"])
            self.assertEqual(confirmed["context"]["fields"]["name"]["state"], "confirmed")
            self.assertEqual(confirmed["candidate_provenance"]["quote_alignment"], "unverified")
            self.assertFalse(confirmed["reception_complete"])
            self.assertFalse(console.reception_ready(console.call["control_port"]))
            response({"type": "response.completed", "response": {"id": "candidate-response", "output": []}})
            console.action({"action": "hangup", **console.status()["binding"]}, browser=True)

        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "20"], observe)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            history = ReceptionHistory(self.history_directory)
            records = history.read()
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(record["end_status"], "ended")
            self.assertEqual(record["fields"]["name"]["state"], "confirmed")
            self.assertEqual(record["candidate_provenance"]["name"]["quote_alignment"], "unverified")
            self.assertEqual(record["fields"]["purpose"]["state"], "pending")
            self.assertEqual(record["candidate_provenance"]["purpose"]["quote_alignment"], "matched")
            self.assertEqual(record["fields"]["callback"]["state"], "pending")
            self.assertEqual(record["candidate_provenance"]["callback"]["quote_alignment"], "unverified")
            archive = TranscriptArchive.read(self.history_directory, record["call_record_id"])
            self.assertEqual(archive["status"], "saved")
            port = lab.reserve_port(socket.SOCK_STREAM)
            with app._serve_console(SimpleNamespace(status=lambda: {}), port, history_store=history) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with urlopen(f"http://127.0.0.1:{port}/reception-history", timeout=3) as reply:
                        self.assertEqual(json.load(reply)["records"], records)
                    with urlopen(f'http://127.0.0.1:{port}/reception-transcript/{record["call_record_id"]}',
                                 timeout=3) as reply:
                        self.assertEqual(json.load(reply), archive)
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())
        finally:
            if manager:
                manager.close()
            caller.close()

    def test_reception_caller_evidence_outlives_display_window(self):
        """Synthetic caller evidence stays bounded independently of assistant deltas."""
        from check_voice_contract import MemoryTransport

        evidence = "架空の来訪相談です。"

        def exercise(*, outputs=101, semantic=True, duplicate=False, caller_overflow=False,
                     cleared=False, stale=False, confirm=False, split=False, interleave=False,
                     duplicate_after_display=False, oversized=False, return_context=False, altered=False,
                     duplicate_after_overflow=False, boundary_after_overflow=False, after_clear=False):
            transport = MemoryTransport([{"type": "session.started", "session": {"id": "fixture"}}])
            adapter = app.OpenAILiveAdapter(transport)
            adapter.start(backend_model="fixture")
            adapter.receive()
            console = trial.IncomingConsole.__new__(trial.IncomingConsole)
            console.call_record_id, console.generation = str(uuid.uuid4()), 1
            console.transcript_generation = 1
            console.lock, console.action_lock = threading.RLock(), threading.RLock()
            console.cancel, console.call = threading.Event(), None
            console.reception_audit_enabled = False
            console.reception_confirmations = {}
            console.reception_saved_live, console.history_save, console.summary = False, "not-attempted", None
            console.history_store = Mock()
            console.live_mode = False
            peer = SimpleNamespace(ai=adapter)
            console.resources = {"ai": peer, "bridge": SimpleNamespace(poll=lambda: None), "control_port": 1234}
            snapshot = trial.IncomingConsole.parse_reception("missing:0:- missing:0:- missing:0:-")
            retained, commands, scope = deque(maxlen=100), [], {"revision": 0, "boundary": 0}

            def control(_port, command):
                parts = command.split()
                verb = parts[0]
                if verb == "RINIT":
                    return "reception:ready"
                if verb == "RFRAG":
                    retained.append((int(parts[4]), bytes.fromhex(parts[5]).decode("utf-8")))
                    return "fragment:retained"
                if verb == "RCLEAR":
                    retained.clear()
                    return "reception:cleared"
                if verb == "RSCOPE":
                    return f"{scope['revision']}:{scope['boundary']}:0"
                if verb == "RCONTEXT":
                    return f"0:{retained[-1][0] if retained else 0}:0"
                if verb == "RREADY":
                    return "reception:not-ready"
                if verb in {"RAPPLYL", "RAPPLYS"}:
                    if parts[9] == "-":
                        self.assertEqual((verb, parts[10]), ("RAPPLYL", "-"))
                    else:
                        spans = [tuple(map(int, span.split(":"))) for span in parts[9].split(",")]
                        by_sequence = dict(retained)
                        actual = "".join(by_sequence[seq][start:end] for seq, start, end in spans)
                        self.assertEqual(actual, bytes.fromhex(parts[10]).decode("utf-8"))
                    value = bytes.fromhex(parts[11]).decode("utf-8") if parts[11] != "-" else ""
                    new_revision = scope["revision"] + 1
                    snapshot["fields"]["purpose"] = {"state": "pending", "value": value, "revision": new_revision}
                    snapshot["labels"]["purpose"] = "確認待ち: " + value
                    snapshot["revisions"]["purpose"] = new_revision
                    commands.append(verb)
                    return f"applied:{new_revision}:pending:fixture"
                raise AssertionError("unexpected synthetic control command")

            def emit(kind, text):
                transport.events.append({"type": "session.input_transcript.delta" if kind == "caller"
                                         else "session.output_transcript.delta",
                                         "delta": text, "start_ms": 1, "end_ms": 2})
                adapter.receive()

            with patch.object(lab, "send_control", side_effect=control), \
                    patch.object(console, "read_reception", return_value=snapshot):
                console.setup_reception(peer, 1234)
                if split:
                    emit("caller", "架空の来訪")
                    if interleave:
                        emit("assistant", "、")
                    emit("caller", "相談です。")
                else:
                    emit("caller", evidence)
                if duplicate:
                    emit("assistant", "、")
                    emit("caller", evidence)
                for _ in range(outputs):
                    emit("assistant", "。")
                if oversized:
                    emit("assistant", "x" * 8192)
                if duplicate_after_display:
                    emit("caller", evidence)
                if caller_overflow:
                    for index in range(100):
                        emit("caller", "追加" + str(index))
                if duplicate_after_overflow:
                    if boundary_after_overflow:
                        scope.update(revision=1, boundary=adapter.transcript_count)
                        snapshot["fields"]["purpose"]["revision"] = 1
                        snapshot["revisions"]["purpose"] = 1
                    emit("caller", evidence)
                if stale:
                    scope.update(revision=1, boundary=adapter.transcript_count)
                    snapshot["fields"]["purpose"]["revision"] = 1
                    snapshot["revisions"]["purpose"] = 1
                if cleared:
                    console.clear_transcript({"call_record_id": console.call_record_id,
                                              "connection_generation": 1})
                    if after_clear:
                        emit("caller", evidence)
                args = {"field": "purpose", "operation": "confirm" if confirm else "set",
                        "value": "" if confirm else "架空の相談", "revision": scope["revision"],
                        "evidence": evidence + "改変" if altered else evidence, "question": "確認" if confirm else "",
                        "context_version": 0 if confirm else None}
                if semantic:
                    args["_semantic"] = True
                if confirm:
                    adapter._reception_context_delivered = (console.call_record_id, adapter.ai_segment_id, 0)
                result = adapter.reception_proposal("fixture-delegation", "fixture-tool", args)
                if return_context:
                    return result
                return result["status"], len(commands), len(adapter.transcript_snapshot())

        for count, semantic in ((98, True), (101, True), (101, False)):
            with self.subTest(outputs=count, semantic=semantic):
                status, applied, displayed = exercise(outputs=count, semantic=semantic)
                self.assertEqual((status, applied), ("applied", 1))
                self.assertLessEqual(displayed, 100)
        self.assertEqual(exercise(split=True)[:2], ("applied", 1))
        for options in ({"split": True, "interleave": True}, {"outputs": 0, "altered": True}):
            candidate = exercise(**options, return_context=True)
            self.assertEqual(candidate["status"], "applied")
            self.assertEqual(candidate["candidate_provenance"]["quote_alignment"], "unverified")
        self.assertEqual(exercise(duplicate=True)[:2], ("rejected", 0))
        for semantic in (True, False):
            with self.subTest(semantic=semantic, duplicate_after_display=True):
                self.assertEqual(exercise(semantic=semantic, duplicate_after_display=True)[:2], ("rejected", 0))
        overflow = exercise(caller_overflow=True, return_context=True)
        self.assertEqual((overflow["status"], overflow["candidate_provenance"]["quote_alignment"]),
                         ("applied", "unverified"))
        for semantic in (True, False):
            with self.subTest(semantic=semantic, duplicate_after_overflow=True):
                evicted_duplicate = exercise(caller_overflow=True, duplicate_after_overflow=True,
                                             return_context=True, semantic=semantic)
                self.assertEqual(evicted_duplicate["status"], "applied" if semantic else "pending")
                if semantic:
                    self.assertEqual(evicted_duplicate["candidate_provenance"]["quote_alignment"], "unverified")
                self.assertEqual(evicted_duplicate["candidates"], [])
                self.assertEqual(exercise(caller_overflow=True, duplicate_after_overflow=True,
                                          boundary_after_overflow=True, semantic=semantic)[:2], ("applied", 1))
        self.assertEqual(exercise(cleared=True)[:2], ("pending", 0))
        self.assertEqual(exercise(caller_overflow=True, cleared=True, after_clear=True)[:2], ("applied", 1))
        self.assertEqual(exercise(stale=True)[:2], ("rejected", 0))
        self.assertEqual(exercise(confirm=True)[:2], ("pending", 0))
        outside = exercise(outputs=0, oversized=True, return_context=True)
        self.assertEqual(outside["status"], "applied")
        self.assertEqual(outside["candidate_provenance"]["quote_alignment"], "unverified")
        self.assertFalse(any(part["text"] == evidence for part in outside["context"]["transcript"]))
        self.assertLessEqual(sum(len(part["text"]) for part in outside["context"]["transcript"]), 8192)
        ambiguous = exercise(outputs=0, oversized=True, duplicate_after_display=True, return_context=True)
        self.assertEqual((ambiguous["status"], ambiguous["reason"]),
                         ("rejected", "caller evidence ambiguous"))
        self.assertEqual(sum(part["text"] == evidence for part in ambiguous["context"]["transcript"]), 1)

        # Existing caller-visible clear and failure/locking boundaries remain intact.
        import check_api_setup
        check_api_setup.transcript_clear_checks(self)

    def test_reception_rust_control_failure_is_observed_as_unknown(self):
        from check_voice_contract import MemoryTransport
        adapter = app.OpenAILiveAdapter(MemoryTransport([
            {"type": "session.started", "session": {"id": "fixture"}},
            {"type": "session.input_transcript.delta", "delta": "青木です", "start_ms": 1, "end_ms": 2},
        ]))
        adapter.start(backend_model="fixture"); adapter.receive(); adapter.receive()
        console = trial.IncomingConsole.__new__(trial.IncomingConsole)
        console.call_record_id, console.generation, console.lock = str(uuid.uuid4()), 1, threading.RLock()
        console.reception_audit_enabled = False
        peer = SimpleNamespace(ai=adapter)
        snapshot = {"labels": {field: "未取得" for field in ("name", "purpose", "callback")},
                    "revisions": {field: 0 for field in ("name", "purpose", "callback")}}
        def control(_port, command):
            if command.startswith("RINIT "): return "reception:ready"
            if command.startswith("RSCOPE "): return "0:0:0"
            if command.startswith("RAPPLYS "): raise OSError("private-control-error")
            raise AssertionError("unexpected fixture command")
        with patch.object(lab, "send_control", side_effect=control), patch.object(console, "read_reception", return_value=snapshot):
            console.setup_reception(peer, 1234)
            with self.assertRaises(OSError):
                adapter.reception_proposal("d", "c", dict(field="name", operation="set", value="青木", revision=0, evidence="青木です"))
        observation = adapter.delegation_observation()
        self.assertEqual(observation["counts"]["evidence_matched"], 1)
        self.assertEqual(observation["counts"]["rust_result_unknown"], 1)
        self.assertEqual(observation["stages"]["rust"], "unknown")
        self.assertNotIn("private-control-error", json.dumps(observation))
        self.assertNotIn("青木", json.dumps(observation, ensure_ascii=False))

        # The same control boundary can write RAPPLYS and then fail to decode
        # its reply. A valid tool proposal must not be reported as bad model
        # arguments when the Rust operation may already have been applied.
        def corrupt_control(_port, command):
            if command.startswith("RINIT "): return "reception:ready"
            if command.startswith("RSCOPE "): return "0:0:0"
            if command.startswith("RAPPLYS "):
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "synthetic reply")
            raise AssertionError("unexpected fixture command")
        def put(event):
            adapter.transport.events.append(event)
            return adapter.receive()
        def response(event):
            return put({"type": "response.event", "delegation_id": "d", "event": event})
        with patch.object(lab, "send_control", side_effect=corrupt_control), patch.object(console, "read_reception", return_value=snapshot):
            put({"type": "session.delegation.created", "delegation": {"id": "d", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "r"}})
            args = dict(field="name", operation="set", value="青木", revision=0, evidence="青木です", question="")
            # The backend is answered "unknown" (never a rejection, which could be
            # false), so its handoff completes; the call goes on.
            self.assertEqual(response({"type": "response.output_item.done", "item": {"type": "function_call",
                "call_id": "decode", "name": "propose_reception_update",
                "arguments": json.dumps(args, ensure_ascii=False)}}).kind, "control")
            adapter.stop_audio()
            response({"type": "response.completed", "response": {"id": "r", "output": []}})
        observation = adapter.delegation_observation()
        self.assertEqual(observation["counts"]["rust_result_unknown"], 2)
        self.assertEqual(observation["rejections"]["invalid_arguments"], 0)
        self.assertEqual(observation["counts"]["proposal_rejected"], 0)
        self.assertEqual(observation["stages"]["rust"], "unknown")
        outputs = [json.loads(e["item"]["output"]) for e in adapter.transport.sent if e["type"] == "response.item.create"]
        self.assertEqual([(o["status"], o["reason"]) for o in outputs], [("unknown", "reception result unknown")])
        self.assertFalse(any(event["type"] == "response.create" for event in adapter.transport.sent))

    def test_reception_unknown_control_reply_does_not_fabricate_rejection(self):
        from check_voice_contract import MemoryTransport
        for reply in ('', 'unexpected-reply', 'applied:', 'error:', None):
            with self.subTest(reply=reply):
                transport = MemoryTransport([
                    {'type': 'session.started', 'session': {'id': 'fixture'}},
                    {'type': 'session.input_transcript.delta', 'delta': '青木です', 'start_ms': 1, 'end_ms': 2},
                ])
                adapter = app.OpenAILiveAdapter(transport)
                adapter.start(backend_model='fixture'); adapter.receive(); adapter.receive()
                console = trial.IncomingConsole.__new__(trial.IncomingConsole)
                console.call_record_id, console.generation, console.lock = str(uuid.uuid4()), 1, threading.RLock()
                console.reception_audit_enabled = False
                console.reception_saved_live, console.history_save = False, 'not-attempted'
                console.reception_confirmations = {}
                snapshot = trial.IncomingConsole.parse_reception('missing:0:- missing:0:- missing:0:-')
                def control(_port, command):
                    if command.startswith('RINIT '): return 'reception:ready'
                    if command.startswith('RSCOPE '): return '0:0:0'
                    if command.startswith('RAPPLYS '):
                        if reply is None:
                            raise TimeoutError('synthetic response timeout')
                        return reply
                    if command.startswith('RREADY '): return 'reception:not-ready'
                    raise AssertionError('unexpected fixture command')
                def emit(event):
                    transport.events.append(event)
                    return adapter.receive()
                def response(event):
                    return emit({'type': 'response.event', 'delegation_id': 'd', 'event': event})
                with patch.object(lab, 'send_control', side_effect=control), \
                        patch.object(console, 'read_reception', return_value=snapshot):
                    console.setup_reception(SimpleNamespace(ai=adapter), 1234)
                    emit({'type': 'session.delegation.created', 'delegation': {'id': 'd', 'target': 'responses'}})
                    response({'type': 'response.created', 'response': {'id': 'r'}})
                    args = dict(field='name', operation='set', value='青木', revision=0, evidence='青木です', question='')
                    # Answered as "unknown", not as a fabricated rejection; the call goes on.
                    self.assertEqual(response({'type': 'response.output_item.done', 'item': {'type': 'function_call',
                        'call_id': 'c', 'name': 'propose_reception_update',
                        'arguments': json.dumps(args, ensure_ascii=False)}}).kind, 'control')
                    adapter.stop_audio()
                    response({'type': 'response.completed', 'response': {'id': 'r'}})
                observed = adapter.delegation_observation()
                self.assertEqual(observed['counts']['rust_result_unknown'], 1)
                self.assertEqual(observed['counts']['proposal_rejected'], 0)
                self.assertEqual(observed['counts']['receipt_sent'], 1)
                outputs = [json.loads(e['item']['output']) for e in transport.sent if e['type'] == 'response.item.create']
                self.assertEqual([o['status'] for o in outputs], ['unknown'])
                self.assertFalse(any(event['type'] == 'response.create' for event in transport.sent))
                self.assertEqual(console.history_save, 'not-attempted')

    def test_incoming_responses_and_firefox_worklet_share_local_and_pjsip_call(self):
        self.browser_reception_cases(live=False)

    def test_live_public_incoming_local_ws_and_firefox_worklet_share_one_call(self):
        self.browser_reception_cases(live=True)
        # Run the same caller, receipt, handoff and target-end assertions through
        # the new local UI entry, not a parallel mock runner.
        self.test_ui_setup_public_runner_same_call()

    def pipewire_owned_cleanup_checks(self):
        """No real audio: failure paths must still attempt every owned cleanup."""
        import check_pipewire_routes as routes
        for case in ("unload-timeout", "load-timeout", "inventory-failure", "terminate", "wait", "stream-close", "missing-index", "reused-id"):
            with self.subTest(pipewire_cleanup=case):
                owned, unloaded, processes = {}, [], []
                foreign = {"index": 70, "name": "module-null-sink", "argument": "sink_name=other_work"}
                near_match = {"index": 71, "name": "module-null-sink", "argument": "sink_name=dm_poc_42_42_caller_unrelated"}
                created = 0

                def run(command, **options):
                    nonlocal created
                    if command[:3] == ["pactl", "--format=json", "info"]:
                        # End the measurement before real processes for module-only cases.
                        if created == 3 and case == "reused-id":
                            owned["1"] = {"index": 1, "name": "module-other", "argument": "foreign-resource"}
                        sink = "changed" if created == 3 and case == "unload-timeout" else "original"
                        value = {"default_sink_name": sink, "default_source_name": "source"}
                    elif command[:3] == ["pactl", "--format=json", "list"]:
                        if command[-1] == "modules":
                            if created and case == "inventory-failure":
                                raise subprocess.TimeoutExpired(command, 5)
                            value = [foreign, near_match, *owned.values()]
                            if case == "missing-index":
                                value = [{key: val for key, val in item.items() if key != "index"} for item in value]
                        else:
                            value = []
                    elif command == ["pactl", "list", "short", "modules"]:
                        rows = [foreign, near_match, *owned.values()]
                        return subprocess.CompletedProcess(command, 0, "".join(
                            f'{item["index"]}\t{item["name"]}\t{item["argument"]}\t\n' for item in rows))
                    elif command[:2] == ["pactl", "load-module"]:
                        created += 1
                        owned[str(created)] = {"index": created, "name": command[2], "argument": " ".join(command[3:])}
                        if created == 3 and case in {"load-timeout", "inventory-failure"}:
                            raise subprocess.TimeoutExpired(command, 5)
                        return subprocess.CompletedProcess(command, 0, str(created))
                    elif command[:2] == ["pactl", "unload-module"]:
                        module = command[-1]
                        unloaded.append(module)
                        if module == "3" and case == "unload-timeout":
                            raise subprocess.TimeoutExpired(command, 5)
                        owned.pop(module)
                        return subprocess.CompletedProcess(command, 0, "")
                    else:
                        raise AssertionError(command)
                    return subprocess.CompletedProcess(command, 0, json.dumps(value))

                def launch(*_args, **_options):
                    process = Mock()
                    process.pid, process.returncode = 900000 + len(processes), None
                    process.poll.return_value = None
                    def waited(*_args, **_kwargs):
                        process.returncode = 0
                        process.poll.return_value = 0
                        return 0
                    process.wait.side_effect = waited
                    process.stdin = Mock() if not processes else None
                    process.stdout = Mock()
                    if not processes:
                        if case == "terminate": process.terminate.side_effect = OSError("fake terminate failure")
                        if case == "wait": process.wait.side_effect = subprocess.TimeoutExpired("fake", 2)
                        if case == "stream-close": process.stdin.close.side_effect = BrokenPipeError("fake close failure")
                    processes.append(process)
                    return process

                report = io.StringIO()
                with patch.object(routes, "bounded_run", side_effect=run), patch.object(routes.subprocess, "Popen", side_effect=launch), \
                        patch("check_foolproof_ui.exercise_pipewire_dots"), \
                        patch("check_foolproof_ui.require_firefox_fixture"), \
                        patch.object(routes.os, "getpid", return_value=42), patch.object(routes.time, "time_ns", return_value=42), \
                        patch.object(routes.os, "set_blocking", side_effect=RuntimeError("fake measurement cutoff")), redirect_stdout(report):
                    with self.assertRaises(Exception):
                        routes.check_routes()
                expected = (set() if case in {"inventory-failure", "terminate", "wait", "stream-close"} else
                            {"3"} if case == "unload-timeout" else
                            {"2", "3"} if case == "reused-id" else {"1", "2", "3"})
                self.assertEqual(set(unloaded), expected)
                self.assertNotIn("70", unloaded)
                self.assertNotIn("71", unloaded)
                if case in {"load-timeout", "missing-index"}:
                    self.assertEqual(owned, {})
                if case == "reused-id":
                    self.assertEqual(owned["1"]["name"], "module-other")
                if processes:
                    self.assertTrue(processes[1].wait.called)
                    self.assertTrue(processes[1].stdout.close.called)
                    for process in processes:
                        process.kill.assert_not_called()
                lines = report.getvalue().splitlines()
                self.assertEqual(len(lines), 1, "cleanup must emit a bounded report, never PASS on failure")
                status = json.loads(lines[0])
                if case in {"load-timeout", "missing-index"}:
                    self.assertEqual((status["owned_modules_created"], status["owned_modules_removed"]), (3, 3))
                    self.assertTrue(status["restoration_confirmed"])
                    self.assertTrue(status["nonowned_modules_unchanged"])
                if case in {"unload-timeout", "inventory-failure", "terminate", "wait", "stream-close", "reused-id"}:
                    self.assertFalse(status["restoration_confirmed"])
                self.assertFalse(status["real_api"])

    def test_managed_dots_cleanup_ownership(self):
        """Lost creation replies and reused IDs must not unload other resources."""
        from external_audio import ExternalAudio
        prefix = "dm_dots_" + "a" * 32
        specs = [
            ["module-null-sink", "sink_name=" + prefix + "_caller", "sink_properties=device.description=DenwaMate_Dots_caller"],
            ["module-null-sink", "sink_name=" + prefix + "_return", "sink_properties=device.description=DenwaMate_Dots_return"],
            ["module-remap-source", "master=" + prefix + "_return.monitor", "source_name=" + prefix + "_mic",
             "source_properties=device.description=DenwaMate_Dots_microphone"],
        ]
        for case in ("lost-reply", "reused-id", "unload-error", "other-stream", "adapter-unknown",
                     "caller-monitor", "return-monitor", "caller-monitor-name", "return-monitor-name"):
            with self.subTest(case=case), tempfile.TemporaryDirectory(prefix="dots-cleanup-", dir=lab.PRIVATE / "runs") as temp:
                monitor_case = case.startswith(("caller-monitor", "return-monitor"))
                path = Path(temp) / "journal.json"
                path.write_text("fixture")
                audio = ExternalAudio(path)
                audio.record = {"version": 1, "prefix": prefix, "baseline": ["70"], "defaults": ["old", "mic"],
                                "adapter_pending": case == "adapter-unknown", "route": None,
                                "attempts": [{"id": None if case == "lost-reply" and i == 2 else str(i + 1), "spec": spec}
                                             for i, spec in enumerate(specs)]}
                owned = {str(i + 1): {"index": i + 1, "name": spec[0], "argument": " ".join(spec[1:])}
                         for i, spec in enumerate(specs)}
                if case == "reused-id": owned["1"] = {"index": 1, "name": "module-other", "argument": "foreign"}
                foreign = {"index": 70, "name": "module-null-sink", "argument": "sink_name=other"}
                unloaded = []
                def command(*args):
                    self.assertEqual(args[0], "unload-module")
                    unloaded.append(args[1])
                    if case == "unload-error" and args[1] == "3": raise TimeoutError()
                    owned.pop(args[1])
                    return ""
                outputs = [{"index": 301, "source": 201 if case.startswith("caller-monitor") else 202,
                            "properties": {"application.name": "unrelated-recorder"}}] if monitor_case else []
                def query(*args):
                    if args == ("info",): return {"default_sink_name": "old", "default_source_name": "mic"}
                    if args == ("list", "sources"):
                        return [{"index": 103, "name": prefix + "_mic", "owner_module": 3},
                                {"index": 201, "name": prefix + "_caller.monitor", "owner_module": 1},
                                {"index": 202, "name": prefix + "_return.monitor", "owner_module": 2}]
                    if args == ("list", "source-outputs"): return list(outputs)
                    raise AssertionError(args)
                sinks = [{"index": 101, "name": prefix + "_caller", "monitor_source": 201,
                          "owner_module": 1},
                         {"index": 102, "name": prefix + "_return", "monitor_source": 202,
                          "owner_module": 2}]
                if case.endswith("-name"):
                    for sink in sinks: sink["monitor_source"] = sink["name"] + ".monitor"
                streams = [{"sink": 101}] if case == "other-stream" else []
                with patch.object(audio, "_inventory", side_effect=lambda: [foreign, *owned.values()]), \
                     patch.object(audio, "_query", side_effect=query), patch.object(audio, "_sinks", return_value=sinks), \
                     patch.object(audio, "_streams", return_value=streams), patch.object(audio, "_command", side_effect=command), \
                     patch.object(audio, "_save"):
                    audio._release_locked()
                    if monitor_case:
                        self.assertEqual(audio.phase, "unconfirmed", "a nonowned monitor recorder must prevent unload")
                        self.assertEqual(unloaded, ["3", "2"] if case.startswith("caller-monitor") else ["3", "1"])
                        self.assertEqual(len(outputs), 1, "cleanup must not detach another client's recording stream")
                        outputs.clear()  # The other client explicitly releases its own stream.
                        audio.release()
                self.assertNotIn("70", unloaded)
                if case == "lost-reply" or monitor_case:
                    if monitor_case:
                        self.assertEqual(set(unloaded), {"1", "2", "3"})
                    else:
                        self.assertEqual(unloaded, ["3", "2", "1"])
                    self.assertEqual(audio.phase, "idle")
                else:
                    self.assertEqual(audio.phase, "unconfirmed")
                    if case == "reused-id": self.assertEqual(unloaded, ["3", "2"])
                    if case == "unload-error": self.assertEqual(unloaded, ["3", "1"])
                    if case == "other-stream": self.assertEqual(unloaded, ["3", "2"])
                    if case == "adapter-unknown":
                        self.assertEqual(unloaded, [], "unconfirmed adapter must retain dependent devices")
        # A live adapter which does not acknowledge SIGINT remains attached to
        # its journal and devices; timeout is not an excuse to force-kill it.
        audio = object.__new__(ExternalAudio)
        audio.record = {"adapter_pending": True}
        audio._command_lock = threading.RLock()
        audio.adapter = Mock()
        adapter = audio.adapter
        adapter.wait.side_effect = subprocess.TimeoutExpired("owned-adapter", 1)
        audio._claim_desktop_lease = Mock()
        audio._restore_desktop = Mock()
        audio._inventory = Mock()
        audio._release_locked()
        self.assertIs(audio.adapter, adapter)
        self.assertEqual(audio.phase, "unconfirmed")
        self.assertTrue(audio.record["adapter_pending"])
        self.assertEqual(adapter.send_signal.call_count, 1)
        adapter.kill.assert_not_called()
        audio._restore_desktop.assert_not_called()
        audio._inventory.assert_not_called()
        # A timed-out pactl mutation may have reached the server. Keep the
        # journal marker until this exact child is observed exiting.
        audio = object.__new__(ExternalAudio)
        audio.record = {"command_pending": False}
        audio._command_lock = threading.RLock()
        audio._pending_command = None
        audio._save = Mock()
        command = Mock()
        command.poll.return_value = None
        command.communicate.side_effect = subprocess.TimeoutExpired("pactl", 5)
        with patch("external_audio.subprocess.Popen", return_value=command):
            with self.assertRaises(subprocess.TimeoutExpired):
                audio._command("load-module", "module-null-sink", "sink_name=fixture")
        self.assertTrue(audio.record["command_pending"])
        self.assertFalse(audio._reconcile_pending_command())
        command.kill.assert_not_called()
        command.poll.return_value = 1
        self.assertTrue(audio._reconcile_pending_command())
        self.assertFalse(audio.record["command_pending"])
        # If spawn itself fails, no child received the request; distinguish it
        # from a lost reply after an in-flight mutation.
        with patch("external_audio.subprocess.Popen", side_effect=OSError("fixture spawn denied")):
            with self.assertRaisesRegex(OSError, "fixture spawn denied"):
                audio._command("load-module", "module-null-sink", "sink_name=fixture")
        self.assertFalse(audio.record["command_pending"])
        self.assertIsNone(audio._pending_command)
        # A sink index can be reused after a crash even if the input's other
        # identity fields still happen to match. Never move it from a foreign sink.
        with tempfile.TemporaryDirectory(prefix="dots-route-reused-", dir=lab.PRIVATE / "runs") as temp:
            path = Path(temp) / "journal.json"; path.write_text("fixture")
            audio = ExternalAudio(path)
            fingerprint = {"object.serial": "501", "application.process.id": "42", "application.process.binary": "firefox",
                           "application.name": "browser", "media.name": "Dots"}
            stream = {"index": 11, "sink": 12, "properties": fingerprint}
            audio.record = {"version": 1, "prefix": prefix, "baseline": [], "attempts": [], "adapter_pending": False,
                            "defaults": ["old", "mic"], "route": {"index": 11, "fingerprint": fingerprint,
                            "original_index": 7, "original_name": "old", "target_index": 12}}
            moves = []
            def move(*args):
                moves.append(args); stream["sink"] = 7
            with patch.object(audio, "_streams", return_value=[stream]), \
                 patch.object(audio, "_sinks", return_value=[{"index": 7, "name": "old"}, {"index": 12, "name": "foreign"}]), \
                 patch.object(audio, "_query", return_value={"default_sink_name": "old", "default_source_name": "mic"}), \
                 patch.object(audio, "_command", side_effect=move), patch.object(audio, "_save"):
                audio._release_locked()
            self.assertEqual(moves, [])
            self.assertEqual(audio.phase, "unconfirmed")
        # An empty scan may trigger cleanup, but a failed cleanup must not be
        # returned to the public setup handler as a successful action.
        from api_setup import TrialSetup
        class FailedAudioCleanup:
            phase = "prepared"
            def candidates(self): return []
            def release(self):
                self.phase = "unconfirmed"
                raise ValueError("fixture cleanup failure")
        cleanup = FailedAudioCleanup()
        setup = TrialSetup(Mock(), audio=cleanup)
        setup.audio_owner = "owner"
        with self.assertRaises(ValueError): setup.audio_action("owner", "audio-scan")
        self.assertEqual(cleanup.phase, "unconfirmed")
        setup.disconnected("owner")
        self.assertIsNone(setup.audio_owner, "a disconnected owner must not prevent a later cleanup retry")
        self.assertEqual(cleanup.phase, "unconfirmed")
        self.desktop_dots_audio_checks()

    def desktop_dots_audio_checks(self):
        """Desktop stream identity, shared settings and recovery; no physical audio."""
        from external_audio import ExternalAudio
        from api_setup import TrialSetup
        prefix = "dm_dots_" + "b" * 32
        specs = [
            ["module-null-sink", "sink_name=" + prefix + "_caller", "sink_properties=device.description=DenwaMate_Dots_caller"],
            ["module-null-sink", "sink_name=" + prefix + "_return", "sink_properties=device.description=DenwaMate_Dots_return"],
            ["module-remap-source", "master=" + prefix + "_return.monitor", "source_name=" + prefix + "_mic",
             "source_properties=device.description=DenwaMate_Dots_microphone"],
        ]
        def device(index, name, owner, kind=None, mute=False):
            return {"index": index, "name": name, "owner_module": owner, "mute": mute,
                    "properties": {"object.serial": str(index), "device.class": kind}}

        class FakePipeWire(ExternalAudio):
            def __init__(self, path):
                super().__init__(path)
                self.phase = "prepared"
                self.record = {"version": 1, "prefix": prefix, "baseline": ["70"], "defaults": ["speaker", "physical"],
                               "adapter_pending": False, "route": None,
                               "attempts": [{"id": str(i + 1), "spec": spec} for i, spec in enumerate(specs)]}
                self.modules = {i + 1: {"index": i + 1, "name": spec[0], "argument": " ".join(spec[1:])}
                                for i, spec in enumerate(specs)}
                self.info = {"default_sink_name": "speaker", "default_source_name": "physical"}
                self.sinks = [device(7, "speaker", 70), device(101, prefix + "_caller", 1), device(102, prefix + "_return", 2)]
                self.sinks[1]["monitor_source"], self.sinks[2]["monitor_source"] = 201, 202
                self.sources = [device(8, "physical", 70, "sound"), device(103, prefix + "_mic", 3, "filter"),
                                device(201, prefix + "_caller.monitor", 1, "monitor"),
                                device(202, prefix + "_return.monitor", 2, "monitor")]
                self.outputs = []
                self.captures = [{"index": 400, "source": 202, "owner_module": "3",
                                  "properties": {"media.name": "DenwaMate_Dots_microphone input"}}]
                self.actions, self.lost = [], None
                self._save(create=True)

            def _inventory(self): return list(self.modules.values())
            def _query(self, *args):
                return {("info",): self.info, ("list", "sources"): self.sources,
                        ("list", "sinks"): self.sinks, ("list", "source-outputs"): self.captures,
                        ("list", "sink-inputs"): self.outputs}[args]
            def _command(self, *args):
                self.actions.append(args)
                if args[0] == "set-source-mute":
                    next(x for x in self.sources if x["name"] == args[1])["mute"] = args[2] == "1"
                elif args[0] == "set-default-source":
                    self.info["default_source_name"] = args[1]
                elif args[0] == "move-sink-input":
                    next(x for x in self.outputs if x["index"] == int(args[1]))["sink"] = int(args[2])
                elif args[0] == "unload-module":
                    ident = int(args[1]); self.modules.pop(ident)
                    self.sinks[:] = [x for x in self.sinks if x["owner_module"] != ident]
                    self.sources[:] = [x for x in self.sources if x["owner_module"] != ident]
                    if ident == 3:
                        self.captures[:] = [x for x in self.captures
                                            if not (x.get("index") == 400 and self._owner_matches(x.get("owner_module"), ident))]
                else: raise AssertionError(args)
                if self.lost == args[0]:
                    self.lost = None
                    raise TimeoutError("fixture lost reply after change")
                return ""

        process = {"pid": "42", "binary": "DesktopApp", "start": "1234"}
        playback = {"object.serial": "501", "application.process.id": "42", "application.process.binary": "DesktopApp",
                    "application.name": "Desktop app", "media.name": "Call output"}
        capture = {"object.serial": "502", "application.process.id": "42", "application.process.binary": "DesktopApp",
                   "application.name": "Desktop app", "media.name": "Call input"}
        for case in ("success-held", "lost-mute", "lost-default", "user-default", "reused-source", "already-muted", "user-mute",
                     "recreated-owned", "journal-write-failure", "thread-start-failure"):
            with self.subTest(desktop=case), tempfile.TemporaryDirectory(prefix="dots-desktop-", dir=lab.PRIVATE / "runs") as temp:
                audio = FakePipeWire(Path(temp) / "journal.json")
                self.assertTrue(audio._adopt_prepared(), "complete existing devices should be reused")
                with patch.object(audio, "_process_identity", return_value=process):
                    if case in {"lost-mute", "lost-default"}:
                        audio.lost = "set-source-mute" if case == "lost-mute" else "set-default-source"
                        with self.assertRaises(ValueError): audio.arm_desktop(shared_settings=True)
                        self.assertEqual(audio.phase, "idle")
                        self.assertEqual(audio.info["default_source_name"], "physical")
                        self.assertFalse(audio.sources[0]["mute"])
                        continue
                    if case == "already-muted":
                        audio.sources[0]["mute"] = True
                    audio.arm_desktop(shared_settings=True)
                    self.assertEqual(audio.info["default_source_name"], prefix + "_mic")
                    self.assertTrue(audio.sources[0]["mute"])
                    self.assertFalse(audio.confirmed)
                    before_claim = list(audio.actions)
                    audio.arm_desktop(shared_settings=True)
                    self.assertEqual(audio.actions, before_claim, "claim must not repeat shared changes")
                    if case == "journal-write-failure":
                        saved = audio.path.read_bytes()
                        with patch("external_audio.json.dumps", side_effect=RuntimeError("fixture interrupted serialization")):
                            with self.assertRaises(RuntimeError): audio._save()
                        self.assertEqual(audio.path.read_bytes(), saved, "an interrupted update must preserve the previous journal")
                        with patch("external_audio.os.replace", side_effect=OSError("fixture interrupted publication")):
                            with self.assertRaises(OSError): audio._save()
                        self.assertEqual(audio.path.read_bytes(), saved)
                        self.assertEqual(list(audio.path.parent.glob(".dots-journal-*")), [])
                        audio._drop_desktop_lease()  # Simulate process exit, without changing the audio inventory.
                        recovered = ExternalAudio(audio.path)
                        with patch.object(recovered, "_query", side_effect=audio._query), \
                             patch.object(recovered, "_inventory", side_effect=audio._inventory), \
                             patch.object(recovered, "_command", side_effect=audio._command):
                            recovered.recover()
                        self.assertEqual(recovered.phase, "idle")
                        self.assertEqual(audio.info["default_source_name"], "physical")
                        self.assertFalse(audio.sources[0]["mute"])
                    elif case == "recreated-owned":
                        audio.info["default_source_name"] = "user-choice"
                        for item in audio.sources + audio.sinks:
                            if item.get("owner_module") in (1, 2, 3):
                                item["properties"]["object.serial"] = str(int(item["properties"]["object.serial"]) + 1000)
                        audio._release_locked()
                        self.assertEqual(audio.phase, "unconfirmed")
                        self.assertEqual(set(audio.modules), {1, 2, 3}, "same names and module IDs do not own recreated devices")
                        self.assertFalse(any(x[0] == "unload-module" for x in audio.actions))
                    elif case == "thread-start-failure":
                        from api_setup import TrialSetup
                        from check_api_setup import settings
                        mock = Mock(call=None, state="idle", action_lock=threading.Lock())
                        setup = TrialSetup(mock, connector=lambda **_: None, audio=audio)
                        setup.audio_owner = "owner"
                        setup.prepare("owner", settings(source="external-pcm", external_audio_consent=True, managed_audio=True))
                        with patch.object(audio, "usable", return_value=True), \
                             patch("api_setup.threading.Thread.start", side_effect=RuntimeError("fixture thread failure")):
                            with self.assertRaisesRegex(ValueError, "trial start unavailable"):
                                setup.start("owner", nonbilling=True)
                        self.assertEqual(setup.phase, "finished")
                        self.assertEqual(audio.phase, "idle")
                        self.assertIsNone(setup.audio_owner)
                        self.assertEqual(audio.info["default_source_name"], "physical")
                        self.assertFalse(audio.sources[0]["mute"])
                    elif case == "user-default":
                        audio.info["default_source_name"] = "user-choice"
                        audio._release_locked()
                        self.assertEqual(audio.info["default_source_name"], "user-choice")
                        self.assertEqual(audio.phase, "unconfirmed")
                    elif case == "reused-source":
                        audio.sources[0]["properties"]["object.serial"] = "999"
                        audio._release_locked()
                        self.assertEqual(audio.phase, "unconfirmed")
                        self.assertEqual(audio.info["default_source_name"], prefix + "_mic")
                        self.assertIn(3, audio.modules, "never unload the current default microphone")
                    elif case == "already-muted":
                        audio.release()
                        self.assertTrue(audio.sources[0]["mute"], "a previously muted microphone must remain muted")
                        self.assertFalse(any(x[0] == "set-source-mute" for x in audio.actions))
                    elif case == "user-mute":
                        audio.sources[0]["mute"] = False
                        audio._release_locked()
                        self.assertEqual(audio.phase, "unconfirmed")
                        self.assertFalse(any(x[0] == "set-source-mute" and x[-1] == "0" for x in audio.actions),
                                         "a changed mute must not be overwritten")
                    else:
                        audio.outputs.append({"index": 11, "sink": 7, "properties": playback})
                        self.assertEqual(audio.candidates(), [], "output alone cannot establish input")
                        audio.captures.append({"index": 12, "source": 103, "properties": capture})
                        self.assertEqual(audio.candidates()[0]["binary"], "DesktopApp")
                        audio.route("501", True)
                        audio.confirm()
                        self.assertTrue(audio.usable())
                        with patch.object(audio, "_process_identity", return_value={**process, "start": "9999"}):
                            self.assertFalse(audio.usable(), "reused process identity must not stay usable")
                        audio.captures[-1]["source"] = 8
                        self.assertFalse(audio.usable(), "cached physical input must stop the route")
                        audio.captures[-1]["source"] = 103
                        before_release = list(audio.actions)
                        with self.assertRaisesRegex(ValueError, "audio cleanup unconfirmed"):
                            audio.release()
                        self.assertEqual(audio.actions, before_release, "a live recorder must prevent every route/default/mute change")
                        self.assertEqual(audio.info["default_source_name"], prefix + "_mic")
                        self.assertEqual(audio.outputs[0]["sink"], 101)
                        self.assertTrue(audio.sources[0]["mute"], "a live desktop recorder must not be moved onto an unmuted physical input")
                        self.assertEqual(audio.phase, "unconfirmed")
                        self.assertIn(3, audio.modules, "a live capture must keep its source")
                        query = audio._query
                        with patch.object(audio, "_query", side_effect=lambda *args: None if args == ("list", "source-outputs") else query(*args)):
                            with self.assertRaisesRegex(ValueError, "audio cleanup unconfirmed"):
                                audio.release()
                        self.assertEqual(audio.actions, before_release, "an unavailable capture inventory must fail closed")
                        # Same capture representation as the live route: moving
                        # the already owned stream to a physical source must not
                        # let cleanup restore the route/default or physical mute.
                        audio.captures[-1]["source"] = 8
                        with self.assertRaisesRegex(ValueError, "audio cleanup unconfirmed"):
                            audio.release()
                        self.assertEqual(audio.actions, before_release)
                        self.assertEqual(audio.info["default_source_name"], prefix + "_mic")
                        self.assertTrue(audio.sources[0]["mute"])
                        desktop = audio.record['desktop']
                        desktop['default_intent'] = False
                        desktop['mutes'][0]['intent'] = False
                        with self.assertRaisesRegex(ValueError, "audio cleanup unconfirmed"):
                            audio.release()
                        self.assertEqual(audio.actions, before_release, "a live capture still blocks a partially restored journal")
                        desktop['default_intent'] = True
                        desktop['mutes'][0]['intent'] = True
                        audio.captures[-1]["source"] = None
                        with self.assertRaisesRegex(ValueError, "audio cleanup unconfirmed"):
                            audio.release()
                        self.assertEqual(audio.actions, before_release)
                        audio.captures[-1].update(index=13, source=8, properties={})
                        with self.assertRaisesRegex(ValueError, "audio cleanup unconfirmed"):
                            audio.release()
                        self.assertEqual(audio.actions, before_release, "an unidentified physical capture is not evidence of silence")
                        audio.captures[-1].update(source=202, properties={"media.name": "DenwaMate_Dots_microphone input"})
                        with self.assertRaisesRegex(ValueError, "audio cleanup unconfirmed"):
                            audio.release()
                        self.assertEqual(audio.actions, before_release, "a similarly named foreign monitor capture is not owned")
                        audio.captures.pop()
                        audio.release()
                        self.assertEqual(audio.phase, "idle")
                        self.assertEqual(audio.info["default_source_name"], "physical")
                        self.assertEqual(audio.outputs[0]["sink"], 7)
                        self.assertFalse(audio.sources[0]["mute"])

        # A successful unload can lose only its reply. Desktop recovery must
        # still reconcile absence after the microphone itself has disappeared,
        # including when its journal entry was already retired before a later
        # module's reply was lost. Use the same public prepare/release path.
        for lost_module in (3, 2):
            for recovery in ("release", "recover"):
                with self.subTest(lost_desktop_unload=lost_module, recovery=recovery), tempfile.TemporaryDirectory(
                        prefix="dots-desktop-unload-reply-", dir=lab.PRIVATE / "runs") as temp:
                    audio = FakePipeWire(Path(temp) / "journal.json")
                    setup = TrialSetup(Mock(call=None, state="idle"), audio=audio,
                                       key_store=Mock(), budget_ledger=Mock())
                    # This recovery case exercises the separately opted-in
                    # shared-settings journal, not the normal app selection.
                    arm_shared = audio.arm_desktop
                    with patch.object(audio, 'arm_desktop', side_effect=lambda: arm_shared(shared_settings=True)):
                        setup.audio_action("owner", "audio-prepare")
                    command = audio._command
                    def lose_unload_reply(*args):
                        result = command(*args)
                        if args == ("unload-module", str(lost_module)):
                            raise TimeoutError("fixture lost successful desktop unload reply")
                        return result
                    with patch.object(audio, "_command", side_effect=lose_unload_reply):
                        with self.assertRaisesRegex(ValueError, "audio cleanup unconfirmed"):
                            setup.audio_action("owner", "audio-release")
                    self.assertNotIn(lost_module, audio.modules)
                    self.assertEqual(audio.phase, "unconfirmed")
                    self.assertTrue(audio.path.exists(), "keep the initial failed operation visible")
                    self.assertFalse(any(x["name"] == prefix + "_mic" for x in audio.sources))
                    self.assertEqual(audio.info["default_source_name"], "physical")
                    self.assertFalse(audio.sources[0]["mute"])
                    self.assertEqual(audio.captures, [])
                    if lost_module == 3 and recovery == "release":
                        before_retry = list(audio.actions)
                        audio.captures.append({"index": 12, "source": 8, "properties": capture})
                        with self.assertRaises(ValueError):
                            setup.audio_action("owner", "audio-release")
                        self.assertEqual(audio.actions, before_retry, "an absent mic does not permit a live physical capture")
                        audio.captures.clear()
                        audio.modules[3] = {"index": 3, "name": "module-foreign", "argument": ""}
                        with self.assertRaises(ValueError):
                            setup.audio_action("owner", "audio-release")
                        self.assertEqual(audio.actions, before_retry, "a reused module ID is not proven absence")
                        del audio.modules[3]
                    if recovery == "release":
                        setup.audio_action("owner", "audio-release")
                        recovered = audio
                        self.assertIsNone(setup.audio_owner)
                    else:
                        audio._drop_desktop_lease()
                        recovered = ExternalAudio(audio.path)
                        with patch.object(recovered, "_query", side_effect=audio._query), \
                             patch.object(recovered, "_inventory", side_effect=audio._inventory), \
                             patch.object(recovered, "_command", side_effect=audio._command):
                            recovered.recover()
                    self.assertEqual(recovered.phase, "idle")
                    self.assertIsNone(recovered.record)
                    self.assertFalse(audio.path.exists())
                    self.assertEqual(audio.modules, {})
                    self.assertEqual(sum(action == ("unload-module", str(lost_module)) for action in audio.actions), 1,
                                     "never retry an unload against a potentially reused module ID")

        for case in ("ended-output", "ended-output-reused-index", "active-output-metadata-change"):
            with self.subTest(desktop=case), tempfile.TemporaryDirectory(prefix="dots-desktop-ended-", dir=lab.PRIVATE / "runs") as temp:
                audio = FakePipeWire(Path(temp) / "journal.json")
                setup = TrialSetup(Mock(call=None, state="idle", action_lock=threading.Lock()), audio=audio)
                with patch.object(audio, "_process_identity", return_value=process):
                    setup.audio_action("owner", "audio-prepare")
                    self.assertEqual(audio.record['desktop']['mode'], 'app-selected')
                    self.assertEqual(audio.info['default_source_name'], 'physical')
                    self.assertFalse(audio.sources[0]['mute'])
                    self.assertFalse(any(x[0] in {'set-source-mute', 'set-default-source'} for x in audio.actions))
                    audio.outputs.append({"index": 11, "sink": 7, "properties": playback})
                    audio.captures.append({"index": 12, "source": 103, "properties": capture})
                    self.assertEqual([x["serial"] for x in setup.audio_action("owner", "audio-scan")], ["501"])
                    setup.audio_action("owner", "audio-route", {"serial": "501", "isolated": True})
                    setup.audio_action("owner", "audio-confirm", {"manual_steps": True})
                    if case == "active-output-metadata-change":
                        audio.outputs[0]["properties"] = {**playback, "media.name": "Caller changed stream name"}
                        before = len(audio.actions)
                        with self.assertRaises(ValueError): setup.audio_action("owner", "audio-release")
                        self.assertIsNotNone(audio.record["route"], "a changed live stream is not a vanished stream")
                        self.assertFalse(any(x[0] == "move-sink-input" for x in audio.actions[before:]))
                    # The caller ends Dots before DenwaMate releases the route.
                    audio.outputs.clear()
                    audio.captures[:] = [x for x in audio.captures if x["index"] != 12]
                    if case == "ended-output-reused-index":
                        audio.outputs.append({"index": 11, "sink": 7, "properties": {**playback, "object.serial": "999"}})
                    before = len(audio.actions)
                    setup.audio_action("owner", "audio-release")
                self.assertEqual(audio.phase, "idle", "an ended caller must not permanently block preparation")
                self.assertIsNone(audio.record)
                self.assertIsNone(setup.audio_owner)
                self.assertFalse(audio.path.exists())
                self.assertEqual(audio.modules, {})
                self.assertEqual(audio.info["default_source_name"], "physical")
                self.assertFalse(audio.sources[0]["mute"])
                self.assertFalse(any(x[0] == "move-sink-input" for x in audio.actions[before:]),
                                 "never restore a vanished stream by moving a reused index")
                if audio.outputs:
                    self.assertEqual(audio.outputs[0]["sink"], 7)

        with tempfile.TemporaryDirectory(prefix="dots-desktop-lease-", dir=lab.PRIVATE / "runs") as temp:
            first = FakePipeWire(Path(temp) / "dots-audio-101.json")
            first.arm_desktop()
            second = ExternalAudio(Path(temp) / "dots-audio-102.json")
            with patch.object(second, "_command") as command:
                with self.assertRaises(ValueError): second.prepare()
                self.assertFalse(command.called, "another port must be refused before any audio change")
            first._drop_desktop_lease()  # The OS releases flock after a crash; the journal still owns the changes.
            with patch.object(second, "_command") as command:
                with self.assertRaises(ValueError): second.prepare()
                self.assertFalse(command.called, "a crashed port's unfinished journal must still exclude another port")
            self.assertFalse(second.path.exists())
            recovered = ExternalAudio(first.path)
            with patch.object(recovered, "_query", side_effect=first._query), \
                 patch.object(recovered, "_inventory", side_effect=first._inventory), \
                 patch.object(recovered, "_command", side_effect=first._command):
                recovered.recover()
            self.assertEqual(recovered.phase, "idle")
            second._claim_desktop_lease()
            second._drop_desktop_lease()
            self.assertEqual(second.phase, "idle")

        with tempfile.TemporaryDirectory(prefix="dots-prepared-reuse-", dir=lab.PRIVATE / "runs") as temp:
            audio = FakePipeWire(Path(temp) / "journal.json")
            self.assertTrue(audio._adopt_prepared())
            for item in audio.sources + audio.sinks:
                if item.get("owner_module") in (1, 2, 3):
                    item["properties"]["object.serial"] += "0"
            self.assertFalse(audio._adopt_prepared(), "a restarted owner must not adopt recreated same-name devices")
            audio._release_locked()
            self.assertEqual(audio.phase, "unconfirmed")
            self.assertEqual(set(audio.modules), {1, 2, 3})

        # A restarted owner must distinguish the remap module's own monitor
        # capture from an identically named foreign stream. Missing targets in
        # either pactl inventory are not evidence that a device is unused.
        for case in ("foreign-monitor-owner", "unknown-capture-source", "unknown-playback-sink"):
            with self.subTest(prepared_recovery=case), tempfile.TemporaryDirectory(
                    prefix="dots-prepared-unknown-", dir=lab.PRIVATE / "runs") as temp:
                audio = FakePipeWire(Path(temp) / "journal.json")
                self.assertTrue(audio._adopt_prepared())
                if case == "foreign-monitor-owner":
                    audio.captures[0]["owner_module"] = 70
                elif case == "unknown-capture-source":
                    audio.captures.append({"index": 401, "source": None,
                                           "properties": {"application.name": "unrelated-recorder"}})
                else:
                    audio.outputs.append({"index": 402, "sink": None,
                                          "properties": {"application.name": "unrelated-player"}})
                self.assertFalse(audio._adopt_prepared())
                recovered = ExternalAudio(audio.path)
                with patch.object(recovered, "_query", side_effect=audio._query), \
                     patch.object(recovered, "_inventory", side_effect=audio._inventory), \
                     patch.object(recovered, "_command", side_effect=audio._command):
                    recovered.recover()
                    self.assertEqual(recovered.phase, "unconfirmed")
                    self.assertTrue(audio.path.exists())
                    if case == "foreign-monitor-owner":
                        self.assertIn(2, audio.modules, "never remove a monitor with a foreign capture")
                        self.assertEqual(audio.captures[0]["owner_module"], 70)
                        audio.captures.clear()  # The other client releases its own stream.
                    else:
                        self.assertEqual(audio.actions, [], "an unknown target blocks all device changes")
                        self.assertEqual(set(audio.modules), {1, 2, 3})
                        if case == "unknown-capture-source":
                            audio.captures.pop()
                        else:
                            audio.outputs.clear()
                    recovered.release()
                self.assertEqual(recovered.phase, "idle")
                self.assertFalse(audio.path.exists())
                self.assertEqual(audio.modules, {})

    def test_audio_queries_wait_for_inflight_command(self):
        """Concurrent status queries must not be confused with a lost reply."""
        from external_audio import ExternalAudio
        audio = ExternalAudio('/unused/test-journal')
        entered, release, second_started = threading.Event(), threading.Event(), threading.Event()
        errors, outputs = [], []
        first, second = Mock(), Mock()
        first.returncode = second.returncode = 0
        first.poll.return_value = None
        def wait_for_release(timeout):
            entered.set()
            if not release.wait(3):
                raise RuntimeError('fixture release timed out')
            return ('first', '')
        first.communicate.side_effect = wait_for_release
        second.communicate.return_value = ('second', '')
        def spawn(args, **kwargs):
            if args[-1] == 'first':
                return first
            second_started.set()
            return second
        def query(label):
            try:
                outputs.append(audio._command(label))
            except Exception as exc:
                errors.append(exc)
        with patch('external_audio.subprocess.Popen', side_effect=spawn):
            a = threading.Thread(target=query, args=('first',))
            b = threading.Thread(target=query, args=('second',))
            a.start()
            try:
                self.assertTrue(entered.wait(3))
                b.start()
                self.assertFalse(second_started.wait(.1))
            finally:
                release.set()
                a.join(3)
                if b.ident is not None:
                    b.join(3)
        self.assertFalse(a.is_alive() or b.is_alive())
        self.assertEqual(errors, [])
        self.assertCountEqual(outputs, ['first', 'second'])

    def test_archived_ui_capture_creation_preserves_existing_bytes(self):
        from check_foolproof_ui import save_capture_exclusive
        with tempfile.TemporaryDirectory(prefix="capture-preservation-", dir=lab.PRIVATE / "runs") as temp:
            root = Path(temp)
            original = b"earlier observation, not a new screenshot"
            existing = root / "earlier.png"
            existing.write_bytes(original)
            for kind in ("regular", "symlink", "dangling-symlink"):
                with self.subTest(capture=kind):
                    path = existing if kind == "regular" else root / (kind + ".png")
                    target = existing if kind == "symlink" else root / "absent-target.png"
                    if kind != "regular":
                        path.symlink_to(target)
                    with self.assertRaises(FileExistsError):
                        save_capture_exclusive(path, b"replacement must not be written")
                    self.assertEqual(existing.read_bytes(), original)
                    if kind != "regular":
                        self.assertTrue(path.is_symlink())
                    if kind == "dangling-symlink":
                        self.assertFalse(target.exists())
            fresh = root / "new.png"
            save_capture_exclusive(fresh, b"new observation")
            self.assertEqual(fresh.read_bytes(), b"new observation")
            self.assertEqual(fresh.stat().st_mode & 0o777, 0o600)
            race = root / "competing.png"
            barrier, outcomes = threading.Barrier(2), []
            def create(data):
                barrier.wait(timeout=5)
                try:
                    save_capture_exclusive(race, data)
                    outcomes.append(("created", data))
                except FileExistsError:
                    outcomes.append(("refused", data))
            threads = [threading.Thread(target=create, args=(data,)) for data in (b"first", b"second")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=5)
                self.assertFalse(thread.is_alive())
            self.assertCountEqual([status for status, _ in outcomes], ["created", "refused"])
            self.assertEqual(race.read_bytes(), next(data for status, data in outcomes if status == "created"))

    def test_ui_setup_public_runner_same_call(self):
        # Keep the public acceptance entrypoint while exercising the newly
        # requested beginner journey and its real PC/narrow captures.
        self.pipewire_owned_cleanup_checks()
        self.test_managed_dots_cleanup_ownership()
        self.test_archived_ui_capture_creation_preserves_existing_bytes()
        from check_foolproof_ui import exercise, exercise_dots
        captures = Path("/home/user/_archive/DenwaMate/dots-setup-2026-11-12")
        # Routine regressions must not overwrite earlier archived screenshots.
        # An explicit 0 retains the prior opt-in archive destination.
        transient = os.environ.get("DENWAMATE_TRANSIENT_CAPTURES", "1") == "1"
        if transient:
            capture_temp = tempfile.TemporaryDirectory(prefix="setup-captures-", dir=lab.PRIVATE / "runs")
            self.addCleanup(capture_temp.cleanup)
            captures = Path(capture_temp.name)
        captures.mkdir(parents=True, exist_ok=True)
        exercise_dots(captures)
        exercise(captures)
        with patch.dict(os.environ, {"DENWAMATE_CAPTURE_FOOLPROOF": "1",
                                     "DENWAMATE_TRANSIENT_CAPTURES": "1" if transient else "0"}):
            self.test_public_transcript_firefox_fixture()
        import check_api_setup
        with tempfile.TemporaryDirectory(prefix="setup-audio-reconnect-", dir=lab.PRIVATE / "runs") as temp:
            check_api_setup.managed_audio_reconnect_checks(self, Path(temp))
        check_api_setup.capability_checks(self)
        check_api_setup.projection_and_thread_failure_checks(self)
        check_api_setup.transcript_clear_checks(self)
        check_api_setup.backend_usage_checks(self)
        with tempfile.TemporaryDirectory(prefix="setup-stop-", dir=lab.PRIVATE / "runs") as temp:
            check_api_setup.running_stop_checks(self, Path(temp))
        self.phone_free_failure_checks()
        self.phone_free_delayed_start_check()
        self.test_phone_free_combined_start_delay_keeps_admission()
        self.test_live_incoming_delayed_start_rejects_stale_captured_input()

    def test_public_caller_microphone_denied(self):
        """A denied fictional caller microphone must not become a connection."""
        from check_browser import Driver
        from check_foolproof_ui import fixture_history, open_pc_call_confirmation, stop_firefox_fixture
        from private_store import PrivateKeyStore
        import api_budget

        runs = lab.PRIVATE / "runs"
        consoles, connector_calls = [], []

        def observe(_stage, console):
            if console not in consoles:
                consoles.append(console)

        def connector(**options):
            connector_calls.append(options)
            raise AssertionError("denied caller must not open a live connector")

        with tempfile.TemporaryDirectory(prefix="caller-denied-", dir=runs) as temp:
            root = Path(temp)
            for name in ("profiles", "tmp", "cache", "config", "data", "workspace"):
                (root / name).mkdir(mode=0o700)
            store = PrivateKeyStore(root / "keys")
            history = fixture_history(root / "history")
            store.save("synthetic-key")
            driver = Driver(lab.reserve_port(socket.SOCK_STREAM))
            env = {**os.environ, "MOZ_HEADLESS": "1", "TMPDIR": str(root / "tmp"),
                   "XDG_CACHE_HOME": str(root / "cache"), "XDG_CONFIG_HOME": str(root / "config"),
                   "XDG_DATA_HOME": str(root / "data")}
            port = lab.reserve_port(socket.SOCK_STREAM)
            mock = app.Console(root / "workspace")
            process = None
            try:
                with (root / "webdriver.log").open("w") as log, \
                        patch.object(live_trial.OpenAILiveAdapter, "connect_authorized", side_effect=connector), \
                        patch.object(api_budget, "external_price_status", return_value="valid"), \
                        app.run_server(mock, port, setup_observer=observe, setup_key_store=store,
                                       setup_history_store=history) as server:
                    server.setup.budget_ledger = api_budget.BudgetLedger(root / "budget")
                    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                    server_thread.start()
                    try:
                        process = subprocess.Popen(
                            ["/snap/firefox/current/usr/lib/firefox/geckodriver", "--port", str(driver.url.rsplit(":", 1)[1]),
                             "--profile-root", str(root / "profiles"), "--log", "warn"],
                            stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
                        def ready():
                            try: return driver.request("/status")["ready"]
                            except OSError: return False
                        lab.wait_for(ready, 10, "geckodriver did not start")
                        caps = driver.request("/session", {"capabilities": {"alwaysMatch": {
                            "browserName": "firefox", "webSocketUrl": True,
                            "moz:firefoxOptions": {"binary": "/snap/firefox/current/usr/lib/firefox/firefox",
                                "args": ["-headless"], "prefs": {"browser.startup.homepage": "about:blank",
                                "browser.newtabpage.enabled": False, "datareporting.policy.dataSubmissionEnabled": False,
                                "toolkit.telemetry.enabled": False, "network.captive-portal-service.enabled": False,
                                "media.volume_scale": "0.0"}}}}})
                        driver.session, driver.bidi_url = caps["sessionId"], caps["capabilities"]["webSocketUrl"]
                        driver.viewport(1360, 1100)
                        driver.bidi_call("script.addPreloadScript", {"functionDeclaration": """() => {
                            const now = Date.now.bind(Date);
                            const offset = Date.parse('2026-11-15T03:49:00Z') - now();
                            Date.now = () => now() + offset;
                        }"""})
                        driver.call("/url", {"url": f"http://127.0.0.1:{port}/"})
                        lab.wait_for(lambda: "接続済み" in driver.text("#connection"), 8, "normal UI unavailable")
                        driver.js("""
                            document.documentElement.dataset.fixtureMicRequests = '0';
                            navigator.mediaDevices.getUserMedia = async () => {
                              document.documentElement.dataset.fixtureMicRequests =
                                String(Number(document.documentElement.dataset.fixtureMicRequests) + 1);
                              throw new DOMException('fictional denial', 'NotAllowedError');
                            };
                            return true;
                        """)
                        lab.wait_for(lambda: not driver.js("return document.querySelector('#beginner-start').disabled"),
                                     8, "normal start unavailable")
                        open_pc_call_confirmation(driver)
                        self.assertFalse(driver.js("return document.querySelector('#beginner-terms').checked"))
                        self.assertFalse(driver.js("return document.querySelector('#beginner-cost').checked"))
                        driver.click("#beginner-terms")
                        driver.click("#beginner-cost")
                        driver.click("#beginner-confirm-start")
                        lab.wait_for(lambda: len(consoles) >= 1, 15, "normal receiver not created")
                        console = consoles[0]
                        lab.wait_for(lambda: not driver.js("return document.querySelector('#beginner-mic').hidden"),
                                     10, "caller action unavailable")
                        self.assertEqual(driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)"), 0)
                        driver.click("#beginner-mic")
                        lab.wait_for(lambda: "マイクを準備できませんでした" in driver.text("#journey-state"),
                                     10, "microphone denial not shown")
                        self.assertIn("ブラウザの許可と接続を確認するか、中止してください", driver.text("#journey-next"))
                        self.assertEqual(driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)"), 1)
                        self.assertEqual(driver.text("#caller-status"), "発信者マイクを準備できませんでした。")
                        self.assertFalse(console.local_caller.external_ready.is_set())
                        self.assertFalse(console.local_caller.external_used)
                        self.assertIsNone(console.call)
                        self.assertEqual(connector_calls, [])
                        caller = driver.js("return window.denwamateDiagnostics().caller")
                        self.assertEqual((caller["tracks"], caller["audioState"]), (0, "closed"))
                        stop = driver.js("""const b=document.querySelector('#beginner-stop');
                            return {hidden:b.hidden, disabled:b.disabled};""")
                        self.assertEqual(stop, {"hidden": False, "disabled": False})
                        driver.click("#beginner-stop")
                        lab.wait_for(lambda: server.setup.snapshot()["phase"] in {"idle", "finished"} and
                                     (server.setup.thread is None or not server.setup.thread.is_alive()),
                                     30, "owned setup did not stop")
                        result = server.setup.snapshot()["result"]
                        self.assertTrue(server.setup.stop_event.is_set())
                        self.assertEqual(result["reason"], "interrupted")
                        self.assertIs(result["owned_pbx_stopped"], True)
                        self.assertFalse(console.local_caller.external_ready.is_set())
                        self.assertEqual(connector_calls, [])
                    finally:
                        server.shutdown()
                        server_thread.join(timeout=5)
            finally:
                if driver.session:
                    if driver.bidi: driver.bidi.close()
                    try: driver.call("", method="DELETE")
                    except OSError: pass
                if process is not None:
                    stop_firefox_fixture(process)
                store.close()

    def test_normal_browser_public_finish_rearm(self):
        """The normal Firefox entry reaches the real runner, with loopback peers only."""
        import hashlib
        from check_browser import Driver
        from check_foolproof_ui import fixture_history, open_pc_call_confirmation, save_capture_exclusive
        from local_caller import LocalCaller
        from private_store import PrivateKeyStore
        from urllib.request import urlopen
        from websockets.sync.client import connect
        import api_budget
        import api_setup

        runs = lab.PRIVATE / "runs"
        wires, captures, consoles = [], [], []
        owner_starts, prepared_settings, closing_replies = [], [], []
        incoming_failures = []
        old_start = api_setup.TrialSetup.start
        old_prepare = api_setup.TrialSetup.prepare
        old_incoming_start = trial.IncomingConsole.start_call
        old_closing_reply = LocalCaller.fixed_closing_reply

        def record_closing_reply(caller, token, state):
            accepted = old_closing_reply(caller, token, state)
            closing_replies.append((caller.console.call_record_id, token, state, accepted))
            return accepted

        def record_incoming_start(console, *args, **kwargs):
            try:
                return old_incoming_start(console, *args, **kwargs)
            except Exception as error:
                import traceback
                frame = traceback.extract_tb(error.__traceback__)[-1]
                incoming_failures.append((type(error).__name__, Path(frame.filename).name, frame.lineno))
                raise

        def record_prepare(setup, owner, settings):
            prepared_settings.append(dict(settings))
            return old_prepare(setup, owner, settings)

        def record_start(setup, owner, **options):
            with setup.lock:
                args = setup.prepared[0]
                owner_starts.append((owner, options.get("nonce"), args.budget_mode,
                    args.model, args.voice, args.backend_model, args.max_elapsed,
                    args.max_usage_seconds, args.incoming_conversation_timed,
                    args.incoming_private_proxy, args.incoming_caller_source))
            return old_start(setup, owner, **options)

        def observe(_stage, console):
            if console not in consoles:
                consoles.append(console)

        def connector(**options):
            # The authorized connector is replaced at its final boundary. A
            # missed patch cannot contact a provider: this assertion precedes
            # the only connection, which is to the owned loopback server.
            self.assertEqual(options["api_key"], "synthetic-key")
            self.assertTrue(options["allow_network"])
            wire = app.LoopbackLiveServer("prompt")
            index = len(wires)
            wires.append(wire)
            commands = []
            captures.append(commands)
            original_send = wire.engine.send

            def send(message):
                event = json.loads(message)
                commands.append(event)
                if index == 0 and event["type"] == "session.close":
                    # Exercise the real detach after intentional retirement,
                    # rather than fabricate a fault on an already gated route.
                    console = consoles[0]
                    caller = console.local_caller
                    with caller.external_lock:
                        self.assertTrue(caller.external_gated)
                        caller.detach_external()
                    console.note_media_failure("managed-audio", "adapter-unhealthy")
                original_send(message)

            wire.engine.send = send
            adapter = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{wire.port}/v1/live/sessions")
            adapter.transport = BoundedWebSocketTransport(adapter.transport)
            return adapter

        with tempfile.TemporaryDirectory(prefix="normal-public-", dir=runs) as temp:
            root = Path(temp)
            for name in ("profiles", "tmp", "cache", "config", "data", "workspace"):
                (root / name).mkdir(mode=0o700)
            store = PrivateKeyStore(root / "keys")
            history = fixture_history(root / "history")
            store.save("synthetic-key")
            driver = Driver(lab.reserve_port(socket.SOCK_STREAM))
            env = {**os.environ, "MOZ_HEADLESS": "1", "TMPDIR": str(root / "tmp"),
                   "XDG_CACHE_HOME": str(root / "cache"), "XDG_CONFIG_HOME": str(root / "config"),
                   "XDG_DATA_HOME": str(root / "data")}
            port = lab.reserve_port(socket.SOCK_STREAM)
            mock = app.Console(root / "workspace")
            process = None
            try:
                with (root / "webdriver.log").open("w") as log, \
                        patch.object(live_trial.OpenAILiveAdapter, "connect_authorized", side_effect=connector), \
                        patch.object(api_budget, "external_price_status", return_value="valid"), \
                        patch.object(api_setup.TrialSetup, "start", record_start), \
                        patch.object(api_setup.TrialSetup, "prepare", record_prepare), \
                        patch.object(trial.IncomingConsole, "start_call", record_incoming_start), \
                        patch.object(LocalCaller, "fixed_closing_reply", record_closing_reply), \
                        app.run_server(mock, port, setup_observer=observe, setup_key_store=store,
                                       setup_history_store=history) as server:
                    server.setup.budget_ledger = api_budget.BudgetLedger(root / "budget")
                    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                    server_thread.start()
                    process = subprocess.Popen(
                        ["/snap/firefox/current/usr/lib/firefox/geckodriver", "--port", str(driver.url.rsplit(":", 1)[1]),
                         "--profile-root", str(root / "profiles"), "--log", "warn"],
                        stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
                    def ready():
                        try: return driver.request("/status")["ready"]
                        except OSError: return False
                    lab.wait_for(ready, 10, "geckodriver did not start")
                    caps = driver.request("/session", {"capabilities": {"alwaysMatch": {
                        "browserName": "firefox", "webSocketUrl": True,
                        "moz:firefoxOptions": {"binary": "/snap/firefox/current/usr/lib/firefox/firefox",
                            "args": ["-headless"], "prefs": {"browser.startup.homepage": "about:blank",
                            "browser.newtabpage.enabled": False, "datareporting.policy.dataSubmissionEnabled": False,
                            "toolkit.telemetry.enabled": False, "network.captive-portal-service.enabled": False,
                            "media.navigator.streams.fake": True, "media.navigator.permission.disabled": True,
                            "media.volume_scale": "0.0"}}}}})
                    driver.session, driver.bidi_url = caps["sessionId"], caps["capabilities"]["webSocketUrl"]
                    driver.viewport(1360, 1100)
                    # Exercise the valid-price branch independently of the
                    # wall-clock expiry; the fixture still advances normally.
                    driver.bidi_call("script.addPreloadScript", {"functionDeclaration": """() => {
                        const now = Date.now.bind(Date);
                        const offset = Date.parse('2026-11-15T03:49:00Z') - now();
                        Date.now = () => now() + offset;
                    }"""})
                    driver.call("/url", {"url": f"http://127.0.0.1:{port}/"})
                    lab.wait_for(lambda: driver.js("return document.querySelector('#connection').textContent.includes('接続済み')"),
                                 8, "normal UI unavailable")
                    with urlopen(f"http://127.0.0.1:{port}/fixtures/reception-closing.wav", timeout=3) as reply:
                        self.assertEqual(hashlib.sha256(reply.read()).hexdigest(),
                                         "8e8d55bfc74ab88d1872ecc946c0d060febb78fbfbcc81201ff99e3e4eafa6b4")
                    # Reuse the public browser fixture's oscillator-backed
                    # MediaStream; never call the physical getUserMedia.
                    self.assertEqual(driver.js("""
                        document.documentElement.dataset.fixtureMicRequests='0';
                        window.testOscContext=new AudioContext();
                        window.testOsc=testOscContext.createOscillator();
                        window.testGain=testOscContext.createGain(); testGain.gain.value=0;
                        testOsc.connect(testGain); testOsc.start();
                        navigator.mediaDevices.getUserMedia=async () => {
                          document.documentElement.dataset.fixtureMicRequests =
                            String(Number(document.documentElement.dataset.fixtureMicRequests) + 1);
                          const destination=testOscContext.createMediaStreamDestination();
                          testGain.connect(destination); return destination.stream;
                        };
                        return 'ok';
                    """), "ok")
                    lab.wait_for(lambda: not driver.js("return document.querySelector('#beginner-start').disabled"),
                                 8, "normal start unavailable")
                    self.assertFalse(driver.js("return document.querySelector('#beginner-start').checkVisibility()"))
                    self.assertIn("設定", driver.text("#journey-next"))
                    self.assertEqual(driver.text("#settings-pc-start"), "このPCで会話する")
                    self.assertEqual(driver.js("return document.querySelector('#start').getClientRects().length"), 0)
                    self.assertEqual((len(wires), driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)")), (0, 0))
                    def capture_screen(label):
                        if os.environ.get("DENWAMATE_TRANSIENT_CAPTURES") != "1":
                            return
                        capture_dir = lab.PRIVATE / "captures"
                        capture_dir.mkdir(mode=0o700, exist_ok=True)
                        path = capture_dir / ("customer-" + label + "-" + uuid.uuid4().hex + ".png")
                        driver.js("scrollTo(0,0);return true")
                        save_capture_exclusive(path, base64.b64decode(driver.call("/screenshot")))
                        print("FICTIONAL_CUSTOMER_CAPTURE=" + str(path), flush=True)
                    capture_screen("start")

                    def start_call(number):
                        try:
                            lab.wait_for(lambda: not driver.js("const b=document.querySelector('#beginner-start');return b.hidden || b.disabled"),
                                         10, "normal start not available in the rendered UI")
                        except AssertionError as error:
                            detail = driver.js("""const b=document.querySelector('#beginner-start');
                              return {state:document.querySelector('#journey-state').textContent,
                                      next:document.querySelector('#journey-next').textContent,
                                      hidden:b.hidden,disabled:b.disabled,
                                      problem:document.querySelector('#beginner-problem').hidden};""")
                            raise AssertionError(f"{error}: {detail}; phase={server.setup.snapshot()['phase']}") from None
                        open_pc_call_confirmation(driver)
                        self.assertEqual((len(wires), driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)")),
                                         (number - 1, number - 1))
                        self.assertFalse(driver.js("return document.querySelector('#beginner-terms').checked"))
                        self.assertFalse(driver.js("return document.querySelector('#beginner-cost').checked"))
                        self.assertTrue(driver.js("return document.querySelector('#beginner-confirm-start').disabled"))
                        self.assertIn("通常利用では会話時間・応答回数の上限を設けません", driver.text("#beginner-call-conditions"))
                        self.assertNotIn("300秒", driver.text("#beginner-call-conditions"))
                        driver.click("#beginner-terms")
                        driver.click("#beginner-cost")
                        driver.click("#beginner-confirm-start")
                        lab.wait_for(lambda: len(consoles) >= number, 15, "normal receiver not created")
                        console = consoles[number-1]
                        lab.wait_for(lambda: not driver.js("return document.querySelector('#beginner-mic').hidden"),
                                     10, "synthetic caller action unavailable")
                        self.assertEqual((len(wires), driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)")), (number - 1, number - 1))
                        driver.click("#beginner-mic")
                        lab.wait_for(lambda: console.local_caller.external_ready.is_set(), 10, "synthetic caller not ready")
                        try:
                            lab.wait_for(lambda: len(wires) == number and console.call is not None, 20, "normal call not admitted")
                        except AssertionError:
                            raise AssertionError(f"normal call not admitted: phase={server.setup.phase}, "
                                                 f"state={console.state}, failures={incoming_failures}") from None
                        lab.wait_for(lambda: console.call["ai"].input_sent > 3, 8, "synthetic caller PCM missing")
                        self.assertEqual(driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)"), number)
                        # v0.2.18: every normal OpenAI call is offered the text proxy.
                        self.assertEqual(owner_starts[-1][2:], ("browser-user-operation", "gpt-live-1.1",
                            "harema", "gpt-6-luna", None, None, False, True, "external-pcm"))
                        return console

                    def reception(number, name, purpose):
                        wire, commands, console = wires[number-1], captures[number-1], consoles[number-1]
                        wire.engine.stop.set()
                        if wire.engine.thread: wire.engine.thread.join(timeout=1)
                        def emit(event): wire.engine.emit(event)
                        def response(event):
                            emit({"type": "response.event", "delegation_id": "fictional", "event": event})
                        emit({"type": "session.delegation.created", "delegation": {"id": "fictional", "target": "responses"}})
                        response({"type": "response.created", "response": {"id": "fictional-response"}})
                        for field, value, statement in (("name", name, name + "です"),
                                                         ("purpose", purpose, purpose + "です")):
                            emit({"type": "session.input_transcript.delta", "delta": statement, "start_ms": 1, "end_ms": 2})
                            args = {"field": field, "operation": "set", "value": value, "revision": 0,
                                    "evidence": statement, "question": "", "context_version": None}
                            response({"type": "response.output_item.done", "item": {"type": "function_call",
                                "call_id": field, "name": "record_reception_update",
                                "arguments": json.dumps(args, ensure_ascii=False)}})
                            def output():
                                return next((json.loads(item["item"]["output"]) for item in commands
                                             if item.get("item", {}).get("call_id") == field), None)
                            lab.wait_for(lambda: output() is not None, 6, "reception tool result missing")
                            self.assertEqual(output()["status"], "applied")
                        response({"type": "response.completed", "response": {"id": "fictional-response", "output": []}})
                        snapshot = console.read_reception(console.call["control_port"])
                        self.assertEqual(snapshot["fields"]["name"]["state"], "pending")
                        self.assertEqual(snapshot["fields"]["name"]["value"], name)
                        self.assertEqual(snapshot["fields"]["purpose"]["value"], purpose)
                        self.assertEqual(snapshot["fields"]["callback"]["state"], "missing")

                    def remote_end(console):
                        manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                        try:
                            self.assertEqual(manager.action("Hangup", Channel=console.endpoint["uniqueid"])["Response"], "Success")
                        finally:
                            manager.close()

                    def complete_second_with_correction_and_refusal(console, number=2, additional=False):
                        """Use the advertised semantic tool and the owned browser caller, not an API."""
                        engine, commands, peer = wires[number-1].engine, captures[number-1], console.call["ai"]
                        def emit(event): engine.emit(event)
                        def say(text, speaker="caller"):
                            emit({"type": "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta",
                                  "delta": text, "start_ms": 1, "end_ms": 2})
                            lab.wait_for(lambda: peer.ai.transcript_snapshot() and
                                         peer.ai.transcript_snapshot()[-1]["text"] == text, 3, "fixture text missing")
                        def response(event):
                            emit({"type": "response.event", "delegation_id": "finish-fictional", "event": event})
                        def propose(tool, field, operation, value, revision, evidence, question="", refresh=False, version=None):
                            if refresh:
                                peek = propose(tool + "-context", field, "review", "", revision, evidence)
                                version = peek["context"]["version"]
                            args = dict(field=field, operation=operation, value=value, revision=revision,
                                        evidence=evidence, question=question, context_version=version)
                            response({"type": "response.output_item.done", "item": {"type": "function_call",
                                "call_id": tool, "name": "record_reception_update",
                                "arguments": json.dumps(args, ensure_ascii=False)}})
                            def output():
                                return next((json.loads(item["item"]["output"]) for item in commands
                                             if item.get("item", {}).get("call_id") == tool), None)
                            lab.wait_for(lambda: output() is not None, 6, "fixture receipt missing: " + tool)
                            return output()
                        emit({"type": "session.delegation.created", "delegation": {"id": "finish-fictional", "target": "responses"}})
                        response({"type": "response.created", "response": {"id": "finish-fictional-response"}})
                        # Scripted provider events exercise the public route and
                        # state boundaries, not the provider's choice of words.
                        before = console.read_reception(console.call["control_port"])
                        say("担当の方に取り次いでください。")
                        early = propose("early-review", "purpose", "review", "", 1,
                                        "担当の方に取り次いでください。", refresh=True)
                        self.assertEqual(early["status"], "applied", early)
                        self.assertTrue(console.reception_ready(console.call["control_port"]))
                        self.assertFalse(early["review_required"], early)
                        time.sleep(1)
                        self.assertFalse(any(item[0] == console.call_record_id and item[2:] == ("playing", True)
                                             for item in closing_replies), "unanswered transfer started the closing clip")
                        self.assertIsNone(console.reception_finish_request)
                        self.assertFalse(early["reception_complete"], early)
                        self.assertEqual(console.history_save, "not-attempted")
                        stale = propose("stale-finish", "purpose", "finish", "", 1, "架空の水野です",
                                        version=early["context"]["version"])
                        self.assertEqual(stale["status"], "rejected")
                        # Fake normal Live output and synthetic microphone input
                        # overlap on the public PCM route. This is not listening
                        # evidence or a measurement of physical echo handling.
                        before_input = console.local_caller.external_counts["input_forwarded"]
                        before_output = console.local_caller.external_counts["output_forwarded"]
                        say("はい。", "assistant")
                        driver.js("testOscContext.resume();testGain.gain.value=0.15;return true")
                        try:
                            for _ in range(25):
                                emit({"type": "session.output_audio.delta",
                                      "delta": base64.b64encode(b"\x80" * 160).decode()})
                                time.sleep(.02)
                            lab.wait_for(lambda: console.local_caller.external_counts["input_forwarded"] > before_input and
                                         console.local_caller.external_counts["output_forwarded"] > before_output,
                                         5, "fake Live audio and microphone input were not both forwarded")
                        finally:
                            driver.js("testGain.gain.value=0;return true")
                        self.assertEqual(console.read_reception(console.call["control_port"])["fields"], before["fields"])
                        self.assertIsNone(console.reception_finish_request)
                        say("今は取り次げません。", "assistant")
                        say("もういいです。")
                        superseded = propose("superseded-finish", "purpose", "finish", "", 1,
                                             "担当の方に取り次いでください。", version=early["context"]["version"])
                        self.assertEqual(superseded["status"], "rejected")
                        say("取次だけをやめますか、それとも受付をやめますか。", "assistant")
                        say("取次はやめます。折り返しをお願いします。")
                        say("はい。", "assistant")
                        after = console.read_reception(console.call["control_port"])
                        self.assertEqual(after["fields"], before["fields"])
                        self.assertIsNone(console.reception_finish_request)
                        self.assertEqual(console.reception_closing, "idle")
                        correction = "用件は請求書の相談に訂正します。急ぎません。折り返し先はお伝えしません。"
                        say(correction)
                        changed = propose("correct-purpose", "purpose", "set", "請求書の相談。急ぎません", 1, correction)
                        self.assertEqual((changed["status"], changed["reception_complete"]), ("applied", False))
                        refused = propose("refuse-callback", "callback", "refuse", "", 0, correction)
                        self.assertEqual((refused["status"], refused["fields"]["callback"], refused["reception_complete"]),
                                         ("applied", "辞退", False))
                        self.assertIsNone(console.reception_finish_request)
                        say("お名前と訂正後のご用件は、こちらでよろしいですか。", "assistant")
                        answer = "はい、その内容でお願いします。"
                        say(answer)
                        for field, value, revision in (("name", "架空の水野", 1), ("purpose", "請求書の相談。急ぎません", 2)):
                            result = propose("confirm-" + field, field, "confirm", value, revision, answer,
                                             "名前と訂正後の用件", refresh=True)
                            self.assertEqual((result["status"], result["reception_complete"]), ("applied", False), result)
                        result = propose("review-finish", "purpose", "review", "", 2, answer, refresh=True)
                        self.assertFalse(result["reception_complete"], result)
                        result = propose("finish-request", "purpose", "finish", "", 2, answer,
                                         version=result["context"]["version"])
                        self.assertTrue(result["reception_complete"], result)
                        lab.wait_for(lambda: any(c["type"] == "session.commentary.append" and
                                                 c.get("event_id", "").startswith("reception_end_")
                                                 for c in commands), 6, "short ending not requested")
                        self.assertEqual(sum(c["type"] == "session.commentary.append" and
                                             c.get("event_id", "").startswith("reception_end_") for c in commands), 1)
                        if additional:
                            before_input = peer.completion_observation()["input_speech_epoch"]
                            before_forwarded = console.local_caller.external_counts["input_forwarded"]
                            driver.js("testOscContext.resume();testGain.gain.value=0.15;return true")
                            try:
                                lab.wait_for(lambda: driver.js("return testOscContext.state") == "running",
                                             5, "fictional microphone source was not running")
                                lab.wait_for(lambda: peer.completion_observation()["input_speech_epoch"] > before_input,
                                             5, "fictional microphone input was not forwarded during closing")
                            finally:
                                driver.js("testGain.gain.value=0;return true")
                            self.assertGreater(console.local_caller.external_counts["input_forwarded"], before_forwarded)
                            addition = "追加で明日の午後に確認してください。"
                            say(addition)
                            lab.wait_for(lambda: console.reception_closing == "interrupted", 3,
                                         "additional caller request did not interrupt closing")
                            self.assertTrue(any(item[0] == console.call_record_id and item[2:] == ("interrupted", True)
                                                for item in closing_replies))
                            self.assertFalse(any(item[0] == console.call_record_id and item[2:] == ("played", True)
                                                 for item in closing_replies))
                            self.assertIs(console.call["ai"], peer)
                            self.assertIsNone(console.reception_finish_request)
                            added = propose("add-purpose", "purpose", "append", "明日の午後に確認", 2, addition)
                            self.assertEqual((added["status"], added["reception_complete"]), ("applied", False))
                            return
                        say("受付を承りました。お電話ありがとうございました。", "assistant")
                        emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 320).decode()})
                        response({"type": "response.completed", "response": {"id": "finish-fictional-response", "output": []}})

                    first = start_call(1)
                    reception(1, "架空の若月", "会議の相談")
                    lab.wait_for(lambda: "確認待ち" in driver.text("#field-name") or "未確認" in driver.text("#field-name"),
                                 8, "first candidate not rendered")
                    capture_screen("active")
                    first_binding = dict(first.status()["binding"])
                    first_nonce = owner_starts[0][1]
                    remote_end(first)
                    lab.wait_for(lambda: "次の会話を始められます" in driver.text("#journey-state"),
                                 30, "normal first call did not rearm in the real UI")
                    self.assertEqual(server.setup.snapshot()["result"]["reason"], "channel-ended", first.media_diagnostic)
                    self.assertEqual(first.summary["end_reason"], "channel-ended")
                    self.assertEqual(first.history_save, "saved")
                    self.assertFalse(first.media_fault_precedes_finish())
                    self.assertFalse(first.local_caller.external_failed)
                    self.assertIsNone(first.local_caller.first_external_fault)
                    self.assertEqual((len(wires), driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)")), (1, 1))
                    self.assertFalse(driver.js("return document.querySelector('#beginner-start').hidden"))
                    self.assertFalse(driver.js("return document.querySelector('#beginner-results').hidden"))
                    lab.wait_for(lambda: not driver.js("return document.querySelector('#recent-reception').hidden"),
                                 8, "unhandled receipt not shown")
                    self.assertIn("会議の相談", driver.text("#recent-reception-text"))
                    self.assertNotIn("synthetic-key", driver.js("return document.body.innerText"))
                    with urlopen(f"http://127.0.0.1:{port}/reception-history", timeout=3) as reply:
                        records = json.load(reply)["records"]
                    saved = next(item for item in records if item["call_record_id"] == first_binding["call_record_id"])
                    self.assertEqual((saved["end_status"], saved["fields"]["name"]["state"],
                                      saved["fields"]["purpose"]["value"]), ("ended", "pending", "会議の相談"))
                    with urlopen(f"http://127.0.0.1:{port}/reception-transcript/{first_binding['call_record_id']}", timeout=3) as reply:
                        archived = json.load(reply)
                    self.assertEqual(archived["status"], "saved")
                    self.assertIn("架空の若月です", [part["text"] for part in archived["fragments"]])
                    capture_screen("next")
                    if os.environ.get("DENWAMATE_TRANSIENT_CAPTURES") == "1":
                        driver.click("#beginner-results")
                        capture_screen("result")
                        driver.click("#beginner-history")
                        lab.wait_for(lambda: "架空の若月" in driver.text("#history-list"), 5, "fictional history missing")
                        capture_screen("history")
                        driver.click("#nav-reception")

                    second = start_call(2)
                    # Observe the real decoded closing graph, without replacing
                    # the source or feeding microphone or network input.
                    driver.js("""
                        window.fixtureClosingGraph = null;
                        window.fixtureWorkletMessages = [];
                        window.fixtureClosingPort = null;
                        const post = MessagePort.prototype.postMessage;
                        MessagePort.prototype.postMessage = function(...args) {
                          if (args[0]?.type === 'clear-playback') window.fixtureClosingPort = this;
                          if (args[0]?.type === 'gain') fixtureWorkletMessages.push({port: this, value: args[0].value});
                          return post.apply(this, args);
                        };
                        window.fixtureCallerGains = () => fixtureWorkletMessages
                          .filter(item => item.port === fixtureClosingPort).map(item => item.value);
                        const connect = AudioNode.prototype.connect;
                        AudioNode.prototype.connect = function(destination, ...rest) {
                          const result = connect.call(this, destination, ...rest);
                          if (this instanceof AudioBufferSourceNode && this.buffer &&
                              Math.abs(this.buffer.duration - 7.329) < .02 &&
                              destination instanceof GainNode) {
                            const analyser = this.context.createAnalyser();
                            analyser.fftSize = 256;
                            const sink = this.context.createGain();
                            sink.gain.value = 0;
                            connect.call(destination, analyser);
                            connect.call(analyser, sink);
                            connect.call(sink, this.context.destination);
                            window.fixtureClosingGraph = {source: this, gain: destination, analyser};
                          }
                          return result;
                        };
                        window.fixtureClosingPeak = () => {
                          const values = new Float32Array(fixtureClosingGraph.analyser.fftSize);
                          fixtureClosingGraph.analyser.getFloatTimeDomainData(values);
                          return Math.max(...values.map(Math.abs));
                        };
                        return true;
                    """)
                    second_binding = dict(second.status()["binding"])
                    self.assertNotEqual(first_binding["call_record_id"], second_binding["call_record_id"])
                    self.assertNotEqual(first_binding["connection_generation"], second_binding["connection_generation"])
                    self.assertNotEqual(first_nonce, owner_starts[1][1])
                    with connect(f"ws://127.0.0.1:{port}/control", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
                        for old in (first_binding, {**second_binding, "connection_generation": first_binding["connection_generation"]},
                                    {**second_binding, "owner": "human"}):
                            ws.send(json.dumps({"action": "hangup", **old}))
                            while True:
                                reply = json.loads(ws.recv(timeout=3))
                                if reply["type"] == "result": break
                            self.assertFalse(reply["ok"])
                    with connect(f"ws://127.0.0.1:{port}/setup", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))["token"]
                        ws.send(json.dumps({"action": "prepare", "token": token, "settings": prepared_settings[0]}))
                        self.assertFalse(json.loads(ws.recv(timeout=3))["ok"])
                        ws.send(json.dumps({"action": "cancel", "token": token, "nonce": owner_starts[1][1]}))
                        self.assertFalse(json.loads(ws.recv(timeout=3))["ok"])
                        ws.send(json.dumps({"action": "clear-transcript", "token": token, "binding": first_binding}))
                        self.assertFalse(json.loads(ws.recv(timeout=3))["ok"])
                    # Exercise the old nonce on the actual owning socket too.
                    old_cancel = ("try { setupSocket.send(JSON.stringify({action:'cancel',token:setupToken,nonce:" +
                                  json.dumps(first_nonce) + "})); document.documentElement.dataset.oldCancel='sent'; } " +
                                  "catch (error) { document.documentElement.dataset.oldCancel=error.name; }")
                    self.assertEqual(driver.js("const s=document.createElement('script');s.textContent=" +
                        json.dumps(old_cancel) + ";document.head.append(s);s.remove();" +
                        "return document.documentElement.dataset.oldCancel"), "sent")
                    lab.wait_for(lambda: "中止を確認できませんでした" in driver.text("#journey-state"),
                                 5, "old owner nonce was not rejected")
                    self.assertFalse(server.setup.stop_event.is_set())
                    self.assertIs(second.call["ai"], second.resources["ai"])
                    wires[0].engine.emit({"type": "session.input_transcript.delta",
                                          "delta": "古い架空イベント", "start_ms": 1, "end_ms": 2})
                    reception(2, "架空の水野", "資料の相談")
                    visible = driver.js("return document.body.innerText")
                    for diagnostic in ("Python console", "架空の受付例を投入", "操作の受理と媒体観測を分離", "媒体の経路診断"):
                        self.assertNotIn(diagnostic, visible)
                    lab.wait_for(lambda: "確認待ち" in driver.text("#field-name") or "未確認" in driver.text("#field-name"),
                                 8, "unconfirmed candidate not rendered")
                    self.assertNotIn("古い架空イベント",
                                     [part["text"] for part in second.status()["transcript"]["fragments"]])
                    complete_second_with_correction_and_refusal(second)
                    lab.wait_for(lambda: driver.js("return !!window.fixtureClosingGraph"), 8,
                                 "fixed closing graph was not created")
                    lab.wait_for(lambda: any(item[0] == second.call_record_id and item[2:] == ("playing", True)
                                             for item in closing_replies), 5, "closing did not start")
                    self.assertEqual(driver.js("const gains=fixtureCallerGains();return gains[gains.length-1]"), 0)
                    driver.js("""const volume=document.querySelector('#volume');
                        volume.value='0.3'; volume.dispatchEvent(new Event('input')); return true;""")
                    self.assertAlmostEqual(driver.js("return fixtureClosingGraph.gain.gain.value"), 0.3, places=5)
                    lab.wait_for(lambda: driver.js("return fixtureClosingPeak()") > 0.00001, 3,
                                 "closing output did not render nonzero samples")
                    driver.js("""const volume=document.querySelector('#volume');
                        volume.value='0'; volume.dispatchEvent(new Event('input')); return true;""")
                    self.assertEqual(driver.js("return fixtureClosingGraph.gain.gain.value"), 0)
                    time.sleep(.12)
                    self.assertEqual(driver.js("return fixtureClosingPeak()"), 0)
                    self.assertEqual(driver.js("const gains=fixtureCallerGains();return gains[gains.length-1]"), 0)
                    self.assertFalse(any(item[0] == second.call_record_id and item[2:] == ("played", True)
                                         for item in closing_replies), "muting must not end playback")
                    driver.js("""const volume=document.querySelector('#volume');
                        volume.value='0.45'; volume.dispatchEvent(new Event('input')); return true;""")
                    self.assertAlmostEqual(driver.js("return fixtureClosingGraph.gain.gain.value"), 0.45, places=5)
                    lab.wait_for(lambda: driver.js("return fixtureClosingPeak()") > 0.00001, 3,
                                 "closing output did not resume while playing")
                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle", 30, "second call did not rearm")
                    self.assertEqual(second.summary["end_reason"], "reception-complete")
                    self.assertEqual(second.history_save, "saved")
                    with urlopen(f"http://127.0.0.1:{port}/reception-history", timeout=3) as reply:
                        records = json.load(reply)["records"]
                    second_saved = next(item for item in records if item["call_record_id"] == second_binding["call_record_id"])
                    self.assertEqual((second_saved["end_status"], second_saved["fields"]["name"]["value"],
                                      second_saved["fields"]["purpose"]["value"]), ("ended", "架空の水野", "請求書の相談。急ぎません"))
                    self.assertEqual(second_saved["fields"]["callback"]["state"], "refused")
                    with urlopen(f"http://127.0.0.1:{port}/reception-transcript/{second_binding['call_record_id']}", timeout=3) as reply:
                        second_archive = json.load(reply)
                    self.assertEqual(second_archive["status"], "saved")
                    second_texts = [part["text"] for part in second_archive["fragments"]]
                    self.assertIn("架空の水野です", second_texts)
                    self.assertNotIn("架空の若月です", second_texts)
                    self.assertNotIn("古い架空イベント", second_texts)
                    self.assertEqual((len(wires), driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)")), (2, 2))
                    lab.wait_for(lambda: not driver.js("return document.querySelector('#beginner-acknowledge').disabled"),
                                 8, "old-nonce warning cannot yet be acknowledged")
                    driver.click("#beginner-acknowledge")

                    additional = start_call(3)
                    additional_binding = dict(additional.status()["binding"])
                    reception(3, "架空の水野", "資料の相談")
                    complete_second_with_correction_and_refusal(additional, number=3, additional=True)
                    self.assertEqual(len(wires), 3)
                    lab.wait_for(lambda: driver.text("#journey-state") == "AIが応対中です",
                                 8, "additional request did not leave the public call active")
                    remote_end(additional)
                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle", 30,
                                 "additional-request call did not rearm")
                    with urlopen(f"http://127.0.0.1:{port}/reception-history", timeout=3) as reply:
                        records = json.load(reply)["records"]
                    additional_saved = next(item for item in records if item["call_record_id"] == additional_binding["call_record_id"])
                    self.assertIn("明日の午後に確認", additional_saved["fields"]["purpose"]["value"])

                    # A local finish request is not a media gate. Disconnect
                    # the actual still-active caller just after that request.
                    boundary = start_call(4)
                    boundary_binding = dict(boundary.status()["binding"])
                    original_note = boundary.note_finish_request
                    boundary_faults = []
                    lab.wait_for(lambda: driver.text("#journey-state") == "AIが応対中です",
                                 8, "boundary call not yet rendered as active")
                    button = driver.call("/element", {"using": "css selector", "value": "#beginner-stop"})
                    state_script = """const b=document.querySelector('#beginner-stop');
                      return {hidden:b.hidden,disabled:b.disabled,label:b.textContent,
                              standardEnd:document.body.dataset.standardEnd};"""
                    before_hover = driver.js(state_script)
                    self.assertEqual(before_hover, {"hidden": False, "disabled": False,
                        "label": "会話を終える", "standardEnd": "true"})
                    driver.call("/actions", {"actions": [{"type": "pointer", "id": "hover-test",
                        "parameters": {"pointerType": "mouse"}, "actions": [
                            {"type": "pointerMove", "duration": 0, "origin": button, "x": 0, "y": 0}]}]})
                    self.assertEqual(driver.js(state_script), before_hover)
                    hover = driver.js("""const b=document.querySelector('#beginner-stop'), s=getComputedStyle(b);
                      const rgb=c=>c.match(/[\\d.]+/g).slice(0,3).map(Number);
                      const lum=c=>rgb(c).map(v=>v/255).map(v=>v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4)
                        .reduce((a,v,i)=>a+v*[0.2126,0.7152,0.0722][i],0);
                      const a=lum(s.color), z=lum(s.backgroundColor);
                      return {hover:b.matches(':hover'), opacity:Number(s.opacity),
                              contrast:(Math.max(a,z)+0.05)/(Math.min(a,z)+0.05)};""")
                    self.assertTrue(hover["hover"])
                    self.assertEqual(hover["opacity"], 1)
                    self.assertGreaterEqual(hover["contrast"], 4.5, hover)
                    def disconnect_before_gate(call, reason, source, trigger=None):
                        original_note(call, reason, source, trigger)
                        if not boundary_faults:
                            self.assertFalse(boundary.local_caller.external_gated)
                            self.assertFalse(call["endpoint"]["ended"])
                            boundary.local_caller.detach_external()
                            boundary_faults.append(boundary.local_caller.first_external_fault)
                    with patch.object(boundary, "note_finish_request", side_effect=disconnect_before_gate):
                        driver.click("#beginner-stop")
                        lab.wait_for(lambda: server.setup.phase in {"finished", "idle"} and
                                     (server.setup.thread is None or not server.setup.thread.is_alive()),
                                     30, "boundary fault did not finish")
                    self.assertEqual(len(boundary_faults), 1)
                    self.assertGreater(boundary_faults[0]["monotonic_ns"], boundary.finish_request["monotonic_ns"])
                    self.assertEqual(boundary.summary["end_reason"], "media-fault")
                    self.assertEqual(boundary.summary["media_diagnostic"]["first_error"], boundary_faults[0])
                    self.assertTrue(boundary.media_fault_precedes_finish())
                    lab.wait_for(lambda: "次の会話を始められます" in driver.text("#journey-state"),
                                 10, "saved and recovered fault did not rearm")
                    recovered = server.setup.snapshot()
                    self.assertEqual((recovered["phase"], recovered["result"]["reason"]), ("idle", "media-fault"))
                    self.assertEqual((boundary.history_save, boundary.status()["transcript_save"]), ("saved", "saved"))
                    self.assertIn("媒体障害", driver.text("#journey-state") + driver.text("#journey-next"))
                    self.assertFalse(driver.js("return document.querySelector('#beginner-start').hidden"))
                    self.assertFalse(driver.js("return document.querySelector('#beginner-results').hidden"))
                    self.assertEqual((len(wires), driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)")), (4, 4))
                    with urlopen(f"http://127.0.0.1:{port}/reception-history", timeout=3) as reply:
                        records = json.load(reply)["records"]
                    saved_fault = next(item for item in records if item["call_record_id"] == boundary_binding["call_record_id"])
                    self.assertEqual((saved_fault["end_reason"], saved_fault["end_status"]), ("media-fault", "fault"))
                    self.assertEqual(saved_fault["media_diagnostic"]["first_error"], boundary_faults[0])
                    with urlopen(f"http://127.0.0.1:{port}/reception-transcript/{boundary_binding['call_record_id']}", timeout=3) as reply:
                        self.assertEqual(json.load(reply)["status"], "saved")

                    # The real external-caller disconnect precedes finish, and
                    # a real failing history write must remain visible.
                    third = start_call(5)
                    with patch.object(history, "save", side_effect=OSError("fixture storage failure")):
                        third.local_caller.detach_external()
                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 30, "fault did not finish")
                    failed = server.setup.snapshot()
                    self.assertEqual(failed["result"]["reason"], "media-fault")
                    self.assertEqual(third.history_save, "failed")
                    self.assertEqual(third.summary["end_reason"], "media-fault")
                    self.assertTrue(third.media_fault_precedes_finish())
                    self.assertEqual(len(wires), 5)
                    lab.wait_for(lambda: not driver.js("return document.querySelector('#beginner-results').hidden") and
                                 not driver.js("return document.querySelector('#beginner-reset').hidden"),
                                 8, "failed result not displayed")
                    self.assertNotIn("次の会話を始められます", driver.text("#journey-state"))
                    driver.click("#beginner-results")
                    self.assertIn("保存に失敗", driver.text("#beginner-save"))
                    self.assertIn("今回の保存は失敗", driver.text("#beginner-history"))
                    self.assertTrue(driver.js("return document.querySelector('#beginner-reset').disabled"))
                    self.assertTrue(driver.js("return document.querySelector('#api-reset').disabled"))
                    legacy = driver.js("return JSON.parse(localStorage.getItem('denwamate.reception-history.v1') || '[]')")
                    self.assertNotIn(third.call_record_id, [item["id"] for item in legacy])
                    driver.click("#result-unsaved-ack")
                    self.assertFalse(driver.js("return document.querySelector('#beginner-reset').disabled"))
                    driver.click("#beginner-reset")
                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle", 8, "failed result reset unavailable")

                    def finish_without_callback(number, utterances, name, purpose, name_index, recipient_index,
                                                name_correction=None):
                        console = start_call(number)
                        binding = dict(console.status()["binding"])
                        engine, commands, peer = wires[number - 1].engine, captures[number - 1], console.call["ai"]
                        engine.stop.set()
                        if engine.thread:
                            engine.thread.join(timeout=1)
                        def emit(event):
                            engine.emit(event)
                        def response(event):
                            emit({"type": "response.event", "delegation_id": f"simple-{number}", "event": event})
                        emit({"type": "session.delegation.created",
                              "delegation": {"id": f"simple-{number}", "target": "responses"}})
                        response({"type": "response.created", "response": {"id": f"simple-response-{number}"}})
                        def propose(field, operation, value, revision, evidence, version, call_id):
                            args = dict(field=field, operation=operation, value=value, revision=revision,
                                        evidence=evidence, question="", context_version=version)
                            response({"type": "response.output_item.done", "item": {"type": "function_call",
                                      "call_id": call_id, "name": "record_reception_update",
                                      "arguments": json.dumps(args, ensure_ascii=False)}})
                            def output():
                                return next((json.loads(item["item"]["output"]) for item in commands
                                             if item.get("item", {}).get("call_id") == call_id), None)
                            lab.wait_for(lambda: output() is not None, 6, "fixture receipt missing")
                            return output()
                        for index, text in enumerate(utterances):
                            emit({"type": "session.input_transcript.delta", "delta": text, "start_ms": 1, "end_ms": 2})
                            lab.wait_for(lambda: peer.ai.transcript_snapshot() and
                                         peer.ai.transcript_snapshot()[-1]["text"] == text, 3, "caller text missing")
                            if index == 0:
                                # Transcript delivery alone does not update
                                # structured reception. The fake backend below
                                # proposes values only after the missing-field
                                # reminder; no provider behavior is inferred.
                                fields = console.read_reception(console.call["control_port"])["fields"]
                                self.assertEqual((fields["name"]["state"], fields["purpose"]["state"]),
                                                 ("missing", "missing"))
                                lab.wait_for(lambda: any(c.get("type") == "session.instructions.append" and
                                                         c.get("event_id", "").startswith("reception_missing_")
                                                         for c in commands), 5, "missing-field reminder not sent")
                            if index == recipient_index:
                                # The quoted words are real caller material but
                                # identify only the intended recipient, not the caller.
                                wrong = propose("name", "set", "架空の三島", 0, "架空の三島",
                                                None, f"recipient-{number}")
                                self.assertNotEqual(wrong["status"], "applied", wrong)
                                self.assertEqual(console.read_reception(console.call["control_port"])["fields"]["name"]["state"], "missing")
                                invented = propose("callback", "set", "0000000000", 0, "架空の三島",
                                                   None, f"invented-number-{number}")
                                self.assertNotEqual(invented["status"], "applied", invented)
                                self.assertEqual(console.read_reception(console.call["control_port"])["fields"]["callback"]["state"], "missing")
                        name_result = propose("name", "set", name, 0, utterances[name_index], None, f"name-{number}")
                        self.assertEqual(name_result["status"], "applied")
                        purpose_result = propose("purpose", "set", purpose, 0, utterances[-1], None, f"purpose-{number}")
                        self.assertEqual(purpose_result["status"], "applied")
                        lab.wait_for(lambda: name in driver.text("#field-name") and purpose in driver.text("#field-purpose"),
                                     8, "fictional reception values not rendered")
                        current_context = purpose_result["context"]
                        if name_correction is not None:
                            name, correction = name_correction
                            emit({"type": "session.input_transcript.delta", "delta": correction, "start_ms": 1, "end_ms": 2})
                            lab.wait_for(lambda: peer.ai.transcript_snapshot() and
                                         peer.ai.transcript_snapshot()[-1]["text"] == correction, 3, "caller correction missing")
                            changed = propose("name", "set", name, 1, correction, None, f"name-correction-{number}")
                            self.assertEqual(changed["status"], "applied", changed)
                            self.assertEqual(changed["context"]["fields"]["name"],
                                             {"state": "pending", "value": name, "revision": 2})
                            current_context = changed["context"]
                            lab.wait_for(lambda: name in driver.text("#field-name"), 8, "caller correction not rendered")
                        self.assertEqual(console.read_reception(console.call["control_port"])["fields"]["callback"]["state"], "missing")
                        review = propose("purpose", "review", "", 1, utterances[-1],
                                         current_context["version"], f"review-{number}")
                        self.assertFalse(review["reception_complete"], review)
                        finish_evidence = name_correction[1] if name_correction is not None else utterances[-1]
                        finish = propose("purpose", "finish", "", 1, finish_evidence,
                                         review["context"]["version"], f"finish-{number}")
                        self.assertTrue(finish["reception_complete"], finish)
                        lab.wait_for(lambda: any(c["type"] == "session.commentary.append" and
                                                 c.get("event_id", "").startswith("reception_end_")
                                                 for c in commands), 6, "short ending not requested")
                        return console, binding, engine, response

                    driver.js("""
                        window.fixturePreviousClosing = null;
                        window.fixtureDuplicatePlayed = 0;
                        window.fixtureStalePlayed = 0;
                        const send = WebSocket.prototype.send;
                        WebSocket.prototype.send = function(data) {
                          let event;
                          try { event = typeof data === 'string' ? JSON.parse(data) : null; } catch (_) {}
                          if (event?.type === 'fixed-closing-result' && event.state === 'playing' && window.fixturePreviousClosing) {
                            send.call(this, JSON.stringify({type:'fixed-closing-result', token:window.fixturePreviousClosing, state:'played'}));
                            window.fixtureStalePlayed++;
                          }
                          send.call(this, data);
                          if (event?.type === 'fixed-closing-result' && event.state === 'played') {
                            window.fixturePreviousClosing = event.token;
                            send.call(this, data);
                            window.fixtureDuplicatePlayed++;
                          }
                        };
                        return true;
                    """)
                    with patch.object(history, "save", wraps=history.save) as saves:
                        for number, utterances, initial_name, name, purpose, name_index, recipient_index, correction in (
                            (6, ["架空の三島", "さんへお願いします。", "架空の小波です。", "会議の相談です。"],
                             "架空の小波", "架空の朝霧", "会議の相談", 2, 1,
                             ("架空の朝霧", "名前は架空の朝霧に訂正します。")),
                            (7, ["架空の三島さんへ資料の相談です。私は架空の朝霧です。"],
                             "架空の朝霧", "架空の朝霧", "資料の相談", 0, 0, None),
                            (8, ["架空の三島さんへ資料の相談です。私は架空の三島です。"],
                             "架空の三島", "架空の三島", "資料の相談", 0, 0, None),
                        ):
                            before = saves.call_count
                            simple, binding, engine, response = finish_without_callback(
                                number, utterances, initial_name, purpose, name_index, recipient_index, correction)
                            self.assertEqual(saves.call_count, before, "history saved before closing audio")
                            self.assertIsNone(simple.finish_request)
                            engine.emit({"type": "session.output_transcript.delta",
                                         "delta": "ご用件を承りました。お電話ありがとうございました。それでは失礼いたします。",
                                         "start_ms": 1, "end_ms": 2})
                            engine.emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 320).decode()})
                            # This is a backend response completion, not proof
                            # that Live speech generation has completed.
                            response({"type": "response.completed", "response": {"id": f"simple-response-{number}", "output": []}})
                            # A later Live chunk is deliberately delayed longer
                            # than the old quiet-time heuristic. The receiver
                            # must not finish while this response is unfinished.
                            time.sleep(1.5)
                            self.assertIsNone(simple.finish_request)
                            self.assertEqual(saves.call_count, before, "history saved during closing speech")
                            engine.emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 320).decode()})
                            lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle", 30, "simple call did not rearm")
                            self.assertEqual(simple.summary["end_reason"], "reception-complete")
                            self.assertEqual(saves.call_count, before + 1, "history was not saved exactly once")
                            played = [item for item in closing_replies if item[0] == binding["call_record_id"] and item[2] == "played"]
                            self.assertEqual([item[3] for item in played if item[1] == played[-1][1]], [True, False])
                            with urlopen(f"http://127.0.0.1:{port}/reception-history", timeout=3) as reply:
                                records = json.load(reply)["records"]
                            saved_simple = next(item for item in records if item["call_record_id"] == binding["call_record_id"])
                            self.assertEqual((saved_simple["fields"]["name"]["value"],
                                              saved_simple["fields"]["purpose"]["value"],
                                              saved_simple["fields"]["callback"]["state"]), (name, purpose, "missing"))
                            lab.wait_for(lambda: purpose in driver.text("#recent-reception-text"), 8, "saved value not displayed")
                    self.assertEqual(driver.js("return window.fixtureDuplicatePlayed"), 3)
                    self.assertEqual(driver.js("return window.fixtureStalePlayed"), 2)

                    # A cleanup exception occurs after stopping our fixture PBX,
                    # so the test leaks no process but cannot claim recovery.
                    fourth = start_call(9)
                    original_terminate = trial.IncomingConsole.terminate
                    def uncertain_terminate(process):
                        original_terminate(process)
                        if process is fourth.resources.get("asterisk"):
                            raise subprocess.TimeoutExpired("fixture PBX cleanup observation", 3)
                    with patch.object(fourth, "terminate", side_effect=uncertain_terminate):
                        remote_end(fourth)
                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 30, "uncertain cleanup not finished")
                    uncertain = server.setup.snapshot()
                    self.assertEqual(uncertain["result"]["reason"], "error")
                    self.assertNotEqual(uncertain["result"].get("owned_pbx_stopped"), True)
                    self.assertEqual(fourth.resources["asterisk"].poll() is not None, True)
                    self.assertEqual(len(wires), 9)
                    with connect(f"ws://127.0.0.1:{port}/setup", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))["token"]
                        ws.send(json.dumps({"action": "reset", "token": token}))
                        self.assertFalse(json.loads(ws.recv(timeout=3))["ok"])
                        ws.send(json.dumps({"action": "prepare", "token": token, "settings": prepared_settings[0]}))
                        self.assertFalse(json.loads(ws.recv(timeout=3))["ok"])
                    self.assertEqual(server.setup.snapshot()["phase"], "finished")
                    lab.wait_for(lambda: not driver.js("return document.querySelector('#beginner-results').hidden"),
                                 8, "unconfirmed cleanup not rendered")
                    self.assertNotIn("次の会話を始められます", driver.text("#journey-state"))
                    self.assertTrue(driver.js("return document.querySelector('#beginner-start').hidden"))
                    self.assertEqual((len(wires), driver.js("return Number(document.documentElement.dataset.fixtureMicRequests)")), (9, 9))
                    driver.js("testOsc.stop();testOscContext.close();return true")
                    server.shutdown()
                    server_thread.join(timeout=5)
            finally:
                if driver.session:
                    if driver.bidi: driver.bidi.close()
                    try: driver.call("", method="DELETE")
                    except OSError: pass
                if process is not None and process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try: process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL); process.wait(timeout=3)
                for wire in wires:
                    wire.close()
                store.close()

    def test_public_transcript_firefox_fixture(self):
        self.browser_reception_cases(live=True, via_ui=True)

    def test_live_incoming_delayed_start_rejects_stale_captured_input(self):
        """An external caller speaks during startup, unlike the fixed UI caller."""
        server, caller = app.LoopbackLiveServer("prompt"), AudioCaller()
        send, timers, manager, forwarded = server.engine.send, [], None, []
        def delayed(message):
            if json.loads(message)["type"] == "session.start":
                timer = threading.Timer(0.8, lambda: send(message))
                timers.append(timer)
                timer.start()
            else:
                send(message)
        server.engine.send = delayed
        def connector(**_options):
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{server.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            return ai
        stop = threading.Event()
        def observe(_stage, console):
            nonlocal manager
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                reply = manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                                       Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
                self.assertEqual(reply["Response"], "Success")
            if console.call and console.call["ai"].input_sent >= 35:
                forwarded.append(console.media())
                stop.set()
        args = live_trial.parser().parse_args(self.live_arguments())
        args.max_elapsed, args.max_usage_seconds, args.incoming_wait = 8, 100, 3
        try:
            result = live_trial.run(args, connector=connector, stdin=io.StringIO("synthetic-key\n"),
                                    observer=observe, stop_event=stop)
            self.assertEqual(result["reason"], "incoming-fault", forwarded)
            self.assertEqual(result["finalization"], "closed")
            self.assertTrue(result["owned_pbx_stopped"])
            self.assertFalse(result["channel_end_confirmed"])
            self.assertEqual(result["connection_attempts"], 1)
            media = result["media_observation"]
            self.assertGreater(int(media["input_dropped"]), 0)
            self.assertGreater(int(media["input_max_wait_ms"]), 500)
            self.assertEqual(media["ai_forwarded"], "0")
            self.assertEqual(media["identity_authorized"], "false")
            self.assertEqual(list(server.engine.inputs), [])
        finally:
            if manager: manager.close()
            caller.close()
            for timer in timers: timer.join(timeout=2)
            server.close()

    def phone_free_failure_checks(self):
        """No AI transport on failed/absent Local admission; always reclaim owned PBX."""
        from local_caller import LocalCaller
        for kind in ("refused", "timeout"):
            attempts = []
            def connector(**_):
                attempts.append(True)
                raise AssertionError("connector invoked before admission")
            args = live_trial.parser().parse_args(self.live_arguments())
            args.incoming_wait = 2
            args.max_elapsed = 10
            args.incoming_local_caller = True
            def originate(_caller):
                if kind == "refused": raise RuntimeError("local origination refused")
            with self.subTest(kind=kind), patch.object(LocalCaller, "originate", originate):
                result = live_trial.run(args, connector=connector, stdin=io.StringIO("synthetic-key\n"))
                self.assertEqual(result["reason"], "incoming-fault" if kind == "refused" else "incoming-timeout")
                self.assertEqual(result["connection_attempts"], 0)
                self.assertEqual(result["finalization"], "not-started")
                self.assertFalse(result["channel_end_confirmed"])
                self.assertTrue(result["owned_pbx_stopped"])
                self.assertEqual(attempts, [])

        # The runner's own start thread can fail before any connector or call.
        original_start = threading.Thread.start
        def fail_start(thread):
            target = getattr(thread, "_target", None)
            if getattr(target, "__module__", "") == "incoming_trial" and getattr(target, "__name__", "") == "start":
                raise RuntimeError("synthetic-key")
            return original_start(thread)
        args = live_trial.parser().parse_args(self.live_arguments())
        args.incoming_local_caller = True
        connector = Mock()
        with patch.object(threading.Thread, "start", fail_start):
            result = live_trial.run(args, connector=connector, stdin=io.StringIO("synthetic-key\n"))
        connector.assert_not_called()
        self.assertEqual(result["reason"], "incoming-fault")
        self.assertEqual(result["connection_attempts"], 0)
        self.assertEqual(result["finalization"], "not-started")
        self.assertEqual(result["startup_diagnostic"]["failure"], "thread_start")
        self.assertIsNone(result["startup_diagnostic"]["stage"])
        self.assertNotIn("synthetic-key", json.dumps(result))

        # A created transport can fail sending session.start before call exists.
        transports, attempts = [], []
        def failed_start(**options):
            attempts.append(options["api_key"] == "synthetic-key")
            transport = app.MockLiveTransport()
            transports.append(transport)
            transport.send = Mock(side_effect=TimeoutError("synthetic-key"))
            return app.OpenAILiveAdapter(transport)
        args.incoming_wait, args.max_elapsed = 4, 10
        result = live_trial.run(args, connector=failed_start, stdin=io.StringIO("synthetic-key\n"))
        self.assertEqual(result["reason"], "incoming-timeout")  # Preserve the existing runner's TimeoutError mapping.
        self.assertEqual((result["connection_attempts"], attempts), (1, [True]))
        self.assertTrue(result["owned_pbx_stopped"])
        self.assertFalse(result["channel_end_confirmed"])
        self.assertEqual(result["finalization"], "unconfirmed")
        self.assertEqual((result["startup_diagnostic"]["stage"], result["startup_diagnostic"]["failure"]),
                         ("ws_established", "timeout"))
        self.assertIsNone(result["startup_diagnostic"]["elapsed_seconds"]["session_start_sent"])
        self.assertNotIn("synthetic-key", json.dumps(result))

        # Fail the watchdog and peer threads after a connector succeeded. Both
        # must retain the last real stage and reclaim the newly made transport.
        for kind in ("watchdog", "peer"):
            attempts, made = [], []
            def connector_after_admission(**options):
                attempts.append(options["api_key"] == "synthetic-key")
                transport = app.MockLiveTransport()
                made.append(transport)
                return app.OpenAILiveAdapter(transport)
            def fail_peer(thread):
                target = getattr(thread, "_target", None)
                if getattr(target, "__name__", "") == "send_input":
                    raise RuntimeError("synthetic-key")
                return original_start(thread)
            fail = (patch.object(threading.Timer, "start", side_effect=RuntimeError("synthetic-key"))
                    if kind == "watchdog" else patch.object(threading.Thread, "start", fail_peer))
            with self.subTest(kind=kind), fail:
                result = live_trial.run(args, connector=connector_after_admission, stdin=io.StringIO("synthetic-key\n"))
                self.assertEqual(result["reason"], "incoming-fault")
                self.assertEqual((result["connection_attempts"], attempts), (1, [True]))
                self.assertTrue(result["owned_pbx_stopped"])
                self.assertFalse(result["channel_end_confirmed"])
                self.assertEqual(result["finalization"], "unconfirmed")
                self.assertTrue(made[0].stop.is_set())
                self.assertEqual(result["startup_diagnostic"]["stage"],
                                 "ws_established" if kind == "watchdog" else "session_start_sent")
                self.assertEqual(result["startup_diagnostic"]["failure"],
                                 "thread_start" if kind == "watchdog" else "unknown")
                self.assertNotIn("synthetic-key", json.dumps(result))

    def test_phone_free_combined_start_delay_keeps_admission(self):
        self.phone_free_delayed_start_check(connect_delay=1.5, start_delay=1.1, responses=True, full_clip=True)

    def test_full_clip_input_oracle_rejects_damage(self):
        from speech_media import anchors
        clip = load_clip("caller")
        raw = struct.pack("<" + "h" * len(clip), *clip)
        expected = app.decode_ulaw(app.encode_ulaw(raw))
        frames = [expected[i:i+320] for i in range(0, len(expected), 320)]
        def observed(parts, period=0.02):
            return [(i * period, frame) for i, frame in enumerate(parts)]
        result = full_clip_input_observation(expected, observed([bytes(320)] * 3 + frames + [bytes(320)] * 4))
        self.assertEqual(result["matched_samples"], 31520)
        self.assertEqual(result["leading_silence_samples"], 480)
        self.assertEqual(result["trailing_silence_samples"], 640)
        self.assertEqual(result["clip_seconds"], 3.94)
        # The stream need not share the fixture's 160-sample frame phase.
        shifted = bytes(160) + expected + bytes(160)
        result = full_clip_input_observation(expected, observed([shifted[i:i+320] for i in range(0, len(shifted), 320)]))
        self.assertEqual(result["frame_phase_samples"], 80)
        anchor_frames = {index // 160 for index, _ in anchors(clip)}
        index = next(i for i in range(10, len(frames)-10)
                     if i not in anchor_frames and i+1 not in anchor_frames
                     and frames[i] != frames[i+1] and any(frames[i]) and any(frames[i+1]))
        damaged = {
            "missing_internal_frame": frames[:index] + frames[index+1:] + [bytes(320)],
            "reordered_internal_frames": frames[:index] + [frames[index+1], frames[index]] + frames[index+2:],
            "duplicated_internal_frame": frames[:index] + [frames[index], frames[index]] + frames[index+2:],
            "truncated_end": frames[:-10],
            "second_clip": frames + frames,
        }
        for name, parts in damaged.items():
            with self.subTest(damage=name):
                if name in {"missing_internal_frame", "reordered_internal_frames", "duplicated_internal_frame"}:
                    # These are precisely losses that unordered anchor maxima miss.
                    samples = [struct.unpack("<160h", frame) for frame in parts]
                    self.assertGreater(min(match_waveform(clip, samples)), 0.97)
                with self.assertRaises(AssertionError):
                    full_clip_input_observation(expected, observed(parts))
        for period in (0.01, 0.04):
            with self.subTest(period=period), self.assertRaises(AssertionError):
                full_clip_input_observation(expected, observed(frames, period))

    def phone_free_delayed_start_check(self, connect_delay=0, start_delay=0.8, responses=False, full_clip=False):
        """A delayed session.started must precede authorizing caller audio."""
        server = app.LoopbackLiveServer("prompt")
        send, timers, stop, seen, before_authorize, callers = server.engine.send, [], threading.Event(), [], [], []
        adapter_inputs, clip_observation = deque(maxlen=500), {}
        send_control = lab.send_control
        def delayed(message):
            if json.loads(message)["type"] == "session.start":
                timer = threading.Timer(start_delay, lambda: send(message))
                timers.append(timer)
                timer.start()
            else:
                send(message)
        server.engine.send = delayed
        def connector(**_options):
            if connect_delay:
                time.sleep(connect_delay)
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{server.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            if full_clip:
                append_audio = ai.append_audio
                def observe_input(pcm):
                    adapter_inputs.append((time.monotonic(), bytes(pcm)))
                    return append_audio(pcm)
                ai.append_audio = observe_input
            return ai
        def observe_control(port, command):
            if command.startswith("AUTHORIZE "):
                media = dict(item.split("=", 1) for item in send_control(port, "MEDIA").split())
                before_authorize.append((media["captured"], media["identity_pending_frames"],
                                         media["ai_forwarded"], media["identity_authorized"],
                                         len(server.engine.inputs)))
            return send_control(port, command)
        def observe(_stage, console):
            peer = (console.resources or {}).get("ai")
            if peer and peer.route_error:
                seen.append(peer.route_error)
            if console.local_caller and not callers:
                callers.append(console.local_caller)
            if console.call and console.state == "mock-ai":
                if not full_clip:
                    stop.set()
                elif callers and callers[0].speech_complete and time.monotonic() - callers[0].last_speech_at >= 0.3:
                    clip = load_clip("caller")
                    pcm = struct.pack("<" + "h" * len(clip), *clip)
                    expected = app.decode_ulaw(app.encode_ulaw(pcm))
                    clip_observation["before_ulaw"] = full_clip_input_observation(pcm, list(adapter_inputs))
                    clip_observation["after_ulaw"] = full_clip_input_observation(expected, list(server.engine.inputs))
                    decoded = struct.unpack("<" + "h" * len(clip), expected)
                    errors = [abs(a-b) for a, b in zip(clip, decoded)]
                    clip_observation["ulaw_quantization"] = {
                        "changed_samples": sum(error != 0 for error in errors), "max_abs_error": max(errors),
                        "rms_error": round((sum(error*error for error in errors) / len(errors)) ** 0.5, 6)}
                    clip_observation["caller_frames"] = callers[0].sent_frames
                    clip_observation["caller_span_seconds"] = round(callers[0].last_speech_at - callers[0].first_speech_at, 6)
                    stop.set()
        args = live_trial.parser().parse_args(self.live_arguments())
        # Full-clip mode includes 2.6s startup delay, the unchanged 4.274s
        # greeting, 3.94s caller and drain/close; 12s reserves too little media.
        args.max_elapsed, args.max_usage_seconds, args.incoming_wait = (18 if full_clip else 12), 100, 4
        args.incoming_local_caller = True
        if responses:
            args.backend_model, args.allow_backend_charges = "chosen-backend", True
        try:
            with patch.object(lab, "send_control", observe_control):
                result = live_trial.run(args, connector=connector, stdin=io.StringIO("synthetic-key\n"),
                                        stop_event=stop, observer=observe)
            self.assertEqual(result["reason"], "interrupted")
            self.assertEqual(result["connection_attempts"], 1)
            self.assertEqual(result["finalization"], "closed")
            self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
            self.assertEqual(result["media_observation"]["input_dropped"], "0")
            self.assertLessEqual(int(result["media_observation"]["input_max_wait_ms"]), 500)
            self.assertEqual(seen, [])
            self.assertEqual(before_authorize, [("0", "0", "0", "false", 0)])
            self.assertEqual(len(callers), 1)
            self.assertFalse(callers[0].thread.is_alive())
            self.assertEqual(callers[0].socket.fileno(), -1)
            self.assertFalse(callers[0].manager.thread.is_alive())
            diagnostic = result["startup_diagnostic"]
            self.assertEqual((diagnostic["stage"], diagnostic["failure"]), ("session_started", None))
            if connect_delay:
                elapsed = diagnostic["elapsed_seconds"]
                self.assertGreaterEqual(elapsed["ws_established"], connect_delay - 0.05)
                self.assertGreaterEqual(elapsed["session_started"] - elapsed["session_start_sent"], start_delay - 0.05)
            if responses:
                self.assertEqual(result["structured_reception"], "responses")
            if full_clip:
                self.assertTrue(clip_observation, "whole clip was not observed before the deadline")
                self.assertTrue(callers[0].speech_complete)
                self.assertEqual(callers[0].sent_frames, len(load_clip("caller")) // 160)
                span = callers[0].last_speech_at - callers[0].first_speech_at
                self.assertGreaterEqual(span, (callers[0].sent_frames - 1) * 0.019)
                self.assertLessEqual(span, (callers[0].sent_frames - 1) * 0.02 + 0.5)
                self.assertEqual(result["media_observation"]["input_cleared"], "0")
                print("PHONE_FREE_WHOLE_CLIP:", json.dumps(clip_observation, sort_keys=True))
        finally:
            for timer in timers:
                timer.join(timeout=2)
            server.close()

    def exercise_private_proxy(self, driver, console, call, peer, engine, commands, port, private_requests, first_started, release_first,
                               reflection=None, review_requests=None, late_review_started=None, release_late_review=None):
        """Public UI and same call, with a scripted Responses peer, never a paid model."""
        from websockets.sync.client import connect
        from check_foolproof_ui import save_capture_exclusive
        capture = os.environ.get("DENWAMATE_PROXY_CAPTURE_DIR")
        if capture:
            target = Path(capture)
            if not target.resolve().is_relative_to(lab.PRIVATE.resolve()):
                raise ValueError("capture destination must be in the isolated test directory")
            target.mkdir(parents=True, exist_ok=True)
        def screenshot(name, width=1360, full=False):
            if capture:
                driver.viewport(width, 1650 if full else 1100)
                driver.js("document.querySelector('#call-panel').scrollIntoView({block:'start'});return true" if full else
                          "document.querySelector('#private-proxy').scrollIntoView({block:'start'});return true")
                save_capture_exclusive(target / name, base64.b64decode(driver.call("/screenshot")))
        def fill(text):
            driver.js("const e=document.querySelector('#private-proxy-input');e.value=" + json.dumps(text, ensure_ascii=False) +
                      ";e.dispatchEvent(new Event('input'));return true")
        def state(name):
            return console.status()["private_proxy"]["state"] == name
        binding = dict(console.status()["binding"])
        original_fields = dict(console.status()["fields"])
        private = "明日17時までに返事。理由は架空の私的事情なので言わないで"
        lab.wait_for(lambda: not driver.js("return document.querySelector('#private-proxy-input').disabled"), 5, "private controls unavailable")
        driver.click("#private-proxy details > summary")
        fill(private)
        driver.click("#private-proxy-stage")
        lab.wait_for(lambda: state("pending") and "未送信" in driver.text("#private-proxy-status"), 5, "private stage missing")
        screenshot("private-held-desktop.png")
        screenshot("private-held-narrow.png", 390)
        screenshot("private-held-full-desktop.png", full=True)
        driver.viewport(1360, 1100)
        # The fake Live source keeps producing. The real Rust relay must stop
        # sending its output to this call while the directive is held.
        time.sleep(.25)
        held_frames = console.local_caller.received_frames
        time.sleep(.35)
        self.assertEqual(console.local_caller.received_frames, held_frames)
        self.assertNotIn(private, json.dumps(console.status(), ensure_ascii=False))
        self.assertFalse(any(c.get("item", {}).get("type") == "message" for c in commands))
        staged = console.status()["private_proxy"]
        with connect(f"ws://127.0.0.1:{port}/control", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
            ws.send(json.dumps({"action": "proxy-send", **binding, "connection_generation": binding["connection_generation"] + 1,
                                "revision": staged["revision"], "text": ""}))
            while True:
                result = json.loads(ws.recv(timeout=3))
                if result["type"] == "result": break
            self.assertFalse(result["ok"])
        self.assertEqual(console.status()["private_proxy"], staged)
        # A newer draft may be visible while an older instruction is staged.
        # Cancelling the instruction must not leave that draft looking active.
        fill("取消する未送信の修正案")
        driver.click("#private-proxy-cancel")
        lab.wait_for(lambda: state("cancelled") and "取消" in driver.text("#private-proxy-status"), 5, "private cancel missing")
        self.assertEqual(driver.js("return document.querySelector('#private-proxy-input').value"), "")
        screenshot("private-cancelled.png")
        fill(private)
        driver.click("#private-proxy-send")
        lab.wait_for(lambda: state("sent") and first_started.is_set(), 5, "private interpretation missing")
        old_revision = console.status()["private_proxy"]["revision"]
        self.assertEqual(private_requests[0]["model"], "gpt-6-luna")  # captured at call creation
        payload = json.loads(private_requests[0]["input"][0]["content"])
        self.assertEqual((payload["revision"], payload["instruction"]), (old_revision, private))
        self.assertFalse(any(c.get("item", {}).get("type") == "message" for c in commands))
        self.assertIs(console.call, call)
        self.assertNotIn(private, json.dumps(console.status(), ensure_ascii=False))
        self.assertNotIn(private, json.dumps(peer.ai.transcript_snapshot(), ensure_ascii=False))
        self.assertEqual(console.status()["fields"], original_fields)
        # Cancel A while its independent response is still pending, then send B
        # on the same call. The late A result must not enter Live.
        driver.click("#private-proxy-cancel")
        lab.wait_for(lambda: state("cancelled"), 5, "in-flight private cancellation missing")
        self.assertFalse(console.status()["private_proxy"]["uncertain"])
        if reflection is not None:
            # End the continuous fixture tone before the first reviewed phrase.
            reflection.paused = True
            time.sleep(.3)
        fill("明日17時までに返事")
        driver.click("#private-proxy-send")
        lab.wait_for(lambda: state("reviewing" if reflection else "requested") and "発話を要求" in driver.text("#private-proxy-status") and
                     any(c.get("event_id", "").startswith("proxy_") for c in commands),
                     5, "private proposal not applied")
        utterances = [c["content"] for c in commands if c.get("event_id", "").startswith("proxy_")]
        from voice_ai import proxy_speech_request
        self.assertEqual(utterances, [proxy_speech_request("明日17時までにお返事いたします。")])
        release_first.set()
        lab.wait_for(lambda: console.proxy_slots._value == 4, 5, "late interpretation did not finish")
        self.assertEqual([c["content"] for c in commands if c.get("event_id", "").startswith("proxy_")], utterances)
        self.assertFalse(any(c.get("item", {}).get("type") == "message" for c in commands))
        self.assertNotIn("余分な本文", json.dumps(commands, ensure_ascii=False))
        self.assertNotIn("私的事情", json.dumps(utterances, ensure_ascii=False))
        resumed_frames = console.local_caller.received_frames
        if reflection is not None:
            reflection.segment('明日17時までにお返事いたします', 8000)
        lab.wait_for(lambda: console.local_caller.received_frames > resumed_frames, 3,
                     "same-call synthetic output did not resume")
        if reflection is not None:
            lab.wait_for(lambda: console.status()['private_proxy']['reflected_audio_after_dispatch'], 5,
                         'post-dispatch reflected audio observation missing from internal status')
            self.assertNotIn('反射PCM', driver.text('#private-proxy-status'))
            self.assertTrue(console.status()['private_proxy']['recovery_capable'])
        screenshot("private-requested.png")
        if reflection is not None:
            # Keep the primary fixture producing while stopping only the
            # reflected source: no primary audio may leak through on its own.
            reflection.paused = True
            time.sleep(.4)  # drain the existing reflected/bridge queue
            primary_only = console.local_caller.received_frames
            time.sleep(.3)
            self.assertEqual(console.local_caller.received_frames, primary_only)
        driver.click("#private-proxy-hold")
        lab.wait_for(lambda: state("uncertain"), 5, "sent instruction not marked uncertain")
        fill("訂正：翌日の正午までに返事")
        driver.click("#private-proxy-stage")
        lab.wait_for(lambda: state("pending"), 5, "private correction not staged")
        correction = console.status()["private_proxy"]
        self.assertTrue(correction["uncertain"])
        lab.wait_for(lambda: not driver.js("return document.querySelector('#private-proxy-send').disabled"), 4,
                     "correction interpretation unavailable while output held")
        driver.click("#private-proxy-send")
        if reflection is not None:
            lab.wait_for(lambda: state('reviewing'), 5, 'reflected recovery did not start')
            # These are only public wire events: no fake provider revision,
            # cancellation acknowledgement, or audio-complete notification.
            reflection.segment('旧内容', 6000)
            lab.wait_for(lambda: any(r['candidate_text'] == '旧内容' for r in review_requests), 5, 'old candidate not reviewed')
            held = console.local_caller.received_frames
            time.sleep(.25)
            self.assertEqual(console.local_caller.received_frames, held)
            reflection.segment('遅着の判断', 7000)
            self.assertTrue(late_review_started.wait(5))
            driver.click('#private-proxy-cancel')
            lab.wait_for(lambda: state('uncertain'), 5, 'recovery cancellation missing')
            release_late_review.set()
            lab.wait_for(lambda: console.proxy_slots._value == 4, 5, 'late audio review did not retire')
            time.sleep(.25)
            self.assertEqual(console.local_caller.received_frames, held)
            fill('訂正：翌日の正午までに返事')
            driver.click('#private-proxy-send')
            lab.wait_for(lambda: state('reviewing'), 5, 'next same-call recovery did not start')
            while True:
                try: console.local_caller.playback.get_nowait()
                except queue.Empty: break
            reflection.segment('翌日の正午までにお返事します', 9000)
            lab.wait_for(lambda: any(r['candidate_text'] == '翌日の正午までにお返事します' for r in review_requests),
                         5, 'new candidate not reviewed')
            reviewed_b = next(r for r in review_requests if r['candidate_text'] == '翌日の正午までにお返事します')
            self.assertTrue(any('私的事情' in item['instruction'] and not item['current'] for item in reviewed_b['private_directives']))
            lab.wait_for(lambda: console.local_caller.received_frames > held, 5, 'reviewed B PCM did not reach same caller')
            lab.wait_for(lambda: console.status()['private_proxy']['media_sent'] and
                         '一部を送出' in driver.text('#private-proxy-status'), 5, 'media send distinction missing')
            with console.local_caller.playback.mutex:
                played = list(console.local_caller.playback.queue)
            self.assertTrue(any(frame == struct.pack('<h', 9000) * 160 for frame in played), 'B PCM missing')
            self.assertFalse(any(frame == struct.pack('<h', 6000) * 160 or frame == struct.pack('<h', 7000) * 160
                                 for frame in played), 'old or late PCM escaped')
            self.assertIs(console.call, call)
            self.assertNotIn(private, json.dumps(peer.ai.transcript_snapshot(), ensure_ascii=False))
            screenshot('private-reviewing.png')
            return screenshot
        lab.wait_for(lambda: state("waiting") and "発話はまだ要求していません" in driver.text("#private-proxy-status"), 5,
                     "held correction was not interpreted")
        waiting = console.status()["private_proxy"]
        self.assertTrue(waiting["uncertain"] and waiting["held"])
        self.assertEqual(waiting["revision"], correction["revision"])
        self.assertEqual([c["content"] for c in commands if c.get("event_id", "").startswith("proxy_")], utterances)
        self.assertFalse(any(c.get("item", {}).get("type") == "message" for c in commands))
        screenshot("private-waiting.png")
        self.assertEqual(console.status()["fields"], original_fields)
        self.assertNotIn(private, json.dumps(peer.ai.transcript_snapshot(), ensure_ascii=False))
        return screenshot

    def browser_reception_cases(self, live, via_ui=False):
        from check_browser import Driver
        runs = lab.PRIVATE / "runs"
        with tempfile.TemporaryDirectory(prefix="incoming-firefox-", dir=runs) as temp:
            root = Path(temp)
            for name in ("profiles", "tmp", "cache", "config", "data"):
                (root / name).mkdir()
            driver_port = lab.reserve_port(socket.SOCK_STREAM)
            driver = Driver(driver_port)
            env = {**os.environ, "MOZ_HEADLESS": "1", "TMPDIR": str(root / "tmp"),
                   "XDG_CACHE_HOME": str(root / "cache"), "XDG_CONFIG_HOME": str(root / "config"),
                   "XDG_DATA_HOME": str(root / "data")}
            with (root / "webdriver.log").open("w") as log:
                process = subprocess.Popen(["/snap/firefox/current/usr/lib/firefox/geckodriver", "--port", str(driver_port),
                                            "--profile-root", str(root / "profiles"), "--log", "warn"],
                                           stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
                try:
                    def ready():
                        try: return driver.request("/status")["ready"]
                        except OSError: return False
                    lab.wait_for(ready, 10, "geckodriver did not start")
                    caps = driver.request("/session", {"capabilities": {"alwaysMatch": {"browserName": "firefox", "webSocketUrl": True,
                        "moz:firefoxOptions": {"binary": "/snap/firefox/current/usr/lib/firefox/firefox", "args": ["-headless"],
                        "prefs": {"browser.startup.homepage": "about:blank", "browser.newtabpage.enabled": False,
                                  "datareporting.policy.dataSubmissionEnabled": False, "toolkit.telemetry.enabled": False,
                                  "network.captive-portal-service.enabled": False, "media.volume_scale": "0.0"}}}}})
                    driver.session, driver.bidi_url = caps["sessionId"], caps["capabilities"]["webSocketUrl"]
                    for technology in (("Local",) if live else ("Local", "PJSIP")):
                        with self.subTest(technology=technology):
                            self._run_incoming_browser_reception(driver, technology, root, live=live, via_ui=via_ui)
                finally:
                    if driver.session:
                        if driver.bidi: driver.bidi.close()
                        try: driver.call("", method="DELETE")
                        except OSError: pass
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGTERM)
                        try: process.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            os.killpg(process.pid, signal.SIGKILL); process.wait(timeout=3)

    def _run_incoming_browser_reception(self, driver, technology, root, live=False, via_ui=False):
        from check_foolproof_ui import save_capture_exclusive, fixture_development_controls
        caller = None if via_ui else RegisteredCaller() if technology == "PJSIP" else AudioCaller()
        live_server = app.LoopbackLiveServer("prompt") if live else None
        attempts, startups, startup_timers = [], [], []
        private_requests, private_lock = [], threading.Lock()
        first_started, release_first = threading.Event(), threading.Event()
        review_requests = []
        late_review_started, release_late_review = threading.Event(), threading.Event()
        def private_response_create(request):
            payload = json.loads(request["input"][0]["content"])
            if 'candidate_id' in payload:
                review_requests.append(payload)
                if payload['candidate_text'] == '遅着の判断':
                    late_review_started.set()
                    if not release_late_review.wait(10): raise TimeoutError('late review fixture')
                proposal = {'revision': payload['revision'], 'candidate_id': payload['candidate_id'],
                            'text_version': payload['text_version'],
                            'action': 'discard' if payload['candidate_text'] == '旧内容' else 'allow'}
                return {'status': 'completed', 'output': [{'type': 'function_call', 'name': 'review_private_audio_segment',
                                                           'arguments': json.dumps(proposal, ensure_ascii=False)}]}
            with private_lock:
                private_requests.append(request)
                number = len(private_requests)
            if number == 1:
                first_started.set()
                if not release_first.wait(10):
                    raise TimeoutError("private fixture")
            proposal = {"revision": payload["revision"], "action": "say",
                        "speech": ("古い内容" if number == 1 else "翌日の正午までにお返事します。"
                                   if '正午' in payload['instruction'] else "明日17時までにお返事いたします。")}
            return {"status": "completed", "output": [
                {"type": "message", "content": "余分な本文"},
                {"type": "function_call", "name": "apply_private_proxy", "arguments": json.dumps(proposal, ensure_ascii=False)}]}
        unrelated = "browser-unrelated-" + uuid.uuid4().hex
        reflection = None
        if live and via_ui:
            class FakeReflection:
                def __init__(self):
                    self.events = queue.Queue(maxsize=512)
                    self.lock = threading.Lock()
                    self.ms = 0
                    self.paused = False
                def put(self, event):
                    self.events.put(json.dumps(event, ensure_ascii=False), timeout=2)
                def primary(self, event):
                    if event.get('type') != 'session.output_audio.delta': return
                    pcm8 = app.decode_ulaw(base64.b64decode(event['delta']))
                    if not pcm8: return
                    with self.lock:
                        if self.paused: return
                        pcm24 = b''.join(struct.pack('<h', s) * 3 for (s,) in struct.iter_unpack('<h', pcm8))
                        duration = len(pcm8) // 16
                        start = self.ms
                        self.ms += duration
                        self.put({'type': 'session.output_audio.delta', 'start_ms': start, 'end_ms': self.ms,
                                  'delta': base64.b64encode(pcm24).decode()})
                def segment(self, text, sample):
                    with self.lock:
                        start = self.ms
                        self.put({'type': 'session.output_transcript.delta', 'event_id': uuid.uuid4().hex,
                                  'start_ms': start, 'end_ms': start + 60, 'delta': text})
                        for step in range(13):
                            pcm = struct.pack('<h', sample if step < 3 else 0) * 480
                            self.put({'type': 'session.output_audio.delta', 'start_ms': self.ms, 'end_ms': self.ms + 20,
                                      'delta': base64.b64encode(pcm).decode()})
                            self.ms += 20
                        return start
                def recv(self, timeout):
                    try: return self.events.get(timeout=timeout)
                    except queue.Empty: raise TimeoutError from None
                def close(self): pass
            reflection = FakeReflection()
            original_emit = live_server.engine.emit
            def mirrored_emit(event):
                original_emit(event)
                reflection.primary(event)
            live_server.engine.emit = mirrored_emit
        if live:
            send = live_server.engine.send
            def record_start(message):
                event = json.loads(message)
                if event["type"] == "session.start":
                    startups.append(event["session"])
                    if via_ui:
                        timer = threading.Timer(1.1, lambda: send(message))
                        startup_timers.append(timer)
                        timer.start()
                        return
                send(message)
            live_server.engine.send = record_start
        def connector(**options):
            attempts.append(options)
            self.assertEqual(options["api_key"], "synthetic-key")
            self.assertTrue(options["allow_network"])
            if via_ui:
                time.sleep(1.5)
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live_server.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            ai.private_response_create = private_response_create
            if reflection is not None:
                ai.private_reflection_connect = lambda _session_id: reflection
            return ai
        manager, opened, exercised, summary = None, False, False, {}
        port = lab.reserve_port(socket.SOCK_STREAM)
        commands = []
        lifecycle, observed_call, receipt_before_clear = [], None, []
        began = time.monotonic()
        def record_lifecycle(stage, console, reason=None):
            if not live: return
            resources = console.resources or {}
            peer = resources.get("ai")
            endpoint = console.endpoint or {}
            lifecycle.append({
                "stage": stage, "elapsed": round(time.monotonic() - began, 3),
                "state": console.state, "call_present": console.call is not None,
                "same_admitted_call": observed_call is not None and console.call is observed_call,
                "finish_reason": reason, "ending": console.ending,
                "summary_end_reason": (console.summary or {}).get("end_reason"),
                "endpoint": {key: endpoint.get(key) for key in
                             ("uniqueid", "owner", "ended", "media_lost", "hangup_requested")},
                "ami_fault": bool(console.ami and console.ami.fault),
                "ami_stopped": bool(console.ami and console.ami.stopped.is_set()),
                "ai_active": peer.active if peer else None,
                "ai_state": peer.ai.state if peer else None,
                "ai_error_present": bool(peer and peer.error),
                "route_error_present": bool(peer and peer.route_error),
                "processes": {key: {"pid": resources[key].pid, "exit": resources[key].poll()}
                              for key in ("asterisk", "bridge") if resources.get(key)},
                "caller_error": getattr(caller, "error", None),
            })
        def expose_development_controls():
            fixture_development_controls(driver)
            driver.js("""
              const style=document.querySelector('#fixture-development-controls');
              style.textContent += 'body[data-view=reception] #clear-transcript,body[data-view=reception] #conversation-meta,body[data-view=reception] #listen-box:not([hidden]),body[data-view=reception][data-result-open=true] .workspace-content>.columns {display:block!important}';
              document.querySelector('#human-audio').open=true;
              return true;
            """)
        def observe(stage, console):
            nonlocal manager, opened, exercised, observed_call, caller
            if console.ready.is_set() and not opened:
                opened = True
                record_lifecycle("ready", console)
                driver.call("/window/rect", {"width": 1360, "height": 1350})
                driver.call("/url", {"url": f"http://127.0.0.1:{port}/"})
                expose_development_controls()
                lab.wait_for(lambda: "接続済み" in driver.text("#connection"), 8, "incoming UI unavailable")
                driver.js("document.querySelector('#other-features').open=true;return true")
                self.assertTrue(driver.js("return document.querySelector('#start').disabled"))
                if technology == "Local" and not via_ui:
                    manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                    if live:
                        reply = manager.action("Originate", Channel="Local/s@unrelated-local/n", Application="Wait", Data="90",
                                               Async="true", ChannelId=unrelated, OtherChannelId=unrelated + "-other")
                        self.assertEqual(reply["Response"], "Success")
                    reply = manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                                           Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
                    self.assertEqual(reply["Response"], "Success")
            if technology == "PJSIP": caller.invite_if_registered(console)
            if console.call and console.state == "mock-ai" and not exercised:
                exercised = True
                call, peer = console.call, console.call["ai"]
                if via_ui:
                    caller = console.local_caller
                    self.assertIsNotNone(caller)
                    self.assertTrue(caller.connected.is_set())
                observed_call = call
                record_lifecycle("admitted", console)
                engine = live_server.engine if live else peer.server.engine
                if live:
                    from websockets.sync.client import connect
                    binding = dict(console.status()["binding"])
                    self.assertEqual(binding["owner"], "ai")
                    with connect(f"ws://127.0.0.1:{port}/control", proxy=None,
                                 origin=f"http://127.0.0.1:{port}" if via_ui else None) as ws:
                        for action, change in (("hangup", {"call_record_id": str(uuid.uuid4())}),
                                               ("hangup", {"connection_generation": binding["connection_generation"] + 1}),
                                               ("handoff", {"owner": "human"}), ("start", {})):
                            ws.send(json.dumps({"action": action, **binding, **change}))
                            while True:
                                reply = json.loads(ws.recv(timeout=3))
                                if reply["type"] == "result": break
                            self.assertFalse(reply["ok"])
                            self.assertIs(console.call, call)
                            self.assertTrue(peer.active)
                    lab.wait_for(lambda: driver.text("#call-state") == "AI応対" and
                                 not driver.js("return document.querySelector('#handoff').disabled"),
                                 4, "Live incoming controls not ready")
                    driver.click("#handoff")
                    lab.wait_for(lambda: "準備失敗" in driver.text("#handoff-status"), 6, "failed preparation not displayed")
                    self.assertIs(console.call, call)
                    self.assertTrue(peer.active)
                    self.assertEqual(console.endpoint["owner"], "ai")
                    if via_ui:
                        # The CLI runner serves no /setup, so the page rightly
                        # leads with the missing settings connection there.
                        self.assertIn("交代の準備に失敗", driver.text("#mode-tag"))
                    self.assertIn("ローカル試験connector",
                                  driver.js("return document.querySelector('#mode-notice').textContent"))
                    self.assertIn("ローカル試験connector",
                                  driver.js("return document.querySelector('#ai-detail').textContent"))
                    self.assertNotIn("synthetic-key", driver.js("return document.body.innerText"))
                    if via_ui:
                        from websockets.exceptions import ConnectionClosed
                        with connect(f"ws://127.0.0.1:{port}/trial-audio", proxy=None,
                                     origin=f"http://127.0.0.1:{port}") as ws:
                            ws.send(json.dumps({"type": "listen", **binding,
                                                "connection_generation": binding["connection_generation"] + 1}))
                            with self.assertRaises(ConnectionClosed):
                                ws.recv(timeout=3)
                original_send = engine.send
                def capture(message):
                    event = json.loads(message)
                    commands.append(event)
                    if event["type"] == "session.close":
                        if via_ui:
                            # Drive the public freeze past the raw ring capacity.
                            # Backpressure the fixture queue rather than dropping
                            # events before the adapter can observe them.
                            engine.stop.set()
                            for i in range(100):
                                engine.events.put(json.dumps({"type": "session.output_transcript.delta",
                                                              "delta": f"遅着fixture-{i}",
                                                              "start_ms": i, "end_ms": i + 1}), timeout=2)
                            lab.wait_for(lambda: engine.events.qsize() <= 48, 2, "late fixture queue did not drain")
                        engine.emit({"type": "session.delegation.created", "delegation": {"id": "late-delegation", "target": "responses"}})
                        def late_event(inner): engine.emit({"type": "response.event", "delegation_id": "late-delegation", "event": inner})
                        late_event({"type": "response.created", "response": {"id": "late-response"}})
                        late_event({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "late-call",
                            "name": "propose_reception_update", "arguments": json.dumps({"field": "name", "operation": "set", "value": "青木", "revision": 2, "evidence": "青木です"})}})
                        late_event({"type": "response.completed", "response": {"id": "late-response", "output": []}})
                    original_send(message)
                engine.send = capture
                self.assertEqual(console.status()["fields"]["name"], "未取得")
                def emit(event): engine.emit(event)
                def response(event): emit({"type": "response.event", "delegation_id": "mock-delegation", "event": event})
                # The information arrives before any injected delegation. Zero is
                # a local observation, not proof of the provider's intent.
                emit({"type": "session.input_transcript.delta", "delta": "青木です", "start_ms": 10, "end_ms": 20})
                lab.wait_for(lambda: len(peer.ai.transcript_snapshot()) >= 1, 4, "caller fragment missing")
                before_delegation = console.status()["delegation_observation"]
                self.assertEqual(before_delegation["availability"], "observed")
                self.assertEqual(before_delegation["counts"]["delegation_created"], 0)
                self.assertEqual(before_delegation["stages"]["responses"], "not_reached")
                emit({"type": "session.delegation.created", "delegation": {"id": "mock-delegation", "target": "responses"}})
                response({"type": "response.created", "response": {"id": "empty"}})
                response({"type": "response.function_call_arguments.done", "arguments": "{}"})
                lab.wait_for(lambda: console.status()["delegation_observation"]["counts"]["response_events"] == 2,
                             4, "unfinished response events missing")
                unfinished = console.status()["delegation_observation"]
                self.assertEqual(unfinished["counts"]["response_completed"], 0)
                self.assertEqual(unfinished["counts"]["function_call_completed"], 0)
                self.assertEqual(unfinished["stages"]["function_call"], "not_observed")
                self.assertEqual(console.status()["fields"]["name"], "未取得")
                response({"type": "response.completed", "response": {"id": "empty", "output": []}})
                lab.wait_for(lambda: len(peer.ai.transcript_snapshot()) >= 1 and
                             peer.ai.delegations.get("mock-delegation", {}).get("response", "not-created") is None,
                             4, "caller fragment or empty response completion missing")
                self.assertEqual(console.status()["fields"]["name"], "未取得")
                self.assertFalse(any(c["type"] == "response.create" for c in commands))
                empty_observation = console.status()["delegation_observation"]
                self.assertEqual(empty_observation["counts"]["response_completed"], 1)
                self.assertEqual(empty_observation["counts"]["function_call_completed"], 0)
                self.assertEqual(empty_observation["stages"]["function_call"], "not_observed")
                if via_ui:
                    # Arbitrary split, spaces, repeated text and interleaved
                    # speakers are actual Live-wire deltas, not fabricated turns.
                    samples = [("output", " はい "), ("input", " 架"), ("input", " "), ("input", "空 "),
                               ("input", "空 "), ("output", " 確認 "), ("input", " 再確認 ")]
                    for direction, text in samples:
                        emit({"type": f"session.{direction}_transcript.delta", "delta": text,
                              "start_ms": 5, "end_ms": 15})
                    lab.wait_for(lambda: len(console.status().get("transcript", {}).get("fragments", [])) == 8,
                                 5, "live public transcript did not arrive")
                    public = console.status()["transcript"]
                    self.assertEqual([p["text"] for p in public["fragments"]], ["青木です"] + [t for _, t in samples])
                    self.assertEqual([p["arrival_sequence"] for p in public["fragments"]], list(range(1, 9)))
                    self.assertEqual([p["speaker"] for p in public["fragments"]],
                                     ["caller", "assistant", "caller", "caller", "caller", "caller", "assistant", "caller"])
                    public["fragments"].clear()
                    self.assertEqual(len(console.status()["transcript"]["fragments"]), 8)
                    detached_status = console.status()
                    detached_status["fields"]["name"] = "mutated"
                    detached_status["field_revisions"]["name"] = 999
                    self.assertEqual(console.reception_snapshot["labels"]["name"], "未取得")
                    self.assertEqual(console.reception_snapshot["revisions"]["name"], 0)
                    # Status containing Live text stays behind the exact local
                    # Host/Origin boundary, including before WS reconnect.
                    import http.client
                    for path, host, origin, expected in (("/status", f"127.0.0.1:{port}", None, 200),
                            ("/status", f"127.0.0.1:{port}", "http://example.invalid", 403),
                            ("/status", f"evil.invalid:{port}", None, 403),
                            ("/status?other=1", f"127.0.0.1:{port}", None, 403)):
                        client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                        headers = {"Host": host}
                        if origin is not None: headers["Origin"] = origin
                        try:
                            client.request("GET", path, headers=headers)
                            http_response = client.getresponse(); body = http_response.read()
                            self.assertEqual(http_response.status, expected)
                            if expected == 403: self.assertNotIn("青木".encode(), body)
                        finally: client.close()
                    lab.wait_for(lambda: len(driver.js("return [...document.querySelectorAll('#conversation-list [data-sequence]')].map(x => x.textContent)")) == 8,
                                 5, "public transcript not rendered")
                    self.assertEqual(driver.js("return [...document.querySelectorAll('#conversation-list [data-sequence]')].map(x => x.textContent)"),
                                     ["青木です"] + [t for _, t in samples])
                    self.assertEqual(driver.js("return [...document.querySelectorAll('#conversation-list li')].map(x => x.dataset.groupStart)"),
                                     ["1", "2", "3", "7", "8"])
                    self.assertEqual(driver.js("return new Set([...document.querySelectorAll('#conversation-list li')].map(x=>x.dataset.groupId)).size"), 5)
                    self.assertEqual(driver.js("return new Set([...document.querySelectorAll('#conversation-list [data-sequence]')].map(x=>x.dataset.fragmentId)).size"), 8)
                    self.assertTrue(all(p["connection_generation"] == binding["connection_generation"] and
                                        p["call_record_id"] == binding["call_record_id"] for p in console.status()["transcript"]["fragments"]))
                    self.assertEqual(console.status()["fields"]["name"], "未取得")
                    self.assertFalse(driver.js("return document.querySelector('#api-panel').open"))
                response({"type": "response.created", "response": {"id": "proposals"}})
                def proposal(call_id, field, operation, value, revision, text, fragment=True):
                    question = ""
                    if operation == "confirm" and fragment:
                        question = value + "でよろしいですか"
                        before = peer.output_to_bridge_bytes
                        emit({"type": "session.output_transcript.delta", "delta": question, "start_ms": 20, "end_ms": 30})
                        emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 160).decode()})
                        lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 3, "question output missing")
                        time.sleep(0.12)
                    if fragment:
                        emit({"type": "session.input_transcript.delta", "delta": text, "start_ms": 20, "end_ms": 30})
                    args = {"field": field, "operation": operation, "value": value, "revision": revision, "evidence": text, "question": question}
                    item = {"type": "function_call", "call_id": call_id, "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}
                    response({"type": "response.output_item.done", "item": item})
                    return item
                first = proposal("candidate", "name", "set", "青木", 0, "青木です", False)
                response({"type": "response.output_item.done", "item": first})
                proposal("correction", "name", "set", "春野", 1, "春野です")
                proposal("stale-revision", "name", "set", "青木", 0, "青木です", False)
                proposal("confirm", "name", "confirm", "春野", 2, "春野で合っています")
                lab.wait_for(lambda: any(item["tool_call_id"] == "confirm" for item in peer.ai.reception_audit),
                             4, "confirmation result missing")
                proposal("purpose", "purpose", "set", "見積もりの相談", 0, "見積もりの相談です")
                # The assistant transcript is a real speaker boundary, not a
                # fabricated provider turn ID or a caller-delta boundary.
                emit({"type": "session.output_transcript.delta", "delta": "折り返し先はいかがですか", "start_ms": 20, "end_ms": 30})
                proposal("refusal", "callback", "refuse", "", 0, "折り返し先はお伝えしません")
                # Keep the missing-evidence proposal at the final revision so
                # this case measures evidence timeout, not revision invalidation.
                proposal("missing-evidence", "purpose", "set", "偽", 1, "偽です", False)
                response({"type": "response.completed", "response": {"id": "proposals", "output": [], "usage": {"input_tokens": 12}}})
                lab.wait_for(lambda: len([c for c in commands if c["type"] == "response.item.create"]) == 7 and
                             any(c["type"] == "response.create" for c in commands), 6, "backend results not returned")
                outputs = {c["item"]["call_id"]: json.loads(c["item"]["output"]) for c in commands if c["type"] == "response.item.create"}
                self.assertEqual(outputs["missing-evidence"]["status"], "rejected")
                self.assertEqual(outputs["missing-evidence"]["reason"], "caller evidence timeout")
                self.assertEqual((outputs["stale-revision"]["status"], outputs["stale-revision"]["result"]),
                                 ("rejected", "error:revision"))
                for tool in ("candidate", "correction", "confirm", "purpose", "refusal"):
                    self.assertEqual(outputs[tool]["status"], "applied", (tool, outputs[tool]))
                lab.wait_for(lambda: console.status()["delegation_observation"]["counts"]["continuation_sent"] == 1,
                             3, "local continuation observation missing")
                observation = console.status()["delegation_observation"]
                counts = observation["counts"]
                self.assertEqual((counts["delegation_created"], counts["function_call_completed"],
                                  counts["duplicate_function_call"]), (1, 8, 1))
                self.assertEqual((counts["evidence_matched"], counts["rust_accepted"], counts["rust_rejected"]), (5, 5, 0))
                self.assertEqual((counts["proposal_applied"], counts["proposal_rejected"], counts["receipt_sent"],
                                  counts["continuation_sent"]), (5, 2, 7, 1))
                self.assertEqual(observation["rejections"]["revision"], 1)
                self.assertEqual(observation["rejections"]["evidence_missing"], 1)
                self.assertNotIn("青木", json.dumps(observation, ensure_ascii=False))
                self.assertNotIn("synthetic-key", json.dumps(observation))
                self.assertEqual(console.status()["field_revisions"], {"name": 2, "purpose": 1, "callback": 1})
                lab.wait_for(lambda: "春野" in driver.text("#field-name") and "辞退" == driver.text("#field-callback"), 4, "Rust snapshot not rendered")
                self.assertEqual(driver.text("#reception-kind"), "（架空データ）")
                self.assertEqual(driver.js("return document.querySelector('#phone-kind').textContent"),
                                 "ローカル模擬着信" if technology == "Local" else "PJSIP 着信")
                self.assertEqual(console.status()["incoming_technology"], technology)
                if via_ui:
                    # Real Firefox capture of synthetic data from this same UI
                    # entry. No keys, actual audio devices or paid service.
                    driver.viewport(1360, 1100)
                    lab.wait_for(lambda: driver.js("const l=document.querySelector('#conversation-list');return l.scrollHeight>l.clientHeight"),
                                 5, "conversation fixture did not overflow")
                    driver.js("document.querySelector('#conversation-list').scrollTop=0;return true")
                    time.sleep(0.5)  # Several normal status refreshes, not a synthesized render.
                    self.assertEqual(driver.js("return document.querySelector('#conversation-list').scrollTop"), 0)
                    driver.js("const l=document.querySelector('#conversation-list');l.scrollTop=l.scrollHeight;return true")
                    time.sleep(0.5)
                    self.assertLess(driver.js("const l=document.querySelector('#conversation-list');return l.scrollHeight-l.clientHeight-l.scrollTop"), 2)
                    driver.js("document.querySelector('#conversation-list').scrollTop=0;return true")
                    driver.js("scrollTo(0,document.querySelector('.columns').offsetTop-20);return true")
                    layout = driver.js("""
                        const r = s => { const x=document.querySelector(s).getBoundingClientRect(); return {x:x.x,y:x.y,right:x.right,bottom:x.bottom,width:x.width,height:x.height}; };
                        return {state:r('.call-state'), conversation:r('#conversation'), reception:r('#reception-kind'),
                                first:r('#conversation-list li'), viewport:[innerWidth,innerHeight]};
                    """)
                    self.assertGreaterEqual(layout["conversation"]["y"], layout["state"]["bottom"])
                    self.assertGreater(layout["reception"]["y"], layout["conversation"]["bottom"])
                    self.assertGreater(layout["first"]["width"], 20)
                    self.assertLess(layout["first"]["bottom"], layout["viewport"][1])
                    self.assertNotIn("synthetic-key", driver.js("return document.body.innerText"))
                    if os.environ.get("DENWAMATE_CAPTURE_FOOLPROOF") == "1":
                        target = (root / "call-captures"
                                  if os.environ.get("DENWAMATE_TRANSIENT_CAPTURES") == "1" else
                                  Path("/home/user/_archive/DenwaMate/dots-setup-2026-11-12"))
                        target.mkdir(parents=True, exist_ok=True)
                        for width, name in ((1360, "desktop"), (390, "narrow")):
                            driver.viewport(width, 1100)
                            driver.js("document.querySelector('.call-panel').scrollIntoView({block:'start'});return true")
                            self.assertTrue(driver.js("return document.documentElement.scrollWidth<=innerWidth"))
                            self.assertFalse(driver.js("return document.querySelector('#conversation').hidden"))
                            save_capture_exclusive(target / f"after-call-{name}.png", base64.b64decode(driver.call("/screenshot")))
                        driver.viewport(1360, 1100)
                        driver.js("scrollTo(0,document.querySelector('.columns').offsetTop-20);return true")
                    if os.environ.get("DENWAMATE_CAPTURE_TRANSCRIPT") == "1":
                        target = Path("/home/user/_archive/DenwaMate/transcript-ui-2026-11-11")
                        target.mkdir(parents=True, exist_ok=True)
                        save_capture_exclusive(target / "public-live-fixture.png", base64.b64decode(driver.call("/screenshot")))
                    receipt_before_clear.extend(peer.ai.reception_audit)
                    old_fields = dict(console.status()["fields"])
                    from websockets.sync.client import connect
                    with connect(f"ws://127.0.0.1:{port}/setup", proxy=None, origin=f"http://127.0.0.1:{port}") as ws:
                        token = json.loads(ws.recv(timeout=3))["token"]
                        for bad_token, bad_binding in (("wrong-token", binding),
                                (token, {**binding, "connection_generation": binding["connection_generation"] + 1})):
                            ws.send(json.dumps({"action": "clear-transcript", "token": bad_token, "binding": bad_binding}))
                            self.assertFalse(json.loads(ws.recv(timeout=3))["ok"])
                    self.assertTrue(peer.ai.transcript_snapshot())
                    driver.click("#clear-transcript")
                    lab.wait_for(lambda: peer.ai.transcript_view()["revision"] == 1, 5, "backend transcript not cleared")
                    self.assertEqual(peer.ai.transcript_snapshot(), [])
                    self.assertEqual(list(peer.ai.reception_audit), [])
                    self.assertEqual(console.status()["fields"], old_fields)
                    receipt = lab.send_control(call["control_port"], "RRECEIPT " + console.reception_identity +
                                               " " + "mock-delegation".encode().hex() + " " + "confirm".encode().hex())
                    self.assertNotIn("春野で合っています".encode().hex(), receipt)
                    driver.call("/refresh", {})
                    expose_development_controls()
                    lab.wait_for(lambda: "接続済み" in driver.text("#connection") and
                                 not driver.js("return document.querySelector('#conversation').hidden"), 8, "UI reconnect failed")
                    driver.js("document.querySelector('#other-features').open=true;return true")
                    self.assertEqual(driver.js("return document.querySelector('#conversation-list').textContent"), "")
                    self.assertEqual(console.status()["transcript"]["fragments"], [])
                    for direction, text in (("input", " 後続 "), ("output", " 返答 "), ("input", " 後続 ")):
                        emit({"type": f"session.{direction}_transcript.delta", "delta": text, "start_ms": 25, "end_ms": 35})
                    lab.wait_for(lambda: len(console.status()["transcript"]["fragments"]) == 3, 5, "new fragments absent after clear")
                    self.assertEqual([p["text"] for p in console.status()["transcript"]["fragments"]], [" 後続 ", " 返答 ", " 後続 "])
                    lab.wait_for(lambda: driver.js("return [...document.querySelectorAll('#conversation-list [data-sequence]')].map(x => x.textContent)") ==
                                 [" 後続 ", " 返答 ", " 後続 "], 5, "pre-handoff transcript not rendered")
                # Later next-run settings cannot relabel or change the retained session.
                console.mock_transport, console.backend_model = "memory", None
                self.assertEqual(console.status()["mock_transport"], "runner-injected" if live else "websocket")
                self.assertEqual(peer.ai.delegation_mode, "responses")
                self.assertEqual(console.status()["reception_mode"], "responses")
                self.assertEqual(console.status()["delegation_observation"]["counts"]["rust_accepted"], 5)
                if live and via_ui:
                    prior_kind = console.connector_kind
                    try:
                        console.connector_kind = "authorized-live-request"
                        # Neither a later setting nor the mutable factory hook
                        # changes the capability captured for this call.
                        peer.ai.private_response_create = None
                        self.assertTrue(console.status()["private_proxy"]["available"])
                    finally:
                        console.connector_kind = prior_kind
                driver.js("document.querySelector('#volume').value=0;document.querySelector('#volume').dispatchEvent(new Event('input'));return true")
                if via_ui:
                    lab.wait_for(lambda: not driver.js("return document.querySelector('#listen').disabled"), 4, "listen control unavailable")
                    driver.click("#listen")
                    lab.wait_for(lambda: driver.js("return window.denwamateDiagnostics().listen.played") > len(load_clip("prompt")) // 160 + 8, 6, "caller response did not reach playback Worklet")
                    played = driver.js("return window.denwamateDiagnostics().listen.sourceFeatures")
                    original = match_waveform(load_clip("prompt"), played, reduced=True)
                    aligned = match_incoming_output_waveform(load_clip("prompt"), played, reduced=True)
                    print("PHONE_FREE_PLAYBACK_PHASE:", {"original": original, "adjacent_80_sample": aligned}, flush=True)
                    self.assertGreater(min(aligned), 0.97, (original, aligned))
                    lab.wait_for(lambda: caller.speech_complete, 8, "fixed caller clip did not finish once")
                    input_frames = [struct.unpack("<" + "h" * (len(pcm)//2), pcm) for _, pcm in list(engine.inputs)]
                    self.assertGreater(min(match_waveform(load_clip("caller"), input_frames)), 0.97)
                    self.assertEqual(caller.sent_frames, len(load_clip("caller")) // 160)
                    self.assertGreaterEqual(caller.last_speech_at - caller.first_speech_at, (caller.sent_frames - 1) * 0.019)
                    self.assertEqual(driver.js("return window.denwamateDiagnostics().inputFrames"), 0)
                    driver.click("#listen-stop")
                else:
                    def caller_frames():
                        return [frame for _, frame in list(caller.caller.received if technology == "PJSIP" else caller.received)]
                    if live:
                        # Live uses the server's prompt, not the retired Rust
                        # fixed greeting. Wait for the same peer's PCM anchors.
                        lab.wait_for(lambda: min(match_incoming_output_waveform(load_clip("prompt"), caller_frames())) > 0.97,
                                     6, "Live fixture prompt did not reach the caller")
                    else:
                        with wave.open(str(lab.ROOT / "fixtures/greeting.wav"), "rb") as source:
                            pcm = source.readframes(source.getnframes())
                        self.assertGreater(min(match_waveform(struct.unpack("<" + "h" * (len(pcm)//2), pcm), caller_frames())), 0.97)
                # Exercise the private hold after the existing playback oracle;
                # holding deliberately gates that very same output route.
                private_screenshot = self.exercise_private_proxy(driver, console, call, peer, engine, commands, port,
                                                                 private_requests, first_started, release_first, reflection,
                                                                 review_requests, late_review_started, release_late_review) if live and via_ui else None
                driver.click("#synthetic")
                lab.wait_for(lambda: "準備済み" in driver.text("#audio-status"), 10, "incoming Worklet not ready")

                def click_handoff():
                    # The sticky activity banner can cover a partially visible
                    # control. Scroll as a user would, then use a real click.
                    driver.js("document.querySelector('#handoff').scrollIntoView({block:'center'});return true")
                    driver.click("#handoff")

                if via_ui:
                    # The real Rust PREPARE is applied, but its response is lost.
                    # The same public UI and call must remain usable without
                    # claiming that either the handoff or media is confirmed.
                    original_control = trial.IncomingConsole.control
                    lost = []
                    def lose_prepare_reply(current, current_call, command):
                        answer = original_control(current, current_call, command)
                        if current is console and current_call is call and command == "PREPARE" and not lost:
                            lost.append(answer)
                            raise TimeoutError("fixture: PREPARE reply lost after apply")
                        return answer
                    before_input = peer.input_sent
                    with self.subTest(regression="public_prepare_reply_lost_after_apply"), \
                         patch.object(trial.IncomingConsole, "control", lose_prepare_reply):
                        click_handoff()
                        lab.wait_for(lambda: driver.text("#call-state") == "交代準備の結果は未確認" and
                                     "操作を拒否" in driver.text("#action-message") and
                                     not driver.js("return document.querySelector('#handoff').disabled"),
                                     6, "unconfirmed preparation was not actionable in the public UI")
                        self.assertEqual(lost, ["prepared:human"])
                        self.assertIn("準備未確認", driver.text("#handoff-status"))
                        recovery = driver.text("#journey-next")
                        self.assertIn("交代は実行しておらず、AIは停止していません", recovery)
                        self.assertIn("通話の状態を確認", recovery)
                        self.assertIn("「自分で対応」を再度選ぶ", recovery)
                        self.assertIn("「会話を終える」", recovery)
                        self.assertTrue(driver.js("return document.querySelector('#journey-next').checkVisibility() && !document.querySelector('#handoff').disabled && !document.querySelector('#hangup').disabled"))
                        self.assertNotIn("維持しています", driver.text("#journey-state"))
                        self.assertTrue(driver.js("return document.querySelector('#state-dot').classList.contains('fault')"))
                        self.assertEqual(driver.js("return document.querySelectorAll('[data-step].active').length"), 0)
                        self.assertIs(console.call, call)
                        self.assertEqual(console.endpoint["owner"], "ai")
                        self.assertTrue(peer.active)
                        self.assertIn("route=mock-ai", lab.send_control(call["control_port"], "SHOW"))
                        lab.wait_for(lambda: peer.input_sent > before_input, 3, "original AI input did not continue")
                        self.assertEqual(console.status()["fields"], old_fields)
                        self.assertEqual(old_fields["purpose"], "確認待ち: 見積もりの相談")
                        if os.environ.get("DENWAMATE_CAPTURE_HANDOFF_UNCONFIRMED") == "1":
                            capture_dir = Path(tempfile.mkdtemp(prefix="handoff-unconfirmed-", dir="/home/user/_temp/DenwaMate/runs"))
                            driver.viewport(1360, 1100)
                            driver.js("document.querySelector('.call-panel').scrollIntoView({block:'start'});return true")
                            capture_path = capture_dir / "public-prepare-reply-lost.png"
                            save_capture_exclusive(capture_path, base64.b64decode(driver.call("/screenshot")))
                            print("HANDOFF_UNCONFIRMED_CAPTURE:", capture_path, flush=True)
                    rejected = []
                    def reject_prepare_identity(current, current_call, command):
                        if current is console and current_call is call and command == "PREPARE":
                            answer = lab.send_control(call["control_port"], "PREPARE " + str(uuid.uuid4()))
                            rejected.append(answer)
                            return answer
                        return original_control(current, current_call, command)
                    with self.subTest(regression="public_prepare_rejected_by_rust"), \
                         patch.object(trial.IncomingConsole, "control", reject_prepare_identity):
                        click_handoff()
                        lab.wait_for(lambda: rejected and len(driver.js("return window.denwamateDiagnostics().errors")) == 2 and
                                     not driver.js("return document.querySelector('#handoff').disabled"),
                                     6, "rejected preparation was not actionable in the public UI")
                        self.assertEqual(rejected, ["error:identity"])
                        self.assertEqual(driver.text("#call-state"), "交代準備の結果は未確認")
                        self.assertIs(console.call, call)
                        self.assertEqual(console.endpoint["owner"], "ai")
                        self.assertTrue(peer.active)
                        self.assertEqual(console.status()["fields"], old_fields)
                response({"type": "response.created", "response": {"id": "pending-before-handoff"}})
                pending_args = {"field": "callback", "operation": "set", "value": "987654", "revision": 1,
                                "evidence": "番号は987654です"}
                pending_item = {"type": "function_call", "call_id": "handoff-pending", "name": "propose_reception_update",
                                "arguments": json.dumps(pending_args, ensure_ascii=False)}
                response({"type": "response.output_item.done", "item": pending_item})
                response({"type": "response.output_item.done", "item": pending_item})
                response({"type": "response.completed", "response": {"id": "pending-before-handoff", "output": []}})
                lab.wait_for(lambda: "handoff-pending" in peer.ai._pending_reception, 3, "proposal not pending")
                continues_before_handoff = sum(c["type"] == "response.create" for c in commands)
                switched_at = time.monotonic()
                record_lifecycle("handoff-request", console)
                click_handoff()
                lab.wait_for(lambda: driver.text("#call-state") == ("人側応対（模擬音声）" if live else "模擬人間応対"), 10, "incoming handoff failed")
                record_lifecycle("handoff-observed", console)
                if live:
                    # Check presentation only; never acquire a real microphone.
                    labels = driver.js("""
                        const actual = window.denwamateDiagnostics().status;
                        const labels = {};
                        try {
                          for (const mode of ["speech", "synthetic", "microphone"]) {
                            render({...actual, human: {...actual.human, mode}});
                            labels[mode] = [document.querySelector('#call-state').textContent,
                                            document.querySelector('#step-human').textContent];
                          }
                        } finally { render(actual); }
                        return labels;
                    """)
                    self.assertEqual(labels, {
                        "speech": ["人側応対（模擬音声）"] * 2,
                        "synthetic": ["人側応対（模擬音声）"] * 2,
                        "microphone": ["人側応対"] * 2,
                    })
                handoff_outputs = [json.loads(c["item"]["output"]) for c in commands
                                   if c.get("item", {}).get("call_id") == "handoff-pending"]
                self.assertEqual(len(handoff_outputs), 1)
                self.assertEqual(handoff_outputs[0]["status"], "rejected")
                self.assertEqual(handoff_outputs[0]["reason"], "AI segment retired")
                self.assertEqual(sum(c["type"] == "response.create" for c in commands), continues_before_handoff)
                self.assertEqual(console.call, call)
                self.assertEqual(call["call_record_id"], console.call_record_id)
                self.assertEqual(console.endpoint["owner"], "human")
                self.assertFalse(peer.active)
                if private_screenshot:
                    lab.wait_for(lambda: driver.js("return document.querySelector('#private-proxy-send').disabled"), 4,
                                 "private input remained available after handoff")
                    self.assertEqual(console.status()["private_proxy"]["state"], "frozen")
                    from websockets.sync.client import connect
                    with connect(f"ws://127.0.0.1:{port}/control", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
                        ws.send(json.dumps({"action": "proxy-send", **binding, "owner": "human", "revision": 0, "text": "late"}))
                        while True:
                            reply = json.loads(ws.recv(timeout=3))
                            if reply["type"] == "result": break
                        self.assertFalse(reply["ok"])
                    private_screenshot("private-after-handoff.png")
                if via_ui:
                    lab.wait_for(lambda: console.status()["transcript"]["late_count"] == 101, 5, "late AI diagnostics missing")
                    self.assertEqual([p["text"] for p in console.status()["transcript"]["fragments"]], [" 後続 ", " 返答 ", " 後続 "])
                    raw = peer.ai.transcript_snapshot()
                    self.assertEqual(len(raw), 100)
                    self.assertTrue(all(p["received_after_gate"] for p in raw))
                    self.assertEqual(raw[-1]["text"], "遅着の模擬文字")
                    lab.wait_for(lambda: "遅着 101件" in driver.text("#conversation-meta"),
                                 5, "late diagnostics not rendered in public UI")
                    lab.wait_for(lambda: driver.js("return [...document.querySelectorAll('#conversation-list [data-sequence]')].map(x => x.textContent)") ==
                                 [" 後続 ", " 返答 ", " 後続 "], 5, "frozen transcript disappeared after late arrivals")
                    self.assertNotIn("遅着", driver.js("return document.querySelector('#conversation-list').textContent"))
                    self.assertEqual(console.status()["fields"], old_fields)
                if live and not via_ui:
                    self.assertEqual(manager.variable(unrelated, "UNIQUEID"), unrelated)
                if live:
                    with connect(f"ws://127.0.0.1:{port}/control", proxy=None,
                                 origin=f"http://127.0.0.1:{port}" if via_ui else None) as ws:
                        ws.send(json.dumps({"action": "hangup", **binding}))  # retired AI owner
                        while True:
                            reply = json.loads(ws.recv(timeout=3))
                            if reply["type"] == "result": break
                        self.assertFalse(reply["ok"])
                    self.assertIs(console.call, call)
                record_lifecycle("worklet-wait", console)
                if not via_ui:
                    lab.wait_for(lambda: len(driver.js("return window.denwamateDiagnostics().playedSourceFeatures")) >= len(load_clip("caller")) // 160 + 8,
                                 8, "incoming caller did not reach Worklet")
                else:
                    lab.wait_for(lambda: console.human.status()["from_browser"] > 8, 4, "human media did not reach caller")
                record_lifecycle("worklet-observed", console)
                diagnostics = driver.js("return window.denwamateDiagnostics()")
                if not via_ui:
                    self.assertGreater(min(match_waveform(load_clip("caller"), diagnostics["playedSourceFeatures"], reduced=True)), 0.97)
                self.assertEqual(diagnostics["postGainPeak"], 0)
                self.assertGreater(console.human.status()["from_browser"], 8)
                if via_ui:
                    self.assertEqual(diagnostics["errors"], ["操作を拒否しました。通話の状態と接続を確認してください。"] * 2)
                else:
                    self.assertFalse(diagnostics["errors"])
                if not via_ui:
                    operator_frames = [frame for stamp, frame in list(caller.caller.received if technology == "PJSIP" else caller.received)
                                       if stamp >= switched_at]
                    self.assertGreater(min(match_incoming_output_waveform(load_clip("operator"), operator_frames)), 0.97)
                else:
                    self.assertGreater(caller.received_frames, 8)
                if technology == "Local" and os.environ.get("DENWAMATE_CAPTURE_INCOMING") == "1":
                    driver.viewport(1360, 1650)
                    driver.js("scrollTo(0,0);return true")
                    (lab.ROOT / "docs/images/poc-incoming.png").write_bytes(base64.b64decode(driver.call("/screenshot")))
                if live and os.environ.get("DENWAMATE_CAPTURE_INCOMING_LIVE") == "1":
                    driver.viewport(1360, 1650)
                    driver.js("scrollTo(0,0);return true")
                    (lab.ROOT / "docs/images/poc-incoming-live-local.png").write_bytes(base64.b64decode(driver.call("/screenshot")))
                record_lifecycle("hangup-request", console)
                driver.click("#beginner-stop")
                lab.wait_for(lambda: driver.text("#call-state") == "終話", 8, "incoming hangup failed")
                if live and not via_ui: self.assertEqual(manager.variable(unrelated, "UNIQUEID"), unrelated)
                self.assertIn("春野", driver.text("#result-summary"))
                self.assertIn("辞退", driver.text("#result-summary"))
                self.assertIn("用件: 確認待ち: 見積もりの相談", driver.text("#result-summary"))
                if via_ui:
                    driver.js("showWorkspace('history');return true")
                    lab.wait_for(lambda: "春野" in driver.text("#history-list"), 5, "completed reception not saved")
                    saved = console.history_store.read()
                    self.assertEqual(len(saved), 1)
                    self.assertEqual(saved[0]["call_record_id"], console.call_record_id)
                    self.assertEqual(saved[0]["fields"]["purpose"]["state"], "pending")
                    self.assertEqual(saved[0]["fields"]["purpose"]["value"], "見積もりの相談")
                    self.assertNotIn("後続", json.dumps(saved, ensure_ascii=False))
                    legacy = driver.js("return JSON.parse(localStorage.getItem('denwamate.reception-history.v1') || '[]')")
                    self.assertNotIn(console.call_record_id, [item["id"] for item in legacy])
                    from reception_history import TranscriptArchive
                    self.assertNotIn("架空の私的事情", json.dumps(console.history_store.read(), ensure_ascii=False))
                    archived = TranscriptArchive.read(console.history_store.directory, console.call_record_id)
                    self.assertNotIn("架空の私的事情", json.dumps(archived, ensure_ascii=False))
                    if os.environ.get("DENWAMATE_TRANSIENT_CAPTURES") == "1":
                        # Real Firefox rendering of a fictional, safely rearmed
                        # projection; the public normal-mode transition itself
                        # is exercised separately through /setup.
                        capture_dir = lab.PRIVATE / "captures"
                        capture_dir.mkdir(mode=0o700, exist_ok=True)
                        capture_path = capture_dir / ("next-waiting-" + uuid.uuid4().hex + ".png")
                        driver.viewport(1360, 1100)
                        projected = driver.js("""
                          try {
                            const budget = {mode:'browser-user-operation',allowed:true,reason:'user_confirmation',
                                            monetary_cap_guaranteed:false};
                            const binding = window.denwamateDiagnostics().status.binding;
                            setupRender({type:'setup',action:'status',phase:'idle',key_state:'saved',
                                         budget,browser_user_budget:budget,rearmed_binding:binding});
                            render({...window.denwamateDiagnostics().status, state:'ended',
                                    history_save:'saved',transcript_save:'saved'});
                            showWorkspace('reception'); scrollTo(0,0); return 'ok';
                          } catch (error) { return error.name + ': ' + error.message; }
                        """)
                        self.assertEqual(projected, 'ok')
                        lab.wait_for(lambda: "次の会話を始められます" in driver.text("#journey-state"), 5,
                                     "fictional next-waiting projection not rendered")
                        self.assertFalse(driver.js("return document.querySelector('#beginner-start').hidden"))
                        self.assertFalse(driver.js("return document.querySelector('#beginner-results').hidden"))
                        save_capture_exclusive(capture_path, base64.b64decode(driver.call("/screenshot")))
                        print("FICTIONAL_NEXT_WAITING_CAPTURE=" + str(capture_path), flush=True)
            if stage == "finished" and console.summary and not summary:
                summary.update(console.summary)
        try:
            if live:
                argv = self.live_arguments()
                for key, value in (("--max-elapsed", "30"), ("--max-usage-seconds", "100"), ("--incoming-wait", "8")):
                    argv[argv.index(key) + 1] = value
                argv += ["--incoming-browser-port", str(port), "--backend-model", "chosen-backend", "--allow-backend-charges"]
                capture = io.StringIO()
                observer_errors = []
                def record_observer(stage, console):
                    try:
                        if stage == "finished": record_lifecycle(stage, console)
                        observe(stage, console)
                    except Exception as error:
                        record_lifecycle("observer-error:" + type(error).__name__, console)
                        observer_errors.append(error)
                        raise
                original_finish = trial.IncomingConsole.finish
                def record_finish(console, reason="local-bye"):
                    record_lifecycle("finish-enter", console, reason)
                    try:
                        return original_finish(console, reason)
                    finally:
                        record_lifecycle("finish-return", console, reason)
                try:
                    # Observe the real public route without changing its locks,
                    # return values, exceptions, time bounds or cleanup order.
                    with patch.object(trial.IncomingConsole, "finish", record_finish):
                        if via_ui:
                            import check_api_setup
                            workspace = root / "setup-console"
                            workspace.mkdir()
                            mock = app.Console(workspace)
                            from private_store import PrivateKeyStore
                            try:
                                with app.run_server(mock, port, setup_connector=connector, setup_observer=record_observer,
                                                     setup_key_store=PrivateKeyStore(root / "setup-private"),
                                                     setup_history_store=trial.ReceptionHistory(root / "setup-history")) as server:
                                    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                                    server_thread.start()
                                    check_api_setup.boundary_checks(self, port, server.setup, attempts)
                                    driver.call("/url", {"url": f"http://127.0.0.1:{port}/"})
                                    expose_development_controls()
                                    lab.wait_for(lambda: "接続済み" in driver.text("#connection"), 8, "setup UI unavailable")
                                    driver.js("showWorkspace('settings');document.querySelector('#api-panel').open=true;const m=document.querySelector('#api-mode');m.value='live';m.dispatchEvent(new Event('change'));document.querySelector('#api-key').value='synthetic-key';return true")
                                    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-save-key').disabled"), 5, "key save unavailable")
                                    driver.click("#api-save-key")
                                    lab.wait_for(lambda: server.setup.snapshot()["key_state"] == "saved", 5, "key was not saved")
                                    self.assertEqual(driver.js("return document.querySelector('#api-key').value"), "")
                                    self.assertNotIn("synthetic-key", driver.js("return document.documentElement.outerHTML"))
                                    driver.call("/refresh", {})
                                    expose_development_controls()
                                    lab.wait_for(lambda: "接続済み" in driver.text("#connection"), 8, "setup UI unavailable after reload")
                                    # Exercise the external selector through the actual UI. A
                                    # later edit to disabled controls cannot alter this call.
                                    driver.js("""
                                        showWorkspace('settings');
                                        document.querySelector('#api-panel').open = true;
                                        const mode=document.querySelector('#api-mode'); mode.value='live'; mode.dispatchEvent(new Event('change'));
                                        const backend=document.querySelector('#api-backend'); backend.value='client'; backend.dispatchEvent(new Event('change'));
                                        const source=document.querySelector('#api-source'); source.value='external-pcm'; source.dispatchEvent(new Event('change'));
                                        for (const [id,value] of Object.entries({'api-key':'','api-model':'chosen-local-model',
                                            'api-voice':'chosen-local-voice','api-elapsed':'30','api-usage':'60'})) document.getElementById(id).value=value;
                                        document.querySelector('#api-use-saved').checked=true;
                                        for (const id of ['api-spec','api-live-consent','api-external-consent']) document.getElementById(id).checked=true;
                                        return true;
                                    """)
                                    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, "external setup unavailable")
                                    driver.click("#api-check")
                                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "prepared", 5, "external UI settings not prepared")
                                    self.assertEqual(server.setup.prepared[0].incoming_caller_source, "external-pcm")
                                    self.assertTrue(server.setup.prepared[0].incoming_external_consent)
                                    self.assertEqual(server.setup.prepared[1].key, "synthetic-key")
                                    self.assertEqual(attempts, [])
                                    driver.js("document.querySelector('#api-source').value='passive';document.querySelector('#api-external-consent').checked=false;return true")
                                    self.assertEqual(server.setup.prepared[0].incoming_caller_source, "external-pcm")
                                    self.assertTrue(server.setup.prepared[0].incoming_external_consent)
                                    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-cancel').disabled"), 5, "external cancel unavailable")
                                    driver.click("#api-cancel")
                                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle", 5, "external preparation not cancelled")
                                    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-delete-key').disabled"), 5, "key deletion unavailable")
                                    driver.click("#api-delete-key")
                                    lab.wait_for(lambda: server.setup.snapshot()["key_state"] == "not_saved", 5, "key was not deleted")
                                    driver.js("""
                                        document.querySelector('#api-panel').open = true;
                                        const mode = document.querySelector('#api-mode'); mode.value = 'live'; mode.dispatchEvent(new Event('change'));
                                         const backend = document.querySelector('#api-backend'); backend.value = 'responses'; backend.dispatchEvent(new Event('change'));
                                        document.querySelector('#api-source').value = 'phone-free';
                                        for (const [id, value] of Object.entries({'api-key':'synthetic-key','api-model':'chosen-local-model',
                                          'api-voice':'chosen-local-voice','api-backend-model':'gpt-6-luna','api-elapsed':'30','api-usage':'60'}))
                                          document.getElementById(id).value = value;
                                        for (const id of ['api-spec','api-live-consent','api-backend-consent','api-private-proxy']) document.getElementById(id).checked = true;
                                        return true;
                                    """)
                                    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, "setup channel unavailable")
                                    driver.click("#api-check")
                                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "prepared", 5, "setup validation failed")
                                    self.assertEqual(attempts, [])
                                    self.assertEqual(driver.js("return document.querySelector('#api-key').value"), "")
                                    self.assertNotIn("synthetic-key", driver.js("return document.documentElement.outerHTML"))
                                    self.assertNotIn("synthetic-key", driver.js("return JSON.stringify({local:localStorage,session:sessionStorage,diagnostics:window.denwamateDiagnostics()})"))
                                    self.assertEqual(server.setup.prepared[0].model, "chosen-local-model")
                                    self.assertEqual(server.setup.prepared[0].voice, "chosen-local-voice")
                                    self.assertTrue(server.setup.prepared[0].incoming_local_caller)
                                    self.assertIn("テスト用設定・実API開始不可", driver.text("#api-capability"))
                                    self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                                    self.assertFalse(driver.js("return document.querySelector('#api-start').classList.contains('primary')"))
                                    if os.environ.get("DENWAMATE_CAPTURE_API_SETUP") == "1":
                                        driver.viewport(1360, 1350)
                                        driver.js("scrollTo(0,0);return true")
                                        (lab.ROOT / "docs/images/poc-api-setup-local.png").write_bytes(base64.b64decode(driver.call("/screenshot")))
                                    if os.environ.get("DENWAMATE_CAPTURE_PHONE_FREE") == "1":
                                        driver.viewport(1360, 1350)
                                        driver.js("scrollTo(0,0);return true")
                                        (lab.ROOT / "docs/images/poc-api-setup-phone-free.png").write_bytes(base64.b64decode(driver.call("/screenshot")))
                                    # Even a later programmatic change to disabled fields cannot
                                    # alter the already checked per-call configuration.
                                    driver.js("document.querySelector('#api-model').value='next-model';document.querySelector('#api-voice').value='next-voice';document.querySelector('#api-source').value='passive';return true")
                                    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-start-test').disabled"), 5, "nonbilling start unavailable")
                                    driver.click("#api-start-test")
                                    check_api_setup.reject_second_start(self, port)
                                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 45, "UI trial did not finish")
                                    result = server.setup.snapshot()["result"]
                                    if observer_errors: raise observer_errors[0]
                                    lab.wait_for(lambda: "試験終了" in driver.text("#api-status"), 5, "UI result not displayed")
                                    self.assertIn("session: closed", driver.text("#api-status"))
                                    self.assertIn("対象channel終話: 確認", driver.text("#api-status"))
                                    self.assertIn("PBX回収: 確認", driver.text("#api-status"))
                                    self.assertNotIn("synthetic-key", driver.js("return document.body.innerText"))
                                    self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                                    frozen = server.setup.current.status()
                                    self.assertEqual(frozen["reception_mode"], "responses")
                                    self.assertEqual(frozen["summary"]["delegation_observation"], frozen["delegation_observation"])
                                    self.assertEqual(frozen["delegation_observation"]["counts"]["rust_accepted"], 5)
                                    self.assertEqual(frozen["delegation_observation"]["rejections"]["retired"], 1)
                                    self.assertEqual([p["text"] for p in frozen["transcript"]["fragments"]], [" 後続 ", " 返答 ", " 後続 "])
                                    self.assertEqual(frozen["transcript"]["late_count"], 101)
                                    frozen["transcript"]["fragments"].clear()
                                    self.assertEqual(len(server.setup.current.status()["transcript"]["fragments"]), 3)
                                    lab.wait_for(lambda: driver.js("return document.querySelectorAll('#conversation-list [data-sequence]').length") == 3,
                                                 5, "finished transcript not rendered")
                                    driver.js("showWorkspace('reception');return true")
                                    driver.click("#clear-transcript")
                                    lab.wait_for(lambda: server.setup.current.status()["transcript"]["revision"] == 2, 5, "frozen clear failed")
                                    driver.call("/refresh", {})
                                    expose_development_controls()
                                    lab.wait_for(lambda: "接続済み" in driver.text("#connection") and
                                                 not driver.js("return document.querySelector('#conversation').hidden"), 8, "finished reconnect failed")
                                    driver.js("document.querySelector('#other-features').open=true;return true")
                                    self.assertEqual(driver.js("return document.querySelector('#conversation-list').textContent"), "")
                                    self.assertEqual(server.setup.current.status()["transcript"]["fragments"], [])
                                    code = 0 if result["reason"] == "local-end" and result["finalization"] == "closed" else 1
                                    self.assertEqual(result["startup_diagnostic"]["stage"], "session_started")
                                    self.assertIsNone(result["startup_diagnostic"]["failure"])
                                    elapsed = result["startup_diagnostic"]["elapsed_seconds"]
                                    self.assertGreaterEqual(elapsed["ws_established"], 1.45)
                                    self.assertGreaterEqual(elapsed["session_started"] - elapsed["session_start_sent"], 1.05)

                                    # A second successful synthetic call uses a fresh adapter and
                                    # the same public UI. Old bindings must not erase or populate it.
                                    lab.wait_for(lambda: not server.setup.thread.is_alive(), 4, "first setup thread not reaped")
                                    driver.js("showWorkspace('settings');return true")
                                    if not driver.js("return document.querySelector('#api-panel').open"):
                                        driver.click("#api-panel summary")
                                    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-reset').disabled"),
                                                 8, "finished setup reset unavailable")
                                    driver.click("#api-reset")
                                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle", 5, "setup reset failed")
                                    lab.wait_for(lambda: driver.js("return document.querySelector('#conversation').hidden"), 5, "old conversation visible in next generation")
                                    driver.call("/refresh", {})
                                    expose_development_controls()
                                    lab.wait_for(lambda: "接続済み" in driver.text("#connection"), 8, "UI reconnect after reset failed")
                                    driver.js("showWorkspace('history');return true")
                                    self.assertIn("春野", driver.text("#history-list"))
                                    self.assertIn("辞退", driver.text("#history-list"))
                                    self.assertNotIn("ローカル試験connector", driver.text("#history-list"))
                                    first_binding = {key: frozen["transcript"][key] for key in ("call_record_id", "connection_generation")}
                                    next_server = app.LoopbackLiveServer("prompt")
                                    next_attempts = []
                                    def next_connector(**options):
                                        next_attempts.append(options["api_key"] == "synthetic-key")
                                        ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{next_server.port}/v1/live/sessions")
                                        ai.transport = BoundedWebSocketTransport(ai.transport)
                                        return ai
                                    try:
                                        server.setup.connector = next_connector
                                        driver.js("""
                                            showWorkspace('settings');
                                            document.querySelector('#api-panel').open = true;
                                            const mode=document.querySelector('#api-mode'); mode.value='live'; mode.dispatchEvent(new Event('change'));
                                            const backend=document.querySelector('#api-backend'); backend.value='client'; backend.dispatchEvent(new Event('change'));
                                            document.querySelector('#api-source').value='phone-free';
                                            for (const [id,value] of Object.entries({'api-key':'synthetic-key','api-model':'next-model',
                                                'api-voice':'next-voice','api-elapsed':'25','api-usage':'60'})) document.getElementById(id).value=value;
                                            for (const id of ['api-spec','api-live-consent']) document.getElementById(id).checked=true;
                                            return true;
                                        """)
                                        lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, "next setup unavailable")
                                        driver.click("#api-check")
                                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "prepared", 5, "next setup not prepared")
                                        lab.wait_for(lambda: not driver.js("return document.querySelector('#api-start-test').disabled"), 5, "next start unavailable")
                                        driver.click("#api-start-test")
                                        lab.wait_for(lambda: server.setup.current is not None and server.setup.current.call is not None,
                                                     15, "next synthetic call not admitted")
                                        next_console = server.setup.current
                                        next_view = next_console.status()["transcript"]
                                        self.assertEqual(next_console.status()["delegation_observation"]["availability"], "not_applicable")
                                        self.assertIsNone(next_console.status()["delegation_observation"]["counts"])
                                        self.assertNotEqual(next_view["call_record_id"], first_binding["call_record_id"])
                                        self.assertEqual(next_view["fragments"], [])
                                        saved_before_next_end = server.setup.history_store.read()
                                        first_saved = next(item for item in saved_before_next_end
                                                           if item["call_record_id"] == first_binding["call_record_id"])
                                        self.assertIn("春野", first_saved["fields"]["name"]["value"])
                                        for item in saved_before_next_end:
                                            if item["call_record_id"] == next_console.call_record_id:
                                                self.assertNotIn("春野", ((item.get("fields") or {}).get("name") or {}).get("value", ""))
                                        from websockets.sync.client import connect
                                        with connect(f"ws://127.0.0.1:{port}/setup", proxy=None, origin=f"http://127.0.0.1:{port}") as ws:
                                            token = json.loads(ws.recv(timeout=3))["token"]
                                            ws.send(json.dumps({"action": "clear-transcript", "token": token, "binding": first_binding}))
                                            self.assertFalse(json.loads(ws.recv(timeout=3))["ok"])
                                        next_server.engine.emit({"type": "session.input_transcript.delta", "delta": "次の架空通話",
                                                                 "start_ms": 1, "end_ms": 2})
                                        lab.wait_for(lambda: [p["text"] for p in next_console.status()["transcript"]["fragments"]] == ["次の架空通話"],
                                                     5, "next call fragment missing")
                                        lab.wait_for(lambda: "次の架空通話" in driver.text("#conversation-list"), 5, "next call not rendered")
                                        self.assertNotIn("後続", driver.text("#conversation-list"))
                                        self.assertEqual(next_attempts, [True])
                                        if not driver.js("return document.querySelector('#api-panel').open"):
                                            driver.click("#api-panel summary")
                                        lab.wait_for(lambda: not driver.js("return document.querySelector('#api-cancel').disabled"), 5, "next cancel unavailable")
                                        driver.click("#api-cancel")
                                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 20, "next call did not stop")
                                        lab.wait_for(lambda: any(item["call_record_id"] == next_console.call_record_id
                                                                     for item in server.setup.history_store.read()),
                                                     5, "second completed reception not saved")
                                        saved = {item["call_record_id"]: item for item in server.setup.history_store.read()}
                                        self.assertIn("春野", saved[first_binding["call_record_id"]]["fields"]["name"]["value"])
                                        self.assertNotIn("春野", ((saved[next_console.call_record_id].get("fields") or {}).get("name") or {}).get("value", ""))
                                        lab.wait_for(lambda: not server.setup.thread.is_alive(), 4, "next setup thread not reaped")
                                        lab.wait_for(lambda: not driver.js("return document.querySelector('#api-reset').disabled"), 5, "next reset unavailable")
                                        driver.click("#api-reset")
                                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle", 5, "next reset failed")
                                    finally:
                                        next_server.close()
                                    # A third, nonbilling fake handshake rejects before call creation.
                                    failed_attempts = []
                                    def rejected_connector(**options):
                                        failed_attempts.append(options["api_key"] == "synthetic-key")
                                        return app.OpenAILiveAdapter.connect_authorized(**options)
                                    server.setup.connector = rejected_connector
                                    driver.js("""
                                        const mode = document.querySelector('#api-mode'); mode.value = 'live'; mode.dispatchEvent(new Event('change'));
                                        const backend = document.querySelector('#api-backend'); backend.value = 'client'; backend.dispatchEvent(new Event('change'));
                                        document.querySelector('#api-source').value = 'phone-free';
                                        for (const [id, value] of Object.entries({'api-key':'synthetic-key','api-model':'chosen-local-model',
                                          'api-voice':'chosen-local-voice','api-elapsed':'15','api-usage':'60'})) document.getElementById(id).value = value;
                                        for (const id of ['api-spec','api-live-consent']) document.getElementById(id).checked = true;
                                        return true;
                                    """)
                                    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, "second setup unavailable")
                                    driver.click("#api-check")
                                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "prepared", 5, "second setup not prepared")
                                    from websockets.exceptions import InvalidStatus
                                    from websockets.http11 import Response
                                    with patch("websockets.sync.client.connect", side_effect=InvalidStatus(Response(401, "synthetic-key", {}))) as handshake:
                                        lab.wait_for(lambda: not driver.js("return document.querySelector('#api-start-test').disabled"), 5, "second test start unavailable")
                                        driver.click("#api-start-test")
                                        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 20, "failed UI trial did not finish")
                                        handshake.assert_called_once()
                                    server.setup.connector = None  # Current configuration must not relabel the finished run.
                                    snapshot = server.setup.snapshot()
                                    failed = snapshot["result"]
                                    self.assertTrue(snapshot["test_backend"])
                                    self.assertEqual(failed_attempts, [True])
                                    self.assertEqual((failed["reason"], failed["connection_attempts"], failed["finalization"]),
                                                     ("incoming-fault", 1, "unconfirmed"))
                                    self.assertTrue(failed["owned_pbx_stopped"])
                                    self.assertFalse(failed["channel_end_confirmed"])
                                    self.assertEqual((failed["startup_diagnostic"]["stage"], failed["startup_diagnostic"]["failure"],
                                                      failed["startup_diagnostic"]["http_status"]), ("connect_attempt", "http_rejected", 401))
                                    self.assertIsNone(failed["startup_diagnostic"]["elapsed_seconds"]["ws_established"])
                                    lab.wait_for(lambda: "HTTP: 401" in driver.text("#api-status"), 5, "failure diagnostic not rendered")
                                    self.assertIn("到達: 接続試行", driver.text("#api-status"))
                                    self.assertIn("接続診断: HTTP拒否", driver.text("#api-status"))
                                    self.assertNotIn("synthetic-key", driver.js("return document.body.innerText"))
                                    self.assertNotIn("synthetic-key", json.dumps(snapshot))
                                    self.assertNotIn("transcript", server.setup.current.status())
                                    self.assertEqual(server.setup.current.status()["delegation_observation"]["availability"], "not_observed")
                                    self.assertIsNone(server.setup.current.status()["delegation_observation"]["counts"])
                                    check_api_setup.reject_second_start(self, port)
                            finally:
                                mock.close()
                        else:
                            with redirect_stdout(capture):
                                code = live_trial.main(argv, connector=connector, stdin=io.StringIO("synthetic-key\n"), observer=record_observer)
                finally:
                    print("incoming-lifecycle: " + json.dumps(lifecycle, ensure_ascii=False), file=sys.stderr)
                if observer_errors: raise observer_errors[0]
                if not via_ui: result = json.loads(capture.getvalue().splitlines()[-1])
                self.assertNotIn("synthetic-key", capture.getvalue())
                self.assertEqual((len(attempts), result["connection_attempts"]), (1, 1))
                if not via_ui: self.assertEqual(result["connector_kind"], "injected-test")
                self.assertEqual((startups[0]["model"], startups[0]["audio"]["output"]["voice"]),
                                 ("chosen-local-model", "chosen-local-voice"))
                self.assertEqual(startups[0]["delegation"]["responses"]["model"], "gpt-6-luna" if via_ui else "chosen-backend")
                self.assertEqual(list(live_server.commands).count("session.close"), 1)
            else:
                argv = ["--accept", "--technology", technology, "--wait-seconds", "8", "--max-elapsed", "25", "--browser-port", str(port)]
                if technology == "PJSIP": argv += ["--sip-profile", caller.profile_file(root)]
                code, result = self.execute(argv, observe)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
            if via_ui:
                self.assertFalse(caller.thread.is_alive())
                self.assertEqual(caller.socket.fileno(), -1)
                self.assertFalse(caller.manager.thread.is_alive())
            self.assertEqual(summary["fields"]["name"], "確認済み: 春野")
            self.assertEqual(summary["fields"]["purpose"], "確認待ち: 見積もりの相談")
            self.assertEqual(summary["fields"]["callback"], "辞退")
            self.assertEqual(summary["backend_usage"][0]["usage"], {"input_tokens": 12})
            self.assertEqual(summary["ai_finalization"], "closed")
            self.assertEqual(summary["structured_reception"], "responses")
            self.assertIn("late function call from retired AI segment", summary["delegation_diagnostics"])
            self.assertFalse(any(c.get("item", {}).get("call_id") == "late-call" for c in commands))
            receipt = next(item for item in (receipt_before_clear if via_ui else summary["reception_audit"]) if item["tool_call_id"] == "confirm")
            self.assertEqual((receipt["call_record_id"], receipt["field"], receipt["revision"], receipt["evidence"]),
                             (observed_call["call_record_id"] if via_ui else result["identifiers"]["call_record_id"],
                              "name", 2, "春野で合っています"))
            self.assertLess(receipt["start"], receipt["end"])
        finally:
            release_first.set()
            if manager: manager.close()
            if caller and not via_ui: caller.close()
            for timer in startup_timers: timer.join(timeout=2)
            if live_server: live_server.close()

    def test_reception_chunking_same_state_through_incoming_responses(self):
        text, value = "名前は春野です", "春野"
        variants = ((text,), tuple(text), ("名前", "は春", "野", "です"), ("名前は", "春", "野です"))
        observed = []
        for chunks in variants:
            with self.subTest(chunks=chunks):
                caller, manager, sent, stopped = AudioCaller(), None, False, threading.Event()
                output, invalid_output, continuations, summary = {}, {}, [], {}
                def observe(stage, console):
                    nonlocal manager, sent
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                        manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                                       Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
                    if console.call and not sent and console.call["ai"].input_sent > 3:
                        sent = True
                        engine = console.call["ai"].server.engine
                        original = engine.send
                        def capture(message):
                            event = json.loads(message)
                            if event.get("item", {}).get("call_id") == "chunked":
                                output.update(json.loads(event["item"]["output"]))
                            if event.get("item", {}).get("call_id") == "chunk-invalid":
                                invalid_output.update(json.loads(event["item"]["output"]))
                            if event["type"] == "response.create":
                                continuations.append(event)
                            original(message)
                        engine.send = capture
                        def response(event): engine.emit({"type": "response.event", "delegation_id": "chunks", "event": event})
                        engine.emit({"type": "session.delegation.created", "delegation": {"id": "chunks", "target": "responses"}})
                        if chunks == (text,):
                            # One malformed call is synthetic, not trial 27's
                            # missing arguments. Recover in a new Response on
                            # the same public caller/Rust path and evidence.
                            response({"type": "response.created", "response": {"id": "invalid-response"}})
                            response({"type": "response.output_item.done", "item": {"type": "function_call",
                                      "call_id": "chunk-invalid", "name": "propose_reception_update", "arguments": "{"}})
                            response({"type": "response.completed", "response": {"id": "invalid-response", "output": []}})
                            lab.wait_for(lambda: invalid_output and continuations, 4, "invalid receipt or continuation missing")
                            self.assertEqual(invalid_output, {"status": "rejected", "reason": "invalid arguments"})
                            self.assertEqual(console.status()["fields"]["name"], "未取得")
                        response({"type": "response.created", "response": {"id": "chunk-response"}})
                        for chunk in chunks:
                            engine.emit({"type": "session.input_transcript.delta", "delta": chunk, "start_ms": 10, "end_ms": 20})
                        args = {"field": "name", "operation": "set", "value": value, "revision": 0, "evidence": text,
                                "question": ""}
                        response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": "chunked",
                                  "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})
                        response({"type": "response.completed", "response": {"id": "chunk-response", "output": []}})
                    if output: stopped.set()
                    if stage == "finished" and console.summary: summary.update(console.summary)
                try:
                    code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "9"], observe, stopped)
                    self.assertEqual(code, 0, result)
                    self.assertEqual(output["status"], "applied", output)
                    self.assertEqual(output["revision"], 1)
                    self.assertEqual(result["reception_fields"]["name"], "確認待ち: 春野")
                    fragments = [f for f in summary["transcript_fragments"] if f["speaker"] == "caller"]
                    self.assertEqual([f["text"] for f in fragments], list(chunks))
                    self.assertTrue(all((f["start_ms"], f["end_ms"]) == (10, 20) for f in fragments))
                    spans = next(a["spans"] for a in summary["reception_audit"] if a["tool_call_id"] == "chunked")
                    self.assertEqual(len(spans), len(chunks))
                    self.assertEqual("".join(f["text"][s["start"]:s["end"]] for f, s in zip(fragments, spans)), text)
                    observed.append((output["fields"], output["revision"]))
                finally:
                    if manager: manager.close()
                    caller.close()
        self.assertEqual(observed, [observed[0]] * len(variants))

    def _check_luna_semantic_reception_over_websocket(self):
        """Advertised Luna tool -> real Rust state -> persisted history, without API calls."""
        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands, saved = [], []
        def observe(stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                               Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
            if not console.call or exercised or console.call['ai'].input_sent <= 3:
                return
            exercised = True
            peer = console.call['ai']
            peer.ai.reception_complete_hook = None
            engine, original = peer.server.engine, peer.server.engine.send
            def capture(message):
                commands.append(json.loads(message))
                original(message)
            engine.send = capture
            def emit(event): engine.emit(event)
            def say(text, speaker='caller'):
                emit({'type': 'session.input_transcript.delta' if speaker == 'caller' else 'session.output_transcript.delta',
                      'delta': text, 'start_ms': 1, 'end_ms': 2})
                lab.wait_for(lambda: peer.ai.transcript_snapshot() and peer.ai.transcript_snapshot()[-1]['text'] == text,
                             2, 'semantic transcript not retained')
            def response(event): emit({'type': 'response.event', 'delegation_id': 'semantic', 'event': event})
            last_context = [None]
            def propose(tool, field, operation, value, revision, evidence, question='', context_version='refresh'):
                # Fetch exactly the app-issued state/transcript returned to the
                # backend. Do not infer managed backend input from arrival IDs.
                if context_version == 'refresh':
                    if operation in {'confirm', 'review'}:
                        peek = propose(tool + '-context', field, 'review', '', revision, evidence,
                                       context_version=None)
                        self.assertIn('context', peek)
                        context_version = peek['context']['version']
                    else:
                        context_version = None
                response({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': tool,
                    'name': 'record_reception_update', 'arguments': json.dumps(dict(field=field, operation=operation,
                        value=value, revision=revision, evidence=evidence, question=question,
                        context_version=context_version), ensure_ascii=False)}})
                outputs = lambda: [json.loads(c['item']['output']) for c in commands
                                   if c.get('item', {}).get('call_id') == tool]
                lab.wait_for(lambda: len(outputs()) == 1, 4, 'semantic receipt missing: ' + tool)
                result = outputs()[0]
                if 'context' in result: last_context[0] = result['context']['version']
                return result
            emit({'type': 'session.delegation.created', 'delegation': {'id': 'semantic', 'target': 'responses'}})
            response({'type': 'response.created', 'response': {'id': 'semantic-response'}})
            # A control/lock delay inside a pending retry must not extend its
            # material deadline or apply the original call after expiry.
            delayed_evidence = '期限境界の仮名です'
            deadline_observation = {}
            original_proposal = peer.ai.reception_proposal
            original_audio_observation = peer.completion_observation
            def no_voiced_input():
                return {**original_audio_observation(), 'live_input_voiced_frames': 0}
            def delayed_proposal(delegation, tool, args):
                if (tool == 'semantic-deadline-boundary' and '_deadline' in args and
                        any(part['text'] == delayed_evidence for part in peer.ai.transcript_snapshot())):
                    deadline_observation['deadline'] = args['_deadline']
                    time.sleep(max(0, args['_deadline'] - time.monotonic()) + 0.15)
                    deadline_observation['resumed'] = time.monotonic()
                return original_proposal(delegation, tool, args)
            with patch.object(peer.ai, 'reception_proposal', side_effect=delayed_proposal), \
                    patch.object(peer, 'completion_observation', side_effect=no_voiced_input):
                response({'type': 'response.output_item.done', 'item': {'type': 'function_call',
                    'call_id': 'semantic-deadline-boundary', 'name': 'record_reception_update',
                    'arguments': json.dumps(dict(field='name', operation='set', value='期限境界の仮名',
                        revision=0, evidence=delayed_evidence, question='', context_version=None), ensure_ascii=False)}})
                lab.wait_for(lambda: 'semantic-deadline-boundary' in peer.ai._pending_reception, 2,
                             'semantic boundary proposal was not pending')
                say(delayed_evidence)
                expired_outputs = lambda: [json.loads(c['item']['output']) for c in commands
                    if c.get('item', {}).get('call_id') == 'semantic-deadline-boundary']
                lab.wait_for(lambda: len(expired_outputs()) == 1, 4, 'semantic boundary receipt missing')
            expired = expired_outputs()[0]
            self.assertGreater(deadline_observation['resumed'], deadline_observation['deadline'])
            self.assertEqual((expired['status'], expired['result']), ('pending', 'error:evidence-pending'))
            self.assertEqual(expired['fields']['name'], '未取得')
            self.assertEqual(expired['context']['fields']['name']['revision'], 0)
            self.assertFalse(peer.ai._pending_reception)
            self.assertEqual(console.history_store.read(), [])
            self.assertEqual(console.reception_finish_serial, 0)
            # Only the new explicit proposal below may set the name.
            text = '青木です。展示会に道具を運ぶ件で相談したいです。急がず来週中で、予算は少なめです。電話は零九零の一二三四五六七八です。'
            say(text)
            purpose = '展示会の機材搬入の相談。急ぎではない。来週中を希望。予算は少なめ。'
            self.assertNotIn(purpose, text)
            for tool, field, value in [('semantic-name', 'name', '青木'), ('semantic-purpose', 'purpose', purpose),
                                       ('semantic-number', 'callback', '09012345678')]:
                result = propose(tool, field, 'set', value, 0, text)
                self.assertEqual(result['status'], 'applied', result)
            # An identical short affirmative after an unrelated question must
            # not be rebound to an earlier, contradicted field confirmation.
            for field, question in [('name', 'お名前は青木でよろしいですか？'),
                                    ('callback', '折り返し先は09012345678でよろしいですか？')]:
                with self.subTest(unrelated_affirmative=field):
                    say(question, 'assistant')
                    say('はい、ただ違います。')
                    say('資料は郵送がよいですか？', 'assistant')
                    say('はい。')
                    result = propose('semantic-unrelated-' + field, field, 'confirm', '', 1, 'はい', question)
                    self.assertEqual((result['status'], result.get('reason')),
                                     ('rejected', 'caller evidence ambiguous'))
                    self.assertTrue(result['fields'][field].startswith('確認待ち:'))
                    self.assertFalse(result.get('reception_complete', False))
                    self.assertEqual(console.history_store.read(), [])
            reviewed = propose('semantic-unrelated-review', 'callback', 'review', '', 1, 'はい')
            self.assertEqual((reviewed['status'], reviewed.get('reason')),
                             ('rejected', 'caller evidence ambiguous'))
            self.assertFalse(reviewed.get('reception_complete', False))
            self.assertEqual(console.history_store.read(), [])
            # A repeated quote inside the same answer stays ambiguous. The
            # later-answer disambiguation must not pick an arbitrary occurrence.
            say('受付内容を確認します。', 'assistant')
            say('はい。はい。')
            ambiguous = propose('semantic-repeated-one-answer', 'name', 'confirm', '', 1,
                                'はい。', '受付内容の確認')
            self.assertEqual((ambiguous['status'], ambiguous['reason']),
                             ('rejected', 'caller evidence ambiguous'))
            self.assertEqual(ambiguous['fields']['name'], '確認待ち: 青木')
            self.assertEqual(console.history_store.read(), [])
            # Neither literal restatement nor PCM/output-range evidence is
            # required to accept the model's contextual confirmation decision.
            say('青木様、機材搬入のご相談と今の条件・連絡先でお預かりしますね。', 'assistant')
            answer = 'ええ、その整理でお願いできます。ありがとうございます。'
            # Actual trial32 delivery pattern: assistant punctuation can be
            # interleaved with caller deltas without dividing their meaning.
            say('ええ'); say('。', 'assistant'); say(answer[2:])
            unreturned_version = last_context[0] + 2
            self.assertFalse(any(json.loads(c['item']['output']).get('context', {}).get('version') == unreturned_version
                for c in commands if c.get('item', {}).get('type') == 'function_call_output'))
            guessed = propose('semantic-unreturned-confirm', 'name', 'confirm', '', 1,
                              answer[:-1], '直前にまとめた受付内容', context_version=unreturned_version)
            self.assertEqual((guessed['status'], guessed['result']), ('rejected', 'error:context'))
            self.assertEqual(guessed['fields']['name'], '確認待ち: 青木')
            self.assertFalse(console.reception_ready(console.call['control_port']))
            self.assertEqual(console.history_store.read(), [])
            # The rejection really returned this context. Independent confirms
            # may now acknowledge the same delivered candidate version.
            delivered_version = guessed['context']['version']
            for n, field, value in [(1, 'name', '青木'), (2, 'purpose', purpose), (3, 'callback', '09012345678')]:
                result = propose('semantic-confirm-' + str(n), field, 'confirm', '' if field == 'name' else value,
                                 1, answer[:-1], '直前にまとめた受付内容', context_version=delivered_version)
                self.assertEqual(result['status'], 'applied', result)
                self.assertFalse(result['reception_complete'])
            unchanged = '受付内容は今のままでお願いします。'
            say(unchanged)
            guessed_review = propose('semantic-unreturned-review', 'callback', 'review', '', 1, unchanged,
                                     context_version=delivered_version + 1)
            self.assertEqual((guessed_review['status'], guessed_review['result']), ('rejected', 'error:context'))
            self.assertFalse(console.reception_ready(console.call['control_port']))
            self.assertEqual(console.history_store.read(), [])
            self.assertEqual(console.reception_finish_serial, 0)
            result = propose('semantic-initial-review', 'callback', 'review', '', 1, answer,
                             context_version=guessed_review['context']['version'])
            self.assertTrue(result['reception_complete'], result)
            record = console.history_store.read()[0]
            self.assertEqual(record['fields']['purpose']['value'], purpose)
            self.assertTrue(all(item['state'] == 'confirmed' for item in record['fields'].values()))
            self.assertEqual(record['confirmations']['purpose']['output_state'], 'llm-semantic')
            self.assertIsNone(record['confirmations']['purpose']['output_first'])
            # Meaningful rewriting does not require a hard-coded correction
            # marker, and an old revision cannot confirm the replacement.
            say('補足をどうぞ。', 'assistant')
            correction = '日程は月末になれば都合がつきます。予算の話は先ほどのままで。'
            say(correction)
            revised = '展示会の機材搬入の相談。急ぎではない。今月末を希望。予算は少なめ。'
            result = propose('semantic-correction', 'purpose', 'set', revised, 1, correction)
            self.assertEqual((result['status'], result['revision'], result['reception_complete']), ('applied', 2, False))
            self.assertNotIn('purpose', console.history_store.read()[0].get('confirmations', {}))
            stale = propose('semantic-old-revision', 'purpose', 'confirm', purpose, 1, correction, '日程の変更')
            self.assertEqual(stale['result'], 'error:revision')
            unsupported = propose('semantic-ai-evidence', 'name', 'set', '偽名', 1, '補足をどうぞ。')
            self.assertEqual((unsupported['status'], unsupported['result']), ('pending', 'error:evidence-pending'))
            self.assertEqual(console.history_store.read()[0]['fields']['name']['value'], '青木')
            old_context = last_context[0]
            say('月末への変更でよいでしょうか。', 'assistant')
            say('いいですよ、ただ日程はまだ決めかねています。')
            late_set = propose('semantic-stale-set', 'purpose', 'set', '月末で確定', 2,
                               correction, context_version=old_context)
            self.assertEqual((late_set['status'], late_set['result']), ('rejected', 'error:context'))
            self.assertEqual(late_set['fields']['purpose'], '確認待ち: ' + revised)
            cropped = propose('semantic-cropped-answer', 'purpose', 'confirm', revised, 2,
                              'いいですよ', '変更後の日程', context_version=old_context)
            self.assertEqual(cropped['result'], 'error:context')
            self.assertEqual(console.history_store.read()[0]['fields']['purpose']['state'], 'pending')
            say('日程を月末へ変えて、ほかはそのままでお預かりします。', 'assistant')
            say('うん、もうそれで結構だよ。')
            result = propose('semantic-reconfirm', 'purpose', 'confirm', revised, 2, 'うん、もうそれで結構だよ。', '変更後の用件と条件')
            self.assertFalse(result['reception_complete'])
            result = propose('semantic-correction-review', 'purpose', 'review', '', 2, 'うん、もうそれで結構だよ。')
            self.assertTrue(result['reception_complete'], result)
            saved.extend(console.history_store.read())
            # A per-field receipt must not finish a multi-field correction.
            # Unlike the earlier semantic checks, keep the real finish hook.
            peer.ai.reception_complete_hook = lambda: console.request_reception_finish(peer)
            say('変更を伺います。', 'assistant')
            changes = '名前を佐藤に、用件を解約の相談に変えてください。折り返しはいりません。'
            say(changes)
            first = propose('semantic-multiple-first', 'callback', 'refuse', '', 1, changes)
            self.assertEqual((first['status'], first['reception_complete']), ('applied', False), first)
            self.assertEqual(console.reception_finish_serial, 0)
            self.assertEqual(console.history_store.read()[0]['fields']['callback']['state'], 'refused')
            for field, value, revision in [('name', '佐藤', 1), ('purpose', '解約の相談', 2)]:
                changed = propose('semantic-multiple-' + field, field, 'set', value, revision, changes)
                self.assertEqual((changed['status'], changed['fields'][field], changed['reception_complete']),
                                 ('applied', '確認待ち: ' + value, False), changed)
            self.assertEqual(console.reception_finish_serial, 0)
            say('佐藤様、解約のご相談で、折り返しなしに変更します。', 'assistant')
            answer = 'ええ、その変更でお願いします。'
            say(answer)
            for field, value, revision in [('name', '佐藤', 2), ('purpose', '解約の相談', 3)]:
                confirmed = propose('semantic-multiple-confirm-' + field, field, 'confirm', value, revision,
                                    answer, '変更後の受付内容')
                self.assertEqual((confirmed['status'], confirmed['reception_complete']), ('applied', False), confirmed)
            self.assertEqual(console.reception_finish_serial, 0)
            # The model explicitly completes its review after all updates.
            reviewed = propose('semantic-multiple-review', 'purpose', 'review', '', 3, answer)
            self.assertTrue(reviewed['reception_complete'], reviewed)
            lab.wait_for(lambda: console.reception_finish_serial == 1, 3, 'semantic final review did not request closing')
            self.assertEqual(console.reception_finish_serial, 1)
            self.assertEqual(console.history_store.read()[0]['fields']['name']['value'], '佐藤')
            self.assertEqual(console.history_store.read()[0]['fields']['purpose']['value'], '解約の相談')

            # A candidate can keep its digits while its prior confirmation is
            # withdrawn. Legacy scripted same-value retransmission stays intact.
            say('折り返し先を伺います。', 'assistant')
            number = '連絡先は09012345678です。'
            say(number)
            result = propose('semantic-voluntary-number', 'callback', 'set', '09012345678', 2, number)
            self.assertEqual((result['revision'], result['reception_complete']), (3, False))
            say('折り返し先は今の番号でよろしいですか。', 'assistant')
            say('はい、そちらでお願いします。')
            result = propose('semantic-voluntary-confirm', 'callback', 'confirm', '09012345678', 3,
                             'はい、そちらでお願いします。', '折り返し先')
            self.assertFalse(result['reception_complete'])
            result = propose('semantic-voluntary-review', 'callback', 'review', '', 3, 'はい、そちらでお願いします。')
            self.assertTrue(result['reception_complete'], result)
            lab.wait_for(lambda: console.reception_finish_serial == 2, 3, 'semantic number review did not request closing')
            say('番号を再確認します。', 'assistant')
            uncertain = '09012345678だと思いますが、さっきの確認は取り消します。まだ確かではありません。'
            say(uncertain)
            serial = console.reception_finish_serial
            result = propose('semantic-withdraw-confirmation', 'callback', 'set', '09012345678', 3, uncertain)
            self.assertEqual((result['status'], result['revision'], result['fields']['callback'], result['reception_complete']),
                             ('applied', 4, '確認待ち: 09012345678', False), result)
            stored = console.history_store.read()[0]
            self.assertEqual(stored['fields']['callback']['state'], 'pending')
            self.assertNotIn('callback', stored.get('confirmations', {}))
            self.assertEqual(console.reception_finish_serial, serial)
            reviewed = propose('semantic-still-pending-review', 'callback', 'review', '', 4, uncertain)
            self.assertFalse(reviewed['reception_complete'])
            say('確認できた番号を伺います。', 'assistant')
            say('確認できました、09012345678で間違いないです。')
            result = propose('semantic-number-reconfirm', 'callback', 'confirm', '09012345678', 4,
                             '確認できました、09012345678で間違いないです。', '折り返し先の再確認')
            self.assertEqual(result['status'], 'applied', result)
            self.assertFalse(result['reception_complete'])
            with patch.object(console.history_store, 'save', side_effect=OSError('semantic review save failure')):
                failed = propose('semantic-review-save-failure', 'callback', 'review', '', 4,
                                 '確認できました、09012345678で間違いないです。')
            self.assertEqual((failed['history_save'], failed['reception_complete']), ('failed', False))
            self.assertEqual(console.reception_finish_serial, serial)
            recovered = propose('semantic-review-save-retry', 'callback', 'review', '', 4,
                                '確認できました、09012345678で間違いないです。')
            self.assertEqual((recovered['history_save'], recovered['reception_complete']), ('saved', True))
            lab.wait_for(lambda: console.reception_finish_serial > serial, 3, 'semantic save retry did not request closing')
            self.assertGreater(console.reception_finish_serial, serial)
            # A stale app context cannot consume a newer caller delta. This is
            # version protection, not a latest-character quote requirement.
            old_context = last_context[0]
            say('追加のご希望を伺います。', 'assistant')
            prefix = '今の内容でお願いします。'
            say(prefix)
            say('ただ、用件を変更したいです。')
            stale_review = propose('semantic-prefix-review', 'callback', 'review', '', 4, prefix,
                                   context_version=old_context)
            self.assertEqual(stale_review['result'], 'error:context')
            self.assertFalse(console.reception_ready(console.call['control_port']))
            console.clear_transcript({'call_record_id': console.call_record_id,
                                      'connection_generation': console.transcript_generation})
            self.assertFalse(console.reception_ready(console.call['control_port']))
            self.assertEqual(lab.send_control(console.call['control_port'], 'RFREEZE ' + console.reception_identity), 'reception:frozen')
            say('やはり名前は佐藤です。')
            frozen = propose('semantic-frozen', 'name', 'set', '佐藤', 2, 'やはり名前は佐藤です。')
            self.assertEqual(frozen['result'], 'error:frozen')
            response({'type': 'response.completed', 'response': {'id': 'semantic-response', 'output': []}})
            stopped.set()
        try:
            code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '15'], observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            self.assertEqual(saved[0]['fields']['purpose']['state'], 'confirmed')
            self.assertIn('今月末', saved[0]['fields']['purpose']['value'])
        finally:
            caller.close()
            if manager: manager.close()

    def test_synthetic_reception_proposals_over_websocket(self):
        """Exercise the public proposal path with independent invented input."""
        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands = []

        def observe(stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                               Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
            if not console.call or exercised or console.call['ai'].input_sent <= 3:
                return
            exercised = True
            peer = console.call['ai']
            peer.ai.reception_complete_hook = None
            engine, send = peer.server.engine, peer.server.engine.send

            def capture(message):
                commands.append(json.loads(message))
                send(message)

            engine.send = capture

            def say(text, speaker='caller'):
                engine.emit({'type': 'session.input_transcript.delta' if speaker == 'caller'
                             else 'session.output_transcript.delta', 'delta': text,
                             'start_ms': 1, 'end_ms': 2})
                lab.wait_for(lambda: peer.ai.transcript_snapshot() and
                             peer.ai.transcript_snapshot()[-1]['text'] == text, 4,
                             'synthetic transcript not retained')

            def response(event):
                engine.emit({'type': 'response.event', 'delegation_id': 'invented', 'event': event})

            def propose(tool, field, operation, value, revision, evidence, question='', version=None):
                response({'type': 'response.output_item.done', 'item': {
                    'type': 'function_call', 'call_id': tool, 'name': 'record_reception_update',
                    'arguments': json.dumps(dict(field=field, operation=operation, value=value,
                                                 revision=revision, evidence=evidence,
                                                 question=question, context_version=version),
                                            ensure_ascii=False)}})
                outputs = lambda: [json.loads(c['item']['output']) for c in commands
                                   if c.get('item', {}).get('call_id') == tool]
                lab.wait_for(lambda: len(outputs()) == 1, 4, 'synthetic proposal receipt missing')
                return outputs()[0]

            def current(field, revision, evidence, tool):
                result = propose(tool, field, 'review', '', revision, evidence)
                self.assertEqual(result['result'], 'error:context', result)
                self.assertEqual(result['context']['backend_input_visibility'], 'unknown')
                return result['context']['version']

            engine.emit({'type': 'session.delegation.created', 'delegation': {
                'id': 'invented', 'target': 'responses'}})
            response({'type': 'response.created', 'response': {'id': 'invented-response'}})
            say('受付いたします。', 'assistant')
            # Assistant punctuation interrupts split caller evidence; none of
            # these events is sourced from a recorded call.
            chunks = ['仮', 'の', '名', '前', 'は', '森', '川', 'です', '。']
            for i, chunk in enumerate(chunks):
                say(chunk)
                if i == 3:
                    say('、', 'assistant')
            evidence = ''.join(chunks)
            name = propose('invented-name', 'name', 'set', '森川', 0, evidence)
            self.assertEqual(name['status'], 'applied', name)
            self.assertEqual(name['revision'], 1)
            purpose_evidence = '展示棚の寸法と展示棚の高さを相談したいです。'
            say(purpose_evidence)
            repeated = propose('invented-repeated', 'purpose', 'set', '展示棚の寸法と高さの相談', 0,
                               '展示棚')
            self.assertEqual((repeated['status'], repeated.get('reason')),
                             ('rejected', 'caller evidence ambiguous'), repeated)
            self.assertEqual(repeated['fields']['purpose'], '未取得')
            self.assertEqual(repeated['revision'], 0)
            self.assertEqual(len(repeated['candidates']), 2)
            # The same candidate and revision must not be rejected merely
            # because a shorter substring occurs twice: the full quote is unique.
            purpose = propose('invented-purpose', 'purpose', 'set', '展示棚の寸法と高さの相談', 0,
                              purpose_evidence)
            self.assertEqual(purpose['status'], 'applied', purpose)
            self.assertEqual(purpose['revision'], 1)
            self.assertEqual(purpose['candidate_provenance']['quote_alignment'], 'matched')
            say('森川様でよろしいですか。', 'assistant')
            say('ええ、そのとおりです。')
            version = current('name', 1, 'ええ、そのとおりです。', 'invented-context')
            stale = propose('invented-stale', 'name', 'confirm', '', 0,
                            'ええ、そのとおりです。', '名前の確認', version)
            self.assertEqual(stale['result'], 'error:revision', stale)
            confirmed = propose('invented-confirm', 'name', 'confirm', '', 1,
                                'ええ、そのとおりです。', '名前の確認', version)
            self.assertEqual(confirmed['status'], 'applied', confirmed)
            self.assertTrue(confirmed['fields']['name'].startswith('確認済み:'))
            self.assertFalse(confirmed['reception_complete'])
            say('用件はこちらでよろしいですか。', 'assistant')
            say('はい。')
            say('資料も必要ですか。', 'assistant')
            say('はい。')
            ambiguous_version = current('purpose', 1, 'はい。', 'invented-ambiguous-context')
            ambiguous = propose('invented-ambiguous', 'purpose', 'confirm', '', 1, 'はい。',
                                '用件の確認', ambiguous_version)
            self.assertEqual((ambiguous['status'], ambiguous.get('reason')),
                             ('rejected', 'caller evidence ambiguous'), ambiguous)
            self.assertTrue(ambiguous['fields']['purpose'].startswith('確認待ち:'))
            say('追加の内容はありますか。', 'assistant')
            say('配送は不要です。')
            stale_review = propose('invented-stale-context', 'purpose', 'review', '', 1,
                                   '配送は不要です。', version=version)
            self.assertEqual(stale_review['result'], 'error:context', stale_review)
            self.assertFalse(console.reception_ready(console.call['control_port']))
            self.assertEqual(console.history_store.read(), [])
            response({'type': 'response.completed', 'response': {'id': 'invented-response', 'output': []}})
            stopped.set()

        try:
            code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '15'], observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
        finally:
            caller.close()
            if manager:
                manager.close()

    def _check_synthetic_reception_fixture_bundle(self, directory):
        import make_windows_bundle
        import zipfile
        expected = load_synthetic_reception_fixture(SYNTHETIC_RECEPTION_FIXTURE)
        archive = directory / 'source.zip'
        with patch.object(sys, 'argv', ['make_windows_bundle.py', str(archive)]), \
                redirect_stdout(io.StringIO()):
            make_windows_bundle.main()
        bundled_fixture = directory / 'DenwaMate' / 'fixtures' / SYNTHETIC_RECEPTION_FIXTURE.name
        with zipfile.ZipFile(archive) as bundle:
            self.assertIn('DenwaMate/tools/check_incoming.py', bundle.namelist())
            self.assertIn('DenwaMate/docs/windows-visual-review.md', bundle.namelist())
            self.assertNotIn('DenwaMate/docs/windows-poc.md', bundle.namelist())
            self.assertIn('DenwaMate/tools/windows_launcher.py', bundle.namelist())
            self.assertIn('DenwaMate/tools/start_wsl_poc.sh', bundle.namelist())
            self.assertEqual(bundle.read('DenwaMate/fixtures/reception-closing.wav'),
                             (lab.ROOT / 'fixtures/reception-closing.wav').read_bytes())
            data = bundle.read('DenwaMate/fixtures/' + SYNTHETIC_RECEPTION_FIXTURE.name)
        bundled_fixture.parent.mkdir(parents=True)
        bundled_fixture.write_bytes(data)
        with patch(__name__ + '.SYNTHETIC_RECEPTION_FIXTURE', bundled_fixture):
            self.assertEqual(load_synthetic_reception_fixture(bundled_fixture), expected)
        return archive

    def test_synthetic_reception_fixture_repacked_windows_bundle(self):
        """The same bundle check must also work from a distributed source tree."""
        with tempfile.TemporaryDirectory(prefix='reception-repack-', dir=lab.PRIVATE / 'runs') as directory:
            self._check_synthetic_reception_fixture_bundle(Path(directory))

    def test_synthetic_reception_fixture_in_windows_bundle(self):
        """Exercise the distributed CLI without a source-tree import fallback."""
        import zipfile
        with tempfile.TemporaryDirectory(prefix='reception-bundle-', dir=lab.PRIVATE / 'runs') as directory:
            directory = Path(directory)
            archive = self._check_synthetic_reception_fixture_bundle(directory)
            with zipfile.ZipFile(archive) as bundle:
                bundle.extractall(directory)
            home = directory / 'home'
            home.mkdir()
            environment = {**os.environ, 'HOME': str(home)}
            for name in ('DENWAMATE_PRIVATE', 'DENWAMATE_RUNTIME', 'PYTHONPATH'):
                environment.pop(name, None)
            for explicit in (False, True):
                with self.subTest(bundled_private='explicit' if explicit else 'default'):
                    child_environment = dict(environment)
                    if explicit:
                        private = home / '_temp' / 'explicit-fixture'
                        (private / 'runs').mkdir(parents=True)
                        child_environment['DENWAMATE_PRIVATE'] = str(private)
                    result = subprocess.run([
                        sys.executable, '-B', 'tools/check_incoming.py',
                        'IncomingAcceptanceTests.test_synthetic_reception_fixture_repacked_windows_bundle',
                        'IncomingAcceptanceTests.test_synthetic_reception_fixture_fail_closed',
                    ], cwd=directory / 'DenwaMate', env=child_environment,
                        capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertFalse((home / '_temp' / 'DenwaMate').exists())

    def test_synthetic_reception_fixture_fail_closed(self):
        """Exercise the real helper's failure path without starting a call."""
        real_open = os.open
        with tempfile.TemporaryDirectory(prefix='fixture-failure-', dir=lab.PRIVATE / 'runs') as directory:
            directory = Path(directory)
            denied = directory / 'denied.json'
            denied.write_text('{}', encoding='utf-8')
            denied.chmod(0)
            rejected = directory / 'rejected.json'
            rejected.write_text('{"format": "not-a-synthetic-fixture"}', encoding='utf-8')
            target = directory / 'not-read.json'
            target.write_text('{}', encoding='utf-8')
            link = directory / 'link.json'
            link.symlink_to(target)
            private_alias = directory / 'private-alias'
            private_alias.symlink_to(Path.home() / '_temp' / 'DenwaMate', target_is_directory=True)
            try:
                cases = (
                    ('unspecified', None, None, ValueError),
                    ('outside-fixture', Path.home() / '_temp' / 'DenwaMate', None, ValueError),
                    ('missing', SYNTHETIC_RECEPTION_FIXTURE, directory / 'missing.json', FileNotFoundError),
                    ('denied', SYNTHETIC_RECEPTION_FIXTURE, denied, PermissionError),
                    ('rejected', SYNTHETIC_RECEPTION_FIXTURE, rejected, ValueError),
                    ('symlink', SYNTHETIC_RECEPTION_FIXTURE, link, OSError),
                )
                for label, selected, replacement, error in cases:
                    with self.subTest(fixture_failure=label):
                        opened = []
                        def guarded_open(path, flags, mode=0o777, *, dir_fd=None):
                            opened.append((path, dir_fd))
                            if path == SYNTHETIC_RECEPTION_FIXTURE.name:
                                self.assertIsNotNone(dir_fd)
                                return real_open(replacement, flags)
                            self.assertEqual(path, SYNTHETIC_RECEPTION_FIXTURE.parent)
                            self.assertIsNone(dir_fd)
                            return real_open(path, flags, mode)

                        with patch.object(os, 'open', side_effect=guarded_open), \
                                patch('builtins.open', side_effect=AssertionError('unexpected file open')), \
                                patch.object(Path, 'open', side_effect=AssertionError('unexpected path open')), \
                                patch.object(Path, 'read_bytes', side_effect=AssertionError('unexpected path read')), \
                                patch.object(Path, 'read_text', side_effect=AssertionError('unexpected path read')), \
                                patch(__name__ + '.AudioCaller') as caller, \
                                patch.object(self, 'execute') as execute:
                            with self.assertRaises(error) as failure:
                                self._check_synthetic_reception_contract_over_websocket(selected)
                            caller.assert_not_called()
                            execute.assert_not_called()
                        if label == 'symlink':
                            self.assertEqual(failure.exception.errno, errno.ELOOP)
                        self.assertEqual([item[0] for item in opened],
                                         [] if replacement is None else
                                         [SYNTHETIC_RECEPTION_FIXTURE.parent, SYNTHETIC_RECEPTION_FIXTURE.name])
                # An imported test or explicit setting cannot select the real
                # private root, a descendant, or an alias to either.
                private = Path.home() / '_temp' / 'DenwaMate'
                for selected in (private, private / 'application-private', private_alias):
                    with self.subTest(test_root=selected), patch.object(lab, 'PRIVATE', selected), \
                            patch.object(tempfile, 'TemporaryDirectory') as temporary:
                        with self.assertRaises(ValueError):
                            IncomingAcceptanceTests().setUp()
                        temporary.assert_not_called()
            finally:
                denied.chmod(0o600)

    def _check_synthetic_reception_contract_over_websocket(self, fixture_path=SYNTHETIC_RECEPTION_FIXTURE):
        """Independent invented deltas and proposals; not a historical replay."""
        from reception_history import ReceptionHistory
        require_synthetic_test_root(lab.PRIVATE)
        fixture = load_synthetic_reception_fixture(fixture_path)
        fragments = list(fixture['fragments'])
        padding = fixture['assistant_padding']
        self.assertEqual(padding, {'count': 452, 'text': '・', 'start_ms': 300, 'duration_ms': 10})
        # Independently generated output deltas exercise the bounded display
        # window without importing or reconstructing any historical text.
        for index in range(padding['count']):
            start = padding['start_ms'] + index * padding['duration_ms']
            fragments.append({'arrival_sequence': len(fragments) + 1, 'speaker': 'assistant',
                              'text': padding['text'], 'start_ms': start,
                              'end_ms': start + padding['duration_ms']})
        rows = fixture['runner']['reception_diagnostics']
        by_seq = {part['arrival_sequence']: part for part in fragments}
        self.assertEqual(len(fragments), 482)
        self.assertEqual([row['id'] for row in rows], [
            'name-initial', 'purpose-initial', 'callback-initial', 'name-repeat',
            'callback-repeat', 'purpose-repeat', 'purpose-add-shelf', 'purpose-add-time',
            'name-confirm', 'callback-confirm', 'purpose-revised'])
        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands, receipts = [], {}
        def observe(stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                               Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
            if not console.call or exercised or console.call['ai'].input_sent <= 3:
                return
            exercised = True
            peer = console.call['ai']
            peer.ai.reception_complete_hook = None
            engine, send = peer.server.engine, peer.server.engine.send
            def capture(message):
                commands.append(json.loads(message))
                send(message)
            engine.send = capture
            def response(event):
                engine.emit({'type': 'response.event', 'delegation_id': 'fictional-fixture', 'event': event})
            def propose(tool, args):
                response({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': tool,
                    'name': 'record_reception_update', 'arguments': json.dumps(args, ensure_ascii=False)}})
                outputs = lambda: [json.loads(c['item']['output']) for c in commands if c.get('item', {}).get('call_id') == tool]
                lab.wait_for(lambda: len(outputs()) == 1, 4, 'fictional fixture receipt missing: ' + tool)
                receipts[tool] = outputs()[0]
                return outputs()[0]
            def emit_parts(parts):
                for part in parts:
                    engine.emit({'type': 'session.input_transcript.delta' if part['speaker'] == 'caller'
                                 else 'session.output_transcript.delta', 'delta': part['text'],
                                 'start_ms': part['start_ms'], 'end_ms': part['end_ms']})
                    if part['arrival_sequence'] % 16 == 0:
                        lab.wait_for(lambda: peer.ai.transcript_count == part['arrival_sequence'], 4,
                                     'fictional fixture batch not drained')
            def evidence_for(spans):
                for span in spans:
                    part = by_seq[span['sequence']]
                    self.assertEqual(part['speaker'], 'caller')
                    self.assertLessEqual(0, span['start'])
                    self.assertLess(span['start'], span['end'])
                    self.assertLessEqual(span['end'], len(part['text']))
                evidence = ''.join(by_seq[s['sequence']]['text'][s['start']:s['end']] for s in spans)
                self.assertTrue(evidence)
                return evidence
            engine.emit({'type': 'session.delegation.created', 'delegation': {'id': 'fictional-fixture', 'target': 'responses'}})
            response({'type': 'response.created', 'response': {'id': 'fictional-response'}})
            cursor = 0
            for row in rows:
                self.assertLessEqual(cursor, row['transcript_received_count'])
                self.assertLessEqual(row['transcript_received_count'], len(fragments))
                emit_parts(fragments[cursor:row['transcript_received_count']])
                cursor = row['transcript_received_count']
                lab.wait_for(lambda: peer.ai.transcript_count == cursor, 4, 'fictional fixture deltas not retained')
                evidence = evidence_for(row['evidence_spans'])
                args = dict(field=row['field'], operation=row['operation'], value=row['value']['value'],
                            revision=row['proposal_revision'], evidence=evidence,
                            question='直前の名前と連絡先の確認' if row['operation'] == 'confirm' else '',
                            context_version=None)
                if row['id'] == 'name-initial':
                    peek = propose('missing-candidate-context', {**args, 'field': 'callback',
                        'operation': 'review', 'value': ''})
                    self.assertEqual(peek['result'], 'error:context')
                    missing = propose('missing-candidate', {**args, 'field': 'callback', 'operation': 'confirm',
                        'value': '', 'question': '候補のない項目の確認',
                        'context_version': peek['context']['version']})
                    self.assertEqual(missing['result'], 'error:not-pending')
                    self.assertEqual(missing['fields']['callback'], '未取得')
                    self.assertEqual(console.history_store.read(), [])
                if row['id'] == 'purpose-initial':
                    ambiguous = propose('repeated-quote', {**args, 'evidence': '展示'})
                    self.assertEqual((ambiguous['status'], ambiguous['reason']),
                                     ('rejected', 'caller evidence ambiguous'))
                    self.assertEqual((ambiguous['revision'], ambiguous['fields']['purpose']), (0, '未取得'))
                    self.assertEqual(len(ambiguous['candidates']), 2)
                if row['operation'] in {'confirm', 'review'}:
                    peek = propose(row['id'] + '-context', {**args, 'operation': 'review', 'value': '', 'question': ''})
                    self.assertEqual(peek['result'], 'error:context', peek)
                    args['context_version'] = peek['context']['version']
                    self.assertEqual(peek['context']['backend_input_visibility'], 'unknown')
                if row['id'] == 'name-confirm':
                    self.assertEqual(args['value'], '')
                    wrong = propose('explicit-conflict', {**args, 'value': '別の候補'})
                    self.assertEqual(wrong['result'], 'error:value')
                    old = propose('stale-revision', {**args, 'revision': 0})
                    self.assertEqual(old['result'], 'error:revision')
                result = propose(row['id'], args)
                self.assertEqual(result['status'], 'applied', (row['id'], result))
                self.assertEqual((result['revision'], result['fields'][row['field']]),
                                 (row['expected_revision'], row['expected_field']))
                self.assertFalse(result['reception_complete'])
                if row['id'] == 'purpose-initial':
                    self.assertEqual(result['candidate_provenance']['quote_alignment'], 'matched')
            old_context = receipts['purpose-revised']['context']['version']
            emit_parts(fragments[cursor:])
            lab.wait_for(lambda: peer.ai.transcript_count == len(fragments), 4, 'fictional final deltas missing')
            self.assertEqual(len(peer.ai.transcript_snapshot()), 100)
            self.assertFalse(any(part['arrival_sequence'] == 30 for part in peer.ai.transcript_snapshot()))
            self.assertFalse(console.reception_ready(console.call['control_port']))
            final_row = rows[-1]
            final_revision = final_row['expected_revision']
            current_args = dict(field='purpose', operation='review', value='', revision=final_revision,
                                evidence=by_seq[30]['text'], question='', context_version=None)
            current = propose('new-context', current_args)
            self.assertEqual(current['result'], 'error:context')
            self.assertTrue(any(part['arrival_sequence'] == 30 and part['speaker'] == 'caller'
                                for part in current['context']['transcript']))
            ctx = current['context']['version']
            self.assertGreater(ctx, old_context)
            old_answer = evidence_for(rows[-3]['evidence_spans'])
            stale = propose('stale-context', {**current_args, 'operation': 'confirm',
                            'evidence': old_answer, 'question': '古い名前と連絡先への返答',
                            'context_version': old_context})
            self.assertEqual(stale['result'], 'error:context')
            stale_answer = propose('old-purpose-assent', {**current_args, 'operation': 'confirm',
                                   'evidence': old_answer, 'question': '古い名前と連絡先への返答',
                                   'context_version': ctx})
            self.assertNotEqual(stale_answer['status'], 'applied')
            self.assertEqual(stale_answer['fields']['purpose'], final_row['expected_field'])
            # Check the native caller-only evidence and identity guards too.
            hx = lambda s: s.encode().hex() or '-'
            identity, port = console.reception_identity, console.call['control_port']
            for number, (span, quote) in enumerate((('29:0:1', '追'), ('9999:0:1', '追'), ('30:0:999', '今'))):
                command = (f'RAPPLYL {identity} {hx("probe")} {hx(str(number))} purpose confirm '
                           f'{final_revision} {span} {hx(quote)} - {ctx}')
                self.assertEqual(lab.send_control(port, command), 'error:evidence')
            wrong_identity = str(uuid.uuid4()) + ' ' + ' '.join(identity.split()[1:])
            self.assertEqual(lab.send_control(port, 'RCONTEXT ' + wrong_identity), 'error:identity')
            self.assertEqual(lab.send_control(port, 'RFREEZE ' + identity), 'reception:frozen')
            frozen = propose('frozen-update', dict(field='purpose', operation='set', value='変更',
                revision=final_revision, evidence='変更', question='', context_version=None))
            self.assertEqual(frozen['result'], 'error:frozen')
            response({'type': 'response.completed', 'response': {'id': 'fictional-response', 'output': []}})
            stopped.set()
        try:
            code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '15'], observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            records = ReceptionHistory(self.history_directory).read()
            self.assertEqual(len(records), 1)
            record = records[0]
            self.assertEqual(record['fields']['name']['state'], 'confirmed')
            self.assertEqual(record['fields']['callback']['state'], 'confirmed')
            self.assertEqual(record['fields']['purpose']['state'], 'pending')
            self.assertEqual(record['fields']['purpose']['value'], rows[-1]['value']['value'])
            self.assertNotIn('purpose', record.get('confirmations', {}))
        finally:
            caller.close()
            if manager: manager.close()

    def test_synthetic_reception_fixture_contract_over_websocket(self):
        self._check_synthetic_reception_contract_over_websocket()

    def test_reception_pending_scope_and_speaker_boundaries_over_websocket(self):
        # The semantic regression completes a separate call. Its receipt must
        # not become the leading record in the separate fictional fixture.
        from reception_history import ReceptionHistory
        previous = self.history_directory
        self.test_synthetic_reception_fixture_in_windows_bundle()
        self.test_synthetic_reception_fixture_fail_closed()
        for label, check in (('semantic', self._check_luna_semantic_reception_over_websocket),
                             ('synthetic-fixture', self._check_synthetic_reception_contract_over_websocket)):
            with self.subTest(regression=label):
                with tempfile.TemporaryDirectory(prefix=label + '-regression-', dir=lab.PRIVATE / 'runs') as root:
                    self.history_directory = Path(root) / 'application-private'
                    try:
                        with patch.object(ReceptionHistory, 'DEFAULT_DIRECTORY', self.history_directory):
                            check()
                    finally:
                        self.history_directory = previous
        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands, summary, history_stores = [], {}, []
        def observe(stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if console.call and not exercised and console.call["ai"].input_sent > 3:
                exercised = True
                peer = console.call["ai"]
                lab.wait_for(lambda: console.media()["greeting_done"] == "true", 5, "fixture greeting did not finish")
                engine, original = peer.server.engine, peer.server.engine.send
                def capture(message):
                    commands.append(json.loads(message))
                    original(message)
                engine.send = capture
                def emit(event): engine.emit(event)
                def response(event): emit({"type": "response.event", "delegation_id": "scope", "event": event})
                def start(name): response({"type": "response.created", "response": {"id": name}})
                def complete(name): response({"type": "response.completed", "response": {"id": name, "output": []}})
                last_question = [""]
                def say(text, speaker="caller"):
                    emit({"type": "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta",
                          "delta": text, "start_ms": 1, "end_ms": 2})
                    if speaker == "assistant":
                        last_question[0] = text
                        before = peer.output_to_bridge_bytes
                        emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 160).decode()})
                        lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "fixture question audio not forwarded")
                        time.sleep(0.12)
                def propose(tool, field, operation, value, revision, evidence):
                    args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence,
                                question=last_question[0] if operation == "confirm" else "")
                    item = {"type": "function_call", "call_id": tool, "name": "propose_reception_update",
                            "arguments": json.dumps(args, ensure_ascii=False)}
                    response({"type": "response.output_item.done", "item": item})
                    return item
                def outputs(tool):
                    return [json.loads(c["item"]["output"]) for c in commands if c.get("item", {}).get("call_id") == tool]
                def wait_output(tool):
                    lab.wait_for(lambda: len(outputs(tool)) == 1, 4, f"missing output {tool}")
                    return outputs(tool)[0]
                def continuations(): return sum(c["type"] == "response.create" for c in commands)

                emit({"type": "session.delegation.created", "delegation": {"id": "scope", "target": "responses"}})
                start("proposal-first")
                duplicate = propose("first", "name", "set", "青木", 0, "青木です")
                response({"type": "response.output_item.done", "item": duplicate})
                complete("proposal-first")
                lab.wait_for(lambda: "first" in peer.ai._pending_reception, 2, "proposal was not deferred")
                before_audio = peer.output_audio_bytes
                emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\xff" * 80).decode("ascii")})
                lab.wait_for(lambda: peer.output_audio_bytes > before_audio, 2, "audio blocked by pending evidence")
                self.assertFalse(outputs("first"))
                self.assertEqual(continuations(), 0)
                say("青"); say("木です")
                first = wait_output("first")
                self.assertEqual((first["status"], first["fields"]["name"]), ("applied", "確認待ち: 青木"))
                lab.wait_for(lambda: continuations() == 1, 2, "missing post-pending continuation")

                start("repeated")
                say("確認します", "assistant")
                say("はい")
                propose("bare-yes", "name", "confirm", "青木", 1, "はい")
                bare = wait_output("bare-yes")
                self.assertEqual((bare["status"], bare["result"]), ("rejected", "error:confirmation-evidence"))
                self.assertEqual(bare["fields"]["name"], "確認待ち: 青木")
                lab.wait_for(lambda: console.status()["delegation_observation"]["rejections"]["confirmation_evidence"] == 1,
                             2, "Rust confirmation rejection not observed")
                self.assertEqual(console.status()["delegation_observation"]["counts"]["rust_rejected"], 1)
                # Changes intended for a later run cannot change this peer's
                # already-admitted Responses mode or disable its reminder.
                console.backend_model = None
                self.assertEqual(peer.ai.delegation_mode, 'responses')
                # Trial 17: quoted candidate and a value-specific natural
                # affirmative must traverse the same output/Rust guards.
                say("青木様、お名前は『青木』でよろしいでしょうか?", "assistant")
                say("はい、架空の青木で大丈夫です")
                propose("name-confirm", "name", "confirm", "青木", 1, "はい、架空の青木で大丈夫です")
                self.assertEqual(wait_output("name-confirm")["status"], "applied")
                self.assertTrue(any(c.get('type') == 'session.instructions.append' and
                                    c.get('event_id', '').startswith('reception_reminder_') for c in commands))
                say("用件は青木です")
                propose("purpose", "purpose", "set", "青木", 0, "用件は青木です")
                self.assertEqual(wait_output("purpose")["status"], "applied")
                say("ご用件は青木でよろしいですか", "assistant")
                say("はい、青木です")
                propose("purpose-confirm", "purpose", "confirm", "青木", 1, "はい、青木です")
                repeated = wait_output("purpose-confirm")
                self.assertEqual(repeated["status"], "applied", repeated)
                self.assertEqual(len(repeated["candidates"]), 1)
                complete("repeated")
                lab.wait_for(lambda: continuations() == 2, 2, "missing normal continuation")

                start("ambiguous")
                say("番号をどうぞ", "assistant")
                say("番号は100です番号は100です")
                propose("ambiguous", "callback", "set", "100", 0, "番号は100です")
                ambiguous = wait_output("ambiguous")
                self.assertEqual(ambiguous["status"], "rejected")
                self.assertEqual(ambiguous["reason"], "caller evidence ambiguous")
                self.assertEqual(len(ambiguous["candidates"]), 2)
                self.assertEqual(ambiguous["fields"]["callback"], "未取得")
                lab.wait_for(lambda: console.status()["delegation_observation"]["rejections"]["evidence_ambiguous"] == 1,
                             2, "ambiguous evidence rejection not observed")
                say("番号は")
                say("別話者", "assistant")
                say("555です")
                propose("mixed", "callback", "set", "555", 0, "番号は555です")
                complete("ambiguous")
                lab.wait_for(lambda: "mixed" in peer.ai._pending_reception, 2, "mixed speaker proposal not deferred")
                self.assertEqual(continuations(), 2)
                mixed = wait_output("mixed")
                self.assertEqual((mixed["status"], mixed["reason"]), ("rejected", "caller evidence timeout"))
                self.assertEqual(mixed["fields"]["callback"], "未取得")
                lab.wait_for(lambda: console.status()["delegation_observation"]["rejections"]["evidence_missing"] == 1,
                             2, "missing evidence rejection not observed")
                lab.wait_for(lambda: continuations() == 3, 2, "missing timeout continuation")

                start("revision-change")
                propose("stale-pending", "callback", "set", "999", 0, "番号は999です")
                lab.wait_for(lambda: "stale-pending" in peer.ai._pending_reception, 2, "missing pending proposal")
                say("番号は888です")
                propose("new-number", "callback", "set", "888", 0, "番号は888です")
                self.assertEqual(wait_output("new-number")["status"], "applied")
                self.assertEqual((wait_output("stale-pending")["status"], outputs("stale-pending")[0]["result"]),
                                 ("rejected", "error:revision"))
                lab.wait_for(lambda: console.status()["delegation_observation"]["rejections"]["revision"] == 1,
                             2, "stale revision rejection not observed")
                complete("revision-change")
                lab.wait_for(lambda: continuations() == 4, 2, "missing revision continuation")
                self.assertEqual(len(outputs("first")), 1)

                # Two corrections can share a provider delta; confirmation
                # still requires a separately sent question and reply.
                start("same-delta")
                say("お名前を訂正します", "assistant")
                say("山田です春野ですはい、春野で合っています。")
                propose("same-a", "name", "set", "山田", 1, "山田です")
                first_same = wait_output("same-a")
                self.assertEqual(first_same["status"], "applied")
                propose("same-b", "name", "set", "春野", 2, "春野です")
                second_same = wait_output("same-b")
                self.assertEqual(second_same["status"], "applied")
                self.assertEqual(first_same["candidates"][0][0]["sequence"], second_same["candidates"][0][0]["sequence"])
                self.assertEqual(first_same["candidates"][0][0]["end"], second_same["candidates"][0][0]["start"])
                say("お名前は春野でよろしいですか", "assistant")
                say("はい、春野です")
                propose("same-confirm", "name", "confirm", "春野", 3, "はい、春野です")
                self.assertEqual(wait_output("same-confirm")["status"], "applied")
                complete("same-delta")
                lab.wait_for(lambda: continuations() == 5, 2, "missing same-delta continuation")

                # Same-value retransmission must retain confirmation; an
                # additional caller condition belongs in the existing purpose.
                start("retain-and-add")
                say("春野です")
                propose("same-value", "name", "set", "春野", 3, "春野です")
                same = wait_output("same-value")
                self.assertEqual((same["status"], same["revision"], same["fields"]["name"]),
                                 ("applied", 3, "確認済み: 春野"))
                say("予算は小さめです")
                propose("purpose-extra", "purpose", "append", "予算は小さめ", 1, "予算は小さめです")
                extra = wait_output("purpose-extra")
                self.assertEqual((extra["status"], extra["revision"], extra["fields"]["purpose"]),
                                 ("applied", 2, "確認待ち: 青木、予算は小さめ"))
                say("用件を伺います", "assistant")
                say("青木です")
                propose("purpose-short-summary", "purpose", "set", "青木", 2, "青木です")
                short = wait_output("purpose-short-summary")
                self.assertEqual((short["status"], short["revision"], short["fields"]["purpose"]),
                                 ("applied", 2, "確認待ち: 青木、予算は小さめ"))
                say("他にありますか", "assistant")
                say("急ぎではありません")
                propose("purpose-ambiguous-set", "purpose", "set", "急ぎではありません", 2, "急ぎではありません")
                ambiguous_set = wait_output("purpose-ambiguous-set")
                self.assertEqual((ambiguous_set["status"], ambiguous_set["result"], ambiguous_set["fields"]["purpose"]),
                                 ("rejected", "error:purpose-context", "確認待ち: 青木、予算は小さめ"))
                say("用件を訂正します", "assistant")
                say("訂正します、通訳の相談です")
                propose("purpose-explicit-correction", "purpose", "set", "通訳の相談", 2, "訂正します、通訳の相談です")
                correction = wait_output("purpose-explicit-correction")
                self.assertEqual((correction["status"], correction["revision"], correction["fields"]["purpose"]),
                                 ("applied", 3, "確認待ち: 通訳の相談"))
                complete("retain-and-add")
                lab.wait_for(lambda: continuations() == 6, 2, "missing added-condition continuation")

                # A supported reading becomes digits but is still pending; a
                # different digit string and a bare yes are not confirmation.
                start("number-reading")
                say("電話番号は09012345678か09012345679ですか")
                uncertain = "電話番号は09012345678か09012345679ですか"
                propose("number-uncertain", "callback", "set", "09012345678", 1, uncertain)
                self.assertEqual(wait_output("number-uncertain")["result"], "error:evidence")
                say("番号の確認です", "assistant")
                say("番号は09012345678か最後が9だったか分かりません")
                uncertain_last = "番号は09012345678か最後が9だったか分かりません"
                propose("number-uncertain-last", "callback", "set", "09012345678", 1, uncertain_last)
                self.assertEqual(wait_output("number-uncertain-last")["result"], "error:evidence")
                say("番号を伺います", "assistant")
                say("番号は090123456789です")
                propose("number-truncated", "callback", "set", "09012345678", 1, "番号は090123456789です")
                self.assertEqual(wait_output("number-truncated")["result"], "error:evidence")
                say("確認します", "assistant")
                say("電話番号はれいきゅう、れい、いち、にー、さん、よん、ごーろく、なな、はちです")
                spoken = "電話番号はれいきゅう、れい、いち、にー、さん、よん、ごーろく、なな、はちです"
                propose("number-wrong", "callback", "set", "09012345679", 1, spoken)
                self.assertEqual(wait_output("number-wrong")["result"], "error:evidence")
                propose("number-digits", "callback", "set", "09012345678", 1, spoken)
                number = wait_output("number-digits")
                self.assertEqual((number["status"], number["revision"], number["fields"]["callback"]),
                                 ("applied", 2, "確認待ち: 09012345678"))
                say(spoken)
                propose("number-reading-raw", "callback", "set", "れいきゅう、れい、いち、にー、さん、よん、ごーろく、なな、はち", 2, spoken)
                raw = wait_output("number-reading-raw")
                self.assertEqual((raw["status"], raw["revision"], raw["fields"]["callback"]),
                                 ("applied", 2, "確認待ち: 09012345678"))
                say("別の質問ですか", "assistant")
                say("はい")
                propose("number-other-yes", "callback", "confirm", "09012345678", 2, "はい")
                self.assertEqual(wait_output("number-other-yes")["result"], "error:confirmation-evidence")
                propose("number-old-revision", "callback", "confirm", "09012345678", 1, "はい")
                self.assertEqual(wait_output("number-old-revision")["result"], "error:revision")
                complete("number-reading")
                lab.wait_for(lambda: continuations() == 7, 2, "missing number continuation")

                # A real persisted intake is distinct from both the call end
                # and the operator's handling status. A failed write cannot
                # be reported as completion; a same-value retry can save it.
                start("live-history")
                say("用件は通訳の相談でよろしいですか", "assistant")
                say("通訳の相談で合っています")
                propose("complete-purpose", "purpose", "confirm", "通訳の相談", 3, "通訳の相談で合っています")
                self.assertEqual(wait_output("complete-purpose")["status"], "applied")
                say("番号は09012345678でよろしいですか", "assistant")
                say("はい、09012345678です")
                real_save = console.history_store.save
                def save_then_fail(record):
                    real_save(record)
                    raise OSError('fixture unconfirmed after write')
                with patch.object(console.history_store, 'save', side_effect=save_then_fail):
                    propose("complete-callback", "callback", "confirm", "09012345678", 2, "はい、09012345678です")
                    failed_save = wait_output("complete-callback")
                self.assertEqual((failed_save["status"], failed_save["history_save"], failed_save["reception_complete"]),
                                 ("applied", "failed", False))
                self.assertEqual(console.history_store.read()[0]['end_status'], 'unconfirmed')
                say("お名前の訂正を伺います", "assistant")
                say("佐藤です")
                propose("after-uncertain-write", "name", "set", "佐藤", 3, "佐藤です")
                corrected = wait_output("after-uncertain-write")
                self.assertEqual((corrected['history_save'], corrected['reception_complete']), ('saved', False))
                self.assertEqual(console.history_store.read()[0]['fields']['name']['state'], 'pending')
                say("お名前は佐藤でよろしいですか", "assistant")
                say("はい、佐藤です")
                propose("after-uncertain-confirm", "name", "confirm", "佐藤", 4, "はい、佐藤です")
                self.assertTrue(wait_output("after-uncertain-confirm")['reception_complete'])
                say("番号を再確認します", "assistant")
                say("09012345678です")
                propose("retry-save", "callback", "set", "09012345678", 2, "09012345678です")
                saved = wait_output("retry-save")
                self.assertEqual((saved["status"], saved["history_save"], saved["reception_complete"]),
                                 ("applied", "saved", True))
                active = console.history_store.read()
                history_stores.append(console.history_store)
                self.assertEqual(len(active), 1)
                self.assertEqual((active[0]['call_record_id'], active[0]['end_reason'], active[0]['end_status']),
                                 (console.call_record_id, 'reception-active', 'unconfirmed'))
                console.history_store.set_handling(console.call_record_id, 'in_progress', 0)
                say("お名前の訂正を伺います", "assistant")
                say("鈴木です")
                propose("live-name-correction", "name", "set", "鈴木", 4, "鈴木です")
                edited = wait_output("live-name-correction")
                self.assertEqual((edited["status"], edited["history_save"], edited["reception_complete"]),
                                 ("applied", "saved", False))
                current = console.history_store.read()[0]
                self.assertEqual((current['fields']['name']['state'], current['fields']['name']['value'], current['handling']['status']),
                                 ('pending', '鈴木', 'in_progress'))
                self.assertNotIn('name', current.get('confirmations', {}))
                with self.assertRaises(ValueError):
                    console.history_store.save(active[0])
                self.assertEqual(console.history_store.read()[0], current)
                say("お名前は鈴木でよろしいですか", "assistant")
                say("はい、鈴木です")
                propose("live-name-reconfirm", "name", "confirm", "鈴木", 5, "はい、鈴木です")
                reconfirmed = wait_output("live-name-reconfirm")
                self.assertEqual((reconfirmed["history_save"], reconfirmed["reception_complete"]), ("saved", True))
                self.assertEqual(console.history_store.read()[0]['confirmations']['name']['answer'], 'はい、鈴木です')
                complete("live-history")
                lab.wait_for(lambda: continuations() == 8, 2, "missing saved-intake continuation")
                stopped.set()
            if stage == "finished" and console.summary: summary.update(console.summary)
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "15"], observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            self.assertEqual(result["reception_fields"]["name"], "確認済み: 鈴木")
            self.assertEqual(result["reception_fields"]["purpose"], "確認済み: 通訳の相談")
            self.assertEqual(result["reception_fields"]["callback"], "確認済み: 09012345678")
            self.assertEqual(len(history_stores[0].read()), 1)
            self.assertNotEqual(history_stores[0].read()[0]['end_reason'], 'reception-active')
            self.assertEqual(history_stores[0].read()[0]['handling']['status'], 'in_progress')
            self.assertEqual(summary["ai_finalization"], "closed")
            receipt = next(item for item in summary["reception_audit"] if item["tool_call_id"] == "number-reading-raw")
            self.assertIn("れいきゅう", receipt["evidence"])
            self.assertIn("れいきゅう", receipt["value"])
        finally:
            if manager: manager.close()
            caller.close()
        self.check_no_response_over_websocket()
        # Keep the shared-recap regressions under the registered public entry
        # point, with a fresh history rather than this test's earlier receipt.
        from reception_history import ReceptionHistory
        previous = self.history_directory
        with tempfile.TemporaryDirectory(prefix='recap-regression-', dir=lab.PRIVATE / 'runs') as root:
            self.history_directory = Path(root) / 'application-private'
            try:
                with patch.object(ReceptionHistory, 'DEFAULT_DIRECTORY', self.history_directory):
                    self.test_reception_trial17_recap_evidence_and_saved_history_over_websocket()
            finally:
                self.history_directory = previous

    def check_no_response_over_websocket(self):
        """Real Local/Rust and Live-wire WS; no provider or microphone."""
        # The setup projection used by the real public runner must not relabel
        # either outcome as "other" or lose an unconfirmed announcement.
        import api_setup
        from websockets.sync.client import connect
        for reason in ('reception-complete', 'no-response'):
            setup = SimpleNamespace(lock=threading.RLock(), current=None, phase='running', observer=None,
                                    stop_event=threading.Event(), history_store=None)
            opts = SimpleNamespace(incoming_managed_audio=False, incoming_reception_audit=False)
            result = {'reason': reason, 'finalization': 'closed', 'channel_end_confirmed': True,
                      'owned_pbx_stopped': True, 'no_response': {'state': 'finish', 'prompt': 'sent', 'ending': 'unconfirmed'}}
            with patch.object(api_setup.live_trial, 'run', return_value=result):
                api_setup.TrialSetup._run(setup, opts, SimpleNamespace(clear=lambda: None), None)
            self.assertEqual(setup.result['reason'], reason)
            self.assertEqual(setup.result['no_response']['ending'], 'unconfirmed')
        for case in ('sent', 'unsent', 'ending-unsent', 'resume', 'handoff', 'cancel'):
            with self.subTest(no_response=case):
                caller, server = AudioCaller(silent=True), app.LoopbackLiveServer()
                browser_port = lab.reserve_port(socket.SOCK_STREAM)
                origin = f'http://127.0.0.1:{browser_port}'
                manager, human, exercised, commands = None, None, False, []
                stop = threading.Event()
                original = server.engine.send
                def capture(message):
                    event = json.loads(message)
                    if event['type'] == 'session.commentary.append' and event.get('event_id', '').startswith('no_response_'):
                        commands.append(event)
                    original(message)
                server.engine.send = capture
                def connector():
                    return app.OpenAILiveAdapter.connect_local(f'ws://127.0.0.1:{server.port}/v1/live/sessions')
                def observe(stage, console):
                    nonlocal manager, human, exercised
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                        manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                                       Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
                    if not (console.call and not exercised and console.call['ai'].input_sent > 3):
                        return
                    exercised = True
                    peer = console.call['ai']
                    server.engine.stop.set()
                    server.engine.thread.join(timeout=1)
                    def say(text):
                        server.engine.emit({'type': 'session.output_transcript.delta', 'delta': text, 'start_ms': 1, 'end_ms': 2})
                    def audio():
                        before = peer.output_to_bridge_bytes
                        server.engine.emit({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\x80' * 320).decode()})
                        lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 3, 'no-response audio not forwarded')
                    def public_control(action=None):
                        with connect(f'ws://127.0.0.1:{browser_port}/control', origin=origin, proxy=None,
                                     open_timeout=3, close_timeout=1) as ws:
                            status = json.loads(ws.recv(timeout=3))
                            if action is None:
                                return status
                            ws.send(json.dumps({'action': action, **status['binding']}))
                            while True:
                                reply = json.loads(ws.recv(timeout=5))
                                if reply.get('type') == 'result':
                                    return reply
                    if case == 'resume':
                        server.engine.emit({'type': 'session.delegation.created', 'delegation': {'id': 'waiting', 'target': 'responses'}})
                        server.engine.emit({'type': 'response.event', 'delegation_id': 'waiting',
                                            'event': {'type': 'response.created', 'response': {'id': 'waiting-r'}}})
                        lab.wait_for(lambda: peer.ai.delegations.get('waiting', {}).get('response') == 'waiting-r',
                                     3, 'backend processing was not observed')
                    say('はい、お電話ありがとうございます。試験用AI受付です。ご用件をお伺いします。どうぞ。'); audio()
                    if case == 'resume':
                        time.sleep(1.8)
                        self.assertFalse(commands, 'backend processing was interrupted')
                        server.engine.emit({'type': 'response.event', 'delegation_id': 'waiting',
                                            'event': {'type': 'response.completed', 'response': {'id': 'waiting-r', 'output': []}}})
                    lab.wait_for(lambda: len(commands) == 1, 5, 'one reachability prompt not requested')
                    self.assertEqual(console.no_response['prompt'], 'requested')
                    self.assertEqual(public_control()['no_response']['prompt'], 'requested')
                    if case == 'resume':
                        self.assertEqual(peer.completion_observation()['live_input_voiced_frames'], 0)
                        caller.silent = False
                        lab.wait_for(lambda: peer.completion_observation()['live_input_voiced_frames'] > 0, 5,
                                     'speech-like caller PCM did not reach the Live send boundary')
                        caller.silent = True
                        server.engine.emit({'type': 'session.input_transcript.delta', 'delta': '少しお待ちください', 'start_ms': 3, 'end_ms': 4})
                        lab.wait_for(lambda: console.no_response['state'] == 'question', 3, 'caller response did not resume intake')
                        time.sleep(0.8)
                        self.assertIsNotNone(console.call)
                        self.assertEqual(len(commands), 1)
                        stop.set()
                    elif case == 'handoff':
                        lab.wait_for(lambda: console.state == 'mock-ai', 5, 'AI route did not become handoff-ready')
                        human = SyntheticHuman(console.human)
                        def handoff():
                            return public_control('handoff')['ok']
                        lab.wait_for(handoff, 3, 'handoff control remained busy')
                        self.assertEqual(console.state, 'human')
                        self.assertFalse(peer.active)
                        time.sleep(2)
                        self.assertEqual(console.state, 'human')
                        self.assertIsNotNone(console.call)
                        self.assertEqual(len(commands), 1)
                        self.assertTrue(public_control('hangup')['ok'])
                    elif case == 'cancel':
                        self.assertTrue(public_control('stop')['ok'])
                    elif case == 'unsent':
                        # Audio for an earlier utterance must not prove the later text was sent.
                        say('少々お待ちください'); audio()
                        say('もしもし、お聞こえでしょうか')
                        lab.wait_for(lambda: console.ending is not None, 5, 'unconfirmed prompt did not terminate')
                        self.assertEqual(console.no_response['prompt'], 'unconfirmed')
                        self.assertEqual(len(commands), 1)
                    else:
                        say('もしもし、お聞こえでしょうか'); audio()
                        lab.wait_for(lambda: len(commands) == 2, 5, 'ending announcement was not requested')
                        self.assertEqual(console.no_response['prompt'], 'sent')
                        say('応答を確認できないため失礼します')
                        if case == 'sent': audio()
                        lab.wait_for(lambda: console.ending is not None, 5, 'no-response target end missing')
                        self.assertEqual(console.no_response['ending'], 'sent' if case == 'sent' else 'unconfirmed')
                try:
                    with patch.object(trial, 'NO_RESPONSE_IDLE_SECONDS', 0.4), patch.object(trial, 'NO_RESPONSE_SEND_SECONDS', 1.8):
                        result = trial.run(trial.parser().parse_args(['--accept', '--wait-seconds', '5', '--max-elapsed', '20',
                                                                    '--browser-port', str(browser_port)]),
                                           observer=observe, stop_event=stop, adapter_factory=connector,
                                           connector_kind='injected-test', backend_model='fixture',
                                           browser_server_factory=app.run_authorized_incoming_server)
                    self.assertTrue(exercised)
                    if case in {'sent', 'unsent', 'ending-unsent'}:
                        self.assertEqual(result['reason'], 'no-response')
                        self.assertEqual(result['end_reason'], 'no-response')
                        self.assertTrue(result['channel_end_confirmed'])
                        self.assertEqual(result['reception_fields'], {'name': '未取得', 'purpose': '未取得', 'callback': '未取得'})
                        self.assertEqual(result['no_response']['prompt'], 'unconfirmed' if case == 'unsent' else 'sent')
                    elif case == 'resume':
                        self.assertEqual(result['reason'], 'interrupted')
                    elif case == 'cancel':
                        self.assertEqual(result['reason'], 'test-stop')
                    else:
                        self.assertNotEqual(result['reason'], 'no-response')
                finally:
                    if manager: manager.close()
                    if human: human.close()
                    caller.close()
                    server.close()

    def test_reception_trial17_recap_evidence_and_saved_history_over_websocket(self):
        """The retained trial-17 words, through the real incoming/Rust path."""
        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands, stores = [], []
        def observe(stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if not (console.call and not exercised and console.call["ai"].input_sent > 3):
                return
            exercised = True
            peer = console.call["ai"]
            lab.wait_for(lambda: console.media()["greeting_done"] == "true", 5, "fixture greeting did not finish")
            engine, original = peer.server.engine, peer.server.engine.send
            engine.stop.set(); engine.thread.join(timeout=1)
            def capture(message):
                commands.append(json.loads(message)); original(message)
            engine.send = capture
            def emit(event): engine.emit(event)
            def response(event): emit({"type": "response.event", "delegation_id": "trial17", "event": event})
            def say(text, speaker="caller"):
                before = peer.output_to_bridge_bytes
                emit({"type": "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta",
                      "delta": text, "start_ms": 1, "end_ms": 2})
                if speaker == "assistant":
                    emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 160).decode()})
                    lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "question audio not forwarded")
                    time.sleep(0.12)
            def say_chunks(chunks, speaker="caller"):
                before = peer.output_to_bridge_bytes
                received = peer.ai.transcript_count
                for index, chunk in enumerate(chunks):
                    emit({"type": "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta",
                          "delta": chunk, "start_ms": 1, "end_ms": 2})
                    if index % 8 == 7:
                        lab.wait_for(lambda: peer.ai.transcript_count >= received + index + 1, 4, "fragment stream stalled")
                if speaker == "assistant":
                    emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 160).decode()})
                    lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "question audio not forwarded")
                    time.sleep(0.12)
            def propose(tool, field, operation, value, revision, evidence, question=""):
                args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=question)
                response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": tool,
                         "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})
                def found():
                    return next((json.loads(c["item"]["output"]) for c in commands
                                 if c.get("item", {}).get("call_id") == tool), None)
                lab.wait_for(lambda: found() is not None, 5, f"missing output {tool}")
                return found()

            emit({"type": "session.delegation.created", "delegation": {"id": "trial17", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "r"}})
            opening = ("はい、えー展示会の機材搬入について相談したくて電話しました、架空なんですが、名前は架空で青木です。"
                       "折り返し先は架空ですが、零、九、零、五、六、七、八、一、二、三、四です、急ぎではありません")
            opening_parts = ['はい', '、え', 'ー展示', '会', 'の', '機', '材', '搬', '入', 'について', '相談', 'した', 'く', 'て',
                             '電話', 'しました', '、架', '空', 'なん', 'ですが', '、名前は', '架空', 'で', '青', '木', 'です',
                             '。折り', '返', 'し', '先', 'は', '架', '空', 'ですが', '、零', '、九', '、零', '、五', '、六',
                             '、七', '、八', '、一', '、二', '、三', '、四', 'です', '、急ぎ', 'では', 'ありません']
            self.assertEqual(''.join(opening_parts), opening)
            say_chunks(opening_parts)
            self.assertEqual(propose("name", "name", "set", "青木", 0, "架空で青木です")["status"], "applied")
            self.assertEqual(propose("purpose", "purpose", "set", "展示会の機材搬入について相談", 0,
                                     "展示会の機材搬入について相談")["status"], "applied")
            self.assertEqual(propose("urgency", "purpose", "append", "急ぎではありません", 1,
                                     "急ぎではありません")["status"], "applied")
            number = "零、九、零、五、六、七、八、一、二、三、四"
            self.assertEqual(propose("number", "callback", "set", "09056781234", 0, number)["status"], "applied")
            name_question = "青木様、お名前は『青木』でよろしいでしょうか?"
            name_parts = ['青木', '様', '、お', '名前', 'は', '『', '青', '木', '』で', 'よ', 'ろしい', 'でしょう', 'か', '?']
            name_answer_parts = ['はい', '、架空', 'の', '青', '木', 'で', '大丈夫', 'です']
            self.assertEqual(''.join(name_parts), name_question)
            say_chunks(name_parts, "assistant"); say_chunks(name_answer_parts)
            self.assertEqual(propose("name-confirm", "name", "confirm", "青木", 1,
                                     "はい、架空の青木で大丈夫です", name_question)["status"], "applied")
            recap = ("ありがとうございます。ご用件は、展示会の機材搬入についてのご相談、折り返し先は零、九、零、五、六、七、八、一、二、三、四、"
                     "急ぎではないということですね。承りました。必要事項としてその内容を控えます。")
            recap_parts = ['ありがとうございます', '。', 'ご', '用', '件', 'は', '、', '展示', '会', 'の', '機', '材', '搬', '入',
                           'について', 'の', 'ご', '相談', '、', '折', 'り', '返し', '先', 'は', '零', '、', '九', '、', '零', '、',
                           '五', '、', '六', '、', '七', '、', '八', '、一', '、二', '、三', '、', '四', '、', '急', 'ぎ', 'では',
                           'ない', 'という', 'こと', 'ですね', '。', '承', 'りました', '。', '必要', '事項', 'として', 'その', '内容',
                           'を', '控', 'え', 'ます', '。']
            self.assertEqual(''.join(recap_parts), recap)
            purpose = "展示会の機材搬入について相談、急ぎではありません"
            say(recap, "assistant"); say("はい、ただ番号は違います")
            self.assertEqual(propose("correction-not-confirm", "callback", "confirm", "09056781234", 1,
                                     "はい、ただ番号は違います", recap)["result"], "error:confirmation-evidence")
            other = "展示会の機材搬入についてのご相談ですね。番号は09056781234でよろしいですか"
            say(other, "assistant"); say("はい、そうです")
            self.assertEqual(propose("other-not-confirm", "purpose", "confirm", purpose, 2,
                                     "はい、そうです", other)["result"], "error:confirmation-evidence")
            uncertain_number = ("ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234かもしれない、"
                                "急ぎではないということですね。")
            say(uncertain_number, "assistant"); say("ええ")
            self.assertEqual(propose("uncertain-number-not-confirm", "callback", "confirm", "09056781234", 1,
                                     "ええ", uncertain_number)["result"], "error:confirmation-evidence")
            uncertain_urgency = ("ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、"
                                 "急ぎではないとは言えないということですね。")
            say(uncertain_urgency, "assistant"); say("その通りです")
            self.assertEqual(propose("uncertain-urgency-not-confirm", "purpose", "confirm", purpose, 2,
                                     "その通りです", uncertain_urgency)["result"], "error:confirmation-evidence")
            later_combined = recap + "お名前は青木でよろしいですか"
            say(later_combined, "assistant"); say("はい、合っています")
            self.assertEqual(propose("later-question-not-confirm", "callback", "confirm", "09056781234", 1,
                                     "はい、合っています", recap)["result"], "error:confirmation-evidence")
            with peer.lock:
                last_audio = next(event[1] for event in reversed(peer.output_timeline) if event[0] == 'audio')
                answer_sequence = next(event[1] for event in reversed(peer.output_timeline) if event[0] == 'caller')
            hx = lambda text: text.encode().hex()
            direct = (f"RQUESTION {console.reception_identity} {hx('direct-later-question')} callback 1 "
                      f"{last_audio} {last_audio} {answer_sequence} {hx(later_combined)}")
            self.assertEqual(lab.send_control(console.call['control_port'], direct), 'error:confirmation-evidence')
            # A comma is not the end of a predicate. A yes to a negated or
            # corrected recap does not affirm the old candidate or supplement.
            contrary_recaps = (
                ('number-negated', 'callback', '09056781234', 1,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、ではありません、急ぎではないということですね。'),
                ('number-corrected', 'callback', '09056781234', 1,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、ではなく09056789999、急ぎではないということですね。'),
                ('purpose-corrected', 'purpose', purpose, 2,
                 'ご用件は、展示会の機材搬入についてのご相談、ではなく予約の相談、折り返し先は09056781234、急ぎではないということですね。'),
                ('supplement-negated', 'purpose', purpose, 2,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、急ぎではない、とは言っていないということですね。'),
                ('number-rejected-clause', 'callback', '09056781234', 1,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、これは誤りで、急ぎではないということですね。'),
                ('supplement-rejected-clause', 'purpose', purpose, 2,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、急ぎではない、これは誤りだということですね。'),
                ('number-retracted-full', 'callback', '09056781234', 1,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、急ぎではないということですね。訂正します。折り返し先はまだ不明です。'),
                ('number-retracted-partial', 'callback', '09056781234', 1,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、急ぎではないということですね。訂正します。折り返し先はまだ不明です。'),
                ('supplement-retracted-full', 'purpose', purpose, 2,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、急ぎではないという内容ですね。訂正します。急ぎかどうかはまだ不明です。'),
                ('supplement-retracted-partial', 'purpose', purpose, 2,
                 'ご用件は、展示会の機材搬入についてのご相談、折り返し先は09056781234、急ぎではないという内容ですね。訂正します。急ぎかどうかはまだ不明です。'),
                ('direct-number-retracted-full', 'callback', '09056781234', 1,
                 '番号は09056781234でよろしいですか。訂正します。今の番号は未確認です。'),
                ('direct-number-retracted-partial', 'callback', '09056781234', 1,
                 '番号は09056781234でよろしいですか。訂正します。今の番号は未確認です。'),
                ('supplement-outside-positive-question', 'purpose', purpose, 2,
                 '急ぎではありません、とは伺っていません。ご用件は展示会の機材搬入について相談でよろしいですか。'),
                ('purpose-negated-before-supplement-question', 'purpose', purpose, 2,
                 'ご用件は展示会の機材搬入について相談ではなく予約の相談で、急ぎではありませんということでよろしいですか。'),
                ('number-longer-ascii', 'callback', '09056781234', 1,
                 '番号は909056781234でよろしいですか。'),
                ('number-longer-kana', 'callback', '09056781234', 1,
                 '番号はキュウ09056781234でよろしいですか。'),
                ('number-longer-fullwidth', 'callback', '09056781234', 1,
                 '番号は９09056781234でよろしいですか。'),
                ('number-alternative-before-candidate', 'callback', '09056781234', 1,
                 '番号は09056781235か09056781234でよろしいですか。'),
                ('number-disjunction-before-candidate', 'callback', '09056781234', 1,
                 '番号は09056781235、または09056781234でよろしいですか。'),
            )
            for index, (tool, field, value, revision, contrary) in enumerate(contrary_recaps, 1):
                with self.subTest(recap=tool):
                    # Distinct literal evidence avoids the independent repeated-
                    # quote ambiguity guard while keeping the same affirmation.
                    affirmative = 'はい、合っています' + '。' * index + 'お願いします'
                    say(contrary, 'assistant'); say(affirmative)
                    # A backend quote must not hide the rest of the actual
                    # assistant turn, including a later withdrawal of the recap.
                    quoted_question = contrary.split('。訂正します。', 1)[0] + '。' if tool.endswith('-partial') else contrary
                    rejected = propose(tool, field, 'confirm', value, revision, affirmative, quoted_question)
                    self.assertEqual((rejected['status'], rejected.get('result')),
                                     ('rejected', 'error:confirmation-evidence'))
                    self.assertEqual(rejected['fields'][field], '確認待ち: ' + value)
                    self.assertFalse(rejected.get('reception_complete', False))
                    self.assertEqual(console.history_save, 'not-attempted')
                    self.assertEqual(console.history_store.read(), [])
                    self.assertEqual(console.reception_closing, 'idle')
                    self.assertIsNone(console.reception_finish_request)
            console.backend_model = None
            self.assertEqual(peer.ai.delegation_mode, 'responses')
            # Confirmation reminders are sent at most once per 4 s; let the
            # window opened by the contrary recaps above pass first.
            time.sleep(4.1)
            reminders = sum(c.get("event_id", "").startswith("reception_reminder_") for c in commands)
            answer = "はい、架空の内容で問題ありません、それでお願いします"
            answer_parts = ['はい', '、架', '空', 'の', '内容で', '問題', 'ありません', '、それ', 'で', 'お願いします']
            self.assertEqual(''.join(answer_parts), answer)
            say_chunks(recap_parts, "assistant"); say_chunks(answer_parts)
            lab.wait_for(lambda: sum(c.get("event_id", "").startswith("reception_reminder_") for c in commands) > reminders,
                         2, "statement recap did not remind backend")
            self.assertEqual(propose("purpose-confirm", "purpose", "confirm", purpose, 2, answer, recap)["status"], "applied")
            final = propose("number-confirm", "callback", "confirm", "09056781234", 1, answer, recap)
            self.assertEqual((final["status"], final["history_save"], final["reception_complete"]), ("applied", "saved", True))
            received = peer.ai.transcript_count
            say("今回は無事記録上では、受付が自然に終えられてるね。")
            lab.wait_for(lambda: peer.ai.transcript_count > received, 3, "later commentary not retained")
            record = console.history_store.read()[0]
            self.assertEqual(record["fields"]["purpose"]["value"], purpose)
            self.assertEqual((record['end_reason'], record['end_status']), ('reception-active', 'unconfirmed'))
            for field in ("name", "purpose", "callback"):
                self.assertEqual(record["fields"][field]["state"], "confirmed")
                evidence = record["confirmations"][field]
                self.assertEqual(evidence["revision"], record["fields"][field]["revision"])
                self.assertTrue(evidence["question_spans"] and evidence["answer_spans"])
            self.assertEqual(record["confirmations"]["callback"]["answer"], answer)
            self.assertEqual(len(record["confirmations"]["callback"]["question_spans"]), len(recap_parts))
            self.assertEqual(len(record["confirmations"]["callback"]["answer_spans"]), len(answer_parts))
            self.assertEqual(len(record["confirmations"]["name"]["answer_spans"]), len(name_answer_parts))
            from api_setup import reception_audit_metadata
            audit = reception_audit_metadata({'reception_audit': list(peer.ai.reception_audit)})
            self.assertTrue(any(item['field'] == 'purpose' and item['operation'] == 'append' for item in audit))
            self.assertNotIn("感想", record["fields"]["purpose"]["value"])
            self.assertEqual(record.get("handling", {"status": "unhandled"})["status"], "unhandled")
            stores.append(console.history_store)
            response({"type": "response.completed", "response": {"id": "r", "output": []}})
            stopped.set()
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "20"], observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            self.assertEqual(stores[0].read()[0]["confirmations"]["callback"]["answer"],
                             "はい、架空の内容で問題ありません、それでお願いします")
        finally:
            if manager: manager.close()
            caller.close()

    def test_reception_trial18_literal_evidence_and_confirmation_over_websocket(self):
        """Trial-18 fragments and explicit synthetic retries through the public path."""
        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands, stores = [], []
        def observe(stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if not (console.call and not exercised and console.call["ai"].input_sent > 3):
                return
            exercised = True
            peer = console.call["ai"]
            lab.wait_for(lambda: console.media()["greeting_done"] == "true", 5, "fixture greeting did not finish")
            engine, original = peer.server.engine, peer.server.engine.send
            engine.stop.set(); engine.thread.join(timeout=1)
            def capture(message):
                commands.append(json.loads(message)); original(message)
            engine.send = capture
            def emit(event): engine.emit(event)
            def response(event): emit({"type": "response.event", "delegation_id": "trial18", "event": event})
            def say_chunks(chunks, speaker="caller"):
                received, before = peer.ai.transcript_count, peer.output_to_bridge_bytes
                for index, chunk in enumerate(chunks):
                    emit({"type": "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta",
                          "delta": chunk, "start_ms": 1, "end_ms": 2})
                    if index % 8 == 7:
                        lab.wait_for(lambda: peer.ai.transcript_count >= received + index + 1, 4, "fragment stream stalled")
                lab.wait_for(lambda: peer.ai.transcript_count >= received + len(chunks), 4, "fragment stream incomplete")
                if speaker == "assistant":
                    emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 160).decode()})
                    lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "question audio not forwarded")
                    time.sleep(0.12)
            def say(text, speaker="caller"): say_chunks([text], speaker)
            def propose(tool, field, operation, value, revision, evidence, question=""):
                args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=question)
                response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": tool,
                         "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})
                def found():
                    return next((json.loads(c["item"]["output"]) for c in commands
                                 if c.get("item", {}).get("call_id") == tool), None)
                lab.wait_for(lambda: found() is not None, 5, f"missing output {tool}")
                return found()

            emit({"type": "session.delegation.created", "delegation": {"id": "trial18", "target": "responses"}})
            response({"type": "response.created", "response": {"id": "r"}})
            # Actual arrival boundaries from trial 18, not an invented single delta.
            opening = ['はい', '、え', '、架空', 'なん', 'ですが', '、オンライン', '講', '座', 'の字', '幕', 'チェック', 'を',
                       'お願い', 'したく', 'て', '、名前', 'は', '架空', 'の', '佐藤', 'です', '。折', 'り', '返し', 'は',
                       '架', '空', 'ですが', '、ゼ', 'ロ', 'ハチ', 'ゼ', 'ロ', '、イチ', 'ニー', '、サ', 'ン', 'ヨン',
                       '、ゴ', 'ーロ', 'ク、ナ', 'ナハ', 'チ', 'で', '、急', 'ぎでは', 'ありません', '。予', '算',
                       'は少', 'な', 'め', 'で', '、来', '週', 'あ', 'たりに', '相談', 'したい', 'です']
            say_chunks(opening)
            self.assertEqual(propose('name', 'name', 'set', '佐藤', 0, '架空の佐藤です')['status'], 'applied')
            quoted = 'オンライン講座の字幕チェックをお願いしたくて'
            # The original audit retained counts, not the proposal text; this
            # deliberately labelled retry reproduces the observed mismatch type.
            rejected = propose('paraphrased-append', 'purpose', 'append', 'オンライン講座の字幕チェックを依頼', 0, quoted)
            self.assertEqual((rejected['status'], rejected['result'], rejected['fields']['purpose']),
                             ('rejected', 'error:evidence', '未取得'))
            self.assertIn('文字どおり', rejected['reason'])
            self.assertIn('まずset', rejected['reason'])
            self.assertEqual(len(rejected['candidates'][0]), 10)
            missing = propose('literal-append-before-set', 'purpose', 'append', 'オンライン講座の字幕チェック', 0, quoted)
            self.assertEqual((missing['result'], missing['fields']['purpose']), ('error:not-pending', '未取得'))
            self.assertIn('まずset', missing['reason'])
            self.assertEqual(propose('purpose', 'purpose', 'set', 'オンライン講座の字幕チェック', 0, quoted)['status'], 'applied')
            for tool, value, revision in [('urgency', '急ぎではありません', 1), ('budget', '予算は少なめ', 2),
                                          ('date', '来週あたりに相談したい', 3)]:
                self.assertEqual(propose(tool, 'purpose', 'append', value, revision, value)['status'], 'applied')
            number_quote = 'ゼロハチゼロ、イチニー、サンヨン、ゴーロク、ナナハチ'
            self.assertEqual(propose('callback', 'callback', 'set', '08012345678', 0, number_quote)['status'], 'applied')
            purpose = 'オンライン講座の字幕チェック、急ぎではありません、予算は少なめ、来週あたりに相談したい'
            question = 'オンライン講座の字幕チェックですね。急ぎではなく、予算は少なめ、来週あたりにご相談希望という内容で、間違いありませんか?'
            question_parts = ['オンライン', '講', '座', 'の', '字幕', 'チェック', 'ですね', '。', '急', 'ぎ', 'では', 'なく', '、',
                              '予', '算', 'は', '少', 'な', 'め', '、', '来', '週', 'あ', 'たり', 'に', 'ご', '相談', '希望',
                              'という', '内容', 'で', '、', '間', '違', 'いありません', 'か', '?']
            self.assertEqual(''.join(question_parts), question)
            say(question, 'assistant'); say('はいその内容で大丈夫です。ただ予算は違います')
            negative = propose('purpose-correction', 'purpose', 'confirm', purpose, 4,
                               'はいその内容で大丈夫です。ただ予算は違います', question)
            self.assertEqual((negative['result'], negative['fields']['purpose']), ('error:confirmation-evidence', '確認待ち: ' + purpose))
            contrary = 'オンライン講座の字幕チェックですね。急ぎではなく、予算は少なめ、とは言っていません、来週あたりにご相談希望という内容で、間違いありませんか?'
            say(contrary, 'assistant'); say('その通りです')
            self.assertEqual(propose('purpose-negated-recap', 'purpose', 'confirm', purpose, 4,
                                     'その通りです', contrary)['result'], 'error:confirmation-evidence')
            answer = 'はいその内容で大丈夫です。架空の依頼として控えてもらえればOKです'
            answer_parts = ['はい', 'その', '内容で', '大', '丈夫', 'です', '。架空', 'の', '依頼', 'として', '控', 'えて', 'もら', 'えれば', 'OK', 'です']
            self.assertEqual(''.join(answer_parts), answer)
            say_chunks(question_parts, 'assistant'); say_chunks(answer_parts)
            accepted = propose('purpose-confirm', 'purpose', 'confirm', purpose, 4, answer, question)
            self.assertEqual((accepted['status'], accepted['fields']['purpose']), ('applied', '確認済み: ' + purpose))
            name_question = ('ありがとうございます。オンライン講座の字幕チェックについて、急ぎではなく、予算は少なめ、'
                             '来週頃に相談希望と伺いました。お名前は、佐藤様でよろしいでしょうか?')
            name_question_parts = ['ありがとうございます', '。', 'オンライン', '講', '座', 'の', '字幕', 'チェック', 'について', '、',
                                   '急', 'ぎ', 'では', 'なく', '、', '予', '算', 'は少', 'なめ', '、', '来', '週', '頃', 'に', '相談',
                                   '希望', 'と', '伺', 'いました', '。', 'お', '名前', 'は', '、', '佐', '藤', '様', 'でよ', 'ろしい',
                                   'でしょう', 'か', '?']
            self.assertEqual(''.join(name_question_parts), name_question)
            say(name_question, 'assistant'); say('はい、架空の佐藤で大丈夫ですが、名前は違います')
            self.assertEqual(propose('name-correction', 'name', 'confirm', '佐藤', 1,
                                     'はい、架空の佐藤で大丈夫ですが、名前は違います', name_question)['result'],
                             'error:confirmation-evidence')
            name_answer = 'はい、架空の佐藤で大丈夫です。お願いします。折り返しも架空の番号で構いません。急ぎではないです'
            name_parts = ['はい', '、架', '空の', '佐', '藤で', '大', '丈夫', 'です', '。お願いします', '。折り', '返', 'しも',
                          '架空', 'の', '番号', 'で', '構い', 'ません', '。急', 'ぎ', 'では', 'ない', 'です']
            self.assertEqual(''.join(name_parts), name_answer)
            say_chunks(name_question_parts, 'assistant'); say_chunks(name_parts)
            self.assertEqual(propose('name-confirm', 'name', 'confirm', '佐藤', 1, name_answer, name_question)['status'], 'applied')
            # Trial 18 did not confirm this number; this last turn is synthetic.
            callback_question, callback_answer = '番号は08012345678でよろしいですか', 'はい、08012345678です'
            say(callback_question, 'assistant'); say(callback_answer)
            final = propose('callback-confirm-synthetic', 'callback', 'confirm', '08012345678', 1, callback_answer, callback_question)
            self.assertEqual((final['status'], final['history_save'], final['reception_complete']), ('applied', 'saved', True))
            say('今回は受付の確認についての感想です')
            record = console.history_store.read()[0]
            self.assertEqual(record['fields']['purpose']['value'], purpose)
            self.assertNotIn('感想', record['fields']['purpose']['value'])
            self.assertEqual(record['confirmations']['purpose']['answer'], answer)
            self.assertEqual(record['confirmations']['name']['answer'], name_answer)
            self.assertEqual(len(record['confirmations']['purpose']['question_spans']), len(question_parts))
            self.assertEqual(len(record['confirmations']['purpose']['answer_spans']), len(answer_parts))
            self.assertEqual(len(record['confirmations']['name']['question_spans']), len(name_question_parts))
            self.assertEqual(len(record['confirmations']['name']['answer_spans']), len(name_parts))
            for field in ('name', 'purpose', 'callback'):
                self.assertEqual(record['fields'][field]['state'], 'confirmed')
                self.assertEqual(record['confirmations'][field]['revision'], record['fields'][field]['revision'])
                self.assertTrue(record['confirmations'][field]['question_spans'] and record['confirmations'][field]['answer_spans'])
            stores.append(console.history_store)
            response({"type": "response.completed", "response": {"id": "r", "output": []}})
            stopped.set()
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "20"], observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            self.assertEqual(stores[0].read()[0]['confirmations']['purpose']['answer'],
                             'はいその内容で大丈夫です。架空の依頼として控えてもらえればOKです')
        finally:
            if manager: manager.close()
            caller.close()

        self._reception_trial20_recorded_number_and_ambiguous_confirmation()
        self.test_reception_trial21_recorded_confirmation_and_refusals_over_websocket()

    def test_reception_trial22_recorded_refusal_and_name_over_websocket(self):
        """Retained trial-22 text, with synthetic proposals and local audio only."""
        question_parts = ['ご相談', '内容', 'は、', '会', '計', 'ソフト', 'の', '設定', 'について',
                          'との', 'こと', 'ですね', '。', '確認', 'ですが', '、お', '名前', 'は',
                          '高', '橋', '様', 'でよ', 'ろ', 'しい', 'でしょう', 'か', '。']
        answer_parts = ['はい', '架空の', '高', '橋', 'で', '大', '丈夫', 'です', '。急ぎ', 'では', 'なく',
                        '、再', '来', '週', 'くら', 'い', '希望', 'で', '、予', '算', 'は', '小', 'さ', 'め',
                        '、折', 'り', '返', 'しは', '今', 'の', '架', '空の', '番号', 'として', '扱', 'って',
                        'も', 'ら', 'えれば', '十分', 'です', '。実', '際の', '連', '絡', '先は', 'ありません']
        refusal_parts = ['はい', '、それ', 'で', '大丈夫', 'です', '。架空', 'の', '高', '橋', 'として',
                         '、会', '計', 'ソ', 'フト', 'の', '相談を', '控', 'えて', 'も', 'らえ', 'れば',
                         'OK', 'です', '。折', 'り', '返', 'しは', 'なしで', '構', 'い', 'ません']
        question = 'お名前は高橋様でよろしいでしょうか。'
        number = '折り返しは架空のゼロハチ、ゼロ、ニーニーニーニー、イチイチイチイチ'
        for enabled, name_quote, refusal_quote in (
                (True, '架空の高橋で大丈夫です', '折り返しはなしで構いません'),
                (False, '高橋で大丈夫です', '折り返しはなし'),
                (True, 'はい', 'なしで構いません'),
                (False, '高橋で大丈夫です', ''.join(refusal_parts))):
            with self.subTest(captured_audit=enabled, refusal_quote=refusal_quote):
                caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
                commands, stores, finished_rows = [], [], []

                def observe(stage, console):
                    nonlocal manager, exercised
                    if stage == 'finished' and console.summary:
                        finished_rows.extend(console.summary['reception_diagnostics'])
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                        manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                                       Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
                    if not (console.call and not exercised and console.call['ai'].input_sent > 3):
                        return
                    exercised = True
                    peer = console.call['ai']
                    stores.append((console.history_store, console.call_record_id))
                    console.reception_audit_enabled = not enabled  # The call captured the previous mode.
                    lab.wait_for(lambda: console.media()['greeting_done'] == 'true', 5, 'fixture greeting did not finish')
                    engine, original = peer.server.engine, peer.server.engine.send
                    engine.stop.set(); engine.thread.join(timeout=1)
                    def capture(message):
                        commands.append(json.loads(message)); original(message)
                    engine.send = capture
                    def emit(event): engine.emit(event)
                    def response(event): emit({'type': 'response.event', 'delegation_id': 'trial22-replay', 'event': event})
                    def say_chunks(chunks, speaker='caller', sound=True):
                        received, before = peer.ai.transcript_count, peer.output_to_bridge_bytes
                        for index, chunk in enumerate(chunks):
                            emit({'type': 'session.input_transcript.delta' if speaker == 'caller' else 'session.output_transcript.delta',
                                  'delta': chunk, 'start_ms': 1, 'end_ms': 2})
                            if index % 8 == 7:
                                lab.wait_for(lambda: peer.ai.transcript_count >= received + index + 1, 4, 'fragment stream stalled')
                        lab.wait_for(lambda: peer.ai.transcript_count >= received + len(chunks), 4, 'fragment stream incomplete')
                        if speaker == 'assistant' and sound:
                            emit({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\x80' * 160).decode()})
                            lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, 'local output not forwarded')
                            time.sleep(.12)
                    def say(text, speaker='caller', sound=True): say_chunks([text], speaker, sound)
                    def propose(tool, field, operation, value, revision, evidence, asked=''):
                        args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=asked)
                        response({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': tool,
                                  'name': 'propose_reception_update', 'arguments': json.dumps(args, ensure_ascii=False)}})
                        def found():
                            return next((json.loads(c['item']['output']) for c in commands
                                         if c.get('item', {}).get('call_id') == tool), None)
                        lab.wait_for(lambda: found() is not None, 5, 'missing reception output')
                        return found()
                    def rejected(result, field, label, code='error:evidence'):
                        self.assertEqual((result['status'], result['result'], result['fields'][field]),
                                         ('rejected', code, label), result)

                    emit({'type': 'session.delegation.created', 'delegation': {'id': 'trial22-replay', 'target': 'responses'}})
                    response({'type': 'response.created', 'response': {'id': 'r'}})
                    say('はい、架空なんですが会計ソフトの設定について相談したくて、名前は架空の高橋です。' + number)
                    for tool, field, value, evidence in (
                            ('name', 'name', '高橋', '名前は架空の高橋です'),
                            ('purpose', 'purpose', '会計ソフトの設定について相談したくて', '会計ソフトの設定について相談したくて'),
                            ('number', 'callback', '08022221111', number)):
                        result = propose(tool, field, 'set', value, 0, evidence)
                        self.assertEqual(result['status'], 'applied', result)
                    pending_name, pending_number = '確認待ち: 高橋', '確認待ち: 08022221111'

                    # These negative inputs are synthetic; the audio and text
                    # must not be borrowed from another turn or another field.
                    say(question, 'assistant', sound=False); say('ええ')
                    rejected(propose('unsent', 'name', 'confirm', '高橋', 1, 'ええ', question),
                             'name', pending_name, 'error:confirmation-evidence')
                    other = 'ご用件は会計ソフトの設定ですか。'
                    say(other, 'assistant'); say('そうです')
                    rejected(propose('other-field', 'name', 'confirm', '高橋', 1, 'そうです', other),
                             'name', pending_name, 'error:confirmation-evidence')
                    retracted_question = '名前は高橋ではありません。' + ''.join(question_parts)
                    say(retracted_question, 'assistant'); say('その通りです')
                    rejected(propose('retracted-question', 'name', 'confirm', '高橋', 1, 'その通りです', question),
                             'name', pending_name, 'error:confirmation-evidence')
                    say_chunks(question_parts, 'assistant'); say('名前は高橋ではありません')
                    say('承知しました。', 'assistant')
                    rejected(propose('name-denial', 'name', 'confirm', '高橋', 1, '名前は高橋ではありません', question),
                             'name', pending_name, 'error:confirmation-evidence')
                    say_chunks(question_parts, 'assistant'); say('ええ、その通りです')
                    say('承知しました。', 'assistant'); say('すみません、名前は田中です')
                    say('かしこまりました。', 'assistant')
                    rejected(propose('later-name-correction', 'name', 'confirm', '高橋', 1, 'ええ、その通りです', question),
                             'name', pending_name, 'error:confirmation-evidence')

                    say_chunks(question_parts, 'assistant'); say_chunks(answer_parts)
                    rejected(propose('unfinished-answer', 'name', 'confirm', '高橋', 1, name_quote, question),
                             'name', pending_name, 'error:confirmation-evidence')
                    say('はい、承りました。', 'assistant')
                    ambiguous = propose('no-real-contact', 'callback', 'refuse', '', 1, '実際の連絡先はありません')
                    rejected(ambiguous, 'callback', pending_number)
                    accepted = propose('trial22-name', 'name', 'confirm', '高橋', 1, name_quote, question)
                    self.assertEqual((accepted['status'], accepted['fields']['name']), ('applied', '確認済み: 高橋'), accepted)
                    proof = console.reception_confirmations['name']
                    fragments = {part['arrival_sequence']: part['text'] for part in peer.ai.transcript_snapshot()}
                    def reconstruct(spans):
                        return ''.join(fragments[s['sequence']][s['start']:s['end']] for s in spans)
                    self.assertEqual(reconstruct(proof['question_spans']), question)
                    self.assertEqual(reconstruct(proof['answer_spans']), ''.join(answer_parts))
                    self.assertEqual(proof['output_state'], 'sent-to-audiosocket')
                    self.assertEqual(lab.send_control(console.call['control_port'],
                        f"ROUTPUT {console.reception_identity} {proof['output_first']} {proof['output_last']}"), 'output:sent')

                    say('急ぎは不要です'); say('承知しました。', 'assistant')
                    rejected(propose('other-refusal', 'callback', 'refuse', '', 1, '急ぎは不要です'), 'callback', pending_number)
                    expected_fields = {'name': '確認済み: 高橋',
                                       'purpose': '確認待ち: 会計ソフトの設定について相談したくて',
                                       'callback': pending_number}
                    for i, (field, text) in enumerate((
                            ('callback', '折り返しは今の番号へお願いします。急ぎは不要です'),
                            ('callback', '折り返しは今の番号へお願いします、急ぎは不要です'),
                            ('callback', '折り返しは今の番号へお願いします。急ぎの電話は不要です'),
                            ('name', '名前は高橋です。急ぎは不要です'),
                            ('purpose', '用件は会計ソフトの相談です、急ぎは不要です'))):
                        say(text); say('承知しました。', 'assistant')
                        untouched = propose('unrelated-refusal-' + str(i), field, 'refuse', '', 1, text)
                        rejected(untouched, field, expected_fields[field])
                        self.assertEqual(untouched['fields'], expected_fields)
                        self.assertFalse(untouched.get('reception_complete', False))
                        self.assertEqual((console.history_save, console.reception_closing), ('not-attempted', 'idle'))
                        self.assertIsNone(console.reception_finish_request)
                        self.assertFalse(any(row['call_record_id'] == console.call_record_id
                                             for row in console.history_store.read()))
                    say('折り返しは不要かもしれません'); say('承知しました。', 'assistant')
                    rejected(propose('uncertain-refusal', 'callback', 'refuse', '', 1, '折り返しは不要かもしれません'),
                             'callback', pending_number)
                    say('折り返し先はお伝えしません'); say('承知しました。', 'assistant')
                    say('訂正します、やはり折り返しをお願いします'); say('承知しました。', 'assistant')
                    rejected(propose('stale-refusal', 'callback', 'refuse', '', 1, '折り返し先はお伝えしません'),
                             'callback', pending_number)
                    say('折り返しはなしで構いません、ではなく折り返しが必要です'); say('承知しました。', 'assistant')
                    rejected(propose('same-turn-correction', 'callback', 'refuse', '', 1, '折り返しはなしで構いません'),
                             'callback', pending_number)
                    # Advance the existing field's evidence boundary without
                    # confirming or replacing the fictional candidate.
                    say('架空の番号は08022221111です')
                    restated = propose('number-restated', 'callback', 'set', '08022221111', 1, '08022221111')
                    self.assertEqual((restated['status'], restated['revision'], restated['fields']['callback']),
                                     ('applied', 1, pending_number))
                    say('承知しました。', 'assistant')
                    say_chunks(refusal_parts)
                    rejected(propose('unfinished-refusal', 'callback', 'refuse', '', 1, refusal_quote), 'callback', pending_number)
                    say('ありがとうございます。', 'assistant')
                    refused = propose('trial22-refusal', 'callback', 'refuse', '', 1, refusal_quote)
                    self.assertEqual((refused['status'], refused['result'], refused['fields']['callback']),
                                     ('applied', 'applied:2:refused', '辞退'), refused)
                    self.assertFalse(refused.get('reception_complete', False))
                    self.assertEqual((console.history_save, console.reception_closing), ('not-attempted', 'idle'))
                    self.assertIsNone(console.reception_finish_request)
                    receipt = next(r for r in peer.ai.reception_audit if r['tool_call_id'] == 'trial22-refusal')
                    self.assertEqual(receipt['evidence'], ''.join(refusal_parts))
                    fragments.update({part['arrival_sequence']: part['text'] for part in peer.ai.transcript_snapshot()})
                    self.assertEqual(reconstruct(refused['candidates'][0]), refusal_quote)
                    rows = list(peer.ai.reception_diagnostics)
                    if enabled:
                        row = next(row for row in rows if row['operation'] == 'refuse' and row['outcome'] == 'applied')
                        self.assertEqual((row['before']['callback']['state'], row['after']['callback']['state'], row['callback_after']),
                                         ('pending', 'refused', None))
                        wrong = next(row for row in rows if row['operation'] == 'confirm' and
                                     row['output_diagnostic'] and row['output_diagnostic']['stage'] == 'rust-rejected')
                        self.assertIsNone(wrong['output'])
                        self.assertEqual(wrong['output_diagnostic']['rust_result'], 'error:confirmation-evidence')
                    else:
                        self.assertEqual(rows, [])
                    response({'type': 'response.completed', 'response': {'id': 'r', 'output': []}})
                    stopped.set()

                try:
                    code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '30'],
                                                observe, stopped, reception_audit=enabled)
                    self.assertTrue(exercised)
                    self.assertEqual(code, 0, result)
                    self.assertEqual(bool(finished_rows), enabled)
                    store, call_id = stores[0]
                    record = next(row for row in store.read() if row['call_record_id'] == call_id)
                    self.assertEqual(record['fields']['callback'], {'state': 'refused', 'value': '', 'revision': 2})
                    self.assertEqual(record['fields']['name']['state'], 'confirmed')
                    self.assertEqual(record['fields']['purpose']['state'], 'pending')
                    self.assertEqual(record['confirmations']['name']['answer'], ''.join(answer_parts))
                finally:
                    if manager: manager.close()
                    caller.close()

    def test_reception_callback_refusal_completion_over_websocket(self):
        """Exercise the public mock WS, Rust reducer and history, not a real call."""
        from urllib.request import urlopen
        from websockets.sync.client import connect

        recorded_refusal = ('はい、それで大丈夫です。架空の高橋として、会計ソフトの相談を控えてもらえればOKです。'
                            '折り返しはなしで構いません')
        for case, audit_enabled in (('refusal-last', True), ('refusal-first-correction', False),
                                    ('refusal-first-new-number', False), ('refusal-continuation', False),
                                    ('late-name-correction', False), ('late-purpose-correction', True),
                                    ('unchanged-name-refusal', True), ('unchanged-purpose-refusal', True),
                                    ('save-failed', False), ('handoff', True)):
            with self.subTest(case=case):
                caller, manager, human = AudioCaller(silent=True), None, None
                exercised, stopped, commands = False, threading.Event(), []
                port = lab.reserve_port(socket.SOCK_STREAM)
                origin = f'http://127.0.0.1:{port}'

                def observe(stage, console):
                    nonlocal manager, human, exercised
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                        manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                                       Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
                    if not (console.call and not exercised and console.call['ai'].input_sent > 3):
                        return
                    exercised = True
                    peer = console.call['ai']
                    console.reception_audit_enabled = not audit_enabled  # This call captured its own mode.
                    lab.wait_for(lambda: console.media()['greeting_done'] == 'true', 5, 'fixture greeting missing')
                    engine, original = peer.server.engine, peer.server.engine.send
                    engine.stop.set(); engine.thread.join(timeout=1)

                    def capture(message):
                        commands.append(json.loads(message)); original(message)

                    engine.send = capture
                    def emit(event): engine.emit(event)
                    def response(event): emit({'type': 'response.event', 'delegation_id': 'refusal-complete', 'event': event})
                    def say(text, speaker='caller', sound=False):
                        count, before = peer.ai.transcript_count, peer.output_to_bridge_bytes
                        emit({'type': 'session.input_transcript.delta' if speaker == 'caller' else 'session.output_transcript.delta',
                              'delta': text, 'start_ms': 1, 'end_ms': 2})
                        lab.wait_for(lambda: peer.ai.transcript_count > count, 4, 'transcript missing')
                        if sound:
                            emit({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\x80' * 320).decode()})
                            lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 3, 'fixture output missing')
                            time.sleep(.12)
                    def propose(tool, field, operation, value, revision, evidence, question=''):
                        args = dict(field=field, operation=operation, value=value, revision=revision,
                                    evidence=evidence, question=question)
                        response({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': tool,
                                  'name': 'propose_reception_update', 'arguments': json.dumps(args, ensure_ascii=False)}})
                        def result():
                            return next((json.loads(c['item']['output']) for c in commands
                                         if c.get('item', {}).get('call_id') == tool), None)
                        lab.wait_for(lambda: result() is not None, 5, 'reception output missing')
                        return result()
                    def history():
                        with urlopen(origin + '/reception-history', timeout=3) as reply:
                            return [record for record in json.load(reply)['records']
                                    if record['call_record_id'] == console.call_record_id]
                    def public_control(action):
                        with connect(f'ws://127.0.0.1:{port}/control', origin=origin, proxy=None) as ws:
                            status = json.loads(ws.recv(timeout=3))
                            ws.send(json.dumps({'action': action, **status['binding']}))
                            while True:
                                reply = json.loads(ws.recv(timeout=5))
                                if reply.get('type') == 'result': return reply
                    def confirmed(field, value):
                        say('伺います。', 'assistant')
                        say(value + 'です')
                        self.assertEqual(propose(field + '-set', field, 'set', value, 0, value + 'です')['status'], 'applied')
                        question = value + 'でよろしいですか'
                        say(question, 'assistant', sound=True)
                        say('はい、' + value + 'です')
                        result = propose(field + '-confirm', field, 'confirm', value, 1, 'はい、' + value + 'です', question)
                        self.assertEqual(result['status'], 'applied', result)
                        return result
                    def direct_refusal(field, text):
                        say('どうされますか。', 'assistant')
                        say(text)
                        say('承知しました。', 'assistant')
                        result = propose(field + '-refuse', field, 'refuse', '', 0, text)
                        self.assertEqual((result['status'], result['fields'][field]), ('applied', '辞退'), result)
                        return result

                    emit({'type': 'session.delegation.created', 'delegation': {'id': 'refusal-complete', 'target': 'responses'}})
                    response({'type': 'response.created', 'response': {'id': 'r'}})
                    if case in {'refusal-first-correction', 'refusal-first-new-number', 'handoff'}:
                        first = direct_refusal('callback', '折り返し先はお伝えしません')
                        self.assertFalse(first['reception_complete'])
                        self.assertEqual((console.history_save, console.reception_closing), ('not-attempted', 'idle'))
                        self.assertEqual(history(), [])

                    if case == 'refusal-first-new-number':
                        # The later number is already in caller text even if
                        # its callback proposal is delayed behind other fields.
                        # Test one number split across deltas without a label.
                        say('0901234'); say('5678です')
                        say('承知しました。', 'assistant')

                    if case == 'refusal-continuation':
                        say('折り返し先はどうされますか。', 'assistant')
                        say('折り返し先はお伝えしません')
                        first = propose('open-refusal', 'callback', 'refuse', '', 0, '折り返し先はお伝えしません')
                        self.assertEqual((first['status'], first['reception_complete']), ('applied', False))
                        # A later delta in the same caller run reverses the
                        # accepted prefix, without repeating the field label.
                        say('、ではなくお願いします')
                        say('承知しました。', 'assistant')

                    if case == 'handoff':
                        for field, text in (('name', '名前はお伝えしません'), ('purpose', '用件はお伝えしません')):
                            result = direct_refusal(field, text)
                            self.assertFalse(result['reception_complete'])
                        self.assertEqual(history(), [])
                        self.assertIsNone(console.reception_finish_request)
                        human = SyntheticHuman(console.human)
                        lab.wait_for(lambda: console.state == 'mock-ai', 5, 'handoff not ready')
                        lab.wait_for(lambda: public_control('handoff')['ok'], 5, 'handoff failed')
                        self.assertEqual(console.state, 'human')
                        self.assertEqual(lab.send_control(console.call['control_port'],
                                         f'RFRAG {console.reception_identity} 999 {"番号は09012345678です".encode().hex()}'), 'error:frozen')
                        self.assertEqual(console.status()['fields'], {'name': '辞退', 'purpose': '辞退', 'callback': '辞退'})
                        self.assertFalse(peer.active)
                        self.assertTrue(public_control('hangup')['ok'])
                        stopped.set()
                        return

                    self.assertFalse(confirmed('name', '高橋')['reception_complete'])
                    purpose = confirmed('purpose', '会計ソフトの設定について相談')
                    if case == 'refusal-first-new-number':
                        self.assertEqual((purpose['history_save'], purpose['reception_complete']), ('not-attempted', False))
                        self.assertEqual(history(), [])
                        self.assertIsNone(console.reception_finish_request)
                        changed = propose('delayed-number', 'callback', 'set', '09012345678', 1, '09012345678です')
                        self.assertEqual((changed['status'], changed['fields']['callback'], changed['reception_complete']),
                                         ('applied', '確認待ち: 09012345678', False), changed)
                        question = '番号は09012345678でよろしいですか'
                        say(question, 'assistant', sound=True); say('はい、09012345678です')
                        final = propose('number-confirm', 'callback', 'confirm', '09012345678', 2, 'はい、09012345678です', question)
                        self.assertEqual((final['history_save'], final['reception_complete']), ('saved', True))
                        self.assertEqual(history()[0]['fields']['callback']['state'], 'confirmed')
                        stopped.set()
                        return
                    if case == 'refusal-continuation':
                        self.assertEqual((purpose['history_save'], purpose['reception_complete']), ('not-attempted', False))
                        self.assertEqual(history(), [])
                        say('折り返し先はどうされますか。', 'assistant')
                        say('折り返し先はお伝えしません'); say('承知しました。', 'assistant')
                        renewed = propose('renewed-refusal', 'callback', 'refuse', '', 1, '折り返し先はお伝えしません')
                        self.assertEqual((renewed['status'], renewed['history_save'], renewed['reception_complete']),
                                         ('applied', 'saved', True), renewed)
                        stopped.set()
                        return
                    if case == 'refusal-first-correction':
                        self.assertEqual((purpose['history_save'], purpose['reception_complete']), ('saved', True))
                        active = history()[0]
                        self.assertEqual(active['fields']['callback'], {'state': 'refused', 'value': '', 'revision': 1})
                        self.assertEqual((active['end_reason'], active['end_status']), ('reception-active', 'unconfirmed'))
                        self.assertEqual(active.get('handling', {}).get('status', 'unhandled'), 'unhandled')
                        # Preserve the existing result contract: a rejected
                        # unrelated proposal may describe the already-saved
                        # complete snapshot, but cannot request another ending.
                        lab.wait_for(lambda: console.reception_finish_serial > 0, 3, 'completion hook missing')
                        serial = console.reception_finish_serial
                        unrelated = propose('unrelated-after-save', 'callback', 'refuse', '', 1,
                                            'はい、会計ソフトの設定について相談です')
                        self.assertEqual((unrelated['status'], unrelated['result'], unrelated['reception_complete']),
                                         ('rejected', 'error:evidence', True), unrelated)
                        self.assertEqual(console.reception_finish_serial, serial)
                        # A rejected proposal cannot report the old saved state as success for a later correction.
                        correction = '訂正します、番号は09012345678です'
                        say(correction)
                        rejected = propose('bad-correction', 'callback', 'set', '09012345679', 1, correction)
                        self.assertEqual((rejected['status'], rejected['result'], rejected['reception_complete']),
                                         ('rejected', 'error:evidence', False), rejected)
                        lab.wait_for(lambda: console.reception_closing == 'interrupted', 4, 'correction did not interrupt closing')
                        serial = console.reception_finish_serial
                        say('お名前を伺います。', 'assistant'); say('高橋です')
                        same_name = propose('name-repeat', 'name', 'set', '高橋', 1, '高橋です')
                        self.assertEqual((same_name['status'], same_name['reception_complete']), ('applied', False))
                        self.assertEqual(console.reception_finish_serial, serial)
                        changed = propose('new-number', 'callback', 'set', '09012345678', 1, correction)
                        self.assertEqual((changed['status'], changed['fields']['callback'], changed['reception_complete']),
                                         ('applied', '確認待ち: 09012345678', False), changed)
                        current = history()[0]
                        self.assertEqual(current['fields']['callback'], {'state': 'pending', 'value': '09012345678', 'revision': 2})
                        self.assertIsNotNone(console.call)
                        question = '番号は09012345678でよろしいですか'
                        say(question, 'assistant', sound=True); say('はい、09012345678です')
                        final = propose('number-confirm', 'callback', 'confirm', '09012345678', 2, 'はい、09012345678です', question)
                        self.assertEqual((final['history_save'], final['reception_complete']), ('saved', True))
                        self.assertEqual(history()[0]['fields']['callback']['state'], 'confirmed')
                        # The same protection applies after the later number
                        # was confirmed: a new correction cannot be masked by
                        # an unrelated same-value name update.
                        say('承知しました。', 'assistant')
                        correction2 = '訂正します、番号は09012345679です'
                        say(correction2)
                        lab.wait_for(lambda: console.reception_closing == 'interrupted', 4, 'new correction did not interrupt closing')
                        serial = console.reception_finish_serial
                        say('お名前を伺います。', 'assistant'); say('高橋です')
                        same_name = propose('name-repeat-after-confirm', 'name', 'set', '高橋', 1, '高橋です')
                        self.assertEqual((same_name['status'], same_name['reception_complete']), ('applied', False))
                        self.assertEqual(console.reception_finish_serial, serial)
                        changed = propose('correct-confirmed-number', 'callback', 'set', '09012345679', 2, correction2)
                        self.assertEqual((changed['status'], changed['fields']['callback'], changed['reception_complete']),
                                         ('applied', '確認待ち: 09012345679', False), changed)
                        question = '番号は09012345679でよろしいですか'
                        say(question, 'assistant', sound=True); say('はい、09012345679です')
                        final = propose('corrected-number-confirm', 'callback', 'confirm', '09012345679', 3,
                                        'はい、09012345679です', question)
                        self.assertEqual((final['history_save'], final['reception_complete']), ('saved', True))
                        self.assertEqual(history()[0]['fields']['callback']['value'], '09012345679')
                        self.assertEqual(list(peer.ai.reception_diagnostics), [])
                        stopped.set()
                        return

                    self.assertFalse(purpose['reception_complete'])
                    self.assertEqual((console.history_save, console.reception_closing, history()), ('not-attempted', 'idle', []))
                    say('折り返し先を伺います。', 'assistant'); say('架空の番号は08022221111です')
                    pending = propose('number-set', 'callback', 'set', '08022221111', 0, '08022221111')
                    self.assertEqual((pending['fields']['callback'], pending['reception_complete']), ('確認待ち: 08022221111', False))
                    say('承知しました。', 'assistant'); say('実際の連絡先はありません'); say('承知しました。', 'assistant')
                    unknown = propose('unknown', 'callback', 'refuse', '', 1, '実際の連絡先はありません')
                    self.assertEqual((unknown['status'], unknown['result'], unknown['fields']['callback'], unknown['reception_complete']),
                                     ('rejected', 'error:evidence', '確認待ち: 08022221111', False))
                    self.assertEqual(history(), [])
                    delayed_field = {'late-name-correction': 'name', 'late-purpose-correction': 'purpose'}.get(case)
                    corrected_value = '田中' if delayed_field == 'name' else '解約の相談'
                    correction = ('訂正します、名前は田中です。' if delayed_field == 'name' else
                                  '訂正します、用件は解約の相談です。')
                    refusal_text = correction + '折り返しはなしで構いません' if delayed_field else recorded_refusal
                    if case in {'unchanged-name-refusal', 'unchanged-purpose-refusal'}:
                        restatement = ('名前は高橋で間違いありません' if case == 'unchanged-name-refusal' else
                                       '用件は会計ソフトの設定について相談で間違いありません')
                        refusal_text = restatement + '、番号を訂正します。折り返しはなしで構いません'
                    if delayed_field == 'purpose':
                        # Even the field label may be split across provider deltas.
                        say(refusal_text[:7]); say(refusal_text[7:])
                    else:
                        say(refusal_text)
                    say('ありがとうございます。', 'assistant')
                    if case == 'save-failed':
                        with patch.object(console.history_store, 'save', side_effect=OSError('fixture')):
                            final = propose('recorded-refusal', 'callback', 'refuse', '', 1, 'なしで構いません')
                    else:
                        final = propose('recorded-refusal', 'callback', 'refuse', '', 1, 'なしで構いません')
                    self.assertEqual((final['status'], final['result'], final['fields']['callback']),
                                     ('applied', 'applied:2:refused', '辞退'))
                    receipt = next(r for r in peer.ai.reception_audit if r['tool_call_id'] == 'recorded-refusal')
                    self.assertEqual(receipt['evidence'], refusal_text)
                    if delayed_field:
                        self.assertEqual((final['history_save'], final['reception_complete']), ('not-attempted', False))
                        self.assertEqual(history(), [])
                        self.assertIsNone(console.reception_finish_request)
                        self.assertEqual(console.reception_closing, 'idle')
                        # Neither a rejected correction nor an unrelated,
                        # unchanged field can revive the old confirmed record.
                        rejected = propose('bad-delayed-correction', delayed_field, 'set', '未発言の値', 1, correction)
                        self.assertEqual((rejected['status'], rejected['result'], rejected['reception_complete']),
                                         ('rejected', 'error:evidence', False))
                        other_field = 'purpose' if delayed_field == 'name' else 'name'
                        other_value = '会計ソフトの設定について相談' if other_field == 'purpose' else '高橋'
                        say('確認します。', 'assistant'); say(other_value + 'です')
                        repeated = propose('unchanged-other', other_field, 'set', other_value, 1, other_value + 'です')
                        self.assertEqual((repeated['status'], repeated['reception_complete']), ('applied', False))
                        self.assertEqual((history(), console.reception_finish_request), ([], None))
                        changed = propose('delayed-correction', delayed_field, 'set', corrected_value, 1, correction)
                        self.assertEqual((changed['status'], changed['fields'][delayed_field], changed['reception_complete']),
                                         ('applied', '確認待ち: ' + corrected_value, False), changed)
                        self.assertEqual(history(), [])
                        question = corrected_value + 'でよろしいですか'
                        say(question, 'assistant', sound=True); say('はい、' + corrected_value + 'です')
                        confirmed_correction = propose('confirm-delayed-correction', delayed_field, 'confirm', corrected_value, 2,
                                                       'はい、' + corrected_value + 'です', question)
                        self.assertEqual((confirmed_correction['history_save'], confirmed_correction['reception_complete']),
                                         ('saved', True), confirmed_correction)
                        active = history()[0]
                        self.assertEqual(active['fields'][delayed_field],
                                         {'state': 'confirmed', 'value': corrected_value, 'revision': 2})
                        self.assertEqual(active['fields']['callback']['state'], 'refused')
                        self.assertEqual(active['fields'][other_field]['value'], other_value)
                        self.assertEqual((active['end_reason'], active['end_status']), ('reception-active', 'unconfirmed'))
                        self.assertEqual(active.get('handling', {}).get('status', 'unhandled'), 'unhandled')
                        stopped.set()
                        return
                    if case == 'save-failed':
                        self.assertEqual((final['history_save'], final['reception_complete']), ('failed', False))
                        self.assertEqual(history(), [])
                        self.assertIsNone(console.reception_finish_request)
                        self.assertEqual(console.reception_closing, 'idle')
                        self.assertIsNotNone(console.call)
                        stopped.set()
                        return
                    self.assertEqual((final['history_save'], final['reception_complete']), ('saved', True))
                    active = history()[0]
                    self.assertEqual(active['fields']['callback'], {'state': 'refused', 'value': '', 'revision': 2})
                    self.assertEqual((active['end_reason'], active['end_status']), ('reception-active', 'unconfirmed'))
                    self.assertEqual(active.get('handling', {}).get('status', 'unhandled'), 'unhandled')
                    self.assertIn('name', active['confirmations']); self.assertIn('purpose', active['confirmations'])
                    self.assertTrue(any(row['field'] == 'callback' and row['operation'] == 'refuse' and row['outcome'] == 'applied'
                                        for row in peer.ai.reception_diagnostics))
                    lab.wait_for(lambda: any(c['type'] == 'session.commentary.append' and
                                             c.get('event_id', '').startswith('reception_end_') for c in commands),
                                 4, 'saved refusal did not request closing')
                    say('受付を承りました。お電話ありがとうございました。', 'assistant', sound=True)
                    lab.wait_for(lambda: console.ending == 'reception-complete' and console.history_save == 'saved',
                                 8, 'terminal receipt missing')
                    terminal = history()[0]
                    self.assertEqual((terminal['end_reason'], terminal['end_status']), ('reception-complete', 'ended'))
                    self.assertEqual(terminal['fields']['callback']['state'], 'refused')
                    self.assertEqual(terminal.get('handling', {}).get('status', 'unhandled'), 'unhandled')
                    lab.wait_for(lambda: console.transcript_archive.status == 'saved', 5, 'transcript archive not finished')
                    with urlopen(origin + '/reception-transcript/' + console.call_record_id, timeout=3) as reply:
                        archive = json.load(reply)
                    self.assertEqual(archive['status'], 'saved')
                    self.assertTrue(any(p['speaker'] == 'caller' and p['text'] == refusal_text for p in archive['fragments']))
                    stopped.set()

                try:
                    code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '35',
                                                 '--browser-port', str(port)], observe, stopped, reception_audit=audit_enabled)
                    self.assertTrue(exercised)
                    self.assertEqual(code, 0, result)
                finally:
                    if manager: manager.close()
                    if human: human.close()
                    caller.close()

    def test_reception_trial21_recorded_confirmation_and_refusals_over_websocket(self):
        """Recorded proposals and fragments; explicitly labelled contrasts are synthetic."""
        opening = ['はい', '、架空', 'なん', 'ですが', '見', '積も', 'り', 'について', '相談', 'したく', 'て',
                   '、名前は', '架空', 'の', '鈴木', 'です', '。折', 'り返', 'しは', '架空', 'の', '、れい',
                   'ご', 'ー', 'れー', '、よん', 'よ', 'ん', 'よん', 'の', 'さん']
        remainder = ['さん', 'さん', 'さん', 'で', '、急', 'ぎ', 'では', 'なく', 'て', '、来', '月', 'なら',
                     '助か', 'ります', '。予', '算', 'は', '小', 'さめ', 'です']
        question_parts = ['見積', 'もり', 'のご', '相談', 'ですね', '。', '来', '月', 'ご', '希望', 'で', '、',
                          '急', 'ぎ', 'では', 'なく', '、', '予', '算', 'は', '小', 'さ', 'め', 'との', 'こと',
                          'ですね', '。', 'お名前', 'は', '鈴', '木', '様', 'で', 'よろ', 'しい', 'でしょう', 'か', '?']
        answer_parts = ['はい', '、架空', '鈴木', 'で', '大丈夫', 'です', '、急ぎ', 'では', 'なく', '来', '月',
                        '希望', 'で', '折り', '返', 'し', 'は今', 'お伝', 'え', 'した', '架', '空の', '番号',
                        'で', '大丈夫', 'です', '、予', '算は', '小さ', 'め', 'です']
        question = 'お名前は鈴木様でよろしいでしょうか?'
        short = '架空鈴木で大丈夫です'
        long = '、架空鈴木で大丈夫です、急ぎではなく来月希望で折り返しは今お伝えした架空の番号で大丈夫です、予算は小さめです'
        # Later replays add a synthetic correction after recorded, explicit,
        # and natural affirmative replies. Full quotes must not bypass it.
        actual = [(short, question), (long, question), (short, ''.join(question_parts)), (short, question),
                  ('はい、鈴木で大丈夫です', question), ('はい、そうです', question)]
        purpose = '見積もりについて相談したくて、急ぎではなくて、来月なら助かります、予算は小さめです'
        for case, (quote, quoted_question) in enumerate(actual):
            with self.subTest(recorded_proposal=case):
                enabled = case != 1
                reply_parts = answer_parts if case < 4 else [quote]
                caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
                commands, finished_rows, stores = [], [], []
                def observe(stage, console):
                    nonlocal manager, exercised
                    if stage == 'finished' and console.summary:
                        finished_rows.extend(console.summary['reception_diagnostics'])
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                        manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                                       Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
                    if not (console.call and not exercised and console.call['ai'].input_sent > 3):
                        return
                    exercised = True
                    peer = console.call['ai']
                    stores.append((console.history_store, console.call_record_id))
                    # The diagnostic mode belongs to the call, not this later setting.
                    console.reception_audit_enabled = not enabled
                    lab.wait_for(lambda: console.media()['greeting_done'] == 'true', 5, 'fixture greeting did not finish')
                    engine, original = peer.server.engine, peer.server.engine.send
                    engine.stop.set(); engine.thread.join(timeout=1)
                    def capture(message):
                        commands.append(json.loads(message)); original(message)
                    engine.send = capture
                    def emit(event): engine.emit(event)
                    def response(event): emit({'type': 'response.event', 'delegation_id': 'trial21-replay', 'event': event})
                    def say_chunks(chunks, speaker='caller', sound=True):
                        received, before = peer.ai.transcript_count, peer.output_to_bridge_bytes
                        for index, chunk in enumerate(chunks):
                            emit({'type': 'session.input_transcript.delta' if speaker == 'caller' else 'session.output_transcript.delta',
                                  'delta': chunk, 'start_ms': 1, 'end_ms': 2})
                            if index % 8 == 7:
                                lab.wait_for(lambda: peer.ai.transcript_count >= received + index + 1, 4, 'fragment stream stalled')
                        lab.wait_for(lambda: peer.ai.transcript_count >= received + len(chunks), 4, 'fragment stream incomplete')
                        if speaker == 'assistant' and sound:
                            emit({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\x80' * 160).decode()})
                            lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, 'question audio not forwarded')
                            time.sleep(.12)
                    def say(text, speaker='caller', sound=True): say_chunks([text], speaker, sound)
                    def propose(tool, field, operation, value, revision, evidence, asked=''):
                        args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=asked)
                        response({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': tool,
                                  'name': 'propose_reception_update', 'arguments': json.dumps(args, ensure_ascii=False)}})
                        def found():
                            return next((json.loads(c['item']['output']) for c in commands
                                         if c.get('item', {}).get('call_id') == tool), None)
                        lab.wait_for(lambda: found() is not None, 5, 'missing reception output')
                        return found()
                    emit({'type': 'session.delegation.created', 'delegation': {'id': 'trial21-replay', 'target': 'responses'}})
                    response({'type': 'response.created', 'response': {'id': 'r'}})
                    say_chunks(opening); say('はい。', 'assistant'); say_chunks(remainder)
                    say('承知しました。少々お待ちください。', 'assistant')
                    for tool, field, op, value, rev, evidence in (
                            ('name', 'name', 'set', '鈴木', 0, '名前は架空の鈴木です'),
                            ('purpose', 'purpose', 'set', '見積もりについて相談したくて', 0, '見積もりについて相談したくて'),
                            ('extra1', 'purpose', 'append', '急ぎではなくて、来月なら助かります', 1, '急ぎではなくて、来月なら助かります'),
                            ('extra2', 'purpose', 'append', '予算は小さめです', 2, '予算は小さめです')):
                        self.assertEqual(propose(tool, field, op, value, rev, evidence)['status'], 'applied')
                    if case == 0:
                        # Synthetic negatives use the same pending name and real output path.
                        say(question, 'assistant', sound=False); say('はい、そうです')
                        self.assertEqual(propose('unsent', 'name', 'confirm', '鈴木', 1, 'はい、そうです', question)['result'],
                                         'error:confirmation-evidence')
                        other = 'ご用件は見積もりですか?'
                        say(other, 'assistant'); say('ええ')
                        self.assertEqual(propose('other-field', 'name', 'confirm', '鈴木', 1, 'ええ', other)['result'],
                                         'error:confirmation-evidence')
                        say(question, 'assistant'); say('はい、鈴木で大丈夫です、ただ名前は違います')
                        say('承知しました。', 'assistant')
                        self.assertEqual(propose('correction', 'name', 'confirm', '鈴木', 1, '鈴木で大丈夫です', question)['result'],
                                         'error:confirmation-evidence')
                        say(question, 'assistant'); say('はい、鈴木で大丈夫です、ではなく鈴木ではありません')
                        say('承知しました。', 'assistant')
                        self.assertEqual(propose('denial', 'name', 'confirm', '鈴木', 1, '鈴木で大丈夫です、ではなく', question)['result'],
                                         'error:confirmation-evidence')
                        say(question, 'assistant'); say('はい、架空鈴木で大丈夫')
                        self.assertEqual(propose('unfinished', 'name', 'confirm', '鈴木', 1, '架空鈴木で大丈夫', question)['result'],
                                         'error:confirmation-evidence')
                        say('承知しました。', 'assistant')
                    say_chunks(question_parts, 'assistant'); say_chunks(reply_parts)
                    if case == 0:
                        # Even the entire currently retained text can still be
                        # followed by a correction before the speaker changes.
                        unfinished = propose('whole-before-boundary', 'name', 'confirm', '鈴木', 1,
                                             ''.join(answer_parts), question)
                        self.assertEqual((unfinished['status'], unfinished['result'], unfinished['fields']['name']),
                                         ('rejected', 'error:confirmation-evidence', '確認待ち: 鈴木'))
                    say('はい、承知しました。少々お待ちください。', 'assistant')
                    if case >= 3:
                        say('すみません、名前は田中です'); say('承知しました。', 'assistant')
                        stale = propose('later-correction', 'name', 'confirm', '鈴木', 1, quote, quoted_question)
                        self.assertEqual((stale['status'], stale['result'], stale['fields']['name']),
                                         ('rejected', 'error:confirmation-evidence', '確認待ち: 鈴木'))
                        stale_full = propose('later-correction-full', 'name', 'confirm', '鈴木', 1,
                                              ''.join(reply_parts), quoted_question)
                        self.assertEqual((stale_full['status'], stale_full['result'], stale_full['fields']['name']),
                                         ('rejected', 'error:confirmation-evidence', '確認待ち: 鈴木'))
                        self.assertEqual((stale['fields']['purpose'], stale['fields']['callback']), ('確認待ち: ' + purpose, '未取得'))
                        self.assertEqual((console.history_save, console.reception_closing), ('not-attempted', 'idle'))
                        self.assertIsNone(console.reception_finish_request)
                        self.assertFalse(any(row['call_record_id'] == console.call_record_id
                                             for row in console.history_store.read()))
                        response({'type': 'response.completed', 'response': {'id': 'r', 'output': []}})
                        stopped.set()
                        return
                    if case == 0:
                        other_answer = propose('callback-affirmation', 'name', 'confirm', '鈴木', 1,
                                               '今お伝えした架空の番号で大丈夫です', question)
                        self.assertEqual((other_answer['status'], other_answer['result'], other_answer['fields']['name']),
                                         ('rejected', 'error:confirmation-evidence', '確認待ち: 鈴木'))
                    result = propose('trial21-name', 'name', 'confirm', '鈴木', 1, quote, quoted_question)
                    self.assertEqual((result['status'], result['result'], result['fields']),
                                     ('applied', 'applied:1:confirmed:鈴木',
                                      {'name': '確認済み: 鈴木', 'purpose': '確認待ち: ' + purpose, 'callback': '未取得'}))
                    self.assertFalse(result.get('reception_complete', False))
                    saved = console.reception_confirmations['name']
                    self.assertEqual((saved['answer'], saved['output_state']), (''.join(answer_parts), 'sent-to-audiosocket'))
                    fragments = {f['arrival_sequence']: f['text'] for f in peer.ai.transcript_snapshot()}
                    def reconstruct(spans):
                        return ''.join(fragments[s['sequence']][s['start']:s['end']] for s in spans)
                    self.assertEqual(reconstruct(saved['answer_spans']), ''.join(answer_parts))
                    self.assertEqual(reconstruct(saved['question_spans']), quoted_question)
                    self.assertEqual(reconstruct(result['candidates'][0]), quote)
                    if enabled:
                        row = next(row for row in peer.ai.reception_diagnostics
                                   if row['field'] == 'name' and row['operation'] == 'confirm' and row['outcome'] == 'applied')
                        self.assertEqual(reconstruct(row['evidence_spans']), quote)
                        self.assertEqual(row['output']['output_state'], 'sent-to-audiosocket')
                    else:
                        self.assertEqual(list(peer.ai.reception_diagnostics), [])
                    if case == 0:
                        # The four actual refusal proposals did not quote the whole
                        # caller run or use an explicit refusal under this contract.
                        say('承知しました。鈴木様ですね。見積もりのご相談で、来月ご希望、予算は小さめとのことですね。'
                            '折り返し先が架空の番号とのことでしたが、実際に折り返し可能な電話番号を伺ってもよろしいでしょうか?', 'assistant')
                        say('今回は架空の試験なので、実際に折り返し可能な番号は持っていない想定です。'
                            '架空のれいごーれー、よんよんよんよんの、さんさんさんさんとして扱ってもらえれば十分です。急ぎではありません')
                        say('承知しました。少々お待ちください。', 'assistant')
                        for i, evidence in enumerate(('実際に折り返し可能な番号は持っていない想定です',
                                '実際に折り返し可能な番号は持っていない想定です。架空のれいごーれー、よんよんよんよんの、さんさんさんさんとして扱ってもらえれば十分です。')):
                            declined = propose('refuse-a' + str(i), 'callback', 'refuse', '', 0, evidence)
                            self.assertEqual((declined['status'], declined['result'], declined['fields']['callback']),
                                             ('rejected', 'error:evidence', '未取得'))
                        full_reply = ('今回は架空の試験なので、実際に折り返し可能な番号は持っていない想定です。'
                                      '架空のれいごーれー、よんよんよんよんの、さんさんさんさんとして扱ってもらえれば十分です。急ぎではありません')
                        declined = propose('refuse-a-full-turn', 'callback', 'refuse', '', 0, full_reply)
                        self.assertEqual((declined['status'], declined['result'], declined['fields']['callback']),
                                         ('rejected', 'error:evidence', '未取得'))
                        say('申し訳ありません。その番号は架空とのことですので、実際の折り返し先にはできません。'
                            '折り返し先なしで進めてもよろしいでしょうか?', 'assistant')
                        say('はい、それで大丈夫です。架空の鈴木で見積もり相談として控えてもらえればOKです')
                        say('承知しました。少々お待ちください。', 'assistant')
                        for i, evidence in enumerate(('それで大丈夫です', '、それで大丈夫です。架空の鈴木で見積もり相談として控えてもらえればOKです')):
                            declined = propose('refuse-b' + str(i), 'callback', 'refuse', '', 0, evidence)
                            self.assertEqual((declined['status'], declined['result'], declined['fields']['callback']),
                                             ('rejected', 'error:evidence', '未取得'))
                        full_reply = 'はい、それで大丈夫です。架空の鈴木で見積もり相談として控えてもらえればOKです'
                        declined = propose('refuse-b-full-turn', 'callback', 'refuse', '', 0, full_reply)
                        self.assertEqual((declined['status'], declined['result'], declined['fields']['callback']),
                                         ('rejected', 'error:evidence', '未取得'))
                        self.assertEqual((console.history_save, console.reception_closing), ('not-attempted', 'idle'))
                        # Contrast the existing explicit refusal contract on the same public caller.
                        say('折り返し先はどうされますか?', 'assistant'); say('折り返し先はお伝えしません')
                        refused = propose('explicit-refusal', 'callback', 'refuse', '', 0, '折り返し先はお伝えしません')
                        self.assertEqual((refused['status'], refused['fields']['callback']), ('applied', '辞退'))
                        self.assertFalse(refused.get('reception_complete', False))
                    response({'type': 'response.completed', 'response': {'id': 'r', 'output': []}})
                    stopped.set()
                try:
                    code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '30'],
                                                observe, stopped, reception_audit=enabled)
                    self.assertTrue(exercised)
                    self.assertEqual(code, 0, result)
                    self.assertEqual(bool(finished_rows), enabled)
                    store, call_id = stores[0]
                    record = next(row for row in store.read() if row['call_record_id'] == call_id)
                    self.assertEqual((record['fields']['name']['state'], record['fields']['name']['value'],
                                      record['fields']['purpose']['value']),
                                      ('pending' if case >= 3 else 'confirmed', '鈴木', purpose))
                    if case >= 3:
                        self.assertNotIn('name', record.get('confirmations', {}))
                    else:
                        self.assertEqual(record['confirmations']['name']['answer'], ''.join(answer_parts))
                        self.assertEqual(record['confirmations']['name']['output_state'], 'sent-to-audiosocket')
                finally:
                    if manager: manager.close()
                    caller.close()

    def _reception_trial20_recorded_number_and_ambiguous_confirmation(self):
        """Replay the saved trial-20 proposals; later contrasts are synthetic."""
        opening = ['はい', '、えー', '架空', 'なん', 'ですが', '、予約', 'シ', 'ステ', 'ムの', '不', '具合',
                   'について', '相談', 'したく', 'て', '、名前', 'は', '架空', 'の', '山', '本', 'です', '。折',
                   'り', '返', 'し', 'は', '架', '空', 'の', 'ゼロ', 'サン', '、イチ', '、ニイ', '、サン', '、ヨン',
                   '、ゴウ', '、ロク', '、ナナ', '、ハチ', 'で', '、急', 'ぎ', 'では', 'なく', '、今', '月', '中',
                   'に', '一', '度', '相談', 'でき', 'れば', 'と思', 'っています', '。予', '算は', '小さ', 'め', 'です']
        ack = ['はい', '。', '順', 'に', 'お', '伺', 'いします', 'ね', '。']
        mixed = ['山本', '様', 'で', '予約', 'シ', 'ステ', 'ムの', '不', '具', '合', 'について', '、', '急',
                 'ぎ', 'では', 'なく', '今', '月', '中', 'に', '、', '予', '算', 'は小', 'さめ', 'で', 'ご', '相談',
                 'という', 'ことで', '、お', '間違', 'い', 'ない', 'でしょう', 'か', '?', '確認', 'のう', 'え', '、',
                 '実', '際', 'に', 'ご', '連', '絡', '可能', 'なお', '電話', '番号', 'を', 'お', '伺', 'い',
                 'して', 'もよ', 'ろ', 'しい', 'ですか', '?']
        reply = ['はい', '、その', 'それ', 'で', '大', '丈夫', 'です', '。ただ', '今回は', '架', '空', 'の', 'テ',
                 'スト', 'なので', '、実', '際の', '連絡', '先は', '持', 'って', 'い', 'ない', '想', '定', 'です',
                 '。架', '空', 'の', 'ゼロ', 'サン', '、イチ', '、ニイ', '、サン', '、ヨン', '、ゴウ', '、ロク',
                 '、ナナ', '、ハ', 'チ', 'として', '扱', 'って', 'もら', 'え', 'れば', '十分', 'です', '。急ぎ',
                 'では', 'ありません']
        number = 'ゼロサン、イチ、ニイ、サン、ヨン、ゴウ、ロク、ナナ、ハチ'
        for enabled, quote in ((True, '折り返しは架空の' + number), (False, number)):
            with self.subTest(trial20_quote=quote, captured_audit=enabled):
                caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
                commands, captured, finished_rows = [], [], []
                def observe(stage, console):
                    nonlocal manager, exercised
                    if stage == 'finished' and console.summary:
                        finished_rows.extend(console.summary['reception_diagnostics'])
                        self.assertNotIn('reception_diagnostics', console.status()['summary'])
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                        manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                                       Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
                    if not (console.call and not exercised and console.call['ai'].input_sent > 3):
                        return
                    exercised = True
                    peer = console.call['ai']
                    # Diagnostics belong to this call, not a later setting.
                    console.reception_audit_enabled = not enabled
                    lab.wait_for(lambda: console.media()['greeting_done'] == 'true', 5, 'fixture greeting did not finish')
                    engine, original = peer.server.engine, peer.server.engine.send
                    engine.stop.set(); engine.thread.join(timeout=1)
                    def capture(message):
                        commands.append(json.loads(message)); original(message)
                    engine.send = capture
                    def emit(event): engine.emit(event)
                    def response(event): emit({'type': 'response.event', 'delegation_id': 'trial20-replay', 'event': event})
                    def say_chunks(chunks, speaker='caller'):
                        received, before = peer.ai.transcript_count, peer.output_to_bridge_bytes
                        for index, chunk in enumerate(chunks):
                            emit({'type': 'session.input_transcript.delta' if speaker == 'caller' else 'session.output_transcript.delta',
                                  'delta': chunk, 'start_ms': 1, 'end_ms': 2})
                            if index % 8 == 7:
                                lab.wait_for(lambda: peer.ai.transcript_count >= received + index + 1, 4, 'fragment stream stalled')
                        lab.wait_for(lambda: peer.ai.transcript_count >= received + len(chunks), 4, 'fragment stream incomplete')
                        if speaker == 'assistant':
                            emit({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\x80' * 160).decode()})
                            lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, 'question audio not forwarded')
                            time.sleep(.12)
                    def say(text, speaker='caller'): say_chunks([text], speaker)
                    def propose(tool, field, operation, value, revision, evidence, question=''):
                        args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=question)
                        response({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': tool,
                                  'name': 'propose_reception_update', 'arguments': json.dumps(args, ensure_ascii=False)}})
                        def found():
                            return next((json.loads(c['item']['output']) for c in commands
                                         if c.get('item', {}).get('call_id') == tool), None)
                        lab.wait_for(lambda: found() is not None, 5, 'missing reception output')
                        return found()
                    emit({'type': 'session.delegation.created', 'delegation': {'id': 'trial20-replay', 'target': 'responses'}})
                    response({'type': 'response.created', 'response': {'id': 'r'}})
                    say_chunks(opening); say_chunks(ack, 'assistant')
                    self.assertEqual(propose('name', 'name', 'set', '山本', 0, '名前は架空の山本です')['status'], 'applied')
                    purpose = '予約システムの不具合について相談したくて'
                    extra = '急ぎではなく、今月中に一度相談できればと思っています。予算は小さめです'
                    self.assertEqual(propose('purpose', 'purpose', 'set', purpose, 0, purpose)['status'], 'applied')
                    self.assertEqual(propose('supplement', 'purpose', 'append', extra, 1, extra)['revision'], 2)
                    # These contrasts do not add or change the recorded caller text.
                    for tool, value in (('partial-value', '031234567'), ('different', '0312345679'),
                                        ('unspoken-digit', '03123456789')):
                        result = propose(tool, 'callback', 'set', value, 0, quote)
                        self.assertEqual((result['status'], result['result'], result['revision'], result['fields']['callback']),
                                         ('rejected', 'error:evidence', 0, '未取得'))
                    # The value, selected quote, revision and other field states
                    # are the actual retained proposal, not reconstructed speech.
                    result = propose('trial20-actual', 'callback', 'set', '0312345678', 0, quote)
                    self.assertEqual((result['status'], result['result'], result['revision'], result['fields']['callback']),
                                     ('applied', 'applied:1:pending:0312345678', 1, '確認待ち: 0312345678'))
                    self.assertEqual((result['fields']['name'], result['fields']['purpose']),
                                     ('確認待ち: 山本', '確認待ち: ' + purpose + '、' + extra))
                    self.assertFalse(result.get('reception_complete', False))
                    # The actual backend question was not retained. This is a
                    # labelled contrast using the observed *full* assistant turn.
                    say_chunks(mixed, 'assistant'); say_chunks(reply)
                    question = ''.join(mixed)
                    for i, evidence in enumerate(('それで大丈夫です', 'そのそれで大丈夫です')):
                        result = propose('synthetic-question-' + str(i), 'name', 'confirm', '山本', 1, evidence, question)
                        self.assertEqual((result['status'], result['result'], result['reason'], result['fields']['name']),
                                         ('rejected', 'error:confirmation-evidence', 'question or output interval ambiguous', '確認待ち: 山本'))
                    missing_question = propose('missing-question', 'name', 'confirm', '山本', 1,
                                               'そのそれで大丈夫です', '秘密の未発言質問')
                    self.assertEqual(missing_question['reason'], 'question or output interval ambiguous')
                    for i, evidence in enumerate(('実際の連絡先は持っていない想定です', '持っていない想定です')):
                        result = propose('trial20-refuse-' + str(i), 'callback', 'refuse', '', 1, evidence)
                        self.assertEqual((result['status'], result['result'], result['fields']['callback']),
                                         ('rejected', 'error:evidence', '確認待ち: 0312345678'))
                    # A quoted numeric prefix cannot hide the final caller digit.
                    say('番号を伺います', 'assistant'); say('番号は04123456789です')
                    cut = propose('partial-quote', 'callback', 'set', '0412345678', 1, '0412345678')
                    self.assertEqual((cut['status'], cut['result'], cut['revision'], cut['fields']['callback']),
                                     ('rejected', 'error:evidence', 1, '確認待ち: 0312345678'))
                    say('短く切られた番号を確認します', 'assistant'); say('番号は0713456789です')
                    cut = propose('nine-digit-quote', 'callback', 'set', '071345678', 1, '071345678')
                    self.assertEqual((cut['status'], cut['result'], cut['revision'], cut['fields']['callback']),
                                     ('rejected', 'error:evidence', 1, '確認待ち: 0312345678'))
                    say('別の番号を伺います', 'assistant')
                    reading = 'ゼロゴウ、イチ、ニイ、サン、ヨン、ゴウ、ロク、ナナ、ハチ'
                    say('番号は' + reading + '、キュウです')
                    for tool, value, partial in (('reading-prefix', '0512345678', reading),
                                                 ('reading-suffix', '5123456789', reading.removeprefix('ゼロ') + '、キュウ'),
                                                 ('reading-short-literal', reading.removesuffix('、ハチ'), reading.removesuffix('、ハチ'))):
                        cut = propose(tool, 'callback', 'set', value, 1, partial)
                        self.assertEqual((cut['status'], cut['result'], cut['revision'], cut['fields']['callback']),
                                         ('rejected', 'error:evidence', 1, '確認待ち: 0312345678'))
                    say('番号の訂正を伺います', 'assistant'); say('番号は0312345678ではなく0512345678です')
                    correction = propose('corrected-quote', 'callback', 'set', '0312345678', 1,
                                         '番号は0312345678ではなく0512345678です')
                    self.assertEqual((correction['result'], correction['revision'], correction['fields']['callback']),
                                     ('error:evidence', 1, '確認待ち: 0312345678'))
                    cropped = propose('cropped-correction', 'callback', 'set', '0312345678', 1, '0312345678')
                    self.assertEqual((cropped['result'], cropped['revision'], cropped['fields']['callback']),
                                     ('error:evidence', 1, '確認待ち: 0312345678'))
                    replacement = propose('correction-replacement', 'callback', 'set', '0512345678', 1, '0512345678')
                    self.assertEqual((replacement['status'], replacement['revision'], replacement['fields']['callback']),
                                     ('applied', 2, '確認待ち: 0512345678'))
                    say('正しい番号を伺います', 'assistant')
                    corrected = 'ゼロヨン、イチ、ニイ、サン、ヨン、ゴウ、ロク、ナナ、ハチ'
                    say('訂正します、番号は' + corrected + 'です')
                    fixed = propose('corrected-number', 'callback', 'set', '0412345678', 2, corrected)
                    self.assertEqual((fixed['status'], fixed['revision'], fixed['fields']['callback']),
                                     ('applied', 3, '確認待ち: 0412345678'))
                    say('番号をもう一度伺います', 'assistant')
                    hiragana = 'ぜろろく、いち、にい、さん、よん、ごう、ろく、なな、はち'
                    say('番号は' + hiragana + 'です')
                    fixed = propose('hiragana-reading', 'callback', 'set', '0612345678', 3, hiragana)
                    self.assertEqual((fixed['status'], fixed['revision'], fixed['fields']['callback']),
                                     ('applied', 4, '確認待ち: 0612345678'))
                    self.assertEqual((console.history_save, console.reception_closing), ('not-attempted', 'idle'))
                    self.assertFalse(any(row['call_record_id'] == console.call_record_id for row in console.history_store.read()))
                    rows = list(peer.ai.reception_diagnostics)
                    if enabled:
                        confirm_rows = [row for row in rows if row['field'] == 'name' and row['operation'] == 'confirm']
                        self.assertEqual([row['output_diagnostic']['stage'] for row in confirm_rows],
                                         ['multiple-questions', 'multiple-questions', 'question-not-unique'])
                        with peer.lock:
                            fragments = {item[1]: item[2] for item in peer.output_timeline
                                         if item[0] in ('caller', 'assistant')}
                        def reconstruct(spans):
                            return ''.join(fragments[span['sequence']][span['start']:span['end']] for span in spans)
                        for row in confirm_rows[:2]:
                            detail = row['output_diagnostic']
                            self.assertEqual(reconstruct(detail['assistant_spans']), ''.join(ack) + question)
                            self.assertEqual(reconstruct(detail['question_spans']), question)
                            self.assertLessEqual(detail['output_candidate']['first'], detail['output_candidate']['last'])
                            self.assertIsNone(row['output'])  # Candidate is not delivery evidence.
                        self.assertNotIn('秘密の未発言質問', json.dumps(rows, ensure_ascii=False))
                    else:
                        self.assertEqual(rows, [])
                    captured.extend(rows)
                    response({'type': 'response.completed', 'response': {'id': 'r', 'output': []}})
                    stopped.set()
                try:
                    code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '20'],
                                                observe, stopped, reception_audit=enabled)
                    self.assertTrue(exercised)
                    self.assertEqual(code, 0, result)
                    self.assertEqual(bool(captured), enabled)
                    self.assertEqual(finished_rows, captured)
                finally:
                    if manager: manager.close()
                    caller.close()

    def test_reception_trial29_recorded_number_and_delivery_contrasts_over_websocket(self):
        """Retained trial-29 deltas/proposals; delivery counters are synthetic contrasts."""
        first = ['はい', '、え', 'っと', '、架空', 'なん', 'ですけ', 'ど', '予約', 'の', '変更', 'を',
                 'お願い', 'したく', 'て', '、名前', 'は', '架', '空', 'の', '鈴木', 'です', '折り',
                 '返し', 'は', '架', '空の', '番号', 'で', '、零', '、九', '、零', 'の', '後', '、二',
                 '四', '、六', '八', '、一', '三', '、五', '、七', 'です', '。急ぎ', 'じゃ', 'ない',
                 'ので', '再', '来', '週あ', 'たりで', '大', '丈夫', 'です', '。聞', 'こえ', 'にく',
                 'かった', 'ところ', 'があ', 'れば', 'その', 'まま', '言って', 'ください', 'ね']
        second = ['はい', '、架', '空', 'なん', 'ですけ', 'ど', '、来', '週', 'の', '水', '曜日の',
                  '予約', 'を', '、木', '曜日', 'にず', 'ら', 'した', 'い', 'という', '相談', 'です',
                  '。えー', 'っと', '、実', '際', 'の', '予約', 'は', 'ない', 'ので', '架', '空',
                  'として', '扱', 'って', 'ください', '。聞', 'き', '取り', 'づら', 'かったら', 'その',
                  'まま止', 'めて', 'ください', 'ね', '。番号', 'は', 'さっ', 'きの', '架', '空',
                  'のま', 'まで', '大', '丈夫', 'です']
        question_parts = ['はい、', '承', '知', 'しました', '。', 'ありがとうございます', '、', '架', '空',
                          'の', 'ご', '相談', 'として', '承', 'りました', '。', '実', '際', 'の予約', 'が',
                          'ない', 'との', 'こと', 'です', 'ので', '、', '変更', '手', '続', 'き', 'は', 'でき',
                          'ません', '。', '架空', 'のご', '希望', 'として', '、', '来', '週', '水', '曜日',
                          'から', '木', '曜日', 'への', '変更', '予定', '、', 'という', '理解', 'でよ',
                          'ろしい', 'です', 'か', '。']
        answer = ['はい', '、その', '架', '空', 'の', '相談', 'としての', '理解', 'で合', 'っています',
                  '。実', '際', 'の', '手', '続', 'きは', '不要', 'です', '。ここ', 'までの', '内容',
                  'で', '架', '空', 'として', '控', 'えても', 'らえ', 'れば', '十分', 'です', '。聞',
                  'こえな', 'かった', 'ところ', 'がな', 'け', 'れば', 'それ', 'で終', 'わり', 'で', '大丈夫です']
        for case, enabled in (('prose-particle', True), ('prose-word', False),
                              ('number-full', True), ('number-digits', False),
                              ('delivery-changed', True), ('delivery-stable', True)):
            with self.subTest(case=case, captured_audit=enabled):
                caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
                commands, captured, finished_rows = [], [], []
                def observe(stage, console):
                    nonlocal manager, exercised
                    if stage == 'finished' and console.summary:
                        finished_rows.extend(console.summary['reception_diagnostics'])
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                        manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                                       Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
                    if not (console.call and not exercised and console.call['ai'].input_sent > 3):
                        return
                    exercised = True
                    peer = console.call['ai']
                    # The call retains its original audit setting, not this later UI change.
                    console.reception_audit_enabled = not enabled
                    lab.wait_for(lambda: console.media()['greeting_done'] == 'true', 5, 'fixture greeting did not finish')
                    engine, original = peer.server.engine, peer.server.engine.send
                    engine.stop.set(); engine.thread.join(timeout=1)
                    def capture(message):
                        commands.append(json.loads(message)); original(message)
                    engine.send = capture
                    def emit(event): engine.emit(event)
                    def response(event): emit({'type': 'response.event', 'delegation_id': 'trial29-replay', 'event': event})
                    def say_chunks(chunks, speaker='caller'):
                        received, before = peer.ai.transcript_count, peer.output_to_bridge_bytes
                        for i, chunk in enumerate(chunks):
                            emit({'type': 'session.input_transcript.delta' if speaker == 'caller' else 'session.output_transcript.delta',
                                  'delta': chunk, 'start_ms': 1, 'end_ms': 2})
                            if i % 8 == 7:
                                lab.wait_for(lambda: peer.ai.transcript_count >= received + i + 1, 4, 'fragment stream stalled')
                        lab.wait_for(lambda: peer.ai.transcript_count >= received + len(chunks), 4, 'fragment stream incomplete')
                        if speaker == 'assistant':
                            emit({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\x80' * 160).decode()})
                            lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, 'question audio not forwarded')
                            time.sleep(.12)
                    def propose(tool, field, operation, value, revision, evidence, question=''):
                        args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=question)
                        response({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': tool,
                                  'name': 'propose_reception_update', 'arguments': json.dumps(args, ensure_ascii=False)}})
                        def found():
                            return next((json.loads(c['item']['output']) for c in commands
                                         if c.get('item', {}).get('call_id') == tool), None)
                        lab.wait_for(lambda: found() is not None, 5, 'missing reception output')
                        return found()
                    emit({'type': 'session.delegation.created', 'delegation': {'id': 'trial29-replay', 'target': 'responses'}})
                    response({'type': 'response.created', 'response': {'id': 'r'}})
                    say_chunks(first); say_chunks(['はい、承知しました。確認しますね。'], 'assistant')
                    self.assertEqual(propose('name', 'name', 'set', '鈴木', 0, '名前は架空の鈴木です')['status'], 'applied')
                    self.assertEqual(propose('purpose', 'purpose', 'set', '予約の変更', 0, '予約の変更をお願いしたくて')['status'], 'applied')
                    extra = '急ぎじゃないので再来週あたりで大丈夫'
                    self.assertEqual(propose('extra', 'purpose', 'append', extra, 1, extra)['status'], 'applied')
                    if case.startswith('prose'):
                        # A synthetic follow-up distinguishes a digit reading
                        # from prose beginning with a kana digit's spelling.
                        prose, wrong = (
                            ('番号は0312345678の後に内線123を押してください', '03123456782')
                            if case == 'prose-particle' else
                            ('番号は0312345678の後、ご連絡をお願いします', '03123456785'))
                        say_chunks([prose])
                        rejected = propose('prose-not-digit', 'callback', 'set', wrong, 0, prose)
                        self.assertEqual((rejected['status'], rejected['result'], rejected['revision'], rejected['fields']),
                                         ('rejected', 'error:evidence', 0,
                                          {'name': '確認待ち: 鈴木', 'purpose': '確認待ち: 予約の変更、' + extra,
                                           'callback': '未取得'}))
                        actual = propose('number-before-prose', 'callback', 'set', '0312345678', 0, prose)
                        self.assertEqual((actual['status'], actual['result'], actual['revision'], actual['fields']['callback']),
                                         ('applied', 'applied:1:pending:0312345678', 1, '確認待ち: 0312345678'))
                        number_question = '番号は0312345678でよろしいですか。'
                        say_chunks([number_question], 'assistant'); say_chunks(['はい、そうです'])
                        confirmed = propose('actual-number-confirm', 'callback', 'confirm', '0312345678', 1,
                                            'はい、そうです', number_question)
                        self.assertEqual((confirmed['status'], confirmed['fields'], confirmed['history_save'],
                                          confirmed['reception_complete']),
                                         ('applied', {'name': '確認待ち: 鈴木', 'purpose': '確認待ち: 予約の変更、' + extra,
                                                      'callback': '確認済み: 0312345678'}, 'not-attempted', False))
                        self.assertIsNone(console.reception_finish_request)
                    elif case.startswith('number'):
                        full = '折り返しは架空の番号で、零、九、零の後、二四、六八、一三、五、七です'
                        for tool, value, evidence in (
                            ('wrong', '09024681358', full),
                            ('partial', '0902468135', '零、九、零の後、二四、六八、一三、五')):
                            out = propose(tool, 'callback', 'set', value, 0, evidence)
                            self.assertEqual((out['status'], out['result'], out['revision'], out['fields']['callback']),
                                             ('rejected', 'error:evidence', 0, '未取得'))
                        quote = full if enabled else '零、九、零の後、二四、六八、一三、五、七'
                        out = propose('recorded-number', 'callback', 'set', '09024681357', 0, quote)
                        self.assertEqual((out['status'], out['result'], out['revision'], out['fields']['callback']),
                                         ('applied', 'applied:1:pending:09024681357', 1, '確認待ち: 09024681357'))
                        self.assertEqual((out['fields']['name'], out['fields']['purpose'], out['history_save'], out['reception_complete']),
                                         ('確認待ち: 鈴木', '確認待ち: 予約の変更、' + extra, 'not-attempted', False))
                        # Synthetic follow-up: the same reading must bind to this
                        # number in a confirmation, then remain safe on correction.
                        number_question = '番号は零、九、零の後、二四、六八、一三、五、七でよろしいですか。'
                        say_chunks([number_question], 'assistant'); say_chunks(['はい、合っています。お願いします'])
                        confirmed = propose('number-confirm', 'callback', 'confirm', '09024681357', 1,
                                            'はい、合っています。お願いします', number_question)
                        self.assertEqual((confirmed['status'], confirmed['fields']['callback'], confirmed['history_save']),
                                         ('applied', '確認済み: 09024681357', 'not-attempted'))
                        say_chunks(['番号を再確認します。'], 'assistant')
                        old = '零、九、零の後、二四、六八、一三、五、七'
                        new = '零、九、零の後、二四、六八、一三、五、八'
                        say_chunks(['訂正します、番号は' + old + 'ではなく' + new + 'です'])
                        rejected = propose('old-number-after-correction', 'callback', 'set', '09024681357', 1, old)
                        self.assertEqual((rejected['result'], rejected['revision'], rejected['fields']['callback']),
                                         ('error:evidence', 1, '確認済み: 09024681357'))
                        corrected = propose('corrected-number', 'callback', 'set', '09024681358', 1, new)
                        self.assertEqual((corrected['status'], corrected['revision'], corrected['fields']['callback']),
                                         ('applied', 2, '確認待ち: 09024681358'))
                    else:
                        say_chunks(second)
                        extra1 = '来週の水曜日の予約を、木曜日にずらしたい'
                        extra2 = '実際の予約はないので架空として扱ってください'
                        self.assertEqual(propose('extra1', 'purpose', 'append', extra1, 2, extra1)['status'], 'applied')
                        self.assertEqual(propose('extra2', 'purpose', 'append', extra2, 3, extra2)['status'], 'applied')
                        # Only these counters are synthetic; original before/after snapshots were not retained.
                        health = {'kind': 'external-pcm', 'healthy': True, 'discard': (10, 0, 0, 0), 'output_forwarded': 100}
                        peer.delivery_health = lambda: dict(health)
                        say_chunks(question_parts, 'assistant')
                        health['output_forwarded'] = 101
                        health['discard'] = (11 if case == 'delivery-changed' else 10, 0, 0, 0)
                        say_chunks(answer)
                        say_chunks(['かし', 'こまり', 'ました', '、', '少', 'し', '確認', 'します', 'ね', '。'], 'assistant')
                        # The proposal value was not retained: use the observed revision-4 field as a labelled contrast.
                        target = '予約の変更、' + extra + '、' + extra1 + '、' + extra2
                        question = '架空のご希望として、来週水曜日から木曜日への変更予定、という理解でよろしいですか。'
                        out = propose('recorded-confirm', 'purpose', 'confirm', target, 4,
                                      'その架空の相談としての理解で合っています', question)
                        self.assertEqual((out['status'], out['result'], out['revision'], out['fields']['purpose']),
                                         ('rejected', 'error:confirmation-evidence', 4, '確認待ち: ' + target))
                        detail = peer.ai.reception_diagnostics[-1]['output_diagnostic']
                        self.assertEqual(detail['stage'], 'delivery-changed' if case == 'delivery-changed' else 'rust-rejected')
                        if case == 'delivery-stable':
                            self.assertEqual(detail['rust_result'], 'error:confirmation-evidence')
                        self.assertIsNone(peer.ai.reception_diagnostics[-1]['output'])
                    self.assertEqual((console.history_save, console.reception_closing), ('not-attempted', 'idle'))
                    self.assertFalse(any(row['call_record_id'] == console.call_record_id for row in console.history_store.read()))
                    rows = list(peer.ai.reception_diagnostics)
                    self.assertEqual(bool(rows), enabled)
                    if case == 'number-full':
                        recorded = next(row for row in rows if row['field'] == 'callback' and
                                        row['operation'] == 'set' and row['outcome'] == 'applied')
                        self.assertEqual(recorded['proposal_revision'], 0)
                        fragments = {item[1]: item[2] for item in peer.output_timeline if item[0] in ('caller', 'assistant')}
                        self.assertEqual(''.join(fragments[s['sequence']][s['start']:s['end']] for s in recorded['evidence_spans']), full)
                    captured.extend(rows)
                    response({'type': 'response.completed', 'response': {'id': 'r', 'output': []}})
                    stopped.set()
                try:
                    code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '20'],
                                                observe, stopped, reception_audit=enabled)
                    self.assertTrue(exercised)
                    self.assertEqual(code, 0, result)
                    self.assertEqual(finished_rows, captured)
                finally:
                    if manager: manager.close()
                    caller.close()

    def test_reception_trial19_reading_and_opt_in_diagnostics_over_websocket(self):
        """Retained trial-19 STT, with explicitly synthetic proposals and contrasts."""
        for enabled in (False, True):
            with self.subTest(captured_audit=enabled):
                caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
                commands, captured, finished_rows = [], [], []
                def observe(stage, console):
                    nonlocal manager, exercised
                    if stage == 'finished' and console.summary:
                        finished_rows.extend(console.summary['reception_diagnostics'])
                        self.assertNotIn('reception_diagnostics', console.status()['summary'])
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                        manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                                       Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
                    if not (console.call and not exercised and console.call["ai"].input_sent > 3):
                        return
                    exercised = True
                    peer = console.call["ai"]
                    # Editing a later setting must not change this call's mode.
                    console.reception_audit_enabled = not enabled
                    lab.wait_for(lambda: console.media()["greeting_done"] == "true", 5, "fixture greeting did not finish")
                    engine, original = peer.server.engine, peer.server.engine.send
                    engine.stop.set(); engine.thread.join(timeout=1)
                    def capture(message):
                        commands.append(json.loads(message)); original(message)
                    engine.send = capture
                    def emit(event): engine.emit(event)
                    def response(event): emit({"type": "response.event", "delegation_id": "trial19-observed-text", "event": event})
                    def say_chunks(chunks, speaker="caller"):
                        received, before = peer.ai.transcript_count, peer.output_to_bridge_bytes
                        for chunk in chunks:
                            emit({"type": "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta",
                                  "delta": chunk, "start_ms": 1, "end_ms": 2})
                        lab.wait_for(lambda: peer.ai.transcript_count >= received + len(chunks), 4, "fragment stream incomplete")
                        if speaker == "assistant":
                            emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 160).decode()})
                            lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "question audio not forwarded")
                            time.sleep(.12)
                    def say(text, speaker="caller"): say_chunks([text], speaker)
                    def propose(tool, field, operation, value, revision, evidence, question=""):
                        args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=question)
                        response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": tool,
                                  "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})
                        def found():
                            return next((json.loads(c["item"]["output"]) for c in commands
                                         if c.get("item", {}).get("call_id") == tool), None)
                        lab.wait_for(lambda: found() is not None, 5, "missing reception output")
                        return found()
                    emit({"type": "session.delegation.created", "delegation": {"id": "trial19-observed-text", "target": "responses"}})
                    response({"type": "response.created", "response": {"id": "r"}})
                    # Actual STT deltas 262-291; the selected quote/proposal is
                    # synthetic because the original proposal was not saved.
                    parts = ['失', '礼', '、架空', 'の', '番号で', '最後', 'に', 'もう一', 'つ', '『に', '』が',
                             '入', 'ります', '。れい', 'きゅう', 'れい', '、いち', 'いち', 'いち', 'い', 'ち',
                             '、にい', 'にい', 'に', 'い', 'です', '。急', 'ぎ', 'では', 'ありません']
                    raw = 'れいきゅうれい、いちいちいちいち、にいにいにい'
                    say_chunks(parts)
                    first = propose('synthetic-raw', 'callback', 'set', raw, 0, raw)
                    self.assertEqual((first['status'], first['fields']['callback']), ('applied', '確認待ち: 0901111222'))
                    # Synthetic mismatch: this value is real caller text, but
                    # it is not in the selected quote and cannot set purpose.
                    mismatch = propose('synthetic-purpose-mismatch', 'purpose', 'set', '失礼', 0, raw)
                    self.assertEqual((mismatch['result'], mismatch['fields']['purpose']), ('error:evidence', '未取得'))
                    # The actual question describes eleven digits, not the ten
                    # supported by this STT. A yes must not create the missing 2.
                    question = '折り返し先は試験用の架空番号として、090-1111-2222でよろしいでしょうか?はい、急ぎではないとのことですね。'
                    answer = 'はい、その内容で大丈夫です。架空の田中で、サイト更新の相談として控えてもらえればOKです'
                    say(question, 'assistant'); say(answer)
                    rejected = propose('synthetic-wrong-confirm', 'callback', 'confirm', '0901111222', 1, answer, question)
                    self.assertEqual((rejected['result'], rejected['fields']['callback']),
                                     ('error:confirmation-evidence', '確認待ち: 0901111222'))
                    # Even an explicit yes to these ten digits must not make an
                    # incomplete 090 mobile number an established callback.
                    incomplete = '折り返し先は0901111222でよろしいですか'
                    say(incomplete, 'assistant'); say('はい、そうです')
                    rejected = propose('synthetic-incomplete-confirm', 'callback', 'confirm', '0901111222', 1,
                                       'はい、そうです', incomplete)
                    self.assertEqual((rejected['result'], rejected['fields']['callback']),
                                     ('error:confirmation-evidence', '確認待ち: 0901111222'))
                    self.assertEqual((console.history_save, console.reception_closing), ('not-attempted', 'idle'))
                    self.assertFalse(any(record['call_record_id'] == console.call_record_id
                                         for record in console.history_store.read()))
                    # Different evidence/value is a synthetic pre-Rust timeout;
                    # no arbitrary unmatched model text may enter diagnostics.
                    missing = propose('synthetic-missing', 'purpose', 'set', '秘密の候補', 0, '秘密の未発言引用')
                    self.assertEqual((missing['status'], missing['reason']), ('rejected', 'caller evidence timeout'))
                    # Synthetic contrast: only an actually supplied fourth にい
                    # supports the eleven-digit candidate.
                    say('では番号を訂正します', 'assistant')
                    longer = raw + 'にい'
                    say('番号は' + longer + 'です')
                    accepted = propose('synthetic-eleven-digits', 'callback', 'set', '09011112222', 1, longer)
                    self.assertEqual((accepted['status'], accepted['fields']['callback']),
                                     ('applied', '確認待ち: 09011112222'))
                    correct = '折り返し先は090-1111-2222でよろしいですか'
                    say(correct, 'assistant'); say('はい、09011112222です')
                    confirmed = propose('synthetic-valid-confirm', 'callback', 'confirm', '09011112222', 2,
                                        'はい、09011112222です', correct)
                    self.assertEqual((confirmed['status'], confirmed['fields']['callback']),
                                     ('applied', '確認済み: 09011112222'))
                    self.assertFalse(confirmed.get('reception_complete', False))
                    self.assertFalse(any(record['call_record_id'] == console.call_record_id
                                         for record in console.history_store.read()))
                    rows = list(peer.ai.reception_diagnostics)
                    if enabled:
                        self.assertEqual(len(rows), 7)
                        first_row = rows[0]
                        self.assertEqual(first_row['value'], {'kind': 'evidence-offset', 'start': 0, 'end': len(raw)})
                        self.assertEqual(first_row['evidence_match'], 'unique')
                        self.assertEqual(len(first_row['evidence_spans']), 12)
                        fragments = {part['arrival_sequence']: part['text'] for part in peer.ai.transcript_snapshot()}
                        def reconstruct(spans):
                            return ''.join(fragments[span['sequence']][span['start']:span['end']] for span in spans)
                        self.assertEqual(reconstruct(first_row['evidence_spans']), raw)
                        self.assertEqual(first_row['callback_after'], '0901111222')
                        self.assertEqual((first_row['before']['callback'], first_row['after']['callback']),
                                         ({'state': 'missing', 'revision': 0}, {'state': 'pending', 'revision': 1}))
                        self.assertEqual(rows[1]['value']['kind'], 'caller-spans')
                        self.assertEqual(reconstruct(rows[1]['value']['spans']), '失礼')
                        self.assertEqual((rows[1]['outcome'], rows[1]['value_in_evidence']), ('error:evidence', False))
                        self.assertEqual(rows[3]['outcome'], 'error:confirmation-evidence')
                        self.assertEqual(rows[3]['output']['output_state'], 'sent-to-audiosocket')
                        self.assertEqual(reconstruct(rows[3]['output']['question_spans']), incomplete)
                        interval = rows[3]['output']
                        self.assertEqual(lab.send_control(console.call['control_port'],
                            f"ROUTPUT {console.reception_identity} {interval['output_first']} {interval['output_last']}"), 'output:sent')
                        self.assertEqual((rows[4]['reason'], rows[4]['evidence_match'], rows[4]['value']['kind']),
                                         ('caller evidence timeout', 'unmatched', 'not-retained'))
                        self.assertEqual(rows[5]['value'], {'kind': 'callback-digits', 'value': '09011112222'})
                        self.assertEqual((rows[6]['before']['callback']['state'], rows[6]['after']['callback']['state']),
                                         ('pending', 'confirmed'))
                        self.assertEqual(rows[6]['output']['output_state'], 'sent-to-audiosocket')
                        self.assertNotIn('秘密の', json.dumps(rows, ensure_ascii=False))
                    else:
                        self.assertEqual(rows, [])
                    captured.extend(rows)
                    response({"type": "response.completed", "response": {"id": "r", "output": []}})
                    stopped.set()
                try:
                    code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "20"],
                                                observe, stopped, reception_audit=enabled)
                    self.assertTrue(exercised)
                    self.assertEqual(code, 0, result)
                    self.assertEqual(bool(captured), enabled)
                    self.assertEqual(finished_rows, captured)
                finally:
                    if manager: manager.close()
                    caller.close()

    def test_reception_diagnostic_setup_retains_captured_mode(self):
        import api_setup
        for enabled in (False, True):
            with self.subTest(captured_audit=enabled):
                setup = SimpleNamespace(lock=threading.RLock(), current=None, phase='starting', observer=None,
                                        stop_event=threading.Event(), history_store=None)
                opts = SimpleNamespace(incoming_managed_audio=False, incoming_reception_audit=enabled)
                rows = [{'field': 'callback', 'value': {'kind': 'callback-digits', 'value': '09011112222'}}]
                console = SimpleNamespace(summary={'reception_audit': [], 'reception_diagnostics': rows},
                                          cancel=threading.Event(), status=lambda: {})
                result = {'reason': 'test-stop', 'finalization': 'closed', 'channel_end_confirmed': True,
                          'owned_pbx_stopped': True}
                def runner(*_args, observer, **_kwargs):
                    opts.incoming_reception_audit = not enabled
                    observer('finished', console)
                    return result
                with patch.object(api_setup.live_trial, 'run', side_effect=runner):
                    api_setup.TrialSetup._run(setup, opts, SimpleNamespace(clear=lambda: None), None)
                self.assertEqual('reception_diagnostics' in setup.result, enabled)
                if enabled:
                    self.assertEqual(setup.result['reception_diagnostics'], rows)
                    rows.clear()
                    self.assertEqual(len(setup.result['reception_diagnostics']), 1)

    def test_incoming_managed_audio_fault_propagates_to_terminal_history(self):
        caller, manager, signalled, stopped, stores = AudioCaller(), None, False, threading.Event(), []
        def observe(stage, console):
            nonlocal manager, signalled
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if console.call and not signalled:
                signalled = True
                stores.append(console.history_store)
                console.note_media_failure('managed-audio', 'managed-audio-failed')
                console.managed_audio_failed = True
                # An actual fault observed before a nominal end must win,
                # including in the persisted terminal history.
                with console.action_lock:
                    console.request_finish('local-end', 'console-action')
                stopped.set()
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "15"], observe, stopped)
            self.assertTrue(signalled)
            self.assertEqual((code, result['reason'], result['end_reason']), (1, 'media-fault', 'media-fault'))
            saved = stores[0].read()[0]
            self.assertEqual(saved['end_status'], 'fault')
            diagnostic = result['media_diagnostic']
            self.assertEqual(saved['media_diagnostic'], diagnostic)
            self.assertEqual(diagnostic['first_error']['source'], 'managed-audio')
            self.assertEqual(diagnostic['end_request']['source'], 'console-action')
            self.assertEqual(diagnostic['end_request']['reason'], 'local-end')
            self.assertEqual(diagnostic['connection_generation'], result['channel_observation']['connection_generation'])
            self.assertLessEqual(diagnostic['first_error']['monotonic_ms'], diagnostic['end_request']['monotonic_ms'])
            self.assertIsNotNone(diagnostic['live_queue'])
        finally:
            if manager: manager.close()
            caller.close()

    def test_incoming_live_send_root_fault_diagnostic_over_public_path(self):
        """An input-send failure with zero queue drops retains only safe metadata."""
        caller, manager, injected, consoles = AudioCaller(), None, False, []
        marker = 'synthetic-private-error-must-not-be-recorded'
        def observe(stage, console):
            nonlocal manager, injected
            if not consoles: consoles.append(console)
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                               Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
            if console.call and console.call['ai'].input_sent > 3 and not injected:
                injected = True
                def fail(_pcm):
                    try:
                        raise ConnectionResetError(104, marker)
                    except ConnectionResetError as cause:
                        raise OSError(marker) from cause
                console.call['ai'].ai.append_audio = fail
        try:
            code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '15'], observe)
            self.assertTrue(injected)
            self.assertEqual((code, result['reason'], result['end_reason']), (1, 'media-fault', 'media-fault'))
            diagnostic = result['media_diagnostic']
            first = diagnostic['first_error']
            self.assertEqual((first['source'], first['code'], first['error_class'], first['cause_class']),
                             ('live-peer', 'live-input-send', 'OSError', 'ConnectionResetError'))
            self.assertEqual(first['cause_errno'], 104)
            self.assertEqual(first['live_queue']['dropped'], 0)
            self.assertGreater(first['live_queue']['input_sent'], 0)
            self.assertIsNotNone(first['live_queue']['last_input_sent_ms'])
            self.assertEqual(diagnostic['end_request']['source'], 'media-monitor')
            self.assertLessEqual(first['monotonic_ms'], diagnostic['end_request']['monotonic_ms'])
            self.assertEqual(consoles[0].history_store.read()[0]['media_diagnostic'], diagnostic)
            self.assertNotIn(marker, json.dumps(result, ensure_ascii=False))
            self.assertNotIn(marker, json.dumps(consoles[0].history_store.read(), ensure_ascii=False))
            invalid = json.loads(json.dumps(consoles[0].history_store.read()[0]))
            invalid['media_diagnostic']['first_error']['code'] = marker
            with self.assertRaises(ValueError):
                consoles[0].history_store._validate(invalid)
        finally:
            if manager: manager.close()
            caller.close()

    def test_incoming_live_receive_fault_safe_classification_public_and_history(self):
        """A real fixture wire error is classified before the route is gated."""
        caller, manager, injected, consoles, snapshots = AudioCaller(), None, False, [], []
        marker = 'synthetic-private-provider-code-and-message'
        def observe(stage, console):
            nonlocal manager, injected
            if not consoles: consoles.append(console)
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                               Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
            if console.call and console.call['ai'].input_sent > 3 and not injected:
                injected = True
                peer = console.call['ai']
                peer.ai.append_instructions('fixture', marker)
                # An account error still stops the reception (others are recorded and go on).
                peer.server.engine.emit({'type': 'error', 'event_id': marker,
                    'error': {'type': 'authentication_error', 'code': marker, 'message': marker, 'param': marker,
                              'client_event_id': marker}})
                lab.wait_for(lambda: not peer.active, 3, 'Live receive fault did not gate route')
                snapshots.append(console.status())
                self.assertFalse(peer.ai.audio_enabled)
                self.assertTrue(peer.sender_stopped.is_set())
        try:
            code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '15'], observe)
            self.assertTrue(injected)
            self.assertEqual((code, result['reason'], result['end_reason']), (1, 'media-fault', 'media-fault'))
            diagnostic = result['media_diagnostic']
            first = diagnostic['first_error']
            self.assertEqual((first['source'], first['code'], first['error_class'], first['cause_class']),
                             ('live-peer', 'live-receive', 'RuntimeError', 'RuntimeError'))
            self.assertEqual(first['live_receive'], {'branch': 'server_error', 'server_code': 'other',
                'client_command': 'session.instructions.append',
                'client_reference': 'matched',
                'state': 'active', 'delegation_mode': 'responses', 'audio_enabled': True,
                'audio_gated': False, 'pending_count': 0,
                # Not a token-shaped code, and an ID-like message: neither is kept.
                'server_error': {'type': 'authentication_error', 'code': None, 'message': '[id]'}})
            self.assertEqual(first['live_queue']['capacity'], 25)
            self.assertEqual(first['live_queue']['dropped'], 0)
            self.assertLessEqual(first['monotonic_ns'], diagnostic['end_request']['monotonic_ns'])
            self.assertEqual(diagnostic['end_request']['source'], 'media-monitor')
            saved = consoles[0].history_store.read()[0]
            self.assertEqual(saved['media_diagnostic'], diagnostic)
            self.assertEqual((saved['end_reason'], saved['end_status']), ('media-fault', 'fault'))
            for obj in (snapshots, result, saved):
                self.assertNotIn(marker, json.dumps(obj, ensure_ascii=False))
            # The setup result is a detached projection, independent of a
            # later change to this call's reception-audit setting.
            import api_setup
            for captured_audit in (False, True):
                setup = SimpleNamespace(lock=threading.RLock(), current=None, phase='starting', observer=None,
                                        stop_event=threading.Event(), history_store=None)
                opts = SimpleNamespace(incoming_managed_audio=False, incoming_reception_audit=captured_audit)
                runner_result = {'reason': 'media-fault', 'finalization': 'closed',
                                 'channel_end_confirmed': True, 'owned_pbx_stopped': True,
                                 'media_diagnostic': json.loads(json.dumps(diagnostic))}
                def runner(*_args, **_kwargs):
                    opts.incoming_reception_audit = not captured_audit
                    return runner_result
                with patch.object(api_setup.live_trial, 'run', side_effect=runner):
                    api_setup.TrialSetup._run(setup, opts, SimpleNamespace(clear=lambda: None), None)
                self.assertEqual(setup.result['media_diagnostic'], diagnostic)
                runner_result['media_diagnostic']['first_error']['live_receive']['branch'] = marker
                self.assertEqual(setup.result['media_diagnostic'], diagnostic)
                self.assertNotIn(marker, json.dumps(setup.result, ensure_ascii=False))
            # Old version-1 histories without the optional observation still read.
            old = json.loads(json.dumps(saved))
            old['media_diagnostic']['first_error']['live_receive']['server_code'] = 'unknown'
            del old['media_diagnostic']['first_error']['live_receive']['client_command']
            del old['media_diagnostic']['first_error']['live_receive']['client_reference']
            consoles[0].history_store._validate(old)
            del old['media_diagnostic']['first_error']['live_receive']
            consoles[0].history_store._validate(old)
            for key, value in [('branch', marker), ('server_code', marker), ('state', marker),
                               ('client_command', marker), ('client_reference', marker),
                               ('pending_count', True), ('audio_gated', marker)]:
                invalid = json.loads(json.dumps(saved))
                invalid['media_diagnostic']['first_error']['live_receive'][key] = value
                with self.subTest(key=key), self.assertRaises(ValueError):
                    consoles[0].history_store._validate(invalid)
        finally:
            if manager: manager.close()
            caller.close()

    def test_incoming_nested_backend_error_gates_and_reaches_public_history(self):
        """Since v0.2.17 a failed backend step is recorded and the answered call goes on."""
        caller, manager, injected, consoles = AudioCaller(), None, False, []
        stopped, seen = threading.Event(), {}
        marker = 'synthetic-private-backend-error'
        def observe(stage, console):
            nonlocal manager, injected
            if not consoles: consoles.append(console)
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                               Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
            if console.call and console.call['ai'].input_sent > 3 and not injected:
                injected = True
                peer = console.call['ai']
                peer.server.engine.emit({'type': 'response.event', 'event': {'type': 'error', 'message': marker}})
                lab.wait_for(lambda: peer.ai.live_errors or not peer.active, 3, 'backend error neither recorded nor gated')
                seen['active'] = peer.active and peer.ai.audio_enabled
                stopped.set()
        try:
            code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '15'], observe, stopped)
            self.assertTrue(injected)
            self.assertEqual(seen, {'active': True})
            self.assertEqual(code, 0, result)
            self.assertNotEqual(result['end_reason'], 'media-fault')
            diagnostic = result['media_diagnostic']
            self.assertIsNone(diagnostic['first_error'])
            self.assertEqual([e['branch'] for e in diagnostic['live_errors']], ['backend_error'])
            saved = consoles[0].history_store.read()[0]
            self.assertEqual(saved['media_diagnostic'], diagnostic)
            self.assertNotEqual(saved['end_reason'], 'media-fault')
            self.assertNotIn(marker, json.dumps((result, saved), ensure_ascii=False))
            import api_budget
            self.assertTrue(api_budget._safe_result(result)['responses_invalid_or_missing'])
        finally:
            if manager: manager.close()
            caller.close()

    def test_incoming_matched_continuation_context_reaches_result_and_history(self):
        """Only fixed send-time classes survive the public fault and history paths."""
        caller, manager, injected, consoles = AudioCaller(), None, False, []
        marker = 'synthetic-private-continuation-error'
        commands = []
        def observe(stage, console):
            nonlocal manager, injected
            if not consoles: consoles.append(console)
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                               Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
            if console.call and console.call['ai'].input_sent > 3 and not injected:
                injected = True
                peer = console.call['ai']
                engine = peer.server.engine
                original_send = engine.send
                def capture(message):
                    event = json.loads(message)
                    if event['type'] in ('response.item.create', 'response.create'):
                        commands.append(event)
                    original_send(message)
                engine.send = capture
                def response(delegation, event):
                    engine.emit({'type': 'response.event', 'delegation_id': delegation, 'event': event})
                for delegation in ('a', 'b'):
                    engine.emit({'type': 'session.delegation.created',
                                 'delegation': {'id': delegation, 'target': 'responses'}})
                    response(delegation, {'type': 'response.created', 'response': {'id': 'r' + delegation}})
                response('a', {'type': 'response.output_item.done', 'item': {'type': 'function_call',
                    'call_id': 'fixture-call', 'name': 'propose_reception_update', 'arguments': '{'}})
                response('a', {'type': 'response.completed', 'response': {'id': 'ra'}})
                lab.wait_for(lambda: any(item['type'] == 'response.create' for item in commands),
                             3, 'continuation was not sent')
                self.assertEqual([item['type'] for item in commands], ['response.item.create', 'response.create'])
                event_id = commands[-1]['event_id']
                # A fatal rejection (the account); a recoverable one keeps the
                # call (test_rejected_backend_continuation_keeps_the_answered_call).
                engine.emit({'type': 'error', 'event_id': marker,
                             'error': {'type': 'authentication_error', 'code': marker, 'message': marker,
                                       'client_event_id': event_id}})
                lab.wait_for(lambda: not peer.active, 3, 'matched continuation error did not gate')
                self.assertFalse(peer.ai.audio_enabled)
        try:
            code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '15'], observe)
            self.assertTrue(injected)
            self.assertEqual((code, result['reason'], result['end_reason']), (1, 'media-fault', 'media-fault'))
            diagnostic = result['media_diagnostic']
            detail = diagnostic['first_error']['live_receive']
            self.assertEqual((detail['server_code'], detail['client_command'], detail['client_reference']),
                             ('other', 'response.create', 'matched'))
            self.assertEqual(detail['continuation_context'], {'trigger': 'response_completed', 'calls': 'one',
                'local_results': 'all_sent', 'result_classes': 'rejected', 'other_observed_responses': 'one',
                'pending_outputs': 'none', 'prior_continuations': 'none'})
            saved = consoles[0].history_store.read()[0]
            self.assertEqual(saved['media_diagnostic'], diagnostic)
            self.assertNotIn(marker, json.dumps((result, saved), ensure_ascii=False))
            self.assertNotIn(commands[-1]['event_id'], json.dumps(diagnostic))
            self.assertNotIn('fixture-call', json.dumps(diagnostic))
            old = json.loads(json.dumps(saved))
            del old['media_diagnostic']['first_error']['live_receive']['continuation_context']
            consoles[0].history_store._validate(old)
            for field in ('trigger', 'calls', 'local_results', 'result_classes', 'other_observed_responses',
                          'pending_outputs', 'prior_continuations'):
                invalid = json.loads(json.dumps(saved))
                invalid['media_diagnostic']['first_error']['live_receive']['continuation_context'][field] = marker
                with self.subTest(field=field), self.assertRaises(ValueError):
                    consoles[0].history_store._validate(invalid)
            # The setup result must retain the observation from this call,
            # regardless of later changes to the per-call audit setting.
            import api_setup
            for captured_audit in (False, True):
                setup = SimpleNamespace(lock=threading.RLock(), current=None, phase='starting', observer=None,
                                        stop_event=threading.Event(), history_store=None)
                opts = SimpleNamespace(incoming_managed_audio=False, incoming_reception_audit=captured_audit)
                runner_result = {'reason': 'media-fault', 'finalization': 'closed', 'channel_end_confirmed': True,
                                 'owned_pbx_stopped': True, 'media_diagnostic': json.loads(json.dumps(diagnostic))}
                def runner(*_args, **_kwargs):
                    opts.incoming_reception_audit = not captured_audit
                    return runner_result
                with patch.object(api_setup.live_trial, 'run', side_effect=runner):
                    api_setup.TrialSetup._run(setup, opts, SimpleNamespace(clear=lambda: None), None)
                self.assertEqual(setup.result['media_diagnostic'], diagnostic)
                runner_result['media_diagnostic']['first_error']['live_receive']['continuation_context']['calls'] = marker
                self.assertEqual(setup.result['media_diagnostic'], diagnostic)
        finally:
            if manager: manager.close()
            caller.close()

    def test_live_writer_first_fault_precedes_peer_gate(self):
        """The actual bounded writer retains the underlying exception class."""
        peer = app.MockPeer(transport_mode='websocket')
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        original = peer.transport.connection.send
        marker = 'synthetic-private-transport-error'
        def fail_input(message):
            if json.loads(message)['type'] == 'session.input_audio.append':
                raise ConnectionResetError(104, marker)
            return original(message)
        peer.transport.connection.send = fail_input
        try:
            client.sendto(bytes(320), ('127.0.0.1', peer.port))
            lab.wait_for(lambda: not peer.active, 3, 'writer failure did not gate media')
            first = peer.transport.first_write_fault
            self.assertEqual((first['source'], first['code'], first['cause_class']),
                             ('live-transport', 'writer-failed', 'ConnectionResetError'))
            self.assertLessEqual(first['monotonic_ms'], peer.first_route_fault['monotonic_ms'])
            self.assertNotIn(marker, json.dumps(first))
        finally:
            client.close()
            peer.close()

    def test_incoming_writer_first_fault_retained_over_public_path(self):
        caller, manager, injected, consoles = AudioCaller(), None, False, []
        marker = 'synthetic-private-writer-detail'
        def observe(stage, console):
            nonlocal manager, injected
            if not consoles: consoles.append(console)
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, 'local-fixture', console.fixture_secret)
                manager.action('Originate', Channel='Local/s@denwamate-local-in/n', Application='AudioSocket',
                               Data=f'{caller.uuid},127.0.0.1:{caller.port}', Async='true', Codecs='slin')
            if console.call and console.call['ai'].input_sent > 3 and not injected:
                injected = True
                transport = console.call['ai'].transport
                original = transport.connection.send
                def fail_input(message):
                    if json.loads(message)['type'] == 'session.input_audio.append':
                        raise ConnectionResetError(104, marker)
                    return original(message)
                transport.connection.send = fail_input
        try:
            code, result = self.execute(['--accept', '--wait-seconds', '5', '--max-elapsed', '15'], observe)
            self.assertTrue(injected)
            self.assertEqual((code, result['reason'], result['end_reason']), (1, 'media-fault', 'media-fault'))
            diagnostic = result['media_diagnostic']
            first = diagnostic['first_error']
            self.assertEqual((first['source'], first['code'], first['cause_class'], first['cause_errno']),
                             ('live-transport', 'writer-failed', 'ConnectionResetError', 104))
            self.assertGreater(diagnostic['live_queue']['input_sent'], 0)
            self.assertLessEqual(first['monotonic_ns'], diagnostic['end_request']['monotonic_ns'])
            self.assertEqual(consoles[0].history_store.read()[0]['media_diagnostic'], diagnostic)
            self.assertNotIn(marker, json.dumps(result, ensure_ascii=False))
        finally:
            if manager: manager.close()
            caller.close()

    def test_reception_question_audio_binding_over_websocket(self):
        caller, manager, exercised, stopped = AudioCaller(), None, False, threading.Event()
        commands, audit = [], []
        def observe(stage, console):
            nonlocal manager, exercised
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if console.call and not exercised and console.call["ai"].input_sent > 3:
                exercised = True
                peer = console.call["ai"]
                lab.wait_for(lambda: console.media()["greeting_done"] == "true", 5, "fixture greeting did not finish")
                engine, original = peer.server.engine, peer.server.engine.send
                engine.stop.set()
                engine.thread.join(timeout=1)
                def capture(message):
                    commands.append(json.loads(message))
                    original(message)
                engine.send = capture
                def emit(event): engine.emit(event)
                def response(event): emit({"type": "response.event", "delegation_id": "question-audio", "event": event})
                def say(text, speaker="caller"):
                    emit({"type": "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta",
                          "delta": text, "start_ms": 1, "end_ms": 2})
                def audio(samples=160):
                    emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * samples).decode()})
                def propose(tool, field, operation, value, revision, evidence, question=""):
                    args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=question)
                    response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": tool,
                             "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})
                def output(tool):
                    def found():
                        return next((json.loads(item["item"]["output"]) for item in commands
                                     if item.get("item", {}).get("call_id") == tool), None)
                    lab.wait_for(lambda: found() is not None, 5, f"missing output {tool}")
                    return found()
                def spoken_question(text):
                    before = peer.output_to_bridge_bytes
                    say(text, "assistant")
                    audio()
                    lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "question audio was not forwarded")
                    time.sleep(0.12)  # Let the real 20 ms bridge write drain.

                emit({"type": "session.delegation.created", "delegation": {"id": "question-audio", "target": "responses"}})
                response({"type": "response.created", "response": {"id": "r"}})
                say("青木です")
                propose("name-set", "name", "set", "青木", 0, "青木です")
                self.assertEqual(output("name-set")["status"], "applied")
                say("はい、青木です")
                propose("unlinked-explicit", "name", "confirm", "青木", 1, "はい、青木です")
                self.assertEqual(output("unlinked-explicit")["result"], "error:confirmation-evidence")
                question = "お名前は青木でよろしいですか"
                # The earlier purpose statement was sent, but the actual name
                # question was text-only. Its audio must not be borrowed.
                earlier = "ご相談内容は、会計ソフトの設定についてとのことですね。"
                spoken_question(earlier)
                say("確認ですが、" + question, "assistant")
                say("合っています")
                propose("earlier-purpose-audio", "name", "confirm", "青木", 1, "合っています", earlier)
                self.assertEqual(output("earlier-purpose-audio")["result"], "error:confirmation-evidence")
                self.assertEqual(console.read_reception(console.call["control_port"])["fields"]["name"]["state"], "pending")
                spoken_question("少々お待ちください")
                say(question, "assistant")
                say("はい、そうです")
                propose("preceding-unrelated-audio", "name", "confirm", "青木", 1, "はい、そうです", question)
                self.assertEqual(output("preceding-unrelated-audio")["result"], "error:confirmation-evidence")
                self.assertEqual(console.read_reception(console.call["control_port"])["fields"]["name"]["state"], "pending")
                other_question = "青木さん、ご用件は見積もりですか"
                spoken_question(other_question)
                say("ええ")
                propose("address-is-not-target", "name", "confirm", "青木", 1, "ええ", other_question)
                self.assertEqual(output("address-is-not-target")["result"], "error:confirmation-evidence")
                multiple_questions = question + "？折り返しは必要ですか？"
                spoken_question(multiple_questions)
                say("その通りです")
                propose("two-questions", "name", "confirm", "青木", 1, "その通りです", question + "？")
                self.assertEqual(output("two-questions")["result"], "error:confirmation-evidence")
                quoted_question = "お名前は『青木』でよろしいですか"
                spoken_question(quoted_question)
                say("はい、架空の青木で大丈夫ですが番号は違います")
                propose("quoted-with-correction", "name", "confirm", "青木", 1,
                        "はい、架空の青木で大丈夫ですが番号は違います", quoted_question)
                self.assertEqual(output("quoted-with-correction")["result"], "error:confirmation-evidence")
                question += "？"
                before = peer.output_to_bridge_bytes
                say(question[:6], "assistant")
                audio()
                say(question[6:], "assistant")
                audio()
                lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "streamed question output missing")
                time.sleep(0.12)
                say("はい、その内容で合っています。お願いします")
                propose("natural-name", "name", "confirm", "青木", 1, "はい、その内容で合っています。お願いします", question)
                accepted = output("natural-name")
                self.assertEqual((accepted["status"], accepted["fields"]["name"]), ("applied", "確認済み: 青木"),
                                 accepted)
                record = next(item["confirmation"] for item in peer.ai.reception_audit if item["tool_call_id"] == "natural-name")
                self.assertEqual(record["output_state"], "sent-to-audiosocket")
                self.assertEqual((record["field"], record["value"], record["revision"]), ("name", "青木", 1))
                self.assertTrue(record["question_spans"] and record["answer_spans"])

                say("番号は09012345678です")
                propose("number-set", "callback", "set", "09012345678", 0, "番号は09012345678です")
                self.assertEqual(output("number-set")["status"], "applied")
                number_question = "番号は09012345678でよろしいですか"
                unrelated = "09012345678への折り返しですね。お名前は青木でよろしいですか"
                spoken_question(unrelated)
                say("はい、合っています")
                propose("number-mentioned-in-name-question", "callback", "confirm", "09012345678", 1,
                        "はい、合っています", unrelated)
                self.assertEqual(output("number-mentioned-in-name-question")["result"], "error:confirmation-evidence")
                spoken_question(number_question)
                say("はい、そうです")
                propose("split-correction", "callback", "confirm", "09012345678", 1, "はい、そうです", number_question)
                time.sleep(0.1)
                say("、ただ最後は9です")
                self.assertEqual(output("split-correction")["result"], "error:confirmation-evidence")
                say(number_question, "assistant")
                say("その通りです")
                propose("no-audio", "callback", "confirm", "09012345678", 1, "その通りです", number_question)
                self.assertEqual(output("no-audio")["result"], "error:confirmation-evidence")
                spoken_question(number_question)
                say("はい、ただ最後は9です")
                propose("correction", "callback", "confirm", "09012345678", 1, "はい、ただ最後は9です", number_question)
                self.assertEqual(output("correction")["result"], "error:confirmation-evidence")
                spoken_question("他にご用件はありますか")
                say("ええ")
                propose("other-question", "callback", "confirm", "09012345678", 1, "ええ", "他にご用件はありますか")
                self.assertEqual(output("other-question")["result"], "error:confirmation-evidence")
                spoken_question(number_question)
                say("はい、間違いありません。それでお願いします")
                # A later assistant turn does not turn an earlier answer into
                # a reply to that later question.
                say("承りました", "assistant")
                propose("old-revision", "callback", "confirm", "09012345678", 0,
                        "はい、間違いありません。それでお願いします", number_question)
                self.assertEqual(output("old-revision")["result"], "error:revision")
                propose("delayed", "callback", "confirm", "09012345678", 1,
                        "はい、間違いありません。それでお願いします", number_question)
                self.assertEqual(output("delayed")["status"], "applied")
                say("見積もりの相談です")
                propose("purpose-set", "purpose", "set", "見積もりの相談", 0, "見積もりの相談です")
                self.assertEqual(output("purpose-set")["status"], "applied")
                say("予算は小さめです")
                propose("purpose-append", "purpose", "append", "予算は小さめ", 1, "予算は小さめです")
                self.assertEqual(output("purpose-append")["status"], "applied")
                unrelated = "見積もりの相談で予算は小さめですね。番号は09012345678でよろしいですか"
                spoken_question(unrelated)
                say("はい、そうです、お願いします")
                propose("purpose-mentioned-in-number-question", "purpose", "confirm", "見積もりの相談、予算は小さめ", 2,
                        "はい、そうです、お願いします", unrelated)
                self.assertEqual(output("purpose-mentioned-in-number-question")["result"], "error:confirmation-evidence")
                recap = "見積もりの相談で予算は小さめですね、よろしいですか"
                spoken_question(recap)
                say("はい、合っています")
                propose("purpose-recap", "purpose", "confirm", "見積もりの相談、予算は小さめ", 2,
                        "はい、合っています", recap)
                self.assertTrue(output("purpose-recap")["reception_complete"])
                say("用件を訂正します", "assistant")
                say("訂正します、予約の相談です")
                propose("purpose-correction", "purpose", "set", "予約の相談", 2, "訂正します、予約の相談です")
                self.assertFalse(output("purpose-correction")["reception_complete"])
                dropped_question = "ご用件は予約の相談でよろしいですか"
                say(dropped_question, "assistant")
                before_drop = int(console.media()["output_dropped"])
                before_audio = peer.output_audio_bytes
                audio(50000)
                lab.wait_for(lambda: peer.output_audio_bytes >= before_audio + 100000, 3, "large output not received")
                lab.wait_for(lambda: int(console.media()["output_dropped"]) > before_drop, 3, "queue discard not observed")
                say("はい、そうです")
                propose("discarded", "purpose", "confirm", "予約の相談", 3, "はい、そうです", dropped_question)
                self.assertEqual(output("discarded")["result"], "error:audio-discarded")
                old_identity = console.reception_identity.split()
                old_identity[1] = str(int(old_identity[1]) + 1)
                self.assertEqual(lab.send_control(console.call["control_port"],
                    "RQUESTION " + " ".join(old_identity) + " 78 purpose 1 1 1 1 78"), "error:identity")
                audit.extend(peer.ai.reception_audit)
                response({"type": "response.completed", "response": {"id": "r", "output": []}})
                stopped.set()
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "20"], observe, stopped)
            self.assertTrue(exercised)
            self.assertEqual(code, 0, result)
            self.assertTrue(any(item["tool_call_id"] == "delayed" and item["confirmation"] for item in audit))
        finally:
            if manager: manager.close()
            caller.close()

    def test_reception_saved_announcement_controls_end_over_websocket(self):
        for case in ("sent", "refused", "interrupted", "additional", "unsent", "preceding-audio", "discarded", "save-failed", "incomplete-callback", "landline-callback", "corrected-callback", "short-name-purpose"):
            with self.subTest(case=case):
                caller, manager, exercised, stopped = AudioCaller(silent=True), None, False, threading.Event()
                commands = []
                def observe(stage, console):
                    nonlocal manager, exercised
                    if console.ready.is_set() and manager is None:
                        manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                        manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                                       Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
                    if not (console.call and not exercised and console.call["ai"].input_sent > 3):
                        return
                    exercised = True
                    peer = console.call["ai"]
                    lab.wait_for(lambda: console.media()["greeting_done"] == "true", 5, "fixture greeting did not finish")
                    engine, original = peer.server.engine, peer.server.engine.send
                    engine.stop.set(); engine.thread.join(timeout=1)
                    def capture(message):
                        commands.append(json.loads(message))
                        original(message)
                    engine.send = capture
                    def emit(event): engine.emit(event)
                    def response(event): emit({"type": "response.event", "delegation_id": "end", "event": event})
                    def say(text, speaker="caller"):
                        emit({"type": "session.input_transcript.delta" if speaker == "caller" else "session.output_transcript.delta",
                              "delta": text, "start_ms": 1, "end_ms": 2})
                    def propose(tool, field, operation, value, revision, evidence, question=""):
                        args = dict(field=field, operation=operation, value=value, revision=revision, evidence=evidence, question=question)
                        response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": tool,
                                 "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})
                    def output(tool):
                        def found():
                            return next((json.loads(item["item"]["output"]) for item in commands
                                         if item.get("item", {}).get("call_id") == tool), None)
                        lab.wait_for(lambda: found() is not None, 4, f"missing output {tool}")
                        return found()
                    emit({"type": "session.delegation.created", "delegation": {"id": "end", "target": "responses"}})
                    response({"type": "response.created", "response": {"id": "r"}})
                    history_before = console.history_store.read()
                    if case == "short-name-purpose":
                        for field, value, statement in (("name", "架空の若月", "架空の若月です"),
                                                        ("purpose", "会議の相談", "会議の相談です")):
                            say(statement)
                            args = dict(field=field, operation="set", value=value, revision=0,
                                        evidence=statement, question="", context_version=None)
                            response({"type": "response.output_item.done", "item": {"type": "function_call",
                                      "call_id": field + "-short", "name": "record_reception_update",
                                      "arguments": json.dumps(args, ensure_ascii=False)}})
                            self.assertEqual(output(field + "-short")["status"], "applied")
                        snapshot = console.read_reception(console.call["control_port"])
                        self.assertEqual(snapshot["fields"]["name"]["state"], "pending")
                        self.assertEqual(snapshot["fields"]["purpose"]["value"], "会議の相談")
                        self.assertEqual(snapshot["fields"]["callback"]["state"], "missing")
                        with console.action_lock:
                            console.request_finish("local-end", "console-action")
                        record = next(item for item in console.history_store.read()
                                      if item["call_record_id"] == console.call_record_id)
                        self.assertEqual(record["end_status"], "ended")
                        self.assertEqual(record["fields"]["name"]["state"], "pending")
                        self.assertEqual(record["fields"]["purpose"]["value"], "会議の相談")
                        self.assertEqual(record["fields"]["callback"]["state"], "missing")
                        return
                    for field, value, statement in (("name", "青木", "青木です"), ("purpose", "見積もり", "見積もりです"),
                                                    ("callback", "09012345678", "09012345678です")):
                        if field == "callback" and case == "refused":
                            statement = "折り返し先はお伝えしません"
                            say("折り返し先はどうされますか。", "assistant")
                            say(statement)
                            say("承知しました。", "assistant")
                            propose("callback-refuse", "callback", "refuse", "", 0, statement)
                            final = output("callback-refuse")
                            self.assertEqual((final["status"], final["fields"]["callback"]), ("applied", "辞退"), final)
                            continue
                        if field == "callback" and case == "incomplete-callback":
                            # A literal candidate can retain punctuation/space;
                            # this is still an incomplete ten-digit mobile.
                            value, statement = "0901234567 ", "0901234567 です"
                        elif field == "callback" and case == "landline-callback":
                            value, statement = "0312345678 ", "0312345678 です"
                        say(statement)
                        propose(field + "-set", field, "set", value, 0, statement)
                        self.assertEqual(output(field + "-set")["status"], "applied")
                        question = value + "でよろしいですか"
                        if field == "callback" and case == "corrected-callback":
                            question = "番号は09012345679ではなく" + question
                        before = peer.output_to_bridge_bytes
                        say(question, "assistant")
                        emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 160).decode()})
                        lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "confirmation output missing")
                        time.sleep(0.12)
                        answer = "はい、" + value + "です"
                        say(answer)
                        if field == "callback" and case == "save-failed":
                            with patch.object(console.history_store, "save", side_effect=OSError("fixture")):
                                propose(field + "-confirm", field, "confirm", value, 1, answer, question)
                                final = output(field + "-confirm")
                        else:
                            propose(field + "-confirm", field, "confirm", value, 1, answer, question)
                            final = output(field + "-confirm")
                        if field == "callback" and case == "incomplete-callback":
                            self.assertEqual((final["status"], final["result"]),
                                             ("rejected", "error:confirmation-evidence"))
                            self.assertEqual(final["fields"], {"name": "確認済み: 青木", "purpose": "確認済み: 見積もり",
                                                              "callback": "確認待ち: " + value})
                            self.assertFalse(final["reception_complete"])
                        else:
                            self.assertEqual(final["status"], "applied",
                                             (case, field, final.get("result"), final.get("reason")))
                    if case == "incomplete-callback":
                        self.assertEqual((console.history_save, console.reception_closing), ("not-attempted", "idle"))
                        self.assertEqual(console.history_store.read(), history_before)
                        self.assertIsNone(console.reception_finish_request)
                        self.assertFalse(any(item["type"] == "session.commentary.append" for item in commands))
                        self.assertIsNotNone(console.call)
                        stopped.set()
                        return
                    if case == "save-failed":
                        self.assertEqual((final["history_save"], final["reception_complete"]), ("failed", False))
                        time.sleep(0.6)
                        self.assertFalse(any(item["type"] == "session.commentary.append" for item in commands))
                        self.assertIsNotNone(console.call)
                        stopped.set()
                        return
                    self.assertTrue(final["reception_complete"])
                    lab.wait_for(lambda: any(item["type"] == "session.commentary.append" for item in commands), 4,
                                 "saved receipt did not request the ending announcement")
                    if case in {"interrupted", "additional"}:
                        say("あ、訂正があります" if case == "interrupted" else "追加でお願いがあります")
                        lab.wait_for(lambda: console.reception_closing == "interrupted", 3, "interruption not observed")
                        self.assertIsNotNone(console.call)
                    else:
                        if case == "preceding-audio":
                            say("少々お待ちください。", "assistant")
                            before = peer.output_to_bridge_bytes
                            emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 320).decode()})
                            lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 2, "preceding output missing")
                            time.sleep(0.12)
                        say("受付を承りました。お電話ありがとうございました。", "assistant")
                        if case in {"sent", "refused", "discarded"}:
                            serial = console.reception_finish_serial
                            console.request_reception_finish(peer)
                            self.assertEqual(console.reception_finish_serial, serial,
                                             "assistant output must not cause a second closing for the same caller turn")
                            self.assertEqual(sum(item["type"] == "session.commentary.append" for item in commands), 1)
                            previous = int(console.media()["output_dropped"])
                            size = 320 if case in {"sent", "refused"} else 50000
                            entered, release = threading.Event(), threading.Event()
                            real_save = console.history_store.save
                            def hold_terminal(record):
                                entered.set()
                                if not release.wait(5): raise OSError('terminal receipt fixture timeout')
                                return real_save(record)
                            patcher = patch.object(console.history_store, 'save', side_effect=hold_terminal) if case in {'sent', 'refused'} else None
                            if patcher: patcher.start()
                            try:
                                emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * size).decode()})
                                if case == "discarded":
                                    lab.wait_for(lambda: int(console.media()["output_dropped"]) > previous, 3, "output discard not observed")
                                    lab.wait_for(lambda: console.reception_closing == "unconfirmed", 5, "discarded ending not rejected")
                                    self.assertIsNotNone(console.call)
                                    stopped.set()
                                    return
                                self.assertTrue(entered.wait(6), 'terminal save did not begin')
                                self.assertEqual((console.state, console.ending, console.status()['history_save']),
                                                 ('ended', 'reception-complete', 'saving'))
                                def this_receipt():
                                    return next(row for row in console.history_store.read()
                                                if row['call_record_id'] == console.call_record_id)
                                self.assertEqual(this_receipt()['end_status'], 'unconfirmed')
                                release.set()
                                lab.wait_for(lambda: console.history_save == 'saved' and
                                             this_receipt()['end_status'] == 'ended',
                                             5, 'terminal receipt not saved')
                                self.assertEqual(this_receipt()["end_status"], "ended")
                                # Model the external media reporting a failure
                                # only after the intentional close and save.
                                console.note_media_failure('managed-audio', 'managed-audio-failed')
                                console.managed_audio_failed = True
                            finally:
                                release.set()
                                if patcher: patcher.stop()
                        else:
                            time.sleep(1.2)
                            self.assertIsNotNone(console.call, "text without output must not end the call")
                    if case not in {"sent", "refused"}:
                        stopped.set()
                try:
                    code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "20"], observe, stopped)
                    self.assertTrue(exercised)
                    self.assertEqual(code, 0, result)
                    if case in {"sent", "refused"}:
                        self.assertEqual((result['reason'], result['end_reason']),
                                         ('reception-complete', 'reception-complete'))
                        self.assertIsNone(result['media_diagnostic']['first_error'])
                    elif case == "short-name-purpose":
                        self.assertEqual((result['reason'], result['end_reason']), ('local-end', 'local-end'))
                finally:
                    if manager: manager.close()
                    caller.close()

    def test_pending_retry_and_real_hangup_do_not_invert_console_gate_locks(self):
        caller, manager, exercised = AudioCaller(), None, False
        retry_entered, gate_entered = threading.Event(), threading.Event()
        commands, consoles, lock_available = [], [], []

        class DeferredOriginateReply(queue.Queue):
            def get(self, *args, **kwargs):
                # Let the real asynchronous OriginateResponse arrive before
                # consuming the synchronous Action response. It isn't a second
                # reply, even though it has the same ActionID/Response headers.
                time.sleep(0.05)
                return super().get(*args, **kwargs)

        def observe(stage, console):
            nonlocal manager, exercised
            if not consoles: consoles.append(console)
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                queues = SimpleNamespace(Queue=DeferredOriginateReply, Empty=queue.Empty, Full=queue.Full)
                with patch("asterisk_ami.queue", queues):
                    reply = manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                                           Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
                self.assertEqual(reply["Response"], "Success")
                self.assertNotIn("Event", reply)
                self.assertIsNone(manager.fault, "asynchronous Originate event was mistaken for an Action response")
            if console.call and not exercised and console.call["ai"].input_sent > 3:
                exercised = True
                peer = console.call["ai"]
                engine, original_send = peer.server.engine, peer.server.engine.send
                def capture(message):
                    commands.append(json.loads(message))
                    original_send(message)
                engine.send = capture
                def response(event): engine.emit({"type": "response.event", "delegation_id": "gate-race", "event": event})
                def proposal(tool, field, value, evidence):
                    args = dict(field=field, operation="set", value=value, revision=0, evidence=evidence)
                    response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": tool,
                              "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})
                engine.emit({"type": "session.delegation.created", "delegation": {"id": "gate-race", "target": "responses"}})
                response({"type": "response.created", "response": {"id": "gate-race-response"}})
                engine.emit({"type": "session.input_transcript.delta", "delta": "青木です", "start_ms": 0, "end_ms": 1})
                proposal("retained-before-gate", "name", "青木", "青木です")
                lab.wait_for(lambda: any(c.get("item", {}).get("call_id") == "retained-before-gate" for c in commands),
                             2, "initial reception result missing")
                original_propose, original_stop = peer.ai.reception_proposal, peer.ai.stop_audio
                pending_results = []
                def propose(delegation, tool, args):
                    if tool == "waiting-at-gate" and not pending_results:
                        result = original_propose(delegation, tool, args)
                        pending_results.append(result)
                        return result
                    if tool == "waiting-at-gate" and not retry_entered.is_set():
                        # The adapter holds its pending lock here. Let a real
                        # AMI Hangup reach stop_audio under the console lock.
                        retry_entered.set()
                        if not gate_entered.wait(2):
                            raise ValueError("real Hangup did not reach the media gate")
                        acquired = console.lock.acquire(timeout=0.6)
                        lock_available.append(acquired)
                        if not acquired:
                            # Bound the old circular wait so the regression can
                            # still release its PBX/threads before failing.
                            return pending_results[0]
                        console.lock.release()
                    return original_propose(delegation, tool, args)
                def stop_audio(*args, **kwargs):
                    gate_entered.set()
                    return original_stop(*args, **kwargs)
                peer.ai.reception_proposal, peer.ai.stop_audio = propose, stop_audio
                proposal("waiting-at-gate", "callback", "987654", "番号は987654です")
                self.assertTrue(retry_entered.wait(2), "pending retry did not enter")
                self.assertEqual(manager.action("Hangup", Channel=console.endpoint["uniqueid"])["Response"], "Success")

        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "8"], observe)
            self.assertTrue(exercised and gate_entered.is_set())
            with self.subTest(outcome="bounded-circular-wait"):
                self.assertEqual(lock_available, [True], "pending retry and Hangup waited on each other's locks")
            self.assertEqual(code, 0, result)
            self.assertEqual(result["end_reason"], "channel-ended")
            self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
            self.assertEqual(result["finalization"], "closed")
            self.assertEqual(result["reception_fields"]["name"], "確認待ち: 青木")
            self.assertEqual(result["reception_fields"]["callback"], "未取得")
            outputs = [json.loads(c["item"]["output"]) for c in commands if c.get("item", {}).get("call_id") == "waiting-at-gate"]
            self.assertEqual(len(outputs), 1)
            self.assertEqual((outputs[0]["status"], outputs[0]["reason"]), ("rejected", "AI segment retired"))
            self.assertFalse(any(c["type"] == "response.create" for c in commands))
            result_at = next(i for i, c in enumerate(commands) if c.get("item", {}).get("call_id") == "waiting-at-gate")
            close_at = next(i for i, c in enumerate(commands) if c["type"] == "session.close")
            self.assertLess(result_at, close_at)
            console, peer = consoles[0], consoles[0].resources["ai"]
            self.assertFalse(peer.ai._pending_reception)
            self.assertFalse(console.resources["directory"].exists())
            for process in (console.resources["bridge"], console.resources["asterisk"]):
                self.assertIsNotNone(process.poll())
            for thread in (console.ami.thread, console.human.thread, peer.thread, peer.sender, peer.receiver, peer.finalizer,
                           peer.transport.thread, peer.server.thread, peer.server.sender, peer.server.handler_thread):
                self.assertFalse(thread.is_alive())
        finally:
            if manager: manager.close()
            caller.close()

    def test_incoming_output_oracle_preserves_legal_early_half_frame_and_rejects_absence(self):
        reference = load_clip("prompt")
        self.assertTrue(all(score < 0.97 for score in match_incoming_output_waveform(reference, [bytes(160)] * 10)))
        original_produce = app.MockLiveTransport.produce

        def partial_early_clip(transport):
            if transport.clip is not None:
                pcm = struct.pack("<80h", *transport.clip.take(80))
                transport.emit({"type": "session.output_audio.delta", "delta": base64.b64encode(app.encode_ulaw(pcm)).decode()})
                while not transport.inputs and not transport.stop.wait(0.01):
                    pass
                # After the fixed greeting, continue the same clip at sample
                # 80. Its valid 20ms frames straddle the fixture's old framing.
                if transport.stop.wait(4.4): return
            original_produce(transport)

        with patch.object(app.MockLiveTransport, "produce", partial_early_clip):
            self.test_real_local_entrypoint_bidirectional_speech_handoff_and_target_only_end()

    def test_registered_pjsip_contact_invite_before_ami_subscription_is_not_lost(self):
        peer, sent = RegisteredCaller(), threading.Event()
        consoles, failures, observed = [], [], {}
        original_request, original_ami = peer.request, trial.AMI
        fixture_ready = threading.Event()
        fixture_ready.set()

        def request(method, *args, **kwargs):
            original_request(method, *args, **kwargs)
            if method == "INVITE":
                observed["receiver_ready_at_invite"] = bool(consoles and consoles[0].ready.is_set())
                sent.set()

        def deliver_contact_call():
            try:
                lab.wait_for(peer.registrar.registered, 5, "local registration did not complete")
                port = int(re.search(r"sip:100@127\.0\.0\.1:(\d+)", peer.registrar.contact).group(1))
                # The independent caller knows the registered contact, not the
                # receiver's in-process readiness event.
                peer.invite_if_registered(SimpleNamespace(ready=fixture_ready, sip_port=port))
            except Exception as error:
                failures.append(error)

        def subscribe_after_invite(*args, **kwargs):
            self.assertTrue(sent.wait(5), "contact caller did not send INVITE")
            # Exercise scheduling of Login after the valid INVITE. Do not hold
            # it until Answer: the corrected dialplan must wait for the reader.
            time.sleep(0.2)
            return original_ami(*args, **kwargs)

        def observe(stage, console):
            if not consoles:
                consoles.append(console)
            if console.call and console.call["ai"].input_sent > 10:
                observed["media"] = console.media()
                console.action({"action": "hangup"})

        peer.request = request
        worker = threading.Thread(target=deliver_contact_call)
        try:
            worker.start()
            with tempfile.TemporaryDirectory(prefix="sip-incoming-early-", dir=lab.PRIVATE / "runs") as temp:
                with patch.object(trial, "AMI", side_effect=subscribe_after_invite):
                    code, result = self.execute(["--accept", "--technology", "PJSIP", "--sip-profile", peer.profile_file(Path(temp)),
                                                 "--wait-seconds", "3", "--max-elapsed", "8"], observe)
            worker.join(timeout=6)
            self.assertFalse(worker.is_alive())
            self.assertEqual(failures, [])
            self.assertFalse(observed["receiver_ready_at_invite"])
            self.assertEqual(code, 0, result)
            self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
            self.assertEqual(result["identifiers"]["sip_call_id"], peer.call_id)
            self.assertEqual((observed["media"]["uuid_verified"], observed["media"]["identity_authorized"]), ("true", "true"))
            self.assertGreater(int(observed["media"]["ai_forwarded"]), 10)
            self.assertGreater(len(peer.caller.received), 0)
            self.assertEqual(field(peer.registrar.requests.get(timeout=2), "Call-ID"), peer.call_id)
        finally:
            worker.join(timeout=6)
            peer.close()

    def test_registered_pjsip_entrypoint_speech_handoff_and_local_end_send_bye_to_peer(self):
        peer, human, observed = RegisteredCaller(explicit=True), None, {}
        original_prepare = trial.IncomingConsole.prepare_media
        def change_settings_after_session_start(console, *args, **kwargs):
            from dataclasses import replace
            media = original_prepare(console, *args, **kwargs)
            console.sip_profile = replace(console.sip_profile, bind_address="127.0.0.4", media_address="127.0.0.4")
            return media
        def observe(stage, console):
            nonlocal human
            peer.invite_if_registered(console)
            if console.call and "identity" not in observed:
                self.assertEqual(console.sip_bind_address, peer.receiver_address)
                self.assertEqual(console.sip_port, peer.configured_sip_port)
                self.assertIn(f"REGISTER sip:{peer.address}:{peer.registrar.port}", peer.registrar.last_register)
                self.assertIn("sip:fixture-line@fixture.invalid", field(peer.registrar.last_register, "From"))
                config = (console.resources["directory"] / "etc/pjsip.conf").read_text()
                self.assertIn("client_uri=sip:fixture-line@fixture.invalid:5087", config)
                # Next-run settings changed during startup, before configuration.
                self.assertEqual(console.sip_profile.bind_address, "127.0.0.4")
                self.assertEqual(console.sip_bind_address, peer.receiver_address)
                endpoint = console.endpoint
                self.assertEqual(endpoint["technology"], "PJSIP")
                self.assertEqual(endpoint["sip_call_id"], peer.call_id)
                self.assertEqual(console.call["call_id"], peer.call_id)
                self.assertNotEqual(console.call_record_id, peer.call_id)
                wrong = {"CallRecordId": console.call_record_id, "Generation": str(console.generation),
                         "Technology": "PJSIP", "ContextName": console.context,
                         "ChannelName": endpoint["channel_name"], "ChannelUniqueid": endpoint["uniqueid"],
                         "AudioUUID": endpoint["audio_uuid"], "SipCallId": "wrong-sip-call-id"}
                self.assertIsNone(console.identify(wrong))  # Live channel Getvar contradicts this event.
                observed["identity"] = True
            if console.call and console.state == "mock-ai" and time.monotonic() - peer.invited_at > 9:
                frames = [frame for _, frame in list(peer.caller.received)]
                with wave.open(str(lab.ROOT / "fixtures/greeting.wav"), "rb") as source:
                    pcm = source.readframes(source.getnframes())
                observed["greeting"] = match_waveform(struct.unpack("<" + "h" * (len(pcm)//2), pcm), frames)
                observed["outgoing"] = match_incoming_output_waveform(load_clip("prompt"), frames)
                observed["incoming"] = match_waveform(load_clip("caller"),
                    [struct.unpack("<" + "h" * (len(pcm)//2), pcm) for _, pcm in list(console.call["ai"].server.engine.inputs)])
                human = SyntheticHuman(console.human)
                console.action({"action": "handoff"})
                self.assertEqual(console.state, "human")
                observed["gated"] = (console.call["ai"].input_sent, console.call["ai"].output_to_bridge_bytes)
                observed["human_at"] = time.monotonic()
            if console.call and console.state == "human" and time.monotonic() - observed["human_at"] > 0.5:
                self.assertEqual((console.call["ai"].input_sent, console.call["ai"].output_to_bridge_bytes), observed["gated"])
                observed["human_strength"] = lab.strength(peer.caller.samples(observed["human_at"] + 0.1), 900)
                console.action({"action": "hangup"})
            if stage == "finished":
                observed["peer_bye"] = peer.registrar.requests.get(timeout=2)
        try:
            with tempfile.TemporaryDirectory(prefix="sip-incoming-", dir=lab.PRIVATE / "runs") as temp:
                with patch.object(trial.IncomingConsole, "prepare_media", change_settings_after_session_start):
                    code, result = self.execute(["--accept", "--technology", "PJSIP", "--sip-profile", peer.profile_file(Path(temp)),
                                                 "--wait-seconds", "5", "--max-elapsed", "18"], observe)
            self.assertEqual(code, 0, result)
            self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
            self.assertEqual(result["identifiers"]["sip_call_id"], peer.call_id)
            self.assertEqual(field(observed["peer_bye"], "Call-ID"), peer.call_id)
            self.assertEqual(result["channel_observation"]["technology"], "PJSIP")
            self.assertEqual(result["channel_observation"]["sip_bye_observation"], "not-observed-by-receiver")
            self.assertEqual(result["hgw_compatibility"], "not-tested")
            self.assertTrue(result["channel_observation"]["hangup_requested"])
            self.assertGreater(peer.registrar.challenges, 0)
            self.assertGreater(peer.registrar.accepted, 0)
            for key in ("greeting", "outgoing", "incoming"): self.assertGreater(min(observed[key]), 0.97)
            self.assertGreater(observed["human_strength"], 1800)
            print("INCOMING_PJSIP_WAVEFORMS:", {key: observed[key] for key in ("incoming", "outgoing", "human_strength")})
        finally:
            if human: human.close()
            peer.close()

    def test_registered_pjsip_remote_bye_is_ami_correlated_channel_end(self):
        peer, sent = RegisteredCaller(), False
        def observe(stage, console):
            nonlocal sent
            peer.invite_if_registered(console)
            if console.call and console.call["ai"].input_sent > 5 and not sent:
                sent = True
                peer.remote_bye()
        try:
            with tempfile.TemporaryDirectory(prefix="sip-incoming-remote-", dir=lab.PRIVATE / "runs") as temp:
                code, result = self.execute(["--accept", "--technology", "PJSIP", "--sip-profile", peer.profile_file(Path(temp)),
                                             "--wait-seconds", "5", "--max-elapsed", "8"], observe)
            self.assertTrue(sent)
            self.assertEqual(code, 0, result)
            self.assertEqual(result["end_reason"], "channel-ended")
            self.assertTrue(result["channel_end_confirmed"])
            self.assertFalse(result["channel_observation"]["hangup_requested"])
            self.assertEqual(result["identifiers"]["sip_call_id"], peer.call_id)
        finally:
            peer.close()

    def test_registered_pjsip_wrong_digest_does_not_admit_a_channel(self):
        peer = RegisteredCaller()
        def observe(stage, console):
            if console.resources and console.resources.get("ai"):
                self.assertEqual(console.resources["ai"].input_sent, 0)
            self.assertIsNone(console.endpoint)
        try:
            with tempfile.TemporaryDirectory(prefix="sip-incoming-refused-", dir=lab.PRIVATE / "runs") as temp:
                code, result = self.execute(["--accept", "--technology", "PJSIP", "--sip-profile",
                                             peer.profile_file(Path(temp), password="wrong-password"),
                                             "--wait-seconds", "1.5", "--max-elapsed", "5"], observe)
            self.assertEqual(code, 1)
            self.assertEqual(result["reason"], "incoming-timeout")
            self.assertFalse(result["channel_end_confirmed"])
            self.assertGreater(peer.registrar.rejected, 0)
            self.assertEqual(peer.registrar.accepted, 0)
        finally:
            peer.close()

    def live_arguments(self):
        return ["--live", "--media", "incoming", "--model", "chosen-local-model", "--voice", "chosen-local-voice",
                "--max-elapsed", "6", "--max-usage-seconds", "1", "--budget-condition", "synthetic local test only",
                "--key-stdin", "--incoming-wait", "4"]

    def test_live_incoming_conditions_are_refused_before_any_receiver_or_connector(self):
        connector = Mock()
        with patch.object(trial, "IncomingConsole", side_effect=AssertionError("unexpected receiver startup")):
            result = live_trial.run(live_trial.parser().parse_args(["--media", "incoming"]), connector=connector)
            self.assertEqual(result["network_connections"], 0)
            result = live_trial.run(live_trial.parser().parse_args(["--media", "incoming", "--incoming-browser-port", "8765"]), connector=connector)
            self.assertEqual(result["network_connections"], 0)
            for arguments in (["--media", "sip", "--incoming-browser-port", "8765"],
                              ["--media", "incoming", "--incoming-browser-port", "0"],
                              ["--media", "incoming", "--incoming-browser-port", "65536"]):
                with self.assertRaises(ValueError):
                    live_trial.run(live_trial.parser().parse_args(arguments), connector=connector)
            for missing in ("--model", "--voice", "--max-elapsed", "--max-usage-seconds", "--budget-condition", "--key-stdin"):
                args = self.live_arguments()
                at = args.index(missing)
                del args[at:at + (1 if missing == "--key-stdin" else 2)]
                with self.subTest(missing=missing), self.assertRaises(ValueError):
                    live_trial.run(live_trial.parser().parse_args(args), connector=connector, stdin=io.StringIO("synthetic-key\n"))
        connector.assert_not_called()

    def test_same_live_runner_incoming_route_preserves_model_voice_usage_stop_and_close(self):
        self.run_live_incoming(final_closed=True)

    def test_live_incoming_elapsed_stop_gates_before_cleanup(self):
        gated = []
        original = trial.IncomingConsole.finish
        def finish(console, *args, **kwargs):
            if console.call:
                gated.append(not console.call['ai'].active)
            return original(console, *args, **kwargs)
        with patch.object(trial.IncomingConsole, 'finish', finish):
            self.run_live_incoming(final_closed=True, elapsed_stop=True)
        self.assertEqual(gated, [True])

    def test_live_incoming_elapsed_headroom_and_overrun_fail_cli(self):
        """The actual public runner includes cleanup in its monotonic receipt."""
        from api_setup import TrialSetup
        for finished_at, expected_code in ((159.9, 0), (160.0001, 1), (160.097, 1)):
            with self.subTest(finished_at=finished_at):
                now, observed = [100.0], []
                adapter = Mock(finalized=True, state="closed", usage_seconds=44,
                               backend_usage=[], delegation_mode="client", startup_diagnostic=None)
                connector = Mock(return_value=adapter)
                def fake_incoming(options, **hooks):
                    observed.append(hooks["media_deadline"])
                    hooks["adapter_factory"]()
                    now[0] = finished_at  # Includes close and all cleanup.
                    return {"reason": "elapsed-limit", "channel_end_confirmed": True,
                            "end_reason": "local-end", "owned_pbx_stopped": True}
                argv = self.live_arguments()
                argv[argv.index("--max-elapsed") + 1] = "60"
                argv[argv.index("--max-usage-seconds") + 1] = "60"
                output = io.StringIO()
                with patch.object(trial, "run", side_effect=fake_incoming), \
                     patch.object(trial.time, "monotonic", side_effect=lambda: now[0]), \
                     patch.object(trial.threading, "Timer"), redirect_stdout(output):
                    code = live_trial.main(argv, connector=connector, stdin=io.StringIO("synthetic-key\n"))
                receipt = json.loads(output.getvalue().splitlines()[-1])
                self.assertEqual(observed, [150.0])  # 10 seconds reserved from 60.
                self.assertEqual(code, expected_code, receipt)
                self.assertEqual(receipt["elapsed_limit_exceeded"], finished_at > 160)
                self.assertEqual(receipt["finalization"], "closed")
                self.assertEqual(receipt["connection_attempts"], 1)
                self.assertEqual(receipt["usage_seconds"], 44)
                if finished_at == 160.0001:
                    self.assertEqual(receipt["elapsed_seconds"], 60.0)  # Never hide a rounding overrun.
                setup = TrialSetup(Mock(), key_store=Mock(), budget_ledger=Mock())
                key = Mock()
                with patch.object(live_trial, "run", return_value=receipt):
                    setup._run(live_trial.parser().parse_args(argv), key, connector)
                self.assertIs(setup.result["elapsed_limit_exceeded"], finished_at > 160)
                key.clear.assert_called_once()


    def test_browser_user_incoming_has_no_experiment_watchdog(self):
        from api_setup import TrialSetup
        from check_api_setup import settings
        setup = TrialSetup(Mock(), connector=lambda **_: None, key_store=Mock(), budget_ledger=Mock())
        setup.prepare('owner', settings(model='gpt-live-1.1', voice='harema', backend_model='gpt-6-luna',
            elapsed=0, usage=0, source='external-pcm', external_audio_consent=True,
            managed_audio=False, browser_audio=True, budget_mode='browser-user-operation',
            external_cost_confirmed=True))
        args = setup.prepared[0]
        now, timers = [100.0], []
        adapter = SimpleNamespace(finalized=False, state='active', usage_seconds=5000,
            backend_usage=[], delegation_mode='responses', startup_diagnostic=None,
            transport=SimpleNamespace(abort=Mock()))
        def close(timeout):
            self.assertEqual(timeout, 20)
            adapter.finalized = True
        adapter.close = Mock(side_effect=close)
        connector = Mock(return_value=adapter)
        def timer(seconds, callback):
            item = Mock()
            timers.append((seconds, callback, item))
            return item
        def incoming(options, **hooks):
            self.assertIsNone(options.max_elapsed)
            self.assertIsNone(hooks['max_usage_seconds'])
            self.assertTrue(hooks['unlimited_conversation'])
            self.assertEqual(hooks['media_deadline'], 160.0)
            self.assertIs(hooks['adapter_factory'](), adapter)
            now[0] = 130.0
            hooks['on_connected'](now[0])
            now[0] = 1000.0  # Beyond 100, 120, 300 and 420 experiment boundaries.
            self.assertFalse(hooks['stop_event'].is_set())
            with self.assertRaisesRegex(RuntimeError, 'single incoming'):
                hooks['adapter_factory']()
            return {'reason': 'local-end', 'conversation_seconds': 870}
        try:
            with patch.object(trial, 'run', side_effect=incoming), \
                 patch.object(trial.time, 'monotonic', side_effect=lambda: now[0]), \
                 patch.object(trial.threading, 'Timer', side_effect=timer):
                result = trial.run_authorized(args, 'synthetic-key', connector,
                    connector_kind='injected-test', browser_user_operation=True)
            self.assertEqual([item[0] for item in timers], [80.0])
            timers[0][2].cancel.assert_called_once()
            adapter.transport.abort.assert_not_called()
            adapter.close.assert_called_once_with(timeout=20)
            self.assertEqual(result['connection_attempts'], 1)
            self.assertFalse(result['elapsed_limit_exceeded'])
            self.assertEqual(result['usage_seconds'], 5000)
        finally:
            setup.prepared[1].clear()

    def test_browser_user_receiver_runs_until_explicit_stop(self):
        now, polls, connected = [100.0], [], []
        class Event:
            def __init__(self): self.value = False
            def is_set(self): return self.value
            def set(self): self.value = True
            def wait(self, _seconds): now[0] += 50
        class Console:
            def __init__(self, *args, **kwargs):
                self.ready, self.cancel = Event(), Event()
                self.resources, self.local_caller, self.call = {}, None, None
                self.conversation_started_at = self.conversation_ended_at = None
                self.summary, self.state, self.pbx_stopped = None, 'starting', False
                self.mobile_module_prepared, self.rejected_events = None, 0
                self.managed_audio_failed, self.media_faults = False, []
                self.action_lock, self.pending_processes, self.ami = threading.Lock(), [], None
                self.unlimited = kwargs['unlimited_conversation']
            def action(self, _command):
                now[0] = 130.0
                self.conversation_started_at = now[0]
                self.call, self.state = {}, 'greeting'
            def request_finish(self, *_args):
                self.conversation_ended_at = now[0]
                self.call = None
            def close(self): self.pbx_stopped = True
        class Thread:
            def __init__(self, target, **_kwargs): self.target = target
            def start(self): self.target()
            def is_alive(self): return False
            def join(self, timeout=None): pass
        stop = Event()
        def observe(stage, console):
            if stage == 'poll':
                self.assertTrue(console.unlimited)
                polls.append(now[0])
                if now[0] >= 1000:
                    stop.set()
        options = SimpleNamespace(accept=True, technology='Local', wait_seconds=30,
            max_elapsed=None, mobile_profile=None, sip_profile=None, browser_port=None)
        with patch.object(trial, 'IncomingConsole', Console), \
             patch.object(trial.threading, 'Thread', Thread), \
             patch.object(trial.time, 'monotonic', side_effect=lambda: now[0]):
            result = trial.run(options, observer=observe, stop_event=stop, media_deadline=160,
                unlimited_conversation=True, on_connected=connected.append)
        self.assertEqual(connected, [130.0])
        self.assertGreater(max(polls), 420)
        self.assertEqual(result['reason'], 'interrupted')
        self.assertGreater(result['conversation_seconds'], 420)
        self.assertTrue(result['owned_pbx_stopped'])

    def test_five_minute_incoming_clock_starts_at_connected_media_not_setup(self):
        """Exercise the real receiver loop with a virtual clock, not a paid call."""
        now, polls, connected = [100.0], [], []
        class FakeEvent:
            def __init__(self): self.value = False
            def is_set(self): return self.value
            def set(self): self.value = True
            def wait(self, seconds): now[0] += seconds
        class FakeConsole:
            def __init__(self, *args, **kwargs):
                self.ready, self.cancel = FakeEvent(), FakeEvent()
                self.resources, self.local_caller, self.call = {}, None, None
                self.conversation_started_at = self.conversation_ended_at = None
                self.summary, self.state, self.pbx_stopped = None, 'starting', False
                self.mobile_module_prepared, self.rejected_events = None, 0
                self.managed_audio_failed, self.media_faults = False, []
                self.finish_requests = []
                self.action_lock, self.pending_processes, self.ami = threading.Lock(), [], None
                self.conversation_seconds = kwargs['conversation_seconds']
            def action(self, _command):
                now[0] = 130.0  # Thirty seconds of setup, outside conversation.
                self.conversation_started_at = now[0]
                self.call, self.state = {'since': now[0]}, 'greeting'
            def finish(self, _reason):
                self.conversation_ended_at = now[0]
                self.call = None
            def request_finish(self, reason, source, detail):
                self.finish_requests.append((reason, source, detail))
                self.finish(reason)
            def close(self): self.pbx_stopped = True
        class FakeThread:
            def __init__(self, target, **_kwargs): self.target = target
            def start(self): self.target()
            def is_alive(self): return False
            def join(self, timeout=None): pass
        def observe(stage, console):
            if stage == 'poll':
                polls.append(now[0] - console.conversation_started_at)
        options = SimpleNamespace(accept=True, technology='Local', wait_seconds=30, max_elapsed=300,
                                  mobile_profile=None, sip_profile=None, browser_port=None)
        with patch.object(trial, 'IncomingConsole', FakeConsole), patch.object(trial.threading, 'Thread', FakeThread), \
             patch.object(trial.time, 'monotonic', side_effect=lambda: now[0]):
            receipt = trial.run(options, observer=observe, stop_event=FakeEvent(), media_deadline=160,
                                conversation_seconds=300, on_connected=connected.append)
        self.assertEqual(connected, [130.0])
        self.assertEqual(receipt['reason'], 'elapsed-limit')
        self.assertGreaterEqual(receipt['conversation_seconds'], 300)
        self.assertGreater(receipt['elapsed_seconds'], 300)
        self.assertGreater(max(polls), 299)
        self.assertTrue(receipt['owned_pbx_stopped'])

    class StartupClock:
        """Fake monotonic time that only advances while a startup event waits."""
        def __init__(self):
            self.now = 1000.0
            self.waits = []

        def event(self, set_after=None):
            clock = self
            class Event:
                def __init__(self):
                    self.set_at = None if set_after is None else clock.now + set_after
                def wait(self, timeout):
                    clock.waits.append(timeout)
                    if self.set_at is not None and clock.now + timeout >= self.set_at:
                        clock.now = max(clock.now, self.set_at)
                        return True
                    clock.now += timeout
                    return False
            return Event()

    def startup_peer(self, clock, *, reflection=False, primary_after=None, ready_after=None):
        from voice_ai import StartupDiagnostics
        peer = SimpleNamespace(reflection_selected=reflection, startup_ready=clock.event(ready_after),
                               ai=SimpleNamespace(startup_diagnostic=StartupDiagnostics()))
        if reflection:
            peer.primary_started = clock.event(primary_after)
        return peer

    def test_private_startup_wait_bounds_each_stage_and_reports_which_timed_out(self):
        for primary, sideband, expected, waited in ((None, 0.5, 'primary_start_timeout', trial.PRIMARY_STARTUP_WAIT_SECONDS),
                                                    (1, None, 'sideband_start_timeout', 1 + 2),
                                                    (1, 1.5, None, 1.5)):
            with self.subTest(primary=primary, sideband=sideband):
                clock = self.StartupClock()
                began = clock.now
                peer = self.startup_peer(clock, reflection=True, primary_after=primary, ready_after=sideband)
                with patch.object(trial.time, 'monotonic', side_effect=lambda: clock.now):
                    self.assertEqual(trial.wait_for_peer_startup(peer), expected is None)
                self.assertAlmostEqual(clock.now - began, waited, delta=trial.STARTUP_POLL_SECONDS)
                self.assertTrue(all(wait <= trial.STARTUP_POLL_SECONDS for wait in clock.waits))
                self.assertEqual(peer.ai.startup_diagnostic.snapshot()['failure'], expected)
        clock = self.StartupClock()
        began = clock.now
        peer = self.startup_peer(clock)
        with patch.object(trial.time, 'monotonic', side_effect=lambda: clock.now):
            self.assertFalse(trial.wait_for_peer_startup(peer))
        self.assertAlmostEqual(clock.now - began, trial.PRIMARY_STARTUP_WAIT_SECONDS, delta=trial.STARTUP_POLL_SECONDS)
        self.assertEqual(peer.ai.startup_diagnostic.snapshot()['failure'], 'timeout')

    def test_session_started_after_eight_seconds_still_starts_the_answered_call(self):
        # 2026-12-05 real call (v0.2.8): the phone side reached output-ready and
        # session.start was sent, but session.started did not arrive within the
        # former 8 s wait, so the answered call was left without the AI.
        clock = self.StartupClock()
        peer = self.startup_peer(clock, ready_after=12)
        with patch.object(trial.time, 'monotonic', side_effect=lambda: clock.now):
            self.assertTrue(trial.wait_for_peer_startup(peer))
        self.assertIsNone(peer.ai.startup_diagnostic.snapshot()['failure'])
        # Connect (at most 5 s) and this wait stay inside the runner's startup grace.
        import api_budget
        self.assertLessEqual(5 + trial.PRIMARY_STARTUP_WAIT_SECONDS, api_budget.STARTUP_GRACE_SECONDS)

    def test_startup_wait_ends_at_once_on_stop_hangup_or_route_failure(self):
        # A long wait must not hold a stopped standby, an ended call or a
        # rejected Live session until the timeout.
        clock = self.StartupClock()
        began = clock.now
        peer = self.startup_peer(clock)
        with patch.object(trial.time, 'monotonic', side_effect=lambda: clock.now):
            self.assertFalse(trial.wait_for_peer_startup(peer, abandoned=lambda: clock.now - began >= 3))
        self.assertLess(clock.now - began, 3 + 2 * trial.STARTUP_POLL_SECONDS)
        self.assertIsNone(peer.ai.startup_diagnostic.snapshot()['failure'])
        clock = self.StartupClock()
        began = clock.now
        peer = self.startup_peer(clock)
        peer.ai.startup_diagnostic.mark('connect_attempt')
        peer.ai.startup_diagnostic.fail(code='session_rejected')
        peer.route_error = 'Live receive: server_error'
        with patch.object(trial.time, 'monotonic', side_effect=lambda: clock.now):
            self.assertFalse(trial.wait_for_peer_startup(peer, abandoned=lambda: False))
        self.assertLess(clock.now - began, 2 * trial.STARTUP_POLL_SECONDS)
        self.assertEqual(peer.ai.startup_diagnostic.snapshot()['failure'], 'session_rejected')

    def test_slow_session_started_still_starts_the_answered_call(self):
        # The failed real call sent session.start and saw no ack within 2 s.
        transport = app.MockLiveTransport()
        original_send = transport.send
        timers = []
        def send(value):
            if json.loads(value)['type'] == 'session.start':
                timer = threading.Timer(3.0, lambda: transport.emit(
                    {'type': 'session.started', 'session': {'id': 'slow-start'}}))
                timers.append(timer)
                timer.start()
                return
            return original_send(value)
        transport.send = send
        adapter = app.OpenAILiveAdapter(transport)
        peer = app.LiveMediaPeer(adapter_factory=lambda: adapter, wait_started=False,
                                 backend_model='gpt-6-luna', live_greeting=False)
        try:
            started = time.monotonic()
            self.assertTrue(trial.wait_for_peer_startup(peer))
            self.assertGreater(time.monotonic() - started, 2.5)
            self.assertEqual(peer.ai.state, 'active')
            self.assertTrue(peer.active and peer.route_error is None)
            self.assertIsNone(peer.ai.startup_diagnostic.snapshot()['failure'])
        finally:
            peer.close()
            for timer in timers: timer.join()

    def test_short_private_incoming_deadlines_include_admission_and_gate_startup(self):
        args = live_trial.parser().parse_args(self.live_arguments())
        args.max_elapsed, args.max_usage_seconds = 120, 120
        args.incoming_technical_short, args.incoming_started_at = True, 90.0
        args.incoming_conversation_timed = False
        now, timers = [100.0], []
        adapter = Mock(finalized=True, state='closed', usage_seconds=23,
                       backend_usage=[], delegation_mode='responses', startup_diagnostic=None)
        peer, caller = Mock(), Mock()
        console = SimpleNamespace(cancel=threading.Event(), resources={'ai': peer, 'local_caller': caller})
        def timer(seconds, callback):
            item = Mock(); timers.append((seconds, callback, item)); return item
        def incoming(options, **hooks):
            self.assertEqual((hooks['media_deadline'], hooks['cleanup_deadline'], hooks['conversation_seconds']),
                             (190.0, 210.0, None))
            hooks['observer']('poll', console)
            hooks['adapter_factory']()
            now[0] = 190.0
            timers[0][1]()
            self.assertTrue(hooks['stop_event'].is_set())
            self.assertTrue(console.cancel.is_set())
            peer.gate.assert_called_once()
            caller.gate_external.assert_called_once()
            now[0] = 210.0
            timers[1][1]()
            adapter.transport.abort.assert_called_once()
            return {'reason': 'elapsed-limit'}
        with patch.object(trial, 'run', side_effect=incoming), \
             patch.object(trial.time, 'monotonic', side_effect=lambda: now[0]), \
             patch.object(trial.threading, 'Timer', side_effect=timer):
            receipt = trial.run_authorized(args, 'synthetic-key', Mock(return_value=adapter), connector_kind='injected-test')
        self.assertEqual([item[0] for item in timers], [90.0, 110.0])
        self.assertEqual((receipt['elapsed_seconds'], receipt['elapsed_limit_exceeded'], receipt['connection_attempts']),
                         (120.0, False, 1))
        self.assertEqual(receipt['usage_seconds'], 23)
        self.assertEqual(receipt['finalization'], 'closed')

        # If admission or thread scheduling consumed the media window, the
        # connector is never called and the durable attempt remains visible.
        now[0], timers[:] = 191.0, []
        connector = Mock()
        def expired(_options, **hooks):
            self.assertTrue(hooks['stop_event'].is_set())
            with self.assertRaises(RuntimeError): hooks['adapter_factory']()
            return {'reason': 'incoming-timeout'}
        with patch.object(trial, 'run', side_effect=expired), \
             patch.object(trial.time, 'monotonic', side_effect=lambda: now[0]), \
             patch.object(trial.threading, 'Timer', side_effect=timer):
            receipt = trial.run_authorized(args, 'synthetic-key', connector, connector_kind='injected-test')
        connector.assert_not_called()
        self.assertEqual((receipt['connection_attempts'], receipt['finalization']), (0, 'not-started'))

    def test_short_private_receiver_loop_stops_at_media_deadline_after_startup(self):
        now, polls = [100.0], []
        class Event:
            def __init__(self): self.value = False
            def is_set(self): return self.value
            def set(self): self.value = True
            def wait(self, seconds): now[0] += seconds
        class Console:
            def __init__(self, *args, **_kwargs):
                self.ready, self.cancel = Event(), Event()
                self.resources, self.local_caller, self.call = {}, None, None
                self.conversation_started_at = self.conversation_ended_at = None
                self.summary, self.state, self.pbx_stopped = None, 'starting', False
                self.mobile_module_prepared, self.rejected_events = None, 0
                self.managed_audio_failed, self.media_faults = False, []
                self.action_lock, self.pending_processes, self.ami = threading.Lock(), [], None
            def action(self, _command):
                now[0] = 130.0
                self.conversation_started_at = now[0]
                self.call, self.state = {}, 'greeting'
            def request_finish(self, *_args): self.call = None
            def close(self): self.pbx_stopped = True
        class Thread:
            def __init__(self, target, **_kwargs): self.target = target
            def start(self): self.target()
            def is_alive(self): return False
            def join(self, timeout=None): pass
        options = SimpleNamespace(accept=True, technology='Local', wait_seconds=30, max_elapsed=120,
                                  mobile_profile=None, sip_profile=None, browser_port=None)
        with patch.object(trial, 'IncomingConsole', Console), patch.object(trial.threading, 'Thread', Thread), \
             patch.object(trial.time, 'monotonic', side_effect=lambda: now[0]):
            result = trial.run(options, stop_event=Event(), media_deadline=200.0, cleanup_deadline=220.0,
                               observer=lambda stage, _console: polls.append(now[0]) if stage == 'poll' else None)
        self.assertEqual(result['reason'], 'elapsed-limit')
        self.assertGreaterEqual(now[0], 200.0)
        self.assertLess(now[0], 200.02)
        self.assertLess(max(polls), 200.0)
        self.assertTrue(result['owned_pbx_stopped'])

    def test_short_private_stuck_cleanup_returns_unconfirmed_at_deadline(self):
        args = live_trial.parser().parse_args(self.live_arguments())
        args.max_elapsed, args.max_usage_seconds = 120, 120
        args.incoming_technical_short, args.incoming_started_at = True, 100.0
        args.incoming_conversation_timed = False
        release, done = threading.Event(), threading.Event()
        def stuck(_options, **_hooks):
            try:
                release.wait(5)
                return {'reason': 'incoming-timeout'}
            finally:
                done.set()
        try:
            with patch.object(trial, 'run', side_effect=stuck), \
                 patch.object(trial.time, 'monotonic', return_value=220.0), \
                 patch.object(trial.threading, 'Timer'):
                receipt = trial.run_authorized(args, 'synthetic-key', Mock(), connector_kind='injected-test')
            self.assertEqual(receipt['reason'], 'cleanup-unconfirmed')
            self.assertTrue(receipt['cleanup_running'])
            self.assertEqual(receipt['finalization'], 'unconfirmed')
            self.assertTrue(receipt['elapsed_limit_exceeded'])
            self.assertFalse(receipt['channel_end_confirmed'])
        finally:
            release.set()
            self.assertTrue(done.wait(3))

    def test_five_minute_incoming_watchdog_and_close_headroom_are_separate(self):
        args = live_trial.parser().parse_args(self.live_arguments())
        args.max_elapsed, args.max_usage_seconds = 300, 420
        args.incoming_conversation_timed = True
        now, deadlines = [100.0], []
        adapter = Mock(finalized=True, state='closed', usage_seconds=300,
                       backend_usage=[], delegation_mode='client', startup_diagnostic=None)
        def incoming(options, **hooks):
            self.assertEqual(hooks['media_deadline'], 160.0)
            self.assertEqual(hooks['conversation_seconds'], 300)
            hooks['adapter_factory']()
            now[0] = 130.0
            hooks['on_connected'](130.0)
            now[0] = 440.0  # 300 seconds of media, then ten of cleanup.
            return {'reason': 'elapsed-limit', 'conversation_seconds': 300.0}
        def timer(seconds, callback):
            deadlines.append(seconds)
            return Mock()
        with patch.object(trial, 'run', side_effect=incoming), \
             patch.object(trial.time, 'monotonic', side_effect=lambda: now[0]), \
             patch.object(trial.threading, 'Timer', side_effect=timer):
            receipt = trial.run_authorized(args, 'synthetic-key', Mock(return_value=adapter))
        self.assertEqual(deadlines, [380.0, 320.0])
        self.assertEqual(receipt['elapsed_seconds'], 340.0)
        self.assertEqual(receipt['conversation_seconds'], 300.0)
        self.assertFalse(receipt['elapsed_limit_exceeded'])
        self.assertEqual(receipt['connection_attempts'], 1)

    def test_five_minute_shared_monitor_keeps_the_captured_call_limit(self):
        def exercise(limit, now):
            peer = SimpleNamespace(route_error=False, first_voiced_output=False)
            bridge, pbx = Mock(), Mock()
            bridge.poll.return_value = pbx.poll.return_value = None
            call = {'since': 0, 'time_limit': limit, 'bridge': bridge, 'asterisk': pbx,
                    'ai': peer, 'control_port': 1, 'observation': {}}
            console = object.__new__(app.Console)
            console.call, console.state = call, 'mock-ai'
            console.action_lock, console.lock = threading.Lock(), threading.Lock()
            console.cancel = threading.Event()
            console.telephony_end_reason = lambda _call: None
            console.transport_mode, console.human = lambda: 'mock', Mock()
            console.request_finish = Mock(side_effect=lambda _reason, _source: setattr(console, 'call', None))
            sleeps = [0]
            def tick(_seconds):
                sleeps[0] += 1
                if sleeps[0] > 1: console.call = None
            with patch.object(app.time, 'sleep', side_effect=tick), \
                 patch.object(app.time, 'monotonic', return_value=now), \
                 patch.object(app.lab, 'send_control', return_value='first_input_ms=0'):
                app.Console.monitor(console, call)
            return console.request_finish
        exercise(None, 1000).assert_not_called()
        exercise(305, 121).assert_not_called()
        exercise(305, 306).assert_called_once_with('time-limit', 'time-limit-monitor')
        exercise(120, 121).assert_called_once_with('time-limit', 'time-limit-monitor')

    def test_live_incoming_explicit_responses_backend_is_separate_and_mock_host_rejects_live(self):
        self.run_live_incoming(final_closed=True, backend=True)

    def test_live_incoming_missing_closed_does_not_retry_close_or_report_success(self):
        self.run_live_incoming(final_closed=False)

    def test_live_registered_pjsip_uses_same_incoming_session_usage_and_single_close(self):
        self.run_live_incoming(final_closed=True, technology="PJSIP")

    def test_live_registered_pjsip_explicit_profile_media_handoff_and_target_end(self):
        self.run_live_incoming(final_closed=True, technology="PJSIP", handoff=True)

    def run_live_incoming(self, final_closed, technology="Local", backend=False, handoff=False, elapsed_stop=False):
        caller = RegisteredCaller(explicit=True) if technology == "PJSIP" else AudioCaller()
        server = app.LoopbackLiveServer("prompt")
        manager, human, consoles, attempts, startups = None, None, [], [], []
        observed = {}
        send = server.engine.send
        def wire(message):
            event = json.loads(message)
            if event["type"] == "session.start": startups.append(event["session"])
            if backend and event["type"] == "session.close":
                # A final Responses completion can arrive after the local audio
                # gate but before session.closed; it is usage, not a new call.
                server.engine.emit({"type": "response.event", "delegation_id": "backend-d", "event": {"type": "response.created", "response": {"id": "backend-final"}}})
                server.engine.emit({"type": "response.event", "delegation_id": "backend-d", "event": {"type": "response.completed", "response": {"id": "backend-final", "output": [], "usage": {"input_tokens": 12}}}})
            if not final_closed and event["type"] == "session.close":
                server.engine.stop.set()
                server.engine.emit({"type": "session.usage.updated", "usage": {"seconds": 2}})
                return
            send(message)
            if event["type"] == "session.input_audio.append" and len(server.engine.inputs) == 5:
                if backend:
                    server.engine.emit({"type": "session.delegation.created", "delegation": {"id": "backend-d", "target": "responses"}})
                    server.engine.emit({"type": "response.event", "delegation_id": "backend-d", "event": {"type": "response.created", "response": {"id": "backend-r"}}})
                    server.engine.emit({"type": "response.event", "delegation_id": "backend-d", "event": {"type": "response.completed", "response": {"id": "backend-r", "output": [], "usage": {"input_tokens": 3}}}})
                if not handoff and not elapsed_stop:
                    server.engine.emit({"type": "session.usage.updated", "usage": {"seconds": 1}})
        server.engine.send = wire
        def connector(**options):
            attempts.append(options)
            self.assertEqual(options["api_key"], "synthetic-key")
            self.assertTrue(options["allow_network"])
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{server.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            return ai
        def observe(stage, console):
            nonlocal manager, human
            if not consoles: consoles.append(console)
            if backend:
                with self.assertRaises(ValueError): app.run_incoming_server(console, 0)
            if technology == "PJSIP":
                caller.invite_if_registered(console)
                if (handoff and console.call and console.state == "mock-ai" and human is None and
                        time.monotonic() - caller.invited_at > 9):
                    observed["call"] = console.call
                    observed["ai_input"] = len(server.engine.inputs)
                    observed["caller_frames"] = len(caller.caller.received)
                    observed["incoming_waveform"] = match_waveform(load_clip("caller"),
                        [struct.unpack("<" + "h" * (len(pcm)//2), pcm) for _, pcm in list(server.engine.inputs)])
                    observed["outgoing_waveform"] = match_incoming_output_waveform(load_clip("prompt"),
                        [frame for _, frame in list(caller.caller.received)])
                    human = SyntheticHuman(console.human)
                    console.action({"action": "handoff"})
                    self.assertEqual(console.state, "human")
                    self.assertIs(console.call, observed["call"])
                    self.assertEqual(console.endpoint["owner"], "human")
                    observed["gated"] = (console.call["ai"].input_sent, console.call["ai"].output_to_bridge_bytes)
                    observed["handoff_at"] = time.monotonic()
                if handoff and console.call and console.state == "human" and time.monotonic() - observed["handoff_at"] > 0.5:
                    self.assertEqual((console.call["ai"].input_sent, console.call["ai"].output_to_bridge_bytes), observed["gated"])
                    observed["human_strength"] = lab.strength(caller.caller.samples(observed["handoff_at"] + 0.1), 900)
                    console.action({"action": "hangup"})
                return
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
        try:
            capture = io.StringIO()
            with tempfile.TemporaryDirectory(prefix="incoming-live-profile-", dir=lab.PRIVATE / "runs") as temp:
                argv = self.live_arguments()
                if elapsed_stop:
                    argv[argv.index("--max-usage-seconds") + 1] = "60"
                if handoff:
                    argv[argv.index("--max-elapsed") + 1] = "20"
                    argv[argv.index("--incoming-wait") + 1] = "8"
                    argv[argv.index("--max-usage-seconds") + 1] = "100"
                if backend: argv += ["--backend-model", "chosen-backend", "--allow-backend-charges"]
                if technology == "PJSIP":
                    argv += ["--incoming-technology", "PJSIP", "--incoming-sip-profile", caller.profile_file(Path(temp))]
                with redirect_stdout(capture):
                    code = live_trial.main(argv, connector=connector, stdin=io.StringIO("synthetic-key\n"), observer=observe)
            result = json.loads(capture.getvalue().splitlines()[-1])
            self.assertEqual(code, 0 if final_closed and not result["elapsed_limit_exceeded"] else 1, result)
            self.assertEqual((result["media_mode"], result["reason"], result["finalization"]),
                             ("incoming", "local-end" if handoff else "elapsed-limit" if elapsed_stop else "usage-limit",
                              "closed" if final_closed else "unconfirmed"))
            self.assertTrue(result["channel_end_confirmed"] and result["owned_pbx_stopped"])
            self.assertEqual((len(attempts), result["connection_attempts"]), (1, 1))
            self.assertEqual((startups[0]["model"], startups[0]["audio"]["output"]["voice"]),
                             ("chosen-local-model", "chosen-local-voice"))
            self.assertEqual(result["structured_reception"], "responses" if backend else "not-connected-client-mode")
            if backend:
                self.assertEqual(startups[0]["delegation"]["responses"]["model"], "chosen-backend")
                self.assertEqual(result["backend_usage"][0]["usage"], {"input_tokens": 3})
                self.assertEqual(result["backend_usage"][-1]["usage"], {"input_tokens": 12})
            else:
                self.assertEqual(startups[0]["delegation"], {"type": "client"})
            self.assertEqual(list(server.commands).count("session.close"), 1)
            self.assertEqual(result["connector_kind"], "injected-test")
            self.assertEqual(result["real_ai_quality"], "not-evaluated")
            self.assertEqual(result["channel_observation"]["technology"], technology)
            if technology == "PJSIP":
                self.assertEqual(result["identifiers"]["sip_call_id"], caller.call_id)
                self.assertEqual(consoles[0].sip_bind_address, caller.receiver_address)
                self.assertEqual(consoles[0].sip_port, caller.configured_sip_port)
                self.assertIn("sip:fixture-line@fixture.invalid", field(caller.registrar.last_register, "From"))
                self.assertEqual(field(caller.registrar.requests.get(timeout=2), "Call-ID"), caller.call_id)
                if handoff:
                    self.assertGreater(observed["ai_input"], 5)
                    self.assertGreater(observed["caller_frames"], 5)
                    self.assertGreater(min(observed["incoming_waveform"]), 0.97)
                    self.assertGreater(min(observed["outgoing_waveform"]), 0.97)
                    self.assertGreater(observed["human_strength"], 1800)
                    self.assertEqual(result["identifiers"]["call_record_id"], observed["call"]["call_record_id"])
            self.assertNotIn("synthetic-key", capture.getvalue())
            self.assertNotIn("遅着の模擬文字", capture.getvalue())
            for console in consoles:
                self.assertFalse(console.human.thread.is_alive())
                self.assertFalse(console.ami.thread.is_alive())
                self.assertFalse(console.resources["directory"].exists())
        finally:
            if manager: manager.close()
            if human: human.close()
            caller.close()
            server.close()

    def execute(self, argv, observer, stop=None, **hooks):
        from check_foolproof_ui import fixture_history
        if 'history_store' not in hooks:
            hooks['history_store'] = fixture_history(self.history_directory)
        elif hooks['history_store'] is None:
            raise ValueError('fictional history is required')
        consoles = []
        def observe(stage, console):
            if not consoles: consoles.append(console)
            observer(stage, console)
        capture = io.StringIO()
        with redirect_stdout(capture):
            code = trial.main(argv, observer=observe, stop_event=stop, **hooks)
        records = [json.loads(line) for line in capture.getvalue().splitlines()]
        result = records[-1]
        ready = [record for record in records if record.get("event") == "incoming-ready"]
        if ready:
            console = consoles[0]
            self.assertEqual(ready[0]["sip_listen_address"], getattr(console, "sip_bind_address", None))
            self.assertEqual(ready[0]["sip_listen_port"], getattr(console, "sip_port", None))
            self.assertEqual(ready[0]["sip_loopback_port"], getattr(console, "sip_port", None))
        for console in consoles:
            self.assertFalse(console.human.thread.is_alive())
            if console.ami: self.assertFalse(console.ami.thread.is_alive())
            for key in ("bridge", "asterisk"):
                if console.resources.get(key): self.assertIsNotNone(console.resources[key].poll())
            self.assertFalse(console.resources["directory"].exists())
            ai = console.resources.get("ai")
            if ai:
                for thread in (ai.thread, ai.sender, ai.receiver, ai.finalizer):
                    if thread: self.assertFalse(thread.is_alive())
        self.assertNotIn("遅着の模擬文字", capture.getvalue())
        return code, result

    def test_dry_run_has_no_pbx_socket_or_adapter(self):
        with patch.object(trial, "IncomingConsole", side_effect=AssertionError("dry-run initialized media")):
            result = trial.run(trial.parser().parse_args([]))
        self.assertEqual(result, {"mode": "dry-run", "network_connections": 0, "pbx_started": False})
        with patch.object(trial, "IncomingConsole", side_effect=AssertionError("dry-run initialized media")):
            result = trial.run(trial.parser().parse_args(["--technology", "PJSIP", "--sip-profile", "/not/read/on/dry-run"]))
            live_result = live_trial.run(live_trial.parser().parse_args(["--media", "incoming", "--incoming-technology", "PJSIP",
                                                                       "--incoming-sip-profile", "/not/read/on/dry-run"]))
        self.assertEqual(result["mode"], "dry-run")
        self.assertEqual(live_result["network_connections"], 0)

    def test_invalid_or_wrong_technology_sip_profile_cannot_start_receiver_or_connector(self):
        with tempfile.TemporaryDirectory(prefix="incoming-invalid-profile-", dir=lab.PRIVATE / "runs") as temp:
            path = Path(temp) / "profile.json"
            valid = {"registrar_port": 5060, "username": "fixture-user", "password": "fixture-password", "expiration": 15}
            with patch.object(trial, "IncomingConsole", side_effect=AssertionError("invalid profile initialized media")):
                path.write_text(json.dumps(valid))
                with self.assertRaises(ValueError):
                    trial.run(trial.parser().parse_args(["--accept", "--technology", "Local", "--sip-profile", str(path)]))
                path.write_text(json.dumps({**valid, "unsupported_host": "192.0.2.1"}))
                with self.assertRaises(TypeError):
                    trial.run(trial.parser().parse_args(["--accept", "--technology", "PJSIP", "--sip-profile", str(path)]))
                connector = Mock()
                options = self.live_arguments() + ["--incoming-technology", "PJSIP", "--incoming-sip-profile", str(path)]
                result = live_trial.run(live_trial.parser().parse_args(options), connector=connector, stdin=io.StringIO("synthetic-key\n"))
                self.assertEqual(result["reason"], "error")
                connector.assert_not_called()

    def test_sip_profile_numeric_types_are_refused_before_receiver_and_live_connector(self):
        with tempfile.TemporaryDirectory(prefix="incoming-numeric-profile-", dir=lab.PRIVATE / "runs") as temp:
            path = Path(temp) / "profile.json"
            valid = {"registrar_port": 5060, "username": "fixture-user", "password": "fixture-password", "expiration": 15}
            for field_name, value in (("registrar_port", True), ("registrar_port", 5060.5),
                                      ("expiration", True), ("expiration", 15.5), ("sip_port", True),
                                      ("client_port", 1.5), ("rtp_port", 3), ("rtp_port", 65534)):
                with self.subTest(field=field_name, value=value):
                    path.write_text(json.dumps({**valid, field_name: value}))
                    connector = Mock()
                    with patch.object(trial, "IncomingConsole", side_effect=AssertionError("invalid numeric profile initialized media")) as receiver:
                        with self.assertRaises(ValueError):
                            trial.run(trial.parser().parse_args(["--accept", "--technology", "PJSIP", "--sip-profile", str(path)]))
                        options = self.live_arguments() + ["--incoming-technology", "PJSIP", "--incoming-sip-profile", str(path)]
                        result = live_trial.run(live_trial.parser().parse_args(options), connector=connector, stdin=io.StringIO("synthetic-key\n"))
                        self.assertEqual(result["reason"], "error")
                        receiver.assert_not_called()
                        connector.assert_not_called()

    def test_explicit_sip_addresses_require_complete_valid_profile_before_start(self):
        valid = {"registrar_port": 5060, "username": "fixture-user", "password": "fixture-password", "expiration": 15,
                 "registrar_host": "127.0.0.2", "client_host": "fixture.invalid", "bind_address": "127.0.0.3",
                 "media_address": "127.0.0.3", "identify_address": "127.0.0.2"}
        variants = [{key: value for key, value in valid.items() if key != "media_address"},
                    {**valid, "registrar_host": "127.0.0.2\ncontext=evil"},
                    {**valid, "client_host": "0.0.0.0"}, {**valid, "bind_address": "0.0.0.0"},
                    {**valid, "identify_address": "127.0.0.0/8"}, {**valid, "media_address": "999.1.1.1"}]
        with tempfile.TemporaryDirectory(prefix="incoming-explicit-invalid-", dir=lab.PRIVATE / "runs") as temp:
            path = Path(temp) / "profile.json"
            for profile in variants:
                with self.subTest(profile=profile):
                    path.write_text(json.dumps(profile))
                    connector = Mock()
                    with patch.object(trial, "IncomingConsole", side_effect=AssertionError("invalid profile initialized media")) as receiver:
                        with self.assertRaises(ValueError):
                            trial.run(trial.parser().parse_args(["--accept", "--technology", "PJSIP", "--sip-profile", str(path)]))
                        options = self.live_arguments() + ["--incoming-technology", "PJSIP", "--incoming-sip-profile", str(path)]
                        result = live_trial.run(live_trial.parser().parse_args(options), connector=connector, stdin=io.StringIO("synthetic-key\n"))
                        self.assertEqual(result["reason"], "error")
                        receiver.assert_not_called()
                        connector.assert_not_called()

    def test_registration_profile_legacy_generation_and_explicit_port_conflicts(self):
        from sip_registration import RegistrationProfile, require_owned_udp, write_profile
        with tempfile.TemporaryDirectory(prefix="registration-config-", dir=lab.PRIVATE / "runs") as temp:
            root = Path(temp)
            legacy = root / "legacy"; legacy.mkdir()
            profile = RegistrationProfile(5060, "fixture-user", "fixture-password", 15)
            self.assertIsNone(write_profile(legacy, 19000, 21000, 19091, profile))
            config = (legacy / "etc/pjsip.conf").read_text()
            for line in ("bind=127.0.0.1:19000", "media_address=127.0.0.1", "match=127.0.0.1/32",
                         "server_uri=sip:127.0.0.1:5060", "client_uri=sip:fixture-user@127.0.0.1:5060"):
                self.assertIn(line, config)
            self.assertEqual((legacy / "etc/pjsip.conf").stat().st_mode & 0o777, 0o600)
            self.assertIn("noload=chan_mobile.so", (legacy / "etc/modules.conf").read_text())
            explicit = RegistrationProfile(5060, "fixture-user", "fixture-password", 15,
                registrar_host="127.0.0.2", client_host="fixture.invalid", bind_address="127.0.0.3",
                media_address="127.0.0.3", identify_address="127.0.0.2", sip_port=19001, rtp_port=21002)
            mismatch = root / "mismatch"; mismatch.mkdir()
            with self.assertRaises(ValueError):
                write_profile(mismatch, 19000, 21002, 19091, explicit)
            self.assertFalse((mismatch / "etc").exists())
            configured = root / "explicit"; configured.mkdir()
            self.assertIsNone(write_profile(configured, 19001, 21002, 19091, explicit))
            config = (configured / "etc/pjsip.conf").read_text()
            for line in ("bind=127.0.0.3:19001", "media_address=127.0.0.3", "match=127.0.0.2/32",
                         "server_uri=sip:127.0.0.2:5060", "client_uri=sip:fixture-user@fixture.invalid:5060"):
                self.assertIn(line, config)
            self.assertEqual((configured / "etc/pjsip.conf").stat().st_mode & 0o777, 0o600)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.3", 0))
            require_owned_udp(os.getpid(), "127.0.0.3", sock.getsockname()[1])
            with self.assertRaises(AssertionError):
                require_owned_udp(os.getpid(), "127.0.0.1", sock.getsockname()[1])

    def test_real_local_entrypoint_bidirectional_speech_handoff_and_target_only_end(self):
        caller, stop = AudioCaller(), threading.Event()
        manager = human = None
        origin_at = human_at = None
        unrelated = "unrelated-" + uuid.uuid4().hex
        observations = {}
        def observe(stage, console):
            nonlocal manager, human, origin_at, human_at
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                response = manager.action("Originate", Channel="Local/s@unrelated-local/n", Application="Wait", Data="90",
                                          Async="true", ChannelId=unrelated, OtherChannelId=unrelated + "-other")
                self.assertEqual(response["Response"], "Success")
                response = manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                                          Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
                self.assertEqual(response["Response"], "Success")
                origin_at = time.monotonic()
            if console.call and console.state == "mock-ai":
                if "preparation_failed" not in observations:
                    console.action({"action": "handoff"})
                    self.assertEqual(console.state, "mock-ai")
                    self.assertTrue(console.call["ai"].active)
                    self.assertEqual(console.status()['transcript_coverage']['completeness'], 'unknown')
                    observations["preparation_failed"] = True
                if time.monotonic() - origin_at > 9:
                    frames = [frame for _, frame in list(caller.received)]
                    with wave.open(str(lab.ROOT / "fixtures/greeting.wav"), "rb") as source:
                        pcm = source.readframes(source.getnframes())
                    observations["greeting"] = match_waveform(struct.unpack("<" + "h" * (len(pcm)//2), pcm), frames)
                    observations["outgoing"] = match_incoming_output_waveform(load_clip("prompt"), frames)
                    observations["incoming"] = match_waveform(load_clip("caller"),
                        [struct.unpack("<" + "h" * (len(pcm)//2), pcm) for _, pcm in list(console.call["ai"].server.engine.inputs)])
                    self.assertEqual((console.media()["uuid_verified"], console.media()["identity_authorized"]), ("true", "true"))
                    human = SyntheticHuman(console.human)
                    lab.wait_for(lambda: console.human.status()["ready"], 2, "synthetic human not ready")
                    console.action({"action": "handoff"})
                    self.assertEqual(console.state, "human")
                    self.assertEqual(console.endpoint["owner"], "human")
                    gap = console.status()['transcript_coverage']['human_gap']
                    self.assertEqual((gap['boundary'], gap['route'], gap['ended_at']),
                                     ('handoff-attempt', 'confirmed', None))
                    observations["gated"] = (console.call["ai"].input_sent, console.call["ai"].output_to_bridge_bytes)
                    # A late writer failure on the retired AI is not the cause
                    # of a later human-route hangup.
                    console.call['ai'].transport._record_fault('writer-failed', OSError('retired synthetic failure'))
                    human_at = time.monotonic()
            if console.call and console.state == "human" and human_at and time.monotonic() - human_at > 0.5:
                self.assertEqual((console.call["ai"].input_sent, console.call["ai"].output_to_bridge_bytes), observations["gated"])
                observations["human_strength"] = lab.strength(caller.samples(human_at + 0.1), 900)
                self.assertEqual(manager.variable(unrelated, "UNIQUEID"), unrelated)
                console.action({"action": "hangup"})
                self.assertEqual(manager.variable(unrelated, "UNIQUEID"), unrelated)
                self.assertIsNone(console.resources["asterisk"].poll())
                observations["unrelated_survived_target_end"] = True
                stop.set()
            if stage == "finished" and console.summary:
                self.assertEqual(manager.variable(unrelated, "UNIQUEID"), unrelated)
                observations["summary"] = console.summary
                with self.assertRaises(ValueError): app.run_server(console, 0)
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "22"], observe, stop)
            self.assertEqual(code, 0, result)
            self.assertTrue(result["channel_end_confirmed"])
            self.assertTrue(result["owned_pbx_stopped"])
            self.assertEqual(result["channel_observation"]["technology"], "Local")
            self.assertFalse(result["channel_observation"]["sip_bye_used"])
            self.assertIsNone(result["identifiers"]["sip_call_id"])
            self.assertEqual(result["channel_observation"]["cellular_call_end"], "unconfirmed")
            self.assertTrue(observations["unrelated_survived_target_end"])
            self.assertGreater(min(observations["incoming"]), 0.97)
            self.assertGreater(min(observations["outgoing"]), 0.97)
            self.assertGreater(min(observations["greeting"]), 0.97)
            self.assertGreater(observations["human_strength"], 1800)
            self.assertEqual(observations["summary"]["ai_finalization"], "closed")
            self.assertIsNone(result['media_diagnostic']['first_error'])
            print("INCOMING_LOCAL_WAVEFORMS:", {key: observations[key] for key in ("incoming", "outgoing", "human_strength")})
        finally:
            if human: human.close()
            if manager: manager.close()
            caller.close()

    def test_wrong_event_uuid_and_old_generation_do_not_admit_audio_and_wait_times_out(self):
        manager, sent, measured = None, False, {}
        def observe(stage, console):
            nonlocal manager, sent
            if console.ready.is_set() and not sent:
                sent = True
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                common = {"UserEvent": "DenwaMateIncoming", "CallRecordId": console.call_record_id,
                          "Generation": str(console.generation), "AudioUUID": str(uuid.uuid4()),
                          "ChannelName": "Local/s@denwamate-local-in-00000001;2", "ChannelUniqueid": "unknown-id",
                          "Technology": "Local", "ContextName": console.context}
                manager.action("UserEvent", **{**common, "Generation": str(console.generation + 1)})
                manager.action("UserEvent", **common)
                with socket.create_connection(("127.0.0.1", console.resources["audio_port"]), timeout=1) as wrong:
                    wrong.sendall(b"\x01\x00\x10" + uuid.uuid4().bytes + b"\x10\x01\x40" + bytes(320))
            if console.resources and console.resources.get("bridge") and console.resources["bridge"].poll() is None:
                measured.update(console.media())
                self.assertEqual(console.resources["ai"].input_sent, 0)
            if stage == "finished":
                self.assertIsNone(console.call)
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "1.5", "--max-elapsed", "5"], observe)
            self.assertEqual(code, 1)
            self.assertEqual(result["reason"], "incoming-timeout")
            self.assertFalse(result["channel_end_confirmed"])
            self.assertTrue(result["owned_pbx_stopped"])
            self.assertGreaterEqual(result["rejected_events"], 2)
            self.assertGreaterEqual(int(measured["uuid_rejected"]), 1)
            self.assertEqual(measured["identity_authorized"], "false")
        finally:
            if manager: manager.close()

    def test_startup_and_wait_cancellation_reclaim_without_claiming_channel_end(self):
        for wait_ready in (False, True):
            with self.subTest(wait_ready=wait_ready):
                stop = threading.Event()
                def observe(stage, console):
                    if stage == "poll" and console.resources and console.resources.get("bridge"):
                        if not wait_ready or console.ready.is_set(): stop.set()
                code, result = self.execute(["--accept", "--wait-seconds", "4", "--max-elapsed", "6"], observe, stop)
                self.assertEqual(code, 1)
                self.assertEqual(result["reason"], "interrupted")
                self.assertFalse(result["channel_end_confirmed"])

    def test_measurement_hook_failure_still_reclaims_owned_resources(self):
        stop, consoles = threading.Event(), []
        def observe(stage, console):
            if not consoles: consoles.append(console)
            if console.ready.is_set(): stop.set()
            if stage == "finished": raise RuntimeError("synthetic measurement hook failure")
        with self.assertRaisesRegex(RuntimeError, "measurement hook failure"):
            trial.run(trial.parser().parse_args(["--accept", "--wait-seconds", "4", "--max-elapsed", "6"]),
                      observer=observe, stop_event=stop)
        console = consoles[0]
        self.assertFalse(console.human.thread.is_alive())
        self.assertFalse(console.ami.thread.is_alive())
        self.assertIsNotNone(console.resources["asterisk"].poll())
        self.assertIsNotNone(console.resources["bridge"].poll())
        self.assertFalse(console.resources["directory"].exists())

    def test_public_cli_sigterm_reclaims_waiting_private_pbx(self):
        process = subprocess.Popen([sys.executable, "-B", str(lab.ROOT / "tools/incoming_trial.py"),
                                    "--accept", "--wait-seconds", "10", "--max-elapsed", "15"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            ready = json.loads(process.stdout.readline())
            self.assertEqual((ready["event"], ready["status"]), ("incoming-ready", "waiting-incoming"))
            process.send_signal(signal.SIGTERM)
            remaining, errors = process.communicate(timeout=12)
            result = json.loads(remaining.splitlines()[-1])
            self.assertEqual(process.returncode, 1)
            self.assertEqual(result["reason"], "interrupted")
            self.assertFalse(result["channel_end_confirmed"])
            self.assertTrue(result["owned_pbx_stopped"])
            self.assertFalse(errors)
        finally:
            if process.poll() is None: process.kill()
            process.communicate(timeout=3)

    def test_real_remote_hangup_during_greeting_is_correlated_not_a_sip_bye(self):
        self.run_disconnection(remote_hangup=True)

    def test_reception_history_headless_persistence_and_failure(self):
        """Public setup/incoming path; no real API, audio device or old data."""
        import http.client
        from urllib.request import urlopen
        from websockets.sync.client import connect
        from check_api_setup import settings
        from check_foolproof_ui import fixture, save_capture_exclusive
        from private_store import PrivateKeyStore
        from reception_history import ReceptionHistory, TranscriptArchive

        # A restrictive current umask must not turn an acknowledged save into
        # an unreadable 000 file, whether the lock is new or already exists.
        with tempfile.TemporaryDirectory(prefix='history-umask-', dir=lab.PRIVATE / 'runs') as root:
            for existing_lock in (False, True):
                directory = Path(root) / str(existing_lock)
                directory.mkdir(mode=0o700)
                store = ReceptionHistory(directory)
                if existing_lock: self.assertEqual(store.read(), [])
                sample = {'call_record_id': str(uuid.uuid4()), 'observed_at': 'fixture', 'source': 'mock',
                          'end_reason': 'local-end', 'end_status': 'ended', 'snapshot': 'unavailable', 'fields': None}
                mask = os.umask(0o777)
                try:
                    store.save(sample)
                finally:
                    os.umask(mask)
                self.assertEqual(store.read(), [sample])
                self.assertEqual((directory / store.LOCK).stat().st_mode & 0o777, 0o600)
                self.assertEqual((directory / store.DATA).stat().st_mode & 0o777, 0o600)

        # The switch may have happened even if its response is lost. Retain a
        # conservative, explicitly unconfirmed gap rather than invent success.
        with tempfile.TemporaryDirectory(prefix='history-handoff-reply-', dir=lab.PRIVATE / 'runs') as root:
            identity = str(uuid.uuid4())
            partial = TranscriptArchive(Path(root) / 'private', identity, 1)
            console_view = SimpleNamespace(transcript_archive=partial)
            call = {'call_record_id': identity, 'control_port': 1, 'endpoint': {'audio_uuid': 'fixture'}}
            with patch('incoming_trial.lab.send_control', side_effect=OSError('fixture reply lost')):
                with self.assertRaises(OSError):
                    trial.IncomingConsole.control(console_view, call, 'HANDOFF')
            partial.finish(True, 0)
            uncertain = TranscriptArchive.read(Path(root) / 'private', identity)
            self.assertEqual((uncertain['status'], uncertain['coverage']['completeness'],
                              uncertain['coverage']['human_gap']['route']), ('saved', 'unknown', 'unconfirmed'))

        live_server = app.LoopbackLiveServer("prompt")
        def connector(**_):
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live_server.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            return ai

        def start_call(port, backend="responses"):
            origin = f"http://127.0.0.1:{port}"
            with connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as ws:
                token = json.loads(ws.recv(timeout=3))["token"]
                opts = settings(source="phone-free", backend=backend, elapsed=30)
                if backend == 'client':
                    opts.update(backend_model='', backend_consent=False)
                for action, extra in (("prepare", {"settings": opts}), ("start-test", {})):
                    ws.send(json.dumps({"action": action, "token": token, **extra}))
                    reply = json.loads(ws.recv(timeout=3))
                    self.assertTrue(reply["ok"], (action, reply))

        def control_end(port, console):
            with connect(f"ws://127.0.0.1:{port}/control", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
                ws.send(json.dumps({"action": "hangup", **console.status()["binding"]}))
                while True:
                    reply = json.loads(ws.recv(timeout=5))
                    if reply["type"] == "result": break
                self.assertTrue(reply["ok"], reply)

        def reset(port):
            with connect(f"ws://127.0.0.1:{port}/setup", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
                token = json.loads(ws.recv(timeout=3))["token"]
                ws.send(json.dumps({"action": "reset", "token": token}))
                self.assertTrue(json.loads(ws.recv(timeout=3))["ok"])

        def set_handling(port, identity, status, revision):
            with connect(f'ws://127.0.0.1:{port}/history-control', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                ws.send(json.dumps({'action': 'set-handling', 'call_record_id': identity,
                                    'status': status, 'expected_revision': revision}))
                return json.loads(ws.recv(timeout=5))

        # Simulate an existing user's default without reading the real store.
        # The shared Firefox fixture must inject its own history, even outside
        # this TestCase's default-directory patch.
        default_directory = self.history_directory
        default_store = ReceptionHistory(default_directory)
        private_record = {'call_record_id': str(uuid.uuid4()), 'observed_at': 'fixture-private',
                          'source': 'authorized-live-request', 'end_reason': 'local-end',
                          'end_status': 'ended', 'snapshot': 'unavailable', 'fields': None}
        default_store.save(private_record)
        private_path = default_directory / default_store.DATA
        private_bytes = private_path.read_bytes()
        try:
            with fixture(connector) as (_, server, driver):
                self.assertNotEqual(server.setup.history_store.directory, default_directory)
                self.assertEqual(server.setup.history_store.read(), [])
                self.assertNotIn(private_record['call_record_id'], driver.js("return document.querySelector('#history-list').textContent"))
                self.history_directory = server.setup.history_store.directory
                port = server.setup.port
                driver.call('/url', {'url': 'about:blank'})
                start_call(port)
                lab.wait_for(lambda: server.setup.current is not None and server.setup.current.call is not None and
                             server.setup.current.state == 'mock-ai', 15, 'headless incoming not admitted')
                console = server.setup.current
                peer = console.call['ai']
                engine = live_server.engine
                engine.emit({'type': 'session.delegation.created', 'delegation': {'id': 'history-d', 'target': 'responses'}})
                def response(event): engine.emit({'type': 'response.event', 'delegation_id': 'history-d', 'event': event})
                response({'type': 'response.created', 'response': {'id': 'history-r'}})
                def proposal(tool, field, operation, value, revision, text):
                    question = ""
                    if operation == 'confirm':
                        question = value + 'でよろしいですか'
                        before = peer.output_to_bridge_bytes
                        engine.emit({'type': 'session.output_transcript.delta', 'delta': question, 'start_ms': 0, 'end_ms': 1})
                        engine.emit({'type': 'session.output_audio.delta', 'delta': base64.b64encode(b'\x80' * 160).decode()})
                        lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 3, 'question output missing')
                        time.sleep(0.12)
                    engine.emit({'type': 'session.input_transcript.delta', 'delta': text, 'start_ms': 0, 'end_ms': 1})
                    args = {'field': field, 'operation': operation, 'value': value, 'revision': revision, 'evidence': text, 'question': question}
                    response({'type': 'response.output_item.done', 'item': {'type': 'function_call', 'call_id': tool,
                              'name': 'propose_reception_update', 'arguments': json.dumps(args, ensure_ascii=False)}})
                proposal('name', 'name', 'set', '架空の春野', 0, '架空の春野です')
                proposal('confirm', 'name', 'confirm', '架空の春野', 1, '架空の春野で合っています')
                lab.wait_for(lambda: any(item['tool_call_id'] == 'confirm' for item in peer.ai.reception_audit),
                             4, 'confirmation result missing')
                proposal('purpose', 'purpose', 'set', '見積もりの相談', 0, '見積もりの相談です')
                proposal('purpose-extra', 'purpose', 'append', '予算は小さめ', 1, '予算は小さめです')
                engine.emit({'type': 'session.output_transcript.delta', 'delta': '折り返し先はいかがですか', 'start_ms': 0, 'end_ms': 1})
                proposal('refusal', 'callback', 'refuse', '', 0, '折り返し先はお伝えしません')
                try:
                    lab.wait_for(lambda: console.status()['fields'] == {'name': '確認済み: 架空の春野',
                        'purpose': '確認待ち: 見積もりの相談、予算は小さめ', 'callback': '辞退'}, 6, 'Rust reception not applied')
                except AssertionError:
                    print('HISTORY_FIXTURE_STATE:', console.status()['fields'], peer.ai.delegation_observation(),
                          list(peer.ai.reception_audit), flush=True)
                    raise
                # Exercise the actual incoming WS path beyond its 100-item UI
                # window, with recognizable events on both sides.
                first_count = peer.ai.transcript_count
                for i in range(120):
                    engine.emit({'type': 'session.input_transcript.delta' if i % 2 == 0 else 'session.output_transcript.delta',
                                 'delta': f'全文断片{i:03d}', 'start_ms': 1000 + i * 200, 'end_ms': 1200 + i * 200})
                    if i % 8 == 7:
                        lab.wait_for(lambda: peer.ai.transcript_count >= first_count + i + 1, 4, 'fragment stream stalled')
                lab.wait_for(lambda: peer.ai.transcript_count >= first_count + 120, 5, 'full transcript not received')
                # Changing next-run settings cannot relabel this admitted call.
                console.backend_model = None
                server.setup.connector = None
                # Exercise the actual gate and human route on the same call
                # that is subsequently reread by a new browser and server.
                # The injected late fragment is old AI text, not human speech.
                human = SyntheticHuman(console.human)
                self.addCleanup(human.close)
                lab.wait_for(lambda: console.human.status()['ready'], 3, 'synthetic human not ready')
                fields_before = dict(console.status()['fields'])
                private_text = '架空の非公開指示は履歴へ出さない'
                console._proxy_private_context.append({'revision': 1, 'instruction': private_text})
                late_text = '交代後に届いた旧AI区間の架空文字'
                close_ai = peer.ai.close
                close_entered, release_close = threading.Event(), threading.Event()
                def held_close(*args, **kwargs):
                    close_entered.set()
                    if not release_close.wait(8): raise RuntimeError('fixture close timeout')
                    return close_ai(*args, **kwargs)
                with patch.object(peer.ai, 'close', side_effect=held_close):
                    try:
                        console.action({'action': 'handoff'})
                        self.assertEqual((console.state, console.endpoint['owner']), ('human', 'human'))
                        self.assertTrue(close_entered.wait(4), 'AI finalizer did not reach close')
                        before = peer.ai.transcript_count
                        sent = list(live_server.sent).count('session.input_transcript.delta')
                        engine.emit({'type': 'session.input_transcript.delta', 'delta': late_text,
                                     'start_ms': 40000, 'end_ms': 40100})
                        lab.wait_for(lambda: list(live_server.sent).count('session.input_transcript.delta') > sent,
                                     4, 'late AI text not sent after handoff')
                    finally:
                        release_close.set()
                    lab.wait_for(lambda: peer.ai.transcript_count > before, 4, 'late AI text not received')
                self.assertEqual((console.state, console.endpoint['owner']), ('human', 'human'))
                self.assertEqual(console.status()['fields'], fields_before)
                self.assertFalse(console._proxy_private_context)
                control_end(port, console)
                human.close()
                lab.wait_for(lambda: server.setup.snapshot()['phase'] == 'finished' and not server.setup.thread.is_alive(),
                             15, 'headless call not finished')
                self.assertEqual(console.history_save, 'saved')
                archive = TranscriptArchive.read(self.history_directory, console.call_record_id)
                self.assertEqual((console.transcript_archive.status, archive['status']), ('saved', 'saved'))
                gap = archive['coverage']['human_gap']
                self.assertEqual(archive['coverage']['completeness'], 'incomplete')
                self.assertEqual((gap['boundary'], gap['end_boundary'], gap['route']),
                                 ('handoff-attempt', 'archive-finish', 'confirmed'))
                self.assertTrue(gap['started_at'] and gap['ended_at'])
                driver.call('/url', {'url': f'http://127.0.0.1:{port}/'})
                lab.wait_for(lambda: '有人区間の会話文字は未取得' in
                             driver.js("return document.querySelector('#beginner-transcript').textContent"),
                             8, 'current call coverage not displayed')
                self.assertIn('AI区間で受信した会話文字は保存済み',
                              driver.js("return document.querySelector('#beginner-transcript').textContent"))
                driver.call('/url', {'url': 'about:blank'})
                fragments = archive['fragments']
                self.assertGreater(len(fragments), 120)
                self.assertEqual([part['arrival_sequence'] for part in fragments], list(range(1, len(fragments) + 1)))
                self.assertEqual({part['call_record_id'] for part in fragments}, {console.call_record_id})
                self.assertEqual({part['connection_generation'] for part in fragments}, {console.transcript_generation})
                self.assertEqual({part['ai_segment_id'] for part in fragments}, {peer.ai.ai_segment_id})
                self.assertTrue(any(part['received_after_gate'] for part in fragments))
                late = [part for part in fragments if part['text'] == late_text]
                self.assertEqual(len(late), 1)
                self.assertEqual((late[0]['speaker'], late[0]['received_after_gate'], late[0]['segment']),
                                 ('caller', True, 'ai'))
                self.assertNotIn(private_text, json.dumps(archive, ensure_ascii=False))
                self.assertTrue(any(part['text'] == '全文断片000' and part['speaker'] == 'caller' for part in fragments))
                self.assertTrue(any(part['text'] == '全文断片119' and part['speaker'] == 'assistant' for part in fragments))
                self.assertEqual(len(peer.ai.transcript_snapshot()), 100)
                # Duplicate snapshots must be idempotent, not duplicated in the
                # displayed transcript, and conflicting copies must fail closed.
                copy_dir = self.history_directory.parent / 'transcript-copy'
                copy_dir.mkdir(mode=0o700)
                (copy_dir / 'transcripts').mkdir(mode=0o700)
                source_lines = (self.history_directory / 'transcripts' / (console.call_record_id + '.jsonl')).read_text().splitlines()
                target = copy_dir / 'transcripts' / (console.call_record_id + '.jsonl')
                target.write_text('\n'.join(source_lines[:2] + [source_lines[1]] + source_lines[2:]) + '\n')
                target.chmod(0o600)
                self.assertEqual(TranscriptArchive.read(copy_dir, console.call_record_id), archive)
                # Existing v1 files have no coverage field; they remain
                # readable, but cannot establish full-call completeness.
                legacy_end = json.loads(source_lines[-1]); legacy_end.pop('coverage')
                target.write_text('\n'.join(source_lines[:-1] + [json.dumps(legacy_end)]) + '\n')
                legacy_archive = TranscriptArchive.read(copy_dir, console.call_record_id)
                self.assertEqual(legacy_archive['status'], 'saved')
                self.assertEqual(legacy_archive['coverage']['completeness'], 'unknown')
                self.assertIsNone(legacy_archive['coverage']['human_gap'])
                duplicate = json.loads(source_lines[1]); duplicate['text'] += '相反'
                target.write_text('\n'.join(source_lines[:2] + [json.dumps(duplicate, ensure_ascii=False)] + source_lines[2:]) + '\n')
                with self.assertRaises(ValueError): TranscriptArchive.read(copy_dir, console.call_record_id)
                history = server.setup.history_store
                records = history.read()
                self.assertEqual(len(records), 1)
                self.assertEqual(private_path.read_bytes(), private_bytes)
                record = records[0]
                self.assertEqual(record['call_record_id'], console.call_record_id)
                self.assertEqual((record['source'], record['end_status']), ('injected-test', 'ended'))
                self.assertIn(record['snapshot'], ('terminal', 'frozen'))
                self.assertEqual([record['fields'][x]['state'] for x in ('name', 'purpose', 'callback')],
                                 ['confirmed', 'pending', 'refused'])
                self.assertEqual(record['fields']['purpose']['value'], '見積もりの相談、予算は小さめ')
                self.assertEqual(record['confirmations']['name']['answer'], '架空の春野で合っています')
                self.assertEqual(record['confirmations']['name']['question'], '架空の春野でよろしいですか')
                # Projection only: this does not connect to a paid API.
                for live, kind, expected in ((False, 'mock-websocket', 'mock'),
                                             (True, 'injected-test', 'injected-test'),
                                             (True, 'authorized-live-request', 'authorized-live-request')):
                    sink = Mock()
                    view = SimpleNamespace(summary={'end_reason': 'media-fault', 'channel_observation': {'ended': False}},
                        live_mode=live, connector_kind=kind, reception_snapshot_kind='last-observed',
                        reception_snapshot=console.reception_snapshot, reception_confirmations=console.reception_confirmations,
                        candidate_provenance=console.candidate_provenance, history_store=sink)
                    trial.IncomingConsole.after_finish(view, {'call_record_id': console.call_record_id})
                    projected = sink.save.call_args.args[0]
                    self.assertEqual((projected['source'], projected['end_status'], projected['snapshot']),
                                     (expected, 'fault', 'last-observed'))
                    self.assertEqual(view.history_save, 'saved')
                raw = (self.history_directory / history.DATA).read_bytes()
                self.assertNotIn(b'synthetic-key', raw)
                self.assertNotIn('架空の春野です'.encode(), raw)
                history.save(record)
                self.assertEqual((self.history_directory / history.DATA).read_bytes(), raw)
                self.assertEqual(len(history.read()), 1)
                import copy, fcntl
                conflict = copy.deepcopy(record)
                conflict['fields']['purpose']['value'] = '別の架空用件'
                with self.assertRaises(ValueError): history.save(conflict)
                self.assertEqual((self.history_directory / history.DATA).read_bytes(), raw)
                history.save(record)
                lock_fd = os.open(self.history_directory / history.LOCK, os.O_RDWR)
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    with self.assertRaises(BlockingIOError): ReceptionHistory(self.history_directory).read()
                    with self.assertRaises(BlockingIOError):
                        ReceptionHistory(self.history_directory).set_handling(record['call_record_id'], 'in_progress', 0)
                    self.assertEqual((self.history_directory / history.DATA).read_bytes(), raw)
                finally:
                    os.close(lock_fd)
                reset(port)
                self.assertEqual(len(history.read()), 1)

                # A genuinely new Firefox session/profile never received the call.
                driver.call('', method='DELETE'); driver.session = None
                caps = driver.request('/session', {'capabilities': {'alwaysMatch': {'browserName': 'firefox', 'webSocketUrl': True,
                    'moz:firefoxOptions': {'binary': '/snap/firefox/current/usr/lib/firefox/firefox', 'args': ['-headless'],
                    'prefs': {'media.volume_scale': '0.0', 'toolkit.telemetry.enabled': False,
                              'datareporting.policy.dataSubmissionEnabled': False, 'network.captive-portal-service.enabled': False}}}}})
                driver.session, driver.bidi_url, driver.context_id = caps['sessionId'], caps['capabilities']['webSocketUrl'], None
                driver.call('/url', {'url': f'http://127.0.0.1:{port}/'})
                lab.wait_for(lambda: '架空の春野' in driver.text('#history-list'), 8, 'new Firefox did not read server history')
                self.assertIsNone(driver.js("return localStorage.getItem('denwamate.reception-history.v1')"))
                driver.js("showWorkspace('history');return true")
                text = driver.text('#history-list')
                for item in ('確認済み', '確認待ち', '辞退', '予算は小さめ'):
                    self.assertIn(item, text)
                self.assertIn('漢字は確認されていません', driver.text('#history-name-note'))
                driver.js("document.querySelector('#history-list details').open=true;return true")
                self.assertIn('架空の春野でよろしいですか', driver.text('#history-list'))
                self.assertIn('架空の春野で合っています', driver.text('#history-list'))
                self.assertIn('相手の聴取を証明しません', driver.text('#history-list'))
                legacy = [{'id': 'old-browser-fixture', 'observedAt': 'fixture-time', 'summary': '以前のブラウザ履歴'},
                          {'id': console.call_record_id, 'observedAt': 'fixture-time', 'summary': '重複する古い画面結果'}]
                driver.js("localStorage.setItem('denwamate.reception-history.v1', " + json.dumps(json.dumps(legacy, ensure_ascii=False)) + ");return true")
                driver.call('/refresh', {})
                lab.wait_for(lambda: '以前のブラウザ履歴' in driver.text('#history-list') and
                             '架空の春野' in driver.text('#history-list'), 8, 'legacy and server history not displayed')
                self.assertIn('このブラウザで保存', driver.text('#history-list'))
                self.assertNotIn('重複する古い画面結果', driver.text('#history-list'))
                self.assertEqual(driver.js("return JSON.parse(localStorage.getItem('denwamate.reception-history.v1'))"), legacy)

                with self.subTest(browser_history='malformed-existing-record'):
                    driver.js("localStorage.setItem('denwamate.reception-history.v1','{broken-local-fixture');return true")
                    driver.call('/refresh', {})
                    lab.wait_for(lambda: console.call_record_id in driver.js("return Array.from(document.querySelectorAll('#history-list li[data-call-id]'), e=>e.dataset.callId)") and
                                 '以前のブラウザ内の記録は読み取れないか' in driver.text('#history-status'),
                                 8, 'legacy corruption hid valid server history')
                    self.assertIn('受付履歴: 1件', driver.text('#history-status'))
                    self.assertEqual(driver.js("return localStorage.getItem('denwamate.reception-history.v1')"), '{broken-local-fixture')
                    driver.js("localStorage.setItem('denwamate.reception-history.v1', " + json.dumps(json.dumps(legacy, ensure_ascii=False)) + ");return true")
                for operation in ('getItem', 'setItem'):
                    with self.subTest(browser_history=operation):
                        driver.js("const op=" + json.dumps(operation) + ";window.historyStorageOriginal=Storage.prototype[op];Storage.prototype[op]=function(key,...rest){if(key==='denwamate.reception-history.v1')throw new DOMException('fixture storage unavailable',op==='getItem'?'SecurityError':'QuotaExceededError');return window.historyStorageOriginal.call(this,key,...rest)};return true")
                        unsaved_id = str(uuid.uuid4())
                        try:
                            driver.js("updateReceptionHistory({identifiers:{call_record_id:" + json.dumps(unsaved_id) + "}},'unsaved fixture summary');return true")
                            self.assertIn(console.call_record_id, driver.js("return Array.from(document.querySelectorAll('#history-list li[data-call-id]'), e=>e.dataset.callId)"))
                            self.assertIn('受付履歴: 1件', driver.text('#history-status'))
                            self.assertIn('以前のブラウザ内の記録は読み取れないか', driver.text('#history-status'))
                            self.assertNotIn('unsaved fixture summary', driver.js("return document.querySelector('#history-list').textContent"))
                        finally:
                            driver.js("Storage.prototype[" + json.dumps(operation) + "]=window.historyStorageOriginal;delete window.historyStorageOriginal;return true")
                        self.assertEqual(driver.js("return JSON.parse(localStorage.getItem('denwamate.reception-history.v1'))"), legacy)
                driver.js("updateReceptionHistory();return true")
                driver.js("showWorkspace('history');document.querySelectorAll('#history-list li > details').forEach(e=>e.open=true);return true")
                capture_parent = lab.PRIVATE / 'runs' / 'reception-handling-ui'
                capture_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                capture_dir = Path(tempfile.mkdtemp(prefix='capture-', dir=capture_parent))
                transcript_button = f'li[data-call-id="{record["call_record_id"]}"] .history-transcript-button'
                driver.click(transcript_button)
                lab.wait_for(lambda: '全文断片000' in driver.text('#history-list') and '全文断片119' in driver.text('#history-list'),
                             8, 'full selected transcript not displayed')
                self.assertIn('相手（音声認識）', driver.text('#history-list'))
                self.assertIn('AI（生成文字）', driver.text('#history-list'))
                self.assertIn('AI区間で受信した会話文字は保存済み', driver.text('#history-list'))
                self.assertIn('通話全体の会話文字は不完全', driver.text('#history-list'))
                self.assertIn('有人区間の会話文字は未取得', driver.text('#history-list'))
                self.assertIn('停止・交代後の遅着', driver.text('#history-list'))
                self.assertNotIn(private_text, driver.text('#history-list'))
                driver.js("document.querySelector('.history-transcript').scrollIntoView({block:'center'});return true")
                save_capture_exclusive(capture_dir / 'full-transcript.png', base64.b64decode(driver.call('/screenshot')))

                # Two independently loaded pages retain their own revision.
                # A stale page must not overwrite the first page's update.
                selector = f'li[data-call-id="{record["call_record_id"]}"]'
                def select_status(value):
                    driver.js('const s=document.querySelector(' + json.dumps(selector + ' select') + ');s.value=' +
                              json.dumps(value) + ";s.dispatchEvent(new Event('change',{bubbles:true}));return true")
                def save_status(): driver.click(selector + ' button')
                def wait_notice(fragment):
                    lab.wait_for(lambda: fragment in driver.text('#history-action-status'), 8, 'handling result not visible: ' + fragment)
                self.assertTrue(driver.js('const e=document.querySelector(' + json.dumps(selector + ' select') + ');' +
                    'e.focus();updateReceptionHistory({identifiers:{call_record_id:' + json.dumps(record['call_record_id']) +
                    '}},"ignored fixture");return e===document.querySelector(' + json.dumps(selector + ' select') + ') && document.activeElement===e'))
                first = driver.call('/window')
                driver.js("window.open(location.href,'_blank');return true")
                lab.wait_for(lambda: len(driver.call('/window/handles')) == 2, 8, 'second history page unavailable')
                second_window = next(handle for handle in driver.call('/window/handles') if handle != first)
                driver.call('/window', {'handle': second_window})
                lab.wait_for(lambda: driver.js('return !!document.querySelector(' + json.dumps(selector + ' select') + ')'), 8, 'second page did not load history')
                driver.js("showWorkspace('history');document.querySelectorAll('#history-list li > details').forEach(e=>e.open=true);return true")
                self.assertIn('保存済み: 未対応', driver.text(selector))
                driver.call('/window', {'handle': first})
                entered, release = threading.Event(), threading.Event()
                real_set_handling = history.set_handling
                def held_update(*args):
                    entered.set()
                    if not release.wait(5): raise OSError('fixture update timeout')
                    return real_set_handling(*args)
                with patch.object(history, 'set_handling', side_effect=held_update) as updating:
                    try:
                        select_status('in_progress'); save_status()
                        self.assertTrue(entered.wait(5), 'handling request did not enter store')
                        wait_notice('保存中')
                        self.assertTrue(driver.js('return document.querySelector(' + json.dumps(selector + ' select') + ').disabled && document.querySelector(' + json.dumps(selector + ' button') + ').disabled'))
                        driver.js('document.querySelector(' + json.dumps(selector + ' button') + ').dispatchEvent(new MouseEvent("click",{bubbles:true}));return true')
                        self.assertEqual(updating.call_count, 1)
                    finally:
                        release.set()
                    wait_notice('として保存しました')
                self.assertEqual(history.read()[0]['handling'], {'status': 'in_progress', 'revision': 1})
                after_first = (self.history_directory / history.DATA).read_bytes()
                self.assertEqual(set_handling(port, record['call_record_id'], 'in_progress', 0), {'ok': False, 'error': 'conflict'})
                self.assertEqual((self.history_directory / history.DATA).read_bytes(), after_first)
                self.assertEqual(set_handling(port, str(uuid.uuid4()), 'done', 0), {'ok': False, 'error': 'unconfirmed'})
                self.assertEqual((self.history_directory / history.DATA).read_bytes(), after_first)
                # Repeated terminal notifications compare the immutable receipt,
                # not the separately managed status, and never reset it.
                history.save(record)
                self.assertEqual((self.history_directory / history.DATA).read_bytes(), after_first)

                driver.call('/window', {'handle': second_window})
                select_status('done'); save_status(); wait_notice('別の画面で変更')
                self.assertTrue(driver.js('return document.querySelector(' + json.dumps(selector + ' select') + ').disabled'))
                self.assertEqual(history.read()[0]['handling']['status'], 'in_progress')
                driver.js("document.querySelector('#reception-history').scrollIntoView({block:'start'});return true")
                save_capture_exclusive(capture_dir / 'conflict.png', base64.b64decode(driver.call('/screenshot')))
                driver.click('#history-refresh'); wait_notice('最新の保存内容を読み込みました')
                self.assertIn('保存済み: 対応中', driver.text(selector))
                select_status('done'); save_status(); wait_notice('として保存しました')
                self.assertEqual(history.read()[0]['handling'], {'status': 'done', 'revision': 2})

                driver.call('/window', {'handle': first})
                driver.click('#history-refresh')
                lab.wait_for(lambda: '保存済み: 対応済み' in driver.text(selector), 8, 'first page did not refresh')
                # Deliver the real request to the server, but discard its reply.
                # The page must remain unconfirmed until a fresh read.
                driver.js("""
                  window.fixtureNativeWebSocket=window.WebSocket;
                  window.WebSocket=function(url,...args) {
                    const real=new window.fixtureNativeWebSocket(url,...args);
                    if (!url.endsWith('/history-control')) return real;
                    const proxy={send: data=>real.send(data),close:()=>real.close()};
                    real.onopen=()=>proxy.onopen?.(); real.onerror=()=>proxy.onerror?.();
                    real.onclose=()=>proxy.onclose?.(); real.onmessage=()=>proxy.onclose?.();
                    return proxy;
                  }; return true;
                """)
                select_status('unhandled'); save_status(); wait_notice('保存結果は未確認')
                self.assertEqual(history.read()[0]['handling'], {'status': 'unhandled', 'revision': 3})
                self.assertIn('前回読込: 対応済み・最新未確認', driver.text(selector))
                self.assertTrue(driver.js('return document.querySelector(' + json.dumps(selector + ' select') + ').disabled'))
                save_capture_exclusive(capture_dir / 'reply-lost.png', base64.b64decode(driver.call('/screenshot')))
                driver.js('window.WebSocket=window.fixtureNativeWebSocket;delete window.fixtureNativeWebSocket;return true')
                driver.click('#history-refresh'); wait_notice('最新の保存内容を読み込みました')
                self.assertIn('保存済み: 未対応', driver.text(selector))

                # Failure before replace leaves the old bytes; failure after
                # replace is also unconfirmed until a new read observes it.
                before_failure = (self.history_directory / history.DATA).read_bytes()
                with patch('reception_history.os.replace', side_effect=OSError('fixture write failure')):
                    select_status('in_progress'); save_status(); wait_notice('保存結果は未確認')
                self.assertEqual((self.history_directory / history.DATA).read_bytes(), before_failure)
                driver.click('#history-refresh'); wait_notice('最新の保存内容を読み込みました')
                real_fsync = os.fsync
                def fail_directory_sync(fd):
                    import stat
                    if stat.S_ISDIR(os.fstat(fd).st_mode): raise OSError('fixture directory sync failure')
                    return real_fsync(fd)
                with patch('reception_history.os.fsync', side_effect=fail_directory_sync):
                    select_status('in_progress'); save_status(); wait_notice('保存結果は未確認')
                self.assertEqual(history.read()[0]['handling'], {'status': 'in_progress', 'revision': 4})
                self.assertIn('前回読込: 未対応・最新未確認', driver.text(selector))
                driver.click('#history-refresh'); wait_notice('最新の保存内容を読み込みました')
                self.assertIn('保存済み: 対応中', driver.text(selector))
                select_status('done'); save_status(); wait_notice('として保存しました')
                updated = history.read()[0]
                self.assertEqual(updated['handling'], {'status': 'done', 'revision': 5})
                self.assertEqual({k: v for k, v in updated.items() if k != 'handling'}, record)
                record = updated

                # A fresh Firefox profile reads the changed status, not the
                # previous page's localStorage or JS state.
                driver.call('/window', {'handle': second_window}); driver.call('/window', method='DELETE')
                driver.call('/window', {'handle': first})
                driver.call('', method='DELETE'); driver.session = None
                caps = driver.request('/session', {'capabilities': {'alwaysMatch': {'browserName': 'firefox', 'webSocketUrl': True,
                    'moz:firefoxOptions': {'binary': '/snap/firefox/current/usr/lib/firefox/firefox', 'args': ['-headless'],
                    'prefs': {'media.volume_scale': '0.0', 'toolkit.telemetry.enabled': False,
                              'datareporting.policy.dataSubmissionEnabled': False, 'network.captive-portal-service.enabled': False}}}}})
                driver.session, driver.bidi_url, driver.context_id = caps['sessionId'], caps['capabilities']['webSocketUrl'], None
                if driver.bidi: driver.bidi.close(); driver.bidi = None
                driver.call('/url', {'url': f'http://127.0.0.1:{port}/'})
                lab.wait_for(lambda: '保存済み: 対応済み' in driver.js('return document.querySelector(' + json.dumps(selector) + ')?.textContent || ""'),
                             8, 'new Firefox lost handling state')
                self.assertIsNone(driver.js("return localStorage.getItem('denwamate.reception-history.v1')"))
                driver.js("showWorkspace('history');document.querySelectorAll('#history-list li > details').forEach(e=>e.open=true);return true")
                for width, label in ((1360, 'desktop'), (390, 'narrow')):
                    driver.viewport(width, 1000)
                    if width == 390:
                        select_status('in_progress'); save_status(); wait_notice('として保存しました')
                        self.assertEqual(history.read()[0]['handling'], {'status': 'in_progress', 'revision': 6})
                    driver.js("document.querySelector('#reception-history').scrollIntoView({block:'start'});return true")
                    self.assertTrue(driver.js('return document.documentElement.scrollWidth<=innerWidth'))
                    save_capture_exclusive(capture_dir / (label + '.png'), base64.b64decode(driver.call('/screenshot')))
                    if width == 390:
                        select_status('done'); save_status(); wait_notice('として保存しました')
                        record = history.read()[0]
                        self.assertEqual(record['handling'], {'status': 'done', 'revision': 7})
                print('RECEPTION_HISTORY_FIREFOX:', capture_dir, flush=True)

                # Exact local Host/Origin/query boundary, even after reset.
                for path, host, origin, expected in (('/reception-history', f'127.0.0.1:{port}', None, 200),
                        ('/reception-history', f'127.0.0.1:{port}', 'http://example.invalid', 403),
                        ('/reception-history', f'evil.invalid:{port}', None, 403),
                        ('/reception-history?x=1', f'127.0.0.1:{port}', None, 403),
                        ('/history-control', f'127.0.0.1:{port}', None, 403),
                        ('/history-control', f'127.0.0.1:{port}', 'http://example.invalid', 403),
                        ('/history-control', f'evil.invalid:{port}', f'http://127.0.0.1:{port}', 403),
                        ('/history-control?x=1', f'127.0.0.1:{port}', f'http://127.0.0.1:{port}', 403),
                        (f'/reception-transcript/{record["call_record_id"]}', f'127.0.0.1:{port}', None, 200),
                        (f'/reception-transcript/{record["call_record_id"]}', f'evil.invalid:{port}', None, 403),
                        (f'/reception-transcript/{record["call_record_id"]}', f'127.0.0.1:{port}', 'http://example.invalid', 403),
                        (f'/reception-transcript/{record["call_record_id"]}?x=1', f'127.0.0.1:{port}', None, 403)):
                    client = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                    try:
                        headers = {'Host': host}
                        if origin: headers['Origin'] = origin
                        client.request('GET', path, headers=headers)
                        reply = client.getresponse(); body = reply.read()
                        self.assertEqual(reply.status, expected)
                        if expected == 403: self.assertNotIn('架空の春野'.encode(), body)
                    finally: client.close()

                # Stop an owned server and start a fresh one on the same port,
                # with a new console and store object, not a retained cache.
                workspace = Path(tempfile.mkdtemp(prefix='history-restart-', dir=lab.PRIVATE / 'runs'))
                self.addCleanup(lambda: __import__('shutil').rmtree(workspace))
                new_port = lab.reserve_port(socket.SOCK_STREAM)
                for generation in (1, 2):
                    current_workspace = workspace / str(generation)
                    current_workspace.mkdir()
                    restarted_mock = app.Console(current_workspace)
                    try:
                        with app.run_server(restarted_mock, new_port, setup_key_store=PrivateKeyStore(current_workspace / 'keys'),
                                            setup_history_store=ReceptionHistory(self.history_directory)) as restarted:
                            thread = threading.Thread(target=restarted.serve_forever, daemon=True); thread.start()
                            try:
                                driver.call('/url', {'url': f'http://127.0.0.1:{new_port}/'})
                                lab.wait_for(lambda: '架空の春野' in driver.text('#history-list'), 8, 'restart lost history')
                                with urlopen(f'http://127.0.0.1:{new_port}/reception-history', timeout=3) as reply:
                                    self.assertEqual(json.load(reply)['records'], [record])
                                with urlopen(f'http://127.0.0.1:{new_port}/reception-transcript/{record["call_record_id"]}', timeout=3) as reply:
                                    self.assertEqual(json.load(reply), archive)
                                driver.js("showWorkspace('history');document.querySelectorAll('#history-list li > details').forEach(e=>e.open=true);return true")
                                restart_selector = f'li[data-call-id="{record["call_record_id"]}"] .history-transcript-button'
                                driver.click(restart_selector)
                                lab.wait_for(lambda: '全文断片000' in driver.text('#history-list') and
                                             '全文断片119' in driver.text('#history-list'), 8, 'restart did not display full text')
                                self.assertIn('通話全体の会話文字は不完全', driver.text('#history-list'))
                                self.assertIn('有人区間の会話文字は未取得', driver.text('#history-list'))
                                self.assertIn('停止・交代後の遅着', driver.text('#history-list'))
                                driver.call('/url', {'url': 'about:blank'})
                            finally:
                                restarted.shutdown(); thread.join(3)
                                self.assertFalse(thread.is_alive())
                    finally:
                        restarted_mock.close()

                # A next call has fresh fields; an end acknowledgement failure
                # remains unconfirmed even though the owned channel is cleaned up.
                next_server = app.LoopbackLiveServer('prompt')
                def next_connector(**_):
                    ai = app.OpenAILiveAdapter.connect_local(f'ws://127.0.0.1:{next_server.port}/v1/live/sessions')
                    ai.transport = BoundedWebSocketTransport(ai.transport)
                    return ai
                try:
                    server.setup.connector = next_connector
                    start_call(port, backend='client')
                    lab.wait_for(lambda: server.setup.current is not None and server.setup.current.call is not None and
                                 server.setup.current.state == 'mock-ai', 15, 'next call not admitted')
                    second = server.setup.current
                    self.assertNotEqual(second.call_record_id, console.call_record_id)
                    self.assertEqual(second.status()['fields'], {'name': '未取得', 'purpose': '未取得', 'callback': '未取得'})
                    # This call was admitted in client mode. A later setting
                    # change must not enable Responses-only reminders on it.
                    next_peer, next_engine = second.call['ai'], next_server.engine
                    next_engine.emit({'type': 'session.input_transcript.delta', 'delta': '夏子です', 'start_ms': 1, 'end_ms': 2})
                    lab.wait_for(lambda: any(event[0] == 'caller' and event[2] == '夏子です'
                                             for event in next_peer.completion_observation()['timeline']),
                                 4, 'client-mode evidence not retained')
                    proposal_result = next_peer.ai.reception_proposal('client-fixture', 'client-name',
                        {'field': 'name', 'operation': 'set', 'value': '夏子', 'revision': 0,
                         'evidence': '夏子です', 'question': ''})
                    self.assertEqual((proposal_result['status'], proposal_result['fields']['name']), ('applied', '確認待ち: 夏子'))
                    second.backend_model = 'configured-after-start'
                    self.assertEqual(second.status()['reception_mode'], 'client')
                    with patch.object(next_peer.ai, 'append_instructions') as reminder:
                        next_engine.emit({'type': 'session.output_transcript.delta', 'delta': 'お名前は夏子でよろしいですか?',
                                          'start_ms': 3, 'end_ms': 4})
                        next_engine.emit({'type': 'session.input_transcript.delta', 'delta': 'はい、夏子です',
                                          'start_ms': 5, 'end_ms': 6})
                        next_engine.emit({'type': 'session.usage.updated', 'usage': {'seconds': 1}})
                        lab.wait_for(lambda: next_peer.ai.usage_seconds == 1, 4, 'client-mode reply not processed')
                        reminder.assert_not_called()
                    original_end = trial.IncomingConsole.end_channel
                    def unconfirmed_end(current, call):
                        original_end(current, call)
                        return False
                    with patch.object(trial.IncomingConsole, 'end_channel', unconfirmed_end):
                        control_end(port, second)
                        lab.wait_for(lambda: server.setup.snapshot()['phase'] == 'finished' and not server.setup.thread.is_alive(),
                                     15, 'unconfirmed call not finished')
                    saved = history.read()
                    self.assertEqual(len(saved), 2)
                    self.assertEqual((saved[1]['call_record_id'], saved[1]['end_status'], saved[1]['end_reason']),
                                     (second.call_record_id, 'unconfirmed', 'end-unconfirmed'))
                    self.assertNotIn('架空の春野', json.dumps(saved[1], ensure_ascii=False))
                    second_text = TranscriptArchive.read(self.history_directory, second.call_record_id)
                    self.assertEqual(second_text['call_record_id'], second.call_record_id)
                    self.assertEqual(second_text['coverage']['completeness'], 'unknown')
                    self.assertIsNone(second_text['coverage']['human_gap'])
                    self.assertNotIn('全文断片000', json.dumps(second_text, ensure_ascii=False))
                    self.assertNotIn('handling', saved[1])
                    reply = set_handling(port, second.call_record_id, 'in_progress', 0)
                    self.assertTrue(reply['ok'], reply)
                    saved = history.read()
                    self.assertEqual(saved[0], record)
                    self.assertEqual(saved[1]['handling'], {'status': 'in_progress', 'revision': 1})
                    driver.call('/url', {'url': f'http://127.0.0.1:{port}/'})
                    lab.wait_for(lambda: '通話終了は未確認' in driver.text('#history-list') and
                                 second.call_record_id in driver.js("return Array.from(document.querySelectorAll('#history-list li[data-call-id]'), e=>e.dataset.callId)"), 8, 'unconfirmed record not displayed')
                    reset(port)
                finally:
                    next_server.close()

                # A real write error is not a save or a fabricated success.
                failure_server = app.LoopbackLiveServer('prompt')
                def failure_connector(**_):
                    ai = app.OpenAILiveAdapter.connect_local(f'ws://127.0.0.1:{failure_server.port}/v1/live/sessions')
                    ai.transport = BoundedWebSocketTransport(ai.transport)
                    return ai
                try:
                    server.setup.connector = failure_connector
                    start_call(port, backend='client')
                    lab.wait_for(lambda: server.setup.current is not None and server.setup.current.call is not None and
                                 server.setup.current.state == 'mock-ai', 15, 'failure case not admitted')
                    third = server.setup.current
                    with patch.object(third.transcript_archive, '_write', side_effect=OSError('fixture transcript failure')):
                        failure_server.engine.emit({'type': 'session.input_transcript.delta', 'delta': '未保存断片', 'start_ms': 1, 'end_ms': 2})
                        lab.wait_for(lambda: third.status()['transcript_save'] == 'failed', 4, 'transcript failure hidden')
                    with patch('reception_history.os.replace', side_effect=OSError('fixture write failure')):
                        control_end(port, third)
                        lab.wait_for(lambda: server.setup.snapshot()['phase'] == 'finished', 15, 'failed-save call not finished')
                    self.assertEqual(third.history_save, 'failed')
                    self.assertEqual(TranscriptArchive.read(self.history_directory, third.call_record_id)['status'], 'incomplete')
                    self.assertEqual(history.read(), saved)
                    driver.call('/url', {'url': f'http://127.0.0.1:{port}/'})
                    lab.wait_for(lambda: '直近の保存は失敗' in driver.text('#history-status'), 8, 'save failure not displayed')
                    self.assertNotIn(third.call_record_id, [r['call_record_id'] for r in history.read()])
                    driver.js("showWorkspace('history');document.querySelector('#reception-history').scrollIntoView();return true")
                    save_capture_exclusive(capture_dir / 'save-failure.png', base64.b64decode(driver.call('/screenshot')))
                finally:
                    failure_server.close()

                # Render a stored in-progress snapshot via the actual history
                # endpoint, without reporting its call as ended.
                active_ui = copy.deepcopy(record)
                active_ui['call_record_id'] = str(uuid.uuid4())
                active_ui.pop('handling', None)
                active_ui.update(end_reason='reception-active', end_status='unconfirmed', snapshot='last-observed')
                for item in active_ui['fields'].values(): item['state'] = 'confirmed'
                active_ui['fields']['callback'] = {'state': 'confirmed', 'value': '09012345678', 'revision': 1}
                # Synthetic UI fixture: semantic confirmation must not claim
                # playback or label an interpreted target as raw AI speech.
                active_ui['confirmations']['name'].update(
                    question='直前に整理した氏名', question_spans=[],
                    output_state='llm-semantic', output_first=None, output_last=None)
                history.save(active_ui)
                driver.call('/refresh', {})
                active_selector = f'li[data-call-id="{active_ui["call_record_id"]}"]'
                def active_text():
                    return driver.js('return document.querySelector(' + json.dumps(active_selector) + ')?.textContent || ""')
                lab.wait_for(active_text, 8, 'active reception history not displayed')
                active_label = driver.js('return document.querySelector(' + json.dumps(active_selector) + ').textContent')
                self.assertIn('受付中・通話終了は未確認', active_label)
                self.assertNotIn('通話の終了を記録', active_label)
                driver.js('showWorkspace("history");document.querySelector(' + json.dumps(active_selector + ' > details') +
                          ').open=true;document.querySelectorAll(' + json.dumps(active_selector + ' details details') + ').forEach(d=>d.open=true);return true')
                semantic_text = driver.text(active_selector)
                self.assertIn('確認対象の値: ' + active_ui['fields']['name']['value'], semantic_text)
                self.assertIn('AIの確認内容（AIの解釈）: 直前に整理した氏名', semantic_text)
                self.assertIn('確認方法: AIによる意味の判断', semantic_text)
                self.assertNotIn('AIの確認文（生成文字）: 直前に整理した氏名', semantic_text)
                self.assertNotIn('送出区間: null', semantic_text)
                self.assertTrue(driver.js('showWorkspace("history");const e=document.querySelector(' +
                    json.dumps(active_selector + ' .history-confirmation') + ');e.scrollIntoView({block:"center"});' +
                    'const r=e.getBoundingClientRect();return r.height>0 && r.top>=0 && r.top<innerHeight'))
                save_capture_exclusive(capture_dir / 'semantic-confirmation.png', base64.b64decode(driver.call('/screenshot')))

                # Project successive active Rust snapshots through the public
                # status endpoint. Confirm does not increment a field revision;
                # neither edit may leave the old receipt visible as current.
                display_console = server.setup.current or server.setup.mock
                base_status = display_console.status()
                projected_fields = copy.deepcopy(active_ui['fields'])
                def active_history_status():
                    view = copy.deepcopy(base_status)
                    fields = projected_fields
                    view.update(binding={**view.get('binding', {}), 'call_record_id': active_ui['call_record_id']},
                                summary=None, history_save='saved',
                                fields={k: ('確認済み: ' if v['state'] == 'confirmed' else '確認待ち: ') + v['value']
                                        for k, v in fields.items()},
                                field_revisions={k: v['revision'] for k, v in fields.items()})
                    return view
                with patch.object(display_console, 'status', side_effect=active_history_status):
                    self.assertTrue(set_handling(port, active_ui['call_record_id'], 'in_progress', 0)['ok'])
                    driver.call('/refresh', {})
                    lab.wait_for(lambda: '保存済み: 対応中' in active_text(), 8, 'active handling not loaded')
                    driver.js("showWorkspace('history');document.querySelectorAll('#history-list li > details').forEach(e=>e.open=true);return true")
                    driver.js('const s=document.querySelector(' + json.dumps(active_selector + ' select') + ');' +
                              "s.value='done';s.dispatchEvent(new Event('change',{bubbles:true}));return true")
                    self.assertTrue(driver.js('const e=document.querySelector(' + json.dumps(active_selector + ' select') + ');' +
                        'e.focus();return refreshReceptionHistory({preserveDrafts:true}).then(()=>e===document.querySelector(' +
                        json.dumps(active_selector + ' select') + ') && document.activeElement===e)'))
                    active_ui['fields']['callback'] = {'state': 'pending', 'value': '09012345679', 'revision': 2}
                    history.save(active_ui)
                    projected_fields = copy.deepcopy(active_ui['fields'])
                    lab.wait_for(lambda: '確認待ち: 09012345679' in active_text(),
                                 8, 'active correction left a stale confirmed history receipt')
                    self.assertNotIn('確認済み: 09012345678', driver.text(active_selector))
                    self.assertEqual(driver.js('return document.querySelector(' + json.dumps(active_selector + ' select') + ').value'), 'done')
                    self.assertEqual(history.read()[-1]['handling'], {'status': 'in_progress', 'revision': 1})
                    driver.js('document.querySelector(' + json.dumps(active_selector) + ").scrollIntoView({block:'center'});return true")
                    save_capture_exclusive(capture_dir / 'active-correction.png', base64.b64decode(driver.call('/screenshot')))
                    active_ui['fields']['callback']['state'] = 'confirmed'
                    history.save(active_ui)
                    projected_fields = copy.deepcopy(active_ui['fields'])
                    lab.wait_for(lambda: '確認済み: 09012345679' in active_text(),
                                 8, 'same-revision confirmation did not refresh active history')
                    self.assertEqual(driver.js('return document.querySelector(' + json.dumps(active_selector + ' select') + ').value'), 'done')
                    save_capture_exclusive(capture_dir / 'active-confirmation.png', base64.b64decode(driver.call('/screenshot')))
                    driver.click(active_selector + ' button')
                    wait_notice('として保存しました')
                    self.assertEqual(history.read()[-1]['handling'], {'status': 'done', 'revision': 2})

                    # Intake updates must not silently unlock a handling action
                    # whose result still needs an explicit operator refresh.
                    with patch.object(history, 'set_handling', side_effect=OSError('fixture handling failure')):
                        driver.js('const s=document.querySelector(' + json.dumps(active_selector + ' select') + ');' +
                                  "s.value='unhandled';s.dispatchEvent(new Event('change',{bubbles:true}));return true")
                        driver.click(active_selector + ' button'); wait_notice('保存結果は未確認')
                    driver.js("window.fixtureHistoryFetch=window.fetch;window.fixtureHistoryReads=0;window.fetch=function(...args){if(args[0]==='/reception-history')++window.fixtureHistoryReads;return window.fixtureHistoryFetch.apply(this,args)};return true")
                    try:
                        active_ui['fields']['callback'] = {'state': 'pending', 'value': '09012345680', 'revision': 3}
                        history.save(active_ui)
                        projected_fields = copy.deepcopy(active_ui['fields'])
                        lab.wait_for(lambda: driver.js('return window.denwamateDiagnostics().status.field_revisions?.callback') == 3,
                                     8, 'active status did not reach the unconfirmed handling page')
                        self.assertEqual(driver.js('return window.fixtureHistoryReads'), 0)
                        self.assertTrue(driver.js('return document.querySelector(' + json.dumps(active_selector + ' select') + ').disabled'))
                        self.assertIn('前回読込: 対応済み・最新未確認', driver.text(active_selector))
                    finally:
                        driver.js('window.fetch=window.fixtureHistoryFetch;delete window.fixtureHistoryFetch;delete window.fixtureHistoryReads;return true')
                    driver.click('#history-refresh'); wait_notice('最新の保存内容を読み込みました')
                    self.assertIn('確認待ち: 09012345680', driver.text(active_selector))
                    self.assertEqual(history.read()[-1]['handling'], {'status': 'done', 'revision': 2})

                # Corrupt data is neither silently treated as empty nor replaced.
                self.assertEqual(private_path.read_bytes(), private_bytes)
                path = self.history_directory / history.DATA
                path.write_bytes(b'{corrupt fixture')
                with self.assertRaises(ValueError): history.save(record)
                self.assertEqual(path.read_bytes(), b'{corrupt fixture')
                driver.call('/refresh', {})
                lab.wait_for(lambda: '履歴を読み込めませんでした' in driver.text('#history-status'), 8, 'corrupt history not displayed')
                driver.js("showWorkspace('history');document.querySelector('#reception-history').scrollIntoView();return true")
                save_capture_exclusive(capture_dir / 'read-failure.png', base64.b64decode(driver.call('/screenshot')))
        finally:
            self.history_directory = default_directory
            live_server.close()

    def test_remote_end_after_rust_exit_preserves_terminal_reception_snapshot(self):
        caller, manager, initiated, hung_up, summary = AudioCaller(), None, False, False, {}
        sent = []
        original_before = trial.IncomingConsole.before_finish
        def wait_for_relay_exit(console, call):
            if call["endpoint"]["ended"]:
                call["bridge"].wait(timeout=3)
            return original_before(console, call)
        def observe(stage, console):
            nonlocal manager, initiated, hung_up
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if console.call and not initiated and console.call["ai"].input_sent > 3:
                initiated = True
                engine = console.call["ai"].server.engine
                original = engine.send
                def capture(message):
                    event = json.loads(message)
                    sent.append(event)
                    original(message)
                engine.send = capture
                engine.emit({"type": "session.delegation.created", "delegation": {"id": "remote-d", "target": "responses"}})
                engine.emit({"type": "response.event", "delegation_id": "remote-d", "event": {"type": "response.created", "response": {"id": "remote-r"}}})
                engine.emit({"type": "session.input_transcript.delta", "delta": "青木です", "start_ms": 0, "end_ms": 1})
                args = {"field": "name", "operation": "set", "value": "青木", "revision": 0, "evidence": "青木です"}
                engine.emit({"type": "response.event", "delegation_id": "remote-d", "event": {"type": "response.output_item.done",
                    "item": {"type": "function_call", "call_id": "remote-call", "name": "propose_reception_update", "arguments": json.dumps(args)}}})
            if console.call and initiated and not hung_up and any(x["type"] == "response.item.create" for x in sent):
                previous = console.status()["fields"]
                with patch.object(trial.IncomingConsole, "read_reception", side_effect=OSError("relay exit race")):
                    self.assertEqual(console.status()["fields"], previous)
                hung_up = True
                manager.action("Hangup", Channel=console.endpoint["uniqueid"])
            if stage == "finished" and console.summary:
                summary.update(console.summary)
        try:
            with patch.object(trial.IncomingConsole, "before_finish", wait_for_relay_exit):
                code, result = self.execute(["--accept", "--wait-seconds", "4", "--max-elapsed", "8"], observe)
            self.assertTrue(hung_up)
            self.assertEqual(code, 0, result)
            self.assertEqual(result["end_reason"], "channel-ended")
            self.assertEqual(summary["fields"]["name"], "確認待ち: 青木")
            self.assertEqual(result["reception_fields"]["name"], "確認待ち: 青木")
        finally:
            if manager: manager.close()
            caller.close()

        # Keep these history regressions under the inherited registered
        # terminal-reception entry point, with separate private fixtures.
        from reception_history import ReceptionHistory
        previous = self.history_directory
        for name in ('test_reception_history_headless_persistence_and_failure',
                     'test_reception_prior_evidence_is_rejected_and_cli_retains_results_after_relay_fault'):
            with self.subTest(reception_history=name), tempfile.TemporaryDirectory(prefix='history-regression-', dir=lab.PRIVATE / 'runs') as root:
                self.history_directory = Path(root) / 'application-private'
                try:
                    with patch.object(ReceptionHistory, 'DEFAULT_DIRECTORY', self.history_directory):
                        getattr(self, name)()
                finally:
                    self.history_directory = previous

    def test_ami_disconnect_after_admission_gates_and_cleanup_is_not_end_confirmation(self):
        self.run_disconnection(remote_hangup=False)

    def test_reception_prior_evidence_is_rejected_and_cli_retains_results_after_relay_fault(self):
        caller, manager, initiated, faulted = AudioCaller(), None, False, False
        outputs, measured, consoles = {}, {}, []

        def observe(stage, console):
            nonlocal manager, initiated, faulted
            if not consoles: consoles.append(console)
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if console.call and not initiated and console.call["ai"].input_sent > 3:
                initiated = True
                peer = console.call["ai"]
                lab.wait_for(lambda: console.media()["greeting_done"] == "true", 5, "fixture greeting did not finish")
                engine = peer.server.engine
                original = engine.send

                def capture(message):
                    event = json.loads(message)
                    if event["type"] == "response.item.create":
                        outputs[event["item"]["call_id"]] = json.loads(event["item"]["output"])
                    original(message)

                engine.send = capture
                def response(event): engine.emit({"type": "response.event", "delegation_id": "ordered-d", "event": event})
                engine.emit({"type": "session.delegation.created", "delegation": {"id": "ordered-d", "target": "responses"}})
                response({"type": "response.created", "response": {"id": "ordered-r"}})

                def proposal(tool, field, operation, value, revision, text, fragment=True):
                    question = value + "でよろしいですか" if operation == "confirm" else ""
                    if operation == "confirm" and fragment:
                        before = peer.output_to_bridge_bytes
                        engine.emit({"type": "session.output_transcript.delta", "delta": question, "start_ms": 0, "end_ms": 1})
                        engine.emit({"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x80" * 160).decode()})
                        lab.wait_for(lambda: peer.output_to_bridge_bytes > before, 3, "question output missing")
                        time.sleep(0.12)
                    if fragment:
                        engine.emit({"type": "session.input_transcript.delta", "delta": text, "start_ms": 0, "end_ms": 1})
                    args = {"field": field, "operation": operation, "value": value, "revision": revision, "evidence": text, "question": question}
                    response({"type": "response.output_item.done", "item": {"type": "function_call", "call_id": tool,
                              "name": "propose_reception_update", "arguments": json.dumps(args, ensure_ascii=False)}})

                proposal("name", "name", "set", "青木", 0, "青木です")
                proposal("confirm", "name", "confirm", "青木", 1, "青木で合っています")
                lab.wait_for(lambda: "confirm" in outputs, 4, "initial confirmation missing")
                proposal("correct", "name", "set", "春野", 1, "春野です")
                proposal("return", "name", "set", "青木", 2, "青木を名乗ります")
                proposal("old-confirm", "name", "confirm", "青木", 3, "青木で合っています", False)
                proposal("fresh-confirm", "name", "confirm", "青木", 3, "青木で間違いありません")
                lab.wait_for(lambda: "fresh-confirm" in outputs, 4, "fresh confirmation missing")
                proposal("number", "callback", "set", "05000000000", 0, "番号は05000000000です")
                proposal("refuse", "callback", "refuse", "", 1, "折り返し先はお伝えしません")
                proposal("old-number", "callback", "set", "05000000000", 2, "番号は05000000000です", False)
                proposal("fresh-number", "callback", "set", "05000000001", 2, "番号は05000000001です")
                response({"type": "response.completed", "response": {"id": "ordered-r", "output": [], "usage": {"input_tokens": 4}}})
            if console.call and not faulted and len(outputs) == 10:
                faulted = True
                # No status read: a headless CLI must retain the Rust state
                # already returned to its backend, too. Reuse the established
                # public relay-loss fault, without allowing finish to race it.
                with console.action_lock:
                    call = console.call
                    call["bridge"].terminate()
                    call["bridge"].wait(timeout=3)
            if stage == "finished" and console.summary:
                measured.update(console.summary)

        try:
            with patch.object(trial.IncomingConsole, "status", side_effect=AssertionError("headless regression must not poll status")), \
                 patch.object(trial.IncomingConsole, "telephony_end_reason", return_value=None):
                code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "10"], observe)
            self.assertTrue(faulted)
            self.assertEqual(code, 1, result)
            # AMI can observe the relay-triggered channel end first; neither
            # that ordering nor local finish may turn relay loss into success.
            self.assertEqual(result["end_reason"], "media-fault")
            diagnostic = result['media_diagnostic']
            self.assertEqual((diagnostic['first_error']['source'], diagnostic['first_error']['code']),
                             ('media-monitor', 'relay-exited'))
            self.assertEqual(diagnostic['end_request']['source'], 'media-monitor')
            self.assertLessEqual(diagnostic['first_error']['monotonic_ms'], diagnostic['end_request']['monotonic_ms'])
            self.assertTrue(result["owned_pbx_stopped"])
            self.assertEqual(result["finalization"], "closed")
            for tool in ("old-confirm", "old-number"):
                with self.subTest(tool=tool):
                    self.assertEqual(outputs[tool]["status"], "rejected")
                    # An old quote stays pending for a possible new occurrence;
                    # timeout or a newer revision both reject it, never apply it.
                    self.assertIn(outputs[tool]["result"], {"error:evidence", "error:revision"})
            for tool in ("fresh-confirm", "fresh-number"):
                with self.subTest(tool=tool):
                    self.assertEqual(outputs[tool]["status"], "applied")
            with self.subTest(outcome="retained-before-fault"):
                self.assertEqual(result["reception_fields"], outputs["fresh-number"]["fields"])
                self.assertEqual(result["reception_fields"]["name"], "確認済み: 青木")
                self.assertEqual(result["reception_fields"]["callback"], "確認待ち: 05000000001")
                self.assertEqual(measured["fields"], result["reception_fields"])
            console = consoles[0]
            self.assertEqual(console.history_save, 'saved')
            saved = console.history_store.read()
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0]['media_diagnostic'], diagnostic)
            self.assertEqual(saved[0]['call_record_id'], console.call_record_id)
            self.assertEqual(saved[0]['end_status'], 'fault')
            self.assertEqual(saved[0]['fields']['name']['state'], 'confirmed')
            self.assertEqual(saved[0]['fields']['callback']['state'], 'pending')
            self.assertFalse(console.resources["directory"].exists())
            self.assertFalse(console.ami.thread.is_alive())
            self.assertFalse(console.human.thread.is_alive())
            self.assertFalse(console.resources["ai"].receiver.is_alive())
            self.assertFalse(console.resources["ai"].finalizer.is_alive())
        finally:
            if manager: manager.close()
            caller.close()

    def test_missing_live_closed_is_failure_even_when_target_channel_end_is_confirmed(self):
        self.run_disconnection(remote_hangup=True, missing_closed=True)

    def test_real_old_call_events_and_audio_uuid_cannot_bind_the_next_receiver(self):
        previous = self.run_disconnection(remote_hangup=True)
        caller, manager, sent, ended = AudioCaller(), None, False, False
        old = previous["channel_observation"]
        def observe(stage, console):
            nonlocal manager, sent, ended
            if console.ready.is_set() and not sent:
                sent = True
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("UserEvent", UserEvent="DenwaMateIncoming", CallRecordId=old["call_record_id"],
                               AudioUUID=old["audio_uuid"], Generation=str(old["connection_generation"]),
                               ChannelName=old["channel_name"], ChannelUniqueid=old["uniqueid"], Technology="Local",
                               ContextName=console.context)
                with socket.create_connection(("127.0.0.1", console.resources["audio_port"]), timeout=1) as retired:
                    retired.sendall(b"\x01\x00\x10" + uuid.UUID(old["audio_uuid"]).bytes)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if console.call and not ended and console.call["ai"].input_sent > 5:
                ended = True
                self.assertNotEqual(console.call_record_id, old["call_record_id"])
                self.assertNotEqual(console.endpoint["audio_uuid"], old["audio_uuid"])
                self.assertGreaterEqual(int(console.media()["uuid_rejected"]), 1)
                self.assertGreaterEqual(console.rejected_events, 1)
                self.assertEqual(lab.send_control(console.resources["control_port"], "MEDIA_LOST " + old["audio_uuid"]), "error:identity")
                self.assertEqual(console.media()["media_available"], "true")
                console.action({"action": "hangup"})
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "5", "--max-elapsed", "8"], observe)
            self.assertEqual(code, 0, result)
            self.assertTrue(ended)
        finally:
            if manager: manager.close()
            caller.close()

    def run_disconnection(self, remote_hangup, missing_closed=False):
        caller, manager, changed = AudioCaller(), None, False
        observed = {}
        def observe(stage, console):
            nonlocal manager, changed
            if console.ready.is_set() and manager is None:
                manager = AMI(console.manager_port, "local-fixture", console.fixture_secret)
                manager.action("Originate", Channel="Local/s@denwamate-local-in/n", Application="AudioSocket",
                               Data=f"{caller.uuid},127.0.0.1:{caller.port}", Async="true", Codecs="slin")
            if console.call and not changed and console.call["ai"].input_sent > 5:
                changed = True
                observed["ai"] = console.call["ai"]
                if missing_closed:
                    engine = console.call["ai"].server.engine
                    original = engine.send
                    def omit_closed(message):
                        if json.loads(message)["type"] == "session.close":
                            engine.stop.set()
                            engine.emit({"type": "session.usage.updated", "usage": {"seconds": 1}})
                        else: original(message)
                    engine.send = omit_closed
                if remote_hangup:
                    manager.action("Hangup", Channel=console.endpoint["uniqueid"])
                else:
                    console.ami.socket.shutdown(socket.SHUT_RDWR)
            if stage == "finished" and console.summary:
                observed["channel"] = console.summary["channel_observation"]
        try:
            code, result = self.execute(["--accept", "--wait-seconds", "4", "--max-elapsed", "8"], observe)
            self.assertTrue(changed)
            self.assertFalse(observed["ai"].active)
            self.assertEqual(result["channel_end_confirmed"], remote_hangup)
            self.assertEqual(code, 0 if remote_hangup and not missing_closed else 1, result)
            self.assertEqual(observed["channel"]["cellular_call_end"], "unconfirmed")
            self.assertEqual(observed["channel"]["owner"], "none")
            if not remote_hangup:
                self.assertGreater(observed["channel"]["current_connection_generation"], observed["channel"]["connection_generation"])
            if missing_closed: self.assertEqual(result["finalization"], "finalization-unconfirmed")
            return result
        finally:
            if manager: manager.close()
            caller.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
