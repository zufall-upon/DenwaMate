"""Desk checks for the Gemini provider choice in TrialSetup (no network, no call)."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

# The key store rejects shared ancestors such as /tmp; use the user's _temp.
_BASE = Path.home() / "_temp"
_BASE.mkdir(mode=0o700, exist_ok=True)
_TMP = tempfile.TemporaryDirectory(dir=_BASE)
os.environ["DENWAMATE_PRIVATE"] = _TMP.name  # Before private_store computes its directory.

import api_budget  # noqa: E402
import api_setup  # noqa: E402
from private_store import PrivateKeyStore  # noqa: E402
from windows_phone.normal_policy import NormalWorker  # noqa: E402

OPENAI_KEY = "sk-synthetic-openai-0000000000"
GEMINI_KEY = "AIza-synthetic-gemini-000000000"


class FixtureWorker(NormalWorker):
    def launch(self, seconds, call_seconds):
        raise AssertionError("no worker launch in a preparation check")


def phone(**changes):
    data = {"source": "windows-phone", "phone_answer_wait": 3, "phone_audio_consent": True, "phone_cost_consent": True,
            "key": "", "use_saved_key": True, "model": "gemini-3.8-live", "voice": "Kore", "backend": "responses",
            "backend_model": "gemini-3.8-live", "elapsed": 0, "usage": 0, "live_consent": True,
            "backend_consent": True, "spec_reviewed": True, "provider": "gemini", "gemini_paid": True}
    data.update(changes)
    return data


class GeminiSetupTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(dir=_TMP.name)
        root = Path(self.dir.name)
        self.setup = api_setup.TrialSetup(Mock(), key_store=PrivateKeyStore(root / "application-private"))
        self.setup.gemini_key_store.close()
        self.setup.gemini_key_store = PrivateKeyStore(root / "gemini-private")  # Fresh per test.
        self.setup.phone_worker_factory = FixtureWorker("fixture-only", ())
        self.setup.headset_switch = None

    def tearDown(self):
        self.setup.close()
        self.dir.cleanup()

    def test_default_gemini_store_is_separate(self):
        fresh = api_setup.TrialSetup(Mock(), key_store=PrivateKeyStore(Path(self.dir.name) / "other"))
        try:
            self.assertEqual(fresh.gemini_key_store.directory, Path(_TMP.name) / "gemini-private")
        finally:
            fresh.close()

    def test_keys_are_stored_per_provider(self):
        self.setup.save_key({"key": GEMINI_KEY, "provider": "gemini"})
        self.assertTrue(self.setup.gemini_key_store.exists())
        self.assertFalse(self.setup.key_store.exists())
        self.assertEqual(self.setup.gemini_key_store.load(), GEMINI_KEY)
        self.setup.save_key({"key": OPENAI_KEY})  # No provider: OpenAI, as before.
        self.assertEqual(self.setup.key_store.load(), OPENAI_KEY)
        self.setup.delete_key({"provider": "gemini"})
        self.assertFalse(self.setup.gemini_key_store.exists())
        self.assertTrue(self.setup.key_store.exists())
        self.setup.delete_key()
        self.assertFalse(self.setup.key_store.exists())
        for bad in ({"key": GEMINI_KEY, "provider": "other"}, {"key": GEMINI_KEY, "extra": 1}):
            with self.assertRaises(ValueError):
                self.setup.save_key(bad)
        with self.assertRaises(ValueError):
            self.setup.delete_key({"provider": "other"})

    def test_gemini_phone_preparation_uses_its_own_key(self):
        self.setup.save_key({"key": OPENAI_KEY})
        self.setup.save_key({"key": GEMINI_KEY, "provider": "gemini"})
        self.setup.prepare("owner", phone())
        args, key_input = self.setup.prepared[0], self.setup.prepared[1]
        self.assertEqual(args.voice_provider, "gemini")
        self.assertEqual((args.model, args.voice, args.backend_model), ("gemini-3.8-live", "Kore", "gemini-3.8-live"))
        self.assertEqual(key_input.key, GEMINI_KEY)

    def test_openai_remains_the_default(self):
        self.setup.save_key({"key": OPENAI_KEY})
        data = phone(model="gpt-live-1.1", voice="harema", backend_model="gpt-6-luna")
        del data["provider"], data["gemini_paid"]
        self.setup.prepare("owner", data)
        self.assertEqual(self.setup.prepared[0].voice_provider, "openai")
        self.assertEqual(self.setup.prepared[1].key, OPENAI_KEY)

    def test_gemini_pc_conversation_is_approved_without_paid_flag(self):
        self.setup.save_key({"key": GEMINI_KEY, "provider": "gemini"})
        data = {"key": "", "use_saved_key": True, "model": "gemini-3.8-live", "voice": "Kore", "backend": "responses",
                "backend_model": "gemini-3.8-live", "elapsed": 0, "usage": 0, "live_consent": True,
                "backend_consent": True, "spec_reviewed": True, "source": "external-pcm",
                "external_audio_consent": True, "browser_audio": True, "managed_audio": False,
                "budget_mode": api_budget.BROWSER_USER_OPERATION, "external_cost_confirmed": True,
                "provider": "gemini", "gemini_paid": False}
        with self.assertRaises(ValueError):
            self.setup.prepare("owner", {**data, "private_proxy": True})
        self.setup.prepare("owner", data)
        args, key_input = self.setup.prepared[0], self.setup.prepared[1]
        self.assertEqual(args.voice_provider, "gemini")
        self.assertEqual(key_input.key, GEMINI_KEY)
        self.assertTrue(api_budget.browser_user_settings_approved(args))
        args.voice = "harema"  # A combination outside the approved Gemini settings.
        self.assertFalse(api_budget.browser_user_settings_approved(args))
        args.voice, args.voice_provider = "Kore", "openai"  # Gemini values under OpenAI.
        self.assertFalse(api_budget.browser_user_settings_approved(args))

    def test_rejected_gemini_settings(self):
        self.setup.save_key({"key": GEMINI_KEY, "provider": "gemini"})
        cases = {
            "private review unavailable": phone(private_proxy=True),
            "paid tier not confirmed": phone(gemini_paid=False),
            "different structuring model": phone(backend_model="gpt-6-luna"),
            "outside phone reception": {k: v for k, v in phone(source="phone-free").items()
                                        if not k.startswith("phone_")},
            "paid flag on OpenAI": phone(provider="openai", model="gpt-live-1.1", backend_model="gpt-6-luna"),
            "unknown provider": phone(provider="other"),
        }
        for name, data in cases.items():
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    self.setup.prepare("owner", data)
                self.assertEqual(self.setup.phase, "idle")


if __name__ == "__main__":
    unittest.main()
