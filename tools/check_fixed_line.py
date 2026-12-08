#!/usr/bin/env python3
"""Fixed-line (HGW IP extension) standby desk checks with a local mock gateway.

No real HGW, no real call and no paid API: the gateway is a local registrar
and caller (check_registration.Registrar), and the Live connection is a local
loopback server patched in place of the OpenAI connector.
"""
import sys
sys.dont_write_bytecode = True
import json
import queue
import re
import shutil
import socket
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import check_poc as lab
from check_registration import Registrar, field
from fixed_line import (FixedLineSettings, FixedLineStore, LineStatus, StandbyCycle, FixedLineRestart, merge,
                        registry_state, check_registration)

HGW, RECEIVER = "127.0.0.2", "127.0.0.3"


def fixture_settings(**changes):
    values = dict(hgw=HGW, extension="3", user_id="fixture-user", password="fixture-password", ring_seconds=2)
    values.update(changes)
    return FixedLineSettings(**values)


class MockGateway:
    """Local stand-in for the HGW: registrar plus INVITE/CANCEL/ACK/BYE of incoming calls."""
    def __init__(self):
        self.registrar = Registrar(answer_bye=True, address=HGW, users={"fixture-caller": "caller-password"})
        self.pending = []
        self.bye_log = []

    def byes_received(self):
        """Call-IDs of the BYEs DenwaMate sent to the outside caller."""
        while True:
            try:
                self.bye_log.append(self.registrar.requests.get_nowait())
            except queue.Empty:
                return [field(message, "Call-ID") for message in self.bye_log]

    @property
    def port(self):
        return self.registrar.port

    def contact_port(self):
        match = re.search(r"sip:100@" + re.escape(RECEIVER) + r":(\d+)", self.registrar.contact or "")
        return int(match.group(1)) if match else None

    def message(self, call, method, cseq, body="", to=None, branch=None):
        uri = f"sip:100@{RECEIVER}:{call['port']}"
        headers = [f"{method} {uri} SIP/2.0",
                   f"Via: SIP/2.0/UDP {HGW}:{self.port};branch={branch or call['branch']};rport",
                   "Max-Forwards: 70", f'From: "Outside" <sip:0312345678@{HGW}>;tag={call["tag"]}',
                   f"To: {to or call['to']}", f"Call-ID: {call['call_id']}", f"CSeq: {cseq} {method}",
                   f"Contact: <sip:hgw@{HGW}:{self.port}>"]
        if body:
            headers.append("Content-Type: application/sdp")
        headers += [f"Content-Length: {len(body.encode())}", "", body]
        self.registrar.sock.sendto("\r\n".join(headers).encode(), (RECEIVER, call["port"]))

    def invite(self):
        port = self.contact_port()
        assert port, "receiver is not registered at the mock gateway"
        media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        media.bind((HGW, 0))
        call = {"call_id": f"{uuid.uuid4()}@{HGW}", "branch": "z9hG4bK" + uuid.uuid4().hex,
                "tag": uuid.uuid4().hex[:8], "to": f"<sip:100@{RECEIVER}:{port}>", "port": port,
                "media": media, "rtp": None, "invited_at": time.monotonic()}
        body = (f"v=0\r\no=- 1 1 IN IP4 {HGW}\r\ns=fixture\r\nc=IN IP4 {HGW}\r\nt=0 0\r\n"
                f"m=audio {media.getsockname()[1]} RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\na=sendrecv\r\n")
        self.message(call, "INVITE", 1, body)
        return call

    def response(self, call, method, statuses, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            for message in list(self.pending):
                if field(message, "Call-ID") == call["call_id"] and method in field(message, "CSeq"):
                    status = int(message.split()[1])
                    if status in statuses:
                        self.pending.remove(message)
                        return status, message
            try:
                message = self.registrar.responses.get(timeout=0.05)
            except Exception:
                continue
            self.pending.append(message)
            self.pending = self.pending[-64:]
        raise AssertionError(f"mock gateway: no {method} {statuses} response")

    def answered(self, call, seconds):
        status, message = self.response(call, "INVITE", {200}, seconds)
        call["answered_at"] = time.monotonic()
        call["to"] = field(message, "To")
        match = re.search(r"(?m)^m=audio (\d+)", message)
        assert match, "answer lacks SDP"
        self.message(call, "ACK", 1)
        call["rtp"] = lab.RtpCaller(call["media"], (RECEIVER, int(match.group(1))))
        return call

    def ringing(self, call, seconds=5):
        self.response(call, "INVITE", {180, 183}, seconds)

    def cancel(self, call):
        self.message(call, "CANCEL", 1)
        self.response(call, "CANCEL", {200}, 5)
        status, message = self.response(call, "INVITE", {487}, 5)
        # Non-2xx final responses are acknowledged in the INVITE transaction.
        self.message(call, "ACK", 1, to=field(message, "To"))
        self.close_call(call)

    def bye(self, call):
        self.message(call, "BYE", 2, branch="z9hG4bK" + uuid.uuid4().hex)
        self.response(call, "BYE", {200}, 5)
        self.close_call(call)

    @staticmethod
    def close_call(call):
        if call.get("rtp"):
            call["rtp"].close()
        else:
            call["media"].close()

    def close(self):
        self.registrar.close()


class MockHandset:
    """The house phone (extension 1) behind the mock gateway, called by extension 4.

    Requires digest authentication of the INVITE (like the reception
    extension's REGISTER); then rings, answers, is busy or never answers.
    """
    def __init__(self, gateway):
        self.gateway, self.mode = gateway, "answer"
        self.calls, self.byes, self.cancels, self.lock = [], [], [], threading.Lock()
        self.media = None
        gateway.registrar.on_request = self.handle
        self.answer_after = 0.5

    def reply(self, request, address, status, extra=(), body="", tag="handset"):
        to = field(request, "To")
        if "tag=" not in to.lower():
            to += ";tag=" + tag
        headers = [f"SIP/2.0 {status}", f'Via: {field(request, "Via")}', f'From: {field(request, "From")}',
                   f"To: {to}", f'Call-ID: {field(request, "Call-ID")}', f'CSeq: {field(request, "CSeq")}',
                   f"Contact: <sip:1@{HGW}:{self.gateway.port}>", *extra]
        if body:
            headers.append("Content-Type: application/sdp")
        headers += [f"Content-Length: {len(body.encode())}", "", body]
        self.gateway.registrar.sock.sendto("\r\n".join(headers).encode(), address)

    def handle(self, request, address):
        method = request.split(" ", 1)[0]
        call_id = field(request, "Call-ID")
        if method == "INVITE" and request.startswith(f"INVITE sip:1@{HGW}"):
            if not field(request, "Authorization"):
                self.reply(request, address, "401 Unauthorized", ['WWW-Authenticate: Digest realm="fixture-realm", nonce="fixture-nonce", algorithm=MD5, qop="auth"'])
                return True
            if not self.gateway.registrar.digest_valid(request) or "fixture-caller" not in field(request, "Authorization"):
                self.reply(request, address, "403 Forbidden")
                return True
            match = re.search(r"(?m)^m=audio (\d+)", request)
            entry = {"call_id": call_id, "request": request, "address": address, "rtp": None, "ended": False,
                     "target": (re.search(r"(?m)^c=IN IP4 ([0-9.]+)", request).group(1), int(match.group(1)))}
            with self.lock:
                self.calls.append(entry)
            self.reply(request, address, "100 Trying")
            if self.mode == "busy":
                self.reply(request, address, "486 Busy Here")
                return True
            self.reply(request, address, "180 Ringing")
            if self.mode == "answer":
                threading.Timer(self.answer_after, self.answer, args=(entry,)).start()
            return True
        with self.lock:
            entry = next((item for item in self.calls if item["call_id"] == call_id), None)
        if entry is None:
            return False  # The outside caller's dialog: handled by the registrar.
        if method == "CANCEL":
            self.cancels.append(call_id)
            self.reply(request, address, "200 OK")
            self.reply(entry["request"], address, "487 Request Terminated")
        elif method == "BYE":
            self.byes.append(call_id)
            entry["ended"] = True
            self.reply(request, address, "200 OK")
            if entry["rtp"]:
                entry["rtp"].close()
        return True  # ACK and anything else of this dialog

    def answer(self, entry):
        media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        media.bind((HGW, 0))
        body = (f"v=0\r\no=- 2 2 IN IP4 {HGW}\r\ns=handset\r\nc=IN IP4 {HGW}\r\nt=0 0\r\n"
                f"m=audio {media.getsockname()[1]} RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\na=sendrecv\r\n")
        entry["rtp"] = lab.RtpCaller(media, entry["target"])
        self.reply(entry["request"], entry["address"], "200 OK", body=body)

    def hang_up(self, entry):
        """The house phone hangs up: a BYE inside its dialog."""
        request = entry["request"]
        to, from_ = field(request, "To") + ";tag=handset", field(request, "From")
        contact = re.search(r"<(sip:[^>]+)>", field(request, "Contact")).group(1)
        host, port = re.search(r"@([0-9.]+):(\d+)", contact).groups()
        wire = "\r\n".join([f"BYE {contact} SIP/2.0", f"Via: SIP/2.0/UDP {HGW}:{self.gateway.port};branch=z9hG4bK{uuid.uuid4().hex};rport",
                            "Max-Forwards: 70", f"From: {to}", f"To: {from_}", f"Call-ID: {entry['call_id']}",
                            "CSeq: 9 BYE", "Content-Length: 0", "", ""])
        self.gateway.registrar.sock.sendto(wire.encode(), (host, int(port)))
        if entry["rtp"]:
            entry["rtp"].close()
        entry["ended"] = True

def private_root(test):
    parent = lab.PRIVATE / "ui-regression-fixtures"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="fixed-line-", dir=parent))
    test.addCleanup(shutil.rmtree, root, True)
    return root


class FixedLineUnitTests(unittest.TestCase):
    def test_settings_validation_and_public_view_hide_passwords(self):
        settings = FixedLineSettings("192.168.1.1", "3", "denwamate3", "Secret123").validate()
        view = json.dumps(settings.public())
        self.assertNotIn("Secret123", view)
        self.assertTrue(settings.public()["password_saved"])
        for bad in (dict(hgw="8.8.8.8"), dict(hgw="203.0.113.1"), dict(hgw="100.64.0.1"), dict(hgw="127.0.0.1"), dict(hgw="192.168.1.255"), dict(extension="0"),
                    dict(extension="100"), dict(password="has space"), dict(password=""), dict(ring_seconds=0),
                    dict(ring_seconds=61), dict(ring_seconds=5.0), dict(user_id="a" * 65)):
            values = dict(hgw="192.168.1.1", extension="3", user_id="u", password="p", **{})
            values.update(bad)
            with self.assertRaises(ValueError, msg=repr(bad)):
                FixedLineSettings(**values).validate()
        with self.assertRaises(ValueError):
            FixedLineSettings("192.168.1.1", "3", "u", "p", handset_extension="1", caller_extension="4").validate()
        with self.assertRaises(ValueError):
            FixedLineSettings("192.168.1.1", "3", "u", "p", handset_extension="1", caller_extension="3",
                              caller_user_id="u4", caller_password="p4").validate()
        full = FixedLineSettings("192.168.1.1", "3", "u", "p", handset_extension="1", caller_extension="4",
                                 caller_user_id="u4", caller_password="Other456").validate()
        self.assertTrue(full.handoff_available)
        self.assertNotIn("Other456", json.dumps(full.public()))

    def test_merge_keeps_the_saved_password_and_forgets_handoff_credentials(self):
        saved = FixedLineSettings("192.168.1.1", "3", "u", "Secret123", handset_extension="1", caller_extension="4",
                                  caller_user_id="u4", caller_password="Other456")
        kept = merge(saved, {"hgw": "192.168.1.1", "extension": "3", "user_id": "u", "password": "",
                             "ring_seconds": 7, "handset_extension": "1", "caller_extension": "4",
                             "caller_user_id": "u4", "caller_password": ""})
        self.assertEqual((kept.password, kept.caller_password, kept.ring_seconds), ("Secret123", "Other456", 7))
        off = merge(saved, {"hgw": "192.168.1.1", "extension": "3", "user_id": "u", "caller_extension": ""})
        self.assertEqual((off.caller_extension, off.caller_user_id, off.caller_password, off.handset_extension),
                         (None, None, None, None))
        with self.assertRaises(ValueError):
            merge(None, {"hgw": "192.168.1.1", "extension": "3", "user_id": "u", "password": ""})
        with self.assertRaises(ValueError):
            merge(saved, {"hgw": "192.168.1.1", "extension": "3", "user_id": "u", "unexpected": 1})

    def test_private_store_roundtrip_with_owner_only_modes(self):
        root = private_root(self)
        store = FixedLineStore(root / "fixed-line-private")
        self.addCleanup(store.close)
        self.assertFalse(store.exists())
        settings = FixedLineSettings("192.168.1.1", "3", "u", "Secret123")
        store.save(settings)
        self.assertTrue(store.exists())
        self.assertEqual(store.load(), settings)
        directory = root / "fixed-line-private"
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual([p.stat().st_mode & 0o777 for p in directory.iterdir()], [0o600])
        store.delete()
        self.assertFalse(store.exists())

    def test_ring_delay_dialplan_rings_before_answer(self):
        from asterisk_ami import admission_dialplan
        identity = str(uuid.uuid4())
        plan = admission_dialplan(4000, identity, 7, "denwamate-sip-in", ring_seconds=12, aliases=("3",))
        self.assertIn(" exten => 3,1,Goto(s,1)", plan)
        order = [plan.index(token) for token in ("receiver-ready", "UserEvent(DenwaMateRinging", "Ringing()",
                                                 "Wait(12)", "Answer()", "UserEvent(DenwaMateIncoming")]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("Ringing()", admission_dialplan(4000, identity, 7, "denwamate-sip-in"))
        # A fixed-line call stays connected if the AI's audio route ends by itself.
        self.assertIn("AudioSocket(${DENWAMATE_AUDIO_UUID},127.0.0.1:4000)\n same => n,Wait(36000)\n same => n,Hangup()", plan)
        self.assertNotIn("Wait(36000)", admission_dialplan(4000, identity, 7, "denwamate-sip-in"))
        for bad in (dict(ring_seconds=0), dict(ring_seconds=61), dict(ring_seconds=2.0), dict(aliases=["3"]),
                    dict(aliases=("3;x",))):
            with self.assertRaises(ValueError, msg=repr(bad)):
                admission_dialplan(4000, identity, 7, "denwamate-sip-in", **bad)
        with self.assertRaises(ValueError):
            admission_dialplan(4000, identity, 7, "denwamate-local-in", ring_seconds=5)

    def test_cycle_person_first_and_registration_recovery(self):
        now = [100.0]
        status = LineStatus()
        cycle = StandbyCycle(5, status, ("3",), reregister_seconds=30, clock=lambda: now[0])
        cycle.begin()
        self.assertEqual(status.snapshot()["state"], "registering")
        cycle.registry({"Event": "Registry", "Status": "Registered"})
        self.assertEqual(status.snapshot()["state"], "registered")
        identity = str(uuid.uuid4())
        self.assertFalse(cycle.ring({"CallRecordId": "other", "ChannelUniqueid": "1.1"}, identity))
        self.assertTrue(cycle.ring({"CallRecordId": identity, "ChannelUniqueid": "1.2"}, identity))
        self.assertEqual(status.snapshot()["state"], "ringing")
        self.assertIsNone(cycle.hangup("9.9"))
        self.assertEqual(cycle.hangup("1.2"), "person-answered")  # The gateway cancelled the ringing.
        view = status.snapshot()
        self.assertEqual((view["state"], view["person_answered"], view["last"]["outcome"]),
                         ("registered", 1, "person-answered"))
        # A gateway that does not cancel: it ends the call once DenwaMate answers.
        self.assertTrue(cycle.ring({"CallRecordId": identity, "ChannelUniqueid": "1.3"}, identity))
        cycle.answering({"ChannelUniqueid": "1.3"})
        self.assertEqual(cycle.hangup("1.3"), "ended-at-answer")
        view = status.snapshot()
        self.assertEqual((view["person_answered"], view["last"]["outcome"], view["ai_calls"]), (1, "ended-at-answer", 0))
        cycle.registry({"Event": "Registry", "Status": "Unregistered"})
        self.assertEqual(status.snapshot()["state"], "retrying")
        now[0] += 29
        cycle.check()
        now[0] += 2
        with self.assertRaises(FixedLineRestart):
            cycle.check()
        self.assertEqual(status.snapshot()["state"], "restarting")
        self.assertEqual(registry_state({"Status": "Rejected"}), "rejected")
        self.assertIsNone(registry_state({}))

    def test_standby_registration_retries_instead_of_failing_fast(self):
        from sip_registration import append_registration
        root = private_root(self)
        for retry in (False, True):
            run = root / f"retry-{retry}"
            (run / "etc").mkdir(parents=True)
            (run / "etc/modules.conf").write_text("")
            (run / "etc/pjsip.conf").write_text("")
            profile = fixture_settings().profile(RECEIVER, registrar_port=5060)
            if not retry:
                from dataclasses import replace
                profile = replace(profile, standby_retry=False)
            append_registration(run, profile)
            text = (run / "etc/pjsip.conf").read_text()
            self.assertEqual("max_retries=0" in text, not retry)
            self.assertEqual("auth_rejection_permanent=no" in text, retry)
            self.assertIn("client_uri=sip:3@127.0.0.2:5060", text)
            self.assertIn("username=fixture-user", text)

    def test_budget_policy_accepts_only_the_fixed_line_shape(self):
        import api_budget
        args = SimpleNamespace(budget_mode=api_budget.PHONE_USER_OPERATION, incoming_fixed_line=fixture_settings(),
                               incoming_phone_factory=None, max_elapsed=None, max_usage_seconds=None,
                               phone_audio_consent=True, phone_cost_consent=True, media="incoming",
                               incoming_technology="PJSIP", incoming_caller_source="fixed-line",
                               incoming_external_consent=False, incoming_local_caller=False,
                               incoming_browser_audio=False, incoming_managed_audio=False,
                               personal_browser_grant=False, external_cost_confirmed=False, incoming_wait=2.0,
                               incoming_private_proxy=False, incoming_technical_short=False,
                               incoming_managed_response_stop=False, incoming_conversation_timed=False,
                               incoming_live_capture_directory=None, allow_backend_charges=False,
                               backend_model=None, voice_provider="openai")
        self.assertTrue(api_budget.fixed_line_settings_approved(args))
        self.assertTrue(api_budget.phone_settings_approved(args))
        for name, value in (("incoming_technology", "Local"), ("incoming_caller_source", "pjsip"),
                            ("incoming_local_caller", True), ("incoming_wait", 3), ("budget_mode", None),
                            ("incoming_fixed_line", None), ("incoming_phone_factory", object()),
                            ("incoming_private_proxy", True)):
            changed = SimpleNamespace(**{**vars(args), name: value})
            self.assertFalse(api_budget.fixed_line_settings_approved(changed), name)

    def test_network_status_linux_wsl_nat_mirrored_and_record(self):
        from fixed_line import network_status
        root = private_root(self)
        proc = root / "proc"
        (proc / "sys/kernel").mkdir(parents=True)
        (proc / "sys/kernel/osrelease").write_text("6.8.0-generic\n")
        self.assertEqual(network_status(proc=proc, environ={})["ready"], True)  # Ubuntu without WSL
        (proc / "sys/kernel/osrelease").write_text("6.6.87.2-microsoft-standard-WSL2\n")
        def wslinfo(mode):
            return lambda *a, **k: SimpleNamespace(returncode=0, stdout=mode + "\n")
        record = root / "fixed-line-network.json"
        view = network_status(proc=proc, environ={"DENWAMATE_FIXED_LINE_RECORD": str(record)}, run=wslinfo("nat"))
        self.assertEqual((view["platform"], view["ready"], view["mirrored"], view["firewall"]), ("wsl", False, False, False))
        record.write_text('\ufeff{"wslconfig": {"action": "added"}, "firewall": {"defender": ["DenwaMate-FixedLine-SIP"]}}')
        view = network_status(proc=proc, environ={"DENWAMATE_FIXED_LINE_RECORD": str(record)}, run=wslinfo("mirrored"))
        self.assertEqual((view["ready"], view["mirrored"], view["firewall"]), (True, True, True))
        view = network_status(proc=proc, environ={}, run=wslinfo("mirrored"))  # older DenwaMate.exe
        self.assertEqual((view["ready"], view["firewall"]), (False, None))
        def broken(*a, **k):
            raise OSError("no wslinfo")
        self.assertEqual(network_status(proc=proc, environ={}, run=broken)["mirrored"], None)

    def test_setup_screen_asks_the_tray_for_the_network_setting(self):
        import api_setup
        setup = api_setup.TrialSetup(SimpleNamespace(public_mock_only=True, closed=False, action_lock=threading.Lock(),
                                                     call=None, state="idle", status=lambda: {"state": "idle"}),
                                     key_store=__import__("private_store").PrivateKeyStore(private_root(self) / "keys"))
        status = {"platform": "wsl", "ready": False, "mirrored": False, "firewall": False}
        calls = []
        setup.fixed_network_probe = lambda: (calls.append(1), dict(status))[1]
        self.assertIsNone(setup.fixed_network_status()["request"])  # No tray: the screen says to use its menu.
        with self.assertRaises(ValueError):
            setup.request_fixed_network("owner")
        self.assertEqual(setup.tray_fixed_network(), 0)  # The tray polls: now it is present.
        setup.tray_seen = time.monotonic()
        self.assertEqual(setup.fixed_network_status()["request"], "available")
        setup.request_fixed_network("owner")
        self.assertEqual(setup.fixed_network_status()["request"], "requested")
        self.assertEqual(setup.tray_fixed_network(), 1)  # The tray takes it once.
        status.update(ready=True, mirrored=True, firewall=True)
        view = setup.fixed_network_status()
        self.assertEqual((view["ready"], view["request"]), (True, "available"))  # Looked again after the tray took it.
        self.assertEqual(setup.snapshot()["fixed_line"]["network"]["ready"], True)
        status["platform"] = "linux"
        setup.fixed_network_cache = None
        self.assertIsNone(setup.fixed_network_status()["request"])

class FixedLineStandbyTests(unittest.TestCase):
    """Real private Asterisk against the local mock gateway."""
    def setUp(self):
        self.root = private_root(self)
        self.gateway = MockGateway()
        self.addCleanup(self.gateway.close)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((RECEIVER, 0))
            self.sip_port = sock.getsockname()[1]
        self.rtp_port = 20000 + (lab.reserve_port(socket.SOCK_DGRAM) % 18000) * 2

    def network(self, **changes):
        values = {"registrar_port": self.gateway.port, "local_address": RECEIVER, "sip_port": self.sip_port,
                  "rtp_port": self.rtp_port, "expiration": 15}
        values.update(changes)
        return values

    def test_registration_check_reports_registered_and_rejected(self):
        self.assertEqual(check_registration(fixture_settings(), self.network(), timeout=10), "registered")
        self.assertGreater(self.gateway.registrar.accepted, 0)
        self.assertEqual(check_registration(fixture_settings(password="wrong-password"), self.network(), timeout=10),
                         "rejected")
        silent = MockGateway()
        silent.registrar.silent = True
        try:
            self.assertEqual(check_registration(fixture_settings(), self.network(registrar_port=silent.port),
                                                timeout=3), "no-response")
        finally:
            silent.close()

    def test_continuous_standby_person_first_handoff_timeout_and_reregistration(self):
        import api_budget
        import api_setup
        import poc_server as app
        from live_transport import BoundedWebSocketTransport
        from private_store import PrivateKeyStore
        from reception_history import ReceptionHistory
        from websockets.sync.client import connect
        attempts, lives = [], []
        def fake_connect(**options):
            # Stand-in for the paid connector: a fresh local loopback Live server per call.
            attempts.append(options["api_key"] == "synthetic-key")
            live = app.LoopbackLiveServer("prompt")
            lives.append(live)
            self.addCleanup(live.close)
            adapter = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
            adapter.transport = BoundedWebSocketTransport(adapter.transport)
            return adapter
        store = PrivateKeyStore(self.root / "app-private")
        self.addCleanup(store.close)
        fixed_store = FixedLineStore(self.root / "fixed-line-private", allow_loopback=True)
        self.addCleanup(fixed_store.close)
        fixed_store.save(fixture_settings())
        gateway = self.gateway
        port = lab.reserve_port(socket.SOCK_STREAM)
        with patch.object(api_setup.live_trial.OpenAILiveAdapter, "connect_authorized", side_effect=fake_connect), \
                app.run_server(SimpleNamespace(public_mock_only=True, closed=False, action_lock=threading.Lock(),
                                               call=None, state="idle", status=lambda: {"state": "idle"}),
                               port, setup_key_store=store,
                               setup_history_store=ReceptionHistory(self.root / "history")) as server:
            setup = server.setup
            setup.budget_ledger = api_budget.BudgetLedger(self.root / "budget")
            setup.fixed_line_store = fixed_store
            setup.fixed_line_network = self.network(cycle={"reregister_seconds": 4})
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with connect(f"ws://127.0.0.1:{port}/setup", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
                    token = json.loads(ws.recv(timeout=3))["token"]
                    def request(action, **values):
                        ws.send(json.dumps({"action": action, "token": token, **values}))
                        reply = ws.recv(timeout=5)
                        self.assertNotIn("fixture-password", reply)
                        self.assertNotIn("synthetic-key", reply)
                        return json.loads(reply)
                    hello = request("status")
                    self.assertEqual(hello["fixed_line"]["settings"]["extension"], "3")
                    chosen = {"key": "synthetic-key", "model": "gpt-live-1", "voice": "marin", "backend": "client",
                              "backend_model": "", "elapsed": 0, "usage": 0, "live_consent": True,
                              "backend_consent": False, "spec_reviewed": True, "source": "fixed-line",
                              "phone_audio_consent": True, "phone_cost_consent": True, "phone_answer_wait": 2}
                    for missing in ("phone_audio_consent", "phone_cost_consent"):
                        self.assertFalse(request("prepare", settings={**chosen, missing: False})["ok"])
                    self.assertFalse(request("prepare", settings={**chosen, "phone_answer_wait": 61})["ok"])
                    prepared = request("prepare", settings=chosen)
                    self.assertTrue(prepared["ok"], prepared)
                    self.assertEqual(attempts, [])
                    self.assertEqual(gateway.registrar.accepted, 0)  # Nothing registers before start.
                    started = request("start", nonce=prepared["preparation_nonce"])
                    self.assertTrue(started["ok"], started)
                    def state():
                        return setup.snapshot()["fixed_line"]["status"]["state"]
                    def registered():
                        return state() == "registered" and gateway.contact_port() == self.sip_port
                    lab.wait_for(registered, 20, "standby did not register")
                    first_accept = gateway.registrar.accepted

                    def ai_call(number):
                        before = len(attempts)
                        call = gateway.invite()
                        gateway.ringing(call)
                        gateway.answered(call, 12)
                        waited = call["answered_at"] - call["invited_at"]
                        self.assertGreaterEqual(waited, 1.9, f"call {number}: AI answered before the ring delay")
                        lab.wait_for(lambda: len(lives) == before + 1 and len(lives[-1].engine.inputs) >= 5, 20,
                                     f"call {number}: caller audio did not reach the AI")
                        self.assertEqual(len(attempts), before + 1)
                        self.assertEqual(setup.snapshot()["fixed_line"]["status"]["state"], "call")
                        gateway.bye(call)
                        lab.wait_for(registered, 30, f"call {number}: standby did not return")
                        return waited

                    # 1. Three AI-answered calls in a row, each after the ring delay.
                    waits = [ai_call(n) for n in (1, 2, 3)]
                    self.assertEqual(setup.snapshot()["fixed_line"]["status"]["ai_calls"], 3)
                    self.assertEqual(attempts, [True, True, True])
                    self.assertGreater(gateway.registrar.accepted, first_accept)  # Registered again per cycle.

                    # 2. The person answers first: the gateway cancels this extension's ringing.
                    accepted = gateway.registrar.accepted
                    call = gateway.invite()
                    gateway.ringing(call)
                    time.sleep(0.5)
                    gateway.cancel(call)
                    lab.wait_for(lambda: setup.snapshot()["fixed_line"]["status"]["person_answered"] == 1, 5,
                                 "person-first call was not recorded")
                    lab.wait_for(registered, 5, "standby did not stay registered after the person answered")
                    time.sleep(2.5)  # Longer than the ring delay: the AI must still stay out.
                    self.assertEqual(len(attempts), 3)
                    self.assertIn(setup.snapshot()["phase"], {"starting", "running"})

                    # 3. A gateway that does not cancel: DenwaMate answers, the gateway hangs up at once.
                    call = gateway.invite()
                    gateway.answered(call, 12)
                    gateway.bye(call)
                    lab.wait_for(registered, 30, "standby did not return after an immediately ended call")
                    self.assertEqual(setup.snapshot()["fixed_line"]["status"]["person_answered"], 1)

                    # 4. Registration refresh and recovery after the gateway stops answering.
                    lab.wait_for(lambda: len(gateway.registrar.accepted_times) >= 2 and
                                 gateway.registrar.accepted_times[-1] - gateway.registrar.accepted_times[-2] < 15,
                                 25, "registration was not refreshed")
                    gateway.registrar.silent = True
                    lab.wait_for(lambda: state() in {"retrying", "restarting", "registering", "error"}, 70,
                                 "lost registration was not noticed")
                    restarted = gateway.registrar.accepted
                    gateway.registrar.silent = False
                    lab.wait_for(lambda: registered() and gateway.registrar.accepted > restarted, 60,
                                 "standby did not register again after the gateway returned")
                    ai_call(4)
                    view = setup.snapshot()["fixed_line"]["status"]
                    self.assertEqual((view["ai_calls"] >= 4, view["person_answered"]), (True, 1))

                    # Stop: the standby ends and its private PBX is gone.
                    phase = setup.snapshot()
                    self.assertTrue(request("cancel", nonce=prepared["preparation_nonce"])["ok"])
                    lab.wait_for(lambda: setup.snapshot()["phase"] == "finished", 20, "standby did not stop")
                    lab.wait_for(lambda: state() == "stopped", 5, "fixed-line status not stopped")
                    print("FIXED_LINE_STANDBY:", {"ring_waits": [round(w, 2) for w in waits],
                                                  "registrations": gateway.registrar.accepted,
                                                  "attempts": len(attempts)})
            finally:
                server.shutdown()
                thread.join(3)

    def test_handset_handoff_and_calls_kept_after_an_ai_error(self):
        import api_budget
        import api_setup
        import poc_server as app
        from live_transport import BoundedWebSocketTransport
        from private_store import PrivateKeyStore
        from reception_history import ReceptionHistory
        from websockets.sync.client import connect
        attempts, lives, refuse = [], [], [False]
        def fake_connect(**options):
            attempts.append(options["api_key"] == "synthetic-key")
            if refuse[0]:
                raise TimeoutError("fixture: the AI is unavailable")
            live = app.LoopbackLiveServer("prompt")
            lives.append(live)
            self.addCleanup(live.close)
            adapter = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
            adapter.transport = BoundedWebSocketTransport(adapter.transport)
            return adapter
        store = PrivateKeyStore(self.root / "app-private")
        self.addCleanup(store.close)
        fixed_store = FixedLineStore(self.root / "fixed-line-private", allow_loopback=True)
        self.addCleanup(fixed_store.close)
        fixed_store.save(fixture_settings(handset_extension="1", caller_extension="4", caller_user_id="fixture-caller",
                                          caller_password="caller-password"))
        gateway = self.gateway
        handset = MockHandset(gateway)
        port = lab.reserve_port(socket.SOCK_STREAM)
        with patch.object(api_setup.live_trial.OpenAILiveAdapter, "connect_authorized", side_effect=fake_connect), \
                app.run_server(SimpleNamespace(public_mock_only=True, closed=False, action_lock=threading.Lock(),
                                               call=None, state="idle", status=lambda: {"state": "idle"}),
                               port, setup_key_store=store,
                               setup_history_store=ReceptionHistory(self.root / "history")) as server:
            setup = server.setup
            setup.budget_ledger = api_budget.BudgetLedger(self.root / "budget")
            setup.fixed_line_store = fixed_store
            setup.fixed_line_network = self.network(cycle={"handset_ring_seconds": 3})
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with connect(f"ws://127.0.0.1:{port}/setup", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
                    token = json.loads(ws.recv(timeout=3))["token"]
                    def request(action, **values):
                        ws.send(json.dumps({"action": action, "token": token, **values}))
                        while True:
                            reply = ws.recv(timeout=5)
                            self.assertNotIn("caller-password", reply)
                            message = json.loads(reply)
                            if message.get("action") == action:
                                return message
                    chosen = {"key": "synthetic-key", "model": "gpt-live-1", "voice": "marin", "backend": "client",
                              "backend_model": "", "elapsed": 0, "usage": 0, "live_consent": True,
                              "backend_consent": False, "spec_reviewed": True, "source": "fixed-line",
                              "phone_audio_consent": True, "phone_cost_consent": True, "phone_answer_wait": 1}
                    prepared = request("prepare", settings=chosen)
                    self.assertTrue(prepared["ok"], prepared)
                    self.assertTrue(request("start", nonce=prepared["preparation_nonce"])["ok"])
                    def view():
                        return setup.snapshot()["fixed_line"]
                    def registered():
                        return view()["status"]["state"] == "registered" and gateway.contact_port() == self.sip_port
                    lab.wait_for(lambda: registered() and gateway.registrar.other_contacts.get("fixture-caller"), 20,
                                 "both extensions did not register")
                    self.assertIn(f"sip:200@{RECEIVER}:{self.sip_port}", gateway.registrar.other_contacts["fixture-caller"])

                    def answered_call():
                        count = len(lives)
                        call = gateway.invite()
                        gateway.answered(call, 12)
                        lab.wait_for(lambda: len(lives) == count + 1 and len(lives[-1].engine.inputs) >= 5, 20,
                                     "AI did not get the caller")
                        return call
                    def handset_state():
                        return (view().get("call") or {}).get("state")

                    # 1. No answer: the AI keeps the call.
                    call = answered_call()
                    handset.mode = "ring"
                    traced_errors, original = [], setup.fixed_line_call_action
                    def traced(action):
                        try:
                            return original(action)
                        except Exception as error:
                            traced_errors.append(repr(error)); raise
                    setup.fixed_line_call_action = traced
                    self.assertTrue(request("fixed-handset")["ok"], traced_errors)
                    lab.wait_for(lambda: handset_state() == "no-answer", 15, "unanswered house phone not noticed")
                    self.assertEqual(len(handset.calls), 1)
                    self.assertIn(handset.calls[0]["call_id"], handset.cancels)  # The ringing was cancelled.
                    before = len(lives[-1].engine.inputs)
                    lab.wait_for(lambda: len(lives[-1].engine.inputs) > before + 5, 5, "AI stopped after no answer")
                    # 2. Cancel from the screen while it rings.
                    self.assertTrue(request("fixed-handset")["ok"])
                    lab.wait_for(lambda: len(handset.calls) == 2, 5, "second ring missing")
                    self.assertTrue(request("fixed-handset-cancel")["ok"])
                    lab.wait_for(lambda: handset_state() == "cancelled", 5, "cancel not recorded")
                    self.assertIn(handset.calls[1]["call_id"], handset.cancels)
                    # 3. Busy: the AI keeps the call.
                    handset.mode = "busy"
                    self.assertTrue(request("fixed-handset")["ok"])
                    lab.wait_for(lambda: handset_state() == "no-answer", 8, "busy house phone not noticed")
                    before = len(lives[-1].engine.inputs)
                    lab.wait_for(lambda: len(lives[-1].engine.inputs) > before + 5, 5, "AI stopped after busy")
                    # 4. Answered: the outside call is bridged to the house phone; the AI is out.
                    handset.mode = "answer"
                    self.assertTrue(request("fixed-handset")["ok"])
                    lab.wait_for(lambda: handset_state() == "connected", 15, "house phone not connected")
                    entry = handset.calls[-1]
                    lab.wait_for(lambda: view()["status"]["state"] == "handset", 5, "handset state not shown")
                    frozen = len(lives[-1].engine.inputs)
                    heard_by_phone = len(entry["rtp"].received)
                    heard_by_caller = len(call["rtp"].received)
                    lab.wait_for(lambda: len(entry["rtp"].received) > heard_by_phone + 25, 5, "caller audio did not reach the house phone")
                    lab.wait_for(lambda: len(call["rtp"].received) > heard_by_caller + 25, 5, "house phone audio did not reach the caller")
                    time.sleep(1)
                    self.assertEqual(len(lives[-1].engine.inputs), frozen, "audio still reached the AI after the handoff")
                    self.assertNotIn(call["call_id"], gateway.byes_received())
                    gateway.bye(call)  # The outside caller ends the call.
                    lab.wait_for(lambda: entry["call_id"] in handset.byes, 5, "house phone leg not ended")
                    lab.wait_for(registered, 30, "standby did not return after the handset call")

                    # 5. An AI error never hangs up: the call is kept, then handed to the house phone.
                    call = answered_call()
                    refuse[0] = True
                    lives[-1].close()
                    try:
                        lab.wait_for(lambda: view()["status"]["state"] == "hold", 20, "kept call not shown")
                    except AssertionError:
                        console = setup.current
                        raise AssertionError(repr((view(), setup.phase, setup.result, getattr(console, "state", None),
                                                   getattr(console, "finish_request", None),
                                                   [e for e in getattr(console, "events", [])][-6:]))) from None
                    time.sleep(2)
                    self.assertNotIn(call["call_id"], gateway.byes_received(), "the call was hung up after an AI error")
                    refuse[0] = False
                    self.assertTrue(request("fixed-handset")["ok"])
                    lab.wait_for(lambda: handset_state() == "connected", 15, "house phone not connected to the kept call")
                    entry = handset.calls[-1]
                    heard = len(entry["rtp"].received)
                    lab.wait_for(lambda: len(entry["rtp"].received) > heard + 25, 5, "kept caller not heard on the house phone")
                    handset.hang_up(entry)  # The house phone hangs up: the outside call ends too.
                    lab.wait_for(lambda: call["call_id"] in gateway.byes_received(), 10, "outside call not ended with the house phone")
                    lab.wait_for(registered, 30, "standby did not return after the kept call")

                    # 6. The AI fails to start after DenwaMate answered: kept, then ended by the person.
                    refuse[0] = True
                    call = gateway.invite()
                    gateway.answered(call, 12)
                    lab.wait_for(lambda: view()["status"]["state"] == "hold", 30, "kept call (AI never started) not shown")
                    time.sleep(1)
                    self.assertNotIn(call["call_id"], gateway.byes_received())
                    refuse[0] = False
                    self.assertTrue(request("fixed-hangup")["ok"])
                    lab.wait_for(lambda: call["call_id"] in gateway.byes_received(), 10, "kept call not ended by the person")
                    lab.wait_for(registered, 30, "standby did not return")
                    self.assertTrue(request("cancel", nonce=prepared["preparation_nonce"])["ok"])
                    lab.wait_for(lambda: setup.snapshot()["phase"] == "finished", 20, "standby did not stop")
                    print("FIXED_LINE_HANDSET:", {"handset_calls": len(handset.calls), "cancels": len(handset.cancels),
                                                  "attempts": len(attempts)})
            finally:
                server.shutdown()
                thread.join(3)

if __name__ == "__main__":
    unittest.main(verbosity=2)