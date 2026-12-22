"""Harvest's riffs: a made-up band where we know which bars hold the hook."""
import numpy as np
import pytest

from razormatic import pads, riffs

SR, BPM = 44100, 120.0
BAR = 2.0


def tone(midi, secs, amp=0.4, harm=6):
    t = np.arange(int(secs * SR)) / SR
    f = 440 * 2 ** ((midi - 69) / 12)
    y = sum(np.sin(2 * np.pi * f * k * t) / k for k in range(1, harm + 1))
    return (amp * y * np.exp(-t * 3) * np.minimum(1, t / 0.003) * np.minimum(1, (secs - t) / 0.01)).astype(np.float32)


def play(bars, figures, total):
    """figures: {name: [(16th, midi, 16ths long)]} over as many bars as they need; bars: which one starts where."""
    y = np.zeros(int(total * BAR * SR) + SR, np.float32)
    for b, name in bars.items():
        for s, m, ln in figures[name]:
            x = tone(m, ln * BAR / 16)
            i = int((b * BAR + s * BAR / 16) * SR)
            y[i:i + len(x)] += x
    y = y[:int(total * BAR * SR)]
    return np.stack([y, y], 1)


HOOK = [(0, 33, 3), (3, 33, 2), (6, 36, 2), (8, 38, 3), (12, 40, 2), (14, 38, 2),
        (16, 33, 3), (19, 45, 2), (22, 43, 2), (24, 40, 3), (28, 36, 2), (30, 31, 2)]           # 2 bars
FILL = [(0, 41, 1), (1, 43, 1), (2, 46, 1), (3, 47, 1), (5, 50, 1), (7, 41, 1), (9, 46, 2), (11, 42, 1), (13, 48, 3)]
OTHER = [(0, 29, 6), (6, 29, 2), (8, 31, 6), (14, 31, 2)]
NOTE = [(0, 28, 12)]


@pytest.fixture(scope="module")
def bass():
    at = {b: "hook" for b in (4, 6, 8, 10, 16, 18, 20, 22)}
    at.update({b: "other" for b in (12, 13, 14)})
    at.update({15: "fill", 25: "note"})
    return play(at, {"hook": HOOK, "fill": FILL, "other": OTHER, "note": NOTE}, 28)


BLOCKS = [{"a": 0, "b": 8.0, "name": "Intro", "kind": "Intro"}, {"a": 8.0, "b": 24.0, "name": "Verse 1", "kind": "Verse"},
          {"a": 24.0, "b": 32.0, "name": "Bridge", "kind": "Bridge"}, {"a": 32.0, "b": 56.0, "name": "Chorus", "kind": "Chorus"}]


def test_the_hook_comes_first_as_two_bars_on_the_one(bass):
    got = riffs.find({"bass": bass}, {"bass": "Bass"}, {"bass": bass}, BLOCKS, BPM, 0.0)
    r = [g for g in got if g["loop"]]
    bar = r[0]["t0"] / BAR
    assert r[0]["t1"] - r[0]["t0"] == 2 * BAR and int(bar) in (4, 6, 8, 10, 16, 18, 20, 22) and bar % 1 == 0
    assert r[0]["times"] >= 6 and r[0]["kind"] == "bass" and r[0]["label"].startswith("Bass riff 1 · ")
    assert any(24 <= x["t0"] < 30 for x in r[1:])                       # the bridge's line too
    assert not any(x["t0"] == 30 and x["t1"] == 32 for x in r)          # not the one-off fill
    for i, a in enumerate(r):                                           # and no figure twice
        for b in r[i + 1:]:
            assert not (a["t0"] < b["t1"] and b["t0"] < a["t1"])


def test_single_notes_ring_on_their_own(bass):
    n = [g for g in riffs.find({"bass": bass}, {"bass": "Bass"}, {"bass": bass}, BLOCKS, BPM, 0.0) if not g["loop"]]
    assert 1 <= len(n) <= 3 and len({x["label"] for x in n}) == len(n)
    assert any(-0.006 < x["t0"] - 50 <= 0.001 for x in n)                     # the long low E with nothing before it
    assert all(0.15 <= x["t1"] - x["t0"] <= 1.65 for x in n)
    assert any("E1" in x["label"] for x in n)


def test_guitar_gets_its_own_and_leftovers_are_skipped(bass):
    chop = [(s, m, 1) for s in (2, 6, 7, 10, 14) for m in (57, 60, 64)]
    lick = [(0, 69, 2), (3, 72, 2), (6, 74, 2), (8, 76, 4), (13, 72, 3)]
    gtr = play({**{b: "chop" for b in range(4, 16)}, **{b: "lick" for b in range(16, 24)}}, {"chop": chop, "lick": lick}, 28)
    lanes = {"bass": bass, "guitar": gtr, "sitar": bass * 0.002}
    got = riffs.find(lanes, {"bass": "Bass", "guitar": "Guitar", "sitar": "Sitar"}, lanes, BLOCKS, BPM, 0.0)
    assert {g["lane"] for g in got} == {"bass", "guitar"}
    g = [x for x in got if x["lane"] == "guitar" and x["loop"]]
    assert len(g) == 2 and {8 <= x["t0"] < 32 for x in g} == {True, False}       # the chop and the lick
    assert all(x["t1"] - x["t0"] == BAR for x in g)                                # one bar each, not the same bar twice
    assert [x["kind"] for x in got] == sorted((x["kind"] for x in got))            # bass first


def test_silence_and_very_short_songs(bass):
    z = np.zeros((SR * 20, 2), np.float32)
    assert riffs.find({"bass": z}, {"bass": "Bass"}, {"bass": z}, BLOCKS, BPM, 0.0) == []
    riffs.find({"bass": bass[SR * 8: SR * 9]}, {"bass": "Bass"}, {"bass": bass[SR * 8: SR * 9]}, [], BPM, 0.0)
    assert riffs.find({}, {}, {}, [], BPM, 0.0) == []


def test_a_kept_bass_line_goes_on_a_loop_pad(bass):
    x = bass[8 * SR: 12 * SR]
    assert pads.classify({"name": "Bass riff 1 Verse", "lane": "bass", "params": {"loop": True}}, x)[0] == "loop"
    assert pads.classify({"name": "Bass note E1", "lane": "bass", "params": {}}, bass[50 * SR: 51 * SR])[0] == "bass"
