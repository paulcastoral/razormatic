"""Engine checks on a synthetic drifting track. Run: uv run pytest"""
import numpy as np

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
