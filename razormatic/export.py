"""Export: the stereo mix as heard, every lane as aligned stems, or one lane.

Files go to ~/Razormatic/exports/<song>/. Stems all start at the same moment and run
the same length, so they line up when dropped into Ableton or anything else.
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

import numpy as np
import soundfile as sf

from . import audio
from . import finish as finish_mod

EXPORTS = Path.home() / "Razormatic" / "exports"
FORMATS = {"wav24": ("WAV", "PCM_24", ".wav"), "wav16": ("WAV", "PCM_16", ".wav"),
           "flac": ("FLAC", "PCM_24", ".flac"), "aiff": ("AIFF", "PCM_24", ".aiff")}
RATES = (44100, 48000)
HEADROOM = 10 ** (-1 / 20)     # normalize to -1 dBFS


def safe(name: str) -> str:
    """File-name safe: letters, digits, spaces and . _ - only."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w .\-]+", " ", name)).strip() or "Untitled"


def peak_db(x: np.ndarray) -> float:
    p = float(np.max(np.abs(x))) if len(x) else 0.0
    return round(20 * np.log10(p), 2) if p > 0 else -120.0


def _resample(x: np.ndarray, sr: int) -> np.ndarray:
    if sr == audio.SR:
        return x
    from scipy.signal import resample_poly
    from math import gcd
    g = gcd(sr, audio.SR)
    return resample_poly(x, sr // g, audio.SR // g, axis=0).astype(np.float32)


def edit_tag(opts: dict, out: dict) -> str:
    """ (Edit) 122 8A: what the edit is, plus tempo and key for crate sorting."""
    suffix = safe(opts.get("suffix") or "") if opts.get("suffix") else ""
    bits = f" ({suffix})" if suffix else ""
    if opts.get("bpm_key"):
        bpm = out.get("bpm")
        bits += f" {bpm:g}" if bpm else ""
        bits += f" {safe(str(out['key']))}" if out.get("key") else ""
    return bits


def export(project, opts: dict, lanes: dict, progress=lambda p, m: None) -> dict:
    what = opts.get("what", "mix")
    fmt = opts.get("format", "wav24")
    sr = int(opts.get("sr", 44100))
    if fmt not in FORMATS or sr not in RATES or what not in ("mix", "stems", "lane"):
        raise ValueError("Unknown export option")
    ftype, subtype, ext = FORMATS[fmt]
    dur = project.meta["out"]["duration"]
    t0, t1 = 0.0, dur
    if opts.get("range"):
        t0, t1 = sorted((max(0.0, float(opts["range"][0])), min(dur, float(opts["range"][1]))))
        if t1 - t0 < 0.05:
            raise ValueError("The time range is too short")
    a, b = int(round(t0 * audio.SR)), int(round(t1 * audio.SR))
    song = safe(project.meta["name"])
    folder = EXPORTS / song
    if opts.get("folder"):                       # e.g. the folder rekordbox watches
        folder = Path(opts["folder"]).expanduser()
        if not folder.is_absolute() or Path.home() not in folder.resolve().parents and folder.resolve() != Path.home():
            raise ValueError("Save to a folder inside your home folder")
    folder.mkdir(parents=True, exist_ok=True)
    o = project.meta["out"]
    whole = abs(t0) < 1e-6 and abs(t1 - dur) < 1e-6
    tag = "" if whole else f" bars {safe(opts.get('range_label') or f'{t0:.2f}-{t1:.2f}s')}"

    def crop(x):
        x = x[a:b]
        if len(x) < b - a:            # lanes shorter than the song: pad so every stem lines up
            x = np.pad(x, ((0, b - a - len(x)), (0, 0)))
        return x

    # gather what's being exported: [(label, audio)]
    items = []
    if what == "mix":
        items.append((f"{song}{edit_tag(opts, o)}{tag}", crop(project.mixdown(lanes, lambda p, m: progress(p * 0.8, m)))))
    else:
        extra = project.extra_lanes()
        names = project.lane_names() if what == "stems" else [opts.get("lane")]
        if not names or names[0] not in list(project.lane_files()) + list(extra):
            raise ValueError("Pick a lane to export")
        for i, n in enumerate(names):
            progress(0.8 * i / len(names), f"Rendering {project.lane_label(n)}")
            d = project.processed_lane(n, lanes.get(n, {}), extra)
            if d is None:
                continue
            d = crop(d)
            if what == "stems" and not np.any(d):
                continue                # nothing in this range
            num = f"{i + 1:02d} " if what == "stems" else ""
            items.append((f"{song} - {num}{safe(project.lane_label(n))}{tag}", d))
        if not items:
            raise ValueError("Nothing to export in that range")
    # Finish (mix or one lane): loudness to a target, peaks limited
    fin = None
    if what != "stems" and opts.get("finish") in finish_mod.PRESETS:
        progress(0.82, "Finishing: loudness and limiter")
        label, x = items[0]
        y, fin = finish_mod.finish(x, audio.SR, finish_mod.PRESETS[opts["finish"]], bool(opts.get("bright")))
        items = [(label, y)]
    # normalize: one gain for everything, so stems keep their balance
    peak = max(float(np.max(np.abs(x))) for _, x in items)
    gain = HEADROOM / peak if opts.get("normalize") and not fin and peak > 0 else 1.0
    files = []
    for i, (label, x) in enumerate(items):
        progress(0.8 + 0.18 * i / len(items), f"Writing {label}")
        y = np.clip(_resample(x * gain, sr), -1, 1)
        f = folder / f"{label}{ext}"
        sf.write(str(f), y, sr, format=ftype, subtype=subtype)
        files.append(str(f))
    out = {"folder": str(folder), "files": files, "seconds": round(t1 - t0, 3), "sr": sr,
           "peak_db": round(peak_db(np.array([[peak]])) + 20 * np.log10(gain), 2),
           "clipped": gain == 1.0 and peak > 1.0}
    if fin:
        out["finish"] = fin
    if len(files) > 1:
        progress(0.98, "Zipping the stems")
        z = folder / f"{song}{tag} stems.zip"
        with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as zf:
            for f in files:
                zf.write(f, Path(f).name)
        out["zip"] = str(z)
    progress(1.0, "Exported")
    return out
