"""The instrument split on a rented GPU (Modal), so the Mac stays free.

This one file is both:
  * the Modal app: a container with PyTorch, DeFormer and its weights built in (checked against
    Meta's SHA-256), running on an L40S at half precision, several windows at a time; and
  * the client Razormatic calls: deploys the app the first time (a few minutes, once), sends the
    audio up as FLAC, gets the stems back as FLAC, then writes the lanes exactly like a local
    split (instsep.write_stems).

Needs Modal set up on this Mac (`modal setup`, once). Cost is per second of GPU time: an L40S is
about $2/hour, so a whole song is a few cents. RAZORMATIC_MODAL_GPU picks another GPU (A10G, L4,
A100, H100).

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
GPU = os.environ.get("RAZORMATIC_MODAL_GPU", "L40S")
REPO = "facebook/DeFormer"
MIRRORS = ("TechnoBaptist/DeFormer",)
WEIGHTS = {   # Meta's files and their SHA-256 (the same as instsep.SHA256; a test keeps them in step)
    "deformer_s.pt": "b29e871046261030f0d8a589d7d5f6db57b5779897cd9c0c4ede0c9f18dd2718",
    "deformer_m.pt": "71e7349625f591af13ecfb2a6dee3411f80609be7066bb278826ef0952d6f7ae",
}
OVERLAP = 0.5       # on a GPU the extra windows are cheap: Meta's own setting
BATCH = 4           # windows at once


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
)
app = modal.App(APP, image=image)


@app.function(gpu=GPU, timeout=1800, scaledown_window=120)
def split(flac: bytes, size: str = "s"):
    """FLAC in; yields ("progress", done, total) as it goes, then ("result", {slot: FLAC bytes}, sr)."""
    import numpy as np
    import soundfile as sf
    import torch

    from deformer import Separator, load_model

    x, sr = sf.read(io.BytesIO(flac), dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, 1)
    model = load_model(f"/models/deformer_{size}.pt", device="cuda")
    sep = Separator(model, overlap=OVERLAP, batch_size=BATCH)
    seg = model.cfg.segment_samples
    n = int(round(x.shape[0] * model.cfg.sample_rate / sr))
    total = max(1, len(sep._window_starts(max(n, seg))))
    done = [0]
    updates = []
    model.register_forward_hook(lambda *_: (done.__setitem__(0, done[0] + BATCH), updates.append(min(done[0], total))))

    # the separation runs in a thread so progress can be sent while it works
    import threading
    box = {}
    th = threading.Thread(target=lambda: box.update(out=sep.separate(torch.from_numpy(np.ascontiguousarray(x.T)), sr)))
    th.start()
    sent = 0
    while th.is_alive():
        th.join(1.0)
        if updates and updates[-1] != sent:
            sent = updates[-1]
            yield ("progress", sent, total)
    if "out" not in box:
        raise RuntimeError("DeFormer failed on the GPU")
    stems = {}
    for slot, y in box["out"].items():
        buf = io.BytesIO()
        sf.write(buf, y.numpy().T.astype(np.float32), sr, format="FLAC", subtype="PCM_24")
        stems[slot] = buf.getvalue()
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


def _function(progress):
    """The deployed split function, deploying the app the first time (or after an update)."""
    from modal.exception import NotFoundError
    try:
        fn = modal.Function.from_name(APP, "split")
        fn.hydrate()
        return fn
    except NotFoundError:
        pass
    progress(0.02, "Setting up the cloud GPU (first time only: building the image, a few minutes)")
    r = subprocess.run([sys.executable, "-m", "modal", "deploy", str(Path(__file__).resolve())],
                       capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise RuntimeError("Couldn't set up the cloud GPU: " + " ".join(tail))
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
            progress(0.05 + 0.85 * done / total, f"Splitting instruments on a cloud {GPU} · window {done} of {total}")
        elif msg[0] == "result":
            _, stems, out_sr = msg
    if stems is None:
        raise RuntimeError("The cloud GPU didn't send the stems back")
    progress(0.93, "Writing instrument stems")
    arrays = {slot: sf.read(io.BytesIO(b), dtype="float32", always_2d=True)[0] for slot, b in stems.items()}
    return instsep.write_stems(x, out_sr, arrays, out_dir, drop)
