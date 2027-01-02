"""Unit tests verifying parallel Modal stem splitting & thread-safe project.json writes."""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import soundfile as sf

from razormatic import stems as stems_mod
from razormatic.project import Project


def _make_wav(path: Path, seconds: float = 0.5, sr: int = 16000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, 0.1 * np.ones((int(seconds * sr), 2), dtype=np.float32), sr)
    return path


def test_modal_split_runs_in_parallel_without_clobbering(tmp_path, monkeypatch):
    proj_dir = tmp_path / "parallel-demo"
    proj_dir.mkdir()
    _make_wav(proj_dir / "sources" / "src_a" / "warped.wav")
    _make_wav(proj_dir / "sources" / "src_b" / "warped.wav")

    (proj_dir / "project.json").write_text(json.dumps({
        "id": "parallel-demo",
        "name": "Parallel Demo",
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

    import threading
    active = 0
    max_active = 0
    gate = threading.Lock()
    entered = threading.Barrier(2, timeout=2.0)

    def fake_modal_separate(wav, out_dir, progress=lambda p, m: None, quality="fission_cloud"):
        nonlocal active, max_active
        with gate:
            active += 1
            max_active = max(max_active, active)
        entered.wait()  # proves both threads enter fake_modal_separate concurrently
        time.sleep(0.2)
        with gate:
            active -= 1
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        return {s: _make_wav(out_dir / f"{s}.wav", seconds=0.2) for s in ("drums", "bass", "vocals", "other")}

    monkeypatch.setattr(stems_mod, "separate", fake_modal_separate)
    proj = Project(proj_dir)

    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [
            ex.submit(proj.split_source_stems, "src_a", "fission_cloud", True),
            ex.submit(proj.split_source_stems, "src_b", "fission_cloud", True),
        ]
        results = [f.result() for f in futs]
    elapsed = time.monotonic() - t0

    assert max_active == 2, f"Expected 2 concurrent Modal calls, saw {max_active}"
    assert all(not cached for _, cached in results)

    saved = json.loads((proj_dir / "project.json").read_text())
    by_id = {s["source_id"]: s for s in saved["sources"]}
    assert by_id["src_a"]["stems"]["drums"] == "stems/src_a/drums.wav"
    assert by_id["src_b"]["stems"]["drums"] == "stems/src_b/drums.wav"
