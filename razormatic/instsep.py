"""Instrument split with Meta's DeFormer: a mix (or the "other" stem) into up to 12 instrument families.

  drums · bass · vocals · piano · keys · guitar (electric) · acoustic (guitar) · horns (wind) ·
  strings · mallets (pitched percussion) · sitar · fx

Stems that come out silent are dropped (DeFormer routes a missing instrument's slot to near-silence),
and whatever none of the stems caught is kept as "other", so the lanes still add up to the song.

The weights are gated on Hugging Face (CC-BY-NC 4.0, non-commercial): request access once at
https://huggingface.co/facebook/DeFormer, then sign in on this Mac with `hf auth login`
(or drop deformer_m.pt / deformer_s.pt into ~/Razormatic/models). Runs in its own process,
on the M2's GPU when it can, the CPU otherwise.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("razormatic")

MODELS = Path.home() / "Razormatic" / "models"
REPO = "facebook/DeFormer"
SIZES = {"m": "deformer_m.pt", "s": "deformer_s.pt"}       # M: best (152M), S: faster (46M)
# DeFormer's slot -> our lane name, in lane order
LANES = {"drums": "drums", "bass": "bass", "vocals": "vocals", "piano": "piano", "keys": "keys",
         "e_guitar": "guitar", "ac_guitar": "acoustic", "wind": "horns", "strings": "strings",
         "pitched_perc": "mallets", "sitar": "sitar", "sfx": "fx"}
LABELS = {"guitar": "Guitar", "acoustic": "Acoustic gtr", "horns": "Horns & wind", "mallets": "Mallets",
          "fx": "FX", "keys": "Keys", "strings": "Strings", "sitar": "Sitar", "piano": "Piano"}
SILENT_DB = -42.0      # a stem this far below the input (RMS) is treated as empty
OTHER_DB = -30.0       # keep the left-over as "other" when it's at least this loud
GATED = ("DeFormer's weights are gated. Request access at https://huggingface.co/facebook/DeFormer, "
         "then run `hf auth login` in Terminal (or put deformer_m.pt in ~/Razormatic/models) and try again.")


def size() -> str:
    s = os.environ.get("RAZORMATIC_DEFORMER", "m").lower()
    return s if s in SIZES else "m"


def available() -> bool:
    try:
        import deformer  # noqa: F401
        return True
    except ImportError:
        return False


def checkpoint(progress=lambda p, m: None) -> Path:
    """The local checkpoint, downloaded with the user's Hugging Face sign-in the first time."""
    name = SIZES[size()]
    local = MODELS / name
    if local.exists():
        return local
    MODELS.mkdir(parents=True, exist_ok=True)
    try:
        from huggingface_hub import hf_hub_download
    except ImportError as e:
        raise RuntimeError(GATED) from e
    progress(0.0, f"Downloading DeFormer ({name}, once)")
    try:
        return Path(hf_hub_download(REPO, name, local_dir=str(MODELS)))
    except Exception as e:     # gated / not signed in / no access yet
        msg = str(e)
        if any(k in msg for k in ("401", "403", "gated", "restricted", "authenticated", "Unauthorized")):
            raise RuntimeError(GATED) from e
        raise


def run(wav: Path, out_dir: Path, progress=lambda p, m: None, drop: tuple = ()) -> dict[str, Path]:
    """Split `wav`; returns {lane name: wav} in out_dir. `drop`: lanes not to keep (e.g. drums / bass /
    vocals when splitting the "other" stem, where they'd only be bleed)."""
    if not available():
        raise RuntimeError("DeFormer isn't installed. Run `uv sync` in the Razormatic folder.")
    ck = checkpoint(progress)
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "razormatic.instsep", str(ck), str(wav), str(out_dir), ",".join(drop)]
    log.info("running %s", " ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    last, result = "", None
    assert proc.stdout
    for line in proc.stdout:
        line = line.strip()
        m = re.match(r"PROGRESS ([\d.]+) (.*)", line)
        if m:
            progress(float(m.group(1)), m.group(2))
        elif line.startswith("RESULT "):
            result = json.loads(line[7:])
        elif line:
            last = line
    if proc.wait() != 0 or result is None:
        raise RuntimeError(f"Instrument split failed: {last}")
    return {k: Path(v) for k, v in result.items()}


# ------------------------------------------------------------ the worker process
def _worker(ck: str, wav: str, out_dir: str, drop: str) -> None:
    import numpy as np
    import soundfile as sf
    import torch

    from deformer import Separator, load_model

    def say(p, m):
        print(f"PROGRESS {p:.3f} {m}", flush=True)

    x, sr = sf.read(wav, dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, 1)
    mix = torch.from_numpy(np.ascontiguousarray(x.T))
    devs = (["mps"] if torch.backends.mps.is_available() else []) + (["cuda"] if torch.cuda.is_available() else []) + ["cpu"]
    out, err = None, ""
    for dev in devs:
        try:
            model = load_model(ck, device=dev)
            sep = Separator(model, overlap=0.5, batch_size=1)
            seg = model.cfg.segment_samples
            n = int(round(mix.shape[-1] * model.cfg.sample_rate / sr))
            total = max(1, len(sep._window_starts(max(n, seg))))
            done = [0]

            def tick(*_):
                done[0] += 1
                say(min(0.97, done[0] / total * 0.97), f"Splitting instruments on {dev.upper()} · DeFormer")
            h = model.register_forward_hook(tick)
            out = sep.separate(mix, sr)
            h.remove()
            break
        except Exception as e:      # an op MPS can't do: fall back to the CPU
            err = f"{type(e).__name__}: {e}"
            print(f"{dev} failed: {err}", flush=True)
            out = None
    if out is None:
        raise SystemExit(f"DeFormer failed: {err}")
    say(0.98, "Writing instrument stems")
    dropped = set(filter(None, drop.split(",")))
    ref = float(np.sqrt(np.mean(x ** 2))) + 1e-9
    db = lambda a: 20 * np.log10(float(np.sqrt(np.mean(a ** 2))) / ref + 1e-12)
    files, total_sum = {}, np.zeros_like(x)
    for slot, lane in LANES.items():
        if slot not in out:
            continue
        y = out[slot].numpy().T.astype(np.float32)
        total_sum += y
        if lane in dropped or db(y) < SILENT_DB:
            continue
        f = Path(out_dir) / f"{lane}.wav"
        sf.write(str(f), y, sr, subtype="FLOAT")
        files[lane] = str(f)
    rest = x - total_sum
    if "other" not in dropped and db(rest) > OTHER_DB:
        f = Path(out_dir) / "other.wav"
        sf.write(str(f), rest.astype(np.float32), sr, subtype="FLOAT")
        files["other"] = str(f)
    print("RESULT " + json.dumps(files), flush=True)


if __name__ == "__main__":
    _worker(*sys.argv[1:5])
