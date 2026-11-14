#!/usr/bin/env python3
"""Static real-module checks and synthetic lifecycle integration, never HFP."""
import sys
sys.dont_write_bytecode = True
from dataclasses import replace
import inspect
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import tarfile
import threading
import time
import unittest
from unittest.mock import patch

import check_poc as lab
import poc_server as app
from mobile_adapter import MobileEvents, MobileCallBinding
from mobile_profile import synthetic_profile, validate_prepared_module
import setup_mobile as setup
from trial_media import SyntheticHuman


def output(*args):
    return subprocess.check_output(args, env={**os.environ, "LC_ALL": "C"}, text=True)


def symbols(path, defined):
    rows = output("nm", "-D", "-P", "--defined-only" if defined else "--undefined-only", str(path)).splitlines()
    return {row.split()[0].replace("@@", "@"): row.split()[1] for row in rows if len(row.split()) >= 2}


class MobileStaticTests(unittest.TestCase):
    def test_real_package_source_runtime_abi_marker_and_imports_without_loading(self):
        prepared = validate_prepared_module()
        for name, digest in setup.ASSETS.items():
            self.assertEqual(setup.sha(setup.DOWNLOADS / name), digest)
        module = setup.DEST / "modules/chan_mobile.so"
        receipt = json.loads((setup.DEST / "receipt.json").read_text())
        self.assertEqual(receipt["module_sha256"], setup.sha(module))
        self.assertEqual(prepared["module_sha256"], receipt["module_sha256"])
        self.assertFalse(prepared["module_loaded"])
        self.assertEqual(receipt["mobile_source_sha256"], setup.sha(setup.DEST / "source/chan_mobile.c"))
        self.assertEqual(receipt["package_version"], setup.VERSION)
        self.assertFalse(receipt["dsc_signature_verified"])
        with setup.deb_files(setup.DOWNLOADS / setup.MOBILE_DEB) as archive:
            self.assertEqual(module.read_bytes(), archive.extractfile(setup.MODULE_MEMBER).read())
        core = setup.PRIVATE / "downloads/asterisk_1%3a22.5.2~dfsg+~cs6.15.60671435-1_amd64.deb"
        self.assertEqual(setup.sha(core), "5f3f1ba3c3f8557eb40cb136bfac735c33c3f6c8310b9008d9481f8b81561ce9")
        with setup.deb_files(core) as archive:
            self.assertEqual(lab.ASTERISK.read_bytes(), archive.extractfile("./usr/sbin/asterisk").read())
        rules = (setup.DEST / "source/debian/rules").read_text()
        with tarfile.open(setup.DOWNLOADS / (setup.STEM + ".orig.tar.xz")) as archive:
            self.assertEqual((setup.DEST / "source/chan_mobile.c").read_bytes(),
                             archive.extractfile("asterisk-22.5.2/addons/chan_mobile.c").read())
        with tarfile.open(setup.DOWNLOADS / (setup.STEM + "-1.debian.tar.xz")) as archive:
            self.assertEqual(rules, archive.extractfile("debian/rules").read().decode())
        self.assertIn("Version: " + setup.VERSION, (setup.DEST / "package-control.txt").read_text())
        self.assertTrue((setup.DEST / "source/debian/changelog").read_text().startswith("asterisk (" + setup.VERSION + ")"))
        self.assertEqual((setup.DEST / "source/upstream-version").read_text().strip(), "22.5.2")
        self.assertIn(".buildopt_sum = AST_BUILDOPT_SUM", (setup.DEST / "source/module.h").read_text())
        abi = re.search(r"^SAVED_ABI_HASH = ([0-9a-f]{32})$", rules, re.M).group(1)
        self.assertIn("ADDONS_ENABLE += chan_mobile chan_ooh323", rules)
        for path in (module, lab.ASTERISK, lab.MODULES / "app_audiosocket.so"):
            self.assertIn(abi.encode(), path.read_bytes())
        self.assertIn("ELF64", output("readelf", "-h", str(module)))
        self.assertRegex(output("readelf", "-h", str(module)), r"Type:\s+DYN")
        self.assertIn("Advanced Micro Devices X86-64", output("readelf", "-h", str(module)))
        needed = re.findall(r"\(NEEDED\).*?\[(.*?)\]", output("readelf", "-d", str(module)))
        self.assertEqual(set(needed), {"libbluetooth.so.3", "libc.so.6"})
        libraries = [Path("/usr/lib/x86_64-linux-gnu/libbluetooth.so.3").resolve(),
                     Path("/usr/lib/x86_64-linux-gnu/libc.so.6").resolve()]
        exports = symbols(lab.ASTERISK, True)
        for library in libraries:
            self.assertTrue(library.is_file())
            exports.update(symbols(library, True))
        imports = {name for name, kind in symbols(module, False).items() if kind == "U"}
        self.assertTrue({"ast_module_register", "ast_module_unregister", "ast_channel_register", "hci_open_dev"} <= imports)
        self.assertEqual(imports - exports.keys(), set(), "unresolved strong imports or symbol versions")
        source = (setup.DEST / "source/chan_mobile.c").read_text()
        self.assertIn('#define MBL_CONFIG "chan_mobile.conf"', source)
        self.assertIn('#define MBL_CONFIG_OLD "mobile.conf"', source)
        load = source[source.index("static int load_module(void)\n{"):]
        self.assertLess(load.index("hci_open_dev"), load.index("mbl_load_config"))
        self.assertIn("AST_MODULE_SUPPORT_EXTENDED", load)
        self.assertFalse((lab.MODULES / "chan_mobile.so").exists())
        print("MOBILE_STATIC:", {"module_sha256": setup.sha(module), "package": setup.VERSION,
              "abi_marker": abi, "strong_imports_resolved_statically": len(imports),
              "dependency_files": [{"path": str(p), "sha256": setup.sha(p)} for p in libraries],
              "module_loaded": False, "hfp_sco": "not-tested"})

    def test_incoming_profile_joins_same_audiosocket_route_and_stays_noload(self):
        profile = synthetic_profile()
        files = profile.files()
        self.assertEqual(files["extensions.conf"], lab.audiosocket_dialplan(
            profile.audio_port, profile.call_record_id, "denwamate-mobile-in", "s"))
        self.assertIn("context=denwamate-mobile-in", files["chan_mobile.conf"])
        self.assertIn("sms=no", files["chan_mobile.conf"])
        self.assertIn("autoload=no\nnoload=chan_mobile.so\n", files["modules.conf"])
        self.assertNotRegex("\n".join(files.values()), r"Dial\(|MobileSendSMS")
        self.assertNotIn("\nload=chan_mobile.so\n", files["modules.conf"])
        for name, text in files.items():
            self.assertEqual((setup.DEST / "synthetic-profile" / name).read_text(), text)
        with tempfile.TemporaryDirectory(prefix="mobile-config-", dir=lab.PRIVATE / "runs") as temp:
            directory = Path(temp)
            lab.config(directory, 19092, 21000, profile.audio_port)
            module_config = (directory / "etc/modules.conf").read_text()
            self.assertIn("autoload=no\nnoload=chan_mobile.so\n", module_config)
            self.assertNotIn("\nload=chan_mobile.so\n", module_config)
            invalid = [replace(profile, device_id="general"), replace(profile, adapter_id="x\nload=chan_mobile.so"),
                       replace(profile, device_address="bad"), replace(profile, rfcomm_port=True),
                       replace(profile, audio_port=0), replace(profile, call_record_id="bad")]
            for candidate in invalid:
                with self.assertRaises(ValueError): candidate.write(directory / "rejected")
                self.assertFalse((directory / "rejected").exists())


class MobileLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mobile-boundary-", dir=lab.PRIVATE / "runs")
        self.addCleanup(self.temp.cleanup)
        self.console = app.Console(Path(self.temp.name))
        self.human = None
        self.addCleanup(self.close_console)
        self.console.action({"action": "start"})
        lab.wait_for(lambda: self.console.state == "mock-ai", 12, "common synthetic media startup failed")
        self.mobile = MobileEvents()
        for event in ("connected", "incoming", "answered", "audio-connected"):
            self.mobile.event(event)
        self.binding = self.bind()

    def bind(self):
        call = self.console.call
        return MobileCallBinding(self.mobile, self.console, call["call_record_id"], "Mobile/synthetic_phone-0001",
                                 self.mobile.generation, media_ready=True)

    def event(self, event, binding=None, **replace_tokens):
        binding = binding or self.binding
        tokens = {"call_record_id": binding.call_record_id, "channel_id": binding.channel_id,
                  "generation": binding.generation, **replace_tokens}
        return binding.event(event, **tokens)

    def close_console(self):
        if self.human:
            self.human.close()
        self.console.close()

    def media(self):
        return dict(part.split("=", 1) for part in lab.send_control(self.console.call["control_port"], "MEDIA").split())

    def assert_media_gated(self):
        ai = self.console.call["ai"]
        lab.wait_for(lambda: ai.ai.state in {"closed", "finalization-unconfirmed"}, 3, "old AI did not finalize")
        before = self.media()
        self.assertEqual((before["media_available"], before["queued_input"]), ("false", "0"))
        lab.wait_for(lambda: int(self.media()["media_rejected_frames"]) > int(before["media_rejected_frames"]) + 5,
                     2, "continuing synthetic input was not rejected after media loss")
        after = self.media()
        self.assertEqual((after["ai_forwarded"], after["human_forwarded"]),
                         (before["ai_forwarded"], before["human_forwarded"]))
        self.assertFalse(ai.active)
        self.assertEqual(self.binding.snapshot()["owner"], "none")
        self.assertEqual(self.binding.snapshot()["cellular_call_continuity"], "unconfirmed")
        self.assertTrue(self.binding.gate_confirmed)

    def test_audio_loss_control_reconnect_channel_end_and_new_call_do_not_revive_old_media(self):
        self.console.action({"action": "handoff"})  # Normal media + failed preparation retains AI.
        self.assertTrue(self.console.call["ai"].active)
        self.event("audio-disconnected")
        self.assert_media_gated()
        self.assertEqual(self.binding.snapshot()["control_state"], "connected-observed")
        self.event("disconnected")
        self.assertEqual(self.mobile.generation, 1)
        self.mobile.event("reconnected")
        with self.assertRaises(ValueError): self.event("audio-connected", generation=1)
        self.assertFalse(self.binding.healthy)
        # A new-generation call can be observed before the retired channel's
        # terminal notification arrives. That notification owns only the old call.
        for event in ("incoming", "answered", "audio-connected"):
            self.mobile.event(event)
        current_mobile = self.mobile.snapshot()
        self.event("channel-ended")
        self.assertEqual(self.mobile.snapshot(), current_mobile)
        summary = self.console.summary["mobile_observation"]
        self.assertEqual(summary["call_state"], "channel-ended-observed")
        self.assertEqual(summary["cellular_call_end"], "unconfirmed")
        self.assertEqual(summary["phone_local_audio_restored"], "unconfirmed")
        self.assertTrue(summary["local_resources_released"])
        self.assertEqual(summary["owner"], "none")
        self.console.action({"action": "start"})
        lab.wait_for(lambda: self.console.state == "mock-ai", 12, "new synthetic call failed")
        with self.assertRaises(ValueError):
            MobileCallBinding(self.mobile, self.console, self.console.call["call_record_id"],
                              "Mobile/synthetic_phone-0001", self.mobile.generation)
        self.assertNotIn("mobile_binding", self.console.call)
        new_binding = self.bind()
        self.assertNotEqual(new_binding.call_record_id, self.binding.call_record_id)
        with self.assertRaises(ValueError): self.event("disconnected")
        for replacements in ({"channel_id": "Mobile/other-0001"}, {"generation": 0}, {"call_record_id": "old"}):
            with self.assertRaises(ValueError): self.event("disconnected", new_binding, **replacements)
        self.assertTrue(self.console.call["ai"].active and new_binding.healthy)

    def test_mobile_audio_loss_linearizes_with_greeting_completion(self):
        self.event("channel-ended")
        self.assertEqual(self.mobile.state, "idle")
        for event in ("incoming", "answered", "audio-connected"):
            self.mobile.event(event)
        reached, release, resumed, loss_done = (threading.Event() for _ in range(4))
        failures = []
        original_monitor = app.Console.monitor
        lines, first = inspect.getsourcelines(original_monitor)
        transition = first + next(i for i, line in enumerate(lines) if 'self.state = "mock-ai"' in line)
        def held_monitor(console, call):
            pending = False
            def trace(frame, event, arg):
                nonlocal pending
                if frame.f_code is original_monitor.__code__ and event == "line":
                    if frame.f_lineno == transition:
                        pending = True
                        reached.set()
                        if not release.wait(5):
                            raise AssertionError("greeting transition was not released")
                    elif pending:
                        resumed.set()
                        pending = False
                return trace
            sys.settrace(trace)
            try:
                original_monitor(console, call)
            finally:
                sys.settrace(None)
        def lose_audio():
            try:
                self.event("audio-disconnected")
            except Exception as error:
                failures.append(error)
            finally:
                loss_done.set()
        loss_thread = None
        with patch.object(app.Console, "monitor", held_monitor):
            try:
                self.console.action({"action": "start"})
                call = self.console.call
                lab.wait_for(lambda: call["ai"].packets > 1, 3, "early common media missing")
                self.assertEqual(self.console.state, "greeting")
                self.binding = self.bind()
                self.assertTrue(reached.wait(8), "greeting completion was not reached")
                # If the monitor owns the lock, loss must serialize after it.
                # Otherwise deliver loss before the pending state assignment.
                unlocked = self.console.lock.acquire(blocking=False)
                if unlocked:
                    self.console.lock.release()
                loss_thread = threading.Thread(target=lose_audio)
                loss_thread.start()
                if unlocked:
                    self.assertTrue(loss_done.wait(3), "mobile loss did not finish")
                release.set()
                self.assertTrue(resumed.wait(3), "monitor did not resume")
                self.assertTrue(loss_done.wait(3), "serialized mobile loss did not finish")
                loss_thread.join(timeout=3)
                self.assertFalse(loss_thread.is_alive())
                self.assertEqual(failures, [])
                self.assertEqual(self.console.status()["state"], "mobile-media-lost")
                self.assert_media_gated()
            finally:
                release.set()
                if loss_thread:
                    loss_thread.join(timeout=3)

    def test_control_loss_after_human_handoff_gates_both_routes_without_ai_resume(self):
        self.human = SyntheticHuman(self.console.human)
        lab.wait_for(lambda: self.console.human.status()["ready"], 2, "synthetic human missing")
        self.console.action({"action": "handoff"})
        self.assertEqual((self.console.state, self.binding.owner), ("human", "human"))
        self.event("disconnected")
        self.assert_media_gated()
        self.assertEqual(self.console.state, "mobile-media-lost")
        self.mobile.event("reconnected")
        with self.assertRaises(ValueError): self.event("audio-connected", generation=1)
        self.assertFalse(self.console.call["ai"].active)

    def test_audio_loss_during_failed_preparation_does_not_restore_ai_state(self):
        entered, release = threading.Event(), threading.Event()
        errors = []
        def prepare():
            entered.set()
            if not release.wait(3): raise AssertionError("test preparation release missing")
            return False
        def handoff():
            try: self.console.action({"action": "handoff"})
            except Exception as error: errors.append(error)
        with patch.object(self.console.human, "prepare", side_effect=prepare):
            thread = threading.Thread(target=handoff)
            thread.start()
            try:
                self.assertTrue(entered.wait(2))
                self.event("audio-disconnected")
            finally:
                release.set()
                thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.console.state, "mobile-media-lost")
        self.assert_media_gated()

    def test_unconfirmed_media_queue_gate_stops_local_relay_without_phone_end_claim(self):
        send = lab.send_control
        bridge = self.console.call["bridge"]
        def fail_gate(port, command):
            if command == "MEDIA_LOST": raise OSError("synthetic control loss")
            return send(port, command)
        with patch.object(lab, "send_control", side_effect=fail_gate):
            snapshot = self.event("audio-disconnected")
        self.assertFalse(snapshot["local_media_gate_confirmed"])
        self.assertIsNotNone(bridge.poll())
        self.assertEqual(snapshot["cellular_call_end"], "unconfirmed")


class StartupPortTests(unittest.TestCase):
    def test_common_engine_does_not_reuse_released_tcp_port_suggestions(self):
        # Deterministically occupy the old reserve-close-bind suggestion. The
        # real Rust listeners must instead keep their own kernel-selected ports.
        with tempfile.TemporaryDirectory(prefix="mobile-startup-", dir=lab.PRIVATE / "runs") as temp:
            console = app.Console(Path(temp))
            original = lab.reserve_port
            with socket.socket() as occupied:
                occupied.bind(("127.0.0.1", 0))
                occupied.listen()
                tcp_suggestions = []
                def suggest(kind):
                    if kind == socket.SOCK_STREAM:
                        tcp_suggestions.append(occupied.getsockname()[1])
                        return occupied.getsockname()[1]
                    return original(kind)
                try:
                    with patch.object(lab, "reserve_port", side_effect=suggest):
                        console.action({"action": "start"})
                    self.assertEqual(tcp_suggestions, [])
                    call = console.call
                    self.assertNotEqual(call["control_port"], occupied.getsockname()[1])
                    audio_port = int(re.search(r",127\.0\.0\.1:(\d+)\)",
                                              (call["directory"] / "etc/extensions.conf").read_text()).group(1))
                    self.assertNotIn(audio_port, {call["control_port"], occupied.getsockname()[1]})
                    lab.wait_for(lambda: call["ai"].packets > 5, 3, "newly allocated listeners did not carry media")
                finally:
                    console.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
