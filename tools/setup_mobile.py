#!/usr/bin/env python3
"""Prepare the matching Ubuntu chan_mobile package without loading any module.

No install scripts, dlopen/ldd, Asterisk startup or Bluetooth commands are run.
The pinned package avoids replacing the working PBX or building all of Asterisk.
"""
import sys
sys.dont_write_bytecode = True
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

VERSION = "1:22.5.2~dfsg+~cs6.15.60671435-1"
STEM = "asterisk_22.5.2~dfsg+~cs6.15.60671435"
MOBILE_DEB = "asterisk-mobile_22.5.2~dfsg+~cs6.15.60671435-1_amd64.deb"
POOL = "https://archive.ubuntu.com/ubuntu/pool/universe/a/asterisk/"
ASSETS = {
    MOBILE_DEB: "b498bb79bd051d36e3c500bf36f6b7798f19e932d3c2c7d4f8f38903cc9c68a5",
    STEM + "-1.dsc": "634a4cc7eb090f843892d1567b8a5b13d376a7f2b178c4b4da2baf4fc024c653",
    STEM + ".orig.tar.xz": "221311daf0ebd6b7f836377659419981dc9a8ebd1ea9eb65791086bf154f0581",
    STEM + "-1.debian.tar.xz": "c4277fa6a0446615ab907af2ed1ed7e052b9016b7ee6b4646d8b9a795b1ead35",
}
PRIVATE = Path(os.environ.get("DENWAMATE_PRIVATE", "/home/user/_temp/DenwaMate"))
DEST = PRIVATE / ".sortie-env/mobile"
DOWNLOADS = PRIVATE / "downloads/mobile"
MODULE_MEMBER = "./usr/lib/x86_64-linux-gnu/asterisk/modules/chan_mobile.so"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(name, digest, allow_fetch):
    path = DOWNLOADS / name
    if not path.exists():
        if not allow_fetch:
            raise RuntimeError("missing pinned asset; use --fetch explicitly: " + name)
        partial = path.with_name(path.name + ".part")
        try:
            subprocess.run(["curl", "-fLsS", "--max-time", "90", "-o", str(partial), POOL + name], check=True)
            if sha(partial) != digest:
                raise ValueError("download SHA256 mismatch: " + name)
            partial.rename(path)
        finally:
            partial.unlink(missing_ok=True)
    if sha(path) != digest:
        raise ValueError("retained asset SHA256 mismatch; left unchanged: " + name)
    return path


def deb_files(path):
    return tarfile.open(fileobj=io.BytesIO(subprocess.check_output(["dpkg-deb", "--fsys-tarfile", str(path)])))


def copy_member(archive, member, target):
    info = archive.getmember(member)
    if not info.isfile():
        raise ValueError("expected a regular archive member: " + member)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(archive.extractfile(info).read())


def prepare(allow_fetch=False):
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    paths = {name: fetch(name, digest, allow_fetch) for name, digest in ASSETS.items()}
    metadata = subprocess.check_output(["dpkg-deb", "-f", str(paths[MOBILE_DEB])], text=True)
    for field in ("Package: asterisk-mobile", "Version: " + VERSION, "Source: asterisk", "Architecture: amd64",
                  "Depends: asterisk (= " + VERSION + ")"):
        if field not in metadata:
            raise ValueError("package metadata mismatch: " + field)
    with deb_files(paths[MOBILE_DEB]) as archive:
        copy_member(archive, MODULE_MEMBER, DEST / "modules/chan_mobile.so")
        copy_member(archive, "./usr/share/doc/asterisk-mobile/copyright", DEST / "copyright")
    with tarfile.open(paths[STEM + ".orig.tar.xz"]) as archive:
        for original, target in (("addons/chan_mobile.c", "chan_mobile.c"),
                                 ("configs/samples/chan_mobile.conf.sample", "chan_mobile.conf.sample"),
                                 ("include/asterisk/module.h", "module.h"), (".version", "upstream-version")):
            copy_member(archive, "asterisk-22.5.2/" + original, DEST / "source" / target)
    mobile_patches = []
    with tarfile.open(paths[STEM + "-1.debian.tar.xz"]) as archive:
        selected = ("debian/rules", "debian/control", "debian/changelog", "debian/asterisk-mobile.install")
        for member in archive.getmembers():
            if member.isfile() and (member.name in selected or member.name.startswith("debian/patches/")):
                if ".." in Path(member.name).parts:
                    raise ValueError("unsafe source member")
                copy_member(archive, member.name, DEST / "source" / member.name)
                if member.name.startswith("debian/patches/") and b"chan_mobile" in archive.extractfile(member).read():
                    mobile_patches.append(member.name)
    if mobile_patches:
        raise ValueError("review package patches before assuming upstream mobile source: " + repr(mobile_patches))
    (DEST / "package-control.txt").write_text(metadata)
    receipt = {"package_version": VERSION, "selection": "matching-distribution-binary; no local rebuild",
               "assets": [{"file": name, "sha256": digest, "url": POOL + name} for name, digest in ASSETS.items()],
               "module_sha256": sha(DEST / "modules/chan_mobile.so"),
               "mobile_source_sha256": sha(DEST / "source/chan_mobile.c"),
               "package_patches_mentioning_mobile": mobile_patches,
               "validation_scope": "static only; not loaded; HFP/SCO/ABI runtime behavior unverified",
               "dsc_signature_verified": False}
    (DEST / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    from mobile_profile import synthetic_profile
    synthetic_profile().write(DEST / "synthetic-profile")
    print("Prepared pinned chan_mobile separately from the working module directory; NOT LOADED.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch", action="store_true", help="allow explicit HTTPS downloads of missing pinned assets")
    prepare(parser.parse_args().fetch)
