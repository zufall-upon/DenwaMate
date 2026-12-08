"""Bounded loopback AMI transport and single-call admission dialplan.

No discovery, reconnect, shell actions or device operations. Callers own the
private PBX and must keep channel identity separate from cellular call state.
"""
import queue
import os
from pathlib import Path
import socket
import threading
import uuid


INCOMING_CONTEXTS = {"Local": "denwamate-local-in", "Mobile": "denwamate-mobile-in",
                     "PJSIP": "denwamate-sip-in"}


def verify_owned_manager(pid, port):
    descriptors = set()
    for path in Path(f"/proc/{pid}/fd").iterdir():
        try: descriptors.add(os.readlink(path))
        except FileNotFoundError: pass
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        fields = line.split()
        address, number = fields[1].split(":")
        if int(number, 16) == port and fields[3] == "0A" and f"socket:[{fields[9]}]" in descriptors:
            if address != "0100007F": raise ValueError("owned AMI must listen on literal loopback")
            return
    raise ValueError("AMI listener is not owned by this private PBX")


class AMI:
    def __init__(self, port, username, secret):
        self.socket = socket.create_connection(("127.0.0.1", port), timeout=2)
        self.socket.settimeout(0.1)
        self.stopped = threading.Event()
        self.events = queue.Queue(maxsize=256)
        self.lock = threading.Lock()
        self.requests = threading.Lock()
        self.pending = {}
        self.fault = None
        self.thread = threading.Thread(target=self.receive, daemon=True)
        self.thread.start()
        try:
            response = self.action("Login", Username=username, Secret=secret, Events="on")
            if response.get("Response") != "Success":
                raise RuntimeError("private AMI login refused")
        except BaseException:
            self.close()
            raise

    def receive(self):
        buffer = b""
        try:
            while not self.stopped.is_set():
                try:
                    data = self.socket.recv(8192)
                except socket.timeout:
                    continue
                if not data:
                    raise EOFError("private AMI disconnected")
                buffer += data
                if len(buffer) > 262144:
                    raise ValueError("AMI buffer limit exceeded")
                while b"\r\n\r\n" in buffer:
                    raw, buffer = buffer.split(b"\r\n\r\n", 1)
                    packet = {}
                    for line in raw.decode("utf-8", errors="replace").split("\r\n"):
                        if ":" in line:
                            key, value = line.split(":", 1)
                            packet[key.strip()] = value.strip()
                    # Async events (notably OriginateResponse) can also carry
                    # Response/ActionID. They must not consume the synchronous
                    # Action reply slot or overflow its single-result queue.
                    if "Response" in packet and "Event" not in packet:
                        with self.lock:
                            waiting = self.pending.get(packet.get("ActionID"))
                        if waiting is not None:
                            waiting.put_nowait(packet)
                    elif packet.get("Event") in {"UserEvent", "Hangup", "Registry", "OriginateResponse"}:
                        self.events.put_nowait(packet)
        except (OSError, EOFError, ValueError, queue.Full):
            if not self.stopped.is_set():
                self.fault = "AMI disconnected, malformed or bounded queue exhausted"
        finally:
            self.stopped.set()

    def action(self, name, timeout=2, **fields):
        packet = {"Action": name, "ActionID": str(uuid.uuid4()), **fields}
        for key, value in packet.items():
            if not isinstance(key, str) or not isinstance(value, str) or any(c in key + value for c in "\r\n\x00"):
                raise ValueError("invalid AMI header")
        with self.requests:
            if self.stopped.is_set():
                raise OSError("AMI is closed")
            waiting = queue.Queue(maxsize=1)
            with self.lock:
                self.pending[packet["ActionID"]] = waiting
            try:
                self.socket.sendall(("\r\n".join(f"{k}: {v}" for k, v in packet.items()) + "\r\n\r\n").encode())
                try:
                    return waiting.get(timeout=timeout)
                except queue.Empty:
                    raise TimeoutError("private AMI action not confirmed") from None
            finally:
                with self.lock:
                    self.pending.pop(packet["ActionID"], None)

    def variable(self, channel, variable):
        result = self.action("Getvar", Channel=channel, Variable=variable)
        return result.get("Value") if result.get("Response") == "Success" else None

    def drain(self):
        result = []
        while True:
            try:
                result.append(self.events.get_nowait())
            except queue.Empty:
                return result

    def close(self):
        self.stopped.set()
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()
        self.thread.join(timeout=2)


def admission_dialplan(audio_port, call_record_id, generation, context, ring_seconds=None, aliases=()):
    """One prepared call, shared by the supported real channel technologies.

    ring_seconds (PJSIP fixed line only) keeps the call ringing that long
    before answering, so that a person who picks up the house phone first
    takes the call; the gateway then cancels this extension's ringing.
    """
    if (type(audio_port) is not int or not 1 <= audio_port <= 65535 or
            type(generation) is not int or generation < 1 or
            context not in INCOMING_CONTEXTS.values()):
        raise ValueError("invalid single-call admission profile")
    if ring_seconds is not None and (context != INCOMING_CONTEXTS["PJSIP"] or type(ring_seconds) is not int or
                                     not 1 <= ring_seconds <= 60):
        raise ValueError("invalid fixed-line ring delay")
    if (not isinstance(aliases, tuple) or (context != INCOMING_CONTEXTS["PJSIP"] and aliases) or
            not all(isinstance(alias, str) and alias.isdigit() and 1 <= len(alias) <= 2 for alias in aliases)):
        raise ValueError("invalid fixed-line extension alias")
    for value in (call_record_id,):
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError("canonical UUID required")
    sip_header = ",SipCallId: ${CHANNEL(pjsip,call-id)}" if context == INCOMING_CONTEXTS["PJSIP"] else ""
    alias = " exten => 100,1,Goto(s,1)\n" if sip_header else ""
    # Some gateways address the extension number instead of the contact user.
    alias += "".join(f" exten => {value},1,Goto(s,1)\n" for value in aliases)
    # Fixed line: if the AI's audio route ends without an explicit hang-up, the
    # call stays connected (silent) until the caller, the person or a handoff
    # ends it. AIがエラーで止まっても電話は切らない.
    keep = " same => n,Wait(36000)\n" if ring_seconds is not None else ""
    ringing = (f""" same => n,UserEvent(DenwaMateRinging,CallRecordId: {call_record_id},ChannelUniqueid: ${{UNIQUEID}}{sip_header})
 same => n,Ringing()
 same => n,Wait({ring_seconds})
""" if ring_seconds is not None else "")
    # REGISTER can advertise the contact before the controller subscribes to
    # AMI. Keep that valid early INVITE unanswered until its event can be read.
    admission = (f""" exten => s,1,Set(DENWAMATE_READY_WAITS=0)
 same => n(wait-receiver),GotoIf($["${{GLOBAL(DENWAMATE_RECEIVER_READY)}}" = "{call_record_id}"]?receiver-ready)
 same => n,Wait(0.02)
 same => n,Set(DENWAMATE_READY_WAITS=$[${{DENWAMATE_READY_WAITS}}+1])
 same => n,GotoIf($[${{DENWAMATE_READY_WAITS}}<750]?wait-receiver)
 same => n,Hangup()
 same => n(receiver-ready),Set(DENWAMATE_CALL_ID={call_record_id})
{ringing}""" if sip_header else f" exten => s,1,Set(DENWAMATE_CALL_ID={call_record_id})\n")
    return f"""[{context}]
{alias}{admission} same => n,Set(DENWAMATE_GENERATION={generation})
 same => n,Set(DENWAMATE_AUDIO_UUID=${{UUID()}})
 same => n,Answer()
 same => n,NoOp(DENWAMATE_ANSWER_MS=${{STRFTIME(,,%s%3q)}})
 same => n,UserEvent(DenwaMateIncoming,CallRecordId: {call_record_id},AudioUUID: ${{DENWAMATE_AUDIO_UUID}},Generation: {generation},ChannelName: ${{CHANNEL(name)}},ChannelUniqueid: ${{UNIQUEID}},Technology: ${{CHANNEL(channeltype)}},ContextName: ${{CONTEXT}}{sip_header})
 same => n,AudioSocket(${{DENWAMATE_AUDIO_UUID}},127.0.0.1:{audio_port})
{keep} same => n,Hangup()
"""
