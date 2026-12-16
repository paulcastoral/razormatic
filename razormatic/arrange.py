"""Edit mode: the song as an arrangement of pieces of the warped track.

An arrangement is a list of [src, length] pieces (seconds in the warped track) played
one after another. Edits (delete, paste, repeat) only change this list; the stems and
the warped mix on disk are never touched, so every edit can be undone.

Times given to the edit functions are in the arranged song ("output time").
"""
from __future__ import annotations

import numpy as np

EPS = 1e-6
SEAM = 0.0015   # seconds of fade either side of a cut, so joins don't click


def total(segs: list) -> float:
    return float(sum(l for _, l in segs))


def _tidy(segs: list) -> list:
    out = []
    for s, l in segs:
        if l <= EPS:
            continue
        if out and abs(out[-1][0] + out[-1][1] - s) < EPS:
            out[-1] = [out[-1][0], out[-1][1] + l]      # contiguous: merge
        else:
            out.append([float(s), float(l)])
    return [[round(s, 6), round(l, 6)] for s, l in out]


def cut(segs: list, a: float, b: float) -> list:
    """The pieces that play between a and b."""
    out, t = [], 0.0
    for s, l in segs:
        lo, hi = max(a, t), min(b, t + l)
        if hi - lo > EPS:
            out.append([s + (lo - t), hi - lo])
        t += l
    return _tidy(out)


def delete(segs: list, a: float, b: float) -> list:
    return _tidy(cut(segs, 0, a) + cut(segs, b, total(segs) + 1))


def insert(segs: list, at: float, piece: list) -> list:
    return _tidy(cut(segs, 0, at) + piece + cut(segs, at, total(segs) + 1))


def render(src: np.ndarray, segs: list, sr: int) -> np.ndarray:
    """Play the arrangement from one lane's audio."""
    if len(segs) == 1 and abs(segs[0][0]) < EPS and int(round(segs[0][1] * sr)) >= len(src) - 1:
        return src
    parts, joins = [], []
    n = 0
    for s, l in segs:
        a = int(round(s * sr))
        m = int(round(l * sr))
        p = src[a:a + m]
        if len(p) < m:                       # past the end of the source: silence
            p = np.concatenate([p, np.zeros((m - len(p), src.shape[1]), dtype=src.dtype)])
        if parts:
            joins.append(n)
        parts.append(p)
        n += m
    out = np.concatenate(parts) if parts else np.zeros((0, src.shape[1]), dtype=np.float32)
    k = int(SEAM * sr)
    if k:
        down, up = np.linspace(1, 0, k, dtype=np.float32)[:, None], np.linspace(0, 1, k, dtype=np.float32)[:, None]
        for j in joins:
            if j - k >= 0 and j + k <= len(out):
                out[j - k:j] *= down
                out[j:j + k] *= up
    return out


# ------------------------------------------------------------ the things that sit on the song
def clips_delete(clips: list, a: float, b: float) -> list:
    out = []
    for c in clips:
        if a - EPS <= c["at"] < b - EPS:
            continue
        out.append(dict(c, at=round(c["at"] - (b - a), 6)) if c["at"] >= b - EPS else c)
    return out


def clips_in(clips: list, a: float, b: float) -> list:
    """Clips that start inside a..b, with positions relative to a (for the clipboard)."""
    return [dict(c, at=round(c["at"] - a, 6)) for c in clips if a - EPS <= c["at"] < b - EPS]


def clips_insert(clips: list, at: float, length: float, pasted: list, new_id) -> list:
    out = [dict(c, at=round(c["at"] + length, 6)) if c["at"] >= at - EPS else c for c in clips]
    out += [dict(c, id=new_id(), at=round(at + c["at"], 6)) for c in pasted]
    return out


def steps_delete(lanes: list, a_bar: float, b_bar: float) -> list:
    """Step lanes (bar ranges) after cutting out bars a..b. Lanes left with nothing go."""
    n = b_bar - a_bar

    def f(x):
        return x - n if x >= b_bar - EPS else min(x, a_bar) if x > a_bar else x

    out = []
    for l in lanes:
        s, e = int(round(f(l["start"]))), int(round(f(l["end"])))
        if e > s:
            out.append(dict(l, start=max(0, s), end=e))
    return out


def steps_insert(lanes: list, at_bar: float, n: float) -> list:
    """Step lanes after inserting n bars at a bar: later lanes move, a lane it lands in grows."""
    out = []
    for l in lanes:
        s, e = l["start"], l["end"]
        if s >= at_bar - EPS:
            s, e = s + n, e + n
        elif e > at_bar + EPS:
            e = e + n
        out.append(dict(l, start=int(round(s)), end=int(round(e))))
    return out
