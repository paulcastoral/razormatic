"""Meta Stem Fission v1-Large (4 studio stems) on a rented GPU (Modal).

Runs on an H100 (or RAZORMATIC_MODAL_GPU) in bfloat16 at `highest` quality so your
Mac stays cool and free while getting full studio-grade 4-stem separation:
drums, bass, vocals, other.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import modal

APP = "razormatic-fission"
GPU = os.environ.get("RAZORMATIC_MODAL_GPU", "H100")
STEMS = ("drums", "bass", "vocals", "other")

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("git", "libsndfile1")
    .pip_install(
        "torch>=2.6",
        "torchaudio",
        "numpy",
        "soundfile",
        "git+https://github.com/facebookresearch/stem-fission",
    )
    .env({"PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"})
)
app = modal.App(APP, image=image)


@app.function(gpu=GPU, timeout=1800, scaledown_window=180, max_containers=4)
def split_fission(flac: bytes, model: str = "v1-Large", quality: str = "highest"):
    """FLAC in; yields ('progress', done, total), then ('result', {stem: (flac_bytes, gain)}, sr)."""
    import threading
    import traceback

    import numpy as np
    import soundfile as sf
    import torch
    from stem_fission import StemSeparator
    from stem_fission.pipeline import CHUNK_LENGTH
    from stem_fission.separator import SAMPLE_RATE

    x, sr = sf.read(io.BytesIO(flac), dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    elif x.shape[1] > 2:
        x = x[:, :2]
    waveform = torch.from_numpy(np.ascontiguousarray(x.T))

    sep = StemSeparator.from_pretrained(model, quality=quality, device="cuda", dtype=torch.bfloat16)
    n = int(round(x.shape[0] * SAMPLE_RATE / sr)) if sr != SAMPLE_RATE else x.shape[0]
    hop = CHUNK_LENGTH // sep.overlap
    margin = CHUNK_LENGTH - hop
    padding = margin if sep.extend_edges and n > 2 * margin else 0
    if sep.extend_edges:
        total = max(1, len(range(0, padding + n, hop)))
    else:
        total = max(1, len(range(0, max(0, n - CHUNK_LENGTH), hop)) + 1)

    done = [0]
    orig_chunk = sep._separate_chunk

    def _chunk_with_progress(chunk):
        res = orig_chunk(chunk)
        done[0] += 1
        return res

    sep._separate_chunk = _chunk_with_progress
    box: dict = {}

    def _work():
        try:
            box["out"] = sep.separate(waveform, sr)
        except Exception:
            box["error"] = traceback.format_exc()

    th = threading.Thread(target=_work)
    th.start()
    sent = 0
    while th.is_alive():
        th.join(0.5)
        if done[0] != sent:
            sent = done[0]
            yield ("progress", min(sent, total), total)

    if "out" not in box:
        yield ("error", box.get("error", "Stem Fission stopped without a result"))
        return

    stems_out: dict[str, tuple[bytes, float]] = {}
    for s in STEMS:
        if s in box["out"]:
            y = box["out"][s].float().cpu().numpy().T.astype(np.float32)
            gain = max(1.0, float(np.max(np.abs(y))) if y.size else 1.0)
            buf = io.BytesIO()
            sf.write(buf, y / gain, sr, format="FLAC", subtype="PCM_24")
            stems_out[s] = (buf.getvalue(), gain)
    yield ("result", stems_out, sr)


# ------------------------------------------------------------ client (runs in Razormatic)
def available() -> tuple[bool, str]:
    from . import cloudsep
    return cloudsep.available()


def code_version() -> str:
    import hashlib
    h = hashlib.sha256(Path(__file__).read_bytes())
    h.update(GPU.encode())
    return h.hexdigest()[:16]


def _function(progress):
    from modal.exception import NotFoundError
    from . import settings

    if settings.get("fission_cloud_deployed") == code_version():
        try:
            fn = modal.Function.from_name(APP, "split_fission")
            fn.hydrate()
            return fn
        except NotFoundError:
            pass
    progress(0.02, "Deploying Stem Fission v1-Large to Modal (first time only: a few min)")
    r = subprocess.run(
        [sys.executable, "-m", "modal", "deploy", str(Path(__file__).resolve())],
        capture_output=True,
        text=True,
        timeout=1800,
    )
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise RuntimeError("Couldn't deploy Stem Fission to Modal: " + " ".join(tail))
    settings.update(fission_cloud_deployed=code_version())
    fn = modal.Function.from_name(APP, "split_fission")
    fn.hydrate()
    return fn


def run(
    wav: Path,
    out_dir: Path,
    progress=lambda p, m: None,
    model: str = "v1-Large",
    quality: str = "highest",
) -> dict[str, Path]:
    """Split `wav` into 4 studio stems on Modal and write float32 WAVs to `out_dir`."""
    import numpy as np
    import soundfile as sf

    ok, why = available()
    if not ok:
        raise RuntimeError(why)

    x, sr = sf.read(str(wav), dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, axis=1)
    buf = io.BytesIO()
    sf.write(buf, x, sr, format="FLAC", subtype="PCM_24")

    fn = _function(progress)
    progress(0.04, f"Uploading audio to Modal {GPU} ({len(buf.getvalue()) / 1e6:.0f} MB)")

    stems_data, out_sr = None, sr
    for msg in fn.remote_gen(buf.getvalue(), model, quality):
        if msg[0] == "progress":
            _, done, total = msg
            progress(0.06 + 0.84 * (done / max(1, total)), f"Stem Fission {model} on {GPU} · {done}/{total}")
        elif msg[0] == "result":
            _, stems_data, out_sr = msg
        elif msg[0] == "error":
            last = [l for l in msg[1].strip().splitlines() if l.strip()][-1:]
            raise RuntimeError(f"Stem Fission failed on Modal: {last[0] if last else msg[1]}\n\n{msg[1][-1500:]}")

    if not stems_data:
        raise RuntimeError("Modal didn't return any stems")

    progress(0.93, "Writing studio stems")
    out_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}
    for s, (data, gain) in stems_data.items():
        y = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)[0] * gain
        dest = out_dir / f"{s}.wav"
        sf.write(str(dest), y, out_sr, subtype="FLOAT")
        files[s] = dest
    progress(1.0, "Studio stems ready")
    return files
