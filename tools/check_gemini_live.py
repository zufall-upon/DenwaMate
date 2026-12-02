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

from gemini_live import DEFAULT_MODEL, DEFAULT_VOICE, Downsampler, GeminiLiveAdapter
from voice_ai import LIVE_GREETING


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
        for kwargs in ({"backend_model": "x"}, {"private_proxy_enabled": True}, {"model": "bad model"},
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
            seen["instructions"] = recv_json(ws)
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
            self.assertEqual(setup["inputAudioTranscription"], {"languageCodes": ["ja-JP"]})
            self.assertIn("outputAudioTranscription", setup)
            self.assertNotIn("tools", setup)

            self.assertTrue(ai.append_audio(audio_in))
            events = [ai.receive(5) for _ in range(5)]
            sent = server.seen["audio"]["realtimeInput"]["audio"]
            self.assertEqual(sent["mimeType"], "audio/pcm;rate=8000")
            self.assertEqual(base64.b64decode(sent["data"]), audio_in)
            self.assertEqual([e.kind for e in events], ["audio", "audio", "caller_text", "assistant_text", "usage"])
            self.assertEqual(events[0].audio + events[1].audio, pcm(300, 600, -900))
            self.assertEqual([e.text for e in events[2:4]], ["山田です", "承知しました"])
            self.assertEqual([e.arrival_sequence for e in events[2:4]], [1, 2])
            self.assertEqual(ai.transcript_count, 2)
            self.assertEqual([e.kind for e in ai.transcripts], ["caller_text", "assistant_text"])
            self.assertEqual(fragments, [(1, "山田です")])
            self.assertEqual(len(observed), 2)
            self.assertEqual(ai.token_usage, [{"promptTokenCount": 10, "responseTokenCount": 20, "totalTokenCount": 30}])

            self.assertEqual(ai.receive(5).kind, "control")  # Unsupported tool call answered.
            response = server.wait("tool")["toolResponse"]["functionResponses"]
            self.assertEqual([(r["id"], r["response"]) for r in response], [("call-1", {"error": "not available"})])

            ai.append_instructions("確認してください", "event-1")
            ack = ai.receive(5)
            self.assertEqual((ack.kind, ack.client_event_id), ("instructions_ack", "event-1"))
            turn = server.wait("instructions")["clientContent"]
            self.assertEqual(turn["turns"][0]["parts"][0]["text"], "確認してください")
            self.assertTrue(turn["turnComplete"])

            ai.stop_audio()
            self.assertFalse(ai.append_audio(audio_in))
            muted = ai.receive(5)
            self.assertEqual((muted.kind, muted.audio), ("audio", b""))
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
        self.assertEqual(turn["turns"][0]["parts"][0]["text"], LIVE_GREETING)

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