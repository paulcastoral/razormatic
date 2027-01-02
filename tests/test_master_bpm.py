"""Unit tests for PATCH /api/projects/{pid}/master (editable Master BPM)."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from razormatic import server
from razormatic.project import Project


def test_patch_master_bpm_persists_and_validates(tmp_path, monkeypatch):
    proj_dir = tmp_path / "bpm-demo"
    proj_dir.mkdir()
    (proj_dir / "project.json").write_text(json.dumps({
        "id": "bpm-demo",
        "name": "BPM Demo",
        "schema_version": 2,
        "master": {"bpm": 126.0, "key": "8A", "time_signature": [4, 4], "total_bars": 160},
        "sources": [],
        "arrangement": {"lanes": []},
    }))
    proj = Project(proj_dir)
    monkeypatch.setattr(server, "get", lambda pid: proj)

    client = TestClient(server.app)

    # Valid update
    r = client.patch("/api/projects/bpm-demo/master", json={"bpm": 110.5, "key": "9A", "total_bars": 128, "rewarp": True})
    assert r.status_code == 200
    body = r.json()
    assert body["master"]["bpm"] == 110.5
    assert body["master"]["bpm_custom"] is True
    assert body["master"]["key"] == "9A"
    assert body["master"]["total_bars"] == 128

    # Persisted to disk
    saved = json.loads((proj_dir / "project.json").read_text())
    assert saved["master"]["bpm"] == 110.5
    assert saved["master"]["key"] == "9A"

    # Out-of-bounds BPM rejected
    bad = client.patch("/api/projects/bpm-demo/master", json={"bpm": 42.0})
    assert bad.status_code == 400
