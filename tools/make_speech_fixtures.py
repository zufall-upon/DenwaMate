#!/usr/bin/env python3
"""Generate bounded, synthetic Japanese test speech offline. Never uses an API."""
import sys
sys.dont_write_bytecode = True
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import wave

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = Path(os.environ.get("DENWAMATE_PRIVATE", "/home/user/_temp/DenwaMate"))
TTS = PRIVATE / ".sortie-env/runtime/usr/bin/espeak-ng"
SCRIPTS = {
    "caller": ("架空の青木です。見積もりの相談です。名前は春野に訂正します。番号は控えます。",
               "かくうの あおきです。みつもりの そうだんです。なまえは はるのに ていせいします。ばんごうは ひかえます。"),
    "prompt": ("お名前とご用件を教えてください。折り返しの番号は任意です。",
               "おなまえと ごようけんを おしえてください。おりかえしの ばんごうは にんいです。"),
    "operator": ("お電話かわりました。春野さまですね。ご用件をうかがいます。",
                 "おでんわ かわりました。はるのさまですね。ごようけんを うかがいます。"),
}


def main():
    if not TTS.is_file():
        raise SystemExit(f"existing offline TTS missing: {TTS}; fixtures are still checked in")
    target = ROOT / "fixtures/speech"
    target.mkdir(exist_ok=True)
    (PRIVATE / "runs").mkdir(parents=True, exist_ok=True)
    receipt = {"synthetic": True, "language": "ja", "sample_rate": 8000, "channels": 1,
               "encoding": "PCM16LE", "tts": subprocess.check_output([str(TTS), "--version"], text=True).strip(),
               "tts_args": ["-v", "ja", "-s", "275"],
               "ffmpeg": subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0],
               "clips": {}}
    with tempfile.TemporaryDirectory(prefix="speech-generate-", dir=PRIVATE / "runs") as temporary:
        run = Path(temporary)
        for name, (text, reading) in SCRIPTS.items():
            source, converted = run / "tts.wav", run / "converted.wav"
            subprocess.run([str(TTS), "-v", "ja", "-s", "275", "-w", str(source), reading], check=True, timeout=30)
            subprocess.run(["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
                            "-af", "volume=0.6", "-ac", "1", "-ar", "8000", "-c:a", "pcm_s16le", str(converted)],
                           check=True, timeout=30)
            with wave.open(str(converted), "rb") as wav:
                pcm = wav.readframes(wav.getnframes())
            pcm += bytes((-len(pcm)) % 320)
            path = target / (name + ".wav")
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                wav.writeframes(pcm)
            receipt["clips"][name] = {"file": path.name, "text": text, "reading": reading,
                                       "frames": len(pcm) // 2, "duration_seconds": len(pcm) / 16000,
                                       "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (target / "manifest.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
