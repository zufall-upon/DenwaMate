#!/usr/bin/env python3
"""Fixed-line wizard and standby in isolated Firefox against a local mock gateway.

No real HGW, call or paid API: the gateway is check_fixed_line.MockGateway and
the Live connection is a local loopback server patched over the connector.
"""
import sys
sys.dont_write_bytecode = True
from contextlib import ExitStack
import socket
import time
from unittest.mock import patch

import check_poc as lab
import poc_server as app
from check_fixed_line import HGW, RECEIVER, MockGateway
from check_foolproof_ui import fixture, wizard_step
from fixed_line import FixedLineStore
from live_transport import BoundedWebSocketTransport


def main():
    with ExitStack() as stack:
        gateway = MockGateway()
        stack.callback(gateway.close)
        lives = []
        def fake_connect(**options):
            assert options["api_key"] == "synthetic-key"
            live = app.LoopbackLiveServer("prompt")
            lives.append(live)
            stack.callback(live.close)
            adapter = app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
            adapter.transport = BoundedWebSocketTransport(adapter.transport)
            return adapter
        stack.enter_context(patch.object(app.OpenAILiveAdapter, "connect_authorized", side_effect=fake_connect))
        _, server, driver = stack.enter_context(fixture())
        setup = server.setup
        setup.key_store.save("synthetic-key")
        run = setup.key_store.directory.parent
        setup.fixed_line_store = FixedLineStore(run / "fixed-line-private", allow_loopback=True)
        stack.callback(setup.fixed_line_store.close)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind((RECEIVER, 0))
            sip_port = sock.getsockname()[1]
        setup.fixed_line_network = {"registrar_port": gateway.port, "local_address": RECEIVER, "sip_port": sip_port,
                                    "rtp_port": 20000 + (lab.reserve_port(socket.SOCK_DGRAM) % 18000) * 2,
                                    "expiration": 15}
        def enabled(id_):
            return driver.js(f"const e=document.getElementById('{id_}');return e.checkVisibility() && !e.disabled")
        def click(id_):
            lab.wait_for(lambda: enabled(id_), 10, "control unavailable: " + id_)
            driver.js(f"document.getElementById('{id_}').scrollIntoView({{block:'center'}});return true")
            driver.click("#" + id_)
        def page():
            return driver.js("return document.documentElement.outerHTML")
        lab.wait_for(lambda: "保存済み" in driver.text("#beginner-key"), 10, "fixture key unavailable")

        wizard_step(driver, "1/6", "着信の相手を選ぶ")
        assert driver.js("return document.querySelector('#wizard-line-fixed').checked")
        click("wizard-next")
        wizard_step(driver, "2/6", "電話に出るAIを選ぶ")
        click("wizard-next")
        wizard_step(driver, "3/6", "AIのキーを入れる")
        click("wizard-next")
        wizard_step(driver, "4/6", "固定電話（ひかり電話のルーター）の設定")
        guide = driver.text("#wizard-hgw-guide")
        for words in ("優先着信ポート", "無効", "内線設定", "ユーザID", "着信設定", "一緒に"):
            assert words in guide, words
        assert driver.js("return document.querySelector('#wizard-next').disabled"), "empty settings allowed next"
        driver.fill("#wizard-hgw-address", HGW)
        driver.fill("#wizard-hgw-extension", "3")
        driver.fill("#wizard-hgw-user", "fixture-user")
        driver.fill("#wizard-hgw-password", "wrong-password")
        click("wizard-next")
        # A refused registration is shown on the same screen.
        lab.wait_for(lambda: "断りました" in driver.text("#wizard-hgw-check"), 30, "rejected registration not shown")
        wizard_step(driver, "4/6", "固定電話（ひかり電話のルーター）の設定")
        assert driver.js("return document.querySelector('#wizard-hgw-password').value") == ""
        driver.fill("#wizard-hgw-password", "fixture-password")
        click("wizard-next")
        lab.wait_for(lambda: driver.text("#wizard-progress") == "5/6", 30, "registered settings did not move on")
        wizard_step(driver, "5/6", "同意と料金の確認")
        assert setup.snapshot()["fixed_line"]["check"]["state"] == "registered"
        assert "fixture-password" not in page() and "wrong-password" not in page()
        assert setup.thread is None and not lives
        click("wizard-consent")
        click("wizard-next")
        wizard_step(driver, "6/6", "待受を始める")
        assert "固定電話の着信を待ちます" in driver.text("#wizard-start-lead")
        driver.js("document.querySelector('#wizard-advanced').open=true;return true")
        driver.fill("#wizard-answer-wait", "2")
        click("wizard-next")
        lab.wait_for(lambda: setup.snapshot()["fixed_line"]["status"]["state"] == "registered" and
                     gateway.contact_port() == sip_port, 20, "standby did not register")
        lab.wait_for(lambda: "固定電話の着信を待っています" in driver.text("#journey-state"), 10,
                     "fixed-line standby not shown: " + driver.text("#journey-state"))
        for number in (1, 2):
            call = gateway.invite()
            gateway.ringing(call)
            gateway.answered(call, 12)
            assert call["answered_at"] - call["invited_at"] >= 1.9
            lab.wait_for(lambda: len(lives) == number and len(lives[-1].engine.inputs) >= 5, 20,
                         f"call {number}: caller audio did not reach the AI")
            gateway.bye(call)
            lab.wait_for(lambda: setup.snapshot()["fixed_line"]["status"]["state"] == "registered", 30,
                         f"call {number}: standby did not return")
            lab.wait_for(lambda: "固定電話の着信を待っています" in driver.text("#journey-state"), 10,
                         f"call {number}: waiting view not shown again")
        call = gateway.invite()
        gateway.ringing(call)
        gateway.cancel(call)
        lab.wait_for(lambda: "本人が出ました" in driver.text("#phone-availability") or
                     setup.snapshot()["fixed_line"]["status"]["person_answered"] == 1, 10, "person-first not recorded")
        assert len(lives) == 2
        assert "fixture-password" not in page()
        click("beginner-stop")
        lab.wait_for(lambda: setup.snapshot()["phase"] == "finished", 20, "standby did not stop")
        print("PASS: fixed-line wizard (rejected then registered check), standby, 2 AI calls, person-first, stop")


if __name__ == "__main__":
    main()