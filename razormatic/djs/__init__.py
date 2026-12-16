"""Pioneer DJS-1000: write Razormatic's 16 pads straight to a USB stick as a ready-to-load project.

format.py reads and writes the project files. How each pad is played (mode, Master Tempo)
comes from the pad layout in pads.py; this module only turns that into what the stick needs.
A Loop pad that lasts a clean number of bars gets that bar count in its sidecar, so the DJS
works its tempo out exactly; any other pad gets the song's BPM.
"""
from __future__ import annotations

import re

from .format import MODES, SAMPLER_DIR, build_project, parse, serialize, usb_roots, write_usb  # noqa: F401

APP_FOLDER = "Razormatic"          # Samples/Razormatic/<project>/ on the stick
MAX_SECONDS = 64.0                 # DJS-1000 per-pad limit
CLEAN_BARS = (0.25, 0.5, 1, 2, 4, 8, 16, 32)


def clean_bars(seconds: float, bpm: float, tolerance: float = 0.015) -> float | None:
    """The bar count if the length is a clean 1/4 … 32 bars at this tempo (within 1.5 %), else None."""
    if not bpm or seconds <= 0:
        return None
    bars = seconds * bpm / 240.0
    best = min(CLEAN_BARS, key=lambda b: abs(b - bars))
    return float(best) if abs(best - bars) <= best * tolerance else None


def stick_pad(pad: int, settings: dict, seconds: float, bpm: float) -> dict:
    """What the stick gets for one pad, from its layout settings: mode, Master Tempo, bars."""
    mode = settings.get("mode") if settings.get("mode") in MODES else "One-Shot"
    stretch = "MT" if settings.get("master_tempo") else "Off"
    bars = clean_bars(seconds, bpm) if mode == "Loop" else None
    return {"pad": pad, "mode": mode, "stretch": stretch, "bars": bars}


def project_name(name: str) -> str:
    """A file name the DJS (FAT32) is happy with: no / \\ : * ? " < > |, at most 32 characters."""
    s = re.sub(r'[\\/:*?"<>|]+', " ", name)
    s = re.sub(r"\s+", " ", s).strip(" .")
    return (s or "Razormatic")[:32].strip()
