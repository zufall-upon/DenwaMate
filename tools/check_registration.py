#!/usr/bin/env python3
"""Synthetic local registrar + real Asterisk REGISTER/auth/INVITE/media/BYE."""
import hashlib
import queue
import re
import socket
import subprocess
import sys
sys.dont_write_bytecode = True
import tempfile
import threading
import time
import uuid
from pathlib import Path

import check_poc as lab
from sip_registration import RegistrationProfile, write_profile


def field(message, name):
    match = re.search(rf"(?im)^{re.escape(name)}:\s*(.+?)\s*$", message)
    return match.group(1).strip() if match else ""


class Registrar:
    def __init__(self, password="fixture-password", answer_bye=False, address="127.0.0.1", users=None):
        self.password = password
        # Additional registering users (e.g. a second IP extension); their
        # contacts are kept apart from the main fixture-user contact.
        self.users = {"fixture-user": password, **(users or {})}
        self.other_contacts = {}
        # Called for any non-REGISTER request; returning True consumes it.
        self.on_request = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((address, 0)); self.sock.settimeout(0.1)
        self.address = address
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.responses = queue.Queue()
        self.requests = queue.Queue(maxsize=32)
        self.answer_bye = answer_bye
        self.challenges = self.accepted = self.rejected = self.unregistered = 0
        self.accepted_times = []
        self.valid_until = 0.0
        self.silent = False
        self.contact = None
        self.last_register = None
        self.thread = threading.Thread(target=self.run, daemon=True); self.thread.start()

    def digest_valid(self, request):
        auth = field(request, "Authorization")
        values = {}
        for key, quoted, bare in re.findall(r'(\w+)=(?:"([^"]*)"|([^,\s]+))', auth):
            values[key] = quoted or bare
        def md5(value): return hashlib.md5(value.encode()).hexdigest()
        user = values.get("username")
        if user not in self.users or values.get("realm") != "fixture-realm" or values.get("nonce") != "fixture-nonce":
            return False
        password = self.password if user == "fixture-user" else self.users[user]
        ha1 = md5(f"{user}:fixture-realm:{password}")
        ha2 = md5(request.split(" ", 1)[0] + ":" + values.get("uri", ""))
        if values.get("qop") == "auth":
            expected = md5(f'{ha1}:fixture-nonce:{values.get("nc", "")}:{values.get("cnonce", "")}:auth:{ha2}')
        else:
            expected = md5(f"{ha1}:fixture-nonce:{ha2}")
        return values.get("response") == expected

    def reply(self, request, address, status, extra=""):
        to = field(request, "To")
        if not re.search(r"(?:^|;)\s*tag=", to, re.IGNORECASE): to += ";tag=fixture"
        headers = [f"SIP/2.0 {status}", f'Via: {field(request, "Via")}', f'From: {field(request, "From")}',
                   f'To: {to}', f'Call-ID: {field(request, "Call-ID")}',
                   f'CSeq: {field(request, "CSeq")}']
        if extra: headers.extend(extra.split("\r\n"))
        headers.extend(["Content-Length: 0", "", ""])
        self.sock.sendto("\r\n".join(headers).encode(), address)

    def run(self):
        while not self.stop.is_set():
            try: data, address = self.sock.recvfrom(65535)
            except socket.timeout: continue
            except OSError: return
            request = data.decode("utf-8", errors="replace")
            if request.startswith("SIP/2.0"):
                self.responses.put(request); continue
            if not request.startswith("REGISTER "):
                if self.on_request is not None and self.on_request(request, address):
                    continue
                if self.answer_bye and request.startswith("BYE "):
                    self.reply(request, address, "200 OK")
                    self.requests.put_nowait(request)
                continue
            if self.silent:
                continue
            if not field(request, "Authorization"):
                self.challenges += 1
                self.reply(request, address, "401 Unauthorized", 'WWW-Authenticate: Digest realm="fixture-realm", nonce="fixture-nonce", algorithm=MD5, qop="auth"')
            elif not self.digest_valid(request):
                self.rejected += 1
                self.reply(request, address, "403 Forbidden")
            else:
                self.last_register = request
                expires = int(field(request, "Expires") or "15")
                contact = field(request, "Contact")
                user = re.search(r'username="([^"]*)"', field(request, "Authorization"))
                if user and user.group(1) != "fixture-user":
                    self.other_contacts[user.group(1)] = None if expires == 0 else contact
                elif expires == 0:
                    self.unregistered += 1
                else:
                    self.accepted += 1
                    self.accepted_times.append(time.monotonic())
                    self.valid_until = self.accepted_times[-1] + expires
                    self.contact = contact
                self.reply(request, address, "200 OK", f"Contact: {contact}\r\nExpires: {expires}")

    def response(self, method, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try: message = self.responses.get(timeout=max(0.01, deadline-time.monotonic()))
            except queue.Empty: break
            if message.startswith("SIP/2.0 200") and method in field(message, "CSeq"):
                return message
            if re.match(r"SIP/2.0 [456]", message):
                raise AssertionError("registrar INVITE/BYE was rejected: " + message.splitlines()[0])
        raise AssertionError("registrar SIP response timed out: " + method)

    def close(self):
        self.stop.set(); self.thread.join(timeout=1); self.sock.close()

    def registered(self):
        return self.contact is not None and time.monotonic() < self.valid_until


def exercise(binary, root, wrong=False):
    run = root / ("bad" if wrong else "good"); run.mkdir()
    registrar = Registrar()
    sip_port, audio_port, control_port = lab.reserve_port(socket.SOCK_DGRAM), lab.reserve_port(socket.SOCK_STREAM), lab.reserve_port(socket.SOCK_STREAM)
    rtp_port = 20000 + (lab.reserve_port(socket.SOCK_DGRAM) % 18000) * 2
    write_profile(run, sip_port, rtp_port, audio_port,
                  RegistrationProfile(registrar.port, "fixture-user", "wrong-password" if wrong else "fixture-password", 15))
    ai, human = lab.Peer(660), lab.Peer(900)
    media = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); media.bind(("127.0.0.1", 0))
    processes, caller = [], None
    log_path = run / "asterisk.log"
    try:
        bridge = subprocess.Popen([str(binary), str(audio_port), str(control_port), str(ai.port), str(human.port), str(lab.ROOT / "fixtures/greeting.wav")], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        processes.append(bridge)
        lab.check(bridge.stdout.readline().strip() == "READY", "registration bridge did not start")
        with log_path.open("w", encoding="utf-8") as log:
            ast = lab.start_asterisk(run, log)
            processes.append(ast)
            lab.wait_for(lambda: "Asterisk Ready." in log_path.read_text(errors="replace") or ast.poll() is not None, 15, "registration Asterisk startup")
            lab.check(ast.poll() is None, "registration Asterisk exited")
            lab.require_loopback_udp(ast.pid, sip_port)
            if wrong:
                lab.wait_for(lambda: registrar.rejected > 0, 10, "wrong password was not rejected")
                lab.check(registrar.challenges and not registrar.accepted, "wrong authentication registered")
                return
            lab.wait_for(lambda: registrar.accepted > 0, 10, "authenticated REGISTER not received")
            lab.check(registrar.challenges > 0 and registrar.contact and "sip:100@127.0.0.1" in registrar.contact, "REGISTER challenge/contact missing")
            registered = re.search(r"sip:100@127\.0\.0\.1:(\d+)", registrar.contact)
            lab.check(registered and int(registered.group(1)) == sip_port, "registered contact does not identify the running Asterisk")
            target = ("127.0.0.1", int(registered.group(1)))
            call_id = f"{uuid.uuid4()}@127.0.0.1"; to = f"<sip:100@127.0.0.1:{sip_port}>"
            body = (f"v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=fixture\r\nc=IN IP4 127.0.0.1\r\nt=0 0\r\n"
                    f"m=audio {media.getsockname()[1]} RTP/AVP 0\r\na=rtpmap:0 PCMU/8000\r\na=sendrecv\r\n")
            def request(method, cseq, to_value, body=""):
                return lab.sip_message(method, sip_port, registrar.port, call_id, "z9hG4bK"+uuid.uuid4().hex, to_value, cseq, body)
            registrar.sock.sendto(request("INVITE", 1, to, body), target)
            response = registrar.response("INVITE", 12)
            to = field(response, "To")
            match = re.search(r"(?m)^m=audio (\d+)", response)
            lab.check(bool(to and match), "registered INVITE response missing SDP")
            registrar.sock.sendto(request("ACK", 1, to), target)
            caller = lab.RtpCaller(media, ("127.0.0.1", int(match.group(1))))
            lab.wait_for(lambda: len(ai.packets) >= 25, 5, "registered call missing caller-to-AI media")
            lab.wait_for(lambda: lab.strength(caller.samples(time.monotonic()-0.4), 660) > 1800, 7, "registered call missing AI-to-caller media")
            lab.check(lab.send_control(control_port, "PREPARE") == "prepared:human", "registered call preparation")
            lab.check(lab.send_control(control_port, "HANDOFF") == "route:human", "registered call handoff")
            lab.wait_for(lambda: len(human.packets) >= 15, 4, "registered call missing caller-to-human media")
            lab.wait_for(lambda: lab.strength(caller.samples(time.monotonic()-0.4), 900) > 1800, 4, "registered call missing human-to-caller media")
            lab.wait_for(lambda: registrar.accepted >= 2, 18, "registration did not refresh before expiry")
            lab.check(0 < registrar.accepted_times[1] - registrar.accepted_times[0] < 15, "refresh was not observed before expiry")
            lab.check(lab.send_control(control_port, "EXPECT_BYE") == "expected:bye", "registered call BYE intent")
            registrar.sock.sendto(request("BYE", 2, to), target)
            registrar.response("BYE")
            lab.wait_for(lambda: bridge.poll() is not None, 5, "registered call bridge did not terminate")
            lab.check(bridge.returncode == 0 and "ENDED ExpectedBye" in bridge.stdout.read(), "registered call abnormal ending")
            lab.check(registrar.registered(), "local registrar unexpectedly expired the refreshed contact")
            # Stop answering refreshes and observe this fixture's own expiry;
            # this does not assert what a real HGW or Asterisk UI would show.
            registrar.silent = True
            accepted = registrar.accepted
            lab.wait_for(lambda: not registrar.registered(), 17, "local registrar contact did not expire without refresh")
            lab.check(registrar.accepted == accepted and ast.poll() is None, "local expiry or running Asterisk was misclassified")
            registrar.close()
            lab.check(not registrar.thread.is_alive() and ast.poll() is None, "registrar disconnect unexpectedly stopped Asterisk or leaked the fixture")
            print(f"PASS: local REGISTER challenge/digest/refresh ({registrar.accepted} accepted; {registrar.accepted_times[1]-registrar.accepted_times[0]:.2f}s), contact INVITE, real RTP both routes, BYE, fixture expiry and registrar disconnect")
    except Exception:
        if log_path.exists():
            print("registration Asterisk log:\n" + "\n".join(log_path.read_text(errors="replace").splitlines()[-50:]), file=sys.stderr)
        raise
    finally:
        if caller: caller.close()
        else: media.close()
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=5)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
            if process.stdout: process.stdout.close()
        registrar.close(); ai.close(); human.close()


def run(binary, root):
    exercise(binary, root, wrong=True)
    print("PASS: wrong local digest rejected without registration")
    exercise(binary, root)


def main():
    runs = lab.PRIVATE / "runs"; runs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="registration-", dir=runs) as temp:
        root = Path(temp); binary = root / "bridge"
        subprocess.run([str(lab.RUSTC), "--edition=2021", str(lab.ROOT / "src/main.rs"), "-o", str(binary)], env=lab.ENV, check=True, timeout=90)
        run(binary, root)


if __name__ == "__main__":
    main()
