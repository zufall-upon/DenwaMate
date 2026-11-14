"""Owned, opt-in PipeWire paths for the existing external PCM caller.

The journal is deliberately small and contains no audio or credentials.  It is
written before every potentially effective operation so a lost pactl reply is
not mistaken for a clean failure.  This does not establish a Dots connection.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import signal
import stat
import subprocess
import threading


class ExternalAudio:
    def __init__(self, journal):
        self.path = Path(journal)
        self.lock = threading.RLock()
        self.record = None
        self.phase = "idle"
        self.reason = "音声経路は未準備です。"
        self.adapter = None
        self.adapter_result = "not-started"
        self._command_lock = threading.RLock()
        self._pending_command = None
        self.confirmed = False
        self._desktop_lease = None

    def _command(self, *args):
        # The UI and the trial watcher can query the same audio object at once.
        # A running command is not an abandoned command until its owner returns
        # (or times out); serialize ownership of the pending-child marker.
        with self._command_lock:
            return self._command_locked(*args)

    def _command_locked(self, *args):
        # subprocess.run(timeout=...) would silently SIGKILL pactl. A mutating
        # request may also have reached the server when its reply is lost, so
        # journal its in-flight state before starting it.
        if not self._reconcile_pending_command():
            raise ValueError("audio command exit unconfirmed")
        mutating = args[0] in {"load-module", "unload-module", "set-source-mute",
                               "set-default-source", "move-sink-input"}
        if mutating:
            if not self.record:
                raise ValueError("audio command has no ownership journal")
            self.record["command_pending"] = True
            self._save()
        try:
            process = subprocess.Popen(["pactl", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        except BaseException:
            if mutating:
                self.record["command_pending"] = False
                try:
                    self._save()
                except BaseException:
                    self.record["command_pending"] = True
                    raise
            raise
        self._pending_command = process
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            # Keep both the child and the durable mutation intent. Never
            # restore settings or unload devices on an unconfirmed exit.
            raise
        self._pending_command = None
        if mutating:
            self.record["command_pending"] = False
            try:
                self._save()
            except BaseException:
                self.record["command_pending"] = True
                raise
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, process.args, output=stdout, stderr=stderr)
        return stdout

    def _reconcile_pending_command(self):
        with self._command_lock:
            return self._reconcile_pending_command_locked()

    def _reconcile_pending_command_locked(self):
        pending = getattr(self, "_pending_command", None)
        journal_pending = bool(self.record and self.record.get("command_pending"))
        if pending is not None:
            if pending.poll() is None:
                return False
            self._pending_command = None
            if journal_pending:
                self.record["command_pending"] = False
                try:
                    self._save()
                except BaseException:
                    self.record["command_pending"] = True
                    raise
            return True
        # A new process cannot establish whether the old command is still
        # alive merely from a journal flag or a reused numeric PID.
        return not journal_pending

    def _query(self, *args):
        return json.loads(self._command("--format=json", *args))

    def _inventory(self):
        items = self._query("list", "modules")
        if not isinstance(items, list):
            raise ValueError("inventory")
        if items and all(isinstance(x, dict) and "index" not in x for x in items):
            text = self._command("list", "short", "modules")
            headers = list(re.finditer(r"(?m)^(\d+)\t([^\t\n]+)\t", text))
            if not headers or headers[0].start() != 0:
                raise ValueError("inventory")
            items = []
            for i, header in enumerate(headers):
                row = text[header.end():headers[i + 1].start() if i + 1 < len(headers) else len(text)]
                if not row.endswith("\n"):
                    raise ValueError("inventory")
                argument, sep, usage = row[:-1].rpartition("\t")
                if not sep or "\n" in usage:
                    raise ValueError("inventory")
                items.append({"index": int(header.group(1)), "name": header.group(2), "argument": argument})
        seen = set()
        for item in items:
            if (not isinstance(item, dict) or type(item.get("index")) is not int or
                    item["index"] < 0 or item["index"] in seen or not isinstance(item.get("name"), str) or
                    not isinstance(item.get("argument") or "", str)):
                raise ValueError("inventory")
            seen.add(item["index"])
        return items

    def _save(self, create=False):
        # Never truncate the only durable copy of effective mutation intents.
        data = json.dumps(self.record, ensure_ascii=True).encode()
        if not create:
            old = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                info = os.fstat(old)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise ValueError("unsafe journal")
            finally:
                os.close(old)
        temporary = self.path.with_name(".dots-journal-" + secrets.token_hex(16))
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            while data:
                written = os.write(fd, data)
                if written <= 0:
                    raise OSError("journal write failed")
                data = data[written:]
            os.fsync(fd)
            if create:
                os.link(temporary, self.path, follow_symlinks=False)
            else:
                os.replace(temporary, self.path)
        finally:
            os.close(fd)
            temporary.unlink(missing_ok=True)
        directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)

    def _claim_desktop_lease(self):
        if self._desktop_lease is not None:
            return
        # All production port journals share runs/. The directory itself is the
        # cooperative lock; an unfinished journal also excludes a different port
        # after its process dies and the OS drops the lock.
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for path in self.path.parent.glob("dots-audio-*.json"):
                if path == self.path:
                    continue
                # Even an empty/corrupt journal can represent a lost adapter or
                # cleanup reply. Only its own port may reconcile and remove it.
                raise ValueError("another port owns shared audio settings")
            self._desktop_lease = fd
        except Exception:
            os.close(fd)
            raise ValueError("shared audio settings already owned or unconfirmed") from None

    def _drop_desktop_lease(self):
        if getattr(self, "_desktop_lease", None) is not None:
            os.close(self._desktop_lease)
            self._desktop_lease = None

    def __del__(self):
        # No audio operations from destruction. Durable journals still exclude
        # another port when an unconfirmed owner object/process disappears.
        self._drop_desktop_lease()

    @staticmethod
    def _fingerprint(item):
        p = item.get("properties") or {}
        return {key: p.get(key) for key in ("object.serial", "application.process.id", "application.process.binary",
                                             "application.name", "media.name")}

    def _streams(self):
        items = self._query("list", "sink-inputs")
        if not isinstance(items, list):
            raise ValueError("stream inventory")
        return items

    def _routing_streams(self):
        """Unknown stream targets cannot establish that an owned device is idle."""
        playback = self._streams()
        captures = self._query("list", "source-outputs")
        for rows, target in ((playback, "sink"), (captures, "source")):
            if (not isinstance(rows, list) or any(
                    not isinstance(row, dict) or type(row.get(target)) is not int or row[target] < 0
                    for row in rows)):
                raise ValueError("stream target inventory unavailable")
        return playback, captures

    @staticmethod
    def _owner_matches(value, module):
        # pactl JSON exposes device owner_module as an integer, but a
        # source-output owner_module can be the same ID as a decimal string.
        return (type(module) is int and module >= 0 and
                ((type(value) is int and value == module) or
                 (type(value) is str and value == str(module))))

    @staticmethod
    def _browser_process(pid):
        try:
            name = os.path.basename(os.readlink(f"/proc/{int(pid)}/exe"))
            return bool(re.fullmatch(r"firefox(?:-esr)?|chrome|chromium(?:-browser)?|brave(?:-browser)?", name, re.I))
        except (OSError, ValueError, TypeError):
            return False

    def _sinks(self):
        items = self._query("list", "sinks")
        if not isinstance(items, list):
            raise ValueError("sink inventory")
        return items

    def _sources(self):
        items = self._query("list", "sources")
        if not isinstance(items, list):
            raise ValueError("source inventory")
        return items

    @staticmethod
    def _device_identity(item):
        serial = (item.get("properties") or {}).get("object.serial")
        if (type(item.get("index")) is not int or not isinstance(item.get("name"), str) or
                not isinstance(serial, str) or not serial.isdigit()):
            raise ValueError("device identity unavailable")
        return {"index": item["index"], "name": item["name"], "serial": serial,
                "owner_module": item.get("owner_module")}

    def _device(self, items, identity):
        matches = [x for x in items if x.get("name") == identity.get("name")]
        if len(matches) != 1 or self._device_identity(matches[0]) != identity:
            raise ValueError("device identity changed")
        return matches[0]

    def _module_devices(self, entry, module):
        spec = entry["spec"]
        if spec[0] == "module-null-sink":
            name = next(x.split("=", 1)[1] for x in spec if x.startswith("sink_name="))
            devices = [x for x in self._sinks() if x.get("name") == name]
            monitors = [x for x in self._sources() if x.get("name") == name + ".monitor"]
            if len(devices) != 1 or len(monitors) != 1:
                raise ValueError("owned device identity unavailable")
            devices += monitors
        else:
            name = next(x.split("=", 1)[1] for x in spec if x.startswith("source_name="))
            devices = [x for x in self._sources() if x.get("name") == name]
            if len(devices) != 1:
                raise ValueError("owned source identity unavailable")
        if any(x.get("owner_module") != module for x in devices):
            raise ValueError("owned device module changed")
        return [self._device_identity(x) for x in devices]

    def _bind_owned_devices(self):
        modules = self._inventory()
        for entry in self.record["attempts"]:
            matches = self._matching_modules(modules, entry["spec"])
            if len(matches) != 1 or str(matches[0]["index"]) != entry["id"]:
                raise ValueError("owned module changed")
            devices = self._module_devices(entry, matches[0]["index"])
            if "devices" in entry and entry["devices"] != devices:
                raise ValueError("owned device changed")
            entry["devices"] = devices
        self._save()

    @staticmethod
    def _process_identity(pid):
        # Only executable and process start time are consulted, never argv or environment.
        try:
            pid = int(pid)
            if pid <= 0:
                raise ValueError("pid")
            exe = os.path.basename(os.readlink(f"/proc/{pid}/exe"))
            stat = Path(f"/proc/{pid}/stat").read_text()
            start = stat[stat.rindex(")") + 2:].split()[19]
            if not exe or not start.isdigit():
                raise ValueError("process identity")
            return {"pid": str(pid), "binary": exe, "start": start}
        except (OSError, ValueError, IndexError, TypeError):
            return None

    @staticmethod
    def _physical_sources(sources):
        # PipeWire identifies ALSA/Bluetooth capture devices as class sound.
        # Monitors and filter sources must never be muted as physical inputs.
        result = []
        for item in sources:
            props = item.get("properties") or {}
            kind = props.get("device.class")
            if kind == "sound":
                if type(item.get("mute")) is not bool:
                    raise ValueError("source mute unavailable")
                result.append(item)
            elif not isinstance(kind, str) or not kind:
                raise ValueError("source classification unavailable")
        return result

    def arm_desktop(self, *, shared_settings=False):
        """Bind the owned microphone; shared input changes require explicit opt-in."""
        with self.lock:
            if type(shared_settings) is not bool:
                raise ValueError("invalid desktop mode")
            if self.phase != "prepared":
                raise ValueError("desktop preparation unavailable")
            self._claim_desktop_lease()
            if self.record.get("desktop"):
                try:
                    desktop = self.record["desktop"]
                    captured_shared = desktop.get("mode", "shared-settings") == "shared-settings"
                    if captured_shared == shared_settings and self._desktop_current():
                        return  # Claim a still-valid preparation without repeating its mutations.
                except Exception:
                    pass
                self._release_locked()
                raise ValueError("desktop preparation changed")
            try:
                self._bind_owned_devices()
                info, sources, sinks = self._query("info"), self._sources(), self._sinks()
                if [info["default_sink_name"], info["default_source_name"]] != self.record["defaults"]:
                    raise ValueError("defaults changed")
                source = next(x for x in sources if x.get("name") == info["default_source_name"])
                sink = next(x for x in sinks if x.get("name") == info["default_sink_name"])
                mic = next(x for x in sources if x.get("name") == self.record["prefix"] + "_mic")
                if source["name"] == mic["name"]:
                    raise ValueError("previous default is owned microphone")
                entry = next(x for x in self.record["attempts"] if x["spec"][0] == "module-remap-source")
                matches = self._matching_modules(self._inventory(), entry["spec"])
                if (len(matches) != 1 or str(matches[0]["index"]) != entry["id"] or
                        mic.get("owner_module") != matches[0]["index"]):
                    raise ValueError("microphone ownership unavailable")
                if not shared_settings:
                    self.record["desktop"] = {"mode": "app-selected", "source": self._device_identity(source),
                                              "sink": self._device_identity(sink), "mic": self._device_identity(mic),
                                              "default_intent": False, "default_applied": False, "mutes": [],
                                              "armed": True}
                    self._save()
                    if not self._desktop_current():
                        raise ValueError("desktop microphone not confirmed")
                    self.reason = "専用マイクを準備しました。Dotsで入力を選択してください。"
                    return
                physical = self._physical_sources(sources)
                desktop = {"mode": "shared-settings", "source": self._device_identity(source), "sink": self._device_identity(sink),
                           "mic": self._device_identity(mic), "default_intent": False,
                           "default_applied": False,
                           "mutes": [{"device": self._device_identity(x), "original": x["mute"],
                                      "intent": False, "applied": False} for x in physical]}
                self.record["desktop"] = desktop
                self._save()
                for entry in desktop["mutes"]:
                    if entry["original"]:
                        continue
                    current = self._device(self._sources(), entry["device"])
                    if current.get("mute") is not False:
                        raise ValueError("source mute changed")
                    entry["intent"] = True
                    self._save()
                    self._command("set-source-mute", entry["device"]["name"], "1")
                    if self._device(self._sources(), entry["device"]).get("mute") is not True:
                        raise ValueError("mute not confirmed")
                    entry["applied"] = True
                    self._save()
                if self._query("info")["default_source_name"] != desktop["source"]["name"]:
                    raise ValueError("default changed")
                self._device(self._sources(), desktop["mic"])
                desktop["default_intent"] = True
                self._save()
                self._command("set-default-source", desktop["mic"]["name"])
                if not self._desktop_current():
                    raise ValueError("desktop settings not confirmed")
                desktop["default_applied"] = True
                self._save()
                self.reason = "専用マイクを一時的な既定入力にしました。Dotsはまだ未接続です。"
            except Exception:
                self._release_locked()
                raise ValueError("desktop preparation failed") from None

    def _desktop_current(self):
        desktop = self.record.get("desktop") if self.record else None
        if not desktop:
            return False
        mode = desktop.get("mode", "shared-settings")
        if mode not in {"app-selected", "shared-settings"}:
            return False
        if mode == "app-selected" and (desktop.get("armed") is not True or
                                      desktop.get("default_intent") is not False or desktop.get("mutes") != []):
            return False
        if mode == "shared-settings" and not desktop.get("default_intent"):
            return False
        sources, sinks, info = self._sources(), self._sinks(), self._query("info")
        self._device(sources, desktop["mic"])
        source_entries = [x for x in self.record["attempts"] if x["spec"][0] == "module-remap-source"]
        if len(source_entries) != 1:
            return False
        matches = self._matching_modules(self._inventory(), source_entries[0]["spec"])
        if (len(matches) != 1 or str(matches[0]["index"]) != source_entries[0]["id"] or
                desktop["mic"]["owner_module"] != matches[0]["index"]):
            return False
        if mode == "app-selected":
            return True
        self._device(sources, desktop["source"])
        self._device(sinks, desktop["sink"])
        if (info.get("default_source_name") != desktop["mic"]["name"] or
                info.get("default_sink_name") != desktop["sink"]["name"]):
            return False
        physical = self._physical_sources(sources)
        if {x["name"] for x in physical} != {x["device"]["name"] for x in desktop["mutes"]}:
            return False
        return all(self._device(sources, x["device"]).get("mute") is True for x in desktop["mutes"])

    def _matching_modules(self, items, spec):
        return [x for x in items if str(x["index"]) not in self.record["baseline"] and
                x["name"] == spec[0] and tuple(shlex.split(x.get("argument") or "")) == tuple(spec[1:])]

    def _owned_module_absent(self, entry, modules):
        """Confirm a previously bound module and its devices have disappeared."""
        ident, spec, recorded = entry.get("id"), entry["spec"], entry.get("devices")
        if not isinstance(ident, str) or not ident.isdigit() or not isinstance(recorded, list):
            return False
        def conflicts(items):
            return any(str(x["index"]) == ident or (x["name"] == spec[0] and
                       tuple(shlex.split(x.get("argument") or "")) == tuple(spec[1:])) for x in items)
        if conflicts(modules):
            return False
        if spec[0] == "module-null-sink":
            module_name = next(x.split("=", 1)[1] for x in spec if x.startswith("sink_name="))
            expected = [(module_name, self._sinks()), (module_name + ".monitor", self._sources())]
        elif spec[0] == "module-remap-source":
            module_name = next(x.split("=", 1)[1] for x in spec if x.startswith("source_name="))
            expected = [(module_name, self._sources())]
        else:
            return False
        if len(recorded) != len(expected):
            return False
        for name, current in expected:
            bound = [x for x in recorded if isinstance(x, dict) and x.get("name") == name]
            if len(bound) != 1:
                return False
            old = bound[0]
            if (type(old.get("index")) is not int or old["index"] < 0 or
                    not isinstance(old.get("serial"), str) or not old["serial"].isdigit() or
                    type(old.get("owner_module")) is not int or old["owner_module"] != int(ident)):
                return False
            for row in current:
                if not isinstance(row, dict):
                    return False
                props = row.get("properties")
                serial = props.get("object.serial") if isinstance(props, dict) else None
                if (type(row.get("index")) is not int or not isinstance(row.get("name"), str) or
                        not isinstance(serial, str) or not serial.isdigit() or
                        row["index"] == old["index"] or row["name"] == name or
                        serial == old["serial"] or row.get("owner_module") == int(ident)):
                    return False
        streams, outputs = self._streams(), self._query("list", "source-outputs")
        if not isinstance(outputs, list):
            return False
        sink_ids = {x["index"] for x in recorded if x["name"] == module_name} if spec[0] == "module-null-sink" else set()
        source_ids = {x["index"] for x in recorded if x["name"] != module_name} if sink_ids else {x["index"] for x in recorded}
        return (all(isinstance(x, dict) and type(x.get("sink")) is int and x["sink"] not in sink_ids for x in streams) and
                all(isinstance(x, dict) and type(x.get("source")) is int and x["source"] not in source_ids for x in outputs) and
                not conflicts(self._inventory()))

    def recover(self):
        """After binding the server port, reconcile only this port's journal."""
        with self.lock:
            if not self.path.exists():
                return
            try:
                self._claim_desktop_lease()
                fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    stat = os.fstat(fd)
                    if stat.st_uid != os.getuid() or stat.st_mode & 0o077 or stat.st_size > 65536:
                        raise ValueError("unsafe journal")
                    with os.fdopen(fd, "r", closefd=False) as file:
                        self.record = json.load(file)
                finally: os.close(fd)
                r = self.record
                if (not isinstance(r, dict) or r.get("version") != 1 or
                        not re.fullmatch(r"dm_dots_[0-9a-f]{32}", r.get("prefix", "")) or
                        not isinstance(r.get("baseline"), list) or not isinstance(r.get("attempts"), list)):
                    raise ValueError("invalid journal")
                prefix = r["prefix"]
                allowed = [
                    ["module-null-sink", "sink_name=" + prefix + "_caller", "sink_properties=device.description=DenwaMate_Dots_caller"],
                    ["module-null-sink", "sink_name=" + prefix + "_return", "sink_properties=device.description=DenwaMate_Dots_return"],
                    ["module-remap-source", "master=" + prefix + "_return.monitor", "source_name=" + prefix + "_mic",
                     "source_properties=device.description=DenwaMate_Dots_microphone"],
                ]
                if (any(not isinstance(x, str) or not x.isdigit() for x in r["baseline"]) or
                        len(r["attempts"]) > 3 or any(not isinstance(x, dict) or x.get("spec") not in allowed or
                        (x.get("id") is not None and (not isinstance(x["id"], str) or not x["id"].isdigit()))
                        for x in r["attempts"])):
                    raise ValueError("invalid ownership record")
                # A complete, untouched pre-desktop preparation can be reused
                # after the former port owner exits. Never adopt routed, partial,
                # adapter-pending, or desktop-mutated state.
                if self._adopt_prepared():
                    self.phase = "prepared"
                    self.reason = "既存の専用経路を引き継ぎました。音声準備を続けてください。"
                    return
                self.phase = "recovering"
                self._release_locked()
            except Exception:
                self.record = None
                self.phase = "unconfirmed"
                self.reason = "以前の音声資源を照合できません。自動再接続せず、回収状態を確認してください。"

    def _adopt_prepared(self):
        r = self.record
        if (r.get("desktop") or r.get("route") or r.get("adapter_pending") or
                r.get("command_pending") or len(r["attempts"]) != 3):
            return False
        try:
            modules = self._inventory()
            owned = []
            for entry in r["attempts"]:
                matches = self._matching_modules(modules, entry["spec"])
                if len(matches) != 1 or entry["id"] is None or str(matches[0]["index"]) != entry["id"]:
                    return False
                if "devices" in entry and self._module_devices(entry, matches[0]["index"]) != entry["devices"]:
                    return False
                owned.append(matches[0]["index"])
            if len(set(owned)) != 3:
                return False
            info, sinks, sources = self._query("info"), self._sinks(), self._sources()
            if [info["default_sink_name"], info["default_source_name"]] != r.get("defaults"):
                return False
            prefix = r["prefix"]
            caller = next(x for x in sinks if x.get("name") == prefix + "_caller")
            returned = next(x for x in sinks if x.get("name") == prefix + "_return")
            mic = next(x for x in sources if x.get("name") == prefix + "_mic")
            monitor = next(x for x in sources if x.get("name") == prefix + "_caller.monitor")
            ret_monitor = next(x for x in sources if x.get("name") == prefix + "_return.monitor")
            if ([caller.get("owner_module"), returned.get("owner_module"), mic.get("owner_module")] != owned or
                    monitor.get("owner_module") != owned[0] or ret_monitor.get("owner_module") != owned[1]):
                return False
            for device in (caller, returned, mic, monitor, ret_monitor):
                self._device_identity(device)
            playback, captures = self._routing_streams()
            if any(x["sink"] in {caller["index"], returned["index"]} for x in playback):
                return False
            if any(x["source"] in {mic["index"], monitor["index"]} for x in captures):
                return False
            internal = [x for x in captures if x["source"] == ret_monitor["index"]]
            props = internal[0].get("properties") if len(internal) == 1 else None
            valid = (len(internal) == 1 and type(internal[0].get("index")) is int and
                     self._owner_matches(internal[0].get("owner_module"), mic.get("owner_module")) and
                     isinstance(props, dict) and props.get("media.name") == "DenwaMate_Dots_microphone input" and
                     props.get("application.process.id") is None and props.get("application.process.binary") is None)
            if valid:
                self._bind_owned_devices()
            return valid
        except (ValueError, KeyError, TypeError, StopIteration, OSError, subprocess.SubprocessError):
            return False

    def prepare(self):
        with self.lock:
            if self.phase != "idle" or self.path.exists():
                raise ValueError("already prepared or recovery unconfirmed")
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._claim_desktop_lease()
            self.phase = "preparing"
            prefix = "dm_dots_" + secrets.token_hex(16)
            self.record = {"version": 1, "prefix": prefix, "baseline": [], "attempts": [], "route": None, "adapter_pending": False}
            try:
                info = self._query("info")
                self.record["defaults"] = [info["default_sink_name"], info["default_source_name"]]
                self.record["baseline"] = [str(x["index"]) for x in self._inventory()]
                existing = {x["name"] for kind in ("sinks", "sources") for x in self._query("list", kind)}
                names = {name: prefix + "_" + name for name in ("caller", "return", "mic")}
                if existing.intersection({*names.values(), names["caller"] + ".monitor"}):
                    raise ValueError("device collision")
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                self._save(create=True)
                specs = [
                    ["module-null-sink", "sink_name=" + names["caller"], "sink_properties=device.description=DenwaMate_Dots_caller"],
                    ["module-null-sink", "sink_name=" + names["return"], "sink_properties=device.description=DenwaMate_Dots_return"],
                    ["module-remap-source", "master=" + names["return"] + ".monitor", "source_name=" + names["mic"],
                     "source_properties=device.description=DenwaMate_Dots_microphone"],
                ]
                for spec in specs:
                    entry = {"spec": spec, "id": None}
                    self.record["attempts"].append(entry)
                    self._save()
                    result = self._command("load-module", *spec).strip()
                    if not result.isdigit():
                        raise ValueError("module id")
                    entry["id"] = result
                    self._save()
                    matches = self._matching_modules(self._inventory(), spec)
                    if len(matches) != 1 or str(matches[0]["index"]) != result:
                        raise ValueError("module identity")
                    entry["devices"] = self._module_devices(entry, matches[0]["index"])
                    self._save()
                info = self._query("info")
                if [info["default_sink_name"], info["default_source_name"]] != self.record["defaults"]:
                    raise ValueError("defaults changed")
                self.phase = "prepared"
                self.reason = "専用経路を準備しました。Dotsはまだ未接続です。"
            except Exception:
                if self.path.exists():
                    self._release_locked()
                else:
                    self.record = None
                    self.phase = "idle"
                    self._drop_desktop_lease()
                if self.phase == "idle":
                    self.reason = "専用経路を準備できませんでした。PipeWireと必要なツールを確認してください。"
                raise ValueError("audio preparation failed") from None

    def candidates(self):
        with self.lock:
            if self.phase not in {"prepared", "routed"}:
                raise ValueError("audio not prepared")
            return [public for public, _output, _capture, _process in self._paired_streams()]

    def _paired_streams(self):
        if not self._desktop_current():
            raise ValueError("desktop settings changed")
        outputs, captures = self._streams(), self._query("list", "source-outputs")
        if not isinstance(captures, list):
            raise ValueError("capture inventory")
        mic = self.record["desktop"]["mic"]["index"]
        result = []
        for output in outputs:
            fp = self._fingerprint(output)
            serial, pid, binary = (fp[k] for k in ("object.serial", "application.process.id", "application.process.binary"))
            if (not isinstance(serial, str) or not serial.isdigit() or
                    not isinstance(pid, str) or not pid.isdigit() or not isinstance(binary, str) or
                    type(output.get("index")) is not int or type(output.get("sink")) is not int):
                continue
            process = self._process_identity(pid)
            if not process or process["binary"] != binary:
                continue
            same_pid = [x for x in captures if self._fingerprint(x).get("application.process.id") == pid]
            if len(same_pid) != 1:
                continue
            capture = same_pid[0]
            incoming = self._fingerprint(capture)
            if (capture.get("source") != mic or type(capture.get("index")) is not int or
                    incoming.get("application.process.binary") != binary or
                    not isinstance(incoming.get("object.serial"), str) or
                    not incoming["object.serial"].isdigit()):
                continue
            public = {"serial": serial, "application": str(fp.get("application.name") or "(名称なし)")[:80],
                      "name": str(fp.get("media.name") or "(名称なし)")[:120],
                      "binary": binary[:120], "pid": pid}
            result.append((public, output, capture, process))
        return result

    def route(self, serial, isolated):
        with self.lock:
            if self.phase != "prepared" or isolated is not True or not isinstance(serial, str):
                raise ValueError("target confirmation required")
            candidates = [x for x in self._paired_streams() if x[0]["serial"] == serial]
            if len(candidates) != 1:
                self.reason = "専用マイクを使用する対象音声を特定できません。他の音声は変更しません。"
                raise ValueError("target unavailable")
            chosen, item, capture, process = candidates[0]
            # Re-observe before changing the route; a reused stream or process
            # identity is not the user's earlier selection.
            again = [x for x in self._paired_streams() if x[0]["serial"] == serial]
            if (len(again) != 1 or again[0][0] != chosen or
                    self._fingerprint(again[0][1]) != self._fingerprint(item) or
                    self._fingerprint(again[0][2]) != self._fingerprint(capture) or again[0][3] != process):
                raise ValueError("target changed")
            item, capture = again[0][1], again[0][2]
            sinks = self._sinks()
            original = [s for s in sinks if s.get("index") == item.get("sink")]
            target = [s for s in sinks if s.get("name") == self.record["prefix"] + "_caller"]
            if len(original) != 1 or len(target) != 1 or original[0]["index"] == target[0]["index"]:
                raise ValueError("route unavailable")
            entry = next(x for x in self.record["attempts"] if x["spec"][0] == "module-null-sink" and
                         "sink_name=" + self.record["prefix"] + "_caller" in x["spec"])
            matches = self._matching_modules(self._inventory(), entry["spec"])
            if (len(matches) != 1 or str(matches[0]["index"]) != entry["id"] or
                    target[0].get("owner_module") != matches[0]["index"]):
                raise ValueError("sink ownership unavailable")
            self.record["route"] = {"index": item["index"], "fingerprint": self._fingerprint(item),
                                    "original_index": original[0]["index"], "original_name": original[0]["name"],
                                    "target_index": target[0]["index"], "original_device": self._device_identity(original[0]),
                                    "target_device": self._device_identity(target[0]),
                                    "capture_index": capture["index"], "capture_fingerprint": self._fingerprint(capture),
                                    "process": process}
            self._save()  # Must precede the move, including a lost response.
            try:
                self._command("move-sink-input", str(item["index"]), str(target[0]["index"]))
                if not self._route_current():
                    raise ValueError("move not confirmed")
                self.phase = "routed"
                self.reason = "対象の入力と出力経路を確認しました。実際のDots接続・聴取は未検証です。"
            except Exception:
                self._release_locked()
                raise ValueError("route move failed") from None

    def _route_current(self):
        route = self.record["route"]
        matches = [x for x in self._streams() if x.get("index") == route["index"] and
                   self._fingerprint(x) == route["fingerprint"]]
        target = [s for s in self._sinks() if s.get("index") == route["target_index"] and
                  s.get("name") == self.record["prefix"] + "_caller"]
        if len(matches) != 1 or len(target) != 1 or matches[0].get("sink") != route["target_index"]:
            return False
        if "target_device" in route:
            self._device(self._sinks(), route["target_device"])
            pairs = self._paired_streams()
            return any(output.get("index") == route["index"] and self._fingerprint(output) == route["fingerprint"] and
                       capture.get("index") == route["capture_index"] and
                       self._fingerprint(capture) == route["capture_fingerprint"] and process == route["process"]
                       for _public, output, capture, process in pairs)
        return False  # Old browser-only journals cannot establish the input route.

    def confirm(self):
        with self.lock:
            if self.phase != "routed" or not self._route_current():
                raise ValueError("target route unavailable")
            self.confirmed = True

    def usable(self):
        with self.lock:
            try: return self.phase == "routed" and self.confirmed and self._route_current()
            except Exception: return False

    def snapshot(self):
        with self.lock:
            names = None
            if self.record and self.phase in {"prepared", "routed"}:
                prefix = self.record["prefix"]
                names = {"caller": prefix + "_caller", "return": prefix + "_return", "mic": prefix + "_mic"}
            return {"phase": self.phase, "reason": self.reason, "devices": names,
                    "manual_confirmed": self.confirmed, "adapter": self.adapter_result,
                    "desktop_armed": bool(self.record and self.record.get("desktop") and
                                          (self.record["desktop"].get("armed") or
                                           self.record["desktop"].get("default_applied"))),
                    "dots_verified": False, "hearing_verified": False}

    def start_adapter(self, port, *, max_seconds=60):
        with self.lock:
            if self.adapter is not None or not self.usable():
                raise ValueError("audio unavailable")
            if type(max_seconds) not in (int, float) or not 0 < max_seconds <= 420:
                raise ValueError("invalid adapter duration")
            names = self.snapshot()["devices"]
            import sys
            helper = str(Path(__file__).with_name("external_pcm_bridge.py"))
            # A crash between spawn and recording a PID cannot prove that no
            # adapter exists. Recovery never signals an unidentified process.
            self.record["adapter_pending"] = True
            self._save()
            self.adapter = subprocess.Popen([sys.executable, "-B", helper, "--port", str(port),
                "--capture-target", names["caller"] + ".monitor", "--playback-target", names["return"],
                "--max-seconds", str(max_seconds),
                "--execute", "--confirm-audio"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.adapter_result = "running"

    def adapter_healthy(self):
        with self.lock:
            return self.adapter is not None and self.adapter.poll() is None and self.usable()

    def release(self):
        with self.lock:
            self._release_locked()
            if self.phase != "idle":
                raise ValueError("audio cleanup unconfirmed")

    def _restore_desktop(self):
        desktop = self.record.get("desktop")
        if not desktop:
            return []
        errors = []
        if desktop.get("default_intent"):
            try:
                self._routing_streams()
                sources = self._sources()
                self._device(sources, desktop["source"])
                self._device(sources, desktop["mic"])
                info = self._query("info")
                if info["default_source_name"] != desktop["mic"]["name"]:
                    # A person (or a lost reply) may have changed it. Do not
                    # replace their choice or claim that our restore ran.
                    raise ValueError("default changed externally")
                self._command("set-default-source", desktop["source"]["name"])
                if self._query("info")["default_source_name"] != desktop["source"]["name"]:
                    raise ValueError("default restore unconfirmed")
                self._device(self._sources(), desktop["source"])
                desktop["default_intent"] = False
                self._save()
            except Exception:
                errors.append("default-source")
        for entry in reversed(desktop.get("mutes", [])):
            if not entry.get("intent"):
                continue
            try:
                device = self._device(self._sources(), entry["device"])
                if entry.get("original") is not False or device.get("mute") is not True:
                    raise ValueError("mute changed externally")
                _, outputs = self._routing_streams()
                if any(x["source"] == device["index"] for x in outputs):
                    raise ValueError("physical source in use")
                self._command("set-source-mute", device["name"], "0")
                if self._device(self._sources(), entry["device"]).get("mute") is not False:
                    raise ValueError("mute restore unconfirmed")
                entry["intent"] = False
                self._save()
            except Exception:
                errors.append("source-mute")
        return errors

    def _release_locked(self):
        errors = []
        self.confirmed = False
        if self.record:
            try:
                self._claim_desktop_lease()
            except ValueError:
                self.phase = "unconfirmed"
                self.reason = "他の音声所有者と競合しています。設定を変更せず回収を保留しました。"
                return
        try:
            command_stopped = self._reconcile_pending_command()
        except Exception:
            command_stopped = False
        if not command_stopped:
            self.phase = "unconfirmed"
            self.reason = "音声設定コマンドの終了を確認できないため、所有資源の復旧を保留しました。"
            return
        if self.adapter is not None:
            try:
                try:
                    code = self.adapter.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    # SIGINT runs the existing adapter's bounded child cleanup.
                    self.adapter.send_signal(signal.SIGINT)
                    code = self.adapter.wait(timeout=8)
                self.adapter_result = "stopped" if code == 0 else "interrupted" if code == 130 else "unconfirmed"
                if code not in (0, 130):
                    raise ValueError("adapter cleanup unconfirmed")
                else:
                    self.record["adapter_pending"] = False
                    self._save()
            except Exception:
                self.adapter_result = "unconfirmed"
                # A timeout or failed child cleanup is not permission to kill
                # the adapter or dismantle the devices it may still be using.
                # Keep the process object and journal for a later reconciliation.
                self.phase = "unconfirmed"
                self.reason = "adapterの終了を確認できないため、所有音声資源と設定の復旧を保留しました。"
                return
            self.adapter = None
        if not self.record:
            self.phase = "unconfirmed"
            self.reason = "所有音声資源の記録を確認できません。"
            return
        if self.record.get("adapter_pending"):
            self.phase = "unconfirmed"
            self.reason = "adapterの終了を確認できないため、所有音声資源と設定の復旧を保留しました。"
            return
        desktop = self.record.get("desktop")
        if desktop:
            try:
                sources = self._sources()
                mic = desktop["mic"]
                if any(row.get("name") == mic["name"] for row in sources):
                    mic = self._device(sources, mic)
                else:
                    # After a successful unload (including a lost reply), the
                    # microphone need not exist anymore. Only acknowledged
                    # shared-setting restoration and proven module/device
                    # absence permit continuing; missing inventory is not proof.
                    if (desktop.get("default_intent") is not False or
                            any(entry.get("intent") is not False for entry in desktop.get("mutes", []))):
                        raise ValueError("desktop restoration still pending")
                    spec = ["module-remap-source", "master=" + self.record["prefix"] + "_return.monitor",
                            "source_name=" + mic["name"],
                            "source_properties=device.description=DenwaMate_Dots_microphone"]
                    pending = [entry for entry in self.record["attempts"] if entry["spec"][0] == "module-remap-source"]
                    entry = pending[0] if len(pending) == 1 else {
                        "id": str(mic["owner_module"]), "spec": spec, "devices": [mic]}
                    if (len(pending) > 1 or entry["spec"] != spec or entry.get("devices") != [mic] or
                            entry.get("id") != str(mic["owner_module"]) or
                            not self._owned_module_absent(entry, self._inventory())):
                        raise ValueError("desktop microphone absence unconfirmed")
                # The remap module's own monitor capture need not expose an
                # application binary. Other unidentified captures are unknown.
                internal_monitors = {row.get("index") for row in sources
                                     if row.get("name") == self.record["prefix"] + "_return.monitor"}
                shared_settings = desktop.get("mode", "shared-settings") == "shared-settings"
                physical_sources = ({row.get("index") for row in self._physical_sources(sources)}
                                    if shared_settings else set())
                outputs = self._query("list", "source-outputs")
                route = self.record.get("route") or {}
                capture_index = route.get("capture_index")
                capture_pid = (route.get("capture_fingerprint") or {}).get("application.process.id")
                if (not isinstance(outputs, list) or
                        any(not isinstance(row, dict) or type(row.get("source")) is not int for row in outputs) or
                        any(row["source"] == mic["index"] or row["source"] in physical_sources or
                            (not isinstance(row.get("properties"), dict)) or
                            (not row["properties"].get("application.process.binary") and not (
                                row["source"] in internal_monitors and type(row.get("index")) is int and
                                self._owner_matches(row.get("owner_module"), mic.get("owner_module")) and
                                row["properties"].get("media.name") == "DenwaMate_Dots_microphone input")) or
                            (capture_index is not None and row.get("index") == capture_index) or
                            (capture_pid is not None and (row.get("properties") or {}).get("application.process.id") == capture_pid) or
                            (row.get("properties") or {}).get("application.process.binary") == "ChatGPT"
                            for row in outputs)):
                    raise ValueError("owned desktop microphone in use or inventory unavailable")
            except Exception:
                # Changing the default source can itself move a still-running
                # desktop recorder to the physical input. Keep the virtual
                # route and physical mute until that recorder has ended.
                self.phase = "unconfirmed"
                self.reason = "専用マイクの録音終了を確認できないため、既定音声とmuteの復旧を保留しました。"
                return
        try:
            self._routing_streams()
        except Exception:
            # Even a pre-desktop journal can encounter another client's stream
            # with an unknown target. Do not move or unload any device then.
            self.phase = "unconfirmed"
            self.reason = "音声streamの接続先を確認できないため、設定変更と回収を保留しました。"
            return
        route = self.record.get("route")
        if route:
            try:
                streams, _ = self._routing_streams()
                matches = [x for x in streams if x.get("index") == route["index"] and
                           self._fingerprint(x) == route["fingerprint"]]
                # A complete inventory can confirm that the selected stream
                # ended. A new stream reusing its index is not ours to move.
                serial = route["fingerprint"].get("object.serial")
                if not matches and (not isinstance(serial, str) or not serial.isdigit() or any(
                        self._fingerprint(x).get("object.serial") == serial for x in streams)):
                    raise ValueError("route identity changed")
                if matches:
                    sinks = self._sinks()
                    original = [s for s in sinks if s.get("index") == route["original_index"] and
                                s.get("name") == route["original_name"]]
                    target = [s for s in sinks if s.get("index") == route["target_index"] and
                              s.get("name") == self.record["prefix"] + "_caller"]
                    if len(matches) != 1 or len(original) != 1:
                        raise ValueError("route identity")
                    if "original_device" in route:
                        self._device(sinks, route["original_device"])
                        self._device(sinks, route["target_device"])
                        if self._process_identity(route["process"]["pid"]) != route["process"]:
                            raise ValueError("process identity changed")
                    if matches[0].get("sink") == route["target_index"]:
                        if len(target) != 1:
                            raise ValueError("target identity")
                        self._command("move-sink-input", str(route["index"]), str(route["original_index"]))
                        streams, _ = self._routing_streams()
                        matches = [x for x in streams if x.get("index") == route["index"] and
                                   self._fingerprint(x) == route["fingerprint"]]
                    if len(matches) != 1 or matches[0].get("sink") != route["original_index"]:
                        raise ValueError("route restore")
                self.record["route"] = None
                self._save()
            except Exception:
                errors.append("route")
        errors.extend(self._restore_desktop())
        for entry in reversed(self.record.get("attempts", [])):
            try:
                modules = self._inventory()
                matches = self._matching_modules(modules, entry["spec"])
                if not matches and self._owned_module_absent(entry, modules):
                    # An unload can succeed even when its reply is lost. Do not
                    # unload by a reused ID; reconcile only proven absence.
                    self.record["attempts"].remove(entry)
                    self._save()
                    continue
                if len(matches) != 1 or (entry["id"] is not None and str(matches[0]["index"]) != entry["id"]):
                    raise ValueError("module identity")
                if "devices" in entry and self._module_devices(entry, matches[0]["index"]) != entry["devices"]:
                    raise ValueError("owned device identity changed")
                # Older journals may only have observed the desktop microphone.
                # Preserve that known identity even before module-device binding.
                if entry["spec"][0] == "module-remap-source" and self.record.get("desktop"):
                    self._device(self._sources(), self.record["desktop"]["mic"])
                # Unloading a device with an unrelated stream on it would move
                # that stream. Leave the module in place rather than do that.
                spec = entry["spec"]
                info = self._query("info")
                if spec[0] == "module-null-sink":
                    name = next(x.split("=", 1)[1] for x in spec if x.startswith("sink_name="))
                    if info.get("default_sink_name") == name or info.get("default_source_name") == name + ".monitor":
                        raise ValueError("owned sink is a default")
                    if name == self.record["prefix"] + "_return" and any(
                            x["spec"][0] == "module-remap-source" for x in self.record["attempts"]):
                        raise ValueError("dependent source still in use")
                    devices = [x for x in self._sinks() if x.get("name") == name]
                    playback, outputs = self._routing_streams()
                    if len(devices) != 1 or any(x["sink"] == devices[0]["index"] for x in playback):
                        raise ValueError("sink in use")
                    # A null sink owns a recording source as well as a playback
                    # device. Removing its monitor could move another client's
                    # recorder to a different input, including a physical mic.
                    sources = self._query("list", "sources")
                    monitor = devices[0].get("monitor_source")
                    # pactl versions expose the sink's monitor as either its
                    # numeric index or its name. Resolve that explicit reference,
                    # and bind both devices to the module just verified above.
                    monitors = [x for x in sources if type(x.get("index")) is int and
                                x.get("name") == name + ".monitor" and
                                x.get("owner_module") == matches[0]["index"] and
                                ((type(monitor) is int and x["index"] == monitor) or
                                 (isinstance(monitor, str) and x["name"] == monitor))]
                    if (devices[0].get("owner_module") != matches[0]["index"] or
                            len(monitors) != 1 or any(x["source"] == monitors[0]["index"] for x in outputs)):
                        raise ValueError("monitor in use or identity unavailable")
                else:
                    name = next(x.split("=", 1)[1] for x in spec if x.startswith("source_name="))
                    if info.get("default_source_name") == name:
                        raise ValueError("owned source is a default")
                    devices = [x for x in self._query("list", "sources") if x.get("name") == name]
                    _, outputs = self._routing_streams()
                    if (len(devices) != 1 or devices[0].get("owner_module") != matches[0]["index"] or
                            any(x["source"] == devices[0]["index"] for x in outputs)):
                        raise ValueError("source in use")
                self._command("unload-module", str(matches[0]["index"]))
                if self._matching_modules(self._inventory(), entry["spec"]):
                    raise ValueError("module remains")
                self.record["attempts"].remove(entry)
                self._save()
            except Exception:
                errors.append("module")
        try:
            info = self._query("info")
            desktop = self.record.get("desktop") or {}
            if (desktop.get("mode", "shared-settings") != "app-selected" and
                    [info["default_sink_name"], info["default_source_name"]] != self.record.get("defaults")):
                errors.append("defaults")
        except Exception:
            errors.append("defaults")
        if not errors:
            try:
                self.path.unlink()
            except OSError:
                errors.append("journal")
        if errors:
            self.phase = "unconfirmed"
            self.reason = "音声経路またはadapterの回収を確認できません。再接続せず状態を確認してください。"
        else:
            self.record = None
            self.phase = "idle"
            self._drop_desktop_lease()
            self.reason = "所有した音声経路を解除しました。Dotsの接続・聴取は未確認です。"
