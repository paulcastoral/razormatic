"""Warp a track onto a straight, fixed grid.

Detected beats wobble by a few milliseconds (a flam, a hat, a bass note pulls them),
and warping every one of them onto the grid makes the audio speed up and slow down
beat to beat, like a bad warp marker in Ableton. So the warp follows the tempo, not
the individual beats:

  straight  one steady stretch for the whole track (programmed / steady tracks)
  smooth    a smoothed tempo curve, one marker per bar, odd beats ignored (live drift)
  tight     every detected beat (the old way; only for very loose live playing)
  auto      straight unless the tempo really drifts, then smooth

Rubber Band does the stretch when
its command-line tool is installed (pitch stays put). Without it, Razormatic falls
back to a smooth varispeed warp: drift of under 1% shifts pitch by a few cents,
like nudging a turntable.
"""
from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass

import numpy as np

from .analyze import beat_indices
from .audio import SR

log = logging.getLogger("razormatic")


STYLES = ("auto", "straight", "smooth", "tight")
DRIFT_OK = 0.006     # seconds: a tempo curve closer than this to a straight line is "steady"


@dataclass
class WarpResult:
    audio: np.ndarray
    bpm: float
    bar1: float          # seconds in the warped audio
    engine: str
    style: str = "tight"
    wobble: float = 0.0  # biggest speed change between markers, in percent


def _robust_fit(x: np.ndarray, y: np.ndarray, through: tuple[float, float] | None = None, deg: int = 1) -> np.ndarray:
    """Line (or gentle curve, deg 2) through (x, y) that ignores the odd beat that's off.
    Returns polynomial coefficients, highest power first."""
    keep = np.ones(len(x), dtype=bool)
    coef = np.array([0.0, float(np.mean(y))])
    for _ in range(4):
        if keep.sum() < 2:
            break
        if through is not None:          # pinned at a point (bar 1 stays where the user put it)
            x0, y0 = through
            dx, dy = x[keep] - x0, y[keep] - y0
            slope = float(np.dot(dx, dy) / max(np.dot(dx, dx), 1e-12))
            coef = np.array([slope, y0 - slope * x0])
        else:
            coef = np.polyfit(x[keep], y[keep], deg if keep.sum() > deg + 2 else 1)
        res = np.abs(y - np.polyval(coef, x))
        mad = float(np.median(res[keep])) * 1.4826
        new = res <= max(0.004, min(0.02, 3 * mad))
        if new.sum() < 2 or np.array_equal(new, keep):
            break
        keep = new
    return coef


def wobble(src: np.ndarray, dst: np.ndarray) -> float:
    """Biggest jump in stretch ratio between markers, in percent (0 = steady)."""
    if len(src) < 3:
        return 0.0
    r = np.diff(dst) / np.diff(src)
    return float((r.max() - r.min()) / np.median(r) * 100)


def warp_map(beats: np.ndarray, bpm_detected: float, bpm: float, bar1: float, duration: float,
             style: str = "auto", info: dict | None = None) -> tuple[np.ndarray, np.ndarray, float]:
    """Source times -> target times for every detected beat, plus the warped bar 1.

    `bar1` is the user's bar-1 time in the source. Detected beats are shifted by the
    user's fine offset (bar1 minus the nearest detected beat) so a nudge sticks.
    """
    beats = np.asarray(beats, dtype=float)
    k = beat_indices(beats).astype(float)
    i1 = int(np.argmin(np.abs(beats - bar1)))
    offset = bar1 - beats[i1]
    src = beats + offset
    ratio = bpm / bpm_detected
    # half / double time: grid has 2x (or 0.5x) as many lines as detected beats
    r = 2 ** round(np.log2(ratio)) if ratio > 0 else 1
    rel = (k - k[i1]) * r
    keep = np.isclose(rel, np.round(rel))
    src, rel = src[keep], np.round(rel[keep])
    if style not in STYLES:
        style = "auto"
    if style != "tight" and len(src) >= 8:
        src, rel, style = _follow_tempo(src, rel, bar1, style)
    if info is not None:
        info["style"] = style
    period = 60.0 / bpm
    dst = bar1 + rel * period
    # keep the first beat where it is so the intro isn't squashed
    shift = src[0] - dst[0]
    dst = dst + shift
    new_bar1 = bar1 + shift
    # guard: strictly increasing, inside the file
    good = np.concatenate([[True], (np.diff(src) > 1e-3) & (np.diff(dst) > 1e-3)])
    src, dst = src[good], dst[good]
    inside = (src >= 0) & (src < duration)       # a first beat right at 0:00 counts
    return src[inside], dst[inside], float(new_bar1)


def _follow_tempo(src: np.ndarray, rel: np.ndarray, bar1: float, style: str):
    """Markers that follow the tempo instead of every beat: (src times, grid beats, style used)."""
    line = _robust_fit(rel, src, through=(0.0, bar1))
    # one anchor per bar, on bar lines counted from bar 1, across the detected beats
    lo, hi = np.ceil(rel.min() / 4) * 4, np.floor(rel.max() / 4) * 4
    anchors = np.arange(lo, hi + 1, 4.0)
    if len(anchors) < 2:
        anchors = np.array([rel.min(), rel.max()])
    curve = []
    for a in anchors:
        m = np.abs(rel - a) <= 6                     # a bar and a half either side
        if m.sum() < 7:
            m = np.argsort(np.abs(rel - a))[:7]
        c = _robust_fit(rel[m] - a, src[m], deg=2)
        curve.append(np.polyval(c, 0.0))
    curve = np.asarray(curve)
    if np.any(anchors == 0):
        curve[anchors == 0] = bar1                   # bar 1 is exactly where the user set it
    straight = line[0] * anchors + line[1]
    if style == "auto":
        style = "straight" if np.max(np.abs(curve - straight)) < DRIFT_OK else "smooth"
    if style == "straight":
        ends = np.array([anchors[0], anchors[-1]])
        return line[0] * ends + line[1], ends, style
    return curve, anchors, style


def _varispeed(data: np.ndarray, src: np.ndarray, dst: np.ndarray, sr: int) -> np.ndarray:
    dur = len(data) / sr
    head = [] if src[0] <= 1e-6 else [0.0]
    S = np.concatenate([head, src, [dur]])
    D = np.concatenate([head, dst, [dst[-1] + (dur - src[-1])]])
    n_out = int(round(D[-1] * sr))
    t_out = np.arange(n_out) / sr
    t_src = np.interp(t_out, D, S) * sr
    idx = np.arange(len(data))
    out = np.empty((n_out, data.shape[1]), dtype=np.float32)
    for c in range(data.shape[1]):
        out[:, c] = np.interp(t_src, idx, data[:, c])
    return out


def _rubberband(data: np.ndarray, src: np.ndarray, dst: np.ndarray, sr: int) -> np.ndarray:
    import pyrubberband as pyrb

    dur = len(data) / sr
    end_out = dst[-1] + (dur - src[-1])
    tmap = [(int(round(s * sr)), int(round(d * sr))) for s, d in zip(src, dst)]
    if tmap[0][0] > 0:
        tmap.insert(0, (0, 0))
    tmap.append((len(data), int(round(end_out * sr))))
    for args in ({"--fine": ""}, {}):
        try:
            return pyrb.timemap_stretch(data, sr, tmap, rbargs=args).astype(np.float32)
        except Exception as e:  # older Rubber Band without --fine
            last = e
    raise last


def have_rubberband() -> bool:
    return shutil.which("rubberband") is not None


def warp_to_grid(data: np.ndarray, beats, bpm_detected: float, bpm: float, bar1: float, sr: int = SR,
                 style: str = "auto") -> WarpResult:
    info: dict = {}
    src, dst, new_bar1 = warp_map(np.asarray(beats), bpm_detected, bpm, bar1, len(data) / sr, style, info)
    if len(src) < 2:
        log.warning("too few beats to warp; leaving audio as is")
        return WarpResult(data, bpm, bar1, "none")
    wob = round(wobble(src, dst), 3)
    if have_rubberband():
        try:
            return WarpResult(_rubberband(data, src, dst, sr), bpm, new_bar1, "rubberband", info["style"], wob)
        except Exception as e:
            log.warning("Rubber Band failed (%s); using varispeed", e)
    return WarpResult(_varispeed(data, src, dst, sr), bpm, new_bar1, "varispeed", info["style"], wob)


def warp_segment(data: np.ndarray, src: np.ndarray, dst: np.ndarray, s0: float, s1: float, sr: int = SR) -> np.ndarray:
    """Warp just src[s0..s1] with the same markers as the whole song (for a quick preview)."""
    inner = (src > s0 + 1e-3) & (src < s1 - 1e-3)
    S = np.concatenate([[s0], src[inner], [s1]])
    D = np.interp(S, src, dst)
    if len(src) >= 2:        # outside the markers, carry on at the end ratios
        for i, t in ((0, s0), (-1, s1)):
            if t < src[0]:
                D[i] = dst[0] - (src[0] - t) * (dst[1] - dst[0]) / (src[1] - src[0])
            elif t > src[-1]:
                D[i] = dst[-1] + (t - src[-1]) * (dst[-1] - dst[-2]) / (src[-1] - src[-2])
    piece = data[int(s0 * sr):int(s1 * sr)]
    S, D = S - S[0], D - D[0]
    n_out = int(round(D[-1] * sr))
    if have_rubberband():
        try:
            import pyrubberband as pyrb
            tmap = [(int(round(a * sr)), int(round(b * sr))) for a, b in zip(S[:-1], D[:-1])]
            tmap.append((len(piece), n_out))
            return pyrb.timemap_stretch(piece, sr, tmap, rbargs={"--fine": ""}).astype(np.float32)[:n_out]
        except Exception as e:
            log.warning("Rubber Band preview failed (%s); using varispeed", e)
    return _varispeed(piece, S[1:], D[1:], sr)[:n_out]
