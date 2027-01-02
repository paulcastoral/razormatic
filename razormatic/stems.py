"""Stem separation: Meta's Stem Fission (default) with Demucs fallback and 6-stem / DeFormer options.

  fast       Stem Fission v1-Small  4 stems, fast on-device (falls back to Demucs htdemucs)
  clean      Stem Fission v1-Large  4 stems, highest quality (falls back to Demucs htdemucs_ft)
  demucs     htdemucs               4 stems (legacy basic Demucs)
  demucs_ft  htdemucs_ft            4 stems, fine-tuned Demucs (4 specialist passes)
  six        htdemucs_6s            6 stems: adds guitar and piano
  inst       DeFormer               up to 12 instrument families (piano, keys, guitar, horns, strings ...), see instsep.py
"""
from __future__ import annotations

import logging
import re
import subprocess
import sys
from pathlib import Path

from . import fissionsep

log = logging.getLogger("razormatic")

STEMS = ["drums", "bass", "vocals", "guitar", "acoustic", "piano", "keys", "horns", "strings", "mallets",
         "sitar", "fx", "other"]   # lane order
QUALITY = {
    "fast": ("v1-Small", "Stem Fission Small"),
    "clean": ("v1-Large", "Stem Fission Large"),
    "fission_cloud": ("v1-Large (Modal)", "Stem Fission Large (Modal H100)"),
    "demucs": ("htdemucs", "Demucs"),
    "demucs_ft": ("htdemucs_ft", "Demucs fine-tuned"),
    "six": ("htdemucs_6s", "Demucs 6-stem"),
    "inst": ("deformer", "DeFormer 12 instruments"),
}
FISSION_FALLBACK = {"fast": "demucs", "clean": "demucs_ft"}


def demucs_available() -> bool:
    try:
        import demucs  # noqa: F401
        return True
    except ImportError:
        return False


def available() -> bool:
    return fissionsep.available() or demucs_available()


def _separate(wav: Path, out_dir: Path, progress=lambda p, m: None, quality: str = "fast") -> dict[str, Path]:
    """Split `wav` into stem WAVs (drums / bass / vocals / other, plus guitar / piano for "six") in `out_dir`."""
    if quality == "inst":
        from . import cloudsep               # only ever on the cloud GPU: it's too heavy for the Mac
        return cloudsep.run(wav, out_dir, progress)
    if quality == "fission_cloud":
        from . import cloudfission           # full Meta Stem Fission v1-Large (4 studio stems) on Modal
        return cloudfission.run(wav, out_dir, progress, model="v1-Large", quality="highest")
    if quality in FISSION_FALLBACK:
        if fissionsep.available():
            model, _ = QUALITY[quality]
            return fissionsep._run(wav, out_dir, progress, model=model)
        fallback = FISSION_FALLBACK[quality]
        log.info("stem-fission isn't installed; falling back to %s", QUALITY[fallback][1])
        quality = fallback
    model, label = QUALITY.get(quality, QUALITY["demucs"])
    out_dir.mkdir(parents=True, exist_ok=True)
    bag = 4 if quality == "demucs_ft" else 1  # the fine-tuned model runs four passes, one per stem
    done = 0
    from .analyze import _device

    devices = list(dict.fromkeys([_device(), "cpu"]))
    last = ""
    for dev in devices:
        cmd = [sys.executable, "-m", "demucs", "-n", model, "-d", dev, "--float32", "-o", str(out_dir), str(wav)]
        log.info("running %s", " ".join(cmd))
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        buf = ""
        assert proc.stdout
        while True:
            ch = proc.stdout.read(1)
            if not ch:
                break
            if ch in "\r\n":
                m = re.search(r"(\d+)%\|", buf)
                if m:
                    pct = int(m.group(1))
                    if pct == 100:
                        done = min(bag - 1, done + 1) if bag > 1 else done
                    part = f" · pass {min(done + 1, bag)} of {bag}" if bag > 1 else ""
                    progress(min(1.0, (done + pct / 100) / bag), f"Splitting stems on {dev.upper()} · {label}{part}")
                if buf.strip():
                    last = buf.strip()
                buf = ""
            else:
                buf += ch
        if proc.wait() == 0:
            src = out_dir / model / wav.stem
            files = {}
            for s in STEMS:
                f = src / f"{s}.wav"
                if f.exists():
                    dest = out_dir / f"{s}.wav"
                    f.replace(dest)
                    files[s] = dest
            return files
        log.warning("demucs on %s failed: %s", dev, last)
    raise RuntimeError(f"Stem split failed: {last}")


def separate(wav: Path, out_dir: Path, progress=lambda p, m: None, quality: str = "fast") -> dict[str, Path]:
    """One heavy model at a time (see heavy.py): waits for any other split or labeling to finish."""
    from . import heavy
    with heavy.LOCK:
        return _separate(wav, out_dir, progress, quality)
