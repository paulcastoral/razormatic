"""A rework project: a folder holding the source, analysis, warped audio and stems."""
from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path

import numpy as np

from . import audio, stems as stems_mod
from .analyze import analyze
from .warp import warp_to_grid

HOME = Path.home() / "Razormatic"
PROJECTS = HOME / "projects"


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return (s or "track")[:40]


class Project:
    def __init__(self, folder: Path):
        self.dir = Path(folder)
        self.meta_path = self.dir / "project.json"
        self.meta = json.loads(self.meta_path.read_text()) if self.meta_path.exists() else {}

    # ---------------------------------------------------------------- basics
    @property
    def id(self) -> str:
        return self.dir.name

    def save(self) -> None:
        self.meta["updated"] = time.time()
        self.meta_path.write_text(json.dumps(self.meta, indent=1))

    def path(self, *parts) -> Path:
        return self.dir.joinpath(*parts)

    @classmethod
    def create(cls, src_file: Path, original_name: str) -> "Project":
        pid = f"{slug(Path(original_name).stem)}-{uuid.uuid4().hex[:6]}"
        folder = PROJECTS / pid
        folder.mkdir(parents=True)
        dest = folder / ("source" + Path(original_name).suffix.lower())
        shutil.copyfile(src_file, dest)
        p = cls(folder)
        p.meta = {"id": pid, "name": Path(original_name).stem, "source": dest.name, "created": time.time(), "stage": "new"}
        p.save()
        return p

    @classmethod
    def get(cls, pid: str) -> "Project":
        folder = PROJECTS / pid
        if not (folder / "project.json").exists() or "/" in pid or ".." in pid:
            raise KeyError(pid)
        return cls(folder)

    @classmethod
    def all(cls) -> list[dict]:
        if not PROJECTS.exists():
            return []
        out = []
        for d in PROJECTS.iterdir():
            if (d / "project.json").exists():
                m = json.loads((d / "project.json").read_text())
                out.append({k: m.get(k) for k in ("id", "name", "stage", "updated")})
        return sorted(out, key=lambda m: m.get("updated") or 0, reverse=True)

    def summary(self) -> dict:
        m = dict(self.meta)
        m["files"] = sorted(f.name for f in self.dir.glob("*.wav")) + sorted("stems/" + f.name for f in self.path("stems").glob("*.wav"))
        return m

    # ---------------------------------------------------------------- steps
    def run_analysis(self, progress=lambda p, m: None) -> None:
        progress(0.01, "Reading the file")
        src = self.path(self.meta["source"])
        data = audio.load(src)
        # a WAV copy at 44.1k for playback and Beat This!
        wav = self.path("source.wav") if src.suffix != ".wav" else self.path("source_44k.wav")
        audio.save(wav, data)
        a = analyze(str(wav), data, progress=lambda p, msg: progress(0.05 + p * 0.8, msg))
        progress(0.9, "Drawing the waveform")
        (self.path("wave_source.json")).write_text(json.dumps(audio.rgb_waveform(data, per_second=400)))  # fine detail for grid checking
        self.meta["analysis"] = a.to_dict()
        self.meta["grid"] = {"bpm": a.bpm_grid, "bar1": a.bar1, "key": a.keys[0]["camelot"] if a.keys else None, "mode": "fixed"}
        self.meta["stage"] = "analyzed"
        self.save()
        progress(1.0, "Analysis done")

    def playback_source(self) -> Path:
        for name in ("source_44k.wav", "source.wav"):
            if self.path(name).exists():
                return self.path(name)
        return self.path(self.meta["source"])

    def run_process(self, do_stems: bool = True, progress=lambda p, m: None) -> None:
        a, g = self.meta["analysis"], self.meta["grid"]
        progress(0.01, "Loading")
        data = audio.load(self.playback_source())
        if g.get("mode", "fixed") == "fixed":
            progress(0.05, "Warping to a fixed grid")
            r = warp_to_grid(data, a["beats"], a["bpm_detected"], g["bpm"], g["bar1"])
            warped, bar1, engine = r.audio, r.bar1, r.engine
        else:
            warped, bar1, engine = data, g["bar1"], "none (keep the feel)"
        audio.save(self.path("warped.wav"), warped)
        self.meta["out"] = {"bpm": g["bpm"], "bar1": round(bar1, 4), "key": g.get("key"), "warp_engine": engine,
                            "duration": len(warped) / audio.SR, "mode": g.get("mode", "fixed"), "stems": []}
        (self.path("wave_mix.json")).write_text(json.dumps(audio.rgb_waveform(warped)))
        self.save()
        progress(0.2, "Warped")
        if do_stems and stems_mod.available():
            files = stems_mod.separate(self.path("warped.wav"), self.path("stems"),
                                       progress=lambda p, m: progress(0.2 + p * 0.7, m))
            progress(0.92, "Drawing stem waveforms")
            for name, f in files.items():
                (self.path("stems", f"wave_{name}.json")).write_text(json.dumps(audio.rgb_waveform(audio.load(f))))
            self.meta["out"]["stems"] = [s for s in stems_mod.STEMS if s in files]
        elif do_stems:
            self.meta["out"]["stems_note"] = "Demucs isn't installed, so the track stays as one lane."
        self.meta["stage"] = "ready"
        self.save()
        progress(1.0, "Ready")

    def lane_files(self) -> dict[str, Path]:
        out = self.meta.get("out", {})
        if out.get("stems"):
            return {s: self.path("stems", f"{s}.wav") for s in out["stems"]}
        return {"mix": self.path("warped.wav")}

    def render(self, lanes: dict, progress=lambda p, m: None) -> Path:
        """Mix the lanes down with their gain / mute / solo settings."""
        files = self.lane_files()
        solo = [n for n, s in lanes.items() if s.get("solo")]
        mix = None
        for i, (name, f) in enumerate(files.items()):
            st = lanes.get(name, {})
            on = (name in solo) if solo else not st.get("mute")
            progress(0.1 + 0.8 * i / len(files), f"Mixing {name}")
            if not on:
                continue
            d = audio.load(f) * float(10 ** (st.get("gain_db", 0) / 20))
            if mix is None:
                mix = d
            else:
                n = max(len(mix), len(d))
                mix = np.pad(mix, ((0, n - len(mix)), (0, 0))) + np.pad(d, ((0, n - len(d)), (0, 0)))
        if mix is None:
            mix = np.zeros((audio.SR, 2), dtype=np.float32)
        out = self.path("exports", f"{self.meta['name']} (Razor Rework).wav")
        audio.save(out, mix)
        progress(1.0, "Rendered")
        return out
