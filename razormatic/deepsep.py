"""Split a stem deeper with the audio-separator package (UVR community models):

  "drums":  a drum stem  -> kick, snare, toms, hats, ride, crash  (MDX23C DrumSep)
  "vocals": a vocal stem -> lead and backing vocals              (MelBand RoFormer karaoke)

Models download once (a few hundred MB each) into ~/Razormatic/models.
Each job runs in its own process, so a crash or the memory it uses can't take the app down.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("razormatic")

MODELS = Path.home() / "Razormatic" / "models"

# name -> (model file, {separator's stem name: our lane name}, label)
JOBS = {
    "drums": ("MDX23C-DrumSep-aufr33-jarredou.ckpt", {"kick": "kick", "snare": "snare", "toms": "toms",
                                                      "hh": "hats", "ride": "ride", "crash": "crash"},
              "DrumSep · kick / snare / toms / hats / ride / crash"),
    "vocals": ("mel_band_roformer_karaoke_aufr33_viperx_sdr_10.1956.ckpt",
               {"vocals": "lead", "instrumental": "backing"}, "MelBand RoFormer karaoke · lead / backing"),
}
DEEPER = {"drums": "drums", "vocals": "vocals", "other": "inst"}     # which lanes can be split deeper, and with what


def available() -> bool:
    try:
        import audio_separator  # noqa: F401
        return True
    except ImportError:
        return False


def _stem_of(filename: str) -> str | None:
    """audio-separator names files like 'song_(Kick)_Model.wav'."""
    m = re.search(r"_\(([^)]+)\)", filename)
    return m.group(1).lower() if m else None


def _run(job: str, wav: Path, out_dir: Path, progress=lambda p, m: None) -> dict[str, Path]:
    """Run one job on `wav`; returns {lane name: wav file} in out_dir."""
    if job not in JOBS:
        raise ValueError(f"Unknown separation {job}")
    if not available():
        raise RuntimeError("audio-separator isn't installed. Run `uv sync` in the Razormatic folder.")
    model, names, label = JOBS[job]
    out_dir.mkdir(parents=True, exist_ok=True)
    MODELS.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "razormatic.deepsep", job, str(wav), str(out_dir)]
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
            if "Downloading" in line or "download" in line.lower():
                downloading = True
            m = re.search(r"(\d+)%\|", line)
            if m:
                pct = int(m.group(1)) / 100
                if downloading and pct < 1:
                    progress(0.02 + 0.08 * pct, f"Downloading the {label.split(' ·')[0]} model (once)")
                else:
                    downloading = False
                    progress(0.1 + 0.85 * pct, f"Separating · {label}")
            last = line
        else:
            buf += ch
    if proc.wait() != 0 or result is None:
        raise RuntimeError(f"Separation failed: {last}")
    files = {}
    for f in result:
        stem = _stem_of(Path(f).name)
        lane = names.get(stem or "")
        if lane:
            dest = out_dir / f"{lane}.wav"
            Path(f).replace(dest)
            files[lane] = dest
    for f in result:                   # anything we didn't keep
        Path(f).unlink(missing_ok=True)
    if not files:
        raise RuntimeError("Separation made no stems")
    progress(1.0, "Separated")
    return files


def _child(job: str, wav: str, out_dir: str) -> None:
    """Runs inside the subprocess."""
    import torch
    from audio_separator.separator import Separator

    model = JOBS[job][0]
    sep = Separator(model_file_dir=str(MODELS), output_dir=out_dir, output_format="WAV",
                    normalization_threshold=1.0,     # only turned down if it would clip: stems keep their level
                    use_soundfile=True, log_level=logging.INFO)
    sep.load_model(model_filename=model)
    outs = sep.separate(wav)
    outs = [str(Path(out_dir) / Path(o).name) if not Path(o).is_absolute() else o for o in outs]
    print("RESULT " + json.dumps(outs), flush=True)
    del torch


if __name__ == "__main__":
    _child(*sys.argv[1:4])


def run(job: str, wav: Path, out_dir: Path, progress=lambda p, m: None) -> dict[str, Path]:
    """One heavy model at a time (see heavy.py): waits for any other split or labeling to finish."""
    from . import heavy
    with heavy.LOCK:
        return _run(job, wav, out_dir, progress)
