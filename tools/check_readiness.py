#!/usr/bin/env python3
"""Check diagnostic interpretation, not hardware compatibility."""
import sys
sys.dont_write_bytecode = True
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from probe_readiness import PRIVATE, report
from mobile_adapter import MobileEvents


class ReadinessMeaningTests(unittest.TestCase):
    def test_mobile_local_event_adapter_disconnect_and_reconnect(self):
        mobile = MobileEvents()
        for event, expected in (("connected", "idle"), ("incoming", "ringing"),
                                ("answered", "answered"), ("audio-connected", "audio-connected"),
                                ("audio-disconnected", "answered"), ("audio-connected", "audio-connected"),
                                ("disconnected", "disconnected"), ("reconnected", "idle")):
            self.assertEqual(mobile.event(event)["state"], expected)
        self.assertEqual(mobile.snapshot()["generation"], 1)
        with self.assertRaises(ValueError): mobile.event("audio-connected")
        self.assertEqual(mobile.snapshot()["state"], "idle")
        mobile.event("incoming"); mobile.event("answered"); mobile.event("call-ended")
        self.assertEqual(mobile.snapshot()["state"], "idle")

    def test_presence_does_not_promote_untried_gate(self):
        actual = report({"platform": "Linux", "release": "synthetic WSL2", "wsl2_observed": True,
                         "bluetooth_controllers": 1, "audio_device_directory": True, "bluez_cli_present": True,
                          "chan_mobile_module_present": True, "usbipd_cli_present": True})
        for gate in ["fixed_hgw", "mobile_bluetooth", "human_headset"]:
            self.assertEqual(actual["gates"][gate]["status"], "not-tested")
        self.assertEqual(actual["gates"]["windows_wsl2"]["status"], "prerequisite-observed-only")
        self.assertEqual(actual["gates"]["openai_live"]["status"], "not-authorized-or-tested-here")
        staged = report({**actual["observed"], "chan_mobile_staged_separately": True})
        self.assertTrue(staged["gates"]["mobile_bluetooth"]["module_staged_not_loaded"])
        self.assertEqual(staged["gates"]["mobile_bluetooth"]["status"], "not-tested")

    def test_missing_local_devices_do_not_delete_required_paths(self):
        actual = report({"platform": "Linux", "release": "synthetic", "wsl2_observed": False,
                         "bluetooth_controllers": 0, "audio_device_directory": False, "bluez_cli_present": False,
                         "chan_mobile_module_present": False, "usbipd_cli_present": False})
        self.assertEqual(set(actual["gates"]), {"fixed_hgw", "mobile_bluetooth", "human_headset", "openai_live", "windows_wsl2"})
        self.assertFalse(actual["gates"]["mobile_bluetooth"]["controller_visible"])
        self.assertFalse(actual["gates"]["human_headset"]["device_directory_present"])

    def test_existing_incomplete_runtime_is_not_reinstalled(self):
        packages = PRIVATE / 'packages'
        packages.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='setup-fixture-', dir=packages) as name:
            root = Path(name)
            runtime = root / 'existing-runtime'
            runtime.mkdir()
            sentinel = runtime / 'do-not-replace'
            sentinel.write_text('preserved')
            shims = root / 'bin'
            shims.mkdir()
            apt = shims / 'apt-get'
            apt.write_text('#!/bin/sh\necho SYNTHETIC_APT_CALLED >&2\nexit 97\n')
            apt.chmod(0o755)
            env = dict(os.environ, DENWAMATE_PRIVATE=str(root), DENWAMATE_RUNTIME=str(runtime),
                       PATH=str(shims) + os.pathsep + os.environ['PATH'])
            script = Path(__file__).with_name('setup_poc.sh')
            result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 1)
            self.assertIn('Existing private runtime is incomplete or incompatible', result.stderr)
            self.assertNotIn('SYNTHETIC_APT_CALLED', result.stderr)
            self.assertEqual(sentinel.read_text(), 'preserved')
            self.assertFalse((root / 'downloads').exists())

    def test_compatible_existing_runtime_is_reused(self):
        packages = PRIVATE / 'packages'
        packages.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='setup-reuse-fixture-', dir=packages) as name:
            root = Path(name)
            runtime = root / 'existing-runtime'
            for relative, version in (('usr/sbin/asterisk', 'Asterisk 22.5.2'),
                                      ('usr/lib/rust-1.93/bin/rustc', 'rustc 1.93.1')):
                binary = runtime / relative
                binary.parent.mkdir(parents=True, exist_ok=True)
                binary.write_text('#!/bin/sh\necho ' + version + '\n')
                binary.chmod(0o755)
            for relative in ('usr/lib/x86_64-linux-gnu/asterisk/modules/app_audiosocket.so',
                             'usr/lib/x86_64-linux-gnu/asterisk/modules/chan_pjsip.so',
                             'usr/share/asterisk/documentation/core-en_US.xml',
                             'usr/lib/rust-1.93/lib/rustlib/x86_64-unknown-linux-gnu/lib/libstd-fixture.rlib'):
                item = runtime / relative
                item.parent.mkdir(parents=True, exist_ok=True)
                item.write_text('synthetic fixture')
            env = dict(os.environ, DENWAMATE_PRIVATE=str(root), DENWAMATE_RUNTIME=str(runtime))
            script = Path(__file__).with_name('setup_poc.sh')
            result = subprocess.run(['sh', str(script)], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('Reusing private Asterisk', result.stdout)
            self.assertFalse((root / 'downloads').exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
