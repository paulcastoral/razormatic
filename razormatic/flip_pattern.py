"""Extract a 16-step drum pattern (kick, snare, hat, perc + velocities) from a grid-locked audio track."""
from __future__ import annotations

import numpy as np
from scipy.signal import butter, sosfilt


def _band_rms_16(y_bar: np.ndarray, sr: int, lo: float, hi: float) -> np.ndarray:
    """Split a 1-bar mono signal into 16 16th-note slots and return RMS energy per slot in [lo, hi] Hz."""
    nyq = sr * 0.5
    lo_n = max(1e-4, min(0.95, lo / nyq))
    hi_n = max(lo_n + 1e-4, min(0.98, hi / nyq))
    sos = butter(3, [lo_n, hi_n], btype="bandpass", output="sos")
    filtered = sosfilt(sos, y_bar)
    n = len(filtered)
    slot = n / 16.0
    # Focus on the attack window (first 65% of each 16th) so sustained tails don't double-trigger.
    out = np.zeros(16, dtype=np.float32)
    for i in range(16):
        s = int(round(i * slot))
        e = min(n, max(s + 1, int(round(i * slot + slot * 0.65))))
        seg = filtered[s:e]
        out[i] = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0
    return out


def _detect_hits(energy: np.ndarray, rel_peak: float, floor_abs: float = 0.008) -> np.ndarray:
    """Mark steps whose energy exceeds both a peak-relative threshold and an absolute noise floor."""
    peak = float(np.max(energy)) if energy.size else 0.0
    if peak < floor_abs:
        return np.zeros(16, dtype=bool)
    thresh = max(floor_abs, peak * rel_peak)
    # Require a step to be meaningfully above quiet bleed (also catches repeated hits like 8th/16th hats).
    med = float(np.median(energy))
    if med > 0 and peak > med * 2.5:
        thresh = max(thresh, med * 1.15)
    return energy >= thresh


def find_groove_bars(y: np.ndarray, sr: int, bpm: float, bar1: float, max_candidates: int = 8) -> tuple[list[int], int]:
    """Return (candidate_bar_indices, total_bars) ordered from most active/energetic down."""
    bar_len = int(round(sr * 60.0 / max(40.0, bpm) * 4.0))
    start0 = int(round(max(0.0, bar1) * sr))
    if bar_len <= 0 or len(y) < start0 + bar_len:
        return [], 0
    total_bars = (len(y) - start0) // bar_len
    if total_bars <= 0:
        return [], 0

    energies = np.zeros(total_bars, dtype=np.float32)
    for b in range(total_bars):
        seg = y[start0 + b * bar_len: start0 + (b + 1) * bar_len]
        energies[b] = float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0

    # Spread picks across the song so cycling gives varied grooves rather than 8 consecutive bars.
    order = np.argsort(-energies)
    picked: list[int] = []
    for idx in order:
        bi = int(idx)
        if energies[bi] < 1e-4:
            continue
        if all(abs(bi - p) >= 4 for p in picked):
            picked.append(bi)
        if len(picked) >= max_candidates:
            break
    if not picked:
        picked = [int(order[0])]
    return picked, total_bars


def extract_drum_pattern(
    y: np.ndarray,
    sr: int,
    bpm: float,
    bar1: float,
    bar: int | None = None,
) -> dict:
    """Extract a 1-bar 16-step [kick, snare, hat, perc] pattern and velocities from mono audio `y`."""
    mono = np.mean(y, axis=1) if y.ndim == 2 else y
    mono = np.asarray(mono, dtype=np.float32)
    candidates, total_bars = find_groove_bars(mono, sr, bpm, bar1)
    if total_bars == 0:
        raise ValueError("Track is too short to extract a 1-bar drum pattern")

    chosen = candidates[0] if bar is None else max(0, min(total_bars - 1, int(bar)))
    bar_len = int(round(sr * 60.0 / max(40.0, bpm) * 4.0))
    start = int(round(max(0.0, bar1) * sr)) + chosen * bar_len
    # Slight pre-roll tolerance handled by keeping the bar aligned to grid; slice exactly 1 bar.
    y_bar = mono[start: start + bar_len]
    if len(y_bar) < bar_len:
        y_bar = np.pad(y_bar, (0, bar_len - len(y_bar)))

    e_kick = _band_rms_16(y_bar, sr, 35.0, 130.0)
    e_snare_body = _band_rms_16(y_bar, sr, 180.0, 1200.0)
    e_mid = _band_rms_16(y_bar, sr, 1200.0, 4500.0)
    e_hat = _band_rms_16(y_bar, sr, 5500.0, min(14000.0, sr * 0.45))

    # Snare combines woody body + crisp snap.
    e_snare = e_snare_body * 0.65 + e_mid * 0.55

    kick = _detect_hits(e_kick, rel_peak=0.45)
    snare = _detect_hits(e_snare, rel_peak=0.48)
    hat = _detect_hits(e_hat, rel_peak=0.35, floor_abs=0.005)
    perc = _detect_hits(e_mid, rel_peak=0.52)

    # Suppress obvious cross-band bleed where snare or kick clearly dominates.
    snare = snare & ~(kick & (e_kick > e_snare * 1.4))
    perc = perc & ~snare

    # Normalized velocities (35..100) from overall step intensity.
    total_e = e_kick * 1.0 + e_snare * 1.1 + e_hat * 0.8 + e_mid * 0.7
    peak_e = float(np.max(total_e)) if total_e.size else 1.0
    if peak_e <= 1e-6:
        velocities = [80] * 16
    else:
        velocities = [int(round(35 + 65 * min(1.0, float(v) / peak_e))) for v in total_e]

    return {
        "steps": [
            [bool(v) for v in kick],
            [bool(v) for v in snare],
            [bool(v) for v in hat],
            [bool(v) for v in perc],
        ],
        "velocities": velocities,
        "bar": chosen,
        "bar_display": chosen + 1,
        "total_bars": total_bars,
        "candidate_bars": candidates,
    }
