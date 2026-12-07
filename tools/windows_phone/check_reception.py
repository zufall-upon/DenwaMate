"""Windows process -> WSL installed Local/Rust reception -> same process.

Isolated nonbilling connector. No external account, phone or recorded audio.
"""
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from types import SimpleNamespace
from websockets.sync.client import connect
from phone_peer import PhonePeer
from worker_link import OwnedWorker


# Desk options (synthetic worker only; never evidence of a real phone call):
#   --remote-end        the far side hangs up first (worker reports an ended call)
#   --answer-wait=N     unanswered delay sent with the phone settings (1-60 s)
#   --ai-error[=NAME]   the AI reception fails during an answered call: the call
#                       is never hung up; the person is told and it is recorded
REMOTE_END = "--remote-end" in sys.argv[2:]
#   --proxy             OpenAI Responses gpt-6-luna: every answered call is offered
#                       the text proxy without choosing it beforehand (v0.2.18)
#   --reconnect         the first Live connection is lost mid-call; the call's one
#                       replacement connection goes through the phone connector
PROXY = "--proxy" in sys.argv[2:]
RECONNECT = "--reconnect" in sys.argv[2:]
ANSWER_WAIT = next((int(a.split("=", 1)[1]) for a in sys.argv[2:] if a.startswith("--answer-wait=")), None)


# NAME: (synthetic worker call, how the reception stops, expected result, worker exit)
# The synthetic worker exits 99 whenever the failed reception's call was ended.
AI_ERRORS = {
    # (a) Moved to the phone before this PC ever had the audio: indistinguishable
    # from the answered call's first state.
    "moved-unseen": ("preready", "none", "left-connected", 5),
    # (b) "Answer myself" pressed, and the AI fails while the person side prepares.
    "fails-while-taking-over": ("live", "handover", "left-connected", 5),
    "take-over-not-prepared": ("live", "handover-failed", "left-connected", 5),
    # (c) A call the AI is plainly receiving (audio on this PC): still never ended.
    "ai": ("live", "ai", "left-connected", 5),   # the AI side closes mid-call
    "gap": ("gap", "none", "left-connected", 5),  # phone audio stops reaching WSL
    "connect": ("live", "connect", "left-connected", 5),  # the AI never connects
    "moved-mid-call": ("user", "none", "left-connected", 5),
    "already-ended": ("gone", "ai", "already-ended", 20),
    "state-unknown": ("unknown", "ai", "state-unknown", 5),
    "user-stop": ("live", "cancel", None, 0),    # the person's stop is no failure
}


def take_over(setup, live, children, *, prepared):
    """Answer myself, with the AI failing while the person side prepares."""
    from check_incoming import lab
    console=setup.current
    lab.wait_for(lambda:console.state=="mock-ai",20,"reception never became answerable")
    def prepare(timeout=2):
        live.close()
        if prepared:
            # Slow preparation: the failed reception is judged inside it.
            lab.wait_for(lambda:children[0].poll() is not None,40,"worker was not released while preparing")
        return prepared
    console.human.prepare=prepare
    def run():
        try:
            console.handover()
        except (OSError, ValueError, AssertionError, InterruptedError):
            pass  # The failed reception may already have removed the old route.
    thread=threading.Thread(target=run,daemon=True)
    thread.start()
    thread.join(timeout=45)
    assert not thread.is_alive(), "take-over did not return"


def ai_error(exe, name):
    """Windows synthetic call -> installed reception -> failure -> call left, person told."""
    from unittest.mock import patch
    from check_incoming import app, lab, trial, BoundedWebSocketTransport
    from check_api_setup import settings
    import live_trial
    from api_budget import BudgetLedger
    from windows_phone.normal_policy import NormalWorker
    call, stop, expected, exit_code = AI_ERRORS[name]
    private=Path(os.environ["DENWAMATE_PRIVATE"]).resolve()
    real=(Path.home()/"_temp/DenwaMate").resolve()
    if private==real or real in private.parents or not private.is_dir():
        raise ValueError("isolated test root required")
    live=app.LoopbackLiveServer()
    attempts=[]
    def connector(**options):
        assert options["api_key"]=="synthetic-key"
        attempts.append(True)
        if stop=="connect":
            raise OSError("synthetic AI connection refused")
        ai=app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
        ai.transport=BoundedWebSocketTransport(ai.transport)
        return ai
    children=[]
    class FixtureWorker(NormalWorker):
        def launch(self, seconds, call_seconds):
            child=subprocess.Popen([exe,"reception-fault-"+call],stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0)
            children.append(child)
            return child
    try:
        with tempfile.TemporaryDirectory(dir=private/"runs") as temp:
            mock=app.Console(Path(temp))
            try:
                port=lab.reserve_port(socket.SOCK_STREAM)
                history=trial.ReceptionHistory(Path(temp)/"history")
                with patch.object(live_trial.OpenAILiveAdapter,"connect_authorized",side_effect=connector), \
                        app.run_server(mock,port,setup_key_store=SimpleNamespace(exists=lambda:False,close=lambda:None),
                                       setup_history_store=history) as server:
                    server.setup.budget_ledger=BudgetLedger(Path(temp)/"synthetic-budget")
                    server.setup.phone_worker_factory=FixtureWorker("fixture-only",())
                    server.setup.headset_switch=None  # Never switch the real headset.
                    threading.Thread(target=server.serve_forever,daemon=True).start()
                    with connect(f"ws://127.0.0.1:{port}/setup",origin=f"http://127.0.0.1:{port}",proxy=None) as ui:
                        token=json.loads(ui.recv(timeout=3))["token"]
                        def request(action,**kw):
                            ui.send(json.dumps(dict(action=action,token=token,**kw)))
                            reply=json.loads(ui.recv(timeout=3))
                            assert reply["ok"], (action, reply.get("result"))
                            return reply
                        config=settings(source="external-pcm",external_audio_consent=True,backend="client",
                                        backend_model="",backend_consent=False,elapsed=60,usage=60)
                        del config["external_audio_consent"]
                        config.update(source="windows-phone",phone_audio_consent=True,phone_cost_consent=True)
                        nonce=request("prepare",settings=config)["preparation_nonce"]
                        request("start",nonce=nonce)
                        if stop in {"ai","cancel","handover","handover-failed"}:
                            def flowing():
                                if server.setup.phase=="finished":
                                    raise RuntimeError("reception ended early: "+repr(server.setup.result))
                                caller=getattr(server.setup.current,"local_caller",None)
                                return caller and caller.external_counts["output_forwarded"]>=55
                            lab.wait_for(flowing,25,"no reception output")
                            if stop=="ai":
                                live.close()
                            elif stop=="cancel":
                                request("cancel",nonce=nonce)
                            else:
                                take_over(server.setup, live, children, prepared=stop=="handover")
                        def tray():
                            with urllib.request.urlopen(f"http://127.0.0.1:{port}/tray-status",timeout=3) as reply:
                                return json.load(reply)
                        lab.wait_for(lambda:server.setup.phase=="finished",60,"failed reception did not finish")
                        snapshot=server.setup.snapshot()
                        rows=history.read()
                        report={"result":snapshot["result"],"phone_hangup":snapshot.get("phone_hangup"),
                                "error":snapshot["phone_session_error"],
                                "worker_exit":[c.poll() for c in children],
                                "history":[{k:r.get(k) for k in ("end_reason","end_status","phone_hangup")} for r in rows]}
                        print("AIERROR",name,json.dumps(report,ensure_ascii=False,default=str),flush=True)
                        assert len(children)==1 and children[0].poll()!=99, "the failed reception's call was ended"
                        assert children[0].poll()==exit_code, ("worker call outcome",children[0].poll(),snapshot["phone_hangup"])
                        left=tray()["left_call"]
                        if expected in {"left-connected","state-unknown"}:
                            assert left and left["result"]==expected and set(left)=={"id","result"}, ("tray notice",left)
                        else:
                            assert left is None, ("unexpected tray notice",left)
                        if expected is None:
                            assert snapshot["phone_hangup"] is None
                            assert all("phone_hangup" not in r for r in rows)
                            # The person's stop leaves the phone call up: the screen
                            # must not call it ended (12/07 display fix).
                            assert snapshot["result"].get("phone_call_ended") is False, snapshot["result"]
                        else:
                            assert snapshot["phone_hangup"]["result"]==expected, "hang-up result"
                            assert snapshot["phone_hangup"]["recorded"] is True, "hang-up not recorded"
                            assert snapshot["result"]["phone_hangup"]==expected
                            assert [r.get("phone_hangup") for r in rows]==[expected], "history lacks hang-up result"
                    live.close()
            finally:
                mock.close()
    finally:
        live.close()
    print("AI reception failure:", name, "->", expected or "stopped by the person", "(call not ended)")


def main(exe, selection=False, missing_end=False, auto=False, human=False, inherited=False, production=False, long_call=False):
    from check_incoming import app, lab, trial, BoundedWebSocketTransport
    from check_api_setup import settings
    private=Path(os.environ["DENWAMATE_PRIVATE"]).resolve()
    real=(Path.home()/"_temp/DenwaMate").resolve()
    if private==real or real in private.parents or not private.is_dir():
        raise ValueError("isolated test root required")
    live=app.LoopbackLiveServer()
    attempts=[]
    receipts={}
    dropped=[]
    def connector(**options):
        nonlocal live
        assert options["api_key"]=="synthetic-key"
        replacing=bool(dropped) and len(attempts)==1
        if selection and not replacing:
            session=server.setup.phone_session
            assert session is not None and session.connection_claimed and session.admitted.is_set()
            rows=ledger_rows()
            assert len(rows)==len(attempts)+1 and rows[-1]["status"]=="pending"
            assert not ledger.phone_standby_allowed()
            with server.setup.lock:
                try: session.claim_connection()
                except ValueError: pass
                else: raise AssertionError("duplicate connection claim")
        if attempts:
            live.close()
            live=app.LoopbackLiveServer()
        attempts.append(True)
        send=live.engine.send
        def observe(message):
            event=json.loads(message)
            item=event.get("item") or {}
            if item.get("type")=="function_call_output":
                receipts[item["call_id"]]=json.loads(item["output"])
            return send(message)
        live.engine.send=observe
        ai=app.OpenAILiveAdapter.connect_local(f"ws://127.0.0.1:{live.port}/v1/live/sessions")
        ai.transport=BoundedWebSocketTransport(ai.transport)
        return ai
    try:
        with tempfile.TemporaryDirectory(dir=private/"runs") as temp:
            mock=app.Console(Path(temp))
            try:
                port=lab.reserve_port(socket.SOCK_STREAM)
                from unittest.mock import patch
                from contextlib import nullcontext
                import live_trial
                assert not production or selection
                boundary=patch.object(live_trial.OpenAILiveAdapter,"connect_authorized",side_effect=connector) if production else nullcontext()
                with boundary, app.run_server(mock,port,setup_connector=None if production else connector,
                                    setup_key_store=SimpleNamespace(exists=lambda:False,close=lambda:None),
                                    setup_history_store=trial.ReceptionHistory(Path(temp)/"history")) as server:
                    server.setup.budget_ledger=SimpleNamespace(snapshot=lambda:{"allowed":False})
                    if selection:
                        from api_budget import BudgetLedger
                        ledger=BudgetLedger(Path(temp)/"synthetic-budget")
                        if production: server.setup.budget_ledger=ledger
                        else: server.setup.phone_test_ledger=ledger
                        def ledger_rows():
                            return ledger._locked(False,lambda _,data,active:list(data["attempts"]),external=True)
                    launches=[]
                    def launch(wait=None,duration=None):
                        launches.append(1)
                        mode="reception-ended" if selection and not missing_end else "reception"
                        if selection and auto and len(launches)==1+int(human):
                            mode="reception-finish-unconfirmed" if missing_end else "reception-finish"
                        if REMOTE_END and len(launches)==1:
                            mode="reception-remote-end"
                        if human and len(launches)==1:
                            mode="not-admitted-cannot"
                        if "--blocked-route" in sys.argv[2:]:
                            mode="blocked-route"
                        if "--stop-unconfirmed" in sys.argv[2:]:
                            mode="stop-unconfirmed"
                        if human and len(launches)==2:
                            assert not attempts and not server.setup.history_store.read() and server.setup.current is None
                            assert not ledger_rows()
                        if inherited:
                            from unittest.mock import patch
                            from windows_phone import package_status as pkg
                            # Substitute only the synthetic child at the verified
                            # launcher boundary. No registration, device or AI.
                            win=subprocess.check_output(["wslpath","-w",exe],text=True).strip()
                            script=pkg._RUN+"""
$ErrorActionPreference='Stop'
$q=([Console]::In.ReadLine() | ConvertFrom-Json)
if (!$q.standby -or !$q.check -or $q.seconds -ne %d -or $q.stream_ms -ne %d) {exit 63}
$code=Invoke-PipeWorker '%s' '%s'
exit $code
""" % (30 if long_call else 20,75000 if long_call else 35000,win.replace("'","''"),mode)
                            with patch.object(pkg,"_QUERY",script):
                                return pkg.RegisteredWorker().launch(wait,duration)
                        return subprocess.Popen([exe,mode],stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0)
                    if selection:
                        if production:
                            from windows_phone.normal_policy import NormalWorker
                            class NormalFixtureWorker(NormalWorker):
                                def launch(self, seconds, call_seconds):
                                    return launch(seconds, call_seconds)
                            server.setup.phone_worker_factory = NormalFixtureWorker("fixture-only", ())
                        elif inherited:
                            from windows_phone.package_status import RegisteredWorker
                            class TestWorker(RegisteredWorker):
                                def launch(self,seconds,call_seconds):return launch(seconds,call_seconds)
                            server.setup.phone_worker_factory=TestWorker()
                        else:
                            server.setup.phone_worker_factory=launch
                    # Never switch the real headset from a desk check.
                    server.setup.headset_switch = None
                    threading.Thread(target=server.serve_forever,daemon=True).start()
                    with connect(f"ws://127.0.0.1:{port}/setup",origin=f"http://127.0.0.1:{port}",proxy=None) as ui:
                        token=json.loads(ui.recv(timeout=3))["token"]
                        nonce=None
                        def request(action,**kw):
                            nonlocal nonce
                            if selection and action == "cancel":
                                kw["nonce"] = nonce
                            if selection and action=="start-test":
                                if production:
                                    action="start"
                                kw["nonce"]=nonce
                            ui.send(json.dumps(dict(action=action,token=token,**kw)))
                            reply=json.loads(ui.recv(timeout=3))
                            if not reply["ok"]:raise RuntimeError("setup request rejected: "+action)
                            if selection and action=="prepare":
                                if production:
                                    assert not reply["test_backend"] and reply["budget"]["mode"]=="phone-user-operation"
                                nonce=reply["preparation_nonce"]
                        config=settings(source="external-pcm",external_audio_consent=True,backend="client",
                                        backend_model="",backend_consent=False,elapsed=20,usage=60)
                        if auto or PROXY:
                            config.update(backend="responses",backend_model="gpt-6-luna",backend_consent=True)
                        if long_call:
                            config["elapsed"]=60
                        if selection:
                            config["source"]="windows-phone"
                            del config["external_audio_consent"]
                            config["phone_audio_consent"]=True
                            external_only=dict(config,phone_cost_consent=True,external_audio_consent=True)
                            del external_only["phone_audio_consent"]
                            for invalid in (config,external_only,dict(config,phone_cost_consent=True,phone_audio_consent=False),
                                            dict(config,phone_cost_consent=True,browser_audio=True),
                                            dict(config,phone_cost_consent=True,managed_audio=True)):
                                ui.send(json.dumps(dict(action="prepare",token=token,settings=invalid)))
                                assert not json.loads(ui.recv(timeout=3))["ok"] and not launches and not attempts
                            config["phone_cost_consent"]=True
                            if ANSWER_WAIT is not None: config["phone_answer_wait"]=ANSWER_WAIT
                        assert "private_proxy" not in config
                        offered=[]
                        if PROXY:
                            original_run=server.setup._run
                            def recording_run(args,*rest,**options):
                                offered.append(args.incoming_private_proxy)
                                return original_run(args,*rest,**options)
                            server.setup._run=recording_run
                        request("prepare",settings=config)
                        assert not launches
                        if production:
                            for wrong in ({"action":"start","nonce":"stale"},{"action":"start-test","nonce":nonce}):
                                ui.send(json.dumps(dict(token=token,**wrong)))
                                assert not json.loads(ui.recv(timeout=3))["ok"] and not ledger_rows()
                        request("start-test")
                        if "--stop-unconfirmed" in sys.argv[2:]:
                            lab.wait_for(lambda:server.setup.snapshot()["windows_phone_waiting"],5,"Cannot standby missing")
                            assert server.setup.current is None and not attempts and not ledger_rows()
                            request("cancel")
                            lab.wait_for(lambda:server.setup.phase=="finished",10,"unconfirmed cleanup missing")
                            assert server.setup.result["reason"]=="cleanup-unconfirmed"
                            assert server.setup.result["finalization"]=="unconfirmed"
                            assert server.setup.phone_session is not None
                            assert not server.setup.snapshot()["windows_phone_waiting"]
                            assert not attempts and not ledger_rows() and not server.setup.history_store.read()
                            print("stop with unconfirmed cleanup remains owned; no call or reservation")
                            return
                        if human:
                            lab.wait_for(lambda:server.setup.snapshot()["windows_phone_waiting"],5,"Cannot standby missing")
                            assert server.setup.phase=="starting" and server.setup.current is None
                            assert not attempts and not ledger_rows() and not server.setup.history_store.read()
                        if "--blocked-route" in sys.argv[2:]:
                            lab.wait_for(lambda:server.setup.phase=="finished",10,"route denial missing")
                            assert server.setup.result["reason"]=="phone-route-unavailable"
                            assert not attempts and not ledger_rows() and not server.setup.history_store.read()
                            assert len(launches)==1 and server.setup.phone_session is None
                            print("unavailable route: no answer, connection, save or restart")
                            return
                        def caller_ready():
                            if server.setup.phase=="finished":
                                raise RuntimeError("caller ended before readiness: "+repr(server.setup.result))
                            return server.setup.current and getattr(server.setup.current,"local_caller",None)
                        lab.wait_for(caller_ready,10,"caller missing")
                        console=server.setup.current
                        binding={"call_record_id":console.call_record_id,"connection_generation":console.generation}
                        if selection:
                            from websockets.exceptions import ConnectionClosed
                            first_cap=server.setup.phone_capability
                            with connect(f"ws://127.0.0.1:{port}/external-caller",origin=f"http://127.0.0.1:{port}",proxy=None) as foreign:
                                foreign.send(json.dumps({"type":"external-pcm",**binding}))
                                try: foreign.recv(timeout=2)
                                except ConnectionClosed: pass
                                else: raise AssertionError("unowned peer admitted to phone call")
                        def current():
                            return (server.setup.current is console and console.generation==binding["connection_generation"]
                                    and console.call_record_id==binding["call_record_id"])
                        owner=None if selection else OwnedWorker(launch())
                        errors=[]
                        def media():
                            try: owner.run(PhonePeer(port,binding,current),time.monotonic()+25)
                            except Exception as exc:errors.append(type(exc).__name__)
                        thread=threading.Thread(target=media)
                        if not selection: thread.start()
                        try:
                            lab.wait_for(lambda:any(lab.strength(struct.unpack("<160h",x),530)>2000
                                                    for _,x in list(live.engine.inputs)),12,"no native input in reception")
                            lab.wait_for(lambda:console.local_caller.external_counts["output_forwarded"]>=55,
                                         7,"no reception output")
                            if PROXY:
                                # No choice was made before the call; it is offered now.
                                proxy=console.status()["private_proxy"]
                                assert proxy["selected"] and proxy["available"], proxy
                            if RECONNECT:
                                first=live
                                dropped.append(True)
                                threading.Thread(target=first.abort,daemon=True).start()
                                lab.wait_for(lambda:len(attempts)==2 and live is not first,10,"no replacement Live connection")
                                lab.wait_for(lambda:len(live.engine.inputs)>0,10,"caller audio not reaching the new session")
                            if selection and REMOTE_END:
                                try: lab.wait_for(lambda:len(server.setup.history_store.read())>=1,25,"remote end: history missing")
                                except AssertionError:
                                    sess=server.setup.phone_session
                                    cal=console.local_caller
                                    print("STUCKH",json.dumps({"phase":server.setup.phase,"result":server.setup.result,"cstate":getattr(console,"state",None),"call":console.call is not None,"remote_ended":getattr(cal,"remote_ended",None),"hangup_sent":getattr(cal,"remote_hangup_sent",None),"ext_failed":cal.external_failed,"gated":cal.external_gated,"session":None if sess is None else {"finished":sess.finished.is_set(),"error":getattr(sess,"error",None),"trace":getattr(sess,"trace",None)}},default=str,ensure_ascii=False)[:2500],flush=True)
                                    raise
                                try: lab.wait_for(lambda:len(launches)>=2,25,"remote end: standby not resumed")
                                except AssertionError:
                                    sess=server.setup.phone_session
                                    print("STUCK",json.dumps({"phase":server.setup.phase,"result":server.setup.result,
                                        "session":None if sess is None else {"finished":sess.finished.is_set(),"failed":sess.failed,"error":getattr(sess,"error",None),
                                        "outcome":getattr(sess.owner,"outcome",None),"exit":getattr(sess.owner,"exit_confirmed",None),"completed":getattr(sess.owner,"completed",None),"trace":getattr(sess,"trace",None)},
                                        "summary":getattr(console,"summary",None),"state":getattr(console,"state",None),"history":server.setup.history_store.read()[-1:]},default=str,ensure_ascii=False)[:3000])
                                    raise
                                rows=server.setup.history_store.read()
                                caller=console.local_caller
                                # Where the caller's audio went is kept with the call:
                                # the worker's own counts and the WSL reader's.
                                audio=rows[-1].get("phone_audio")
                                assert audio and audio["worker"] and audio["wsl"], audio
                                assert audio["wsl"]["received"]>0 and audio["wsl"]["sent"]>0, audio
                                assert audio["worker"]["frames_sent"]>=audio["wsl"]["received"], audio
                                assert audio["output"] and audio["output"]["received"]>=audio["output"]["sent"], audio
                                if PROXY:
                                    # The standby's next call (the synthetic worker admits
                                    # one at once) is offered the proxy too.
                                    lab.wait_for(lambda:len(offered)>=2,20,"second call of the standby missing")
                                    assert offered[:2]==[True,True], offered
                                if RECONNECT:
                                    recovery=(rows[-1].get("media_diagnostic") or {}).get("live_recovery")
                                    assert recovery and recovery["result"]=="reconnected", rows[-1].get("media_diagnostic")
                                    assert len(attempts)==2 and rows[-1]["end_reason"]!="media-fault", rows[-1]
                                print("REMOTE",json.dumps({"history":len(rows),"end_reason":rows[-1].get("end_reason"),
                                      "end_status":rows[-1].get("end_status"),"launches":len(launches),
                                      "external_failed":caller.external_failed,"fault":caller.first_external_fault is not None,
                                      "session_error":server.setup.snapshot().get("phone_session_error"),
                                      "phase":server.setup.phase,"attempts":len(attempts),
                                      "external_counts":dict(caller.external_counts)},default=str))
                                # The WSL output pacer must keep up with Asterisk's 20 ms
                                # frames; a drifting schedule overflows the 8-frame queue.
                                assert caller.external_counts["output_overflow"] <= 1, "WSL output pacing fell behind"
                                return
                            if selection:
                                caller=console.local_caller
                                if long_call:
                                    after=time.monotonic()+31
                                    lab.wait_for(lambda:time.monotonic()>=after or server.setup.phase=="finished",
                                                 32,"duration observation unavailable")
                                    if server.setup.phase=="finished":
                                        raise AssertionError("early finish: "+str(server.setup.result.get("reason")))
                                    count=caller.external_counts["input_forwarded"]
                                    lab.wait_for(lambda:caller.external_counts["input_forwarded"]>count,2,
                                                 "new input after 30 seconds missing")
                                assert caller.phone_closing_ack
                                assert console.pc_fixed_reception()
                                with caller.external_lock:
                                    unsent=caller.request_fixed_closing()
                                    caller.cancel_fixed_closing(unsent)
                                    assert caller.fixed_closing_message() is None and caller.clear_fixed_closing(unsent)
                                first=caller.request_fixed_closing()
                                lab.wait_for(lambda:caller.fixed_closing_state(first)=="playing",2,"closing not playing")
                                # Hold only this call's incoming interruption ACK.
                                # Its arrival proves cancel was sent; the receipt alone
                                # must not free the token until the server records it.
                                reached,release=threading.Event(),threading.Event()
                                reply=caller.fixed_closing_reply
                                def delayed(token,state):
                                    if token==first and state=="interrupted":
                                        reached.set()
                                        if not release.wait(2):return False
                                    return reply(token,state)
                                caller.fixed_closing_reply=delayed
                                try:
                                    caller.cancel_fixed_closing(first)
                                    assert reached.wait(2)
                                    assert not reply(unsent,"interrupted") and not reply(first,"played")
                                    assert not caller.clear_fixed_closing(first)
                                    try: caller.request_fixed_closing()
                                    except ValueError: pass
                                    else: raise AssertionError("replacement started before interruption acknowledgment")
                                finally:
                                    release.set()
                                    del caller.fixed_closing_reply
                                lab.wait_for(lambda:caller.clear_fixed_closing(first),2,"native interruption unconfirmed")
                                last=caller.request_fixed_closing()
                                assert last!=first
                                lab.wait_for(lambda:caller.fixed_closing_state(last)=="played",3,"closing write unconfirmed")
                                assert caller.clear_fixed_closing(last)
                                if auto:
                                    engine=live.engine
                                    engine.stop.set()
                                    if engine.thread: engine.thread.join(1)
                                    engine.emit({"type":"session.delegation.created","delegation":{"id":"fictional","target":"responses"}})
                                    def respond(event):
                                        engine.emit({"type":"response.event","delegation_id":"fictional","event":event})
                                    respond({"type":"response.created","response":{"id":"fictional-response"}})
                                    def propose(tag,field,op,value,revision,quote,version=None):
                                        args=dict(field=field,operation=op,value=value,revision=revision,evidence=quote,
                                                  question="",context_version=version)
                                        respond({"type":"response.output_item.done","item":{"type":"function_call",
                                            "call_id":tag,"name":"record_reception_update","arguments":json.dumps(args)}})
                                        lab.wait_for(lambda:tag in receipts,4,"missing tool receipt: "+tag)
                                        return receipts[tag]
                                    for field,value in (("name","架空の水野"),("purpose","架空の予約確認")):
                                        quote=value+"です"
                                        engine.emit({"type":"session.input_transcript.delta","delta":quote,"start_ms":1,"end_ms":2})
                                        assert propose(field,field,"set",value,0,quote)["status"]=="applied"
                                    quote="以上です"
                                    engine.emit({"type":"session.input_transcript.delta","delta":quote,"start_ms":1,"end_ms":2})
                                    context=propose("context","purpose","review","",1,quote)["context"]
                                    review=propose("review","purpose","review","",1,quote,context["version"])
                                    assert review["status"]=="applied"
                                    finish=propose("finish","purpose","finish","",1,quote,review["context"]["version"])
                                    assert finish.get("reception_complete") is True
                                    lab.wait_for(lambda:getattr(console,"phone_finish_receipt",None),8,
                                                 "receiver did not confirm closing")
                                    assert console.phone_finish_receipt[:2]==(binding["call_record_id"],binding["connection_generation"])
                                    assert console.phone_finish_receipt[2] not in (first,last)
                        finally:
                            if not auto:
                                try: request("cancel")
                                except RuntimeError:
                                    if not REMOTE_END: raise
                                    import traceback; traceback.print_exc()
                            if not selection: thread.join(8)
                        if not selection and (errors or thread.is_alive() or not owner.completed or owner.outcome!="stopped"):
                            raise RuntimeError("native reply or retirement unconfirmed")
                        if not auto or missing_end:
                            lab.wait_for(lambda:server.setup.phase=="finished",15,"reception not finished")
                            result=server.setup.snapshot()["result"]
                            assert result["channel_end_confirmed"]
                            assert len(server.setup.history_store.read())==1 and attempts==[True]
                            # A stop or a far-side hang-up is no reception failure.
                            assert server.setup.snapshot()["phone_hangup"] is None
                            if not missing_end:
                                # The screen and the history show the caller-audio counts.
                                assert result.get("history_saved") is True, result
                                audio=server.setup.snapshot()["phone_last_audio"]
                                assert audio and audio["recorded"] is True and audio["wsl"]["sent"]>0, audio
                                assert server.setup.history_store.read()[0].get("phone_audio")=={
                                    k:audio[k] for k in ("version","worker","wsl","output")}, audio
                                # The AI's voice to the phone is counted on its way through WSL.
                                assert audio["version"]==2 and audio["output"]["received"]>0, audio
                        if auto:
                            def saved_first():
                                return [row for row in server.setup.history_store.read()
                                        if row["call_record_id"]==binding["call_record_id"]]
                            lab.wait_for(lambda:bool(saved_first()),5,"completed reception not saved")
                            row,=saved_first()
                            assert row["end_reason"]=="reception-complete"
                            assert (row["fields"]["name"]["value"],row["fields"]["purpose"]["value"])==(
                                "架空の水野","架空の予約確認")
                        if missing_end:
                            assert server.setup.phone_session.owner.completed and not server.setup.phone_session.owner.phone_ended
                            assert [r["status"] for r in ledger_rows()]==["pending"] and not ledger.phone_standby_allowed()
                            assert result["finalization"]=="unconfirmed" and server.setup.phone_session is not None
                            lab.wait_for(lambda:not server.setup.thread.is_alive(),3,"reaper active")
                            ui.send(json.dumps(dict(action="reset",token=token)))
                            assert not json.loads(ui.recv(timeout=3))["ok"] and launches==[1]
                            print("missing phone end: reset refused after one save")
                            return
                        if not auto:
                            assert result["finalization"]=="closed", (result, server.setup.snapshot()["phone_session_error"])
                            if selection:
                                assert len(launches)==1+int(human) and server.setup.phone_session is None and server.setup.phone_capability is None
                            lab.wait_for(lambda:not server.setup.thread.is_alive(),3,"reaper active")
                            request("reset")
                            assert server.setup.phase=="idle"
                        if selection:
                            if not auto:
                                request("prepare",settings=config)
                                request("start-test")
                            lab.wait_for(lambda:server.setup.current and server.setup.current is not console and
                                         server.setup.current.local_caller,10,"next caller missing")
                            second=server.setup.current
                            assert second.call_record_id!=binding["call_record_id"]
                            assert first_cap and first_cap!=server.setup.phone_capability
                            with connect(f"ws://127.0.0.1:{port}/external-caller",origin=f"http://127.0.0.1:{port}",proxy=None) as stale:
                                stale.send(json.dumps({"type":"external-pcm","phone_capability":first_cap,**binding}))
                                try: stale.recv(timeout=2)
                                except ConnectionClosed: pass
                                else: raise AssertionError("retired phone peer admitted")
                            lab.wait_for(lambda:second.local_caller.external_counts["output_forwarded"]>=55,12,
                                         "next reply missing")
                            ui.close()  # Owner disconnect, no explicit cancel.
                            lab.wait_for(lambda:server.setup.phase=="finished",15,"owner disconnect did not retire call")
                            rows=server.setup.history_store.read()
                            assert len(rows)==2 and {r["call_record_id"] for r in rows}=={console.call_record_id,second.call_record_id}
                            assert len(launches)==2+int(human) and attempts==[True,True], "unexpected attempt count"
                            assert server.setup.phone_session is None, "second worker cleanup unconfirmed"
                            assert [r["status"] for r in ledger_rows()]==["finished","finished"]
                            # Simulate a prior process that died with an active intent.
                            # A new owner with fresh consent cannot launch even one worker.
                            ledger.begin("synthetic",None)
                            with connect(f"ws://127.0.0.1:{port}/setup",origin=f"http://127.0.0.1:{port}",proxy=None) as ui:
                                token=json.loads(ui.recv(timeout=3))["token"]
                                lab.wait_for(lambda:not server.setup.thread.is_alive(),3,"reaper active")
                                request("reset")
                                request("prepare",settings=config)
                                if production:
                                    ui.send(json.dumps(dict(token=token,action="start",nonce=nonce)))
                                    assert not json.loads(ui.recv(timeout=3))["ok"] and len(launches)==2+int(human)
                                    print("normal start: pending intent refused before worker launch")
                                    return
                                request("start-test")
                                lab.wait_for(lambda:server.setup.phase=="finished",4,"budget denial missing")
                                assert server.setup.result["reason"]=="price-or-settings-unavailable"
                                assert len(launches)==2+int(human) and len(attempts)==2
            finally:
                mock.close()
    finally:
        live.close()
    if auto:
        print("one start, two synthetic calls: confirmed rearm, separate histories, disconnect stopped standby")
    else:
        print("explicit reception start, reply, stop, history and reset passed")


if __name__=="__main__":
    errors=[a for a in sys.argv[2:] if a=="--ai-error" or a.startswith("--ai-error=")]
    if errors:
        for name in (errors[0].split("=",1)[1],) if "=" in errors[0] else AI_ERRORS:
            ai_error(sys.argv[1],name)
        sys.exit(0)
    main(sys.argv[1],"--selection" in sys.argv[2:],"--missing-end" in sys.argv[2:],"--auto" in sys.argv[2:],"--human-first" in sys.argv[2:],"--inherited" in sys.argv[2:],"--production" in sys.argv[2:],"--long" in sys.argv[2:])
