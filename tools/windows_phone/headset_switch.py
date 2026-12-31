"""Headset hands-free switch for phone standby (Windows host, triggered from WSL).

Windows refuses to route a phone call to the PC while a headset is connected
over Hands-Free (HFP AG). install_headset_switch.ps1 registers two fixed,
elevated scheduled tasks once. This module only starts those tasks and waits
for the result they record; it never chooses or names devices itself.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import threading
import time

ROOT = Path("/mnt/c/ProgramData/DenwaMate/HeadsetSwitch")
SCHTASKS = "/mnt/c/Windows/System32/schtasks.exe"
TASKS = {"off": r"\DenwaMate\HeadsetSwitch Off", "on": r"\DenwaMate\HeadsetSwitch On"}
ACTIVE = {"off", "already-off"}
_LOCK = threading.Lock()


class HeadsetSwitch:
    def __init__(self, root=ROOT, run=None, now=time.monotonic, sleep=time.sleep, timeout=30.0):
        self.root = Path(root)
        self._run = run or (lambda name: subprocess.run(
            [SCHTASKS, "/run", "/tn", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=15, check=True))
        self._now, self._sleep, self._timeout = now, sleep, timeout

    def installed(self):
        return (self.root / "targets.json").is_file()

    def registration(self):
        """(device ids, identity of targets.json), or None when unreadable."""
        path = self.root / "targets.json"
        try:
            info = path.stat()
            value = json.loads(path.read_text(encoding="utf-8-sig"))
            targets = value if isinstance(value, list) else [value]
            return [item["id"] for item in targets], (info.st_mtime_ns, info.st_size)
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def state(self):
        try:
            value = json.loads((self.root / "state.json").read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return {"serial": 0, "disabled": []}
        if not isinstance(value, dict) or not isinstance(value.get("serial"), int):
            raise ValueError("invalid headset switch state")
        return value

    def _request(self, action):
        ending = os.environ.get("DENWAMATE_SESSION_END")
        if ending and Path(ending).exists():
            # Windows is shutting down and starts no program any more. The next
            # start of DenwaMate turns the headset on again.
            raise RuntimeError("Windows is ending the session")
        with _LOCK:
            before = self.state()["serial"]
            self._run(TASKS[action])
            until = self._now() + self._timeout
            while self._now() < until:
                state = self.state()
                last = state.get("last") or {}
                if state["serial"] > before and last.get("action") == action:
                    return last
                self._sleep(0.2)
            raise TimeoutError("headset switch did not report")

    def off(self):
        return self._request("off")

    def restore(self):
        """Re-enable only what the switch disabled. None when nothing was."""
        if not self.state().get("disabled"):
            return None
        return self._request("on")


def default():
    if os.environ.get("DENWAMATE_HEADSET_SWITCH") == "0":
        return None
    switch = HeadsetSwitch()
    return switch if switch.installed() else None


def summary(last):
    """Small display record: names turned off, failures and an error flag."""
    results = [r for r in (last or {}).get("results", []) if isinstance(r, dict)]
    return {"active": any(r.get("state") in ACTIVE for r in results),
            "devices": [r.get("name") for r in results if r.get("state") in ACTIVE],
            "not_connected": [r.get("name") for r in results if r.get("state") == "not-connected"],
            # Registered devices Windows no longer has (for example paired again).
            "missing": [r.get("name") for r in results if r.get("state") == "missing"],
            "error": None if (last or {}).get("ok", False) else "headset-off-failed"}


@contextmanager
def standby_guard(switch, report, settle=2.0, sleep=time.sleep):
    """Headset hands-free off for the whole standby; always attempt a restore.

    A failure to switch never blocks standby: the existing route check then
    warns that call audio may not reach the PC.
    """
    if switch is None:
        yield
        return
    try:
        state = summary(switch.off())
        report(state)
        if state["active"]:
            sleep(settle)  # Let Windows update the phone's routing status.
    except Exception:
        report({"active": False, "devices": [], "not_connected": [], "error": "headset-off-failed"})
    try:
        yield
    finally:
        try:
            switch.restore()
            report(None)
        except Exception:
            report({"active": False, "devices": [], "not_connected": [], "error": "headset-restore-failed"})