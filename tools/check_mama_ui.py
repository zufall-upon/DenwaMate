#!/usr/bin/env python3
"""F13 normal-entry desk test / interactive fictional exercise. No provider or device."""
import argparse
import base64
from contextlib import ExitStack
import json
import os
from pathlib import Path
import queue
import select
import struct
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch
import uuid

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = Path.home() / "_temp" / ROOT.name / "desk"
if PRIVATE.is_relative_to(Path.home() / "_temp/DenwaMate"):
    PRIVATE = Path.home() / "_temp/DenwaMate-tests/desk"
os.environ["DENWAMATE_PRIVATE"] = str(PRIVATE)
os.environ.setdefault("DENWAMATE_RUNTIME", str(Path.home() / "_temp/DenwaMate/.sortie-env/runtime"))
sys.dont_write_bytecode = True

from check_foolproof_ui import fixture, open_pc_call_confirmation, save_capture_exclusive, wizard_step
import check_poc as lab
import poc_server as app
from live_transport import BoundedWebSocketTransport
from local_caller import LocalCaller
from windows_phone.normal_policy import NormalWorker
from voice_ai import PROXY_SPEECH_REQUEST, decode_ulaw, encode_ulaw

A = "今なら受けられる。架空の内緒の事情は言わないで"
B = "今日は受けない。明日の正午までにこちらから返事すると伝えて"
SPEECH = "今日はお受けできません。明日の正午までにこちらからお返事します。"
PARTIAL = "資料は来週の月曜に送ると伝えて"
PARTIAL_SPEECH = "資料は来週の月曜日にお送りします。"
OUTWARD = {A: "今ならお受けできます。", B: SPEECH, PARTIAL: PARTIAL_SPEECH}
WITHHELD = "今日は断って。架空の内緒の事情は伏せて"
SECRETS = (A, B, PARTIAL, WITHHELD, "内緒の事情")


def heard(sample):
    """A marker sample as it arrives after the session's PCMU round trip."""
    return struct.unpack("<h", decode_ulaw(encode_ulaw(struct.pack("<h", sample))))[0]


def markers_in(pcm, samples=(6000, 9000)):
    return {sample for sample in samples if struct.pack("<h", heard(sample)) * 40 in pcm}


def contains_private(text):
    return any(value in text or json.dumps(value, ensure_ascii=True)[1:-1] in text for value in SECRETS)


def synthetic_phone(control):
    """Only the final native pipe peer is replaced. No device APIs."""
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    def send(data):
        out.write(data)
        out.flush()
    send(b"H")
    assert inp.read(1) == b"P"
    send(b"T" + struct.pack("<d", time.monotonic()) + b"W")
    ready = select.select([inp, control], [], [])[0]
    if inp in ready or os.read(control, 1) != b"I":
        return 0
    send(b"I")
    if inp.read(1) != b"G":
        return 0
    send(b"R")
    due = time.monotonic()
    markers = set()
    ended = False
    while True:
        ready = select.select([inp, control], [], [], None if ended else max(0, due - time.monotonic()))[0]
        if control in ready:
            assert os.read(control, 1) == b"E" and not ended
            # Native v4 outcome (workers 0.0.4.0+; v3 has not been read since
            # v0.2.12): the remote call ended (seen 3).
            send(b"O" + struct.pack("<BBBB", 4, 3, 3, 0) + bytes(132))
            ended = True
        if inp in ready:
            cmd = inp.read(1)
            if cmd in (b"S", b""):
                # After S the owner says whether the reception failed. This
                # fictional call never fails, so a hang-up request is an error.
                if cmd == b"S" and select.select([inp], [], [], 2)[0]:
                    assert inp.read(1) in (b"N", b"E", b""), "unexpected phone hang-up request"
                print(sorted(markers), file=sys.stderr)
                return 20
            assert cmd == b"A"
            frame = inp.read(328)
            assert len(frame) == 328
            markers.update(markers_in(frame[8:]))
        if not ended and time.monotonic() >= due:
            send(b"A" + struct.pack("<d", time.monotonic() - .003) + bytes(320))
            due = time.monotonic() + .02


class PhoneFixture(NormalWorker):
    def __init__(self, control):
        super().__init__("fixture-only", ())
        self.control = control
        self.children = []

    def launch(self, seconds, call_seconds):
        child = subprocess.Popen([sys.executable, "-Bu", __file__, "--pipe-peer", str(self.control)],
                                 pass_fds=(self.control,), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, bufsize=0)
        self.children.append(child)
        return child


class Reflection:
    def __init__(self):
        self.events = queue.Queue()
        self.ms = 0

    def segment(self, text, sample, voiced_frames=3):
        def emit(event):
            self.events.put(json.dumps(event))
        emit(dict(type="session.output_transcript.delta", start_ms=self.ms, end_ms=self.ms + 20 * voiced_frames,
                  event_id=uuid.uuid4().hex, delta=text))
        for index in range(voiced_frames + 10):
            pcm = struct.pack("<h", sample if index < voiced_frames else 0) * 480
            emit(dict(type="session.output_audio.delta", start_ms=self.ms, end_ms=self.ms + 20,
                      delta=base64.b64encode(pcm).decode()))
            self.ms += 20

    def recv(self, timeout):
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None

    def close(self):
        pass


def exercise(phone, demo, check_limit):
    reflection = Reflection()
    waiting, release = threading.Event(), threading.Event()
    spoken, played, privacy_fault = [], set(), threading.Event()
    capture_dir = PRIVATE / "captures" / uuid.uuid4().hex
    capture_dir.mkdir(parents=True)
    print(f"{'phone' if phone else 'pc'} captures: {capture_dir}", flush=True)
    with ExitStack() as stack:
        stack.callback(release.set)
        wire = app.LoopbackLiveServer()
        stack.callback(wire.close)
        original_send = wire.engine.send
        closing = threading.Event()
        stack.callback(closing.set)
        clock = [0]
        def speak(text, sample, voiced):
            start = clock[0]
            clock[0] += 20 * (voiced + 10)
            wire.engine.emit(dict(type="session.output_transcript.delta", delta=text, start_ms=start,
                                  end_ms=start + 20 * voiced))
            def paced():
                for index in range(voiced + 10):
                    if closing.wait(0.02):
                        return
                    pcm = struct.pack("<h", sample) * 160 if index < voiced else bytes(320)
                    wire.engine.emit(dict(type="session.output_audio.delta",
                                          delta=base64.b64encode(encode_ulaw(pcm)).decode()))
            threading.Thread(target=paced, daemon=True).start()
        def live_send(message):
            event = json.loads(message)
            # Check every primary frame, including ordinary tool receipts.
            if contains_private(str(event)):
                privacy_fault.set()
            if event.get("type") == "session.commentary.append" and event.get("event_id", "").startswith("proxy_"):
                # Direct mode: the primary session itself speaks the reviewed words.
                content = event["content"]
                assert content.startswith(PROXY_SPEECH_REQUEST) and content.endswith("」")
                words = content[len(PROXY_SPEECH_REQUEST):-1]
                spoken.append(words)
                speak(words, 12000 if words == PARTIAL_SPEECH else 9000, 150 if words == PARTIAL_SPEECH else 3)
            return original_send(message)
        wire.engine.send = live_send

        connected = []
        def connect(**kw):
            assert kw['api_key'] == "synthetic-key"
            session_wire = wire
            if phone:
                assert server.setup.phone_session.connection_claimed
                # v0.2.18: every call of the standby has its own private budget.
                first_budget = getattr(connect, "first_budget", None)
                assert server.setup.private_budget is not None
                if connected:
                    assert server.setup.private_budget is not first_budget and server.setup.private_budget.count() == 0
                    session_wire = app.LoopbackLiveServer()
                    stack.callback(session_wire.close)
                else:
                    connect.first_budget = server.setup.private_budget
            adapter = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{session_wire.port}/v1/live/sessions")
            adapter.transport = BoundedWebSocketTransport(adapter.transport)
            connected.append(adapter)
            return adapter

        https_requests = []
        class FakeHTTPS:
            status = 200
            def __init__(self, host, timeout):
                assert host == "api.openai.com"
            def request(self, method, path, body, headers):
                assert method == "POST" and path == "/v1/responses"
                req = json.loads(body)
                payload = json.loads(req["input"][0]["content"])
                args = {"revision": payload["revision"]}
                name = req["tools"][0]["name"]
                https_requests.append(name)
                if name == "apply_private_proxy":
                    instruction = payload["instruction"]
                    if instruction == A:
                        waiting.set()
                        release.wait(8)
                    args.update(action="say" if instruction in OUTWARD else "clarify", speech=OUTWARD.get(instruction, ""))
                    if instruction == WITHHELD:
                        args.update(action="say", speech="架空の内緒の事情がありますので、お受けできません。")
                else:
                    assert name == "review_private_audio_segment"
                    current, = (d["instruction"] for d in payload["private_directives"] if d["current"])
                    args.update(candidate_id=payload["candidate_id"], text_version=payload["text_version"],
                                action="allow" if payload["candidate_text"] == OUTWARD.get(current) else "discard")
                self.reply = {"status": "completed", "id": uuid.uuid4().hex, "usage": {
                    "input_tokens": 20, "output_tokens": 4, "total_tokens": 24,
                    "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}},
                    "output": [{"type": "function_call", "name": name, "arguments": json.dumps(args)}]}
            def getresponse(self):
                return self
            def read(self, size):
                return json.dumps(self.reply).encode()
            def close(self):
                pass

        original_output = LocalCaller.external_next_output
        partial_frames = 0
        def record_frame(caller):
            nonlocal partial_frames
            frame = original_output(caller)
            if frame:
                played.update(markers_in(frame[1]))
                if struct.pack("<h", heard(12000)) * 40 in frame[1]:
                    partial_frames += 1
            return frame
        stack.enter_context(patch.object(LocalCaller, 'external_next_output', record_frame))
        stack.enter_context(patch.object(app.OpenAILiveAdapter, 'connect_authorized', side_effect=connect))
        sideband = stack.enter_context(patch.object(app.OpenAILiveAdapter, 'connect_authorized_sideband', return_value=reflection))
        stack.enter_context(patch('gemini_live.GeminiLiveAdapter.connect_authorized', side_effect=ValueError("fixture only")))
        stack.enter_context(patch('voice_ai.http', SimpleNamespace(client=SimpleNamespace(HTTPSConnection=FakeHTTPS))))
        stack.enter_context(patch('windows_phone.headset_switch.default', return_value=None))
        stack.enter_context(patch('external_audio.ExternalAudio._command', side_effect=ValueError("no desktop audio in fixture")))
        stack.enter_context(patch('sip_registration.RegistrationProfile.validate', side_effect=ValueError("no SIP registration in fixture")))
        control, signal = os.pipe()
        stack.callback(os.close, control)
        stack.callback(os.close, signal)
        _, server, driver = stack.enter_context(fixture(visible=demo, fake_microphone=True))
        worker = PhoneFixture(control)
        server.setup.phone_worker_factory = worker
        server.setup.key_store.save("synthetic-key")
        def wait(fn, msg, seconds=10):
            lab.wait_for(fn, seconds, msg)
        def enabled(id_):
            return driver.js(f"const e=document.getElementById('{id_}');return e.checkVisibility() && !e.disabled")
        def capture(name):
            save_capture_exclusive(capture_dir / (name + ".png"), base64.b64decode(driver.call("/screenshot")))
        def click(id_):
            wait(lambda: enabled(id_), "control unavailable: " + id_)
            driver.js(f"document.getElementById('{id_}').scrollIntoView({{block:'center'}});return true")
            driver.click("#" + id_)
        driver.call("/window/rect", {"width": 1280, "height": 1000})
        wait(lambda: "保存済み" in driver.text("#beginner-key"), "fixture key unavailable")
        if phone:
            if demo:
                print("Firefoxで「受付」の手順を進めて待受を始めてください（代弁は通話中にいつでも使えます）。架空の着信が1件入ります。", flush=True)
            else:
                # The setup wizard: one screen per decision, explicit phone consent.
                # v0.3.0: the fixed line is the main choice; this run uses the smartphone.
                wizard_step(driver, "1/6", "着信の相手を選ぶ")
                assert driver.js("return document.querySelector('#wizard-line-fixed').checked")
                click("wizard-line-smartphone")
                click("wizard-next")
                wizard_step(driver, "2/6", "電話に出るAIを選ぶ")
                click("wizard-next")
                wizard_step(driver, "3/6", "AIのキーを入れる")
                assert "保存済み" in driver.text("#wizard-key-state")
                click("wizard-next")
                wizard_step(driver, "4/6", "スマホの着信を受けられるか確認する")
                click("wizard-next")
                wizard_step(driver, "5/6", "同意と料金の確認")
                consent = driver.text("#wizard-step-consent")
                assert "電話専用の同意" in consent and "OpenAI（Live）へ送ります" in consent and "利用料がかかります" in consent
                # v0.2.18: the standby's consent covers what a proxy instruction sends and costs.
                assert "文字で代弁を頼んだときは" in consent and "代弁を頼んだときの送信と料金を含む" in consent
                assert driver.js("return !document.querySelector('#wizard-consent').checked && document.querySelector('#wizard-next').disabled")
                # Only the wizard's consent screen gives the phone consent: the settings
                # start button must stay unusable until the wizard starts the standby.
                assert driver.js("""return !document.querySelector('#phone-audio').checked &&
                    !document.querySelector('#phone-cost').checked && document.querySelector('#api-start').disabled""")
                assert server.setup.thread is None
                click("wizard-consent")
                click("wizard-next")
                wizard_step(driver, "6/6", "待受を始める")
                # Nothing to choose beforehand: the proxy is offered during every AI call.
                assert driver.js("return !document.querySelector('#wizard-advanced').open && !document.querySelector('#wizard-proxy')")
                assert "通話中にいつでも使えます" in driver.text("#wizard-summary-proxy")
                capture("choice")
                click("wizard-next")
            wait(lambda: server.setup.snapshot()["windows_phone_waiting"], "standby unavailable", 300 if demo else 10)
            assert server.setup.snapshot()["private_proxy_selected"]
            assert driver.js("return !document.getElementById('phone-proxy')")
            assert not connected and not server.setup.budget_ledger.snapshot()["attempt_observations"]
            os.write(signal, b"I")
            # Keep using the page where standby was started.
        elif demo:
            print("Firefoxで「このPCで会話する」→利用条件・費用を選び、会話を開始して模擬マイクを接続してください（代弁は会話中にいつでも使えます）。", flush=True)
        else:
            open_pc_call_confirmation(driver)
            assert driver.js("return !document.getElementById('beginner-proxy')")
            assert "OpenAI（Responses）へ送り" in driver.text("#beginner-proxy-note")
            click("beginner-terms")
            click("beginner-cost")
            capture("choice")
            click("beginner-confirm-start")
            click("beginner-mic")
        wait(lambda: enabled("private-proxy-input"), "private field unavailable: " + driver.text("#journey-next"),
             300 if demo else 25)
        if phone:
            assert driver.js("""return document.body.dataset.view === 'reception' &&
                document.querySelector('#phone-state-card').nextElementSibling === document.querySelector('#private-proxy') &&
                document.querySelectorAll('#private-proxy-input').length === 1""")
        console = server.setup.current
        binding = console.status()["binding"]
        caller_line = "架空の春野です。見積の相談です。折返し先は辞退します。"
        emit = wire.engine.emit
        emit(dict(type="session.input_transcript.delta", delta=caller_line, start_ms=100, end_ms=500))
        emit({"type": "session.delegation.created", "delegation": {"id": "fixture", "target": "responses"}})
        def response(event):
            emit({"type": "response.event", "delegation_id": "fixture", "event": event})
        response({"type": "response.created", "response": {"id": "fixture-response"}})
        for field, op, value, evidence in (("name","set","春野","春野"), ("purpose","set","見積の相談","見積の相談"),
                                           ("callback","refuse","","折返し先は辞退します")):
            args = dict(field=field, operation=op, value=value, revision=0, evidence=evidence, question="", context_version=None)
            response({"type":"response.output_item.done","item":{"type":"function_call","call_id":field,
                      "name":"record_reception_update","arguments":json.dumps(args)}})
        response({"type":"response.completed","response":{"id":"fixture-response","output":[]}})
        wait(lambda: "春野" in driver.text("#field-name") and "辞退" in driver.text("#field-callback"), "fixture intake unavailable")
        if demo:
            print(f"架空例A: {A}\n架空例B: {B}\nこのFirefoxで操作できます。端末でEnterを押すと閉じます。", flush=True)
            input()
            return
        driver.click("#private-proxy details > summary")
        driver.fill("#private-proxy-input", A)
        click("private-proxy-stage")
        wait(lambda: "未送信" in driver.text("#private-proxy-status"), "stage missing")
        capture("held")
        # The first send from this browser shows the charge once; the next press sends.
        assert "OpenAI（Responses）へ送られ、別に料金がかかります" in driver.text("#private-proxy-cost")
        click("private-proxy-send")
        wait(lambda: driver.text("#private-proxy-send") == "料金に同意して送る" and
             "初回だけ確認します" in driver.text("#private-proxy-cost"), "first-send charge confirmation missing")
        assert not waiting.is_set() and server.setup.private_budget.count() == 0
        capture("cost")
        click("private-proxy-send")
        assert waiting.wait(3)
        click("private-proxy-cancel")
        wait(lambda: "取消しました" in driver.text("#private-proxy-status"), "cancel missing")
        capture("cancel")
        driver.fill("#private-proxy-input", B)
        click("private-proxy-send")
        release.set()
        try:
            wait(lambda: 9000 in played and console.status()["private_proxy"]["state"] == "requested", "B media missing")
        except AssertionError:
            raise AssertionError(f"B media missing: played={sorted(played)} spoken={len(spoken)} "
                                 f"proxy={console.status()['private_proxy']}") from None
        wait(lambda: SPEECH in driver.text("#conversation-list"), "B transcript missing")
        assert spoken == [SPEECH] and played == {9000} and console.status()["binding"] == binding
        assert server.setup.private_budget.count() == 3  # A, B, proposed words; no audio review.
        assert sideband.call_count == 0 and console.status()["private_proxy"]["direct"]
        capture("sent")
        if phone:
            # Switching views must keep the same unsent draft, not send it.
            driver.fill("#private-proxy-input", A)
            for nav in ("nav-settings", "nav-reception"):
                click(nav)
                assert enabled("private-proxy-input") == (nav == "nav-reception")
                assert driver.js("return document.querySelector('#private-proxy-input').value") == A
            driver.fill("#private-proxy-input", "")
            assert len(https_requests) == 3
        if check_limit:
            budget = server.setup.private_budget
            peer = console.call["ai"]
            for text in (B, A):
                previous = console.status()["private_proxy"]["revision"]
                driver.fill("#private-proxy-input", text)
                click("private-proxy-send")
                def rejected():
                    state = console.status()["private_proxy"]
                    return (state["revision"] == previous + 1 and state["state"] == "failed" and
                            state["held"] and not state["media_sent"])
                wait(rejected, "additional instruction was not held")
                wait(lambda: "発話は要求できません" in driver.text("#private-proxy-status"), "incorrect send status")
                assert budget.count() == len(https_requests) == 4 and spoken == [SPEECH]
                assert not budget.stop_event.is_set() and console.status()["binding"] == binding
                assert len(worker.children) == 1 and worker.children[0].poll() is None
            frames = peer.input_sent
            wait(lambda: peer.input_sent > frames + 3, "owned phone media stopped after private limit")
            capture("limit")
            print("PASS two more instructions refused; 4 mock HTTPS requests, same active caller media and owner")
        if phone:
            os.write(signal, b"E")
        else:
            wait(lambda: driver.js("return window.denwamateDiagnostics().caller.playedFrames > 0"),
                 "synthetic PC playback missing")
            # Even a well-formed interpretation must not pass an unapproved
            # proposal to the primary Live session.
            driver.fill("#private-proxy-input", WITHHELD)
            click("private-proxy-send")
            wait(lambda: console.status()["private_proxy"]["state"] == "failed", "unsafe proposal not withheld")
            assert server.setup.private_budget.count() == 5 and spoken == [SPEECH]
            driver.fill("#private-proxy-input", PARTIAL)
            click("private-proxy-send")
            wait(lambda: partial_frames > 0, "partial candidate did not start")
            click("private-proxy-cancel")
            wait(lambda: console.status()["private_proxy"]["state"] == "uncertain", "partial cancel missing")
            # The caller speaking again must bring ordinary replies back.
            emit(dict(type="session.input_transcript.delta", delta="もしもし", start_ms=9000, end_ms=9400))
            wait(lambda: console.status()["private_proxy"]["state"] == "resumed", "AI not resumed after cancel")
            speak("はい、聞こえております。", 6000, 3)
            wait(lambda: 6000 in played, "ordinary reply silent after resume")
            click("beginner-stop")
        wait(lambda: console.history_save == "saved" and console.transcript_archive.status == "saved", "save unconfirmed", 25)
        click("nav-history")
        wait(lambda: "春野" in driver.text("#history-list") and "見積" in driver.text("#history-list"), "history unavailable")
        capture("history")
        assert "辞退" in driver.text("#history-list")
        driver.click("#history-list details > summary")
        driver.click("#history-list .history-transcript-button")
        try:
            wait(lambda: caller_line in driver.text("#history-list .history-transcript-container"), "saved transcript unavailable")
        except AssertionError:
            raise AssertionError("saved transcript unavailable: " +
                                 driver.text("#history-list .history-transcript-container")[:400] + " / archive=" +
                                 str(console.transcript_archive.status)) from None
        archived = driver.text("#history-list .history-transcript-container")
        assert "代弁開始後のAI生成文字は非表示" not in archived and "内緒の事情" not in archived
        assert archived.count(SPEECH) == 1 and OUTWARD[A] not in archived
        if not phone:
            assert spoken == [SPEECH, PARTIAL_SPEECH] and 0 < partial_frames < 150
            print(f"PASS B spoken by the primary; cancel stopped the partial ({partial_frames}/150 frames); caller speech resumed replies")
        capture("transcript")
        for path in server.setup.history_store.directory.rglob("*"):
            if path.is_file():
                assert not contains_private(path.read_text())
        assert not privacy_fault.is_set() and not contains_private(json.dumps(console.status(), ensure_ascii=False))
        if phone:
            child = worker.children[0]
            code, played_report = child.wait(10), child.stderr.read()
            assert (code, played_report) == (20, b"[9000]\n"), (code, played_report)
            child.stderr.close()
            wait(lambda: server.setup.snapshot()["windows_phone_waiting"] and len(worker.children) == 2,
                 "standby not resumed", 15)
            # v0.2.18: the next call of the same standby is offered the proxy too.
            assert server.setup.snapshot()["private_proxy_selected"]
            assert len(connected) == 1 and len(server.setup.budget_ledger.snapshot()["attempt_observations"]) == 1
            os.write(signal, b"I")
            click("nav-reception")
            try:
                wait(lambda: len(connected) == 2 and server.setup.current and server.setup.current.call and
                     server.setup.current.state == "mock-ai", "second fictional call missing", 15)
            except AssertionError:
                raise AssertionError(f"second fictional call missing: connected={len(connected)} "
                                     f"phase={server.setup.phase} result={server.setup.result} "
                                     f"session_error={server.setup.snapshot().get('phone_session_error')}") from None
            second = server.setup.current
            assert second.call_record_id != binding["call_record_id"]
            wait(lambda: enabled("private-proxy-input"), "proxy not offered in the second call")
            assert driver.js("return document.querySelector('#private-proxy-input').value") == ""
            assert connected[1].private_proxy_enabled and sideband.call_count == 0
            click("beginner-stop")
            wait(lambda: second.history_save == "saved" and worker.children[1].poll() is not None, "next call not closed")
            assert worker.children[1].stderr.read() == b"[]\n"
            worker.children[1].stderr.close()
            print("PASS no reservation in standby, automatic second call offered the proxy without a choice or previous PCM")
        print("PASS same binding, cancelled A withheld, B spoken without audio review, three fields reopened", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phone", action="store_true", help="use the synthetic native pipe instead of a synthetic PC microphone")
    parser.add_argument("--demo", action="store_true", help="leave the fictional Firefox call open for manual input")
    parser.add_argument("--phone-limit", action="store_true", help="check private request exhaustion during an active synthetic phone call")
    parser.add_argument("--pipe-peer", type=int, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.pipe_peer is not None:
        sys.exit(synthetic_phone(options.pipe_peer))
    os.umask(0o077)
    (PRIVATE / "runs").mkdir(parents=True, exist_ok=True)
    if options.phone_limit and options.demo:
        parser.error("--phone-limit is an automated scenario")
    exercise(options.phone or options.phone_limit, options.demo, options.phone_limit)
