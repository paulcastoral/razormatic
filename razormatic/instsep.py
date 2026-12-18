"""Instrument split with Meta's DeFormer: a mix (or the "other" stem) into up to 12 instrument families.

  drums · bass · vocals · piano · keys · guitar (electric) · acoustic (guitar) · horns (wind) ·
  strings · mallets (pitched percussion) · sitar · fx

Stems that come out silent are dropped (DeFormer routes a missing instrument's slot to near-silence),
and whatever none of the stems caught is kept as "other", so the lanes still add up to the song.

The weights (CC-BY-NC 4.0, non-commercial) download from Meta's Hugging Face repo the first time,
or an exact copy of it if Meta's is gated again, checked against Meta's SHA-256 either way (or drop
deformer_s.pt / deformer_m.pt into ~/Razormatic/models). Runs in its own process, on the M2's
GPU when it can, the CPU otherwise.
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
# While Meta's approval is pending: an exact copy of Meta's files (same CC-BY-NC 4.0 license,
# not gated). Whatever it serves is checked against Meta's own SHA-256s below before it's used.
MIRRORS = ("TechnoBaptist/DeFormer",)
SHA256 = {   # from facebook/DeFormer's file listing
    "deformer_m.pt": "71e7349625f591af13ecfb2a6dee3411f80609be7066bb278826ef0952d6f7ae",
    "deformer_s.pt": "b29e871046261030f0d8a589d7d5f6db57b5779897cd9c0c4ede0c9f18dd2718",
    "deformer_paper.pt": "817259d48fdd71925e966dde29cfc5a0f018b7733fe054d60080de37d0ad8b81",
    "deformer_paper_adv.pt": "5e7c18ff9bf9c1b5e515fb752f804f79cd1b717744fa0323ab06a58f7609ae98",
}
SIZES = {"m": "deformer_m.pt", "s": "deformer_s.pt"}       # S: 46M, ~3x faster; M: 152M, a little cleaner
OVERLAP = 0.25        # windows overlap a quarter (Meta's default is half: ~40% more windows, same seams)
# DeFormer's slot -> our lane name, in lane order
LANES = {"drums": "drums", "bass": "bass", "vocals": "vocals", "piano": "piano", "keys": "keys",
         "e_guitar": "guitar", "ac_guitar": "acoustic", "wind": "horns", "strings": "strings",
         "pitched_perc": "mallets", "sitar": "sitar", "sfx": "fx"}
LABELS = {"guitar": "Guitar", "acoustic": "Acoustic gtr", "horns": "Horns & wind", "mallets": "Mallets",
          "fx": "FX", "keys": "Keys", "strings": "Strings", "sitar": "Sitar", "piano": "Piano"}
SILENT_DB = -42.0      # a stem this far below the input (RMS) is treated as empty
OTHER_DB = -30.0       # keep the left-over as "other" when it's at least this loud
PAGE = "https://huggingface.co/facebook/DeFormer"
LOGIN = "`uv run hf auth login` in Terminal, from the Razormatic folder"
# the three ways the download is refused, each with the one step that's missing
NOT_SIGNED_IN = (f"This Mac isn't signed in to Hugging Face. Request access at {PAGE} if you haven't, "
                 f"then run {LOGIN} and paste a Read token from huggingface.co/settings/tokens. "
                 "(Or put deformer_s.pt in ~/Razormatic/models.)")
PENDING = (f"You're signed in, but Meta hasn't approved your DeFormer access yet. They review requests by hand; "
           f"once {PAGE} shows the files instead of the request form, try again.")
NO_REQUEST = (f"You're signed in, but this account hasn't been given DeFormer access. Request it at {PAGE}, "
              "then try again once it's approved.")
GATED = NOT_SIGNED_IN


def size() -> str:
    """DeFormer is heavy: a 4-second window is ~20 trillion operations for S and ~3x that for M.
    S is the default; RAZORMATIC_DEFORMER=m for the bigger one if you can wait."""
    s = os.environ.get("RAZORMATIC_DEFORMER", "s").lower()
    return s if s in SIZES else "s"


def available() -> bool:
    try:
        import deformer  # noqa: F401
        return True
    except ImportError:
        return False


def sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def checkpoint(progress=lambda p, m: None) -> Path:
    """The local checkpoint, downloaded the first time: from Meta if your access is through,
    otherwise from an exact copy, checked against Meta's fingerprint either way."""
    name = SIZES[size()]
    local = MODELS / name
    if local.exists():
        return local
    MODELS.mkdir(parents=True, exist_ok=True)
    try:
        from huggingface_hub import hf_hub_download
    except ImportError as e:
        raise RuntimeError(NOT_SIGNED_IN) from e
    refused = None
    for repo in (REPO, *MIRRORS):
        progress(0.0, f"Downloading DeFormer ({name}, once){'' if repo == REPO else ' from a copy of Meta’s files'}")
        try:
            path = Path(hf_hub_download(repo, name, local_dir=str(MODELS)))
        except Exception as e:     # gated / not signed in / no access yet: try the copy
            msg = str(e)
            if any(k in msg for k in ("401", "403", "gated", "restricted", "authenticated", "Unauthorized", "awaiting")):
                refused = refused or msg
                log.info("DeFormer: %s refused (%s), trying the next source", repo, msg[:80])
                continue
            raise
        progress(0.0, "Checking the download is Meta's file")
        if name in SHA256 and sha256(path) != SHA256[name]:
            path.unlink(missing_ok=True)
            log.warning("DeFormer: %s from %s doesn't match Meta's checksum; deleted", name, repo)
            continue
        log.info("DeFormer: %s from %s, checksum ok", name, repo)
        return path
    raise RuntimeError(why_refused(refused or "") if refused else
                       "Couldn't get a DeFormer checkpoint that matches Meta's (check the connection and try again).")


def why_refused(msg: str) -> str:
    """Which step is missing: signing in, Meta's approval, or the request itself."""
    try:
        from huggingface_hub import get_token
        signed_in = bool(get_token())
    except Exception:
        signed_in = False
    if not signed_in:
        return NOT_SIGNED_IN
    low = msg.lower()
    if "awaiting" in low or "pending" in low or "review" in low:
        return PENDING
    if "not in the authorized list" in low or "ask for access" in low or "403" in low:
        return NO_REQUEST
    return PENDING


def _run(wav: Path, out_dir: Path, progress=lambda p, m: None, drop: tuple = ()) -> dict[str, Path]:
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
    code = proc.wait()
    if code != 0 or result is None:
        if code in (-9, 137) or "MemoryError" in last:
            raise RuntimeError("The instrument split ran out of memory. Close other big apps (browsers, "
                               "Ableton) and try again.")
        raise RuntimeError(f"Instrument split failed: {last or f'exit code {code}'}")
    return {k: Path(v) for k, v in result.items()}


def write_stems(x, sr: int, stems: dict, out_dir: Path, drop) -> dict:
    """DeFormer's slots -> our lane files: silent ones dropped, the rest as "other".
    x: the input [n, 2]; stems: {slot: [n, 2]} at the same rate (from this Mac or the cloud)."""
    import numpy as np
    import soundfile as sf
    out_dir.mkdir(parents=True, exist_ok=True)
    dropped = set(filter(None, drop.split(","))) if isinstance(drop, str) else set(drop or ())
    ref = float(np.sqrt(np.mean(x ** 2))) + 1e-9
    db = lambda a: 20 * np.log10(float(np.sqrt(np.mean(a ** 2))) / ref + 1e-12)
    files, total_sum = {}, np.zeros_like(x)
    for slot, lane in LANES.items():
        if slot not in stems:
            continue
        y = np.asarray(stems[slot], dtype=np.float32)[: len(x)]
        if len(y) < len(x):
            y = np.pad(y, ((0, len(x) - len(y)), (0, 0)))
        total_sum += y
        if lane in dropped or db(y) < SILENT_DB:
            continue
        f = out_dir / f"{lane}.wav"
        sf.write(str(f), y, sr, subtype="FLOAT")
        files[lane] = f
    rest = x - total_sum
    if "other" not in dropped and db(rest) > OTHER_DB:
        f = out_dir / "other.wav"
        sf.write(str(f), rest.astype(np.float32), sr, subtype="FLOAT")
        files["other"] = f
    return files


# ------------------------------------------------------------ the worker process
ROW_BUDGET = 384 << 20       # bytes of a layer's widest temporary at once


def _bounded_layers(torch) -> None:
    """DeFormer carries 12 instrument slots, 512 wide, over every time-frequency cell of a
    4-second window: ~800 MB per copy, and its feed-forward and attention layers make 3-4x
    wider temporaries of that. On the GPUs it was made on that's fine; on a CPU or the M2
    it runs out of memory. Both kinds of layer treat each row on its own (the feed-forward
    each cell, the attention each band or frame), so running them a slice of rows at a time
    gives exactly the same result in a fraction of the memory."""
    from deformer.model import layers as L
    if getattr(L.ResidualMLP.forward, "_razormatic", False):
        return

    def rows_at_once(width: int, elem: int) -> int:
        return max(1, int(ROW_BUDGET // max(width * elem, 1)))

    def mlp_forward(self, x):
        flat = x.reshape(-1, x.shape[-1])
        hidden = self.mlp.in_proj.out_features if hasattr(self.mlp, "in_proj") else 4 * x.shape[-1]
        n = rows_at_once(hidden * 2, flat.element_size())
        if n >= flat.shape[0]:
            return x + self.mlp(self.norm(x))
        out = torch.empty_like(flat)
        for i in range(0, flat.shape[0], n):
            part = flat[i:i + n]
            out[i:i + n] = part + self.mlp(self.norm(part))
        return out.view(x.shape)

    def attn_forward(self, x):
        b, l, c = x.shape
        # per row: q, k, v (3c each token) plus the heads' l x l scores
        heads = getattr(self.attn, "num_heads", 8)
        per = l * c * 4 * x.element_size() + heads * l * l * x.element_size() * 2
        n = max(1, int(ROW_BUDGET // max(per, 1)))
        if n >= b:
            return x + self.attn(self.norm(x), self.ids)
        out = torch.empty_like(x)
        for i in range(0, b, n):
            part = x[i:i + n]
            out[i:i + n] = part + self.attn(self.norm(part), self.ids)
        return out

    mlp_forward._razormatic = True
    L.ResidualMLP.forward = mlp_forward
    L.ResidualAttention.forward = attn_forward

    # the decoder: one instrument at a time instead of all 12 folded into one batch
    import torch.nn.functional as F
    from deformer.model.blocks import PerSlotReadout
    from deformer.model.deformer import DeFormer
    batched = DeFormer.forward

    def lean_forward(self, mix, additivity_mask=None):
        if additivity_mask is not None or torch.is_grad_enabled():
            return batched(self, mix, additivity_mask)
        b, _, n = mix.shape
        spec = self._stft(F.pad(mix, (0, self.cfg.stft_padding())))
        with self._body_autocast(spec):
            latent, levels = self._encode(spec)
            slots = self.bottleneck(latent)                       # [B, K, Fr, T, C]
            del latent
            stems = []
            for k in range(slots.shape[1]):
                x = slots[:, k].permute(0, 3, 1, 2)               # [B, C, Fr, T]
                for fusion, up, (skip, sizes, sizes_in) in zip(self.fusions, self.upsamplers, reversed(levels)):
                    x = fusion(x, skip)
                    x = up.slots[k](x, sizes, sizes_in) if isinstance(up, PerSlotReadout) else up(x, sizes, sizes_in)
                stems.append(self._istft(x, b)[..., :n])          # [B, 1, C, L]
                del x
        return torch.cat(stems, dim=1)

    DeFormer.forward = lean_forward


def _worker(ck: str, wav: str, out_dir: str, drop: str) -> None:
    import numpy as np
    import soundfile as sf
    import torch

    from deformer import Separator, load_model

    def say(p, m):
        print(f"PROGRESS {p:.3f} {m}", flush=True)

    _bounded_layers(torch)

    x, sr = sf.read(wav, dtype="float32", always_2d=True)
    if x.shape[1] == 1:
        x = np.repeat(x, 2, 1)
    mix = torch.from_numpy(np.ascontiguousarray(x.T))
    devs = (["mps"] if torch.backends.mps.is_available() else []) + (["cuda"] if torch.cuda.is_available() else []) + ["cpu"]
    out, err = None, ""
    for dev in devs:
        try:
            model = load_model(ck, device=dev)
            sep = Separator(model, overlap=OVERLAP, batch_size=1)
            seg = model.cfg.segment_samples
            n = int(round(mix.shape[-1] * model.cfg.sample_rate / sr))
            total = max(1, len(sep._window_starts(max(n, seg))))
            done, t0 = [0], [None]
            import time

            def tick(*_):
                done[0] += 1
                if t0[0] is None:
                    t0[0] = time.time()          # time from the end of the first window (the slow warm-up)
                    left = ""
                else:
                    per = (time.time() - t0[0]) / (done[0] - 1)
                    mins = per * (total - done[0]) / 60
                    left = f" · about {max(1, round(mins))} min left" if mins >= 0.75 else " · almost done"
                say(min(0.97, done[0] / total * 0.97),
                    f"Splitting instruments on {dev.upper()} · window {done[0]} of {total}{left}")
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
    files = write_stems(x, sr, {slot: out[slot].numpy().T for slot in out}, Path(out_dir), drop)
    print("RESULT " + json.dumps({k: str(v) for k, v in files.items()}), flush=True)


if __name__ == "__main__":
    _worker(*sys.argv[1:5])


def run(wav: Path, out_dir: Path, progress=lambda p, m: None, drop: tuple = ()) -> dict[str, Path]:
    """On the cloud GPU if that's the setting (Modal), else on this Mac, one heavy model at a
    time (see heavy.py): waits for any other split or labeling to finish."""
    from . import settings
    if settings.get("instruments_on") == "cloud":
        from . import cloudsep
        return cloudsep.run(wav, out_dir, progress, drop)
    from . import heavy
    with heavy.LOCK:
        return _run(wav, out_dir, progress, drop)
