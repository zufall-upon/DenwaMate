"""Desk checks for gemini_live.py against a loopback fake Gemini Live server.

No network, key or billing. This proves only the local wire handling.
"""
import base64
import json
import struct
import threading
import time
import unittest

from websockets.sync.server import serve

from gemini_live import (APP_NOTE, DEFAULT_MODEL, DEFAULT_VOICE, GEMINI_STYLE, PLAYBACK_BYTES_PER_SECOND,
                         PLAYBACK_LEAD_SECONDS, Downsampler, GeminiLiveAdapter, function_declaration)
import voice_ai
from voice_ai import LIVE_GREETING, RECEPTION_TOOL, reception_tool_for


def pcm(*samples):
    return struct.pack("<%dh" % len(samples), *samples)


def b64(data):
    return base64.b64encode(data).decode("ascii")


class FakeServer:
    def __init__(self, script):
        self.seen, self.error = {}, None
        def handler(ws):
            try:
                script(ws, self.seen)
            except Exception as error:  # Reported by the test, not swallowed.
                self.error = error
        self.server = serve(handler, "127.0.0.1", 0, compression=None)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = "ws://127.0.0.1:%d/live" % self.server.socket.getsockname()[1]

    def wait(self, key, timeout=5):
        """The handler records on its own thread; wait for that record."""
        until = time.monotonic() + timeout
        while key not in self.seen and time.monotonic() < until:
            time.sleep(0.01)
        return self.seen[key]

    def stop(self):
        self.server.shutdown()
        self.thread.join(3)


def recv_json(ws):
    return json.loads(ws.recv(timeout=5))


class DummyTransport:
    def __init__(self): self.sent = []
    def send(self, message): self.sent.append(message)
    def recv(self, timeout): raise TimeoutError()
    def close(self): pass


class GeminiLiveTest(unittest.TestCase):
    def test_downsampler_averages_groups_and_carries_partial_samples(self):
        d = Downsampler()
        self.assertEqual(d.feed(pcm(300, 300, 300, 600)), pcm(300))
        self.assertEqual(d.feed(pcm(600, 600, -900, -900, -900)), pcm(600, -900))
        self.assertEqual(d.feed(b"\x01"), b"")  # Half a sample stays carried.

    def test_start_validation(self):
        for kwargs in ({"backend_model": "other-model"}, {"private_proxy_enabled": True}, {"model": "bad model"},
                       {"voice": "a/b"}, {"live_greeting": 1}):
            with self.subTest(kwargs=kwargs):
                ai = GeminiLiveAdapter(DummyTransport())
                with self.assertRaises(ValueError):
                    ai.start(**kwargs)
                self.assertEqual(ai.transport.sent, [])

    def test_sideband_is_not_available(self):
        with self.assertRaises(PermissionError):
            GeminiLiveAdapter.connect_authorized_sideband("id", api_key="k", allow_network=True)
        with self.assertRaises(PermissionError):
            GeminiLiveAdapter.connect_authorized(api_key="k")

    def test_session_round_trip(self):
        audio_in = pcm(*range(160))
        def script(ws, seen):
            seen["setup"] = recv_json(ws)
            ws.send(json.dumps({"setupComplete": {}}))
            seen["audio"] = recv_json(ws)
            content = {"serverContent": {
                "modelTurn": {"parts": [
                    {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": b64(pcm(300, 300, 300, 600))}},
                    {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": b64(pcm(600, 600, -900, -900, -900))}}]},
                "inputTranscription": {"text": "山田です"},
                "outputTranscription": {"text": "承知しました"}},
                "usageMetadata": {"promptTokenCount": 10, "responseTokenCount": 20, "totalTokenCount": 30,
                                  "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 10}]}}
            ws.send(json.dumps(content, ensure_ascii=False).encode("utf-8"))  # Binary JSON frame.
            ws.send(json.dumps({"toolCall": {"functionCalls": [{"id": "call-1", "name": "record_reception_update", "args": {}}]}}))
            seen["tool"] = recv_json(ws)
            ws.send(json.dumps({"serverContent": {"modelTurn": {"parts": [
                {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": b64(pcm(1, 2, 3))}}]}}}))
            ws.send(json.dumps({"goAway": {"timeLeft": "10s"}}))
            try:
                ws.recv(timeout=5)
            except Exception:
                pass

        server = FakeServer(script)
        try:
            ai = GeminiLiveAdapter.connect_local(server.url)
            observed, fragments = [], []
            ai.transcript_observer = observed.append
            ai.reception_fragment = lambda seq, text: fragments.append((seq, text))
            ai.start()
            self.assertEqual(ai.receive(5).kind, "started")
            self.assertEqual(ai.state, "active")
            setup = server.seen["setup"]["setup"]
            self.assertEqual(setup["model"], "models/" + DEFAULT_MODEL)
            self.assertEqual(setup["generationConfig"]["responseModalities"], ["AUDIO"])
            self.assertEqual(setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"], DEFAULT_VOICE)
            self.assertTrue(setup["systemInstruction"]["parts"][0]["text"].startswith("日本語で短く電話受付をする。"))
            self.assertTrue(setup["systemInstruction"]["parts"][0]["text"].endswith(GEMINI_STYLE))
            # The style note is Gemini-only; the shared OpenAI rules are unchanged.
            for shared in (voice_ai.RECEPTION_INSTRUCTIONS, voice_ai.PC_RECEPTION_INSTRUCTIONS,
                           voice_ai.LIVE_CONVERSATION_INSTRUCTIONS, voice_ai.PC_CONVERSATION_INSTRUCTIONS):
                self.assertNotIn("会話の姿勢", shared)
            self.assertEqual(setup["inputAudioTranscription"], {"languageCodes": ["ja-JP"]})
            self.assertIn("outputAudioTranscription", setup)
            self.assertNotIn("tools", setup)

            self.assertTrue(ai.append_audio(audio_in))
            events = [ai.receive(5) for _ in range(4)]
            sent = server.seen["audio"]["realtimeInput"]["audio"]
            self.assertEqual(sent["mimeType"], "audio/pcm;rate=8000")
            self.assertEqual(base64.b64decode(sent["data"]), audio_in)
            # Audio is released at playback pace, so it may follow the texts.
            self.assertEqual(sorted(e.kind for e in events), ["assistant_text", "audio", "caller_text", "usage"])
            self.assertEqual(b"".join(e.audio for e in events if e.kind == "audio"), pcm(300, 600, -900))
            texts = [e for e in events if e.kind in ("caller_text", "assistant_text")]
            self.assertEqual([e.text for e in texts], ["山田です", "承知しました"])
            self.assertEqual([e.arrival_sequence for e in texts], [1, 2])
            self.assertEqual(ai.transcript_count, 2)
            self.assertEqual([e.kind for e in ai.transcripts], ["caller_text", "assistant_text"])
            self.assertEqual(fragments, [(1, "山田です")])
            self.assertEqual(len(observed), 2)
            self.assertEqual(ai.token_usage, [{"promptTokenCount": 10, "responseTokenCount": 20, "totalTokenCount": 30}])

            self.assertEqual(ai.receive(5).kind, "control")  # Unsupported tool call answered.
            response = server.wait("tool")["toolResponse"]["functionResponses"]
            self.assertEqual([(r["id"], r["response"]) for r in response], [("call-1", {"error": "not available"})])

            # An instruction note is acknowledged locally and never becomes a
            # Gemini client turn (which would interrupt and restart the reply).
            ai.append_instructions("確認してください", "event-1")
            ack = ai.receive(5)
            self.assertEqual((ack.kind, ack.client_event_id), ("instructions_ack", "event-1"))
            self.assertIn("instruction note kept local for Gemini", ai.delegation_diagnostics)

            ai.stop_audio()
            self.assertFalse(ai.append_audio(audio_in))
            self.assertEqual(ai.receive(5).kind, "control")  # Muted audio is never buffered or released.
            self.assertEqual(ai.receive(5).kind, "control")
            self.assertTrue(ai.go_away)

            self.assertTrue(ai.close())
            self.assertTrue(ai.finalized)
            self.assertEqual(ai.state, "closed")
            self.assertIsInstance(ai.usage_seconds, int)
            self.assertGreaterEqual(ai.usage_seconds, 1)
            self.assertTrue(ai.close())  # Idempotent after finalization.
        finally:
            server.stop()
        self.assertIsNone(server.error)

    def test_audio_is_paced_and_interruption_drops_the_rest(self):
        three_seconds = pcm(*([1000] * 72000))  # 24 kHz input; 3 s after 8 kHz reduction.
        def script(ws, seen):
            recv_json(ws)
            ws.send(json.dumps({"setupComplete": {}}))
            ws.send(json.dumps({"serverContent": {"modelTurn": {"parts": [
                {"inlineData": {"mimeType": "audio/pcm;rate=24000", "data": b64(three_seconds)}}]}}}))
            seen["go"] = recv_json(ws)  # Wait for the test before interrupting.
            ws.send(json.dumps({"serverContent": {"interrupted": True}}))
            try:
                ws.recv(timeout=5)
            except Exception:
                pass
        server = FakeServer(script)
        now = [100.0]
        try:
            ai = GeminiLiveAdapter.connect_local(server.url)
            ai._clock = lambda: now[0]
            ai.start()
            self.assertEqual(ai.receive(5).kind, "started")
            def drain():
                released = 0
                for _ in range(20):
                    try:
                        event = ai.receive(0.05)
                    except TimeoutError:
                        break
                    if event.kind == "audio":
                        released += len(event.audio)
                return released
            first = drain()
            self.assertLessEqual(first, PLAYBACK_LEAD_SECONDS * PLAYBACK_BYTES_PER_SECOND)
            self.assertGreater(first, 0)
            now[0] += 1.0  # One second of playback has passed.
            second = drain()
            self.assertGreater(second, 0)
            self.assertLessEqual(first + second, (1.0 + PLAYBACK_LEAD_SECONDS) * PLAYBACK_BYTES_PER_SECOND)
            ai.send({"realtimeInput": {"text": "go"}})
            server.wait("go")
            third = drain()  # The interruption arrives; the unreleased rest is dropped.
            now[0] += 10.0
            self.assertEqual(drain(), 0)
            self.assertEqual(first + second + third + ai.playback_cleared_bytes, 48000)
            self.assertGreater(ai.playback_cleared_bytes, 0)
            self.assertTrue(ai.close())
        finally:
            server.stop()
        self.assertIsNone(server.error)

    def test_greeting_is_requested_after_setup(self):
        def script(ws, seen):
            recv_json(ws)
            ws.send(json.dumps({"setupComplete": {}}))
            seen["greeting"] = recv_json(ws)
            try:
                ws.recv(timeout=5)
            except Exception:
                pass
        server = FakeServer(script)
        try:
            ai = GeminiLiveAdapter.connect_local(server.url)
            ai.start(live_greeting=True)
            self.assertEqual(ai.receive(5).kind, "started")
            self.assertTrue(ai.close())
        finally:
            server.stop()
        self.assertIsNone(server.error)
        turn = server.wait("greeting")["clientContent"]
        self.assertEqual(turn["turns"][0]["parts"][0]["text"], APP_NOTE + LIVE_GREETING)

    def test_function_declaration_converts_strict_schema(self):
        for pc_fixed in (False, True):
            tool = reception_tool_for(pc_fixed)
            decl = function_declaration(tool)
            params = decl["parameters"]
            self.assertEqual(decl["name"], "record_reception_update")
            self.assertNotIn("additionalProperties", params)
            self.assertNotIn("strict", decl)
            self.assertEqual(params["properties"]["context_version"]["type"], "integer")
            self.assertTrue(params["properties"]["context_version"]["nullable"])
            self.assertEqual(params["required"], tool["parameters"]["required"])
            self.assertEqual("finish" in params["properties"]["operation"]["enum"], pc_fixed)
        self.assertIn("additionalProperties", RECEPTION_TOOL["parameters"])  # Source left unchanged.

    def test_structured_reception_round_trip(self):
        good = {"field": "name", "operation": "set", "value": "山田", "revision": 0.0,
                "evidence": "山田です", "question": "", "context_version": None}
        def script(ws, seen):
            seen["setup"] = recv_json(ws)
            ws.send(json.dumps({"setupComplete": {}}))
            ws.send(json.dumps({"toolCall": {"functionCalls": [
                {"id": "c1", "name": "record_reception_update", "args": good},
                {"id": "c2", "name": "record_reception_update", "args": {"field": "name"}}]}}, ensure_ascii=False))
            seen["r1"], seen["r2"] = recv_json(ws), recv_json(ws)
            ws.send(json.dumps({"toolCall": {"functionCalls": [
                {"id": "c3", "name": "record_reception_update", "args": {**good, "operation": "confirm", "value": ""}}]}},
                ensure_ascii=False))
            seen["r3"] = recv_json(ws)
            ws.send(json.dumps({"toolCall": {"functionCalls": [
                {"id": "c4", "name": "record_reception_update", "args": {**good, "field": "purpose", "value": "見積"}}]}},
                ensure_ascii=False))
            ws.send(json.dumps({"toolCallCancellation": {"ids": ["c4"]}}))
            seen["commentary"] = recv_json(ws)
            try:
                seen["late"] = recv_json(ws)
            except Exception:
                pass

        server = FakeServer(script)
        proposals, completed = [], []
        replies = {"c1": [{"status": "applied", "result": "applied:1", "revision": 1}],
                   "c3": [{"status": "pending", "reason": "caller reply still settling"},
                          {"status": "applied", "result": "applied:2", "revision": 2, "reception_complete": True}],
                   "c4": [{"status": "pending", "reason": "caller reply still settling"}] * 50}
        def propose(delegation, call_id, args):
            proposals.append((delegation, call_id, dict(args)))
            queue = replies[call_id]
            return queue.pop(0) if len(queue) > 1 else queue[0]
        try:
            ai = GeminiLiveAdapter.connect_local(server.url)
            ai.reception_proposal = propose
            ai.reception_complete_hook = lambda: completed.append(True)
            ai.start(backend_model=DEFAULT_MODEL)
            self.assertEqual(ai.delegation_mode, "responses")
            setup = server.wait("setup")["setup"]
            self.assertEqual(setup["tools"][0]["functionDeclarations"][0]["name"], "record_reception_update")
            self.assertIn("record_reception_updateを使う", setup["systemInstruction"]["parts"][0]["text"])
            self.assertEqual(ai.receive(5).kind, "started")

            self.assertEqual(ai.receive(5).kind, "control")
            r1 = server.wait("r1")["toolResponse"]["functionResponses"][0]
            r2 = server.wait("r2")["toolResponse"]["functionResponses"][0]
            self.assertEqual((r1["id"], r1["name"], r1["response"]["status"]), ("c1", "record_reception_update", "applied"))
            self.assertEqual((r2["id"], r2["response"]), ("c2", {"status": "rejected", "reason": "invalid arguments"}))
            args = proposals[0][2]
            self.assertEqual((proposals[0][0], proposals[0][1]), ("gemini-tools", "c1"))
            self.assertIs(type(args["revision"]), int)  # 0.0 normalized to the integer contract.
            self.assertTrue(args["_semantic"])
            self.assertEqual(len(proposals), 1)  # Invalid c2 never reached the reception.

            self.assertEqual(ai.receive(5).kind, "control")  # c3 pending: no result yet.
            self.assertNotIn("r3", server.seen)
            self.assertEqual(ai.receive(5).kind, "control")  # c4 then cancelled.
            ai.receive(5)
            r3 = server.wait("r3")["toolResponse"]["functionResponses"][0]
            self.assertEqual((r3["id"], r3["response"]["status"]), ("c3", "applied"))
            self.assertEqual(completed, [True])
            self.assertNotIn("c4", ai._pending_reception)

            ai.send({"type": "session.commentary.append", "event_id": "x", "delegation_id": None, "content": "締めてください"})
            turn = server.wait("commentary")["clientContent"]
            self.assertEqual(turn["turns"][0]["parts"][0]["text"], APP_NOTE + "締めてください")
            ai.send({"type": "response.create"})  # Continuation is implicit in Gemini: nothing sent.
            self.assertTrue(ai.close())
        finally:
            server.stop()
        self.assertIsNone(server.error)
        self.assertNotIn("late", server.seen)  # No result for the cancelled c4.
        observation = ai.delegation_observation()
        self.assertEqual(observation["counts"]["proposal_applied"], 2)

    def test_content_before_setup_is_a_fault(self):
        def script(ws, seen):
            recv_json(ws)
            ws.send(json.dumps({"serverContent": {"turnComplete": True}}))
            try:
                ws.recv(timeout=5)
            except Exception:
                pass
        server = FakeServer(script)
        try:
            ai = GeminiLiveAdapter.connect_local(server.url)
            ai.start()
            with self.assertRaises(RuntimeError):
                ai.receive(5)
            self.assertFalse(ai.close())
            self.assertEqual(ai.state, "finalization-unconfirmed")
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()