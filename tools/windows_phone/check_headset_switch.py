"""Desk checks for headset_switch.py. No scheduled task or device is touched."""
import json
import tempfile
import unittest
from pathlib import Path

import headset_switch as hs


class FakeTask:
    """Stands in for the elevated script: writes state.json like it does."""
    def __init__(self, root, results=None, ok=True, respond=True):
        self.root, self.results, self.ok, self.respond = Path(root), results or [], ok, respond
        self.calls = []

    def __call__(self, name):
        self.calls.append(name)
        if not self.respond:
            return
        state = json.loads((self.root / "state.json").read_text(encoding="utf-8-sig")) if (self.root / "state.json").exists() \
            else {"serial": 0, "disabled": []}
        action = "off" if name == hs.TASKS["off"] else "on"
        disabled = ["id-bose"] if action == "off" and self.ok else []
        state.update(serial=state["serial"] + 1, disabled=disabled,
                     last={"action": action, "ok": self.ok, "results": self.results if action == "off" else []})
        # The real script writes UTF-8 without BOM; accept a BOM too.
        (self.root / "state.json").write_text("\ufeff" + json.dumps(state), encoding="utf-8")


class Clock:
    def __init__(self): self.t = 0.0
    def now(self): return self.t
    def sleep(self, s): self.t += s


class HeadsetSwitchTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        (self.root / "targets.json").write_text('[{"id":"id-bose","name":"Bose QC Headphones Hands-Free AG"}]')
        self.clock = Clock()

    def tearDown(self):
        self.dir.cleanup()

    def switch(self, task):
        return hs.HeadsetSwitch(self.root, run=task, now=self.clock.now, sleep=self.clock.sleep, timeout=5)

    def test_off_then_restore_only_what_it_disabled(self):
        task = FakeTask(self.root, [{"name": "Bose", "state": "off"}])
        switch = self.switch(task)
        self.assertTrue(switch.installed())
        self.assertIsNone(switch.restore())  # Nothing disabled yet: no task run.
        self.assertEqual(task.calls, [])
        self.assertEqual(hs.summary(switch.off()), {"active": True, "devices": ["Bose"], "not_connected": [], "error": None})
        self.assertEqual(switch.restore()["action"], "on")
        self.assertEqual(task.calls, [hs.TASKS["off"], hs.TASKS["on"]])
        self.assertIsNone(switch.restore())

    def test_user_disabled_and_not_connected_are_not_active(self):
        task = FakeTask(self.root, [{"name": "A", "state": "user-disabled"}, {"name": "B", "state": "not-connected"}])
        state = hs.summary(self.switch(task).off())
        self.assertFalse(state["active"])
        self.assertEqual(state["not_connected"], ["B"])
        self.assertIsNone(state["error"])

    def test_timeout_when_task_does_not_report(self):
        with self.assertRaises(TimeoutError):
            self.switch(FakeTask(self.root, respond=False)).off()

    def test_guard_restores_after_standby_and_on_error(self):
        reports, slept = [], []
        task = FakeTask(self.root, [{"name": "Bose", "state": "off"}])
        with self.assertRaises(RuntimeError):
            with hs.standby_guard(self.switch(task), reports.append, sleep=slept.append):
                self.assertTrue(reports[-1]["active"])
                raise RuntimeError("standby failed")
        self.assertEqual(task.calls, [hs.TASKS["off"], hs.TASKS["on"]])
        self.assertIsNone(reports[-1])
        self.assertEqual(slept, [2.0])

    def test_guard_continues_standby_when_switch_fails(self):
        reports, ran = [], []
        task = FakeTask(self.root, [{"name": "Bose", "state": "failed"}], ok=False)
        with hs.standby_guard(self.switch(task), reports.append, sleep=lambda s: None):
            ran.append(True)
        self.assertEqual(ran, [True])
        self.assertEqual(reports[0]["error"], "headset-off-failed")
        self.assertEqual(task.calls, [hs.TASKS["off"]])  # Nothing owned: no restore run.

    def test_guard_without_switch_is_noop(self):
        reports = []
        with hs.standby_guard(None, reports.append):
            pass
        self.assertEqual(reports, [])

    def test_default_respects_disable_flag(self):
        import os
        old = os.environ.get("DENWAMATE_HEADSET_SWITCH")
        os.environ["DENWAMATE_HEADSET_SWITCH"] = "0"
        try:
            self.assertIsNone(hs.default())
        finally:
            if old is None: os.environ.pop("DENWAMATE_HEADSET_SWITCH")
            else: os.environ["DENWAMATE_HEADSET_SWITCH"] = old


if __name__ == "__main__":
    unittest.main()