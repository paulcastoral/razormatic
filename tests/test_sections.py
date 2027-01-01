"""Unit tests for v2 detect_sections (allin1 mocked)."""
from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import numpy as np
import soundfile as sf

from razormatic.sections import detect_sections


def test_detect_sections_snaps_merges_and_normalizes_rms(tmp_path, monkeypatch):
    # 120 BPM, 4/4 => 1 bar = 2.0s; 32 bars = 64.0s
    sr = 22050
    bar_sec = 2.0
    total_sec = 64.0
    y = np.zeros(int(total_sec * sr), dtype=np.float32)

    # Low energy intro (bars 1-9 => 0-16s), loud chorus (bars 9-25 => 16-48s), medium outro (48-64s)
    t = np.arange(int(16 * sr)) / sr
    y[: int(16 * sr)] = 0.1 * np.sin(2 * np.pi * 220 * t)
    t2 = np.arange(int(32 * sr)) / sr
    y[int(16 * sr) : int(48 * sr)] = 0.8 * np.sin(2 * np.pi * 220 * t2)
    t3 = np.arange(int(16 * sr)) / sr
    y[int(48 * sr) :] = 0.4 * np.sin(2 * np.pi * 220 * t3)

    wav_path = tmp_path / "track.wav"
    sf.write(wav_path, y, sr)

    fake_result = SimpleNamespace(
        segments=[
            SimpleNamespace(start=0.2, end=15.6, label="intro"),
            # Adjacent identical labels should merge
            SimpleNamespace(start=16.3, end=31.9, label="chorus"),
            SimpleNamespace(start=32.1, end=47.7, label="chorus"),
            # Tiny sliver that snaps to zero length should be dropped
            SimpleNamespace(start=47.9, end=48.1, label="break"),
            SimpleNamespace(start=48.2, end=63.9, label="outro"),
        ]
    )

    fake_allin1 = types.ModuleType("allin1")
    fake_allin1.analyze = lambda paths, device="cpu", keep_byproducts=False: fake_result
    monkeypatch.setitem(sys.modules, "allin1", fake_allin1)

    secs = detect_sections(wav_path, bpm=120.0, snap_bars=4, device="cpu")
    assert len(secs) == 3
    assert [s["id"] for s in secs] == ["sec_0", "sec_1", "sec_2"]
    assert [s["label"] for s in secs] == ["intro", "chorus", "outro"]
    assert (secs[0]["start_bar"], secs[0]["end_bar"]) == (1, 9)
    assert (secs[1]["start_bar"], secs[1]["end_bar"]) == (9, 25)
    assert (secs[2]["start_bar"], secs[2]["end_bar"]) == (25, 33)

    # Energy normalized to max RMS (chorus = 1.0)
    assert secs[1]["energy"] == 1.0
    assert 0.0 < secs[0]["energy"] < secs[2]["energy"] < secs[1]["energy"]


def test_detect_sections_uses_downbeats_and_cpu_fallback(tmp_path, monkeypatch):
    sr = 22050
    y = 0.5 * np.ones(int(32 * sr), dtype=np.float32)
    wav_path = tmp_path / "downbeats.wav"
    sf.write(wav_path, y, sr)

    calls = []

    def fake_analyze(paths, device="cpu", keep_byproducts=False):
        calls.append(device)
        if device == "mps":
            raise RuntimeError("MPS unsupported")
        return {
            "segments": [
                {"start": 0.0, "end": 16.0, "label": "verse"},
                {"start": 16.0, "end": 32.0, "label": "drop"},
            ]
        }

    fake_allin1 = types.ModuleType("allin1")
    fake_allin1.analyze = fake_analyze
    monkeypatch.setitem(sys.modules, "allin1", fake_allin1)

    downbeats = [float(i * 2.0) for i in range(16)]
    secs = detect_sections(wav_path, bpm=120.0, downbeats=downbeats, snap_bars=4, device="mps")
    assert calls == ["mps", "cpu"]
    assert len(secs) == 2
    assert secs[0]["label"] == "verse"
    assert secs[1]["label"] == "drop"
    assert secs[0]["start_bar"] == 1
    assert secs[1]["end_bar"] == 17
