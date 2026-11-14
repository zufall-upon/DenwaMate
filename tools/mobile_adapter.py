"""Normalized event/lifecycle boundary; no Bluetooth or device operations."""
import re
import time


class MobileEvents:
    """Translate already-observed events to a small, explicit state machine."""
    transitions = {
        ("disconnected", "connected"): "idle",
        ("disconnected", "reconnected"): "idle",
        ("idle", "incoming"): "ringing",
        ("ringing", "answered"): "answered",
        ("answered", "audio-connected"): "audio-connected",
        ("audio-connected", "audio-disconnected"): "answered",
        ("ringing", "call-ended"): "idle",
        ("answered", "call-ended"): "idle",
        ("audio-connected", "call-ended"): "idle",
    }

    def __init__(self):
        self.state = "disconnected"
        self.generation = 0

    def event(self, event):
        if event == "disconnected" and self.state != "disconnected":
            self.state = "disconnected"
            self.generation += 1
            return self.snapshot()
        target = self.transitions.get((self.state, event))
        if target is None:
            raise ValueError("event is not valid in the current mobile state")
        self.state = target
        return self.snapshot()

    def snapshot(self):
        return {"state": self.state, "generation": self.generation,
                "interpretation": "synthetic normalized events only; no device or audio verified"}


class MobileCallBinding:
    """Bind already-observed identifiers to an existing common media session.

    This is not an HFP/AMI event collector or a phone dialer. In local tests the
    media session remains synthetic SIP; labeling an event Mobile changes none
    of that evidence. A lost session cannot be revived by a reconnect event.
    """
    def __init__(self, mobile, console, call_record_id, channel_id, generation, *, media_ready=False):
        if (not isinstance(channel_id, str) or
                not re.fullmatch(r"Mobile/[A-Za-z0-9_-]{1,64}-[0-9A-Fa-f]{4,16}", channel_id)):
            raise ValueError("explicit normalized Mobile channel ID required")
        if type(generation) is not int or generation < 0 or generation != mobile.generation:
            raise ValueError("stale mobile connection generation")
        if mobile.state != "audio-connected" or media_ready is not True:
            raise ValueError("correlated call and prepared media observation required")
        with console.lock:
            call = console.call
            if (not call or call["call_record_id"] != call_record_id or call.get("mobile_binding") or
                    not call["ai"].active or not call["ai"].packets):
                raise ValueError("current, healthy, unbound common media session required")
            self.mobile, self.console, self.call = mobile, console, call
            self.call_record_id, self.channel_id, self.generation = call_record_id, channel_id, generation
            self.media_state, self.call_state, self.owner = "observed", "channel-active-observed", "ai"
            self.last_media_observation = time.monotonic()
            self.reason = None
            self.gate_confirmed = None
            self.local_resources_released = False
            call["mobile_binding"] = self

    @property
    def healthy(self):
        return (not self.local_resources_released and self.media_state == "observed" and self.mobile.generation == self.generation and
                self.mobile.state == "audio-connected" and self.call_state == "channel-active-observed")

    def snapshot(self):
        return {"call_record_id": self.call_record_id, "asterisk_channel_id": self.channel_id,
                "bound_generation": self.generation, "connection_generation": self.mobile.generation,
                "control_state": "disconnected" if self.mobile.state == "disconnected" else "connected-observed",
                "call_state": self.call_state,
                "media_state": "released" if self.local_resources_released and self.media_state == "observed" else self.media_state,
                "owner": "none" if self.local_resources_released else self.owner,
                "local_resources_released": self.local_resources_released,
                "common_media_last_observed_monotonic": self.last_media_observation,
                "reason": self.reason, "local_media_gate_confirmed": self.gate_confirmed,
                "cellular_call_continuity": "unconfirmed", "cellular_call_end": "unconfirmed",
                "phone_local_audio_restored": "unconfirmed",
                "interpretation": "normalized observations + common engine only; not HFP/SCO verification"}

    def event(self, event, *, call_record_id, channel_id, generation):
        console = self.console
        with console.lock:
            if (console.call is not self.call or call_record_id != self.call_record_id or
                    channel_id != self.channel_id or type(generation) is not int or generation != self.generation):
                raise ValueError("event does not identify the bound call/channel/generation")
            if event not in {"audio-disconnected", "disconnected", "channel-ended"}:
                raise ValueError("reconnect/audio-ready cannot revive a gated call; prepare a fresh session")
            if event != "channel-ended" and self.mobile.generation != self.generation:
                raise ValueError("retired mobile connection generation")
            if event == "audio-disconnected":
                self.mobile.event("audio-disconnected")
            elif event == "disconnected":
                self.mobile.event("disconnected")
            elif (self.mobile.generation == self.generation and
                  self.mobile.state in {"ringing", "answered", "audio-connected"}):
                # A delayed terminal owns this channel's resources, not a call
                # already observed on a newer control connection.
                self.mobile.event("call-ended")
            self.call_state = "channel-ended-observed" if event == "channel-ended" else "continuity-unconfirmed"
            self.media_state, self.owner, self.reason = "lost", "none", event
            # Gate immediately, not after a possibly pending handoff action.
            console.gate_mobile_media(self)
        if event == "channel-ended":
            with console.action_lock:
                if console.call is self.call:
                    console.finish("mobile-channel-ended")
        return self.snapshot()
