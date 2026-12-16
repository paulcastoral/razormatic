"""Sampler: grab a range from a lane, shape it, slice it, put it on pads.

A sample is the raw grab (never changed) plus a small recipe of settings.
Rendering applies the recipe, so every edit is undoable and nothing is
destroyed until you save a copy to the bank or export a kit.
"""
from __future__ import annotations

import logging
import shutil
from pathlib import Path

import numpy as np

from . import audio
from .analyze import NOTES
from .audio import SR

log = logging.getLogger("razormatic")

BANK = Path.home() / "Razormatic" / "bank"
KITS = Path.home() / "Razormatic" / "kits"
DJS_MAX_SECONDS = 64.0  # DJS-1000 per-pad limit

DEFAULTS = {
    "start": 0.0, "end": None,          # seconds inside the grab
    "fade_in": 0.002, "fade_out": 0.005,
    "pitch": 0.0,                       # semitones (fractions = cents)
    "mode": "repitch",                  # "repitch" (speed changes) or "keep" (length stays)
    "reverse": False,
    "gain_db": 0.0, "normalize": False,
    "hp": 0.0, "lp": 0.0,               # Hz, 0 = off
    "attack": 0.0, "decay": 0.0, "sustain": 1.0, "release": 0.0,  # seconds / level
    "loop": False,                      # a loop: no fades or envelope, so the seam stays seamless
    "stretch": 1.0,                     # length x this, pitch kept (fits an imported loop to the song tempo)
}


def settings(p: dict | None) -> dict:
    s = dict(DEFAULTS)
    for k, v in (p or {}).items():
        if k in s and v is not None:
            s[k] = v
    return s


# ------------------------------------------------------------------ analysis
def detect_pitch(data: np.ndarray, sr: int = SR) -> dict | None:
    """Rough root note of a sample, for snap-to-key. None if it's unpitched (drums)."""
    import librosa

    y = audio.mono(data)
    if len(y) < sr * 0.05:
        return None
    y22 = librosa.resample(y, orig_sr=sr, target_sr=22050)
    try:
        f0, voiced, prob = librosa.pyin(y22, fmin=40, fmax=1600, sr=22050, frame_length=2048)
        f0 = f0[voiced & (prob > 0.5)] if voiced is not None else np.array([])
    except Exception:
        f0 = np.array([])
    if len(f0) >= 3:
        midi = float(np.median(librosa.hz_to_midi(f0)))
        conf = "clear"
    else:
        # fall back to the strongest chroma bin; mark it as a guess
        chroma = librosa.feature.chroma_stft(y=y22, sr=22050)
        prof = chroma.mean(axis=1)
        if prof.max() < 1.6 * np.median(prof):
            return None
        midi = 60 + int(np.argmax(prof))
        conf = "guess"
    pc = int(round(midi)) % 12
    cents = int(round((midi - round(midi)) * 100))
    return {"note": NOTES[pc], "pc": pc, "midi": round(midi, 2), "cents": cents, "confidence": conf}


def semitones_to_key(sample_pc: int, key_camelot: str | None) -> int | None:
    """Smallest shift (−6..+6) that moves the sample's root onto the song key's root."""
    if sample_pc is None or not key_camelot:
        return None
    from .analyze import CAMELOT_MAJOR, CAMELOT_MINOR

    num, letter = int(key_camelot[:-1]), key_camelot[-1].upper()
    table = CAMELOT_MINOR if letter == "A" else CAMELOT_MAJOR
    tonic = next((pc for pc, n in table.items() if n == num), None)
    if tonic is None:
        return None
    d = (tonic - sample_pc) % 12
    return d - 12 if d > 6 else d


# ------------------------------------------------------------------ render
def _pitch(x: np.ndarray, semis: float, mode: str, sr: int) -> np.ndarray:
    if abs(semis) < 1e-3:
        return x
    ratio = 2 ** (semis / 12)
    if mode == "repitch":
        # turntable / classic sampler: faster and higher, or slower and lower
        n_out = max(1, int(round(len(x) / ratio)))
        src = np.linspace(0, len(x) - 1, n_out)
        idx = np.arange(len(x))
        return np.stack([np.interp(src, idx, x[:, c]) for c in range(x.shape[1])], axis=1).astype(np.float32)
    # keep length: Rubber Band with formants kept (vocals don't chipmunk), else librosa
    from .warp import have_rubberband

    if have_rubberband():
        import pyrubberband as pyrb

        for args in ({"--formant": "", "--fine": ""}, {"--formant": ""}, {}):
            try:
                return pyrb.pitch_shift(x, sr, semis, rbargs=args).astype(np.float32)
            except Exception:
                continue
    import librosa

    return np.stack([librosa.effects.pitch_shift(x[:, c], sr=sr, n_steps=semis) for c in range(x.shape[1])], axis=1).astype(np.float32)


def _stretch(x: np.ndarray, factor: float, sr: int) -> np.ndarray:
    """Make it `factor` times as long without changing the pitch."""
    if abs(factor - 1) < 1e-4 or not (0.25 <= factor <= 4):
        return x
    from .warp import have_rubberband

    if have_rubberband():
        import pyrubberband as pyrb

        for args in ({"--fine": ""}, {}):
            try:
                y = pyrb.time_stretch(x, sr, 1 / factor, rbargs=args).astype(np.float32)
                break
            except Exception:
                y = None
        if y is not None:
            return y
    import librosa

    y = np.stack([librosa.effects.time_stretch(x[:, c], rate=1 / factor) for c in range(x.shape[1])], axis=1)
    return y.astype(np.float32)


def _filter(x: np.ndarray, hp: float, lp: float, sr: int) -> np.ndarray:
    from scipy.signal import butter, sosfilt

    nyq = sr / 2
    if hp and 20 <= hp < nyq * 0.95:
        x = sosfilt(butter(2, hp / nyq, "highpass", output="sos"), x, axis=0)
    if lp and 40 <= lp < nyq * 0.95:
        x = sosfilt(butter(2, lp / nyq, "lowpass", output="sos"), x, axis=0)
    return x.astype(np.float32)


def _envelope(n: int, s: dict, sr: int) -> np.ndarray:
    env = np.ones(n, dtype=np.float32)
    a, d, r = (int(max(0.0, s[k]) * sr) for k in ("attack", "decay", "release"))
    sus = float(np.clip(s["sustain"], 0, 1))
    i = 0
    if a:
        k = min(a, n); env[:k] = np.linspace(0, 1, k, endpoint=False); i = k
    if d and i < n:
        k = min(d, n - i); env[i:i + k] = np.linspace(1, sus, k); i += k
    if i < n:
        env[i:] = sus
    if r:
        k = min(r, n); env[n - k:] *= np.linspace(1, 0, k)
    return env


def render(raw: np.ndarray, p: dict | None, sr: int = SR) -> np.ndarray:
    s = settings(p)
    n = len(raw)
    a = int(np.clip(float(s["start"]) * sr, 0, n - 1))
    b = n if s["end"] in (None, 0) else int(np.clip(float(s["end"]) * sr, a + 1, n))
    x = raw[a:b].astype(np.float32).copy()
    if s["reverse"]:
        x = x[::-1].copy()
    x = _stretch(x, float(s["stretch"] or 1.0), sr)
    x = _pitch(x, float(s["pitch"]), s["mode"], sr)
    x = _filter(x, float(s["hp"]), float(s["lp"]), sr)
    if not s["loop"]:
        x = x * _envelope(len(x), s, sr)[:, None]
    fi, fo = int(float(s["fade_in"]) * sr), int(float(s["fade_out"]) * sr)
    if s["loop"]:
        fi = fo = 0
    if fi:
        k = min(fi, len(x)); x[:k] *= np.linspace(0, 1, k)[:, None]
    if fo:
        k = min(fo, len(x)); x[len(x) - k:] *= np.linspace(1, 0, k)[:, None]
    if s["normalize"]:
        pk = float(np.max(np.abs(x))) or 1.0
        x = x / pk * 0.98
    x = x * float(10 ** (float(s["gain_db"]) / 20))
    return np.clip(x, -1, 1).astype(np.float32)


# ------------------------------------------------------------------ imported samples
BEAT_COUNTS = (1, 2, 4, 8, 16, 32, 64)


def loop_info(x: np.ndarray, name: str = "", sr: int = SR) -> dict | None:
    """Is this a loop? Its tempo and length in beats, or None for a one-shot.

    A file name like "funk_98bpm" or "Disco Loop 120" wins; otherwise the length has to
    come out as a whole number of beats at a believable tempo near the detected one.
    """
    import re

    import librosa

    dur = len(x) / sr
    if dur < 1.0:
        return None
    said = re.search(r"(?<!\d)(\d{2,3}(?:\.\d+)?)\s*-?\s*bpm", name, re.I)          # "98bpm", "98 BPM"
    bare = re.search(r"(?:^|[\s_\-])(\d{2,3})(?:[\s_\-]|$)", name)                    # "Funk_98_Am"
    named = float(said.group(1)) if said and 60 <= float(said.group(1)) <= 200 else None
    hint = float(bare.group(1)) if bare and 60 <= float(bare.group(1)) <= 200 else None
    y = audio.mono(x)
    y22 = librosa.resample(y, orig_sr=sr, target_sr=22050)
    onsets = librosa.onset.onset_detect(y=y22, sr=22050, units="time")
    if len(onsets) < 3 and not named:
        return None                                  # a long one-shot: a pad, a hit with a tail
    tempo = named or hint or float(np.atleast_1d(librosa.beat.beat_track(y=y22, sr=22050)[0])[0])
    best = None
    for n in BEAT_COUNTS:
        bpm = 60 * n / dur
        if not 60 <= bpm <= 200:
            continue
        # how close to the detected tempo, allowing half / double time
        err = min(abs(np.log2(bpm / tempo) - k) for k in (-1, 0, 1)) if tempo > 0 else 1
        if not 80 <= bpm <= 160:
            err += 0.05                              # double / half time fit too: prefer the usual range
        if best is None or err < best[0]:
            best = (err, n, bpm)
    if best is None or best[0] > 0.08:               # not a whole number of beats at any sane tempo
        return {"bpm": round(named, 2), "beats": None} if named else None
    return {"bpm": round(best[2], 3), "beats": best[1]}


# ------------------------------------------------------------------ slicing
def slice_points(x: np.ndarray, mode: str = "transient", bpm: float | None = None,
                 division: int = 4, max_slices: int = 16, sr: int = SR, grid_offset: float = 0.0) -> list[float]:
    """Start times (seconds, inside the rendered sample) for up to `max_slices` slices.

    mode "transient": onsets. mode "grid": every 1/division of a bar at `bpm`.
    """
    dur = len(x) / sr
    if mode == "grid" and bpm:
        step = (60.0 / bpm) * 4 / division
        # first grid line at or after the start (grid_offset = where a line falls, in seconds)
        first = grid_offset % step
        pts = sorted(set([0.0] + [round(float(t), 6) for t in np.arange(first, dur - 0.01, step)]))
        pts = [p for i, p in enumerate(pts) if i == 0 or p - pts[i - 1] > 0.01]
    else:
        import librosa

        y = audio.mono(x)
        on = librosa.onset.onset_detect(y=y, sr=sr, units="time", backtrack=True, hop_length=128)
        pts = sorted(set([0.0] + [float(t) for t in on if t < dur - 0.03]))
        # keep the strongest-separated ones if there are too many
        if len(pts) > max_slices:
            pts = [pts[int(round(i * (len(pts) - 1) / (max_slices - 1)))] for i in range(max_slices)]
    return [round(float(t), 6) for t in pts[:max_slices]]


# ------------------------------------------------------------------ output
def safe_name(name: str) -> str:
    keep = "".join(c if c.isalnum() or c in " ._-" else "_" for c in name).strip()
    return keep or "sample"


def save_to_bank(x: np.ndarray, name: str) -> Path:
    BANK.mkdir(parents=True, exist_ok=True)
    out = BANK / f"{safe_name(name)}.wav"
    i = 2
    while out.exists():
        out = BANK / f"{safe_name(name)} {i}.wav"
        i += 1
    audio.save(out, x)
    return out


def export_kit(pads: list, kit_name: str, bpm: float | None = None, key: str | None = None) -> Path:
    """Write a DJS-1000-ready folder: 01-16 WAVs (16-bit, max 64 s each), plus a pad sheet
    with each pad's mode for setting it up in DJS-TSP Project Creator.
    pads: per pad None, (name, audio) or (name, audio, settings)."""
    folder = KITS / safe_name(kit_name)
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    lines = [f"{kit_name}", f"{bpm:g} BPM" + (f" · key {key}" if key else "") if bpm else "", ""]
    sheet = []
    sections = {0: "CORE DRUMS", 4: "PERC & FX", 8: "BASS & MELODIC", 12: "LOOPS & VOCALS"}
    for i, pad in enumerate(pads[:16]):
        if i in sections:
            lines.append(sections[i])
        if not pad:
            lines.append(f"  {i + 1:2d}  —")
            continue
        name, x = pad[0], pad[1]
        st = pad[2] if len(pad) > 2 else None
        x = x[: int(DJS_MAX_SECONDS * SR)]
        fname = f"{i + 1:02d} {safe_name(name)}.wav"
        audio.save(folder / fname, x, subtype="PCM_16")
        how = ""
        if st:
            how = f"{st['mode']}, Quantize {'on' if st.get('quantize') else 'off'}, Master Tempo {'on' if st.get('master_tempo') else 'off'}"
            if st.get("choke"):
                how += f", choke group {st['choke']}"
        lines.append(f"  {i + 1:2d}  {fname[3:-4]:<40s} {len(x) / SR:5.2f}s  {how}")
        sheet.append({"pad": i + 1, "file": fname, "seconds": round(len(x) / SR, 3), **(st or {})})
    (folder / "Pad sheet.txt").write_text("\n".join(lines) + "\n")
    (folder / "kit.json").write_text(__import__("json").dumps({"name": kit_name, "bpm": bpm, "key": key, "pads": sheet}, indent=2))
    return folder
