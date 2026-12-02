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
Structured reception (function calls) is not connected in this module yet.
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
                      LIVE_CONVERSATION_INSTRUCTIONS, PC_CONVERSATION_INSTRUCTIONS, PC_RECEPTION_INSTRUCTIONS,
                      LIVE_RECEPTION_INSTRUCTIONS, RECEPTION_INSTRUCTIONS, LIVE_GREETING)

GEMINI_LIVE_URL = ("wss://generativelanguage.googleapis.com/ws/"
                   "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
DEFAULT_MODEL = "gemini-3.8-live"
DEFAULT_VOICE = "Kore"
INPUT_MIME = "audio/pcm;rate=8000"
TOKEN_FIELDS = ("promptTokenCount", "responseTokenCount", "totalTokenCount",
                "cachedContentTokenCount", "toolUsePromptTokenCount", "thoughtsTokenCount")
_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")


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
        self.transport.send(json.dumps(event, ensure_ascii=False))

    def start(self, *, model=DEFAULT_MODEL, voice=DEFAULT_VOICE, backend_model=None, live_greeting=False,
              private_proxy_enabled=False):
        # Gemini defaults; the inherited wrapper would pass OpenAI's.
        return super().start(model=model, voice=voice, backend_model=backend_model, live_greeting=live_greeting,
                             private_proxy_enabled=private_proxy_enabled)

    def _start(self, *, model=DEFAULT_MODEL, voice=DEFAULT_VOICE, backend_model=None, live_greeting=False,
               private_proxy_enabled=False):
        if self.state != "new":
            raise RuntimeError("session already started")
        if backend_model is not None or private_proxy_enabled is not False:
            raise ValueError("Gemini Live has no Responses delegation or private proxy")
        if type(live_greeting) is not bool:
            raise ValueError("explicit greeting mode required")
        if not isinstance(model, str) or not _NAME.fullmatch(model) or not isinstance(voice, str) or not _NAME.fullmatch(voice):
            raise ValueError("invalid Gemini model or voice")
        if self.managed_response_stop is not None:
            raise ValueError("managed observation stop requires captured private Responses")
        self.private_proxy_enabled = False
        self._managed_response_stop = None
        self.private_response_model = None
        self._private_response_create = self._private_reflection_connect = None
        self.live_greeting = live_greeting
        self.delegation_mode = "client"
        pc_fixed = getattr(self, "pc_fixed_reception", False) is True
        reception = (PC_RECEPTION_INSTRUCTIONS.split("。", 1)[1] if live_greeting else PC_RECEPTION_INSTRUCTIONS) if pc_fixed else (
            LIVE_RECEPTION_INSTRUCTIONS if live_greeting else RECEPTION_INSTRUCTIONS)
        instructions = ("日本語で短く電話受付をする。" +
                        (PC_CONVERSATION_INSTRUCTIONS if pc_fixed else LIVE_CONVERSATION_INSTRUCTIONS) + reception)
        setup = {
            "model": "models/" + model,
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}},
            "systemInstruction": {"parts": [{"text": instructions}]},
            "inputAudioTranscription": {"languageCodes": ["ja-JP"]},
            "outputAudioTranscription": {},
        }
        self.send({"setup": setup})
        self.startup_diagnostic.mark("session_start_sent")
        self.state = "starting"

    def append_instructions(self, content, event_id):
        """Send context as a client turn. The local ack is not a provider ack."""
        if self.state != "active" or not isinstance(content, str) or not content.strip() or not isinstance(event_id, str) or not event_id:
            raise ValueError("active session, instruction and event_id required")
        self.send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": content}]}], "turnComplete": True}})
        self._events.append(VoiceEvent("instructions_ack", client_event_id=event_id))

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

    def _receive(self, timeout=2):
        if self._events:
            return self._events.popleft()
        self._update_usage_seconds()
        try:
            raw = self.transport.recv(timeout=timeout)
        except TimeoutError:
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
                self.send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": LIVE_GREETING}]}],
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
                    enabled = self.audio_enabled
                audio = self._downsample.feed(pcm) if enabled else b""
                events.append(VoiceEvent("audio", audio=audio))
            for key, kind in (("inputTranscription", "caller_text"), ("outputTranscription", "assistant_text")):
                part = content.get(key)
                if isinstance(part, dict) and isinstance(part.get("text"), str) and part["text"]:
                    events.append(self._transcript(kind, part["text"], after_gate))
            if content.get("interrupted") or content.get("turnComplete") or content.get("generationComplete"):
                events.append(VoiceEvent("control"))
        if "toolCall" in message:
            # Structured reception is not connected yet: answer every call so
            # the model is not left waiting, and keep only a fixed diagnostic.
            calls = (message["toolCall"] or {}).get("functionCalls") or []
            self.delegation_diagnostics.append("unsupported Gemini function call")
            self.send({"toolResponse": {"functionResponses": [
                {"id": c.get("id"), "name": c.get("name"), "response": {"error": "not available"}}
                for c in calls if isinstance(c, dict)]}})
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