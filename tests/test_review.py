"""Regressions found in the December 2026 review: each of these failed before its fix."""
import json
import threading

import numpy as np
import pytest

from razormatic import audio as A
from razormatic import project as proj

SR = A.SR


@pytest.fixture
def song(tmp_path, monkeypatch):
    """A ready 8-second song: a drum lane and a bass lane, 120 BPM."""
    monkeypatch.setattr(proj, "PROJECTS", tmp_path)
    d = tmp_path / "song-1"
    (d / "stems").mkdir(parents=True)
    n = 8 * SR
    ramp = np.linspace(0, 0.8, n, dtype=np.float32)          # level = position, so a cut shows where it's from
    A.save(d / "stems" / "drums.wav", np.stack([ramp, ramp], 1))
    A.save(d / "stems" / "bass.wav", np.full((n, 2), 0.1, dtype=np.float32))
    A.save(d / "warped.wav", np.stack([ramp, ramp], 1))
    meta = {"id": "song-1", "name": "Song", "stage": "ready", "source": "warped.wav", "grid": {"bpm": 120.0, "bar1": 0.0},
            "analysis": {"beats": [0.5 * i for i in range(16)], "bpm_detected": 120.0, "duration": 8.0, "keys": []},
            "out": {"stems": ["drums", "bass"], "duration": 8.0, "bpm": 120.0, "bar1": 0.0, "key": "8A"}}
    (d / "project.json").write_text(json.dumps(meta))
    return "song-1"


def test_a_long_job_keeps_what_you_did_meanwhile(song):
    job = proj.Project.get(song)                    # a split / tagging job starts ...
    s = proj.Project.get(song).grab("bass", 1, 2)   # ... you grab a sample while it runs ...
    job.meta["out"]["sections_by"] = "all-in-one"
    job.save()                                      # ... and it finishes
    m = json.loads((proj.PROJECTS / song / "project.json").read_text())
    assert s["id"] in m["samples"] and m["out"]["sections_by"] == "all-in-one"


def test_many_requests_at_once_lose_nothing(song):
    ts = [threading.Thread(target=lambda i=i: proj.Project.get(song).grab("bass", i * 0.2, i * 0.2 + 0.1)) for i in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(json.loads((proj.PROJECTS / song / "project.json").read_text())["samples"]) == 12


def test_cut_comes_from_the_sample_even_after_an_edit(song):
    p = proj.Project.get(song)
    s = p.grab("drums", 4, 6)
    p.edit("delete", 0, 2)                          # everything moves 2 s earlier
    c = p.extract(s["id"], 0.5, 1.0)
    want, got = p.sample_raw(s["id"]), p.sample_raw(c["id"])
    assert np.allclose(got[1000], want[int(0.5 * SR) + 1000], atol=1e-3)


def test_cut_works_on_an_imported_sample(song, tmp_path):
    p = proj.Project.get(song)
    A.save(tmp_path / "hit.wav", np.random.default_rng(1).normal(0, 0.1, (SR // 2, 2)).astype(np.float32))
    s = p.import_sample(tmp_path / "hit.wav")
    assert abs(p.extract(s["id"], 0.1, 0.3)["duration"] - 0.2) < 0.01


def test_a_failed_edit_changes_nothing(song):
    from fastapi import HTTPException
    from razormatic import server
    p = proj.Project.get(song)
    s = p.grab("bass", 0, 2)
    p.assign_pad(0, s["id"])
    before = json.dumps(p.pads()[0]["params"], sort_keys=True)
    with pytest.raises(HTTPException):
        server.edit_pad(song, 0, {"start": 1.0, "end": 1.0})
    assert json.dumps(proj.Project.get(song).pads()[0]["params"], sort_keys=True) == before
    c = p.add_clip(s["id"], 1.0)
    with pytest.raises(KeyError):
        p.clip_batch(delete=[c["id"]], add=[{"sid": "gone", "at": 0}])
    assert [x["id"] for x in proj.Project.get(song).clips()] == [c["id"]]


def test_removed_soloed_lane_doesnt_silence_the_song():
    from razormatic.player import Player
    p = Player.__new__(Player)
    p.lock, p.state, p.eqz, p.audition, p.loop, p.pos, p.click = threading.RLock(), {}, {}, None, None, 0, False
    p.lanes = {"drums": np.ones((100, 2), np.float32), "copy:x": np.ones((100, 2), np.float32)}
    p.loaded = "x:mix"
    p.set(lane="copy:x", settings={"solo": True})
    p.set_lane_audio("copy:x", None)
    out = np.zeros((50, 2), np.float32)
    p._mix(out, 0, 50)
    assert out[0, 0] == 1.0


def test_a_kit_name_cant_escape_the_kits_folder(tmp_path, monkeypatch):
    from razormatic import sampler as smp
    monkeypatch.setattr(smp, "KITS", tmp_path / "kits")
    (tmp_path / "keep.txt").write_text("x")
    smp.export_kit([("a", np.zeros((100, 2), np.float32))] + [None] * 15, "..")
    assert (tmp_path / "keep.txt").exists()


def test_grid_slices_past_16_pads_stay_the_same_length(song):
    p = proj.Project.get(song)
    s = p.grab("bass", 0, 8)
    pads = p.slice_sample(s["id"], "grid", 8)       # 32 eighths: pad 16 isn't "the rest of the song"
    assert abs((pads[15]["params"]["end"] - pads[15]["params"]["start"]) - 0.25) < 0.01


def test_library_follows_a_resplit_stem(tmp_path, monkeypatch):
    from razormatic import sorter
    monkeypatch.setattr(sorter, "ROOT", tmp_path / "library")
    f = tmp_path / "drums.wav"
    f.write_bytes(b"old")
    it = {"song": "s", "name": "Drums", "stem_type": "Drums", "bpm": 120, "tags": [], "file_path": str(f), "lib_path": None}
    it["lib_path"] = sorter.route(it)
    f.unlink()
    f.write_bytes(b"new")                           # split again: a new file at the same path
    new = sorter.route(it)
    assert open(new, "rb").read() == b"new" and len(list((tmp_path / "library").rglob("*.wav"))) == 1


def test_adding_a_changed_pad_keeps_the_first_one(song, tmp_path, monkeypatch):
    from razormatic import labeler, library, sorter
    monkeypatch.setattr(library, "DB", tmp_path / "library.db")
    monkeypatch.setattr(sorter, "ROOT", tmp_path / "library")
    monkeypatch.setattr(labeler, "available", lambda: False)
    p = proj.Project.get(song)
    a, b = p.grab("bass", 0, 1), p.grab("drums", 4, 5)
    p.assign_pad(0, a["id"])
    p.add_to_library([{"kind": "pad", "ref": "0"}])
    p.assign_pad(0, b["id"])
    p.add_to_library([{"kind": "pad", "ref": "0"}])
    assert len(library.for_project(song)) == 2 and len(list((tmp_path / "library").rglob("*.wav"))) == 2


def test_sections_note_clears_and_leaves_no_files(song, monkeypatch):
    from razormatic import structure
    p = proj.Project.get(song)
    monkeypatch.setattr(structure, "available", lambda: True)

    def boom(*a):
        raise RuntimeError("no")
    monkeypatch.setattr(structure, "analyze", boom)
    p.sections(redo=True)
    assert p.meta["out"]["sections_note"] and not p.path("structure").exists()
    monkeypatch.setattr(structure, "analyze", lambda *a: [{"start": 0, "end": 8, "label": "verse"}])
    p.sections(redo=True)
    assert "sections_note" not in p.meta["out"]


def test_one_broken_project_doesnt_hide_the_rest(song):
    d = proj.PROJECTS / "broken"
    d.mkdir()
    (d / "project.json").write_text("{")
    assert [x["id"] for x in proj.Project.all()] == [song]


def test_silence_says_why_it_cant_be_analyzed(monkeypatch):
    from razormatic import analyze as an
    monkeypatch.setattr(an, "track_beats", lambda *a, **kw: (np.array([]), np.array([]), "x"))
    with pytest.raises(ValueError, match="beat"):
        an.analyze("x", np.zeros((SR * 2, 2), np.float32))


def test_browser_flag_without_a_command(monkeypatch):
    from razormatic import cli
    got = {}
    monkeypatch.setattr(cli, "_cmd_app", lambda a: got.update(browser=a.browser))
    monkeypatch.setattr("sys.argv", ["razormatic", "--browser"])
    cli.main()
    assert got == {"browser": True}


def test_cloud_gpu_choice_redeploys(monkeypatch):
    from razormatic import cloudsep
    v = cloudsep.code_version()
    monkeypatch.setattr(cloudsep, "GPU", "L40S")
    assert cloudsep.code_version() != v


def test_instruments_never_split_on_this_mac(song, monkeypatch, tmp_path):
    from fastapi import HTTPException
    from razormatic import cloudsep, instsep, server, settings, stems
    monkeypatch.setattr(settings, "PATH", tmp_path / "settings.json")
    settings.PATH.write_text('{"instruments_on": "mac"}')        # an old "This Mac" choice changes nothing
    monkeypatch.setattr(cloudsep, "available", lambda: (False, "not signed in"))

    def local(*a, **k):
        raise AssertionError("ran on the Mac")
    monkeypatch.setattr(instsep, "run", local)
    monkeypatch.setattr(instsep, "_run", local)
    with pytest.raises(HTTPException, match="cloud GPU"):
        server.process(song, {"stems": "inst"})                   # refused before the warp starts
    p = proj.Project.get(song)
    p.meta["out"]["stems"].append("other")
    with pytest.raises(RuntimeError, match="not signed in"):
        p.split_deeper("other")
    with pytest.raises(RuntimeError, match="not signed in"):
        stems._separate(p.path("warped.wav"), tmp_path / "o", quality="inst")


def test_keeping_a_sample_doesnt_freeze_the_sound():
    """The pitch search on a loop used to hold Python's lock (and so the audio callback) for its whole run."""
    import time
    from razormatic import sampler as smp
    smp.free_pyin()
    x = np.random.default_rng(0).normal(0, 0.1, (SR * 6, 2)).astype(np.float32)      # nothing for aubio: pYIN runs
    smp.detect_pitch(x[:SR])
    gaps, on = [], [1]

    def tick():
        last = time.perf_counter()
        while on:
            time.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now
    t = threading.Thread(target=tick)
    t.start()
    smp.detect_pitch(x)
    on.clear()
    t.join()
    assert max(gaps) < 0.25


def test_a_kept_loop_carries_on_from_the_same_spot():
    from razormatic.player import Player
    p = Player.__new__(Player)
    p.lock, p.pv, p.pv_pos, p.pv_loop = threading.Lock(), None, 0, False
    a, b = np.zeros((1000, 2), np.float32), np.ones((1000, 2), np.float32)
    p.preview(b, True, carry=True)
    assert p.pv is None                       # stopped meanwhile: stays quiet
    p.preview(a, True)
    p._mix_preview(np.zeros((1300, 2), np.float32), 1300)
    p.preview(b, True, carry=True)
    assert p.pv is b and p.pv_pos == 300 and p.pv_loop


def test_highlighted_part_loops_with_the_samples_settings(song, monkeypatch):
    from razormatic import server
    p = proj.Project.get(song)
    s = p.grab("drums", 0, 4)
    p.samples()[s["id"]]["params"] = {"reverse": True}
    got = {}

    class Fake:
        def preview(self, data, loop=None, carry=False):
            got.update(data=data, loop=loop)

        def status(self):
            return {}
    monkeypatch.setattr(server, "player", lambda: Fake())
    server.player_preview({"project": song, "sid": s["id"], "sel": [2.0, 1.0], "loop": True})
    x = got["data"]
    assert abs(len(x) / SR - 1.0) < 0.02 and got["loop"]
    assert x[len(x) // 10, 0] > x[-len(x) // 10, 0]               # only that second, and still reversed
    assert p.samples()[s["id"]]["params"] == {"reverse": True}    # the sample itself is untouched
