#!/usr/bin/env python3
"""Exercise the beginner-facing public UI in isolated, nonbilling Firefox."""
import sys
sys.dont_write_bytecode = True
import argparse
import base64
import json
from contextlib import contextmanager
import os
from pathlib import Path
import signal
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from unittest.mock import patch

import check_poc as lab
import poc_server as app
from api_budget import BudgetLedger
from check_browser import Driver
from private_store import PrivateKeyStore
from reception_history import ReceptionHistory


def save_capture_exclusive(path, data):
    """Save one UI observation without replacing an earlier capture."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(data)


def require_firefox_fixture():
    """Require the installed tools before creating the isolated fixture."""
    for name in ("geckodriver", "firefox"):
        binary = Path("/snap/firefox/current/usr/lib/firefox") / name
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise RuntimeError("Firefox fixture executable unavailable: " + name)


def stop_firefox_fixture(process):
    """Bound the graceful stop without escalating or hiding a live group."""
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
    process.wait(timeout=5)
    deadline = time.monotonic() + 5
    while True:
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("Firefox fixture process group exit unconfirmed: " + str(process.pid))
        time.sleep(.1)


@contextmanager
def fixture_directory(prefix="foolproof-ui-"):
    run = Path(tempfile.mkdtemp(prefix=prefix, dir=lab.PRIVATE / "runs"))
    state = {"retain": False}
    try:
        yield run, state
    finally:
        if state["retain"] or app.compiler_workspace_held(run):
            print("Fixture resources retained: " + str(run), file=sys.stderr)
        else:
            shutil.rmtree(run)


def fixture_history(directory):
    directory = Path(directory)
    history = ReceptionHistory(directory)
    if history is None or history.directory != directory:
        raise RuntimeError()
    # Read before opening any server, so failures cannot fall back to private history.
    history.read()
    return history


@contextmanager
def fixture(setup_connector=None, *, visible=False, fake_microphone=False):
    require_firefox_fixture()
    with fixture_directory() as (run, state):
        history = fixture_history(run / "history")
        for name in ("profiles", "tmp", "cache", "config", "data"):
            (run / name).mkdir()
        env = {**os.environ, "TMPDIR": str(run / "tmp"),
               "XDG_CACHE_HOME": str(run / "cache"), "XDG_CONFIG_HOME": str(run / "config"),
               "XDG_DATA_HOME": str(run / "data")}
        if not visible:
            env["MOZ_HEADLESS"] = "1"
        driver = Driver(lab.reserve_port(socket.SOCK_STREAM))
        console = app.Console(run, mock_transport="websocket")
        process = None
        try:
            with (run / "webdriver.log").open("w") as log:
                process = subprocess.Popen([
                    "/snap/firefox/current/usr/lib/firefox/geckodriver", "--port", driver.url.rsplit(":", 1)[1],
                    "--profile-root", str(run / "profiles"), "--log", "warn"], stdout=log,
                    stderr=subprocess.STDOUT, env=env, start_new_session=True)

                def ready():
                    try:
                        return driver.request("/status")["ready"]
                    except OSError:
                        lab.check(process.poll() is None, "owned geckodriver exited")
                        return False

                lab.wait_for(ready, 10, "owned geckodriver not ready")
                capabilities = driver.request("/session", {"capabilities": {"alwaysMatch": {
                    "browserName": "firefox", "webSocketUrl": True, "moz:firefoxOptions": {
                        "binary": "/snap/firefox/current/usr/lib/firefox/firefox", "args": [] if visible else ["-headless"],
                        "prefs": {"media.volume_scale": "0.0", "datareporting.policy.dataSubmissionEnabled": False,
                                  "toolkit.telemetry.enabled": False, "network.captive-portal-service.enabled": False,
                                  "media.navigator.streams.fake": fake_microphone,
                                  "media.navigator.permission.disabled": fake_microphone}}}}})
                driver.session = capabilities["sessionId"]
                driver.bidi_url = capabilities["capabilities"]["webSocketUrl"]
                port = lab.reserve_port(socket.SOCK_STREAM)
                with app.run_server(console, port, setup_connector=setup_connector,
                                    setup_key_store=PrivateKeyStore(run / "keys"),
                                    setup_history_store=history) as server:
                    server.setup.budget_ledger = BudgetLedger(run / "budget")
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    try:
                        driver.call("/url", {"url": f"http://127.0.0.1:{port}/"})
                        lab.wait_for(lambda: "接続済み" in driver.text("#connection"), 8, "public UI not connected")
                        yield console, server, driver
                    finally:
                        driver.call("/url", {"url": "about:blank"})
                        server.shutdown()
                        thread.join(3)
                        lab.check(not thread.is_alive(), "owned UI server thread not reaped")
        finally:
            try:
                if driver.bidi:
                    driver.bidi.close()
                if driver.session:
                    try:
                        driver.call("", method="DELETE")
                    except OSError:
                        pass
                console.close()
            except BaseException:
                state["retain"] = True
                raise
            finally:
                if process:
                    try:
                        stop_firefox_fixture(process)
                    except Exception:
                        state["retain"] = True
                        raise



def fixture_development_controls(driver, enabled=True):
    # Explicitly exercise retained development controls only in this isolated
    # test fixture; customer captures run without this temporary stylesheet.
    driver.js("""
      document.getElementById('fixture-development-controls')?.remove();
      if (ENABLED) {
        const style = document.createElement('style');
        style.id = 'fixture-development-controls';
        style.textContent = 'body[data-view=settings] #goal-nav {display:grid!important}';
        style.textContent += 'body[data-view=settings] #goal-phone,body[data-view=settings] #goal-try,body[data-view=settings] #goal-reception,body[data-view=settings] #dots-try,body[data-view=settings] #phone-setup,body[data-view=settings] #reception-setup,body[data-view=settings] #technical-info,body[data-view=settings] #api-mode,body[data-view=settings] label[for=api-mode],body[data-view=settings] #api-fields,body[data-view=settings] #api-status,body[data-view=reception] .workspace-content,body[data-view=reception] #technical-info,body[data-view=reception] .handoff-feedback,body[data-view=reception] .reception-panel .buttons,body[data-view=reception] #synthetic,body[data-view=reception] #stop {display:block!important}';
        document.head.appendChild(style);
      }
      return true;
    """.replace("ENABLED", "true" if enabled else "false"))


def exercise_dots(output):
    """Public UI with an isolated nonbilling device fixture; no Dots or API."""
    class AudioFixture:
        def __init__(self):
            self.phase, self.reason, self.confirmed = "idle", "音声経路は未準備です。", False
            self.fail, self.available, self.releases = True, False, 0
            self.armed = False
            self.arm_calls = 0
        def snapshot(self):
            devices = {"caller": "fixture_caller", "return": "fixture_return", "mic": "fixture_mic"} if self.phase != "idle" else None
            return {"phase": self.phase, "reason": self.reason, "devices": devices, "manual_confirmed": self.confirmed,
                    "adapter": "not-started", "desktop_armed": self.armed, "dots_verified": False, "hearing_verified": False}
        def prepare(self):
            if self.fail:
                self.fail = False
                self.reason = "専用経路を準備できませんでした。"
                raise ValueError("fixture failure")
            if self.phase != "idle": raise ValueError("duplicate")
            self.phase, self.reason = "prepared", "専用経路を準備しました。Dotsはまだ未接続です。"
        def arm_desktop(self): self.arm_calls += 1; self.armed = True
        def candidates(self):
            return [{"serial": "123", "application": "desktop fixture", "name": "Dots fixture",
                     "binary": "desktop-fixture", "pid": "42"}] if self.available else []
        def route(self, serial, isolated):
            if serial != "123" or not isolated or not self.available: raise ValueError("unidentified")
            self.phase, self.reason = "routed", "対象の入力と出力経路を確認しました。実際のDots接続・聴取は未検証です。"
        def confirm(self): self.confirmed = True
        def usable(self): return self.phase == "routed" and self.confirmed
        def release(self):
            self.releases += 1
            self.phase, self.confirmed, self.armed, self.reason = "idle", False, False, "所有した音声経路を解除しました。"

    with fixture() as (_console, server, driver):
        fixture_development_controls(driver)
        fake = AudioFixture()
        server.setup.audio = fake
        driver.click("#nav-settings")
        driver.click("#dots-try > summary")
        lab.wait_for(lambda: not driver.js("return document.querySelector('#dots-prepare').disabled"), 5, "audio setup unavailable")
        driver.click("#dots-prepare")
        lab.wait_for(lambda: "完了できません" in driver.text("#dots-state"), 5, "preparation failure not explained")
        lab.check(server.setup.thread is None, "audio preparation started runner")
        driver.click("#dots-prepare")
        lab.wait_for(lambda: fake.phase == "prepared", 5, "audio preparation failed")
        lab.check(server.setup.thread is None and "未接続" in driver.text("#dots-state"), "audio preparation presented as connected")
        driver.js("setupSend('audio-prepare');return true")
        lab.wait_for(lambda: "操作を拒否" in driver.text("#api-status"), 5, "duplicate did not return")
        lab.check(fake.phase == "prepared" and server.setup.thread is None, "duplicate preparation changed state")
        driver.click("#dots-scan")
        lab.wait_for(lambda: "識別できるDots音声がありません" in driver.text("#dots-stream"), 5, "unidentified target not explained")
        lab.check(fake.phase == "idle" and fake.releases == 1, "unidentified target did not reclaim preparation")
        lab.check(driver.js("return document.querySelector('#dots-route').disabled"), "unidentified route actionable")
        for width, name in ((1360, "desktop"), (390, "narrow")):
            driver.viewport(width, 1000)
            driver.js("document.querySelector('#dots-try').scrollIntoView();return true")
            lab.check(driver.js("return document.documentElement.scrollWidth<=innerWidth"), "Dots setup overflows")
            save_capture_exclusive(output / f"dots-unidentified-{name}.png", base64.b64decode(driver.call("/screenshot")))
        fake.available = True
        driver.click("#dots-prepare")
        lab.wait_for(lambda: fake.phase == "prepared", 5, "preparation after unidentified target failed")
        driver.click("#dots-scan")
        lab.wait_for(lambda: "Dots fixture" in driver.text("#dots-stream"), 5, "fixture target not listed")
        driver.click("#dots-stream option[value='123']")
        lab.check("desktop-fixture" in driver.text("#dots-target-detail") and "42" in driver.text("#dots-target-detail"),
                  "selected process identity not visible")
        lab.check(driver.js("return document.querySelector('#dots-route').disabled"), "isolation confirmation bypassed")
        driver.click("#dots-isolated")
        driver.click("#dots-route")
        lab.wait_for(lambda: fake.phase == "routed", 5, "route not selected")
        lab.check(not fake.confirmed and server.setup.thread is None, "route implied Dots or runner success")
        driver.click("#dots-manual")
        driver.click("#dots-confirm")
        lab.wait_for(lambda: fake.confirmed, 5, "manual steps not recorded")
        for width, name in ((1360, "desktop"), (390, "narrow")):
            driver.viewport(width, 1000)
            driver.js("document.querySelector('#dots-try').scrollIntoView();return true")
            save_capture_exclusive(output / f"dots-confirmed-fixture-{name}.png", base64.b64decode(driver.call("/screenshot")))
        driver.click("#dots-ai")
        lab.check(driver.js("return document.querySelector('#api-source').value") == "external-pcm", "managed source not selected")
        for selector, value in (("#api-key", "synthetic-dots-key"), ("#api-model", "chosen-local-model"),
                                ("#api-voice", "chosen-local-voice"), ("#api-elapsed", "30"), ("#api-usage", "60")):
            driver.fill(selector, value)
        driver.click("#api-backend option[value='client']")
        driver.click("#api-spec"); driver.click("#api-live-consent")
        lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, "settings unavailable")
        driver.click("#api-check")
        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "prepared", 5, "settings not captured")
        lab.check(server.setup.prepared[0].incoming_managed_audio, "managed mode not captured")
        driver.js("document.querySelector('#api-source').value='passive';return true")
        lab.check(server.setup.prepared[0].incoming_caller_source == "external-pcm", "captured source changed")
        lab.check(driver.js("return document.querySelector('#api-start').disabled"), "unknown paid cost bypassed")
        driver.click("#api-cancel")
        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle" and fake.phase == "idle", 5, "cancellation did not release audio")
        lab.check(fake.releases == 2 and server.setup.thread is None, "cancellation unexpectedly started runner")
        driver.click("#dots-prepare")
        lab.wait_for(lambda: fake.phase == "prepared", 5, "second preparation failed")
        driver.call("/refresh", {})
        fixture_development_controls(driver)
        lab.wait_for(lambda: fake.phase == "idle" and fake.releases == 3, 5, "reload restarted or retained preparation")
        lab.check(server.setup.thread is None, "reload restarted runner")
        driver.click("#nav-settings")
        driver.click("#dots-try > summary")
        # After a port owner restart the validated, already-armed setup has no
        # browser grant. The new page must explicitly claim it without starting AI.
        fake.phase, fake.armed = "prepared", True
        before = fake.arm_calls
        lab.wait_for(lambda: "引き継ぐ" in driver.text("#dots-prepare") and
                     not driver.js("return document.querySelector('#dots-prepare').disabled"), 5, "prepared handoff unavailable")
        lab.check(driver.js("return document.querySelector('#dots-scan').disabled"), "unclaimed scan actionable")
        driver.click("#dots-release")
        lab.wait_for(lambda: fake.phase == "idle" and fake.releases == 4, 5, "unclaimed preparation could not be released")
        fake.phase, fake.armed = "prepared", True
        lab.wait_for(lambda: "引き継ぐ" in driver.text("#dots-prepare") and
                     not driver.js("return document.querySelector('#dots-prepare').disabled"), 5, "second handoff unavailable")
        driver.click("#dots-prepare")
        lab.wait_for(lambda: fake.arm_calls == before + 1 and server.setup.audio_owner is not None, 5, "prepared handoff not claimed")
        lab.check(server.setup.thread is None and fake.phase == "prepared", "claim unexpectedly started a runner")
    print("PASS: fixture-only development Dots controls, refusal, duplicate, explicit route/manual steps, cancellation and reload; no actual Dots or API.")


def exercise_pipewire_dots(original_sink):
    """Firefox UI and real PipeWire, with one synthetic, explicitly owned stream."""
    import external_audio
    from live_transport import BoundedWebSocketTransport
    live = app.LoopbackLiveServer()
    attempts = []
    def connector(**options):
        attempts.append(options["api_key"] == "synthetic-key")
        ai = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
        ai.transport = BoundedWebSocketTransport(ai.transport)
        return ai
    writer = None
    try:
        with fixture(setup_connector=connector) as (_console, server, driver):
            fixture_development_controls(driver)
            driver.click("#nav-settings")
            driver.click("#dots-try > summary")
            def fixture_arm(audio):
                # The real shared PC default/mute is deliberately untouched in
                # this synthetic test. Input and output below are owned devices.
                mic = next(x for x in audio._sources() if x.get("name") == audio.record["prefix"] + "_mic")
                audio.record["desktop"] = {"mic": audio._device_identity(mic), "default_applied": True}
                audio._save()
            with patch.object(external_audio.ExternalAudio, "arm_desktop", fixture_arm), \
                    patch.object(external_audio.ExternalAudio, "_desktop_current", return_value=True):
                lab.wait_for(lambda: not driver.js("return document.querySelector('#dots-prepare').disabled"), 5, "UI audio unavailable")
                driver.click("#dots-prepare")
                lab.wait_for(lambda: server.setup.audio.phase == "prepared", 10, "UI real device preparation failed")
                devices = server.setup.audio.snapshot()["devices"]
                # A single process really opens both synthetic streams; no PID
                # or executable identity is forged and no physical input is read.
                program = r'''
import ctypes as c, math, os, struct, sys, threading
class Spec(c.Structure): _fields_ = [("format", c.c_int), ("rate", c.c_uint32), ("channels", c.c_uint8)]
p = c.CDLL("libpulse-simple.so.0")
p.pa_simple_new.argtypes = [c.c_char_p,c.c_char_p,c.c_int,c.c_char_p,c.c_char_p,c.POINTER(Spec),c.c_void_p,c.c_void_p,c.POINTER(c.c_int)]
p.pa_simple_new.restype = c.c_void_p
p.pa_simple_write.argtypes = [c.c_void_p,c.c_void_p,c.c_size_t,c.POINTER(c.c_int)]
p.pa_simple_read.argtypes = [c.c_void_p,c.c_void_p,c.c_size_t,c.POINTER(c.c_int)]
p.pa_simple_free.argtypes = [c.c_void_p]
s, e = Spec(3,8000,1), c.c_int()
out = p.pa_simple_new(None,b"Synthetic desktop",1,sys.argv[1].encode(),b"Dots synthetic fixture",c.byref(s),None,None,c.byref(e))
inp = p.pa_simple_new(None,b"Synthetic desktop",2,sys.argv[2].encode(),b"Synthetic input",c.byref(s),None,None,c.byref(e))
if not out or not inp: raise SystemExit(2)
def play():
    n = 0
    while True:
        block = struct.pack("<160h", *(int(7000*math.sin(2*math.pi*530*(n+i)/8000)) for i in range(160)))
        if p.pa_simple_write(out, block, len(block), c.byref(e)) < 0: break
        n += 160
threading.Thread(target=play, daemon=True).start()
stop = threading.Event()
threading.Thread(target=lambda: (sys.stdin.readline(), stop.set()), daemon=True).start()
buf = c.create_string_buffer(320)
while not stop.is_set():
    if p.pa_simple_read(inp, buf, len(buf), c.byref(e)) < 0: break
    os.write(1, buf.raw)
p.pa_simple_free(inp)
threading.Event().wait()
'''
                writer = subprocess.Popen([sys.executable, "-B", "-c", program, original_sink, devices["mic"]],
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                os.set_blocking(writer.stdout.fileno(), False)
                lab.wait_for(lambda: bool(server.setup.audio.candidates()), 8, "synthetic desktop pair not identified")
                driver.click("#dots-scan")
                lab.wait_for(lambda: "Dots synthetic fixture" in driver.text("#dots-stream"), 5, "fixture stream not identified")
                driver.js("const s=document.querySelector('#dots-stream');s.selectedIndex=1;s.dispatchEvent(new Event('change'));return true")
                driver.click("#dots-isolated"); driver.click("#dots-route")
                lab.wait_for(lambda: server.setup.audio.phase == "routed", 5, "fixture stream not routed")
                route = dict(server.setup.audio.record["route"])
                lab.check(route["original_name"] == original_sink and server.setup.audio._route_current(), "wrong stream moved")
                driver.click("#dots-manual"); driver.click("#dots-confirm")
                lab.wait_for(lambda: server.setup.audio.confirmed, 5, "fixture manual confirmation missing")
                driver.click("#dots-ai")
                for selector, value in (("#api-key", "synthetic-key"), ("#api-model", "chosen-local-model"),
                                        ("#api-voice", "chosen-local-voice"), ("#api-elapsed", "30"), ("#api-usage", "60")):
                    driver.fill(selector, value)
                driver.click("#api-backend option[value='client']"); driver.click("#api-spec"); driver.click("#api-live-consent")
                lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 5, "UI settings unavailable")
                driver.click("#api-check")
                lab.wait_for(lambda: server.setup.snapshot()["phase"] == "prepared", 5, "managed settings unavailable")
                lab.check(server.setup.prepared[0].incoming_managed_audio and not attempts, "preparation initiated connection")
                lab.wait_for(lambda: not driver.js("return document.querySelector('#api-start-test').disabled"), 5, "test start unavailable")
                driver.click("#api-start-test")
                lab.wait_for(lambda: server.setup.current is not None and getattr(server.setup.current, "call", None) is not None,
                             15, "managed adapter did not admit caller")
                call = server.setup.current
                lab.wait_for(lambda: bool(live.engine.inputs), 8, "managed adapter input absent")
                lab.check(attempts == [True] and server.setup.audio.adapter_result == "running", "wrong runner or adapter")
                deadline, captured = time.monotonic() + 8, bytearray()
                import select
                while time.monotonic() < deadline:
                    if select.select([writer.stdout], [], [], .1)[0]:
                        captured.extend(os.read(writer.stdout.fileno(), 8192))
                    if len(captured) >= 1600:
                        samples = struct.unpack("<" + "h" * (len(captured) // 2), bytes(captured[:len(captured)//2*2]))
                        if max((lab.strength(samples[i:i+800], 660) for i in range(0, len(samples)-799, 400)), default=0) > 1000:
                            break
                    if len(captured) > 160000: del captured[:80000]
                else: raise AssertionError("managed return tone not observed")
                lab.wait_for(lambda: any(lab.strength(struct.unpack("<160h", frame), 530) > 1000 for _, frame in list(live.engine.inputs)), 8,
                             "managed input tone not observed")
                writer.stdin.write(b"stop-record\n"); writer.stdin.flush()
                lab.wait_for(lambda: not any(x.get("source") == server.setup.audio.record["desktop"]["mic"]["index"]
                                             for x in server.setup.audio._query("list", "source-outputs")),
                             5, "synthetic microphone stream did not stop")
                driver.js("document.querySelector('#api-panel').open=true;return true")
                lab.wait_for(lambda: not driver.js("return document.querySelector('#api-cancel').disabled"), 5, "UI cancel unavailable")
                driver.click("#api-cancel")
                lab.wait_for(lambda: server.setup.snapshot()["phase"] == "finished", 20, "UI managed stop failed")
                result, audio = server.setup.snapshot()["result"], server.setup.audio.snapshot()
                lab.check(result["owned_pbx_stopped"] and result["channel_end_confirmed"] and result["finalization"] == "closed",
                          "runner cleanup unconfirmed")
                lab.check(audio["phase"] == "idle" and audio["adapter"] == "stopped",
                          "adapter or devices not confirmed: phase=%s adapter=%s reason=%s" %
                          (audio["phase"], audio["adapter"], audio["reason"]))
                restored = [x for x in server.setup.audio._streams() if x.get("index") == route["index"] and
                            server.setup.audio._fingerprint(x) == route["fingerprint"]]
                lab.check(len(restored) == 1 and restored[0]["sink"] == route["original_index"], "fixture route not restored")
                lab.check(not server.setup.audio.path.exists() and not call.local_caller.thread.is_alive(), "owned resources remain")
                print("PASS: real PipeWire through Firefox Dots UI and existing adapter, synthetic isolated stream in both directions; route restored. Not real Dots or API.")
    finally:
        if writer and writer.poll() is None: writer.terminate()
        if writer: writer.wait(timeout=4)
        if writer and writer.stdin: writer.stdin.close()
        if writer and writer.stdout: writer.stdout.close()
        live.close()


def open_pc_call_confirmation(driver):
    """Use the visible public entry, including the retained next-call action."""
    if driver.js("return document.querySelector('#beginner-start').checkVisibility()"):
        driver.click("#beginner-start")
    else:
        driver.click("#nav-settings")
        lab.wait_for(lambda: driver.js(
            "const b=document.querySelector('#settings-pc-start');return b.checkVisibility() && !b.disabled"),
            5, "settings PC-call entry unavailable")
        driver.click("#settings-pc-start")
    lab.check(driver.js(
        "return document.body.dataset.view==='reception' && document.querySelector('#beginner-confirm').checkVisibility()"),
        "public PC-call entry did not open confirmation")


def wizard_step(driver, progress, title):
    """Wait for one setup wizard screen and check its fixed three buttons."""
    lab.wait_for(lambda: driver.text("#wizard-progress") == progress and driver.text("#wizard-title") == title, 8,
                 "setup wizard screen missing: " + progress + " " + title)
    buttons = driver.js("return [...document.querySelectorAll('#wizard button')].filter(b=>b.checkVisibility()).map(b=>b.id)")
    lab.check(buttons == ["wizard-cancel", "wizard-back", "wizard-next"], "wizard screen buttons changed: " + repr(buttons))
    lab.check(driver.js("return document.querySelector('#wizard-back').disabled") == progress.startswith("1/"),
              "previous button state is wrong on " + progress)
    lab.check(driver.js("return document.documentElement.scrollWidth<=innerWidth"), "wizard screen overflows")
    visible = driver.js("return document.body.innerText")
    for term in ("PoC", "session.start", "admitted=", "cleanup-unconfirmed"):
        lab.check(term not in visible, "internal term shown to the user: " + term)


def exercise_setup_wizard(driver, output):
    """First setup, one decision per screen; no key is saved and nothing connects."""
    disabled = lambda name: driver.js("return document.querySelector('#" + name + "').disabled")
    for width, name in ((1360, "desktop"), (390, "narrow"), (320, "320")):
        driver.viewport(width, 1000)
        driver.js("scrollTo(0,0);return true")
        wizard_step(driver, "1/6", "着信の相手を選ぶ")
        save_capture_exclusive(output / f"wizard-first-{name}.png", base64.b64decode(driver.call("/screenshot")))
    driver.viewport(390, 1000)
    lab.check(driver.js("return document.querySelector('#wizard-line-fixed').checked"), "fixed line is not the first choice")
    driver.click("#wizard-next")
    wizard_step(driver, "2/6", "電話に出るAIを選ぶ")
    driver.click("#wizard-next")
    wizard_step(driver, "3/6", "AIのキーを入れる")
    lab.check(disabled("wizard-next"), "missing key allowed the next screen")
    driver.fill("#wizard-key", "synthetic-wizard-key")
    lab.wait_for(lambda: not disabled("wizard-next"), 3, "typed key did not enable the next screen")
    driver.click("#wizard-cancel")
    notice = driver.text("#wizard-confirm")
    lab.check("消えるのは" in notice and "保存済みのキーと受付履歴は消えません" in notice, "cancel scope not explained")
    driver.click("#wizard-confirm-no")
    lab.check(driver.js("return document.querySelector('#wizard-key').value") == "synthetic-wizard-key",
              "declined cancel lost the input")
    driver.click("#wizard-cancel")
    driver.click("#wizard-confirm-yes")
    wizard_step(driver, "1/6", "着信の相手を選ぶ")
    driver.click("#wizard-next")
    wizard_step(driver, "2/6", "電話に出るAIを選ぶ")
    driver.click("#wizard-next")
    wizard_step(driver, "3/6", "AIのキーを入れる")
    lab.check(driver.js("return document.querySelector('#wizard-key').value") == "", "cancel kept the typed key")
    driver.click("#wizard-back")
    driver.click("#wizard-gemini")
    wizard_step(driver, "2/7", "電話に出るAIを選ぶ")
    driver.click("#wizard-openai")
    wizard_step(driver, "2/6", "電話に出るAIを選ぶ")
    driver.click("#wizard-back")
    wizard_step(driver, "1/6", "着信の相手を選ぶ")


def exercise(output):
    with fixture() as (console, server, driver):
        exercise_setup_wizard(driver, output)
        lab.check(server.setup.thread is None and not server.setup.key_store.exists(),
                  "browsing the setup wizard saved a key or started a runner")
        driver.viewport(1360, 1000)
        driver.click("#nav-settings")
        for selector in ("#goal-phone", "#goal-try", "#goal-reception", "#api-mode"):
            lab.check(not driver.js("return document.querySelector(" + json.dumps(selector) + ").getClientRects().length"), "development control exposed in customer settings")
        fixture_development_controls(driver)
        for selector, target in (("#goal-phone", "phone-setup"), ("#goal-ai", "api-panel"),
                                 ("#goal-try", "dots-try"), ("#goal-reception", "technical-info")):
            driver.click(selector)
            lab.check(driver.js(f"return document.getElementById('{target}').open"), "goal did not open its explanation")
        driver.js("document.querySelector('#reception-setup').open=true;return true")
        lab.check(driver.js("return document.querySelector('#begin-reception').disabled"), "unimplemented real reception is actionable")
        lab.check("常用の受付は開始できません" in driver.text("#reception-start-reason"), "real reception limitation missing")
        driver.click("#goal-ai")
        driver.click("#api-mode option[value='live']")
        lab.wait_for(lambda: not driver.js("return document.querySelector('#api-fields').hidden"), 3, "AI setup not visible")
        lab.check(driver.js("return document.querySelector('#api-check').disabled"), "incomplete configuration actionable")
        lab.check("利用キー" in driver.text("#api-check-reason"), "missing field not explained")
        driver.click("#api-details-link")
        lab.check(driver.js("return document.querySelector('#api-technical').open"), "missing detail remedy did not open settings")
        for selector, value in (("#api-key", "synthetic-foolproof-key"), ("#api-model", "chosen-local-model"),
                                ("#api-voice", "chosen-local-voice"), ("#api-elapsed", "30"), ("#api-usage", "60")):
            driver.fill(selector, value)
        driver.click("#api-backend option[value='client']")
        driver.click("#api-spec")
        driver.click("#api-live-consent")
        lab.wait_for(lambda: not driver.js("return document.querySelector('#api-check').disabled"), 3, "complete setup unavailable")
        driver.click("#api-check")
        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "prepared", 4, "public prepare failed")
        lab.check(driver.js("return document.querySelector('#api-key').value") == "", "submitted key not cleared")
        lab.check(driver.js("return document.querySelector('#api-start').disabled"), "unknown costs allowed a paid start")
        lab.check("再入力で解消するとは限りません" in driver.text("#api-start-reason"), "budget stop presented as an editable field : " + driver.text("#api-start-reason"))
        lab.check(server.setup.thread is None, "configuration started the runner")
        driver.click("#api-cancel")
        lab.wait_for(lambda: server.setup.snapshot()["phase"] == "idle", 4, "prepared settings not cancelled")
        for target in ("phone-setup", "api-panel", "reception-setup", "dots-try", "technical-info"):
            if driver.js(f"return document.getElementById('{target}').open"):
                driver.click(f"#{target}>summary")
        driver.js("const e=document.querySelector('#api-mode');e.value='mock';e.dispatchEvent(new Event('change'));return true")
        driver.click("#nav-reception")
        fixture_development_controls(driver, False)
        for width, name in ((1360, "desktop"), (390, "narrow"), (320, "320")):
            driver.viewport(width, 1000)
            driver.js("scrollTo(0,0);return true")
            lab.check(driver.js("return document.documentElement.scrollWidth<=innerWidth"), "initial view overflows")
            lab.check(not driver.js("return document.querySelector('#beginner-start').checkVisibility()"),
                      "PC-call check must use its separate settings entry")
            lab.check(driver.js("return document.querySelector('#nav-settings').checkVisibility()"),
                      "PC-call settings navigation is unavailable")
            lab.check(driver.js("return document.body.dataset.view==='reception' && !document.querySelector('#api-panel').checkVisibility()"), "settings dominate initial view")
            lab.check(driver.js("return !document.querySelector('#technical-info').open"), "technical details dominate initial view")
            lab.check("synthetic-foolproof-key" not in driver.js("return document.body.innerText"), "fixture key exposed")
            save_capture_exclusive(output / f"after-first-{name}.png", base64.b64decode(driver.call("/screenshot")))
            open_pc_call_confirmation(driver)
            lab.check(driver.js("return document.querySelector('#beginner-confirm').getBoundingClientRect().height>0 && document.documentElement.scrollWidth<=innerWidth"),
                      "public confirmation is hidden or overflows")
            lab.check(driver.js("return !document.querySelector('#beginner-terms').checked && !document.querySelector('#beginner-cost').checked && document.querySelector('#beginner-confirm-start').disabled"),
                      "confirmation bypassed explicit consent")
            confirmation = driver.text("#beginner-confirm")
            lab.check("料金はアプリ外" in confirmation and "期限" not in confirmation and
                      "300秒" not in driver.text("#beginner-call-conditions"),
                      "normal confirmation cost or timing guidance changed")
            lab.check(server.setup.thread is None, "opening confirmation started a runner")
            driver.click("#beginner-back")

        fixture_development_controls(driver)
        driver.js("document.querySelector('#technical-info').open=true;return true")
        before = sum(event["kind"] == "着信" for event in console.events)
        driver.js("document.querySelector('#start').click();return true")
        driver.js("document.querySelector('#start').click();return true")
        lab.wait_for(lambda: driver.text("#call-state") == "模擬AI応対", 15, "public nonbilling trial did not reach AI")
        lab.check(sum(event["kind"] == "着信" for event in console.events) == before + 1, "double click started two calls")
        lab.check(driver.js("return document.querySelector('#start').disabled"), "second start still enabled")
        lab.check("二重" in driver.text("#try-reason"), "double-start reason missing")
        driver.click("#nav-settings")
        if not driver.js("return document.querySelector('#api-panel').open"):
            driver.click("#api-panel>summary")
        lab.check(driver.js("return document.querySelector('#api-panel').open"), "active setup/cancellation route is inaccessible")
        driver.click("#api-panel>summary")
        driver.click("#nav-reception")
        driver.click("#handoff")
        lab.wait_for(lambda: "準備失敗" in driver.text("#handoff-status"), 5, "unprepared handoff not rejected")
        lab.check(driver.js("return document.querySelector('#handoff-status').checkVisibility()"), "handoff failure is hidden in technical details")
        lab.check("準備失敗" in driver.js("return document.querySelector('#call-panel').innerText"), "handoff failure not visible beside call controls")
        lab.check(driver.text("#call-state") == "模擬AI応対", "rejected preparation stopped AI")
        remedy = driver.text("#journey-next")
        lab.check("元のAI応対を維持" in remedy and "人相当へ模擬交代" in remedy and "「終話」" in remedy,
                  "handoff failure recovery guidance absent")
        lab.check(driver.js("return document.querySelector('#journey-next').checkVisibility() && document.querySelector('#human-audio > summary').checkVisibility() && !document.querySelector('#handoff').disabled && !document.querySelector('#hangup').disabled"),
                  "handoff recovery controls unavailable")
        lab.check("自分で対応する音声を準備" in driver.text("#human-audio > summary"), "handoff audio preparation entry absent")
        for width, name in ((1360, "desktop"), (390, "narrow")):
            driver.viewport(width, 1000)
            driver.js("document.querySelector('#call-panel').scrollIntoView();return true")
            lab.check(driver.js("const r=document.querySelector('#handoff-status').getBoundingClientRect();return r.top>=0&&r.bottom<=innerHeight"), "handoff failure outside call viewport")
            save_capture_exclusive(output / f"after-handoff-failure-{name}.png", base64.b64decode(driver.call("/screenshot")))
        driver.click("#example")
        lab.wait_for(lambda: driver.text("#field-callback") == "辞退", 4, "intake result not visible")
        driver.click("#correction")
        lab.wait_for(lambda: "確認待ち" in driver.text("#field-name"), 4, "correction state missing")
        driver.js("document.querySelector('#volume').value=0;document.querySelector('#volume').dispatchEvent(new Event('input'));return true")
        if not driver.js("return document.querySelector('#human-audio').open"):
            driver.click("#human-audio > summary")
        lab.check(not console.human.ready and console.call["ai"].active,
                  "opening handoff audio preparation changed the active route")
        driver.click("#synthetic")
        lab.wait_for(lambda: "準備済み" in driver.text("#audio-status"), 10, "synthetic handoff media not ready")
        driver.click("#handoff")
        lab.wait_for(lambda: driver.text("#call-state") == "模擬人間応対", 10, "prepared handoff not completed")
        lab.check("交代済み" in driver.text("#journey-state"), "human owner not prominent")
        ai = console.call["ai"]
        old_packets = ai.packets
        # Completed handoffs no longer show preparation controls. Simulate
        # this fixture browser losing its audio via the real release path.
        driver.js("releaseAudio();return true")
        lab.wait_for(lambda: "切断" in driver.text("#handoff-status"), 5, "human media disconnect missing")
        lab.check(driver.js("return document.querySelector('#handoff-status').checkVisibility()"), "human disconnect is hidden")
        lab.check("切断" in driver.text("#journey-state"), "disconnected human route presented as successful handoff")
        lab.check("終話" in driver.text("#journey-next"), "human disconnect remedy missing")
        lab.check(ai.packets == old_packets, "human media disconnect resumed AI")
        for width, name in ((1360, "desktop"), (390, "narrow")):
            driver.viewport(width, 1000)
            driver.js("document.querySelector('#call-panel').scrollIntoView();return true")
            lab.check(driver.js("return document.querySelector('#handoff-status').checkVisibility()"), "human disconnect not visible at public width")
            save_capture_exclusive(output / f"after-human-disconnect-{name}.png", base64.b64decode(driver.call("/screenshot")))
        driver.click("#hangup")
        lab.wait_for(lambda: driver.text("#call-state") == "終話", 8, "normal hangup failed")
        lab.check(console.summary["sip_bye_confirmed"], "normal terminal result unconfirmed")
        lab.check("終了" in driver.text("#journey-state"), "terminal summary not prominent")
        lab.check(not driver.js("return document.querySelector('#result').hidden"), "terminal result hidden")
        with patch.object(console, "prepare_media", side_effect=RuntimeError("synthetic startup failure")):
            driver.js("document.querySelector('#start').click();return true")
            lab.wait_for(lambda: driver.text("#call-state") == "媒体障害で終了", 8, "startup failure was not shown")
            lab.check("完了できません" in driver.text("#journey-state"), "failure not prominent")
            lab.check("確認" in driver.text("#journey-next"), "failure recovery instruction missing")
        lab.check(not list(console.workspace.glob("call-*")), "owned call resources remain")
    print("PASS: customer settings hide development controls; isolated development-control fixture checks forms, refusal, cancellation, mock calls, correction, handoff and failure recovery. No real API or microphone.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture-dir", type=Path, help="default: a new directory in the DenwaMate archive")
    args = parser.parse_args()
    archive = Path("/home/user/_archive/DenwaMate")
    output = (args.capture_dir or archive / "foolproof-ui" / f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}").resolve()
    if not output.is_relative_to(archive.resolve()):
        parser.error("captures must stay within the DenwaMate archive")
    output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    exercise(output)
    print(f"ELAPSED: {time.monotonic() - started:.3f}s")


if __name__ == "__main__":
    main()
