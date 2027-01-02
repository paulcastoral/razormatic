"""Unit tests for razormatic/audio_intel.py (google.genai mocked)."""
from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import numpy as np
import soundfile as sf

from razormatic.audio_intel import analyze_source_highlights


def test_analyze_source_highlights_maps_timestamps_to_bars(tmp_path, monkeypatch):
    # Create a tiny synthetic vocals stem WAV (4s at 16 kHz)
    stems_dir = tmp_path / "stems" / "src_a"
    stems_dir.mkdir(parents=True)
    vocals_wav = stems_dir / "vocals.wav"
    sr = 16000
    sf.write(vocals_wav, 0.2 * np.ones((sr * 4, 2), dtype=np.float32), sr)

    source = {
        "source_id": "src_a",
        "role": "primary",
        "label": "Test Track",
        "stems": {"model": "htdemucs", "vocals": "stems/src_a/vocals.wav"},
    }

    captured = {}
    fake_payload = {
        "highlights": [
            {
                "type": "spoken_word",
                "start_sec": 8.0,   # At 120 BPM (2.0s/bar): bar 5
                "end_sec": 12.0,    # bar 7
                "transcript_or_desc": "Spoken: 'Turn it up'",
                "stem": "vocals",
                "remix_tip": "Tease solo before drop",
            },
            {
                "type": "vocal_hook",
                "start_sec": 54.0,  # At 120 BPM (2.0s/bar): bar 28
                "end_sec": 62.0,    # bar 32
                "transcript_or_desc": "Main chorus hook",
                "stem": "vocals",
                "remix_tip": "Layer over Track B groove",
            },
        ]
    }

    class FakeModels:
        def generate_content(self, model, contents, config):
            captured["model"] = model
            captured["contents"] = contents
            captured["config"] = config
            return SimpleNamespace(text=json.dumps(fake_payload))

    class FakeClient:
        def __init__(self, api_key):
            captured["api_key"] = api_key
            self.models = FakeModels()

    fake_google = types.ModuleType("google")
    fake_genai = types.ModuleType("google.genai")
    fake_types = types.ModuleType("google.genai.types")
    fake_types.GenerateContentConfig = lambda **kw: SimpleNamespace(**kw)
    fake_types.HttpOptions = lambda **kw: SimpleNamespace(**kw)
    fake_types.Part = SimpleNamespace(from_bytes=lambda data, mime_type: {"bytes_len": len(data), "mime": mime_type})
    fake_genai.Client = FakeClient
    fake_genai.types = fake_types
    fake_google.genai = fake_genai

    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)

    out = analyze_source_highlights(source, tmp_path, bpm=120.0, api_key="test-key", model="gemini-3.5-flash")
    assert captured["api_key"] == "test-key"
    assert captured["model"] == "gemini-3.5-flash"
    assert len(out) == 2

    h0, h1 = out
    assert h0["type"] == "spoken_word"
    assert (h0["start_bar"], h0["end_bar"]) == (5, 7)
    assert h0["stem"] == "vocals"
    assert "Turn it up" in h0["transcript_or_desc"]

    assert h1["type"] == "vocal_hook"
    assert (h1["start_bar"], h1["end_bar"]) == (28, 32)
