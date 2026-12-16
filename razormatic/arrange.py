"""Edit mode: the song as an arrangement of pieces of the warped track.

An arrangement is a list of [src, length] pieces (seconds in the warped track) played
one after another. A piece can also be [src, length, [lanes]]: only those lanes play
in it (a DJ intro that's just drums and bass), and src SILENT is a stretch of silence.
Edits (delete, paste, repeat, intro / outro) only change this list; the stems and
the warped mix on disk are never touched, so every edit can be undone.

Times given to the edit functions are in the arranged song ("output time").
"""
from __future__ import annotations

import numpy as np

EPS = 1e-6
SILENT = -1e6   # src of a silent piece
SEAM = 0.0015   # seconds of fade either side of a cut, so joins don't click


def total(segs: list) -> float:
    return float(sum(p[1] for p in segs))


def only(piece) -> list | None:
    """The lanes that play in a piece (None: all of them)."""
    return piece[2] if len(piece) > 2 and piece[2] else None


def plays(piece, lane: str | None) -> bool:
    o = only(piece)
    if o is None or lane is None:
        return True
    return any(lane == x or lane.startswith(x + ".") for x in o)     # drums covers drums.kick


def _mk(s, l, o):
    p = [round(float(s), 6), round(float(l), 6)]
    return p + [list(o)] if o else p


def _tidy(segs: list) -> list:
    out = []
    for p in segs:
        s, l, o = p[0], p[1], only(p)
        if l <= EPS:
            continue
        if out and only(out[-1]) == o and (abs(out[-1][0] + out[-1][1] - s) < EPS or (s <= SILENT / 2 and out[-1][0] <= SILENT / 2)):
            out[-1] = _mk(out[-1][0], out[-1][1] + l, o)      # contiguous: merge
        else:
            out.append(_mk(s, l, o))
    return out


def cut(segs: list, a: float, b: float) -> list:
    """The pieces that play between a and b."""
    out, t = [], 0.0
    for p in segs:
        s, l = p[0], p[1]
        lo, hi = max(a, t), min(b, t + l)
        if hi - lo > EPS:
            out.append(_mk(s + (lo - t) if s > SILENT / 2 else SILENT, hi - lo, only(p)))
        t += l
    return _tidy(out)


def loop_piece(segs: list, a: float, b: float, length: float, lanes: list | None = None) -> list:
    """a..b of the song repeated to fill `length` seconds, played only by `lanes` (None: all)."""
    base = cut(segs, a, b)
    unit = total(base)
    if unit <= EPS:
        return []
    out, t = [], 0.0
    while t < length - EPS:
        take = min(unit, length - t)
        out += [_mk(p[0], p[1], lanes or only(p)) for p in cut(base, 0, take)]
        t += take
    return _tidy(out)


def silence(length: float) -> list:
    return [[SILENT, round(float(length), 6)]] if length > EPS else []


def delete(segs: list, a: float, b: float) -> list:
    return _tidy(cut(segs, 0, a) + cut(segs, b, total(segs) + 1))


def insert(segs: list, at: float, piece: list) -> list:
    return _tidy(cut(segs, 0, at) + piece + cut(segs, at, total(segs) + 1))


def render(src: np.ndarray, segs: list, sr: int, lane: str | None = None) -> np.ndarray:
    """Play the arrangement from one lane's audio (`lane` is its name, for pieces only some lanes play)."""
    if len(segs) == 1 and abs(segs[0][0]) < EPS and only(segs[0]) is None and int(round(segs[0][1] * sr)) >= len(src) - 1:
        return src
    parts, joins = [], []
    n = 0
    for piece in segs:
        s, l = piece[0], piece[1]
        a = int(round(s * sr))
        m = int(round(l * sr))
        p = src[a:a + m] if s > SILENT / 2 and plays(piece, lane) else src[:0]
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
