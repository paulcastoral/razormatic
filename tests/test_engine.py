"""Engine checks on a synthetic drifting track. Run: uv run pytest"""
import numpy as np
from pathlib import Path

from razormatic.analyze import analyze, suggest_bpm
from razormatic.player import Player
from razormatic.warp import warp_map, warp_to_grid

from synth import drifting_track


def test_suggest_bpm():
    assert suggest_bpm(121.97) == 122.0
    assert suggest_bpm(61.0) == 122.0
    assert suggest_bpm(244.1) == 122.0
    assert suggest_bpm(118.47) == 118.5


def test_grid_and_warp_on_drifting_track(tmp_path):
    from razormatic import audio
    y, beats, downs = drifting_track(40, drift=2.0)
    f = tmp_path / "drift.wav"
    audio.save(f, y)
    a = analyze(str(f), y)
    tol = 0.01 if a.beat_engine.startswith("beat_this") else 0.025
    assert abs(a.bpm_grid - 122.0) < 0.6
    assert abs(a.bar1 - downs[0]) < 0.04          # bar 1 on the first downbeat
    assert a.keys and a.keys[0]["camelot"] == "8A"  # A minor
    src, dst, bar1 = warp_map(np.array(a.beats), a.bpm_detected, 122.0, a.bar1, 40)
    mapped = np.interp(beats, src, dst)
    p = 60 / 122.0
    err = mapped - (bar1 + np.round((mapped - bar1) / p) * p)
    assert np.ptp(err) < tol                        # every real beat lands on the grid
    r = warp_to_grid(y, a.beats, a.bpm_detected, 122.0, a.bar1)
    assert r.audio.shape[1] == 2 and abs(len(r.audio) / 44100 - 40) < 1.0


def test_player_mixes_lanes_and_click():
    p = Player.__new__(Player)  # no audio device needed
    import threading
    p.lock = threading.Lock(); p.sr = 44100; p.state = {}; p.click = True; p.playing = True; p.pos = 0; p.eqz = {}; p.loop = None
    from razormatic.player import _click
    p._hi, p._lo = _click(44100, 1600), _click(44100, 1000)
    p.lanes = {"a": np.full((44100, 2), 0.1, np.float32), "b": np.full((44100, 2), 0.2, np.float32)}
    p.length = 44100; p.grid = (120.0, 0.0)
    out = np.zeros((1024, 2), np.float32)
    p.state = {"b": {"mute": True}}
    p._cb(out, 1024, None, None)
    assert abs(out[1, 0]) > 0.1                     # click on bar 1
    p.pos = 11025                                   # quarter-second in: between beats
    p._cb(out, 1024, None, None)
    assert np.allclose(out[:, 0], 0.1)              # lane b muted, only lane a
    assert p.pos == 11025 + 1024


def test_sampler_render_pitch_slices():
    from razormatic import sampler as smp
    sr = 44100
    t = np.arange(sr) / sr
    tone = (np.sin(2 * np.pi * 220.0 * t) * 0.5).astype(np.float32)     # A3, one second
    x = np.stack([tone, tone], axis=1)
    p = smp.detect_pitch(x)
    assert p and p["note"] == "A"
    assert smp.semitones_to_key(p["pc"], "8A") == 0                     # already A minor's root
    assert smp.semitones_to_key(p["pc"], "5A") == 3                     # up to C
    up = smp.render(x, {"pitch": 12, "mode": "repitch"})
    assert abs(len(up) - sr / 2) < 2                                    # an octave up plays twice as fast
    keep = smp.render(x, {"pitch": 12, "mode": "keep"})
    assert abs(len(keep) - sr) < sr * 0.02                              # length kept
    trimmed = smp.render(x, {"start": 0.25, "end": 0.75, "reverse": True, "attack": 0.05, "release": 0.05})
    assert abs(len(trimmed) - sr / 2) < 2 and abs(trimmed[0, 0]) < 1e-3
    hits = np.zeros((sr * 2, 2), np.float32)
    for k in range(8):
        s = int(k * 0.25 * sr)
        hits[s:s + 2000] = (np.random.default_rng(k).standard_normal((2000, 1)) * np.exp(-np.arange(2000) / 300)[:, None]).astype(np.float32)
    pts = smp.slice_points(hits, "transient")
    assert len(pts) == 8 and abs(pts[3] - 0.75) < 0.02
    assert len(smp.slice_points(hits, "grid", bpm=120, division=4)) == 4   # 2 s at 120 BPM = one bar


def test_lane_eq_flat_kill_and_blocks():
    from razormatic.audio import eq3, eq_active
    sr = 44100
    t = np.arange(sr) / sr
    x = (np.stack([np.sin(2 * np.pi * 60 * t) + np.sin(2 * np.pi * 1000 * t)] * 2, axis=1) * 0.3).astype(np.float32)
    level = lambda y, f: np.abs(np.fft.rfft(y[sr // 2:, 0]))[int(f / 2)]
    assert not eq_active({"eq_low": 0, "eq_mid": 0})
    y, _ = eq3(x, {"eq_low": -24})                                   # kill the lows
    assert level(y, 60) / level(x, 60) < 0.05 and abs(level(y, 1000) / level(x, 1000) - 1) < 0.02
    whole, _ = eq3(x, {"eq_mid": -6})
    z, parts = None, []
    for i in range(0, sr, 1024):                                     # playback runs block by block
        part, z = eq3(x[i:i + 1024], {"eq_mid": -6}, zi=z)
        parts.append(part)
    assert np.allclose(np.concatenate(parts), whole, atol=1e-6)


def test_player_loops_selection_seamlessly():
    import threading
    from razormatic.player import _click
    p = Player.__new__(Player)
    p.lock = threading.Lock(); p.sr = 1000; p.state = {}; p.click = False; p.playing = True
    p.eqz = {}; p.loop = None; p.grid = (120.0, 0.0)
    p._hi, p._lo = _click(1000, 1600), _click(1000, 1000)
    ramp = np.stack([np.arange(5000, dtype=np.float32) / 10000] * 2, axis=1)
    p.lanes = {"a": ramp}; p.length = 5000
    p.pos = 900
    p.set(loop=[1.0, 1.5])
    out = np.zeros((1000, 2), np.float32)
    p._cb(out, 1000, None, None)
    v = np.round(out[:, 0] * 10000).astype(int)
    assert list(v[598:602]) == [1498, 1499, 1000, 1001]   # last sample of the loop, straight back to its first
    p.set(loop=None)
    p._cb(out, 1000, None, None)
    assert p.pos > 1500                                    # released: carries on through the track


def test_loop_render_has_no_fades():
    from razormatic import sampler as smp
    x = np.full((44100, 2), 0.5, np.float32)
    looped = smp.render(x, {"loop": True, "attack": 0.1, "release": 0.1})
    assert looped[0, 0] == 0.5 and looped[-1, 0] == 0.5 and len(looped) == len(x)   # seam untouched
    plain = smp.render(x, {})
    assert plain[0, 0] == 0.0                                                      # one-shots still get fades


def test_player_audition_plays_only_one_lane():
    import threading
    from razormatic.player import _click
    p = Player.__new__(Player)
    p.lock = threading.Lock(); p.sr = 44100; p.state = {}; p.click = False; p.playing = True
    p.eqz = {}; p.loop = None; p.audition = None; p.grid = (120.0, 0.0); p.pos = 0
    p._hi, p._lo = _click(44100, 1600), _click(44100, 1000)
    p.lanes = {"a": np.full((44100, 2), 0.1, np.float32), "b": np.full((44100, 2), 0.2, np.float32)}
    p.length = 44100
    out = np.zeros((512, 2), np.float32)
    p.set(audition="b")
    p._cb(out, 512, None, None)
    assert np.allclose(out[:, 0], 0.2)                    # only the looped lane
    p.set(audition=None)
    p._cb(out, 512, None, None)
    assert np.allclose(out[:, 0], 0.3)                    # back to the full mix
    p.set_lane_audio("c", np.full((88200, 2), 0.05, np.float32))
    assert p.length == 88200 and "c" in p.lanes           # samples lane swapped in live


def test_loop_survives_shorten_and_move():
    import threading
    from razormatic.player import _click
    p = Player.__new__(Player)
    p.lock = threading.Lock(); p.sr = 1000; p.state = {}; p.click = False; p.playing = True
    p.eqz = {}; p.loop = None; p.audition = None; p.grid = (120.0, 0.0)
    p._hi, p._lo = _click(1000, 1600), _click(1000, 1000)
    p.lanes = {"a": np.stack([np.arange(9000, dtype=np.float32) / 10000] * 2, axis=1)}; p.length = 9000
    p.pos = 1000
    p.set(loop=[1.0, 5.0])
    p._cb(np.zeros((2500, 2), np.float32), 2500, None, None)   # playhead now at 3.5 s
    p.set(loop=[1.0, 2.0])                                     # shorten past the playhead
    assert 1000 <= p.pos < 2000                                # folded back in, still looping
    out = np.zeros((2500, 2), np.float32)
    p._cb(out, 2500, None, None)
    v = np.round(out[:, 0] * 10000)
    assert v.max() < 2000 and v.min() >= 1000
    before = (p.pos - 1000) % 1000
    p.set(loop=[3.0, 4.0])                                     # move it: same place in the loop
    assert p.pos == 3000 + before


def test_step_lane_timing_swing_choke_and_edits():
    from razormatic import steps
    sr, bpm, bar1 = 44100, 120.0, 0.25
    six = 60 / bpm / 4                      # 0.125 s
    hit = np.ones((int(0.3 * sr), 2), dtype=np.float32)   # longer than a 16th, so choke matters
    lane = steps.new_lane("a", "Steps 1", 8)
    lane = steps.clean_lane(lane, {"start": 1, "end": 3, "swing": 0.5,
                                    "rows": [{"sid": "k", "steps": [1, 0.5] + [0] * 14}]}, 8)
    assert lane["end"] == 3 and len(lane["rows"][0]["steps"]) == 16
    t = steps.hit_times(lane, bpm, bar1, 10.0)[0]
    # bar 2 and bar 3: on the beat, then the 2nd 16th pushed half a 16th late
    assert [round(x, 4) for x, _ in t] == [bar1 + 2.0, bar1 + 2.0 + 1.5 * six, bar1 + 4.0, bar1 + 4.0 + 1.5 * six]
    buf = steps.render_lane(lane, {"k": hit}, bpm, bar1, 10.0, sr)
    a = int(round((bar1 + 2.0) * sr))
    b = int(round((bar1 + 2.0 + 1.5 * six) * sr))
    assert buf[:a].max() == 0                       # nothing before the lane starts
    assert abs(buf[a + 10, 0] - 1.0) < 1e-6         # full velocity
    assert buf[b - 1, 0] < 0.05                     # first hit choked (faded out) as the next lands
    assert abs(buf[b + 10, 0] - 0.5) < 1e-6         # second hit at half velocity, not summed
    # growing the pattern to 2 bars repeats it, and bad values are clamped
    l2 = steps.clean_lane(lane, {"bars": 2, "swing": 9, "end": 99}, 8)
    assert l2["rows"][0]["steps"][16:18] == [1.0, 0.5] and l2["swing"] == 0.75 and l2["end"] == 8
    # no choke: the hits overlap and add up
    l3 = steps.clean_lane(lane, {"rows": [dict(lane["rows"][0], choke=False)]}, 8)
    assert abs(steps.render_lane(l3, {"k": hit}, bpm, bar1, 10.0, sr)[b + 10, 0] - 1.5) < 1e-6


def test_arrange_delete_paste_repeat_and_render():
    from razormatic import arrange
    sr = 1000
    src = np.arange(10 * sr, dtype=np.float32)[:, None].repeat(2, 1)   # sample value = its own index
    segs = [[0.0, 10.0]]
    segs = arrange.delete(segs, 2, 4)                  # cut out 2..4 s
    assert segs == [[0.0, 2.0], [4.0, 6.0]] and arrange.total(segs) == 8
    segs = arrange.insert(segs, 8, arrange.cut(segs, 0, 1))   # paste the first second at the end
    assert segs == [[0.0, 2.0], [4.0, 6.0], [0.0, 1.0]]
    out = arrange.render(src, segs, sr)
    assert len(out) == 9 * sr
    assert out[2 * sr + 10, 0] == 4 * sr + 10          # after the cut it carries on from 4 s
    assert out[8 * sr + 10, 0] == 10                    # the pasted second
    assert out[2 * sr, 0] < 4 * sr                      # the join is faded, not a hard click
    assert arrange.render(src, [[0.0, 10.0]], sr) is src   # untouched song: no copy
    # clips and step lanes follow the edits
    clips = [{"id": "a", "at": 1.0}, {"id": "b", "at": 3.0}, {"id": "c", "at": 6.0}]
    assert [c["at"] for c in arrange.clips_delete(clips, 2, 4)] == [1.0, 4.0]
    ins = arrange.clips_insert(clips, 2, 2, [{"id": "a", "at": 0.5}], lambda: "new")
    assert sorted(c["at"] for c in ins) == [1.0, 2.5, 5.0, 8.0]
    lanes = [{"start": 0, "end": 8}, {"start": 4, "end": 6}, {"start": 9, "end": 10}]
    assert [(l["start"], l["end"]) for l in arrange.steps_delete(lanes, 4, 6)] == [(0, 6), (7, 8)]
    assert [(l["start"], l["end"]) for l in arrange.steps_insert(lanes, 4, 2)] == [(0, 10), (6, 8), (11, 12)]


def test_project_edit_ops_and_undo(tmp_path):
    from razormatic.project import EditMixin
    from razormatic import audio as A

    class Fake(EditMixin):
        def __init__(self):
            self.meta = {"out": {"bpm": 120.0, "bar1": 0.0, "duration": 16.0}, "clips": [{"id": "x", "at": 9.0, "sid": "s"}],
                         "steps": [{"id": "l", "start": 0, "end": 8, "bars": 1, "rows": []}]}
        def clips(self): return self.meta.setdefault("clips", [])
        def step_lanes(self): return self.meta.setdefault("steps", [])
        def save(self): pass
    p = Fake()
    st = p.edit("repeat", 0.02, 1.98, times=2)          # bar 1 (snapped to beats) twice more
    assert st["out"]["duration"] == 20.0 and p.segs() == [[0.0, 2.0], [0.0, 2.0], [0.0, 16.0]]
    assert p.clips()[0]["at"] == 13.0 and (p.step_lanes()[0]["start"], p.step_lanes()[0]["end"]) == (0, 10)
    p.edit("cut", 4.0, 6.0)                              # cut bar 3
    assert p.meta["out"]["duration"] == 18.0 and p.clips()[0]["at"] == 11.0
    p.edit("paste", at=0.01)                             # paste it at the very start
    assert p.segs()[0] == [0.0, 2.0] and p.meta["out"]["duration"] == 20.0
    for _ in range(3):
        p.edit("undo")
    assert p.meta["out"]["duration"] == 16.0 and p.clips()[0]["at"] == 9.0 and p.step_lanes()[0]["end"] == 8
    p.edit("redo")
    assert p.meta["out"]["duration"] == 20.0
    import pytest
    with pytest.raises(ValueError):
        p.edit("delete", 1.0, 1.1)                       # less than a beat


def test_sampler_preview_plays_through_the_engine():
    pl = Player.__new__(Player)
    pl.__init__()                                    # no audio device here: callback is still testable
    smp_ = np.full((1500, 2), 0.25, dtype=np.float32)
    out = np.zeros((1024, 2), dtype=np.float32)
    pl.preview(smp_, loop=False)
    pl._cb(out, 1024, None, None)                    # song isn't playing, preview still sounds
    assert abs(out[0, 0] - 0.25) < 1e-6 and pl.status()["preview"]["len"] > 0
    pl._cb(out, 1024, None, None)
    assert abs(out[475, 0] - 0.25) < 1e-6 and out[476, 0] == 0 and pl.status()["preview"] is None
    pl.preview(smp_, loop=True)
    for _ in range(5):
        pl._cb(out, 1024, None, None)
    assert np.all(out[:, 0] == 0.25)                 # looping: no gap at the wrap
    pl.preview_stop()
    pl._cb(out, 1024, None, None)
    assert np.all(out == 0)


def test_warp_follows_tempo_not_wobbly_beats():
    from razormatic.warp import warp_map, wobble
    rng = np.random.default_rng(1)
    p = 60 / 122.0
    true = 0.5 + np.arange(160) * p                       # a steady programmed track
    det = true + rng.normal(0, 0.006, len(true))          # detector jitter
    det[37] += 0.03                                       # one beat snapped onto a flam
    bpm_det = 60 / p
    # the old way: every beat is a marker, so the speed jumps around
    s, d, _ = warp_map(det, bpm_det, 122.0, det[0], 90, style="tight")
    assert wobble(s, d) > 5
    # auto sees a steady track and stretches it in one straight line
    info = {}
    s, d, b1 = warp_map(det, bpm_det, 122.0, det[0], 90, style="auto", info=info)
    assert info["style"] == "straight" and wobble(s, d) < 0.01
    m = np.interp(true, s, d)
    err = m - (b1 + np.round((m - b1) / p) * p)
    assert np.ptp(err[5:-5]) < 0.012                      # real beats still on the grid
    # a track that really drifts gets a smooth curve, not a straight line
    drifting = 0.5 + np.cumsum(np.full(160, p) * (1 + 0.02 * np.sin(np.arange(160) / 25)))
    info = {}
    s, d, b1 = warp_map(drifting + rng.normal(0, 0.004, 160), bpm_det, 122.0, drifting[0], 90, info=info)
    assert info["style"] == "smooth" and wobble(s, d) < 6
    m = np.interp(drifting, s, d)
    err = m - (b1 + np.round((m - b1) / p) * p)
    assert np.ptp(err[8:-8]) < 0.02


def test_export_mix_stems_lane_range_normalize(tmp_path, monkeypatch):
    import soundfile as sf
    from razormatic import export as ex
    monkeypatch.setattr(ex, "EXPORTS", tmp_path / "exports")
    sr = 44100

    class Fake:
        meta = {"name": "My Song: v2", "out": {"duration": 4.0, "bpm": 120.0, "bar1": 0.0}}
        def lane_files(self): return {"drums": None, "bass": None}
        def extra_lanes(self): return {"samples": np.full((sr, 2), 0.1, dtype=np.float32)}   # 1 s long, shorter than the song
        def lane_names(self): return ["drums", "bass", "samples"]
        def lane_label(self, n): return n.capitalize()
        def processed_lane(self, n, st, extra=None):
            if n == "samples":
                return extra["samples"] * float(10 ** (st.get("gain_db", 0) / 20))
            return np.full((4 * sr, 2), 0.2 if n == "drums" else 0.0, dtype=np.float32)
        def mixdown(self, lanes, progress=None):
            return self.processed_lane("drums", {}) + np.pad(self.extra_lanes()["samples"], ((0, 3 * sr), (0, 0)))
    p = Fake()
    r = ex.export(p, {"what": "mix"}, {})
    assert len(r["files"]) == 1 and r["files"][0].endswith("My Song v2.wav")
    y, s = sf.read(r["files"][0])
    assert s == sr and len(y) == 4 * sr and abs(y[0, 0] - 0.3) < 1e-4
    # stems: silent lanes skipped, all the same length, numbered, one zip
    r = ex.export(p, {"what": "stems", "format": "wav16", "sr": 48000}, {})
    names = [Path(f).name for f in r["files"]]
    assert names == ["My Song v2 - 01 Drums.wav", "My Song v2 - 03 Samples.wav"] and r["zip"].endswith("stems.zip")
    lens = {sf.info(f).frames for f in r["files"]}
    assert lens == {4 * 48000} and sf.info(r["files"][0]).subtype == "PCM_16"
    # one lane, a range, normalized to -1 dB
    r = ex.export(p, {"what": "lane", "lane": "drums", "range": [1.0, 3.0], "range_label": "3.1-5.1", "normalize": True, "format": "flac"}, {})
    y, _ = sf.read(r["files"][0])
    assert len(y) == 2 * sr and abs(np.max(np.abs(y)) - 10 ** (-1 / 20)) < 1e-3 and r["files"][0].endswith("bars 3.1-5.1.flac")
    import pytest
    with pytest.raises(ValueError):
        ex.export(p, {"what": "lane", "lane": "nope"}, {})


def test_split_deeper_and_join(tmp_path, monkeypatch):
    from razormatic import deepsep, project as proj, audio as A
    monkeypatch.setattr(proj, "PROJECTS", tmp_path)
    sr = A.SR
    (tmp_path / "t" / "stems").mkdir(parents=True)
    p = proj.Project(tmp_path / "t")
    p.meta = {"name": "T", "out": {"stems": ["drums", "bass", "vocals", "other"], "duration": 2.0, "bpm": 120.0, "bar1": 0.0}}
    for s in p.meta["out"]["stems"]:
        A.save(p.dir / "stems" / f"{s}.wav", np.zeros((2 * sr, 2), dtype=np.float32))

    def fake_run(kind, wav, out_dir, progress=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        files = {}
        for part, level in (("kick", 0.3), ("snare", 0.2), ("ride", 0.0)):     # no ride in this song
            f = out_dir / f"{part}.wav"
            A.save(f, np.full((2 * sr, 2), level, dtype=np.float32))
            files[part] = f
        return files
    monkeypatch.setattr(deepsep, "run", fake_run)
    keep = p.split_deeper("drums")
    assert keep == ["drums.kick", "drums.snare"]                       # the empty ride lane is dropped
    assert p.meta["out"]["stems"] == ["drums.kick", "drums.snare", "bass", "vocals", "other"]
    lf = p.lane_files()
    assert lf["drums.kick"] == p.dir / "stems" / "drums" / "kick.wav" and lf["bass"] == p.dir / "stems" / "bass.wav"
    assert p.lane_label("drums.kick") == "Kick"
    import pytest
    with pytest.raises(ValueError):
        p.split_deeper("bass")                                         # no deeper model for bass
    p.join_deeper("drums")
    assert p.meta["out"]["stems"] == ["drums", "bass", "vocals", "other"] and not (p.dir / "stems" / "drums").exists()


def test_sections_find_the_song_structure():
    from razormatic import sections
    from structured import song
    y, bpm, truth = song()
    bar = 240 / bpm
    found = [(s["kind"], round(s["t0"] / bar)) for s in sections.detect(y, 44100, bpm, 0.0)]
    assert found == [("Intro", 0), ("Drop", 8), ("Break", 24), ("Build", 32), ("Drop", 36), ("Outro", 52)]
    # a pop song with a vocal stem gets song names
    from structured import pop_song
    y, bpm, truth, stems = pop_song()
    bar = 240 / bpm
    found = [(s["name"], round(s["t0"] / bar)) for s in sections.detect(y, 44100, bpm, 0.0, stems)]
    assert found == [("Intro", 0), ("Verse 1", 4), ("Pre-chorus 1", 12), ("Chorus 1", 16), ("Verse 2", 24),
                     ("Pre-chorus 2", 32), ("Chorus 2", 36), ("Bridge", 44), ("Chorus 3", 52), ("Outro", 60)]
    # hand edits are tidied: sorted, no gaps, cover the whole track, unknown kinds fixed
    c = sections.clean([{"t0": 10, "t1": 20, "kind": "Drop", "name": "Big drop"}, {"t0": 0, "t1": 9, "kind": "Nope"}], 30)
    assert [(s["t0"], s["t1"], s["kind"]) for s in c] == [(0.0, 9.0, "Verse"), (9.0, 30.0, "Drop")] and c[1]["name"] == "Big drop"


def test_warp_when_the_first_beat_is_at_zero():
    from razormatic.warp import warp_to_grid
    from structured import pop_song
    y, bpm, truth, _ = pop_song()
    beats = np.arange(0, len(y) / 44100 - 0.5, 60 / 112.0)        # first beat exactly at 0:00
    r = warp_to_grid(y, beats * 1.002, 112.0 / 1.002, 112.0, 0.0)
    assert r.engine != "none" and r.style == "straight"
    assert abs(len(r.audio) / 44100 - len(y) / 44100 / 1.002) < 0.05   # stretched onto the grid


def test_copy_a_selection_to_a_lane_under_it(tmp_path):
    from razormatic import project as proj, audio as A
    sr = A.SR
    (tmp_path / "t" / "stems").mkdir(parents=True)
    p = proj.Project(tmp_path / "t")
    p.meta = {"name": "T", "out": {"stems": ["drums", "vocals"], "duration": 4.0, "bpm": 120.0, "bar1": 0.0}}
    voc = np.zeros((4 * sr, 2), dtype=np.float32)
    voc[sr:2 * sr] = 0.5                                              # a phrase from 1 s to 2 s
    A.save(p.path("stems", "vocals.wav"), voc)
    A.save(p.path("stems", "drums.wav"), np.zeros((4 * sr, 2), dtype=np.float32))
    r = p.copy_to_lane("vocals", 1.0, 2.0)
    lane = r["lane"]
    assert p.copy_lanes()[0]["name"] == "Vocals copy" and p.copy_lanes()[0]["parent"] == "vocals"
    assert r["clip"]["at"] == 1.0 and r["clip"]["lane"] == lane          # lands right under the original
    p.update_clip(r["clip"]["id"], at=3.0)                              # move it later
    a = p.extra_lanes()[lane]
    assert a[int(3.5 * sr), 0] > 0.4 and a[int(1.5 * sr), 0] == 0       # the copy plays at 3 s now
    assert "samples" not in p.extra_lanes()                             # the Samples lane stays empty
    r2 = p.copy_to_lane("vocals", 1.0, 1.5)                             # the next copy joins the same lane
    assert r2["lane"] == lane and len(p.copy_lanes()) == 1
    r3 = p.copy_to_lane("vocals", 1.0, 1.5, new_lane=True)              # shift-copy: a second lane
    assert r3["lane"] != lane and p.copy_lanes()[1]["name"] == "Vocals copy 2"
    assert p.lane_label(r3["lane"]) == "Vocals copy 2"
    p.delete_copy_lane(lane[5:])
    assert len(p.copy_lanes()) == 1 and all(c["lane"] != lane for c in p.clips())


def test_grab_and_copy_several_lanes_at_once(tmp_path):
    from razormatic import project as proj, audio as A
    sr = A.SR
    (tmp_path / "t" / "stems").mkdir(parents=True)
    p = proj.Project(tmp_path / "t")
    p.meta = {"name": "T", "out": {"stems": ["drums", "bass"], "duration": 4.0, "bpm": 120.0, "bar1": 0.0}}
    A.save(p.path("stems", "drums.wav"), np.full((4 * sr, 2), 0.25, dtype=np.float32))
    A.save(p.path("stems", "bass.wav"), np.full((4 * sr, 2), 0.125, dtype=np.float32))
    s = p.grab(["drums", "bass"], 1.0, 2.0)                             # the same bars on two lanes: added up
    x = A.load(p.path("samples", f"{s['id']}.wav"))
    assert abs(x[len(x) // 2, 0] - 0.375) < 0.01 and abs(s["duration"] - 1.0) < 0.01
    assert s["lanes"] == ["drums", "bass"] and s["label"].startswith("Drums + Bass")
    assert "lanes" in p.extract(s["id"], 0.1, 0.5) and "lanes" not in p.grab("bass", 1, 2)   # a re-grab keeps both lanes
    r = p.copy_to_lane(["drums", "bass"], 1.0, 2.0)
    assert p.copy_lanes()[0]["parent"] == "drums" and p.copy_lanes()[0]["name"] == "Drums + Bass copy"
    assert r["clip"]["at"] == 1.0


def test_warp_preview_and_plan(tmp_path):
    from razormatic.warp import warp_map, warp_segment
    from structured import pop_song
    y, bpm, truth, _ = pop_song()
    sr = 44100
    beats = np.arange(0, (len(y) / sr - 1) / 1.01, 60 / bpm) * 1.01   # the track runs 1% slow
    src, dst, b1 = warp_map(beats, bpm / 1.01, bpm, 0.0, len(y) / sr, "straight")
    bar = 240 / bpm
    s0, s1 = float(np.interp(4 * bar, dst, src)), float(np.interp(12 * bar, dst, src))
    seg = warp_segment(y, src, dst, s0, s1, sr)
    assert abs(len(seg) / sr - 8 * bar) < 0.01                     # 8 bars on the grid exactly


def test_import_loops_and_one_shots(tmp_path):
    from razormatic import project as proj, sampler as smp, audio as A
    sr = A.SR
    tk = np.arange(int(0.25 * sr)) / sr
    kick = (np.sin(2 * np.pi * (50 + 120 * np.exp(-tk * 30)) * tk) * np.exp(-tk * 9)).astype(np.float32)
    beat = 60 / 98.0
    loop = np.zeros(int(round(8 * beat * sr)), np.float32)              # 8 beats at 98 BPM
    for k in range(8):
        loop[int(k * beat * sr):int(k * beat * sr) + len(kick)] += kick[:len(loop) - int(k * beat * sr)]
    one = np.zeros(int(1.5 * sr), np.float32); one[:len(kick)] = kick     # one kick with a tail
    st = lambda x: np.stack([x, x], 1)
    (tmp_path / "t" / "samples").mkdir(parents=True)
    p = proj.Project(tmp_path / "t")
    p.meta = {"name": "T", "out": {"bpm": 122.5, "bar1": 0.0, "duration": 10.0, "key": "8A"}}
    A.save(tmp_path / "Funk Loop.wav", st(loop)); A.save(tmp_path / "Kick 01.wav", st(one))
    lp = p.import_sample(tmp_path / "Funk Loop.wav")
    assert lp["loop"]["beats"] == 8 and abs(lp["loop"]["bpm"] - 98) < 0.5 and lp["lane"] == "import"
    assert abs(lp["params"]["stretch"] - 98 / 122.5) < 1e-3 and lp["params"]["loop"]
    out = smp.render(p.sample_raw(lp["id"]), lp["params"])
    assert abs(len(out) / sr - 8 * 60 / 122.5) < 0.02                    # fitted: 8 beats at the song tempo
    ks = p.import_sample(tmp_path / "Kick 01.wav")
    assert ks["loop"] is None and ks["params"] == {} and ks["label"].startswith("Imported one-shot")
    assert smp.loop_info(st(loop[:int(8 * beat * sr)]), "Break 98bpm")["bpm"] == 98.0


def test_clip_batch(tmp_path):
    from razormatic import project as proj, audio as A
    (tmp_path / "t" / "samples").mkdir(parents=True)
    p = proj.Project(tmp_path / "t")
    p.meta = {"name": "T", "out": {"bpm": 120.0, "bar1": 0.0, "duration": 10.0}}
    A.save(tmp_path / "hit.wav", np.full((4410, 2), 0.2, dtype=np.float32))
    sid = p.import_sample(tmp_path / "hit.wav")["id"]
    ids = [p.add_clip(sid, t)["id"] for t in (0.0, 0.5, 1.0)]
    made = p.clip_batch(delete=ids[:2], move=[{"id": ids[2], "at": 2.0}], add=[{"sid": sid, "at": 3.0}, {"sid": sid, "at": 3.5}])
    assert sorted(c["at"] for c in p.clips()) == [2.0, 3.0, 3.5] and len(made) == 2


def test_dj_intro_and_outro_from_stems(tmp_path):
    from razormatic import project as proj, audio as A, arrange
    sr = A.SR
    (tmp_path / "t" / "stems").mkdir(parents=True)
    p = proj.Project(tmp_path / "t")
    bpm, bar1 = 120.0, 0.25
    bar = 2.0
    dur = bar1 + 12 * bar
    p.meta = {"name": "T", "clips": [{"id": "c", "sid": "s", "at": bar1 + 4 * bar, "repeats": 1, "gain_db": 0, "lane": "samples"}],
              "out": {"stems": ["drums", "bass", "vocals"], "duration": dur, "bpm": bpm, "bar1": bar1,
                      "sections": [{"t0": 0.0, "t1": bar1 + 4 * bar, "kind": "Intro", "name": "Intro"},
                                   {"t0": bar1 + 4 * bar, "t1": bar1 + 10 * bar, "kind": "Chorus", "name": "Chorus"},
                                   {"t0": bar1 + 10 * bar, "t1": dur, "kind": "Outro", "name": "Outro"}]}}
    n = int(round(dur * sr))
    for name, lvl in (("drums", 0.3), ("bass", 0.2), ("vocals", 0.1)):
        A.save(p.path("stems", f"{name}.wav"), np.full((n, 2), lvl, dtype=np.float32))
    st = p.edit("intro", times=8, parts="drums")
    assert abs(st["out"]["duration"] - (dur + 8 * bar)) < 1e-3
    d, v = p.lane_array("drums"), p.lane_array("vocals")
    mid = int((bar1 + 3 * bar) * sr)                                    # inside the new intro
    assert d[mid, 0] > 0.29 and v[mid, 0] == 0                           # drums only
    assert v[int((bar1 + 9 * bar) * sr), 0] > 0.09                       # the song carries on after it
    assert p.clips()[0]["at"] == bar1 + 12 * bar                         # clips move with the song
    p.edit("outro", times=4, parts="drums+bass")                         # after the last groove (the chorus)
    b = p.lane_array("bass"); v = p.lane_array("vocals")
    out_at = bar1 + 8 * bar + 10 * bar                                   # chorus end, shifted by the intro
    assert b[int((out_at + 1) * sr), 0] > 0.19 and v[int((out_at + 1) * sr), 0] == 0
    p.edit("undo"); p.edit("undo")
    assert p.meta["out"]["duration"] == dur and not any(arrange.only(x) for x in p.segs())
    import pytest
    with pytest.raises(ValueError):
        p.meta["out"]["stems"] = []
        p.edit("intro", times=8, parts="drums")


def test_finish_loudness_and_limiter():
    from razormatic import finish
    sr = 48000
    t = np.arange(sr * 5) / sr
    x = (np.sin(2 * np.pi * 997 * t) * 10 ** (-23 / 20) * np.sqrt(2))[:, None].repeat(2, 1).astype(np.float32)
    # BS.1770: a ~1 kHz sine at -23 dB RMS in both channels reads -23 + 3 = -20 LUFS
    assert abs(finish.loudness(x, sr) - (-20.0)) < 0.2
    # a quiet old record with a few big peaks
    rng = np.random.default_rng(0)
    y = (rng.standard_normal((sr * 6, 2)) * 0.03).astype(np.float32)
    y[sr::sr // 2] = 0.95
    out, st = finish.finish(y, sr, target=-9.0)
    assert np.max(np.abs(out)) <= 10 ** (-1 / 20) + 1e-6           # nothing over the -1 dB ceiling
    assert abs(st["lufs_after"] - (-9.0)) < 0.5 and st["gain_db"] > 6  # much louder, on target


def test_export_finish_and_names(tmp_path, monkeypatch):
    import soundfile as sf
    from razormatic import export as ex
    monkeypatch.setattr(ex, "EXPORTS", tmp_path / "exports")
    sr = 44100
    rng = np.random.default_rng(1)

    class Fake:
        meta = {"name": "Cheryl Lynn - Got To Be Real", "out": {"duration": 6.0, "bpm": 116.0, "bar1": 0.0, "key": "10A"}}
        def mixdown(self, lanes, progress=None):
            return (rng.standard_normal((6 * sr, 2)) * 0.03).astype(np.float32)
    r = ex.export(Fake(), {"what": "mix", "finish": "modern", "suffix": "Edit", "bpm_key": True}, {})
    assert r["files"][0].endswith("Cheryl Lynn - Got To Be Real (Edit) 116 10A.wav")
    assert abs(r["finish"]["lufs_after"] + 9) < 0.5 and r["peak_db"] <= -0.99
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    r = ex.export(Fake(), {"what": "mix", "folder": str(tmp_path / "rb")}, {})
    assert Path(r["files"][0]).parent == tmp_path / "rb"


def _hits():
    sr = 44100
    rng = np.random.default_rng(5)
    t = lambda d: np.arange(int(d * sr)) / sr
    st = lambda x: np.stack([x, x], 1).astype(np.float32)
    tk = t(0.35)
    kick = np.sin(2 * np.pi * (50 + 100 * np.exp(-tk * 30)) * tk) * np.exp(-tk * 10)
    snare = rng.standard_normal(len(t(0.25))) * np.exp(-t(0.25) * 18)
    from scipy.signal import butter, sosfilt
    snare = sosfilt(butter(2, [1200, 4500], "band", fs=sr, output="sos"), snare) * 3
    hp = butter(4, 7000, "high", fs=sr, output="sos")
    ch = sosfilt(hp, rng.standard_normal(len(t(0.08)))) * np.exp(-t(0.08) * 60)
    oh = sosfilt(hp, rng.standard_normal(len(t(0.6)))) * np.exp(-t(0.6) * 5)
    bass = np.sin(2 * np.pi * 55 * t(0.9)) * np.exp(-t(0.9) * 1.5)
    chord = sum(np.sin(2 * np.pi * f * t(1.0)) for f in (261.6, 329.6, 392.0)) * 0.2 * np.exp(-t(1.0))
    return {k: st(v / np.abs(v).max() * 0.8) for k, v in
            dict(kick=kick, snare=snare, ch=ch, oh=oh, bass=bass, chord=chord).items()}


def test_pad_roles_and_djs_layout():
    from razormatic import pads
    h = _hits()
    role = lambda s, x: pads.classify(s, x, 44100, 0.5)[0]
    assert role({"name": "hit"}, h["kick"]) == "kick"
    assert role({"name": "hit"}, h["snare"]) == "snare"
    assert role({"name": "hit"}, h["ch"]) == "hat_closed"
    assert role({"name": "hit"}, h["oh"]) == "hat_open"
    assert role({"name": "hit"}, h["bass"]) == "bass"
    assert role({"name": "hit"}, h["chord"]) in ("chord", "melodic")
    assert role({"name": "OH 01"}, h["ch"]) == "hat_open"                          # the name wins
    assert role({"name": "x", "lane": "drums.kick"}, h["snare"]) == "kick"           # then the lane it came from
    assert role({"name": "groove", "params": {"loop": True}}, np.zeros((88200, 2), np.float32)) == "loop"
    cands = [{"key": k, "role": r} for k, r in [("a", "loop"), ("b", "hat_closed"), ("c", "kick"), ("d", "snare"),
                                                 ("e", "bass"), ("f", "hat_open"), ("g", "kick"), ("h", "vocal")]]
    laid = pads.layout(cands)
    got = {i + 1: (p or {}).get("key") for i, p in enumerate(laid)}
    assert got[1] == "c" and got[2] == "d" and got[3] == "b" and got[4] == "g" and got[6] == "f"
    assert got[9] == "e" and got[13] == "a" and got[14] == "h"
    assert pads.settings(5, "hat_open")["choke"] == 1 and pads.settings(13, "loop")["mode"] == "Loop"
    assert pads.settings(8, "bass") == {"mode": "Gate", "quantize": True, "master_tempo": False, "choke": None}


def test_harvest_hits_loops_and_vocals():
    """Harvest finds the drum hits by kind, one loop per section kind on a downbeat, and vocal phrases."""
    from razormatic import harvest
    from razormatic.pads import SLOTS  # noqa: F401  (pads module loads)
    sr, bpm, bar1 = 44100, 120.0, 0.0
    beat = 60 / bpm
    n = int(16 * 4 * beat * sr)
    t = np.arange(int(0.25 * sr)) / sr
    kick = (np.sin(2 * np.pi * 55 * t * (1 + 2 * np.exp(-t * 30))) * np.exp(-t * 14)).astype(np.float32)
    rng = np.random.default_rng(0)
    hat = (rng.standard_normal(int(0.05 * sr)) * np.exp(-np.arange(int(0.05 * sr)) / sr * 90) * 0.4).astype(np.float32)
    drums = np.zeros(n, np.float32)
    for b in range(64):
        i = int(b * beat * sr)
        drums[i:i + len(kick)] += kick
        j = int((b + 0.5) * beat * sr)
        drums[j:j + len(hat)] += hat[: max(0, n - j)]
    drums = np.stack([drums, drums], 1)
    hits = harvest.find_hits({"drums": drums}, None, bpm, bar1)
    roles = {h["role"] for h in hits}
    assert "kick" in roles
    assert any(r.startswith("hat") or r in ("perc", "shaker") for r in roles)
    k = [h for h in hits if h["role"] == "kick"][0]
    assert abs((k["t0"] / beat) - round(k["t0"] / beat)) < 0.05 and k["t1"] - k["t0"] <= beat + 1e-6
    blocks = [{"a": 0.0, "b": 16 * beat, "name": "Intro", "kind": "intro"},
              {"a": 16 * beat, "b": 64 * beat, "name": "Verse", "kind": "verse"}]
    loops = harvest.find_loops(blocks, {"drums": drums, "mix": None}, bpm, bar1)
    assert {l["label"].split(" · ")[1] for l in loops} == {"Intro", "Verse"}
    for l in loops:
        assert abs(l["t0"] / (4 * beat) - round(l["t0"] / (4 * beat))) < 1e-6        # on a downbeat
    # singing: three phrases with gaps, one long run that has to be cut at a breath
    v = np.zeros(int(30 * sr), np.float32)
    for a, b in [(1, 3), (4, 5.5), (8, 20)]:
        tt = np.arange(int((b - a) * sr)) / sr
        env = np.ones_like(tt)
        if b - a > 8:
            env *= 1 - 0.97 * np.exp(-((tt - 6) ** 2) / 0.02)             # a breath at 6 s in
        v[int(a * sr):int(b * sr)] = 0.3 * np.sin(2 * np.pi * 220 * tt) * env
    voc = harvest.find_vocals(np.stack([v, v], 1), "vocals", bpm, bar1)
    assert len(voc) >= 4 and all(x["t1"] - x["t0"] <= 8.5 for x in voc)
    assert any(abs(x["t0"] - 1) < 0.1 for x in voc)


def test_instrument_split_lanes_add_up(tmp_path, monkeypatch):
    """The DeFormer split (a tiny random model here): lanes named ours, empty ones dropped, the rest as other."""
    import pytest
    deformer = pytest.importorskip("deformer")
    import soundfile as sf
    import torch
    from razormatic import instsep
    monkeypatch.setattr(instsep, "MODELS", tmp_path)
    torch.manual_seed(0)
    deformer.export_checkpoint(deformer.DeFormer(deformer.DeFormerConfig(dims=[4, 16, 32, 64], slot_width=32, n_demix_layers=1)),
                               tmp_path / instsep.SIZES[instsep.size()])
    sr = 44100
    t = np.arange(sr * 5) / sr
    x = np.stack([0.3 * np.sin(2 * np.pi * 220 * t)] * 2, 1).astype(np.float32)
    sf.write(tmp_path / "in.wav", x, sr)
    files = instsep.run(tmp_path / "in.wav", tmp_path / "out", drop=("drums",))
    assert "drums" not in files and set(files) <= set(instsep.LANES.values()) | {"other"}
    # everything that was kept, plus what was dropped, is the input: here, kept + drums
    total = sum(sf.read(str(f))[0] for f in files.values())
    assert total.shape == x.shape


def test_library_add_retag_remove(tmp_path, monkeypatch):
    """Add to library: only what's asked, hard-linked into Stem/BPM range/Tag, re-tag moves it, remove unlinks."""
    import os
    from razormatic import labeler, library, sorter
    monkeypatch.setattr(library, "DB", tmp_path / "library.db")
    monkeypatch.setattr(sorter, "ROOT", tmp_path / "library")
    monkeypatch.setattr(labeler, "available", lambda: True)
    monkeypatch.setattr(labeler, "label", lambda paths, progress=None: [{"tags": ["drum break", "funky"], "scores": {"drum break": 0.6}} for _ in paths])
    src = tmp_path / "proj" / "stems" / "drums.wav"
    src.parent.mkdir(parents=True)
    import soundfile as sf
    sf.write(src, np.zeros((4410, 2), np.float32), 44100)
    item = {"id": library.item_id("p1", "stem", "drums"), "kind": "stem", "project": "p1",
            "song": "Cerrone - You Are The One (Official Music Video)", "ref": "drums", "name": "Drums",
            "stem_type": sorter.stem_type("drums"), "lane": "drums", "bpm": 124.6, "key": "8A", "camelot": "8A",
            "seconds": 0.1, "smart_tags": ["drum break", "funky"], "tags": ["drum break", "funky"], "scores": {},
            "file_path": str(src), "lib_path": None}
    item["lib_path"] = sorter.route(item)
    library.put(item)
    p = Path(item["lib_path"])
    assert p.relative_to(sorter.ROOT).parts[:3] == ("Drums", "120-129", "drum break")
    assert p.name == "cerrone-you-are-the-one_drums_125bpm_8A.wav"
    assert os.stat(p).st_ino == os.stat(src).st_ino                       # a hard link, no copy
    assert [x["id"] for x in library.search("funky")] == [item["id"]]
    assert library.search("horn") == []
    item["tags"] = ["percussion loop"]
    item["lib_path"] = sorter.route(item)
    library.put(item)
    assert not p.exists() and Path(item["lib_path"]).parent.name == "percussion loop"
    assert sorter.stem_type("other.horns") == "Horns" and sorter.stem_type("drums.kick") == "Drums"
    sorter.unlink(item["lib_path"])
    library.remove(item["id"])
    assert src.exists() and not (sorter.ROOT / "Drums").exists()           # the project's file stays, empty folders go
    # the vocabulary file: groups and comma lists
    monkeypatch.setattr(labeler, "VOCAB", tmp_path / "tags.txt")
    v = labeler.vocabulary()
    assert "kick" in v["sound"] and "funky" in v["feel"]
    assert labeler.pick({"sound": {"kick": 0.5, "snare": 0.4, "clap": 0.1}, "feel": {"dark": 0.1, "funky": 0.12}})["tags"] == ["kick", "snare"]


def test_labeler_keeps_sound_tags_to_the_stem():
    from razormatic import labeler
    tags = ["kick", "hi-hat", "toms", "marimba", "bassline", "lead vocal", "vibraphone", "horn stab"]
    assert labeler.fits(tags, "Drums") == ["kick", "hi-hat", "toms"]
    assert labeler.fits(tags, "Bass") == ["bassline"]
    assert labeler.fits(tags, "Vocals") == ["lead vocal"]
    assert labeler.fits(tags, "Horns") == ["marimba", "vibraphone", "horn stab"]
    assert labeler.fits(tags, "Full mix") == tags
    assert labeler.fits(["kick"], "Bass") == ["kick"]          # nothing fits: don't leave CLAP with nothing


def test_imported_samples_file_by_their_own_sound():
    """An imported file has no stem: its folder comes from its tags, falling back to Imported."""
    from razormatic import sorter
    assert sorter.folder_from_tags(["kick", "funky"]) == "Drums"
    assert sorter.folder_from_tags(["slap bass"]) == "Bass"
    assert sorter.folder_from_tags(["horn stab", "funky"]) == "Horns"
    assert sorter.folder_from_tags(["electric piano"]) == "Keys"
    assert sorter.folder_from_tags(["vocal chop"]) == "Vocals"
    assert sorter.folder_from_tags(["funky"]) == "Imported"
    assert sorter.bpm_range(None) == "No BPM"


def test_import_folder_to_library(tmp_path, monkeypatch):
    """A pack folder: one-shots and loops analyzed, named hints narrow the tags, duplicates and repeats skipped."""
    import os
    import shutil
    import soundfile as sf
    from razormatic import labeler, libimport, library, sorter
    monkeypatch.setattr(library, "DB", tmp_path / "library.db")
    monkeypatch.setattr(sorter, "ROOT", tmp_path / "library")
    monkeypatch.setattr(labeler, "available", lambda: True)
    asked = []

    def fake_label(paths, progress=None, stems=None):
        asked.extend(stems or [])
        return [{"tags": ["kick"] if "Kick" in str(p) else ["bassline", "funky"], "scores": {}} for p in paths]
    monkeypatch.setattr(labeler, "label", fake_label)
    sr = 44100
    pack = tmp_path / "Disco Pack" / "Drums"
    pack.mkdir(parents=True)
    t = np.arange(int(0.4 * sr)) / sr
    kick = (np.sin(2 * np.pi * 50 * t) * np.exp(-t * 9)).astype(np.float32)
    sf.write(pack / "DP_Kick_01.wav", kick, sr)
    shutil.copy(pack / "DP_Kick_01.wav", pack / "kick copy.wav")
    tt = np.arange(int(8 * 60 / 118 * sr)) / sr
    sf.write(tmp_path / "Disco Pack" / "Funk_Bass_118bpm.wav", (0.3 * np.sin(2 * np.pi * 55 * tt)).astype(np.float32), sr)
    (tmp_path / "Disco Pack" / "broken.wav").write_bytes(b"RIFF0000WAVEjunk")
    r = libimport.import_folder(tmp_path / "Disco Pack")
    assert r["found"] == 4 and r["added"] == 2 and r["skipped"] == 1 and len(r["failed"]) == 1
    by = {it["name"]: it for it in r["items"]}
    kick_item, bass = by["DP_Kick_01"], by["Funk_Bass_118bpm"]
    assert kick_item["bpm"] is None and Path(kick_item["lib_path"]).relative_to(sorter.ROOT).parts[:3] == ("Drums", "No BPM", "kick")
    assert abs(bass["bpm"] - 118) < 0.5 and bass["stem_type"] == "Bass"
    assert Path(bass["lib_path"]).name == "disco-pack_funk-bass_118bpm.wav" or Path(bass["lib_path"]).name.startswith("disco-pack_funk-bass_118bpm")
    assert os.stat(kick_item["lib_path"]).st_ino == os.stat(kick_item["file_path"]).st_ino
    assert "Drums" in asked                       # the name "Kick" kept CLAP to drum words
    assert libimport.import_folder(tmp_path / "Disco Pack")["added"] == 0          # second time: nothing new
    it = libimport.set_tags(kick_item["id"], ["snare"])
    assert Path(it["lib_path"]).parent.name == "snare"
    libimport.remove(it["id"])
    assert (pack / "DP_Kick_01.wav").exists() and library.get(it["id"]) is None


def test_deformer_download_falls_back_and_checks_sha(tmp_path, monkeypatch):
    """Meta's repo gated -> the copy; a file that doesn't match Meta's SHA-256 is thrown away."""
    import hashlib
    import pytest
    huggingface_hub = pytest.importorskip("huggingface_hub")
    from razormatic import instsep
    monkeypatch.setattr(instsep, "MODELS", tmp_path)
    name = instsep.SIZES[instsep.size()]
    good = b"meta's weights"
    monkeypatch.setitem(instsep.SHA256, name, hashlib.sha256(good).hexdigest())
    served = {"facebook/DeFormer": None, "TechnoBaptist/DeFormer": good}
    asked = []

    def fake_download(repo, filename, local_dir):
        asked.append(repo)
        if served[repo] is None:
            raise RuntimeError("403 Client Error: gated repo, awaiting a review")
        p = Path(local_dir) / filename
        p.write_bytes(served[repo])
        return str(p)
    monkeypatch.setattr(huggingface_hub, "hf_hub_download", fake_download)
    assert instsep.checkpoint().read_bytes() == good and asked == ["facebook/DeFormer", "TechnoBaptist/DeFormer"]
    (tmp_path / name).unlink()
    served["TechnoBaptist/DeFormer"] = b"something else"
    with pytest.raises(RuntimeError):
        instsep.checkpoint()
    assert not (tmp_path / name).exists()          # the mismatched file isn't left behind


def test_deformer_lean_inference_is_exact():
    """Slicing the layers and decoding one instrument at a time gives exactly Meta's output."""
    import pytest
    deformer = pytest.importorskip("deformer")
    import torch
    from razormatic import instsep
    torch.manual_seed(0)
    m = deformer.DeFormer(deformer.DeFormerConfig(dims=[4, 16, 32, 64], slot_width=32, n_demix_layers=2)).eval()
    with torch.no_grad():
        for p in m.parameters():
            p.add_(torch.randn_like(p) * 0.02)       # the zero-initialised layers get real weights
    x = torch.randn(2, 2, m.cfg.segment_samples) * 0.1
    with torch.inference_mode():
        ref = m(x)
    old = instsep.ROW_BUDGET
    instsep.ROW_BUDGET = 1 << 16                      # tiny slices: every sliced path runs
    try:
        instsep._bounded_layers(torch)
        with torch.inference_mode():
            out = m(x)
    finally:
        instsep.ROW_BUDGET = old
    assert out.shape == ref.shape and torch.equal(out, ref)


def test_instrument_split_on_the_cloud(tmp_path, monkeypatch):
    """Setting 'cloud': the audio goes up as FLAC, progress comes back, the stems become lanes
    exactly like a local split (silent ones dropped, the rest as other)."""
    import io
    import pytest
    pytest.importorskip("modal")
    import soundfile as sf
    from razormatic import cloudsep, instsep, settings
    monkeypatch.setattr(settings, "PATH", tmp_path / "settings.json")
    settings.update(instruments_on="cloud")
    assert {k: v for k, v in instsep.SHA256.items() if k in cloudsep.WEIGHTS} == cloudsep.WEIGHTS
    sr = 44100
    t = np.arange(sr * 2) / sr
    horn = 0.3 * np.sin(2 * np.pi * 440 * t)
    bass = 0.3 * np.sin(2 * np.pi * 55 * t)
    mix = np.stack([horn + bass] * 2, 1).astype(np.float32)
    sf.write(tmp_path / "in.wav", mix, sr)
    sent = {}

    class FakeGPU:
        def remote_gen(self, flac, size):
            x, s = sf.read(io.BytesIO(flac), dtype="float32", always_2d=True)
            sent.update(n=len(x), sr=s, size=size)
            for i in (1, 2, 3):
                yield ("progress", i, 3)
            out = {}
            for slot, y in {"wind": horn, "bass": bass, "strings": 0 * t}.items():
                b = io.BytesIO()
                sf.write(b, np.stack([y] * 2, 1).astype(np.float32), s, format="FLAC", subtype="PCM_24")
                out[slot] = b.getvalue()
            yield ("result", out, s)
    monkeypatch.setattr(cloudsep, "available", lambda: (True, ""))
    monkeypatch.setattr(cloudsep, "_function", lambda progress: FakeGPU())
    seen = []
    files = instsep.run(tmp_path / "in.wav", tmp_path / "out", lambda p, m: seen.append(m))
    assert sent == {"n": len(mix), "sr": sr, "size": instsep.size()}
    assert set(files) == {"horns", "bass"}                       # silent strings dropped, nothing left over
    assert any("3 of 3" in m for m in seen)
    y, _ = sf.read(files["horns"])
    assert np.max(np.abs(y[:, 0] - horn)) < 1e-4                 # 24-bit round trip
    settings.update(instruments_on="mac")
    assert settings.get("instruments_on") == "mac"


def test_cloud_gpu_code_runs_and_reports_errors(tmp_path):
    """The code that runs on the cloud GPU, on a CPU with a tiny model: progress, every slot back
    unclipped, and a failure sent back as its real error (not 'failed')."""
    import io
    import pytest
    deformer = pytest.importorskip("deformer")
    pytest.importorskip("modal")
    import soundfile as sf
    import torch
    from razormatic import cloudsep
    torch.manual_seed(0)
    m = deformer.DeFormer(deformer.DeFormerConfig(dims=[4, 16, 32, 64], slot_width=32, n_demix_layers=1))
    with torch.no_grad():
        for p in m.parameters():
            p.add_(torch.randn_like(p) * 0.02)
    deformer.export_checkpoint(m, tmp_path / "tiny.pt")
    sr = 44100
    t = np.arange(sr * 9) / sr
    x = np.stack([0.3 * np.sin(2 * np.pi * 220 * t)] * 2, 1).astype(np.float32)
    b = io.BytesIO()
    sf.write(b, x, sr, format="FLAC", subtype="PCM_24")
    msgs = list(cloudsep.separate(b.getvalue(), str(tmp_path / "tiny.pt"), "cpu", 2))
    assert [m[0] for m in msgs[:-1]] and all(m[0] == "progress" for m in msgs[:-1])
    kind, stems, osr = msgs[-1]
    assert kind == "result" and osr == sr and len(stems) == 12
    data, gain = stems["drums"]
    assert gain >= 1.0 and len(sf.read(io.BytesIO(data))[0]) == len(x)


    # a failure inside the separation comes back as ("error", traceback)
    orig = deformer.Separator.separate
    deformer.Separator.separate = lambda self, *a, **k: (_ for _ in ()).throw(RuntimeError("CUDA out of memory"))
    try:
        out = list(cloudsep.separate(b.getvalue(), str(tmp_path / "tiny.pt"), "cpu", 2))
    finally:
        deformer.Separator.separate = orig
    assert out[-1][0] == "error" and "CUDA out of memory" in out[-1][1]


def _hits_pattern(sr=44100):
    """8 hits a quarter second apart, alternating loud and quiet, plus a soft ghost note."""
    x = np.zeros(sr * 2, np.float32)
    rng = np.random.default_rng(1)
    for i in range(8):
        a = int(i * 0.25 * sr)
        x[a:a + 3000] += (rng.standard_normal(3000) * np.exp(-np.arange(3000) / 400) * (1.0 if i % 2 == 0 else 0.35)).astype(np.float32)
    g = int(1.125 * sr)
    x[g:g + 1500] += (rng.standard_normal(1500) * np.exp(-np.arange(1500) / 200) * 0.08).astype(np.float32)
    return x, sr


def test_onsets_find_hits_and_keep_the_strongest(monkeypatch):
    from razormatic import sampler as smp
    x, sr = _hits_pattern()
    for with_aubio in (True, False):
        if not with_aubio:
            monkeypatch.setattr(smp, "_aubio", lambda: None)
        elif smp._aubio() is None:
            continue
        hits = smp.onsets(x, sr, percussive=True)
        times = [t for t, _ in hits]
        for i in range(8):                               # every hit found, within 15 ms, never late
            near = [t for t in times if abs(t - i * 0.25) < 0.015]
            assert near, (with_aubio, i, times)
        four = smp.strongest(hits, 4)
        assert four[0] == 0.0 and len(four) == 4
        loud = [round(t / 0.25) for t in four[1:]]
        assert all(k % 2 == 0 for k in loud), (with_aubio, four)    # the loud ones, not every nth
    pts = smp.slice_points(np.stack([x, x], 1), "transient", max_slices=16, sr=sr)
    assert len(pts) >= 8 and pts[0] == 0.0


def test_root_pitch_with_and_without_aubio(monkeypatch):
    from razormatic import sampler as smp
    sr = 44100
    t = np.arange(sr) / sr
    tone = 0.4 * sum(np.sin(2 * np.pi * 220 * k * t) / k for k in (1, 2, 3))     # A3
    for with_aubio in (True, False):
        if not with_aubio:
            monkeypatch.setattr(smp, "_aubio", lambda: None)
        elif smp._aubio() is None:
            continue
        r = smp.detect_pitch(np.stack([tone, tone], 1).astype(np.float32), sr)
        assert r and r["note"] == "A" and abs(r["midi"] - 57) < 0.3, (with_aubio, r)
    noise = np.random.default_rng(0).standard_normal(sr).astype(np.float32) * 0.3
    monkeypatch.undo()
    assert smp._aubio_pitch(noise, sr) is None               # noise: aubio isn't sure, so no root from it


def test_allin1_sections_snap_to_the_grid():
    """all-in-one's segments -> sections starting on bar lines, labels mapped, start/end silence
    folded in, starts less than a bar apart merged, repeats numbered."""
    from razormatic import structure
    bpm, bar1 = 120.0, 0.5            # a bar is 2 s, bars start at 0.5, 2.5, 4.5 ...
    segs = [{"start": 0.0, "end": 0.4, "label": "start"},
            {"start": 0.4, "end": 8.6, "label": "intro"},
            {"start": 8.6, "end": 24.4, "label": "verse"},         # 8.6 -> bar line 8.5
            {"start": 24.4, "end": 25.1, "label": "chorus"},       # under a bar after: not its own section
            {"start": 25.1, "end": 40.4, "label": "chorus"},       # 25.1 -> 24.5
            {"start": 40.4, "end": 56.6, "label": "verse"},
            {"start": 56.6, "end": 60.0, "label": "end"}]
    secs = structure.to_sections(segs, 60.0, bpm, bar1)
    assert [(s["t0"], s["name"]) for s in secs] == [(0.0, "Intro"), (8.5, "Verse 1"), (24.5, "Chorus"), (40.5, "Verse 2")]
    assert secs[-1]["t1"] == 60.0 and all(a["t1"] == b["t0"] for a, b in zip(secs, secs[1:]))
    assert structure.to_sections([{"start": 0, "end": 5, "label": "start"}], 5.0, bpm, bar1)[0]["kind"] == "Verse"


def test_allin1_gets_four_stems_and_falls_back(tmp_path, monkeypatch):
    """Parts and extra lanes are folded into drums / bass / vocals / other; if all-in-one fails
    the song still gets sections (Razormatic's own)."""
    import soundfile as sf
    from razormatic import structure
    sr = 44100
    one = lambda v: np.full((sr, 2), v, np.float32)
    files = {}
    for name, v in {"drums.kick": 0.1, "drums.snare": 0.2, "bass": 0.3, "vocals": 0.05, "horns": 0.01, "strings": 0.02}.items():
        files[name] = tmp_path / f"{name}.wav"
        sf.write(files[name], one(v), sr, subtype="FLOAT")
    mix = tmp_path / "mix.wav"
    sf.write(mix, one(0.68), sr, subtype="FLOAT")
    four = structure.four_stems(files, mix, tmp_path / "four")
    level = {k: round(float(sf.read(str(f))[0][100, 0]), 3) for k, f in four.items()}
    assert level == {"drums": 0.3, "bass": 0.3, "vocals": 0.05, "other": 0.03}

    # all-in-one failing: the real Project.sections falls back to Razormatic's own detection
    from razormatic import project as project_mod
    sf.write(tmp_path / "warped.wav", np.tile(one(0.2), (16, 1)), sr, subtype="FLOAT")

    class Stub:
        meta = {"out": {"stems": ["drums", "bass"], "duration": 16.0, "bpm": 120.0, "bar1": 0.0}}
        def lane_files(self):
            return {"drums": files["drums.kick"], "bass": files["bass"]}
        def path(self, *parts):
            return tmp_path.joinpath(*parts)
        def save(self):
            pass
    monkeypatch.setattr(structure, "available", lambda: True)
    monkeypatch.setattr(structure, "analyze", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no model")))
    stub = Stub()
    secs = project_mod.Project.sections(stub, redo=True)
    assert secs and stub.meta["out"]["sections_by"] == "razormatic" and "no model" in stub.meta["out"]["sections_note"]
