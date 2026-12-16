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
from . import sampler as smp
from . import steps as steps_mod
from .warp import warp_to_grid

HOME = Path.home() / "Razormatic"
PROJECTS = HOME / "projects"


_RENDER_CACHE: dict = {}


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return (s or "track")[:40]


class SamplerMixin:
    """Grabbing ranges from lanes, editing them, pads and kits."""

    def samples(self) -> dict:
        return self.meta.setdefault("samples", {})

    def pads(self) -> list:
        p = self.meta.setdefault("pads", [None] * 16)
        if len(p) < 16:
            p.extend([None] * (16 - len(p)))
        return p

    def grab(self, lane: str, t0: float, t1: float, name: str | None = None) -> dict:
        files = self.lane_files()
        if lane not in files:
            raise KeyError(f"no lane {lane}")
        t0, t1 = sorted((max(0.0, float(t0)), float(t1)))
        if t1 - t0 < 0.01:
            raise ValueError("Selection is too short")
        import soundfile as sf

        info = sf.info(str(files[lane]))
        a, b = int(t0 * info.samplerate), int(min(t1, info.duration) * info.samplerate)
        raw, _ = sf.read(str(files[lane]), start=a, stop=b, dtype="float32", always_2d=True)
        if raw.shape[1] == 1:
            raw = np.repeat(raw, 2, axis=1)
        sid = uuid.uuid4().hex[:8]
        o = self.meta["out"]
        per = 60 / o["bpm"]
        bar = lambda t: (t - o["bar1"]) / (4 * per) + 1
        label = f"{'Full track' if lane == 'mix' else lane.capitalize()} · bars {bar(t0):.2f}–{bar(t1):.2f}"
        audio.save(self.path("samples", f"{sid}.wav"), raw)
        pitch = smp.detect_pitch(raw)
        s = {"id": sid, "name": name or f"{self.meta['name']} {lane} {bar(t0):.1f}", "lane": lane,
             "t0": round(t0, 6), "t1": round(t1, 6), "label": label, "duration": round(len(raw) / audio.SR, 4),
             "pitch": pitch, "params": {}, "created": time.time()}
        self.samples()[sid] = s
        self.save()
        return s

    def extract(self, sid: str, a: float, b: float) -> dict:
        """A new sample from part of an existing one (a, b in seconds inside the grab).

        It's grabbed fresh from the same lane, so it's full quality, and it keeps the
        original's sound settings (pitch, mode, tone, envelope) but not its trim.
        """
        src = self.samples()[sid]
        a, b = sorted((max(0.0, float(a)), min(float(b), src["duration"])))
        new = self.grab(src["lane"], src["t0"] + a, src["t0"] + b)
        new["params"] = {k: v for k, v in src["params"].items() if k not in ("start", "end")}
        new["name"] = f"{src['name']} cut"
        new["from"] = sid
        self.save()
        return new

    def sample_raw(self, sid: str) -> np.ndarray:
        if sid not in self.samples():
            raise KeyError(sid)
        return audio.load(self.path("samples", f"{sid}.wav"))

    def update_sample(self, sid: str, params: dict | None = None, name: str | None = None) -> dict:
        s = self.samples()[sid]
        if params is not None:
            s["params"] = {k: v for k, v in params.items() if k in smp.DEFAULTS}
        if name:
            s["name"] = name
        self.save()
        return s

    def preview(self, sid: str) -> dict:
        s = self.samples()[sid]
        x = smp.render(self.sample_raw(sid), s["params"])
        out = self.path("samples", f"{sid}_preview.wav")
        audio.save(out, x)
        raw_wave = audio.rgb_waveform(self.sample_raw(sid), per_second=400)
        return {"sample": s, "rendered_seconds": round(len(x) / audio.SR, 6), "wave": raw_wave,
                "rendered_peak": audio.rgb_waveform(x, per_second=200)["peak"],
                "key_shift": smp.semitones_to_key((s.get("pitch") or {}).get("pc"), self.meta.get("out", {}).get("key"))}

    def slice_sample(self, sid: str, mode: str = "transient", division: int = 4) -> list:
        s = self.samples()[sid]
        p = smp.settings(s["params"])
        raw = self.sample_raw(sid)
        a = p["start"] or 0.0
        b = p["end"] or len(raw) / audio.SR
        seg = raw[int(a * audio.SR): int(b * audio.SR)]
        o = self.meta["out"]
        # where the song grid falls inside this segment, so grid slices land on beats
        seg_start = s["t0"] + a
        offset = (o["bar1"] - seg_start)
        pts = smp.slice_points(seg, mode, o["bpm"], int(division), grid_offset=offset)
        ends = pts[1:] + [b - a]
        pads = self.pads()
        for i in range(16):
            pads[i] = None
        for i, (st, en) in enumerate(zip(pts, ends)):
            params = dict(s["params"], start=round(a + st, 6), end=round(a + en, 6))
            pads[i] = {"sid": sid, "params": params, "name": f"{s['name']} {i + 1:02d}"}
        self.save()
        return pads

    def assign_pad(self, i: int, sid: str | None) -> list:
        pads = self.pads()
        if sid is None:
            pads[i] = None
        else:
            s = self.samples()[sid]
            pads[i] = {"sid": sid, "params": dict(s["params"]), "name": s["name"]}
        self.save()
        return pads

    def pad_audio(self, i: int) -> Path:
        pad = self.pads()[i]
        if not pad:
            raise KeyError(f"pad {i + 1} is empty")
        x = smp.render(self.sample_raw(pad["sid"]), pad["params"])
        out = self.path("samples", f"pad_{i + 1:02d}.wav")
        audio.save(out, x)
        return out

    def save_sample_to_bank(self, sid: str) -> str:
        s = self.samples()[sid]
        return str(smp.save_to_bank(smp.render(self.sample_raw(sid), s["params"]), s["name"]))

    def export_kit(self, name: str | None = None) -> str:
        pads = []
        for pad in self.pads():
            pads.append((pad["name"], smp.render(self.sample_raw(pad["sid"]), pad["params"])) if pad else None)
        if not any(pads):
            raise ValueError("All 16 pads are empty")
        return str(smp.export_kit(pads, name or f"{self.meta['name']} kit"))

    # ---------------------------------------------------------------- samples lane
    def clips(self) -> list:
        return self.meta.setdefault("clips", [])

    def add_clip(self, sid: str, at: float, repeats: int = 1, gain_db: float = 0.0) -> dict:
        if sid not in self.samples():
            raise KeyError(sid)
        c = {"id": uuid.uuid4().hex[:8], "sid": sid, "at": round(max(0.0, float(at)), 6),
             "repeats": max(1, int(repeats)), "gain_db": float(gain_db)}
        self.clips().append(c)
        self.save()
        return c

    def update_clip(self, cid: str, **kw) -> dict:
        c = next(c for c in self.clips() if c["id"] == cid)
        if "at" in kw:
            c["at"] = round(max(0.0, float(kw["at"])), 6)
        if "repeats" in kw:
            c["repeats"] = max(1, min(256, int(kw["repeats"])))
        if "gain_db" in kw:
            c["gain_db"] = float(kw["gain_db"])
        self.save()
        return c

    def delete_clip(self, cid: str) -> None:
        self.meta["clips"] = [c for c in self.clips() if c["id"] != cid]
        self.save()

    def rendered_sample(self, sid: str, params: dict | None = None) -> np.ndarray:
        """Rendered sample (or a pad's slice of it, given its params), cached until the settings change."""
        params = params if params is not None else self.samples()[sid]["params"]
        key = (self.id, sid, json.dumps(params, sort_keys=True))
        if key not in _RENDER_CACHE:
            if len(_RENDER_CACHE) > 64:
                _RENDER_CACHE.clear()
            _RENDER_CACHE[key] = smp.render(self.sample_raw(sid), params)
        return _RENDER_CACHE[key]

    def sample_lane_audio(self) -> np.ndarray | None:
        """The samples lane as one buffer the length of the track (None when empty)."""
        clips = [c for c in self.clips() if c["sid"] in self.samples()]
        if not clips:
            return None
        n = int(round(self.meta["out"]["duration"] * audio.SR))
        lane = np.zeros((n, 2), dtype=np.float32)
        for c in clips:
            x = self.rendered_sample(c["sid"]) * float(10 ** (c.get("gain_db", 0) / 20))
            for r in range(c.get("repeats", 1)):
                a = int(round(c["at"] * audio.SR)) + r * len(x)
                if a >= n:
                    break
                m = min(len(x), n - a)
                lane[a:a + m] += x[:m]
        return lane

    def delete_sample(self, sid: str) -> None:
        self.samples().pop(sid, None)
        pads = self.pads()
        for i, p in enumerate(pads):
            if p and p["sid"] == sid:
                pads[i] = None
        self.meta["clips"] = [c for c in self.clips() if c["sid"] != sid]
        for lane in self.step_lanes():
            lane["rows"] = [r for r in lane["rows"] if r["sid"] != sid]
        for f in self.path("samples").glob(f"{sid}*.wav"):
            f.unlink()
        self.save()


class StepsMixin:
    """Drum step lanes (see steps.py). Each one plays as its own lane, named steps:<id>."""

    def step_lanes(self) -> list:
        return self.meta.setdefault("steps", [])

    def total_bars(self) -> int:
        o = self.meta["out"]
        return max(1, int(np.ceil((o["duration"] - o["bar1"]) / (240.0 / o["bpm"]) - 1e-6)))

    def step_lane(self, lid: str) -> dict:
        return next(l for l in self.step_lanes() if l["id"] == lid)

    def add_step_lane(self, name: str | None = None, patch: dict | None = None) -> dict:
        n = len(self.step_lanes()) + 1
        lane = steps_mod.new_lane(uuid.uuid4().hex[:8], name or f"Steps {n}", self.total_bars())
        if patch:
            lane = steps_mod.clean_lane(lane, patch, self.total_bars())
        self.step_lanes().append(lane)
        self.save()
        return lane

    def update_step_lane(self, lid: str, patch: dict) -> dict:
        lanes = self.step_lanes()
        i = next(i for i, l in enumerate(lanes) if l["id"] == lid)
        rows = patch.get("rows")
        if rows is not None and any(r.get("sid") not in self.samples() for r in rows):
            raise KeyError("no such sample")
        lanes[i] = steps_mod.clean_lane(lanes[i], patch, self.total_bars())
        self.save()
        return lanes[i]

    def delete_step_lane(self, lid: str) -> None:
        self.meta["steps"] = [l for l in self.step_lanes() if l["id"] != lid]
        self.save()

    def step_lane_audio(self, lid: str) -> np.ndarray | None:
        lane = self.step_lane(lid)
        o = self.meta["out"]

        def row_audio(r):
            return self.rendered_sample(r["sid"], r.get("params")) if r["sid"] in self.samples() else None

        return steps_mod.render_lane(lane, row_audio, o["bpm"], o["bar1"], o["duration"], audio.SR)

    def extra_lanes(self) -> dict:
        """Lanes made in the app (samples lane, step lanes): name -> audio, skipping empty ones."""
        out = {}
        lane = self.sample_lane_audio()
        if lane is not None:
            out["samples"] = lane
        for l in self.step_lanes():
            a = self.step_lane_audio(l["id"])
            if a is not None:
                out[f"steps:{l['id']}"] = a
        return out


class Project(SamplerMixin, StepsMixin):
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
            d = audio.load(f)
            if audio.eq_active(st):
                d, _ = audio.eq3(d, st)
            d = d * float(10 ** (st.get("gain_db", 0) / 20))
            if mix is None:
                mix = d
            else:
                n = max(len(mix), len(d))
                mix = np.pad(mix, ((0, n - len(mix)), (0, 0))) + np.pad(d, ((0, n - len(d)), (0, 0)))
        for name, lane in self.extra_lanes().items():
            st = lanes.get(name, {})
            if not ((name in solo) if solo else not st.get("mute")):
                continue
            progress(0.92, f"Mixing {name}")
            if audio.eq_active(st):
                lane, _ = audio.eq3(lane, st)
            lane = lane * float(10 ** (st.get("gain_db", 0) / 20))
            if mix is None:
                mix = lane
            else:
                n = max(len(mix), len(lane))
                mix = np.pad(mix, ((0, n - len(mix)), (0, 0))) + np.pad(lane, ((0, n - len(lane)), (0, 0)))
        if mix is None:
            mix = np.zeros((audio.SR, 2), dtype=np.float32)
        out = self.path("exports", f"{self.meta['name']} (Razor Rework).wav")
        audio.save(out, mix)
        progress(1.0, "Rendered")
        return out
