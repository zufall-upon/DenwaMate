#!/usr/bin/env python3
"""Ubuntu fixed-line firewall helper with fake ufw/sudo/ip commands.

Nothing on this computer is changed: the commands are small scripts in a
temporary directory and only record their arguments.
"""
import sys
sys.dont_write_bytecode = True
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "installer/ubuntu/fixed-line-firewall.sh"

FAKE_IP = """#!/bin/sh
case "$*" in
  "-4 route show default") echo "default via 192.168.1.1 dev eth0 proto dhcp metric 100" ;;
  "-4 -o addr show dev eth0") echo "2: eth0    inet ${FAKE_ADDRESS:-192.168.1.23/24} brd 192.168.1.255 scope global eth0" ;;
esac
"""
FAKE_UFW = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG"
case "$*" in *"${FAKE_UFW_FAIL:-never-matches}"*) exit 1 ;; esac
"""
FAKE_SUDO = """#!/bin/sh
printf 'sudo\\n' >> "$FAKE_LOG"
exec "$@"
"""


class UbuntuFirewallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="denwamate-ufw-")
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.bin, self.log, self.conf = root / "bin", root / "calls.log", root / "ufw.conf"
        self.record = root / "data/denwamate/fixed-line-firewall.rules"
        self.record.parent.mkdir(parents=True)
        self.bin.mkdir()
        for name, body in (("ip", FAKE_IP), ("ufw", FAKE_UFW), ("sudo", FAKE_SUDO)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.conf.write_text('# fixture\nENABLED=yes\nLOGLEVEL=low\n')

    def run_script(self, *args, answer="", **env):
        environment = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "FAKE_LOG": str(self.log),
                       "DENWAMATE_UFW_CONF": str(self.conf), **env}
        return subprocess.run(["sh", str(SCRIPT), *args], input=answer, capture_output=True, text=True,
                              env=environment, timeout=20)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_status_and_subnet(self):
        self.assertEqual(self.run_script("status").stdout.strip(), "enabled")
        self.assertEqual(self.run_script("subnet").stdout.strip(), "192.168.1.0/24")
        self.assertNotEqual(self.run_script("subnet", FAKE_ADDRESS="203.0.113.5/24").returncode, 0)
        self.conf.write_text("ENABLED=no\n")
        self.assertEqual(self.run_script("status").stdout.strip(), "disabled")

    def test_disabled_ufw_is_left_alone(self):
        self.conf.write_text("ENABLED=no\n")
        result = self.run_script("offer", str(self.record), answer="y\n")
        self.assertEqual(result.returncode, 0)
        self.assertNotIn("[y/N]", result.stdout)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.record.exists())

    def test_declined_changes_nothing(self):
        result = self.run_script("offer", str(self.record), answer="n\n")
        self.assertIn("[y/N]", result.stdout)
        self.assertIn("192.168.1.0/24", result.stdout)
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.record.exists())

    def test_agreed_adds_two_subnet_rules_and_removal_deletes_exactly_them(self):
        result = self.run_script("offer", str(self.record), answer="y\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls(), [
            "sudo", "allow from 192.168.1.0/24 to any port 5062 proto udp comment DenwaMate fixed line",
            "sudo", "allow from 192.168.1.0/24 to any port 21000:21020 proto udp comment DenwaMate fixed line"])
        self.assertEqual(self.record.read_text().splitlines(), [
            "from 192.168.1.0/24 to any port 5062 proto udp", "from 192.168.1.0/24 to any port 21000:21020 proto udp"])
        self.log.unlink()
        again = self.run_script("offer", str(self.record), answer="y\n")
        self.assertIn("already recorded", again.stdout)
        self.assertEqual(self.calls(), [])  # An update asks nothing again.
        # A tampered record line is never passed to ufw.
        with self.record.open("a") as out:
            out.write("from any to any port 22 proto tcp\n")
        removed = self.run_script("remove", str(self.record))
        self.assertEqual(removed.returncode, 0, removed.stderr)
        self.assertEqual(self.calls(), [
            "sudo", "delete allow from 192.168.1.0/24 to any port 5062 proto udp",
            "sudo", "delete allow from 192.168.1.0/24 to any port 21000:21020 proto udp"])
        self.assertIn("unexpected recorded rule", removed.stderr)
        self.assertFalse(self.record.exists())

    def test_a_failed_rule_is_not_recorded(self):
        result = self.run_script("offer", str(self.record), answer="y\n", FAKE_UFW_FAIL="21000:21020")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.record.read_text().splitlines(), ["from 192.168.1.0/24 to any port 5062 proto udp"])
        self.log.unlink()
        failed = self.run_script("remove", str(self.record), FAKE_UFW_FAIL="5062")
        self.assertEqual(failed.returncode, 1)
        self.assertTrue(self.record.exists())  # Still listed for a later removal.

    def test_no_router_network_changes_nothing(self):
        result = self.run_script("offer", str(self.record), answer="y\n", FAKE_ADDRESS="203.0.113.5/24")
        self.assertEqual(result.returncode, 0)
        self.assertIn("No local network", result.stdout)
        self.assertEqual(self.calls(), [])

    def test_installer_wiring(self):
        install = (ROOT / "installer/ubuntu/install.sh").read_text()
        uninstall = (ROOT / "installer/ubuntu/uninstall.sh").read_text()
        self.assertIn('fixed-line-firewall.sh" offer "$FIREWALL_RECORD"', install)
        self.assertIn("--no-firewall", install)
        self.assertIn('fixed-line-firewall.sh" remove "$FIREWALL_RECORD"', uninstall.replace("$FIREWALL_SCRIPT\" remove", 'fixed-line-firewall.sh" remove'))
        self.assertIn("--keep-firewall", uninstall)
        for path in (ROOT / "installer/ubuntu/install.sh", ROOT / "installer/ubuntu/uninstall.sh", SCRIPT):
            self.assertEqual(subprocess.run(["sh", "-n", str(path)]).returncode, 0, path)


if __name__ == "__main__":
    unittest.main(verbosity=2)