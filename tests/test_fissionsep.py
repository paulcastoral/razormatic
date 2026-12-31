"""Tests for Meta Stem Fission integration and Demucs fallback."""
from __future__ import annotations

import io
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from razormatic import fissionsep, stems


def test_stems_routes_fast_and_clean_to_fission(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fissionsep, "available", lambda: True)

    def fake_run(wav, out_dir, progress=lambda p, m: None, model="v1-Small", quality=None):
        calls.append((model, wav, out_dir))
        out = {s: out_dir / f"{s}.wav" for s in fissionsep.STEMS}
        return out

    monkeypatch.setattr(fissionsep, "_run", fake_run)
    wav = tmp_path / "song.wav"
    wav.write_bytes(b"")

    res_fast = stems._separate(wav, tmp_path / "fast", quality="fast")
    res_clean = stems._separate(wav, tmp_path / "clean", quality="clean")

    assert calls[0][0] == "v1-Small"
    assert calls[1][0] == "v1-Large"
    assert set(res_fast) == set(fissionsep.STEMS)
    assert set(res_clean) == set(fissionsep.STEMS)


def test_stems_falls_back_to_demucs_when_fission_missing(tmp_path, monkeypatch):
    import sys
    import types
    cmds = []
    monkeypatch.setattr(fissionsep, "available", lambda: False)
    monkeypatch.setitem(sys.modules, "razormatic.analyze", types.SimpleNamespace(_device=lambda: "cpu"))

    class FakeProc:
        def __init__(self, cmd, **kw):
            cmds.append(cmd)
            self.stdout = io.StringIO("100%|####| 1/1\n")

        def wait(self):
            model = cmds[-1][cmds[-1].index("-n") + 1]
            out_idx = cmds[-1].index("-o") + 1
            src = Path(cmds[-1][out_idx]) / model / "song"
            src.mkdir(parents=True, exist_ok=True)
            for s in ("drums", "bass", "vocals", "other"):
                (src / f"{s}.wav").write_bytes(b"RIFF")
            return 0

    monkeypatch.setattr(stems.subprocess, "Popen", FakeProc)
    wav = tmp_path / "song.wav"
    wav.write_bytes(b"RIFF")

    res_fast = stems._separate(wav, tmp_path / "out_fast", quality="fast")
    res_clean = stems._separate(wav, tmp_path / "out_clean", quality="clean")

    assert cmds[0][cmds[0].index("-n") + 1] == "htdemucs"
    assert cmds[1][cmds[1].index("-n") + 1] == "htdemucs_ft"
    assert set(res_fast) == {"drums", "bass", "vocals", "other"}
    assert set(res_clean) == {"drums", "bass", "vocals", "other"}


def test_stems_available_either_engine(monkeypatch):
    monkeypatch.setattr(fissionsep, "available", lambda: True)
    monkeypatch.setattr(stems, "demucs_available", lambda: False)
    assert stems.available() is True

    monkeypatch.setattr(fissionsep, "available", lambda: False)
    monkeypatch.setattr(stems, "demucs_available", lambda: True)
    assert stems.available() is True

    monkeypatch.setattr(fissionsep, "available", lambda: False)
    monkeypatch.setattr(stems, "demucs_available", lambda: False)
    assert stems.available() is False


def test_fissionsep_run_parses_progress_and_result(tmp_path, monkeypatch):
    monkeypatch.setattr(fissionsep, "available", lambda: True)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    created = {}
    for s in fissionsep.STEMS:
        p = out_dir / f"{s}.wav"
        p.write_bytes(b"RIFF")
        created[s] = str(p)

    stdout = "\n".join([
        "PROGRESS 0.05 Loading Stem Fission Small on CPU",
        "PROGRESS 0.50 Splitting stems on CPU · Stem Fission Small",
        "RESULT " + json.dumps(created),
        "",
    ])
    fake_proc = MagicMock()
    fake_proc.stdout = io.StringIO(stdout)
    fake_proc.wait.return_value = 0
    monkeypatch.setattr(fissionsep.subprocess, "Popen", lambda *a, **kw: fake_proc)

    seen = []
    files = fissionsep._run(tmp_path / "song.wav", out_dir, progress=lambda p, m: seen.append((p, m)), model="v1-Small")

    assert set(files) == set(fissionsep.STEMS)
    assert seen[0][0] == pytest.approx(0.05)
    assert seen[1][0] == pytest.approx(0.50)
    assert seen[-1] == (1.0, "Separated")


def test_fissionsep_run_raises_on_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(fissionsep, "available", lambda: True)
    fake_proc = MagicMock()
    fake_proc.stdout = io.StringIO("boom\n")
    fake_proc.wait.return_value = 1
    monkeypatch.setattr(fissionsep.subprocess, "Popen", lambda *a, **kw: fake_proc)

    with pytest.raises(RuntimeError, match="Stem Fission failed: boom"):
        fissionsep._run(tmp_path / "song.wav", tmp_path / "out", model="v1-Small")
