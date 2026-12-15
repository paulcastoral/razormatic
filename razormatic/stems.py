"""Stem separation with Demucs (htdemucs, 4 stems), run on the M2's GPU when it can."""
from __future__ import annotations

import logging
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("razormatic")

STEMS = ["drums", "bass", "vocals", "other"]
MODEL = "htdemucs"


def available() -> bool:
    try:
        import demucs  # noqa: F401
        return True
    except ImportError:
        return False


def separate(wav: Path, out_dir: Path, progress=lambda p, m: None) -> dict[str, Path]:
    """Split `wav` into drums / bass / vocals / other WAVs inside `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    from .analyze import _device

    devices = list(dict.fromkeys([_device(), "cpu"]))
    last = ""
    for dev in devices:
        cmd = [sys.executable, "-m", "demucs", "-n", MODEL, "-d", dev, "--float32", "-o", str(out_dir), str(wav)]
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
                    progress(int(m.group(1)) / 100, f"Splitting stems on {dev.upper()}")
                if buf.strip():
                    last = buf.strip()
                buf = ""
            else:
                buf += ch
        if proc.wait() == 0:
            src = out_dir / MODEL / wav.stem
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
