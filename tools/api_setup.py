"""Local setup for the existing console and single-use Live runner.

This is not an authentication system. The enclosing host verifies the peer,
Host and Origin before exposing this controller to a browser.
"""
import copy
import dataclasses
import math
import os
import re
import secrets
import stat
import threading
import time
import uuid

import live_trial
import api_budget
from private_store import DEFAULT_DIRECTORY as PRIVATE_DIRECTORY, PrivateKeyStore, valid_key

PROVIDERS = ("openai", "gemini")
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
        self.phone_last_skip = None
        self.phone_last_session = None
        # Caller audio counts of the last answered call (no audio or identifiers).
        self.phone_last_audio = None
        self.phone_hangup = None  # What became of the call after a failed phone reception.
        self.phone_left_call = None  # The same for the tray, while the call may be connected.
        self.phone_proxy_selected = False  # Display only; never authorizes a private request.
        self.owner = None
        self.current = None
        self.result = None
        self.stop_event = None
        self.private_budget = None
        self.thread = None
        self.mock_actions = 0
        self.active_test_backend = None
        self.browser_audio = False
        self.phone_worker_factory = None  # Only a trusted local supervisor can supply this; never a UI path.
        self.phone_package_status = "unconfirmed"
        # Registering the phone worker from the setup screen: the Windows tray,
        # which polls /tray-status, runs its own confirmation (yes, developer
        # mode, administrator approval). This only passes the request on and
        # reads the package inventory again until the worker is there.
        self.tray_seen = None
        self.phone_enable_request = 0
        self.phone_enable_taken = 0
        self.phone_enable_recheck = None
        self.phone_enable_deadline = 0.0
        self.phone_enable_inventory = None  # Desk checks only; None reads normal_policy.approved_worker.
        self.phone_session = None
        # Headset hands-free (HFP AG) off during real phone standby; None when
        # not registered on this PC. Desk checks replace it with None.
        from windows_phone import headset_switch
        self.headset_switch = headset_switch.default()
        self.phone_headset = None
        # Identity of the headset registration found outdated; it stays valid
        # until the registration changes or a later check finds it in order.
        self.headset_outdated = None
        self.headset_checked = False
        self.phone_test_ledger = None  # Explicit isolated nonbilling integration tests only.
        self.phone_capability = None
        self.phone_active_owner = None
        self.phone_active_nonce = None
        self.phone_operation_mode = None
        self.release_status = "unavailable"
        self.release_reason = None
        self.release_error = None
        self.release_owner = None
        self.audio, self.port, self.audio_owner = audio, port, None
        self.key_store = key_store if key_store is not None else PrivateKeyStore()
        # A separate private store, so an OpenAI key is never sent to Google.
        self.gemini_key_store = PrivateKeyStore(PRIVATE_DIRECTORY.with_name("gemini-private"))
        # Fixed-line (HGW IP extension) settings in their own private store.
        # The password is never sent back to the screen.
        from fixed_line import FixedLineStore, LineStatus
        self.fixed_line_store = FixedLineStore()
        self.fixed_line_status = LineStatus()
        self._fixed_line_public = None
        # In-process desk-check hook only (registrar port, local address and
        # ports of a local mock gateway); never set from the screen.
        self.fixed_line_network = None
        self.fixed_line_check = None
        self.fixed_line_last_result = None
        # "固定電話の通信を許可する" requests for the Windows tray (like the
        # phone worker registration), and a short cache of the network status.
        self.fixed_network_request = 0
        self.fixed_network_taken = 0
        self.fixed_network_cache = None
        self.fixed_network_probe = None  # Desk checks only: replaces fixed_line.network_status.
        self.budget_ledger = budget_ledger if budget_ledger is not None else api_budget.BudgetLedger()
        if budget_ledger is None:
            # No earlier server process can still finish its own pending intent.
            self.budget_ledger.finish_stale_pending()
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

    # Reception states in which a conversation is, or may still be, connected.
    TRAY_CALL_STATES = frozenset({"greeting", "mock-ai", "preparing", "human", "handoff-failed", "handset",
                                  "ending", "incoming-media-lost", "mobile-media-lost"})

    def tray_state(self, console_state=None):
        """"call", "standby" or "stopped" for the Windows tray; no call details."""
        with self.lock:
            session = self.phone_session
            if session is not None and session.admitted.is_set() and not session.finished.is_set():
                return "call"
            if console_state in self.TRAY_CALL_STATES:
                return "call"
            if self.phase in {"starting", "running", "stopping"}:
                return "standby"
            return "stopped"

    # Outcomes after which the call of a failed reception may still be connected.
    LEFT_CALL_RESULTS = frozenset({"left-connected", "state-unknown"})

    def _note_left_call(self, session, result):
        """Keep the tray notice of one failed reception current (lock held)."""
        if result in self.LEFT_CALL_RESULTS:
            self.phone_left_call = {"id": session.failure[0], "result": result}
        elif self.phone_left_call and self.phone_left_call["id"] == session.failure[0]:
            self.phone_left_call = None

    def _observe_phone_failure(self):
        """Publish a failed reception's call while its worker is still released (lock held)."""
        session = self.phone_session
        live = getattr(session, "live_hangup_result", None)
        result = live() if callable(live) else None
        if result is None:
            return
        notice = self.phone_hangup
        if notice is None or (notice["recorded"] is None and notice["result"] != result):
            self.phone_hangup = {"result": result, "recorded": None, "at": time.strftime("%H:%M:%S")}
            self._note_left_call(session, result)

    def tray_left_call(self):
        """A failed reception whose call may still be connected; no call details."""
        with self.lock:
            self._observe_phone_failure()
            return dict(self.phone_left_call) if self.phone_left_call else None

    # Package states the tray's "スマホ受付を有効にする" can change while this
    # server runs: none registered. (Replacing another version needs DenwaMate
    # stopped; the next start offers that.)
    PHONE_ENABLE_PACKAGES = frozenset({"absent"})
    TRAY_FRESH_SECONDS = 15
    PHONE_RECHECK_SECONDS = 3
    PHONE_RECHECK_LIMIT_SECONDS = 900

    def _phone_enable_state(self):
        """'available', 'requested', 'opened' or None for the setup screen (lock held)."""
        if self.phone_worker_factory is not None:
            return None
        if self.phone_enable_request > self.phone_enable_taken:
            return "requested"
        if self.phone_enable_recheck is not None and self.phone_enable_recheck.is_alive():
            return "opened"
        if (self.tray_seen is not None and time.monotonic() - self.tray_seen < self.TRAY_FRESH_SECONDS and
                self.phone_package_status in self.PHONE_ENABLE_PACKAGES):
            return "available"
        return None

    def _headset_outdated_state(self):
        """None, or how an outdated headset registration can be renewed (lock held).

        'available' and 'requested' go through the tray's "スマホ受付を有効にする",
        'standby' has to end the standby first, 'menu' means no tray is polling.
        """
        if self.headset_outdated is None or self.headset_switch is None:
            return None
        registration = self.headset_switch.registration()
        if registration is None or registration[1] != self.headset_outdated:
            self.headset_outdated = None  # Renewed or removed since the check.
            return None
        if self.phase not in {"idle", "prepared", "finished"}:
            return "standby"
        if self.phone_enable_request > self.phone_enable_taken:
            return "requested"
        if self.tray_seen is not None and time.monotonic() - self.tray_seen < self.TRAY_FRESH_SECONDS:
            return "available"
        return "menu"

    def _check_headset_registration(self):
        """Ask Windows (read-only) whether the registered headset was replaced by another."""
        from windows_phone import device_check
        switch = self.headset_switch
        registration = switch.registration() if switch is not None else None
        outdated = device_check.headset_outdated(registration[0]) if registration else None
        with self.lock:
            if outdated is not None:
                self.headset_outdated = registration[1] if outdated else None

    def _check_headset_later(self, missing):
        """Windows is asked only when the switch's last run missed a registered device."""
        if missing:
            threading.Thread(target=self._check_headset_registration, name="headset-check", daemon=True).start()

    def request_phone_enable(self, owner):
        """Ask the Windows tray to open its phone worker registration."""
        with self.lock:
            if not owner or (self._phone_enable_state() not in {"available", "opened"} and
                             self._headset_outdated_state() != "available"):
                raise ValueError("phone enable unavailable")
            self.phone_enable_request += 1

    def tray_phone_enable(self):
        """The latest registration request for the tray; marks the tray as present."""
        with self.lock:
            self.tray_seen = time.monotonic()
            if not self.headset_checked:
                self.headset_checked = True
                if self.headset_switch is not None:
                    from windows_phone.headset_switch import summary
                    try:
                        missing = summary(self.headset_switch.state().get("last"))["missing"]
                    except (OSError, ValueError, AttributeError):
                        missing = []
                    self._check_headset_later(missing)
            if self.phone_enable_request > self.phone_enable_taken:
                self.phone_enable_taken = self.phone_enable_request
                self.phone_enable_deadline = time.monotonic() + self.PHONE_RECHECK_LIMIT_SECONDS
                if self.phone_enable_recheck is None or not self.phone_enable_recheck.is_alive():
                    self.phone_enable_recheck = threading.Thread(target=self._recheck_phone_worker,
                                                                 name="phone-enable-recheck", daemon=True)
                    self.phone_enable_recheck.start()
            return self.phone_enable_request

    def _recheck_phone_worker(self):
        # The same read-only inventory as at startup; never activates a phone.
        inventory = self.phone_enable_inventory
        if inventory is None:
            from windows_phone.normal_policy import approved_worker as inventory
        while True:
            time.sleep(self.PHONE_RECHECK_SECONDS)
            with self.lock:
                if self.phone_worker_factory is not None or time.monotonic() > self.phone_enable_deadline:
                    return
            try:
                status, factory = inventory()
            except Exception:
                continue
            with self.lock:
                if self.phone_worker_factory is not None:
                    return
                self.phone_package_status = status
                if factory is not None:
                    self.phone_worker_factory = factory
                    if self.port == 8765 and self.phone_enable_inventory is None:
                        try:
                            from windows_phone.normal_policy import release_availability
                            self.release_status = release_availability()
                        except Exception:
                            pass
                    return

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
            from windows_phone.normal_policy import NormalWorker
            self._rearm_saved_normal_call()
            self._observe_phone_failure()
            test_backend = (self.prepared[2] is not None if self.prepared else
                            self.active_test_backend if self.active_test_backend is not None else self.connector is not None)
            try:
                key_state = "saved" if self.key_store.exists() else "not_saved"
            except (OSError, ValueError, UnicodeError):
                key_state = "unavailable"
            try:
                gemini_key_state = "saved" if self.gemini_key_store.exists() else "not_saved"
            except (OSError, ValueError, UnicodeError):
                gemini_key_state = "unavailable"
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
            # The preparation is consumed by start(), but its normal policy
            # still governs standby and the retained result until reset().
            phone_operation = (self.phone_operation_mode == api_budget.PHONE_USER_OPERATION or
                (self.prepared and self.prepared[2] is None and
                 (getattr(self.prepared[0], "incoming_phone_factory", None) or
                  getattr(self.prepared[0], "incoming_fixed_line", None))))
            if phone_operation:
                allowed = self.budget_ledger.phone_standby_allowed()
                budget = dict(mode=api_budget.PHONE_USER_OPERATION,allowed=allowed,
                              reason="user_confirmation" if allowed else "unavailable",monetary_cap_guaranteed=False)
            return {"phase": self.phase, "result": self.result, "test_backend": test_backend,
                    "phone_release": self.release_status, "phone_release_available": self._can_request_phone_release(),
                    **({"phone_reason": self.release_reason} if self.release_reason else {}),
                    **({"phone_release_error": dict(self.release_error)} if self.release_error else {}),
                    "windows_phone_available": self.phone_worker_factory is not None and
                        (self.connector is not None or isinstance(self.phone_worker_factory, NormalWorker)),
                    "windows_phone_package": self.phone_package_status,
                    "windows_phone_enable": self._phone_enable_state(),
                    "windows_phone_waiting": bool(self.phone_session and self.phone_session.idle_route.is_set() and
                                                  not self.phone_session.admitted.is_set() and not self.phone_session.finished.is_set()
                                                  and self.phase=="starting" and not self.stop_event.is_set()),
                    "rearmed_binding": self.rearmed_binding if self.phase == "idle" else None,
                    "phone_last_skip": self.phone_last_skip,
                    "phone_headset": self.phone_headset if self.phase == "starting" else None,
                    "phone_headset_outdated": self._headset_outdated_state(),
                    "phone_route_can": (getattr(self.phone_session, "route_can", None)
                                        if self.phone_session is not None and self.phase == "starting" else None),
                    "phone_session_error": getattr(self.phone_last_session, "error", None),
                    "phone_hangup": dict(self.phone_hangup) if self.phone_hangup else None,
                    "phone_last_outcome": getattr(getattr(getattr(self.phone_last_session, "owner", None),
                                                          "retention", None), "outcome", None),
                    "phone_last_media": getattr(getattr(getattr(self.phone_last_session, "owner", None),
                                                        "retention", None), "media", None),
                    "phone_last_audio": copy.deepcopy(self.phone_last_audio),
                     **({"run_nonce": self.browser_user_active_nonce}
                       if owner is not None and owner == self.browser_user_active_owner and
                        self.browser_user_active_nonce is not None else {}),
                    **({"run_nonce": self.phone_active_nonce} if owner is not None and
                       owner == self.phone_active_owner and self.phone_active_nonce is not None else {}),
                    **({"preparation_nonce": self.preparation_nonce} if external and owner == self.owner else {}),
                    "key_state": key_state, "gemini_key_state": gemini_key_state, "budget": budget, "browser_user_budget": normal_budget,
                     "managed_audio": bool(self.prepared and self.prepared[0].incoming_managed_audio),
                     "pjsip_plan_binding": (getattr(self.prepared[0], 'incoming_sip_profile_binding', None)
                                             if self.prepared else None),
                      "private_proxy_selected": (bool(getattr(self.prepared[0], 'incoming_private_proxy', False))
                                                 if self.prepared else self.phase in {"starting", "running", "stopping"}
                                                 and self.phone_proxy_selected),
                     "browser_audio_selected": browser_audio_selected,
                     "live_audio_capture": bool(self.prepared and getattr(self.prepared[0], "incoming_live_capture_directory", None)),
                    "reception_audit": bool(self.prepared and getattr(self.prepared[0], "incoming_reception_audit", False)),
                    "external_audio": audio,
                    "fixed_line": {"settings": self.fixed_line_public(),
                                   "network": self.fixed_network_status(),
                                   "status": self.fixed_line_status.snapshot(),
                                   "check": dict(self.fixed_line_check) if self.fixed_line_check else None,
                                   "last_result": copy.deepcopy(self.fixed_line_last_result),
                                   "call": (self.current.handset_status()
                                            if callable(getattr(self.current, "handset_status", None)) and
                                            getattr(self.current, "fixed_line", None) is not None else None),
                                   "active": bool(self.phase in {"starting", "running", "stopping"} and
                                                  self.phone_active_owner is not None and
                                                  self.phone_session is None and
                                                  self.fixed_line_status.state()[0] != "stopped")}}

    def _can_request_phone_release(self):
        from windows_phone.normal_policy import NormalWorker, release_availability
        return (self.release_status in {"available", "cancelled", "refused"} and self.phase == "idle" and
                self.release_owner is None and self.prepared is None and self.phone_session is None and
                self.current is None and self.owner is None and self.phone_active_owner is None and self.audio_owner is None and
                not self.mock_actions and self.mock.call is None and self.mock.state == "idle" and
                (self.audio is None or self.audio.phase == "idle") and self.port == 8765 and self.connector is None and
                self.personal_browser_capability is None and self.synthetic_authorization is None and
                isinstance(self.phone_worker_factory, NormalWorker) and self.budget_ledger.phone_standby_allowed() and
                release_availability() == "available")

    def request_phone_release(self, owner):
        from windows_phone.normal_policy import request_release, RELEASE_REASONS
        with self.lock:
            if not owner or not self._can_request_phone_release():
                raise ValueError("phone release unavailable")
            worker = self.phone_worker_factory
            cancelled = threading.Event()
            def run():
                outcome = "unconfirmed"
                try: outcome = request_release(worker, cancelled)
                except Exception: pass  # Only a confirmed native result may be projected to a browser.
                finally:
                    with self.lock:
                        self.release_status, self.release_owner = outcome, None
                        reason = worker.release_reason
                        self.release_reason = reason if reason in RELEASE_REASONS else None
                        self.release_error = (dict(worker.release_error, saved=worker.release_error_saved)
                                              if worker.release_error else None)
                        self.phase, self.thread, self.stop_event = "idle", None, None
            self.release_owner, self.release_status = owner, "confirming"
            self.release_reason = None
            self.release_error = None
            self.phase, self.stop_event = "phone-recovery", cancelled
            self.thread = threading.Thread(target=run, name="phone-release", daemon=True)
            try: self.thread.start()
            except BaseException:
                self.release_status, self.release_owner = "unconfirmed", None
                self.phase, self.thread, self.stop_event = "idle", None, None
                raise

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

    def _provider_store(self, data, allowed):
        """Key store for the requested provider; OpenAI when none is named."""
        if data is None:
            data = {}
        if not isinstance(data, dict) or not set(data) <= allowed | {"provider"}:
            raise ValueError("invalid key request")
        provider = data.get("provider", "openai")
        if provider not in PROVIDERS:
            raise ValueError("invalid AI provider")
        return self.gemini_key_store if provider == "gemini" else self.key_store

    def save_key(self, data):
        store = self._provider_store(data, {"key"})
        if "key" not in data or not valid_key(data["key"]):
            raise ValueError("invalid key")
        with self.lock:
            if self.phase != "idle":
                raise ValueError("trial is not idle")
            try:
                store.save(data.pop("key"))
            except (OSError, UnicodeError, ValueError):
                raise ValueError("private store unavailable") from None

    def delete_key(self, data=None):
        store = self._provider_store(data, set())
        with self.lock:
            if self.phase not in {"idle", "prepared", "finished"}:
                raise ValueError("trial is running")
            if self.prepared:
                self._clear_prepared()
                self.prepared, self.owner, self.phase = None, None, "idle"
            try:
                store.delete()
            except (OSError, UnicodeError, ValueError):
                raise ValueError("private store unavailable") from None

    def fixed_line_public(self):
        """Saved HGW settings for the screen (never the passwords), or None."""
        with self.lock:
            if self._fixed_line_public is None:
                try:
                    self._fixed_line_public = (self.fixed_line_store.load().public()
                                               if self.fixed_line_store.exists() else False)
                except (OSError, UnicodeError, ValueError):
                    self._fixed_line_public = False
            return self._fixed_line_public or None

    def save_fixed_line(self, data):
        from fixed_line import merge
        with self.lock:
            if self.phase not in {"idle", "finished"} or (self.fixed_line_check or {}).get("state") == "checking":
                raise ValueError("stop the standby before changing the fixed-line settings")
            try:
                previous = self.fixed_line_store.load() if self.fixed_line_store.exists() else None
            except (OSError, UnicodeError, ValueError):
                previous = None
            settings = merge(previous, data, **self.fixed_line_store.validate)
            try:
                self.fixed_line_store.save(settings)
            except (OSError, UnicodeError, ValueError):
                raise ValueError("private store unavailable") from None
            self._fixed_line_public = settings.public()
            self.fixed_line_check = None

    def delete_fixed_line(self):
        with self.lock:
            if self.phase not in {"idle", "finished"} or (self.fixed_line_check or {}).get("state") == "checking":
                raise ValueError("stop the standby before deleting the fixed-line settings")
            try:
                self.fixed_line_store.delete()
            except (OSError, UnicodeError, ValueError):
                raise ValueError("private store unavailable") from None
            self._fixed_line_public = False
            self.fixed_line_check = None

    FIXED_NETWORK_CACHE_SECONDS = 5

    def fixed_network_status(self):
        """Whether the fixed-line network setting is done, and if it can be started here."""
        from fixed_line import network_status
        with self.lock:
            cached = self.fixed_network_cache
            if cached is None or time.monotonic() - cached[0] > self.FIXED_NETWORK_CACHE_SECONDS:
                try:
                    status = (self.fixed_network_probe or network_status)()
                except Exception:
                    status = {"platform": "unknown", "ready": False, "mirrored": None, "firewall": None}
                cached = self.fixed_network_cache = (time.monotonic(), status)
            view = dict(cached[1])
            tray = self.tray_seen is not None and time.monotonic() - self.tray_seen < self.TRAY_FRESH_SECONDS
            view["request"] = ("requested" if self.fixed_network_request > self.fixed_network_taken else
                               "available" if tray and view["platform"] == "wsl" else None)
            return view

    def request_fixed_network(self, owner):
        """Ask the Windows tray to explain and set the fixed-line network."""
        with self.lock:
            if not owner or self.phase not in {"idle", "prepared", "finished"}:
                raise ValueError("fixed-line network setting unavailable")
        if self.fixed_network_status()["request"] not in {"available", "requested"}:
            raise ValueError("fixed-line network setting unavailable")
        with self.lock:
            self.fixed_network_request += 1

    def tray_fixed_network(self):
        """The latest network setting request for the tray."""
        with self.lock:
            if self.fixed_network_request > self.fixed_network_taken:
                self.fixed_network_taken = self.fixed_network_request
                self.fixed_network_cache = None  # Look again once the tray has done it.
            return self.fixed_network_request

    def check_fixed_line(self):
        """Try one registration of the saved extension (no call is made or answered)."""
        from fixed_line import check_registration
        with self.lock:
            if self.phase not in {"idle", "finished"}:
                # The running standby shows its own registration state; a second
                # registration of the same extension would replace its contact.
                raise ValueError("the standby already shows its registration")
            if (self.fixed_line_check or {}).get("state") == "checking":
                raise ValueError("registration check already running")
            try:
                settings = self.fixed_line_store.load()
            except (OSError, UnicodeError, ValueError):
                raise ValueError("fixed-line settings unavailable") from None
            network = dict(self.fixed_line_network or {})
            check = {"state": "checking", "at": time.strftime("%H:%M:%S")}
            self.fixed_line_check = check
        def work():
            try:
                outcome = check_registration(settings, network)
            except Exception:
                outcome = "error"
            with self.lock:
                if self.fixed_line_check is check:
                    self.fixed_line_check = {"state": outcome, "at": time.strftime("%H:%M:%S")}
        threading.Thread(target=work, daemon=True).start()

    def fixed_line_call_action(self, action):
        """「受話器に回す」, its cancel, or ending a call kept after the AI stopped."""
        with self.lock:
            console = self.current
            if (self.phase not in {"starting", "running", "stopping"} or console is None or
                    getattr(console, "fixed_line", None) is None):
                raise ValueError("no fixed-line call")
        if action == "fixed-handset":
            if not console.handset_call():
                raise ValueError("the house phone could not be called")
        elif action == "fixed-handset-cancel":
            console.handset_cancel()
        elif action == "fixed-hangup":
            console.release_fixed_call()
        else:
            raise ValueError("invalid fixed-line call action")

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
        phone = isinstance(data, dict) and data.get("source") == "windows-phone"
        fixed = isinstance(data, dict) and data.get("source") == "fixed-line"
        fixed_settings = None
        phone_wait = 30
        if fixed:
            # Fixed line (HGW IP extension): the same user-operated standby as
            # the phone; the HGW settings come from the private store only.
            phone_wait = data.pop("phone_answer_wait", 10)
            if type(phone_wait) is not int or not 1 <= phone_wait <= 60:
                raise ValueError("phone answer wait must be 1 to 60 whole seconds")
            if (data.get("phone_audio_consent") is not True or data.get("phone_cost_consent") is not True or
                    self.connector is not None or self.phone_session is not None or
                    self.synthetic_authorization is not None or self.personal_browser_capability is not None or
                    "external_audio_consent" in data or "sip_profile" in data or "sip_consent" in data or
                    any(data.get(k) for k in ("budget_mode", "external_cost_confirmed", "managed_audio", "browser_audio",
                                               "nonbilling_fixed_greeting", "technical_short", "managed_response_stop",
                                               "live_audio_capture"))):
                raise ValueError("fixed-line consent unavailable")
            try:
                fixed_settings = dataclasses.replace(self.fixed_line_store.load(), ring_seconds=phone_wait)
            except (OSError, ValueError, UnicodeError, TypeError):
                raise ValueError("fixed-line settings unavailable") from None
            data.pop("phone_cost_consent")
            data.pop("phone_audio_consent")
        if phone:
            phone_wait = data.pop("phone_answer_wait", 30)
            if type(phone_wait) is not int or not 1 <= phone_wait <= 60:
                raise ValueError("phone answer wait must be 1 to 60 whole seconds")
            if (data.get("phone_audio_consent") is not True or
                    data.get("phone_cost_consent") is not True):
                raise ValueError("separate phone consent unavailable")
            if self.phone_worker_factory is None:
                raise ValueError("phone worker unavailable")
            from windows_phone.normal_policy import NormalWorker
            if self.connector is None and not isinstance(self.phone_worker_factory, NormalWorker):
                raise ValueError("normal phone reception is not yet supported")
            if (self.phone_session is not None or
                    self.synthetic_authorization is not None or self.personal_browser_capability is not None or
                    "external_audio_consent" in data or data.get("phone_audio_consent") is not True or
                    data.get("phone_cost_consent") is not True or
                    any(data.get(k) for k in ("budget_mode", "external_cost_confirmed", "managed_audio", "browser_audio", "nonbilling_fixed_greeting",
                                               "technical_short", "managed_response_stop", "live_audio_capture")) or
                    (data.get("private_proxy") and self.connector is not None)):
                raise ValueError("phone worker or separate phone consent unavailable")
            data.pop("phone_cost_consent")
            data["external_audio_consent"] = data.pop("phone_audio_consent")
            data["source"] = "external-pcm"
        # Reject unexpected fields rather than retaining or reflecting them.
        expected = {"key", "model", "voice", "backend", "backend_model", "elapsed", "usage",
                    "live_consent", "backend_consent", "spec_reviewed"}
        if (not isinstance(data, dict) or not expected <= set(data) or
                set(data) - expected - {"source", "external_audio_consent", "use_saved_key", "managed_audio", "browser_audio", "live_audio_capture", "nonbilling_fixed_greeting", "reception_audit", "sip_profile", "sip_consent", "private_proxy", "technical_short", "managed_response_stop", "budget_mode", "external_cost_confirmed",
                                         "provider", "gemini_paid"}):
            raise ValueError("invalid settings")
        budget_mode = data.pop("budget_mode", None)
        if (phone or fixed) and self.connector is None:
            from windows_phone.normal_policy import MODE
            budget_mode = MODE
        cost_confirmed = data.pop("external_cost_confirmed", False)
        if budget_mode not in (None, api_budget.EXTERNAL_SELF_CONFIRMATION, api_budget.BROWSER_USER_OPERATION,
                               api_budget.PHONE_USER_OPERATION):
            raise ValueError("unapproved budget mode")
        if budget_mode == api_budget.PHONE_USER_OPERATION and not (phone or fixed):
            raise ValueError("phone settings required")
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
        if source not in {"passive", "phone-free", "external-pcm", "pjsip", "fixed-line"} or (source == "fixed-line") != fixed:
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
        provider = data.pop("provider", "openai")
        gemini_paid = data.pop("gemini_paid", False)
        if provider not in PROVIDERS or type(gemini_paid) is not bool or (provider != "gemini" and gemini_paid):
            raise ValueError("invalid AI provider")
        if provider == "gemini":
            # Real calls carry a third party's speech. Gemini's unpaid tier may
            # use and human-review content, so real reception needs the user's
            # confirmation that the key belongs to a billed (paid) project.
            if not (phone or fixed) and (budget_mode != api_budget.BROWSER_USER_OPERATION or not browser_audio):
                raise ValueError("Gemini is available for phone reception and PC conversation only")
            # The PC conversation carries only the user's own voice (unpaid
            # tier allowed for that test); a real phone call needs the paid tier.
            if (phone or fixed) and self.connector is None and gemini_paid is not True:
                raise ValueError("Gemini paid-tier confirmation required")
        key = data.pop("key")
        use_saved_key = data.pop("use_saved_key", False)
        if type(use_saved_key) is not bool or (use_saved_key and key != ""):
            raise ValueError("invalid key selection")
        if use_saved_key:
            try:
                key = (self.gemini_key_store if provider == "gemini" else self.key_store).load()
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
        if provider == "gemini" and (private_proxy or technical_short or managed_response_stop or
                                     (backend == "responses" and backend_model != data["model"])):
            # Gemini structures reception with the same Live model only.
            raise ValueError("Gemini reception settings unavailable")
        if data["live_consent"] is not True or data["spec_reviewed"] is not True:
            raise ValueError("explicit confirmation required")
        normal_user = budget_mode == api_budget.BROWSER_USER_OPERATION
        normal_phone = (phone or fixed) and self.connector is None
        if (normal_phone or normal_user) and self.connector is None:
            # Since v0.2.18 the text proxy can be used during any AI-answered
            # call: it is offered whenever this OpenAI setup supports it, not
            # chosen beforehand. Nothing is sent or charged unless the person
            # sends an instruction; the standby/call consent covers that charge.
            # A browser value (including saved settings of older versions) no
            # longer decides it.
            private_proxy = provider == "openai" and backend == "responses" and backend_model == "gpt-6-luna"
        if normal_user and (data["elapsed"], data["usage"]) != (0, 0):
            raise ValueError("normal browser calls require user-controlled timing")
        for field in ("elapsed", "usage"):
            if normal_phone:
                from windows_phone.normal_policy import valid_seconds
                if type(data[field]) in (int, float) and data[field] == 0:
                    data[field] = None
                if not valid_seconds(data[field]):
                    raise ValueError("invalid stop limit")
                continue
            try:
                valid = (type(data[field]) in (int, float) and math.isfinite(data[field]) and
                         (data[field] == 0 if normal_user else 0 < data[field] <= api_budget.CONVERSATION_USAGE_SECONDS))
            except OverflowError:
                valid = False
            if not valid:
                raise ValueError("invalid stop limit")
        argv = ["--live", "--media", "incoming", "--model", data["model"], "--voice", data["voice"],
                "--budget-condition", "External self-confirmation includes past, pending and expected usage; not an app-enforced cap",
                "--key-stdin", "--incoming-wait", str(phone_wait if normal_phone else 30 if normal_user else min(data["elapsed"], 30))]
        if not normal_user:
            for field, option in (("elapsed", "--max-elapsed"), ("usage", "--max-usage-seconds")):
                if data[field] is not None:
                    argv += [option, str(data[field])]
        if backend == "responses":
            argv += ["--backend-model", backend_model, "--allow-backend-charges"]
        args = live_trial.parser().parse_args(argv)
        args.incoming_local_caller = source in {"phone-free", "external-pcm"}
        args.incoming_caller_source = source
        args.incoming_external_consent = external_consent
        args.incoming_managed_audio = managed_audio
        args.incoming_phone_factory = self.phone_worker_factory if phone else None
        args.voice_provider = provider
        if phone or fixed:
            args.phone_audio_consent = args.phone_cost_consent = True  # Both checked above.
        if fixed:
            args.incoming_technology = 'PJSIP'
            args.incoming_fixed_line = fixed_settings
            # Each standby cycle captures its own profile (this PC's address
            # on the route to the HGW may change between cycles).
            args.incoming_sip_profile = None
        args.incoming_browser_audio = browser_audio
        if source == 'pjsip':
            args.incoming_technology = 'PJSIP'
            args.incoming_sip_profile = sip_profile
            # Random identity binds a plan to this captured profile without
            # exposing a hash of the SIP credentials or retaining them in it.
            args.incoming_sip_profile_binding = secrets.token_hex(16)
        # Capture the timing mode with the prepared call, not later UI edits.
        args.incoming_conversation_timed = (not phone and not normal_user and data['elapsed'] == api_budget.CONVERSATION_SECONDS and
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
            if phone or fixed:
                self.preparation_nonce = secrets.token_urlsafe(32)
            self.owner = owner
            self.phase = "prepared"

    def start(self, owner, *, nonbilling=False, nonce=None):
        requested_at = time.monotonic()
        with self.lock:
            if self.phase != "prepared" or self.owner != owner:
                raise ValueError("no owned preparation")
            connector = self.prepared[2]
            args = self.prepared[0]
            phone_factory = getattr(args, "incoming_phone_factory", None)
            if phone_factory is not None and (self.phone_worker_factory is not phone_factory or
                                              self.phone_session is not None):
                raise ValueError("phone preparation is no longer current")
            if connector is None and phone_factory is not None and not api_budget.phone_settings_approved(args):
                raise ValueError("phone preparation policy mismatch")
            fixed = getattr(args, "incoming_fixed_line", None) is not None
            if fixed and (connector is not None or nonbilling or phone_factory is not None or
                          not api_budget.fixed_line_settings_approved(args)):
                raise ValueError("fixed-line preparation policy mismatch")
            phone_like = phone_factory is not None or fixed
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
            if not nonbilling and phone_like:
                if not external or not self.budget_ledger.phone_standby_allowed():
                    raise ValueError("phone ledger unavailable")
            elif not nonbilling:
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
                if phone_factory and nonbilling and key_input.key != "synthetic-key":
                    raise ValueError("phone connector requires a nonbilling test key")
                budget_run_id = None
                response_stop_limit = (dict(api_budget.MANAGED_STOP_CONDITIONS)
                                       if nonbilling and args.incoming_managed_response_stop else None)
                synthetic = self.synthetic_authorization
                if synthetic is not None:
                    synthetic.begin_start(self, owner, nonce, args)
                if not nonbilling and not phone_like:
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
                self.phone_active_nonce = self.preparation_nonce if phone_like else None
                self.phone_operation_mode = captured_mode if phone_like else None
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
                if phone_factory:
                    # An earlier call's notice never describes this start.
                    self.phone_hangup = self.phone_left_call = None
                self.active_test_backend = connector is not None
                self.browser_audio = getattr(args, 'incoming_browser_audio', False)
                self.phone_capability = secrets.token_urlsafe(32) if phone_factory else None
                self.phone_active_owner = owner if phone_like else None
                self.phone_proxy_selected = bool(phone_like and args.incoming_private_proxy)
                self.stop_event = threading.Event()
                if args.incoming_technical_short:
                    # Includes lock/admission/thread scheduling, not just connection.
                    args.incoming_started_at = requested_at
                self.private_budget = (api_budget.PrivateResponsesBudget(self.budget_ledger, budget_run_id, self.stop_event)
                                       if budget_run_id is not None and args.incoming_private_proxy else None)
                self.phase = "starting"
                try:
                    runner = (self._run_phone_standby if phone_factory else
                              self._run_fixed_line_standby if fixed else self._run)
                    self.thread = threading.Thread(target=runner, args=(args, key_input, connector, budget_run_id,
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
                    self.phone_active_owner = self.phone_active_nonce = self.phone_capability = None
                    if args.incoming_managed_audio:
                        self._release_audio_on_failure()
                    if isinstance(error, Exception):
                        raise ValueError("trial start unavailable") from None
                    raise
            finally:
                self.mock.action_lock.release()

    def _run_phone_standby(self, args, key_input, connector, *options):
        # Windows will not route a phone call to the PC while a headset is
        # connected over Hands-Free. Turn registered headsets' hands-free off
        # for the whole real standby (across calls) and always try to restore.
        from windows_phone import headset_switch
        from windows_phone.normal_policy import NormalWorker
        switch = (self.headset_switch if connector is None and
                  isinstance(args.incoming_phone_factory, NormalWorker) else None)
        def report(state):
            with self.lock:
                self.phone_headset = state
                if state is not None and state["error"] is None:
                    if not state["missing"]:
                        self.headset_outdated = None
                    self._check_headset_later(state["missing"])
        with headset_switch.standby_guard(switch, report):
            return self._run_phone_standby_calls(args, key_input, connector, *options)

    @staticmethod
    def _phone_candidates_after(factory, session, stop):
        """Paired phones after a worker that found not exactly one, or None.

        Worker exit 2 has several reasons, all before it registers for or
        answers a call. So the phones are counted (read-only) as well.
        """
        from windows_phone.normal_policy import NormalWorker
        owner = session.owner
        if (not isinstance(factory, NormalWorker) or stop.is_set() or session.admitted.is_set() or
                owner is None or not owner.exit_confirmed or owner.child.returncode != 2):
            return None
        from windows_phone import device_check
        return device_check.phone_candidates()

    def _run_phone_standby_calls(self, args, key_input, connector, *options):
        # Only the active owner's thread retains the submitted key until standby ends.
        # Each call gets a disposable reader and a fresh usage reservation.
        armed_key = key_input.key
        key_input.clear()
        ledger = self.budget_ledger if connector is None else self.phone_test_ledger
        from windows_phone.supervisor import Session
        while True:
            with self.lock:
                stop = self.stop_event
                from windows_phone.package_status import RegisteredWorker
                from windows_phone.normal_policy import NormalWorker
                factory = args.incoming_phone_factory
                if ledger is not None and not ledger.phone_standby_allowed():
                    key_input.clear()
                    self.phone_active_owner = self.phone_active_nonce = self.phone_capability = None
                    self.result = {"reason":"price-or-settings-unavailable","finalization":"not-started",
                                   "connection_attempts":0}
                    self.phase = "finished"
                    return
                seconds = None if args.max_elapsed is None else args.max_elapsed + 15
                if args.incoming_conversation_timed:
                    seconds+=api_budget.STARTUP_GRACE_SECONDS+api_budget.CLOSE_GRACE_SECONDS
                launch = ((lambda: factory.launch(args.incoming_wait, seconds))
                          if isinstance(factory, (NormalWorker, RegisteredWorker)) else factory)
                session = Session(launch, seconds, stop)
                self.phone_session = session
                self.phone_last_session = session
                self.phone_hangup = None
            while not session.admitted.wait(.02):
                if stop.is_set() or session.finished.is_set():
                    break
            if stop.is_set() or not session.admitted.is_set():
                released = session.finalize()
                candidates = self._phone_candidates_after(factory, session, stop)
                with self.lock:
                    if released:
                        self.phone_session = None
                    if released and session.owner.outcome == "not-admitted":
                        skip = getattr(getattr(session.owner, "retention", None), "skip", None)
                        self.phone_last_skip = ({**skip, "at": time.strftime("%H:%M:%S")}
                                                if isinstance(skip, dict) else None)
                    if (released and session.owner.outcome == "not-admitted" and not stop.is_set() and
                            self.phone_active_owner is not None and self.phone_worker_factory is args.incoming_phone_factory):
                        self.phone_capability = secrets.token_urlsafe(32)
                        continue
                    key_input.clear()
                    self.phone_active_owner = self.phone_active_nonce = self.phone_capability = None
                    phone_start_reason = None
                    if (isinstance(factory, NormalWorker) and not released and not session.admitted.is_set()
                            and session.finished.is_set() and session.owner is not None and session.owner.exit_confirmed):
                        # Only the authenticated normal relay forwards these native
                        # pre-registration refusals. None attests cleanup.
                        phone_start_reason = {
                            22: "exclusive-access-unconfirmed",
                            23: "registration-present",
                            24: "registration-unconfirmed",
                        }.get(session.owner.child.returncode)
                    start_failed = bool(phone_start_reason or getattr(session, "start_failed", False) or
                                        (session.owner and session.owner.outcome == "startup-failed") or
                                        (not stop.is_set() and not session.admitted.is_set() and
                                         session.owner and getattr(session.owner, "proxy_failure", False)))
                    reason = ("phone-route-unavailable" if released and session.owner.outcome=="route-unavailable"
                              else "phone-start-failed" if released and start_failed
                              else "interrupted" if released else "cleanup-unconfirmed")
                    self.result = {"reason":reason,
                                   "finalization":"not-started" if released else "unconfirmed",
                                   "connection_attempts":0}
                    if start_failed:
                        self.result.update(phone_start_failed=True, phone_cleanup_confirmed=released)
                    if phone_start_reason:
                        self.result["phone_start_reason"] = phone_start_reason
                    if candidates is not None and candidates != 1:
                        self.result["phone_candidates"] = candidates
                    if isinstance(factory, NormalWorker) and session.owner is not None:
                        detail = getattr(getattr(session.owner, "retention", None), "failure", None)
                        if detail is not None:
                            self.result["phone_failure"] = detail
                    self.phase = "finished"
                    return
            if not self._run(copy.copy(args), KeyInput(armed_key), connector, *options, repeat_phone=True):
                return
            # Since v0.2.18 the text proxy is offered in every answered call of
            # this standby: its sending and charge are part of the standby's
            # consent, and each call has its own private budget. It never opens
            # a private sideband (phone calls review text only).

    def _run_fixed_line_standby(self, args, key_input, connector, *options):
        """Fixed-line standby: register the HGW extension and take any number of calls.

        Each cycle owns one private PBX that registers, waits (calls the person
        answers first stay with the person), and ends after one AI-answered
        call. The next cycle registers again, so a gateway or network restart
        is recovered by the registration retry or by a new cycle.
        """
        from fixed_line import EXPIRATION, HGW_SIP_PORT, RTP_START, SIP_PORT, StandbyCycle, local_address
        armed_key = key_input.key
        key_input.clear()
        settings = args.incoming_fixed_line
        status = self.fixed_line_status
        failures = 0
        status.set("starting")
        try:
            while True:
                with self.lock:
                    stop = self.stop_event
                    if stop.is_set() or self.phone_active_owner is None:
                        if self.phase != "finished":
                            self.result = {"reason": "interrupted", "finalization": "not-started",
                                           "connection_attempts": 0}
                            self.phone_active_owner = self.phone_active_nonce = self.phone_capability = None
                            self.phase = "finished"
                        return
                    if not self.budget_ledger.phone_standby_allowed():
                        self.phone_active_owner = self.phone_active_nonce = self.phone_capability = None
                        self.result = {"reason": "price-or-settings-unavailable", "finalization": "not-started",
                                       "connection_attempts": 0}
                        self.phase = "finished"
                        return
                    network = dict(self.fixed_line_network or {})
                try:
                    local = network.get("local_address") or local_address(settings.hgw)
                    profile = settings.profile(local, registrar_port=network.get("registrar_port", HGW_SIP_PORT),
                                               sip_port=network.get("sip_port", SIP_PORT),
                                               rtp_port=network.get("rtp_port", RTP_START),
                                               expiration=network.get("expiration", EXPIRATION))
                except (OSError, ValueError):
                    # No route to the HGW yet (network down or restarting).
                    failures += 1
                    status.set("error", "network-unavailable")
                    stop.wait(min(60, 5 * failures))
                    continue
                cycle = StandbyCycle(settings.ring_seconds, status, aliases=(settings.extension,),
                                     handset=settings, **network.get("cycle", {}))
                call_args = copy.copy(args)
                call_args.incoming_sip_profile = profile
                call_args.incoming_fixed_cycle = cycle
                try:
                    if not self._run(call_args, KeyInput(armed_key), connector, *options, repeat_phone=True):
                        return
                finally:
                    call_args.incoming_sip_profile = None
                if cycle.found_at is not None:
                    failures = 0
                    status.note("ai-answered")
                elif not cycle.registered:
                    # Never registered in this cycle (PBX, port or HGW problem):
                    # back off instead of restarting in a tight loop.
                    failures += 1
                    with self.lock:
                        stop = self.stop_event
                    stop.wait(min(60, 5 * failures))
                status.set("restarting")
        finally:
            armed_key = None
            key_input.clear()
            status.set("stopped")

    def _run(self, args, key_input, connector, budget_run_id=None, response_stop_limit=None, private_budget=None, personal=False, captured_mode=None, *, repeat_phone=False):
        managed = getattr(args, "incoming_managed_audio", False) is True
        retain_audit = getattr(args, "incoming_reception_audit", False) is True
        reception_audit = None
        reception_diagnostics = None
        adapter_started = False
        phone_factory = getattr(args, "incoming_phone_factory", None)
        fixed_cycle = getattr(args, "incoming_fixed_cycle", None) if repeat_phone else None
        call_stop = self.stop_event
        confirmed_phone = False
        phone_ledger = (self.budget_ledger if connector is None else self.phone_test_ledger) if repeat_phone else None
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
                if self.phase == 'finished' or self.stop_event is not call_stop:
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
            if phone_factory is not None and stage == "poll" and not stopping and not self.stop_event.is_set():
                if (self.phone_session is not None and self.phone_session.peer is None and
                        getattr(console, "local_caller", None) is not None):
                    self.phone_session.bind(self.phone_capability, self.port, console)
                elif self.phone_session is not None and self.phone_session.finished.is_set():
                    if self.phone_session.failed:
                        managed_failure(console, "phone-worker-failed")
                    elif self.phone_session.owner and self.phone_session.owner.outcome == "not-admitted":
                        self.stop_event.set()
                        console.cancel.set()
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
                    (mode == api_budget.PHONE_USER_OPERATION and
                     (not api_budget.phone_settings_approved(args) or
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
                if phone_factory is not None:
                    session = self.phone_session
                    connected = []
                    def phone_connector(**kw):
                        nonlocal budget_run_id, private_budget
                        with self.lock:
                            if (connector is not self.connector or session is None or
                                    self.phone_session is not session or self.phone_active_owner is None or
                                    self.stop_event is not call_stop or self.phone_worker_factory is not phone_factory):
                                raise ValueError("stale phone connection")
                            if connected:
                                # The call's one replacement Live connection (its first
                                # session became unusable): the same claimed call, usage
                                # record and private budget, never a new admission.
                                if (len(connected) != 1 or not session.connection_claimed or
                                        session.finished.is_set() or session.stopping.is_set()):
                                    raise ValueError("phone replacement connection unavailable")
                                connected.append(True)
                            else:
                                session.claim_connection()
                                connected.append(True)
                            if phone_ledger is not None and len(connected) == 1:
                                budget_run_id = phone_ledger.reserve_phone_connection(args)
                                if args.incoming_private_proxy:
                                    private_budget = api_budget.PrivateResponsesBudget(
                                        phone_ledger, budget_run_id, call_stop,
                                        keep_call_on_limit=mode == api_budget.PHONE_USER_OPERATION)
                                    self.private_budget = private_budget
                        if connector is None:
                            if getattr(args, "voice_provider", "openai") == "gemini":
                                from gemini_live import GeminiLiveAdapter
                                return GeminiLiveAdapter.connect_authorized(**kw)
                            adapter = live_trial.OpenAILiveAdapter.connect_authorized(**kw)
                            if private_budget is not None:
                                # Normal phone proxy reviews outward words as text only.
                                adapter.configure_private_services(kw['api_key'], private_budget,
                                    allow_sideband=mode != api_budget.PHONE_USER_OPERATION)
                            return adapter
                        return connector(**kw)
                    if connector is None:
                        args.incoming_authorized_phone_connector = phone_connector
                    else:
                        options['connector'] = phone_connector
                elif fixed_cycle is not None:
                    fixed_connected = []
                    def fixed_connector(**kw):
                        nonlocal budget_run_id, private_budget
                        with self.lock:
                            if (connector is not None or connector is not self.connector or
                                    self.phone_active_owner is None or self.stop_event is not call_stop or
                                    fixed_cycle.found_at is None):
                                raise ValueError("stale fixed-line connection")
                            if fixed_connected:
                                # The call's one replacement Live connection: the same
                                # answered call, usage record and private budget.
                                if len(fixed_connected) != 1:
                                    raise ValueError("fixed-line replacement connection unavailable")
                                fixed_connected.append(True)
                            else:
                                fixed_connected.append(True)
                                budget_run_id = phone_ledger.reserve_phone_connection(args)
                                if args.incoming_private_proxy:
                                    private_budget = api_budget.PrivateResponsesBudget(
                                        phone_ledger, budget_run_id, call_stop, keep_call_on_limit=True)
                                    self.private_budget = private_budget
                        if getattr(args, "voice_provider", "openai") == "gemini":
                            from gemini_live import GeminiLiveAdapter
                            return GeminiLiveAdapter.connect_authorized(**kw)
                        adapter = live_trial.OpenAILiveAdapter.connect_authorized(**kw)
                        if private_budget is not None:
                            # Like the phone: outward words are reviewed as text only.
                            adapter.configure_private_services(kw['api_key'], private_budget, allow_sideband=False)
                        return adapter
                    args.incoming_authorized_phone_connector = fixed_connector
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
                       "reception-complete", "no-response", "price-or-settings-unavailable", "handset"}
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
                if not repeat_phone or result is None or result.get('cleanup_running') is True:
                    call_stop.set()
                if result is None or result.get('cleanup_running') is not True:
                    try:
                        private_budget.seal()
                    except Exception:
                        pass  # finish atomically seals too; failures retain the pending intent.
                with self.lock:
                    if self.private_budget is private_budget:
                        self.private_budget = None
            key_input.clear()
            if hasattr(args, "incoming_authorized_phone_connector"):
                del args.incoming_authorized_phone_connector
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
            if phone_factory is not None and self.phone_session is not None:
                session = self.phone_session
                saved = False
                if session.binding:
                    try:
                        saved = sum(row["call_record_id"] == session.binding["call_record_id"]
                                    for row in self.history_store.read()) == 1
                    except (OSError, KeyError, ValueError, TypeError):
                        pass
                # The screen tells an ended, saved call apart from an unknown end.
                visible["history_saved"] = saved
                released = session.finalize(end_saved=(saved and not call_stop.is_set() and
                    visible.get("reason")=="reception-complete" and visible.get("finalization")=="closed" and
                    visible.get("channel_end_confirmed") is True and visible.get("owned_pbx_stopped") is True))
                self._record_phone_hangup(session, visible, connector,
                                          result is not None and result.get("cleanup_running") is True)
                self._record_phone_audio(session, result is not None and result.get("cleanup_running") is True)
                # Windows itself saw this answered call end (not a stop by the person
                # with the phone call still connected). Display only; never a hang-up.
                ended_outcome = (getattr(getattr(getattr(session, "owner", None), "retention", None), "outcome", None) or
                                 getattr(session.peer, "media_outcome", None))
                visible["phone_call_ended"] = isinstance(ended_outcome, dict) and ended_outcome.get("seen") == 3
                if released and (session.owner.outcome == "not-admitted" or
                                 (session.owner.phone_ended and saved and visible.get("finalization") == "closed")):
                    confirmed_phone = session.owner.phone_ended and saved
                    self.phone_session = None
                else:
                    visible["finalization"] = "unconfirmed"
                    visible["reason"] = "cleanup-unconfirmed"
        if retain_audit:
            visible["reception_audit"] = reception_audit
            visible["reception_diagnostics"] = reception_diagnostics
        if budget_run_id is not None:
            try:
                if result is not None and result.get('cleanup_running') is True:
                    # The owned reaper may still be unwinding: do not release
                    # the durable intent or claim that its usage is final.
                    # An unconfirmed phone end is still recorded (finalization
                    # stays "unconfirmed") rather than blocking later starts.
                    visible["budget_recorded"] = False
                else:
                    ledger = self.budget_ledger if phone_ledger is None else phone_ledger
                    ledger.finish(budget_run_id, result)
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
            if (fixed_cycle is not None and not call_stop.is_set() and
                    (budget_run_id is None or visible.get("budget_recorded") is True) and
                    self.phone_active_owner is not None and connector is self.connector and
                    result and result.get("cleanup_running") is not True and
                    visible.get("owned_pbx_stopped") is True):
                # Fixed line: the cycle's private PBX is confirmed stopped; wait
                # for the next call. The last call's outcome stays visible.
                if fixed_cycle.found_at is not None:
                    self.fixed_line_last_result = visible
                self.current = None
                self.result = None
                self.phone_proxy_selected = bool(getattr(args, "incoming_private_proxy", False))
                self.stop_event = threading.Event()
                self.phase = "starting"
                return True
            if (repeat_phone and confirmed_phone and not call_stop.is_set() and
                    (phone_ledger is None or visible.get("budget_recorded") is True) and
                    self.phone_active_owner is not None and self.phone_worker_factory is phone_factory and
                    connector is self.connector and result and result.get("cleanup_running") is not True and
                    visible.get("owned_pbx_stopped") is True and visible.get("channel_end_confirmed") is True and
                    visible.get("reason") in {"reception-complete", "no-response", "remote-end", "channel-ended"}):
                self.current = self.result = None
                # The next call of this standby is offered the proxy too (v0.2.18).
                self.phone_proxy_selected = bool(getattr(args, "incoming_private_proxy", False))
                self.phone_capability = secrets.token_urlsafe(32)
                self.stop_event = threading.Event()
                self.phase = "starting"
                return True
            # The closed console can retain the adapter and WebSocket handshake
            # headers. Keep only its detached public status, never the engine.
            try:
                self.current = (FrozenConsole(self.current.status()) if self.current is not None and
                                not (result and result.get('cleanup_running') is True) else None)
            except Exception:
                self.current = None
            self.result = visible
            self.phone_capability = None
            self.phone_active_owner = None
            self.phone_active_nonce = None
            self.phase = "finished"

    def _record_phone_audio(self, session, runner_active):
        """Keep where the caller's audio went for the screen and the call's history record."""
        from reception_history import ReceptionHistory
        peer = session.peer
        if peer is None or not session.binding:
            return
        outcome = (getattr(getattr(getattr(session, "owner", None), "retention", None), "outcome", None) or
                   getattr(peer, "media_outcome", None))
        summary = ReceptionHistory.phone_audio_summary(outcome, getattr(peer, "input_counts", None),
                                                       getattr(peer, "input_timing", None),
                                                       getattr(peer, "output_counts", None))
        if summary is None:
            return
        recorded = False
        # A runner that may still be writing owns its record; do not race it.
        if not runner_active and self.history_store is not None:
            try:
                recorded = self.history_store.note_phone_audio(session.binding["call_record_id"], summary)
            except (OSError, ValueError, TypeError, UnicodeError):
                pass
        with self.lock:
            self.phone_last_audio = {**summary, "recorded": recorded, "at": time.strftime("%H:%M:%S")}

    def _record_phone_hangup(self, session, visible, connector, runner_active):
        """Show and keep what became of the call of a failed phone reception."""
        hangup = session.hangup_result()
        if hangup is None:
            return
        visible["phone_hangup"] = hangup
        # A reception that failed before it had a record still gets one.
        identity = ((session.binding or {}).get("call_record_id") or
                    getattr(self.current, "call_record_id", None) or str(uuid.uuid4()))
        saved = False
        # A runner that may still be writing owns its record; do not race it.
        if not runner_active:
            try:
                self.history_store.note_phone_hangup(
                    identity, hangup, source="authorized-live-request" if connector is None else "injected-test")
                saved = True
            except (OSError, ValueError, TypeError, UnicodeError):
                pass
        with self.lock:
            self.phone_hangup = {"result": hangup, "recorded": saved, "at": time.strftime("%H:%M:%S")}
            self._note_left_call(session, hangup)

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
                # Owner decision: any local same-origin page may stop the
                # smartphone reception (a reload or auto re-arm must not leave
                # it unstoppable). Stopping is never an admission.
                if self.browser_user_active_owner is not None and (
                        owner != self.browser_user_active_owner or not isinstance(nonce, str) or
                        not self.browser_user_active_nonce or
                        not secrets.compare_digest(nonce, self.browser_user_active_nonce)):
                    raise ValueError("stale or foreign trial cancellation")
                self.phase = "stopping"
                # A person's stop leaves their call alone.
                if self.phone_session is not None:
                    self.phone_session.user_stop.set()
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
        stop_phone = False
        stop_synthetic = False
        stop_personal = False
        active_nonce = None
        with self.lock:
            if self.release_owner is not None and self.release_owner == owner:
                self.stop_event.set()
            stop_phone = (owner is not None and self.phone_active_owner == owner and
                          self.phase in {"starting", "running", "stopping"})
            if stop_phone:
                active_nonce = self.phone_active_nonce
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
        if stop_synthetic or stop_personal or stop_phone:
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
            session = self.phone_session
            if session is not None:
                # Only a worker process that may still act blocks the reset. A
                # finished session whose process has exited can do nothing more;
                # keeping it would block every later start until a restart.
                owner = getattr(session, "owner", None)
                child = getattr(owner, "child", None)
                if (not session.finished.is_set() or session.thread.is_alive() or
                        (child is not None and child.poll() is None)):
                    raise ValueError("phone worker cleanup unconfirmed")
                self.phone_session = None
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
            self.phone_active_owner = self.phone_active_nonce = None
            self.phone_operation_mode = None
            self.rearmed_binding = None
            self.phase = "idle"

    def close(self):
        with self.lock:
            if self.prepared:
                self._clear_prepared()
                self.prepared, self.owner = None, None
            if self.phone_session is not None:
                self.phone_session.user_stop.set()  # Closing the app is not a failure.
            if self.stop_event:
                self.stop_event.set()
            if self.current is not None and hasattr(self.current, "cancel"):
                self.current.cancel.set()
            thread = self.thread
            phone_pending = self.phone_session is not None
        if thread:
            # incoming.run can wait for its start thread and then do bounded
            # forced cleanup; do not silently report shutdown while it runs.
            if phone_pending:
                from windows_phone.supervisor import SESSION_JOIN_SECONDS
                thread.join(timeout=SESSION_JOIN_SECONDS + 5)
            else:
                thread.join(timeout=60)
            if thread.is_alive():
                raise RuntimeError("trial cleanup is unconfirmed")
        try:
            if self.audio and self.audio.phase != "idle":
                self.audio.release()
        finally:
            try:
                self.key_store.close()
            finally:
                self.gemini_key_store.close()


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
