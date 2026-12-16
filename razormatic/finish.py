"""Finish an edit for DJing: loudness (LUFS, ITU-R BS.1770) and a peak limiter.

Older records are quieter and softer than the modern tracks they get mixed with.
Finishing measures the integrated loudness, turns the edit up (or down) to a target,
and catches the peaks with a look-ahead limiter so nothing clips.
An optional "brighten" adds a gentle top-end and low-end lift for dull old masters.
"""
from __future__ import annotations

import numpy as np
from scipy.ndimage import maximum_filter1d
from scipy.signal import lfilter

PRESETS = {"modern": -9.0, "gentle": -12.0}      # LUFS targets: club-ready, and a bit more dynamic
CEILING_DB = -1.0


def _biquad(kind: str, fc: float, sr: int, q: float = 0.7071, gain_db: float = 0.0):
    """RBJ cookbook biquad: (b, a)."""
    A = 10 ** (gain_db / 40)
    w = 2 * np.pi * fc / sr
    c, s = np.cos(w), np.sin(w)
    alpha = s / (2 * q)
    if kind == "highpass":
        b = [(1 + c) / 2, -(1 + c), (1 + c) / 2]
        a = [1 + alpha, -2 * c, 1 - alpha]
    elif kind == "highshelf":
        sq = 2 * np.sqrt(A) * alpha
        b = [A * ((A + 1) + (A - 1) * c + sq), -2 * A * ((A - 1) + (A + 1) * c), A * ((A + 1) + (A - 1) * c - sq)]
        a = [(A + 1) - (A - 1) * c + sq, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - sq]
    elif kind == "lowshelf":
        sq = 2 * np.sqrt(A) * alpha
        b = [A * ((A + 1) - (A - 1) * c + sq), 2 * A * ((A - 1) - (A + 1) * c), A * ((A + 1) - (A - 1) * c - sq)]
        a = [(A + 1) + (A - 1) * c + sq, -2 * ((A - 1) + (A + 1) * c), (A + 1) + (A - 1) * c - sq]
    else:
        raise ValueError(kind)
    b, a = np.array(b) / a[0], np.array(a) / a[0]
    return b, a


def loudness(x: np.ndarray, sr: int) -> float:
    """Integrated loudness in LUFS (BS.1770-4: K-weighting, 400 ms blocks, absolute and relative gates)."""
    if x.ndim == 1:
        x = x[:, None]
    b1, a1 = _biquad("highshelf", 1500.0, sr, q=1 / np.sqrt(2), gain_db=4.0)   # the K-weighting "head" shelf
    b2, a2 = _biquad("highpass", 38.0, sr, q=0.5)                               # and its low cut
    y = lfilter(b2, a2, lfilter(b1, a1, x, axis=0), axis=0)
    block, step = int(0.4 * sr), int(0.1 * sr)
    if len(y) < block:
        return -70.0
    sq = np.cumsum(np.concatenate([np.zeros((1, y.shape[1])), y ** 2]), axis=0)
    starts = np.arange(0, len(y) - block + 1, step)
    ms = (sq[starts + block] - sq[starts]) / block              # mean square per block, per channel
    z = ms.sum(axis=1)                                          # channels summed (L and R weight 1)
    lk = -0.691 + 10 * np.log10(np.maximum(z, 1e-12))
    keep = lk > -70
    if not keep.any():
        return -70.0
    rel = -0.691 + 10 * np.log10(z[keep].mean()) - 10
    keep &= lk > rel
    return float(-0.691 + 10 * np.log10(z[keep].mean())) if keep.any() else -70.0


def limit(x: np.ndarray, sr: int, ceiling_db: float = CEILING_DB, lookahead: float = 0.003, release: float = 0.08) -> np.ndarray:
    """Look-ahead peak limiter: the gain comes down before a peak arrives and recovers smoothly."""
    ceiling = 10 ** (ceiling_db / 20)
    peak = np.max(np.abs(x), axis=1) if x.ndim == 2 else np.abs(x)
    la = max(1, int(lookahead * sr))
    env = maximum_filter1d(peak, size=2 * la + 1, mode="nearest")       # sees each peak `la` samples early
    need = np.minimum(1.0, ceiling / np.maximum(env, 1e-9))
    # recover slowly (release), drop instantly: per 32-sample block, then back to samples
    blk = 32
    nb = int(np.ceil(len(need) / blk))
    pad = np.concatenate([need, np.ones(nb * blk - len(need))])
    target = pad.reshape(nb, blk).min(axis=1)
    coef = np.exp(-blk / (release * sr))
    g = np.empty(nb)
    cur = 1.0
    for i, t in enumerate(target):
        cur = t if t < cur else t + (cur - t) * coef
        g[i] = cur
    gain = np.repeat(g, blk)[:len(need)]
    gain = np.minimum(gain, need)                                     # never over the ceiling
    y = x * (gain[:, None] if x.ndim == 2 else gain)
    return np.clip(y, -ceiling, ceiling).astype(np.float32)


def brighten(x: np.ndarray, sr: int) -> np.ndarray:
    """A gentle lift for dull old masters: +2 dB shelf above 9 kHz, +1.5 dB below 70 Hz."""
    b, a = _biquad("highshelf", 9000, sr, gain_db=2.0)
    y = lfilter(b, a, x, axis=0)
    b, a = _biquad("lowshelf", 70, sr, gain_db=1.5)
    return lfilter(b, a, y, axis=0).astype(np.float32)


def finish(x: np.ndarray, sr: int, target: float = -9.0, bright: bool = False, ceiling_db: float = CEILING_DB) -> tuple[np.ndarray, dict]:
    """Bring an edit to `target` LUFS with the peaks limited at `ceiling_db`."""
    before = loudness(x, sr)
    src = brighten(x, sr) if bright else x.astype(np.float32)
    if before <= -70:
        return src, {"lufs_before": round(before, 1), "lufs_after": round(before, 1), "gain_db": 0.0}
    # the limiter eats some of the gain on peaky material, so measure again and top up (a few passes)
    gain_db = float(np.clip(target - loudness(src, sr), -24, 24))
    for _ in range(4):
        y = limit(src * 10 ** (gain_db / 20), sr, ceiling_db)
        now = loudness(y, sr)
        if abs(now - target) < 0.3 or gain_db >= 24:
            break
        gain_db = float(np.clip(gain_db + (target - now), -24, 24))
    return y, {"lufs_before": round(before, 1), "lufs_after": round(now, 1), "gain_db": round(gain_db, 1)}
