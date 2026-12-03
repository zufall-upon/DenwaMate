#!/usr/bin/env python3
"""Non-billing loopback integration: real Asterisk, Rust, synthetic SIP/RTP peers."""
import math
from collections import deque
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import threading
import time
import uuid
import wave

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = Path(os.environ.get("DENWAMATE_PRIVATE", "/home/user/_temp/DenwaMate")).absolute()
RUNTIME = Path(os.environ.get("DENWAMATE_RUNTIME", PRIVATE / ".sortie-env/runtime")).absolute()
RUSTC = RUNTIME / "usr/lib/rust-1.93/bin/rustc"
ASTERISK = RUNTIME / "usr/sbin/asterisk"
MODULES = RUNTIME / "usr/lib/x86_64-linux-gnu/asterisk/modules"
ENV = {**os.environ, "LD_LIBRARY_PATH": str(RUNTIME / "usr/lib/x86_64-linux-gnu")}
LOG = PRIVATE / "logs/check_poc.log"


def check(condition, detail):
    if not condition:
        raise AssertionError(detail)


def reserve_port(kind):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def ulaw_encode(sample):
    sign = 0x80 if sample < 0 else 0
    value = min(abs(sample), 32635) + 132
    exponent = max(0, min(7, value.bit_length() - 8))
    mantissa = (value >> (exponent + 3)) & 15
    return (~(sign | (exponent << 4) | mantissa)) & 255


def ulaw_decode(byte):
    code = (~byte) & 255
    value = (((code & 15) << 3) + 132) << ((code >> 4) & 7)
    return -(value - 132) if code & 128 else value - 132


def tone(frequency, count, start=0, amplitude=9000):
    return [round(amplitude * math.sin(2 * math.pi * frequency * (start + i) / 8000)) for i in range(count)]


def strength(samples, frequency):
    if not samples:
        return 0
    real = sum(v * math.cos(2 * math.pi * frequency * i / 8000) for i, v in enumerate(samples))
    imag = sum(v * math.sin(2 * math.pi * frequency * i / 8000) for i, v in enumerate(samples))
    return 2 * math.hypot(real, imag) / len(samples)


def similarity(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
    return dot / norm if norm else 0


class Peer:
    def __init__(self, frequency):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.1)
        self.frequency = frequency
        self.packets = []
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    @property
    def port(self):
        return self.sock.getsockname()[1]

    def run(self):
        position = 0
        while not self.stop.is_set():
            try:
                data, address = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            self.packets.append((time.monotonic(), data))
            samples = tone(self.frequency, len(data) // 2, position)
            position += len(samples)
            self.sock.sendto(struct.pack("<" + "h" * len(samples), *samples), address)

    def samples(self, after=0, before=float("inf")):
        return [value for t, data in list(self.packets) if after <= t <= before
                for value in struct.unpack("<" + "h" * (len(data) // 2), data)]

    def close(self):
        self.stop.set()
        self.thread.join(timeout=1)
        self.sock.close()


class RtpCaller:
    def __init__(self, sock, target, source=None):
        self.sock, self.target = sock, target
        self.source = source
        self.source_lock = threading.Lock()
        self.sock.settimeout(0.05)
        self.stop = threading.Event()
        self.paused = threading.Event()
        self.received = []
        # Bounded synthetic-only timing trace for matching RTP to the mock WS.
        self.sent = deque(maxlen=1000)
        self.threads = [threading.Thread(target=self.send, daemon=True),
                        threading.Thread(target=self.receive, daemon=True)]
        for thread in self.threads:
            thread.start()

    def send(self):
        seq, timestamp = 1, 0
        start = time.monotonic()
        while not self.stop.is_set():
            if self.paused.is_set():
                before = time.monotonic()
                self.stop.wait(0.02)
                start += time.monotonic() - before
                continue
            with self.source_lock:
                samples = self.source.take(160) if self.source else tone(530, 160, timestamp)
            audio = bytes(ulaw_encode(x) for x in samples)
            packet = struct.pack("!BBHII", 0x80, 0, seq & 65535, timestamp & 0xffffffff, 0x12345678) + audio
            self.sent.append((time.monotonic(), timestamp, audio))
            self.sock.sendto(packet, self.target)
            seq += 1
            timestamp += 160
            self.stop.wait(max(0, start + (seq - 1) * 0.02 - time.monotonic()))

    def restart_source(self):
        with self.source_lock:
            if self.source:
                self.source.reset()

    def receive(self):
        while not self.stop.is_set():
            try:
                packet, _ = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(packet) < 12 or packet[0] >> 6 != 2 or (packet[1] & 127) != 0:
                continue
            offset = 12 + 4 * (packet[0] & 15)
            if packet[0] & 0x10 and len(packet) >= offset + 4:
                offset += 4 + 4 * struct.unpack("!H", packet[offset+2:offset+4])[0]
            self.received.append((time.monotonic(), [ulaw_decode(x) for x in packet[offset:]]))

    def samples(self, after=0, before=float("inf")):
        return [x for t, samples in list(self.received) if after <= t <= before for x in samples]

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(timeout=1)
        self.sock.close()


def send_control(port, command):
    with socket.create_connection(("127.0.0.1", port), timeout=2) as sock:
        sock.sendall((command + "\n").encode())
        return sock.makefile("r", encoding="utf-8").readline().strip()


def audiosocket_dialplan(audio_port, call_id, context="poc", extension="100"):
    return f"""[{context}]
 exten => {extension},1,Answer()
 same => n,NoOp(DENWAMATE_ANSWER_MS=${{STRFTIME(,,%s%3q)}})
 same => n,AudioSocket({call_id},127.0.0.1:{audio_port})
 same => n,Hangup()
"""


def config(run, sip_port, rtp_port, audio_port):
    run = Path(run).absolute()
    for directory in ("etc", "var", "db", "run", "log", "spool", "cache", "data"):
        (run / directory).mkdir()
    shutil.copytree(RUNTIME / "usr/share/asterisk/documentation", run / "data/documentation")
    (run / "etc/asterisk.conf").write_text(f"""[directories]
astetcdir => {run}/etc
astmoddir => {MODULES}
astvarlibdir => {run}/var
astdbdir => {run}/db
astkeydir => {run}/var
astdatadir => {run}/data
astagidir => {run}/data
astspooldir => {run}/spool
astrundir => run
astlogdir => {run}/log
astcachedir => {run}/cache
astsbindir => {RUNTIME}/usr/sbin
[options]
verbose = 3
nofork = yes
nocolor = yes
""")
    modules = ["res_sorcery_config", "res_sorcery_memory", "res_sorcery_astdb",
               "res_pjproject", "res_pjsip", "res_pjsip_session", "res_pjsip_pubsub", "res_pjsip_endpoint_identifier_ip",
               "res_pjsip_sdp_rtp", "res_rtp_asterisk", "chan_pjsip", "codec_ulaw", "format_wav",
               "pbx_config", "func_strings", "app_playback", "res_audiosocket", "app_audiosocket"]
    (run / "etc/modules.conf").write_text("[modules]\nautoload=no\nnoload=chan_mobile.so\n" + "".join(f"load={m}.so\n" for m in modules))
    (run / "etc/pjsip.conf").write_text(f"""[transport-local]
type=transport
protocol=udp
bind=127.0.0.1:{sip_port}
[caller]
type=endpoint
transport=transport-local
context=poc
disallow=all
allow=ulaw
direct_media=no
media_address=127.0.0.1
bind_rtp_to_media_address=yes
[caller-identify]
type=identify
endpoint=caller
match=127.0.0.1/32
""")
    (run / "etc/rtp.conf").write_text(f"[general]\nrtpstart={rtp_port}\nrtpend={rtp_port+20}\n")
    (run / "etc/extensions.conf").write_text(audiosocket_dialplan(audio_port, "19d48151-af44-4cc7-8dc2-da92dbcc4c91"))


def start_asterisk(run, log):
    # Keep the Unix control socket name bounded even when the private root is
    # long. The relative astrundir belongs to this one private PBX workspace.
    return subprocess.Popen([str(ASTERISK), "-f", "-C", str(Path(run).absolute() / "etc/asterisk.conf")],
                            stdout=log, stderr=subprocess.STDOUT, env=ENV, cwd=run)


def sip_message(method, sip_port, local_port, call_id, branch, to, cseq, body=""):
    uri = f"sip:100@127.0.0.1:{sip_port}"
    headers = [f"{method} {uri} SIP/2.0", f"Via: SIP/2.0/UDP 127.0.0.1:{local_port};branch={branch};rport",
               "Max-Forwards: 70", 'From: "Synthetic" <sip:caller@127.0.0.1>;tag=denwa',
               f"To: {to}", f"Call-ID: {call_id}", f"CSeq: {cseq} {method}",
               f"Contact: <sip:caller@127.0.0.1:{local_port}>"]
    if body:
        headers.append("Content-Type: application/sdp")
    headers += [f"Content-Length: {len(body.encode())}", "", body]
    return "\r\n".join(headers).encode()


def wait_for(predicate, timeout, message):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.03)
    raise AssertionError(message)


def require_loopback_udp(pid, port):
    # Verify the actual Asterisk-owned socket, not just the intended config.
    descriptors = set()
    for path in Path(f"/proc/{pid}/fd").iterdir():
        try:
            descriptors.add(os.readlink(path))
        except FileNotFoundError:
            pass
    for line in Path("/proc/net/udp").read_text().splitlines()[1:]:
        parts = line.split()
        address, number = parts[1].split(":")
        if int(number, 16) == port and f"socket:[{parts[9]}]" in descriptors:
            check(address == "0100007F", f"Asterisk UDP port {port} is not loopback: {address}")
            return
    raise AssertionError(f"Asterisk UDP socket not found for port {port}")


def start_sip(sip_port, media, cancel=None, observation=None):
    sip = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sip.bind(("127.0.0.1", 0))
    sip.settimeout(0.5)
    local_port = sip.getsockname()[1]
    call_id = f"{uuid.uuid4()}@127.0.0.1"
    branch = "z9hG4bK" + uuid.uuid4().hex
    to = f"<sip:100@127.0.0.1:{sip_port}>"
    body = (f"v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=DenwaMate synthetic\r\nc=IN IP4 127.0.0.1\r\n"
            f"t=0 0\r\nm=audio {media.getsockname()[1]} RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\na=sendrecv\r\n")
    invite = sip_message("INVITE", sip_port, local_port, call_id, branch, to, 1, body)
    target = ("127.0.0.1", sip_port)
    deadline, last_send = time.monotonic() + 12, 0
    while time.monotonic() < deadline:
        if cancel is not None and cancel.is_set():
            sip.close()
            raise InterruptedError("test stop requested")
        if time.monotonic() - last_send > 1:
            sip.sendto(invite, target)
            last_send = time.monotonic()
        try:
            response = sip.recv(65535).decode("utf-8", errors="replace")
        except socket.timeout:
            continue
        if response.startswith("SIP/2.0 200") and re.search(r"(?im)^CSeq:\s*1 INVITE", response):
            if observation is not None:
                observation["answer_ms"] = time.time_ns() // 1_000_000
            to_match = re.search(r"(?im)^To:\s*(.+)\r?$", response)
            media_match = re.search(r"(?m)^m=audio (\d+)", response)
            check(to_match and media_match, "INVITE 200 missing To/SDP audio")
            to = to_match.group(1).strip()
            ack = sip_message("ACK", sip_port, local_port, call_id, "z9hG4bK" + uuid.uuid4().hex, to, 1)
            sip.sendto(ack, target)
            return sip, local_port, call_id, to, int(media_match.group(1))
        if re.match(r"SIP/2.0 [456]", response):
            raise AssertionError("INVITE rejected: " + response.splitlines()[0])
    sip.close()
    raise AssertionError("INVITE timed out")


def sip_bye(sip, local_port, call_id, to, sip_port):
    bye = sip_message("BYE", sip_port, local_port, call_id, "z9hG4bK" + uuid.uuid4().hex, to, 2)
    sip.sendto(bye, ("127.0.0.1", sip_port))
    end = time.monotonic() + 4
    while time.monotonic() < end:
        try:
            response = sip.recv(65535).decode("utf-8", errors="replace")
        except socket.timeout:
            continue
        if response.startswith("SIP/2.0 200") and re.search(r"(?im)^CSeq:\s*2 BYE", response):
            return
    raise AssertionError("BYE did not receive 200 OK")


def integration(binary, run):
    sip_port, audio_port, control_port = reserve_port(socket.SOCK_DGRAM), reserve_port(socket.SOCK_STREAM), reserve_port(socket.SOCK_STREAM)
    # Asterisk uses an even RTP port and an adjacent RTCP port.
    rtp_port = 20000 + (reserve_port(socket.SOCK_DGRAM) % 18000) * 2
    ai, human = Peer(660), Peer(900)
    media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    media.bind(("127.0.0.1", 0))
    config(run, sip_port, rtp_port, audio_port)
    processes, caller, sip = [], None, None
    try:
        bridge = subprocess.Popen([str(binary), str(audio_port), str(control_port), str(ai.port), str(human.port), str(ROOT / "fixtures/greeting.wav")],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        processes.append(bridge)
        check(bridge.stdout.readline().strip() == "READY", "Rust bridge did not start")
        with LOG.open("w", encoding="utf-8") as log:
            asterisk = start_asterisk(run, log)
            processes.append(asterisk)
            wait_for(lambda: "Asterisk Ready." in LOG.read_text(errors="replace") or asterisk.poll() is not None,
                     15, "Asterisk startup timed out")
            check(asterisk.poll() is None, "Asterisk exited during startup")
            sip, local_port, call_id, to, ast_rtp = start_sip(sip_port, media)
            require_loopback_udp(asterisk.pid, sip_port)
            require_loopback_udp(asterisk.pid, ast_rtp)
            caller = RtpCaller(media, ("127.0.0.1", ast_rtp))
            wait_for(lambda: len(ai.packets) >= 25 or bridge.poll() is not None, 12, "no AudioSocket audio at mock AI")
            if bridge.poll() is not None:
                raise AssertionError("Rust bridge exited during call: " + bridge.stdout.read())
            # Input now flows during the greeting; its arrival no longer proves
            # that all greeting anchors or post-greeting output have arrived.
            wait_for(lambda: "greeting_done=true" in send_control(control_port, "MEDIA"), 7, "greeting did not finish")

            # The greeting must be real media, not a state flag: compare received RTP
            # waveform frames with the checked-in 8 kHz PCM speech clip.
            with wave.open(str(ROOT / "fixtures/greeting.wav"), "rb") as wav:
                check((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 8000), "greeting format")
                raw = wav.readframes(wav.getnframes())
            reference = struct.unpack("<" + "h" * (len(raw) // 2), raw)
            frames = [reference[i:i+160] for i in range(0, len(reference)-160, 160)]
            frames.sort(key=lambda f: sum(x*x for x in f), reverse=True)
            observed = [samples for _, samples in list(caller.received) if len(samples) == 160]
            match = max((similarity(a, b) for a in frames[:6] for b in observed), default=0)
            check(match > 0.95, f"greeting payload did not match fixture; correlation={match:.3f}")

            commands = [("SET name Aki", "pending:Aki"), ("CONFIRM name", "confirmed:Aki"),
                        ("SET name Haru", "pending:Haru"), ("CONFIRM name", "confirmed:Haru"),
                        ("SET purpose Estimate", "pending:Estimate"), ("CONFIRM purpose", "confirmed:Estimate"),
                        ("SET callback 05000000000", "pending:05000000000"), ("REFUSE callback", "refused"),
                        ("SHOW", "name=confirmed:Haru purpose=confirmed:Estimate callback=refused route=mock-ai")]
            for command, expected in commands:
                actual = send_control(control_port, command)
                check(actual == expected, f"{command}: expected {expected!r}, got {actual!r}")
            pre = time.monotonic()
            time.sleep(1.2)
            check(send_control(control_port, "HANDOFF") == "error:human-not-ready", "unprepared handoff accepted")
            check(send_control(control_port, "SHOW").endswith("route=mock-ai"), "failed preparation changed route")
            check(send_control(control_port, "PREPARE") == "prepared:human", "human preparation failed")
            switch = time.monotonic()
            check(send_control(control_port, "HANDOFF") == "route:human", "handoff not acknowledged")
            acknowledged = time.monotonic()
            wait_for(lambda: len(human.packets) >= 25, 4, "no audio at mock human")
            time.sleep(0.8)
            post = acknowledged + 0.25
            pre_caller, post_caller = caller.samples(pre, switch), caller.samples(post)
            pre_peer, post_peer = ai.samples(pre, switch), human.samples(post)
            measurements = {
                "greeting_correlation": round(match, 4),
                "caller_to_ai_530": round(strength(pre_peer, 530)),
                "ai_to_caller_660": round(strength(pre_caller, 660)),
                "caller_to_human_530": round(strength(post_peer, 530)),
                "human_to_caller_900": round(strength(post_caller, 900)),
                "old_destination_packets_after_ack": sum(t > acknowledged + 0.1 for t, _ in ai.packets),
            }
            check(len(pre_caller) > 2000 and len(post_caller) > 2000 and len(pre_peer) > 2000 and len(post_peer) > 2000,
                  f"insufficient payloads: {measurements}")
            for key in ("caller_to_ai_530", "ai_to_caller_660", "caller_to_human_530", "human_to_caller_900"):
                check(measurements[key] > 1800, f"wrong/missing media payload: {measurements}")
            check(strength(pre_caller, 660) > 3 * strength(pre_caller, 900), "pre-handoff audio is not mock AI")
            check(strength(post_caller, 900) > 3 * strength(post_caller, 660), "post-handoff audio is not mock human")
            check(measurements["old_destination_packets_after_ack"] == 0, f"old destination still receives audio: {measurements}")
            check(send_control(control_port, "SHOW").endswith("route=human"), "handoff state lost")
            check(send_control(control_port, "EXPECT_BYE") == "expected:bye", "BYE intent not registered")
            sip_bye(sip, local_port, call_id, to, sip_port)
            wait_for(lambda: bridge.poll() is not None, 5, "Rust bridge did not end after BYE")
            output = bridge.stdout.read()
            check(bridge.returncode == 0 and "ENDED ExpectedBye" in output, f"Rust bridge abnormal exit: {output}")
            print("PASS: loopback Asterisk SIP INVITE/200/ACK, greeting payload, bidirectional PCM, deterministic intake, handoff, BYE/200")
            print("MEASUREMENTS:", measurements)
    finally:
        if caller:
            caller.close()
        else:
            media.close()
        if sip:
            sip.close()
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
        ai.close()
        human.close()


def main():
    global LOG
    check(RUSTC.is_file() and ASTERISK.is_file() and MODULES.is_dir(),
          f"missing private Rust/Asterisk runtime: {RUNTIME}; run tools/setup_poc.sh")
    PRIVATE.joinpath("logs").mkdir(parents=True, exist_ok=True)
    runs = PRIVATE / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="check-", dir=runs) as temp:
        run = Path(temp)
        # Successful runs must not mutate retained diagnostic artifacts. This
        # log is scratch, removed with the run; failures print its tail natively.
        LOG = run / "asterisk.log"
        tests, binary = run / "rust-tests", run / "bridge"
        for target, extra in ((tests, ["--test"]), (binary, [])):
            subprocess.run([str(RUSTC), "--edition=2021", *extra, str(ROOT / "src/main.rs"), "-o", str(target)],
                           env=ENV, check=True, timeout=90)
        subprocess.run([str(tests)], check=True, timeout=30)
        print(subprocess.check_output([str(RUSTC), "--version"], env=ENV, text=True).strip(), flush=True)
        print(subprocess.check_output([str(ASTERISK), "-V"], env=ENV, text=True).strip(), flush=True)
        try:
            integration(binary, run)
            import check_registration
            check_registration.run(binary, run)
        except Exception:
            if LOG.exists():
                print("\nAsterisk failure log:\n" + "\n".join(LOG.read_text(errors="replace").splitlines()[-45:]), file=sys.stderr)
            raise
    # Keep one registered, failure-propagating public PoC entrypoint. The
    # component scripts remain runnable alone for focused diagnosis.
    for script in ("check_voice_contract.py", "check_console.py", "check_browser.py", "check_readiness.py", "check_trial_media.py", "check_incoming.py"):
        # check_incoming runs about 100 browser/PBX acceptance cases serially.
        subprocess.run([sys.executable, "-B", str(ROOT / "tools" / script)], check=True,
                       timeout=2400 if script == "check_incoming.py" else 180)
    print("PASS: integrated PoC checks (Rust/Asterisk + voice contract + public console + real browser + readiness interpretation, not hardware compatibility)", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (AssertionError, OSError, subprocess.SubprocessError) as error:
        print(f"FAIL: {error}\nAsterisk log (latest run, if launched): {LOG}", file=sys.stderr)
        sys.exit(1)
