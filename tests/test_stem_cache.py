"""Unit tests for v2 stem caching and primary legacy field syncing."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import soundfile as sf

from razormatic import stems as stems_mod
from razormatic.project import Project


def _make_wav(path: Path, seconds: float = 1.0, sr: int = 44100) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    y = 0.2 * np.ones((int(seconds * sr), 2), dtype=np.float32)
    sf.write(path, y, sr)
    return path


def test_split_source_stems_caches_and_syncs_primary_only(tmp_path, monkeypatch):
    proj_dir = tmp_path / "demo-cache"
    proj_dir.mkdir()
    warped_a = _make_wav(proj_dir / "sources" / "src_a" / "warped.wav")
    warped_b = _make_wav(proj_dir / "sources" / "src_b" / "warped.wav")

    (proj_dir / "project.json").write_text(json.dumps({
        "id": "demo-cache",
        "name": "Demo Cache",
        "schema_version": 2,
        "master": {"bpm": 126.0, "key": "8A", "time_signature": [4, 4], "total_bars": 64},
        "sources": [
            {
                "source_id": "src_a",
                "role": "primary",
                "label": "Track A",
                "file_path": "sources/src_a/source.wav",
                "warped_audio_path": "sources/src_a/warped.wav",
                "stems": {},
                "sections": [],
            },
            {
                "source_id": "src_b",
                "role": "donor",
                "label": "Track B",
                "file_path": "sources/src_b/source.wav",
                "warped_audio_path": "sources/src_b/warped.wav",
                "stems": {},
                "sections": [],
            },
        ],
        "arrangement": {"lanes": []},
    }))

    calls = []

    def fake_separate(wav, out_dir, progress=lambda p, m: None, quality="fast"):
        calls.append((Path(wav), Path(out_dir), quality))
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        res = {}
        for s in ("drums", "bass", "vocals", "other"):
            p = _make_wav(out_dir / f"{s}.wav", seconds=0.5)
            res[s] = p
        return res

    monkeypatch.setattr(stems_mod, "separate", fake_separate)

    proj = Project(proj_dir)

    # 1. First split on primary writes to stems/src_a/ and syncs legacy fields
    stems_a, cached_a = proj.split_source_stems("src_a", quality="fission_cloud")
    assert cached_a is False
    assert len(calls) == 1
    assert calls[0][1] == proj_dir / "stems" / "src_a"
    assert stems_a["drums"] == "stems/src_a/drums.wav"
    assert (proj_dir / "stems" / "src_a" / "drums.wav").exists()
    # Legacy top-level mirror
    assert (proj_dir / "stems" / "drums.wav").exists()
    assert (proj_dir / "stems" / "wave_drums.json").exists()
    assert (proj_dir / "warped.wav").exists()
    assert (proj_dir / "wave_mix.json").exists()
    assert proj.meta["stage"] == "ready"
    assert proj.meta["out"]["stems"] == ["drums", "bass", "vocals", "other"]

    # 2. Second split without force reuses local cache (no Modal call)
    stems_a2, cached_a2 = proj.split_source_stems("src_a", quality="fission_cloud")
    assert cached_a2 is True
    assert len(calls) == 1
    assert stems_a2["drums"] == "stems/src_a/drums.wav"

    # 3. Split with force=True re-runs separation
    _, cached_a3 = proj.split_source_stems("src_a", quality="fission_cloud", force=True)
    assert cached_a3 is False
    assert len(calls) == 2

    # 4. Donor split writes to stems/src_b/ and does NOT overwrite legacy out/stems
    stems_b, cached_b = proj.split_source_stems("src_b", quality="demucs")
    assert cached_b is False
    assert stems_b["vocals"] == "stems/src_b/vocals.wav"
    assert (proj_dir / "stems" / "src_b" / "vocals.wav").exists()
    assert proj.meta["out"]["stems_quality"] == "fission_cloud"  # primary untouched
