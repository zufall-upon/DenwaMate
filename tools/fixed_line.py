"""Fixed-line (Hikari Denwa home gateway) IP-extension reception.

The PC registers as one IP extension (for example extension 3) of the home
gateway (HGW). The gateway rings the house phone and this extension together;
DenwaMate answers only after the configured number of seconds.

The settings, including the extension password, stay in an owner-private
directory. The password is never returned to the screen or written to logs.
"""
from dataclasses import asdict, dataclass
import ipaddress
import json
from pathlib import Path
import re
import socket
import threading
import time

from private_store import DEFAULT_DIRECTORY, PrivateKeyStore


# Fixed local ports so that the installers can open exactly these ports for
# the HGW's local subnet. RTP uses RTP_START..RTP_START+RTP_SPAN (rtp.conf).
SIP_PORT = 5062
RTP_START = 21000
RTP_SPAN = 20
HGW_SIP_PORT = 5060
# Requested registration lifetime; Asterisk refreshes before it expires.
EXPIRATION = 300
# A standby whose registration has not succeeded for this long restarts its
# private PBX (and re-detects this PC's address) instead of waiting forever.
REREGISTER_SECONDS = 180
# Upper bound of one standby cycle without any call; a new cycle registers again.
CYCLE_SECONDS = 6 * 3600
RING_DEFAULT = 10
STORE_DIRECTORY = DEFAULT_DIRECTORY.with_name("fixed-line-private")

_ID = r"[A-Za-z0-9_-]{1,64}"
_EXTENSION = r"[1-9][0-9]?"


def _private_ipv4(value):
    try:
        address = ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, TypeError, ValueError):
        return False
    # A home LAN address (RFC 1918); "is_private" also covers documentation ranges.
    lan = any(address in ipaddress.IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    return isinstance(value, str) and str(address) == value and lan and int(address) & 0xff not in (0, 255)


@dataclass(frozen=True)
class FixedLineSettings:
    hgw: str
    extension: str
    user_id: str
    password: str
    ring_seconds: int = RING_DEFAULT
    # Optional second IP extension used only to call the house phone when the
    # person takes a call over from the AI ("受話器に回す").
    handset_extension: str | None = None
    caller_extension: str | None = None
    caller_user_id: str | None = None
    caller_password: str | None = None

    def validate(self, *, allow_loopback=False):
        if not (_private_ipv4(self.hgw) or (allow_loopback and isinstance(self.hgw, str) and
                                            re.fullmatch(r"127\.0\.0\.[0-9]{1,3}", self.hgw))):
            raise ValueError("HGW address must be a private IPv4 address")
        if not isinstance(self.extension, str) or not re.fullmatch(_EXTENSION, self.extension):
            raise ValueError("extension must be 1-99")
        for value in (self.user_id, self.password):
            if not isinstance(value, str) or not re.fullmatch(_ID, value):
                raise ValueError("user ID and password must be 1-64 letters, digits, - or _")
        if type(self.ring_seconds) is not int or not 1 <= self.ring_seconds <= 60:
            raise ValueError("ring seconds must be 1-60")
        caller = (self.handset_extension, self.caller_extension, self.caller_user_id, self.caller_password)
        if any(value is not None for value in caller):
            if any(value is None for value in caller):
                raise ValueError("handset handoff needs all of its extension settings")
            for value in (self.handset_extension, self.caller_extension):
                if not isinstance(value, str) or not re.fullmatch(_EXTENSION, value):
                    raise ValueError("extension must be 1-99")
            for value in (self.caller_user_id, self.caller_password):
                if not isinstance(value, str) or not re.fullmatch(_ID, value):
                    raise ValueError("user ID and password must be 1-64 letters, digits, - or _")
            if len({self.extension, self.caller_extension, self.handset_extension}) != 3:
                raise ValueError("reception, calling and handset extensions must differ")
            if self.caller_user_id == self.user_id:
                raise ValueError("the calling extension needs its own user ID")
        return self

    @property
    def handoff_available(self):
        return self.caller_extension is not None

    def public(self):
        """Screen view: never includes a password."""
        return {"hgw": self.hgw, "extension": self.extension, "user_id": self.user_id,
                "password_saved": True, "ring_seconds": self.ring_seconds,
                "handset_extension": self.handset_extension, "caller_extension": self.caller_extension,
                "caller_user_id": self.caller_user_id,
                "caller_password_saved": self.caller_password is not None}

    def dumps(self):
        # Compact ASCII without spaces: stored by the private key-file store.
        return json.dumps(asdict(self), separators=(",", ":"), sort_keys=True, ensure_ascii=True)

    @classmethod
    def loads(cls, text, **validate):
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("invalid fixed-line settings")
        try:
            return cls(**data).validate(**validate)
        except TypeError:
            raise ValueError("invalid fixed-line settings") from None

    def profile(self, local_address, *, registrar_port=HGW_SIP_PORT, sip_port=SIP_PORT, rtp_port=RTP_START,
                caller=False, expiration=EXPIRATION):
        from sip_registration import RegistrationProfile
        username, password, extension = ((self.caller_user_id, self.caller_password, self.caller_extension)
                                         if caller else (self.user_id, self.password, self.extension))
        profile = RegistrationProfile(
            registrar_port=registrar_port, username=username, password=password, expiration=expiration,
            registrar_host=self.hgw, client_host=self.hgw, bind_address=local_address,
            media_address=local_address, identify_address=self.hgw, client_user=extension,
            client_port=registrar_port, sip_port=sip_port, rtp_port=rtp_port, standby_retry=True)
        profile.validate()
        return profile


FIELDS = {"hgw", "extension", "user_id", "password", "ring_seconds", "handset_extension",
          "caller_extension", "caller_user_id", "caller_password"}


def merge(previous, submitted, **validate):
    """Apply a screen submission; an empty password keeps the saved one."""
    if not isinstance(submitted, dict) or set(submitted) - FIELDS:
        raise ValueError("invalid fixed-line settings")
    values = dict(submitted)
    for name in ("password", "caller_password"):
        if values.get(name) in (None, ""):
            values[name] = getattr(previous, name, None) if previous is not None else None
    for name in ("handset_extension", "caller_extension", "caller_user_id"):
        if values.get(name) == "":
            values[name] = None
    if values.get("caller_extension") is None:
        # Turning the handoff off forgets its credentials as well.
        values.update(handset_extension=None, caller_user_id=None, caller_password=None)
    if values.get("password") is None:
        raise ValueError("password required")
    values.setdefault("ring_seconds", RING_DEFAULT)
    try:
        return FixedLineSettings(**values).validate(**validate)
    except TypeError:
        raise ValueError("invalid fixed-line settings") from None


class FixedLineStore:
    """One settings record in its own owner-private directory (mode 0700/0600).

    Reuses the private key-file store and its ownership and mode checks.
    """
    def __init__(self, directory=STORE_DIRECTORY, **validate):
        self.store = PrivateKeyStore(directory)
        self.validate = validate

    def exists(self):
        return self.store.exists()

    def load(self):
        return FixedLineSettings.loads(self.store.load(), **self.validate)

    def save(self, settings):
        settings.validate(**self.validate)
        self.store.save(settings.dumps())

    def delete(self):
        self.store.delete()

    def close(self):
        self.store.close()


def local_address(hgw):
    """This PC's IPv4 address on the route to the HGW; nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((hgw, HGW_SIP_PORT))
        address = sock.getsockname()[0]
    ipaddress.IPv4Address(address)
    return address


class LineStatus:
    """Thread-safe public state of the fixed-line standby (no secrets)."""
    STATES = {"stopped", "starting", "registering", "registered", "retrying", "rejected",
              "ringing", "call", "handset", "hold", "restarting", "error"}

    def __init__(self):
        self._lock = threading.Lock()
        self._state = "stopped"
        self._since = time.monotonic()
        self._registered_at = None
        self._calls = self._person_answered = 0
        self._last = None
        self._error = None

    def set(self, state, error=None):
        if state not in self.STATES:
            raise ValueError("unknown fixed-line state")
        with self._lock:
            if state != self._state:
                self._state, self._since = state, time.monotonic()
            if state == "registered":
                self._registered_at = time.strftime("%H:%M:%S")
            self._error = error if state == "error" else None

    def state(self):
        with self._lock:
            return self._state, self._since

    def note(self, outcome):
        with self._lock:
            if outcome == "person-answered":
                self._person_answered += 1
            elif outcome == "ai-answered":
                self._calls += 1
            self._last = {"outcome": outcome, "at": time.strftime("%H:%M:%S")}

    def snapshot(self):
        with self._lock:
            return {"state": self._state, "registered_at": self._registered_at,
                    "ai_calls": self._calls, "person_answered": self._person_answered,
                    "last": dict(self._last) if self._last else None, "error": self._error}


def registry_state(event):
    """Map an Asterisk AMI Registry event to a public registration state."""
    status = str(event.get("Status", "")).lower()
    if status == "registered":
        return "registered"
    if status == "rejected":
        return "rejected"
    if status:
        return "retrying"
    return None

class FixedLineRestart(TimeoutError):
    """The registration did not succeed for too long; start a new cycle."""


class StandbyCycle:
    """One fixed-line standby cycle: one private PBX waiting for one answered call.

    Calls that the person answers first are cancelled by the gateway while
    this extension is still ringing. They never reach the AI, and the cycle
    keeps waiting with the same PBX and registration.
    """
    def __init__(self, ring_seconds, status, aliases=(), *, reregister_seconds=REREGISTER_SECONDS,
                 cycle_seconds=CYCLE_SECONDS, clock=time.monotonic, handset=None,
                 handset_ring_seconds=None):
        if type(ring_seconds) is not int or not 1 <= ring_seconds <= 60:
            raise ValueError("ring seconds must be 1-60")
        self.ring_seconds, self.status, self.aliases = ring_seconds, status, tuple(aliases)
        self.reregister_seconds, self.cycle_seconds, self.clock = reregister_seconds, cycle_seconds, clock
        # FixedLineSettings with the second extension, or None (no handoff).
        self.handset = handset if handset is not None and handset.handoff_available else None
        self.handset_ring_seconds = handset_ring_seconds or HANDSET_RING_SECONDS
        self.started_at = clock()
        self.registered = False
        self.unregistered_since = self.started_at
        self.ringing = None
        self.answered = None
        self.found_at = None
        self.person_answered = 0

    def begin(self):
        self.started_at = self.unregistered_since = self.clock()
        self.status.set("registering")

    def registry(self, event):
        state = registry_state(event)
        if state is None:
            return
        if state == "registered":
            self.registered = True
            self.unregistered_since = None
        elif self.registered or self.unregistered_since is None:
            self.registered = False
            self.unregistered_since = self.clock()
        if self.ringing is None and self.found_at is None:
            self.status.set(state)

    def check(self):
        if (self.found_at is None and self.ringing is None and not self.registered and
                self.unregistered_since is not None and
                self.clock() - self.unregistered_since >= self.reregister_seconds):
            self.status.set("restarting")
            raise FixedLineRestart("fixed-line registration did not recover")

    def ring(self, event, call_record_id):
        if event.get("CallRecordId") != call_record_id:
            return False
        uniqueid = event.get("ChannelUniqueid", "")
        if not uniqueid or len(uniqueid) > 120:
            return False
        self.ringing = uniqueid
        self.status.set("ringing")
        return True

    def answering(self, event):
        """DenwaMate answered the ringing channel (before the AI is admitted)."""
        if self.ringing is not None and event.get("ChannelUniqueid") == self.ringing:
            self.answered = self.ringing

    def hangup(self, uniqueid):
        """A ringing call ended before the AI took it. Either the gateway
        cancelled the ringing (the person answered first, or the caller gave
        up), or it ended the call as soon as DenwaMate answered (a gateway
        that does not cancel). Either way the AI stays out."""
        if self.ringing is None or uniqueid != self.ringing or self.found_at is not None:
            return None
        outcome = "ended-at-answer" if self.answered == uniqueid else "person-answered"
        self.ringing = self.answered = None
        if outcome == "person-answered":
            self.person_answered += 1
        self.status.note(outcome)
        self.status.set("registered" if self.registered else "retrying")
        return outcome

    def found(self):
        self.found_at = self.clock()
        self.ringing = self.answered = None
        self.status.set("call")

def check_registration(settings, network=None, timeout=15, cancel=None):
    """Register the reception extension once with a private PBX and report the result.

    Returns "registered", "rejected", "no-response" or "error". Nothing is
    called and no call is answered; the private PBX is stopped afterwards.
    """
    import secrets
    import subprocess
    import tempfile
    from pathlib import Path
    import check_poc as lab
    from asterisk_ami import AMI, verify_owned_manager
    from sip_registration import append_registration, configure_network
    network = dict(network or {})
    cancel = cancel or threading.Event()
    try:
        local = network.get("local_address") or local_address(settings.hgw)
        profile = settings.profile(local, registrar_port=network.get("registrar_port", HGW_SIP_PORT),
                                   sip_port=network.get("sip_port", SIP_PORT), rtp_port=network.get("rtp_port", RTP_START),
                                   expiration=network.get("expiration", EXPIRATION))
    except (OSError, ValueError):
        return "error"
    lab.PRIVATE.joinpath("runs").mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fixed-line-check-", dir=lab.PRIVATE / "runs") as temp:
        run = Path(temp)
        pbx = log = ami = None
        try:
            lab.config(run, profile.sip_port, profile.rtp_port, lab.reserve_port(socket.SOCK_STREAM))
            configure_network(run, profile.sip_port, profile)
            append_registration(run, profile)
            # Nothing may be answered while checking the registration.
            (run / "etc/extensions.conf").write_text("[poc]\nexten => _X.,1,Hangup()\nexten => s,1,Hangup()\n")
            manager_port, secret = lab.reserve_port(socket.SOCK_STREAM), secrets.token_hex(24)
            (run / "etc/manager.conf").write_text(
                f"[general]\nenabled=yes\nwebenabled=no\nbindaddr=127.0.0.1\nport={manager_port}\ndisplayconnects=no\n"
                f"[check]\nsecret={secret}\nread=system\nwrite=\ndeny=0.0.0.0/0.0.0.0\n"
                "permit=127.0.0.1/255.255.255.255\n")
            (run / "etc/manager.conf").chmod(0o600)
            log_path = run / "asterisk.log"
            log = log_path.open("w")
            pbx = lab.start_asterisk(run, log)
            lab.wait_for(lambda: cancel.is_set() or pbx.poll() is not None or
                         "Asterisk Ready." in log_path.read_text(errors="replace"), 15, "check PBX startup timed out")
            if cancel.is_set() or pbx.poll() is not None:
                return "error"
            verify_owned_manager(pbx.pid, manager_port)
            ami = AMI(manager_port, "check", secret)
            deadline = time.monotonic() + timeout
            outcome = "no-response"
            while time.monotonic() < deadline and not cancel.is_set():
                if ami.fault:
                    return "error"
                for event in ami.drain():
                    if event.get("Event") == "Registry":
                        state = registry_state(event)
                        if state in {"registered", "rejected"}:
                            return state
                cancel.wait(0.05)
            return outcome
        except (OSError, ValueError, AssertionError, RuntimeError, TimeoutError, subprocess.SubprocessError):
            return "error"
        finally:
            if ami is not None:
                ami.close()
            if pbx is not None and pbx.poll() is None:
                pbx.terminate()
                try:
                    pbx.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pbx.kill()
                    pbx.wait(timeout=5)
            if log is not None:
                log.close()

HANDSET_CONTACT_USER = "200"
HANDSET_RING_SECONDS = 30


def append_handset(run, settings, profile):
    """Second IP extension (e.g. 4) that only calls the house phone (e.g. 1).

    It registers like the reception extension, never answers a call, and its
    outbound calls are authenticated with its own user ID and password.
    """
    if not settings.handoff_available:
        raise ValueError("handset handoff is not configured")
    registrar, _, _, media, _ = profile.network()
    port = profile.registrar_port
    with (run / "etc/pjsip.conf").open("a") as out:
        out.write(f"""
[handset-auth]
type=auth
auth_type=userpass
username={settings.caller_user_id}
password={settings.caller_password}
[handset-registration]
type=registration
transport=transport-local
server_uri=sip:{registrar}:{port}
client_uri=sip:{settings.caller_extension}@{registrar}:{port}
contact_user={HANDSET_CONTACT_USER}
outbound_auth=handset-auth
expiration={profile.expiration}
max_random_initial_delay=0
retry_interval=20
max_retries=1000000
forbidden_retry_interval=60
fatal_retry_interval=60
auth_rejection_permanent=no
[hgw-handset]
type=aor
contact=sip:{registrar}:{port}
[hgw-handset]
type=endpoint
transport=transport-local
context=denwamate-handset
disallow=all
allow=ulaw
direct_media=no
media_address={media}
bind_rtp_to_media_address=yes
outbound_auth=handset-auth
aors=hgw-handset
from_user={settings.caller_extension}
from_domain={registrar}
""")
    (run / "etc/pjsip.conf").chmod(0o600)


def handset_dialplan(call_record_id, extension_alias=HANDSET_CONTACT_USER):
    """The house phone's leg waits here, once answered, until it is bridged."""
    return f"""[denwamate-handset]
exten => s,1,UserEvent(DenwaMateHandsetAnswered,CallRecordId: {call_record_id},ChannelUniqueid: ${{UNIQUEID}},ChannelName: ${{CHANNEL(name)}})
 same => n,Wait(20)
 same => n,Hangup()
"""

def network_status(*, proc=Path("/proc"), environ=None, run=None):
    """Whether this PC can receive the router's calls; no secrets, no changes.

    Ubuntu without WSL: ready (its installer opened ufw when asked). WSL: the
    router reaches the PC only in mirrored networking (`wslinfo`) and through
    the Windows firewall rules that DenwaMate.exe records in the file named by
    DENWAMATE_FIXED_LINE_RECORD (None: unknown, an older DenwaMate.exe).
    """
    import os
    import subprocess
    environ = os.environ if environ is None else environ
    run = subprocess.run if run is None else run
    try:
        release = (proc / "sys/kernel/osrelease").read_text().lower()
    except OSError:
        release = ""
    if not ((proc / "sys/fs/binfmt_misc/WSLInterop").exists() or "microsoft" in release):
        return {"platform": "linux", "ready": True, "mirrored": None, "firewall": None}
    mode = None
    try:
        completed = run(["wslinfo", "--networking-mode"], capture_output=True, text=True, timeout=3)
        if completed.returncode == 0:
            mode = completed.stdout.strip().lower() or None
    except (OSError, subprocess.SubprocessError):
        mode = None
    firewall = None
    record = environ.get("DENWAMATE_FIXED_LINE_RECORD")
    if record:
        try:
            data = json.loads(Path(record).read_text(encoding="utf-8-sig"))
            firewall = bool(isinstance(data, dict) and isinstance(data.get("firewall"), dict) and
                            data["firewall"].get("defender"))
        except FileNotFoundError:
            firewall = False
        except (OSError, ValueError):
            firewall = None
    mirrored = None if mode is None else mode == "mirrored"
    return {"platform": "wsl", "ready": bool(mirrored and firewall), "mirrored": mirrored, "firewall": firewall}