"""Boundary checks reused by the public incoming Firefox regression."""
import sys
sys.dont_write_bytecode = True
import io
import json
import logging
import socket
import time

from websockets.exceptions import InvalidHandshake
from websockets.sync.client import connect
from reception_history import ReceptionHistory


def settings(**changes):
    values = {"key": "synthetic-key", "model": "chosen-local-model", "voice": "chosen-local-voice",
              "backend": "responses", "backend_model": "chosen-backend", "elapsed": 30, "usage": 60,
              "live_consent": True, "backend_consent": True, "spec_reviewed": True}
    values.update(changes)
    return values


def boundary_checks(test, port, setup, attempts):
    setup_debug_log_check(test, port)
    origin = f"http://127.0.0.1:{port}"
    url = f"ws://127.0.0.1:{port}/setup"
    for address, options in ((url, {}), (url, {"origin": "http://example.invalid"}),
                             (f"ws://127.0.0.1:{port}/trial-audio", {}),
                             (f"ws://127.0.0.1:{port}/trial-audio", {"origin": "http://example.invalid"}),
                             (f"ws://evil.invalid:{port}/setup", {"origin": origin,
                              "sock": socket.create_connection(("127.0.0.1", port), timeout=3)})):
        with test.assertRaises((InvalidHandshake, OSError)):
            with connect(address, proxy=None, open_timeout=3, **options):
                pass
    with connect(url, origin=origin, proxy=None) as ws:
        hello = json.loads(ws.recv(timeout=3))
        token = hello["token"]
        def request(action, value=None, use_token=token):
            body = {"action": action, "token": use_token}
            if value is not None: body["settings"] = value
            ws.send(json.dumps(body))
            raw = ws.recv(timeout=3)
            test.assertNotIn("synthetic-key", raw)
            return json.loads(raw)
        test.assertFalse(request("start")["ok"])
        test.assertFalse(request("prepare", settings(), "wrong-token")["ok"])
        for invalid in (settings(live_consent=False), settings(spec_reviewed=False),
                        settings(backend_consent=False), settings(backend_model=""),
                        settings(backend="client"), settings(elapsed=0), settings(usage=-1)):
            test.assertFalse(request("prepare", invalid)["ok"])
            test.assertEqual(setup.snapshot()["phase"], "idle")
        test.assertTrue(request("prepare", settings())["ok"])
        test.assertEqual(setup.snapshot()["phase"], "prepared")
        test.assertTrue(setup.snapshot()["test_backend"])
        test.assertFalse(request("start")["ok"])  # Injected connectors cannot authorize a paid start.
        test.assertEqual(attempts, [])
        test.assertFalse(request("prepare", settings())["ok"])
        with connect(url, origin=origin, proxy=None) as other:
            other_token = json.loads(other.recv(timeout=3))["token"]
            for action in ("start", "start-test"):
                other.send(json.dumps({"action": action, "token": other_token}))
                test.assertFalse(json.loads(other.recv(timeout=3))["ok"])
        test.assertTrue(request("cancel")["ok"])
        test.assertIsNone(setup.prepared)
        test.assertTrue(request("prepare", settings())["ok"])
    deadline = time.monotonic() + 3
    while setup.snapshot()["phase"] != "idle" and time.monotonic() < deadline:
        time.sleep(.01)
    test.assertEqual(setup.snapshot()["phase"], "idle")
    test.assertIsNone(setup.prepared)
    test.assertEqual(attempts, [])


def setup_debug_log_check(test, port):
    captured = io.StringIO()
    handler = logging.StreamHandler(captured)
    logger = logging.getLogger("websockets.server")
    previous_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    try:
        with connect(f"ws://127.0.0.1:{port}/setup", origin=f"http://127.0.0.1:{port}", proxy=None) as ws:
            token = json.loads(ws.recv(timeout=3))["token"]
            # JSON member order doesn't change authorization or the settings.
            # Put the key first so default frame-log truncation can't hide it.
            ws.send(json.dumps({"settings": settings(), "action": "prepare", "token": token}))
            test.assertTrue(json.loads(ws.recv(timeout=3))["ok"])
            ws.send(json.dumps({"action": "cancel", "token": token}))
            test.assertTrue(json.loads(ws.recv(timeout=3))["ok"])
        logger.debug("setup diagnostic capture remains enabled")
        test.assertIn("setup diagnostic capture remains enabled", captured.getvalue())
        test.assertNotIn("synthetic-key", captured.getvalue())
    finally:
        logger.removeHandler(handler)
        logger.setLevel(previous_level)
        handler.close()


def reject_second_start(test, port):
    origin = f"http://127.0.0.1:{port}"
    with connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as ws:
        token = json.loads(ws.recv(timeout=3))["token"]
        for action in ("start", "prepare"):
            ws.send(json.dumps({"action": action, "token": token, "settings": settings()}))
            reply = ws.recv(timeout=3)
            test.assertNotIn("synthetic-key", reply)
            test.assertFalse(json.loads(reply)["ok"])


def capability_checks(test):
    from api_setup import TrialSetup
    from unittest.mock import Mock
    mock = Mock()
    injected = lambda **_: None
    setup = TrialSetup(mock, connector=injected)
    setup.prepare("owner", settings(source="phone-free"))
    setup.connector = None
    test.assertTrue(setup.snapshot()["test_backend"])  # Captured, not the next configuration.
    with test.assertRaises(ValueError):
        setup.start("owner", nonbilling=True)
    test.assertEqual(setup.snapshot()["phase"], "prepared")
    setup.cancel("owner")
    setup.prepare("owner", settings())
    test.assertFalse(setup.snapshot()["test_backend"])
    with test.assertRaises(ValueError):
        setup.start("owner", nonbilling=True)  # Cannot disguise a real backend as a test.
    setup.cancel("owner")


def projection_and_thread_failure_checks(test):
    import threading
    from unittest.mock import Mock, patch
    import api_setup

    # A prepared setup on another socket must not strand an already-running
    # mock, and must not make any other mock operation available.
    active_mock = Mock()
    active_mock.call, active_mock.state = object(), "mock-ai"
    prepared = api_setup.TrialSetup(active_mock)
    prepared.prepare("other-owner", settings())
    switch = api_setup.ConsoleSwitch(prepared)
    switch.action({"action": "stop"}, browser=True, trusted_browser=True)
    active_mock.action.assert_called_once_with({"action": "stop"}, browser=True)
    test.assertEqual((prepared.phase, prepared.owner, prepared.mock_actions), ("prepared", "other-owner", 0))
    with test.assertRaises(ValueError):
        switch.action({"action": "hangup"}, browser=True, trusted_browser=True)
    active_mock.call = None
    with test.assertRaises(ValueError):
        switch.action({"action": "stop"}, browser=True, trusted_browser=True)
    active_mock.call = object()
    prepared.phase = "starting"
    with test.assertRaises(ValueError):
        switch.action({"action": "stop"}, browser=True, trusted_browser=True)
    prepared.phase = "prepared"
    prepared.cancel("other-owner")

    mock = Mock()
    mock.action_lock = threading.Lock()
    mock.call, mock.state = None, "idle"
    connector = lambda **_: None
    setup = api_setup.TrialSetup(mock, connector=connector)
    setup.prepare("owner", settings())
    key_input = setup.prepared[1]
    with patch("api_setup.threading.Thread.start", side_effect=RuntimeError("synthetic-key")):
        with test.assertRaisesRegex(ValueError, "trial start unavailable"):
            setup.start("owner", nonbilling=True)
    test.assertIsNone(key_input.key)
    test.assertIsNone(setup.prepared)
    test.assertEqual(setup.snapshot()["phase"], "finished")
    test.assertTrue(setup.snapshot()["test_backend"])
    test.assertEqual(setup.result["connection_attempts"], 0)
    test.assertEqual(setup.result["finalization"], "not-started")
    test.assertEqual(setup.result["startup_diagnostic"]["failure"], "thread_start")
    test.assertIsNone(setup.result["startup_diagnostic"]["stage"])
    test.assertNotIn("synthetic-key", json.dumps(setup.snapshot()))
    with test.assertRaises(ValueError): setup.start("owner", nonbilling=True)
    setup.reset()

    unsafe = {"reason": "incoming-fault", "finalization": "unconfirmed", "connection_attempts": True,
              "elapsed_seconds": 10**400, "usage_seconds": float("nan"),
              "startup_diagnostic": {"stage": "synthetic-key", "failure": "synthetic-key", "http_status": True,
                  "elapsed_seconds": {"connect_attempt": False, "ws_established": float("inf")}}}
    key_input = api_setup.KeyInput("synthetic-key")
    with patch("api_setup.live_trial.run", return_value=unsafe):
        setup._run(None, key_input, connector)
    result = setup.snapshot()["result"]
    test.assertIsNone(key_input.key)
    test.assertEqual([result[name] for name in ("connection_attempts", "elapsed_seconds", "usage_seconds")], [None] * 3)
    test.assertIsNone(result["startup_diagnostic"]["stage"])
    test.assertIsNone(result["startup_diagnostic"]["failure"])
    test.assertNotIn("synthetic-key", json.dumps(result))

    setup.current = None
    key_input = api_setup.KeyInput("synthetic-key")
    with patch("api_setup.live_trial.run", side_effect=RuntimeError("synthetic-key")):
        setup._run(None, key_input, connector)
    test.assertEqual(setup.result["startup_diagnostic"]["failure"], "unknown")
    test.assertIsNone(setup.result["startup_diagnostic"]["stage"])
    test.assertNotIn("synthetic-key", json.dumps(setup.result))


def transcript_clear_checks(test):
    import threading
    from api_setup import FrozenConsole, TrialSetup
    from types import SimpleNamespace
    from unittest.mock import Mock, patch
    from incoming_trial import IncomingConsole
    from voice_ai import OpenAILiveAdapter, VoiceEvent
    binding = {"call_record_id": "fixture-call", "connection_generation": 17, "owner": "none"}
    value = {"binding": binding, "summary": {"mock_transport": "runner-injected"},
             "transcript": {"call_record_id": "fixture-call", "connection_generation": 17,
                            "fragments": [{"text": " 架空 "}], "received_count": 1,
                            "late_count": 0, "capacity": 100, "revision": 0}}
    setup = TrialSetup(Mock())
    setup.phase, setup.current = "finished", FrozenConsole(value)
    detached = setup.current.status()
    detached["summary"]["mock_transport"] = "changed"
    detached["transcript"]["fragments"].clear()
    test.assertEqual(setup.current.status(), value)
    for stale in (None, {}, {**binding, "call_record_id": "other"},
                  {**binding, "connection_generation": 18}):
        with test.assertRaises(ValueError): setup.clear_transcript(stale)
    test.assertEqual(setup.current.status(), value)
    setup.clear_transcript(binding)
    current = setup.current.status()
    test.assertEqual(current["transcript"]["fragments"], [])
    test.assertEqual(current["transcript"]["revision"], 1)
    test.assertEqual(current["summary"]["mock_transport"], "runner-injected")
    test.assertEqual(value["transcript"]["fragments"], [{"text": " 架空 "}])

    # Exercise the actual active clear caller when Rust is unavailable: never
    # claim success or discard the only remaining Python window on failure.
    console = object.__new__(IncomingConsole)
    console.call_record_id, console.generation, console.transcript_generation = "fixture-call", 1, 1
    console.lock, console.action_lock = threading.RLock(), threading.Lock()
    console.cancel, console.call = threading.Event(), None
    console.reception_identity, console.summary = "fixture-identity", None
    adapter = OpenAILiveAdapter(Mock())
    adapter.transcripts.append(VoiceEvent("caller_text", text="架空", arrival_sequence=1))
    adapter.stop_audio()  # Include the separately frozen display in failure/clear checks.
    bridge = Mock(); bridge.poll.return_value = None
    console.resources = {"ai": SimpleNamespace(ai=adapter), "bridge": bridge, "control_port": 1}
    with test.assertRaises(ValueError):
        console.clear_transcript({"call_record_id": "fixture-call", "connection_generation": True})
    with patch("incoming_trial.lab.send_control", side_effect=OSError("synthetic-key")):
        with test.assertRaisesRegex(ValueError, "clear unconfirmed") as failure:
            console.clear_transcript({"call_record_id": "fixture-call", "connection_generation": 1})
    test.assertNotIn("synthetic-key", str(failure.exception))
    test.assertEqual([part["text"] for part in adapter.transcript_snapshot()], ["架空"])
    test.assertEqual([part["text"] for part in adapter.visible_transcript_view()["fragments"]], ["架空"])
    test.assertEqual(adapter.transcript_view()["revision"], 0)
    # Media revocation advances the current control generation but cannot
    # relabel the retained text as a new generation or make it impossible to clear.
    console.generation = 2
    bridge.poll.return_value = 0
    with test.assertRaises(ValueError):
        console.clear_transcript({"call_record_id": "fixture-call", "connection_generation": 2})
    console.clear_transcript({"call_record_id": "fixture-call", "connection_generation": 1})
    test.assertEqual(adapter.transcript_snapshot(), [])
    adapter.stop_audio()
    test.assertEqual(adapter.visible_transcript_view()["fragments"], [])
    test.assertEqual(adapter.transcript_view()["revision"], 1)

    frozen_transcript_read_clear_concurrency_check(test)


def frozen_transcript_read_clear_concurrency_check(test):
    import copy
    import sys
    import threading
    from types import SimpleNamespace
    from api_setup import ConsoleSwitch, FrozenConsole, TrialSetup

    binding = {"call_record_id": "frozen-read-clear-fixture", "connection_generation": 17}
    fragments = [{"text": " 消去対象の架空文字 "}]
    setup = TrialSetup(SimpleNamespace(closed=False))
    setup.phase = "finished"
    setup.current = FrozenConsole({"binding": binding, "fields": {"name": "確認済み: 架空"},
        "transcript": {**binding, "fragments": fragments, "revision": 0,
                       "received_count": 1, "late_count": 0, "capacity": 100}})
    view = setup.current._status["transcript"]
    entered, release, clearing, cleared = (threading.Event() for _ in range(4))
    observations, errors = [], []
    paused = False

    def trace(frame, event, _arg):
        nonlocal paused
        # Pause the real stdlib deepcopy after copying the old fragments but
        # before reading revision. Only scheduling changes, not snapshot values.
        if (not paused and frame.f_code is copy._deepcopy_dict.__code__ and event == "line" and
                frame.f_locals.get("x") is view and frame.f_locals.get("y", {}).get("fragments") and
                "revision" not in frame.f_locals["y"] and frame.f_locals.get("key") == "fragments"):
            paused = True
            entered.set()
            if not release.wait(3):
                raise AssertionError("frozen snapshot read was not released")
        return trace

    def read():
        sys.settrace(trace)
        try:
            observations.append(ConsoleSwitch(setup).status())
        except Exception as error:
            errors.append(error)
        finally:
            sys.settrace(None)

    def clear():
        clearing.set()
        try:
            setup.clear_transcript(binding)
        except Exception as error:
            errors.append(error)
        finally:
            cleared.set()

    reader, clearer = threading.Thread(target=read), threading.Thread(target=clear)
    try:
        reader.start()
        test.assertTrue(entered.wait(3))
        clearer.start()
        test.assertTrue(clearing.wait(3))
        cleared.wait(0.15)  # The unfixed clear can overtake the in-flight copy.
    finally:
        release.set()
        if reader.ident is not None: reader.join(3)
        if clearer.ident is not None: clearer.join(3)
    test.assertFalse(reader.is_alive() or clearer.is_alive())
    test.assertEqual(errors, [])
    test.assertEqual(len(observations), 1)
    observed = observations[0]["transcript"]
    test.assertIn((observed["revision"], observed["fragments"]), ((0, fragments), (1, [])))
    current = setup.current.status()
    test.assertEqual((current["transcript"]["revision"], current["transcript"]["fragments"]), (1, []))
    test.assertEqual(current["fields"], {"name": "確認済み: 架空"})


def backend_usage_checks(test):
    from poc_server import MockLiveTransport, OpenAILiveAdapter
    adapter = OpenAILiveAdapter(MockLiveTransport())
    try:
        adapter.delegation_mode, adapter.state = "responses", "active"
        adapter.delegations["d"] = {"response": None, "calls": 0, "quarantined": True,
                                    "pending": set(), "completed": False}
        event = {"delegation_id": "d", "event": {"type": "response.completed",
                 "response": {"id": "r", "usage": {"input_tokens": 12}}}}
        adapter._response_event(event, False)
        adapter._response_event(event, False)
        test.assertEqual(adapter.backend_usage, [{"delegation_id": "d", "response_id": "r", "usage": {"input_tokens": 12}}])
        test.assertIn("duplicate response usage ignored", adapter.delegation_diagnostics)
    finally:
        adapter.transport.close()


def managed_audio_reconnect_checks(test, root):
    """A reloaded setup socket can retry cleanup, never inherit a live grant."""
    import threading
    from types import SimpleNamespace
    from unittest.mock import patch
    import check_poc as lab
    import poc_server as app
    from private_store import PrivateKeyStore

    class HeldAudio:
        def __init__(self):
            self.phase, self.held, self.releases = "idle", True, 0
        def snapshot(self): return {"phase": self.phase}
        def prepare(self): self.phase = "prepared"
        def arm_desktop(self): pass
        def usable(self): return self.phase == "prepared"
        def release(self):
            self.releases += 1
            self.phase = "unconfirmed" if self.held else "idle"
            if self.held: raise ValueError("fixture client still holds virtual source")

    finish = threading.Event()
    seen = []
    def run(_args, *, observer, stop_event, stdin, **_options):
        seen.append(stdin.readline(4096) == "synthetic-key\n")
        observer("ready", SimpleNamespace(cancel=threading.Event(), status=lambda: {"state": "ended"}))
        finish.wait(5)
        test.assertFalse(stop_event.is_set(), "setup reload must not cancel an active call")
        return {"reason": "elapsed-limit", "finalization": "not-started", "connection_attempts": 0,
                "channel_end_confirmed": False, "owned_pbx_stopped": True}

    mock = SimpleNamespace(public_mock_only=True, closed=False, action_lock=threading.Lock(),
                           call=None, state="idle", status=lambda: {"state": "idle"})
    port = lab.reserve_port(socket.SOCK_STREAM)
    origin = f"http://127.0.0.1:{port}"
    with patch("api_setup.live_trial.run", side_effect=run), \
            app.run_server(mock, port, setup_connector=lambda **_: None,
                           setup_key_store=PrivateKeyStore(root / "keys"),
                           setup_history_store=ReceptionHistory(root / "history")) as server:
        audio = HeldAudio()
        server.setup.audio = audio
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as first, \
                    connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as second:
                first_token = json.loads(first.recv(timeout=3))["token"]
                second_token = json.loads(second.recv(timeout=3))["token"]
                def request(ws, token, action, value=None):
                    body = {"token": token, "action": action}
                    if value is not None: body["settings"] = value
                    ws.send(json.dumps(body))
                    raw = ws.recv(timeout=3)
                    test.assertNotIn("synthetic-key", raw)
                    return json.loads(raw)
                test.assertTrue(request(first, first_token, "audio-prepare")["ok"])
                test.assertFalse(request(second, second_token, "audio-release")["ok"])
                test.assertEqual(audio.releases, 0, "a live owner's preparation cannot be stolen")
                test.assertTrue(request(first, first_token, "prepare", settings(
                    source="external-pcm", external_audio_consent=True, managed_audio=True))["ok"])
                test.assertTrue(request(first, first_token, "start-test")["ok"])
                lab.wait_for(lambda: server.setup.phase == "running", 3, "fixture trial did not start")
                first.close()  # Like refreshing the page during a running trial.
                lab.wait_for(lambda: server.setup.audio_owner is None, 3, "closed setup token retained audio ownership")
                test.assertFalse(request(second, second_token, "audio-release")["ok"])
                test.assertFalse(server.setup.stop_event.is_set(), "new socket inherited active audio control")
                finish.set()
                lab.wait_for(lambda: server.setup.phase == "finished", 3, "fixture trial did not finish")
                test.assertEqual(audio.phase, "unconfirmed")
                test.assertFalse(request(second, second_token, "audio-release")["ok"])
                audio.held = False  # Dots/client releases its virtual microphone.
                test.assertTrue(request(second, second_token, "audio-release")["ok"])
                test.assertEqual(audio.phase, "idle")
                test.assertFalse(request(second, second_token, "start-test")["ok"])
                test.assertEqual(seen, [True], "reload or release restarted the runner")
                test.assertEqual(server.setup.result["finalization"], "not-started")
        finally:
            finish.set()
            audio.held = False
            server.shutdown()
            thread.join(3)
            test.assertFalse(thread.is_alive())


def running_stop_checks(test, root):
    import threading
    from urllib.request import urlopen
    import api_setup
    import check_poc as lab
    import poc_server as app
    from live_transport import BoundedWebSocketTransport

    workspace = root / "setup-stop-console"
    workspace.mkdir()
    mock = app.Console(workspace)
    local = app.LoopbackLiveServer("prompt")
    attempts = []
    port = lab.reserve_port(socket.SOCK_STREAM)
    origin = f"http://127.0.0.1:{port}"
    def connector(**options):
        attempts.append(options["api_key"] == "synthetic-key")
        ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{local.port}/v1/live/sessions")
        ai.transport = BoundedWebSocketTransport(ai.transport)
        return ai
    try:
        with app.run_server(mock, port, setup_connector=connector,
                            setup_history_store=ReceptionHistory(root / "history")) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            # A permissive mock connection must not carry its grant into Live.
            with connect(f"ws://127.0.0.1:{port}/control", proxy=None) as old_control:
                old_control.recv(timeout=3)
                with connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as ws:
                    token = json.loads(ws.recv(timeout=3))["token"]
                    def request(action, value=None):
                        body = {"action": action, "token": token}
                        if value is not None: body["settings"] = value
                        ws.send(json.dumps(body))
                        raw = ws.recv(timeout=3)
                        test.assertNotIn("synthetic-key", raw)
                        return json.loads(raw)
                    test.assertTrue(request("prepare", settings(backend="client", backend_model="", backend_consent=False))["ok"])
                    key_input = server.setup.prepared[1]
                    test.assertFalse(request("start")["ok"])
                    test.assertTrue(request("start-test")["ok"])
                    test.assertFalse(request("start")["ok"])
                    lab.wait_for(lambda: server.setup.current is not None and server.setup.current.ready.is_set(),
                                 15, "UI-started runner did not become ready")
                    test.assertEqual(attempts, [])  # No AI session before an incoming call.
                    test.assertIsNone(key_input.key)
                    test.assertIsNone(server.setup.prepared)
                    from websockets.exceptions import ConnectionClosed
                    with test.assertRaises(ConnectionClosed):
                        while True: old_control.recv(timeout=3)
                    test.assertTrue(request("cancel")["ok"])
                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 20, "stop did not finish")
                    result = server.setup.snapshot()["result"]
                    test.assertEqual(result["reason"], "interrupted")
                    test.assertEqual(result["finalization"], "not-started")
                    test.assertTrue(result["owned_pbx_stopped"])
                    test.assertEqual(attempts, [])
                    test.assertNotIn("synthetic-key", json.dumps(server.setup.snapshot()))
                    test.assertIsInstance(server.setup.current, api_setup.FrozenConsole)
                    test.assertNotIn("synthetic-key", json.dumps(vars(server.setup.current), ensure_ascii=False))
                    test.assertFalse(request("start")["ok"])
                    # A connector may put its key into an exception. It must not
                    # appear in responses or the retained public console status.
                    lab.wait_for(lambda: not server.setup.thread.is_alive(), 3, "runner thread not reaped")
                    test.assertTrue(request("reset")["ok"])
                    failed_attempts = []
                    def failing_connector(**options):
                        failed_attempts.append(True)
                        raise TimeoutError("sensitive transport failure " + options["api_key"])
                    server.setup.connector = failing_connector
                    test.assertTrue(request("prepare", settings(backend="client", backend_model="", backend_consent=False, source="phone-free"))["ok"])
                    test.assertTrue(request("start-test")["ok"])
                    lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 15, "failing connector did not finish")
                    test.assertNotIn("synthetic-key", json.dumps(server.setup.snapshot(), ensure_ascii=False))
                    test.assertNotIn("synthetic-key", urlopen(f"http://127.0.0.1:{port}/status", timeout=3).read().decode())
                    result = server.setup.snapshot()["result"]
                    test.assertEqual(result["reason"], "incoming-timeout")  # Existing TimeoutError mapping.
                    test.assertEqual(result["finalization"], "unconfirmed")
                    test.assertTrue(result["owned_pbx_stopped"])
                    test.assertFalse(result["channel_end_confirmed"])
                    test.assertEqual((result["connection_attempts"], len(failed_attempts)), (1, 1))
                    test.assertEqual((result["startup_diagnostic"]["stage"], result["startup_diagnostic"]["failure"]),
                                     ("connect_attempt", "timeout"))
                    test.assertIsNone(result["startup_diagnostic"]["elapsed_seconds"]["ws_established"])
                    test.assertFalse(request("start-test")["ok"])
    finally:
        mock.close()
        local.close()


if __name__ == "__main__":
    import os
    from pathlib import Path
    import subprocess
    import stat
    import tempfile
    import shutil
    import threading
    import unittest
    from types import SimpleNamespace
    from unittest.mock import patch
    from urllib.request import urlopen

    import api_budget
    import api_setup
    import poc_server as app
    from private_store import PrivateKeyStore

    class ApiSetupRegressionTests(unittest.TestCase):
        def setUp(self):
            # Separate from the real application-private store and old servers.
            fixture_parent = app.lab.PRIVATE / 'ui-regression-fixtures'
            fixture_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.root = Path(tempfile.mkdtemp(prefix="plan-bootstrap-api-setup-", dir=fixture_parent))
            self.retain_root = False
            self.addCleanup(self.cleanup_root)
            self.store = PrivateKeyStore(self.root / "app-private")
            self.addCleanup(self.store.close)

        def cleanup_root(self):
            if self.retain_root or app.compiler_workspace_held(self.root):
                print("API fixture resources retained: " + str(self.root), file=sys.stderr)
            else:
                shutil.rmtree(self.root)

        def stop_firefox(self, process):
            from check_foolproof_ui import stop_firefox_fixture
            try:
                stop_firefox_fixture(process)
            except Exception:
                self.retain_root = True
                raise

        def run_child(self, args, **kwargs):
            timeout = kwargs.pop("timeout")
            if kwargs.pop("capture_output", False):
                kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            child = subprocess.Popen(args, **kwargs)
            try:
                stdout, stderr = child.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.retain_root = True
                print("API fixture child exit unconfirmed; held pid=" + str(child.pid), file=sys.stderr)
                raise
            return subprocess.CompletedProcess(args, child.returncode, stdout, stderr)

        def mock_console(self):
            return SimpleNamespace(public_mock_only=True, closed=False, action_lock=threading.Lock(),
                                   call=None, state="idle", status=lambda: {"state": "idle"})

        def test_cancel_gates_existing_media_before_return(self):
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store)
            calls = []
            caller = SimpleNamespace(gate_external=lambda: calls.append('caller-gated'))
            peer = SimpleNamespace(gate=lambda: calls.append('ai-gated'))
            setup.current = SimpleNamespace(cancel=threading.Event(), local_caller=caller,
                                            resources={'ai': peer})
            setup.stop_event, setup.phase = threading.Event(), 'running'
            setup.cancel('owner')
            self.assertEqual(calls, ['caller-gated', 'ai-gated'])
            self.assertTrue(setup.stop_event.is_set())
            self.assertTrue(setup.current.cancel.is_set())
            self.assertEqual(setup.phase, 'stopping')
            # A failure in either gate remains visible, and must not skip the
            # other gate or retract the stop request.
            def broken():
                calls.append('caller-failed')
                raise OSError('synthetic media failure')
            caller.gate_external = broken
            with self.assertRaisesRegex(ValueError, 'media gate unconfirmed'):
                setup.cancel('owner')
            self.assertEqual(calls[-2:], ['caller-failed', 'ai-gated'])
            self.assertTrue(setup.stop_event.is_set())

            # The public setup response must follow the same gates and report
            # a failed gate as refused, rather than a successful cancellation.
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            caller.gate_external = lambda: calls.append('caller-gated')
            calls.clear()
            with app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / 'gate-history')) as server:
                server.setup.audio = None
                server.setup.budget_ledger = api_budget.BudgetLedger(self.root / 'gate-budget')
                server.setup.current = setup.current
                server.setup.stop_event, server.setup.phase = threading.Event(), 'running'
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup',
                                 origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))['token']
                        ws.send(json.dumps({'action': 'cancel', 'token': token}))
                        reply = json.loads(ws.recv(timeout=3))
                        self.assertTrue(reply['ok'])
                        self.assertEqual(reply['phase'], 'stopping')
                        self.assertEqual(calls, ['caller-gated', 'ai-gated'])
                        caller.gate_external = broken
                        ws.send(json.dumps({'action': 'cancel', 'token': token}))
                        reply = json.loads(ws.recv(timeout=3))
                        self.assertFalse(reply['ok'])
                        self.assertEqual(reply['phase'], 'stopping')
                        self.assertEqual(calls[-2:], ['caller-failed', 'ai-gated'])
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

        def test_late_poll_does_not_start_adapter_after_stop(self):
            from unittest.mock import Mock
            audio = Mock()
            audio.phase = 'idle'
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store,
                                        audio=audio, port=8767)
            setup.phase, setup.stop_event = 'starting', threading.Event()
            key = SimpleNamespace(clear=Mock())
            console = SimpleNamespace(cancel=threading.Event(), local_caller=object(),
                                      status=lambda: {})
            def runner(_args, **kwargs):
                kwargs['stop_event'].set()
                kwargs['observer']('poll', console)
                return {'reason': 'test-stop', 'finalization': 'not-started',
                        'connection_attempts': 0}
            with patch('api_setup.live_trial.run', side_effect=runner):
                setup._run(SimpleNamespace(incoming_managed_audio=True), key, None)
            audio.start_adapter.assert_not_called()
            self.assertTrue(console.cancel.is_set())
            self.assertEqual(setup.phase, 'finished')
            key.clear.assert_called_once()

        def test_managed_adapter_failure_is_not_reported_as_user_cancellation(self):
            from unittest.mock import Mock
            audio = Mock(phase='idle')
            audio.adapter_healthy.return_value = False
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, audio=audio, port=8767)
            setup.phase, setup.stop_event = 'starting', threading.Event()
            key = SimpleNamespace(clear=Mock())
            console = SimpleNamespace(cancel=threading.Event(), local_caller=object(), state='greeting')
            def runner(_args, **hooks):
                hooks['observer']('poll', console)
                hooks['observer']('poll', console)
                self.assertTrue(hooks['stop_event'].is_set())
                self.assertTrue(console.managed_audio_failed)
                return {'reason': 'interrupted', 'finalization': 'closed', 'connection_attempts': 1}
            with patch('api_setup.live_trial.run', side_effect=runner):
                setup._run(SimpleNamespace(incoming_managed_audio=True, incoming_conversation_timed=True,
                                           max_elapsed=300), key, None)
            self.assertEqual(setup.result['reason'], 'media-fault')
            audio.start_adapter.assert_called_once_with(8767, max_seconds=380)
            key.clear.assert_called_once()
            # The same managed-audio observation after an intentional end is
            # retained as a diagnostic but must not set the stop event or
            # rewrite the already completed end as a media fault.
            later_audio = Mock(phase='idle')
            later_audio.adapter_healthy.return_value = False
            later = api_setup.TrialSetup(self.mock_console(), key_store=self.store, audio=later_audio, port=8767)
            later.phase, later.stop_event = 'starting', threading.Event()
            ended_console = SimpleNamespace(cancel=threading.Event(), local_caller=object(), state='greeting',
                managed_audio_failed=False, note_media_failure=Mock(), media_fault_precedes_finish=lambda: False)
            def after_end(_args, **hooks):
                hooks['observer']('poll', ended_console)
                hooks['observer']('poll', ended_console)
                self.assertFalse(hooks['stop_event'].is_set())
                self.assertFalse(ended_console.managed_audio_failed)
                return {'reason': 'local-end', 'finalization': 'closed', 'connection_attempts': 1}
            with patch('api_setup.live_trial.run', side_effect=after_end):
                later._run(SimpleNamespace(incoming_managed_audio=True), SimpleNamespace(clear=Mock()), None)
            ended_console.note_media_failure.assert_called_once()
            self.assertEqual(later.result['reason'], 'local-end')

        def budget_fixture(self, ledger, **changes):
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
            references = ledger.snapshot()['record_references']
            value = {'source': 'dashboard', 'organization': 'fixture-org', 'project': 'fixture-project',
                     'period_start': '2026-11-10T00:00:00Z', 'period_end': now, 'observed_at': now,
                     'amount': '2.00',
                     'history': [{'when': f'2026-11-11T0{n}:00:00Z',
                                  'evidence': f'fixture trial {n} Live and Responses line item included'}
                                 for n in range(1, 6)],
                     'records': [{'id': ref['id'], 'when': ref['started'] or '2026-11-11T06:00:00Z',
                                  'evidence': f'fixture added trial {index} line item included'}
                                 for index, ref in enumerate(references)],
                     'input_tokens': 10000, 'calls': 5,
                     'plan_basis': 'fixture prior usage and expected short conversation',
                     'delay_seconds': '10', 'delay_calls': 2,
                     'delay_basis': 'fixture assumes two late calls after closed sessions',
                     'price_confirmed': True, 'account_confirmed': True}
            value.update(changes)
            return value

        def aggregate_fixture(self, ledger, **changes):
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
            value = {'kind': 'aggregate-v1', 'source': 'dashboard',
                     'organization': 'fixture-org', 'project': 'fixture-project',
                     'period_start': '2026-11-10T00:00:00Z', 'period_end': now,
                     'observed_at': now, 'amount': '2.00',
                     'history_included': True, 'account_confirmed': True,
                     'records': [ref['id'] for ref in ledger.snapshot()['record_references']],
                     'coverage_evidence': 'Fixture dashboard rows for all five trials and the same project were checked'}
            value.update(changes)
            return value

        def developer_plan_fixture(self, **changes):
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
            value = {'organization': 'fixture-org', 'project': 'fixture-project',
                     'conditions': api_budget.developer_plan_conditions(),
                     'input_tokens': 2100, 'calls': 3,
                     'plan_basis': 'Fixture scenario: three synthetic reception updates with a 2100-token input assumption.',
                     'delay_seconds': '15', 'delay_calls': 1,
                     'delay_basis': 'Fixture scenario: one synthetic late response and fifteen seconds of delayed closure.',
                     'price_confirmed': True,
                     'live_price_source': 'https://developers.openai.com/api/docs/models/gpt-live-1',
                     'responses_price_source': 'https://developers.openai.com/api/docs/models/gpt-6-luna',
                     'price_conditions': 'Fixture uses listed rates with the long-context, Fast and region multipliers.',
                     'price_observed_at': now}
            value.update(changes)
            return value

        def unconfirmed_bound_fixture(self, ident, **changes):
            from datetime import datetime, timezone
            expected = api_budget.developer_plan_conditions()
            bound = {'attempt_id': ident, 'source_ref': 'https://example.invalid/fixture/bounded-session-evidence',
                     'source_sha256': 'a' * 64,
                     'conditions': {key: expected[key] for key in api_budget.RISK_CONDITIONS},
                     'observed_at': datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
                     'live_max_seconds': 120, 'responses_max_calls': 3,
                     'responses_max_input_tokens': 2100, 'responses_max_output_tokens': 1024,
                     'live_basis': 'Synthetic fixture provider session lifetime has a separately enforced 120 second upper bound.',
                     'responses_basis': 'Synthetic fixture service enforces three requests and the stated input and output token bounds.'}
            bound.update(changes)
            return bound

        def historical_risk_fixture(self, observation, **changes):
            risk = {'kind': 'historical-stress-v1',
                    'source_ref': 'https://example.invalid/fixture/observed-cost-export',
                    'source_sha256': 'b' * 64,
                    'observation': {key: observation[key] for key in api_budget.OBSERVATION_FIELDS},
                    'basis': 'Synthetic historical stress assumptions, not enforced caps or a final invoice.',
                    'live_seconds': 402, 'response_calls': 10,
                    'response_input_tokens': 922000, 'response_output_tokens': 1024, 'stop_observed_responses': None}
            risk.update(changes)
            return risk

        def test_short_private_browser_plan_is_captured_and_admitted_once(self):
            """The short-mode settings survive a separate nonbilling injected run.

            Public financial plan registration remains rejected; private ledger
            projection is exercised below without impersonating the public API.
            """
            from datetime import timedelta
            ledger = api_budget.BudgetLedger(self.root / 'short-browser-budget')
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            observed = (api_budget._now() - timedelta(seconds=2)).isoformat(timespec='seconds').replace('+00:00', 'Z')
            observation = self.aggregate_fixture(ledger, period_end=observed, observed_at=observed)
            conditions = api_budget.developer_plan_conditions('browser', private_proxy=True, technical_short=True)
            full_conditions = api_budget.developer_plan_conditions('browser', private_proxy=True)
            short = self.developer_plan_fixture(conditions=conditions, calls=8)
            full = self.developer_plan_fixture(conditions=full_conditions, calls=8)
            self.assertEqual(api_budget._projection(short)[1:], api_budget._projection(full)[1:])
            self.assertEqual(api_budget._projection(full)[0] - api_budget._projection(short)[0],
                             api_budget.LIVE_PER_MINUTE * api_budget.Decimal('1.1') * 300 / 60)
            risk = self.historical_risk_fixture(observation)
            self.assertEqual(api_budget._risk_plan_identity({**short, 'historical_risk': risk}),
                             api_budget._risk_plan_identity({**full, 'historical_risk': risk}))
            seen = []
            def runner(args, **kwargs):
                seen.append((args.incoming_technical_short, args.incoming_conversation_timed,
                             args.max_elapsed, args.max_usage_seconds, args.incoming_started_at,
                             kwargs.get('private_budget') is not None))
                return {'reason': 'incoming-timeout', 'finalization': 'not-started', 'connection_attempts': 0,
                        'usage_seconds': None, 'backend_usage': []}
            with patch('api_setup.live_trial.run', side_effect=runner), \
                    app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                   setup_history_store=ReceptionHistory(self.root / 'short-history')) as server:
                server.setup.budget_ledger = ledger
                server.setup.connector = lambda **_options: None
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))['token']
                        def request(action, value=None):
                            body = {'action': action, 'token': token}
                            if value is not None: body['settings'] = value
                            ws.send(json.dumps(body)); return json.loads(ws.recv(timeout=3))
                        self.assertFalse(request('register-budget-plan', short)['ok'])
                        self.assertFalse(request('reconcile-budget', observation)['ok'])
                        config = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                            elapsed=120, usage=120, source='external-pcm', external_audio_consent=True,
                            managed_audio=False, browser_audio=True, private_proxy=True, technical_short=True)
                        for invalid in ({**config, 'usage': 119}, {**config, 'private_proxy': False},
                                        {**config, 'browser_audio': False}):
                            self.assertFalse(request('prepare', invalid)['ok'])
                            self.assertEqual(ledger.snapshot()['pending_attempts'], 0)
                        wrong = {**config, 'technical_short': False, 'elapsed': 300, 'usage': 420}
                        self.assertTrue(request('prepare', wrong)['ok'])
                        self.assertFalse(request('start')['ok'])
                        self.assertEqual(ledger.snapshot()['pending_attempts'], 0)
                        self.assertTrue(request('cancel')['ok'])
                        prepared = request('prepare', config)
                        self.assertTrue(prepared['ok']); self.assertTrue(prepared['test_backend'])
                        config.update(elapsed=300, usage=420, technical_short=False)
                        self.assertTrue(request('start-test')['ok'])
                        server.setup.thread.join(3)
                        self.assertFalse(server.setup.thread.is_alive())
                        self.assertEqual(seen[0][:4], (True, False, 120, 120))
                        self.assertIsInstance(seen[0][4], float)
                        self.assertFalse(seen[0][5])
                        result = request('status')
                        self.assertEqual(result['result']['connection_attempts'], 0)
                        self.assertFalse(request('start-test')['ok'])
                        self.assertEqual(ledger.snapshot()['pending_attempts'], 0)
                finally:
                    server.shutdown(); thread.join(3)
                    self.assertFalse(thread.is_alive())

        def test_short_cleanup_unconfirmed_keeps_pending_and_retires_late_callback(self):
            from unittest.mock import Mock
            ledger = Mock()
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            setup.phase, setup.stop_event = 'starting', threading.Event()
            budget = Mock()
            saved = []
            def runner(_args, **kwargs):
                saved.append(kwargs['observer'])
                return {'reason': 'cleanup-unconfirmed', 'cleanup_running': True, 'finalization': 'unconfirmed',
                        'channel_end_confirmed': False, 'elapsed_limit_exceeded': True}
            with patch('api_setup.live_trial.run', side_effect=runner):
                setup._run(SimpleNamespace(), Mock(), None, budget_run_id='fixture', private_budget=budget)
            ledger.finish.assert_not_called()
            budget.seal.assert_not_called()
            self.assertEqual(setup.phase, 'finished')
            self.assertFalse(setup.result['budget_recorded'])
            self.assertTrue(setup.result['elapsed_limit_exceeded'])
            late = SimpleNamespace(cancel=threading.Event())
            saved[0]('finished', late)
            self.assertEqual(setup.phase, 'finished')
            self.assertIsNone(setup.current)

        def test_short_receipt_includes_ledger_finalization_time(self):
            from unittest.mock import Mock
            ledger = Mock()
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            setup.phase, setup.stop_event = 'starting', threading.Event()
            args = SimpleNamespace(incoming_technical_short=True, incoming_started_at=100.0)
            receipt = {'reason': 'elapsed-limit', 'finalization': 'closed', 'connection_attempts': 1,
                       'elapsed_seconds': 119.5, 'elapsed_limit_exceeded': False}
            with patch('api_setup.live_trial.run', return_value=receipt), patch('api_setup.time.monotonic', return_value=221.0):
                setup._run(args, Mock(), None, budget_run_id='fixture', private_budget=Mock())
            ledger.finish.assert_called_once()
            self.assertEqual(setup.result['elapsed_seconds'], 121.0)
            self.assertTrue(setup.result['elapsed_limit_exceeded'])
            self.assertTrue(setup.result['budget_recorded'])

        def test_private_responses_plan_and_durable_competing_leases(self):
            from datetime import datetime, timedelta, timezone
            import budget_transfer
            ledger = api_budget.BudgetLedger(self.root / 'private-journal')
            old = self.developer_plan_fixture(calls=8)
            private = self.developer_plan_fixture(calls=8, conditions=api_budget.developer_plan_conditions(private_proxy=True))
            self.assertGreater(api_budget._projection(private)[1], api_budget._projection(old)[1])
            self.assertEqual(api_budget._projection(private)[0] - api_budget._projection(old)[0], 1)
            self.assertEqual(private['conditions']['private_sideband_attach_connections'], 1)
            self.assertTrue(private['conditions']['private_recovery_review_shared_allowance'])
            old_private_conditions = {k: v for k, v in private['conditions'].items()
                                      if k not in {'private_sideband_attach_connections', 'private_sideband_reserve_usd',
                                                   'private_recovery_review_shared_allowance'}}
            with self.assertRaises(ValueError):
                ledger.register_plan({**private, 'conditions': old_private_conditions})
            observed = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(timespec='seconds').replace('+00:00', 'Z')
            aggregate = self.aggregate_fixture(ledger, period_end=observed, observed_at=observed)
            ledger.register_plan(old); ledger.reconcile(aggregate)
            kwargs = dict(media='incoming', source='external-pcm', managed_audio=True, incoming_wait=30,
                          incoming_technology='Local', incoming_local_caller=True, incoming_external_consent=True,
                          incoming_profile=None, incoming_sip_profile=None, allow_backend_charges=True)
            with self.assertRaises(ValueError):
                ledger.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420, private_proxy=True, **kwargs)
            self.assertEqual(ledger.snapshot()['pending_attempts'], 0)
            ledger.register_plan(private); ledger.reconcile(aggregate)
            with self.assertRaises(ValueError):
                ledger.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420, private_proxy=False, **kwargs)
            ident = ledger.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420, private_proxy=True, **kwargs)
            # A process can disappear immediately after its durable intent.
            child = self.run_child([sys.executable, '-B', '-c',
                "import os,sys,api_budget; n=api_budget.BudgetLedger(sys.argv[1]).reserve_private(sys.argv[2]); "
                "os.write(1,n.encode()); os._exit(0)", str(ledger.directory), ident],
                cwd=Path(__file__).parent, capture_output=True, timeout=10)
            self.assertEqual(child.returncode, 0)
            barrier, leases, refused = threading.Barrier(6), [child.stdout.decode()], []
            def reserve():
                barrier.wait()
                try: leases.append(api_budget.BudgetLedger(ledger.directory).reserve_private(ident))
                except ValueError: refused.append(True)
            threads = [threading.Thread(target=reserve) for _ in range(5)]
            for thread in threads: thread.start()
            barrier.wait()
            for thread in threads: thread.join(5); self.assertFalse(thread.is_alive())
            self.assertEqual((len(set(leases)), len(refused)), (4, 2))
            old_stop = threading.Event()
            with self.assertRaises(api_budget.PrivateCallLimit):
                api_budget.PrivateResponsesBudget(ledger, ident, old_stop).reserve()
            self.assertTrue(old_stop.is_set())
            pending = api_budget.BudgetLedger(ledger.directory).snapshot()
            self.assertFalse(pending['allowed'])
            self.assertEqual(pending['attempt_observations'][-1]['private_responses_attempts'], 4)
            self.assertTrue(pending['attempt_observations'][-1]['private_responses_unconfirmed'])
            complete = {'response_id': 'synthetic-response', 'usage': {'input_tokens': 20, 'output_tokens': 3,
                        'total_tokens': 23, 'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 0}}}
            safe = api_budget._usage(complete)
            single = {'input_tokens': 65536, 'output_tokens': 1024, 'attempts': [{'usage': safe}]}
            self.assertFalse(api_budget._private_uncertain(single, [safe]))
            self.assertTrue(api_budget._private_uncertain(single, [safe, safe]))
            self.assertTrue(ledger.settle_private(ident, leases[0], complete))
            # Reused provider ids, incomplete data and an in-flight call all
            # remain separate charged attempts, not invented free responses.
            self.assertFalse(ledger.settle_private(ident, leases[1], complete))
            self.assertFalse(ledger.settle_private(ident, leases[2], {'response_id': 'partial', 'usage': {}}))
            # A full journal cannot hide an independently unconfirmed receipt.
            call_stop = threading.Event()
            with self.assertRaises(ValueError):
                api_budget.PrivateResponsesBudget(ledger, ident, call_stop, keep_call_on_limit=True).reserve()
            self.assertTrue(call_stop.is_set())
            ledger.seal_private(ident)
            with self.assertRaises(ValueError): ledger.reserve_private(ident)
            ledger.finish(ident, {'connection_attempts': 1, 'finalization': 'closed', 'usage_seconds': 1, 'backend_usage': []})
            with self.assertRaises(ValueError): ledger.settle_private(ident, leases[3], complete)
            final = api_budget.BudgetLedger(ledger.directory).snapshot()
            self.assertEqual(final['attempt_observations'][-1]['private_responses_attempts'], 4)
            self.assertTrue(final['attempt_observations'][-1]['private_responses_unconfirmed'])
            self.assertTrue(final['attempt_observations'][-1]['response_records_partial'])
            self.assertFalse(final['allowed'])
            transfer = budget_transfer.build_transfer(ledger)
            self.assertEqual(transfer['ledger']['version'], 6)
            self.assertEqual(len(transfer['ledger']['private_journals'][ident]['attempts']), 4)

        def test_private_responses_timeout_stops_with_durable_unknown(self):
            from datetime import datetime, timedelta, timezone
            import voice_ai
            from unittest.mock import Mock
            ledger = api_budget.BudgetLedger(self.root / 'timeout-private-budget')
            observed = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(timespec='seconds').replace('+00:00', 'Z')
            ledger.register_plan(self.developer_plan_fixture(conditions=api_budget.developer_plan_conditions(private_proxy=True)))
            ledger.reconcile(self.aggregate_fixture(ledger, period_end=observed, observed_at=observed))
            ident = ledger.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420, private_proxy=True,
                media='incoming', source='external-pcm', managed_audio=True, incoming_wait=30,
                incoming_technology='Local', incoming_local_caller=True, incoming_external_consent=True,
                incoming_profile=None, incoming_sip_profile=None, allow_backend_charges=True)
            stopped = threading.Event()
            budget = api_budget.PrivateResponsesBudget(ledger, ident, stopped)
            client = voice_ai.PrivateResponsesTransport('synthetic-key', reserve=budget.reserve, settle=budget.settle)
            conn = Mock(); conn.request.side_effect = TimeoutError('private-failure synthetic-key')
            with patch.object(voice_ai.http.client, 'HTTPSConnection', return_value=conn) as factory:
                with self.assertRaises(RuntimeError) as failure:
                    client(voice_ai.private_proxy_request('gpt-6-luna', 1, 'private-fixture', []))
            self.assertEqual(factory.call_count, 1)
            self.assertNotIn('private-failure', str(failure.exception))
            self.assertTrue(stopped.is_set())
            pending = api_budget.BudgetLedger(ledger.directory).snapshot()
            self.assertEqual(pending['attempt_observations'][-1]['private_responses_attempts'], 1)
            self.assertTrue(pending['attempt_observations'][-1]['private_responses_unconfirmed'])
            budget.seal()
            ledger.finish(ident, {'connection_attempts': 1, 'finalization': 'closed', 'usage_seconds': 2, 'backend_usage': []})
            final = ledger.snapshot()
            self.assertFalse(final['allowed'])
            self.assertTrue(final['attempt_observations'][-1]['private_responses_unconfirmed'])
            later = api_budget._now() + timedelta(seconds=3)
            at = later.isoformat(timespec='seconds').replace('+00:00', 'Z')
            with patch('api_budget._now', return_value=later):
                ledger.register_plan(self.developer_plan_fixture(price_observed_at=at))
                ledger.reconcile(self.aggregate_fixture(ledger, amount='2.10', period_end=at, observed_at=at))
                view = ledger.snapshot()
                self.assertFalse(view['allowed'])
                self.assertEqual(view['reason'], 'termination_unconfirmed')
                self.assertIsNone(view['unreflected_reserve_usd'])
            stored = (ledger.directory / 'ledger.json').read_text()
            for secret in ('synthetic-key', 'private-fixture', 'private-failure'):
                self.assertNotIn(secret, stored)

        def test_private_attempts_are_included_in_existing_response_stop(self):
            from unittest.mock import Mock
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store)
            setup.phase, setup.stop_event = 'starting', threading.Event()
            budget = Mock(); budget.count.return_value = 4
            console = SimpleNamespace(cancel=threading.Event(), status=lambda: {
                'delegation_observation': {'availability': 'observed',
                    'counts': {'response_created': 6, 'response_completed': 5}}})
            def runner(_args, **kwargs):
                kwargs['observer']('poll', console)
                self.assertTrue(kwargs['stop_event'].is_set())
                self.assertTrue(console.cancel.is_set())
                return {'reason': 'interrupted', 'finalization': 'closed', 'connection_attempts': 1}
            with patch('api_setup.live_trial.run', side_effect=runner):
                setup._run(SimpleNamespace(), SimpleNamespace(clear=Mock()), None, response_stop_limit=10,
                           private_budget=budget)
            self.assertTrue(setup.result['response_stop_requested'])
            budget.seal.assert_called_once()

            # The new, separately captured policy counts managed created IDs,
            # not private leases or duplicate primary/sideband deliveries.
            import queue
            import voice_ai
            from check_voice_contract import MemoryTransport
            from private_audio import ReflectedRelay
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store)
            setup.phase, setup.stop_event = 'starting', threading.Event()
            budget = Mock(); budget.count.return_value = 4
            console = SimpleNamespace(cancel=threading.Event())
            class Sideband:
                def __init__(self): self.events, self.closed = queue.Queue(), threading.Event()
                def recv(self, timeout):
                    try: return json.dumps(self.events.get(timeout=timeout))
                    except queue.Empty: raise TimeoutError() from None
                def close(self): self.closed.set()
            def managed_runner(_args, **kwargs):
                stop = kwargs['managed_stop']
                transport = MemoryTransport([{'type': 'session.started', 'session': {'id': 'fixture-session'}}])
                adapter = voice_ai.OpenAILiveAdapter(transport)
                adapter.managed_response_stop = stop
                adapter.start(backend_model='gpt-6-luna', private_proxy_enabled=True); adapter.receive()
                adapter.managed_response_stop = None  # Later changes cannot replace the captured policy.
                side = Sideband(); errors = []
                relay = ReflectedRelay(side, lambda _: None, lambda: errors.append(True), adapter.observe_managed_response)
                def receive(event): transport.events.append(event); return adapter.receive()
                def created(n):
                    return {'type': 'response.event', 'delegation_id': f'd-{n}',
                            'event': {'type': 'response.created', 'response': {'id': f'r-{n}'}}}
                try:
                    for n in range(9):
                        receive({'type': 'session.delegation.created', 'delegation': {'id': f'd-{n}', 'target': 'responses'}})
                        receive(created(n)); receive(created(n))
                        self.assertFalse(adapter.delegations[f'd-{n}']['quarantined'])
                    kwargs['observer']('poll', console)
                    self.assertFalse(kwargs['stop_event'].is_set())
                    budget.count.assert_not_called()
                    # A second socket replay is not an additional response.
                    side.events.put(created(0)); side.events.put(created(9))
                    self.assertTrue(stop.stop_event.wait(3))
                    self.assertEqual(len(stop.ids), 10)
                    self.assertTrue(stop.requested); self.assertFalse(stop.failed)
                    self.assertTrue(adapter._audio_gated)
                    kwargs['observer']('poll', console)
                    self.assertTrue(console.cancel.is_set())
                    reserve, settle = Mock(), Mock()
                    client = voice_ai.PrivateResponsesTransport('fixture-key', reserve=reserve, settle=settle, managed_stop=stop)
                    with patch.object(voice_ai.http.client, 'HTTPSConnection') as https:
                        with self.assertRaises(ValueError):
                            client(voice_ai.private_proxy_request('gpt-6-luna', 1, 'fixture', []))
                        https.assert_not_called(); reserve.assert_not_called()
                    # A later primary replay must not add a count; a late
                    # completion is still drained from this same session.
                    receive({'type': 'session.delegation.created', 'delegation': {'id': 'd-9', 'target': 'responses'}})
                    receive(created(9)); receive(created(9))
                    adapter.delegations['d-9']['calls'] = 1
                    transport.events.extend([{'type': 'response.event', 'delegation_id': 'd-9',
                        'event': {'type': 'response.completed', 'response': {'id': 'r-9', 'usage': {'input_tokens': 13}}}},
                        {'type': 'session.closed', 'usage': {'seconds': 4}}])
                    self.assertTrue(adapter.close(timeout=1))
                    self.assertEqual(adapter.usage_seconds, 4)
                    self.assertEqual(adapter.backend_usage[-1]['usage']['input_tokens'], 13)
                    self.assertFalse(any(x['type'] == 'response.create' for x in transport.sent))
                    self.assertEqual(sum(x['type'] == 'session.close' for x in transport.sent), 1)
                    self.assertEqual(len(stop.ids), 10)
                    self.assertEqual(errors, [])
                    return {'reason': 'interrupted', 'finalization': 'closed', 'connection_attempts': 1}
                finally:
                    relay.close()
            with patch('api_setup.live_trial.run', side_effect=managed_runner):
                setup._run(SimpleNamespace(), SimpleNamespace(clear=Mock()), None,
                           response_stop_limit=dict(api_budget.MANAGED_STOP_CONDITIONS), private_budget=budget)
            self.assertTrue(setup.result['response_stop_requested'])
            self.assertFalse(setup.result['response_stop_observation_failed'])

            # An unidentified created response fails closed; it is not zero.
            stop = voice_ai.ManagedResponseStop(10, threading.Event())
            stop.observe({'event': {'type': 'response.created', 'response': {}}})
            self.assertTrue(stop.failed); self.assertTrue(stop.stop_event.is_set())
            stop = voice_ai.ManagedResponseStop(10, threading.Event())
            transport = MemoryTransport([{'type': 'session.started', 'session': {'id': 'fixture-session'}}])
            adapter = voice_ai.OpenAILiveAdapter(transport); adapter.managed_response_stop = stop
            adapter.start(backend_model='gpt-6-luna', private_proxy_enabled=True); adapter.receive()
            for delegation in ('first', 'conflict'):
                transport.events.extend([{'type': 'session.delegation.created',
                    'delegation': {'id': delegation, 'target': 'responses'}},
                    {'type': 'response.event', 'delegation_id': delegation,
                     'event': {'type': 'response.created', 'response': {'id': 'same-id'}}}])
                adapter.receive(); adapter.receive()
            self.assertTrue(stop.failed); self.assertTrue(stop.stop_event.is_set())
            self.assertIn({}, adapter.backend_usage)
            transport.close()

            # A private request that already began remains in flight. A
            # competing tenth observation cannot let another request start.
            stop = voice_ai.ManagedResponseStop(10, threading.Event())
            for n in range(9):
                stop.observe({'event': {'type': 'response.created', 'response': {'id': str(n)}}})
            entered, release, observed = threading.Event(), threading.Event(), threading.Event()
            class HeldHTTPS:
                def __init__(self, *_args, **_kwargs): pass
                def request(self, *_args, **_kwargs):
                    entered.set()
                    if not release.wait(3): raise TimeoutError()
                def getresponse(self): raise TimeoutError()
                def close(self): pass
            reserve, settle = Mock(return_value='lease'), Mock()
            client = voice_ai.PrivateResponsesTransport('fixture-key', reserve=reserve, settle=settle, managed_stop=stop)
            request = voice_ai.private_proxy_request('gpt-6-luna', 1, 'fixture', [])
            def issue():
                try: client(request)
                except RuntimeError: pass
            def tenth():
                stop.observe({'event': {'type': 'response.created', 'response': {'id': '10'}}})
                observed.set()
            with patch.object(voice_ai.http.client, 'HTTPSConnection', HeldHTTPS):
                sender = threading.Thread(target=issue); sender.start()
                self.assertTrue(entered.wait(3))
                watcher = threading.Thread(target=tenth); watcher.start()
                self.assertFalse(observed.wait(.05))
                release.set(); sender.join(3); watcher.join(3)
                self.assertFalse(sender.is_alive() or watcher.is_alive())
                self.assertTrue(observed.is_set()); self.assertTrue(stop.requested)
                with self.assertRaises(ValueError): client(request)
            reserve.assert_called_once(); settle.assert_called_once_with('lease', None)

        def test_short_synthetic_runner_follows_one_call_and_collects_or_stops(self):
            """Exercise the new public-wire driver with a nonbilling loopback peer."""
            import struct
            from array import array
            from websockets.sync.server import serve
            import private_browser_short_trial as probe

            for scenario in ('steady', 'attach-failure', 'pending-buffered', 'human-after-send'):
                with self.subTest(scenario=scenario):
                    fail_attach = scenario == 'attach-failure'
                    port = app.lab.reserve_port(socket.SOCK_STREAM)
                    origin = f'http://127.0.0.1:{port}'
                    state = {'phase': 'idle', 'revision': 0, 'proxy': 'idle', 'started': 0,
                             'attaches': 0, 'controls': 0, 'cancels': 0, 'actions': [], 'frames': 0, 'config': None,
                             'owner': 'pending' if scenario == 'pending-buffered' else 'ai',
                             'pending_after_attach': 0, 'ai_transition_frame': None}
                    identity = {'call_record_id': 'fixture-call', 'connection_generation': 7}
                    budget = {'limit_usd': 30, 'allowed': True, 'reason': 'within_plan', 'pending_attempts': 0,
                              'plan_registration': {'status': 'registered'},
                              'plan_conditions': api_budget.developer_plan_conditions('browser', private_proxy=True, technical_short=True, managed_response_stop=True)}

                    def view():
                        result = ({'reason': 'test-stop', 'finalization': 'closed', 'channel_end_confirmed': True,
                                   'owned_pbx_stopped': True, 'connection_attempts': 1, 'elapsed_seconds': 2,
                                   'usage_seconds': 1, 'elapsed_limit_exceeded': False, 'budget_recorded': True,
                                   'startup_diagnostic': {'stage': 'session_started', 'failure': 'sideband_unavailable' if fail_attach else None,
                                       'http_status': None, 'elapsed_seconds': {}, 'sideband': {'phase': 'failed' if fail_attach else 'connected',
                                       'category': 'http_rejected' if fail_attach else None, 'http_status': 403 if fail_attach else None, 'close_code': None,
                                       'started_seconds': 1.0, 'duration_seconds': .2}}}
                                  if state['phase'] == 'finished' else None)
                        return {'phase': state['phase'], 'key_state': 'saved', 'test_backend': False,
                                'private_proxy_selected': True, 'budget': budget, 'result': result}

                    def handler(ws):
                        try:
                            if ws.request.path == '/setup':
                                ws.send(json.dumps({'type': 'ready', 'token': 'fixture-token', **view()}))
                                while True:
                                    cmd = json.loads(ws.recv(timeout=10)); action = cmd['action']
                                    self.assertEqual(cmd['token'], 'fixture-token')
                                    if action == 'prepare':
                                        state['config'] = cmd['settings']; state['phase'] = 'prepared'
                                    elif action == 'start':
                                        state['started'] += 1; state['phase'] = 'running'
                                    elif action == 'cancel':
                                        state['cancels'] += 1; state['phase'] = 'finished'
                                    ws.send(json.dumps({'type': 'setup', 'action': action, 'ok': True, **view()}))
                            elif ws.request.path == '/control':
                                state['controls'] += 1
                                while True:
                                    owner = state['owner']
                                    if state['attaches'] and owner == 'pending': state['pending_after_attach'] += 1
                                    binding = {**identity, 'owner': owner}
                                    ai_ready = state['phase'] == 'running' and owner == 'ai'
                                    proxy = {'available': ai_ready, 'revision': state['revision'] if ai_ready else None,
                                             'state': state['proxy'] if ai_ready else 'unavailable',
                                             'recovery_capable': ai_ready and state['attaches'] == 1 and not fail_attach,
                                             'reflected_audio_after_dispatch': state['proxy'] == 'requested',
                                             'media_sent': state['proxy'] == 'media-sent'}
                                    summary = ({'identifiers': {'call_record_id': identity['call_record_id'],
                                                                'live_session_id': 'fixture-live-session'}}
                                               if state['phase'] == 'finished' else None)
                                    call_state = 'ended' if state['phase'] == 'finished' else ('human' if owner == 'human' else 'mock-ai' if owner == 'ai' else 'starting')
                                    ws.send(json.dumps({'type': 'status', 'state': call_state, 'binding': binding, 'private_proxy': proxy, 'summary': summary,
                                                        'external_caller': {'available': state['phase'] == 'running' and state['attaches'] == 0}}))
                                    try:
                                        cmd = json.loads(ws.recv(timeout=.02))
                                    except TimeoutError:
                                        continue
                                    self.assertEqual({k: cmd[k] for k in binding}, binding)
                                    self.assertEqual(cmd['revision'], state['revision'])
                                    state['actions'].append(cmd['action'])
                                    state['revision'] += 1
                                    state['proxy'] = ('uncertain' if cmd['action'] == 'proxy-cancel' else
                                                      'requested' if len(state['actions']) == 1 else 'media-sent')
                                    if scenario == 'human-after-send' and len(state['actions']) == 1:
                                        state['owner'] = 'human'
                                    ws.send(json.dumps({'type': 'result', 'ok': True}))
                            elif ws.request.path == '/external-caller':
                                hello = json.loads(ws.recv(timeout=3))
                                self.assertEqual(hello, {'type': 'external-pcm', 'clock': 'browser-v1',
                                                         'call_record_id': identity['call_record_id'],
                                                         'connection_generation': identity['connection_generation']})
                                state['attaches'] += 1
                                if fail_attach:
                                    return
                                ws.send(json.dumps({'type': 'ready', 'rate': 8000, 'frame_samples': 160,
                                                    'server_monotonic': time.monotonic()}))
                                self.assertEqual(json.loads(ws.recv(timeout=3)), {'type': 'duplex-ready'})
                                while state['phase'] != 'finished':
                                    try:
                                        frame = ws.recv(timeout=.1)
                                    except TimeoutError:
                                        continue
                                    self.assertIsInstance(frame, bytes); self.assertEqual(len(frame), 328)
                                    state['frames'] += 1
                                    if scenario == 'pending-buffered' and state['frames'] == 4:
                                        state['owner'] = 'ai'; state['ai_transition_frame'] = state['frames']
                                    if state['frames'] == 1:
                                        ws.send(struct.pack('!d', time.monotonic()) + bytes(320))
                                ws.send(json.dumps({'type': 'stopped'}))
                        except Exception:
                            # Normal socket close during probe cleanup also ends a handler.
                            pass

                    with serve(handler, '127.0.0.1', port, origins=[origin]) as server:
                        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                        try:
                            clip_frames = 25 if scenario == 'pending-buffered' else 1
                            with patch.object(probe, 'load_clip', return_value=array('h', [1] * 160 * clip_frames)):
                                receipt = probe.execute(port)
                        finally:
                            server.shutdown(); thread.join(3)
                        self.assertFalse(thread.is_alive())
                    self.assertEqual((state['started'], state['attaches'], state['controls'], state['cancels']), (1, 1, 1, 1))
                    self.assertEqual(state['config']['elapsed'], 120)
                    self.assertEqual(state['config']['usage'], 120)
                    self.assertTrue(state['config']['private_proxy'])
                    self.assertTrue(state['config']['technical_short'])
                    self.assertTrue(state['config']['managed_response_stop'])
                    self.assertEqual(receipt['natural_call'], 'not-observed')
                    self.assertEqual(receipt['human_listening'], 'not-observed')
                    self.assertEqual(receipt['final_phase'], 'finished')
                    self.assertTrue(receipt['result']['budget_recorded'])
                    sideband = receipt['result']['startup_diagnostic']['sideband']
                    self.assertEqual((sideband['phase'], sideband['category'], sideband['http_status']),
                                     ('failed', 'http_rejected', 403) if fail_attach else ('connected', None, None))
                    self.assertTrue(receipt['media_thread_stopped'])
                    self.assertTrue(receipt['session_binding_confirmed'])
                    self.assertEqual(len(receipt['session_id_sha256']), 64)
                    self.assertNotIn('fixture-live-session', json.dumps(receipt))
                    if fail_attach:
                        self.assertFalse(receipt['b_media_sent'])
                        self.assertFalse(probe.receipt_succeeded(receipt))
                        self.assertEqual(state['actions'], [])
                    elif scenario == 'human-after-send':
                        self.assertEqual(state['actions'], ['proxy-send'])
                        self.assertEqual(receipt['failure'], 'call-binding-changed')
                        self.assertEqual(receipt['binding_diagnostic']['owner'], 'human')
                        self.assertFalse(probe.receipt_succeeded(receipt))
                    else:
                        self.assertEqual(state['actions'], ['proxy-send', 'proxy-cancel', 'proxy-send'])
                        self.assertTrue(receipt['a_reflected'])
                        self.assertTrue(receipt['a_cancelled'])
                        self.assertTrue(receipt['b_media_sent'])
                        self.assertTrue(receipt['same_call'])
                        self.assertTrue(probe.receipt_succeeded(receipt))
                        for change in ({'session_binding_confirmed': False}, {'a_reflected': False},
                                       {'control_cleanup': 'unconfirmed'}):
                            self.assertFalse(probe.receipt_succeeded({**receipt, **change}))
                        self.assertGreater(state['frames'], 0)
                        if scenario == 'pending-buffered':
                            self.assertGreater(state['pending_after_attach'], 0)
                            self.assertEqual(state['ai_transition_frame'], 4)
                            self.assertGreaterEqual(state['frames'], clip_frames)

        def test_short_synthetic_runner_rejects_nonmatching_preflight(self):
            import copy
            import private_browser_short_trial as probe
            from unittest.mock import Mock
            good = {'phase': 'idle', 'key_state': 'saved', 'test_backend': False,
                    'budget': {'limit_usd': 30, 'allowed': True, 'reason': 'within_plan', 'pending_attempts': 0,
                               'plan_registration': {'status': 'registered'},
                               'plan_conditions': api_budget.developer_plan_conditions('browser', private_proxy=True, technical_short=True, managed_response_stop=True)}}
            probe.check_ready(good)
            for field, value in (('limit_usd', 29), ('pending_attempts', 1), ('allowed', False)):
                changed = copy.deepcopy(good); changed['budget'][field] = value
                with self.subTest(field=field), self.assertRaises(probe.ProbeError): probe.check_ready(changed)
            changed = copy.deepcopy(good); changed['budget']['plan_conditions']['elapsed'] = 300
            with self.assertRaises(probe.ProbeError): probe.check_ready(changed)
            # A stage that has already exceeded its deadline cannot send a
            # later instruction or try another control connection.
            ws = Mock(); control = probe.Control(ws)
            status = {'binding': {'call_record_id': 'fixture', 'connection_generation': 1, 'owner': 'ai'},
                      'private_proxy': {'revision': 1}}
            with self.assertRaisesRegex(probe.ProbeError, 'stage-deadline'):
                control.action('proxy-send', status, time.monotonic() - 1, 'fixture')
            with self.assertRaisesRegex(probe.ProbeError, 'stage-deadline'):
                probe.wait_status(control, lambda _: True, time.monotonic() - 1)
            ws.send.assert_not_called(); ws.recv.assert_not_called()
            stale = {'summary': {'identifiers': {'call_record_id': 'different', 'live_session_id': 'fixture-session'}}}
            self.assertIsNone(probe.terminal_session_digest(stale, status['binding']))
            # The same ordered control connection may carry pending snapshots
            # before AI ownership. Once AI is observed, none may be skipped.
            base = {'type': 'status', 'state': 'mock-ai',
                    'binding': {'call_record_id': 'private-fixture-id', 'connection_generation': 7, 'owner': 'ai'},
                    'private_proxy': {'revision': 3, 'state': 'idle'}}
            pending = copy.deepcopy(base); pending['state'] = 'starting'; pending['binding']['owner'] = 'pending'
            pending['private_proxy'].update(revision=None, state='unavailable')
            wire = Mock(); control = probe.Control(wire); control.latest = pending
            binding = control.bind(pending)
            wire.recv.side_effect = [json.dumps(pending), json.dumps(base)]
            self.assertEqual(probe.wait_status(control, lambda _: True, time.monotonic() + 1, binding=binding), base)
            self.assertTrue(control.ai_established)
            with self.assertRaisesRegex(probe.ProbeError, 'control-binding-unconfirmed'):
                control.bind(base)  # No failure-time rebind.
            for field, value in (('call_record_id', ''), ('connection_generation', True)):
                changed = copy.deepcopy(pending); changed['binding'][field] = value
                with self.subTest(unbound=field), self.assertRaises(probe.ProbeError) as failure:
                    probe.Control(Mock()).bind(changed)
                self.assertEqual(str(failure.exception), 'control-binding-unconfirmed')
                self.assertNotIn('private-fixture-id', json.dumps(failure.exception.diagnostic))
            changed = copy.deepcopy(pending); changed['binding']['owner'] = 'human'
            with self.assertRaisesRegex(probe.ProbeError, 'call-binding-changed'):
                probe.Control(Mock()).bind(changed)
            bad_cases = []
            for field, value in (('call_record_id', 'other-secret-id'), ('connection_generation', 8),
                                 ('connection_generation', True), ('owner', 'human'), ('owner', 'pending')):
                changed = copy.deepcopy(base); changed['binding'][field] = value
                bad_cases.append((field, changed, 'call-binding-changed'))
            changed = copy.deepcopy(base); changed['state'] = 'ended'
            bad_cases.append(('ended', changed, 'call-state-ended'))
            changed = copy.deepcopy(base); changed['private_proxy']['state'] = 'frozen'
            bad_cases.append(('frozen', changed, 'private-proxy-not-applied'))
            changed = copy.deepcopy(base); changed['private_proxy']['revision'] = 2
            bad_cases.append(('older', changed, 'proxy-revision-regressed'))
            changed = copy.deepcopy(base); changed['private_proxy']['revision'] = None
            bad_cases.append(('missing', changed, 'proxy-revision-unconfirmed'))
            for name, changed, reason in bad_cases:
                with self.subTest(guard=name):
                    wire = Mock(); control = probe.Control(wire); control.latest = base; control.bind(base)
                    wire.recv.return_value = json.dumps(changed)
                    with self.assertRaises(probe.ProbeError) as failure:
                        probe.wait_status(control, lambda _: True, time.monotonic() + 1, binding=binding)
                    self.assertEqual(str(failure.exception), reason)
                    diagnostic = json.dumps(failure.exception.diagnostic)
                    self.assertNotIn('private-fixture-id', diagnostic)
                    self.assertNotIn('other-secret-id', diagnostic)
                    wire.send.assert_not_called()
            # Statuses arriving before an action result must be checked too.
            wire = Mock(); control = probe.Control(wire); control.latest = base; control.bind(base)
            changed = copy.deepcopy(base); changed['binding']['owner'] = 'human'
            wire.recv.return_value = json.dumps(changed)
            with self.assertRaisesRegex(probe.ProbeError, 'call-binding-changed'):
                control.action('proxy-send', base, time.monotonic() + 1, 'private-fixture-text')
            self.assertEqual(wire.send.call_count, 1)

        def test_private_responses_public_setup_runner_fake_https_and_stop(self):
            """Real setup, runner and Rust call boundary; only network peers are synthetic."""
            from datetime import datetime, timedelta, timezone
            import struct
            import queue
            import private_browser_short_trial as probe
            import voice_ai
            import live_trial
            from unittest.mock import Mock
            ledger = api_budget.BudgetLedger(self.root / 'public-private-budget')
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            origin = f'http://127.0.0.1:{port}'
            began_a, release_a, began_c, release_c = (threading.Event() for _ in range(4))
            lock, calls, live_commands, sideband_calls = threading.Lock(), [], [], []
            adapters, sidebands = [], []
            private_text = 'fixture非公開-秘密の事情を相手に伝えない'
            exception_text = 'fixture-exception-secret'
            log = io.StringIO()
            handler = logging.StreamHandler(log)
            logger = logging.getLogger('websockets.server')
            previous_level = logger.level
            logger.setLevel(logging.DEBUG); logger.addHandler(handler)

            class FakeResponse:
                status = 200
                def __init__(self, request, number): self.request, self.number = request, number
                def read(self, _limit):
                    revision = json.loads(self.request['input'][0]['content'])['revision']
                    proposal = {'revision': revision, 'action': 'hold', 'speech': ''}
                    body = {'id': f'fixture-response-{self.number}', 'status': 'completed',
                            'output': [{'type': 'function_call', 'name': 'apply_private_proxy',
                                        'arguments': json.dumps(proposal)}],
                            'usage': {'input_tokens': 20, 'output_tokens': 3, 'total_tokens': 23,
                                      'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 0}}}
                    return json.dumps(body).encode()

            class FakeHTTPS:
                def __init__(self, host, timeout):
                    self_test.assertEqual((host, timeout), ('api.openai.com', 10))
                def request(self, method, path, body, headers):
                    self_test.assertEqual((method, path), ('POST', '/v1/responses'))
                    self_test.assertEqual(headers['Authorization'], 'Bearer synthetic-key')
                    self.request_body = json.loads(body)
                    with lock:
                        calls.append(self.request_body)
                        self.number = len(calls)
                def getresponse(self):
                    if self.number == 1:
                        began_a.set()
                        if not release_a.wait(15): raise TimeoutError(exception_text)
                    if self.number == 3:
                        began_c.set()
                        if not release_c.wait(30): raise TimeoutError(exception_text)
                    return FakeResponse(self.request_body, self.number)
                def close(self): pass

            self_test = self
            class SilentSideband:
                def __init__(self): self.closed, self.events = threading.Event(), queue.Queue()
                def recv(self, timeout):
                    try: return json.dumps(self.events.get(timeout=timeout))
                    except queue.Empty: raise TimeoutError('synthetic sideband poll') from None
                def close(self): self.closed.set()
            def fake_live(**options):
                self.assertEqual(options['api_key'], 'synthetic-key')
                transport = app.MockLiveTransport()
                send = transport.send
                def capture(message):
                    live_commands.append(json.loads(message))
                    if json.loads(message)['type'] == 'session.start':
                        # Each stage is within its own bound, but their sum is
                        # greater than the old combined two-second wait.
                        timer = threading.Timer(1.15, lambda: send(message))
                        timer.daemon = True
                        timer.start()
                        return
                    return send(message)
                transport.send = capture
                adapter = app.OpenAILiveAdapter(transport)
                adapters.append(adapter)
                def attach(session_id):
                    sideband_calls.append(session_id)
                    self.assertEqual(len(transport.inputs), 0)
                    threading.Event().wait(1.25)  # Under the actual 1.5s attach bound.
                    self.assertEqual(len(transport.inputs), 0)
                    side = SilentSideband(); sidebands.append(side)
                    return side
                adapter.private_reflection_connect = attach
                return adapter

            observed = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(timespec='seconds').replace('+00:00', 'Z')
            aggregate = self.aggregate_fixture(ledger, period_end=observed, observed_at=observed)
            old = self.developer_plan_fixture(conditions=api_budget.developer_plan_conditions('browser'))
            planned = self.developer_plan_fixture(conditions=api_budget.developer_plan_conditions('browser', private_proxy=True))
            config = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna', elapsed=300, usage=420,
                              source='external-pcm', external_audio_consent=True, browser_audio=True, private_proxy=True)
            with patch('api_budget._now', return_value=datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc)), \
                 patch.object(voice_ai.http.client, 'HTTPSConnection', FakeHTTPS), \
                 patch.object(live_trial.OpenAILiveAdapter, 'connect_authorized', side_effect=fake_live), \
                 app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / 'public-history')) as server:
                server.setup.budget_ledger = ledger
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                try:
                    # The public page must not claim a paid capability is
                    # disabled once a matching plan can actually admit it.
                    import http.client
                    page = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                    try:
                        page.request('GET', '/')
                        response = page.getresponse()
                        self.assertEqual(response.status, 200)
                        html = response.read().decode('utf-8')
                    finally:
                        page.close()
                    self.assertIn('追加費用も含めた確認と明示許可が必要', html)
                    self.assertIn('ブラウザー発信の費用は本人がアプリ外で管理します', html)
                    self.assertIn('送ると、この内容と必要な会話文字がOpenAI（Responses）へ送られ、別に料金がかかります', html)
                    self.assertIn('相手の聴取や言い回しの正確さは未確認', html)
                    self.assertIn('実APIでの復帰は未検証', html)
                    self.assertIn('観測用接続を1本追加', html)
                    self.assertIn('id="api-cost-text"', html)
                    self.assertIn('今回の接続に同意します', html)
                    page = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                    try:
                        page.request('GET', '/app.js')
                        script_response = page.getresponse()
                        self.assertEqual(script_response.status, 200)
                        script = script_response.read().decode('utf-8')
                    finally:
                        page.close()
                    self.assertIn('累積30 USD以内', script)
                    self.assertNotIn('実APIでは利用停止中です', html)
                    with connect(origin.replace('http:', 'ws:') + '/setup', origin=origin, proxy=None) as setup:
                        token = json.loads(setup.recv(timeout=3))['token']
                        def request(action, value=None):
                            packet = {'action': action, 'token': token}
                            if value is not None: packet['settings'] = value
                            setup.send(json.dumps(packet))
                            reply = json.loads(setup.recv(timeout=5))
                            self.assertNotIn('synthetic-key', json.dumps(reply, ensure_ascii=False))
                            return reply
                        self.assertFalse(request('register-budget-plan', old)['ok'])
                        self.assertFalse(request('reconcile-budget', aggregate)['ok'])
                        self.assertTrue(request('prepare', dict(config))['ok'])
                        self.assertFalse(request('start')['ok'])
                        self.assertEqual(len(calls), 0)
                        self.assertTrue(request('cancel')['ok'])
                        self.assertFalse(request('register-budget-plan', planned)['ok'])
                        self.assertFalse(request('reconcile-budget', aggregate)['ok'])
                        config.update(budget_mode='external-self-confirmation', external_cost_confirmed=True)
                        prepared = request('prepare', dict(config))
                        self.assertTrue(prepared['ok']); self.assertTrue(prepared['private_proxy_selected'])
                        config['private_proxy'] = False  # Later form edits do not relabel this prepared call.
                        setup.send(json.dumps({'action': 'start', 'token': token,
                                               'nonce': prepared['preparation_nonce']}))
                        self.assertTrue(json.loads(setup.recv(timeout=5))['ok'])
                        app.lab.wait_for(lambda: server.setup.current is not None and server.setup.current.local_caller is not None,
                                         15, 'synthetic caller unavailable')
                        console = server.setup.current
                        binding = {'call_record_id': console.call_record_id, 'connection_generation': console.generation}
                        with connect(origin.replace('http:', 'ws:') + '/external-caller', origin=origin, proxy=None) as pcm:
                            pcm.send(json.dumps({'type': 'external-pcm', 'clock': 'browser-v1', **binding}))
                            self.assertEqual(json.loads(pcm.recv(timeout=3))['frame_samples'], 160)
                            pcm.send(json.dumps({'type': 'duplex-ready'}))
                            pcm.send(struct.pack('!d', time.monotonic()) + bytes(320))
                            pcm_stop = threading.Event()
                            def feed_pcm():
                                while not pcm_stop.wait(.05):
                                    try: pcm.send(struct.pack('!d', time.monotonic()) + bytes(320))
                                    except Exception: break
                            pcm_thread = threading.Thread(target=feed_pcm, daemon=True); pcm_thread.start()
                            app.lab.wait_for(lambda: console.call is not None and console.state == 'mock-ai' and
                                             console.call['ai'].active and console.call['ai'].ai.state == 'active' and
                                             console.status()['private_proxy']['available'],
                                             20, 'admitted private call unavailable')
                            self.assertEqual(console.connector_kind, 'authorized-live-request')
                            self.assertTrue(console.status()['private_proxy']['recovery_capable'])
                            self.assertEqual(sideband_calls, ['loopback-mock'])
                            with connect(origin.replace('http:', 'ws:') + '/control', origin=origin, proxy=None) as control:
                                def action(name, text=''):
                                    status = console.status()
                                    packet = {'action': name, **status['binding'], 'revision': status['private_proxy']['revision']}
                                    if name == 'proxy-send': packet['text'] = text
                                    control.send(json.dumps(packet, ensure_ascii=False))
                                    while True:
                                        reply = json.loads(control.recv(timeout=5))
                                        self.assertNotIn(private_text, json.dumps(reply, ensure_ascii=False))
                                        if reply.get('type') == 'result':
                                            self.assertTrue(reply['ok'], reply)
                                            break
                                action('proxy-send', private_text)
                                self.assertTrue(began_a.wait(5))
                                action('proxy-cancel')
                                action('proxy-send', 'fixture次の指示')
                                app.lab.wait_for(lambda: len(calls) == 2 and console.proxy_slots._value == 3,
                                                 8, 'second private response missing')
                                release_a.set()
                                app.lab.wait_for(lambda: console.proxy_slots._value == 4, 8, 'late response not settled')
                                action('proxy-send', 'fixture停止中の指示')
                                self.assertTrue(began_c.wait(5))
                                pending = api_budget.BudgetLedger(ledger.directory).snapshot()
                                self.assertEqual(pending['attempt_observations'][-1]['private_responses_attempts'], 3)
                                self.assertTrue(request('cancel')['ok'])
                                app.lab.wait_for(lambda: server.setup.snapshot()['phase'] == 'finished', 25, 'runner did not stop')
                                startup = server.setup.snapshot()['result']['startup_diagnostic']
                                self.assertEqual(startup['sideband']['phase'], 'connected')
                                self.assertIsNone(startup['sideband']['category'])
                                terminal = server.setup.current.status()
                                self.assertEqual(terminal['summary']['identifiers']['live_session_id'], 'loopback-mock')
                                self.assertIsNotNone(probe.terminal_session_digest(terminal, binding))
                                final = ledger.snapshot()
                                self.assertFalse(final['allowed'])
                                self.assertEqual(final['attempt_observations'][-1]['private_responses_attempts'], 3)
                                self.assertTrue(final['attempt_observations'][-1]['private_responses_unconfirmed'])
                                self.assertTrue(final['attempt_observations'][-1]['response_records_partial'])
                                self.assertNotIn(private_text, json.dumps(server.setup.snapshot(), ensure_ascii=False))
                                self.assertNotIn(private_text, json.dumps(live_commands, ensure_ascii=False))
                                self.assertNotIn(private_text, (ledger.directory / 'ledger.json').read_text())
                                release_c.set()
                                app.lab.wait_for(lambda: console.proxy_slots._value == 4, 8, 'late stop receipt not retired')
                                self.assertTrue(ledger.snapshot()['attempt_observations'][-1]['private_responses_unconfirmed'])
                            pcm_stop.set(); pcm_thread.join(3)
                        # A second, injected-only test exercises the actual
                        # short runner's captured stop and same-session drain.
                        self.assertTrue(request('reset')['ok'])
                        server.setup.connector = fake_live
                        config = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                            elapsed=120, usage=120, source='external-pcm', external_audio_consent=True,
                            browser_audio=True, private_proxy=True, technical_short=True, managed_response_stop=True)
                        self.assertTrue(request('prepare', dict(config))['ok'])
                        config['managed_response_stop'] = False  # The prepared run keeps its own selection.
                        command_start = len(live_commands)
                        self.assertTrue(request('start-test')['ok'])
                        app.lab.wait_for(lambda: server.setup.current is not None and server.setup.current.local_caller is not None,
                                         15, 'synthetic short caller unavailable')
                        console = server.setup.current
                        binding = {'call_record_id': console.call_record_id, 'connection_generation': console.generation}
                        with connect(origin.replace('http:', 'ws:') + '/external-caller', origin=origin, proxy=None) as pcm:
                            pcm.send(json.dumps({'type': 'external-pcm', 'clock': 'browser-v1', **binding}))
                            self.assertEqual(json.loads(pcm.recv(timeout=3))['frame_samples'], 160)
                            pcm.send(json.dumps({'type': 'duplex-ready'}))
                            pcm.send(struct.pack('!d', time.monotonic()) + bytes(320))
                            pcm_stop = threading.Event()
                            def feed_short():
                                while not pcm_stop.wait(.05):
                                    try: pcm.send(struct.pack('!d', time.monotonic()) + bytes(320))
                                    except Exception: break
                            pcm_thread = threading.Thread(target=feed_short, daemon=True); pcm_thread.start()
                            try:
                                app.lab.wait_for(lambda: console.call is not None and console.state == 'mock-ai' and
                                    len(sidebands) == 2 and adapters[-1].state == 'active', 20, 'short managed runner unavailable')
                                adapter = adapters[-1]
                                guard = adapter._managed_response_stop
                                self.assertIsNotNone(guard)
                                def created(n):
                                    return {'type': 'response.event', 'delegation_id': f'short-{n}',
                                            'event': {'type': 'response.created', 'response': {'id': f'short-r-{n}'}}}
                                for n in range(9):
                                    adapter.transport.emit({'type': 'session.delegation.created',
                                        'delegation': {'id': f'short-{n}', 'target': 'responses'}})
                                    adapter.transport.emit(created(n))
                                app.lab.wait_for(lambda: len(guard.ids) == 9, 5, 'nine managed responses not observed')
                                sidebands[-1].events.put(created(0))
                                sidebands[-1].events.put(created(9))
                                self.assertTrue(guard.stop_event.wait(5))
                                app.lab.wait_for(lambda: server.setup.snapshot()['phase'] == 'finished', 25, 'managed stop did not finish')
                                result = server.setup.snapshot()['result']
                                self.assertTrue(result['response_stop_requested'])
                                self.assertFalse(result['response_stop_observation_failed'])
                                self.assertEqual((result['finalization'], result['connection_attempts']), ('closed', 1))
                                self.assertTrue(result['channel_end_confirmed'])
                                self.assertTrue(result['owned_pbx_stopped'])
                                self.assertFalse(result['elapsed_limit_exceeded'])
                                self.assertEqual(result['usage_seconds'], 2)
                                commands = live_commands[command_start:]
                                self.assertEqual(sum(item['type'] == 'session.start' for item in commands), 1)
                                self.assertEqual(sum(item['type'] == 'session.close' for item in commands), 1)
                                self.assertEqual(adapter.session_id, 'loopback-mock')
                            finally:
                                pcm_stop.set(); pcm_thread.join(3)
                    logger.debug('fixture capture enabled')
                    self.assertIn('fixture capture enabled', log.getvalue())
                    for secret in (private_text, 'synthetic-key', exception_text):
                        self.assertNotIn(secret, log.getvalue())
                finally:
                    release_a.set(); release_c.set()
                    server.shutdown(); thread.join(10)
                    logger.removeHandler(handler); logger.setLevel(previous_level); handler.close()
                    self.assertFalse(thread.is_alive())

        def test_budget_observation_transfer_preserves_unknown_and_refuses_overwrite(self):
            import budget_transfer
            from datetime import timedelta

            source = api_budget.BudgetLedger(self.root / 'source-budget')
            past = api_budget._now() - timedelta(seconds=30)
            with patch('api_budget._now', return_value=past):
                unknown = source.begin('gpt-live-1', 'gpt-6-luna')
                source.finish(unknown, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                    'usage_seconds': 44, 'backend_usage': [{'response_id': 'fixture-response',
                    'usage': {'input_tokens': 100}}]})
                closed = source.begin('gpt-live-1', 'gpt-6-luna')
                source.finish(closed, {'connection_attempts': 1, 'finalization': 'closed',
                                       'usage_seconds': 12, 'backend_usage': []})
            at = api_budget._stamp()
            observation = self.aggregate_fixture(source, amount='2.00', period_end=at, observed_at=at,
                coverage_evidence='fixture-private-prose: original evidence stays on the source only')
            risk = self.historical_risk_fixture(observation)
            plan = self.developer_plan_fixture(input_tokens=922000, calls=10, delay_seconds='60', delay_calls=1,
                                               historical_risk=risk, price_observed_at=at)
            source.register_plan(plan); source.reconcile(observation)
            self.assertTrue(source.snapshot()['allowed'])
            ident = source.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420,
                media='incoming', source='external-pcm', managed_audio=True, incoming_wait=30,
                incoming_technology='Local', incoming_local_caller=True, incoming_external_consent=True,
                allow_backend_charges=True)
            source.finish(ident, {'connection_attempts': 1, 'finalization': 'closed',
                                  'usage_seconds': 3, 'backend_usage': []})
            before = (source.directory / 'ledger.json').read_bytes()
            transfer = self.root / 'observations.json'
            digest, count = budget_transfer.export_transfer(source, transfer)
            self.assertEqual(count, 3)
            self.assertEqual(transfer.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(b'fixture-private-prose', transfer.read_bytes())
            self.assertNotIn(b'fixture-response', transfer.read_bytes())
            self.assertEqual((source.directory / 'ledger.json').read_bytes(), before)
            with self.assertRaises(FileExistsError):
                budget_transfer.export_transfer(source, transfer)

            target = api_budget.BudgetLedger(self.root / 'target-budget')
            with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
                budget_transfer.import_transfer(target, transfer, '0' * 64)
            self.assertFalse(target.directory.exists())
            self.assertEqual(budget_transfer.import_transfer(target, transfer, digest), 3)
            view = target.snapshot()
            self.assertFalse(view['allowed'])
            self.assertEqual(view['actual_total_usd'], 2.0)
            self.assertEqual([r['finalization'] for r in view['record_references']],
                             ['unconfirmed', 'closed', 'closed'])
            self.assertEqual([r['id'] for r in view['record_references']], [unknown, closed, ident])
            original = json.loads(before)
            imported = json.loads((target.directory / 'ledger.json').read_text())
            self.assertEqual(imported['attempts'], original['attempts'])
            self.assertEqual(imported['times'], original['times'])
            self.assertEqual(imported['consumed_risk_plans'], original['consumed_risk_plans'])
            self.assertIsNone(imported['developer_plan'])
            self.assertIsNone(imported['reconciliation']['plan'])
            with self.assertRaises(ValueError):
                budget_transfer.import_transfer(target, transfer, digest)
            self.assertEqual(json.loads((target.directory / 'ledger.json').read_text()), imported)

            pending = api_budget.BudgetLedger(self.root / 'pending-budget')
            pending.begin('gpt-live-1', 'gpt-6-luna')
            with self.assertRaisesRegex(ValueError, 'unresolved'):
                budget_transfer.export_transfer(pending, self.root / 'pending.json')
            self.assertFalse((self.root / 'pending.json').exists())
            missing = api_budget.BudgetLedger(self.root / 'absent-budget')
            with self.assertRaisesRegex(ValueError, 'missing'):
                budget_transfer.export_transfer(missing, self.root / 'absent.json')

        def test_pjsip_captured_setup_budget_and_single_runner(self):
            from datetime import timedelta
            from unittest.mock import Mock
            import incoming_trial
            from sip_registration import RegistrationProfile

            ledger = api_budget.BudgetLedger(self.root / 'pjsip-budget')
            with patch('api_budget._now', return_value=api_budget._now() - timedelta(seconds=20)):
                old = ledger.begin('gpt-live-1', 'gpt-6-luna')
                ledger.finish(old, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                    'usage_seconds': 12, 'backend_usage': []})
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            profile = {'registrar_port': 5060, 'username': 'fixture-user', 'password': 'fixture-sip-secret',
                       'expiration': 120, 'registrar_host': '127.0.0.1', 'client_host': '127.0.0.1',
                       'bind_address': '127.0.0.1', 'media_address': '127.0.0.1',
                       'identify_address': '127.0.0.1'}
            chosen = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                              elapsed=300, usage=420, source='pjsip', sip_profile=profile, sip_consent=True)
            setup.prepare('owner', chosen)
            args = setup.prepared[0]
            self.assertIsInstance(args.incoming_sip_profile, RegistrationProfile)
            binding = setup.snapshot()['pjsip_plan_binding']
            self.assertRegex(binding, r'^[0-9a-f]{32}$')
            self.assertTrue(args.incoming_conversation_timed)
            self.assertNotIn('fixture-sip-secret', json.dumps(setup.snapshot()))

            profile['registrar_host'] = '192.0.2.1'
            self.assertEqual(args.incoming_sip_profile.registrar_host, '127.0.0.1')

            # The existing authorized runner forwards the captured profile;
            # this seam invokes neither a connector nor a PBX.
            connector = Mock()
            with patch('incoming_trial.run', return_value={'reason': 'incoming-timeout'}) as receiver:
                result = incoming_trial.run_authorized(args, 'synthetic-key', connector)
            self.assertEqual(result['connection_attempts'], 0)
            connector.assert_not_called()
            self.assertIs(receiver.call_args.args[0].sip_profile, args.incoming_sip_profile)
            self.assertEqual(receiver.call_args.args[0].technology, 'PJSIP')
            self.assertEqual(receiver.call_args.kwargs['conversation_seconds'], 300)
            captured = []
            def capture_console(*a, **kw):
                captured.append(kw['sip_profile'])
                raise RuntimeError('stop before PBX or connector')
            with patch('incoming_trial.IncomingConsole', side_effect=capture_console):
                with self.assertRaisesRegex(RuntimeError, 'stop before'):
                    incoming_trial.run(receiver.call_args.args[0])
            self.assertIs(captured[0], args.incoming_sip_profile)

            at = api_budget._stamp()
            observation = self.aggregate_fixture(ledger, period_end=at, observed_at=at)
            plan = self.developer_plan_fixture(input_tokens=922000, calls=10, delay_seconds='60', delay_calls=1,
                conditions=api_budget.developer_plan_conditions('pjsip', binding),
                historical_risk=self.historical_risk_fixture(observation), price_observed_at=at)
            other = {**plan, 'conditions': api_budget.developer_plan_conditions('pjsip', 'f' * 32)}
            self.assertEqual(api_budget._risk_plan_identity(plan), api_budget._risk_plan_identity(other))
            setup.register_budget_plan(other)
            setup.reconcile_budget(observation)
            self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
            with patch('api_setup.live_trial.run') as denied:
                with self.assertRaises(ValueError): setup.start('owner')
                denied.assert_not_called()
            setup.register_budget_plan(plan)
            setup.reconcile_budget(observation)
            self.assertFalse(setup.snapshot()['budget']['allowed'])
            seen = []
            def runner(captured_args, **_kwargs):
                seen.append((captured_args.incoming_technology, captured_args.incoming_sip_profile.registrar_host,
                             captured_args.incoming_conversation_timed))
                return {'reason': 'incoming-timeout', 'finalization': 'not-started', 'connection_attempts': 0,
                        'usage_seconds': None, 'backend_usage': []}
            with patch('api_setup.live_trial.run', side_effect=runner) as denied:
                with self.assertRaises(ValueError): setup.start('owner')
                denied.assert_not_called()
            self.assertEqual(seen, [])
            setup.cancel('owner')
            self.assertIsNone(args.incoming_sip_profile)
            self.assertEqual(ledger.snapshot()['record_references'][0]['finalization'], 'unconfirmed')
            self.assertNotIn('fixture-sip-secret', json.dumps(setup.snapshot()))
            reused_for_dots = {**plan, 'conditions': api_budget.developer_plan_conditions()}
            setup.register_budget_plan(reused_for_dots)
            self.assertFalse(ledger.snapshot()['allowed'])

        def test_browser_caller_requires_matching_nonmanaged_budget_plan(self):
            ledger = api_budget.BudgetLedger(self.root / 'browser-budget')
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            ledger.reconcile(self.budget_fixture(ledger))
            self.assertTrue(ledger.snapshot()['allowed'])  # Legacy arithmetic alone must not admit the new route.
            setup.prepare('owner', settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                elapsed=300, usage=420, source='external-pcm', external_audio_consent=True, managed_audio=False, browser_audio=True))
            self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
            with self.assertRaises(ValueError): setup.start('owner')
            setup.cancel('owner')
            at = api_budget._stamp()
            observation = self.aggregate_fixture(ledger, period_end=at, observed_at=at)
            kwargs = dict(input_tokens=922000, calls=10, delay_seconds='60', delay_calls=1,
                          historical_risk=self.historical_risk_fixture(observation), price_observed_at=at)
            dots_plan = self.developer_plan_fixture(**kwargs)
            setup.register_budget_plan(dots_plan)
            setup.reconcile_budget(observation)
            setup.prepare('owner', settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                elapsed=300, usage=420, source='external-pcm', external_audio_consent=True, managed_audio=False, browser_audio=True))
            self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
            with patch('api_setup.live_trial.run') as denied:
                with self.assertRaises(ValueError): setup.start('owner')
                denied.assert_not_called()
            setup.cancel('owner')
            plan = self.developer_plan_fixture(conditions=api_budget.developer_plan_conditions('browser'), **kwargs)
            setup.register_budget_plan(plan)
            setup.reconcile_budget(observation)
            setup.prepare('owner', settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                elapsed=300, usage=420, source='external-pcm', external_audio_consent=True, managed_audio=False, browser_audio=True))
            self.assertFalse(setup.snapshot()['budget']['allowed'])
            self.assertTrue(setup.prepared[0].incoming_conversation_timed)
            seen = []
            def runner(args, **_):
                seen.append((args.incoming_caller_source, args.incoming_managed_audio, args.incoming_conversation_timed))
                return {'reason': 'incoming-timeout', 'finalization': 'not-started', 'connection_attempts': 0,
                        'usage_seconds': None, 'backend_usage': []}
            with patch('api_setup.live_trial.run', side_effect=runner) as denied:
                with self.assertRaises(ValueError): setup.start('owner')
                denied.assert_not_called()
            setup.cancel('owner')
            from datetime import datetime, timezone
            with patch('api_budget._now', return_value=datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc)), \
                 patch('api_setup.live_trial.run', side_effect=runner):
                setup.prepare('owner', settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                    elapsed=300, usage=420, source='external-pcm', external_audio_consent=True, managed_audio=False,
                    browser_audio=True, budget_mode='external-self-confirmation', external_cost_confirmed=True))
                setup.start('owner', nonce=setup.preparation_nonce); setup.thread.join(3)
            self.assertEqual(seen, [('external-pcm', False, True)])
            self.assertFalse(ledger.snapshot()['allowed'])

        def test_browser_plan_tool_registers_through_public_setup(self):
            """The former public plan caller now refuses before any connection.

            Retain this published name; the direct ledger risk/observation
            fixtures below continue to exercise the historical calculations.
            """
            import copy
            import plan_browser_trial
            plan = self.developer_plan_fixture()
            plan.pop('conditions')
            observation = {'kind': 'synthetic-observation', 'amount': '2.00'}
            original = copy.deepcopy((plan, observation))
            with patch('socket.socket.connect', side_effect=AssertionError('unexpected connection')) as network:
                for options in ({}, {'private_proxy': True},
                                {'private_proxy': True, 'technical_short': True, 'successor': True,
                                 'managed_response_stop': True}):
                    with self.subTest(options=options), self.assertRaisesRegex(ValueError, 'unavailable'):
                        plan_browser_trial.submit(8765, plan, observation, **options)
                network.assert_not_called()
            self.assertEqual((plan, observation), original)
            self.assertFalse((self.root / 'budget-private').exists())

        def test_external_observation_plan_reconciliation(self):
            """CLI refuses without reading plan/observation files or reporting success."""
            import plan_browser_trial
            plan = self.root / 'missing-plan.json'
            observation = self.root / 'missing-observation.json'
            result = self.run_child([sys.executable, '-B', str(Path(__file__).with_name('plan_browser_trial.py')),
                                     '--port', '1', '--plan', str(plan), '--observation', str(observation)],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 1)
            self.assertIn(plan_browser_trial.REFUSAL, result.stdout)
            self.assertIn('30 USD', result.stdout)
            self.assertIn('does not calculate or verify', result.stdout)
            self.assertIn('expired price deadline', result.stdout)
            self.assertNotIn('Plan registered', result.stdout)
            self.assertFalse(plan.exists())
            self.assertFalse(observation.exists())
            self.assertFalse((self.root / 'budget-private').exists())

        def test_pjsip_public_firefox_prepares_without_registration_or_secret_display(self):
            from check_foolproof_ui import fixture, fixture_development_controls
            connector = lambda **_kwargs: self.fail('preparing must not connect')
            with fixture(setup_connector=connector) as (_, server, driver):
                driver.click('#nav-settings')
                fixture_development_controls(driver)
                if not driver.js("return document.querySelector('#api-panel').open"): driver.click('#api-panel summary')
                driver.js("const e=document.querySelector('#api-mode');e.value='live';e.dispatchEvent(new Event('change'));return true")
                driver.click('#api-technical summary')
                driver.js("const e=document.querySelector('#api-source');e.value='pjsip';e.dispatchEvent(new Event('change'));return true")
                for ident, value in (('api-key', 'synthetic-key'), ('sip-user', 'fixture-user'),
                                     ('sip-password', 'fixture-sip-secret'), ('sip-registrar', '127.0.0.1'),
                                     ('sip-client-host', '127.0.0.1'), ('sip-bind', '127.0.0.1'),
                                     ('sip-media', '127.0.0.1'), ('sip-identify', '127.0.0.1')):
                    driver.fill('#' + ident, value)
                for ident in ('api-spec', 'api-live-consent', 'api-backend-consent', 'sip-consent'):
                    driver.click('#' + ident)
                app.lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, 'PJSIP setup unavailable')
                driver.click('#api-check')
                app.lab.wait_for(lambda: server.setup.phase == 'prepared', 5, 'PJSIP preparation not retained')
                view = server.setup.snapshot()
                retained = server.setup.prepared[0]
                self.assertEqual(retained.incoming_technology, 'PJSIP')
                self.assertRegex(view['pjsip_plan_binding'], r'^[0-9a-f]{32}$')
                self.assertIn(view['pjsip_plan_binding'], driver.text('#sip-plan-state'))
                self.assertEqual(driver.js("return document.querySelector('#sip-password').value"), '')
                self.assertNotIn('fixture-sip-secret', driver.js('return document.body.innerText'))
                self.assertNotIn('fixture-sip-secret', json.dumps(view))
                driver.click('#api-cancel')
                app.lab.wait_for(lambda: server.setup.phase == 'idle', 5, 'PJSIP preparation not cancelled')
                self.assertIsNone(server.setup.snapshot()['pjsip_plan_binding'])
                self.assertIsNone(retained.incoming_sip_profile)

        def test_pjsip_legacy_cost_observation_never_authorizes_unbound_route(self):
            ledger = api_budget.BudgetLedger(self.root / 'pjsip-legacy-budget')
            ledger.reconcile(self.budget_fixture(ledger))
            self.assertTrue(ledger.snapshot()['allowed'])  # Legacy arithmetic, not PJSIP admission.
            with self.assertRaisesRegex(ValueError, 'captured PJSIP developer plan'):
                ledger.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420,
                    media='incoming', source='pjsip', managed_audio=False, incoming_wait=30,
                    incoming_technology='PJSIP', incoming_local_caller=False, incoming_external_consent=False,
                    incoming_sip_profile='f' * 32, allow_backend_charges=True)
            self.assertEqual(ledger.snapshot()['attempts'], 5)
            profile = {'registrar_port': 5060, 'username': 'fixture-user', 'password': 'fixture-password',
                       'expiration': 120, 'registrar_host': '127.0.0.1', 'client_host': '127.0.0.1',
                       'bind_address': '127.0.0.1', 'media_address': '127.0.0.1', 'identify_address': '127.0.0.1'}
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            setup.prepare('owner', settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                elapsed=300, usage=420, source='pjsip', sip_profile=profile, sip_consent=True))
            self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
            with patch('api_setup.live_trial.run') as runner:
                with self.assertRaises(ValueError): setup.start('owner')
                runner.assert_not_called()
            setup.cancel('owner')

        def test_pjsip_repreparation_invalidates_previously_captured_plan(self):
            ledger = api_budget.BudgetLedger(self.root / 'pjsip-reprepare-budget')
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            profile = {'registrar_port': 5060, 'username': 'fixture-user', 'password': 'fixture-password',
                       'expiration': 120, 'registrar_host': '127.0.0.1', 'client_host': '127.0.0.1',
                       'bind_address': '127.0.0.1', 'media_address': '127.0.0.1', 'identify_address': '127.0.0.1'}
            def prepare():
                setup.prepare('owner', settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                    elapsed=300, usage=420, source='pjsip', sip_profile=profile.copy(), sip_consent=True))
            prepare()
            first_args, first_binding = setup.prepared[0], setup.snapshot()['pjsip_plan_binding']
            setup.register_budget_plan(self.developer_plan_fixture(
                conditions=api_budget.developer_plan_conditions('pjsip', first_binding)))
            setup.reconcile_budget(self.aggregate_fixture(ledger))
            self.assertFalse(setup.snapshot()['budget']['allowed'])
            setup.cancel('owner')
            self.assertIsNone(first_args.incoming_sip_profile)
            prepare()
            self.assertNotEqual(setup.snapshot()['pjsip_plan_binding'], first_binding)
            self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
            with patch('api_setup.live_trial.run') as runner:
                with self.assertRaises(ValueError): setup.start('owner')
                runner.assert_not_called()
            setup.cancel('owner')

        def test_pjsip_public_setup_reaches_registered_incoming_with_mock_live(self):
            from check_incoming import RegisteredCaller
            from live_transport import BoundedWebSocketTransport
            caller = RegisteredCaller(explicit=True)
            live = app.LoopbackLiveServer('prompt')
            attempts, observed = [], []
            def connector(**options):
                attempts.append(options['api_key'] == 'synthetic-key')
                adapter = app.OpenAILiveAdapter.connect_local(f'ws://127.0.0.1:{live.port}/v1/live/sessions')
                adapter.transport = BoundedWebSocketTransport(adapter.transport)
                return adapter
            def observer(stage, console):
                if stage != 'poll': return
                caller.invite_if_registered(console)
                if console.call and console.state == 'mock-ai' and len(live.engine.inputs) >= 5 and not observed:
                    observed.append((console.technology, console.endpoint['owner']))
                    console.action({'action': 'hangup'})
            profile = {'registrar_port': caller.registrar.port, 'username': 'fixture-user', 'password': 'fixture-password',
                       'expiration': 15, 'registrar_host': caller.address, 'client_host': 'fixture.invalid',
                       'client_user': 'fixture-line', 'client_port': 5087, 'bind_address': caller.receiver_address,
                       'media_address': caller.receiver_address, 'identify_address': caller.address,
                       'sip_port': caller.configured_sip_port, 'rtp_port': caller.configured_rtp_port}
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            try:
                with app.run_server(self.mock_console(), port, setup_connector=connector, setup_observer=observer,
                                    setup_key_store=self.store,
                                    setup_history_store=ReceptionHistory(self.root / 'pjsip-history')) as server:
                    server.setup.budget_ledger = api_budget.BudgetLedger(self.root / 'pjsip-local-budget')
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        with connect(f'ws://127.0.0.1:{port}/setup', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                            token = json.loads(ws.recv(timeout=3))['token']
                            def request(action, value=None):
                                body = {'action': action, 'token': token}
                                if value is not None: body['settings'] = value
                                ws.send(json.dumps(body)); return json.loads(ws.recv(timeout=5))
                            chosen = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                                              elapsed=300, usage=420, source='pjsip', sip_profile=profile, sip_consent=True)
                            prepared = request('prepare', chosen)
                            self.assertTrue(prepared['ok'])
                            self.assertEqual(attempts, [])
                            self.assertEqual(caller.registrar.accepted, 0)
                            self.assertNotIn('fixture-password', json.dumps(prepared))
                            self.assertTrue(request('start-test')['ok'])
                            app.lab.wait_for(lambda: server.setup.phase == 'finished', 35, 'mock PJSIP trial did not finish')
                            result = request('status')['result']
                            self.assertEqual(observed, [('PJSIP', 'ai')])
                            self.assertEqual(attempts, [True])
                            self.assertEqual((result['reason'], result['finalization']), ('local-end', 'closed'))
                            self.assertTrue(result['channel_end_confirmed'])
                            self.assertTrue(result['owned_pbx_stopped'])
                            self.assertGreater(caller.registrar.accepted, 0)
                            self.assertGreater(len(live.engine.inputs), 0)
                            self.assertNotIn('fixture-password', json.dumps(result))
                    finally:
                        server.shutdown(); thread.join(3); self.assertFalse(thread.is_alive())
            finally:
                caller.close(); live.close()

        def test_public_historical_stress_one_shot_and_preserved_unknown(self):
            """Historical risk remains private; public requests cannot alter it."""
            from datetime import timedelta
            ledger = api_budget.BudgetLedger(self.root / 'historical-risk')
            with patch('api_budget._now', return_value=api_budget._now() - timedelta(seconds=20)):
                previous = ledger.begin('gpt-live-1', 'gpt-6-luna')
                ledger.finish(previous, {'connection_attempts': 1, 'finalization': 'unconfirmed', 'usage_seconds': 44,
                    'backend_usage': [{'response_id': 'earlier', 'usage': {'input_tokens': 100}}]})
            observed = api_budget._stamp()
            aggregate = self.aggregate_fixture(ledger, amount='0.337190295', period_end=observed, observed_at=observed)
            plan = self.developer_plan_fixture(input_tokens=922000, calls=10, delay_seconds='60', delay_calls=1,
                historical_risk=self.historical_risk_fixture(aggregate), price_observed_at=observed)
            ledger.register_plan(plan); ledger.reconcile(aggregate)
            view = ledger.snapshot()
            self.assertTrue(view['allowed']); self.assertEqual(view['reason'], 'within_plan')
            self.assertEqual(view['record_references'][0]['finalization'], 'unconfirmed')
            self.assertEqual(view['historical_risk']['classification'], 'assumption_not_bound')
            self.assertFalse(view['monetary_cap_guaranteed'])
            self.assertAlmostEqual(view['planned_total_usd'], 12.830271895)
            self.assertAlmostEqual(view['planned_headroom_usd'], float(api_budget.LIMIT) - 12.830271895)
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            with patch('api_setup.live_trial.run') as runner, app.run_server(self.mock_console(), port,
                    setup_key_store=self.store, setup_history_store=ReceptionHistory(self.root / 'history-risk')) as server:
                server.setup.budget_ledger = ledger
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))['token']
                        before = (ledger.directory / 'ledger.json').read_bytes()
                        for action, value in (('register-budget-plan', plan), ('reconcile-budget', aggregate)):
                            ws.send(json.dumps({'action':action, 'token':token, 'settings':value}))
                            self.assertFalse(json.loads(ws.recv(timeout=3))['ok'])
                        self.assertEqual((ledger.directory / 'ledger.json').read_bytes(), before)
                        runner.assert_not_called()
                finally:
                    server.shutdown(); thread.join(3); self.assertFalse(thread.is_alive())
            conditions = plan['conditions']
            names = ('media','source','managed_audio','incoming_wait','incoming_technology','incoming_local_caller',
                     'incoming_external_consent','incoming_profile','incoming_sip_profile','allow_backend_charges')
            kwargs = {k:conditions[k] for k in names}
            ident = ledger.admit('gpt-live-1','harema','gpt-6-luna',300,420,**kwargs)
            self.assertEqual(ledger.snapshot()['reason'], 'pending')
            with self.assertRaises(ValueError): ledger.admit('gpt-live-1','harema','gpt-6-luna',300,420,**kwargs)
            ledger.finish(ident, {'connection_attempts':1,'finalization':'closed','usage_seconds':12,'backend_usage':[]})
            self.assertEqual(ledger.snapshot()['record_references'][0]['finalization'], 'unconfirmed')
            self.assertFalse(ledger.snapshot()['allowed'])

        def test_historical_stress_uplift_scope_expiry_insufficient_and_storage_failure(self):
            """Historical calculations are tested on an isolated private ledger, not public setup."""
            from datetime import timedelta
            ledger = api_budget.BudgetLedger(self.root / 'historical-uplift')
            before = api_budget._now() - timedelta(seconds=20)
            with patch('api_budget._now', return_value=before):
                ident = ledger.begin('gpt-live-1', 'gpt-6-luna')
                ledger.finish(ident, {'connection_attempts': 1, 'finalization': 'unconfirmed', 'usage_seconds': 500,
                    'backend_usage': [{'response_id': 'large', 'usage': {'input_tokens': 950000, 'output_tokens': 1300}}] +
                                     [{'response_id': f'extra-{n}', 'usage': {'input_tokens': 100}} for n in range(10)]})
            at = api_budget._stamp()
            aggregate = self.aggregate_fixture(ledger, amount='1.00', period_end=at, observed_at=at)
            plan = self.developer_plan_fixture(input_tokens=922000, calls=10, delay_seconds='60', delay_calls=1,
                price_observed_at=at, historical_risk=self.historical_risk_fixture(aggregate))
            ledger.register_plan(plan)
            ledger.reconcile(aggregate)
            view = ledger.snapshot()
            self.assertTrue(view['allowed'])
            self.assertEqual(view['historical_risk']['effective']['live_seconds'], 662)
            self.assertEqual(view['historical_risk']['effective']['response_input_tokens'], 950000)
            self.assertEqual(view['historical_risk']['effective']['response_output_tokens'], 1300)
            self.assertEqual(view['historical_risk']['effective']['response_calls'], 11)
            self.assertEqual(view['record_references'][0]['id'], ident)
            with patch('api_budget._now', return_value=api_budget._now() + timedelta(hours=25)):
                expired = ledger.snapshot()
                self.assertFalse(expired['allowed'])
                self.assertEqual(expired['plan_registration']['status'], 'expired_or_changed')
            with self.assertRaises(ValueError): ledger.reconcile({**aggregate, 'amount': '2.00'})
            self.assertEqual(ledger.snapshot()['reason'], 'reconciliation_unconfirmed')
            ledger.reconcile(aggregate)
            self.assertTrue(ledger.snapshot()['allowed'])
            with patch('api_budget.os.replace', side_effect=OSError('fixture risk plan storage failure')):
                with self.assertRaises(OSError): ledger.register_plan(plan)
            failed = api_budget.BudgetLedger(ledger.directory).snapshot()
            self.assertFalse(failed['allowed'])
            self.assertIsNone(failed['historical_risk_live_usd'])
            ledger.register_plan(plan); ledger.reconcile(aggregate)
            self.assertTrue(ledger.snapshot()['allowed'])
            costly = self.aggregate_fixture(ledger, amount='36.00', period_end=at, observed_at=at)
            ledger.register_plan({**plan, 'historical_risk': self.historical_risk_fixture(costly)})
            ledger.reconcile(costly)
            expensive = ledger.snapshot()
            self.assertFalse(expensive['allowed'])
            self.assertEqual(expensive['reason'], 'insufficient')

        def test_five_minute_risk_plan_retains_pre_trial_observation_and_reserves_new_usage(self):
            from datetime import timedelta
            ledger = api_budget.BudgetLedger(self.root / 'risk-pre-observation')
            now = api_budget._now()
            with patch('api_budget._now', return_value=now - timedelta(seconds=30)):
                old = ledger.begin('gpt-live-1', 'gpt-6-luna')
                ledger.finish(old, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                    'usage_seconds': 44, 'backend_usage': []})
            observed = (now - timedelta(seconds=20)).isoformat(timespec='seconds').replace('+00:00', 'Z')
            cost = self.aggregate_fixture(ledger, amount='2.00', period_end=observed, observed_at=observed)
            with patch('api_budget._now', return_value=now - timedelta(seconds=10)):
                recent = ledger.begin('gpt-live-1', 'gpt-6-luna')
                ledger.finish(recent, {'connection_attempts': 1, 'finalization': 'closed', 'usage_seconds': 45,
                    'backend_usage': [{'response_id': 'late-observed', 'usage': {'input_tokens': 5000}}]})
            risk = self.historical_risk_fixture(cost, live_seconds=500, response_calls=20,
                                                response_input_tokens=10000)
            ledger.register_plan(self.developer_plan_fixture(input_tokens=10000, calls=30,
                                                             historical_risk=risk))
            ledger.reconcile(cost)
            view = ledger.snapshot()
            self.assertTrue(view['allowed'], view)
            self.assertEqual(view['actual_total_usd'], 2.0)
            self.assertEqual(view['reconciliation']['observed_at'], observed)
            self.assertEqual(view['record_references'][-1]['id'], recent)
            self.assertEqual(view['record_references'][0]['finalization'], 'unconfirmed')
            self.assertGreaterEqual(view['historical_risk']['effective']['live_seconds'], 500)
            self.assertGreater(view['historical_risk_responses_usd'], 0)
            self.assertIsNone(view['historical_risk']['assumed']['stop_observed_responses'])
            self.assertAlmostEqual(view['next_live_estimate_usd'], .385)
            self.assertIsNone(view['next_live_60s_estimate_usd'])
            self.assertFalse(view['monetary_cap_guaranteed'])
            # A new pending intent is never covered by the old risk plan.
            ledger.begin('gpt-live-1', 'gpt-6-luna')
            self.assertFalse(ledger.snapshot()['allowed'])

            # A consumed historical assumption can only get one successor at
            # the next complete boundary, with the earlier reservation retained.
            import copy
            import plan_browser_trial
            def stamp(value):
                return value.isoformat(timespec='seconds').replace('+00:00', 'Z')
            base = api_budget._now()
            def successor_fixture(name, amount='2.10', private_lease=None, controlled=False):
                account = api_budget.BudgetLedger(self.root / name)
                first_at = stamp(base - timedelta(seconds=60))
                original = self.aggregate_fixture(account, period_end=first_at, observed_at=first_at)
                conditions = api_budget.developer_plan_conditions('browser', private_proxy=True, technical_short=True)
                original_plan = self.developer_plan_fixture(conditions=conditions, calls=60 if controlled else 8,
                    input_tokens=30000 if controlled else 2100, delay_seconds='120' if controlled else '15',
                    delay_calls=12 if controlled else 1, price_observed_at=first_at,
                    historical_risk=self.historical_risk_fixture(original))
                settings = dict(media='incoming', source='external-pcm', managed_audio=False, incoming_wait=30,
                    incoming_technology='Local', incoming_local_caller=True, incoming_external_consent=True,
                    incoming_profile=None, incoming_sip_profile=None, allow_backend_charges=True,
                    browser_audio=True, private_proxy=True, technical_short=True)
                with patch('api_budget._now', return_value=base - timedelta(seconds=50)):
                    account.register_plan(original_plan); account.reconcile(original)
                    old_view = account.snapshot()
                    self.assertTrue(old_view['allowed'])
                with patch('api_budget._now', return_value=base - timedelta(seconds=40)):
                    first = account.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **settings)
                    if private_lease:
                        token = account.reserve_private(first)
                        if private_lease == 'settled':
                            self.assertTrue(account.settle_private(first, token, {'response_id': 'fixture-private-lease',
                                'usage': {'input_tokens': 20, 'output_tokens': 3, 'total_tokens': 23,
                                          'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 0}}}))
                    account.finish(first, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                           'usage_seconds': None, 'backend_usage': []})
                later_at = stamp(base - timedelta(seconds=20))
                latest = self.aggregate_fixture(account, amount=amount, period_end=later_at, observed_at=later_at)
                account.reconcile(latest)
                return account, original_plan, latest, old_view, settings, first

            account, original_plan, latest, old_view, trial_settings, first = successor_fixture('successor-one-shot')
            before = json.loads((account.directory / 'ledger.json').read_text())
            with self.assertRaisesRegex(ValueError, 'already consumed'):
                account.register_plan(original_plan)
            failed = account.snapshot()
            self.assertEqual(failed['plan_registration']['status'], 'unconfirmed')
            self.assertEqual(failed['pending_attempts'], 0)
            captured = copy.deepcopy(original_plan)
            plan_browser_trial._capture_observation(captured, failed)
            self.assertEqual(captured['historical_risk']['observation'],
                             {k: latest[k] for k in api_budget.OBSERVATION_FIELDS})
            self.assertEqual(original_plan['historical_risk']['observation']['amount'], '2.00')
            for change in ({'ledger_status': 'pending'}, {'pending_attempts': 1},
                           {'reason': 'reconciliation_unconfirmed'}, {'reconciliation': None}):
                with self.subTest(observation_rejected=change):
                    with self.assertRaises(ValueError):
                        plan_browser_trial._capture_observation(copy.deepcopy(original_plan), {**failed, **change})
            for change in ({'project': 'other-project'}, {'amount': '1.00'},
                           {'period_start': '2026-11-11T00:00:00Z'},
                           {'observed_at': original_plan['historical_risk']['observation']['observed_at']}):
                with self.subTest(observation_change=change):
                    with self.assertRaises(ValueError):
                        plan_browser_trial._capture_observation(copy.deepcopy(original_plan),
                            {**failed, 'reconciliation': {**failed['reconciliation'], **change}})
            offer = failed['successor_context']
            self.assertIsInstance(offer, dict)
            # A fresh price capture may replace an expired timestamp without
            # changing the reviewed assumptions or the original plan.
            successor_plan = {**captured, 'successor': offer, 'price_observed_at': stamp(base - timedelta(seconds=5))}
            for changed in (
                {**successor_plan, 'successor': {**offer, 'parent_revision': '0' * 32}},
                {**successor_plan, 'successor': {**offer, 'prior_attempt_id': '0' * 32}},
                {**successor_plan, 'calls': successor_plan['calls'] + 1},
                {**successor_plan, 'price_observed_at': stamp(base - timedelta(hours=25))},
                {**successor_plan, 'conditions': api_budget.developer_plan_conditions('browser')},
                {**successor_plan, 'historical_risk': {**successor_plan['historical_risk'], 'source_sha256': 'c' * 64}},
                {**successor_plan, 'historical_risk': {**successor_plan['historical_risk'],
                    'observation': original_plan['historical_risk']['observation']}},
            ):
                with self.subTest(invalid_successor=True):
                    with self.assertRaises(ValueError): account.register_plan(changed)
                    self.assertFalse(account.snapshot()['allowed'])
            # Relabelling or changing a number is not a successor.
            with self.assertRaises(ValueError):
                account.register_plan({**captured, 'calls': captured['calls'] + 1})
            account.register_plan(successor_plan)
            self.assertFalse(account.snapshot()['allowed'])
            account.reconcile(latest)
            view = account.snapshot()
            self.assertTrue(view['allowed'], view)
            self.assertEqual(view['record_references'][-1]['finalization'], 'unconfirmed')
            self.assertEqual(view['historical_risk_live_usd'], old_view['historical_risk_live_usd'])
            self.assertEqual(view['historical_risk_responses_usd'], old_view['historical_risk_responses_usd'])
            self.assertGreater(view['previous_exposure_live_usd'], 1)
            self.assertGreater(view['previous_exposure_responses_usd'], 0)
            self.assertAlmostEqual(view['previous_exposure_live_usd'] + view['previous_exposure_responses_usd'],
                old_view['next_live_estimate_usd'] + old_view['next_responses_estimate_usd'] + old_view['stop_margin_usd'] -
                (api_budget.PRIVATE_RESPONSE_INPUT_TOKENS * .55 + api_budget.OUTPUT_TOKENS * 1.65) *
                api_budget.PRIVATE_RESPONSE_CALLS / 1000000)
            stored = json.loads((account.directory / 'ledger.json').read_text())
            self.assertEqual(stored['attempts'], before['attempts'])
            self.assertEqual(stored['private_journals'], before['private_journals'])
            self.assertEqual(stored['consumed_risk_plans'], before['consumed_risk_plans'])
            self.assertIn(before['developer_plan'], [item.get('plan') for item in stored['reconciliation_history']])
            import budget_transfer
            with self.assertRaisesRegex(ValueError, 'successor history'):
                budget_transfer.build_transfer(account)
            with self.assertRaises(ValueError):
                account.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120,
                              **{**trial_settings, 'private_proxy': False})
            barrier, wins, losses = threading.Barrier(2), [], []
            def compete():
                barrier.wait(timeout=3)
                try:
                    wins.append(api_budget.BudgetLedger(account.directory).admit(
                        'gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **trial_settings))
                except ValueError:
                    losses.append(True)
            threads = [threading.Thread(target=compete) for _ in range(2)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(5); self.assertFalse(thread.is_alive())
            self.assertEqual((len(wins), len(losses)), (1, 1))
            token = account.reserve_private(wins[0])
            self.assertTrue(account.settle_private(wins[0], token, {'response_id': 'fixture-second-private',
                'usage': {'input_tokens': 20, 'output_tokens': 3, 'total_tokens': 23,
                          'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 0}}}))
            account.finish(wins[0], {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                     'usage_seconds': None, 'backend_usage': []})
            future = base + timedelta(seconds=3)
            with patch('api_budget._now', return_value=future):
                after = self.aggregate_fixture(account, amount='2.20', period_end=stamp(future), observed_at=stamp(future))
                account.reconcile(after)
                self.assertFalse(account.snapshot()['allowed'])
                with self.assertRaises(ValueError): account.register_plan(successor_plan)
                with self.assertRaises(ValueError): account.register_plan({**captured, 'calls': captured['calls'] + 1})
                twice_view = account.snapshot()
                next_plan = copy.deepcopy(original_plan)
                plan_browser_trial._capture_observation(next_plan, twice_view)
                next_plan['successor'] = twice_view['successor_context']
                self.assertIsInstance(next_plan['successor'], dict)
                for change in (
                    {**next_plan, 'successor': {**next_plan['successor'], 'prior_attempt_id': first}},
                    {**next_plan, 'successor': {**next_plan['successor'], 'parent_revision': '0' * 32}},
                    {**next_plan, 'calls': next_plan['calls'] + 1},
                    {**next_plan, 'conditions': {**next_plan['conditions'], 'runtime_sha256': '0' * 64}},
                    {**next_plan, 'historical_risk': {**next_plan['historical_risk'], 'source_sha256': 'c' * 64}},
                ):
                    with self.assertRaises(ValueError): account.register_plan(change)
                    self.assertFalse(account.snapshot()['allowed'])
                account.register_plan(next_plan)
                account.reconcile(after)
                twice = account.snapshot()
                self.assertTrue(twice['allowed'], twice)
                # Both separate approved reservations remain, but the root
                # historical stress is not recursively counted twice.
                self.assertEqual(twice['historical_risk_live_usd'], view['historical_risk_live_usd'])
                self.assertEqual(twice['historical_risk_responses_usd'], view['historical_risk_responses_usd'])
                self.assertAlmostEqual(twice['previous_exposure_live_usd'], 2 * view['previous_exposure_live_usd'])
                private_reserve = ((api_budget.PRIVATE_RESPONSE_INPUT_TOKENS * .55 +
                                    api_budget.OUTPUT_TOKENS * 1.65) * api_budget.PRIVATE_RESPONSE_CALLS / 1000000)
                self.assertAlmostEqual(twice['previous_exposure_responses_usd'],
                                       2 * view['previous_exposure_responses_usd'] + private_reserve)
                third = account.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **trial_settings)
                with self.assertRaises(ValueError):
                    account.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **trial_settings)
                account.finish(third, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                       'usage_seconds': None, 'backend_usage': []})
            self.assertEqual(account.snapshot()['record_references'][-3]['id'], first)

            # A new observed-stop successor changes only the future control;
            # both prior plans and their individual reservations stay intact.
            controlled, reviewed, current, root_view, controlled_settings, _ = successor_fixture(
                'managed-stop-two-exposures', controlled=True)
            prior = copy.deepcopy(reviewed)
            plan_browser_trial._capture_observation(prior, controlled.snapshot())
            prior['successor'] = controlled.snapshot()['successor_context']
            controlled.register_plan(prior); controlled.reconcile(current)
            one = controlled.snapshot()
            second = controlled.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **controlled_settings)
            lease = controlled.reserve_private(second)
            self.assertTrue(controlled.settle_private(second, lease, {'response_id': 'second-private-fixture',
                'usage': {'input_tokens': 20, 'output_tokens': 3, 'total_tokens': 23,
                          'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 0}}}))
            controlled.finish(second, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                       'usage_seconds': None, 'backend_usage': []})
            with patch('api_budget._now', return_value=future):
                after = self.aggregate_fixture(controlled, amount='2.20', period_end=stamp(future), observed_at=stamp(future))
                controlled.reconcile(after)
                candidate = copy.deepcopy(reviewed)
                plan_browser_trial._capture_observation(candidate, controlled.snapshot())
                candidate.update(successor=controlled.snapshot()['successor_context'], calls=10,
                    plan_basis='Unique managed response IDs request a stop at ten; late and active responses remain in the separate reserve.',
                    conditions=api_budget.developer_plan_conditions('browser', private_proxy=True, technical_short=True, managed_response_stop=True))
                before = json.loads((controlled.directory / 'ledger.json').read_text())
                for changed in (
                    {**candidate, 'calls': 9}, {**candidate, 'input_tokens': 29999},
                    {**candidate, 'delay_calls': 11}, {**candidate, 'delay_seconds': '119'},
                    {**candidate, 'conditions': {**candidate['conditions'], 'runtime_sha256': '0' * 64}},
                    {**candidate, 'conditions': {**candidate['conditions'], 'managed_stop_observed_responses': 9}},
                    {**candidate, 'conditions': {**candidate['conditions'], 'managed_stop_mode': 'other'}},
                    {**candidate, 'historical_risk': None},
                    {**candidate, 'historical_risk': {**candidate['historical_risk'], 'stop_observed_responses': 10}},
                ):
                    with self.assertRaises(ValueError): controlled.register_plan(changed)
                    self.assertFalse(controlled.snapshot()['allowed'])
                controlled.register_plan(candidate); controlled.reconcile(after)
                view = api_budget.BudgetLedger(controlled.directory).snapshot()
                self.assertTrue(view['allowed'], view)
                self.assertEqual(view['historical_risk_live_usd'], root_view['historical_risk_live_usd'])
                self.assertEqual(view['historical_risk_responses_usd'], root_view['historical_risk_responses_usd'])
                self.assertEqual(view['historical_risk']['next_calls'], 10)
                self.assertEqual(view['historical_risk']['next_input_tokens'], 30000)
                self.assertIsNone(view['historical_risk']['assumed']['stop_observed_responses'])
                self.assertAlmostEqual(view['previous_exposure_live_usd'], 2 * one['previous_exposure_live_usd'])
                private_reserve = ((api_budget.PRIVATE_RESPONSE_INPUT_TOKENS * .55 + api_budget.OUTPUT_TOKENS * 1.65) *
                                   api_budget.PRIVATE_RESPONSE_CALLS / 1000000)
                self.assertAlmostEqual(view['previous_exposure_responses_usd'], 2 * one['previous_exposure_responses_usd'] + private_reserve)
                saved = json.loads((controlled.directory / 'ledger.json').read_text())
                self.assertEqual(saved['attempts'], before['attempts'])
                self.assertEqual(saved['private_journals'], before['private_journals'])
                self.assertEqual(saved['consumed_risk_plans'], before['consumed_risk_plans'])
                setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=controlled)
                config = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                    elapsed=120, usage=120, source='external-pcm', external_audio_consent=True,
                    browser_audio=True, private_proxy=True, technical_short=True, managed_response_stop=False)
                setup.prepare('owner', dict(config))
                self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
                with self.assertRaises(ValueError): setup.start('owner')
                self.assertEqual(controlled.snapshot()['pending_attempts'], 0)
                setup.cancel('owner')
                config['managed_response_stop'] = True
                setup.prepare('owner', dict(config))
                config['managed_response_stop'] = False
                self.assertFalse(setup.snapshot()['budget']['allowed'])
                self.assertTrue(setup.prepared[0].incoming_managed_response_stop)
                setup.cancel('owner')
                with self.assertRaises(ValueError):
                    controlled.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **controlled_settings)
                controlled_settings['managed_response_stop'] = True
                barrier, wins, losses = threading.Barrier(2), [], []
                def compete_controlled():
                    barrier.wait(timeout=3)
                    try:
                        wins.append(api_budget.BudgetLedger(controlled.directory).admit(
                            'gpt-live-1', 'harema', 'gpt-6-luna', 120, 120,
                            capture_policy=True, **controlled_settings))
                    except ValueError:
                        losses.append(True)
                threads = [threading.Thread(target=compete_controlled) for _ in range(2)]
                for thread in threads: thread.start()
                for thread in threads: thread.join(5); self.assertFalse(thread.is_alive())
                self.assertEqual((len(wins), len(losses)), (1, 1))
                ident, policy = wins[0]
                self.assertEqual(policy, api_budget.MANAGED_STOP_CONDITIONS)
                with self.assertRaises(ValueError):
                    controlled.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **controlled_settings)
                controlled.finish(ident, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                          'usage_seconds': None, 'backend_usage': []})

            high_controlled, reviewed, current, _, high_settings, _ = successor_fixture(
                'managed-stop-over-limit', controlled=True)
            prior = copy.deepcopy(reviewed)
            plan_browser_trial._capture_observation(prior, high_controlled.snapshot())
            prior['successor'] = high_controlled.snapshot()['successor_context']
            high_controlled.register_plan(prior); high_controlled.reconcile(current)
            ident = high_controlled.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **high_settings)
            high_controlled.finish(ident, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                           'usage_seconds': None, 'backend_usage': []})
            with patch('api_budget._now', return_value=future):
                after = self.aggregate_fixture(high_controlled, amount='34.90', period_end=stamp(future), observed_at=stamp(future))
                high_controlled.reconcile(after)
                candidate = copy.deepcopy(reviewed)
                plan_browser_trial._capture_observation(candidate, high_controlled.snapshot())
                candidate.update(successor=high_controlled.snapshot()['successor_context'], calls=10,
                    plan_basis='Unique managed response IDs request a stop at ten; late and active responses remain in the separate reserve.',
                    conditions=api_budget.developer_plan_conditions('browser', private_proxy=True, technical_short=True, managed_response_stop=True))
                high_controlled.register_plan(candidate); high_controlled.reconcile(after)
                self.assertFalse(high_controlled.snapshot()['allowed'])
                self.assertEqual(high_controlled.snapshot()['reason'], 'insufficient')
                with self.assertRaises(ValueError):
                    high_controlled.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120,
                                          managed_response_stop=True, **high_settings)
                self.assertEqual(high_controlled.snapshot()['pending_attempts'], 0)

            # An observation that makes a two-exposure successor exceed the
            # cumulative ceiling must block the next start as well.
            high, high_original, high_latest, _, high_settings, _ = successor_fixture('successor-two-high')
            high_first = copy.deepcopy(high_original)
            plan_browser_trial._capture_observation(high_first, high.snapshot())
            high_first['successor'] = high.snapshot()['successor_context']
            high.register_plan(high_first); high.reconcile(high_latest)
            high_second = high.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **high_settings)
            high.finish(high_second, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                      'usage_seconds': None, 'backend_usage': []})
            with patch('api_budget._now', return_value=future):
                high_after = self.aggregate_fixture(high, amount='34.90', period_end=stamp(future), observed_at=stamp(future))
                high.reconcile(high_after)
                high_next = copy.deepcopy(high_original)
                high_view = high.snapshot()
                plan_browser_trial._capture_observation(high_next, high_view)
                high_next['successor'] = high_view['successor_context']
                high.register_plan(high_next); high.reconcile(high_after)
                self.assertEqual(high.snapshot()['reason'], 'insufficient')
                with self.assertRaises(ValueError):
                    high.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **high_settings)

            costly, costly_original, costly_latest, _, costly_settings, _ = successor_fixture('successor-over-limit', '34.90')
            costly_view = costly.snapshot()
            costly_plan = copy.deepcopy(costly_original)
            plan_browser_trial._capture_observation(costly_plan, costly_view)
            costly_plan['successor'] = costly_view['successor_context']
            costly.register_plan(costly_plan); costly.reconcile(costly_latest)
            self.assertEqual(costly.snapshot()['reason'], 'insufficient')
            self.assertFalse(costly.snapshot()['allowed'])
            with self.assertRaises(ValueError):
                costly.admit('gpt-live-1', 'harema', 'gpt-6-luna', 120, 120, **costly_settings)

            issued, issued_original, issued_latest, issued_old, _, _ = successor_fixture(
                'successor-issued-private', private_lease='settled')
            issued_view = issued.snapshot()
            issued_plan = copy.deepcopy(issued_original)
            plan_browser_trial._capture_observation(issued_plan, issued_view)
            issued_plan['successor'] = issued_view['successor_context']
            issued.register_plan(issued_plan); issued.reconcile(issued_latest)
            self.assertAlmostEqual(issued.snapshot()['previous_exposure_live_usd'] +
                issued.snapshot()['previous_exposure_responses_usd'],
                issued_old['next_live_estimate_usd'] + issued_old['next_responses_estimate_usd'] +
                issued_old['stop_margin_usd'])
            uncertain, _, _, _, _, _ = successor_fixture('successor-unknown-private', private_lease='unsettled')
            self.assertIsNone(uncertain.snapshot()['successor_context'])
            self.assertFalse(uncertain.snapshot()['allowed'])

            # The original v1 transfer intentionally strips plans. Such a
            # legacy import cannot reconstruct a consumed start's provenance.
            legacy, legacy_plan, _, _, _, _ = successor_fixture('successor-legacy-source')
            exported = budget_transfer.build_transfer(legacy)
            target = api_budget.BudgetLedger(self.root / 'successor-legacy-target')
            def install_fixture(directory, _data, _active):
                target._write(directory, copy.deepcopy(exported['ledger']))
            target._locked(True, install_fixture)
            with self.assertRaisesRegex(ValueError, 'provenance'):
                target.register_plan({**legacy_plan, 'calls': legacy_plan['calls'] + 1})
            self.assertFalse(target.snapshot()['allowed'])

            # Public legacy submission must not manufacture a successor for
            # either captured private mode; the direct ledger tests above keep
            # their separate historical coverage.
            for controlled in (False, True):
                wire, wire_plan, wire_latest, _, _, _ = successor_fixture(
                    'successor-public-' + str(controlled), controlled=controlled)
                wire_plan = {key: value for key, value in wire_plan.items() if key != 'conditions'}
                port = app.lab.reserve_port(socket.SOCK_STREAM)
                with app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                    setup_history_store=ReceptionHistory(self.root / ('wire-history-' + str(controlled)))) as server:
                    server.setup.budget_ledger = wire
                    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                    try:
                        before = (wire.directory / 'ledger.json').read_bytes()
                        with self.assertRaises(ValueError):
                            plan_browser_trial.submit(port, wire_plan, private_proxy=True, technical_short=True,
                                                      successor=True, managed_response_stop=controlled)
                        with connect(f'ws://127.0.0.1:{port}/setup', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                            token = json.loads(ws.recv(timeout=3))['token']
                            ws.send(json.dumps({'action': 'reconcile-budget', 'token': token, 'settings': wire_latest}))
                            self.assertFalse(json.loads(ws.recv(timeout=3))['ok'])
                        self.assertEqual((wire.directory / 'ledger.json').read_bytes(), before)
                    finally:
                        server.shutdown(); thread.join(3); self.assertFalse(thread.is_alive())

        def test_explicit_api_capture_paths_preserve_prior_observations(self):
            cases = (
                ('test_developer_plan_firefox_mismatch_returns_to_dots_preparation',
                 'DENWAMATE_PLAN_RECOVERY_CAPTURES', 'plan-recovery-blocked-desktop.png'),
                ('test_budget_form_real_firefox_pc_narrow_and_public_start',
                 'DENWAMATE_BUDGET_CAPTURE_DIR', 'budget-first-desktop.png'),
            )
            for method, variable, filename in cases:
                for existing in (True, False):
                    with self.subTest(capture=variable, existing=existing):
                        case = type(self)(methodName=method)
                        case.setUp()
                        try:
                            output = case.root / 'retained-captures'
                            output.mkdir()
                            target = output / filename
                            original = b'earlier UI observation must survive a repeated export'
                            if existing:
                                target.write_bytes(original)
                            refused = False
                            with patch.dict(os.environ, {variable: str(output), 'DENWAMATE_TRANSIENT_CAPTURES': '0'}):
                                try:
                                    getattr(case, method)()
                                except FileExistsError:
                                    refused = True
                            self.assertEqual(refused, existing)
                            if existing:
                                self.assertEqual(target.read_bytes(), original)
                            else:
                                captures = list(output.glob('*.png'))
                                self.assertEqual(len(captures), 4 if 'RECOVERY' in variable else 8)
                                for capture in captures:
                                    self.assertTrue(capture.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'))
                                    self.assertEqual(capture.stat().st_mode & 0o777, 0o600)
                        finally:
                            case.doCleanups()

        def test_developer_plan_public_fresh_reloads_reconciles_and_admits_once(self):
            """Public financial writes refuse; synthetic private observations survive reload."""
            ledger = api_budget.BudgetLedger(self.root / 'fresh-budget')
            plan, aggregate = self.developer_plan_fixture(), self.aggregate_fixture(ledger)
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            with patch('api_setup.live_trial.run') as runner, app.run_server(self.mock_console(), port,
                    setup_key_store=self.store, setup_history_store=ReceptionHistory(self.root / 'fresh-history')) as server:
                server.setup.budget_ledger = ledger
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))['token']
                        for action, value in (('register-budget-plan', plan), ('reconcile-budget', aggregate)):
                            ws.send(json.dumps({'action':action,'token':token,'settings':value}))
                            reply = json.loads(ws.recv(timeout=3))
                            self.assertFalse(reply['ok']); self.assertNotIn('actual_total_usd', reply['budget'])
                        self.assertFalse(ledger.directory.exists())
                        runner.assert_not_called()
                finally:
                    server.shutdown(); thread.join(3); self.assertFalse(thread.is_alive())
            ledger.register_plan(plan)
            reloaded = api_budget.BudgetLedger(ledger.directory)
            self.assertEqual(reloaded.snapshot()['plan_registration']['status'], 'registered')
            self.assertFalse(reloaded.snapshot()['allowed'])
            reloaded.reconcile(self.aggregate_fixture(reloaded))
            self.assertTrue(reloaded.snapshot()['allowed'])
            self.assertEqual(reloaded.snapshot()['actual_total_usd'], 2.0)
            saved = (ledger.directory / 'ledger.json').read_bytes()
            self.assertEqual(api_budget.BudgetLedger(ledger.directory).snapshot()['actual_total_usd'], 2.0)
            self.assertEqual((ledger.directory / 'ledger.json').read_bytes(), saved)

        def test_developer_plan_firefox_mismatch_returns_to_dots_preparation(self):
            """Legacy Dots preparation remains blocked without another cost entry."""
            import base64
            from check_foolproof_ui import fixture, save_capture_exclusive

            class RecoveryAudioFixture:
                def __init__(self):
                    self.phase, self.confirmed = 'idle', False
                def snapshot(self):
                    return {'phase': self.phase, 'manual_confirmed': self.confirmed,
                            'adapter': 'not-started', 'reason': 'Synthetic recovery fixture only.'}
                def prepare(self): self.phase = 'prepared'
                def arm_desktop(self): pass
                def candidates(self):
                    return [{'serial': '123', 'application': 'fixture browser', 'name': 'Dots recovery fixture'}]
                def route(self, serial, isolated):
                    if self.phase != 'prepared' or serial != '123' or isolated is not True:
                        raise ValueError('fixture isolation unconfirmed')
                    self.phase = 'routed'
                def confirm(self): self.confirmed = True
                def usable(self): return self.phase == 'routed' and self.confirmed
                def release(self): self.phase, self.confirmed = 'idle', False

            seen = []
            def runner(args, **kwargs):
                seen.append((args.incoming_caller_source, args.incoming_managed_audio,
                             kwargs['stdin'].readline(8193) == 'synthetic-recovery-key\n'))
                return {'reason': 'test-stop', 'finalization': 'not-started',
                        'connection_attempts': 0, 'backend_usage': []}

            with fixture() as (_, server, driver), patch('api_setup.live_trial.run', side_effect=runner):
                server.setup.audio = RecoveryAudioFixture()
                ledger = server.setup.budget_ledger
                origin = driver.js('return location.origin')
                with connect(origin.replace('http:', 'ws:') + '/setup', origin=origin, proxy=None) as ws:
                    token = json.loads(ws.recv(timeout=3))['token']
                    for action, make_value in (('register-budget-plan', self.developer_plan_fixture),
                                               ('reconcile-budget', lambda: self.aggregate_fixture(ledger))):
                        value = make_value()
                        ws.send(json.dumps({'action': action, 'token': token, 'settings': value}))
                        self.assertFalse(json.loads(ws.recv(timeout=3))['ok'])
                self.assertFalse(ledger.snapshot()['allowed'])
                driver.click('#nav-settings')
                from check_foolproof_ui import fixture_development_controls
                fixture_development_controls(driver)
                if not driver.js("return document.querySelector('#api-panel').open"): driver.click('#api-panel summary')
                driver.js("const e=document.querySelector('#api-mode');e.value='live';e.dispatchEvent(new Event('change'));return true")
                driver.fill('#api-key', 'synthetic-recovery-key')
                for ident in ('api-spec', 'api-live-consent', 'api-backend-consent'): driver.click('#' + ident)
                app.lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, 'prepare unavailable')
                driver.click('#api-check')
                app.lab.wait_for(lambda: server.setup.phase == 'prepared', 5, 'preparation unavailable')
                app.lab.wait_for(lambda: '開始できません' in driver.text('#api-start-reason'), 5, 'refusal not rendered')
                self.assertEqual(server.setup.snapshot()['budget']['reason'], 'external_confirmation_required')
                self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                self.assertEqual(seen, [])
                self.assertNotIn('開始ボタンを押すまで接続しません', driver.text('#api-start-reason'))

                def capture(stage):
                    output = Path(os.environ.get('DENWAMATE_PLAN_RECOVERY_CAPTURES', self.root / 'recovery-captures'))
                    output.mkdir(parents=True, exist_ok=True)
                    for width, label in ((1360, 'desktop'), (390, '390')):
                        driver.viewport(width, 1000)
                        driver.js("document.querySelector('#api-start-reason').scrollIntoView({block:'center'});return true")
                        self.assertTrue(driver.js("return document.querySelector('#api-start-reason').checkVisibility() && document.documentElement.scrollWidth <= innerWidth"))
                        save_capture_exclusive(output / f'plan-recovery-{stage}-{label}.png',
                                               base64.b64decode(driver.call('/screenshot')))

                capture('blocked')
                driver.click('#api-cancel')
                app.lab.wait_for(lambda: server.setup.phase == 'idle', 5, 'cancel did not return to setup')
                driver.click('#dots-try summary')
                driver.click('#dots-prepare')
                app.lab.wait_for(lambda: server.setup.audio.phase == 'prepared', 5, 'audio fixture not prepared')
                driver.click('#dots-scan')
                app.lab.wait_for(lambda: 'Dots recovery fixture' in driver.text('#dots-stream'), 5, 'target missing')
                driver.click("#dots-stream option[value='123']")
                driver.click('#dots-isolated'); driver.click('#dots-route')
                app.lab.wait_for(lambda: server.setup.audio.phase == 'routed', 5, 'route not selected')
                self.assertTrue(driver.js("return document.querySelector('#dots-ai').disabled"))
                driver.click('#dots-manual'); driver.click('#dots-confirm')
                app.lab.wait_for(lambda: not driver.js("return document.querySelector('#dots-ai').disabled"), 5, 'manual steps not confirmed')
                driver.click('#dots-ai')
                driver.fill('#api-key', 'synthetic-recovery-key')
                for ident in ('api-spec', 'api-live-consent', 'api-backend-consent'):
                    if not driver.js(f"return document.querySelector('#{ident}').checked"): driver.click('#' + ident)
                app.lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, 'recovery prepare unavailable')
                driver.click('#api-check')
                app.lab.wait_for(lambda: server.setup.phase == 'prepared', 5, 'Dots preparation did not complete')
                self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                self.assertIsNone(ledger.snapshot()['actual_total_usd'])
                self.assertEqual(ledger.snapshot()['attempts'], 5)
                self.assertEqual(seen, [])  # Neither navigation nor readiness starts the runner.
                capture('ready')
                self.assertEqual(seen, [])
                self.assertFalse(ledger.snapshot()['allowed'])
                self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))

        def test_developer_plan_rejection_failure_expiry_and_settings(self):
            from datetime import timedelta
            ledger = api_budget.BudgetLedger(self.root / 'developer-budget')
            plan = self.developer_plan_fixture()
            aggregate = self.aggregate_fixture(ledger)
            ledger.register_plan(plan); ledger.reconcile(aggregate)
            self.assertTrue(ledger.snapshot()['allowed'])
            mismatched_conditions = [{**plan['conditions'], name: value} for name, value in
                (('model', 'other'), ('voice', 'other'), ('backend_model', 'other'),
                 ('source', 'passive'), ('incoming_local_caller', False), ('elapsed', 30),
                 ('output_tokens', 2048), ('input_multiplier', '1'))]
            failures = [{'plan_basis': 'unknown'}, {'delay_basis': ''}, {'price_confirmed': False},
                        {'live_price_source': ''}, {'price_conditions': 'unconfirmed'},
                        {'project': 'unknown'}, {'project': 'other-project'}, {'input_tokens': 0},
                        {'price_observed_at': '2026-01-01T00:00:00Z'},
                        {'price_observed_at': (api_budget._now() + timedelta(days=1)).isoformat(timespec='seconds').replace('+00:00', 'Z')}]
            failures += [{'conditions': value} for value in mismatched_conditions]
            for change in failures:
                with self.subTest(change=change):
                    with self.assertRaises(ValueError): ledger.register_plan({**plan, **change})
                    self.assertFalse(api_budget.BudgetLedger(ledger.directory).snapshot()['allowed'])
                    ledger.reconcile(self.aggregate_fixture(ledger))
                    self.assertFalse(ledger.snapshot()['allowed'], 'cost reconciliation cannot repair a failed plan')
                    ledger.register_plan(self.developer_plan_fixture())
                    self.assertFalse(ledger.snapshot()['allowed'], 'a new plan needs a new cost reconciliation')
                    ledger.reconcile(self.aggregate_fixture(ledger))
                    self.assertTrue(ledger.snapshot()['allowed'])
            with patch('api_budget.os.replace', side_effect=OSError('fixture plan write failure')):
                with self.assertRaises(OSError): ledger.register_plan(self.developer_plan_fixture())
            restarted = api_budget.BudgetLedger(ledger.directory)
            self.assertFalse(restarted.snapshot()['allowed'])
            restarted.reconcile(self.aggregate_fixture(restarted))
            self.assertFalse(restarted.snapshot()['allowed'])
            restarted.register_plan(self.developer_plan_fixture())
            restarted.reconcile(self.aggregate_fixture(restarted))
            fsync, directory_syncs = os.fsync, [0]
            def fail_plan_cleanup_sync(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    directory_syncs[0] += 1
                    if directory_syncs[0] == 3:
                        raise OSError('fixture plan marker removal sync failure')
                return fsync(fd)
            with patch('api_budget.os.fsync', side_effect=fail_plan_cleanup_sync):
                with self.assertRaises(OSError): restarted.register_plan(self.developer_plan_fixture())
            self.assertEqual(directory_syncs[0], 4)  # Marker restored after post-unlink sync failure.
            self.assertFalse(api_budget.BudgetLedger(ledger.directory).snapshot()['allowed'])
            restarted.register_plan(self.developer_plan_fixture())
            restarted.reconcile(self.aggregate_fixture(restarted))
            with patch('api_budget._runtime_fingerprint', return_value='f' * 64):
                self.assertEqual(restarted.snapshot()['reason'], 'plan_unconfirmed')
                self.assertFalse(restarted.snapshot()['allowed'])
            original_read = Path.read_bytes
            rust_source = Path(api_budget.__file__).parent.parent / 'src' / 'main.rs'
            def changed_rust(path):
                data = original_read(path)
                return data + b'\n// changed fixture\n' if path == rust_source else data
            with patch.object(Path, 'read_bytes', changed_rust):
                self.assertNotEqual(api_budget._runtime_fingerprint(), api_budget._LOADED_FINGERPRINT)
                self.assertEqual(restarted.snapshot()['reason'], 'plan_unconfirmed')
                self.assertFalse(restarted.snapshot()['allowed'])
            for name in ('media_diagnostics.py', 'local_caller.py', 'reception_history.py'):
                target = Path(api_budget.__file__).parent / name
                def changed_runtime(path):
                    data = original_read(path)
                    return data + b'\n# changed fixture\n' if path == target else data
                with self.subTest(changed_runtime=name), patch.object(Path, 'read_bytes', changed_runtime):
                    self.assertNotEqual(api_budget._runtime_fingerprint(), api_budget._LOADED_FINGERPRINT)
                    self.assertEqual(restarted.snapshot()['reason'], 'plan_unconfirmed')
                    self.assertFalse(restarted.snapshot()['allowed'])
            for name in ('web/app.js', 'web/audio-worklet.js', 'fixtures/reception-closing.wav'):
                target = Path(api_budget.__file__).parent.parent / name
                def changed_pc_output(path):
                    data = original_read(path)
                    return data + b'\nchanged fixture\n' if path == target else data
                with self.subTest(changed_pc_output=name), patch.object(Path, 'read_bytes', changed_pc_output):
                    self.assertNotEqual(api_budget._runtime_fingerprint(), api_budget._LOADED_FINGERPRINT)
                    self.assertEqual(restarted.snapshot()['reason'], 'plan_unconfirmed')
                    self.assertFalse(restarted.snapshot()['allowed'])
            with patch('api_budget._now', return_value=api_budget._now() + timedelta(hours=25)):
                self.assertFalse(restarted.snapshot()['allowed'])
                self.assertEqual(restarted.snapshot()['plan_registration']['status'], 'expired_or_changed')
            # A current plan does not refresh an independently stale cost observation.
            separate = api_budget.BudgetLedger(self.root / 'stale-cost-budget')
            old_cost = self.aggregate_fixture(separate)
            later = api_budget._now() + timedelta(hours=25)
            with patch('api_budget._now', return_value=later):
                fresh_plan = self.developer_plan_fixture(price_observed_at=later.isoformat(timespec='seconds').replace('+00:00', 'Z'))
                separate.register_plan(fresh_plan)
                self.assertEqual(separate.snapshot()['plan_registration']['status'], 'registered')
                with self.assertRaisesRegex(ValueError, 'period or capture inadequate'):
                    separate.reconcile(old_cost)
                self.assertFalse(separate.snapshot()['allowed'])
                self.assertEqual(separate.snapshot()['reason'], 'reconciliation_unconfirmed')
            for kwargs in ({}, {'media': 'incoming', 'source': 'passive', 'managed_audio': True, 'incoming_wait': 30},
                           {'media': 'incoming', 'source': 'external-pcm', 'managed_audio': False, 'incoming_wait': 30}):
                with self.assertRaises(ValueError):
                    restarted.admit('gpt-live-1', 'harema', 'gpt-6-luna', 60, 60, **kwargs)
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=restarted)
            chosen = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                              elapsed=60, usage=60, source='passive')
            setup.prepare('owner', chosen)
            chosen.update(source='external-pcm', managed_audio=True, external_audio_consent=True)
            self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
            with patch('api_setup.live_trial.run') as runner:
                with self.assertRaises(ValueError): setup.start('owner')
                runner.assert_not_called()
            setup.cancel('owner')
            self.assertEqual(restarted.snapshot()['attempts'], 5)

        def test_developer_plan_pending_observation_and_competing_admission(self):
            from datetime import timedelta
            ledger = api_budget.BudgetLedger(self.root / 'developer-budget')
            ledger.register_plan(self.developer_plan_fixture())
            ledger.reconcile(self.aggregate_fixture(ledger))
            other = api_budget.BudgetLedger(ledger.directory)
            barrier, admitted, rejected = threading.Barrier(2), [], []
            def compete(candidate):
                barrier.wait(timeout=3)
                try:
                    admitted.append(candidate.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420,
                        media='incoming', source='external-pcm', managed_audio=True, incoming_wait=30,
                        incoming_technology='Local', incoming_local_caller=True, incoming_external_consent=True,
                        allow_backend_charges=True))
                except ValueError as error: rejected.append(str(error))
            threads = [threading.Thread(target=compete, args=(candidate,)) for candidate in (ledger, other)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(3); self.assertFalse(thread.is_alive())
            self.assertEqual((len(admitted), len(rejected)), (1, 1))
            with self.assertRaises(ValueError): other.register_plan(self.developer_plan_fixture())
            self.assertEqual(other.snapshot()['pending_attempts'], 1)
            ledger.finish(admitted[0], {'connection_attempts': 1, 'finalization': 'closed', 'usage_seconds': 12,
                'backend_usage': [{'response_id': 'fixture-observed', 'usage': {'input_tokens': 2101}}]})
            # Give the synthetic post-attempt observation a distinct second;
            # equal second stamps intentionally fail closed for developer plans.
            later = api_budget._now() + timedelta(seconds=2)
            at = later.isoformat(timespec='seconds').replace('+00:00', 'Z')
            with patch('api_budget._now', return_value=later):
                aggregate = self.aggregate_fixture(other, amount='2.10', period_end=at, observed_at=at)
                other.reconcile(aggregate)
                self.assertFalse(other.snapshot()['allowed'])
                with self.assertRaises(ValueError): other.register_plan(self.developer_plan_fixture())
                other.register_plan(self.developer_plan_fixture(input_tokens=2200))
                self.assertFalse(other.snapshot()['allowed'])
                other.reconcile(aggregate)
                self.assertEqual(other.snapshot()['actual_total_usd'], 2.10)
                self.assertTrue(other.snapshot()['allowed'])

        def test_public_aggregate_plan_scope_failure_and_recovery(self):
            """Public rejection has no side effects; legacy ledger checks stay private."""
            from datetime import timedelta
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            with app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / 'history')) as server:
                server.setup.budget_ledger = ledger
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))['token']
                        fixture = self.aggregate_fixture(ledger)
                        def files():
                            return {p.name:p.read_bytes() for p in ledger.directory.iterdir() if p.is_file()} if ledger.directory.exists() else {}
                        before = files()
                        ws.send(json.dumps({'action':'reconcile-budget', 'token':token, 'settings':fixture}, ensure_ascii=False))
                        reply = json.loads(ws.recv(timeout=3))
                        self.assertFalse(reply['ok'])
                        self.assertNotIn('actual_total_usd', reply['budget'])
                        self.assertEqual(before, files())
                finally:
                    server.shutdown(); thread.join(3); self.assertFalse(thread.is_alive())
            ledger.reconcile(fixture)
            view = ledger.snapshot()
            self.assertFalse(view['allowed']); self.assertEqual(view['reason'], 'plan_unconfirmed')
            self.assertEqual(view['actual_total_usd'], 2.0)
            ledger.reconcile(self.budget_fixture(ledger))
            fixture = self.aggregate_fixture(ledger)
            ledger.reconcile(fixture)
            self.assertTrue(ledger.snapshot()['allowed'])
            for change in ({'history_included': False}, {'account_confirmed': False}, {'coverage_evidence': ''},
                           {'project': 'unknown'}, {'project': 'mixed'}, {'project': 'all-projects'},
                           {'project': '複数のproject'}, {'project': 'other-project'},
                           {'period_end': '2026-11-11T16:00:00Z'}, {'amount': '0.10'},
                           {'records': ['0' * 32]}, {'plan': {'input_tokens': 1}}):
                with self.subTest(change=change):
                    with self.assertRaises(ValueError): ledger.reconcile({**fixture, **change})
                    self.assertEqual(ledger.snapshot()['reason'], 'reconciliation_unconfirmed')
                    ledger.reconcile(fixture)
                    self.assertTrue(ledger.snapshot()['allowed'])
            with patch('api_budget._now', return_value=api_budget._now() + timedelta(hours=25)):
                self.assertEqual(ledger.snapshot()['reason'], 'stale')
                with self.assertRaises(ValueError): ledger.reconcile(fixture)
            ledger.reconcile(self.aggregate_fixture(ledger))
            with patch('api_budget.os.replace', side_effect=OSError('fixture failure')):
                with self.assertRaises(OSError): ledger.reconcile(self.aggregate_fixture(ledger))
            self.assertEqual(api_budget.BudgetLedger(ledger.directory).snapshot()['reason'], 'reconciliation_unconfirmed')
            ledger.reconcile(self.aggregate_fixture(ledger, amount='36.00'))
            self.assertEqual(ledger.snapshot()['reason'], 'insufficient')
            self.assertFalse(ledger.snapshot()['allowed'])

        def test_aggregate_new_attempt_pending_conflict_and_atomic_admission(self):
            from datetime import timedelta
            # All synthetic attempt timestamps precede the observation; the
            # separate same-second case above tests the ambiguous boundary.
            earlier = (api_budget._now() - timedelta(seconds=10)).isoformat(timespec='seconds').replace('+00:00', 'Z')
            stamp = patch('api_budget._stamp', return_value=earlier)
            stamp.start(); self.addCleanup(stamp.stop)
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            ledger.reconcile(self.budget_fixture(ledger))
            ledger.reconcile(self.aggregate_fixture(ledger))
            other = api_budget.BudgetLedger(ledger.directory)
            barrier, admitted, rejected = threading.Barrier(2), [], []
            def compete(candidate):
                barrier.wait(timeout=3)
                try:
                    admitted.append(candidate.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420))
                except ValueError as error:
                    rejected.append(str(error))
            contenders = [threading.Thread(target=compete, args=(candidate,)) for candidate in (ledger, other)]
            for contender in contenders: contender.start()
            for contender in contenders: contender.join(3); self.assertFalse(contender.is_alive())
            self.assertEqual((len(admitted), len(rejected)), (1, 1))
            first = admitted[0]
            self.assertEqual(other.snapshot()['reason'], 'pending')
            with self.assertRaises(ValueError): other.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420)
            with self.assertRaises(ValueError): other.reconcile(self.aggregate_fixture(other))
            ledger.finish(first, {'connection_attempts': 1, 'finalization': 'closed', 'usage_seconds': 12,
                                  'backend_usage': [{'response_id': 'fixture', 'usage': {'input_tokens': 9}}]})
            self.assertEqual(other.snapshot()['reason'], 'reconciliation_unconfirmed')
            other.reconcile(self.aggregate_fixture(other, amount='2.10'))
            self.assertTrue(other.snapshot()['allowed'])
            self.assertEqual(other.snapshot()['actual_total_usd'], 2.10)  # included observations are not added twice
            second = other.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420)
            other.finish(second, {'connection_attempts': 1, 'finalization': 'unconfirmed', 'usage_seconds': 12,
                                  'backend_usage': [{'response_id': 'bounded-fixture', 'usage': {
                                      'input_tokens': 17, 'output_tokens': 7, 'total_tokens': 24}}]})
            self.assertEqual(ledger.snapshot()['reason'], 'unreflected_unknown')
            stamp.stop()
            later = api_budget._now() + timedelta(seconds=2)
            at = later.isoformat(timespec='seconds').replace('+00:00', 'Z')
            with patch('api_budget._now', return_value=later):
                observation = self.aggregate_fixture(ledger, amount='2.20', period_end=at, observed_at=at)
                ledger.reconcile(observation)
                self.assertEqual(ledger.snapshot()['actual_total_usd'], 2.20)
                self.assertEqual(ledger.snapshot()['reason'], 'termination_unconfirmed')
                self.assertIsNone(ledger.snapshot()['unreflected_reserve_usd'])
                bound = self.unconfirmed_bound_fixture(second, observed_at=at)
                bad = {**bound, 'conditions': {**bound['conditions'], 'source': 'passive'}}
                for invalid_bound in (bad, {**bound, 'live_max_seconds': 1},
                                      {**bound, 'responses_max_input_tokens': 1},
                                      {**bound, 'source_sha256': 'unknown'},
                                      {**bound, 'responses_basis': '不明'}):
                    with self.subTest(bound=invalid_bound):
                        with self.assertRaises(ValueError):
                            ledger.register_plan(self.developer_plan_fixture(price_observed_at=at, unconfirmed_bounds=[invalid_bound]))
                        self.assertFalse(ledger.snapshot()['allowed'])
                plan = self.developer_plan_fixture(price_observed_at=at, unconfirmed_bounds=[bound])
                ledger.register_plan(plan); ledger.reconcile(observation)
                view = ledger.snapshot()
                self.assertTrue(view['allowed'])
                self.assertGreater(view['unreflected_live_usd'], 120 * .05 / 60)
                self.assertGreater(view['unreflected_responses_usd'], 0)
                with patch('api_budget.os.replace', side_effect=OSError('synthetic observation save failure')):
                    with self.assertRaises(OSError): ledger.reconcile(observation)
                failed = api_budget.BudgetLedger(ledger.directory).snapshot()
                self.assertFalse(failed['allowed'])
                self.assertIsNone(failed['unreflected_live_usd'])
                self.assertIsNone(failed['unreflected_responses_usd'])
                ledger.reconcile(observation)
                self.assertTrue(ledger.snapshot()['allowed'])
                with self.assertRaises(ValueError):
                    ledger.register_plan(self.developer_plan_fixture(price_observed_at=at, unconfirmed_bounds=[bad]))
                failed_plan = ledger.snapshot()
                self.assertFalse(failed_plan['allowed'])
                self.assertIsNone(failed_plan['unreflected_live_usd'])
                self.assertIsNone(failed_plan['unreflected_responses_usd'])
                self.assertIsNone(failed_plan['next_live_60s_estimate_usd'])
                ledger.register_plan(plan); ledger.reconcile(observation)
                with patch('api_budget._now', return_value=later + timedelta(hours=25)):
                    self.assertFalse(ledger.snapshot()['allowed'])
                    self.assertEqual(ledger.snapshot()['plan_registration']['status'], 'expired_or_changed')
                unknown_count = api_budget.BudgetLedger(self.root / 'bounded-unknown-connection-count')
                with patch('api_budget._now', return_value=later - timedelta(seconds=10)):
                    unknown_id = unknown_count.begin('gpt-live-1', 'gpt-6-luna')
                    unknown_count.finish(unknown_id, {'finalization': 'unconfirmed', 'usage_seconds': 12,
                                                      'backend_usage': []})
                unknown_bound = self.unconfirmed_bound_fixture(unknown_id, observed_at=at)
                with self.assertRaises(ValueError):
                    unknown_count.register_plan(self.developer_plan_fixture(price_observed_at=at,
                                                                             unconfirmed_bounds=[unknown_bound]))
                self.assertFalse(unknown_count.snapshot()['allowed'])
                # The whole unconfirmed exposure is charged in addition to the
                # observed amount, not hidden inside the fixed dollar margin.
                insufficient = api_budget.BudgetLedger(self.root / 'bounded-insufficient')
                with patch('api_budget._now', return_value=later - timedelta(seconds=10)):
                    trial = insufficient.begin('gpt-live-1', 'gpt-6-luna')
                    insufficient.finish(trial, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                                'usage_seconds': 12, 'backend_usage': []})
                proof = self.unconfirmed_bound_fixture(trial, observed_at=at)
                insufficient.register_plan(self.developer_plan_fixture(price_observed_at=at, unconfirmed_bounds=[proof]))
                insufficient.reconcile(self.aggregate_fixture(insufficient, amount='36.00', period_end=at, observed_at=at))
                self.assertEqual(insufficient.snapshot()['reason'], 'insufficient')
                self.assertFalse(insufficient.snapshot()['allowed'])
                contenders = [api_budget.BudgetLedger(ledger.directory) for _ in range(2)]
                barrier, admitted, rejected = threading.Barrier(2), [], []
                def compete_bounded(candidate):
                    barrier.wait(timeout=3)
                    try:
                        admitted.append(candidate.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420,
                            media='incoming', source='external-pcm', managed_audio=True, incoming_wait=30,
                            incoming_technology='Local', incoming_local_caller=True, incoming_external_consent=True,
                            allow_backend_charges=True))
                    except ValueError as error: rejected.append(str(error))
                threads = [threading.Thread(target=compete_bounded, args=(candidate,)) for candidate in contenders]
                for thread in threads: thread.start()
                for thread in threads: thread.join(3); self.assertFalse(thread.is_alive())
                self.assertEqual((len(admitted), len(rejected)), (1, 1))
                self.assertEqual(ledger.snapshot()['reason'], 'pending')

        def test_partial_usage_bound_refusal_preserves_public_cost_observation(self):
            """Partial usage bounds stay private; public writes never create observations."""
            from datetime import timedelta
            cases = (
                ('input-from-total', 'unconfirmed', {'total_tokens': 900000, 'output_tokens': 1}, 922000, False),
                ('output-from-total', 'unconfirmed', {'total_tokens': 1200, 'input_tokens': 100}, 922000, False),
                ('total-without-split', 'unconfirmed', {'total_tokens': 3125}, 922000, False),
                ('cache-input-floor', 'unconfirmed', {'input_tokens_details': {'cached_tokens': 1100, 'cache_write_tokens': 1100}}, 922000, False),
                ('closed-plan-input-floor', 'closed', {'total_tokens': 900000, 'output_tokens': 1}, 2100, False),
                ('consistent-partial', 'unconfirmed', {'total_tokens': 3000, 'output_tokens': 1000,
                    'input_tokens_details': {'cached_tokens': 900, 'cache_write_tokens': 1000}}, 2100, True))
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            with app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / 'partial-history')) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))['token']
                        for name, finalization, usage, plan_input, accepted in cases:
                            with self.subTest(usage=name):
                                ledger = api_budget.BudgetLedger(self.root / name)
                                server.setup.budget_ledger = ledger
                                with patch('api_budget._now', return_value=api_budget._now() - timedelta(seconds=10)):
                                    ident = ledger.begin('gpt-live-1','gpt-6-luna')
                                    ledger.finish(ident, {'reason':'test-stop','connection_attempts':1,'finalization':finalization,
                                        'usage_seconds':12,'backend_usage':[{'response_id':'fixture-'+name,'usage':usage}]})
                                observed = api_budget._now()
                                at = observed.isoformat(timespec='seconds').replace('+00:00','Z')
                                cost = self.aggregate_fixture(ledger, amount='28.40', period_end=at, observed_at=at)
                                before = (ledger.directory / 'ledger.json').read_bytes()
                                ws.send(json.dumps({'action':'reconcile-budget','token':token,'settings':cost}))
                                self.assertFalse(json.loads(ws.recv(timeout=3))['ok'])
                                self.assertEqual((ledger.directory / 'ledger.json').read_bytes(), before)
                                ledger.reconcile(cost)
                                view = ledger.snapshot()
                                self.assertEqual(view['actual_total_usd'], 28.4)
                                self.assertTrue(view['attempt_observations'][0]['response_records_partial'])
                                references = view['record_references']
                                self.assertEqual(references[0]['finalization'], finalization)
                                extras = ({'unconfirmed_bounds':[self.unconfirmed_bound_fixture(ident, observed_at=at)]}
                                          if finalization == 'unconfirmed' else {})
                                plan = self.developer_plan_fixture(input_tokens=plan_input, price_observed_at=at, **extras)
                                if accepted: ledger.register_plan(plan)
                                else:
                                    with self.assertRaises(ValueError): ledger.register_plan(plan)
                                self.assertEqual(ledger.snapshot()['actual_total_usd'], 28.4)
                                self.assertEqual(ledger.snapshot()['record_references'], references)
                                ledger.reconcile(cost)
                                self.assertEqual(ledger.snapshot()['allowed'], accepted)
                finally:
                    server.shutdown(); thread.join(3); self.assertFalse(thread.is_alive())

        def test_aggregate_stale_plan_legacy_boundary_and_conflicting_usage(self):
            from datetime import timedelta
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            ledger.reconcile(self.budget_fixture(ledger))
            ledger.reconcile(self.aggregate_fixture(ledger))
            future = api_budget._now() + timedelta(hours=25)
            stamp = future.isoformat(timespec='seconds').replace('+00:00', 'Z')
            with patch('api_budget._now', return_value=future):
                ledger.reconcile(self.aggregate_fixture(ledger, period_end=stamp, observed_at=stamp))
                view = ledger.snapshot()
                self.assertEqual(view['reason'], 'plan_unconfirmed')
                self.assertEqual(view['actual_total_usd'], 2.0)
                self.assertIsNone(view['next_responses_estimate_usd'])
                self.assertFalse(view['allowed'])

            legacy = api_budget.BudgetLedger(self.root / 'legacy-private')
            ident = legacy.begin('gpt-live-1', 'gpt-6-luna')
            legacy.finish(ident, {'connection_attempts': 1, 'finalization': 'closed', 'backend_usage': []})
            path = legacy.directory / 'ledger.json'
            raw = json.loads(path.read_text())
            path.write_text(json.dumps({'version': 1, 'attempts': raw['attempts']}))
            with self.assertRaises(ValueError): legacy.reconcile(self.aggregate_fixture(legacy))
            self.assertFalse(legacy.snapshot()['allowed'])  # No invented v1 boundary.
            legacy.reconcile(self.budget_fixture(legacy))
            self.assertTrue(legacy.snapshot()['allowed'])  # Existing v1/v2 API remains available.

            conflict = api_budget.BudgetLedger(self.root / 'conflict-private')
            ident = conflict.begin('gpt-live-1', 'gpt-6-luna')
            conflict.finish(ident, {'connection_attempts': 1, 'finalization': 'closed',
                'backend_usage': [{'response_id': 'same', 'usage': {'input_tokens': 9}},
                                  {'response_id': 'same', 'usage': {'input_tokens': 10}}]})
            self.assertEqual(conflict.snapshot()['observed_responses']['conflicts'], 1)
            with self.assertRaises(ValueError): conflict.reconcile(self.aggregate_fixture(conflict))
            self.assertFalse(conflict.snapshot()['allowed'])

            counts = api_budget.BudgetLedger(self.root / 'count-conflict-private')
            ident = counts.begin('gpt-live-1', 'gpt-6-luna')
            counts.finish(ident, {'connection_attempts': 1, 'finalization': 'closed',
                'backend_usage': [{'response_id': 'one', 'usage': {'input_tokens': 10,
                    'output_tokens': 5, 'total_tokens': 2}}]})
            with self.assertRaises(ValueError): counts.reconcile(self.aggregate_fixture(counts))
            self.assertEqual(counts.snapshot()['reason'], 'reconciliation_unconfirmed')

        def test_public_save_restart_use_delete_and_nonexposure(self):
            fake = "synthetic-key-public-restart"
            seen = []
            captured = io.StringIO()
            handler = logging.StreamHandler(captured)
            logger = logging.getLogger("websockets.server")
            level = logger.level
            logger.setLevel(logging.DEBUG)
            logger.addHandler(handler)
            self.addCleanup(lambda: (logger.removeHandler(handler), logger.setLevel(level), handler.close()))

            def one_server(action):
                port = app.lab.reserve_port(socket.SOCK_STREAM)
                origin = f"http://127.0.0.1:{port}"
                with app.run_server(self.mock_console(), port, setup_connector=lambda **_: None,
                                    setup_key_store=PrivateKeyStore(self.root / "app-private"),
                                    setup_history_store=ReceptionHistory(self.root / "history")) as server:
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        with connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as ws:
                            hello = ws.recv(timeout=3)
                            self.assertNotIn(fake, hello)
                            token = json.loads(hello)["token"]
                            def request(name, value=None):
                                message = {"action": name, "token": token}
                                if value is not None:
                                    message["settings"] = value
                                ws.send(json.dumps(message))
                                raw = ws.recv(timeout=3)
                                self.assertNotIn(fake, raw)
                                return json.loads(raw)
                            action(request, server, json.loads(hello))
                            self.assertNotIn(fake, urlopen(origin + "/status", timeout=3).read().decode())
                    finally:
                        server.shutdown()
                        thread.join(3)
                        self.assertFalse(thread.is_alive())

            def save(request, _server, hello):
                self.assertEqual(hello["key_state"], "not_saved")
                self.assertFalse(request("save-key", {"key": fake, "extra": fake})["ok"])
                self.assertFalse(request("save-key", {"key": ""})["ok"])
                self.assertEqual(request("save-key", {"key": fake})["key_state"], "saved")
            one_server(save)
            self.assertEqual(stat.S_IMODE((self.root / "app-private").stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((self.root / "app-private/api-key").stat().st_mode), 0o600)
            # A fresh OS process loads the same file after the first server has
            # stopped; its output contains only the comparison result.
            child = self.run_child([sys.executable, "-B", "-c",
                "import sys;from private_store import PrivateKeyStore; s=PrivateKeyStore(sys.argv[1]); "
                "print('reused' if s.load() == 'synthetic-key-public-restart' else 'mismatch'); s.close()",
                str(self.root / "app-private")], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=10)
            self.assertEqual((child.returncode, child.stdout.strip(), child.stderr), (0, "reused", ""))
            self.assertNotIn(fake, child.stdout + child.stderr)

            def use(request, server, hello):
                self.assertEqual(hello["key_state"], "saved")
                self.assertTrue(request("prepare", settings(key="", use_saved_key=True))["ok"])
                self.assertEqual(server.setup.prepared[0].max_usage_seconds, 60)
                def runner(args, **kwargs):
                    seen.append((kwargs["stdin"].readline(8193) == fake + "\n", args.model, args.voice))
                    return {"reason": "test-stop", "finalization": "closed", "connection_attempts": 0}
                with patch("api_setup.live_trial.run", side_effect=runner):
                    self.assertTrue(request("start-test")["ok"])
                    server.setup.thread.join(3)
                self.assertEqual(seen, [(True, "chosen-local-model", "chosen-local-voice")])
                self.assertNotIn(fake, json.dumps(server.setup.snapshot()))
                self.assertTrue(request("delete-key")["ok"])
            one_server(use)
            one_server(lambda _request, _server, hello: self.assertEqual(hello["key_state"], "not_saved"))
            logger.debug("debug capture enabled")
            self.assertIn("debug capture enabled", captured.getvalue())
            self.assertNotIn(fake, captured.getvalue())

        def test_private_store_permissions_symlinks_and_failed_replace(self):
            fake, other = "synthetic-key-store", "synthetic-key-other"
            self.store.save(fake)
            competing = PrivateKeyStore(self.root / "app-private")
            self.addCleanup(competing.close)
            with self.assertRaises(OSError): competing.delete()
            self.store.close()
            self.assertEqual(competing.load(), fake)
            competing.close()
            with patch("private_store.os.replace", side_effect=OSError("synthetic-key-store")):
                with self.assertRaises(OSError):
                    self.store.save(other)
            self.assertEqual(self.store.load(), fake)
            self.assertEqual(sorted(p.name for p in self.store.directory.iterdir()), ["api-key"])
            file = self.store.directory / "api-key"
            file.chmod(0o640)
            with self.assertRaises(ValueError): self.store.load()
            with self.assertRaises(ValueError): self.store.save(other)
            with self.assertRaises(ValueError): self.store.delete()
            file.chmod(0o600)
            hardlink = self.store.directory / "hardlink"
            os.link(file, hardlink)
            with self.assertRaises(ValueError): self.store.load()
            hardlink.unlink()
            file.unlink()
            target = self.root / "target"
            target.write_text("untouched")
            file.symlink_to(target)
            for operation in (self.store.exists, self.store.load, lambda: self.store.save(other), self.store.delete):
                with self.assertRaises((OSError, ValueError)): operation()
            self.assertEqual(target.read_text(), "untouched")
            file.unlink()
            alias = self.root / "alias"
            alias.symlink_to(self.store.directory, target_is_directory=True)
            with self.assertRaises((OSError, ValueError)): PrivateKeyStore(alias).save(fake)
            self.store.directory.chmod(0o750)
            with self.assertRaises(ValueError): self.store.save(fake)
            self.store.directory.chmod(0o700)
            with patch("private_store.os.getuid", return_value=os.getuid() + 10000):
                with self.assertRaises(ValueError): self.store.save(fake)

        def test_delete_clears_prepared_and_refuses_during_run(self):
            self.store.save("synthetic-key-prepared")
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store)
            setup.prepare("owner", settings(key="", use_saved_key=True))
            retained = setup.prepared[1]
            setup.delete_key()
            self.assertIsNone(retained.key)
            self.assertIsNone(setup.prepared)
            self.assertFalse(self.store.exists())
            self.store.save("synthetic-key-prepared")
            setup.phase = "running"
            with self.assertRaises(ValueError): setup.delete_key()
            self.assertTrue(self.store.exists())

        def test_budget_unknown_boundary_and_paid_start(self):
            ledger = api_budget.BudgetLedger(self.root / "budget-private")
            budget = ledger.snapshot()
            self.assertEqual(budget['limit_usd'], 30)
            self.assertEqual(budget["attempts"], 5)
            self.assertEqual(budget["live_usage_seconds"], [None, 0, 54, 54, 54])
            self.assertEqual(budget["observed_live_estimate_usd"], .135)
            self.assertIsNone(budget["actual_total_usd"])
            self.assertIsNone(budget["remaining_usd"])
            self.assertIsNone(budget["next_responses_estimate_usd"])
            self.assertFalse(budget["allowed"])
            self.assertFalse(api_budget.decide(None, 0)["allowed"])
            self.assertFalse(api_budget.decide(0, None)["allowed"])
            self.assertFalse(api_budget.decide(float('nan'), .05)["allowed"])
            self.assertTrue(api_budget.decide('28.95', '.05')["allowed"])
            self.assertFalse(api_budget.decide('28.96', '.05')["allowed"])
            self.assertEqual(api_budget.decide('28.96', '.05')["shortfall_usd"], .01)
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            for invalid in (settings(elapsed=421), settings(usage=421), settings(elapsed=True), settings(usage=10**400)):
                with self.assertRaises(ValueError): setup.prepare("owner", invalid)
                self.assertEqual(setup.phase, "idle")
            setup.prepare("owner", settings(elapsed=60, usage=60))
            # The public legacy route requires the external confirmation contract.
            self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
            with patch("api_setup.live_trial.run") as runner:
                with self.assertRaises(ValueError): setup.start("owner")
                runner.assert_not_called()
            self.assertEqual(setup.phase, "prepared")
            setup.cancel("owner")

        def test_budget_reconciliation_scope_stale_boundary_and_recovery(self):
            from datetime import timedelta
            from decimal import Decimal
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            fixture = self.budget_fixture(ledger)
            for change in ({'period_start': '2026-11-11T00:00:00Z'},
                           {'period_end': '2026-11-11T16:00:00Z'},
                           {'history': fixture['history'][:4]}, {'amount': 'NaN'},
                           {'amount': '0.10'},
                           {'price_confirmed': False}, {'account_confirmed': False},
                           {'input_tokens': 0}, {'plan_basis': 'unknown'}):
                with self.subTest(change=change):
                    with self.assertRaises(ValueError): ledger.reconcile({**fixture, **change})
                    self.assertFalse(api_budget.BudgetLedger(ledger.directory).snapshot()['allowed'])
                    ledger.reconcile(fixture)  # A failed submission is recoverable in the same UI.
                    self.assertTrue(ledger.snapshot()['allowed'])
            view = ledger.snapshot()
            self.assertEqual(view['actual_total_usd'], 2.0)
            self.assertGreater(view['unreflected_reserve_usd'], 0)
            self.assertGreater(view['next_responses_estimate_usd'], 0)
            self.assertFalse(view['monetary_cap_guaranteed'])
            live, responses, delayed = api_budget._projection(fixture)
            boundary = Decimal('30') - api_budget.RESERVE - live - responses - delayed
            exact = {**fixture, 'amount': str(boundary)}
            ledger.reconcile(exact)
            self.assertTrue(ledger.snapshot()['allowed'])
            ledger.reconcile({**exact, 'amount': str(boundary + Decimal('.000001'))})
            self.assertFalse(ledger.snapshot()['allowed'])
            self.assertEqual(ledger.snapshot()['reason'], 'insufficient')
            with self.assertRaises(ValueError): ledger.reconcile({**exact, 'organization': 'different-org'})
            self.assertEqual(ledger.snapshot()['reason'], 'reconciliation_unconfirmed')
            ledger.reconcile({**exact, 'amount': str(boundary + Decimal('.000001'))})
            with patch('api_budget._now', return_value=api_budget._now() + timedelta(hours=25)):
                self.assertEqual(ledger.snapshot()['reason'], 'stale')
                self.assertFalse(ledger.snapshot()['allowed'])

        def test_budget_new_attempt_not_covered_and_failed_save_stays_closed(self):
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            fixture = self.budget_fixture(ledger)
            ledger.reconcile(fixture)
            with patch('api_budget.os.replace', side_effect=OSError('private failure')):
                with self.assertRaises(OSError): ledger.reconcile(fixture)
            restarted = api_budget.BudgetLedger(ledger.directory)
            self.assertEqual(restarted.snapshot()['reason'], 'reconciliation_unconfirmed')
            with self.assertRaises(ValueError): restarted.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420)
            restarted.reconcile(fixture)
            ident = restarted.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420)
            self.assertEqual(api_budget.BudgetLedger(ledger.directory).snapshot()['reason'], 'pending')
            with self.assertRaises(ValueError): restarted.reconcile(self.budget_fixture(restarted))
            # A failed reconciliation did not remove the active intent.
            self.assertEqual(restarted.snapshot()['pending_attempts'], 1)
            restarted.finish(ident, {'connection_attempts': 1, 'finalization': 'closed', 'usage_seconds': 12,
                                     'backend_usage': [{'response_id': 'fixture', 'usage': {'input_tokens': 15000}}]})
            self.assertFalse(restarted.snapshot()['allowed'])
            self.assertEqual(restarted.snapshot()['reason'], 'reconciliation_unconfirmed')
            updated = self.budget_fixture(restarted, amount='2.10')
            with self.assertRaises(ValueError): restarted.reconcile(updated)  # 10000 is below observed input.
            updated['input_tokens'] = 15000
            restarted.reconcile(updated)
            self.assertTrue(restarted.snapshot()['allowed'])
            # The prior observed partial usage is not added again to the included official amount.
            self.assertEqual(restarted.snapshot()['actual_total_usd'], 2.1)
            ident = restarted.admit('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420)
            restarted.finish(ident, {'connection_attempts': 1, 'finalization': 'unconfirmed', 'backend_usage': []})
            self.assertEqual(restarted.snapshot()['reason'], 'unreflected_unknown')
            with self.assertRaises(ValueError): restarted.reconcile(self.budget_fixture(restarted, amount='2.20'))
            self.assertFalse(restarted.snapshot()['allowed'])

        def test_public_budget_multibyte_reconciliation_updates_and_blocks_start(self):
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            for _ in range(6):
                ident = ledger.begin('gpt-live-1', 'gpt-6-luna')
                ledger.finish(ident, {'connection_attempts': 1, 'finalization': 'closed',
                                      'usage_seconds': 12, 'backend_usage': []})
            fixture = self.budget_fixture(ledger)
            ledger.reconcile(fixture)
            self.assertTrue(ledger.snapshot()['allowed'])
            # These are normal form values, not padding outside the accepted
            # schema. UTF-8 Japanese evidence grows with the retained attempts.
            fixture['plan_basis'] = ('会話量と過去利用を基にした想定入力です。' * 20)[:300]
            fixture['delay_basis'] = ('終了後の処理と反映遅延に備える想定です。' * 20)[:300]
            for index, entry in enumerate(fixture['history'] + fixture['records']):
                entry['evidence'] = (str(index) + '公式明細の対象日時と金額を照合した架空根拠です。' * 10)[:200]
            fixture['amount'] = '2.01'
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            with app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / "history")) as server:
                server.setup.budget_ledger = ledger
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup', origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))['token']
                        def request(action, value=None):
                            body = {'action': action, 'token': token}
                            if value is not None:
                                body['settings'] = value
                            # Match JSON.stringify rather than ASCII-escaped fixtures.
                            raw = json.dumps(body, ensure_ascii=False, separators=(',', ':'))
                            if action == 'reconcile-budget':
                                self.assertGreater(len(raw.encode('utf-8')), 8192)
                                self.assertLess(len(raw.encode('utf-8')), api_budget.MAX_BYTES)
                            ws.send(raw)
                            return json.loads(ws.recv(timeout=3))
                        before = {p.name: p.read_bytes() for p in ledger.directory.iterdir() if p.is_file()}
                        for value in (fixture, {**fixture, 'price_confirmed': False}, {**fixture, 'amount': '36.00'}):
                            rejected = request('reconcile-budget', value)
                            self.assertFalse(rejected['ok'])
                            self.assertNotIn('actual_total_usd', rejected['budget'])
                        self.assertEqual(before, {p.name: p.read_bytes() for p in ledger.directory.iterdir() if p.is_file()})
                        self.assertTrue(request('prepare', settings(model='gpt-live-1', voice='harema',
                            backend_model='gpt-6-luna', elapsed=60))['ok'])
                        with patch('api_setup.live_trial.run') as runner:
                            self.assertFalse(request('start')['ok'])
                            runner.assert_not_called()
                        self.assertEqual(ledger.snapshot()['attempts'], 11)
                        self.assertTrue(request('cancel')['ok'])
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

        def test_budget_reconciliation_directory_sync_failure_and_version1_upgrade(self):
            directory = self.root / 'budget-private'
            ledger = api_budget.BudgetLedger(directory)
            ident = ledger.begin('gpt-live-1', 'gpt-6-luna')
            ledger.finish(ident, {'connection_attempts': 1, 'finalization': 'closed',
                                  'usage_seconds': 12, 'backend_usage': []})
            path = directory / 'ledger.json'
            raw = json.loads(path.read_text())
            path.write_text(json.dumps({'version': 1, 'attempts': raw['attempts']}))
            before = ledger.snapshot()
            self.assertEqual((before['attempts'], before['live_usage_seconds'][-1]), (6, 12))
            self.assertIsNone(before['record_references'][0]['started'])
            ledger.reconcile(self.budget_fixture(ledger))
            self.assertTrue(ledger.snapshot()['allowed'])
            self.assertEqual(json.loads(path.read_text())['version'], 4)
            fsync, count = os.fsync, [0]
            def fail_after_replace(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    count[0] += 1
                    if count[0] == 2: raise OSError('fixture directory sync failure after replacement')
                return fsync(fd)
            updated = self.budget_fixture(ledger, amount='2.01')
            with patch('api_budget.os.fsync', side_effect=fail_after_replace):
                with self.assertRaises(OSError): ledger.reconcile(updated)
            self.assertEqual(count[0], 2)
            restarted = api_budget.BudgetLedger(directory)
            self.assertFalse(restarted.snapshot()['allowed'])
            self.assertEqual(restarted.snapshot()['reason'], 'reconciliation_unconfirmed')
            restarted.reconcile(updated)
            self.assertTrue(restarted.snapshot()['allowed'])

        def test_paid_plan_applies_to_captured_settings_not_later_mutations(self):
            from datetime import datetime, timezone
            clock = patch('api_budget._now', return_value=datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc))
            clock.start(); self.addCleanup(clock.stop)
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            values = settings(model='gpt-live-1', voice='wrong-voice', backend_model='gpt-6-luna', elapsed=60)
            setup.prepare('owner', values)
            values['voice'] = 'harema'
            self.assertEqual(setup.snapshot()['budget']['reason'], 'external_confirmation_required')
            with patch('api_setup.live_trial.run') as runner:
                with self.assertRaises(ValueError): setup.start('owner')
                runner.assert_not_called()
            self.assertEqual(ledger.snapshot()['attempts'], 5)
            setup.cancel('owner')
            current = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna', elapsed=300, usage=420,
                source='external-pcm', external_audio_consent=True, managed_audio=False, browser_audio=True,
                budget_mode='external-self-confirmation', external_cost_confirmed=True)
            setup.prepare('owner', current)
            current.update(model='changed-after-capture', voice='wrong-voice', elapsed=10)
            self.assertTrue(setup.snapshot()['budget']['allowed'])
            result = {'reason': 'test-stop', 'finalization': 'not-started', 'connection_attempts': 0, 'backend_usage': []}
            with patch('api_setup.live_trial.run', return_value=result) as runner:
                setup.start('owner', nonce=setup.preparation_nonce); setup.thread.join(3)
            self.assertFalse(setup.thread.is_alive())
            self.assertEqual(runner.call_count, 1)
            captured = runner.call_args.args[0]
            self.assertEqual((captured.model, captured.voice, captured.max_elapsed, captured.max_usage_seconds), ('gpt-live-1', 'harema', 300, 420))
            self.assertFalse(ledger.snapshot()['allowed'])

        def test_five_minute_timing_mode_is_captured_with_preparation(self):
            from unittest.mock import Mock
            audio = Mock(phase='prepared')
            audio.usable.return_value = True
            setup = api_setup.TrialSetup(self.mock_console(), connector=Mock(), key_store=self.store, audio=audio, port=8767)
            setup.audio_owner = 'owner'
            values = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                              elapsed=300, usage=420, source='external-pcm', managed_audio=True,
                              external_audio_consent=True)
            setup.prepare('owner', values)
            values.update(elapsed=30, usage=60, source='passive', managed_audio=False)
            self.assertTrue(setup.prepared[0].incoming_conversation_timed)
            console = SimpleNamespace(cancel=threading.Event(), local_caller=object())
            def fake_runner(_args, **hooks):
                hooks['observer']('poll', console)
                return {'reason': 'test-stop', 'finalization': 'not-started', 'connection_attempts': 0}
            with patch('api_setup.live_trial.run', side_effect=fake_runner) as runner:
                setup.start('owner', nonbilling=True)
                setup.thread.join(3)
            args = runner.call_args.args[0]
            self.assertTrue(args.incoming_conversation_timed)
            self.assertEqual((args.max_elapsed, args.max_usage_seconds), (300, 420))
            audio.start_adapter.assert_called_once_with(8767, max_seconds=380)
            other = api_setup.TrialSetup(self.mock_console(), connector=Mock(), key_store=self.store)
            other.prepare('owner', settings(elapsed=30, usage=60))
            self.assertFalse(other.prepared[0].incoming_conversation_timed)
            other.cancel('owner')

        def test_external_pcm_duration_bound_and_captured_adapter_command(self):
            from unittest.mock import Mock
            from external_audio import ExternalAudio
            helper = str(Path(__file__).with_name('external_pcm_bridge.py'))
            common = [sys.executable, '-B', helper, '--port', '8767', '--capture-target', 'caller.monitor',
                      '--playback-target', 'returned', '--max-seconds']
            accepted = self.run_child([*common, '380'], capture_output=True, text=True, timeout=5)
            refused = self.run_child([*common, '421'], capture_output=True, text=True, timeout=5)
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            self.assertEqual(refused.returncode, 2)
            audio = object.__new__(ExternalAudio)
            audio.lock, audio.adapter, audio.usable = threading.RLock(), None, Mock(return_value=True)
            audio.snapshot = Mock(return_value={'devices': {'caller': 'caller', 'return': 'returned'}})
            audio.record, audio._save = {}, Mock()
            with patch('external_audio.subprocess.Popen') as spawn:
                audio.start_adapter(8767, max_seconds=380)
            argv = spawn.call_args.args[0]
            self.assertEqual(argv[argv.index('--max-seconds') + 1], '380')
            self.assertEqual(argv[argv.index('--capture-target') + 1], 'caller.monitor')
            self.assertEqual(argv[argv.index('--playback-target') + 1], 'returned')

        def test_budget_persistent_observations_duplicates_and_incomplete_usage(self):
            directory = self.root / "budget-private"
            ledger = api_budget.BudgetLedger(directory)
            self.assertEqual(ledger.snapshot()["attempts"], 5)
            run = ledger.begin("gpt-live-1", "gpt-6-luna")
            self.assertEqual(api_budget.BudgetLedger(directory).snapshot()["pending_attempts"], 1)
            with self.assertRaisesRegex(ValueError, "unresolved"):
                api_budget.BudgetLedger(directory).begin("gpt-live-1", "gpt-6-luna")
            usage = {"input_tokens": 1000, "output_tokens": 500, "total_tokens": 1500,
                     "input_tokens_details": {"cached_tokens": 100, "cache_write_tokens": 200},
                     "ignored_payload": "synthetic-key-never-record"}
            response = {"response_id": "resp-sensitive-identity", "delegation_id": "not-stored", "usage": usage}
            ledger.finish(run, {"connection_attempts": 1, "finalization": "closed", "usage_seconds": 15,
                                "backend_usage": [response, response]})
            view = api_budget.BudgetLedger(directory).snapshot()
            self.assertEqual(view["attempts"], 6)
            self.assertEqual(view["live_usage_seconds"], [None, 0, 54, 54, 54, 15])
            self.assertEqual(view["observed_live_estimate_usd"], .1475)
            self.assertEqual(view["observed_responses"]["unique"], 1)
            self.assertEqual(view["observed_responses"]["duplicates"], 1)
            self.assertEqual(view["observed_responses"]["standard_reference_usd"], .000346)
            self.assertEqual((view['attempt_observations'][0]['finalization'],
                              view['attempt_observations'][0]['responses_completeness']), ('closed', 'unconfirmed'))
            self.assertIsNone(view["actual_total_usd"])
            self.assertFalse(view["allowed"])
            contents = (directory / "ledger.json").read_text()
            for hidden in ("resp-sensitive-identity", "not-stored", "synthetic-key-never-record"):
                self.assertNotIn(hidden, contents)
                self.assertNotIn(hidden, json.dumps(view))
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((directory / "ledger.json").stat().st_mode), 0o600)
            child = self.run_child([sys.executable, "-B", "-c",
                "import json,sys;from api_budget import BudgetLedger; b=BudgetLedger(sys.argv[1]).snapshot(); "
                "print(json.dumps([b['attempts'],b['live_usage_seconds'][-1],b['observed_responses']['duplicates'],b['allowed']]))",
                str(directory)], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=10)
            self.assertEqual((child.returncode, child.stdout.strip(), child.stderr), (0, '[6, 15.0, 1, false]', ''))

            second = ledger.begin("gpt-live-1", "gpt-6-luna")
            conflict = {"response_id": "resp-sensitive-identity", "usage": {**usage, "output_tokens": 501}}
            partial = {"response_id": "resp-partial", "usage": {"input_tokens": 7}}
            ledger.finish(second, {"connection_attempts": 1, "finalization": "unconfirmed",
                                   "usage_seconds": float('nan'), "backend_usage": [conflict, partial, {}]})
            view = api_budget.BudgetLedger(directory).snapshot()
            self.assertEqual(view["attempts"], 7)
            self.assertIsNone(view["live_usage_seconds"][-1])
            self.assertEqual((view["observed_responses"]["unique"], view["observed_responses"]["duplicates"],
                              view["observed_responses"]["conflicts"], view["observed_responses"]["partial"],
                              view["observed_responses"]["malformed_or_missing_runs"]), (2, 2, 1, 1, 1))
            self.assertEqual(view["observed_responses"]["input_tokens_known"], 1007)
            self.assertIsNone(view["observed_responses"]["standard_reference_usd"])
            self.assertFalse(view["allowed"])
            third = ledger.begin("gpt-live-1", "gpt-6-luna")
            ledger.finish(third, {"connection_attempts": 1, "finalization": "closed",
                                  "usage_seconds": "12", "backend_usage": []})
            self.assertIsNone(api_budget.BudgetLedger(directory).snapshot()["live_usage_seconds"][-1])

        def test_budget_paid_runner_intent_concurrency_and_failed_write(self):
            from datetime import datetime, timezone
            clock = patch('api_budget._now', return_value=datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc))
            clock.start(); self.addCleanup(clock.stop)
            directory = self.root / "budget-private"
            ledger1 = api_budget.BudgetLedger(directory)
            ledger2 = api_budget.BudgetLedger(directory)
            first = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger1)
            second = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger2)
            entered, release = threading.Event(), threading.Event()
            seen = []
            def runner(args, **kwargs):
                seen.append((args.model, args.voice, kwargs["stdin"].readline(8193) == "synthetic-key\n"))
                entered.set()
                self.assertTrue(release.wait(3))
                return {"reason": "test-stop", "connection_attempts": 1, "finalization": "closed",
                        "usage_seconds": 12, "backend_usage": [{"response_id": "response-fixture",
                            "usage": {"input_tokens": 9, "output_tokens": 3}}]}
            first_settings = settings(model="gpt-live-1", voice="harema", backend_model="gpt-6-luna", elapsed=300, usage=420,
                                      source='external-pcm', external_audio_consent=True, managed_audio=False, browser_audio=True,
                                      budget_mode='external-self-confirmation', external_cost_confirmed=True)
            second_settings = dict(first_settings)
            first.prepare("first", first_settings)
            first_settings.update(model="different-after-preparation", backend_model="different-backend")
            second.prepare("second", second_settings)
            # The synthetic runner proves the externally confirmed admission; no real connector runs.
            try:
                with patch("api_setup.live_trial.run", side_effect=runner):
                    first.start("first", nonce=first.preparation_nonce)
                    self.assertTrue(entered.wait(3))
                    with self.assertRaisesRegex(ValueError, "budget is unresolved"):
                        second.start("second", nonce=second.preparation_nonce)
                    self.assertEqual(len(seen), 1)
            finally:
                release.set()
                if first.thread: first.thread.join(3)
            self.assertFalse(first.thread.is_alive())
            self.assertEqual(seen, [("gpt-live-1", "harema", True)])
            self.assertTrue(first.result["budget_recorded"])
            view = ledger2.snapshot()
            self.assertEqual((view["attempts"], view["live_usage_seconds"][-1],
                              view["observed_responses"]["partial"]), (6, 12, 1))
            self.assertEqual((view['attempt_observations'][0]['model'], view['attempt_observations'][0]['backend']),
                             ('gpt-live-1', 'gpt-6-luna'))
            self.assertFalse(view["allowed"])
            self.assertNotIn("synthetic-key", (directory / "ledger.json").read_text())
            second.cancel("second")

            third = ledger1.begin("gpt-live-1", "gpt-6-luna")
            with patch("api_budget.os.replace", side_effect=OSError("secret diagnostic")):
                with self.assertRaises(OSError):
                    ledger1.finish(third, {"usage_seconds": 60})
            self.assertEqual(api_budget.BudgetLedger(directory).snapshot()["pending_attempts"], 1)
            with self.assertRaises(ValueError): ledger2.begin("gpt-live-1", "gpt-6-luna")
            self.assertEqual(sorted(p.name for p in directory.iterdir()), ["active", "external-self-confirmation-v1", "ledger.json", "ledger.lock"])

        def test_budget_directory_sync_failure_after_replace_remains_pending(self):
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            run = ledger.begin('gpt-live-1', 'gpt-6-luna')
            original_fsync = os.fsync
            def fail_directory(fd):
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    raise OSError('synthetic directory sync failure')
                return original_fsync(fd)
            with patch('api_budget.os.fsync', side_effect=fail_directory):
                with self.assertRaises(OSError):
                    ledger.finish(run, {'connection_attempts': 1, 'finalization': 'closed',
                                        'usage_seconds': 12, 'backend_usage': []})
            restarted = api_budget.BudgetLedger(ledger.directory)
            view = restarted.snapshot()
            self.assertEqual((view['ledger_status'], view['pending_attempts']), ('pending', 1))
            self.assertTrue(view['attempt_observations'][0]['journal_incomplete'])
            self.assertFalse(view['allowed'])
            with self.assertRaises(ValueError): restarted.begin('gpt-live-1', 'gpt-6-luna')

        def test_budget_corrupt_or_unsafe_ledger_is_unavailable(self):
            directory = self.root / "budget-private"
            ledger = api_budget.BudgetLedger(directory)
            ledger.begin("gpt-live-1", "gpt-6-luna")
            path = directory / "ledger.json"
            path.write_text('{"version":1,"attempts":')
            self.assertEqual(ledger.snapshot()["ledger_status"], "unavailable")
            self.assertIsNone(ledger.snapshot()["attempts"])
            self.assertIsNone(ledger.snapshot()["observed_responses"])
            self.assertFalse(ledger.snapshot()["allowed"])
            with self.assertRaises(ValueError): ledger.begin("gpt-live-1", "gpt-6-luna")
            target = self.root / "untouched"
            target.write_text("untouched")
            path.unlink()
            path.symlink_to(target)
            self.assertEqual(ledger.snapshot()["ledger_status"], "unavailable")
            with self.assertRaises((ValueError, OSError)): ledger.begin("gpt-live-1", "gpt-6-luna")
            self.assertEqual(target.read_text(), "untouched")

        def test_paid_runner_record_failure_keeps_pending_and_hides_exception(self):
            from datetime import datetime, timezone
            clock = patch('api_budget._now', return_value=datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc))
            clock.start(); self.addCleanup(clock.stop)
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
            setup.prepare('owner', settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna', elapsed=300, usage=420,
                source='external-pcm', external_audio_consent=True, managed_audio=False, browser_audio=True,
                budget_mode='external-self-confirmation', external_cost_confirmed=True))
            key_input = setup.prepared[1]
            result = {'reason': 'test-stop', 'finalization': 'closed', 'connection_attempts': 1,
                      'usage_seconds': 10, 'backend_usage': []}
            with patch.object(ledger, 'finish', side_effect=OSError('synthetic-key')), \
                 patch('api_setup.live_trial.run', return_value=result):
                setup.start('owner', nonce=setup.preparation_nonce)
                setup.thread.join(3)
            self.assertFalse(setup.thread.is_alive())
            self.assertIsNone(key_input.key)
            self.assertFalse(setup.result['budget_recorded'])
            self.assertNotIn('synthetic-key', json.dumps(setup.snapshot()))
            self.assertEqual(ledger.snapshot()['pending_attempts'], 1)
            with self.assertRaises(ValueError): ledger.begin('gpt-live-1', 'gpt-6-luna')

        def test_public_budget_snapshot_and_firefox_failure_display(self):
            from datetime import datetime, timedelta, timezone
            from check_browser import Driver
            from check_foolproof_ui import require_firefox_fixture
            require_firefox_fixture()
            driver_binary = Path('/snap/firefox/current/usr/lib/firefox/geckodriver')
            firefox_binary = Path('/snap/firefox/current/usr/lib/firefox/firefox')
            self.assertTrue(driver_binary.is_file() and firefox_binary.is_file(), "installed Firefox is required")
            for name in ("profiles", "tmp", "cache", "config", "data"):
                (self.root / name).mkdir()
            env = {**os.environ, "MOZ_HEADLESS": "1", "TMPDIR": str(self.root / "tmp"),
                   "XDG_CACHE_HOME": str(self.root / "cache"), "XDG_CONFIG_HOME": str(self.root / "config"),
                   "XDG_DATA_HOME": str(self.root / "data")}
            driver_port = app.lab.reserve_port(socket.SOCK_STREAM)
            driver = Driver(driver_port)
            ledger = api_budget.BudgetLedger(self.root / "budget-private")
            run = ledger.begin("gpt-live-1", "gpt-6-luna")
            ledger.finish(run, {"connection_attempts": 1, "finalization": "closed", "usage_seconds": 12,
                                "backend_usage": [{"response_id": "fixture-response", "usage": {"input_tokens": 9}}]})
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            origin = f"http://127.0.0.1:{port}"
            with (self.root / "webdriver.log").open("w") as log:
                process = subprocess.Popen([str(driver_binary), "--port", str(driver_port), "--profile-root",
                    str(self.root / "profiles"), "--log", "warn"], stdout=log, stderr=subprocess.STDOUT,
                    env=env, start_new_session=True)
                try:
                    def ready():
                        try: return driver.request('/status')['ready']
                        except OSError: return False
                    app.lab.wait_for(ready, 10, "geckodriver startup timed out")
                    capability = driver.request('/session', {"capabilities": {"alwaysMatch": {"browserName": "firefox",
                        "moz:firefoxOptions": {"binary": str(firefox_binary), "args": ["-headless"]}}}})
                    driver.session = capability['sessionId']
                    with patch('api_budget._now', return_value=datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc)), \
                         app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                        setup_history_store=ReceptionHistory(self.root / "history")) as server:
                        server.setup.budget_ledger = ledger
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start()
                        try:
                            with connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as ws:
                                hello = json.loads(ws.recv(timeout=3))
                                self.assertNotIn('attempts', hello['budget'])
                                self.assertNotIn('observed_responses', hello['budget'])
                                self.assertEqual(hello['budget']['reason'], 'external_confirmation')
                                ws.send(json.dumps({"token": hello['token'], "action": "prepare", "settings": settings()}))
                                self.assertTrue(json.loads(ws.recv(timeout=3))['ok'])
                                driver.call('/url', {"url": origin + '/'})
                                app.lab.wait_for(lambda: '開始できません' in driver.text('#api-start-reason'), 8, "start refusal not rendered")
                                self.assertTrue(driver.js("return !document.querySelector('#api-budget,#budget-panel,[id^=budget-]')"))
                                self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                                # Risk data remain in the backend but are not rendered in the user UI.
                                risk_ledger = api_budget.BudgetLedger(self.root / 'browser-historical-risk')
                                with patch('api_budget._now', return_value=api_budget._now() - timedelta(seconds=20)):
                                    old = risk_ledger.begin('gpt-live-1', 'gpt-6-luna')
                                    risk_ledger.finish(old, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                                             'usage_seconds': 12, 'backend_usage': []})
                                at = api_budget._stamp()
                                observation = self.aggregate_fixture(risk_ledger, period_end=at, observed_at=at)
                                plan = self.developer_plan_fixture(input_tokens=922000, calls=10, delay_seconds='60', delay_calls=1,
                                    price_observed_at=at, historical_risk=self.historical_risk_fixture(observation))
                                risk_ledger.register_plan(plan); risk_ledger.reconcile(observation)
                                server.setup.budget_ledger = risk_ledger
                                self.assertTrue(risk_ledger.snapshot()['allowed'])
                                self.assertNotIn('過去の仮定付き引当', driver.js('return document.body.innerText'))
                                server.setup.budget_ledger = ledger
                                ledger.begin('gpt-live-1', 'gpt-6-luna')
                                self.assertEqual(ledger.external_snapshot()['reason'], 'pending')
                                self.assertEqual(server.setup.snapshot()['budget']['reason'], 'external_confirmation_required')
                                self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                                (ledger.directory / 'ledger.json').write_text('{broken')
                                self.assertEqual(ledger.external_snapshot()['reason'], 'unavailable')
                                self.assertNotIn('ledger_status', server.setup.snapshot()['budget'])
                                self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                                # Missing inherited history remains a distinct backend refusal.
                                with patch.dict(os.environ, {'DENWAMATE_REQUIRE_PRIOR_BUDGET': '1'}), \
                                        patch.object(api_budget, 'DEFAULT_DIRECTORY', self.root / 'missing-prior-budget'):
                                    server.setup.budget_ledger = api_budget.BudgetLedger()
                                self.assertEqual(server.setup.snapshot()['budget']['reason'], 'external_confirmation_required')
                                self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                                view = server.setup.budget_ledger.snapshot()
                                self.assertEqual((view['reason'], view['attempts'], view['actual_total_usd']),
                                                 ('prior_history_required', None, None))
                                self.assertNotIn('synthetic-key', driver.js('return document.body.innerText'))
                        finally:
                            server.shutdown()
                            thread.join(3)
                            self.assertFalse(thread.is_alive())
                finally:
                    if driver.session:
                        try: driver.call('', method='DELETE')
                        except Exception: pass
                    self.stop_firefox(process)

        def test_budget_form_real_firefox_pc_narrow_and_public_start(self):
            import base64
            import plan_browser_trial
            from datetime import datetime, timezone
            from check_browser import Driver
            from check_foolproof_ui import save_capture_exclusive
            from check_foolproof_ui import require_firefox_fixture
            require_firefox_fixture()
            driver_binary = Path('/snap/firefox/current/usr/lib/firefox/geckodriver')
            firefox_binary = Path('/snap/firefox/current/usr/lib/firefox/firefox')
            self.assertTrue(driver_binary.is_file() and firefox_binary.is_file(), 'installed Firefox is required')
            for name in ('profiles', 'tmp', 'cache', 'config', 'data'): (self.root / name).mkdir()
            env = {**os.environ, 'MOZ_HEADLESS': '1', 'TMPDIR': str(self.root / 'tmp'),
                   'XDG_CACHE_HOME': str(self.root / 'cache'), 'XDG_CONFIG_HOME': str(self.root / 'config'),
                   'XDG_DATA_HOME': str(self.root / 'data')}
            driver_port, port = app.lab.reserve_port(socket.SOCK_STREAM), app.lab.reserve_port(socket.SOCK_STREAM)
            driver = Driver(driver_port)
            ledger = api_budget.BudgetLedger(self.root / 'budget-private')
            seen = []
            def runner(args, **kwargs):
                seen.append((args.model, args.voice, args.backend_model, kwargs['stdin'].readline(8193)))
                return {'reason': 'test-stop', 'finalization': 'not-started', 'connection_attempts': 0,
                        'usage_seconds': None, 'backend_usage': []}
            with (self.root / 'webdriver.log').open('w') as log:
                process = subprocess.Popen([str(driver_binary), '--port', str(driver_port), '--profile-root',
                    str(self.root / 'profiles'), '--log', 'warn'], stdout=log, stderr=subprocess.STDOUT,
                    env=env, start_new_session=True)
                try:
                    def ready():
                        try: return driver.request('/status')['ready']
                        except OSError: return False
                    app.lab.wait_for(ready, 10, 'geckodriver startup timed out')
                    cap = driver.request('/session', {'capabilities': {'alwaysMatch': {'browserName': 'firefox',
                        'webSocketUrl': True, 'moz:firefoxOptions': {'binary': str(firefox_binary), 'args': ['-headless']}}}})
                    driver.session, driver.bidi_url = cap['sessionId'], cap['capabilities']['webSocketUrl']
                    with app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                        setup_history_store=ReceptionHistory(self.root / "history")) as server, \
                         patch('api_budget._now', return_value=datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc)), \
                         patch('api_setup.live_trial.run', side_effect=runner):
                        server.setup.budget_ledger = ledger
                        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                        try:
                            driver.viewport(1360, 1000)
                            driver.call('/url', {'url': f'http://127.0.0.1:{port}/'})
                            driver.click('#nav-settings')
                            from check_foolproof_ui import fixture_development_controls
                            fixture_development_controls(driver)
                            if not driver.js("return document.querySelector('#api-panel').open"): driver.click('#api-panel summary')
                            driver.js("const e=document.querySelector('#api-mode');e.value='live';e.dispatchEvent(new Event('change'));return true")
                            app.lab.wait_for(lambda: driver.js("return document.querySelector('#api-start').disabled"), 8, 'start refusal unavailable')
                            self.assertTrue(driver.js("return !document.querySelector('#api-budget,#budget-panel,[id^=budget-]')"))
                            # Routine checks must not overwrite retained evidence.
                            # A caller may explicitly select a capture directory.
                            capture_dir = os.environ.get('DENWAMATE_BUDGET_CAPTURE_DIR')
                            archive = (Path(capture_dir) if capture_dir and
                                       os.environ.get('DENWAMATE_TRANSIENT_CAPTURES') != '1' else
                                       self.root / 'budget-captures')
                            archive.mkdir(parents=True, exist_ok=True)
                            def capture(first, second):
                                for width, filename in ((1360, first), (390, second)):
                                    driver.viewport(width, 1000)
                                    self.assertTrue(driver.js('return document.documentElement.scrollWidth <= innerWidth'))
                                    driver.js("document.querySelector('#api-panel').scrollIntoView();return true")
                                    save_capture_exclusive(archive / filename, base64.b64decode(driver.call('/screenshot')))
                                driver.viewport(1360, 1000)
                            capture('budget-first-desktop.png', 'budget-first-390.png')
                            self.assertFalse(ledger.snapshot()['allowed'])
                            self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                            capture('budget-no-plan-desktop.png', 'budget-no-plan-390.png')

                            # Legacy CLI submission cannot stand in for self-confirmation.
                            plan = self.developer_plan_fixture()
                            plan.pop('conditions')
                            observation = self.aggregate_fixture(ledger)
                            with self.assertRaises(ValueError): plan_browser_trial.submit(port, plan, observation)
                            capture('budget-form-desktop.png', 'budget-form-390.png')
                            driver.click('#api-technical summary')
                            driver.js("const e=document.querySelector('#api-source');e.value='browser-pcm';e.dispatchEvent(new Event('change'));return true")
                            if not driver.js("return document.querySelector('#customer-key-edit').open"): driver.click('#customer-key-edit summary')
                            driver.fill('#api-key', 'synthetic-key')
                            for ident in ('api-spec', 'api-live-consent', 'api-backend-consent', 'api-external-consent',
                                          'api-external-cost-confirmed'): driver.click('#' + ident)
                            app.lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 8, 'configuration unavailable')
                            driver.click('#api-check')
                            app.lab.wait_for(lambda: server.setup.phase == 'prepared', 8, 'configuration prepare failed')
                            app.lab.wait_for(lambda: not driver.js("return document.querySelector('#api-start').disabled"), 8, 'eligible public start disabled')
                            capture('budget-plan-desktop.png', 'budget-plan-390.png')
                            driver.click('#api-start')
                            app.lab.wait_for(lambda: server.setup.phase == 'finished', 8, 'synthetic public runner did not finish')
                            self.assertEqual(seen, [('gpt-live-1.1', 'harema', 'gpt-6-luna', 'synthetic-key\n')])
                            self.assertFalse(ledger.snapshot()['allowed'])
                            self.assertNotIn('synthetic-key', driver.js('return document.body.innerText'))
                            self.assertTrue(driver.js("return document.querySelector('#api-start').disabled"))
                        finally:
                            server.shutdown(); thread.join(3); self.assertFalse(thread.is_alive())
                finally:
                    if driver.bidi: driver.bidi.close()
                    if driver.session:
                        try: driver.call('', method='DELETE')
                        except Exception: pass
                    self.stop_firefox(process)

        def test_beginner_private_choice_and_controls_in_firefox(self):
            """Real DOM and public setup, with an isolated nonbilling runner."""
            from datetime import datetime, timezone
            from check_foolproof_ui import fixture, open_pc_call_confirmation
            now = datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc)
            (app.lab.PRIVATE / 'runs').mkdir(mode=0o700, parents=True, exist_ok=True)
            entered, release, seen = threading.Event(), threading.Event(), []
            def runner(args, **_hooks):
                seen.append((args.incoming_private_proxy, args.model, args.voice, args.backend_model,
                             args.incoming_browser_audio, args.max_elapsed, args.max_usage_seconds))
                entered.set()
                if not release.wait(10):
                    raise RuntimeError('fixture did not release')
                return {'reason': 'test-stop', 'finalization': 'not-started',
                        'connection_attempts': 0, 'usage_seconds': None, 'backend_usage': []}
            with patch('api_budget._now', return_value=now), patch('api_setup.live_trial.run', side_effect=runner):
                with fixture(setup_connector=lambda **_: None) as (_console, server, driver):
                    try:
                        server.setup.key_store.save('synthetic-key')
                        # WebDriver scripts use a sandbox; install the synthetic
                        # clock and observations in the page's own realm.
                        fixture_setup = driver.js("""
                            const script = document.createElement('script');
                            script.textContent = `try {
                              Date.now = () => Date.parse('2026-11-15T03:00:00Z');
                              window.fixtureActions = [];
                              const sendSetup = setupSocket.send.bind(setupSocket);
                              setupSocket.send = data => { window.fixtureActions.push(JSON.parse(data).action); sendSetup(data); };
                              window.fixtureMicRequests = 0;
                              Object.defineProperty(navigator, 'mediaDevices', {configurable:true, value:{
                                getUserMedia: async () => { window.fixtureMicRequests++; throw new Error('fixture'); }
                              }});
                              window.fixtureProject = available => {
                                browserCallerSelected=true;
                                callerBinding={call_record_id:'fixture-call',connection_generation:7};
                                callerStream={getTracks:()=>[{readyState:'live',stop(){}}]};
                                render({...lastStatus, entrypoint:'incoming', incoming_mode:'live',
                                  connector_kind:'injected-test', state:'mock-ai',
                                  binding:{call_record_id:'fixture-call',connection_generation:7,owner:'ai'},
                                  external_caller:{available:false,ready:true,counts:{}},
                                  private_proxy:{available,revision:available ? 0 : null,state:available ? 'idle' : 'unavailable',uncertain:false},
                                  reception_mode:'responses'});
                              };
                              renderJourney(); window.fixtureSetupResult = 'ok';
                            } catch (error) { window.fixtureSetupResult = error.name + ': ' + error.message; }`;
                            document.head.append(script); script.remove(); return window.fixtureSetupResult;
                        """)
                        self.assertEqual(fixture_setup, 'ok')
                        app.lab.wait_for(lambda: '保存済み' in driver.text('#beginner-key') and
                                         not driver.js("return document.querySelector('#beginner-start').disabled"),
                                         5, 'saved-key beginner screen unavailable')
                        driver.js("document.querySelector('#api-private-proxy').checked=true;return true")
                        open_pc_call_confirmation(driver)
                        self.assertFalse(driver.js("return document.querySelector('#beginner-terms').checked"))
                        self.assertFalse(driver.js("return document.querySelector('#beginner-cost').checked"))
                        self.assertTrue(driver.js("return document.querySelector('#beginner-confirm-start').disabled"))
                        self.assertFalse(driver.js("return fixtureActions.some(x => x !== 'status')"))
                        driver.click('#beginner-terms')
                        self.assertTrue(driver.js("return document.querySelector('#beginner-confirm-start').disabled"))
                        self.assertEqual(seen, [])
                        driver.click('#beginner-cost')
                        driver.click('#beginner-confirm-start')
                        self.assertTrue(entered.wait(5), {
                            'phase': server.setup.snapshot().get('phase'),
                            'journey': driver.js("return document.querySelector('#journey-next').textContent"),
                            'api': driver.js("return document.querySelector('#api-start-reason').textContent"),
                            'actions': driver.js('return fixtureActions')})
                        self.assertEqual(seen, [(False, 'gpt-live-1.1', 'harema', 'gpt-6-luna', True, 300.0, 420.0)])
                        self.assertEqual(driver.js('return fixtureMicRequests'), 0)
                        self.assertEqual(driver.js("return document.querySelector('#api-key').value"), '')
                        unavailable = driver.js("""
                            document.querySelector('#api-private-proxy').checked=true;
                            fixtureProject(false);
                            return {disabled:document.querySelector('#private-proxy-input').disabled,
                              next:document.querySelector('#journey-next').textContent};
                        """)
                        self.assertTrue(unavailable['disabled'])
                        self.assertIn('相手役が用件を話せます', unavailable['next'])
                        self.assertNotIn('AIに指示できます', unavailable['next'])
                        for width in (1360, 390):
                            driver.viewport(width, 1000)
                            projection = driver.js("""
                                document.querySelector('#api-private-proxy').checked=false;
                                fixtureProject(true);
                                const p=document.querySelector('#private-proxy');
                                return {callPanel: !!p.closest('#call-panel'), settings: !!p.closest('#api-panel'),
                                  view:document.body.dataset.view,
                                  shown:p.getClientRects().length > 0, enabled:!document.querySelector('#private-proxy-input').disabled,
                                  fits:document.documentElement.scrollWidth <= innerWidth,
                                  next:document.querySelector('#journey-next').textContent};
                            """)
                            self.assertIn('必要に応じてAIに指示できます', projection.pop('next'))
                            self.assertEqual(projection, {'callPanel': True, 'settings': False, 'view': 'reception', 'shown': True,
                                                          'enabled': True, 'fits': True})
                    finally:
                        release.set()
                        if server.setup.thread:
                            server.setup.thread.join(5)
                            self.assertFalse(server.setup.thread.is_alive())

        def test_browser_caller_mode_survives_reload_and_does_not_leak(self):
            """Public setup projects the captured audio mode, never a later form or prior call."""
            entered, release, observed = threading.Event(), threading.Event(), []

            def runner(args, **_hooks):
                observed.append(args.incoming_browser_audio)
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('fixture runner was not released')
                return {'reason': 'test-stop', 'finalization': 'not-started',
                        'connection_attempts': 0, 'usage_seconds': None, 'backend_usage': []}

            port = app.lab.reserve_port(socket.SOCK_STREAM)
            origin = f'http://127.0.0.1:{port}'
            with patch('api_setup.live_trial.run', side_effect=runner), \
                 app.run_server(self.mock_console(), port, setup_connector=lambda **_: None,
                                setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / 'browser-mode-history')) as server:
                server.setup.budget_ledger = api_budget.BudgetLedger(self.root / 'browser-mode-budget')
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup', origin=origin, proxy=None) as ws:
                        hello = json.loads(ws.recv(timeout=3))
                        token = hello['token']
                        self.assertFalse(hello['browser_audio_selected'])

                        def request(action, **values):
                            ws.send(json.dumps({'action': action, 'token': token, **values}))
                            return json.loads(ws.recv(timeout=3))

                        for selected in (True, False):
                            entered.clear()
                            release.clear()
                            values = settings(source='external-pcm', external_audio_consent=True,
                                              managed_audio=False, browser_audio=selected)
                            prepared = request('prepare', settings=values)
                            self.assertTrue(prepared['ok'])
                            self.assertIs(prepared['browser_audio_selected'], selected)
                            values['browser_audio'] = not selected
                            self.assertIs(server.setup.prepared[0].incoming_browser_audio, selected)
                            started = request('start-test')
                            self.assertTrue(started['ok'])
                            self.assertTrue(entered.wait(3))
                            self.assertIs(started['browser_audio_selected'], selected)
                            # A second page opens while the runner is still active.
                            with connect(f'ws://127.0.0.1:{port}/setup', origin=origin, proxy=None) as reloaded:
                                reloaded_hello = json.loads(reloaded.recv(timeout=3))
                                self.assertIs(reloaded_hello['browser_audio_selected'], selected)
                            self.assertIs(request('status')['browser_audio_selected'], selected)
                            release.set()
                            server.setup.thread.join(5)
                            self.assertFalse(server.setup.thread.is_alive())
                            self.assertFalse(request('status')['browser_audio_selected'])
                            self.assertTrue(request('reset')['ok'])
                            self.assertFalse(request('status')['browser_audio_selected'])
                        self.assertEqual(observed, [True, False])
                finally:
                    release.set()
                    if server.setup.thread is not None:
                        server.setup.thread.join(5)
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

        def test_external_browser_private_choice_survives_public_prepare_and_start(self):
            """The browser selection binds the actual run, not a later form edit."""
            from datetime import datetime, timezone
            now = datetime(2026, 11, 15, 3, 49, tzinfo=timezone.utc)
            for selected in (True, False):
                with self.subTest(private_proxy=selected):
                    ledger = api_budget.BudgetLedger(self.root / ('choice-private' if selected else 'choice-ordinary'))
                    observed = []
                    def runner(args, **hooks):
                        capability = hooks.get('private_budget')
                        observed.append((args.incoming_private_proxy, capability is not None))
                        if capability is not None:
                            # Persist an unresolved synthetic reservation to verify
                            # this is the real per-call capability, not a UI label.
                            capability.reserve()
                        return {'reason': 'test-stop', 'finalization': 'not-started',
                                'connection_attempts': 0, 'usage_seconds': None, 'backend_usage': []}
                    port = app.lab.reserve_port(socket.SOCK_STREAM)
                    origin = f'http://127.0.0.1:{port}'
                    with patch('api_budget._now', return_value=now), \
                         patch('api_setup.live_trial.run', side_effect=runner), \
                         app.run_server(self.mock_console(), port, setup_key_store=self.store,
                             setup_history_store=ReceptionHistory(self.root / ('history-private' if selected else 'history-ordinary'))) as server:
                        server.setup.budget_ledger = ledger
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start()
                        try:
                            with connect(f'ws://127.0.0.1:{port}/setup', origin=origin, proxy=None) as ws:
                                token = json.loads(ws.recv(timeout=3))['token']
                                def request(action, **values):
                                    ws.send(json.dumps({'action': action, 'token': token, **values}))
                                    raw = ws.recv(timeout=3)
                                    self.assertNotIn('synthetic-key', raw)
                                    return json.loads(raw)
                                values = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                                    elapsed=300, usage=420, source='external-pcm', external_audio_consent=True,
                                    managed_audio=False, browser_audio=True, budget_mode='external-self-confirmation',
                                    external_cost_confirmed=True, private_proxy=selected)
                                prepared = request('prepare', settings=values)
                                self.assertTrue(prepared['ok'])
                                self.assertEqual(prepared['private_proxy_selected'], selected)
                                self.assertTrue(prepared['budget']['allowed'])
                                values['private_proxy'] = not selected
                                self.assertEqual(server.setup.prepared[0].incoming_private_proxy, selected)
                                self.assertFalse(request('start')['ok'])
                                self.assertEqual(observed, [])
                                started = request('start', nonce=prepared['preparation_nonce'])
                                self.assertTrue(started['ok'])
                                server.setup.thread.join(5)
                                self.assertFalse(server.setup.thread.is_alive())
                                self.assertEqual(observed, [(selected, selected)])
                                self.assertTrue(server.setup.result['budget_recorded'])
                                data = json.loads((ledger.directory / 'ledger.json').read_text())
                                journals = data.get('private_journals', {})
                                self.assertEqual(bool(journals), selected)
                                if selected:
                                    journal = next(iter(journals.values()))
                                    self.assertTrue(journal['sealed'])
                                    self.assertEqual(len(journal['attempts']), 1)
                                    self.assertFalse(journal['attempts'][0]['settled'])
                                self.assertNotIn('synthetic-key', json.dumps(data))
                        finally:
                            server.shutdown()
                            thread.join(3)
                            self.assertFalse(thread.is_alive())

        def test_external_self_confirmation_public_wsl_missing_prior(self):
            """Public WSL prior-history mode must not require an imported cost file for this route."""
            from datetime import datetime, timezone
            clock = patch('api_budget._now', return_value=datetime(2026, 11, 16, 14, 0, tzinfo=timezone.utc))
            clock.start()
            self.addCleanup(clock.stop)
            directory = self.root / 'public-wsl-external-budget'
            observed = []

            def runner(args, **hooks):
                capability = hooks.get('private_budget')
                observed.append((args.incoming_private_proxy, capability is not None))
                if capability is not None:
                    capability.reserve()
                return {'reason': 'test-stop', 'finalization': 'not-started',
                        'connection_attempts': 0, 'usage_seconds': None, 'backend_usage': []}

            port = app.lab.reserve_port(socket.SOCK_STREAM)
            with patch.dict(os.environ, {'DENWAMATE_REQUIRE_PRIOR_BUDGET': '1'}), \
                 patch.object(api_budget, 'DEFAULT_DIRECTORY', directory), \
                 patch('api_setup.live_trial.run', side_effect=runner), \
                 app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / 'public-wsl-history')) as server:
                ledger = server.setup.budget_ledger
                self.assertTrue(ledger.require_prior)
                self.assertEqual(ledger.snapshot()['reason'], 'prior_history_required')
                self.assertEqual(ledger.external_snapshot()['reason'], 'external_confirmation')
                self.assertFalse(directory.exists())  # Opening/status alone creates no journal.
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup',
                                 origin=f'http://127.0.0.1:{port}', proxy=None) as ws:
                        hello = json.loads(ws.recv(timeout=3))
                        token = hello['token']
                        self.assertEqual(hello['budget']['reason'], 'external_confirmation')
                        values = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                                          elapsed=300, usage=420, source='external-pcm',
                                          external_audio_consent=True, managed_audio=False, browser_audio=True,
                                          budget_mode='external-self-confirmation', external_cost_confirmed=True,
                                          private_proxy=True)
                        def request(action, **extra):
                            ws.send(json.dumps({'action': action, 'token': token, **extra}))
                            reply = ws.recv(timeout=3)
                            self.assertNotIn('synthetic-key', reply)
                            return json.loads(reply)
                        prepared = request('prepare', settings=values)
                        self.assertTrue(prepared['ok'])
                        self.assertTrue(prepared['budget']['allowed'])
                        self.assertFalse(directory.exists())
                        self.assertFalse(request('start', nonce='wrong')['ok'])
                        self.assertEqual(observed, [])
                        self.assertTrue(request('start', nonce=prepared['preparation_nonce'])['ok'])
                        server.setup.thread.join(5)
                        self.assertFalse(server.setup.thread.is_alive())
                        self.assertEqual(observed, [(True, True)])
                        self.assertTrue(server.setup.result['budget_recorded'])
                        self.assertEqual(ledger.external_snapshot()['reason'], 'already_used')
                        self.assertTrue((directory / 'external-prior-history-unknown-v1').is_file())
                        self.assertEqual(ledger.snapshot()['reason'], 'prior_history_required')
                        with patch.dict(os.environ, {'DENWAMATE_REQUIRE_PRIOR_BUDGET': '0'}):
                            self.assertTrue(ledger.require_prior)  # Captured at construction.
                            without_flag = api_budget.BudgetLedger()
                            self.assertFalse(without_flag.require_prior)
                            self.assertEqual(without_flag.snapshot()['reason'], 'prior_history_required')
                        self.assertFalse(without_flag.require_prior)  # Later environment changes do not relabel it.
                        self.assertEqual(without_flag.external_snapshot()['reason'], 'already_used')
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

            # Never turn a partial or pending existing history into a fresh one.
            partial = self.root / 'public-wsl-partial-budget'
            partial.mkdir(mode=0o700)
            marker = partial / 'reconciliation-pending'
            marker.write_bytes(b'fixture')
            marker.chmod(0o600)
            with patch.dict(os.environ, {'DENWAMATE_REQUIRE_PRIOR_BUDGET': '1'}), \
                 patch.object(api_budget, 'DEFAULT_DIRECTORY', partial):
                self.assertEqual(api_budget.BudgetLedger().external_snapshot()['reason'], 'unavailable')
                self.assertEqual(marker.read_bytes(), b'fixture')
                self.assertFalse((partial / 'ledger.json').exists())

            prior = self.root / 'public-wsl-existing-budget'
            existing = api_budget.BudgetLedger(prior)
            existing.begin('gpt-live-1', 'gpt-6-luna')
            before = (prior / 'ledger.json').read_bytes()
            with patch.dict(os.environ, {'DENWAMATE_REQUIRE_PRIOR_BUDGET': '1'}), \
                 patch.object(api_budget, 'DEFAULT_DIRECTORY', prior):
                self.assertEqual(api_budget.BudgetLedger().external_snapshot()['reason'], 'pending')
                self.assertEqual((prior / 'ledger.json').read_bytes(), before)
                self.assertFalse((prior / 'external-prior-history-unknown-v1').exists())

            completed = self.root / 'public-wsl-imported-budget'
            existing = api_budget.BudgetLedger(completed)
            ident = existing.begin('gpt-live-1', 'gpt-6-luna')
            existing.finish(ident, {'connection_attempts': 0, 'finalization': 'not-started',
                                    'usage_seconds': None, 'backend_usage': []})
            before = (completed / 'ledger.json').read_bytes()
            with patch.dict(os.environ, {'DENWAMATE_REQUIRE_PRIOR_BUDGET': '1'}), \
                 patch.object(api_budget, 'DEFAULT_DIRECTORY', completed):
                inherited = api_budget.BudgetLedger()
                self.assertNotEqual(inherited.snapshot()['reason'], 'prior_history_required')
                self.assertEqual(inherited.external_snapshot()['reason'], 'external_confirmation')
                self.assertEqual((completed / 'ledger.json').read_bytes(), before)
                self.assertFalse((completed / 'external-prior-history-unknown-v1').exists())

        def test_personal_browser_grant_is_single_use_and_bound(self):
            """Public setup and fake media only: durable, owned, one-shot admission."""
            from contextlib import ExitStack
            from datetime import datetime, timedelta, timezone
            from unittest.mock import Mock
            from websockets.exceptions import ConnectionClosed
            import incoming_trial

            now = datetime(2026, 11, 16, 14, 59, tzinfo=timezone.utc)
            for arguments in (['--personal-browser-grant', '--port', '8765'],
                              ['--personal-browser-grant', '--port', '8766', '--adopt-prepared-desktop']):
                with patch.object(sys, 'argv', ['poc_server.py', *arguments]), patch('sys.stderr', new=io.StringIO()):
                    with self.assertRaises(SystemExit) as denied:
                        app.main()
                self.assertEqual(denied.exception.code, 2)
            chosen = dict(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                          elapsed=300, usage=420, source='external-pcm', external_audio_consent=True,
                          managed_audio=False, browser_audio=True, budget_mode='external-self-confirmation',
                          external_cost_confirmed=True)
            old_names = ('external-self-confirmation-v1', 'external-synthetic-additional-v1')
            old_payloads = (b'reserved-v1', b'reserved-synthetic-additional-v1')

            def prior_directory(name):
                directory = self.root / name
                ledger = api_budget.BudgetLedger(directory)
                for _ in range(2):
                    ident = ledger.begin('gpt-live-1', 'gpt-6-luna')
                    ledger.finish(ident, {'connection_attempts': 1, 'finalization': 'closed',
                                          'usage_seconds': 1, 'backend_usage': []})
                for marker, payload in zip(old_names, old_payloads):
                    path = directory / marker
                    path.write_bytes(payload)
                    path.chmod(0o600)
                return directory

            directory = prior_directory('personal-prior')
            prior = json.loads((directory / 'ledger.json').read_text())
            entered, release = threading.Event(), threading.Event()
            adapter = SimpleNamespace(finalized=True, state='new', transport=SimpleNamespace(),
                                      usage_seconds=0, backend_usage=[], delegation_mode='responses',
                                      private_reflection_connect=None)
            connector = Mock(return_value=adapter)

            class FakeMicrophone:
                source = 'external-pcm'
                MAX_AGE = 1
                phone_closing_ack = False
                def __init__(self):
                    self.stop = threading.Event()
                    self.external_ready = threading.Event()
                    self.external_gated = False
                    self.attachments = 0
                def attach_external(self, hello):
                    if self.attachments:
                        raise ValueError('already attached')
                    self.attachments += 1
                def external_receive(self, message):
                    return message == b'fake-frame'
                def mark_external_ready(self):
                    self.external_ready.set()
                def external_next_output(self):
                    return None
                def fixed_closing_message(self):
                    return None
                def detach_external(self, *_):
                    pass
                def gate_external(self):
                    self.external_gated = True

            mic = FakeMicrophone()
            binding = {'call_record_id': 'fake-call', 'connection_generation': 1}
            target = SimpleNamespace(local_caller=mic, cancel=threading.Event(), call=None,
                                     status=lambda: {'state': 'idle'},
                                     browser_binding_current=lambda value: all(value.get(k) == v for k, v in binding.items()))

            def receive(_options, **hooks):
                self.assertIs(hooks['adapter_factory'](), adapter)
                with self.assertRaisesRegex(RuntimeError, 'single incoming'):
                    hooks['adapter_factory']()
                hooks['observer']('running', target)
                entered.set()
                if not release.wait(8):
                    raise RuntimeError('fake runner not released')
                return {'reason': 'incoming-timeout', 'channel_end_confirmed': True}

            servers, threads = [], []
            with patch('api_budget._now', return_value=now), ExitStack() as stack:
                stack.enter_context(patch('incoming_trial.run', side_effect=receive))
                # Exercise the real setup -> live_trial -> incoming runner
                # forwarding; only the actual connector and media are fakes.
                stack.enter_context(patch.object(api_setup.live_trial.OpenAILiveAdapter,
                                                 'connect_authorized', connector))
                def start_server(name, ledger_dir, cap):
                    port = app.lab.reserve_port(socket.SOCK_STREAM)
                    server = stack.enter_context(app.run_server(self.mock_console(), port,
                        setup_key_store=PrivateKeyStore(self.root / ('keys-' + name)),
                        setup_history_store=ReceptionHistory(self.root / ('history-' + name)),
                        personal_browser_capability=cap))
                    server.setup.budget_ledger = api_budget.BudgetLedger(ledger_dir)
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    servers.append(server)
                    threads.append(thread)
                    ws = stack.enter_context(connect(f'ws://127.0.0.1:{port}/setup',
                        origin=f'http://127.0.0.1:{port}', proxy=None))
                    return port, server, ws, json.loads(ws.recv(timeout=3))['token']

                def request(endpoint, action, **fields):
                    ws, token = endpoint[2:]
                    ws.send(json.dumps({'action': action, 'token': token, **fields}))
                    raw = ws.recv(timeout=3)
                    self.assertNotIn('synthetic-key', raw)
                    return json.loads(raw)

                try:
                    caps = ['A' * 43, 'B' * 43]
                    endpoints = [start_server(str(i), directory, caps[i]) for i in range(2)]
                    ordinary = start_server('ordinary', directory, None)
                    self.assertFalse(request(ordinary, 'claim-personal-browser', capability=caps[0])['ok'])
                    self.assertEqual(request(ordinary, 'status')['budget']['reason'], 'already_used')
                    for i, endpoint in enumerate(endpoints):
                        self.assertEqual(request(endpoint, 'status')['budget']['reason'], 'already_used')
                        self.assertFalse(request(endpoint, 'claim-personal-browser', capability='wrong')['ok'])
                        self.assertFalse(request(endpoint, 'claim-personal-browser', capability='架空')['ok'])
                        claimed = request(endpoint, 'claim-personal-browser', capability=caps[i])
                        self.assertTrue(claimed['ok'])
                        self.assertTrue(claimed['budget']['allowed'])
                        self.assertFalse(claimed['budget']['monetary_cap_guaranteed'])
                    for changes in ({'model': 'other'}, {'voice': 'other'}, {'backend_model': 'other'},
                                    {'elapsed': 299}, {'usage': 419}, {'external_cost_confirmed': False},
                                    {'browser_audio': False}, {'private_proxy': True},
                                    {'source': 'phone-free', 'browser_audio': False, 'external_audio_consent': False}):
                        self.assertFalse(request(endpoints[0], 'prepare', settings=settings(**{**chosen, **changes}))['ok'])
                    with patch('api_budget._now', return_value=now + timedelta(minutes=2)):
                        self.assertFalse(request(endpoints[0], 'prepare', settings=settings(**chosen))['ok'])
                    prepared = [request(endpoint, 'prepare', settings=settings(**chosen)) for endpoint in endpoints]
                    self.assertTrue(all(item['ok'] for item in prepared))
                    nonces = [item['preparation_nonce'] for item in prepared]
                    self.assertFalse(request(endpoints[0], 'start', nonce='wrong')['ok'])
                    endpoints[0][1].setup.prepared[0].personal_browser_grant = False
                    self.assertFalse(request(endpoints[0], 'start', nonce=nonces[0])['ok'])
                    endpoints[0][1].setup.prepared[0].personal_browser_grant = True
                    with patch('api_budget._now', return_value=now + timedelta(minutes=2)):
                        self.assertFalse(request(endpoints[0], 'start', nonce=nonces[0])['ok'])
                    with connect(f'ws://127.0.0.1:{endpoints[0][0]}/setup',
                                 origin=f'http://127.0.0.1:{endpoints[0][0]}', proxy=None) as other:
                        other_token = json.loads(other.recv(timeout=3))['token']
                        other.send(json.dumps({'action': 'claim-personal-browser', 'token': other_token,
                                               'capability': caps[0]}))
                        self.assertFalse(json.loads(other.recv(timeout=3))['ok'])
                        other.send(json.dumps({'action': 'start', 'token': other_token, 'nonce': nonces[0]}))
                        self.assertFalse(json.loads(other.recv(timeout=3))['ok'])
                    self.assertEqual(connector.call_count, 0)
                    barrier, replies = threading.Barrier(2), [None, None]
                    def compete(index):
                        barrier.wait(timeout=3)
                        replies[index] = request(endpoints[index], 'start', nonce=nonces[index])
                    contenders = [threading.Thread(target=compete, args=(i,)) for i in range(2)]
                    for thread in contenders: thread.start()
                    for thread in contenders:
                        thread.join(5)
                        self.assertFalse(thread.is_alive())
                    self.assertEqual(sum(bool(reply and reply['ok']) for reply in replies), 1)
                    self.assertTrue(entered.wait(5))
                    winner = next(i for i, reply in enumerate(replies) if reply['ok'])
                    port = endpoints[winner][0]
                    origin = f'http://127.0.0.1:{port}'
                    url = f'ws://127.0.0.1:{port}/external-caller'
                    hello = {'type': 'external-pcm', 'clock': 'browser-v1', **binding}
                    with connect(url, origin=origin, proxy=None) as foreign_media:
                        foreign_media.send(json.dumps(hello))
                        with self.assertRaises(ConnectionClosed):
                            foreign_media.recv(timeout=3)
                    self.assertEqual(mic.attachments, 0)
                    with connect(url, origin=origin, proxy=None) as fake_media:
                        fake_media.send(json.dumps({**hello, 'personal_browser_capability': caps[winner]}))
                        self.assertEqual(json.loads(fake_media.recv(timeout=3))['type'], 'ready')
                        fake_media.send(json.dumps({'type': 'duplex-ready'}))
                        fake_media.send(b'fake-frame')
                        self.assertTrue(mic.external_ready.wait(3))
                        mic.stop.set()
                    release.set()
                    endpoints[winner][1].setup.thread.join(5)
                    self.assertFalse(endpoints[winner][1].setup.thread.is_alive())
                    self.assertEqual(connector.call_count, 1)
                    self.assertEqual(mic.attachments, 1)
                    self.assertFalse(request(endpoints[winner], 'start', nonce=nonces[winner])['ok'])
                    self.assertTrue(request(endpoints[winner], 'reset')['ok'])
                    again = request(endpoints[winner], 'prepare', settings=settings(**chosen))
                    self.assertTrue(again['ok'])
                    self.assertEqual(again['budget']['reason'], 'already_used')
                    self.assertFalse(request(endpoints[winner], 'start', nonce=again['preparation_nonce'])['ok'])
                    self.assertTrue(request(endpoints[winner], 'cancel')['ok'])
                    after = json.loads((directory / 'ledger.json').read_text())
                    self.assertEqual(after['attempts'][:2], prior['attempts'])
                    self.assertEqual(after['reconciliation'], prior['reconciliation'])
                    self.assertEqual(len(after['attempts']), len(prior['attempts']) + 1)
                    for marker, payload in zip(old_names, old_payloads):
                        self.assertEqual((directory / marker).read_bytes(), payload)
                    restarted = start_server('restarted', directory, 'C' * 43)
                    self.assertEqual(request(restarted, 'claim-personal-browser', capability='C' * 43)['budget']['reason'],
                                     'already_used')
                    child = self.run_child([sys.executable, '-c',
                        "import sys;from datetime import datetime,timezone;sys.path.insert(0,sys.argv[1]);import api_budget;api_budget._now=lambda:datetime(2026,11,16,14,59,tzinfo=timezone.utc);print(api_budget.BudgetLedger(sys.argv[2]).personal_browser_snapshot()['reason'])",
                        str(Path(__file__).parent.resolve()), str(directory)], capture_output=True, timeout=10)
                    self.assertEqual(child.returncode, 0)
                    self.assertEqual(child.stdout.decode().strip(), 'already_used')

                    failed_dir = prior_directory('personal-partial')
                    failed = start_server('partial', failed_dir, 'D' * 43)
                    self.assertTrue(request(failed, 'claim-personal-browser', capability='D' * 43)['ok'])
                    item = request(failed, 'prepare', settings=settings(**chosen))
                    self.assertTrue(item['ok'])
                    with patch.object(failed[1].setup.budget_ledger, '_begin_locked', side_effect=OSError('fixture failure')):
                        self.assertFalse(request(failed, 'start', nonce=item['preparation_nonce'])['ok'])
                    self.assertEqual(request(failed, 'status')['budget']['reason'], 'already_used')
                    self.assertFalse(request(failed, 'start', nonce=item['preparation_nonce'])['ok'])
                    failure_restart = start_server('partial-restart', failed_dir, 'E' * 43)
                    self.assertEqual(request(failure_restart, 'claim-personal-browser', capability='E' * 43)['budget']['reason'],
                                     'already_used')
                    retry = request(failure_restart, 'prepare', settings=settings(**chosen))
                    self.assertTrue(retry['ok'])
                    self.assertFalse(request(failure_restart, 'start', nonce=retry['preparation_nonce'])['ok'])

                    # The runner captures this mode separately from the mutable
                    # settings object and rechecks it at the connector boundary.
                    late_dir = prior_directory('personal-late-mutation')
                    late = start_server('late-mutation', late_dir, 'F' * 43)
                    self.assertTrue(request(late, 'claim-personal-browser', capability='F' * 43)['ok'])
                    late_prepared = request(late, 'prepare', settings=settings(**chosen))
                    self.assertTrue(late_prepared['ok'])
                    late_args = late[1].setup.prepared[0]
                    def mutate(_options, **inner):
                        late_args.personal_browser_grant = False
                        with self.assertRaisesRegex(RuntimeError, 'price or settings'):
                            inner['adapter_factory']()
                        return {'reason': 'incoming-timeout'}
                    with patch('incoming_trial.run', side_effect=mutate):
                        self.assertTrue(request(late, 'start', nonce=late_prepared['preparation_nonce'])['ok'])
                        late[1].setup.thread.join(5)
                        self.assertFalse(late[1].setup.thread.is_alive())
                    self.assertEqual(request(late, 'status')['budget']['reason'], 'already_used')
                    self.assertEqual(connector.call_count, 1)
                finally:
                    release.set()
                    mic.stop.set()
                    for server in servers: server.shutdown()
                    for thread in threads:
                        thread.join(5)
                        self.assertFalse(thread.is_alive())

        def test_external_browser_user_operation_after_old_grants(self):
            """Actual client payload and public setup, with only local fakes."""
            from contextlib import ExitStack
            from datetime import datetime, timezone
            from unittest.mock import Mock
            from urllib.error import HTTPError
            from urllib.request import Request
            from uuid import uuid4
            import incoming_trial

            root = Path(__file__).resolve().parents[1]
            bundled = Path('/home/user/_dev/HermesAgents/runtime/tools/node-26.12.1-linux-x64/bin/node')
            node = str(bundled) if bundled.is_file() else (shutil.which('node') or shutil.which('node.exe'))
            self.assertTrue(node, 'Node is required for the actual client payload fixture')
            completed = subprocess.run([node, 'tools/check_budgetless_ui.cjs', '--emit-normal'],
                                       cwd=root, capture_output=True, text=True, timeout=20, check=True)
            lines = [line.removeprefix('NORMAL_CAPTURE=') for line in completed.stdout.splitlines()
                     if line.startswith('NORMAL_CAPTURE=')]
            self.assertEqual(len(lines), 1)
            capture = json.loads(lines[0])
            chosen = capture['prepare']['settings']
            self.assertEqual(chosen['budget_mode'], api_budget.BROWSER_USER_OPERATION)
            self.assertFalse(chosen['private_proxy'])
            self.assertTrue(chosen['use_saved_key'])
            self.assertEqual(chosen['key'], '')

            directory = self.root / 'normal-old-grants'
            ledger = api_budget.BudgetLedger(directory)
            for _ in range(3):
                ident = ledger.begin('gpt-live-1', 'gpt-6-luna')
                ledger.finish(ident, {'connection_attempts': 1, 'finalization': 'closed',
                                      'usage_seconds': 1, 'backend_usage': []})
            markers = {'external-self-confirmation-v1': b'reserved-v1',
                       'external-synthetic-additional-v1': b'reserved-synthetic-additional-v1',
                       'external-personal-browser-20261116-v1': b'reserved-personal-browser-v1'}
            for name, payload in markers.items():
                path = directory / name
                path.write_bytes(payload)
                path.chmod(0o600)
            before = json.loads((directory / 'ledger.json').read_text())
            history = ReceptionHistory(self.root / 'normal-history')
            store = PrivateKeyStore(self.root / 'normal-keys')
            store.save('synthetic-key')
            self.addCleanup(store.close)
            entered, release = threading.Event(), threading.Event()
            gated = []
            adapter = SimpleNamespace(finalized=True, state='new', transport=SimpleNamespace(),
                                      usage_seconds=0, backend_usage=[], delegation_mode='responses',
                                      private_reflection_connect=None, private_response_create=None,
                                      review_private_proposals=False)
            # v0.2.18: every normal call is offered the text proxy, so its
            # private Responses route is configured (never used here).
            adapter.configure_private_services = lambda *_args, **_kwargs: setattr(
                adapter, 'private_response_create', lambda *_: None)
            connector = Mock(return_value=adapter)
            call_ids = [str(uuid4()), str(uuid4())]
            captured_args = [None]
            projections = []

            def retain_normal_projection(reply):
                self.assertEqual(reply['budget']['mode'], api_budget.BROWSER_USER_OPERATION)
                self.assertNotIn(reply['budget']['reason'], ('price_expired', 'price_unknown', 'already_used'))
                # Only non-sensitive public state goes to the real UI fixture,
                # never an owner token, nonce, key, transcript or ledger.
                projections.append({name: reply[name] for name in
                                    ('phase', 'budget', 'browser_user_budget')})

            def fake_incoming(_options, **hooks):
                # The browser sent no proxy choice; the call is offered it anyway.
                self.assertTrue(hooks['private_proxy_admitted'])
                args = captured_args[0]
                args.external_cost_confirmed = False
                with self.assertRaisesRegex(RuntimeError, 'price or settings'):
                    hooks['adapter_factory']()
                args.external_cost_confirmed = True
                args.budget_mode = api_budget.EXTERNAL_SELF_CONFIRMATION
                with self.assertRaisesRegex(RuntimeError, 'price or settings'):
                    hooks['adapter_factory']()
                args.budget_mode = api_budget.BROWSER_USER_OPERATION
                self.assertEqual(connector.call_count, 0 if not entered.is_set() else 1)
                self.assertIs(hooks['adapter_factory'](), adapter)
                with self.assertRaisesRegex(RuntimeError, 'single incoming'):
                    hooks['adapter_factory']()
                console = object.__new__(incoming_trial.IncomingConsole)
                console.cancel = threading.Event()
                console.local_caller = SimpleNamespace(gate_external=lambda: gated.append('caller'))
                console.resources = {'ai': SimpleNamespace(gate=lambda: gated.append('ai'))}
                console.status = lambda: {'state': 'idle', 'delegation_observation': {
                    'availability': 'observed', 'counts': {'response_created': 12}}}
                console.summary = {'end_reason': 'local-end', 'channel_observation': {'ended': True}}
                console.live_mode = True
                console.connector_kind = 'injected-test'
                console.reception_snapshot_kind = 'terminal'
                console.reception_snapshot = {'fields': {name: {'state': 'missing', 'value': '', 'revision': 0}
                                                         for name in ('name', 'purpose', 'callback')}}
                console.reception_snapshot['fields']['name'] = {'state': 'pending', 'value': '架空の若月', 'revision': 1}
                console.reception_snapshot['fields']['purpose'] = {'state': 'pending', 'value': '会議の相談', 'revision': 1}
                console.reception_confirmations = {}
                console.history_store = hooks['history_store']
                self.assertIsNone(_options.max_elapsed)
                self.assertIsNone(hooks['max_usage_seconds'])
                self.assertTrue(hooks['unlimited_conversation'])
                hooks['on_connected'](time.monotonic())
                hooks['observer']('running', console)
                hooks['observer']('poll', console)
                self.assertFalse(hooks['stop_event'].is_set(), 'normal call inherited the ten-response experiment stop')
                self.assertFalse(console.cancel.is_set())
                entered.set()
                if not release.wait(8):
                    raise RuntimeError('fixture release missing')
                self.assertTrue(hooks['stop_event'].is_set())
                self.assertTrue(console.cancel.is_set())
                with self.assertRaisesRegex(RuntimeError, 'single incoming'):
                    hooks['adapter_factory']()
                # Exercise the actual terminal receipt method with a synthetic
                # snapshot; this is not a real provider or telephony call.
                console.after_finish({'call_record_id': call_ids[connector.call_count - 1]})
                self.assertEqual(console.history_save, 'saved')
                identity = call_ids[connector.call_count - 1]
                generation = connector.call_count
                archive = incoming_trial.TranscriptArchive(history.directory, identity, generation)
                archive.append(SimpleNamespace(ai_segment_id=str(uuid4()), session_id='fixture-session'),
                               SimpleNamespace(arrival_sequence=1, kind='caller_text',
                                   text='架空の若月です。会議の相談です。', start_ms=1, end_ms=2,
                                   received_after_gate=False, segment='ai'))
                archive.finish(True, 1)
                self.assertEqual(archive.status, 'saved')
                console.status = lambda: {'entrypoint': 'incoming', 'state': 'ended',
                    'history_save': console.history_save, 'transcript_save': archive.status,
                    'binding': {'call_record_id': identity, 'connection_generation': generation},
                    'summary': {'identifiers': {'call_record_id': identity}, 'end_reason': 'local-end',
                                'channel_observation': {'ended': True}}}
                return {'reason': 'local-end', 'end_reason': 'local-end',
                        'channel_end_confirmed': True, 'owned_pbx_stopped': True}

            servers, threads = [], []
            with patch('api_budget._now', return_value=datetime(2026, 11, 18, tzinfo=timezone.utc)), ExitStack() as stack:
                stack.enter_context(patch('incoming_trial.run', side_effect=fake_incoming))
                stack.enter_context(patch.object(api_setup.live_trial.OpenAILiveAdapter, 'connect_authorized', connector))
                try:
                    endpoints = []
                    for index in range(2):
                        port = app.lab.reserve_port(socket.SOCK_STREAM)
                        server = stack.enter_context(app.run_server(self.mock_console(), port,
                            setup_key_store=store, setup_history_store=history))
                        server.setup.budget_ledger = api_budget.BudgetLedger(directory)
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start()
                        servers.append(server); threads.append(thread)
                        origin = f'http://127.0.0.1:{port}'
                        url = f'ws://127.0.0.1:{port}/setup'
                        for foreign_origin in (None, 'http://example.invalid'):
                            with self.assertRaises((InvalidHandshake, OSError)):
                                with connect(url, origin=foreign_origin, proxy=None, open_timeout=3):
                                    pass
                        ws = stack.enter_context(connect(url, origin=origin, proxy=None))
                        hello = json.loads(ws.recv(timeout=3))
                        self.assertEqual(hello['budget']['reason'], 'price_expired')
                        self.assertTrue(hello['browser_user_budget']['allowed'])
                        self.assertFalse(hello['browser_user_budget']['monetary_cap_guaranteed'])
                        endpoints.append((server, ws, hello['token'], port))

                    def request(endpoint, action, **values):
                        _server, ws, token, _port = endpoint
                        ws.send(json.dumps({'action': action, 'token': token, **values}))
                        reply = ws.recv(timeout=3)
                        self.assertNotIn('synthetic-key', reply)
                        return json.loads(reply)

                    for field in ('live_consent', 'backend_consent', 'spec_reviewed',
                                  'external_audio_consent', 'external_cost_confirmed'):
                        self.assertFalse(request(endpoints[0], 'prepare',
                            settings={**chosen, field: False})['ok'])
                    self.assertEqual(connector.call_count, 0)
                    prepared = [request(endpoint, 'prepare', settings=dict(chosen)) for endpoint in endpoints]
                    self.assertTrue(all(item['ok'] for item in prepared))
                    self.assertTrue(all(item['budget']['allowed'] for item in prepared))
                    nonces = [item['preparation_nonce'] for item in prepared]
                    self.assertFalse(request(endpoints[0], 'start', nonce='wrong')['ok'])
                    with connect(f'ws://127.0.0.1:{endpoints[0][3]}/setup',
                                 origin=f'http://127.0.0.1:{endpoints[0][3]}', proxy=None) as other:
                        other_token = json.loads(other.recv(timeout=3))['token']
                        other.send(json.dumps({'action': 'start', 'token': other_token, 'nonce': nonces[0]}))
                        self.assertFalse(json.loads(other.recv(timeout=3))['ok'])
                    self.assertEqual(connector.call_count, 0)
                    captured_args[0] = endpoints[0][0].setup.prepared[0]
                    started = request(endpoints[0], capture['start']['action'], nonce=nonces[0])
                    self.assertTrue(started['ok'])
                    retain_normal_projection(started)
                    self.assertTrue(entered.wait(5), repr(endpoints[0][0].setup.result))
                    retain_normal_projection(request(endpoints[0], 'status'))
                    self.assertFalse(request(endpoints[0], 'start', nonce=nonces[0])['ok'])
                    self.assertFalse(request(endpoints[1], 'start', nonce=nonces[1])['ok'])
                    self.assertEqual(request(endpoints[1], 'status')['budget']['reason'], 'pending')
                    self.assertTrue(request(endpoints[1], 'cancel')['ok'])
                    cancelled = request(endpoints[0], 'cancel', nonce=nonces[0])
                    self.assertTrue(cancelled['ok'])
                    retain_normal_projection(cancelled)
                    self.assertEqual(gated, ['caller', 'ai'])
                    release.set()
                    servers[0].setup.thread.join(5)
                    self.assertFalse(servers[0].setup.thread.is_alive())
                    self.assertEqual(connector.call_count, 1)
                    # Failed persistence or unconfirmed cleanup is never
                    # silently converted to a ready state.
                    for key, bad in [('channel_end_confirmed', False), ('owned_pbx_stopped', False),
                                     ('finalization', 'unconfirmed'), ('budget_recorded', False)]:
                        previous = servers[0].setup.result[key]
                        servers[0].setup.result[key] = bad
                        self.assertEqual(request(endpoints[0], 'status')['phase'], 'finished')
                        self.assertFalse(request(endpoints[0], 'reset')['ok'])
                        servers[0].setup.result[key] = previous
                    for key in ('history_save', 'transcript_save'):
                        previous = servers[0].setup.current._status[key]
                        servers[0].setup.current._status[key] = 'failed'
                        self.assertEqual(request(endpoints[0], 'status')['phase'], 'finished')
                        servers[0].setup.current._status[key] = previous
                    finished = request(endpoints[0], 'status')
                    retain_normal_projection(finished)
                    self.assertEqual(finished['phase'], 'idle')
                    self.assertEqual(finished['rearmed_binding'],
                                     {'call_record_id': call_ids[0], 'connection_generation': 1})
                    result = finished['result']
                    self.assertEqual((result['reason'], result['connection_attempts'], result['budget_recorded']),
                                     ('local-end', 1, True))
                    status_url = f'http://127.0.0.1:{endpoints[0][3]}/status'
                    with self.assertRaises(HTTPError) as denied:
                        urlopen(Request(status_url, headers={'Origin': 'http://example.invalid'}), timeout=3)
                    self.assertEqual(denied.exception.code, 403)
                    denied.exception.close()
                    for origin in (None, 'http://example.invalid'):
                        with self.assertRaises((InvalidHandshake, OSError)):
                            with connect(f'ws://127.0.0.1:{endpoints[0][3]}/control',
                                         origin=origin, proxy=None, open_timeout=3):
                                pass
                    with urlopen(f'http://127.0.0.1:{endpoints[0][3]}/reception-history', timeout=3) as reply:
                        records = json.load(reply)['records']
                    self.assertEqual(len(records), 1)
                    self.assertEqual((records[0]['call_record_id'], records[0]['end_status'], records[0]['source']),
                                     (call_ids[0], 'ended', 'injected-test'))
                    self.assertEqual(records[0]['fields']['name']['state'], 'pending')
                    self.assertEqual(records[0]['fields']['purpose']['value'], '会議の相談')
                    with urlopen(f'http://127.0.0.1:{endpoints[0][3]}/reception-transcript/{call_ids[0]}', timeout=3) as reply:
                        transcript = json.load(reply)
                    self.assertEqual((transcript['status'], transcript['fragments'][0]['text']),
                                     ('saved', '架空の若月です。会議の相談です。'))
                    self.assertFalse(request(endpoints[0], 'start', nonce=nonces[0])['ok'])
                    again = request(endpoints[0], 'prepare', settings=dict(chosen))
                    self.assertTrue(again['ok'])
                    self.assertTrue(again['budget']['allowed'])
                    self.assertNotEqual(again['preparation_nonce'], nonces[0])
                    self.assertEqual(connector.call_count, 1)  # No automatic retry.
                    captured_args[0] = endpoints[0][0].setup.prepared[0]
                    release.clear()
                    self.assertTrue(request(endpoints[0], 'start', nonce=again['preparation_nonce'])['ok'])
                    deadline = time.monotonic() + 5
                    while connector.call_count < 2 and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertEqual(connector.call_count, 2)
                    self.assertFalse(request(endpoints[0], 'cancel', nonce=nonces[0])['ok'])
                    self.assertFalse(servers[0].setup.stop_event.is_set())
                    self.assertEqual(gated, ['caller', 'ai'])
                    with connect(f'ws://127.0.0.1:{endpoints[0][3]}/setup',
                                 origin=f'http://127.0.0.1:{endpoints[0][3]}', proxy=None) as other:
                        other_hello = json.loads(other.recv(timeout=3))
                        self.assertNotIn('run_nonce', other_hello)
                        other.send(json.dumps({'action': 'cancel', 'token': other_hello['token'],
                                               'nonce': again['preparation_nonce']}))
                        self.assertFalse(json.loads(other.recv(timeout=3))['ok'])
                        self.assertFalse(servers[0].setup.stop_event.is_set())
                    # Losing the owning setup socket must gate this call as
                    # well; another page never inherits the active permission.
                    endpoints[0][1].close()
                    self.assertTrue(servers[0].setup.stop_event.wait(5))
                    release.set()
                    servers[0].setup.thread.join(5)
                    self.assertFalse(servers[0].setup.thread.is_alive())
                    self.assertEqual(gated, ['caller', 'ai', 'caller', 'ai'])
                    self.assertEqual(servers[0].setup.result['connection_attempts'], 1)
                    with urlopen(f'http://127.0.0.1:{endpoints[0][3]}/reception-history', timeout=3) as reply:
                        records = json.load(reply)['records']
                    self.assertEqual([record['call_record_id'] for record in records], call_ids)
                    self.assertEqual(connector.call_count, 2)
                    after = json.loads((directory / 'ledger.json').read_text())
                    self.assertEqual(after['attempts'][:3], before['attempts'])
                    self.assertEqual(after['reconciliation'], before['reconciliation'])
                    self.assertEqual(len(after['attempts']), 5)
                    for name, payload in markers.items():
                        self.assertEqual((directory / name).read_bytes(), payload)
                    self.assertEqual(ledger.external_snapshot()['reason'], 'price_expired')
                    self.assertEqual(ledger.personal_browser_snapshot()['reason'], 'price_expired')
                    with patch('api_budget._now', return_value=datetime(2026, 11, 16, 14, 0, tzinfo=timezone.utc)):
                        self.assertEqual(ledger.external_snapshot()['reason'], 'already_used')
                        self.assertEqual(ledger.personal_browser_snapshot()['reason'], 'already_used')
                    ui_check = subprocess.run([node, 'tools/check_budgetless_ui.cjs', '--unit-only'], cwd=root,
                                              env={**os.environ, 'DENWAMATE_UI_NORMAL_PROJECTIONS': json.dumps(projections)},
                                              capture_output=True, text=True, timeout=20)
                    self.assertEqual(ui_check.returncode, 0, ui_check.stderr)
                finally:
                    release.set()
                    for server in servers: server.shutdown()
                    for thread in threads:
                        thread.join(5)
                        self.assertFalse(thread.is_alive())

        def test_external_browser_user_private_choice_is_captured(self):
            """A later selection does not change the admitted per-call capability."""
            from datetime import datetime, timezone
            import budget_transfer
            import copy
            for selected in (False, True):
                with self.subTest(private_proxy=selected):
                    ledger = api_budget.BudgetLedger(self.root / ('normal-private' if selected else 'normal-default'))
                    observed = []
                    def runner(args, **hooks):
                        capability = hooks.get('private_budget')
                        observed.append((args.incoming_private_proxy, capability is not None,
                                         hooks.get('browser_user_operation')))
                        if capability is not None:
                            normal = hooks.get('browser_user_operation') is True
                            # The normal public caller must survive the old four
                            # leases; the legacy caller must still stop at four.
                            calls = 6 if normal else 4
                            for index in range(calls):
                                lease = capability.reserve()
                                self.assertFalse(hooks['stop_event'].is_set())
                                if index < calls - 1:
                                    capability.settle(lease, {'response_id': f'fixture-{normal}-{index}',
                                        'usage': {'input_tokens': 20, 'output_tokens': 3, 'total_tokens': 23,
                                                  'input_tokens_details': {'cached_tokens': 0, 'cache_write_tokens': 0}}})
                            if not normal:
                                with self.assertRaises(ValueError):
                                    capability.reserve()
                                self.assertTrue(hooks['stop_event'].is_set())
                        return {'reason': 'test-stop',
                                'finalization': 'closed' if capability is not None else 'not-started',
                                'connection_attempts': 1 if capability is not None else 0,
                                'usage_seconds': 1 if capability is not None else None, 'backend_usage': []}
                    port = app.lab.reserve_port(socket.SOCK_STREAM)
                    origin = f'http://127.0.0.1:{port}'
                    with patch('api_budget._now', return_value=datetime(2026, 11, 18, tzinfo=timezone.utc)), \
                         patch('api_setup.live_trial.run', side_effect=runner), \
                         app.run_server(self.mock_console(), port, setup_key_store=self.store,
                            setup_history_store=ReceptionHistory(self.root / ('normal-private-history' if selected else 'normal-default-history'))) as server:
                        server.setup.budget_ledger = ledger
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start()
                        try:
                            with connect(f'ws://127.0.0.1:{port}/setup', origin=origin, proxy=None) as ws:
                                token = json.loads(ws.recv(timeout=3))['token']
                                def request(action, **values):
                                    ws.send(json.dumps({'action': action, 'token': token, **values}))
                                    return json.loads(ws.recv(timeout=3))
                                values = settings(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                                    elapsed=0, usage=0, source='external-pcm', external_audio_consent=True,
                                    managed_audio=False, browser_audio=True, budget_mode='browser-user-operation',
                                    external_cost_confirmed=True, private_proxy=selected)
                                before = None
                                if selected:
                                    # A real v6 fixture journal and spent marker
                                    # must survive the normal-mode upgrade intact.
                                    with patch('api_budget._now', return_value=datetime(2026, 11, 15, tzinfo=timezone.utc)):
                                        old = request('prepare', settings={**values, 'elapsed': 300, 'usage': 420,
                                            'budget_mode': api_budget.EXTERNAL_SELF_CONFIRMATION})
                                        self.assertTrue(old['ok'])
                                        self.assertTrue(request('start', nonce=old['preparation_nonce'])['ok'])
                                        server.setup.thread.join(5)
                                        self.assertFalse(server.setup.thread.is_alive())
                                        self.assertEqual(server.setup.result['reason'], 'test-stop')
                                        self.assertTrue(server.setup.result['budget_recorded'])
                                        before = json.loads((ledger.directory / 'ledger.json').read_text())
                                        self.assertEqual(before['version'], 6)
                                        self.assertEqual(next(iter(before['private_journals'].values()))['max_calls'], 4)
                                        self.assertTrue(request('reset')['ok'])
                                    # The old price observation may cover that legacy attempt.
                                    # It cannot price the later, different normal model.
                                    ledger.reconcile(self.aggregate_fixture(ledger, period_end='2026-11-18T00:00:00Z',
                                                                           observed_at='2026-11-18T00:00:00Z'))
                                # The spent one-off grant above retains its historical model.
                                values['model'] = 'gpt-live-1.1'
                                prepared = request('prepare', settings=values)
                                self.assertTrue(prepared['ok'])
                                values['private_proxy'] = not selected
                                args = server.setup.prepared[0]
                                # v0.2.18: offered in every normal OpenAI call, whatever the browser sent.
                                self.assertIs(args.incoming_private_proxy, True)
                                self.assertIsNone(args.max_elapsed)
                                self.assertIsNone(args.max_usage_seconds)
                                args.budget_mode = api_budget.EXTERNAL_SELF_CONFIRMATION
                                self.assertFalse(request('start', nonce=prepared['preparation_nonce'])['ok'])
                                self.assertEqual(observed, [(True, True, None)] if selected else [])
                                args.budget_mode = api_budget.BROWSER_USER_OPERATION
                                self.assertTrue(request('start', nonce=prepared['preparation_nonce'])['ok'])
                                server.setup.thread.join(5)
                                self.assertFalse(server.setup.thread.is_alive())
                                expected = ([(True, True, None)] if selected else []) + [(True, True, True)]
                                self.assertEqual(observed, expected)
                                self.assertEqual(server.setup.result['reason'], 'test-stop')
                                self.assertTrue(server.setup.result['budget_recorded'])
                                data = json.loads((ledger.directory / 'ledger.json').read_text())
                                journals = data.get('private_journals', {})
                                # v0.2.18: every normal call carries its own uncapped private journal.
                                latest = journals[data['attempts'][-1]['id']]
                                self.assertEqual((latest['mode'], latest['max_calls']), (api_budget.BROWSER_USER_OPERATION, None))
                                if selected:
                                    self.assertEqual(data['version'], 7)
                                    self.assertEqual(data['attempts'][:-1], before['attempts'])
                                    for ident, old_journal in before['private_journals'].items():
                                        self.assertEqual(journals[ident], old_journal)
                                    self.assertEqual((ledger.directory / 'external-self-confirmation-v1').read_bytes(), b'reserved-v1')
                                    journal = journals[data['attempts'][-1]['id']]
                                    self.assertEqual(journal['mode'], api_budget.BROWSER_USER_OPERATION)
                                    self.assertIsNone(journal['max_calls'])
                                    self.assertTrue(journal['sealed'])
                                    self.assertEqual(len(journal['attempts']), 6)
                                    self.assertEqual([entry['settled'] for entry in journal['attempts']], [True] * 5 + [False])
                                    view = ledger.snapshot()['attempt_observations'][-1]
                                    self.assertEqual(view['private_responses_attempts'], 6)
                                    self.assertTrue(view['private_responses_unconfirmed'])
                                    self.assertTrue(view['response_records_partial'])
                                    for change in ({'mode': 'unknown'}, {'max_calls': 4}):
                                        invalid = copy.deepcopy(data)
                                        invalid['private_journals'][data['attempts'][-1]['id']].update(change)
                                        with self.assertRaises(ValueError):
                                            api_budget._validate(invalid)
                                    invalid = copy.deepcopy(data)
                                    invalid['version'] = 6
                                    with self.assertRaises(ValueError):
                                        api_budget._validate(invalid)
                                    transfer = self.root / 'normal-observations.json'
                                    digest, count = budget_transfer.export_transfer(ledger, transfer)
                                    imported = api_budget.BudgetLedger(self.root / 'normal-import')
                                    self.assertEqual(budget_transfer.import_transfer(imported, transfer, digest), count)
                                    reread = json.loads((imported.directory / 'ledger.json').read_text())
                                    self.assertEqual(reread['version'], 7)
                                    self.assertEqual(reread['private_journals'], journals)
                                    stamp = '2026-11-18T00:00:01Z'
                                    with patch('api_budget._now', return_value=datetime(2026, 11, 18, 0, 0, 1, tzinfo=timezone.utc)):
                                        with self.assertRaisesRegex(ValueError, 'aggregate attempts not established'):
                                            ledger.reconcile(self.aggregate_fixture(ledger, period_end=stamp, observed_at=stamp))
                        finally:
                            server.shutdown()
                            thread.join(3)
                            self.assertFalse(thread.is_alive())

        def test_external_self_confirmation(self):
            """Exercise the public browser setup with isolated stores and a stub runner."""
            from contextlib import ExitStack
            from datetime import datetime, timedelta, timezone
            from check_voice_contract import MemoryTransport
            from incoming_trial import IncomingConsole
            from voice_ai import OpenAILiveAdapter
            import incoming_trial
            from unittest.mock import Mock

            for selected in (True, False):
                console = object.__new__(IncomingConsole)
                console._private_proxy_enabled = selected
                projected = console.proxy_status(None, None)
                self.assertIs(projected['selected'], selected)
                self.assertFalse(projected['available'])
            console._private_proxy_enabled = True
            console.reception_identity = 'fixture-call 1 fixture-segment'
            peer = SimpleNamespace(ai=SimpleNamespace(delegation_mode='responses', private_proxy_enabled=True,
                                                       _private_response_create=lambda: None,
                                                       review_private_proposals=False, review_private_audio=False))
            call = {'bridge': SimpleNamespace(poll=lambda: None), 'control_port': 1}
            with patch('incoming_trial.lab.send_control', return_value='proxy:0:idle:1:0'):
                projected = console.proxy_status(call, peer)
            self.assertTrue(projected['selected'])
            self.assertTrue(projected['available'])
            with patch('incoming_trial.lab.send_control', side_effect=OSError('synthetic failure')):
                projected = console.proxy_status(call, peer)
            self.assertTrue(projected['selected'])
            self.assertFalse(projected['available'])

            now = datetime(2026, 11, 16, 14, 59, tzinfo=timezone.utc)
            with patch('api_budget._now', return_value=datetime(2026, 11, 16, 14, 59, 58, tzinfo=timezone.utc)):
                self.assertEqual(api_budget.external_price_status(), 'valid')
            with patch('api_budget._now', return_value=datetime(2026, 11, 16, 14, 59, 59, tzinfo=timezone.utc)):
                self.assertEqual(api_budget.external_price_status(), 'price_expired')
            with patch('api_budget._now', return_value=datetime(2026, 11, 16, 14, 59, 58)):
                self.assertEqual(api_budget.external_price_status(), 'price_unknown')
            with patch('api_budget.EXTERNAL_PRICE_EXPIRES_AT', '2026-11-17T14:59:59Z'):
                self.assertEqual(api_budget.external_price_status(), 'price_unknown')
            directory = self.root / 'external-self-budget'
            ledgers = [api_budget.BudgetLedger(directory), api_budget.BudgetLedger(directory)]
            entered, release, seen = threading.Event(), threading.Event(), []
            observed_stop = []
            def runner(args, **hooks):
                seen.append((args.model, args.voice, args.backend_model, args.max_elapsed, args.max_usage_seconds,
                             args.incoming_browser_audio, args.incoming_conversation_timed,
                             hooks['stdin'].readline(8193)))
                transport = MemoryTransport([])
                ai = OpenAILiveAdapter(transport)
                ai.start(model=args.model, voice=args.voice, backend_model=args.backend_model, live_greeting=True)
                session = transport.sent[0]['session']
                self.assertEqual((session['model'], session['audio']['output']['voice'],
                                  session['delegation']['responses']['model'],
                                  session['delegation']['responses']['max_output_tokens']),
                                 ('gpt-live-1', 'harema', 'gpt-6-luna', 1024))
                self.assertEqual([event['type'] for event in transport.sent], ['session.start'])
                entered.set()
                if not release.wait(5):
                    raise RuntimeError('fixture did not release')
                console = SimpleNamespace(cancel=threading.Event(), status=lambda: {
                    'delegation_observation': {'availability': 'observed', 'counts': {'response_created': 10}}})
                hooks['observer']('poll', console)
                observed_stop.append((hooks['stop_event'].is_set(), console.cancel.is_set()))
                return {'reason': 'test-stop', 'finalization': 'closed', 'connection_attempts': 1,
                        'usage_seconds': 12, 'backend_usage': []}

            chosen = dict(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna',
                          elapsed=300, usage=420, source='external-pcm', external_audio_consent=True,
                          managed_audio=False, browser_audio=True, budget_mode='external-self-confirmation',
                          external_cost_confirmed=True)
            # Earlier dates are before the currently fixed expiry. Captured
            # settings still apply to the same owned call across those dates.
            old = datetime(2026, 11, 15, 3, 50, 33, tzinfo=timezone.utc)
            new = datetime(2026, 11, 15, 12, 0, 0, tzinfo=timezone.utc)
            for boundary in (old, new):
                for delta in ((-1, 0, 1, -2) if boundary == new else (-1, 0, 1)):
                    instant = boundary + timedelta(seconds=delta)
                    with self.subTest(boundary=boundary, delta=delta):
                        selected = delta == -2
                        ledger = api_budget.BudgetLedger(self.root / f'time-{boundary.hour}-{delta}')
                        trial = api_setup.TrialSetup(self.mock_console(), key_store=self.store, budget_ledger=ledger)
                        adapter = SimpleNamespace(finalized=True, state='new', transport=SimpleNamespace(),
                                                  usage_seconds=0, backend_usage=[], delegation_mode='responses',
                                                  private_reflection_connect=None,
                                                  configure_private_services=lambda *_args, **_kwargs: None)
                        connector = Mock(return_value=adapter)
                        def receive(_options, **hooks):
                            self.assertIs(hooks['private_proxy_admitted'], selected)
                            self.assertIs(hooks['adapter_factory'](), adapter)
                            with self.assertRaisesRegex(RuntimeError, 'single incoming'):
                                hooks['adapter_factory']()
                            return {'reason': 'incoming-timeout'}
                        def run_fake(args, **hooks):
                            self.assertIs(args.incoming_private_proxy, selected)
                            self.assertIs(hooks.get('private_budget') is not None, selected)
                            return incoming_trial.run_authorized(args, hooks['stdin'].readline(8193).strip(),
                                                                 connector, stop_event=hooks['stop_event'],
                                                                 connector_kind='injected-test',
                                                                 private_budget=hooks.get('private_budget'))
                        with patch('api_budget._now', return_value=instant), \
                             patch('incoming_trial.run', side_effect=receive), \
                             patch('api_setup.live_trial.run', side_effect=run_fake):
                            values = settings(**chosen, private_proxy=selected)
                            trial.prepare('owner', values)
                            values['private_proxy'] = not selected
                            self.assertIs(trial.prepared[0].incoming_private_proxy, selected)
                            self.assertTrue(trial.snapshot('owner')['budget']['allowed'])
                            self.assertEqual(connector.call_count, 0)
                            with self.assertRaisesRegex(ValueError, 'nonce'):
                                trial.start('owner', nonce='wrong')
                            # For the before-boundary cases, cross the date
                            # between preparation and use of the captured call.
                            start_time = instant + timedelta(seconds=3 if selected else 2) if delta < 0 else instant
                            with patch('api_budget._now', return_value=start_time):
                                trial.start('owner', nonce=trial.preparation_nonce)
                                trial.thread.join(5)
                            self.assertFalse(trial.thread.is_alive())
                            self.assertEqual(connector.call_count, 1)
                            self.assertEqual(trial.result['reason'], 'incoming-timeout')
                            self.assertEqual(trial.result['connection_attempts'], 1)
                            with self.assertRaises(ValueError):
                                trial.start('owner', nonce='wrong')
            with patch('api_budget._now', return_value=now), ExitStack() as stack:
                prior = ledgers[0].begin('gpt-live-1', 'gpt-6-luna')
                ledgers[0].finish(prior, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                          'usage_seconds': 12, 'backend_usage': []})
                # Failed legacy financial updates stay unresolved, not repaired
                # or used as a substitute for the separate explicit confirmation.
                with self.assertRaises(ValueError): ledgers[0].reconcile({})
                with self.assertRaises(ValueError): ledgers[0].register_plan({})
                self.assertTrue((directory / 'reconciliation-pending').is_file())
                self.assertTrue((directory / 'plan-pending').is_file())
                before = json.loads((directory / 'ledger.json').read_text())
                servers, sockets, threads, ports = [], [], [], []
                stack.enter_context(patch('api_setup.live_trial.run', side_effect=runner))
                try:
                    for n in range(2):
                        port = app.lab.reserve_port(socket.SOCK_STREAM)
                        ports.append(port)
                        server = stack.enter_context(app.run_server(self.mock_console(), port,
                            setup_key_store=PrivateKeyStore(self.root / f'external-keys-{n}'),
                            setup_history_store=ReceptionHistory(self.root / f'external-history-{n}')))
                        server.setup.budget_ledger = ledgers[n]
                        thread = threading.Thread(target=server.serve_forever, daemon=True)
                        thread.start(); threads.append(thread); servers.append(server)
                        ws = stack.enter_context(connect(f'ws://127.0.0.1:{port}/setup',
                                                        origin=f'http://127.0.0.1:{port}', proxy=None))
                        sockets.append((ws, json.loads(ws.recv(timeout=3))['token']))

                    def request(index, action, value=None, nonce=None):
                        ws, token = sockets[index]
                        body = {'action': action, 'token': token}
                        if value is not None: body['settings'] = value
                        if nonce is not None: body['nonce'] = nonce
                        ws.send(json.dumps(body))
                        raw = ws.recv(timeout=3)
                        self.assertNotIn('synthetic-key', raw)
                        return json.loads(raw)

                    for changes in ({'external_cost_confirmed': False}, {'budget_mode': 'legacy-unapproved'},
                                    {'source': 'passive', 'browser_audio': False, 'external_audio_consent': False},
                                    {'model': 'other'}, {'elapsed': 60}, {'backend': 'client', 'backend_model': '',
                                                                           'backend_consent': False}):
                        with self.subTest(rejected=changes):
                            self.assertFalse(request(0, 'prepare', settings(**{**chosen, **changes}))['ok'])
                    no_confirmation = settings(**chosen)
                    del no_confirmation['external_cost_confirmed']
                    self.assertFalse(request(0, 'prepare', no_confirmation)['ok'])
                    with patch('api_budget.EXTERNAL_PRICE_EXPIRES_AT', None):
                        self.assertFalse(request(0, 'prepare', settings(**chosen))['ok'])
                    with patch('api_budget._now', return_value=datetime(2026, 11, 16, 14, 59, 59, tzinfo=timezone.utc)):
                        self.assertFalse(request(0, 'prepare', settings(**chosen))['ok'])
                    # An unapproved legacy browser route remains blocked without a plan.
                    legacy = {key: value for key, value in chosen.items()
                              if key not in ('budget_mode', 'external_cost_confirmed')}
                    self.assertTrue(request(0, 'prepare', settings(**legacy))['ok'])
                    self.assertFalse(request(0, 'start')['ok'])
                    self.assertTrue(request(0, 'cancel')['ok'])
                    self.assertEqual(seen, [])

                    prepared = request(0, 'prepare', settings(**chosen))
                    self.assertTrue(prepared['ok'])
                    self.assertTrue(prepared['budget']['allowed'])
                    self.assertEqual(prepared['budget']['mode'], 'external-self-confirmation')
                    nonce = prepared['preparation_nonce']
                    self.assertFalse(request(0, 'start')['ok'])
                    self.assertFalse(request(0, 'start', nonce='wrong')['ok'])
                    # Same server, different connection: it cannot obtain or use the owned nonce.
                    with connect(f'ws://127.0.0.1:{ports[0]}/setup',
                                 origin=f'http://127.0.0.1:{ports[0]}', proxy=None) as foreign:
                        foreign_hello = json.loads(foreign.recv(timeout=3))
                        self.assertNotIn('preparation_nonce', foreign_hello)
                        foreign.send(json.dumps({'action': 'start', 'token': foreign_hello['token'], 'nonce': nonce}))
                        self.assertFalse(json.loads(foreign.recv(timeout=3))['ok'])
                    with patch('api_budget.EXTERNAL_PRICE_EXPIRES_AT', None):
                        unknown = request(0, 'start', nonce=nonce)
                        self.assertFalse(unknown['ok'])
                        self.assertEqual(unknown['budget']['reason'], 'price_unknown')
                    with patch('api_budget._now', return_value=now + timedelta(minutes=2)):
                        expired = request(0, 'start', nonce=nonce)
                        self.assertFalse(expired['ok'])
                        self.assertEqual(expired['budget']['reason'], 'price_expired')
                    self.assertEqual(seen, [])
                    self.assertTrue(request(0, 'cancel')['ok'])
                    self.assertFalse(request(0, 'start', nonce=nonce)['ok'])
                    next_prepared = request(0, 'prepare', settings(**chosen))
                    self.assertTrue(next_prepared['ok'])
                    self.assertNotEqual(next_prepared['preparation_nonce'], nonce)
                    self.assertFalse(request(0, 'start', nonce=nonce)['ok'])

                    # Separate servers share a lock and cannot both spend the one reservation.
                    other = request(1, 'prepare', settings(**chosen))
                    self.assertTrue(other['ok'])
                    barrier, replies = threading.Barrier(2), [None, None]
                    nonces = [next_prepared['preparation_nonce'], other['preparation_nonce']]
                    def compete(index):
                        barrier.wait(timeout=3)
                        replies[index] = request(index, 'start', nonce=nonces[index])
                    contenders = [threading.Thread(target=compete, args=(n,)) for n in range(2)]
                    for contender in contenders: contender.start()
                    for contender in contenders:
                        contender.join(5)
                        self.assertFalse(contender.is_alive())
                    self.assertEqual(sum(reply['ok'] for reply in replies), 1)
                    self.assertTrue(entered.wait(3))
                    winner = next(n for n in range(2) if replies[n]['ok'])
                    loser = 1 - winner
                    self.assertFalse(request(loser, 'start', nonce=nonces[loser])['ok'])
                    self.assertTrue(request(loser, 'cancel')['ok'])
                    release.set()
                    servers[winner].setup.thread.join(5)
                    self.assertFalse(servers[winner].setup.thread.is_alive())
                    self.assertEqual(len(seen), 1)
                    self.assertEqual(seen[0], ('gpt-live-1', 'harema', 'gpt-6-luna', 300, 420, True, True,
                                               'synthetic-key\n'))
                    self.assertEqual(observed_stop, [(True, True)])
                    self.assertTrue(servers[winner].setup.result['budget_recorded'])
                    self.assertFalse(request(winner, 'start', nonce=nonces[winner])['ok'])
                    self.assertTrue(request(winner, 'reset')['ok'])
                    again = request(winner, 'prepare', settings(**chosen))
                    self.assertTrue(again['ok'])
                    self.assertFalse(again['budget']['allowed'])
                    self.assertEqual(again['budget']['reason'], 'already_used')
                    self.assertFalse(request(winner, 'start', nonce=again['preparation_nonce'])['ok'])
                    self.assertTrue(request(winner, 'cancel')['ok'])
                    after = json.loads((directory / 'ledger.json').read_text())
                    self.assertEqual(after['attempts'][0], before['attempts'][0])
                    self.assertEqual(after['reconciliation'], before['reconciliation'])
                    self.assertEqual(len(after['attempts']), len(before['attempts']) + 1)
                    self.assertTrue((directory / 'reconciliation-pending').is_file())
                    self.assertTrue((directory / 'plan-pending').is_file())
                    self.assertFalse(ledgers[0].snapshot()['allowed'])
                finally:
                    release.set()
                    for server in servers: server.shutdown()
                    for thread in threads:
                        thread.join(5)
                        self.assertFalse(thread.is_alive())

            # Independent captured settings and the fixed expiry remain checked
            # at both the runner and actual connector boundaries.
            isolated = api_setup.TrialSetup(self.mock_console(), key_store=self.store,
                                            budget_ledger=api_budget.BudgetLedger(self.root / 'late-budget'))
            values = settings(**chosen)
            with patch('api_budget._now', return_value=now):
                isolated.prepare('owner', values)
                values.update(model='mutated-after-prepare', external_cost_confirmed=False)
                self.assertTrue(api_budget.external_settings_approved(isolated.prepared[0]))
                isolated.prepared[0].budget_mode = None
                self.assertFalse(isolated.snapshot()['budget']['allowed'])
                with self.assertRaises(ValueError):
                    isolated.start('owner', nonce=isolated.preparation_nonce)
                isolated.prepared[0].budget_mode = api_budget.EXTERNAL_SELF_CONFIRMATION
            args, key_input, connector = isolated.prepared
            isolated.stop_event = threading.Event()
            with patch('api_budget._now', return_value=now + timedelta(minutes=2)), \
                    patch('api_setup.live_trial.run') as denied:
                isolated._run(args, key_input, connector)
                denied.assert_not_called()
            self.assertEqual(isolated.result['reason'], 'price-or-settings-unavailable')
            self.assertEqual(isolated.result['connection_attempts'], 0)
            args.external_cost_confirmed = False
            with patch('api_budget._now', return_value=now), patch('api_setup.live_trial.run') as denied:
                isolated._run(args, key_input, connector)
                denied.assert_not_called()
            self.assertEqual(isolated.result['reason'], 'price-or-settings-unavailable')
            self.assertEqual(isolated.result['connection_attempts'], 0)
            connector = Mock()
            def late_incoming(_options, **hooks):
                with self.assertRaises(RuntimeError):
                    hooks['adapter_factory']()
                return {'reason': 'incoming-timeout'}
            with patch('api_budget._now', return_value=now), \
                    patch('incoming_trial.run', side_effect=late_incoming):
                late_result = incoming_trial.run_authorized(args, 'synthetic-key', connector)
            connector.assert_not_called()
            self.assertEqual(late_result['connection_attempts'], 0)

            args.external_cost_confirmed = True
            with patch('api_budget._now', return_value=now + timedelta(minutes=2)), \
                    patch('incoming_trial.run', side_effect=late_incoming):
                late_result = incoming_trial.run_authorized(args, 'synthetic-key', connector)
            connector.assert_not_called()
            self.assertEqual(late_result['connection_attempts'], 0)
            adapter = SimpleNamespace(finalized=True, state='new', transport=SimpleNamespace(),
                                      usage_seconds=0, backend_usage=[], delegation_mode='responses')
            connector = Mock(return_value=adapter)
            def one_incoming(_options, **hooks):
                self.assertIs(hooks['adapter_factory'](), adapter)
                with self.assertRaises(RuntimeError):
                    hooks['adapter_factory']()
                return {'reason': 'incoming-timeout'}
            with patch('api_budget._now', return_value=now), \
                    patch('incoming_trial.run', side_effect=one_incoming):
                single_result = incoming_trial.run_authorized(args, 'synthetic-key', connector)
            self.assertEqual(connector.call_count, 1)
            self.assertEqual(single_result['connection_attempts'], 1)
            self.assert_beginner_payload_reaches_single_fake_connection(now)

        def assert_beginner_payload_reaches_single_fake_connection(self, now):
            """Send the real client fixture's owned-choice payload into public setup."""
            import incoming_trial
            from unittest.mock import Mock

            def find_node():
                bundled = Path('/home/user/_dev/HermesAgents/runtime/tools/node-26.12.1-linux-x64/bin/node')
                return str(bundled) if bundled.is_file() else (shutil.which('node') or shutil.which('node.exe'))
            with patch.object(Path, 'is_file', return_value=False), \
                    patch('shutil.which', side_effect=lambda name: 'C:/fixture/node.exe' if name == 'node.exe' else None):
                self.assertEqual(find_node(), 'C:/fixture/node.exe')
            node = find_node()
            self.assertTrue(node, 'Node is required for the actual client payload fixture')
            root = Path(__file__).resolve().parents[1]
            completed = subprocess.run([node, 'tools/check_budgetless_ui.cjs', '--emit-beginner'],
                                       cwd=root, capture_output=True, text=True, timeout=20, check=True)
            lines = [line.removeprefix('BEGINNER_CAPTURE=') for line in completed.stdout.splitlines()
                     if line.startswith('BEGINNER_CAPTURE=')]
            self.assertEqual(len(lines), 1)
            capture = json.loads(lines[0])
            self.assertEqual((capture['prepare']['action'], capture['start']['action']), ('prepare', 'start'))
            chosen = capture['prepare']['settings']
            self.assertFalse(chosen['private_proxy'])
            self.assertTrue(chosen['use_saved_key'])
            self.assertEqual(chosen['key'], '')
            ledger = api_budget.BudgetLedger(self.root / 'beginner-owned-budget')
            store = PrivateKeyStore(self.root / 'beginner-owned-key')
            self.addCleanup(store.close)
            store.save('synthetic-key')
            calls, attached, commands = [], [], []

            def connector(**options):
                calls.append(options)
                transport = app.MockLiveTransport()
                send = transport.send
                def capture_command(raw):
                    commands.append(json.loads(raw))
                    return send(raw)
                transport.send = capture_command
                adapter = app.OpenAILiveAdapter(transport)
                adapter.private_reflection_connect = lambda session_id: attached.append(session_id)
                return adapter

            def fake_incoming(_options, **hooks):
                self.assertFalse(hooks['private_proxy_admitted'])
                adapter = hooks['adapter_factory']()
                with self.assertRaisesRegex(RuntimeError, 'single incoming'):
                    hooks['adapter_factory']()
                peer = app.LiveMediaPeer(adapter_factory=lambda: adapter, wait_started=False,
                                         model=hooks['model'], voice=hooks['voice'],
                                         backend_model=hooks['backend_model'],
                                         private_proxy_enabled=hooks['private_proxy_admitted'])
                try:
                    self.assertTrue(peer.startup_ready.wait(3))
                    self.assertFalse(peer.reflection_selected)
                    self.assertIsNone(peer.reflection)
                    self.assertIsNone(adapter._private_reflection_connect)
                    # A later selected factory must not change the captured call.
                    adapter.private_reflection_connect = Mock(side_effect=AssertionError('unexpected attach'))
                    self.assertIsNone(adapter._private_reflection_connect)
                    session = next(x['session'] for x in commands if x['type'] == 'session.start')
                    self.assertEqual((session['model'], session['audio']['output']['voice'],
                                      session['delegation']['type'], session['delegation']['responses']['model'],
                                      session['delegation']['responses']['max_output_tokens']),
                                     ('gpt-live-1', 'harema', 'responses', 'gpt-6-luna', 1024))
                finally:
                    peer.close()
                return {'reason': 'incoming-timeout', 'channel_end_confirmed': False}

            def runner(args, **hooks):
                self.assertFalse(args.incoming_private_proxy)
                self.assertIsNone(hooks.get('private_budget'))
                key = hooks['stdin'].readline(8193).strip()
                return incoming_trial.run_authorized(args, key, connector, stop_event=hooks['stop_event'])

            port = app.lab.reserve_port(socket.SOCK_STREAM)
            origin = f'http://127.0.0.1:{port}'
            with patch('api_budget._now', return_value=now), \
                 patch('incoming_trial.run', side_effect=fake_incoming), \
                 patch('api_setup.live_trial.run', side_effect=runner), \
                 app.run_server(self.mock_console(), port, setup_key_store=store,
                                setup_history_store=ReceptionHistory(self.root / 'beginner-owned-history')) as server:
                server.setup.budget_ledger = ledger
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with connect(f'ws://127.0.0.1:{port}/setup', origin=origin, proxy=None) as ws:
                        token = json.loads(ws.recv(timeout=3))['token']
                        ws.send(json.dumps({'action': capture['prepare']['action'], 'token': token, 'settings': chosen}))
                        prepared = json.loads(ws.recv(timeout=3))
                        self.assertTrue(prepared['ok'])
                        self.assertFalse(prepared['private_proxy_selected'])
                        self.assertEqual(calls, [])
                        ws.send(json.dumps({'action': capture['start']['action'], 'token': token,
                                            'nonce': prepared['preparation_nonce']}))
                        self.assertTrue(json.loads(ws.recv(timeout=3))['ok'])
                        server.setup.thread.join(10)
                        self.assertFalse(server.setup.thread.is_alive())
                        self.assertEqual(server.setup.result['connection_attempts'], 1)
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(attached, [])
                        self.assertEqual(sum(item['type'] == 'session.start' for item in commands), 1)
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

        def test_public_paid_start_is_refused_without_connecting(self):
            from datetime import datetime, timezone
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            origin = f"http://127.0.0.1:{port}"
            with patch('api_budget._now', return_value=datetime(2026, 11, 16, 14, 59, 59, tzinfo=timezone.utc)), \
                 app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / "history")) as server:
                # This refusal test must never depend on the real ledger's
                # current authorization or touch it during a paid-start check.
                server.setup.budget_ledger = api_budget.BudgetLedger(self.root / 'unreconciled-budget')
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as ws:
                        hello = json.loads(ws.recv(timeout=3))
                        token = hello["token"]
                        self.assertFalse(hello["budget"]["allowed"])
                        self.assertEqual(hello["budget"]["reason"], "price_expired")
                        self.assertNotIn("attempts", hello["budget"])
                        ws.send(json.dumps({"token": token, "action": "prepare", "settings": settings()}))
                        prepared = json.loads(ws.recv(timeout=3))
                        self.assertTrue(prepared["ok"])
                        self.assertFalse(prepared["budget"]["allowed"])
                        self.assertEqual(prepared["budget"]["reason"], "external_confirmation_required")
                        with patch("api_setup.live_trial.run") as runner:
                            ws.send(json.dumps({"token": token, "action": "start"}))
                            reply = ws.recv(timeout=3)
                            self.assertFalse(json.loads(reply)["ok"])
                            self.assertNotIn("synthetic-key", reply)
                            runner.assert_not_called()
                        self.assertEqual(server.setup.phase, "prepared")
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

        def test_public_reconciliation_and_single_paid_admission_without_network(self):
            """Legacy public financial actions refuse without changing an isolated ledger.

            The single-admission, nonce, cancellation and expiry cases now run
            in test_external_self_confirmation using the supported contract.
            The historical name is retained for the published regression recipe.
            """
            from contextlib import ExitStack
            directory = self.root / 'budget-private'
            ledgers = [api_budget.BudgetLedger(directory), api_budget.BudgetLedger(directory)]
            prior = ledgers[0].begin('gpt-live-1', 'gpt-6-luna')
            ledgers[0].finish(prior, {'connection_attempts': 1, 'finalization': 'unconfirmed',
                                      'usage_seconds': 10, 'backend_usage': []})
            with ExitStack() as stack, patch('api_setup.live_trial.run') as runner:
                servers, sockets, threads = [], [], []
                try:
                    for n in range(2):
                        port = app.lab.reserve_port(socket.SOCK_STREAM)
                        server = stack.enter_context(app.run_server(self.mock_console(), port,
                            setup_key_store=PrivateKeyStore(self.root / f'keys-{n}'),
                            setup_history_store=ReceptionHistory(self.root / f'history-{n}')))
                        server.setup.budget_ledger = ledgers[n]
                        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                        threads.append(thread); servers.append(server)
                        ws = stack.enter_context(connect(f'ws://127.0.0.1:{port}/setup',
                                                        origin=f'http://127.0.0.1:{port}', proxy=None))
                        sockets.append((ws, json.loads(ws.recv(timeout=3))['token']))
                    def request(index, action, data=None):
                        ws, token = sockets[index]
                        body = {'action': action, 'token': token}
                        if data is not None: body['settings'] = data
                        ws.send(json.dumps(body)); raw = ws.recv(timeout=3)
                        self.assertNotIn('synthetic-key', raw)
                        return json.loads(raw)
                    before = {p.relative_to(directory): p.read_bytes() for p in directory.rglob('*') if p.is_file()}
                    with patch.object(servers[0].setup, 'reconcile_budget') as reconcile, \
                         patch.object(servers[0].setup, 'register_budget_plan') as register:
                        for action, data in (('reconcile-budget', self.budget_fixture(ledgers[0], history=[])),
                                             ('reconcile-budget', self.budget_fixture(ledgers[0])),
                                             ('reconcile-budget', self.aggregate_fixture(ledgers[0])),
                                             ('register-budget-plan', self.developer_plan_fixture())):
                            reply = request(0, action, data)
                            self.assertEqual(reply['action'], action)
                            self.assertFalse(reply['ok'])
                            self.assertEqual(reply['phase'], 'idle')
                        reconcile.assert_not_called()
                        register.assert_not_called()
                    chosen = dict(model='gpt-live-1', voice='harema', backend_model='gpt-6-luna', elapsed=300, usage=420)
                    for n in range(2): self.assertTrue(request(n, 'prepare', settings(**chosen))['ok'])
                    for n in range(2):
                        self.assertFalse(request(n, 'start')['ok'])
                        self.assertTrue(request(n, 'cancel')['ok'])
                    runner.assert_not_called()
                    self.assertEqual(before, {p.relative_to(directory): p.read_bytes()
                                              for p in directory.rglob('*') if p.is_file()})
                    self.assertEqual(json.loads((directory / 'ledger.json').read_text())['attempts'][0]['id'], prior)
                finally:
                    for server in servers: server.shutdown()
                    for thread in threads: thread.join(3); self.assertFalse(thread.is_alive())

        def test_setup_screen_asks_the_tray_to_register_the_phone_worker(self):
            # Wizard 3/5 on a PC without the phone worker: the button only passes
            # the request to the Windows tray (which asks the person itself), and
            # the package inventory is read again until the worker is there.
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            origin = f"http://127.0.0.1:{port}"
            worker = SimpleNamespace(release_reason=None, release_error=None)
            reads = []
            def inventory():
                reads.append(len(reads))
                return ("ready", worker) if len(reads) >= 2 else ("absent", None)
            def tray():
                with urlopen(f"http://127.0.0.1:{port}/tray-status", timeout=3) as reply:
                    return json.load(reply)
            with app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / "history")) as server:
                server.setup.budget_ledger = api_budget.BudgetLedger(self.root / 'enable-budget')
                server.setup.phone_package_status = "absent"
                server.setup.phone_enable_inventory = inventory
                server.setup.PHONE_RECHECK_SECONDS = 0.05
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with connect(f"ws://127.0.0.1:{port}/setup", origin=origin, proxy=None) as ws:
                        token = None
                        def send(action, **fields):
                            ws.send(json.dumps({"token": token, "action": action, **fields}))
                            return json.loads(ws.recv(timeout=3))
                        hello = json.loads(ws.recv(timeout=3))
                        token = hello["token"]
                        # Without the tray (Ubuntu, or a server started from a terminal) nothing is offered.
                        self.assertIsNone(hello["windows_phone_enable"])
                        self.assertFalse(send("enable-phone-reception")["ok"])
                        self.assertEqual(tray()["enable_phone"], 0)
                        self.assertEqual(send("status")["windows_phone_enable"], "available")
                        self.assertFalse(send("enable-phone-reception", settings={})["ok"])
                        reply = send("enable-phone-reception")
                        self.assertTrue(reply["ok"])
                        self.assertEqual(reply["windows_phone_enable"], "requested")
                        self.assertEqual(reads, [])
                        self.assertEqual(tray()["enable_phone"], 1)
                        self.assertEqual(tray()["enable_phone"], 1)
                        deadline = time.monotonic() + 5
                        while server.setup.phone_worker_factory is None and time.monotonic() < deadline:
                            time.sleep(0.05)
                        self.assertIs(server.setup.phone_worker_factory, worker)
                        reply = send("status")
                        self.assertEqual(reply["windows_phone_package"], "ready")
                        self.assertIsNone(reply["windows_phone_enable"])
                        self.assertFalse(send("enable-phone-reception")["ok"])
                        self.assertEqual(tray()["enable_phone"], 1)
                        self.assertEqual(len(reads), 2)
                finally:
                    server.shutdown()
                    thread.join(3)
                    self.assertFalse(thread.is_alive())

        def test_outdated_headset_registration_is_renewed_through_the_tray(self):
            # The registered headset was paired again: Windows has another device.
            # The screen only passes the request on; the tray asks the person.
            from windows_phone import device_check, headset_switch
            folder = self.root / "headset"
            folder.mkdir()
            targets = folder / "targets.json"
            def register(name):
                targets.write_text(json.dumps([{"id": name, "name": name}]), encoding="utf-8")
            register("old-headset")
            (folder / "state.json").write_text(json.dumps({"serial": 3, "disabled": [], "last": {
                "action": "off", "ok": True, "results": [{"name": "old-headset", "state": "missing"}]}}), encoding="utf-8")
            started = []
            switch = headset_switch.HeadsetSwitch(folder, run=started.append)
            asked, answers = [], [True]
            def outdated(ids):
                asked.append(ids)
                return answers[0]
            setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store)
            setup.headset_switch, setup.phone_worker_factory = switch, object()
            def state():
                return setup.snapshot()["phone_headset_outdated"]
            def checked(count):
                app.lab.wait_for(lambda: len(asked) == count and not any(
                    t.name == "headset-check" for t in threading.enumerate()), 5, "headset registration not checked")
            with patch.object(device_check, "headset_outdated", outdated):
                self.assertIsNone(state())
                self.assertRaises(ValueError, setup.request_phone_enable, "owner")
                self.assertEqual(setup.tray_phone_enable(), 0)  # The tray is there: checked once.
                checked(1)
                setup.tray_phone_enable()
                checked(1)
                self.assertEqual(asked, [["old-headset"]])
                self.assertEqual(state(), "available")
                setup.phase = "starting"
                self.assertEqual(state(), "standby")
                self.assertRaises(ValueError, setup.request_phone_enable, "owner")
                setup.phase = "idle"
                self.assertRaises(ValueError, setup.request_phone_enable, None)
                setup.request_phone_enable("owner")
                self.assertEqual(state(), "requested")
                self.assertEqual(setup.tray_phone_enable(), 1)
                # Refused or failed: the registration is the same, so it can be asked again.
                self.assertEqual(state(), "available")
                setup.tray_seen = None
                self.assertEqual(state(), "menu")
                # Renewed: the notice is gone without asking Windows again.
                register("new-headset-name")
                self.assertIsNone(state())
                checked(1)
                # Not connected, in order, or no clear answer: no notice.
                for answers[0] in (False, None):
                    setup._check_headset_registration()
                    self.assertIsNone(state())
                # A registered headset that is only not connected never asks Windows.
                setup._check_headset_later([])
                checked(3)
            self.assertEqual(started, [])

        def test_missing_or_second_phone_is_named_only_after_counting(self):
            from windows_phone import device_check, supervisor
            from windows_phone.normal_policy import NormalWorker
            counted = []
            for code, count, expected in ((2, 0, 0), (2, 1, None), (2, 2, 2), (2, None, None), (24, 0, None), (3, 0, None)):
                with self.subTest(code=code, count=count):
                    counted.clear()
                    class EndedSession:
                        def __init__(self, launch, seconds, stop):
                            self.admitted, self.finished = threading.Event(), threading.Event()
                            self.finished.set()
                            self.owner = SimpleNamespace(outcome=None, exit_confirmed=True, proxy_failure=False,
                                retention=None, child=SimpleNamespace(returncode=code))
                        def finalize(self):
                            return False
                    setup = api_setup.TrialSetup(self.mock_console(), key_store=self.store)
                    setup.budget_ledger = SimpleNamespace(phone_standby_allowed=lambda: True)
                    setup.stop_event, setup.phase, setup.phone_active_owner = threading.Event(), "starting", "owner"
                    args = SimpleNamespace(incoming_phone_factory=NormalWorker("fixture-only", ()), max_elapsed=None,
                                           incoming_conversation_timed=False, incoming_wait=5)
                    with patch.object(supervisor, "Session", EndedSession), \
                            patch.object(device_check, "phone_candidates", lambda: (counted.append(True), count)[1]):
                        setup._run_phone_standby_calls(args, api_setup.KeyInput("synthetic-key"), None)
                    self.assertEqual(setup.phase, "finished")
                    # The recorded reason stays what it was; the count is only added.
                    self.assertEqual((setup.result["reason"], setup.result["finalization"], setup.result["connection_attempts"]),
                                     ("cleanup-unconfirmed", "unconfirmed", 0))
                    self.assertEqual(setup.result.get("phone_candidates"), expected)
                    self.assertEqual(len(counted), int(code == 2))
        def test_reception_screen_icons_are_served_and_linked(self):
            """favicon.ico and apple-touch-icon.png come from make_icons.py and are linked by the page."""
            port = app.lab.reserve_port(socket.SOCK_STREAM)
            with app.run_server(self.mock_console(), port, setup_key_store=self.store,
                                setup_history_store=ReceptionHistory(self.root / 'icon-history')) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    page = urlopen(f'http://127.0.0.1:{port}/', timeout=3).read().decode()
                    self.assertIn('<link rel="icon" href="/favicon.ico"', page)
                    self.assertIn('<link rel="apple-touch-icon" href="/apple-touch-icon.png">', page)
                    for path, mime, head in (('/favicon.ico', 'image/x-icon', b'\0\0\1\0\3\0'),
                                             ('/apple-touch-icon.png', 'image/png', b'\x89PNG\r\n\x1a\n')):
                        with urlopen(f'http://127.0.0.1:{port}{path}', timeout=3) as response:
                            body = response.read()
                            self.assertEqual(response.headers['Content-Type'], mime)
                            self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
                        self.assertTrue(body.startswith(head), path)
                        self.assertEqual(body, (app.WEB / path[1:]).read_bytes())
                finally:
                    server.shutdown(); thread.join(3); self.assertFalse(thread.is_alive())
        def test_existing_projection_and_capability_checks(self):
            capability_checks(self)
            projection_and_thread_failure_checks(self)
            backend_usage_checks(self)

    unittest.main(verbosity=2)
