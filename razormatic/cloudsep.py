"""The instrument split on a rented GPU (Modal), so the Mac stays free.

This one file is both:
  * the Modal app: a container with PyTorch, DeFormer and its weights built in (checked against
    Meta's SHA-256), running on an H100 at half precision, several windows at a time; and
  * the client Razormatic calls: deploys the app the first time (a few minutes, once), sends the
    audio up as FLAC, gets the stems back as FLAC, then writes the lanes exactly like a local
    split (instsep.write_stems).

Needs Modal set up on this Mac (`modal setup`, once). Cost is per second of GPU time: an H100 is
about $4.30/hour but quick, so a whole song is cents. RAZORMATIC_MODAL_GPU picks another GPU
(L40S, A100-80GB, H200 ...).

The container never imports the rest of Razormatic: everything it needs is in this file.
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import modal

APP = "razormatic-deformer"
GPU = os.environ.get("RAZORMATIC_MODAL_GPU", "H100")
REPO = "facebook/DeFormer"
MIRRORS = ("TechnoBaptist/DeFormer",)
WEIGHTS = {   # Meta's files and their SHA-256 (the same as instsep.SHA256; a test keeps them in step)
    "deformer_s.pt": "b29e871046261030f0d8a589d7d5f6db57b5779897cd9c0c4ede0c9f18dd2718",
    "deformer_m.pt": "71e7349625f591af13ecfb2a6dee3411f80609be7066bb278826ef0952d6f7ae",
}
OVERLAP = 0.5       # on a GPU the extra windows are cheap: Meta's own setting
# windows at once: the 80 GB cards take 4 (sliced, ~5 GB a window), the 44-48 GB ones 2
BATCH = 4 if GPU.upper().split("-")[0].split(":")[0] in ("H100", "H200", "B200", "A100") else 2
GPU_ROW_BUDGET = 2 << 30   # bigger slices than on the Mac (instsep.ROW_BUDGET): GPUs have room


def _fetch_weights():
    """Run once while the image is built: the weights go into the image, checked."""
    import hashlib

    from huggingface_hub import hf_hub_download
    os.makedirs("/models", exist_ok=True)
    for name, sha in WEIGHTS.items():
        for repo in (REPO, *MIRRORS):
            try:
                p = hf_hub_download(repo, name, local_dir="/models")
            except Exception as e:
                print(f"{repo}: {e}")
                continue
            h = hashlib.sha256()
            with open(p, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            if h.hexdigest() == sha:
                break
            os.remove(p)
        else:
            raise RuntimeError(f"Couldn't get {name} matching Meta's checksum")


image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("git", "libsndfile1")
    .pip_install("torch>=2.6", "numpy", "soundfile", "huggingface_hub>=0.34",
                 "git+https://github.com/facebookresearch/DeFormer")
    .run_function(_fetch_weights)
    .env({"PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
          "RAZORMATIC_MODAL_GPU": GPU})       # so the container picks the batch size for its own GPU
    .add_local_python_source("razormatic")      # the same memory slicing as on the Mac (instsep)
)
app = modal.App(APP, image=image)


@app.function(gpu=GPU, timeout=1800, scaledown_window=180, max_containers=4)
def split(flac: bytes, size: str = "s"):
    """FLAC in; yields ("progress", done, total) as it goes, then ("result", {slot: FLAC bytes}, sr).
    A failure comes back as ("error", text) with the real reason."""
    yield from separate(flac, f"/models/deformer_{size}.pt", "cuda", BATCH)


def separate(flac: bytes, checkpoint: str, device: str, batch: int):
    """The work itself, apart from Modal so it can be tested anywhere (a tiny model on a CPU)."""
    import threading
    import traceback

    import numpy as np
    import soundfile as sf
    import torch

    from deformer import Separator, load_model

    x, sr = sf.read(io.BytesIO(flac), dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, 1)
    # DeFormer as Meta ships it holds ~10 GB per window; sliced, it's the same result in far less
    from razormatic import instsep
    instsep.ROW_BUDGET = GPU_ROW_BUDGET if device == "cuda" else instsep.ROW_BUDGET
    instsep._bounded_layers(torch)
    model = load_model(checkpoint, device=device)
    sep = Separator(model, overlap=OVERLAP, batch_size=batch)
    seg = model.cfg.segment_samples
    n = int(round(x.shape[0] * model.cfg.sample_rate / sr))
    total = max(1, -(-len(sep._window_starts(max(n, seg))) // batch))     # batches, not windows
    done = [0]

    def count(module, args, output):      # must return None: a forward hook's return value
        done[0] += 1                        # replaces the model's output

    model.register_forward_hook(count)
    box = {}

    def work():
        try:
            box["out"] = sep.separate(torch.from_numpy(np.ascontiguousarray(x.T)), sr)
        except Exception:
            box["error"] = traceback.format_exc()

    th = threading.Thread(target=work)      # in a thread, so progress can be sent while it works
    th.start()
    sent = 0
    while th.is_alive():
        th.join(1.0)
        if done[0] != sent:
            sent = done[0]
            yield ("progress", min(sent, total), total)
    if "out" not in box:
        yield ("error", box.get("error", "DeFormer stopped without a result"))
        return
    stems = {}
    for slot, y in box["out"].items():
        y = y.float().cpu().numpy().T.astype(np.float32)
        gain = max(1.0, float(np.max(np.abs(y))) if y.size else 1.0)   # FLAC can't hold > 1.0: scale for the trip
        buf = io.BytesIO()
        sf.write(buf, y / gain, sr, format="FLAC", subtype="PCM_24")
        stems[slot] = (buf.getvalue(), gain)
    yield ("result", stems, sr)


# ------------------------------------------------------------ the client (runs in Razormatic)
def available() -> tuple[bool, str]:
    """Is Modal installed and signed in on this Mac?"""
    try:
        import modal.config
        cfg = modal.config.config
        if cfg.get("token_id") or os.environ.get("MODAL_TOKEN_ID"):
            return True, ""
        return False, "Modal isn't signed in on this Mac: run `uv run modal setup` in the Razormatic folder."
    except Exception as e:
        return False, f"Modal isn't installed ({e}). Run `uv sync` in the Razormatic folder."


def code_version() -> str:
    """A fingerprint of what runs on Modal (this file, instsep.py and the GPU): when it changes, the app
    is redeployed."""
    import hashlib
    h = hashlib.sha256(Path(__file__).read_bytes())
    h.update((Path(__file__).parent / "instsep.py").read_bytes())
    h.update(GPU.encode())                   # a different GPU is a different deployment
    return h.hexdigest()[:16]


def _function(progress):
    """The deployed split function, deploying the app the first time and after an update."""
    from modal.exception import NotFoundError

    from . import settings
    current = settings.get("cloud_deployed") == code_version()
    if current:
        try:
            fn = modal.Function.from_name(APP, "split")
            fn.hydrate()
            return fn
        except NotFoundError:
            pass
    progress(0.02, "Setting up the cloud GPU (first time, or after an update: a few minutes)")
    r = subprocess.run([sys.executable, "-m", "modal", "deploy", str(Path(__file__).resolve())],
                       capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise RuntimeError("Couldn't set up the cloud GPU: " + " ".join(tail))
    settings.update(cloud_deployed=code_version())
    fn = modal.Function.from_name(APP, "split")
    fn.hydrate()
    return fn


def run(wav: Path, out_dir: Path, progress=lambda p, m: None, drop: tuple = ()) -> dict[str, Path]:
    """Split `wav` on Modal; the same files and lane names as instsep.run."""
    import numpy as np
    import soundfile as sf

    from . import instsep
    ok, why = available()
    if not ok:
        raise RuntimeError(why)
    x, sr = sf.read(str(wav), dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, 1)
    buf = io.BytesIO()
    sf.write(buf, x, sr, format="FLAC", subtype="PCM_24")
    fn = _function(progress)
    progress(0.03, f"Sending the audio to the cloud GPU ({len(buf.getvalue()) / 1e6:.0f} MB)")
    stems, out_sr = None, sr
    for msg in fn.remote_gen(buf.getvalue(), instsep.size()):
        if msg[0] == "progress":
            _, done, total = msg
            progress(0.05 + 0.85 * done / total, f"Splitting instruments on a cloud {GPU} · {done} of {total}")
        elif msg[0] == "result":
            _, stems, out_sr = msg
        elif msg[0] == "error":
            last = [l for l in msg[1].strip().splitlines() if l.strip()][-1:]
            raise RuntimeError(f"DeFormer failed on the cloud GPU: {last[0] if last else msg[1]}\n\n{msg[1][-1500:]}")
    if stems is None:
        raise RuntimeError("The cloud GPU didn't send the stems back")
    progress(0.93, "Writing instrument stems")
    arrays = {}
    for slot, v in stems.items():
        data, gain = v if isinstance(v, (tuple, list)) else (v, 1.0)
        arrays[slot] = sf.read(io.BytesIO(data), dtype="float32", always_2d=True)[0] * gain
    return instsep.write_stems(x, out_sr, arrays, out_dir, drop)
