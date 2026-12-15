"""Warp a track onto a straight, fixed grid.

Every detected beat is moved onto its grid line. Rubber Band does the stretch when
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


@dataclass
class WarpResult:
    audio: np.ndarray
    bpm: float
    bar1: float          # seconds in the warped audio
    engine: str


def warp_map(beats: np.ndarray, bpm_detected: float, bpm: float, bar1: float, duration: float) -> tuple[np.ndarray, np.ndarray, float]:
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
    period = 60.0 / bpm
    dst = bar1 + rel * period
    # keep the first beat where it is so the intro isn't squashed
    shift = src[0] - dst[0]
    dst = dst + shift
    new_bar1 = bar1 + shift
    # guard: strictly increasing, inside the file
    good = np.concatenate([[True], (np.diff(src) > 1e-3) & (np.diff(dst) > 1e-3)])
    src, dst = src[good], dst[good]
    inside = (src > 0) & (src < duration)
    return src[inside], dst[inside], float(new_bar1)


def _varispeed(data: np.ndarray, src: np.ndarray, dst: np.ndarray, sr: int) -> np.ndarray:
    dur = len(data) / sr
    S = np.concatenate([[0.0], src, [dur]])
    D = np.concatenate([[0.0], dst, [dst[-1] + (dur - src[-1])]])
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
    tmap = [(0, 0)] + [(int(round(s * sr)), int(round(d * sr))) for s, d in zip(src, dst)]
    tmap.append((len(data), int(round(end_out * sr))))
    for args in ({"--fine": ""}, {}):
        try:
            return pyrb.timemap_stretch(data, sr, tmap, rbargs=args).astype(np.float32)
        except Exception as e:  # older Rubber Band without --fine
            last = e
    raise last


def have_rubberband() -> bool:
    return shutil.which("rubberband") is not None


def warp_to_grid(data: np.ndarray, beats, bpm_detected: float, bpm: float, bar1: float, sr: int = SR) -> WarpResult:
    src, dst, new_bar1 = warp_map(np.asarray(beats), bpm_detected, bpm, bar1, len(data) / sr)
    if len(src) < 4:
        log.warning("too few beats to warp; leaving audio as is")
        return WarpResult(data, bpm, bar1, "none")
    if have_rubberband():
        try:
            return WarpResult(_rubberband(data, src, dst, sr), bpm, new_bar1, "rubberband")
        except Exception as e:
            log.warning("Rubber Band failed (%s); using varispeed", e)
    return WarpResult(_varispeed(data, src, dst, sr), bpm, new_bar1, "varispeed")
