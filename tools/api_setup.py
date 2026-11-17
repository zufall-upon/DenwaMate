"""Local setup for the existing console and single-use Live runner.

This is not an authentication system. The enclosing host verifies the peer,
Host and Origin before exposing this controller to a browser.
"""
import copy
import math
import os
import re
import secrets
import stat
import threading
import time

import live_trial
import api_budget
from private_store import PrivateKeyStore, valid_key
from voice_ai import clean_startup_diagnostic, observed_responses_reached, ManagedResponseStop

LIVE_CAPTURE_DIRECTORY = "/home/user/_temp/DenwaMate/runs/dots-live-trial10-ready-20261112"


def valid_live_capture_directory(value):
    if value != LIVE_CAPTURE_DIRECTORY:
        return False
    try:
        info = os.stat(value, follow_symlinks=False)
        return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not (info.st_mode & 0o077)
    except OSError:
        return False


def reception_audit_metadata(summary):
    """Retain only bounded evidence diagnostics, never the spoken values."""
    if not isinstance(summary, dict) or not isinstance(summary.get("reception_audit"), list):
        return None
    rows = []
    for item in summary["reception_audit"][-512:]:
        if not isinstance(item, dict):
            return None
        field, operation, reply = item.get("field"), item.get("operation"), item.get("rust_result")
        value, evidence, spans = item.get("value"), item.get("evidence"), item.get("spans")
        if (field not in {"name", "purpose", "callback"} or
                operation not in {"set", "append", "confirm", "refuse"} or
                not isinstance(reply, str) or not isinstance(value, str) or
                not isinstance(evidence, str) or not isinstance(spans, list)):
            return None
        code = ("applied" if reply.startswith("applied:") else reply if reply in {
            "error:evidence", "error:evidence-order", "error:revision", "error:frozen",
            "error:confirmation-evidence"} else "other")
        rows.append({"field": field, "operation": operation, "result": code,
                     "value_in_evidence": value in evidence, "span_count": len(spans),
                     "revision": item.get("revision") if type(item.get("revision")) is int else None})
    return rows


class KeyInput:
    def __init__(self, key):
        self.key = key

    def readline(self, _limit):
        key, self.key = self.key, None
        return key + "\n" if key is not None else ""

    def clear(self):
        self.key = None


class TrialSetup:
    def __init__(self, mock, *, connector=None, observer=None, key_store=None, budget_ledger=None, audio=None, port=None, history_store=None, personal_browser_capability=None):
        self.mock = mock
        self.connector = connector
        self.observer = observer
        self.lock = threading.RLock()
        self.phase = "idle"
        self.prepared = None
        self.preparation_nonce = None
        self.preparation_mode = None
        self.browser_user_active_owner = None
        self.browser_user_active_nonce = None
        self.rearmed_binding = None
        self.owner = None
        self.current = None
        self.result = None
        self.stop_event = None
        self.private_budget = None
        self.thread = None
        self.mock_actions = 0
        self.active_test_backend = None
        self.browser_audio = False
        self.audio, self.port, self.audio_owner = audio, port, None
        self.key_store = key_store if key_store is not None else PrivateKeyStore()
        self.budget_ledger = budget_ledger if budget_ledger is not None else api_budget.BudgetLedger()
        self.history_store = history_store
        # Only an in-process synthetic runner may install this capability.
        self.synthetic_authorization = None
        self.synthetic_owner = None
        self.personal_browser_capability = personal_browser_capability
        self.personal_browser_owner = None
        self.personal_browser_prepared = False
        self.personal_browser_active = False

    def claim_personal_browser(self, owner, capability):
        with self.lock:
            if (self.personal_browser_capability is None or self.personal_browser_owner is not None or
                    self.phase != 'idle' or not isinstance(capability, str) or
                    re.fullmatch(r'[A-Za-z0-9_-]{43}', capability) is None or
                    not secrets.compare_digest(capability, self.personal_browser_capability)):
                raise ValueError('personal browser capability unavailable')
            self.personal_browser_owner = owner

    def _clear_prepared(self):
        self.preparation_nonce = None
        self.preparation_mode = None
        self.personal_browser_prepared = False
        if self.prepared:
            args, key_input, _connector = self.prepared
            key_input.clear()
            if hasattr(args, 'incoming_sip_profile_binding'):
                args.incoming_sip_profile = None

    def _normal_cleanup_confirmed(self):
        result = self.result or {}
        return (result.get("finalization") == "closed" and
                result.get("channel_end_confirmed") is True and
                result.get("owned_pbx_stopped") is True and
                result.get("budget_recorded") is True and
                result.get("elapsed_limit_exceeded") is not True and
                self.audio_owner is None and
                (self.audio is None or self.audio.phase == "idle"))

    def live_origin_required(self):
        with self.lock:
            # A rearmed setup can still expose the previous Live transcript.
            return self.phase not in {"idle", "prepared"} or self.current is not None

    def retained_result(self):
        with self.lock:
            return isinstance(self.current, FrozenConsole)

    def _rearm_saved_normal_call(self):
        # A worker cannot certify its own termination. Rearm only from a later
        # request, after the thread, target channel, media and both saves are
        # independently observable as complete. Keep the detached last result.
        if (self.phase != "finished" or self.browser_user_active_owner is None or
                (self.thread and self.thread.is_alive()) or not self._normal_cleanup_confirmed() or
                (self.result or {}).get("reason") not in
                {"local-end", "remote-end", "channel-ended", "reception-complete",
                 "media-fault", "no-response", "test-stop", "interrupted"} or
                not isinstance(self.current, FrozenConsole)):
            return
        status = self.current.status()
        binding = status.get("binding") or {}
        if (status.get("state") not in {"ended", "fault"} or status.get("history_save") != "saved" or
                status.get("transcript_save") != "saved" or
                not isinstance(binding.get("call_record_id"), str) or
                type(binding.get("connection_generation")) is not int):
            return
        self.rearmed_binding = {key: binding[key] for key in ("call_record_id", "connection_generation")}
        self.thread = self.stop_event = self.private_budget = None
        self.active_test_backend = None
        self.personal_browser_active = False
        self.browser_user_active_owner = self.browser_user_active_nonce = None
        self.phase = "idle"

    def snapshot(self, owner=None):
        with self.lock:
            self._rearm_saved_normal_call()
            test_backend = (self.prepared[2] is not None if self.prepared else
                            self.active_test_backend if self.active_test_backend is not None else self.connector is not None)
            try:
                key_state = "saved" if self.key_store.exists() else "not_saved"
            except (OSError, ValueError, UnicodeError):
                key_state = "unavailable"
            external = bool(self.prepared and self.preparation_nonce is not None)
            # The public UI no longer performs or exposes financial calculations.
            # Existing ledger records remain untouched; this is a start condition only.
            personal = self.personal_browser_owner is not None and owner == self.personal_browser_owner
            normal_snapshot = getattr(self.budget_ledger, 'browser_user_snapshot', None)
            normal_budget = (normal_snapshot() if callable(normal_snapshot) else
                             {'mode': api_budget.BROWSER_USER_OPERATION, 'allowed': False,
                              'reason': 'unavailable', 'monetary_cap_guaranteed': False})
            normal_prepared = external and self.preparation_mode == api_budget.BROWSER_USER_OPERATION
            # start() clears the preparation, not the captured normal operation.
            # Keep its public explanation through the retained result until reset;
            # the old experiment's expiry must not reappear during this call.
            normal_operation = (normal_prepared or self.browser_user_active_owner is not None or
                                (self.phase == 'idle' and isinstance(self.current, FrozenConsole)))
            external_snapshot = getattr(self.budget_ledger, 'personal_browser_snapshot' if personal else 'external_snapshot', None)
            budget = (normal_budget if normal_operation else external_snapshot() if callable(external_snapshot) else
                      {'mode': api_budget.EXTERNAL_SELF_CONFIRMATION, 'allowed': False,
                       'reason': 'unavailable', 'monetary_cap_guaranteed': False})
            approved = api_budget.browser_user_settings_approved if normal_prepared else api_budget.external_settings_approved
            if external and (getattr(self.prepared[0], 'personal_browser_grant', False) is not self.personal_browser_prepared or
                             getattr(self.prepared[0], 'budget_mode', None) != self.preparation_mode or
                             not approved(self.prepared[0])):
                budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
            # Keep an existing cost/ledger/plan refusal ahead of settings advice:
            # correcting the settings alone cannot resolve that independent stop.
            if self.prepared and self.prepared[2] is None and not external:
                budget = {**budget, 'allowed': False, 'reason': 'external_confirmation_required'}
            if self.prepared and self.prepared[2] is None and budget['allowed'] and not external:
                args = self.prepared[0]
                short = getattr(args, 'incoming_technical_short', False)
                timing = ((api_budget.TECHNICAL_SECONDS, api_budget.TECHNICAL_USAGE_SECONDS) if short else
                          (api_budget.CONVERSATION_SECONDS, api_budget.CONVERSATION_USAGE_SECONDS))
                if (args.model, args.voice, args.backend_model, args.max_elapsed, args.max_usage_seconds) != (
                        'gpt-live-1', 'harema', 'gpt-6-luna', *timing):
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
                conditions = budget.get('plan_conditions')
                if short and not conditions:
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
                if conditions and (conditions['elapsed'], conditions['usage'], 'timing_mode' in conditions) != (args.max_elapsed, args.max_usage_seconds, short):
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
                if getattr(args, 'incoming_private_proxy', False) and not conditions:
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
                if conditions and bool(set(conditions) & set(api_budget.PRIVATE_RESPONSE_CONDITIONS)) != getattr(args, 'incoming_private_proxy', False):
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
                if conditions and ('managed_stop_mode' in conditions) != getattr(args, 'incoming_managed_response_stop', False):
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
                if (args.incoming_technology == 'PJSIP' or getattr(args, 'incoming_browser_audio', False)) and not conditions:
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
                if conditions and (args.media, args.incoming_caller_source, args.incoming_managed_audio, args.incoming_wait) != (
                        conditions['media'], conditions['source'], conditions['managed_audio'], conditions['incoming_wait']):
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
                if conditions and (args.incoming_technology, args.incoming_local_caller, args.incoming_external_consent,
                        args.incoming_profile, getattr(args, 'incoming_sip_profile_binding', args.incoming_sip_profile), args.allow_backend_charges) != (
                        conditions['incoming_technology'], conditions['incoming_local_caller'], conditions['incoming_external_consent'],
                        conditions['incoming_profile'], conditions['incoming_sip_profile'], conditions['allow_backend_charges']):
                    budget = {**budget, 'allowed': False, 'reason': 'settings_mismatch'}
            audio = self.audio.snapshot() if self.audio else None
            if audio is not None:
                audio["claimable"] = self.audio_owner is None and self.audio.phase == "prepared"
            # Project the captured mode used by /external-caller, not a later
            # form selection or a previous call after reset. This is display
            # state only; attaching audio still requires its own user action.
            browser_audio_selected = (bool(getattr(self.prepared[0], 'incoming_browser_audio', False))
                                      if self.phase == 'prepared' and self.prepared else
                                      bool(self.browser_audio) if self.phase in {'starting', 'running', 'stopping'} else False)
            return {"phase": self.phase, "result": self.result, "test_backend": test_backend,
                    "rearmed_binding": self.rearmed_binding if self.phase == "idle" else None,
                    **({"run_nonce": self.browser_user_active_nonce}
                       if owner is not None and owner == self.browser_user_active_owner and
                       self.browser_user_active_nonce is not None else {}),
                    **({"preparation_nonce": self.preparation_nonce} if external and owner == self.owner else {}),
                    "key_state": key_state, "budget": budget, "browser_user_budget": normal_budget,
                     "managed_audio": bool(self.prepared and self.prepared[0].incoming_managed_audio),
                     "pjsip_plan_binding": (getattr(self.prepared[0], 'incoming_sip_profile_binding', None)
                                             if self.prepared else None),
                      "private_proxy_selected": bool(self.prepared and getattr(self.prepared[0], 'incoming_private_proxy', False)),
                     "browser_audio_selected": browser_audio_selected,
                     "live_audio_capture": bool(self.prepared and getattr(self.prepared[0], "incoming_live_capture_directory", None)),
                    "reception_audit": bool(self.prepared and getattr(self.prepared[0], "incoming_reception_audit", False)),
                    "external_audio": audio}

    def audio_action(self, owner, action, settings=None):
        with self.lock:
            if self.audio is None:
                raise ValueError("audio unavailable")
            if action == "audio-prepare":
                if (self.phase != "idle" or self.audio_owner is not None or self.mock.call is not None or
                        self.mock.state not in {"idle", "ended", "fault"}):
                    raise ValueError("trial or audio already active")
                if self.audio.phase == "idle":
                    self.audio.prepare()
                elif self.audio.phase != "prepared":
                    raise ValueError("audio recovery unconfirmed")
                self.audio.arm_desktop()
                self.audio_owner = owner
            elif action == "audio-scan":
                if owner != self.audio_owner:
                    raise ValueError("not audio owner")
                try:
                    candidates = self.audio.candidates()
                except Exception:
                    self._release_audio_on_failure()
                    raise ValueError("audio identity unavailable") from None
                if not candidates:
                    self._release_audio_on_failure()
                    if self.audio.phase != "idle":
                        raise ValueError("audio cleanup unconfirmed")
                    self.audio.reason = "専用マイクを使う対象音声を識別できないため、専用経路を解除しました。"
                return candidates
            elif action == "audio-route":
                if owner != self.audio_owner or not isinstance(settings, dict) or set(settings) != {"serial", "isolated"}:
                    raise ValueError("target required")
                try:
                    self.audio.route(settings["serial"], settings["isolated"])
                except Exception:
                    self._release_audio_on_failure()
                    raise ValueError("target route unavailable") from None
            elif action == "audio-confirm":
                if (owner != self.audio_owner or not isinstance(settings, dict) or
                        set(settings) != {"manual_steps"} or settings["manual_steps"] is not True):
                    raise ValueError("manual confirmation required")
                try:
                    self.audio.confirm()
                except Exception:
                    self._release_audio_on_failure()
                    raise ValueError("manual confirmation unavailable") from None
            elif action == "audio-release":
                recovery_retry = (self.audio_owner is None and self.audio.phase in {"prepared", "unconfirmed"} and
                                  self.phase in {"idle", "finished"})
                if owner != self.audio_owner and not recovery_retry:
                    raise ValueError("not audio owner")
                if self.phase in {"starting", "running", "stopping"}:
                    self.cancel(owner)
                else:
                    if self.phase == "prepared":
                        self._clear_prepared()
                        self.prepared, self.owner, self.phase = None, None, "idle"
                    self.audio.release()
                    self.audio_owner = None
            else:
                raise ValueError("unknown audio action")

    def _release_audio_on_failure(self):
        # Keep an unconfirmed journal visible if any owned cleanup fails.
        try:
            if self.audio.phase != "idle":
                self.audio.release()
        except Exception:
            pass
        if self.audio.phase == "idle":
            self.audio_owner = None

    def save_key(self, data):
        if not isinstance(data, dict) or set(data) != {"key"} or not valid_key(data["key"]):
            raise ValueError("invalid key")
        with self.lock:
            if self.phase != "idle":
                raise ValueError("trial is not idle")
            try:
                self.key_store.save(data.pop("key"))
            except (OSError, UnicodeError, ValueError):
                raise ValueError("private store unavailable") from None

    def delete_key(self):
        with self.lock:
            if self.phase not in {"idle", "prepared", "finished"}:
                raise ValueError("trial is running")
            if self.prepared:
                self._clear_prepared()
                self.prepared, self.owner, self.phase = None, None, "idle"
            try:
                self.key_store.delete()
            except (OSError, UnicodeError, ValueError):
                raise ValueError("private store unavailable") from None

    def reconcile_budget(self, data):
        with self.lock:
            pjsip_prepared = (self.phase == 'prepared' and self.prepared and
                              self.prepared[0].incoming_technology == 'PJSIP')
            if (self.phase not in {'idle', 'finished'} and not pjsip_prepared) or (self.thread and self.thread.is_alive()):
                raise ValueError('trial is not finished')
            try:
                self.budget_ledger.reconcile(data)
            except (OSError, UnicodeError, ValueError, TypeError, KeyError):
                raise ValueError('budget reconciliation unconfirmed') from None

    def register_budget_plan(self, data):
        # Developer-facing controller operation, not a user-facing approval or invoice.
        with self.lock:
            pjsip_prepared = (self.phase == 'prepared' and self.prepared and
                              self.prepared[0].incoming_technology == 'PJSIP')
            if self.phase != 'idle' and not pjsip_prepared:
                raise ValueError('trial is not idle')
            try:
                self.budget_ledger.register_plan(data)
            except (OSError, UnicodeError, ValueError, TypeError, KeyError):
                raise ValueError('developer plan unconfirmed') from None

    def prepare(self, owner, data):
        # Serialize loading with deletion: a deleted key cannot become prepared
        # after the delete action has returned.
        with self.lock:
            if self.phase != "idle":
                raise ValueError("trial already prepared or used")
            self._prepare_locked(owner, data)

    def _prepare_locked(self, owner, data):
        # Reject unexpected fields rather than retaining or reflecting them.
        expected = {"key", "model", "voice", "backend", "backend_model", "elapsed", "usage",
                    "live_consent", "backend_consent", "spec_reviewed"}
        if (not isinstance(data, dict) or not expected <= set(data) or
                set(data) - expected - {"source", "external_audio_consent", "use_saved_key", "managed_audio", "browser_audio", "live_audio_capture", "nonbilling_fixed_greeting", "reception_audit", "sip_profile", "sip_consent", "private_proxy", "technical_short", "managed_response_stop", "budget_mode", "external_cost_confirmed"}):
            raise ValueError("invalid settings")
        budget_mode = data.pop("budget_mode", None)
        cost_confirmed = data.pop("external_cost_confirmed", False)
        if budget_mode not in (None, api_budget.EXTERNAL_SELF_CONFIRMATION, api_budget.BROWSER_USER_OPERATION):
            raise ValueError("unapproved budget mode")
        if budget_mode == api_budget.BROWSER_USER_OPERATION and (
                self.personal_browser_capability is not None or self.synthetic_authorization is not None):
            raise ValueError("user browser mode unavailable on trial server")
        if budget_mode in (api_budget.EXTERNAL_SELF_CONFIRMATION, api_budget.BROWSER_USER_OPERATION):
            if cost_confirmed is not True or (budget_mode == api_budget.EXTERNAL_SELF_CONFIRMATION and
                                              api_budget.external_price_status() != 'valid'):
                raise ValueError("external confirmation or price unavailable")
        elif cost_confirmed is not False:
            raise ValueError("unexpected external confirmation")
        # The new permission field is not a formerly accepted legacy setting.
        if "external_audio_consent" in data and data.get("source") != "external-pcm":
            raise ValueError("invalid settings")
        source = data.pop("source", "passive")
        if source not in {"passive", "phone-free", "external-pcm", "pjsip"}:
            raise ValueError("invalid incoming source")
        sip_profile = data.pop('sip_profile', None)
        sip_consent = data.pop('sip_consent', False)
        if source == 'pjsip':
            from sip_registration import RegistrationProfile
            if not isinstance(sip_profile, dict) or sip_consent is not True:
                raise ValueError('explicit PJSIP profile and consent required')
            try:
                sip_profile = RegistrationProfile(**sip_profile)
                sip_profile.validate()
            except (TypeError, ValueError):
                raise ValueError('invalid PJSIP profile') from None
        elif sip_profile is not None or sip_consent is not False:
            raise ValueError('unexpected PJSIP profile')
        external_consent = data.pop("external_audio_consent", False)
        if (source == "external-pcm" and external_consent is not True) or (source != "external-pcm" and external_consent is not False):
            raise ValueError("explicit external audio permission required")
        managed_audio = data.pop("managed_audio", False)
        if type(managed_audio) is not bool or (managed_audio and (source != "external-pcm" or self.audio is None)):
            raise ValueError("managed audio unavailable")
        browser_audio = data.pop("browser_audio", False)
        if type(browser_audio) is not bool or (browser_audio and (source != "external-pcm" or managed_audio)):
            raise ValueError("browser caller audio unavailable")
        capture = data.pop("live_audio_capture", None)
        if capture is not None and (source != "external-pcm" or not managed_audio or
                                    not valid_live_capture_directory(capture)):
            raise ValueError("private Live capture unavailable")
        fixed_test_greeting = data.pop("nonbilling_fixed_greeting", False)
        if type(fixed_test_greeting) is not bool or (fixed_test_greeting and (self.connector is None or capture is not None)):
            raise ValueError("fixed diagnostic greeting requires a nonbilling test connector")
        reception_audit = data.pop("reception_audit", False)
        if type(reception_audit) is not bool:
            raise ValueError("invalid reception audit setting")
        key = data.pop("key")
        use_saved_key = data.pop("use_saved_key", False)
        if type(use_saved_key) is not bool or (use_saved_key and key != ""):
            raise ValueError("invalid key selection")
        if use_saved_key:
            try:
                key = self.key_store.load()
            except (OSError, UnicodeError, ValueError):
                raise ValueError("private store unavailable") from None
        if not valid_key(key):
            raise ValueError("invalid key")
        for name in ("model", "voice"):
            value = data[name]
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", value) or key in value:
                raise ValueError("invalid model or voice")
        backend = data["backend"]
        backend_model = data["backend_model"]
        private_proxy = data.pop('private_proxy', False)
        if type(private_proxy) is not bool or (private_proxy and (backend != 'responses' or backend_model != 'gpt-6-luna')):
            raise ValueError('invalid private Responses selection')
        technical_short = data.pop('technical_short', False)
        if (type(technical_short) is not bool or (technical_short and
                (not private_proxy or not browser_audio or source != 'external-pcm' or managed_audio or
                 (data['elapsed'], data['usage']) != (api_budget.TECHNICAL_SECONDS, api_budget.TECHNICAL_USAGE_SECONDS)))):
            raise ValueError('invalid short technical trial')
        managed_response_stop = data.pop('managed_response_stop', False)
        if type(managed_response_stop) is not bool or (managed_response_stop and not technical_short):
            raise ValueError('invalid managed observation stop')
        if backend not in ("client", "responses") or not isinstance(backend_model, str):
            raise ValueError("invalid backend")
        if backend == "responses":
            if not re.fullmatch(r"[A-Za-z0-9._:-]{1,120}", backend_model) or key in backend_model or data["backend_consent"] is not True:
                raise ValueError("backend permission or model missing")
        elif backend_model or data["backend_consent"] is not False:
            raise ValueError("backend settings conflict")
        if data["live_consent"] is not True or data["spec_reviewed"] is not True:
            raise ValueError("explicit confirmation required")
        normal_user = budget_mode == api_budget.BROWSER_USER_OPERATION
        if normal_user and (data["elapsed"], data["usage"]) != (0, 0):
            raise ValueError("normal browser calls require user-controlled timing")
        for field in ("elapsed", "usage"):
            try:
                valid = (type(data[field]) in (int, float) and math.isfinite(data[field]) and
                         (data[field] == 0 if normal_user else 0 < data[field] <= api_budget.CONVERSATION_USAGE_SECONDS))
            except OverflowError:
                valid = False
            if not valid:
                raise ValueError("invalid stop limit")
        argv = ["--live", "--media", "incoming", "--model", data["model"], "--voice", data["voice"],
                "--budget-condition", "External self-confirmation includes past, pending and expected usage; not an app-enforced cap",
                "--key-stdin", "--incoming-wait", str(30 if normal_user else min(data["elapsed"], 30))]
        if not normal_user:
            argv += ["--max-elapsed", str(data["elapsed"]), "--max-usage-seconds", str(data["usage"])]
        if backend == "responses":
            argv += ["--backend-model", backend_model, "--allow-backend-charges"]
        args = live_trial.parser().parse_args(argv)
        args.incoming_local_caller = source in {"phone-free", "external-pcm"}
        args.incoming_caller_source = source
        args.incoming_external_consent = external_consent
        args.incoming_managed_audio = managed_audio
        args.incoming_browser_audio = browser_audio
        if source == 'pjsip':
            args.incoming_technology = 'PJSIP'
            args.incoming_sip_profile = sip_profile
            # Random identity binds a plan to this captured profile without
            # exposing a hash of the SIP credentials or retaining them in it.
            args.incoming_sip_profile_binding = secrets.token_hex(16)
        # Capture the timing mode with the prepared call, not later UI edits.
        args.incoming_conversation_timed = (not normal_user and data['elapsed'] == api_budget.CONVERSATION_SECONDS and
            data['usage'] == api_budget.CONVERSATION_USAGE_SECONDS and
            (source == 'external-pcm' or source == 'pjsip'))
        args.incoming_live_capture_directory = capture
        args.incoming_fixed_test_greeting = fixed_test_greeting
        args.incoming_reception_audit = reception_audit
        args.incoming_private_proxy = private_proxy
        args.incoming_technical_short = technical_short
        args.incoming_managed_response_stop = managed_response_stop
        args.budget_mode = budget_mode
        args.external_cost_confirmed = cost_confirmed
        personal = self.personal_browser_owner is not None and owner == self.personal_browser_owner
        args.personal_browser_grant = personal
        if personal and budget_mode != api_budget.EXTERNAL_SELF_CONFIRMATION:
            raise ValueError('personal browser requires explicit confirmation')
        live_trial.validate(args)
        if ((budget_mode == api_budget.EXTERNAL_SELF_CONFIRMATION and not api_budget.external_settings_approved(args)) or
                (budget_mode == api_budget.BROWSER_USER_OPERATION and not api_budget.browser_user_settings_approved(args))):
            raise ValueError("unapproved browser confirmation settings")
        with self.lock:
            if self.phase != "idle":
                raise ValueError("trial already prepared or used")
            self.prepared = (args, KeyInput(key), self.connector)
            self.personal_browser_prepared = personal
            self.preparation_mode = budget_mode
            self.preparation_nonce = secrets.token_urlsafe(32) if budget_mode in (
                api_budget.EXTERNAL_SELF_CONFIRMATION, api_budget.BROWSER_USER_OPERATION) else None
            self.owner = owner
            self.phase = "prepared"

    def start(self, owner, *, nonbilling=False, nonce=None):
        requested_at = time.monotonic()
        with self.lock:
            if self.phase != "prepared" or self.owner != owner:
                raise ValueError("no owned preparation")
            connector = self.prepared[2]
            args = self.prepared[0]
            external = self.preparation_nonce is not None
            personal = self.personal_browser_prepared
            captured_mode = self.preparation_mode
            normal = captured_mode == api_budget.BROWSER_USER_OPERATION
            if getattr(args, 'budget_mode', None) != captured_mode:
                raise ValueError("browser preparation mode mismatch")
            if normal and (nonbilling or self.personal_browser_capability is not None or self.synthetic_authorization is not None):
                raise ValueError("browser user preparation mismatch")
            if (getattr(args, 'personal_browser_grant', False) is not personal or
                    (personal and (self.personal_browser_owner != owner or not external or nonbilling))):
                raise ValueError("personal browser preparation mismatch")
            if external and (not isinstance(nonce, str) or not self.preparation_nonce or
                             not secrets.compare_digest(nonce, self.preparation_nonce)):
                raise ValueError("invalid preparation nonce")
            if connector is not self.connector or nonbilling != (connector is not None):
                raise ValueError("connector capability or start operation mismatch")
            if self.prepared[0].incoming_managed_audio and (owner != self.audio_owner or not self.audio.usable()):
                if owner == self.audio_owner:
                    self._release_audio_on_failure()
                raise ValueError("external route or manual steps unconfirmed")
            if not nonbilling:
                if not external:
                    raise ValueError("paid trial budget is unresolved")
                budget_snapshot = (self.budget_ledger.browser_user_snapshot if normal else self.budget_ledger.personal_browser_snapshot if personal else self.budget_ledger.external_snapshot)
                if not budget_snapshot()["allowed"]:
                    raise ValueError("paid trial budget is unresolved")
            if self.mock_actions:
                raise ValueError("mock action in progress")
            if not self.mock.action_lock.acquire(blocking=False):
                raise ValueError("mock action in progress")
            try:
                if self.mock.call is not None or self.mock.state not in {"idle", "ended", "fault"}:
                    raise ValueError("mock call in progress")
                args, key_input, connector = self.prepared
                budget_run_id = None
                response_stop_limit = (dict(api_budget.MANAGED_STOP_CONDITIONS)
                                       if nonbilling and args.incoming_managed_response_stop else None)
                synthetic = self.synthetic_authorization
                if synthetic is not None:
                    synthetic.begin_start(self, owner, nonce, args)
                if not nonbilling:
                    try:
                        # Persist before entering the runner. A crash or concurrent
                        # server cannot silently turn an uncertain attempt into zero.
                        if normal:
                            budget_run_id, response_stop_limit = self.budget_ledger.admit_browser_user(args)
                        elif personal:
                            budget_run_id, response_stop_limit = self.budget_ledger.admit_personal_browser(args)
                        elif external:
                            budget_run_id, response_stop_limit = self.budget_ledger.admit_external(args)
                        else:
                            budget_run_id, response_stop_limit = self.budget_ledger.admit(args.model, args.voice, args.backend_model,
                                                                 args.max_elapsed, args.max_usage_seconds,
                                                                 media=args.media, source=args.incoming_caller_source,
                                                                 managed_audio=args.incoming_managed_audio,
                                                                 incoming_wait=args.incoming_wait,
                                                                 incoming_technology=args.incoming_technology,
                                                                 incoming_local_caller=args.incoming_local_caller,
                                                                 incoming_external_consent=args.incoming_external_consent,
                                                                 incoming_profile=args.incoming_profile,
                                                                  incoming_sip_profile=getattr(args, 'incoming_sip_profile_binding', args.incoming_sip_profile),
                                                                  allow_backend_charges=args.allow_backend_charges,
                                                                   browser_audio=getattr(args, 'incoming_browser_audio', False),
                                                                    private_proxy=args.incoming_private_proxy,
                                                                    technical_short=args.incoming_technical_short,
                                                                    managed_response_stop=args.incoming_managed_response_stop,
                                                                    capture_policy=True)
                    except (OSError, ValueError, UnicodeError, TypeError):
                        if synthetic is not None:
                            synthetic.invalidate(self)
                        raise ValueError("paid trial budget is unresolved") from None
                if synthetic is not None:
                    synthetic.activate(self)
                self.browser_user_active_nonce = self.preparation_nonce if normal else None
                self.prepared, self.owner = None, None
                self.preparation_nonce = None
                self.preparation_mode = None
                self.personal_browser_prepared = False
                self.personal_browser_active = personal
                self.browser_user_active_owner = owner if normal else None
                self.rearmed_binding = None
                # The old detached console remains readable until the next
                # explicit start; it must not receive the new call's actions.
                self.current = self.result = None
                self.active_test_backend = connector is not None
                self.browser_audio = getattr(args, 'incoming_browser_audio', False)
                self.stop_event = threading.Event()
                if args.incoming_technical_short:
                    # Includes lock/admission/thread scheduling, not just connection.
                    args.incoming_started_at = requested_at
                self.private_budget = (api_budget.PrivateResponsesBudget(self.budget_ledger, budget_run_id, self.stop_event)
                                       if budget_run_id is not None and args.incoming_private_proxy else None)
                self.phase = "starting"
                try:
                    self.thread = threading.Thread(target=self._run, args=(args, key_input, connector, budget_run_id,
                                                                          response_stop_limit, self.private_budget, personal, captured_mode), daemon=True)
                    self.thread.start()
                except BaseException as error:
                    if synthetic is not None:
                        synthetic.invalidate(self)
                    key_input.clear()
                    if hasattr(args, 'incoming_sip_profile_binding'):
                        args.incoming_sip_profile = None
                    self.result = {"reason": "error", "finalization": "not-started",
                                   "channel_end_confirmed": False, "owned_pbx_stopped": False,
                                   "connection_attempts": 0, "elapsed_seconds": None, "usage_seconds": None,
                                   "startup_diagnostic": clean_startup_diagnostic({"failure": "thread_start"})}
                    if budget_run_id is not None:
                        try:
                            self.budget_ledger.finish(budget_run_id, self.result)
                            self.result["budget_recorded"] = True
                        except (OSError, ValueError, UnicodeError, TypeError):
                            self.result["budget_recorded"] = False
                    self.phase, self.thread, self.stop_event = "finished", None, None
                    if args.incoming_managed_audio:
                        self._release_audio_on_failure()
                    if isinstance(error, Exception):
                        raise ValueError("trial start unavailable") from None
                    raise
            finally:
                self.mock.action_lock.release()

    def _run(self, args, key_input, connector, budget_run_id=None, response_stop_limit=None, private_budget=None, personal=False, captured_mode=None):
        managed = getattr(args, "incoming_managed_audio", False) is True
        retain_audit = getattr(args, "incoming_reception_audit", False) is True
        reception_audit = None
        reception_diagnostics = None
        adapter_started = False
        response_stop_requested = False
        response_observation_failed = False
        managed_stop = (ManagedResponseStop(response_stop_limit['managed_stop_observed_responses'], self.stop_event)
                        if isinstance(response_stop_limit, dict) and response_stop_limit == api_budget.MANAGED_STOP_CONDITIONS
                        else None)
        managed_audio_failed = False
        def managed_failure(console, code, error=None):
            nonlocal managed_audio_failed
            note = getattr(console, 'note_media_failure', None)
            if callable(note):
                note('managed-audio', code, error)
            precedes = getattr(console, 'media_fault_precedes_finish', None)
            if callable(precedes) and not precedes():
                return
            managed_audio_failed = True
            console.managed_audio_failed = True
            self.stop_event.set()

        def observe(stage, console):
            nonlocal adapter_started, response_stop_requested, response_observation_failed, reception_audit, reception_diagnostics, managed_audio_failed
            with self.lock:
                # A timed-out short runner may still be unwinding in its owned
                # reaper. Its late callbacks cannot revive public trial state.
                if self.phase == 'finished':
                    return
                self.current = console
                stopping = self.stop_event.is_set()
                if stage in {"stopping", "finished"}:
                    self.phase = "stopping"
                if stopping:
                    console.cancel.set()
                elif stage not in {"stopping", "finished"} and self.phase == "starting":
                    self.phase = "running"
            if retain_audit and stage == "finished":
                reception_audit = reception_audit_metadata(getattr(console, "summary", None))
                summary = getattr(console, "summary", None)
                rows = summary.get("reception_diagnostics") if isinstance(summary, dict) else None
                reception_diagnostics = copy.deepcopy(rows) if isinstance(rows, list) else None
            if response_stop_limit is not None and managed_stop is None and stage == "poll" and not stopping:
                try:
                    private_count = private_budget.count() if private_budget is not None else 0
                    remaining = response_stop_limit - private_count
                    response_stop_requested = remaining <= 0 or observed_responses_reached(console.status(), remaining)
                except Exception:
                    response_observation_failed = True
                if response_stop_requested or response_observation_failed:
                    self.stop_event.set()
                    console.cancel.set()
            if (managed and stage == "poll" and not stopping and not self.stop_event.is_set() and
                    getattr(console, 'state', None) not in {'ending', 'ended'}):
                try:
                    if not adapter_started and getattr(console, "local_caller", None) is not None:
                        if getattr(args, "incoming_conversation_timed", False):
                            self.audio.start_adapter(self.port, max_seconds=(args.max_elapsed +
                                api_budget.STARTUP_GRACE_SECONDS + api_budget.CLOSE_GRACE_SECONDS))
                        else:
                            self.audio.start_adapter(self.port)
                        adapter_started = True
                    elif adapter_started and not self.audio.adapter_healthy():
                        managed_failure(console, 'adapter-unhealthy')
                except Exception as error:
                    managed_failure(console, 'adapter-start-or-check', error)
            if self.observer:
                self.observer(stage, console)
        result = None
        try:
            mode = getattr(args, 'budget_mode', None)
            if ((captured_mode is not None and mode != captured_mode) or
                    (personal and (getattr(args, 'personal_browser_grant', None) is not True or
                                   mode != api_budget.EXTERNAL_SELF_CONFIRMATION)) or
                    (mode == api_budget.BROWSER_USER_OPERATION and
                     (captured_mode != api_budget.BROWSER_USER_OPERATION or
                      not api_budget.browser_user_settings_approved(args) or
                      api_budget._runtime_fingerprint() != api_budget._LOADED_FINGERPRINT)) or
                    (mode == api_budget.EXTERNAL_SELF_CONFIRMATION and
                     (api_budget.external_price_status() != 'valid' or not api_budget.external_settings_approved(args) or
                      api_budget._runtime_fingerprint() != api_budget._LOADED_FINGERPRINT or
                      (self.synthetic_authorization is not None and
                       not self.synthetic_authorization.run_allowed(self, args))))):
                result = {"reason": "price-or-settings-unavailable", "finalization": "not-started",
                          "connection_attempts": 0, "usage_seconds": None, "backend_usage": []}
            else:
                options = {'connector': connector, 'stdin': key_input, 'stop_event': self.stop_event,
                           'observer': observe, 'history_store': self.history_store}
                if personal:
                    options['personal_browser_grant'] = True
                if captured_mode == api_budget.BROWSER_USER_OPERATION:
                    options['browser_user_operation'] = True
                if private_budget is not None:
                    options['private_budget'] = private_budget
                if managed_stop is not None:
                    options['managed_stop'] = managed_stop
                result = live_trial.run(args, **options)
            # No exception text, transcripts, backend data or input settings.
            reason = result.get("reason")
            if managed_audio_failed and reason == 'interrupted':
                reason = 'media-fault'
            allowed = {"error", "interrupted", "incoming-timeout", "incoming-fault", "cleanup-unconfirmed",
                       "elapsed-limit", "usage-limit", "local-end", "remote-end", "channel-ended", "test-stop", "media-fault",
                       "reception-complete", "no-response", "price-or-settings-unavailable"}
            visible = {"reason": reason if reason in allowed else "other",
                       "finalization": result.get("finalization") if result.get("finalization") in {"closed", "unconfirmed", "not-started"} else "unconfirmed",
                       "channel_end_confirmed": result.get("channel_end_confirmed") is True,
                       "owned_pbx_stopped": result.get("owned_pbx_stopped") is True}
            for name in ("connection_attempts", "elapsed_seconds", "usage_seconds", "conversation_seconds"):
                value = result.get(name)
                try:
                    visible[name] = value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
                except OverflowError:
                    visible[name] = None
            visible["elapsed_limit_exceeded"] = result.get("elapsed_limit_exceeded") if type(result.get("elapsed_limit_exceeded")) is bool else None
            visible["startup_diagnostic"] = clean_startup_diagnostic(result.get("startup_diagnostic"))
            if isinstance(result.get('media_diagnostic'), dict):
                visible['media_diagnostic'] = copy.deepcopy(result['media_diagnostic'])
            no_response = result.get('no_response')
            if isinstance(no_response, dict):
                visible['no_response'] = {
                    'state': no_response.get('state') if no_response.get('state') in
                             {'not-started', 'question', 'waiting', 'prompt-sending', 'after-prompt', 'ending-sending', 'finish'} else 'unconfirmed',
                    'prompt': no_response.get('prompt') if no_response.get('prompt') in
                              {'not-requested', 'requested', 'sent', 'unconfirmed'} else 'unconfirmed',
                    'ending': no_response.get('ending') if no_response.get('ending') in
                              {'not-requested', 'requested', 'sent', 'unconfirmed'} else 'unconfirmed',
                    'interpretation': 'local-output-observation-not-listening'}
            if response_stop_limit is not None:
                visible["response_stop_requested"] = managed_stop.requested if managed_stop is not None else response_stop_requested
                visible["response_stop_observation_failed"] = managed_stop.failed if managed_stop is not None else response_observation_failed
            capture = result.get("diagnostic_audio")
            if isinstance(capture, dict):
                visible["diagnostic_audio"] = {k: capture.get(k) for k in ("saved", "pcmu_bytes", "pcm_bytes")}
        except Exception:
            visible = {"reason": "error", "finalization": "unconfirmed",
                       "startup_diagnostic": clean_startup_diagnostic({"failure": "unknown"})}
        finally:
            if private_budget is not None:
                self.stop_event.set()
                if result is None or result.get('cleanup_running') is not True:
                    try:
                        private_budget.seal()
                    except Exception:
                        pass  # finish atomically seals too; failures retain the pending intent.
            key_input.clear()
            if hasattr(args, 'incoming_sip_profile_binding'):
                args.incoming_sip_profile = None
            # Also cover runner exceptions or early returns that never notified
            # the observer; release is never advertised as running media.
            with self.lock:
                if self.phase in {"starting", "running"}:
                    self.phase = "stopping"
            if managed:
                try:
                    self.audio.release()
                except Exception:
                    pass  # Snapshot reports unconfirmed separately from runner cleanup.
                with self.lock:
                    if self.audio.phase == "idle":
                        self.audio_owner = None
        if retain_audit:
            visible["reception_audit"] = reception_audit
            visible["reception_diagnostics"] = reception_diagnostics
        if budget_run_id is not None:
            try:
                if result is not None and result.get('cleanup_running') is True:
                    # The owned reaper may still be unwinding: do not release
                    # the durable intent or claim that its usage is final.
                    visible["budget_recorded"] = False
                else:
                    self.budget_ledger.finish(budget_run_id, result)
                    visible["budget_recorded"] = True
            except (OSError, ValueError, UnicodeError, TypeError):
                # The durable pending marker must remain unresolved on failure.
                visible["budget_recorded"] = False
        if getattr(args, 'incoming_technical_short', False) is True:
            # Include local journal sealing and ledger persistence in the
            # public receipt; a slow filesystem cannot be hidden by the
            # runner's earlier timestamp or presented as on-time recovery.
            started = getattr(args, 'incoming_started_at', None)
            if type(started) in (int, float) and math.isfinite(started):
                total = max(0, time.monotonic() - started)
                visible['elapsed_seconds'] = round(total, 3)
                visible['elapsed_limit_exceeded'] = (visible.get('elapsed_limit_exceeded') is True or
                                                     total > api_budget.TECHNICAL_SECONDS)
        with self.lock:
            # The closed console can retain the adapter and WebSocket handshake
            # headers. Keep only its detached public status, never the engine.
            try:
                self.current = (FrozenConsole(self.current.status()) if self.current is not None and
                                not (result and result.get('cleanup_running') is True) else None)
            except Exception:
                self.current = None
            self.result = visible
            self.phase = "finished"

    def cancel(self, owner, nonce=None):
        caller = peer = private_budget = None
        with self.lock:
            if self.phase == "prepared" and self.owner == owner:
                self._clear_prepared()
                self.prepared, self.owner, self.phase = None, None, "idle"
                if self.audio and self.audio_owner == owner:
                    self.audio.release()
                    self.audio_owner = None
            elif self.phase in {"starting", "running", "stopping"}:
                if self.browser_user_active_owner is not None and (
                        owner != self.browser_user_active_owner or not isinstance(nonce, str) or
                        not self.browser_user_active_nonce or
                        not secrets.compare_digest(nonce, self.browser_user_active_nonce)):
                    raise ValueError("stale or foreign trial cancellation")
                self.phase = "stopping"
                self.stop_event.set()
                private_budget = self.private_budget
                if self.current is not None:
                    self.current.cancel.set()
                    caller = getattr(self.current, "local_caller", None)
                    resources = getattr(self.current, "resources", None)
                    if isinstance(resources, dict):
                        peer = resources.get("ai")
            else:
                raise ValueError("nothing to cancel")
        # The stop event is a request to the runner, not an acknowledgement
        # that either media direction is closed. Gate any already-created
        # external caller and AI peer before replying. Do not hold the setup
        # lock while acquiring their media locks. A startup without either
        # object is still cancelled by the event and the console cancel flag.
        errors = []
        if private_budget is not None:
            try:
                private_budget.seal()
            except Exception:
                errors.append('private accounting')
        for obj, method in ((caller, "gate_external"), (peer, "gate")):
            if obj is not None:
                try:
                    getattr(obj, method)()
                except Exception as error:
                    errors.append(error)
        if errors:
            raise ValueError("media gate unconfirmed") from None

    def disconnected(self, owner):
        stop_synthetic = False
        stop_personal = False
        active_nonce = None
        with self.lock:
            if self.personal_browser_owner == owner:
                stop_personal = self.personal_browser_active and self.phase in {"starting", "running", "stopping"}
            if self.browser_user_active_owner == owner:
                stop_personal = self.phase in {"starting", "running", "stopping"}
                active_nonce = self.browser_user_active_nonce
            synthetic = self.synthetic_authorization
            if synthetic is not None and synthetic.owner == owner and synthetic.state not in {"new", "invalid"}:
                stop_synthetic = self.phase in {"starting", "running", "stopping"}
                synthetic.invalidate(self)
            if self.phase == "prepared" and self.owner == owner:
                self._clear_prepared()
                self.prepared, self.owner, self.phase = None, None, "idle"
            if self.audio and self.audio_owner == owner:
                try:
                    if self.phase in {"idle", "finished"}:
                        self.audio.release()
                except ValueError:
                    pass
                finally:
                    # Detach even during a running trial, without stopping it.
                    # Only once it ends may a new socket retry an unconfirmed
                    # cleanup; it never inherits the active trial's grant.
                    self.audio_owner = None
        if stop_synthetic or stop_personal:
            try:
                self.cancel(owner, nonce=active_nonce)
            except ValueError:
                pass  # The runner still observes its stop request and cleanup state.

    def clear_transcript(self, binding):
        # Called only from the same-origin, token-checked setup channel. The
        # setup lock serializes this with the switch to a FrozenConsole.
        with self.lock:
            if (self.phase not in {"running", "stopping", "finished"} and
                    not (self.phase == "idle" and isinstance(self.current, FrozenConsole))) or self.current is None:
                raise ValueError("no retained trial transcript")
            self.current.clear_transcript(binding)

    def reset(self):
        with self.lock:
            if self.phase != "finished" or (self.thread and self.thread.is_alive()):
                raise ValueError("trial is not finished")
            if self.browser_user_active_owner is not None and not self._normal_cleanup_confirmed():
                raise ValueError("trial cleanup is unconfirmed")
            self.current, self.result, self.thread, self.stop_event = None, None, None, None
            self.private_budget = None
            self.active_test_backend = None
            self.personal_browser_active = False
            self.browser_user_active_owner = None
            self.browser_user_active_nonce = None
            self.rearmed_binding = None
            self.phase = "idle"

    def close(self):
        with self.lock:
            if self.prepared:
                self._clear_prepared()
                self.prepared, self.owner = None, None
            if self.stop_event:
                self.stop_event.set()
            if self.current is not None and hasattr(self.current, "cancel"):
                self.current.cancel.set()
            thread = self.thread
        if thread:
            # incoming.run can wait for its start thread and then do bounded
            # forced cleanup; do not silently report shutdown while it runs.
            thread.join(timeout=60)
            if thread.is_alive():
                raise RuntimeError("trial cleanup is unconfirmed")
        try:
            if self.audio and self.audio.phase != "idle":
                self.audio.release()
        finally:
            self.key_store.close()


class FrozenConsole:
    # Keep the existing JSON-inspectable retained state in __dict__; the lock
    # contains no trial data and must not change that diagnostic contract.
    __slots__ = ("_lock", "__dict__")

    def __init__(self, status):
        self._lock = threading.Lock()
        self._status = copy.deepcopy(status)

    def status(self):
        with self._lock:
            return copy.deepcopy(self._status)

    def clear_transcript(self, binding):
        # ConsoleSwitch selects the target under the setup lock, but invokes
        # status outside it. Keep the detached read and clear/revision atomic.
        with self._lock:
            actual = self._status.get("transcript") or {}
            if (not isinstance(binding, dict) or type(binding.get("connection_generation")) is not int or
                    binding.get("call_record_id") != actual.get("call_record_id") or
                    binding.get("connection_generation") != actual.get("connection_generation") or
                    not actual.get("call_record_id") or self._status.get("transcript") is None):
                raise ValueError("stale transcript binding")
            view = self._status["transcript"]
            view["fragments"] = []
            view["revision"] += 1

    def browser_binding_current(self, _binding):
        return False

    def action(self, _command, *, browser=False):
        raise ValueError("trial already finished")


class ConsoleSwitch:
    """Expose the runner's actual console, not a second call or UI engine."""
    def __init__(self, setup):
        self.setup = setup

    @property
    def closed(self):
        return self.setup.mock.closed

    def __getattr__(self, name):
        with self.setup.lock:
            target = self.setup.current or self.setup.mock
        return getattr(target, name)

    def action(self, command, browser=False, trusted_browser=False):
        with self.setup.lock:
            if browser and self.setup.live_origin_required() and not trusted_browser:
                raise ValueError("untrusted Live control")
            target = self.setup.current
            if self.setup.phase != "idle" and target is None:
                # A different socket may prepare while a mock action is still
                # running. Permit only the existing mock stop in that case;
                # never route other commands or an idle stop to the mock.
                mock_stop = (self.setup.phase == "prepared" and command.get("action") == "stop" and
                             (self.setup.mock.call is not None or self.setup.mock_actions > 0))
                if not mock_stop:
                    raise ValueError("trial is starting")
            target = target or self.setup.mock
            is_mock = target is self.setup.mock
            if is_mock:
                self.setup.mock_actions += 1
        try:
            return target.action(command, browser=browser)
        finally:
            if is_mock:
                with self.setup.lock:
                    self.setup.mock_actions -= 1
