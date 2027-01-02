"""Unit tests for Gemini API arrangement generation (google.genai mocked)."""
from __future__ import annotations

import json
import sys
import types
from types import SimpleNamespace

import pytest

from razormatic.remix_ai import build_project_context, generate_arrangement, validate_arrangement


SAMPLE_PROJECT = {
    "schema_version": 2,
    "master": {"bpm": 126.0, "key": "8A", "time_signature": [4, 4], "total_bars": 128},
    "sources": [
        {
            "source_id": "src_a",
            "role": "primary",
            "label": "Vintage Pop",
            "stems": {"model": "v1-Small", "vocals": "a/v.wav", "drums": "a/d.wav", "other": "a/o.wav"},
            "sections": [
                {"id": "sec_0", "label": "verse", "start_bar": 1, "end_bar": 17, "energy": 0.5},
                {"id": "sec_1", "label": "chorus", "start_bar": 17, "end_bar": 33, "energy": 0.95},
            ],
        },
        {
            "source_id": "src_b",
            "role": "donor",
            "label": "Club Groove",
            "stems": {"model": "v1-Small", "drums": "b/d.wav", "bass": "b/b.wav"},
            "sections": [
                {"id": "sec_0", "label": "drop", "start_bar": 1, "end_bar": 33, "energy": 1.0},
            ],
        },
    ],
}


def test_build_project_context_strips_model_key():
    ctx = build_project_context(SAMPLE_PROJECT)
    assert ctx["master"]["bpm"] == 126.0
    assert ctx["sources"][0]["stems"] == ["vocals", "drums", "other"]
    assert "model" not in ctx["sources"][0]["stems"]
    assert ctx["sources"][1]["stems"] == ["drums", "bass"]


def test_build_project_context_includes_pinned_chops():
    proj = {
        **SAMPLE_PROJECT,
        "samples": {
            "s1": {
                "name": "Spoken Hook",
                "lane": "vocals",
                "t0": 8.0,
                "t1": 16.0,
                "start_bar": 5,
                "end_bar": 9,
                "include_in_remix": True,
            },
            "s2": {
                "name": "Ignored Chop",
                "lane": "drums",
                "include_in_remix": False,
            },
        },
    }
    ctx = build_project_context(proj)
    assert "pinned_chops" in ctx
    assert len(ctx["pinned_chops"]) == 1
    assert ctx["pinned_chops"][0]["name"] == "Spoken Hook"
    assert ctx["pinned_chops"][0]["source_id"] == "src_a"
    assert ctx["pinned_chops"][0]["stem"] == "vocals"


def test_generate_arrangement_mocked_client(monkeypatch):
    captured = {}
    valid_payload = {
        "lanes": [
            {
                "lane_id": "lane_drums",
                "name": "Club Drums",
                "ableton_bus": "DRUMS",
                "clips": [
                    {
                        "clip_id": "c1",
                        "source_id": "src_b",
                        "stem": "drums",
                        "src_start_bar": 1,
                        "src_length_bars": 16,
                        "dest_start_bar": 1,
                        "dest_length_bars": 16,
                        "loop": True,
                        "gain_db": 0.0,
                    }
                ],
                "automation": [],
            },
            {
                "lane_id": "lane_vox",
                "name": "Lead Vox",
                "ableton_bus": "VOCALS",
                "clips": [
                    {
                        "clip_id": "c2",
                        "source_id": "src_a",
                        "stem": "vocals",
                        "src_start_bar": 17,
                        "src_length_bars": 16,
                        "dest_start_bar": 17,
                        "dest_length_bars": 16,
                        "loop": False,
                        "gain_db": -1.5,
                    }
                ],
                "automation": [
                    {
                        "param": "hpf_freq_norm",
                        "points": [{"bar": 17, "value": 0.6}, {"bar": 21, "value": 0.0}],
                    }
                ],
            },
        ]
    }

    class FakeModels:
        def generate_content(self, model, contents, config):
            captured["model"] = model
            captured["contents"] = contents
            captured["config"] = config
            return SimpleNamespace(text=json.dumps(valid_payload))

    class FakeClient:
        def __init__(self, api_key):
            captured["api_key"] = api_key
            self.models = FakeModels()

    fake_google = types.ModuleType("google")
    fake_genai = types.ModuleType("google.genai")
    fake_types = types.ModuleType("google.genai.types")
    fake_types.GenerateContentConfig = lambda **kw: SimpleNamespace(**kw)
    fake_genai.Client = FakeClient
    fake_genai.types = fake_types
    fake_google.genai = fake_genai

    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)

    out = generate_arrangement(SAMPLE_PROJECT, "Make a club edit", api_key="test-key", model="gemini-2.5-flash")
    assert captured["api_key"] == "test-key"
    assert captured["model"] == "gemini-2.5-flash"
    assert "src_a" in captured["contents"]
    assert "Make a club edit" in captured["contents"]
    assert captured["config"].response_mime_type == "application/json"
    assert len(out["lanes"]) == 2
    assert out["lanes"][1]["clips"][0]["stem"] == "vocals"


def test_validate_arrangement_rejects_bad_source_and_stem():
    bad_source = {
        "lanes": [
            {
                "lane_id": "l1",
                "name": "Bad",
                "ableton_bus": "DRUMS",
                "clips": [
                    {
                        "clip_id": "c1",
                        "source_id": "src_nonexistent",
                        "stem": "drums",
                        "src_start_bar": 1,
                        "src_length_bars": 8,
                        "dest_start_bar": 1,
                        "dest_length_bars": 8,
                    }
                ],
            }
        ]
    }
    with pytest.raises(ValueError, match="unknown source_id"):
        validate_arrangement(bad_source, SAMPLE_PROJECT)

    bad_stem = {
        "lanes": [
            {
                "lane_id": "l1",
                "name": "Bad Stem",
                "ableton_bus": "BASS",
                "clips": [
                    {
                        "clip_id": "c1",
                        "source_id": "src_a",
                        "stem": "bass",  # src_a has vocals/drums/other, not bass
                        "src_start_bar": 1,
                        "src_length_bars": 8,
                        "dest_start_bar": 1,
                        "dest_length_bars": 8,
                    }
                ],
            }
        ]
    }
    with pytest.raises(ValueError, match="unavailable stem"):
        validate_arrangement(bad_stem, SAMPLE_PROJECT)


def test_repair_arrangement_audio_relocates_silent_clip(tmp_path):
    import numpy as np
    import soundfile as sf
    from razormatic.remix_ai import repair_arrangement_audio

    # 120 BPM, 4/4 => 2.0s per bar. 16 bars = 32.0s.
    # Bars 1-8 silent, bars 9-16 loud!
    sr = 16000
    bar_samples = sr * 2
    y = np.zeros((bar_samples * 16, 2), dtype=np.float32)
    t = np.arange(bar_samples * 8) / sr
    y[bar_samples * 8 :, 0] = 0.5 * np.sin(2 * np.pi * 110 * t)
    y[bar_samples * 8 :, 1] = 0.5 * np.sin(2 * np.pi * 110 * t)

    stem_path = tmp_path / "stems" / "src_b" / "drums.wav"
    stem_path.parent.mkdir(parents=True)
    sf.write(stem_path, y, sr)

    proj = {
        "master": {"bpm": 120.0, "time_signature": [4, 4]},
        "sources": [
            {
                "source_id": "src_b",
                "role": "donor",
                "stems": {"drums": "stems/src_b/drums.wav"},
            }
        ],
    }
    arr = {
        "lanes": [
            {
                "lane_id": "l_drums",
                "name": "Drums",
                "ableton_bus": "DRUMS",
                "clips": [
                    {
                        "clip_id": "c1",
                        "source_id": "src_b",
                        "stem": "drums",
                        "src_start_bar": 1.0,  # silent!
                        "src_length_bars": 8.0,
                        "dest_start_bar": 1.0,
                        "dest_length_bars": 8.0,
                        "loop": True,
                        "gain_db": 0.0,
                    }
                ],
                "automation": [],
            }
        ]
    }
    repaired = repair_arrangement_audio(arr, proj, tmp_path)
    clip = repaired["lanes"][0]["clips"][0]
    assert clip["src_start_bar"] == 9.0
    assert clip["src_length_bars"] == 8.0


def test_validate_arrangement_allows_secondary_layering_buses():
    arr = {
        "lanes": [
            {
                "lane_id": "d2",
                "name": "Donor Drums Layer",
                "ableton_bus": "DRUMS_2",
                "clips": [
                    {
                        "clip_id": "cd2",
                        "source_id": "src_b",
                        "stem": "drums",
                        "src_start_bar": 1,
                        "src_length_bars": 8,
                        "dest_start_bar": 1,
                        "dest_length_bars": 8,
                        "loop": True,
                        "gain_db": -5.0,
                    }
                ],
                "automation": [],
            },
            {
                "lane_id": "b2",
                "name": "Donor Bass Layer",
                "ableton_bus": "BASS_2",
                "clips": [
                    {
                        "clip_id": "cb2",
                        "source_id": "src_b",
                        "stem": "bass",
                        "src_start_bar": 1,
                        "src_length_bars": 8,
                        "dest_start_bar": 1,
                        "dest_length_bars": 8,
                        "loop": True,
                        "gain_db": -6.0,
                    }
                ],
                "automation": [],
            },
        ]
    }
    out = validate_arrangement(arr, SAMPLE_PROJECT)
    assert [l["ableton_bus"] for l in out["lanes"]] == ["DRUMS_2", "BASS_2"]
