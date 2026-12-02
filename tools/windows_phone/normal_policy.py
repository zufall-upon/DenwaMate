"""Normal phone capability, separate from the diagnostic executable and policy.

Release hashes are fixed build outputs. They are never learned from an
installation, the browser, an environment variable or a fixture.
"""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import select
import stat
import subprocess
import time

from . import package_status as package
from .normal_release import APPROVED_RELEASE

MODE = "phone-user-operation"
# DWORD milliseconds, with 15 seconds reserved for native retirement.
MAX_SECONDS = (2**32 - 1) / 1000 - 15
FILES = ("AppxManifest.xml", "inspect.exe", "inspect.exe.manifest", "NormalRelay.dll",
         "Assets\\Logo150.png", "Assets\\Logo44.png", "Assets\\StoreLogo.png",
         "Assets\\reception-closing.wav")

# Private native exits. These describe the failed check/operation, not its
# underlying cause. They do not change durable release outcomes or authorize retry.
_RELEASE_EXITS = {
    80: "handshake", 81: "owner-binding", 82: "refused-binding",
    83: "directory", 84: "fixed-lock", 85: "history", 86: "peer",
    87: "record-open", 88: "record-owner", 89: "journal", 90: "record-binding",
    91: "current", 92: "target", 93: "transport", 94: "registered",
    95: "registration", 96: "line", 97: "calls-check", 98: "calls-present",
    99: "confirmation", 100: "recheck", 101: "retention",
    102: "receipt", 103: "final-recheck", 104: "unregister",
    105: "release-check", 106: "recheck-line", 107: "recheck-calls",
    108: "calls-not-ended",
}
_RELEASE_REASON_NAMES = set(_RELEASE_EXITS.values()) | {
    name+"-operation" for name in _RELEASE_EXITS.values()
} | {"records", "launch", "protocol", "result", "save", "legacy", "entry", "relay"}
RELEASE_REASONS = frozenset("release-"+name for name in _RELEASE_REASON_NAMES)


def valid_seconds(value):
    """Canonical normal-phone limit in seconds: None or a positive finite value."""
    return value is None or (type(value) in (int, float) and 0 < value <= MAX_SECONDS)


def source_digest():
    root = Path(__file__).parent
    digest = hashlib.sha256()
    for name in sorted(("worker.cpp", "AppxManifest.xml", "WorkerAlias.cs", "NormalRelay.cs",
                        "build_package.ps1", "normal_parent.ps1",
                        "normal_policy.py", "package_status.py") +
                       tuple(p.name for p in root.glob("*.hpp"))):
        digest.update(name.encode() + b"\0" + (root / name).read_bytes() + b"\0")
    return digest.hexdigest()


def release_script(release):
    if (not isinstance(release, dict) or set(release) != {"source", "files"} or
            release["source"] != source_digest() or not isinstance(release["files"], dict) or
            set(release["files"]) != set(FILES) or
            any(not isinstance(v, str) or re.fullmatch("[0-9a-f]{64}", v) is None
                for v in release["files"].values())):
        raise ValueError("normal phone release unverified")
    return activation_script(release["files"])


def inventory_script(files):
    pins = "$pins=@{\n" + "\n".join(
        "'%s'='%s'" % (name, files[name]) for name in FILES) + "\n    }"
    script, n = re.subn(r"\$pins=@\{.*?\n    \}", lambda _: pins, package._INVENTORY, count=1, flags=re.S)
    if n != 1:
        raise ValueError("normal phone verifier unavailable")
    return script


def activation_script(files):
    identity = package._request(False)
    script = Path(__file__).with_name("normal_parent.ps1").read_text(encoding="utf-8")
    for marker, value in (("PACKAGE_NAME", identity["name"]), ("PACKAGE_PUBLISHER", identity["publisher"]),
                          ("APP_ID", identity["app"]), ("ALIAS", identity["alias"]),
                          ("RELAY_HASH", files["NormalRelay.dll"])):
        script = script.replace("@" + marker + "@", value)
    return script


class _RetainedRun:
    """Parent observation, linked to the native encrypted record via a private pipe."""
    def __init__(self):
        # Pure release/source checks also run on Windows, without POSIX storage.
        import private_store

        self.pending_failure = None
        self.failure = None
        self.pending_skip = None
        self.skip = None
        self.pending_media = None
        self.media = None
        self.pending_outcome = None
        self.outcome = None
        self.binding = secrets.token_hex(32)
        self.store = None
        self.initial = {
            "version": 1, "binding": self.binding,
            "exit": {"observed": False, "proxy_code": None},
            "cleanup": "unconfirmed", "outcome": None,
        }
        # Use the existing owner/mode/no-follow checks, directory lease and
        # durable atomic replacement. No device or account identity is in WSL.
        root = private_store.PrivateKeyStore(private_store.DEFAULT_DIRECTORY.parent / "phone-records")
        directory = None
        parent = None
        try:
            directory = root._directory(create=True, lease=True)
            # Persist the root entry too, including on its first creation.
            # _directory already checked every ancestor. The parent may be
            # safely readable (0755); only the record stores must be 0700.
            parent = os.open("..", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                             dir_fd=directory)
            os.fsync(parent)
            name = "run-" + secrets.token_hex(16)
            os.mkdir(name, 0o700, dir_fd=directory)
            os.fsync(directory)
            self.store = private_store.PrivateKeyStore(root.directory / name)
            self._save(self.initial)
        except BaseException:
            self.close()
            raise
        finally:
            if parent is not None:
                os.close(parent)
            if directory is not None:
                os.close(directory)
            root.close()

    def _save(self, value):
        self.store.save(json.dumps(value, ensure_ascii=True, separators=(",", ":")))

    def confirm(self):
        # Also checks the held directory inode and the file's owner/mode.
        if json.loads(self.store.load()) != self.initial:
            raise ValueError("phone record changed")

    def finish(self, exit_confirmed, code, cleanup_confirmed, outcome):
        self.confirm()
        value = dict(self.initial)
        value["exit"] = {"observed": exit_confirmed, "proxy_code": code if exit_confirmed else None}
        value["cleanup"] = "confirmed" if cleanup_confirmed else "unconfirmed"
        value["outcome"] = outcome
        detail = (self.pending_failure if exit_confirmed and code in {4, 5, 21} and
                  outcome == "startup-failed" else None)
        if detail is not None:
            value["failure"] = detail
        skip = (self.pending_skip if exit_confirmed and code == 0 and outcome == "not-admitted" else None)
        if skip is not None:
            value["skip"] = skip
        media = self.pending_media if exit_confirmed else None
        if media is not None:
            value["media_failure"] = media
        self.media = media
        ended = self.pending_outcome if exit_confirmed else None
        if ended is not None:
            value["media_outcome"] = ended
        self.outcome = ended
        self._save(value)
        self.failure = detail
        self.skip = skip

    def close(self):
        if self.store is not None:
            self.store.close()


class NormalWorker:
    """Trusted in-process capability; never construct from submitted UI fields."""
    def __init__(self, script, files):
        self.files = files
        self.script = script
        self.release_reason = None
        self.release_error = None
        self.release_error_saved = False

    def launch(self, seconds, call_seconds):
        if (type(seconds) not in (int, float) or not 1 <= seconds <= 60 or int(seconds) != seconds or
                (call_seconds is not None and (type(call_seconds) not in (int, float) or
                 not 0 < call_seconds <= (2**32 - 1) / 1000))):
            raise ValueError("unsupported normal phone duration")
        stream_ms = 0 if call_seconds is None else math.ceil(call_seconds * 1000)
        query = dict(files=self.files, seconds=int(seconds), stream_ms=stream_ms)
        record = _RetainedRun()
        try:
            child = package.launch_query(self.script, query)
            child.phone_retention = record
            return child
        except BaseException:
            # An incomplete launch is not evidence that a worker did not start.
            record.close()
            raise

    def confirm_release(self, bindings, cancelled, grant):
        """Private recovery handshake. No admission, audio, billing or standby frames."""
        self.release_reason = "release-launch"
        self.release_error = None
        self.release_error_saved = False
        child = package.launch_query(self.script, dict(files=self.files, operation="confirm-release"))
        fd = child.stdout.fileno()
        os.set_blocking(fd, False)
        def read(size, end):
            packet = bytearray()
            while len(packet) < size:
                if cancelled.is_set() or time.monotonic() >= end:
                    raise InterruptedError()
                if select.select([fd], [], [], .02)[0]:
                    part = os.read(fd, size - len(packet))
                    if not part:
                        raise EOFError()
                    packet.extend(part)
            return bytes(packet)

        def send(packet):
            if cancelled.is_set() or os.write(child.stdin.fileno(), packet) != len(packet):
                raise InterruptedError()

        native_error = None
        def response(end):
            nonlocal native_error
            tag = read(1, end)
            if tag != b"D":
                return tag
            packet = read(5, end)
            if packet[0]-100 not in _RELEASE_EXITS:
                raise ValueError("unexpected recovery error operation")
            # A complete terminal frame must be followed by EOF, then matched
            # to the authenticated native exit before attaching its number.
            try:
                read(1, end)
            except EOFError:
                native_error = (packet[0], int.from_bytes(packet[1:], "little"))
                raise
            raise ValueError("unexpected recovery error output")

        accepted = granted = False
        local_failure = None
        try:
            self.release_reason = "release-handshake"
            if read(1, time.monotonic()+30) != b"H":
                raise ValueError("unexpected worker")
            send(b"P")
            if read(9, time.monotonic()+2)[:1] != b"T":
                raise ValueError("worker handshake unavailable")
            owner, refused = bindings
            self.release_reason = "release-owner-binding"
            send(b"J"+owner.encode("ascii"))
            self.release_reason = "release-refused-binding"
            send(b"J"+refused.encode("ascii"))
            end = time.monotonic()+185
            self.release_reason = "release-protocol"
            if response(end) != b"V":
                raise ValueError("unexpected recovery decision")
            # Once persistence starts, a partial write must never be a refusal
            # that implies the intent was not stored.
            granted = True
            self.release_reason = "release-records"
            grant()  # Native final confirmation already observed. Persist before acknowledgment.
            self.release_reason = "release-retention"
            send(b"V")
            accepted = True
            response(end)
            raise ValueError("unexpected recovery output")
        except EOFError:
            pass
        except (OSError, ValueError):
            local_failure = self.release_reason  # Never expose exception text.
        finally:
            try:
                try: os.write(child.stdin.fileno(), b"S")
                except OSError: pass
            finally:
                child.stdin.close()
                child.stdout.close()
                code = child.wait(timeout=55)
        if local_failure and granted:
            self.release_reason = local_failure
            return "unconfirmed"
        if code == 30 and accepted:
            self.release_reason = None
            return "empty"
        if code == 32 and not granted:
            self.release_reason = None
            return "cancelled"
        name = _RELEASE_EXITS.get(code)
        if name is None and code >= 180:
            operation = _RELEASE_EXITS.get(code-100)
            if operation:
                name = operation+"-operation"
        if name:
            self.release_reason = "release-"+name
            if native_error is not None and native_error[0] == code and code >= 180:
                self.release_error = {"operation": self.release_reason,
                                      "hresult": f"0x{native_error[1]:08X}"}
            # Receipt creation and all later operations remain uncertain even
            # if the parent did not observe its acknowledgment being delivered.
            base = code-100 if code >= 180 else code
            return "refused" if not granted and base not in {102, 103, 104, 105} else "unconfirmed"
        if code == 31:
            self.release_reason = "release-legacy"
            return "refused" if not granted else "unconfirmed"
        if code in {2, 3}:
            self.release_reason = "release-entry"
        elif code in {66, 67, 68}:
            self.release_reason = "release-relay"
        elif code == 33:
            self.release_reason = "release-result"
        else:
            self.release_reason = self.release_reason or "release-result"
        return "unconfirmed"


_PRIVATE = Path("/home/user/_temp/DenwaMate")
_PRODUCT = Path("/home/user/_dev/DenwaMate")
_PREVIOUS = "run-5333ab996acc0e24f54066e66d767ab4"
_REFUSED = "run-5977731828baf119934e8f68726b7413"


def _ordinary_host():
    me, parent = Path("/proc/self"), Path("/proc")/str(os.getppid())
    return (Path(__file__).resolve() == _PRODUCT/"tools/windows_phone/normal_policy.py" and
            os.environ.get("WSL_DISTRO_NAME") == "DenwaMate-Ubuntu-26.04" and
            os.environ.get("DENWAMATE_PRIVATE") == str(_PRIVATE) and
            parent.stat().st_uid == os.getuid() and
            (parent/"cmdline").read_bytes().split(b"\0") ==
                [b"python3", os.fsencode(_PRODUCT/"tools/windows_launcher.py"), b""] and
            (me/"cmdline").read_bytes().split(b"\0") ==
                [os.fsencode(_PRIVATE/".sortie-env/python/bin/python"), os.fsencode(_PRODUCT/"tools/poc_server.py"),
                 b"--port", b"8765", b""])


def _release_bindings(root, previous, refused):
    if not _ordinary_host():
        raise ValueError("ordinary product host required")
    inventory = set(os.listdir(root))
    if any(not re.fullmatch(r"run-[0-9a-f]{32}", name) for name in inventory):
        raise ValueError("unexpected reception entry")
    if _REFUSED not in inventory:
        raise ValueError("refused run missing")
    names = "\n".join(sorted(inventory - {_REFUSED})).encode("ascii")
    if hashlib.sha256(names).hexdigest() != "ec3fd3004196bec01223b80a9ffedab303ad8a7bd899580180db03097330ed5f":
        raise ValueError("reception inventory changed")
    for run in (previous, refused):
        directory = run._directory(lease=True)
        try:
            if os.listdir(directory) != ["api-key"]:
                raise ValueError("unexpected retained run contents")
        finally:
            os.close(directory)
    raw = previous.load()
    if hashlib.sha256(raw.encode("ascii")).hexdigest() != "6e8990ec0c704b2b8ff6345e958741e8823dc7b2142f65f08d279025ee4b2dd2":
        raise ValueError("previous run changed")
    owner = json.loads(raw)["binding"]
    raw = refused.load()
    if hashlib.sha256(raw.encode("ascii")).hexdigest() != "90ec73f8575a03ffd799ac004c94b7d4ff1acc8e645c0c00dcdd58816921e485":
        raise ValueError("refused run changed")
    run = json.loads(raw)
    # The pinned relay forwards 23 only from the authenticated native process.
    # Its binding must independently match the single binding frame on Windows.
    if (run["exit"] != {"observed": True, "proxy_code": 23} or run["cleanup"] != "unconfirmed" or
            run["outcome"] is not None or run["binding"] == owner):
        raise ValueError("not a pre-registration refusal")
    return owner, run["binding"]


def _release_state(directory):
    entries = set(os.listdir(directory))
    for name in entries:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1 or
                stat.S_IMODE(info.st_mode) != 0o600 or info.st_size != 0):
            return "unconfirmed"
    requests = {name for name in entries if re.fullmatch(r"request-[0-9a-f]{32}", name)}
    if "empty" in entries:
        return "empty" if "intent" in entries and requests else "unconfirmed"
    if "intent" in entries:
        return "unconfirmed"
    completed = {req+"."+state for req in requests for state in ("cancelled", "refused")}
    if entries - requests - completed or any(not ({req+".cancelled", req+".refused"} & entries) for req in requests):
        return "unconfirmed"
    return "unconfirmed" if requests else "available"


def _previous_release_unchanged(directory):
    # New operator authorization; never reset the consumed December 1 operation.
    names = set(os.listdir(directory))
    if (_release_state(directory) != "unconfirmed" or "intent" not in names or "empty" in names or
            hashlib.sha256("\n".join(sorted(names)).encode("ascii")).hexdigest() !=
            "a538feeb5c86b0c5a3685c4bdc09a57234b8389c42cd9a7ae6d5d3d253c7d80c"):
        raise ValueError("previous release changed")


def release_availability():
    import private_store
    root = private_store.PrivateKeyStore(_PRIVATE/"phone-records")
    old = private_store.PrivateKeyStore(root.directory/_PREVIOUS)
    refused = private_store.PrivateKeyStore(root.directory/_REFUSED)
    prior = private_store.PrivateKeyStore(_PRIVATE/"phone-release-20261201")
    try:
        prior_fd = prior._directory(lease=True)
        try: _previous_release_unchanged(prior_fd)
        finally: os.close(prior_fd)
        fd = root._directory()
        try: _release_bindings(fd, old, refused)
        finally: os.close(fd)
        evidence = private_store.PrivateKeyStore(_PRIVATE/"phone-release-authorized-20261202")
        try: directory = evidence._directory()
        except FileNotFoundError: return "available"
        try: return _release_state(directory)
        finally: os.close(directory)
    except (ValueError, OSError, UnicodeError):
        return "unavailable"
    finally:
        prior.close()
        refused.close()
        old.close()
        root.close()


def request_release(worker, cancelled):
    """Hold the reception root and both retained runs through the final acknowledgment."""
    import private_store
    from contextlib import ExitStack
    worker.release_reason = "release-records"
    worker.release_error = None
    worker.release_error_saved = False
    with ExitStack() as stack:
        def hold(path, create=False):
            store = private_store.PrivateKeyStore(path)
            stack.callback(store.close)
            fd = store._directory(lease=True, create=create)
            stack.callback(os.close, fd)
            return store, fd
        root, root_fd = hold(_PRIVATE/"phone-records")
        old, _ = hold(root.directory/_PREVIOUS)
        refused, _ = hold(root.directory/_REFUSED)
        bindings = _release_bindings(root_fd, old, refused)
        _, prior_fd = hold(_PRIVATE/"phone-release-20261201")
        _previous_release_unchanged(prior_fd)
        _, directory = hold(_PRIVATE/"phone-release-authorized-20261202", create=True)
        parent = os.open("..", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
        try: os.fsync(parent)
        finally: os.close(parent)
        if _release_state(directory) != "available" or cancelled.is_set():
            raise ValueError("recovery unavailable")

        def mark(name):
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try: os.fsync(fd)
            finally: os.close(fd)
            os.fsync(directory)

        request = "request-"+secrets.token_hex(16)
        mark(request)
        def grant():
            _previous_release_unchanged(prior_fd)
            if cancelled.is_set() or _release_bindings(root_fd, old, refused) != bindings:
                raise ValueError("recovery no longer owned")
            mark("intent")

        outcome = worker.confirm_release(bindings, cancelled, grant)
        if worker.release_error is not None:
            # Separate immutable sidecar: never add files to the existing
            # release-state directory or reinterpret its intent/outcome markers.
            try:
                _, errors = hold(_PRIVATE/"phone-release-errors", create=True)
                parent = os.open("..", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=errors)
                try: os.fsync(parent)
                finally: os.close(parent)
                fd = os.open(request+".json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                             0o600, dir_fd=errors)
                try:
                    os.fchmod(fd, 0o600)
                    data = json.dumps(worker.release_error, ensure_ascii=True,
                                      separators=(",", ":")).encode("ascii")
                    while data:
                        count = os.write(fd, data)
                        if count <= 0:
                            raise OSError("recovery error record write failed")
                        data = data[count:]
                    os.fsync(fd)
                finally:
                    os.close(fd)
                os.fsync(errors)
                worker.release_error_saved = True
            except (OSError, ValueError):
                pass  # Report unsaved detail; never change the release outcome.
        try:
            mark("empty" if outcome == "empty" else request+"."+outcome)
        except Exception:
            worker.release_reason = "release-save"
            raise
        return outcome


def approved_worker():
    if APPROVED_RELEASE is None:
        return "normal-release-unverified", None
    try:
        script = release_script(APPROVED_RELEASE)
        query = package._request(False)
        files = APPROVED_RELEASE["files"]
        cmd = base64.b64encode(inventory_script(files).encode("utf-16le")).decode("ascii")
        result = subprocess.run([package._PS, "-NoLogo", "-NoProfile", "-NonInteractive",
                                 "-EncodedCommand", cmd], input=json.dumps(query).encode("ascii"),
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=7, check=True)
        state = result.stdout.strip().decode("ascii")
        if state == "build-match":
            return "ready", NormalWorker(script, files)
        return (state if state in {"absent", "conflict", "identity-only"} else "unconfirmed"), None
    except (OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
        return "normal-release-unverified", None


def configure(setup):
    """Read-only package inventory at startup; never activate or access a phone."""
    setup.phone_package_status, setup.phone_worker_factory = approved_worker()
    if setup.phone_worker_factory is not None and setup.port == 8765:
        setup.release_status = release_availability()
