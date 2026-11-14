"""CLI-only Live trial over the existing Rust/Asterisk loopback SIP engine.

The caller and optional human endpoint are synthetic. No HGW, Bluetooth,
microphone, public HTTP listener, transcript logging or persistent audio.
"""
import queue
import struct
import tempfile
import threading
import time
from pathlib import Path

import poc_server as app


class SyntheticHuman:
    """Consume PCM and send a 900 Hz test signal, not Worklet playback/hearing."""
    def __init__(self, peer):
        self.peer, self.owner = peer, object()
        self.stopped = threading.Event()
        peer.attach(self.owner, "trial-synthetic")
        with peer.lock:
            peer.ready = True
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        position = 0
        while not self.stopped.is_set():
            started = time.monotonic()
            with self.peer.lock:
                epoch = self.peer.epoch
                self.peer.reset_ack.set()
            pcm = struct.pack("<160h", *app.lab.tone(900, 160, position))
            position += 160
            self.peer.input(struct.pack("!I", epoch) + pcm)
            while True:
                try:
                    packet = self.peer.outputs.get_nowait()
                except queue.Empty:
                    break
                with self.peer.lock:
                    if struct.unpack("!I", packet[:4])[0] == self.peer.epoch:
                        # Historical protocol field: consumed synthetic PCM,
                        # never an assertion that a person or Worklet played it.
                        self.peer.played += 1
            self.stopped.wait(max(0, started + 0.02 - time.monotonic()))

    def close(self):
        self.stopped.set()
        self.thread.join(timeout=1)
        self.peer.detach(self.owner)


class TrialConsole(app.Console):
    public_mock_only = False

    def __init__(self, workspace, factory, model, voice):
        self.factory, self.model, self.voice = factory, model, voice
        self.live_mode = True
        self.trial_peer = None
        super().__init__(workspace)

    def opening_note(self):
        return "単回Live媒体試験。電話側は合成loopback SIPのみ。実API利用には本人の許可が必要です。"

    def transport_mode(self):
        return "runner-injected"

    def make_peer(self, scenario, mode):
        self.trial_peer = app.LiveMediaPeer(adapter_factory=self.factory, wait_started=False,
                                           model=self.model, voice=self.voice)
        return self.trial_peer

    def ai_label(self, mode, scenario):
        return "単回runnerのLive接続。認識・会話品質・聴取は別評価。"

    def ai_event_kind(self):
        return "Live媒体試験"

    def human_observation_note(self):
        return "合成人相当の双方向媒体処理を観測。Worklet再生・人の聴取ではありません。"

    def result_interpretation(self):
        return "loopback SIPの合成媒体試験。実電話・意味理解・人の聴取品質の合格ではありません。"


def run_media(args, key, connector, *, stop_event=None, observer=None):
    """Same entrypoint for a future authorized connector and injected local tests.

    observer is an in-process read-only test/measurement hook, not a second UI.
    No output PCM or transcripts are included in the returned public receipt.
    """
    start = time.monotonic()
    deadline = start + args.max_elapsed
    media_deadline = deadline - min(1, args.max_elapsed / 4)
    stop_event = stop_event if stop_event is not None else threading.Event()
    result = {"mode": "live", "media_mode": "loopback-sip", "reason": "error",
              "finalization": "unconfirmed", "usage_seconds": None,
              "output_audio_bytes": 0, "monetary_cap_guaranteed": False,
              "handoff": "not-requested", "sip_bye_confirmed": False,
              "interpretation": "synthetic SIP/media only; no recognition or human hearing verdict"}
    runs = app.lab.PRIVATE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    adapter, watchdog, control, human, console = None, None, None, None, None
    connected = False
    failure = threading.Event()
    key_box = [key]
    del key

    def abort():
        if console is not None:
            console.cancel.set()
        if adapter is not None and hasattr(adapter.transport, "abort"):
            adapter.transport.abort()

    def factory():
        nonlocal adapter, connected, watchdog
        if connected or not key_box or time.monotonic() >= media_deadline or stop_event.is_set():
            raise RuntimeError("single connection unavailable or trial already stopped")
        connected = True
        adapter = connector(api_key=key_box.pop(), allow_network=True,
                            open_timeout=min(5, max(0.001, media_deadline - time.monotonic())))
        watchdog = threading.Timer(max(0, deadline - time.monotonic()), abort)
        watchdog.daemon = True
        watchdog.start()
        return adapter

    def launch(operation):
        def work():
            with console.action_lock:
                if console.cancel.is_set():
                    return
                try:
                    operation()
                except InterruptedError:
                    if not console.cancel.is_set():
                        failure.set()
                except Exception:
                    failure.set()  # No raw key, header, transcript or exception.
        thread = threading.Thread(target=work)
        thread.start()
        return thread

    with tempfile.TemporaryDirectory(prefix="live-sip-trial-", dir=runs) as directory:
        try:
            console = TrialConsole(Path(directory), factory, args.model, args.voice)
            if time.monotonic() >= media_deadline:
                result["reason"] = "elapsed-limit"
                return result
            if stop_event.is_set():
                result["reason"] = "interrupted"
                return result
            if args.synthetic_human:
                human = SyntheticHuman(console.human)
            control = launch(lambda: console.start_call("speech"))
            handoff_requested = False
            result["reason"] = "elapsed-limit"
            while time.monotonic() < media_deadline:
                if observer:
                    observer("poll", console)
                if stop_event.is_set():
                    result["reason"] = "interrupted"
                    break
                peer = console.trial_peer
                if failure.is_set():
                    result["reason"] = "startup-fault" if console.call is None else "control-fault"
                    break
                if peer is not None:
                    if peer.ai.usage_seconds is not None and peer.ai.usage_seconds >= args.max_usage_seconds:
                        result["reason"] = "usage-limit"
                        break
                    if peer.route_error:
                        result["reason"] = "media-fault"
                        break
                if not control.is_alive():
                    if console.call is None:
                        result["reason"] = "media-fault" if console.state == "fault" else "call-ended"
                        break
                    if (args.handoff_after is not None and not handoff_requested and
                            time.monotonic() - start >= args.handoff_after and console.state == "mock-ai"):
                        handoff_requested = True
                        control = launch(console.handover)
                    if handoff_requested and console.state == "human":
                        result["handoff"] = "synthetic-human-media"
                    elif handoff_requested and console.state == "mock-ai":
                        result["handoff"] = "preparation-failed-ai-maintained"
                    elif console.state == "handoff-failed":
                        result["handoff"] = "post-switch-unconfirmed-ai-gated"
                stop_event.wait(0.01)
        except KeyboardInterrupt:
            result["reason"] = "interrupted"
        except Exception:
            result["reason"] = "error"
        finally:
            key_box.clear()
            try:
                if console is not None:
                    console.cancel.set()
                    # Gate before potentially slow SIP/process cleanup.
                    if console.trial_peer is not None:
                        console.trial_peer.gate()
                    if control is not None:
                        control.join(timeout=20)
                        if control.is_alive():
                            abort()
                            for process in list(console.pending_processes):
                                console.terminate(process)
                            control.join(timeout=5)
                        if control.is_alive():
                            raise RuntimeError("trial control did not stop")
                    if observer:
                        observer("stopping", console)
                    with console.action_lock:
                        console.finish("local-bye")
                    if console.summary:
                        result["identifiers"] = dict(console.summary["identifiers"])
                        result["sip_bye_confirmed"] = console.summary["sip_bye_confirmed"]
                        result["call_end_reason"] = console.summary["end_reason"]
                        result["media_observation"] = console.summary["media_observation"]
                        media = console.summary["human_media"]
                        result["synthetic_human_frames"] = {"received": media["to_browser"],
                                                            "sent": media["from_browser"],
                                                            "processed_not_played": media["played_frames"]}
                    peer = console.trial_peer
                    if peer is not None:
                        result["captured_input_frames"] = peer.packets
                        result["input_frames_sent"] = peer.input_sent
                        result["input_dropped"] = peer.input_dropped
                        result["input_cleared"] = peer.input_cleared
                        result["output_audio_bytes"] = peer.output_audio_bytes
                        result["output_to_bridge_bytes"] = peer.output_to_bridge_bytes
            except Exception:
                result["reason"] = "cleanup-unconfirmed"
            finally:
                try:
                    if human is not None:
                        human.close()
                    if console is not None:
                        if control is None or not control.is_alive():
                            console.close()
                        else:
                            console.human.close()
                    if adapter is not None:
                        # Startup may fail before a peer is assigned.
                        if console is None or console.trial_peer is None:
                            adapter.close(timeout=max(0, deadline - time.monotonic()))
                        result["usage_seconds"] = adapter.usage_seconds
                        result["finalization"] = "closed" if adapter.finalized else "unconfirmed"
                except Exception:
                    abort()
                    result["reason"] = "cleanup-unconfirmed"
                finally:
                    if watchdog is not None:
                        watchdog.cancel()
                        watchdog.join(timeout=1)
                    result["connection_attempts"] = int(connected)
                    elapsed = time.monotonic() - start
                    result["elapsed_seconds"] = round(elapsed, 3)
                    result["elapsed_limit_exceeded"] = elapsed > args.max_elapsed
    return result
