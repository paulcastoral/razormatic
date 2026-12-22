"""The Rebuild tab: blocks of the song and samples on a timeline of their own."""
import numpy as np
import pytest

from razormatic import audio as A
from razormatic import project as proj
from test_review import song  # noqa: F401  (the 8 s, 120 BPM fixture: drums ramp up, bass is flat)

SR = A.SR


def lane(i, **k):
    return {"id": i, "name": i.title(), "src": i, **k}


def block(p, name, t0, t1, part=None):
    return p.make_blocks([{"lane": name, "t0": t0, "t1": t1}], part)[0]["sid"]


def test_song_pieces_in_a_new_order(song):
    p = proj.Project.get(song)
    a, b = block(p, "drums", 0, 2), block(p, "drums", 4, 6)
    p.put_rebuild({"lanes": [lane("drums")], "clips": [
        {"id": "1", "sid": b, "lane": "drums", "at": 0}, {"id": "2", "sid": a, "lane": "drums", "at": 2}]})
    x, src = p.rebuild_lane("drums"), p.lane_array("drums")
    assert len(x) == 4 * SR and p.rebuild_seconds() == 4.0
    assert np.allclose(x[SR // 2: SR], src[4 * SR + SR // 2: 5 * SR], atol=1e-3)
    assert np.allclose(x[2 * SR + SR // 2: 3 * SR], src[SR // 2: SR], atol=1e-3)
    assert not p.meta["out"].get("arrangement")                         # the song itself is untouched
    assert block(p, "drums", 0, 2) == a                                 # adding it again doesn't copy it again


def test_pieces_that_follow_on_play_straight_through(song):
    p = proj.Project.get(song)
    a, b = block(p, "bass", 0, 2), block(p, "bass", 2, 4)
    one = [{"id": "1", "sid": a, "lane": "bass", "at": 0}, {"id": "2", "sid": b, "lane": "bass", "at": 2}]
    p.put_rebuild({"lanes": [lane("bass")], "clips": one})
    x = p.rebuild_lane("bass")
    assert np.min(np.abs(x[2 * SR - 200: 2 * SR + 200])) > 0.099        # no dip at the join
    p.put_rebuild({"clips": [{**one[1], "at": 0}, {**one[0], "at": 2}]})
    assert np.min(np.abs(p.rebuild_lane("bass")[2 * SR - 200: 2 * SR + 200])) < 0.01     # swapped: de-clicked


def test_blocks_loop_trim_and_split(song):
    p = proj.Project.get(song)
    s = block(p, "drums", 4, 5)
    put = lambda *cs: p.put_rebuild({"lanes": [lane("drums")], "clips": [{"id": str(i), "sid": s, "lane": "drums", **c} for i, c in enumerate(cs)]})
    src = p.lane_array("drums")[4 * SR: 5 * SR]
    put({"at": 0, "len": 3.5})                                          # 3 and a half times around
    x = p.rebuild_lane("drums")
    for k in (0, 1, 2):
        assert np.allclose(x[k * SR + 500: k * SR + 900], src[500:900], atol=1e-3)
    assert np.max(np.abs(x[int(3.51 * SR):])) == 0
    whole = x
    put({"at": 0, "len": 1.25}, {"at": 1.25, "off": 0.25, "len": 2.25})  # split: sounds the same
    assert np.allclose(p.rebuild_lane("drums"), whole, atol=1e-3)
    with pytest.raises(ValueError):
        put({"at": 0, "len": 0.0})


def test_silent_lanes_and_bad_ones(song):
    p = proj.Project.get(song)
    got = p.make_blocks([{"lane": "drums", "t0": 0, "t1": 0.0001}, {"lane": "bass", "t0": 0, "t1": 1}, {"lane": "nope", "t0": 0, "t1": 1}], "Verse 1")
    assert [g["lane"] for g in got] == ["bass"] and got[0]["info"]["part"] == "Verse 1"
    with pytest.raises(KeyError):
        p.put_rebuild({"lanes": [lane("bass")], "clips": [{"id": "1", "sid": "gone", "lane": "bass", "at": 0}]})
    assert p.rebuild()["clips"] == []


def test_blocks_stay_out_of_the_samplers_list(song):
    from razormatic import server
    p = proj.Project.get(song)
    keep = p.grab("bass", 0, 1)["id"]
    a = block(p, "drums", 0, 2)
    assert [s["id"] for s in server.samples(song)["samples"]] == [keep]
    p.keep_block(a)                                                     # opened in the Sampler: now it's listed
    assert {s["id"] for s in server.samples(song)["samples"]} == {keep, a}
    b = block(p, "drums", 2, 4)
    p.rebuild_state(prune=True)
    assert b not in p.samples() and a in p.samples()


def test_rebuild_becomes_a_song(song):
    p = proj.Project.get(song)
    d, b = block(p, "drums", 4, 8), block(p, "bass", 0, 4)
    p.put_rebuild({"name": "My version", "lanes": [lane("drums", gain_db=-6), lane("bass"), {"id": "x", "name": "Horn stab!"}],
                   "clips": [{"id": "1", "sid": d, "lane": "drums", "at": 0}, {"id": "2", "sid": b, "lane": "bass", "at": 0},
                             {"id": "3", "sid": b, "lane": "x", "at": 2, "len": 1}]})
    q = proj.Project.get(p.rebuild_to_song())
    assert q.meta["name"] == "My version" and q.meta["stage"] == "ready" and q.id != p.id
    assert q.meta["out"]["stems"] == ["drums", "bass", "horn_stab"] and q.lane_label("horn_stab") == "Horn stab"
    assert abs(q.meta["out"]["duration"] - 4.0) < 1e-6
    x = q.lane_array("drums")
    assert abs(x[2 * SR, 0] / p.lane_array("drums")[6 * SR, 0] - 10 ** (-6 / 20)) < 0.01
    assert np.allclose(sum(q.lane_arrays().values()), A.load(q.path("warped.wav")), atol=1e-3)
    q.sections(quick=True)                                              # and the rest of the app works on it
    assert q.grab("horn_stab", 2, 3)["duration"] == 1.0
    q.warp_plan("auto", 120.0, 0.0)


def test_mute_and_solo_decide_whats_exported(song, tmp_path, monkeypatch):
    from razormatic import export
    monkeypatch.setattr(export, "EXPORTS", tmp_path / "exports")
    p = proj.Project.get(song)
    b = block(p, "bass", 0, 2)
    clips = [{"id": "1", "sid": b, "lane": "bass", "at": 0}, {"id": "2", "sid": b, "lane": "two", "at": 0}]
    p.put_rebuild({"lanes": [lane("bass"), lane("two", mute=True)], "clips": clips})
    f = p.export_rebuild()["path"]
    assert abs(A.load(f)[SR, 0] - 0.1) < 1e-3
    p.put_rebuild({"lanes": [lane("bass", mute=True), lane("two", mute=True)], "clips": clips})
    with pytest.raises(ValueError):
        p.export_rebuild()


def test_new_song_keeps_the_part_names(song):
    p = proj.Project.get(song)
    a, b = block(p, "bass", 0, 2, "Chorus 2"), block(p, "bass", 4, 6, "DJ intro")
    p.put_rebuild({"lanes": [lane("bass")], "clips": [{"id": "1", "sid": b, "lane": "bass", "at": 0}, {"id": "2", "sid": a, "lane": "bass", "at": 2}]})
    secs = proj.Project.get(p.rebuild_to_song()).sections(quick=True)
    assert [(s["name"], s["kind"], s["t0"], s["t1"]) for s in secs] == [("DJ intro", "Intro", 0.0, 2.0), ("Chorus 2", "Chorus", 2.0, 4.0)]


def test_deleting_a_sample_takes_it_off_the_timeline(song):
    p = proj.Project.get(song)
    s = p.grab("bass", 0, 1)["id"]
    p.put_rebuild({"lanes": [lane("bass")], "clips": [{"id": "1", "sid": s, "lane": "bass", "at": 0}]})
    p.delete_sample(s)
    assert p.rebuild()["clips"] == [] and p.rebuild_lanes() == {}


def test_reversed_blocks(song):
    p = proj.Project.get(song)
    s = block(p, "drums", 4, 6)
    src = p.lane_array("drums")[4 * SR: 6 * SR]
    put = lambda **c: p.put_rebuild({"lanes": [lane("drums")], "clips": [{"id": "1", "sid": s, "lane": "drums", "at": 0, **c}]})
    put(rev=True)
    assert np.allclose(p.rebuild_lane("drums")[500:-500], src[::-1][500:-500], atol=1e-3)
    # the first half second, backwards: off counts from the end (what the app sends: secs - off - len)
    put(rev=True, off=1.5, len=0.5)
    assert np.allclose(p.rebuild_lane("drums")[500:SR // 2 - 500], src[:SR // 2][::-1][500:-500], atol=1e-3)
    put()
    assert "rev" not in p.rebuild()["clips"][0]
    assert np.allclose(p.rebuild_lane("drums")[500:-500], src[500:-500], atol=1e-3)


def test_late_rebuild_settings_dont_reach_the_song():
    from razormatic.player import Player
    pl = Player.__new__(Player)
    import threading
    pl.lock, pl.state, pl.loaded, pl.eqz = threading.RLock(), {}, "x:mix", {}
    pl.set(lane="rb:1", settings={"solo": True})
    pl.set(lane="drums", settings={"gain_db": -3})
    assert pl.state == {"drums": {"gain_db": -3}}
