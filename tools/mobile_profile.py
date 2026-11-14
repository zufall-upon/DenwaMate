"""Non-starting, incoming-only chan_mobile profile for one prepared PoC call."""
from dataclasses import dataclass
from pathlib import Path
import os
import re
import shutil
import subprocess
import uuid

import poc_runtime as lab


def validate_prepared_module():
    """Repeat the existing package/hash/ABI/import checks without loading ELF."""
    import setup_mobile as setup
    import json

    def require(condition, reason):
        if not condition:
            raise ValueError("prepared Mobile module: " + reason)

    def output(*args):
        return subprocess.check_output(args, env={**os.environ, "LC_ALL": "C"}, text=True)

    def symbols(path, defined):
        rows = output("nm", "-D", "-P", "--defined-only" if defined else "--undefined-only", str(path)).splitlines()
        return {row.split()[0].replace("@@", "@"): row.split()[1] for row in rows if len(row.split()) >= 2}

    for name, digest in setup.ASSETS.items():
        require(setup.sha(setup.DOWNLOADS / name) == digest, "pinned asset mismatch: " + name)
    module = setup.DEST / "modules/chan_mobile.so"
    receipt = json.loads((setup.DEST / "receipt.json").read_text())
    require(receipt["package_version"] == setup.VERSION and receipt["module_sha256"] == setup.sha(module), "receipt mismatch")
    require(receipt["mobile_source_sha256"] == setup.sha(setup.DEST / "source/chan_mobile.c"), "source mismatch")
    with setup.deb_files(setup.DOWNLOADS / setup.MOBILE_DEB) as archive:
        require(module.read_bytes() == archive.extractfile(setup.MODULE_MEMBER).read(), "package module mismatch")
    core = setup.PRIVATE / "downloads/asterisk_1%3a22.5.2~dfsg+~cs6.15.60671435-1_amd64.deb"
    require(setup.sha(core) == "5f3f1ba3c3f8557eb40cb136bfac735c33c3f6c8310b9008d9481f8b81561ce9", "core package mismatch")
    with setup.deb_files(core) as archive:
        require(lab.ASTERISK.read_bytes() == archive.extractfile("./usr/sbin/asterisk").read(), "core runtime mismatch")
    rules = (setup.DEST / "source/debian/rules").read_text()
    abi_match = re.search(r"^SAVED_ABI_HASH = ([0-9a-f]{32})$", rules, re.M)
    require(abi_match is not None and "ADDONS_ENABLE += chan_mobile chan_ooh323" in rules, "package ABI marker missing")
    abi = abi_match.group(1)
    for path in (module, lab.ASTERISK, lab.MODULES / "app_audiosocket.so"):
        require(abi.encode() in path.read_bytes(), "ABI marker mismatch")
    header = output("readelf", "-h", str(module))
    require("ELF64" in header and re.search(r"Type:\s+DYN", header) and "Advanced Micro Devices X86-64" in header,
            "ELF architecture/type mismatch")
    needed = set(re.findall(r"\(NEEDED\).*?\[(.*?)\]", output("readelf", "-d", str(module))))
    require(needed == {"libbluetooth.so.3", "libc.so.6"}, "dependency mismatch")
    libraries = [Path("/usr/lib/x86_64-linux-gnu/libbluetooth.so.3").resolve(),
                 Path("/usr/lib/x86_64-linux-gnu/libc.so.6").resolve()]
    exports = symbols(lab.ASTERISK, True)
    for library in libraries:
        require(library.is_file(), "dependency file missing")
        exports.update(symbols(library, True))
    imports = {name for name, kind in symbols(module, False).items() if kind == "U"}
    require({"ast_module_register", "ast_module_unregister", "ast_channel_register", "hci_open_dev"} <= imports and
            not imports - exports.keys(), "unresolved strong imports or versions")
    return {"module_sha256": setup.sha(module), "package_version": setup.VERSION, "abi_marker": abi,
            "strong_imports": len(imports), "module_loaded": False}


def prepare_private_module_directory(directory):
    """Place verified bytes only in this receiver's new astmoddir; never load."""
    import setup_mobile as setup
    directory = Path(directory)
    config = directory / "etc/asterisk.conf"
    text = config.read_text()
    matches = re.findall(r"(?m)^astmoddir\s*=>\s*(.+?)\s*$", text)
    if matches != [str(lab.MODULES)]:
        raise ValueError("unexpected receiver astmoddir; shared runtime left unchanged")
    evidence = validate_prepared_module()
    private_modules = directory / "modules"
    # Existing runtime files remain untouched, including any existing module.
    shutil.copytree(lab.MODULES, private_modules, ignore=shutil.ignore_patterns("chan_mobile.so"))
    destination = private_modules / "chan_mobile.so"
    shutil.copyfile(setup.DEST / "modules/chan_mobile.so", destination)
    if setup.sha(destination) != evidence["module_sha256"]:
        raise ValueError("private Mobile module copy mismatch")
    config.write_text(text.replace("astmoddir => " + str(lab.MODULES), "astmoddir => " + str(private_modules), 1))
    modules = directory / "etc/modules.conf"
    active = modules.read_text()
    if active.count("noload=chan_mobile.so\n") != 1 or "\nload=chan_mobile.so\n" in active:
        raise ValueError("receiver Mobile module must remain noload")
    # Asterisk reads modules.conf, not this separate future-only preparation.
    future = active.replace("noload=chan_mobile.so\n", "load=chan_mobile.so\n", 1)
    (directory / "etc/mobile-activation.modules.conf").write_text(
        "; PREPARATION ONLY: loading starts Bluetooth operations; separate authorization required.\n" + future)
    return {**evidence, "astmoddir": str(private_modules), "activation": "separate-not-active"}


@dataclass(frozen=True)
class MobileProfile:
    adapter_id: str
    adapter_address: str
    device_id: str
    device_address: str
    rfcomm_port: int
    audio_port: int
    call_record_id: str

    def validate(self):
        for value in (self.adapter_id, self.device_id):
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,30}", value):
                raise ValueError("invalid profile identifier")
            if value.lower() in {"general", "adapter"}:
                raise ValueError("reserved profile section")
        for value in (self.adapter_address, self.device_address):
            if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", value):
                raise ValueError("explicit Bluetooth address required; no discovery")
            if value in {"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"}:
                raise ValueError("invalid Bluetooth address")
        if self.adapter_address == self.device_address:
            raise ValueError("adapter and phone must be distinct")
        for value, maximum in ((self.rfcomm_port, 30), (self.audio_port, 65535)):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("invalid explicit port")
        if not isinstance(self.call_record_id, str) or str(uuid.UUID(self.call_record_id)) != self.call_record_id:
            raise ValueError("canonical internal UUID required")

    def files(self):
        self.validate()
        return {
            "chan_mobile.conf": f"""; PREPARATION ONLY. Loading chan_mobile performs Bluetooth operations.
[general]
interval=30
[adapter]
id={self.adapter_id}
address={self.adapter_address}
[{self.device_id}]
address={self.device_address}
port={self.rfcomm_port}
context=denwamate-mobile-in
adapter={self.adapter_id}
sms=no
""",
            "extensions.conf": lab.audiosocket_dialplan(self.audio_port, self.call_record_id,
                                                        "denwamate-mobile-in", "s"),
            # Never copied into the existing runtime or auto-enabled by setup.
            "modules.conf": "[modules]\nautoload=no\nnoload=chan_mobile.so\n" +
                            "".join(f"load={name}.so\n" for name in
                                    ("pbx_config", "func_strings", "res_audiosocket", "app_audiosocket")),
        }

    def write(self, directory):
        files = self.files()  # Reject the entire invalid profile before writing.
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (directory / name).write_text(content)

    def incoming_files(self, audio_port, call_record_id, generation):
        """Same admission/event/UUID path as incoming_trial, still noload."""
        from dataclasses import replace
        from asterisk_ami import admission_dialplan
        prepared = replace(self, audio_port=audio_port, call_record_id=call_record_id)
        files = prepared.files()
        files["extensions.conf"] = admission_dialplan(audio_port, call_record_id, generation, "denwamate-mobile-in")
        files["modules.conf"] += "load=func_uuid.so\nload=func_channel.so\nload=app_userevent.so\n"
        return files


def synthetic_profile():
    return MobileProfile("synthetic", "02:00:00:00:00:01", "synthetic_phone", "02:00:00:00:00:02",
                         1, 19091, "19d48151-af44-4cc7-8dc2-da92dbcc4c91")
