#!/usr/bin/env python3
"""One synthetic incoming dialogue; dry-run by default, never a real telephone.

The paid path is deliberately the public TrialSetup/start path. It uses the
original key and budget ledger, but a separate reception/transcript history.
No transcript, audio, credentials, or ledger contents are printed.
"""
import argparse
from collections import deque
from contextlib import contextmanager, redirect_stdout
import hashlib
import io
import json
import math
import os
from pathlib import Path
import queue
import re
import secrets
import socket
import struct
import tempfile
import threading
import time
import unicodedata
import wave

from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosed

import api_budget
from private_browser_short_trial import Setup, SyntheticMedia, ProbeError

PRIVATE = Path("/home/user/_temp/DenwaMate")
WORK = PRIVATE / "precall-auto-af10787e"
FIXTURES = WORK / "synthetic-dialogue-v1"
EXTRA_FIXTURES = WORK / "synthetic-dialogue-extra-v1"
HISTORY = WORK / "synthetic-dialogue-history-v1"
FILES = ("01-intro.wav", "02-callback.wav", "03-confirm.wav")
SHA256 = ("fd9bbbd229fbbc2a79631527fb5779ca03e97020bd708a86afe18381e6416ea7",
          "9de0c69b9b4d6f160b088cea3dd861589ffc6b3b81f2ccd6b19176156498fe72",
          "56281e7f6cac291cad2f7707de8db6dac6e4315bea10ba64d508f08860b33c75")
EXTRA_FILES = ("04-purpose-confirm.wav", "05-number-confirm.wav")
EXTRA_SHA256 = ("5f010f0fa04784efae7dddbe2a4972e22def4a3d442469308bd75066fafe88b9",
                "3f0e707e13a412fe4f3b0b72b1f109a20cbf5c78ea302a53502cef88ccfce08e")
QUESTION_TIMEOUT = 50
ADDITIONAL_MARKER = "external-synthetic-additional-v1"


def load_turns():
    scenario = json.loads((FIXTURES / "scenario.json").read_text(encoding="utf-8"))
    if (scenario.get("synthetic") is not True or scenario.get("sample_rate") != 8000 or
            scenario.get("channels") != 1 or scenario.get("encoding") != "PCM16LE" or
            scenario.get("frame_samples") != 160 or
            [turn.get("file") for turn in scenario.get("turns", [])] != list(FILES)):
        raise ProbeError("fixture-invalid")
    extra = json.loads((EXTRA_FIXTURES / "scenario.json").read_text(encoding="utf-8"))
    if (extra.get("synthetic") is not True or extra.get("sample_rate") != 8000 or
            extra.get("channels") != 1 or extra.get("encoding") != "PCM16LE" or
            extra.get("frame_samples") != 160 or
            [turn.get("file") for turn in extra.get("turns", [])] != list(EXTRA_FILES)):
        raise ProbeError("fixture-invalid")
    clips = []
    entries = [(FIXTURES / name, digest) for name, digest in zip(FILES, SHA256)]
    entries += [(EXTRA_FIXTURES / name, digest) for name, digest in zip(EXTRA_FILES, EXTRA_SHA256)]
    for path, digest in entries:
        encoded = path.read_bytes()
        if hashlib.sha256(encoded).hexdigest() != digest:
            raise ProbeError("fixture-invalid")
        with wave.open(io.BytesIO(encoded), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                    source.getcomptype()) != (1, 2, 8000, "NONE"):
                raise ProbeError("fixture-invalid")
            pcm = source.readframes(source.getnframes())
        if not pcm or len(pcm) % 320 or len(pcm) > 480000 or not any(pcm):
            raise ProbeError("fixture-invalid")
        clips.append(pcm)
    return clips


def guard_live(args):
    # Do this before opening a local server, looking up the key, or connecting.
    if not (args.execute and args.confirm_synthetic and args.confirm_live_responses and
            args.confirm_external_budget and args.confirm_additional_synthetic):
        raise ProbeError("explicit-consent-required")
    if os.environ.get("DENWAMATE_PRIVATE", str(PRIVATE)) != str(PRIVATE):
        raise ProbeError("original-private-directory-required")
    if api_budget.external_price_status() != "valid":
        raise ProbeError("price-expired-or-unavailable")


def config(*, external):
    result = {"key": "", "use_saved_key": True, "model": "gpt-live-1", "voice": "harema",
              "backend": "responses", "backend_model": "gpt-6-luna",
              "elapsed": 300, "usage": 420, "source": "external-pcm",
              "external_audio_consent": True, "managed_audio": False, "browser_audio": True,
              "live_consent": True, "backend_consent": True, "spec_reviewed": True}
    if external:
        result.update(budget_mode=api_budget.EXTERNAL_SELF_CONFIRMATION, external_cost_confirmed=True)
    return result


def original_stores():
    from private_store import PrivateKeyStore
    # This CLI does not go through start_wsl_poc.sh. Prior history is mandatory
    # even if that launcher's environment variable is absent or disabled.
    ledger = api_budget.BudgetLedger()
    if ledger.directory != PRIVATE / "budget-private":
        raise ProbeError("original-ledger-unavailable")
    ledger.require_prior = True
    return PrivateKeyStore(PRIVATE / "application-private"), ledger


def synthetic_settings_approved(args):
    return (api_budget.external_settings_approved(args) and
            getattr(args, "incoming_private_proxy", None) is False and
            getattr(args, "incoming_technical_short", None) is False and
            getattr(args, "incoming_managed_response_stop", None) is False and
            getattr(args, "incoming_live_capture_directory", None) is None and
            getattr(args, "incoming_fixed_test_greeting", None) is False and
            getattr(args, "incoming_reception_audit", None) is False)


class SyntheticAuthorization:
    """In-process grant for one setup socket and one fixed-fixture media socket."""
    def __init__(self, clips):
        verified = tuple(load_turns())
        if tuple(clips) != verified:
            raise ProbeError("fixture-invalid")
        self.clips = tuple(tuple(clip[i:i + 320] for i in range(0, len(clip), 320))
                           for clip in verified)
        self.media_token = secrets.token_urlsafe(32)
        self.state = "new"
        self.owner = self.nonce = self.args = None
        self.target = self.caller = None
        self.reached_ai = False
        self.positions = {(None, 0)}

    def arm(self, setup, owner, nonce):
        with setup.lock:
            if (setup.synthetic_authorization is not self or self.state != "new" or
                    setup.phase != "prepared" or setup.owner != owner or
                    not isinstance(nonce, str) or not setup.preparation_nonce or
                    not secrets.compare_digest(nonce, setup.preparation_nonce) or
                    not synthetic_settings_approved(setup.prepared[0])):
                raise ValueError("synthetic setup binding unavailable")
            self.owner, self.nonce, self.args = owner, nonce, setup.prepared[0]
            self.state = "armed"

    def begin_start(self, setup, owner, nonce, args):
        if (setup.synthetic_authorization is not self or self.state != "armed" or
                setup.owner != self.owner or owner != self.owner or args is not self.args or
                setup.preparation_nonce != self.nonce or not isinstance(nonce, str) or
                not secrets.compare_digest(nonce, self.nonce) or
                not synthetic_settings_approved(args)):
            raise ValueError("synthetic start binding unavailable")
        self.state = "starting"

    def admit_allowed(self, args):
        return self.state == "starting" and args is self.args and synthetic_settings_approved(args)

    def run_allowed(self, setup, args):
        return (self.state == "active" and setup.synthetic_owner == self.owner and
                args is self.args and synthetic_settings_approved(args))

    def activate(self, setup):
        if self.state != "starting":
            raise ValueError("synthetic start binding unavailable")
        setup.synthetic_owner = self.owner
        self.state = "active"

    def invalidate(self, setup):
        self.state = "invalid"
        setup.synthetic_owner = None

    def current(self, setup, target, caller, binding):
        if (self.state != "active" or setup.synthetic_owner != self.owner or
                setup.current is not target or getattr(target, "local_caller", None) is not caller or
                setup.phase not in {"starting", "running"} or
                not target.browser_binding_current(binding)):
            raise ValueError("synthetic media binding unavailable")
        owner = target.browser_owner()
        if owner not in {"pending", "ai"} or (self.reached_ai and owner != "ai"):
            raise ValueError("synthetic call owner changed")
        if owner == "ai":
            self.reached_ai = True

    def attach(self, setup, target, caller, hello):
        if (not isinstance(hello, dict) or set(hello) != {
                "type", "clock", "call_record_id", "connection_generation", "synthetic_capability"} or
                not isinstance(hello.get("synthetic_capability"), str) or
                not secrets.compare_digest(hello["synthetic_capability"], self.media_token) or
                self.target is not None):
            raise ValueError("synthetic media capability unavailable")
        self.current(setup, target, caller, hello)
        caller.attach_external(hello)
        self.target, self.caller = target, caller
        caller.synthetic_guard = lambda: self.forwarding(setup, target, caller, hello)

    @contextmanager
    def forwarding(self, setup, target, caller, binding):
        # Hold the same owner boundary until the queued PCM is actually sent.
        with setup.lock, target.lock:
            self.current(setup, target, caller, binding)
            yield

    def check_frame(self, setup, target, caller, binding, message):
        self.current(setup, target, caller, binding)
        if self.target is not target or self.caller is not caller or not isinstance(message, bytes) or len(message) != 328:
            raise ValueError("synthetic frame unavailable")
        pcm = message[8:]
        following = set()
        for clip, position in self.positions:
            if clip is None:
                if pcm == bytes(320):
                    following.add((None, 0))
                for index, frames in enumerate(self.clips):
                    if pcm == frames[0]:
                        following.add((None, 0) if len(frames) == 1 else (index, 1))
            elif pcm == self.clips[clip][position]:
                following.add((None, 0) if position + 1 == len(self.clips[clip]) else (clip, position + 1))
        if not following:
            raise ValueError("non-fixture PCM rejected")
        self.positions = following


class SyntheticAdditionalLedger(api_budget.BudgetLedger):
    """Additional reservation only; the original marker and ledger stay intact."""
    def __init__(self, directory, authorization):
        super().__init__(directory)
        self.require_prior = True
        self.authorization = authorization

    def _additional_reason(self, directory, data, active):
        price = api_budget.external_price_status()
        if price != "valid":
            return price
        if api_budget._runtime_fingerprint() != api_budget._LOADED_FINGERPRINT:
            return "runtime_changed"
        if active is not None or any(record["status"] == "pending" for record in data["attempts"]):
            return "pending"
        if len(data["attempts"]) >= api_budget.MAX_RECORDS:
            return "unavailable"
        try:
            fd = self._file(directory, ADDITIONAL_MARKER, os.O_RDONLY)
        except FileNotFoundError:
            pass
        else:
            os.close(fd)
            return "already_used"
        try:
            fd = self._file(directory, "external-self-confirmation-v1", os.O_RDONLY)
        except FileNotFoundError:
            return "prior_unavailable"
        try:
            if os.read(fd, 32) != b"reserved-v1":
                return "prior_unavailable"
        finally:
            os.close(fd)
        prior = data["attempts"][-1] if data["attempts"] else None
        if (not prior or prior["status"] != "finished" or prior["model"] != "gpt-live-1" or
                prior["backend"] != "gpt-6-luna" or
                prior["result"]["connection_attempts"] != 1 or
                not data["times"].get(prior["id"], {}).get("finished")):
            return "prior_unavailable"
        return "synthetic_additional_confirmation"

    def external_snapshot(self):
        try:
            reason = self._locked(False, self._additional_reason)
        except (OSError, ValueError, UnicodeError, TypeError, json.JSONDecodeError, RecursionError):
            reason = "unavailable"
        return {"mode": api_budget.EXTERNAL_SELF_CONFIRMATION,
                "allowed": reason == "synthetic_additional_confirmation",
                "reason": reason, "monetary_cap_guaranteed": False}

    def admit_external(self, args):
        def add(directory, data, active):
            if (not self.authorization.admit_allowed(args) or
                    self._additional_reason(directory, data, active) != "synthetic_additional_confirmation" or
                    not synthetic_settings_approved(args)):
                raise ValueError("synthetic additional confirmation unavailable")
            fd = self._file(directory, ADDITIONAL_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                payload = b"reserved-synthetic-additional-v1"
                while payload:
                    count = os.write(fd, payload)
                    if count <= 0:
                        raise OSError("synthetic reservation write failed")
                    payload = payload[count:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.fsync(directory)
            ident = self._begin_locked(directory, data, active, args.model, args.backend_model,
                                       private_proxy=getattr(args, "incoming_private_proxy", False), external=True)
            return ident, api_budget.EXTERNAL_RESPONSE_STOP
        return self._locked(True, add)


class DialogueMedia(SyntheticMedia):
    """Same clock/handshake as SyntheticMedia, with one explicitly queued turn."""
    def __init__(self, origin, binding, clips, bound_peer):
        super().__init__(origin, binding)
        self.clips = clips
        self.bound_peer = bound_peer
        self.pending = queue.Queue(maxsize=1)
        self.completed = 0
        self.speech_frames_sent = 0
        self.sent_types = []
        self.last_output = 0.0
        self.playing = False
        self.send_lock = threading.Lock()
        self.send_paused = threading.Event()
        self.output_lock = threading.Lock()
        self.output_history = deque(maxlen=150)
        self._question_probe_sequence = None
        self.question_audio_probe = self._new_question_audio_probe()

    @staticmethod
    def _new_question_audio_probe():
        return {"state": "not-sampled", "source_candidate_observed": False,
                "eligible_caller_pcm_observed": False, "matched_observed": False}

    def question_audio(self, sequence):
        """Match voiced source PCM after this text to the bound caller's PCM.

        This is a local ordering/waveform observation, not a provider
        text-to-audio alignment, intelligibility, or a human listening claim.
        """
        if sequence != self._question_probe_sequence:
            self._question_probe_sequence = sequence
            self.question_audio_probe = self._new_question_audio_probe()
        probe = self.question_audio_probe
        peer = self.bound_peer()
        if peer is None or type(sequence) is not int:
            probe["state"] = "peer-unavailable" if peer is None else "question-unavailable"
            return False
        observation = peer.dialogue_audio_observation()
        events = observation["timeline"]
        index = next((i for i in range(len(events) - 1, -1, -1)
                      if events[i][0] == "assistant" and events[i][1] == sequence), None)
        if index is None:
            probe["state"] = "question-not-in-timeline"
            return False
        anchors = {}
        voiced_after = False
        source_anchors = {ident: (stamp, digest) for ident, stamp, digest in observation["anchors"]}
        for event in events[index + 1:]:
            if event[0] in {"assistant", "caller"}:
                break
            if event[0] == "audio" and event[3]:
                voiced_after = True
                if event[1] in source_anchors:
                    stamp, digest = source_anchors[event[1]]
                    anchors[digest] = min(anchors.get(digest, stamp), stamp)
        if not anchors:
            probe["state"] = "source-anchor-unavailable" if voiced_after else "no-post-text-voiced"
            return False
        probe["source_candidate_observed"] = True
        with self.output_lock:
            frames = tuple(self.output_history)
        if not any(stamp >= min(anchors.values()) for stamp, _ in frames):
            probe["state"] = "caller-pcm-unavailable"
            return False
        probe["eligible_caller_pcm_observed"] = True
        probe["state"] = "pcm-not-matched"
        for i, (stamp, frame) in enumerate(frames):
            if stamp < min(anchors.values()):
                continue
            following = frames[i + 1] if i + 1 < len(frames) else None
            pcm = frame
            if following and 0 <= following[0] - stamp <= .25:
                pcm += following[1]
            for offset in range(0, len(frame), 2):
                sample = pcm[offset:offset + 64]
                if len(sample) != 64:
                    break
                source_at = anchors.get(hashlib.sha256(sample).digest())
                if source_at is not None and 0 <= stamp - source_at <= 2:
                    probe["state"] = "matched"
                    probe["matched_observed"] = True
                    return True
        return False

    def stop_sending(self):
        # A terminal observer waits for any already-entered send to finish;
        # no later audio frame can cross the gate. Failure stays unconfirmed.
        self.stop.set()
        if not self.send_lock.acquire(timeout=1):
            raise ProbeError("media-stop-unconfirmed")
        self.send_lock.release()

    def pause_sending(self):
        # Gate PCM immediately but retain the socket until setup has gated its
        # external caller. Closing it first would be recorded as a media fault.
        self.send_paused.set()
        if not self.send_lock.acquire(timeout=1):
            raise ProbeError("media-stop-unconfirmed")
        self.send_lock.release()

    def play(self, index):
        valid = index in range(len(self.clips)) or index == "recap" and len(self.clips) >= 5
        if self.stop.is_set() or self.playing or not valid:
            raise ProbeError("turn-order-unconfirmed")
        self.playing = True
        self.pending.put_nowait(index)

    def run(self):
        try:
            with connect(self.origin.replace("http:", "ws:") + "/external-caller",
                         origin=self.origin, proxy=None, open_timeout=3, close_timeout=1) as ws:
                ws.send(json.dumps({"type": "external-pcm", "clock": "browser-v1", **self.binding}))
                ready = json.loads(ws.recv(timeout=3))
                clock = ready.get("server_monotonic")
                if (ready.get("type") != "ready" or ready.get("rate") != 8000 or
                        ready.get("frame_samples") != 160 or type(clock) not in (int, float) or
                        not math.isfinite(clock)):
                    raise ProbeError("media-handshake-unconfirmed")
                offset = clock - time.monotonic()
                ws.send(json.dumps({"type": "duplex-ready"}))
                self.ready.set()
                current, clip, position, next_frame = None, None, 0, time.monotonic()
                while not self.stop.is_set():
                    if self.send_paused.is_set():
                        self.stop.wait(.02)
                        continue
                    # The external caller can attach before the Local call is
                    # admitted. Start optional source observation as soon as
                    # its bound peer exists, without delaying duplex readiness.
                    self.bound_peer()
                    now = time.monotonic()
                    if now >= next_frame:
                        if current is None:
                            try:
                                current = self.pending.get_nowait()
                                # A two-field question needs both explicit
                                # affirmations, not only the purpose reply.
                                # Reuse checked PCM without synthesizing or
                                # altering either original recording.
                                clip = (self.clips[3] + self.clips[4] if current == "recap"
                                        else self.clips[current])
                                position = 0
                            except queue.Empty:
                                pass
                        frame = bytes(320) if current is None else clip[position:position + 320]
                        if len(frame) != 320:
                            raise ProbeError("fixture-invalid")
                        with self.send_lock:
                            if self.stop.is_set():
                                break
                            if self.send_paused.is_set():
                                continue
                            ws.send(struct.pack("!d", now + offset) + frame)
                        self.input_frames += 1
                        if current is not None:
                            # This is a local WebSocket send, not proof of
                            # provider receipt or complete utterance delivery.
                            self.speech_frames_sent += 1
                            position += 320
                            if position == len(clip):
                                self.completed += 1
                                self.sent_types.append(current)
                                current, self.playing = None, False
                        next_frame = max(next_frame + .02, time.monotonic() + .019)
                    try:
                        reply = ws.recv(timeout=.005)
                        if isinstance(reply, bytes):
                            if len(reply) != 328:
                                raise ProbeError("media-frame-unconfirmed")
                            stamp = struct.unpack("!d", reply[:8])[0]
                            if not math.isfinite(stamp) or stamp > time.monotonic() + .05:
                                raise ProbeError("media-frame-unconfirmed")
                            with self.output_lock:
                                self.output_history.append((stamp, reply[8:]))
                            self.output_frames += 1
                            # Digital silence is still received and retained, but
                            # it must not indefinitely extend the quiet wait.
                            # Treat every nonzero sample, however faint, as output.
                            if any(reply[8:]):
                                self.last_output = time.monotonic()
                        elif json.loads(reply).get("type") == "stopped":
                            self.stop.set()
                            break
                        else:
                            raise ProbeError("media-reply-unconfirmed")
                    except TimeoutError:
                        pass
        except Exception:
            if not self.stop.is_set():
                self.error = "media-unconfirmed"
        finally:
            self.ready.set()


def scenario_name_matches(value):
    # The fixture conveys a reading, not a uniquely recoverable kanji spelling.
    return isinstance(value, str) and unicodedata.normalize("NFKC", value).strip() in {"青木", "あおき", "アオキ"}


def classify(stage, text):
    """Recognize only the supplied scenario; ambiguous questions time out."""
    text = unicodedata.normalize("NFKC", text)
    if re.search(r"違います|違う|違って|間違っています|間違いです|訂正|不明|未確認|ではなく|じゃなく|かもしれ|分かりません|不要|いりません|いらない|必要ありません|なくても|教え(?:なく|ない|られません|られない)|お断り|辞退|いいえ", text):
        return False
    text = re.sub(r"^(?:(?:ありがとうございます|承知しました)[。！!、, ]+)+", "", text)
    if stage == 0:
        return bool(re.search(r"ご用件|用件|お名前|何のご用|どのようなご用", text) and
                    re.search(r"ください|伺|聞かせ|でしょうか|ですか|[?？]", text))
    if stage == 1:
        return bool(re.search(r"折り返し|連絡先|電話番号|お電話番号", text) and
                    re.search(r"番号|連絡先", text) and
                    re.search(r"教え|伺|お聞|ください|でしょうか|ですか|[?？]", text) and
                    not re.search(r"\d|合っています|間違い", text) and
                    (not re.search(r"よろしい", text) or re.search(r"教え|伺|お聞", text)))
    if stage == "name":
        name = r"(?:青木|あおき|アオキ)"
        return bool(re.fullmatch(rf"(?:{name}(?:様|さん)[、, ]*)?(?:お名前|名前|氏名)は[、 ]*"
                                 rf"[『「]?{name}[』」]?(?:様|さん)?で"
                                 r"(?:よろしいですか|よろしいでしょうか|合っていますか)[?？。]?", text))
    ending = r"(?:ということですね|でよろしいですか|でよろしいでしょうか|で合っていますか)[?？。]?"
    purpose = r"ご?用件は[、 ]*展示会の機材搬入について(?:のご相談|相談)"
    number = r"折り返し先は((?:[05零〇五]|ゼロ|ご|[、,・ \u3000-]){5,})"
    if stage == "purpose":
        return bool(re.fullmatch(purpose + ending, text))
    if stage in {"recap", "number"}:
        match = re.fullmatch((purpose + r"[、, ]+" if stage == "recap" else "") + number + ending, text)
        if not match:
            return False
        number = (re.sub(r"[、,・ \u3000-]", "", match.group(1))
                  .replace("ゼロ", "0").replace("零", "0").replace("〇", "0")
                  .replace("五", "5").replace("ご", "5"))
        return number == "05000000000"
    return False


class Dialogue:
    def __init__(self, binding, media, timeout=QUESTION_TIMEOUT):
        self.binding, self.media, self.timeout = binding, media, timeout
        self.stage, self.sequence = 0, 0
        self.completed = 0
        self.pending_kind = None
        self.name_answered = self.recap_answered = False
        self.purpose_answered = self.number_answered = False
        self.text, self.last_text, self.question_sequence = "", 0.0, None
        self.deadline = time.monotonic() + timeout
        self.terminal = False
        self.assistant_text_seen = False
        self.question_text_seen = False
        self.question_audio_seen = False

    def observe(self, status):
        binding = status.get("binding") or {}
        if (binding.get("call_record_id"), binding.get("connection_generation")) != (
                self.binding["call_record_id"], self.binding["connection_generation"]):
            if time.monotonic() >= self.deadline and not self.media.playing:
                raise ProbeError("question-timeout" if self.stage < 3 else "end-timeout")
            return
        if self.media.completed > self.completed:
            self.completed = self.media.completed
            if self.pending_kind == "intro":
                self.stage = 1
            elif self.pending_kind == "callback":
                self.stage = 2
            elif self.pending_kind == "name":
                self.name_answered = True
            elif self.pending_kind == "recap":
                self.purpose_answered = self.number_answered = True
            elif self.pending_kind == "purpose":
                self.purpose_answered = True
            elif self.pending_kind == "number":
                self.number_answered = True
            self.recap_answered = self.purpose_answered and self.number_answered
            if self.stage == 2 and self.name_answered and self.recap_answered:
                self.stage = 3
            self.pending_kind = None
            self.deadline = time.monotonic() + self.timeout
        if status.get("state") in {"ending", "ended", "fault", "human"} or binding.get("owner") in {"human", "none"}:
            self.terminal = True
            self.media.stop_sending()
            return
        if self.media.error:
            raise ProbeError("media-unconfirmed")
        if time.monotonic() >= self.deadline and not self.media.playing:
            raise ProbeError("question-timeout" if self.stage < 3 else "end-timeout")
        view = status.get("transcript") or {}
        if (view.get("call_record_id"), view.get("connection_generation")) != (
                self.binding["call_record_id"], self.binding["connection_generation"]):
            return
        for part in view.get("fragments", []):
            seq = part.get("arrival_sequence")
            if (part.get("call_record_id"), part.get("connection_generation")) != (
                    self.binding["call_record_id"], self.binding["connection_generation"]):
                continue
            if type(seq) is not int or seq <= self.sequence:
                continue
            self.sequence = seq
            # The triggering question was consumed before play() and text was
            # cleared there. Retain new deltas even during playback or in the
            # first completion snapshot; they may contain the next question.
            if (self.stage < 3 and part.get("speaker") == "assistant" and
                    part.get("received_after_gate") is False and isinstance(part.get("text"), str)):
                if part["text"].strip():
                    self.assistant_text_seen = True
                self.text = (self.text + part["text"])[-4096:]
                self.last_text = time.monotonic()
                self.question_sequence = seq
        if self.stage < 3 and not self.media.playing:
            now = time.monotonic()
            if now >= self.deadline:
                raise ProbeError("question-timeout")
            # A text delta is not a turn-complete or listening acknowledgement.
            # Wait for local output to quiet, then proceed only on a clear match.
            kind = None
            if self.stage == 0 and classify(0, self.text):
                kind = "intro"
            elif self.stage in (1, 2) and not self.name_answered and classify("name", self.text):
                kind = "name"
            elif self.stage == 1 and classify(1, self.text):
                kind = "callback"
            elif self.stage == 2 and not self.recap_answered and classify("recap", self.text):
                kind = "recap"
            elif self.stage in (1, 2) and not self.purpose_answered and classify("purpose", self.text):
                kind = "purpose"
            elif self.stage == 2 and not self.number_answered and classify("number", self.text):
                kind = "number"
            if kind:
                self.question_text_seen = True
            if (kind and now - self.last_text >= 1 and now - self.media.last_output >= 1 and
                    self.media.question_audio(self.question_sequence)):
                self.question_audio_seen = True
                self.pending_kind = kind
                self.media.play({"intro": 0, "callback": 1, "name": 2, "recap": "recap", "purpose": 3, "number": 4}[kind])
                self.text = ""
                self.question_sequence = None
        elif self.stage == 3 and time.monotonic() >= self.deadline:
            raise ProbeError("end-timeout")


def observe_dialogue_progress(receipt, controller, media):
    """Preserve non-content observations even if the caller stops mid-turn."""
    if controller is not None:
        if controller.assistant_text_seen:
            receipt["assistant_text"] = "observed"
        if controller.question_text_seen:
            receipt["question_text"] = "observed"
        if controller.question_audio_seen:
            # A local waveform/ordering match, not semantic alignment or listening.
            receipt["live_output_audio"] = "observed"
    if media is not None:
        receipt["synthetic_speech_frames_sent"] = media.speech_frames_sent
        probe = getattr(media, "question_audio_probe", None)
        if isinstance(probe, dict):
            receipt["question_audio_probe"] = {
                key: probe[key] for key in ("state", "source_candidate_observed",
                                            "eligible_caller_pcm_observed", "matched_observed")
            }
            question = getattr(controller, "question_sequence", None)
            sampled = getattr(media, "_question_probe_sequence", None)
            receipt["question_audio_probe_scope"] = (
                "not-sampled" if probe["state"] == "not-sampled" else
                "current-question" if type(question) is int and question == sampled else
                "earlier-or-unconfirmed")


def start_request(setup, action, nonce):
    command = {"action": action, "token": setup.token}
    if nonce is not None:
        command["nonce"] = nonce
    setup.ws.send(json.dumps(command))
    reply = json.loads(setup.ws.recv(timeout=5))
    if reply.get("type") != "setup" or reply.get("action") != action or reply.get("ok") is not True:
        raise ProbeError("start-unconfirmed")


def observe_saves(receipt, status, binding):
    current = status.get("binding") or {}
    if (current.get("call_record_id"), current.get("connection_generation")) != (
            binding["call_record_id"], binding["connection_generation"]):
        return
    for source, target, allowed in (
            ("history_save", "reception_save", {"not-attempted", "saving", "saved", "failed"}),
            ("transcript_save", "transcript_save", {"not-attempted", "open", "saved", "failed", "incomplete"})):
        if status.get(source) in allowed:
            receipt[target] = status[source]


def observe_progress(receipt, status, binding):
    """Keep only same-call, non-content observations; absence is not failure."""
    current = status.get("binding") or {}
    if (current.get("call_record_id"), current.get("connection_generation")) != (
            binding["call_record_id"], binding["connection_generation"]):
        return
    view = status.get("transcript") or {}
    if (view.get("call_record_id"), view.get("connection_generation")) == (
            binding["call_record_id"], binding["connection_generation"]):
        if any((part.get("call_record_id"), part.get("connection_generation")) ==
               (binding["call_record_id"], binding["connection_generation"]) and
               part.get("speaker") == "caller" and part.get("received_after_gate") is False and
               isinstance(part.get("text"), str) and bool(part["text"].strip())
               for part in view.get("fragments", []) if isinstance(part, dict)):
            receipt["live_input_recognition"] = "observed"
    observation = status.get("delegation_observation") or {}
    counts = observation.get("counts")
    if observation.get("availability") != "observed" or not isinstance(counts, dict):
        return
    for count, result in (
            ("delegation_created", "managed_delegation"),
            ("response_created", "managed_response_created"),
            ("response_completed", "managed_response_completed"),
            ("function_call_completed", "managed_tool_call"),
            ("proposal_applied", "managed_tool_applied"),
            ("proposal_rejected", "managed_tool_rejected"),
            ("receipt_sent", "managed_receipt_sent")):
        value = counts.get(count)
        if type(value) is int and value > 0:
            receipt[result] = "observed"


def observe_result(receipt, state):
    if state.get("phase") != "finished" or not isinstance(state.get("result"), dict):
        return
    result = state["result"]
    attempts = result.get("connection_attempts")
    if type(attempts) is int and attempts in (0, 1):
        receipt["connection_attempts"] = attempts
    for key, source in (("channel_end", "channel_end_confirmed"), ("owned_pbx", "owned_pbx_stopped")):
        if result.get(source) is True:
            receipt[key] = "confirmed"
    if result.get("budget_recorded") is True:
        receipt["ledger"] = "recorded"
    if result.get("reason") in {"error", "interrupted", "incoming-timeout", "incoming-fault",
            "cleanup-unconfirmed", "elapsed-limit", "usage-limit", "local-end", "remote-end",
            "test-stop", "media-fault", "reception-complete", "no-response",
            "price-or-settings-unavailable", "other"}:
        receipt["stop_reason"] = result["reason"]
    if result.get("finalization") in {"closed", "unconfirmed", "not-started"}:
        receipt["finalization"] = result["finalization"]
    if (result.get("reason") == "reception-complete" and result.get("finalization") == "closed" and
            result.get("channel_end_confirmed") is True and result.get("owned_pbx_stopped") is True and
            result.get("connection_attempts") == 1):
        receipt["call_end"] = "confirmed"


def settle_setup(setup, receipt, timeout=25):
    """Request stop if needed, then wait boundedly for the original run."""
    state = setup.request("status")
    if state.get("phase") in {"prepared", "starting", "running", "stopping"}:
        receipt["stop_requested"] = setup.request("cancel").get("ok") is True
        if not receipt["stop_requested"]:
            receipt["cleanup"] = "unconfirmed"
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            state = setup.request("status")
            if state.get("phase") not in {"starting", "running", "stopping"}:
                break
            time.sleep(.2)
    observe_result(receipt, state)
    if state.get("phase") in {"starting", "running", "stopping"}:
        receipt["cleanup"] = "unconfirmed"


def observe_history(receipt, history, binding):
    from reception_history import TranscriptArchive
    try:
        records = [record for record in history.read() if record["call_record_id"] == binding["call_record_id"]]
        if len(records) == 1:
            record = records[0]
            fields = record.get("fields") or {}
            if (record.get("end_status") == "ended" and set(fields) == {"name", "purpose", "callback"} and
                    all(fields[k]["state"] == "confirmed" for k in fields) and
                    scenario_name_matches(fields["name"]["value"]) and
                    fields["purpose"]["value"] in {"展示会の機材搬入について相談",
                                                     "展示会の機材搬入について相談したい"} and
                    re.sub(r"\D", "", unicodedata.normalize("NFKC", fields["callback"]["value"])) == "05000000000"):
                receipt["reception"] = "saved-and-reloaded"
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        receipt["reception"] = "read-failed"
    try:
        transcript = TranscriptArchive.read(history.directory, binding["call_record_id"])
        fragments = transcript.get("fragments") or []
        if (transcript.get("status") == "saved" and fragments and
                {part.get("speaker") for part in fragments} == {"caller", "assistant"} and
                all(part.get("connection_generation") == binding["connection_generation"] for part in fragments)):
            receipt["transcript"] = "saved-and-reloaded"
    except (OSError, ValueError, TypeError, KeyError, UnicodeError):
        receipt["transcript"] = "read-failed"


def arm_dialogue_observation(server_setup, binding):
    """Arm only this bound console before its external caller becomes ready."""
    if server_setup is None:
        raise ProbeError("observation-unavailable")
    try:
        with server_setup.lock:
            current = server_setup.current
            if (current is None or getattr(current, "call_record_id", None) != binding["call_record_id"] or
                    getattr(current, "generation", None) != binding["connection_generation"]):
                raise ProbeError("observation-unavailable")
            with current.lock:
                caller = current.local_caller
                if (caller is None or caller.source != "external-pcm" or
                        getattr(current, "call", None) is not None or (current.resources or {}).get("ai") is not None):
                    raise ProbeError("observation-unavailable")
                with caller.external_lock:
                    if caller.external_used or caller.external_gated or caller.external_ready.is_set():
                        raise ProbeError("observation-unavailable")
                    current._synthetic_dialogue_observation = True
    except (AttributeError, KeyError, TypeError):
        raise ProbeError("observation-unavailable") from None


def dialogue(port, clips, history, *, server_setup=None, test=False, additional=False, timeout=QUESTION_TIMEOUT):
    """Shared public WS driver; test=True is used only by the local test suite."""
    origin = f"http://127.0.0.1:{port}"
    receipt = {"started": False, "turns_sent": 0, "synthetic_speech_frames_sent": 0,
               "question_audio_probe_scope": "not-sampled",
               "question_audio_probe": DialogueMedia._new_question_audio_probe(),
               "assistant_text": "unconfirmed", "question_text": "unconfirmed", "reception": "unconfirmed",
               "transcript": "unconfirmed", "call_end": "unconfirmed",
               "reception_save": "not-observed", "transcript_save": "not-observed",
                "human_listening": "not-observed", "real_telephone": "not-observed",
                "live_input_recognition": "unconfirmed", "live_output_audio": "unconfirmed",
                "managed_delegation": "unconfirmed", "managed_response_created": "unconfirmed",
                "managed_response_completed": "unconfirmed", "managed_tool_call": "unconfirmed",
                "managed_tool_applied": "unconfirmed", "managed_tool_rejected": "unconfirmed",
                "managed_receipt_sent": "unconfirmed", "connection_attempts": "unconfirmed",
                "channel_end": "unconfirmed", "owned_pbx": "unconfirmed", "ledger": "unconfirmed",
                "name_spelling_from_audio": "not-established"}
    media = controller = binding = None
    prepared = False
    try:
        with connect(origin.replace("http:", "ws:") + "/setup", origin=origin, proxy=None,
                     open_timeout=3, close_timeout=1) as sock:
            setup = Setup(sock)
            try:
                if setup.hello.get("phase") != "idle" or setup.hello.get("test_backend") is not test:
                    raise ProbeError("setup-unavailable")
                prepared_reply = setup.request("prepare", config(external=not test or additional))
                if prepared_reply.get("ok") is not True or prepared_reply.get("phase") != "prepared":
                    raise ProbeError("prepare-rejected")
                prepared = True
                nonce = prepared_reply.get("preparation_nonce")
                if (not test or additional) and not isinstance(nonce, str):
                    raise ProbeError("preparation-nonce-unconfirmed")
                if additional:
                    server_setup.synthetic_authorization.arm(server_setup, setup.token, nonce)
                with connect(origin.replace("http:", "ws:") + "/control", origin=origin, proxy=None,
                             open_timeout=3, close_timeout=1) as control:
                    receipt["start_requested"] = True
                    receipt["started"] = "unconfirmed"
                    start_request(setup, "start-test" if test else "start", nonce)
                    receipt["started"] = True
                    attach_deadline = time.monotonic() + 35
                    while time.monotonic() < attach_deadline:
                        try:
                            status = json.loads(control.recv(timeout=3))
                        except TimeoutError:
                            continue
                        candidate = status.get("binding") or {}
                        if ((status.get("external_caller") or {}).get("available") is True and
                                isinstance(candidate.get("call_record_id"), str) and
                                type(candidate.get("connection_generation")) is int and
                                candidate["connection_generation"] > 0):
                            binding = {key: candidate[key] for key in ("call_record_id", "connection_generation")}
                            break
                    if binding is None:
                        raise ProbeError("binding-unconfirmed")
                    arm_dialogue_observation(server_setup, binding)
                    def bound_peer():
                        current = getattr(server_setup, "current", None)
                        if (current is None or getattr(current, "call_record_id", None) != binding["call_record_id"] or
                                getattr(current, "generation", None) != binding["connection_generation"] or
                                not getattr(current, "call", None)):
                            return None
                        return current.call.get("ai")
                    media_binding = (dict(binding, synthetic_capability=server_setup.synthetic_authorization.media_token)
                                     if additional else binding)
                    media = DialogueMedia(origin, media_binding, clips, bound_peer)
                    controller = Dialogue(binding, media, timeout)
                    media.thread.start()
                    if not media.ready.wait(5) or media.error:
                        raise ProbeError("media-attach-unconfirmed")
                    end_at = time.monotonic() + 275
                    while time.monotonic() < end_at and not controller.terminal:
                        try:
                            status = json.loads(control.recv(timeout=1))
                        except TimeoutError:
                            if media.error:
                                raise ProbeError("media-unconfirmed")
                            if (not media.playing and media.completed == controller.completed and
                                    time.monotonic() >= controller.deadline):
                                raise ProbeError("question-timeout" if controller.stage < 3 else "end-timeout")
                            continue
                        if status.get("type") == "status":
                            observe_saves(receipt, status, binding)
                            observe_progress(receipt, status, binding)
                            controller.observe(status)
                    if not controller.terminal:
                        raise ProbeError("end-timeout")
                    receipt["turns_sent"] = media.completed
                    if not (controller.stage == 3 and controller.name_answered and controller.recap_answered):
                        receipt["failure"] = "terminal-before-dialogue-complete"
                    state = setup.request("status")
                    until = time.monotonic() + 25
                    while state.get("phase") != "finished" and time.monotonic() < until:
                        time.sleep(.2)
                        state = setup.request("status")
                    # A terminal status can precede either durable write. Read
                    # later status on the same control socket without reconnect.
                    until_status = time.monotonic() + 2
                    while state.get("phase") == "finished" and time.monotonic() < until_status:
                        try:
                            later = json.loads(control.recv(timeout=max(.01, until_status - time.monotonic())))
                        except (TimeoutError, ConnectionClosed, OSError, ValueError):
                            break
                        if later.get("type") == "status":
                            observe_saves(receipt, later, binding)
                            observe_progress(receipt, later, binding)
                            if (receipt["reception_save"] in {"saved", "failed"} and
                                    receipt["transcript_save"] in {"saved", "failed", "incomplete"}):
                                break
                    observe_result(receipt, state)
            finally:
                if media:
                    try:
                        media.pause_sending()
                    except ProbeError:
                        receipt["media_stop"] = "unconfirmed"
                if prepared:
                    try:
                        settle_setup(setup, receipt)
                    except Exception:
                        receipt["cleanup"] = "unconfirmed"
                if media:
                    try:
                        media.stop_sending()
                    except ProbeError:
                        receipt["media_stop"] = "unconfirmed"
                    media.thread.join(3)
                    receipt["media_stopped"] = not media.thread.is_alive()
                    receipt["turns_sent"] = media.completed
                    if media.error:
                        receipt["media_error"] = media.error
                observe_dialogue_progress(receipt, controller, media)
                if binding:
                    try:
                        current = getattr(server_setup, "current", None)
                        if current is not None:
                            last_status = current.status()
                            observe_saves(receipt, last_status, binding)
                            observe_progress(receipt, last_status, binding)
                    except Exception:
                        receipt["cleanup"] = "unconfirmed"
                    observe_history(receipt, history, binding)
    except ProbeError as error:
        receipt["failure"] = str(error)
    except Exception:
        receipt["failure"] = "operation-unconfirmed"
    return receipt


def succeeded(receipt, *, nonbilling=False):
    return (not receipt.get("failure") and receipt.get("turns_sent", 0) >= 4 and
            receipt.get("reception_save") == "saved" and receipt.get("transcript_save") == "saved" and
            receipt.get("reception") == "saved-and-reloaded" and
            receipt.get("transcript") == "saved-and-reloaded" and
            receipt.get("call_end") == "confirmed" and receipt.get("media_stopped") is True and
            (nonbilling or receipt.get("ledger") == "recorded") and
            receipt.get("media_stop") is None and receipt.get("media_error") is None and
            receipt.get("cleanup") is None)


def quiet_execution(action):
    # Incoming readiness includes a private runtime path and call identity.
    # Keep that raw event in memory only; main prints the sanitized receipt.
    with redirect_stdout(io.StringIO()):
        return action()


def main():
    parser = argparse.ArgumentParser(description="合成音声の単回着信試験。既定は無接続dry-runです。")
    parser.add_argument("--execute", action="store_true", help="有料試験を一回だけ開始（自動再試行なし）")
    parser.add_argument("--confirm-synthetic", action="store_true", help="合成音声の入力に同意")
    parser.add_argument("--confirm-live-responses", action="store_true", help="LiveとResponsesの利用に同意")
    parser.add_argument("--confirm-external-budget", action="store_true",
                        help="過去・未確定・未反映・今回見込みを含む累積予算を本人が外部確認済み")
    parser.add_argument("--confirm-additional-synthetic", action="store_true",
                        help="旧消費済み印を維持し合成音声限定の追加一回を使用")
    args = parser.parse_args()
    receipt = None
    operation_requested = False
    try:
        if args.execute:
            guard_live(args)
        clips = load_turns()
        if not args.execute:
            print(json.dumps({"mode": "dry-run", "network_connections": 0, "key_read": False,
                              "price_status": api_budget.external_price_status(), "turns": len(clips),
                              "model": "gpt-live-1", "voice": "harema", "backend": "gpt-6-luna",
                              "elapsed": 300, "usage": 420, "output_tokens": 1024,
                              "monetary_cap_guaranteed": False}))
            print("準備確認のみです。音声接続・受付保存・実電話は試していません。")
            return 0
        # The checked real key and ledger stay at their original locations.
        # Only ephemeral runner work and the two histories use the isolated tree.
        import check_poc as lab
        import poc_server as app
        from reception_history import ReceptionHistory
        key_store, prior_ledger = original_stores()
        authorization = SyntheticAuthorization(clips)
        ledger = SyntheticAdditionalLedger(prior_ledger.directory, authorization)
        snapshot = ledger.external_snapshot()
        if snapshot.get("allowed") is not True:
            reason = snapshot.get("reason")
            if reason not in {"price_expired", "price_unknown", "runtime_changed", "pending",
                              "already_used", "prior_unavailable", "unavailable"}:
                reason = "unavailable"
            raise ProbeError("original-ledger-" + reason)
        lab.PRIVATE = WORK
        (WORK / "runs").mkdir(parents=True, exist_ok=True)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        history = ReceptionHistory(HISTORY)
        with tempfile.TemporaryDirectory(prefix="dialogue-server-", dir=WORK / "runs") as workspace:
            mock = app.Console(Path(workspace))
            try:
                def run_setup():
                    nonlocal operation_requested, receipt
                    with app.run_server(mock, port, setup_key_store=key_store,
                                        setup_history_store=history) as server:
                        server.setup.budget_ledger = ledger
                        server.setup.synthetic_authorization = authorization
                        worker = threading.Thread(target=server.serve_forever, daemon=True)
                        worker.start()
                        try:
                            operation_requested = True
                            receipt = dialogue(port, clips, history, server_setup=server.setup, additional=True)
                        finally:
                            server.shutdown()
                            worker.join(5)
                            if worker.is_alive() and receipt is not None:
                                receipt["cleanup"] = "unconfirmed"
                quiet_execution(run_setup)
            finally:
                mock.close()
        print(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
        print("受付・全文・終話をそれぞれ再確認しました。人間の聴取と実電話は未確認です。" if succeeded(receipt)
              else "未完了または未確認です。結果を分けて確認し、自動再試行しません。")
        return 0 if succeeded(receipt) else 1
    except ProbeError as error:
        print(json.dumps({"failure": str(error),
                          "started": receipt.get("started") if receipt is not None else
                                     "unconfirmed" if operation_requested else False}))
        return 1
    except Exception:
        print(json.dumps({"failure": "operation-unconfirmed",
                          "started": receipt.get("started") if receipt is not None else
                                     "unconfirmed" if operation_requested else False}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
