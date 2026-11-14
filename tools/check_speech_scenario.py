"""One public UI scenario with Japanese synthetic speech; never ASR or live AI."""
import base64
import json
import time
import wave
import struct
from websockets.sync.client import connect
import check_poc as lab
from speech_media import load_clip, match_waveform


def check_precall_material_selection(driver, console):
    driver.js("""
      const original = window.fetch;
      window.denwamateDelayedFixture = {original, delivered: false};
      window.fetch = async (...args) => {
        const response = await original(...args);
        if (args[0] !== '/fixtures/operator.pcm') return response;
        return new Promise(resolve => { window.denwamateDelayedFixture.release = () => resolve(response); })
          .then(value => { window.denwamateDelayedFixture.delivered = true; return value; });
      };
      const s=document.querySelector('#scenario');s.value='speech';s.dispatchEvent(new Event('change'));
      return true;
    """)
    try:
        driver.click("#synthetic")
        lab.wait_for(lambda: driver.js("return !!window.denwamateDelayedFixture.release"), 8, "delayed fixture fetch not reached")
        driver.js("const s=document.querySelector('#scenario');s.value='tone';s.dispatchEvent(new Event('change'));window.fetch=window.denwamateDelayedFixture.original;window.denwamateDelayedFixture.release();return true")
        lab.wait_for(lambda: driver.js("return window.denwamateDelayedFixture.delivered && window.denwamateDiagnostics().audioState === 'closed' && !document.querySelector('#synthetic').disabled"),
                     3, "late speech fixture resurrected a canceled endpoint")
        lab.check(console.human.owner is None, "late fixture attached an obsolete browser mode")
        lab.check(not driver.js("return window.denwamateDiagnostics().errors"), "canceled fixture became a browser error")
    finally:
        driver.js("window.fetch=window.denwamateDelayedFixture.original;window.denwamateDelayedFixture.release?.();return true")
    driver.js("const s=document.querySelector('#scenario');s.value='speech';s.dispatchEvent(new Event('change'));return true")
    driver.click("#synthetic")
    lab.wait_for(lambda: console.human.status()["ready"], 8, "precall speech audio not ready")
    lab.check(console.human.mode == "speech", "selected speech used the previous call's browser mode")
    driver.js("const s=document.querySelector('#scenario');s.value='tone';s.dispatchEvent(new Event('change'));return true")
    lab.wait_for(lambda: driver.js("return window.denwamateDiagnostics().audioState === 'closed' && !document.querySelector('#synthetic').disabled") and console.human.owner is None,
                 3, "material change retained the old synthetic endpoint")
    driver.click("#synthetic")
    lab.wait_for(lambda: console.human.status()["ready"], 8, "precall tone audio not ready")
    lab.check(console.human.mode == "synthetic", "tone selection retained synthetic speech")
    lab.check(driver.js("return window.denwamateDiagnostics().playedSourceFeatures.length") == 0,
              "tone mode retained speech-only diagnostics")
    driver.click("#audio-stop")
    lab.wait_for(lambda: console.human.owner is None, 3, "precall tone endpoint was not released")
    print("PASS: precall material selection uses current speech/tone mode and releases the previous synthetic endpoint")


def check_speech_scenario(driver, console, port, capture=False):
    reference = {name: load_clip(name) for name in ("caller", "prompt", "operator")}
    lab.check(max(match_waveform(reference["caller"], [[0] * 160])) == 0,
              "silent payload passed the speech waveform oracle")
    start_serial = console.serial
    driver.js("const s=document.querySelector('#scenario');s.value='speech';s.dispatchEvent(new Event('change'));return true")
    driver.click("#synthetic")
    lab.wait_for(lambda: driver.text("#audio-status") == "合成発話・準備済み", 10, "next-call speech audio could not be prepared before start")
    lab.check(driver.js("return window.denwamateDiagnostics().audioState") == "running", "precall AudioContext was released")
    driver.click("#start")
    lab.wait_for(lambda: driver.text("#call-state") == "模擬AI応対", 15, "speech call did not reach mock reception")
    lab.check(console.scenario == "speech", "public scenario selection lost")
    lab.check("Live契約mock" in driver.text("#ai-detail") and "実ローカルWebSocket" in driver.text("#ai-detail") and "非課金" in driver.text("#ai-detail"), "actual local mock transport was not visible in the real UI")
    owned_call = console.call
    ai = owned_call["ai"]
    server = ai.server
    lab.check(server is not None and ai.transport.connection.socket.getpeername()[0] == "127.0.0.1", "speech call did not use actual loopback WebSocket")
    lab.check("session.start" in server.commands and "session.input_audio.append" in server.commands and "session.started" in server.sent,
              "speech media did not use the same WebSocket session")
    with wave.open(str(lab.ROOT / "fixtures/greeting.wav"), "rb") as wav:
        greeting = struct.unpack("<" + "h" * wav.getnframes(), wav.readframes(wav.getnframes()))
    greeting_frames = [greeting[i:i+160] for i in range(0, len(greeting)-160, 160)]
    greeting_frames.sort(key=lambda frame: sum(x*x for x in frame), reverse=True)
    def received():
        if console.call is not owned_call:
            observed = {"state": console.state, "ending": console.ending,
                        "summary_end": (console.summary or {}).get("end_reason"),
                        "ai_error": ai.error, "route_error": ai.route_error,
                        "ai_state": ai.ai.state, "input_dropped": ai.input_dropped,
                        "input_wait_ms": round(ai.input_max_wait_ms, 2),
                        "bridge_exit": owned_call["bridge"].poll(),
                        "asterisk_exit": owned_call["asterisk"].poll()}
            raise AssertionError("call disappeared during prompt waveform wait: " + json.dumps(observed, ensure_ascii=False))
        return [frame for _, frame in list(owned_call["caller"].received) if len(frame) == 160]
    greeting_match = max(lab.similarity(a, b) for a in greeting_frames[:6] for b in received())
    lab.check(greeting_match > 0.95, "same speech scenario did not deliver greeting media")
    lab.wait_for(lambda: min(match_waveform(reference["prompt"], received())) > 0.97,
                 7, "Japanese mock prompt waveform not received through Asterisk/SIP")
    prompt_match = match_waveform(reference["prompt"], received())
    driver.click("#example")
    lab.wait_for(lambda: driver.text("#field-callback") == "辞退", 4, "speech scenario refusal missing")
    driver.click("#correction")
    lab.wait_for(lambda: "確認待ち" in driver.text("#field-name") and "春野" in driver.text("#field-name"), 4, "speech scenario correction incorrectly confirmed")
    driver.js("document.querySelector('#volume').value=0;document.querySelector('#volume').dispatchEvent(new Event('input'));return true")
    lab.check("無音" in driver.text("#volume-note"), "zero-volume meaning not visible")
    lab.wait_for(lambda: driver.text("#audio-status") == "合成発話・準備済み", 10, "speech AudioWorklet not ready")
    switch = time.monotonic()
    driver.click("#handoff")
    lab.wait_for(lambda: driver.text("#call-state") == "模擬人間応対", 10, "speech handoff failed")
    lab.wait_for(lambda: ai.ai.state in {"closed", "finalization-unconfirmed"}, 4, "speech mock session did not finalize")
    lab.check(ai.ai.state == "closed" and ai.ai.usage_seconds == 2 and ai.ai.finalized, "actual WebSocket final usage/close missing")
    lab.check(any(event.text == "遅着の模擬文字" and event.segment == "ai" for event in ai.ai.transcripts), "late wire text lost AI ownership")
    lab.check(all(kind in server.after_close for kind in ("session.output_audio.delta", "session.output_transcript.delta", "session.usage.updated", "session.closed")),
              "post-gate events did not traverse the same WebSocket")
    lab.check(driver.text("#handoff-status") == "模擬交代：媒体切替PASS", "handoff UI is ambiguous")
    lab.wait_for(lambda: "旧AI経路停止" in driver.text("#handoff-detail"), 3, "old AI gate not visible in the real UI")
    lab.check(driver.text("#handoff") == "模擬交代済み", "disabled handoff reason missing")
    lab.wait_for(lambda: len(driver.js("return window.denwamateDiagnostics().playedSourceFeatures")) >= len(reference["caller"]) // 160 + 8,
                 9, "actual Worklet did not process the bounded caller speech cycle")
    diagnostics = driver.js("return window.denwamateDiagnostics()")
    caller_match = match_waveform(reference["caller"], diagnostics["playedSourceFeatures"], reduced=True)
    operator_frames = [frame for t, frame in list(console.call["caller"].received) if t >= switch and len(frame) == 160]
    operator_match = match_waveform(reference["operator"], operator_frames)
    lab.check(min(caller_match) > 0.97, f"Japanese caller waveform not processed by real Worklet: {caller_match}")
    lab.check(min(operator_match) > 0.97, f"Japanese browser speech not received by SIP caller: {operator_match}")
    lab.check(diagnostics["postGainPeak"] == 0, "zero gain still produced nonzero browser output")
    lab.check(not diagnostics["errors"], "speech browser errors: " + str(diagnostics["errors"]))
    ai_count, epoch = console.call["ai"].packets, console.human.epoch
    with connect(f"ws://127.0.0.1:{port}/control", proxy=None, close_timeout=1) as ws:
        ws.send(json.dumps({"action": "handoff"}))
        while True:
            event = json.loads(ws.recv(timeout=3))
            if event["type"] == "result":
                lab.check(not event["ok"], "duplicate handoff was accepted")
                break
    lab.check(console.state == "human" and console.human.epoch == epoch, "duplicate handoff mutated the active route")
    lab.check(console.call["ai"].packets == ai_count, "duplicate handoff resumed old AI")
    # Runtime configuration applies to the next call, not the already-owned
    # session or its terminal summary.
    console.mock_transport = "memory"
    lab.check(console.status()["mock_transport"] == "websocket" and "実ローカルWebSocket" in console.status()["ai"],
              "active call was relabelled by a later transport setting")
    if capture:
        images = lab.ROOT / "docs/images"
        driver.viewport(1360, 1650); driver.js("scrollTo(0,0);return true")
        (images / "poc-desktop.png").write_bytes(base64.b64decode(driver.call("/screenshot")))
        for width, filename in [(390, "poc-narrow.png"), (320, "poc-320.png")]:
            driver.viewport(width, 1200); driver.js("scrollTo(0,0);return true")
            lab.check(driver.js("return document.documentElement.scrollWidth <= innerWidth"), f"speech {width}px overflow")
            (images / filename).write_bytes(base64.b64decode(driver.call("/screenshot")))
        driver.viewport(1360, 1650)
    driver.click("#hangup")
    lab.wait_for(lambda: driver.text("#call-state") == "終話", 8, "speech scenario BYE failed")
    lab.check(console.summary["sip_bye_confirmed"] and console.summary["end_reason"] == "local-bye", "speech terminal result is unconfirmed")
    lab.check(console.summary["mock_transport"] == "websocket" and "実ローカルWebSocket mock" in driver.text("#result-summary"), "terminal transport mode was not retained")
    lab.check(console.status()["mock_transport"] == "memory", "next-call transport setting was not retained")
    console.mock_transport = "websocket"
    lab.wait_for(lambda: "次回:" in driver.text("#ai-detail") and "実ローカルWebSocket" in driver.text("#ai-detail"),
                 3, "next-call transport label did not reflect the restored setting")
    lab.check("辞退" in driver.text("#result-summary") and "春野" in driver.text("#result-summary"), "terminal results lost reception state")
    lab.check("旧AI経路: 停止" in driver.text("#result-summary") and "mock session: closed" in driver.text("#result-summary"), "terminal gate and mock session state not visible")
    lab.check(driver.js("return !document.querySelector('#result').hidden"), "terminal summary is not visible")
    kinds = [e["kind"] for e in console.events if e["id"] > start_serial]
    for before, after in [("着信", "応答"), ("応答", "模擬AI応対"), ("模擬AI応対", "架空テキストイベント"),
                          ("架空テキストイベント", "交代準備"), ("交代準備", "模擬人間応対"), ("模擬人間応対", "終話")]:
        lab.check(kinds.index(before) < kinds.index(after), f"scenario event order broken: {before}/{after}")
    lab.check(kinds.count("模擬人間応対") == 1 and kinds.count("終話") == 1, "duplicate route/terminal events")
    lab.check(driver.js("return window.denwamateDiagnostics().audioState") == "closed", "speech AudioContext leaked after hangup")
    lab.wait_for(lambda: driver.text("#audio-status") == "ブラウザ音声解除済み", 3, "released browser audio status was not visible")
    time.sleep(0.3)
    lab.check(driver.text("#audio-status") == "ブラウザ音声解除済み", "status refresh erased released audio state")
    if capture:
        driver.js("document.querySelector('#result').scrollIntoView({block:'center'});return true")
        (lab.ROOT / "docs/images/poc-speech-ended.png").write_bytes(base64.b64decode(driver.call("/screenshot")))
    print("PASS: one public Japanese synthetic speech scenario: greeting, prompt, separate reception/correction/refusal, real Worklet bidirectional speech, duplicate-handoff rejection, BYE, retained result/timeline")
    print("SPEECH_WAVEFORM_CORRELATIONS:", {"greeting": round(greeting_match, 4),
          "prompt_to_sip": [round(x, 4) for x in prompt_match],
          "caller_to_worklet_pre_gain": [round(x, 4) for x in caller_match],
          "browser_to_sip": [round(x, 4) for x in operator_match], "post_gain_peak_at_zero": diagnostics["postGainPeak"]})
