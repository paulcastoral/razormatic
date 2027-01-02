"""Stem separation with Meta's Stem Fission (MIT license).

  v1-Small  444M params, ~1.8 GB weights, ~4 GB VRAM (bf16). Fast, on-device friendly.
  v1-Large  1034M params, ~4.1 GB weights, ~7 GB VRAM (bf16). Highest quality.

Separates a track into four stereo float32 stems: vocals, drums, bass, other.
Weights download once into PyTorch's hub cache (~/.cache/torch/hub/checkpoints).
Each job runs in its own process, so a crash or memory spike can't take the app down.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("razormatic")

STEMS = ("drums", "bass", "vocals", "other")
LABELS = {
    "v1-Small": "Stem Fission Small",
    "v1-Large": "Stem Fission Large",
}
DEFAULT_QUALITY = {
    "v1-Small": "medium",
    "v1-Large": "highest",
}


def available() -> bool:
    try:
        import stem_fission  # noqa: F401
        return True
    except ImportError:
        return False


def _run(
    wav: Path,
    out_dir: Path,
    progress=lambda p, m: None,
    model: str = "v1-Small",
    quality: str | None = None,
) -> dict[str, Path]:
    """Run Stem Fission on `wav` in a subprocess; returns {stem_name: wav_path} in `out_dir`."""
    if model not in LABELS:
        raise ValueError(f"Unknown Stem Fission model: {model}")
    if not available():
        raise RuntimeError("stem-fission isn't installed. Run `uv sync` in the Razormatic folder.")
    out_dir.mkdir(parents=True, exist_ok=True)
    label = LABELS[model]
    q = quality or DEFAULT_QUALITY[model]
    cmd = [sys.executable, "-m", "razormatic.fissionsep", model, q, str(wav), str(out_dir)]
    log.info("running %s", " ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    buf, last, result = "", "", None
    downloading = False
    assert proc.stdout
    while True:
        ch = proc.stdout.read(1)
        if not ch:
            break
        if ch in "\r\n":
            line = buf.strip()
            buf = ""
            if not line:
                continue
            if line.startswith("RESULT "):
                result = json.loads(line[7:])
                continue
            if line.startswith("PROGRESS "):
                parts = line.split(" ", 2)
                if len(parts) == 3:
                    try:
                        progress(min(1.0, max(0.0, float(parts[1]))), parts[2])
                        continue
                    except ValueError:
                        pass
            if "Downloading" in line or "download" in line.lower():
                downloading = True
            m = re.search(r"(\d+)%\|", line)
            if m:
                pct = int(m.group(1)) / 100
                if downloading and pct < 1:
                    progress(0.02 + 0.08 * pct, f"Downloading {label} model (once)")
                else:
                    downloading = False
            last = line
        else:
            buf += ch
    if proc.wait() != 0 or result is None:
        raise RuntimeError(f"Stem Fission failed: {last}")
    files = {s: Path(p) for s, p in result.items() if Path(p).exists()}
    if not files:
        raise RuntimeError("Stem Fission made no stems")
    progress(1.0, "Separated")
    return files


def _estimate_chunks(samples: int, sr: int, overlap: int, extend_edges: bool) -> int:
    """Match StemSeparator._separate_song chunk count for accurate progress reporting."""
    from stem_fission.pipeline import CHUNK_LENGTH
    from stem_fission.separator import SAMPLE_RATE

    n = int(round(samples * SAMPLE_RATE / sr)) if sr != SAMPLE_RATE else samples
    hop = CHUNK_LENGTH // overlap
    margin = CHUNK_LENGTH - hop
    padding = margin if extend_edges and n > 2 * margin else 0
    if extend_edges:
        return len(range(0, padding + n, hop))
    last = max(0, n - CHUNK_LENGTH)
    return len(range(0, last, hop)) + 1


def _child(model: str, quality: str, wav: str, out_dir: str) -> None:
    """Runs inside the subprocess."""
    import numpy as np
    import soundfile as sf
    import torch
    from stem_fission import StemSeparator

    from .analyze import _device

    label = LABELS.get(model, model)
    data, sr = sf.read(wav, dtype="float32", always_2d=True)
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] > 2:
        data = data[:, :2]
    waveform = torch.from_numpy(np.ascontiguousarray(data.T))  # [channels, samples]

    devices = list(dict.fromkeys([_device(), "cpu"]))
    last_err: Exception | None = None
    out = Path(out_dir)

    for dev in devices:
        try:
            dtype = torch.bfloat16 if dev in ("cuda", "mps") else torch.float32
            print(f"PROGRESS 0.05 Loading {label} on {dev.upper()} ({'bf16' if dtype == torch.bfloat16 else 'fp32'})", flush=True)
            sep = StemSeparator.from_pretrained(model, quality=quality, device=dev, dtype=dtype)
            total_chunks = max(1, _estimate_chunks(waveform.shape[1], sr, sep.overlap, sep.extend_edges))
            orig_chunk = sep._separate_chunk
            done = 0

            def _chunk_with_progress(chunk):
                nonlocal done
                res = orig_chunk(chunk)
                done += 1
                p = 0.1 + 0.85 * min(1.0, done / total_chunks)
                print(f"PROGRESS {p:.4f} Splitting stems on {dev.upper()} · {label} ({done}/{total_chunks})", flush=True)
                return res

            sep._separate_chunk = _chunk_with_progress
            stems = sep.separate(waveform, sr)
            files: dict[str, str] = {}
            for s in STEMS:
                if s in stems:
                    dest = out / f"{s}.wav"
                    sf.write(str(dest), stems[s].cpu().numpy().T, sr, subtype="FLOAT")
                    files[s] = str(dest)
            print("RESULT " + json.dumps(files), flush=True)
            return
        except Exception as e:
            last_err = e
            print(f"Stem Fission on {dev} failed: {e}", flush=True)
            if dev == "cpu":
                break
            try:
                if dev == "mps" and hasattr(torch, "mps"):
                    torch.mps.empty_cache()
                elif dev == "cuda" and torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
    raise SystemExit(f"Stem Fission failed: {last_err}")


if __name__ == "__main__":
    _child(*sys.argv[1:5])


def run(
    wav: Path,
    out_dir: Path,
    progress=lambda p, m: None,
    model: str = "v1-Small",
    quality: str | None = None,
) -> dict[str, Path]:
    """One heavy model at a time (see heavy.py): waits for any other split or labeling to finish."""
    from . import heavy
    with heavy.LOCK:
        return _run(wav, out_dir, progress, model=model, quality=quality)
