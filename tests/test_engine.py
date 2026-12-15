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
    p.lock = threading.Lock(); p.sr = 44100; p.state = {}; p.click = True; p.playing = True; p.pos = 0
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
