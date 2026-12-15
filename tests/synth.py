"""Make a test track with a drifting tempo, like a live drummer."""
from __future__ import annotations

import numpy as np

SR = 44100


def drifting_track(seconds=60.0, bpm=122.0, drift=0.6, sr=SR, lead_in=0.5, seed=1):
    """Kick on every beat, clap on 2 and 4, hats on the off-beats, an A-minor pad.

    Returns (audio (n, 2), true beat times, true downbeat times).
    """
    rng = np.random.default_rng(seed)
    n = int(seconds * sr)
    y = np.zeros(n, dtype=np.float32)
    beats = []
    t = lead_in
    i = 0
    while t < seconds - 1:
        beats.append(t)
        local = bpm + drift * np.sin(2 * np.pi * t / 23.0)
        t += 60.0 / local
        i += 1
    beats = np.array(beats)

    def add(sig, at):
        s = int(at * sr)
        e = min(n, s + len(sig))
        if s < n:
            y[s:e] += sig[: e - s]

    tk = np.arange(int(0.25 * sr)) / sr
    kick = np.sin(2 * np.pi * (50 + 120 * np.exp(-tk * 30)) * tk) * np.exp(-tk * 9)
    tc = np.arange(int(0.12 * sr)) / sr
    clap = rng.standard_normal(len(tc)) * np.exp(-tc * 35) * 0.35
    th = np.arange(int(0.04 * sr)) / sr
    hat = np.diff(np.concatenate([[0], rng.standard_normal(len(th))])) * np.exp(-th * 90) * 0.15
    for k, b in enumerate(beats):
        add(kick * (1.0 if k % 4 == 0 else 0.8), b)
        if k % 4 in (1, 3):
            add(clap, b)
        if k + 1 < len(beats):
            add(hat, (b + beats[k + 1]) / 2)
    # A minor pad: A, C, E
    tt = np.arange(n) / sr
    pad = sum(np.sin(2 * np.pi * f * tt) for f in (220.0, 261.63, 329.63, 110.0)) * 0.05
    y += pad.astype(np.float32)
    y /= np.max(np.abs(y)) * 1.1
    return np.stack([y, y], axis=1), beats, beats[::4]
