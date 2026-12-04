#!/usr/bin/env python3
"""Real headless Firefox UI/AudioWorklet check using installed WebDriver.

Captures are opt-in, before the final stable-source formal checks.
No browser permission is bypassed; the test clicks synthetic audio, not a mic.
"""
import sys
sys.dont_write_bytecode = True
import argparse
import base64
import json
import math
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
from urllib.request import Request, urlopen
from websockets.sync.client import connect
import poc_server as app
import check_poc as lab
from reception_history import ReceptionHistory


def no_live_connector(**_options):
    raise AssertionError('browser caller fixture must not start an API connector')


def check_browser_caller(driver, server, console, port):
    """Real browser Worklet and public WS; synthetic source, not microphone permission."""
    class Caller:
        MAX_AGE = .5
        phone_closing_ack = remote_ended = False
        def __init__(self):
            self.stop = threading.Event()
            self.external_lock = threading.RLock()
            self.external_ready = threading.Event()
            self.external_attached = self.external_used = self.external_gated = False
            self.external_counts = {k: 0 for k in ('input_forwarded', 'output_forwarded', 'input_overflow', 'output_overflow', 'input_stale', 'output_stale')}
            self.last_external_output = None
            self.samples = []

        def attach_external(self, binding):
            if self.external_used or not target.browser_binding_current(binding):
                raise ValueError('stale binding')
            self.external_attached = self.external_used = True

        def external_receive(self, message):
            if len(message) != 328: raise ValueError('frame size')
            age = time.monotonic() - struct.unpack('!d', message[:8])[0]
            if not -0.05 <= age <= .5: raise ValueError('stale capture')
            self.samples.extend(struct.unpack('<160h', message[8:]))
            self.external_counts['input_forwarded'] += 1
            return True

        def mark_external_ready(self): self.external_ready.set()
        def fixed_closing_message(self): return None
        def external_next_output(self):
            return time.monotonic(), struct.pack('<160h', *[round(9000 * math.sin(2 * math.pi * 440 * i / 8000)) for i in range(160)])
        def detach_external(self, error=None): self.external_attached = False

    class Target:
        def __init__(self):
            self.generation = 7
            self.local_caller = Caller()
            self.call = {'fake': True}

        def browser_binding_current(self, binding):
            return binding.get('call_record_id') == 'browser-caller-test' and binding.get('connection_generation') == self.generation

        def status(self):
            result = console.status()
            caller = self.local_caller
            result.update(entrypoint='incoming', incoming_technology='Local', incoming_mode='live', connector_kind='injected-test',
                          state='mock-ai', local_caller=True, binding={'call_record_id': 'browser-caller-test', 'connection_generation': self.generation, 'owner': 'ai'},
                          external_caller={'ready': caller.external_attached, 'available': not caller.external_used and not caller.external_gated, 'counts': dict(caller.external_counts)})
            return result

        def __getattr__(self, name): return getattr(console, name)

    target = Target()
    lab.check(server.setup.connector is no_live_connector and server.setup.snapshot()['test_backend'] is True,
              'browser caller fixture is not using its nonbilling test backend')
    lab.wait_for(lambda: 'テスト用設定' in driver.text('#api-capability'), 5, 'test backend not reported to browser')
    driver.js("""
      showWorkspace('settings');
      document.querySelector('#api-panel').open=true;
      const mode=document.querySelector('#api-mode'); mode.value='live'; mode.dispatchEvent(new Event('change'));
      const select=document.querySelector('#api-source'); select.value='browser-pcm'; select.dispatchEvent(new Event('change'));
      document.querySelector('#api-key').value='synthetic-key';
      for (const id of ['api-spec','api-live-consent','api-backend-consent','api-external-consent']) {
        const el=document.getElementById(id); el.checked=true; el.dispatchEvent(new Event('input'));
      }
      return true;
    """)
    # The actual form captures the opt-in timing mode independently of later
    # edits; simply changing numeric fields cannot authorize this route.
    driver.js("""
      const short=document.querySelector('#api-technical-short'); short.checked=true; short.dispatchEvent(new Event('change'));
      return true;
    """)
    lab.check(not driver.js("return document.querySelector('#api-technical-short').disabled"),
              'short mode unavailable on the test backend')
    lab.check(driver.js("return [document.querySelector('#api-elapsed').value,document.querySelector('#api-usage').value]") == ['120', '120'],
              'short mode did not select the separate 120-second settings')
    lab.check(driver.js("return document.querySelector('#api-check').disabled"), 'short mode omitted private permission')
    driver.js("const e=document.querySelector('#api-private-proxy');e.checked=true;e.dispatchEvent(new Event('input'));return true")
    driver.js("const e=document.querySelector('#api-managed-stop');e.checked=true;e.dispatchEvent(new Event('input'));return true")
    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, 'short setup unavailable')
    driver.click('#api-check')
    lab.wait_for(lambda: server.setup.snapshot()['phase'] == 'prepared', 5, 'short setup not captured')
    prepared, key_input, connector = server.setup.prepared
    lab.check(prepared.incoming_technical_short and not prepared.incoming_conversation_timed
              and prepared.incoming_private_proxy and prepared.incoming_managed_response_stop
              and (prepared.max_elapsed, prepared.max_usage_seconds) == (120, 120)
              and prepared.budget_mode is None and connector is no_live_connector,
              'short timing, private permission, managed stop or test connector were not captured')
    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-start-test').disabled"), 5, 'test start unavailable')
    lab.check(driver.js("return document.querySelector('#api-start').disabled"), 'paid start enabled for test backend')
    # The prepared capability stays captured, but it must not start after the
    # current connector has changed. Restore it before cancelling the fixture.
    with server.setup.lock:
        server.setup.connector = None
    try:
        lab.check(server.setup.snapshot()['test_backend'] is True and server.setup.prepared[2] is no_live_connector,
                  'prepared test backend was relabelled by a later connector change')
        try:
            server.setup.start(server.setup.owner, nonbilling=True)
        except ValueError as error:
            lab.check(str(error) == 'connector capability or start operation mismatch', 'wrong connector change rejection')
        else:
            raise AssertionError('changed connector allowed the prepared test to start')
        lab.check(server.setup.snapshot()['phase'] == 'prepared' and server.setup.thread is None,
                  'rejected connector change started or discarded the prepared test')
    finally:
        with server.setup.lock:
            server.setup.connector = no_live_connector
    driver.click('#api-cancel')
    lab.wait_for(lambda: server.setup.snapshot()['phase'] == 'idle', 5, 'short setup did not cancel')
    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-source').disabled"), 5, 'browser did not return to editable setup')
    lab.check(server.setup.prepared is None and key_input.key is None, 'cancellation retained prepared settings or key')
    driver.js("""
      const short=document.querySelector('#api-technical-short'); short.checked=false; short.dispatchEvent(new Event('change'));
      const proxy=document.querySelector('#api-private-proxy'); proxy.checked=false; proxy.dispatchEvent(new Event('input'));
      const stop=document.querySelector('#api-managed-stop'); stop.checked=false; stop.dispatchEvent(new Event('input'));
      document.querySelector('#api-key').value='synthetic-key';
      for (const id of ['api-spec','api-live-consent','api-backend-consent','api-external-consent']) {
        const el=document.getElementById(id); el.checked=true; el.dispatchEvent(new Event('input'));
      }
      return true;
    """)
    lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, 'browser setup unavailable')
    driver.click('#api-check')
    lab.wait_for(lambda: server.setup.snapshot()['phase'] == 'prepared', 5, 'browser setup not captured')
    prepared, _key_input, connector = server.setup.prepared
    lab.check(prepared.incoming_caller_source == 'external-pcm' and not prepared.incoming_managed_audio
              and not prepared.incoming_technical_short and not prepared.incoming_managed_response_stop
              and not prepared.incoming_private_proxy and (prepared.max_elapsed, prepared.max_usage_seconds) == (300, 420)
              and connector is no_live_connector,
              'browser source mapped to wrong route')
    with server.setup.lock:
        server.setup.browser_audio = True
        server.setup.current = target
        server.setup.phase = 'starting'
    try:
        # A former call or a native adapter on the browser route cannot consume
        # the only external attachment.
        for hello in ({'type': 'external-pcm', 'clock': 'browser-v1', 'call_record_id': 'old', 'connection_generation': 6},
                      {'type': 'external-pcm', 'call_record_id': 'browser-caller-test', 'connection_generation': 7}):
            try:
                with connect(f'ws://127.0.0.1:{port}/external-caller', origin=f'http://127.0.0.1:{port}', proxy=None) as stale:
                    stale.send(json.dumps(hello))
                    stale.recv(timeout=2)
                    raise AssertionError('invalid caller attached')
            except Exception as error:
                if isinstance(error, AssertionError): raise
            lab.check(not target.local_caller.external_used, 'invalid caller consumed attachment')
        setup_result = driver.js("""
          try {
          window.testOscContext = new AudioContext();
          window.testOsc = testOscContext.createOscillator(); testOsc.frequency.value = 700;
          testOsc.start();
          navigator.mediaDevices.getUserMedia = async () => {
            window.testMicDestination = testOscContext.createMediaStreamDestination();
            testOsc.connect(testMicDestination); return testMicDestination.stream;
          };
          return 'ok';
          } catch (e) { return String(e); }
        """)
        lab.check(setup_result == 'ok', 'synthetic mic setup: ' + str(setup_result))
        driver.click('#nav-reception')
        lab.wait_for(lambda: not driver.js("return document.querySelector('#caller-microphone').disabled"), 5, 'caller button unavailable')
        driver.click('#caller-microphone')
        try:
            lab.wait_for(lambda: target.local_caller.external_ready.is_set(), 8, 'browser caller not ready')
        except AssertionError:
            print('CALLER STATUS:', driver.text('#caller-status'), driver.js('return window.denwamateDiagnostics().caller'), flush=True)
            raise
        lab.wait_for(lambda: len(target.local_caller.samples) >= 1600, 8, 'browser PCM not received')
        lab.check(max(abs(x) for x in target.local_caller.samples) > 1000, 'synthetic browser PCM silent')
        lab.wait_for(lambda: driver.js('return window.denwamateDiagnostics().caller.playedFrames') > 3, 8, 'browser return playback missing')
        driver.js("prepareAudio('synthetic');return true")
        lab.check(driver.js("return window.denwamateDiagnostics().audioState") == 'closed', 'caller was mixed into human endpoint')
        target.generation += 1
        lab.wait_for(lambda: driver.js('return window.denwamateDiagnostics().caller.tracks') == 0, 8, 'old call did not release microphone')
        lab.check(driver.js('return window.denwamateDiagnostics().caller.audioState') == 'closed', 'caller AudioContext leaked')
        for cause in ('gate', 'disconnect'):
            target.local_caller = Caller()
            lab.wait_for(lambda: not driver.js("return document.querySelector('#caller-microphone').disabled"), 5, 'next caller unavailable')
            driver.click('#caller-microphone')
            lab.wait_for(lambda: target.local_caller.external_ready.is_set(), 8, 'new browser caller not ready')
            if cause == 'gate': target.local_caller.external_gated = True
            else: target.local_caller.stop.set()
            lab.wait_for(lambda: driver.js('return window.denwamateDiagnostics().caller.tracks') == 0, 8, cause + ' did not release microphone')
            lab.check(driver.js('return window.denwamateDiagnostics().caller.audioState') == 'closed', cause + ' leaked AudioContext')
        driver.js('testOsc.stop();testOscContext.close();return true')
    finally:
        target.local_caller.external_gated = True
        with server.setup.lock:
            server.setup.current = None
            server.setup.phase = 'idle'
            server.setup.browser_audio = False


class Driver:
    def __init__(self, port):
        self.url = f"http://127.0.0.1:{port}"
        self.session = None
        self.bidi = None
        self.bidi_url = None
        self.bidi_id = 0
        self.context_id = None

    def request(self, path, data=None, method=None):
        body = None if data is None else json.dumps(data).encode()
        req = Request(self.url + path, body, headers={"Content-Type": "application/json"}, method=method)
        with urlopen(req, timeout=30) as response:
            payload = json.load(response)
        value = payload.get("value")
        if isinstance(value, dict) and "error" in value:
            raise RuntimeError(value)
        return value

    def call(self, path, data=None, method=None):
        return self.request("/session/" + self.session + path, data, method)

    def js(self, script):
        return self.call("/execute/sync", {"script": script, "args": []})

    def click(self, selector):
        element = self.call("/element", {"using": "css selector", "value": selector})
        return self.call("/element/" + element["element-6066-11e4-a52e-4f735466cecf"] + "/click", {})

    def fill(self, selector, text):
        element = self.call("/element", {"using": "css selector", "value": selector})
        path = "/element/" + element["element-6066-11e4-a52e-4f735466cecf"]
        self.call(path + "/clear", {})
        return self.call(path + "/value", {"text": str(text)})

    def text(self, selector):
        return self.js(f"return document.querySelector({json.dumps(selector)}).textContent")

    def bidi_call(self, method, params):
        if self.bidi is None:
            self.bidi = connect(self.bidi_url, proxy=None, close_timeout=1)
        self.bidi_id += 1
        self.bidi.send(json.dumps({"id": self.bidi_id, "method": method, "params": params}))
        while True:
            response = json.loads(self.bidi.recv(timeout=10))
            if response.get("id") == self.bidi_id:
                if response.get("type") == "error":
                    raise RuntimeError(response)
                return response["result"]

    def viewport(self, width, height=1000):
        # Unlike outer-window resizing, BiDi sets the actual CSS viewport even
        # below Firefox's desktop minimum window width. Verify it, don't infer it.
        if self.context_id is None:
            self.context_id = self.bidi_call("browsingContext.getTree", {})["contexts"][0]["context"]
        self.bidi_call("browsingContext.setViewport", {"context": self.context_id,
                       "viewport": {"width": width, "height": height}, "devicePixelRatio": 1})
        lab.check(self.js("return innerWidth") == width, f"actual viewport is not {width}px")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", action="store_true")
    parser.add_argument("--caller-only", action="store_true", help="run only the browser external-caller adapter check")
    args = parser.parse_args()
    # The waveform oracle and the mock media threads share this interpreter.
    # Shorter GIL slices keep the CPU-heavy correlation from starving the
    # 20 ms relay, without changing the 500 ms gate or waveform thresholds.
    sys.setswitchinterval(0.001)
    start = time.monotonic()
    for path in (lab.PRIVATE / "runs", lab.PRIVATE / "logs"):
        path.mkdir(parents=True, exist_ok=True)
    driver_binary = Path("/snap/firefox/current/usr/lib/firefox/geckodriver")
    firefox_binary = Path("/snap/firefox/current/usr/lib/firefox/firefox")
    lab.check(driver_binary.is_file() and firefox_binary.is_file(), "installed Firefox/geckodriver missing; not a skipped PASS")
    with tempfile.TemporaryDirectory(prefix="browser-check-", dir=lab.PRIVATE / "runs") as temporary:
        run = Path(temporary)
        for name in ("profiles", "tmp", "cache", "config", "data"):
            (run / name).mkdir()
        env = {**os.environ, "MOZ_HEADLESS": "1", "TMPDIR": str(run / "tmp"),
               "XDG_CACHE_HOME": str(run / "cache"), "XDG_CONFIG_HOME": str(run / "config"), "XDG_DATA_HOME": str(run / "data")}
        console = app.Console(run, mock_transport="websocket")
        app_port, driver_port = lab.reserve_port(socket.SOCK_STREAM), lab.reserve_port(socket.SOCK_STREAM)
        driver = Driver(driver_port)
        log_path = run / "webdriver.log"
        with log_path.open("w") as log:
            process = subprocess.Popen([str(driver_binary), "--port", str(driver_port), "--profile-root", str(run / "profiles"), "--log", "warn"],
                                       stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
            try:
                def ready():
                    try:
                        return driver.request("/status")["ready"]
                    except OSError:
                        lab.check(process.poll() is None, "geckodriver exited; see " + str(log_path))
                        return False
                lab.wait_for(ready, 10, "geckodriver startup timed out")
                capabilities = driver.request("/session", {"capabilities": {"alwaysMatch": {"browserName": "firefox", "webSocketUrl": True, "moz:firefoxOptions": {
                    "binary": str(firefox_binary), "args": ["-headless"],
                    "prefs": {"browser.startup.homepage": "about:blank", "browser.newtabpage.enabled": False,
                              "datareporting.policy.dataSubmissionEnabled": False, "toolkit.telemetry.enabled": False,
                              "network.captive-portal-service.enabled": False, "media.volume_scale": "0.0"}}}}})
                driver.session = capabilities["sessionId"]
                driver.bidi_url = capabilities["capabilities"]["webSocketUrl"]
                print("BROWSER:", capabilities["capabilities"]["browserName"], capabilities["capabilities"]["browserVersion"], flush=True)
                with app.run_server(console, app_port, setup_connector=no_live_connector,
                                    setup_history_store=ReceptionHistory(run / "history")) as server:
                    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
                    try:
                        driver.call("/window/rect", {"width": 1360, "height": 1350})
                        driver.call("/url", {"url": f"http://127.0.0.1:{app_port}/"})
                        lab.wait_for(lambda: "接続済み" in driver.text("#connection"), 8, "UI control socket disconnected")
                        lab.check(driver.js("return !!window.AudioWorkletNode && window.isSecureContext"), "AudioWorklet/secure localhost unavailable")
                        driver.js("document.querySelector('#other-features').open=true;return true")
                        # Development controls such as #synthetic are hidden from customers.
                        from check_foolproof_ui import fixture_development_controls
                        fixture_development_controls(driver)
                        # Customers never see the precall audio box, the collapsed #start, the
                        # non-emergency test stop or the legacy caller box; expose them here.
                        driver.js("document.querySelector('#fixture-development-controls').textContent += "
                                  "'body[data-view=reception] #human-audio,body[data-view=reception] #call-panel,"
                                  "body[data-view=reception] #external-box:not([hidden]),"
                                  "body[data-view=reception] .call-actions > div:has(#stop) {display:block!important}"
                                  "body[data-view=reception] #stop {display:inline-block!important}';"
                                  "document.querySelector('#human-audio').open=true;"
                                  "document.querySelector('#technical-info').open=true;return true")
                        if args.caller_only:
                            check_browser_caller(driver, server, console, app_port)
                            print("PASS: browser external caller with synthetic PCM, stale binding, playback, role separation and track release")
                            return
                        from check_speech_scenario import check_precall_material_selection, check_speech_scenario
                        check_precall_material_selection(driver, console)
                        driver.click("#start")
                        lab.wait_for(lambda: driver.text("#call-state") == "模擬AI応対", 15, "UI call did not reach mock AI")
                        driver.click("#handoff")
                        lab.wait_for(lambda: "準備失敗" in driver.text("#handoff-status"), 6, "unprepared UI handoff did not fail explicitly")
                        lab.check(driver.text("#call-state") == "模擬AI応対", "failed preparation did not preserve AI")
                        driver.click("#example")
                        lab.wait_for(lambda: driver.text("#field-callback") == "辞退", 4, "refusal missing in UI")
                        driver.click("#correction")
                        lab.wait_for(lambda: "確認待ち" in driver.text("#field-name"), 4, "correction missing in UI")
                        driver.js("document.querySelector('#volume').value=0;document.querySelector('#volume').dispatchEvent(new Event('input'));return true")
                        driver.click("#synthetic")
                        lab.wait_for(lambda: "準備済み" in driver.text("#audio-status"), 10, "real AudioWorklet did not become ready")
                        driver.click("#handoff")
                        lab.wait_for(lambda: driver.text("#call-state") == "模擬人間応対", 10, "UI handoff not observed")
                        lab.wait_for(lambda: int(driver.text("#played")) > 8, 5, "AudioWorklet playback missing")
                        def caller_signal():
                            call = console.call
                            lab.check(call is not None, f"call disappeared while awaiting Worklet waveform: state={console.state} ending={console.ending} summary={console.summary and console.summary.get('end_reason')}")
                            return lab.strength(call["caller"].samples(time.monotonic() - 0.5), 900) > 1800
                        lab.wait_for(caller_signal,
                                     4, "real Worklet 900Hz input not received by SIP/RTP caller")
                        diagnostics = driver.js("return window.denwamateDiagnostics()")
                        lab.check(diagnostics["inputFrames"] > 8 and diagnostics["outputFrames"] > 8 and diagnostics["playedFrames"] > 8,
                                  "browser media counters not exercised")
                        lab.check(not diagnostics["errors"], "browser errors: " + str(diagnostics["errors"]))
                        lab.check(diagnostics["audioState"] == "running", "AudioContext not running")
                        lab.check(driver.js("return document.documentElement.scrollWidth <= innerWidth"), "desktop horizontal overflow")
                        for width in (390, 320):
                            driver.viewport(width)
                            lab.check(driver.js("return document.documentElement.scrollWidth <= innerWidth"), f"{width}px horizontal overflow")
                            # #start is intentionally hidden while a call is active.
                            lab.check(driver.js("return getComputedStyle(document.getElementById('start')).display === 'none'"),
                                      f"{width}px start offered during a call")
                            # Handoff (already done) and stop (emergency only) may be hidden by design;
                            # every shown control must fit, and hang-up must be shown.
                            lab.check(driver.js("const shown=['handoff','hangup','stop'].filter(id=>document.getElementById(id).offsetParent!==null);"
                                                "return shown.includes('hangup')&&shown.every(id=>{const r=document.getElementById(id).getBoundingClientRect();return r.left>=0&&r.right<=innerWidth&&r.width>=30&&r.height>=30})"),
                                      f"{width}px main controls clipped")
                        driver.viewport(1360, 1350)
                        old_packets = console.call["ai"].packets
                        driver.click("#audio-stop")
                        lab.wait_for(lambda: "切断" in driver.text("#handoff-status"), 4, "disconnected human route not visible")
                        lab.check(console.call["ai"].packets == old_packets, "human disconnect silently resumed AI")
                        # The sticky activity banner may cover a button scrolled to the very top.
                        driver.js("document.querySelector('#hangup').scrollIntoView({block:'center'});return true")
                        driver.click("#hangup")
                        lab.wait_for(lambda: driver.text("#call-state") == "終話", 8, "UI hangup failed")
                        lab.check(console.ending == "local-bye", "normal browser BYE unconfirmed")
                        lab.check(driver.js("return window.denwamateDiagnostics().audioState") == "closed", "AudioContext leaked")
                        driver.click("#start")
                        lab.wait_for(lambda: driver.text("#call-state") == "応答・先行挨拶", 5, "greeting stop path not reached")
                        lab.wait_for(lambda: not driver.js("return document.querySelector('#stop').disabled"), 5, "test stop unavailable")
                        driver.click("#stop")
                        lab.wait_for(lambda: driver.text("#call-state") == "終話", 8, "UI test stop did not clean up")
                        lab.check(console.ending == "test-stop", "test stop misclassified")
                        original_start_sip = lab.start_sip
                        entered_start = threading.Event()
                        def held_start_sip(*args, **kwargs):
                            entered_start.set()
                            lab.check(console.cancel.wait(6), "pending startup did not receive UI stop")
                            return original_start_sip(*args, **kwargs)
                        lab.start_sip = held_start_sip
                        try:
                            driver.click("#start")
                            lab.check(entered_start.wait(5), "pending SIP startup not reached")
                            lab.wait_for(lambda: not driver.js("return document.querySelector('#stop').disabled"), 2, "test stop disabled during pending startup")
                            lab.check(driver.text("#call-state") == "模擬着信を準備中", "pending startup status not visible")
                            driver.click("#stop")
                            lab.wait_for(lambda: driver.text("#call-state") == "終話", 8, "pending startup stop did not clean up")
                            lab.check(console.ending == "test-stop", "pending startup stop misclassified")
                            lab.check(not list(run.glob("call-*")), "pending startup left call intermediates")
                        finally:
                            console.cancel.set()
                            lab.start_sip = original_start_sip
                        check_speech_scenario(driver, console, app_port, capture=args.capture)
                        check_browser_caller(driver, server, console, app_port)
                        print("PASS: actual Firefox DOM operations + AudioWorklet capture/playback + WebSocket + Rust + Asterisk SIP/RTP, failed preparation, reception states, disconnect/no-AI-resume, normal BYE, actual CSS viewports 390px/320px")
                        print("MEASUREMENTS:", {k: diagnostics[k] for k in ["inputFrames", "outputFrames", "playedFrames", "resets"]})
                    finally:
                        driver.call("/url", {"url": "about:blank"})
                        server.shutdown(); thread.join(timeout=3)
            except Exception:
                print("\nWebDriver failure log:\n" + "\n".join(log_path.read_text(errors="replace").splitlines()[-40:]), file=sys.stderr)
                raise
            finally:
                if driver.session:
                    if driver.bidi:
                        driver.bidi.close()
                    try: driver.call("", method="DELETE")
                    except OSError: pass
                console.close()
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try: process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL); process.wait(timeout=3)
    print(f"ELAPSED: {time.monotonic() - start:.3f}s")


if __name__ == "__main__":
    main()
