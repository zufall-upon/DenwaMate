"""Generate an explicit private PJSIP registration and incoming profile."""
from dataclasses import dataclass
import ipaddress
import os
from pathlib import Path
import re
import socket

import check_poc as lab


@dataclass(frozen=True)
class RegistrationProfile:
    registrar_port: int
    username: str
    password: str
    expiration: int
    # Omitted as a group for compatibility with the original loopback profile.
    registrar_host: str | None = None
    client_host: str | None = None
    bind_address: str | None = None
    media_address: str | None = None
    identify_address: str | None = None
    client_user: str | None = None
    client_port: int | None = None
    sip_port: int | None = None
    rtp_port: int | None = None
    # Long-running fixed-line standby: keep retrying after a gateway or
    # network restart instead of the fail-fast desk-check behaviour.
    standby_retry: bool = False

    @staticmethod
    def _host(value):
        if not isinstance(value, str) or not value or len(value) > 253:
            return False
        try:
            return RegistrationProfile._address(value)
        except ValueError:
            # A numeric-looking invalid IPv4 address is not a DNS hostname.
            if re.fullmatch(r"[0-9.]+", value):
                return False
            return all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                       for label in value.split("."))

    @staticmethod
    def _address(value):
        try:
            address = ipaddress.IPv4Address(value)
        except (ipaddress.AddressValueError, TypeError):
            raise ValueError("explicit IPv4 address required") from None
        if (not isinstance(value, str) or str(address) != value or address.is_unspecified or
                address.is_multicast or int(address) == 0xffffffff):
            raise ValueError("explicit unicast IPv4 address required")
        return True

    def network(self):
        values = (self.registrar_host, self.client_host, self.bind_address,
                  self.media_address, self.identify_address)
        return ("127.0.0.1",) * 5 if all(value is None for value in values) else values

    def validate(self):
        if (type(self.registrar_port) is not int or type(self.expiration) is not int or
                not 1 <= self.registrar_port <= 65535 or not 1 <= self.expiration <= 3600):
            raise ValueError("invalid registration port or expiry")
        if not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value)
                   for value in (self.username, self.password)):
            raise ValueError("invalid synthetic profile value")
        values = (self.registrar_host, self.client_host, self.bind_address,
                  self.media_address, self.identify_address)
        if any(value is not None for value in values):
            if any(value is None for value in values):
                raise ValueError("explicit registrar, client, bind, media and identify addresses required together")
            if not self._host(self.registrar_host) or not self._host(self.client_host):
                raise ValueError("invalid explicit SIP host")
            for value in (self.bind_address, self.media_address, self.identify_address):
                self._address(value)
        if self.client_user is not None and (not isinstance(self.client_user, str) or
                not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", self.client_user)):
            raise ValueError("invalid client user")
        for value in (self.client_port, self.sip_port):
            if value is not None and (type(value) is not int or not 1 <= value <= 65535):
                raise ValueError("invalid explicit SIP port")
        if self.rtp_port is not None and (type(self.rtp_port) is not int or
                not 2 <= self.rtp_port <= 65514 or self.rtp_port % 2):
            raise ValueError("invalid explicit RTP range start")
        if type(self.standby_retry) is not bool:
            raise ValueError("invalid registration retry mode")


def configure_network(run, sip_port, profile):
    """Replace only the owned lab defaults, failing if the template changes."""
    profile.validate()
    _, _, bind, media, identify = profile.network()
    path = run / "etc/pjsip.conf"
    content = path.read_text()
    for old, new in ((f"bind=127.0.0.1:{sip_port}\n", f"bind={bind}:{sip_port}\n"),
                     ("media_address=127.0.0.1\n", f"media_address={media}\n"),
                     ("match=127.0.0.1/32\n", f"match={identify}/32\n")):
        if content.count(old) != 1:
            raise ValueError("unexpected private PJSIP template")
        content = content.replace(old, new, 1)
    path.write_text(content)


def require_owned_udp(pid, address, port):
    """Check the actual PBX-owned socket against the captured bind address."""
    descriptors = set()
    for path in Path(f"/proc/{pid}/fd").iterdir():
        try:
            descriptors.add(os.readlink(path))
        except FileNotFoundError:
            pass
    expected = f"{int.from_bytes(socket.inet_aton(address), 'little'):08X}"
    for line in Path("/proc/net/udp").read_text().splitlines()[1:]:
        fields = line.split()
        actual, number = fields[1].split(":")
        if int(number, 16) == port and f"socket:[{fields[9]}]" in descriptors:
            lab.check(actual == expected, f"Asterisk UDP port {port} has unexpected bind address: {actual}")
            return
    raise AssertionError(f"Asterisk UDP socket not found for port {port}")


def write_profile(run, sip_port, rtp_port, audio_port, profile):
    profile.validate()
    if ((profile.sip_port is not None and profile.sip_port != sip_port) or
            (profile.rtp_port is not None and profile.rtp_port != rtp_port)):
        raise ValueError("profile ports conflict with explicit configuration ports")
    lab.config(run, sip_port, rtp_port, audio_port)
    configure_network(run, sip_port, profile)
    append_registration(run, profile)


def append_registration(run, profile):
    """Attach registration to an already owned private PBX."""
    profile.validate()
    registrar, client, _, _, _ = profile.network()
    with (run / "etc/modules.conf").open("a") as out:
        out.write("load=res_pjsip_outbound_authenticator_digest.so\nload=res_pjsip_outbound_registration.so\n")
    with (run / "etc/pjsip.conf").open("a") as out:
        out.write(f"""
[synthetic-auth]
type=auth
auth_type=userpass
username={profile.username}
password={profile.password}
[synthetic-registration]
type=registration
transport=transport-local
server_uri=sip:{registrar}:{profile.registrar_port}
client_uri=sip:{profile.client_user or profile.username}@{client}:{profile.client_port or profile.registrar_port}
contact_user=100
outbound_auth=synthetic-auth
expiration={profile.expiration}
max_random_initial_delay=0
""" + ("""retry_interval=20
max_retries=1000000
forbidden_retry_interval=60
fatal_retry_interval=60
auth_rejection_permanent=no
""" if profile.standby_retry else """max_retries=0
forbidden_retry_interval=0
"""))
    (run / "etc/pjsip.conf").chmod(0o600)
