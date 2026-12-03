#!/usr/bin/env python3
"""Exercise the public single-trial runner with real local WS/SIP/RTP only."""
import sys
sys.dont_write_bytecode = True
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import struct
import threading
import time
import unittest
from unittest.mock import Mock, patch

import live_trial
import poc_server as app
from live_transport import BoundedWebSocketTransport
from speech_media import load_clip, match_waveform


class TrialMediaTests(unittest.TestCase):
    def arguments(self, *extra, elapsed="15"):
        return ["--live", "--media", "sip", "--model", "fixture-model", "--voice", "fixture-voice",
                "--max-elapsed", elapsed, "--max-usage-seconds", "1000",
                "--budget-condition", "synthetic test only", "--key-stdin", *extra]

    def execute(self, argv, server=None, *, stop=None, observer=None, reject=False):
        connections, adapters, consoles, calls = [], [], [], []
        def connector(**options):
            connections.append(options)
            self.assertTrue(options["allow_network"])
            self.assertEqual(options["api_key"], "synthetic-runner-only")
            if reject:
                raise OSError("synthetic startup rejection")
            ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{server.port}/v1/live/sessions")
            ai.transport = BoundedWebSocketTransport(ai.transport)
            adapters.append(ai)
            return ai
        def observe(stage, console):
            if not consoles:
                consoles.append(console)
            if console.call and not calls:
                calls.append(console.call)
            if observer:
                observer(stage, console)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = live_trial.main(argv, connector=connector, stdin=io.StringIO("synthetic-runner-only\n"),
                                   stop_event=stop, observer=observe)
        self.assertNotIn("synthetic-runner-only", out.getvalue() + err.getvalue())
        result = json.loads(out.getvalue().splitlines()[-1])
        self.assertLessEqual(len(connections), 1)
        for console in consoles:
            self.assertTrue(console.closed)
            self.assertFalse(console.human.thread.is_alive())
            self.assertFalse(console.workspace.exists())
            peer = console.trial_peer
            if peer:
                for thread in (peer.thread, peer.sender, peer.receiver, peer.finalizer, peer.transport.thread):
                    self.assertFalse(thread.is_alive())
        for call in calls:
            self.assertIsNotNone(call["asterisk"].poll())
            self.assertIsNotNone(call["bridge"].poll())
            self.assertEqual(result["identifiers"], {"call_record_id": call["call_record_id"],
                                                    "sip_call_id": call["call_id"],
                                                    "live_session_id": call["ai"].ai.session_id,
                                                    "ai_segment_id": call["ai"].ai.ai_segment_id})
        self.assertNotIn("transcript_fragments", out.getvalue())
        self.assertNotIn("遅着の模擬文字", out.getvalue() + err.getvalue())
        return code, result, connections

    def test_sip_dry_run_and_incomplete_conditions_have_no_sockets_or_processes(self):
        import trial_media
        connector = Mock()
        with patch.object(trial_media, "TrialConsole", side_effect=AssertionError("unexpected local startup")):
            result = live_trial.run(live_trial.parser().parse_args(["--media", "sip"]), connector=connector)
            self.assertEqual(result["network_connections"], 0)
            for missing in ("--model", "--voice", "--max-elapsed", "--max-usage-seconds", "--budget-condition", "--key-stdin"):
                args = self.arguments()
                at = args.index(missing)
                del args[at:at + (1 if missing == "--key-stdin" else 2)]
                with self.subTest(missing=missing), self.assertRaises(ValueError):
                    live_trial.run(live_trial.parser().parse_args(args), connector=connector)
            connector.assert_not_called()

    def test_same_cli_route_has_real_bidirectional_speech_and_gated_synthetic_handoff(self):
        server = app.LoopbackLiveServer("prompt")
        stop = threading.Event()
        observed = {"caller": [], "input": [], "human": [], "gated": None, "human_at": None}
        startup = []
        original_send = server.engine.send
        def commands(message):
            event = json.loads(message)
            if event["type"] == "session.start":
                startup.append(event["session"])
            original_send(message)
        server.engine.send = commands
        def observe(stage, console):
            if console.call is None:
                return
            peer, caller = console.call["ai"], console.call["caller"]
            if console.state == "mock-ai":
                observed["caller"] = [frame for _, frame in list(caller.received) if len(frame) == 160]
                observed["input"] = [struct.unpack("<" + "h" * (len(pcm)//2), pcm) for _, pcm in list(server.engine.inputs)]
            if console.state == "human":
                if observed["human_at"] is None:
                    observed["human_at"] = time.monotonic()
                    observed["gated"] = (peer.input_sent, peer.output_to_bridge_bytes)
                observed["human"] = caller.samples(observed["human_at"])
                if time.monotonic() - observed["human_at"] > 0.4:
                    self.assertEqual((peer.input_sent, peer.output_to_bridge_bytes), observed["gated"])
                    self.assertFalse(peer.active)
                    stop.set()
            if stage == "stopping":
                with self.assertRaises(ValueError):
                    app.run_server(console, 0)  # This engine cannot expose a live UI.
        try:
            code, result, connections = self.execute(self.arguments("--handoff-after", "9", "--synthetic-human"),
                                                     server, stop=stop, observer=observe)
            self.assertEqual(code, 0, result)
            self.assertEqual(result["reason"], "interrupted")
            self.assertEqual(result["finalization"], "closed")
            self.assertEqual(result["handoff"], "synthetic-human-media")
            self.assertTrue(result["sip_bye_confirmed"])
            self.assertEqual(result["connector_kind"], "injected-test")
            self.assertEqual(result["real_ai_quality"], "not-evaluated")
            self.assertEqual(len(connections), 1)
            self.assertEqual((startup[0]["model"], startup[0]["audio"]["output"]["voice"]), ("fixture-model", "fixture-voice"))
            incoming = match_waveform(load_clip("caller"), observed["input"])
            outgoing = match_waveform(load_clip("prompt"), observed["caller"])
            self.assertGreater(min(incoming), 0.97, incoming)
            self.assertGreater(min(outgoing), 0.97, outgoing)
            self.assertGreater(app.lab.strength(observed["human"], 900), 1800)
            media = result["media_observation"]
            self.assertGreater(int(media["first_forward_ms"]), 0)
            self.assertEqual(int(media["greeting_sent_ms"]), 0)  # no fixed WAV in Live
            self.assertEqual(list(server.commands).count("session.commentary.append"), 1)
            self.assertEqual(startup[0]["input"][0]["role"], "developer")
            self.assertEqual(result["input_dropped"], 0)
            self.assertGreater(result["output_to_bridge_bytes"], 0)
            gaps = [b[0]-a[0] for a, b in zip(list(server.engine.inputs), list(server.engine.inputs)[1:])]
            self.assertTrue(all(0.008 < gap < 0.080 for gap in gaps), (min(gaps), max(gaps)))
            self.assertGreater(result["synthetic_human_frames"]["sent"], 10)
            print("TRIAL_MEDIA_WAVEFORMS:", {"caller_to_ws": [round(x, 4) for x in incoming],
                  "ai_to_rtp": [round(x, 4) for x in outgoing], "input_gap_ms": [round(min(gaps)*1000, 2), round(max(gaps)*1000, 2)],
                  "elapsed_seconds": result["elapsed_seconds"]})
        finally:
            server.close()

    def test_unprepared_handoff_keeps_live_media_and_input(self):
        server = app.LoopbackLiveServer()
        stop, failed = threading.Event(), []
        def observe(stage, console):
            if stage != "poll":
                return
            if console.call and console.handoff.startswith("準備失敗"):
                peer = console.call["ai"]
                if not failed:
                    failed.append((time.monotonic(), peer.input_sent))
                if time.monotonic() - failed[0][0] > 0.3:
                    self.assertTrue(peer.active)
                    self.assertGreater(peer.input_sent, failed[0][1])
                    self.assertGreater(app.lab.strength(console.call["caller"].samples(time.monotonic()-0.25), 660), 1800)
                    stop.set()
        try:
            code, result, _ = self.execute(self.arguments("--handoff-after", "0", elapsed="9"), server,
                                           stop=stop, observer=observe)
            self.assertEqual(code, 0, result)
            self.assertTrue(failed)
            self.assertEqual(result["handoff"], "preparation-failed-ai-maintained")
            self.assertEqual(result["finalization"], "closed")
            self.assertTrue(result["sip_bye_confirmed"])
        finally:
            server.close()

    def test_usage_limit_closed_and_missing_final_event_stop_same_media_route(self):
        for final in (True, False, "delayed", "transport-closed"):
            with self.subTest(final=final):
                server = app.LoopbackLiveServer()
                timer = None
                if final == "delayed":
                    # The fixture normally closes its WebSocket after one
                    # second; leave it open long enough for a delayed event.
                    class ExtendedClosedWait:
                        def __init__(self): self.event = threading.Event()
                        def set(self): self.event.set()
                        def is_set(self): return self.event.is_set()
                        def wait(self, timeout=None): return self.event.wait(3)
                    server.closed_sent = ExtendedClosedWait()
                original = server.engine.send
                def usage(message):
                    nonlocal timer
                    event = json.loads(message)
                    if final is not True and event["type"] == "session.close":
                        server.engine.stop.set()
                        server.engine.emit({"type": "session.usage.updated", "usage": {"seconds": 1.5}})
                        if final == "delayed":
                            def complete():
                                server.engine.emit({"type": "session.closed", "usage": {"seconds": 2}})
                            timer = threading.Timer(1.3, complete)
                            timer.start()
                        elif final == "transport-closed":
                            server.abort()
                        return
                    original(message)
                    if event["type"] == "session.input_audio.append" and len(server.engine.inputs) == 5:
                        server.engine.emit({"type": "session.usage.updated", "usage": {"seconds": 1}})
                server.engine.send = usage
                args = self.arguments(elapsed="5")
                args[args.index("--max-usage-seconds")+1] = "1"
                try:
                    code, result, _ = self.execute(args, server)
                    self.assertEqual(result["reason"], "usage-limit")
                    closed = final is True or final == "delayed"
                    self.assertEqual(result["finalization"], "closed" if closed else "unconfirmed")
                    self.assertEqual(code, 0 if closed else 1)
                    if closed:
                        self.assertEqual(result["usage_seconds"], 2)
                    elif final is False:
                        self.assertEqual(result["usage_seconds"], 1.5)
                    self.assertTrue(result["sip_bye_confirmed"])
                    self.assertEqual(list(server.commands).count("session.start"), 1)
                    self.assertEqual(list(server.commands).count("session.close"), 1)
                finally:
                    if timer is not None:
                        timer.join(timeout=2)
                    server.close()

    def test_elapsed_limit_and_startup_rejection_are_single_attempt_and_cleanup(self):
        server = app.LoopbackLiveServer()
        try:
            # A 3 s cap left 0.75 s for cleanup and finished a few ms late; 4 s leaves 1 s.
            code, result, connections = self.execute(self.arguments(elapsed="4"), server)
            self.assertEqual(result["reason"], "elapsed-limit")
            self.assertEqual(len(connections), 1)
            self.assertTrue(result["sip_bye_confirmed"])
            self.assertEqual(result["finalization"], "closed")
            self.assertEqual(code, 0)
        finally:
            server.close()
        code, result, connections = self.execute(self.arguments(elapsed="5"), reject=True)
        self.assertEqual(code, 1)
        self.assertEqual(result["reason"], "startup-fault")
        self.assertEqual(len(connections), 1)
        self.assertFalse(result["sip_bye_confirmed"])

    def test_sip_end_failure_is_not_cli_success_when_live_finalization_is_closed(self):
        server, consoles = app.LoopbackLiveServer(), []
        def observe(stage, console):
            if not consoles:
                consoles.append(console)
        try:
            with patch.object(app.lab, "sip_bye", side_effect=OSError("synthetic missing SIP BYE response")):
                code, result, _ = self.execute(self.arguments(elapsed="3"), server, observer=observe)
            self.assertEqual(result["reason"], "elapsed-limit")
            self.assertEqual(result["finalization"], "closed")
            self.assertEqual(result["call_end_reason"], "end-unconfirmed")
            self.assertFalse(result["sip_bye_confirmed"])
            self.assertEqual(consoles[0].state, "fault")
            self.assertEqual(code, 1, result)
        finally:
            server.close()

    def test_interrupt_pending_sip_start_releases_partial_media(self):
        server, stop = app.LoopbackLiveServer(), threading.Event()
        entered, holder = threading.Event(), {}
        def held(*args, **kwargs):
            entered.set()
            if not holder["console"].cancel.wait(3):
                raise AssertionError("runner did not cancel pending SIP")
            raise InterruptedError("synthetic interrupted start")
        def observe(stage, console):
            holder["console"] = console
            if entered.is_set():
                stop.set()
        try:
            with patch.object(app.lab, "start_sip", side_effect=held):
                code, result, connections = self.execute(self.arguments(elapsed="6"), server, stop=stop, observer=observe)
            self.assertTrue(entered.is_set())
            self.assertEqual(result["reason"], "interrupted")
            self.assertEqual(len(connections), 1)
            self.assertEqual(result["finalization"], "closed")
            self.assertFalse(result["sip_bye_confirmed"])
        finally:
            server.close()

    def test_local_compile_failure_releases_human_endpoint_before_any_connector(self):
        peers = []
        original = app.BrowserPeer
        class ObservedHuman(original):
            def __init__(self):
                super().__init__()
                peers.append(self)
        compiler = Mock()
        compiler.wait.return_value = 1
        with patch.object(app, "BrowserPeer", ObservedHuman), patch.object(
                app.subprocess, "Popen", return_value=compiler) as spawn:
            code, result, connections = self.execute(self.arguments(elapsed="5"), reject=True)
        self.assertEqual(spawn.call_count, 1)
        self.assertEqual(spawn.call_args.args[0][0], str(app.lab.RUSTC))
        compiler.wait.assert_called_once_with(timeout=90)
        self.assertEqual(code, 1)
        self.assertEqual(result["reason"], "error")
        self.assertFalse(connections)
        self.assertEqual(result["connection_attempts"], 0)
        self.assertEqual(len(peers), 1)
        self.assertFalse(peers[0].thread.is_alive())
        self.assertEqual(peers[0].sock.fileno(), -1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
