"""Gemini Live adapter behind the same voice boundary as OpenAILiveAdapter.

Checked against Google's Live API reference (ai.google.dev/api/live), the
WebSocket guide and the gemini-3.8-live model page on 2026-12-02. The wire is
JSON over one WebSocket (BidiGenerateContent); the first message is `setup`.

Local audio stays PCM16 mono at 8 kHz. Input is sent at 8 kHz with its rate in
the MIME type (the service resamples input, per its documentation). Output is
PCM16 at 24 kHz and is reduced to 8 kHz here.

Gemini has no close handshake and reports token usage, not seconds. Usage
seconds are measured locally from setup completion until close: an estimate
for local limits, not a provider invoice. Token reports are kept separately.

Structured reception: when started with backend_model equal to the Live model,
the same model receives record_reception_update. Its function calls are fed to
the inherited reception handling as OpenAI-shaped events (validation, pending
retry, Rust application, receipts), and results return as toolResponse. The
mode is then reported as "responses" so the existing reception owner enables
it; there is no separate backend model or backend usage.
"""
from collections import deque
import base64
import json
import math
import re
import ssl
import struct
import time
from urllib.parse import urlencode
import uuid

import voice_ai
from voice_ai import (OpenAILiveAdapter, StartupDiagnostics, VoiceEvent, live_receive_error,
                      LIVE_CONVERSATION_INSTRUCTIONS, PC_CONVERSATION_INSTRUCTIONS, LIVE_GREETING,
                      reception_instructions, reception_policy, reception_tool_for)

GEMINI_LIVE_URL = ("wss://generativelanguage.googleapis.com/ws/"
                   "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
DEFAULT_MODEL = "gemini-3.8-live"
DEFAULT_VOICE = "Kore"
INPUT_MIME = "audio/pcm;rate=8000"
# Gemini generates audio faster than real time. The Rust relay keeps at most
# about two seconds per route and drops whole overflowing packets, which made
# replies choppy. Release audio at playback pace with a bounded lead instead.
PLAYBACK_BYTES_PER_SECOND = 16000  # PCM16 mono at 8 kHz
PLAYBACK_LEAD_SECONDS = 0.5
PLAYBACK_CHUNK_BYTES = 3200        # 0.2 s per released audio event
TOKEN_FIELDS = ("promptTokenCount", "responseTokenCount", "totalTokenCount",
                "cachedContentTokenCount", "toolUsePromptTokenCount", "thoughtsTokenCount")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
DELEGATION = "gemini-tools"
# Gemini read the shared "do not promise transfer or notification" rule too
# literally and refused curtly ("お伝えはできかねます") in a PC trial. The app
# does keep the reception (purpose and message) for the owner to review, so
# offering to take a message is truthful; delivery timing is still not promised.
GEMINI_STYLE = ("\n会話の姿勢: 温かく自然な話し言葉で、相手の気持ちに沿って応対する。"
    "取り次げない場合も断るだけで終えず、『ただいまお繋ぎできませんが、ご用件を承って記録いたします』のように、"
    "用件や伝言を受付内容として記録できることを前向きに伝える。"
    "記録した内容は担当者が後で確認できるが、確実に伝わることや連絡の時期は約束しない。"
    "相手が困っていると言ったら、まず一言共感し、記録できる内容や折り返し先の確認など代わりにできることを提案する。"
    "『できかねます』『ご了承ください』などの断り文句や定型の謝罪を繰り返さない。直接連絡するよう相手に求めて突き放さない。")
# An app instruction sent as a text turn must not be taken for the caller.
APP_NOTE = "【アプリからの指示。相手には聞こえていません】"


def function_declaration(tool):
    """OpenAI strict function schema -> Gemini FunctionDeclaration (OpenAPI subset).

    Gemini's schema has no additionalProperties/strict and expresses a nullable
    type with nullable=true instead of a type list. Descriptions and enums stay.
    """
    def convert(schema):
        schema = {k: v for k, v in schema.items() if k not in ("additionalProperties", "strict")}
        kind = schema.get("type")
        if isinstance(kind, list):
            kinds = [k for k in kind if k != "null"]
            if len(kinds) != 1:
                raise ValueError("unsupported schema type list")
            schema["type"], schema["nullable"] = kinds[0], "null" in kind
        if isinstance(schema.get("properties"), dict):
            schema["properties"] = {k: convert(v) for k, v in schema["properties"].items()}
        return schema
    return {"name": tool["name"], "description": tool["description"], "parameters": convert(tool["parameters"])}


class Downsampler:
    """PCM16 mono 24 kHz -> 8 kHz by averaging each group of three samples.

    The average is a simple low-pass filter, adequate for 8 kHz telephone
    audio. A partial group is carried over to the next chunk.
    """
    def __init__(self):
        self._carry = b""

    def feed(self, data):
        data = self._carry + data
        usable = len(data) // 6 * 6
        self._carry = data[usable:]
        out = bytearray()
        for a, b, c in struct.iter_unpack("<hhh", data[:usable]):
            out += struct.pack("<h", round((a + b + c) / 3))
        return bytes(out)


class GeminiLiveAdapter(OpenAILiveAdapter):
    provider = "gemini"

    def __init__(self, transport):
        super().__init__(transport)
        self._events = deque()
        self._downsample = Downsampler()
        self._started_at = None
        self._closed_at = None
        self.token_usage = []
        self.go_away = False
        self._call_names = {}
        self._clock = time.monotonic
        self._pending_audio = bytearray()
        self._play_until = 0.0
        self.playback_cleared_bytes = 0

    @classmethod
    def connect_authorized(cls, *, api_key=None, allow_network=False, open_timeout=5):
        """Prepare a transport only; never start a session or infer permission."""
        if allow_network is not True:
            raise PermissionError("real Live connection requires explicit authorization")
        if not isinstance(api_key, str) or not api_key or any(not 33 <= ord(c) <= 126 for c in api_key):
            raise ValueError("an explicit nonempty API key is required")
        import logging
        from websockets.sync.client import connect
        from live_transport import BoundedWebSocketTransport
        # The documented WebSocket form carries the key in the query string.
        # Keep library logging detached so the URL is never written to a log.
        logger = logging.Logger("denwamate.gemini.transport", level=logging.WARNING)
        logger.addHandler(logging.NullHandler())
        logger.propagate = False
        connection = transport = None
        diagnostic = StartupDiagnostics()
        diagnostic.mark("connect_attempt")
        try:
            connection = connect(GEMINI_LIVE_URL + "?" + urlencode({"key": api_key}),
                                 ssl=ssl.create_default_context(), proxy=None, compression=None,
                                 open_timeout=open_timeout, close_timeout=1, max_size=4 * 1024 * 1024,
                                 logger=logger)
            diagnostic.mark("ws_established")
            transport = BoundedWebSocketTransport(connection)
            adapter = cls(transport)
            adapter.startup_diagnostic = diagnostic
            return adapter
        except Exception as error:
            diagnostic.fail(error)
            if transport is not None or connection is not None:
                try:
                    (transport if transport is not None else connection).close()
                except Exception:
                    pass
            safe_error = RuntimeError("Live WebSocket connection preparation failed")
            safe_error.startup_diagnostic = diagnostic.snapshot()
            raise safe_error from None

    @staticmethod
    def connect_authorized_sideband(*args, **kwargs):
        raise PermissionError("Gemini Live has no sideband attachment")

    def send(self, event, *, continuation_context=None):
        """Send a Gemini message; translate the OpenAI-shaped commands we inherit."""
        kind = event.get("type")
        if kind is None:
            payload = event
        elif kind == "response.item.create" and event.get("item", {}).get("type") == "function_call_output":
            item = event["item"]
            payload = {"toolResponse": {"functionResponses": [{
                "id": item["call_id"], "name": self._call_names.get(item["call_id"], "record_reception_update"),
                "response": json.loads(item["output"])}]}}
        elif kind == "response.create":
            return  # Gemini resumes the turn itself after the toolResponse.
        elif kind == "session.instructions.append":
            # OpenAI treats this as an instruction note. In Gemini every client
            # turn interrupts current speech and starts a new reply (official
            # reference), which repeated and cut answers in a PC trial. These
            # reminders target the OpenAI delegation; the Gemini system
            # instruction already holds the reception policy. Keep them local.
            content = event.get("content")
            if not isinstance(content, str) or not content.strip():
                raise ValueError("instruction content required")
            self.delegation_diagnostics.append("instruction note kept local for Gemini")
            self._events.append(VoiceEvent("instructions_ack", client_event_id=event.get("event_id")))
            return
        elif kind == "session.commentary.append":
            # An explicit request to speak now; interrupting is intended.
            content = event.get("content")
            if not isinstance(content, str) or not content.strip():
                raise ValueError("instruction content required")
            payload = {"clientContent": {"turns": [{"role": "user", "parts": [{"text": APP_NOTE + content}]}],
                                         "turnComplete": True}}
        else:
            raise ValueError("unsupported Live command for Gemini")
        self.transport.send(json.dumps(payload, ensure_ascii=False))

    def start(self, *, model=DEFAULT_MODEL, voice=DEFAULT_VOICE, backend_model=None, live_greeting=False,
              private_proxy_enabled=False):
        # Gemini defaults; the inherited wrapper would pass OpenAI's.
        return super().start(model=model, voice=voice, backend_model=backend_model, live_greeting=live_greeting,
                             private_proxy_enabled=private_proxy_enabled)

    def _start(self, *, model=DEFAULT_MODEL, voice=DEFAULT_VOICE, backend_model=None, live_greeting=False,
               private_proxy_enabled=False):
        if self.state != "new":
            raise RuntimeError("session already started")
        if private_proxy_enabled is not False:
            raise ValueError("Gemini Live has no private proxy")
        if backend_model is not None and backend_model != model:
            raise ValueError("Gemini structured reception uses the same Live model")
        if type(live_greeting) is not bool:
            raise ValueError("explicit greeting mode required")
        if not isinstance(model, str) or not _NAME.fullmatch(model) or not isinstance(voice, str) or not _NAME.fullmatch(voice):
            raise ValueError("invalid Gemini model or voice")
        if self.managed_response_stop is not None:
            raise ValueError("managed observation stop requires captured private Responses")
        self.private_proxy_enabled = False
        self._managed_response_stop = None
        self.private_response_model = backend_model
        self._private_response_create = self._private_reflection_connect = None
        self.live_greeting = live_greeting
        structured = backend_model is not None
        self.delegation_mode = "responses" if structured else "client"
        pc_fixed = getattr(self, "pc_fixed_reception", False) is True
        reception = reception_instructions(pc_fixed, live_greeting)
        instructions = ("日本語で短く電話受付をする。" +
                        (PC_CONVERSATION_INSTRUCTIONS if pc_fixed else LIVE_CONVERSATION_INSTRUCTIONS) + reception +
                        (reception_policy(pc_fixed) if structured else "") + GEMINI_STYLE)
        setup = {
            "model": "models/" + model,
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}},
            "systemInstruction": {"parts": [{"text": instructions}]},
            "inputAudioTranscription": {"languageCodes": ["ja-JP"]},
            "outputAudioTranscription": {},
        }
        if structured:
            setup["tools"] = [{"functionDeclarations": [function_declaration(reception_tool_for(pc_fixed))]}]
        self.send({"setup": setup})
        self.startup_diagnostic.mark("session_start_sent")
        self.state = "starting"

    def append_audio(self, pcm):
        if (self.state != "active" or not self.audio_enabled or
                (self._managed_response_stop is not None and self._managed_response_stop.stop_event.is_set())):
            return False
        if len(pcm) % 2:
            raise ValueError("PCM requires complete 16-bit samples")
        self.send({"realtimeInput": {"audio": {"data": base64.b64encode(pcm).decode("ascii"), "mimeType": INPUT_MIME}}})
        return True

    def _elapsed_ms(self):
        return 0 if self._started_at is None else max(0, round((time.monotonic() - self._started_at) * 1000))

    def _update_usage_seconds(self):
        if self._started_at is None:
            return
        end = self._closed_at if self._closed_at is not None else time.monotonic()
        seconds = math.ceil(max(0.0, end - self._started_at))
        if self.usage_seconds is None or seconds > self.usage_seconds:
            self.usage_seconds = seconds

    def _transcript(self, kind, text, after_gate):
        now = self._elapsed_ms()
        with self._transcript_lock:
            item = VoiceEvent(kind, text=text, start_ms=now, end_ms=now, received_after_gate=after_gate)
            self.transcript_count += 1
            item.arrival_sequence = self.transcript_count
            if after_gate:
                self.transcript_after_gate_count += 1
            self.transcripts.append(item)
        if self.transcript_archive is not None:
            self.transcript_archive.append(self, item)
        if kind == "caller_text" and not after_gate and self.reception_fragment:
            self.reception_fragment(item.arrival_sequence, item.text)
        if self.transcript_observer and not after_gate:
            self.transcript_observer(item)
        return item

    def _record_tokens(self, usage):
        if not isinstance(usage, dict):
            raise ValueError("Gemini usage must be a JSON object")
        # Numbers only; no modality detail or other payload is retained.
        report = {k: usage[k] for k in TOKEN_FIELDS if type(usage.get(k)) is int and usage[k] >= 0}
        if report:
            self.token_usage.append(report)

    def _paced_audio(self):
        """Release buffered output no further ahead of playback than the lead."""
        with self._transcript_lock:
            if not self._pending_audio:
                return None
            if not self.audio_enabled:
                self.playback_cleared_bytes += len(self._pending_audio)
                self._pending_audio.clear()
                return None
            now = self._clock()
            self._play_until = max(self._play_until, now)
            room = PLAYBACK_LEAD_SECONDS - (self._play_until - now)
            size = min(len(self._pending_audio), PLAYBACK_CHUNK_BYTES,
                       int(room * PLAYBACK_BYTES_PER_SECOND) // 2 * 2)
            if size <= 0:
                return None
            audio = bytes(self._pending_audio[:size])
            del self._pending_audio[:size]
            self._play_until += size / PLAYBACK_BYTES_PER_SECOND
        return VoiceEvent("audio", audio=audio)

    def _audio_wait(self, timeout):
        """Shorten the network wait so buffered audio is released on time."""
        with self._transcript_lock:
            if not self._pending_audio:
                return timeout
            due = self._play_until - PLAYBACK_LEAD_SECONDS - self._clock()
        return max(0.005, min(timeout, due, 0.05))

    def _clear_playback(self):
        with self._transcript_lock:
            self.playback_cleared_bytes += len(self._pending_audio)
            self._pending_audio.clear()

    def stop_audio(self, *, resolve_pending=True):
        super().stop_audio(resolve_pending=resolve_pending)
        self._clear_playback()

    def _receive(self, timeout=2):
        audio = self._paced_audio()
        if audio is not None:
            return audio
        if self._events:
            return self._events.popleft()
        self._update_usage_seconds()
        try:
            raw = self.transport.recv(timeout=self._audio_wait(timeout))
        except TimeoutError:
            audio = self._paced_audio()
            if audio is not None:
                return audio
            raise voice_ai._ReceivePollTimeout("Live receive poll timed out") from None
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw).decode("utf-8")
        message = json.loads(raw)
        if not isinstance(message, dict):
            raise ValueError("Live event must be a JSON object")
        with self._transcript_lock:
            after_gate = self._audio_gated
        events = []
        if "setupComplete" in message:
            if self.state != "starting":
                raise live_receive_error('unexpected_session_started', 'unexpected setupComplete')
            with self._transcript_lock:
                self.session_id = "gemini-" + uuid.uuid4().hex
                self.state = "active"
                self.audio_enabled = not self._audio_gated
                self._started_at = time.monotonic()
                greet = self.live_greeting and self.audio_enabled
            if greet:
                # A client turn asks for the greeting; it is not playback evidence.
                self.send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": APP_NOTE + LIVE_GREETING}]}],
                                             "turnComplete": True}})
            with self._observation_lock:
                self._observation_started = True
            self.startup_diagnostic.mark("session_started")
            events.append(VoiceEvent("started"))
        content = message.get("serverContent")
        if content is not None:
            if not isinstance(content, dict):
                raise ValueError("Gemini serverContent must be a JSON object")
            if self.state == "starting":
                raise live_receive_error('audio_before_started', 'content before setupComplete')
            turn = content.get("modelTurn") or {}
            for part in turn.get("parts", []) if isinstance(turn, dict) else ():
                inline = part.get("inlineData") if isinstance(part, dict) else None
                if not isinstance(inline, dict) or not str(inline.get("mimeType", "")).startswith("audio/pcm"):
                    continue
                pcm = base64.b64decode(inline.get("data", ""), validate=True)
                with self._transcript_lock:
                    if self.audio_enabled:
                        # Released at playback pace by _paced_audio().
                        self._pending_audio.extend(self._downsample.feed(pcm))
            for key, kind in (("inputTranscription", "caller_text"), ("outputTranscription", "assistant_text")):
                part = content.get(key)
                if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"]:
                    events.append(self._transcript(kind, part["text"], after_gate))
            if content.get("interrupted"):
                # The caller spoke over the reply: never play its stale rest.
                self._clear_playback()
            if content.get("interrupted") or content.get("turnComplete") or content.get("generationComplete"):
                events.append(VoiceEvent("control"))
        if "toolCall" in message:
            calls = [c for c in ((message["toolCall"] or {}).get("functionCalls") or []) if isinstance(c, dict)]
            if self.delegation_mode != "responses":
                # No reception tool was declared: answer so the model never waits.
                self.delegation_diagnostics.append("unsupported Gemini function call")
                self.send({"toolResponse": {"functionResponses": [
                    {"id": c.get("id"), "name": c.get("name"), "response": {"error": "not available"}} for c in calls]}})
            else:
                self._tool_call(calls, after_gate)
            events.append(VoiceEvent("control"))
        if "toolCallCancellation" in message:
            self._cancel_calls((message["toolCallCancellation"] or {}).get("ids") or [])
            events.append(VoiceEvent("control"))
        if message.get("goAway") is not None:
            self.go_away = True
            events.append(VoiceEvent("control"))
        if message.get("usageMetadata") is not None:
            self._record_tokens(message["usageMetadata"])
            self._update_usage_seconds()
            events.append(VoiceEvent("usage"))
        if self.state == "starting" and not events:
            raise live_receive_error('unexpected_startup_event', 'unexpected startup event')
        if not events:
            events.append(VoiceEvent("control"))
        self._events.extend(events[1:])
        return events[0]

    def _tool_call(self, calls, after_gate):
        """Feed Gemini calls to the inherited reception handling as one response."""
        if self.state not in {"active", "closing"}:
            raise live_receive_error('delegation_before_started', 'function call before setupComplete')
        with self._pending_lock:
            if DELEGATION not in self.delegations:
                self._observe("delegation_created")
                self.delegations[DELEGATION] = {"response": None, "calls": 0, "quarantined": False, "pending": set(),
                                                "completed": False, "receipts": 0, "receipt_classes": set()}
            response = "gemini-" + uuid.uuid4().hex
            envelopes = [{"type": "response.created", "response": {"id": response}}]
            for call in calls:
                call_id, name, args = call.get("id"), call.get("name"), call.get("args", {})
                if isinstance(args, dict):
                    # Struct numbers may arrive as 1.0; the tool contract is integers.
                    args = {k: int(v) if k in ("revision", "context_version") and isinstance(v, float)
                            and v.is_integer() else v for k, v in args.items()}
                if isinstance(call_id, str) and isinstance(name, str):
                    self._call_names[call_id] = name
                envelopes.append({"type": "response.output_item.done", "item": {
                    "type": "function_call", "call_id": call_id, "name": name,
                    "arguments": json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else None}})
            envelopes.append({"type": "response.completed", "response": {"id": response}})
            for nested in envelopes:
                self._response_event({"delegation_id": DELEGATION, "event": nested}, after_gate)

    def _cancel_calls(self, ids):
        """The model no longer waits for these calls; never send their results."""
        with self._pending_lock:
            state = self.delegations.get(DELEGATION)
            for call_id in ids:
                if self._pending_reception.pop(call_id, None) is not None:
                    self.delegation_diagnostics.append("pending function call cancelled")
                    if state is not None:
                        state["pending"].discard(call_id)
            if state is not None:
                self._continue_response(state)

    def close(self, timeout=2):
        with self._close_lock:
            self.stop_audio()
            if self.finalized:
                self.transport.close()
                return True
            if self.state in {"closing", "finalization-unconfirmed"}:
                return False
            if self.state in {"new", "starting"}:
                self.transport.close()
                self.state = "finalization-unconfirmed"
                return False
            self.state = "closing"
            self._closed_at = time.monotonic()
            self._update_usage_seconds()
            try:
                self.transport.close()
            finally:
                # No provider close acknowledgement exists. The locally
                # measured seconds above are final for this connection.
                self.finalized = True
                self.state = "closed"
                self.audio_enabled = False
            return True