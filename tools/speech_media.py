"""Checked-in synthetic speech and waveform observations, not recognition."""
from array import array
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import sys
import wave

DIRECTORY = Path(__file__).resolve().parents[1] / "fixtures/speech"


@lru_cache(maxsize=3)
def load_clip(name):
    if name not in {"caller", "prompt", "operator"}:
        raise ValueError("unknown synthetic speech clip")
    manifest = json.loads((DIRECTORY / "manifest.json").read_text())
    info = manifest["clips"][name]
    path = DIRECTORY / (name + ".wav")
    if info["file"] != path.name or hashlib.sha256(path.read_bytes()).hexdigest() != info["sha256"]:
        raise ValueError("speech fixture receipt mismatch")
    with wave.open(str(path), "rb") as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 8000):
            raise ValueError("speech fixture must be mono PCM16/8k")
        samples = array("h", wav.readframes(wav.getnframes()))
    if sys.byteorder != "little":
        samples.byteswap()
    if len(samples) != info["frames"] or not (8000 <= len(samples) <= 96000) or len(samples) % 160:
        raise ValueError("invalid bounded speech fixture length")
    return samples


class ClipCycle:
    def __init__(self, name):
        self.samples = load_clip(name)
        self.position = 0

    def take(self, count):
        result = [self.samples[(self.position + i) % len(self.samples)] for i in range(count)]
        self.position = (self.position + count) % len(self.samples)
        return result

    def reset(self):
        self.position = 0


def features(samples):
    """16 block means of a 160-sample frame; synthetic-fixture diagnostics only."""
    return [sum(samples[i:i+10]) / 10 for i in range(0, 160, 10)]


def correlation(a, b):
    dot = sum(x*y for x, y in zip(a, b))
    norm = math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
    return dot / norm if norm else 0.0


def anchors(reference):
    frames = [(i, list(reference[i:i+160])) for i in range(0, len(reference), 160)]
    frames.sort(key=lambda pair: sum(x*x for x in pair[1]), reverse=True)
    chosen = []
    for index, frame in frames:
        if sum(x*x for x in frame) < 160 * 300**2:
            break
        if all(abs(index - old_index) >= 1600 and correlation(features(frame), features(old)) < 0.9 for old_index, old in chosen):
            chosen.append((index, frame))
        if len(chosen) == 5:
            break
    if len(chosen) < 4:
        raise AssertionError("speech fixture lacks four distinct non-silent anchors")
    return sorted(chosen)


def match_waveform(reference, observed, reduced=False):
    """Match distinct non-silent waveform anchors; no semantic/quality claim."""
    expected = [features(frame) if reduced else frame for _, frame in anchors(reference)]
    if not observed:
        return [0.0] * len(expected)
    vectors = [list(frame) for frame in observed if len(frame) == (16 if reduced else 160)]
    return [max((correlation(a, b) for b in vectors), default=0.0) for a in expected]
