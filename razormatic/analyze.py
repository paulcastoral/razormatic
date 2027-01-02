"""Beats, downbeats, a fixed grid, tempo drift and key."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field, asdict

import numpy as np

from .audio import SR, mono

log = logging.getLogger("razormatic")

NOTES = ["C", "C♯", "D", "D♯", "E", "F", "F♯", "G", "G♯", "A", "A♯", "B"]
# Camelot numbers indexed by tonic pitch class
CAMELOT_MINOR = {9: 8, 4: 9, 11: 10, 6: 11, 1: 12, 8: 1, 3: 2, 10: 3, 5: 4, 0: 5, 7: 6, 2: 7}
CAMELOT_MAJOR = {0: 8, 7: 9, 2: 10, 9: 11, 4: 12, 11: 1, 6: 2, 1: 3, 8: 4, 3: 5, 10: 6, 5: 7}
# Krumhansl-Kessler key profiles
KK_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
KK_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


@dataclass
class Analysis:
    duration: float
    beats: list[float]
    downbeats: list[float]
    beat_engine: str
    bpm_detected: float          # straight-line fit through every beat
    bpm_grid: float              # suggested grid tempo (rounded)
    bar1: float                  # seconds, first downbeat
    drift: list[float] = field(default_factory=list)   # per bar: local BPM minus bpm_detected
    drift_max: float = 0.0
    keys: list[dict] = field(default_factory=list)      # top 3: camelot, name, confidence
    key_engine: str = "krumhansl"

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- beats

def _device() -> str:
    try:
        import torch
        if torch.backends.mps.is_available():
            return "mps"
        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "cpu"


def _phaseit_mel(y: np.ndarray) -> np.ndarray:
    """Dual-resolution 50 FPS log-mel spectrogram expected by alluja/PhaseIt."""
    import librosa

    sr, hop, n_mels, fmin, fmax = 22050, 441, 128, 30.0, 11000.0
    frame_rms = librosa.feature.rms(y=y, frame_length=2048, hop_length=hop)[0]
    active = frame_rms > (np.max(frame_rms) * 0.05) if len(frame_rms) else np.array([], dtype=bool)
    active_rms = float(np.sqrt(np.mean(frame_rms[active] ** 2) + 1e-12)) if np.any(active) else float(np.sqrt(np.mean(y ** 2) + 1e-12))
    target_rms = 10.0 ** (-14.0 / 20.0)
    y_norm = y * (target_rms / max(active_rms, 1e-6))

    m0 = librosa.feature.melspectrogram(y=y_norm, sr=sr, n_fft=2048, hop_length=hop, n_mels=n_mels, fmin=fmin, fmax=fmax, power=1.0)
    m1 = librosa.feature.melspectrogram(y=y_norm, sr=sr, n_fft=256, hop_length=hop, n_mels=n_mels, fmin=fmin, fmax=fmax, power=1.0)
    t = min(m0.shape[1], m1.shape[1])
    mel = np.stack([np.log1p(1000.0 * m0[:, :t]), np.log1p(1000.0 * m1[:, :t])], axis=0).astype(np.float32)
    return mel[None, ...]


_phaseit_sess = None


def _get_phaseit_session():
    global _phaseit_sess
    if _phaseit_sess is not None:
        return _phaseit_sess
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download

    try:
        onnx_path = hf_hub_download(repo_id="alluja/PhaseIt", filename="phaseit.onnx", revision="v1.0.0", local_files_only=True)
    except Exception:
        onnx_path = hf_hub_download(repo_id="alluja/PhaseIt", filename="phaseit.onnx", revision="v1.0.0")
    _phaseit_sess = ort.InferenceSession(onnx_path, providers=["CPUExecutionProvider"])
    return _phaseit_sess


def _phaseit_beats(data: np.ndarray, sr: int = SR) -> tuple[np.ndarray, np.ndarray]:
    """Run alluja/PhaseIt ONNX: phase_beat 0-crossings + downbeat_logit peaks."""
    import librosa
    from scipy.signal import find_peaks

    hop_sec = 441.0 / 22050.0
    y = mono(data)
    if sr != 22050:
        y = librosa.resample(y, orig_sr=sr, target_sr=22050)
    mel = _phaseit_mel(y)
    sess = _get_phaseit_session()
    outs = {o.name: np.asarray(v) for o, v in zip(sess.get_outputs(), sess.run(None, {sess.get_inputs()[0].name: mel}))}

    cos_v, sin_v = outs["phase_beat"][0][0], outs["phase_beat"][0][1]
    idx = np.where((sin_v[:-1] < 0) & (sin_v[1:] >= 0) & (cos_v[:-1] > 0))[0]
    beats = np.asarray(
        [(i + float(np.clip(-sin_v[i] / (sin_v[i + 1] - sin_v[i] + 1e-12), 0.0, 1.0))) * hop_sec for i in idx],
        dtype=float,
    )
    if len(beats) < 8:
        bpk, _ = find_peaks(outs["beat_logit"][0], height=0.0, distance=int(0.30 / hop_sec))
        beats = bpk * hop_sec

    dpk, _ = find_peaks(outs["downbeat_logit"][0], height=0.0, distance=int(1.2 / hop_sec))
    downbeats = dpk * hop_sec if len(dpk) else beats[::4]
    return beats, downbeats


def _beat_this_beats(path: str) -> tuple[np.ndarray, np.ndarray, str]:
    from beat_this.inference import File2Beats  # type: ignore

    last_err = None
    for dev in dict.fromkeys([_device(), "cpu"]):
        try:
            f2b = File2Beats(checkpoint_path="final0", device=dev, dbn=False)
            beats, downbeats = f2b(str(path))
            beats = np.asarray(beats, dtype=float)
            downbeats = np.asarray(downbeats, dtype=float)
            if len(beats) >= 8:
                return beats, downbeats, f"beat_this ({dev})"
        except Exception as e:  # MPS can fail on some ops; retry on CPU
            last_err = e
    raise RuntimeError(f"Beat This! failed: {last_err}")


BEAT_ENGINES = ("auto", "phaseit", "beat_this", "librosa")


def track_beats(path: str, data: np.ndarray, sr: int = SR, engine: str = "auto") -> tuple[np.ndarray, np.ndarray, str]:
    """Return (beats, downbeats, engine_label).

    engine: 'auto' (PhaseIt -> Beat This! -> librosa), 'phaseit', 'beat_this', or 'librosa'.
    Falls back down the chain if a chosen engine isn't installed or fails.
    """
    choice = engine if engine in BEAT_ENGINES else "auto"
    order = {
        "phaseit": ("phaseit", "beat_this", "librosa"),
        "beat_this": ("beat_this", "phaseit", "librosa"),
        "librosa": ("librosa",),
        "auto": ("phaseit", "beat_this", "librosa"),
    }[choice]

    for name in order:
        if name == "phaseit":
            try:
                beats, downbeats = _phaseit_beats(data, sr)
                if len(beats) >= 8:
                    return beats, downbeats, "phaseit (cpu)"
            except Exception as e:
                log.warning("PhaseIt failed (%s); falling back", e)
        elif name == "beat_this":
            try:
                return _beat_this_beats(path)
            except ImportError:
                log.info("Beat This! not installed; falling back")
            except Exception as e:
                log.warning("Beat This! failed (%s); falling back", e)
        elif name == "librosa":
            return _librosa_beats(data, sr) + ("librosa",)
    return _librosa_beats(data, sr) + ("librosa",)


def _librosa_beats(data: np.ndarray, sr: int) -> tuple[np.ndarray, np.ndarray]:
    import librosa

    y = mono(data)
    y22 = librosa.resample(y, orig_sr=sr, target_sr=22050)
    hop = 256
    onset = librosa.onset.onset_strength(y=y22, sr=22050, hop_length=hop)
    _, beat_frames = librosa.beat.beat_track(onset_envelope=onset, sr=22050, hop_length=hop, tightness=400)
    beats = librosa.frames_to_time(beat_frames, sr=22050, hop_length=hop)
    # downbeat phase: the beat in each group of 4 with the most low-end punch
    S = np.abs(librosa.stft(y22, n_fft=2048, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=22050, n_fft=2048)
    low = S[freqs < 150].sum(axis=0)
    idx = np.clip(beat_frames, 0, len(low) - 1)
    strength = low[idx]
    scores = [strength[p::4].mean() if len(strength[p::4]) else 0 for p in range(4)]
    phase = int(np.argmax(scores))
    downbeats = beats[phase::4]
    return beats, downbeats


def refine_beats(beats: np.ndarray, data: np.ndarray, sr: int = SR, window: float = 0.035) -> np.ndarray:
    """Snap each beat onto the nearest strong transient (sub-frame accuracy).

    Beat trackers work in ~10-20 ms frames; snapping to the attack makes the grid sit
    right on the kicks, which is what the warp needs.
    """
    import librosa

    hop = 64
    env = librosa.onset.onset_strength(y=mono(data), sr=sr, hop_length=hop, n_fft=1024, lag=1, max_size=1)
    times = librosa.frames_to_time(np.arange(len(env)), sr=sr, hop_length=hop)
    w = int(window * sr / hop)
    floor = np.median(env) * 2
    out = beats.copy()
    for i, b in enumerate(beats):
        c = int(round(b * sr / hop))
        lo, hi = max(0, c - w), min(len(env), c + w + 1)
        if hi <= lo:
            continue
        j = lo + int(np.argmax(env[lo:hi]))
        if env[j] > floor:
            out[i] = times[j]
    return out


# ---------------------------------------------------------------- grid

def beat_indices(beats: np.ndarray) -> np.ndarray:
    """Integer beat number for each detected beat, tolerant of missed beats."""
    if len(beats) < 2:
        return np.arange(len(beats))
    iv = np.diff(beats)
    period = float(np.median(iv))
    steps = np.maximum(1, np.round(iv / period)).astype(int)
    return np.concatenate([[0], np.cumsum(steps)])


def fit_grid(beats: np.ndarray) -> tuple[float, float]:
    """Least-squares straight line through the beats: (period seconds, offset)."""
    k = beat_indices(beats)
    A = np.vstack([k, np.ones_like(k)]).T.astype(float)
    period, offset = np.linalg.lstsq(A, beats, rcond=None)[0]
    return float(period), float(offset)


def suggest_bpm(bpm: float) -> float:
    """Round to a sensible grid tempo, and fold into a dance-music range."""
    while bpm < 78:
        bpm *= 2
    while bpm > 180:
        bpm /= 2
    for step in (1.0, 0.5):
        r = round(bpm / step) * step
        if abs(r - bpm) < 0.08:
            return round(r, 2)
    return round(bpm, 2)


def bar_drift(beats: np.ndarray, bpm_detected: float, beats_per_bar: int = 8) -> list[float]:
    """Local tempo per two-bar window, minus the overall tempo (smooths detector jitter)."""
    k = beat_indices(beats)
    out = []
    for start in range(0, int(k[-1]) - beats_per_bar + 1, beats_per_bar) if len(k) else []:
        m = (k >= start) & (k <= start + beats_per_bar)
        kk, bb = k[m], beats[m]
        if len(kk) >= 3 and kk[-1] > kk[0]:
            local = 60.0 * (kk[-1] - kk[0]) / (bb[-1] - bb[0])
            out.append(round(local - bpm_detected, 3))
        else:
            out.append(0.0)
    return out


# ---------------------------------------------------------------- key

def detect_key(data: np.ndarray, sr: int = SR) -> list[dict]:
    import librosa

    y = librosa.resample(mono(data), orig_sr=sr, target_sr=22050)
    # keep the tonal part, drop most of the drums
    y = librosa.effects.harmonic(y, margin=3.0)
    chroma = librosa.feature.chroma_cqt(y=y, sr=22050, hop_length=4096)
    prof = chroma.mean(axis=1)
    prof = prof / (prof.sum() + 1e-9)
    scores = []
    for tonic in range(12):
        for minor, tpl in ((False, KK_MAJOR), (True, KK_MINOR)):
            t = np.roll(tpl, tonic)
            r = float(np.corrcoef(prof, t)[0, 1])
            scores.append((r, tonic, minor))
    scores.sort(reverse=True)
    rs = np.array([s[0] for s in scores])
    w = np.exp((rs - rs.max()) * 12)
    w = w / w.sum()
    out = []
    for (r, tonic, minor), conf in list(zip(scores, w))[:3]:
        cam = f"{CAMELOT_MINOR[tonic]}A" if minor else f"{CAMELOT_MAJOR[tonic]}B"
        out.append({"camelot": cam, "name": f"{NOTES[tonic]} {'minor' if minor else 'major'}", "confidence": round(float(conf), 3)})
    # re-normalise the top three so they read as a share
    tot = sum(o["confidence"] for o in out) or 1
    for o in out:
        o["confidence"] = round(o["confidence"] / tot, 3)
    return out


# ---------------------------------------------------------------- all

def analyze(path: str, data: np.ndarray, sr: int = SR, engine: str = "auto", progress=lambda p, m: None) -> Analysis:
    progress(0.05, f"Tracking beats ({engine})")
    beats, downbeats, engine_used = track_beats(path, data, sr, engine=engine)
    beats = np.sort(beats)
    if len(beats) < 4:
        raise ValueError("Couldn't find a beat in this file (is it silent, very short, or without drums?)")
    progress(0.45, "Snapping beats to the transients")
    beats = refine_beats(beats, data, sr)
    downbeats = np.array([min(beats, key=lambda b: abs(b - d)) for d in downbeats]) if len(downbeats) else downbeats
    progress(0.55, "Fitting the grid")
    period, _ = fit_grid(beats)
    bpm_det = 60.0 / period
    bpm_grid = suggest_bpm(bpm_det)
    bar1 = float(downbeats[0]) if len(downbeats) else float(beats[0])
    # if the first beats were missed, step bar 1 back by whole bars onto the grid
    while bar1 - 4 * period >= max(0.0, beats[0] - 4 * period):
        bar1 -= 4 * period
    drift = bar_drift(beats, bpm_det)
    progress(0.7, "Reading the key")
    try:
        keys = detect_key(data, sr)
    except Exception as e:  # never block on key detection
        log.warning("key detection failed: %s", e)
        keys = []
    progress(1.0, "Done")
    return Analysis(
        duration=len(data) / sr,
        beats=[round(float(b), 4) for b in beats],
        downbeats=[round(float(b), 4) for b in downbeats],
        beat_engine=engine_used,
        bpm_detected=round(bpm_det, 3),
        bpm_grid=bpm_grid,
        bar1=round(bar1, 4),
        drift=drift,
        drift_max=round(float(np.max(np.abs(drift))) if drift else 0.0, 3),
        keys=keys,
    )
