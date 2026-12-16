"""Loading, saving and waveform data."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf

SR = 44100


def load(path: str | Path, sr: int = SR) -> np.ndarray:
    """Load any audio file as float32 stereo, shape (frames, 2), at `sr`."""
    path = Path(path)
    try:
        data, file_sr = sf.read(str(path), dtype="float32", always_2d=True)
    except Exception:
        # mp3/m4a and anything soundfile can't open: let librosa/ffmpeg handle it
        import librosa
        y, file_sr = librosa.load(str(path), sr=None, mono=False)
        data = np.atleast_2d(y).T.astype(np.float32)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] > 2:
        data = data[:, :2]
    if file_sr != sr:
        import librosa
        data = librosa.resample(data.T, orig_sr=file_sr, target_sr=sr, res_type="soxr_hq").T
    return np.ascontiguousarray(data, dtype=np.float32)


def save(path: str | Path, data: np.ndarray, sr: int = SR, subtype: str = "PCM_24") -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    if peak > 1.0:
        data = data / peak * 0.999
    sf.write(str(path), data, sr, subtype=subtype)


def mono(data: np.ndarray) -> np.ndarray:
    return data.mean(axis=1) if data.ndim == 2 else data


def rgb_waveform(data: np.ndarray, sr: int = SR, per_second: int = 100) -> dict:
    """rekordbox-style waveform: per bucket a peak level plus low / mid / high energy.

    Values are 0-255 so the JSON stays small. Lows draw red, mids green, highs blue.
    """
    y = mono(data).astype(np.float32)
    hop = int(round(sr / per_second))
    n = int(np.ceil(len(y) / hop))
    # peak per bucket
    pad = n * hop - len(y)
    yp = np.pad(np.abs(y), (0, max(0, pad)))[: n * hop].reshape(n, hop)
    peak = yp.max(axis=1)
    # band energies: split with filters, then RMS per bucket (cheap at any resolution)
    from scipy.signal import butter, sosfilt

    nyq = sr / 2
    filters = [butter(4, 250 / nyq, "lowpass", output="sos"),
               butter(4, [250 / nyq, 4000 / nyq], "bandpass", output="sos"),
               butter(4, 4000 / nyq, "highpass", output="sos")]
    out = []
    for sos in filters:
        band = sosfilt(sos, y).astype(np.float32)
        band = np.pad(band, (0, max(0, pad)))[: n * hop].reshape(n, hop)
        out.append(np.sqrt((band ** 2).mean(axis=1)))
    E = np.stack(out)[:, :n]
    if E.shape[1] < n:
        E = np.pad(E, ((0, 0), (0, n - E.shape[1])))
    # loudness-ish compression so quiet parts stay visible
    E = np.sqrt(E)
    E = E / (E.max(axis=1, keepdims=True) + 1e-9)
    peak = peak / (peak.max() + 1e-9)

    def q(a):
        return np.clip(np.round(a * 255), 0, 255).astype(np.uint8).tolist()

    return {"per_second": per_second, "peak": q(peak), "low": q(E[0]), "mid": q(E[1]), "high": q(E[2])}
