#!/usr/bin/env python3
"""Read-only G1/G2 prerequisites. Presence is never compatibility or permission.

Doesn't pair Bluetooth, open an audio device, connect SIP, discover keys,
launch Windows tools, modify WSL, or contact any external server.
"""
import sys
sys.dont_write_bytecode = True
import json
import os
from pathlib import Path
import platform
import shutil

PRIVATE = Path(os.environ.get("DENWAMATE_PRIVATE", "/home/user/_temp/DenwaMate"))


def collect():
    release = platform.release()
    bluetooth = Path("/sys/class/bluetooth")
    return {"platform": platform.system(), "release": release,
            "wsl2_observed": "microsoft" in release.lower() and "wsl2" in release.lower(),
            "bluetooth_controllers": len(list(bluetooth.glob("hci*"))) if bluetooth.is_dir() else 0,
            "audio_device_directory": Path("/dev/snd").is_dir(),
            "bluez_cli_present": shutil.which("bluetoothctl") is not None,
             "chan_mobile_module_present": (PRIVATE / ".sortie-env/runtime/usr/lib/x86_64-linux-gnu/asterisk/modules/chan_mobile.so").is_file(),
             "chan_mobile_staged_separately": (PRIVATE / ".sortie-env/mobile/modules/chan_mobile.so").is_file(),
            "usbipd_cli_present": shutil.which("usbipd.exe") is not None}


def report(observed):
    # Keep required outcomes separate from detectable local prerequisites.
    return {"observed": observed, "effects": "read-only; no hardware/API operations",
            "gates": {
                "fixed_hgw": {"status": "not-tested", "needs": ["許可された対象HGWの型番・SIP内線設定", "既存番号での合意済み試験通話"]},
                 "mobile_bluetooth": {"status": "not-tested", "controller_visible": observed["bluetooth_controllers"] > 0,
                                      "module_staged_not_loaded": observed.get("chan_mobile_staged_separately", False),
                                     "needs": ["対象スマホと専用アダプター", "WSL2/BlueZ/chan_mobileでの許可済み試験"]},
                "human_headset": {"status": "not-tested", "device_directory_present": observed["audio_device_directory"],
                                  "needs": ["本人のマイク許可とヘッドセット", "双方向可聴性・エコー・遅延の実測"]},
                "openai_live": {"status": "not-authorized-or-tested-here", "needs": ["本人が明示したAPI環境・費用上限・停止条件"]},
                "windows_wsl2": {"status": "prerequisite-observed-only" if observed["wsl2_observed"] else "not-observed-here",
                                 "needs": ["対象Windows/WSL2で同じローカルPoCを再現", "USB/音声/常駐は別試験"]}},
            "interpretation": "module/device/tool presence is not a successful call, compatibility, authorization, or a completed gate"}


if __name__ == "__main__":
    print(json.dumps(report(collect()), ensure_ascii=False, indent=2))
