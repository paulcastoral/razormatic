"""A rework project: a folder holding the source, analysis, warped audio and stems."""
from __future__ import annotations

import copy
import json
import logging
import threading
import os
import re
import shutil
import time
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf

from . import arrange, audio, stems as stems_mod
from .analyze import analyze
from . import sampler as smp
from . import steps as steps_mod
from . import deepsep
from . import harvest as harvest_mod
from . import riffs as riffs_mod
from . import labeler, library, sorter
from . import pads as pads_mod
from . import sections as sections_mod
from . import export as export_mod
from .warp import warp_to_grid
from .rebuild import RebuildMixin

log = logging.getLogger("razormatic")

HOME = Path.home() / "Razormatic"
PROJECTS = HOME / "projects"


_RENDER_CACHE: dict = {}
_SRC_CACHE: dict = {}   # lane audio from disk, kept in memory so edits are quick (oldest first)
_SRC_LOCK = threading.Lock()
SRC_CACHE_BYTES = 2_500_000_000      # room for a long song split into a dozen instruments


def _load_cached(path: Path) -> np.ndarray:
    key = (str(path), path.stat().st_mtime)
    with _SRC_LOCK:
        x = _SRC_CACHE.pop(key, None)
        if x is not None:
            _SRC_CACHE[key] = x                      # used just now: last to go
            return x
    x = audio.load(path)
    with _SRC_LOCK:
        for k in [k for k in _SRC_CACHE if k[0] == key[0]]:      # an older version of this file
            del _SRC_CACHE[k]
        while _SRC_CACHE and sum(v.nbytes for v in _SRC_CACHE.values()) + x.nbytes > SRC_CACHE_BYTES:
            del _SRC_CACHE[next(iter(_SRC_CACHE))]
        _SRC_CACHE[key] = x
    return x


# The open projects. Every request and job works on the same Project, so a long job (a split, tagging)
# that saves at the end can't write over what you did while it ran.
_OPEN: dict[str, "Project"] = {}
_OPEN_LOCK = threading.RLock()


def pad_ref(pad: dict) -> str:
    """A pad's sound, whichever pad it's on: its sample and slice. The library files pads under this,
    so putting something else on pad 3 doesn't replace what pad 3 added before. (padRef in app.js)"""
    pr = pad.get("params") or {}
    ms = lambda v: int(float(v or 0) * 1000 + 0.5)
    return f"{pad['sid']}-{ms(pr.get('start'))}-{ms(pr.get('end'))}"


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return (s or "track")[:40]


def instsep_labels() -> dict:
    from .instsep import LABELS
    return LABELS


class LibraryMixin:
    """Add to library: a sample, a pad's slice or a whole stem, labeled by CLAP and filed in the
    smart folder tree. Only what you add goes in (see library.py, labeler.py, sorter.py)."""

    def library_items(self) -> list[dict]:
        return library.for_project(self.id)

    def _lib_source(self, kind: str, ref: str) -> dict:
        """The audio file and metadata of the thing being added."""
        o = self.meta["out"]
        if kind == "stem":
            files = self.lane_files()
            if ref not in files:
                raise KeyError(f"No stem {ref}")
            return {"file": files[ref], "name": self.lane_label(ref) if ref != "mix" else "Full track",
                    "lane": ref, "seconds": None}
        if kind == "sample":
            sm = self.samples().get(ref)
            if not sm:
                raise KeyError(f"No sample {ref}")
            x, name, lane = self.rendered_sample(ref), sm["name"], sm.get("lane")
            if lane == "import":
                return {"file": self._lib_write(kind, ref, x), "name": name, "lane": lane,
                        "seconds": round(len(x) / audio.SR, 3), **self._import_meta(sm)}
        elif kind == "pad":
            i = int(ref)
            pad = self.pads()[i] if 0 <= i < 16 else None
            if not pad:
                raise KeyError(f"Pad {i + 1} is empty")
            ref = pad_ref(pad)
            sm = self.samples()[pad["sid"]]
            x, name, lane = self.rendered_sample(pad["sid"], pad["params"]), pad["name"], sm.get("lane")
            if lane == "import":
                return {"file": self._lib_write(kind, ref, x), "name": name, "lane": lane,
                        "seconds": round(len(x) / audio.SR, 3), **self._import_meta(sm)}
        else:
            raise ValueError(f"Can't add a {kind} to the library")
        return {"file": self._lib_write(kind, ref, x), "name": name, "lane": lane, "seconds": round(len(x) / audio.SR, 3)}

    def _lib_write(self, kind: str, ref: str, x) -> Path:
        # written in place each time (same file, so the library's hard link follows edits)
        f = self.path("library", f"{kind}_{ref}.wav")
        audio.save(f, x)
        return f

    def _import_meta(self, sm: dict) -> dict:
        """An imported file isn't from this song: its own name, tempo and key. A loop fitted to the
        song's tempo is at the song's tempo now; a one-shot has none."""
        o = self.meta["out"]
        loop = sm.get("loop") or {}
        stretched = (sm.get("params") or {}).get("stretch")
        bpm = (o.get("bpm") if stretched and stretched != 1 else loop.get("bpm")) if loop else None
        key = (sm.get("key") or {}).get("camelot") if isinstance(sm.get("key"), dict) else None
        return {"song": Path(sm.get("source") or sm["name"]).stem, "bpm": bpm, "key": key}

    def add_to_library(self, refs: list[dict], progress=lambda p, m: None) -> list[dict]:
        """refs: [{kind: sample|pad|stem, ref}]. Renders, labels (one CLAP run for all), files."""
        o = self.meta["out"]
        srcs = []
        for r in refs:
            src = self._lib_source(r["kind"], str(r["ref"]))
            ref = pad_ref(self.pads()[int(r["ref"])]) if r["kind"] == "pad" else str(r["ref"])
            srcs.append((r["kind"], ref, src))
        if labeler.available():
            labels = labeler.label([s["file"] for _, _, s in srcs], lambda p, m: progress(0.05 + 0.85 * p, m),
                                   stems=[sorter.stem_type(s["lane"]) for _, _, s in srcs])
        else:
            labels = [{"tags": [], "scores": {}} for _ in srcs]
        progress(0.92, "Filing into the library")
        out = []
        for (kind, ref, src), lab in zip(srcs, labels):
            iid = library.item_id(self.id, kind, ref)
            old = library.get(iid)
            lane = src["lane"]
            imported = lane == "import"
            tags_now = old["tags"] if old and old["tags"] != old["smart_tags"] else lab["tags"]
            item = {"id": iid, "kind": kind, "project": self.id, "song": src.get("song", self.meta.get("name")), "ref": ref,
                    "name": src["name"], "lane": lane,
                    "stem_type": sorter.folder_from_tags(tags_now) if imported else sorter.stem_type(lane),
                    "bpm": src["bpm"] if imported else o.get("bpm"),
                    "key": src["key"] if imported else o.get("key"), "camelot": src["key"] if imported else o.get("key"),
                    "seconds": src["seconds"] or round(sf.info(str(src["file"])).duration, 3),
                    "smart_tags": lab["tags"], "scores": lab["scores"],
                    # tags you've edited by hand survive a re-add; otherwise CLAP's
                    "tags": tags_now,
                    "file_path": str(src["file"]), "lib_path": old["lib_path"] if old else None}
            item["lib_path"] = sorter.route(item)
            out.append(library.put(item))
            self._remember_tags(kind, ref, item["tags"])
        self.save()
        progress(1.0, "Done")
        return out

    def _remember_tags(self, kind: str, ref: str, tags: list[str]) -> None:
        """Tags shown in the app live with the sample / pad / stem too."""
        if kind == "sample" and ref in self.samples():
            self.samples()[ref]["tags"] = tags
        elif kind == "pad":
            for pad in self.pads():
                if pad and pad_ref(pad) == ref:
                    pad["tags"] = tags
        elif kind == "stem":
            self.meta.setdefault("stem_tags", {})[ref] = tags

    def set_library_tags(self, iid: str, tags: list[str]) -> dict:
        it = library.get(iid)
        if not it or it["project"] != self.id:
            raise KeyError("Not in the library")
        tags = [t.strip() for t in tags if t and t.strip()]
        it["tags"] = list(dict.fromkeys(tags))
        if it.get("lane") == "import":             # no stem to go by: the tags say what it is
            it["stem_type"] = sorter.folder_from_tags(it["tags"])
        it["lib_path"] = sorter.route(it)          # the first tag is the folder: move the link
        it = library.put(it)
        self._remember_tags(it["kind"], it["ref"], it["tags"])
        self.save()
        return it

    def remove_from_library(self, iid: str) -> None:
        it = library.get(iid)
        if not it or it["project"] != self.id:
            raise KeyError("Not in the library")
        sorter.unlink(it["lib_path"])
        library.remove(iid)


class SamplerMixin:
    """Grabbing ranges from lanes, editing them, pads and kits."""

    def samples(self) -> dict:
        return self.meta.setdefault("samples", {})

    def pads(self) -> list:
        p = self.meta.setdefault("pads", [None] * 16)
        if len(p) < 16:
            p.extend([None] * (16 - len(p)))
        return p

    def grab(self, lane, t0: float, t1: float, name: str | None = None) -> dict:
        """A sample from a stretch of one lane, or of several lanes added together (lane as a list)."""
        lanes = [lane] if isinstance(lane, str) else list(dict.fromkeys(lane))
        if not lanes:
            raise KeyError("no lane")
        for ln in lanes:
            if ln not in self.lane_files() and ln != "mix":
                raise KeyError(f"no lane {ln}")
        lane = lanes[0]
        t0, t1 = sorted((max(0.0, float(t0)), float(t1)))
        if t1 - t0 < 0.01:
            raise ValueError("Selection is too short")
        a, b = int(t0 * audio.SR), int(t1 * audio.SR)
        parts = [(self.lane_array(ln) if ln in self.lane_files() else self.arranged_mix())[a:b] for ln in lanes]   # as arranged
        n = max(len(x) for x in parts)
        raw = np.zeros((n, 2), dtype=np.float32)
        for x in parts:
            raw[:len(x)] += x if x.ndim == 2 else x[:, None]
        if not len(raw):
            raise ValueError("Selection is past the end of the song")
        sid = uuid.uuid4().hex[:8]
        o = self.meta["out"]
        per = 60 / o["bpm"]
        bar = lambda t: (t - o["bar1"]) / (4 * per) + 1
        who = " + ".join(self.lane_label(ln) for ln in lanes)
        label = f"{who} · bars {bar(t0):.2f}–{bar(t1):.2f}"
        audio.save(self.path("samples", f"{sid}.wav"), raw)
        pitch = smp.detect_pitch(raw)
        what = " + ".join(self.lane_label(ln) if ln != "mix" else "full track" for ln in lanes)
        s = {"id": sid, "name": name or f"{self.meta['name']} {what}", "lane": lane,
             "t0": round(t0, 6), "t1": round(t1, 6), "label": label, "duration": round(len(raw) / audio.SR, 4),
             "pitch": pitch, "params": {}, "created": time.time()}
        if len(lanes) > 1:
            s["lanes"] = lanes
        self.samples()[sid] = s
        self.save()
        return s

    def extract(self, sid: str, a: float, b: float) -> dict:
        """A new sample from part of an existing one (a, b in seconds inside the grab).

        It's cut from the sample's own untouched audio (not the lane, which may have been edited,
        split or warped again since), and it keeps the original's sound settings (pitch, mode,
        tone, envelope) but not its trim.
        """
        src = self.samples()[sid]
        a, b = sorted((max(0.0, float(a)), min(float(b), src["duration"])))
        raw = self.sample_raw(sid)[int(a * audio.SR): int(b * audio.SR)]
        if len(raw) < 0.01 * audio.SR:
            raise ValueError("Selection is too short")
        nid = uuid.uuid4().hex[:8]
        audio.save(self.path("samples", f"{nid}.wav"), raw)
        new = {**copy.deepcopy(src), "id": nid, "from": sid, "name": f"{src['name']} cut",
               "t0": round(src["t0"] + a, 6), "t1": round(src["t0"] + b, 6), "duration": round(len(raw) / audio.SR, 4),
               "pitch": smp.detect_pitch(raw), "created": time.time(),
               "params": {k: v for k, v in src["params"].items() if k not in ("start", "end")}}
        new.pop("tags", None)
        o = self.meta["out"]
        if src["lane"] == "import":
            new["label"] = f"Cut from {src['name']}"
            if new.get("loop"):
                new["loop"] = {**new["loop"], "beats": None}       # same tempo, no longer the whole loop
        else:
            bar = lambda t: (t - o["bar1"]) / (240 / o["bpm"]) + 1
            who = " + ".join(self.lane_label(ln) for ln in src.get("lanes") or [src["lane"]])
            new["label"] = f"{who} · bars {bar(new['t0']):.2f}–{bar(new['t1']):.2f}"
        self.samples()[nid] = new
        self.save()
        return new

    def import_sample(self, path: Path, name: str | None = None) -> dict:
        """Bring in an audio file as a sample. Loops are fitted to the song tempo (pitch kept)."""
        raw = audio.load(path)
        if not len(raw):
            raise ValueError(f"{Path(path).name} is empty")
        if len(raw) > 5 * 60 * audio.SR:
            raise ValueError(f"{Path(path).name} is longer than 5 minutes; import a shorter part")
        name = name or Path(path).stem
        sid = uuid.uuid4().hex[:8]
        audio.save(self.path("samples", f"{sid}.wav"), raw)
        dur = len(raw) / audio.SR
        loop = smp.loop_info(raw, name)
        o = self.meta.get("out", {})
        params, key = {}, None
        if loop:
            params["loop"] = True
            if o.get("bpm") and loop.get("beats"):
                f = loop["bpm"] / o["bpm"]
                if 0.5 <= f <= 2:
                    params["stretch"] = round(f, 6)          # same beats, the song's tempo
                    params["mode"] = "keep"
            try:
                from .analyze import detect_key
                keys = detect_key(raw)
                key = keys[0] if keys and keys[0]["confidence"] >= 0.5 else None
            except Exception:
                key = None
        pitch = smp.detect_pitch(raw) if not loop else None
        if key:                                               # a loop's root is its key's tonic
            from .analyze import NOTES
            tonic = key["name"].split()[0]
            pitch = {"note": tonic, "pc": NOTES.index(tonic), "midi": None, "cents": 0, "confidence": "key"}
        kind = "loop" if loop else "one-shot"
        bits = [f"Imported {kind}"]
        if loop:
            bits.append(f"{loop['bpm']:g} BPM" + (f" · {loop['beats']} beats" if loop.get("beats") else ""))
        if key:
            bits.append(key["name"])
        s = {"id": sid, "name": name[:60], "lane": "import", "source": Path(path).name, "t0": 0.0, "t1": round(dur, 6),
             "label": " · ".join(bits), "duration": round(dur, 4), "pitch": pitch, "loop": loop, "key": key,
             "params": params, "created": time.time()}
        self.samples()[sid] = s
        self.save()
        return s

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
        most = 17 if mode == "grid" else 16      # one extra, so slice 16 knows where it ends
        seg = raw[int(a * audio.SR): int(b * audio.SR)]
        o = self.meta["out"]
        if s.get("lane") == "import":           # an imported loop has its own grid, starting at 0
            bpm = (s.get("loop") or {}).get("bpm") or o["bpm"]
            pts = smp.slice_points(seg, mode, bpm, int(division), most, grid_offset=-a)
        else:
            # where the song grid falls inside this segment, so grid slices land on beats
            seg_start = s["t0"] + a
            offset = (o["bar1"] - seg_start)
            pts = smp.slice_points(seg, mode, o["bpm"], int(division), most, grid_offset=offset)
        ends = (pts[1:] + [b - a])[:16]
        pts = pts[:16]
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
            beat = 60.0 / self.meta.get("out", {}).get("bpm", 120.0)
            role, _ = pads_mod.classify(s, self.rendered_sample(sid), audio.SR, beat)
            pads[i] = {"sid": sid, "params": dict(s["params"]), "name": s["name"], "role": role, **pads_mod.settings(i, role)}
        self.save()
        return pads

    def auto_layout(self) -> dict:
        """Lay this song's samples (and what's on the pads now) out the DJS-1000 way."""
        o = self.meta.get("out", {})
        beat = 60.0 / o.get("bpm", 120.0)
        cands, seen = [], set()
        for pad in self.pads():                                       # pads first: slices you made
            if pad and pad["sid"] in self.samples():
                cands.append({"sid": pad["sid"], "params": dict(pad["params"]), "name": pad["name"]})
        for s in sorted((s for s in self.samples().values() if not s.get("block")), key=lambda s: -s.get("created", 0)):
            cands.append({"sid": s["id"], "params": dict(s["params"]), "name": s["name"]})
        out = []
        for c in cands[:80]:
            key = (c["sid"], json.dumps({k: c["params"].get(k) for k in ("start", "end")}, sort_keys=True))
            if key in seen:
                continue
            seen.add(key)
            s = self.samples()[c["sid"]]
            x = self.rendered_sample(c["sid"], {**s["params"], **c["params"]})
            if not len(x) or len(x) / audio.SR > smp.DJS_MAX_SECONDS:
                continue
            same = (c["name"].strip().lower(), round(len(x) / audio.SR, 2))       # the same sound imported twice
            if same in seen:
                continue
            seen.add(same)
            role, why = pads_mod.classify({**s, "name": c["name"], "params": c["params"]}, x, audio.SR, beat)
            out.append({**c, "key": key, "role": role, "why": why})
        self.meta["pads_prev"] = [dict(p) if p else None for p in self.pads()]
        laid = pads_mod.layout(out)
        self.meta["pads"] = [{"sid": c["sid"], "params": c["params"], "name": c["name"], "role": c["role"],
                              **pads_mod.settings(i, c["role"])} if c else None for i, c in enumerate(laid)]
        self.save()
        return {"pads": self.pads(), "placed": sum(1 for c in laid if c), "found": len(out)}

    def undo_layout(self) -> list:
        prev = self.meta.pop("pads_prev", None)
        if prev is None:
            raise ValueError("Nothing to undo")
        self.meta["pads"] = prev
        self.save()
        return self.pads()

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
        for i, pad in enumerate(self.pads()):
            if not pad:
                pads.append(None)
                continue
            label = f"{pads_mod.LABEL[pad['role']]} - {pad['name']}" if pad.get("role") in pads_mod.LABEL else pad["name"]
            sheet = {k: pad.get(k) for k in ("role", "mode", "quantize", "master_tempo", "choke")} if pad.get("mode") else None
            pads.append((label, smp.render(self.sample_raw(pad["sid"]), pad["params"]), sheet))
        if not any(pads):
            raise ValueError("All 16 pads are empty")
        o = self.meta.get("out", {})
        return str(smp.export_kit(pads, name or f"{self.meta['name']} kit", bpm=o.get("bpm"), key=o.get("key")))

    def write_djs(self, root: str, name: str | None = None) -> dict:
        """Write the 16 pads to a DJS-1000 USB stick as a ready-to-load project.

        Each pad is set up the way the pad layout says (mode, Master Tempo). root is the stick's
        'PIONEER DJ SAMPLER' folder (created if missing). Samples go to Samples/Razormatic/<name>/
        with their .dat sidecars, the project to Projects/<name>.prj; a project with the same
        name is kept as <name>.prj.bak first.
        """
        from . import djs

        root_path = Path(root)
        if root_path.name != djs.SAMPLER_DIR or not root_path.parent.is_dir():
            raise ValueError(f"Not a DJS stick folder: {root}")
        bpm = float(self.meta.get("out", {}).get("bpm") or 120.0)
        name = djs.project_name(name or f"{self.meta['name']} kit")
        work = self.path("exports", "djs", name)
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        pads, plan = [], []
        for i, pad in enumerate(self.pads()[:16]):
            if not pad:
                plan.append(None)
                continue
            x = smp.render(self.sample_raw(pad["sid"]), pad["params"])[: int(djs.MAX_SECONDS * audio.SR)]
            seconds = len(x) / audio.SR
            st = pad if pad.get("mode") else pads_mod.settings(i, pad.get("role"))
            sp = djs.stick_pad(i + 1, st, seconds, bpm)
            label = f"{pads_mod.LABEL[pad['role']]} - {pad['name']}" if pad.get("role") in pads_mod.LABEL else pad["name"]
            fname = f"{i + 1:02d} {smp.safe_name(label)}.wav"
            audio.save(work / fname, x, subtype="PCM_16")
            pads.append({**sp, "src": str(work / fname), "fname": fname, "samples": len(x), "bpm": bpm, "name": pad["name"]})
            plan.append({**sp, "name": pad["name"], "role": pad.get("role"), "seconds": round(seconds, 3)})
        if not pads:
            raise ValueError("All 16 pads are empty")
        r = djs.write_usb(root_path, name, pads, bpm, app=djs.APP_FOLDER)
        return {**r, "name": name, "bpm": bpm, "plan": plan}

    # ---------------------------------------------------------------- samples lane
    def clips(self) -> list:
        return self.meta.setdefault("clips", [])

    def add_clip(self, sid: str, at: float, repeats: int = 1, gain_db: float = 0.0, lane: str = "samples") -> dict:
        """A sample placed on a clip lane: the Samples lane, or a copy lane (copy:<id>)."""
        if sid not in self.samples():
            raise KeyError(sid)
        if lane != "samples" and lane not in {f"copy:{l['id']}" for l in self.copy_lanes()}:
            raise KeyError(lane)
        c = {"id": uuid.uuid4().hex[:8], "sid": sid, "at": round(max(0.0, float(at)), 6),
             "repeats": max(1, int(repeats)), "gain_db": float(gain_db), "lane": lane}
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

    def clip_batch(self, delete: list | None = None, move: list | None = None, add: list | None = None) -> list:
        """Several clip changes at once (box-selected clips): delete ids, move [{id, at}], add clips."""
        lanes = {"samples"} | {f"copy:{ln['id']}" for ln in self.copy_lanes()}
        for a in add or []:                       # check first, so a bad request changes nothing
            if a["sid"] not in self.samples():
                raise KeyError(a["sid"])
            if a.get("lane", "samples") not in lanes:
                raise KeyError(a["lane"])
        gone = set(delete or [])
        self.meta["clips"] = [c for c in self.clips() if c["id"] not in gone]
        for m in move or []:
            c = next((c for c in self.clips() if c["id"] == m["id"]), None)
            if c:
                c["at"] = round(max(0.0, float(m["at"])), 6)
        made = []
        for a in add or []:
            made.append(self.add_clip(a["sid"], a["at"], a.get("repeats", 1), a.get("gain_db", 0.0), a.get("lane", "samples")))
        self.save()
        return made

    def rendered_sample(self, sid: str, params: dict | None = None) -> np.ndarray:
        """Rendered sample (or a pad's slice of it, given its params), cached until the settings change."""
        params = params if params is not None else self.samples()[sid]["params"]
        key = (self.id, sid, json.dumps(params, sort_keys=True))
        x = _RENDER_CACHE.get(key)
        if x is None:
            x = smp.render(self.sample_raw(sid), params)
            if len(_RENDER_CACHE) > 64:
                _RENDER_CACHE.clear()
            _RENDER_CACHE[key] = x
        return x

    # ------------------------------------------------------------ copy lanes
    def copy_lanes(self) -> list:
        """Lanes of copies cut from a stem, shown under it: [{id, parent, name}]."""
        return self.meta.setdefault("copy_lanes", [])

    def copy_to_lane(self, parent, t0: float, t1: float, new_lane: bool = False) -> dict:
        """Copy a stretch of a lane (or several lanes added together) into a copy lane under the first one."""
        lanes = [parent] if isinstance(parent, str) else list(parent)
        parent = lanes[0]
        label = " + ".join(self.lane_label(ln) for ln in lanes)
        s = self.grab(lanes, t0, t1)
        o = self.meta["out"]
        s["name"] = f"{label} copy · bar {(min(t0, t1) - o['bar1']) / (240 / o['bpm']) + 1:.1f}"
        mine = [l for l in self.copy_lanes() if l["parent"] == parent]
        if mine and not new_lane:
            lane = mine[-1]
        else:
            lane = {"id": uuid.uuid4().hex[:8], "parent": parent,
                    "name": f"{label} copy" + (f" {len(mine) + 1}" if mine else "")}
            self.copy_lanes().append(lane)
        c = self.add_clip(s["id"], min(t0, t1), lane=f"copy:{lane['id']}")
        return {"lane": f"copy:{lane['id']}", "clip": c, "sample": s}

    def delete_copy_lane(self, lid: str) -> None:
        self.meta["copy_lanes"] = [l for l in self.copy_lanes() if l["id"] != lid]
        self.meta["clips"] = [c for c in self.clips() if c.get("lane", "samples") != f"copy:{lid}"]
        self.save()

    def sample_lane_audio(self, lane: str = "samples") -> np.ndarray | None:
        """A clip lane (the Samples lane or a copy lane) as one buffer the length of the track (None when empty)."""
        clips = [c for c in self.clips() if c["sid"] in self.samples() and c.get("lane", "samples") == lane]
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
        if self.meta.get("rebuild"):
            self.meta["rebuild"]["clips"] = [c for c in self.meta["rebuild"]["clips"] if c["sid"] != sid]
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
        for l in self.copy_lanes():
            a = self.sample_lane_audio(f"copy:{l['id']}")
            if a is not None:
                out[f"copy:{l['id']}"] = a
        for l in self.step_lanes():
            a = self.step_lane_audio(l["id"])
            if a is not None:
                out[f"steps:{l['id']}"] = a
        return out


# DJ intros and outros: which lanes play, by name
EDGE_PARTS = {"drums": ["drums"], "drums+bass": ["drums", "bass"], "all": None}
NOT_GROOVE = {"Intro", "Break", "Outro", "Build", "Bridge", "Pre-chorus"}


class EditMixin:
    """Edit mode: delete / cut / copy / paste / repeat whole beats across every lane, with undo."""
    HISTORY = 40

    def segs(self) -> list:
        o = self.meta["out"]
        o.setdefault("src_duration", o["duration"])
        return o.get("arrangement") or [[0.0, o["src_duration"]]]

    def lane_array(self, name: str) -> np.ndarray:
        return arrange.render(_load_cached(self.lane_files()[name]), self.segs(), audio.SR, name)

    def arranged_mix(self) -> np.ndarray:
        """The warped full track as arranged (browser playback when there's no audio device)."""
        if any(arrange.only(p) for p in self.segs()) and self.meta["out"].get("stems"):
            lanes = self.lane_arrays()                   # a drums-only intro: add up the stems
            return sum(lanes.values())
        return arrange.render(_load_cached(self.path("warped.wav")), self.segs(), audio.SR)

    def lane_arrays(self) -> dict:
        return {n: self.lane_array(n) for n in self.lane_files()}

    def _snapshot(self) -> dict:
        o = self.meta["out"]
        return copy.deepcopy({"arrangement": self.segs(), "clips": self.clips(), "steps": self.step_lanes(),
                              "duration": o["duration"]})

    def _restore(self, snap: dict) -> None:
        o = self.meta["out"]
        o["arrangement"], o["duration"] = snap["arrangement"], snap["duration"]
        self.meta["clips"], self.meta["steps"] = snap["clips"], snap["steps"]

    def edit_state(self) -> dict:
        cb = self.meta.get("clipboard")
        return {"out": self.meta["out"], "clips": self.clips(), "steps": self.step_lanes(),
                "undo": len(self.meta.get("history", [])), "redo": len(self.meta.get("redo", [])),
                "clipboard": round(cb["len"], 6) if cb else None}

    def edit(self, op: str, a: float | None = None, b: float | None = None, at: float | None = None, times: int = 1,
             parts: str = "drums") -> dict:
        o = self.meta["out"]
        beat = 60.0 / o["bpm"]
        bar = 4 * beat
        dur = o["duration"]
        q = lambda t: min(dur, max(0.0, o["bar1"] + round((float(t) - o["bar1"]) / beat) * beat))   # onto the beat grid
        tb = lambda t: (t - o["bar1"]) / bar
        hist, redo = self.meta.setdefault("history", []), self.meta.setdefault("redo", [])
        if op in ("undo", "redo"):
            src, dst = (hist, redo) if op == "undo" else (redo, hist)
            if not src:
                raise ValueError(f"Nothing to {op}")
            dst.append(self._snapshot())
            self._restore(src.pop())
            self.save()
            return self.edit_state()
        if op in ("intro", "outro"):
            return self._dj_edge(op, int(times or 16), parts, hist, redo)
        if op in ("delete", "cut", "copy", "repeat"):
            if a is None or b is None:
                raise ValueError("Select a section first")
            a, b = sorted((q(a), q(b)))
            if b - a < beat * 0.5:
                raise ValueError("Select at least one beat")
        segs = self.segs()
        if op in ("copy", "cut"):
            self.meta["clipboard"] = {"segs": arrange.cut(segs, a, b), "clips": arrange.clips_in(self.clips(), a, b),
                                      "len": b - a}
            if op == "copy":
                self.save()
                return self.edit_state()
        if op == "paste" and not self.meta.get("clipboard"):
            raise ValueError("Copy a section first")
        if op not in ("delete", "cut", "paste", "repeat"):
            raise ValueError(f"Unknown edit {op}")
        hist.append(self._snapshot())
        del hist[:-self.HISTORY]
        redo.clear()
        new_id = lambda: uuid.uuid4().hex[:8]
        clips, lanes = self.clips(), self.step_lanes()
        if op in ("delete", "cut"):
            segs = arrange.delete(segs, a, b)
            clips = arrange.clips_delete(clips, a, b)
            lanes = arrange.steps_delete(lanes, tb(a), tb(b))
        else:
            if op == "paste":
                cb = self.meta["clipboard"]
                at, piece, pclips, n = q(at if at is not None else 0), cb["segs"], cb["clips"], 1
            else:
                at, piece, pclips, n = b, arrange.cut(segs, a, b), arrange.clips_in(clips, a, b), max(1, min(64, int(times)))
            length = arrange.total(piece)
            for i in range(n):
                segs = arrange.insert(segs, at + i * length, piece)
                clips = arrange.clips_insert(clips, at + i * length, length, pclips, new_id)
                lanes = arrange.steps_insert(lanes, tb(at + i * length), length / bar)
        o["arrangement"], o["duration"] = segs, round(arrange.total(segs), 6)
        self.meta["clips"], self.meta["steps"] = clips, lanes
        self.save()
        return self.edit_state()

    def groove(self, last: bool):
        """The first (or last) full-groove section, in seconds of the warped track."""
        o = self.meta["out"]
        secs = o.get("sections") or []
        good = [x for x in secs if x["kind"] not in NOT_GROOVE] or secs
        if not good:
            return {"t0": o["bar1"], "t1": o.get("src_duration", o["duration"])}
        return good[-1] if last else good[0]

    def out_time_of(self, src_t: float) -> float | None:
        """The last place in the song (output time) where src_t of the warped track plays in full."""
        acc, best = 0.0, None
        for p in self.segs():
            if arrange.only(p) is None and p[0] - 1e-6 <= src_t <= p[0] + p[1] + 1e-6:
                best = acc + (src_t - p[0])
            acc += p[1]
        return best

    def _dj_edge(self, op, bars, parts, hist, redo):
        """Add a DJ intro (before bar 1) or outro (after the last groove) built from the groove's own stems."""
        o = self.meta["out"]
        bar = 240.0 / o["bpm"]
        bars = max(1, min(64, bars))
        lanes = EDGE_PARTS.get(parts, ["drums"])
        if lanes and not o.get("stems"):
            raise ValueError("Split stems first for a drums-only intro or outro (or use the whole mix)")
        g = self.groove(last=op == "outro")
        g_bars = max(1, int(round((g["t1"] - g["t0"]) / bar)))
        loop = max(1, min(8, g_bars, bars))                      # the groove that repeats: up to 8 bars
        src_a = g["t0"] if op == "intro" else g["t1"] - loop * bar
        src_a = o["bar1"] + round((src_a - o["bar1"]) / bar) * bar  # on a downbeat
        piece = arrange.loop_piece([[src_a, loop * bar]], 0, loop * bar, bars * bar, lanes)
        length = arrange.total(piece)
        segs = self.segs()
        if op == "intro":
            at = o["bar1"]
            # the song's pickup (before bar 1) gives way to silence, so the intro starts on the grid
            new = arrange.silence(o["bar1"]) + piece + arrange.cut(segs, o["bar1"], arrange.total(segs) + 1)
        else:
            end = self.out_time_of(g["t1"])
            if end is None:
                end = arrange.total(segs)
            at = o["bar1"] + round((end - o["bar1"]) / bar) * bar
            new = arrange.insert(segs, at, piece)
        hist.append(self._snapshot())
        del hist[:-self.HISTORY]
        redo.clear()
        new_id = lambda: uuid.uuid4().hex[:8]
        self.meta["clips"] = arrange.clips_insert(self.clips(), at, length, [], new_id)
        self.meta["steps"] = arrange.steps_insert(self.step_lanes(), (at - o["bar1"]) / bar, bars)
        o["arrangement"], o["duration"] = arrange._tidy(new), round(arrange.total(new), 6)
        self.save()
        st = self.edit_state()
        st["added"] = [round(at, 6), round(at + length, 6)]
        return st


VALID_ABLETON_BUSES = ("DRUMS", "DRUMS_2", "BASS", "BASS_2", "VOCALS", "SYNTHS", "FX")
VALID_SOURCE_ROLES = ("primary", "donor", "sample")
VALID_AUTOMATION_PARAMS = ("volume_db", "hpf_freq_norm", "lpf_freq_norm")


class Project(LibraryMixin, SamplerMixin, StepsMixin, EditMixin, RebuildMixin):
    def __init__(self, folder: Path):
        self.dir = Path(folder)
        self.meta_path = self.dir / "project.json"
        self._stamp = self.meta_path.stat().st_mtime_ns if self.meta_path.exists() else None
        self.meta = json.loads(self.meta_path.read_text()) if self.meta_path.exists() else {}

    # ---------------------------------------------------------------- basics
    @property
    def id(self) -> str:
        return self.dir.name

    @property
    def schema_version(self) -> int:
        return int(self.meta.get("schema_version", 1))

    def ensure_v2(
        self,
        master_bpm: float | None = None,
        master_key: str | None = None,
        total_bars: int = 160,
    ) -> dict:
        """Upgrade project metadata in-place to schema_version 2 without breaking legacy fields."""
        self.meta["schema_version"] = 2
        out = self.meta.get("out") or {}
        grid = self.meta.get("grid") or {}
        bpm = float(master_bpm if master_bpm is not None else (self.meta.get("master", {}).get("bpm") or out.get("bpm") or grid.get("bpm") or 126.0))
        key = master_key if master_key is not None else (self.meta.get("master", {}).get("key") or out.get("key") or grid.get("key") or "8A")
        master = self.meta.setdefault("master", {})
        master["bpm"] = bpm
        master["key"] = key
        master.setdefault("time_signature", [4, 4])
        master.setdefault("total_bars", int(total_bars))
        self.meta.setdefault("sources", [])
        arr = self.meta.setdefault("arrangement", {})
        arr.setdefault("lanes", [])
        return self.meta

    def get_source(self, source_id: str) -> dict:
        for s in self.meta.get("sources", []):
            if s.get("source_id") == source_id:
                return s
        raise KeyError(f"No source with source_id '{source_id}'")

    def next_source_id(self) -> str:
        existing = {s.get("source_id") for s in self.meta.get("sources", [])}
        for i in range(26):
            cand = f"src_{chr(ord('a') + i)}"
            if cand not in existing:
                return cand
        idx = 26
        while f"src_{idx}" in existing:
            idx += 1
        return f"src_{idx}"

    def upsert_lane(self, lane_id: str, name: str, ableton_bus: str) -> dict:
        bus = str(ableton_bus).strip().upper()
        if bus not in VALID_ABLETON_BUSES:
            raise ValueError(f"ableton_bus must be one of {VALID_ABLETON_BUSES}, got '{ableton_bus}'")
        self.ensure_v2()
        lanes = self.meta["arrangement"]["lanes"]
        for lane in lanes:
            if lane.get("lane_id") == lane_id:
                lane["name"] = name
                lane["ableton_bus"] = bus
                self.save()
                return lane
        lane = {
            "lane_id": lane_id,
            "name": name,
            "ableton_bus": bus,
            "clips": [],
            "automation": [],
        }
        lanes.append(lane)
        self.save()
        return lane

    def _get_v2_lane(self, lane_id: str) -> dict:
        self.ensure_v2()
        for lane in self.meta["arrangement"]["lanes"]:
            if lane.get("lane_id") == lane_id:
                return lane
        raise KeyError(f"No arrangement lane with lane_id '{lane_id}'")

    def place_clips(self, lane_id: str, clips: list[dict], mode: str = "append") -> dict:
        if mode not in ("append", "replace"):
            raise ValueError("mode must be 'append' or 'replace'")
        lane = self._get_v2_lane(lane_id)
        normalized = []
        for i, c in enumerate(clips):
            if not isinstance(c, dict):
                raise ValueError("Each clip must be an object")
            for req in ("source_id", "stem", "src_start_bar", "src_length_bars", "dest_start_bar", "dest_length_bars"):
                if req not in c:
                    raise ValueError(f"Clip missing required field '{req}'")
            clip_obj = {
                "clip_id": str(c.get("clip_id") or f"clip_{uuid.uuid4().hex[:8]}"),
                "source_id": str(c["source_id"]),
                "stem": str(c["stem"]),
                "src_start_bar": float(c["src_start_bar"]),
                "src_length_bars": float(c["src_length_bars"]),
                "dest_start_bar": float(c["dest_start_bar"]),
                "dest_length_bars": float(c["dest_length_bars"]),
                "loop": bool(c.get("loop", False)),
                "gain_db": float(c.get("gain_db", 0.0)),
            }
            normalized.append(clip_obj)
        if mode == "replace":
            lane["clips"] = normalized
        else:
            lane.setdefault("clips", []).extend(normalized)
        self.save()
        return lane

    def set_automation(self, lane_id: str, param: str, points: list[dict]) -> dict:
        if param not in VALID_AUTOMATION_PARAMS:
            raise ValueError(f"param must be one of {VALID_AUTOMATION_PARAMS}, got '{param}'")
        lane = self._get_v2_lane(lane_id)
        clean_pts = sorted(
            [{"bar": float(pt["bar"]), "value": float(pt["value"])} for pt in points],
            key=lambda x: x["bar"],
        )
        autos = lane.setdefault("automation", [])
        for a in autos:
            if a.get("param") == param:
                a["points"] = clean_pts
                self.save()
                return lane
        autos.append({"param": param, "points": clean_pts})
        self.save()
        return lane

    @staticmethod
    def _link_or_copy(src: Path, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() or dest.is_symlink():
            if dest.resolve() == src.resolve():
                return
            dest.unlink()
        try:
            os.link(src, dest)
        except OSError:
            shutil.copy2(src, dest)

    def _sync_primary_legacy_stems(
        self,
        src: dict,
        stem_files: dict[str, Path],
        quality: str,
        overwrite_waves: bool = False,
    ) -> None:
        """Mirror a primary v2 source's stems & warped audio into top-level legacy fields
        so Sampler/Harvest, Flip, Arrange, and DJS-1000 can use them immediately."""
        warped = self.path(src["warped_audio_path"]) if src.get("warped_audio_path") else None
        if warped is not None and warped.exists():
            legacy_warped = self.path("warped.wav")
            if not legacy_warped.exists() or overwrite_waves:
                self._link_or_copy(warped, legacy_warped)
            wave_mix = self.path("wave_mix.json")
            if not wave_mix.exists() or overwrite_waves:
                try:
                    w_arr = audio.load(legacy_warped)
                    wave_mix.write_text(json.dumps(audio.rgb_waveform(w_arr)))
                except Exception as e:
                    log.warning("wave_mix generation failed: %s", e)

        stems_root = self.path("stems")
        stems_root.mkdir(parents=True, exist_ok=True)
        ordered: list[str] = []
        for name in stems_mod.STEMS:
            if name not in stem_files:
                continue
            fpath = stem_files[name]
            if not fpath.exists():
                continue
            legacy_stem = stems_root / f"{name}.wav"
            self._link_or_copy(fpath, legacy_stem)
            wave_path = stems_root / f"wave_{name}.json"
            if not wave_path.exists() or overwrite_waves:
                try:
                    wave_path.write_text(json.dumps(audio.rgb_waveform(audio.load(legacy_stem))))
                except Exception as e:
                    log.warning("stem waveform %s failed: %s", name, e)
            ordered.append(name)

        # Preserve any extra stems not in STEMS list order
        for name, fpath in stem_files.items():
            if name in ordered or not fpath.exists():
                continue
            legacy_stem = stems_root / f"{name}.wav"
            self._link_or_copy(fpath, legacy_stem)
            ordered.append(name)

        master = self.meta.get("master") or {}
        out = dict(self.meta.get("out") or {})
        duration = float(out.get("duration") or 0.0)
        if warped is not None and warped.exists() and (duration <= 0.0 or overwrite_waves):
            try:
                duration = float(sf.info(str(warped)).duration)
            except Exception:
                pass
        out.update({
            "bpm": float(out.get("bpm") or master.get("bpm") or 126.0),
            "bar1": round(float(out.get("bar1") or 0.0), 4),
            "key": out.get("key") or master.get("key") or src.get("original_key"),
            "warp_engine": out.get("warp_engine") or src.get("beat_engine") or "v2",
            "duration": duration,
            "src_duration": float(out.get("src_duration") or duration),
            "mode": out.get("mode") or "fixed",
            "stems": ordered,
            "stems_quality": quality,
        })
        self.meta["out"] = out
        if not self.meta.get("source") and src.get("file_path"):
            self.meta["source"] = src["file_path"]
        self.meta["stage"] = "ready"

    def split_source_stems(
        self,
        source_id: str,
        quality: str = "fast",
        force: bool = False,
        progress=lambda p, m: None,
    ) -> tuple[dict[str, str], bool]:
        """Split a v2 source's warped audio into projects/{pid}/stems/{source_id}/.

        Reuses existing local stem WAVs unless force=True.
        If source.role == 'primary', also mirrors stems into top-level legacy fields.
        Returns (stem_map, cached).
        """
        from . import heavy

        src = self.get_source(source_id)
        out_dir = self.path("stems", source_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        model_label = stems_mod.QUALITY.get(quality, (quality, quality))[0]

        cached_files: dict[str, Path] = {}
        if not force:
            # 1. Check existing WAVs directly in projects/{pid}/stems/{source_id}/
            for s in stems_mod.STEMS:
                cand = out_dir / f"{s}.wav"
                if cand.exists():
                    cached_files[s] = cand
            # 2. Fall back to recorded paths on src["stems"] if all exist locally
            if not cached_files:
                for name, rel in (src.get("stems") or {}).items():
                    if name == "model":
                        continue
                    fp = self.path(rel)
                    if fp.exists():
                        cached_files[name] = fp

        if cached_files and not force:
            stem_map: dict[str, str] = {"model": (src.get("stems") or {}).get("model") or model_label}
            for name, fpath in cached_files.items():
                stem_map[name] = str(fpath.relative_to(self.dir))
            src["stems"] = stem_map
            if src.get("role") == "primary":
                self._sync_primary_legacy_stems(src, cached_files, quality, overwrite_waves=False)
            self.save()
            progress(1.0, f"Using cached stems ({len(cached_files)})")
            return stem_map, True

        warped = self.path(src["warped_audio_path"])
        is_remote = quality in ("fission_cloud", "inst")
        if is_remote:
            # Remote Modal RPC: do NOT hold heavy.LOCK so Track A & B run in parallel
            files = stems_mod.separate(warped, out_dir, progress=progress, quality=quality)
        else:
            with heavy.LOCK:
                files = stems_mod.separate(warped, out_dir, progress=progress, quality=quality)

        with _OPEN_LOCK:
            src = self.get_source(source_id)
            stem_map = {"model": model_label}
            for name, fpath in files.items():
                stem_map[name] = str(fpath.relative_to(self.dir))
            src["stems"] = stem_map
            if src.get("role") == "primary":
                self._sync_primary_legacy_stems(src, files, quality, overwrite_waves=force)
            self.save()
        return stem_map, False

    def save(self) -> None:
        self.meta["updated"] = time.time()
        # write a temp file and swap it in, so a request reading at the same moment never sees half a file
        with _OPEN_LOCK:
            for left in range(20, -1, -1):
                try:
                    text = json.dumps(self.meta, indent=1)
                    break
                except RuntimeError:             # another request added something mid-write: again
                    if not left:
                        raise
                    time.sleep(0.005)
            tmp = self.meta_path.with_name(f".{self.meta_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(text)
            os.replace(tmp, self.meta_path)
            self._stamp = self.meta_path.stat().st_mtime_ns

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
        with _OPEN_LOCK:
            _OPEN[str(folder)] = p
        return p

    @classmethod
    def get(cls, pid: str) -> "Project":
        folder = PROJECTS / pid
        if not (folder / "project.json").exists() or "/" in pid or ".." in pid:
            raise KeyError(pid)
        with _OPEN_LOCK:
            p = _OPEN.get(str(folder))
            if p is None or p._stamp != p.meta_path.stat().st_mtime_ns:     # new, or changed from outside
                p = _OPEN[str(folder)] = cls(folder)
            return p

    @classmethod
    def all(cls) -> list[dict]:
        if not PROJECTS.exists():
            return []
        out = []
        for d in PROJECTS.iterdir():
            if (d / "project.json").exists():
                try:
                    m = json.loads((d / "project.json").read_text())
                except (OSError, ValueError) as e:       # one damaged file shouldn't hide the others
                    log.warning("can't read %s: %s", d / "project.json", e)
                    continue
                out_m = m.get("out") or {}
                grid_m = m.get("grid") or {}
                master_m = m.get("master") or {}
                analysis_m = m.get("analysis") or {}
                keys_m = analysis_m.get("keys") or []
                bpm = out_m.get("bpm") or grid_m.get("bpm") or master_m.get("bpm") or analysis_m.get("bpm_grid")
                key = out_m.get("key") or grid_m.get("key") or master_m.get("key") or (keys_m[0].get("camelot") if keys_m else None)
                has_stems = bool(out_m.get("stems")) or any(
                    any(k != "model" for k in (s.get("stems") or {}).keys())
                    for s in (m.get("sources") or [])
                )
                out.append({
                    **{k: m.get(k) for k in ("id", "name", "stage", "updated")},
                    "bpm": round(float(bpm), 1) if bpm else None,
                    "key": key or None,
                    "has_stems": has_stems,
                })
        return sorted(out, key=lambda m: m.get("updated") or 0, reverse=True)

    def summary(self) -> dict:
        m = {k: v for k, v in self.meta.items() if k not in ("history", "redo", "clipboard")}
        m["undo"], m["redo"] = len(self.meta.get("history", [])), len(self.meta.get("redo", []))
        m["files"] = sorted(f.name for f in self.dir.glob("*.wav")) + sorted("stems/" + f.name for f in self.path("stems").glob("*.wav"))
        return m

    # ---------------------------------------------------------------- steps
    def run_analysis(self, progress=lambda p, m: None, engine: str | None = None) -> None:
        from . import settings as _settings
        choice = engine or _settings.get("beat_engine") or "beat_this"
        progress(0.01, "Reading the file")
        src = self.path(self.meta["source"])
        data = audio.load(src)
        # a WAV copy at 44.1k for playback and Beat This!
        wav = self.path("source.wav") if src.suffix != ".wav" else self.path("source_44k.wav")
        audio.save(wav, data)
        a = analyze(str(wav), data, engine=choice, progress=lambda p, msg: progress(0.05 + p * 0.8, msg))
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

    def run_process(self, do_stems: bool | str = True, progress=lambda p, m: None) -> None:
        """Warp, then split stems. do_stems: False / True (fast) or a quality: fast, clean, demucs, demucs_ft, six, inst."""
        a, g = self.meta["analysis"], self.meta["grid"]
        progress(0.01, "Loading")
        data = audio.load(self.playback_source())
        if g.get("mode", "fixed") == "fixed":
            progress(0.05, "Warping to a fixed grid")
            r = warp_to_grid(data, a["beats"], a["bpm_detected"], g["bpm"], g["bar1"], style=g.get("warp", "auto"))
            warped, bar1, engine = r.audio, r.bar1, r.engine
            warp_info = {"warp_style": r.style, "warp_wobble": r.wobble}
        else:
            warped, bar1, engine = data, g["bar1"], "none (keep the feel)"
            warp_info = {}
        audio.save(self.path("warped.wav"), warped)
        self.meta["out"] = {"bpm": g["bpm"], "bar1": round(bar1, 4), "key": g.get("key"), "warp_engine": engine,
                            "duration": len(warped) / audio.SR, "src_duration": len(warped) / audio.SR,
                            "mode": g.get("mode", "fixed"), "stems": [], **warp_info}
        for k in ("history", "redo", "clipboard"):   # a new warp starts a fresh arrangement
            self.meta.pop(k, None)
        (self.path("wave_mix.json")).write_text(json.dumps(audio.rgb_waveform(warped)))
        self.meta["stage"] = "analyzed"              # until the split is done too
        self.save()
        progress(0.2, "Warped")
        quality = do_stems if isinstance(do_stems, str) else "fast"
        do_stems = bool(do_stems) and quality != "none"
        if do_stems and stems_mod.available():
            shutil.rmtree(self.path("stems"), ignore_errors=True)        # old stems and deeper splits
            self.path("harvest.json").unlink(missing_ok=True)            # stale timestamps after re-split
            files = stems_mod.separate(self.path("warped.wav"), self.path("stems"),
                                       progress=lambda p, m: progress(0.2 + p * 0.7, m), quality=quality)
            self.meta["out"]["stems_quality"] = quality
            progress(0.92, "Drawing stem waveforms")
            for name, f in files.items():
                (self.path("stems", f"wave_{name}.json")).write_text(json.dumps(audio.rgb_waveform(audio.load(f))))
            self.meta["out"]["stems"] = [s for s in stems_mod.STEMS if s in files]
            try:
                self.sections(redo=True, progress=lambda p, m: progress(0.93 + p * 0.06, m))
            except Exception as e:
                log.warning("sections: %s", e)
        elif do_stems:
            self.meta["out"]["stems_note"] = "Neither Stem Fission nor Demucs is installed, so the track stays as one lane."
        self.meta["stage"] = "ready"
        self.save()
        progress(1.0, "Ready")

    # ------------------------------------------------------------ warp preview (Grid check)
    def warp_plan(self, style: str, bpm: float, bar1: float) -> dict:
        """What a warp style would do, before warping: markers, and the original tempo between them."""
        from .warp import warp_map, wobble
        a = self.meta["analysis"]
        info: dict = {}
        src, dst, new_bar1 = warp_map(np.asarray(a["beats"]), a["bpm_detected"], bpm, bar1, a["duration"], style, info)
        tempo = []
        if len(src) >= 2:
            r = np.diff(dst) / np.diff(src)                 # >1: that stretch gets slowed down
            tempo = [[round(float(src[i]), 3), round(float(src[i + 1]), 3), round(float(bpm * r[i]), 3)] for i in range(len(r))]
        return {"style": info.get("style", style), "wobble": round(wobble(src, dst), 3), "markers": len(src),
                "tempo": tempo, "bpm_detected": a["bpm_detected"]}

    def warp_preview(self, style: str, bpm: float, bar1: float, at: float, bars: int = 8, click: bool = True) -> np.ndarray:
        """`bars` bars from `at` (seconds in the original), warped with `style`, clicks on the grid."""
        from .warp import warp_map, warp_segment
        a = self.meta["analysis"]
        data = _load_cached(self.playback_source())
        src, dst, new_bar1 = warp_map(np.asarray(a["beats"]), a["bpm_detected"], bpm, bar1, a["duration"], style)
        if len(src) < 2:
            raise ValueError("Not enough beats to warp")
        bar = 240.0 / bpm
        d_at = float(np.interp(at, src, dst))
        d0 = new_bar1 + np.floor((d_at - new_bar1) / bar + 1e-6) * bar          # start on a bar line
        d0 = max(d0, float(dst[0]) if d0 < 0 else d0)
        d1 = d0 + bars * bar
        s0, s1 = float(np.interp(d0, dst, src)), float(np.interp(d1, dst, src))
        s0, s1 = max(0.0, s0), min(len(data) / audio.SR, s1)
        if s1 - s0 < 0.5:
            raise ValueError("Move the playhead into the song first")
        y = warp_segment(data, src, dst, s0, s1, audio.SR).astype(np.float32).copy()
        if click:
            tk = np.arange(int(0.03 * audio.SR)) / audio.SR
            for k in range(bars * 4 + 1):
                i = int(round(k * bar / 4 * audio.SR))
                if i >= len(y):
                    break
                f = 1500 if k % 4 == 0 else 1000
                c = (np.sin(2 * np.pi * f * tk) * np.exp(-tk * 120) * 0.35).astype(np.float32)
                m = min(len(c), len(y) - i)
                y[i:i + m] += c[:m, None]
        return np.clip(y, -1, 1)

    def lane_files(self) -> dict[str, Path]:
        """Lane name -> file. A deeper split lane is "parent.part" (e.g. drums.kick -> stems/drums/kick.wav)."""
        out = self.meta.get("out", {})
        if out.get("stems"):
            return {s: self.path("stems", *s.split(".", 1)[:-1], f"{s.split('.', 1)[-1]}.wav") for s in out["stems"]}
        return {"mix": self.path("warped.wav")}

    # ------------------------------------------------------------ song sections
    def sections(self, redo: bool = False, progress=lambda p, m: None, quick: bool = False) -> list:
        """Intro / verse / chorus / break / outro, in seconds of the warped track.
        From all-in-one when it's installed and the song has stems (starts snapped to the grid);
        otherwise Razormatic's own detection. Worked out the first time they're asked for (or on
        redo), then kept with any hand edits."""
        out = self.meta["out"]
        if out.get("sections") and not redo:
            return out["sections"]
        from . import structure
        lanes = self.lane_files() if out.get("stems") else {}
        lanes = {k: v for k, v in lanes.items() if k != "mix"}
        if structure.available() and lanes and not quick:     # quick: Razormatic's own, in a second
            work = self.path("structure")
            try:
                four = structure.four_stems(lanes, self.path("warped.wav"), work / "stems")
                segs = structure.analyze(four, work, progress)
                out["sections"] = structure.to_sections(segs, out["duration"], out["bpm"], out["bar1"])
                out["sections_by"] = "all-in-one"
                out["sections_raw"] = segs
                out.pop("sections_note", None)
                self.save()
                return out["sections"]
            except Exception as e:                 # never lose the song over it: fall back
                log.warning("all-in-one: %s; using Razormatic's own section detection", e)
                out["sections_note"] = f"all-in-one didn't work ({str(e)[:160]}), so these are Razormatic's own guesses"
            finally:
                shutil.rmtree(work, ignore_errors=True)      # hundreds of MB of stems
        y = _load_cached(self.path("warped.wav"))
        stems = {}
        for k in ("drums", "bass", "vocals"):
            f = self.path("stems", f"{k}.wav")
            if f.exists():
                stems[k] = _load_cached(f)
        out["sections"] = sections_mod.detect(y, audio.SR, out["bpm"], out["bar1"], stems)
        out["sections_by"] = "razormatic"
        self.save()
        return out["sections"]

    def set_sections(self, secs: list) -> list:
        out = self.meta["out"]
        out["sections"] = sections_mod.clean(secs, out.get("src_duration", out["duration"]))
        self.save()
        return out["sections"]

    def section_blocks(self) -> list:
        """The sections as they fall in the song now (after edits): [{a, b, name, kind}]."""
        out, acc = [], 0.0
        secs = self.meta["out"].get("sections") or []
        for p in self.segs():
            if not arrange.only(p) and p[0] > arrange.SILENT / 2:
                for s in secs:
                    lo, hi = max(s["t0"], p[0]), min(s["t1"], p[0] + p[1])
                    if hi - lo > 1e-3:
                        a = acc + lo - p[0]
                        if out and out[-1]["name"] == s["name"] and abs(out[-1]["b"] - a) < 1e-3:
                            out[-1]["b"] = acc + hi - p[0]
                        else:
                            out.append({"a": a, "b": acc + hi - p[0], "name": s["name"], "kind": s["kind"]})
            acc += p[1]
        return out

    def harvest(self, progress=lambda p, m: None) -> dict:
        """Scan the song for clean drum hits, loops and breaks, bass / guitar / keys riffs and notes, and vocal phrases."""
        o = self.meta["out"]
        files = self.lane_files()
        progress(0.05, "Reading the stems")
        hit_lanes = {n: self.lane_array(n) for n in files if n.startswith("drums.") and n.split(".")[1] in ("kick", "snare", "hats", "toms", "crash", "ride")}
        if not hit_lanes and "drums" in files:
            hit_lanes = {"drums": self.lane_array("drums")}
        rest = [self.lane_array(n) for n in files if not n.startswith("drums") and n != "mix"]
        others = sum(rest) if rest else None
        progress(0.25, "Finding clean drum hits")
        hits = harvest_mod.find_hits(hit_lanes, others, o["bpm"], o["bar1"]) if hit_lanes else []
        progress(0.4, "Finding loops and breaks")
        self.sections()
        loop_lanes = {"mix": None}
        if "drums" in files:
            loop_lanes["drums"] = self.lane_array("drums")
        elif any(n.startswith("drums.") for n in files):
            loop_lanes["drums"] = sum(self.lane_array(n) for n in files if n.startswith("drums."))
        for n in files:
            if not n.startswith("drums") and n != "mix":
                loop_lanes[n] = self.lane_array(n)
        loops = harvest_mod.find_loops(self.section_blocks(), loop_lanes, o["bpm"], o["bar1"])
        if "drums" not in files:                 # the drum loop is cut from the parts: grab from the mix
            for l in loops:
                if l["lane"] == "drums":
                    l["lane"] = "mix"
                    l["label"] = l["label"].replace("Drum loop", "Groove").replace("Break", "Break (mix)")
        progress(0.5, "Finding riffs")
        band = {n: x for n, x in loop_lanes.items() if x is not None}
        tuned = {n: x for n, x in band.items() if n.split(".")[0] not in ("drums", "vocals") and n.split(".")[-1] != "fx"}
        names = {n: "Melodic" if n.split(".")[-1] in ("other", "rest") else self.lane_label(n) for n in tuned}
        riffs = riffs_mod.find(tuned, names, band, self.section_blocks(), o["bpm"], o["bar1"],
                               progress=lambda p, m: progress(0.5 + 0.4 * p, m))
        mixed = "other" in tuned and len(tuned) <= 2              # guitar, keys and the rest share one stem
        progress(0.9, "Finding vocal phrases")
        vlane = "vocals" if "vocals" in files else "vocals.lead" if "vocals.lead" in files else None
        vocals = harvest_mod.find_vocals(self.lane_array(vlane) if vlane else None, vlane or "", o["bpm"], o["bar1"])
        progress(1.0, "Done")
        result = json.loads(json.dumps({"hits": hits, "loops": loops, "riffs": riffs, "vocals": vocals, "mixed": mixed}, default=float))
        self.path("harvest.json").write_text(json.dumps(result))
        return result

    def saved_harvest(self) -> dict | None:
        f = self.path("harvest.json")
        if not f.exists():
            return None
        try:
            data = json.loads(f.read_text())
            if isinstance(data, dict) and "hits" in data:
                return data
        except Exception as e:
            log.warning("harvest.json: %s", e)
        return None

    def split_deeper(self, lane: str, progress=lambda p, m: None) -> list[str]:
        """Split a stem lane into parts (drums -> kick / snare / ..., vocals -> lead / backing)."""
        out = self.meta["out"]
        kind = deepsep.DEEPER.get(lane)
        if not kind or lane not in out.get("stems", []):
            raise ValueError(f"The {lane} lane can't be split deeper")
        if kind == "inst":      # the "other" stem into instruments; drums / bass / vocals here would only be bleed
            from . import cloudsep          # cloud GPU only, like the full Instruments split
            files = cloudsep.run(self.path("stems", f"{lane}.wav"), self.path("stems", lane), progress,
                                drop=("drums", "bass", "vocals"))
            if "other" in files:     # what no instrument caught: "other.rest"
                files["rest"] = files.pop("other").rename(self.path("stems", lane, "rest.wav"))
        else:
            files = deepsep.run(kind, self.path("stems", f"{lane}.wav"), self.path("stems", lane), progress)
        keep = []
        for part, f in files.items():
            y = audio.load(f)
            if not len(y) or 20 * np.log10(float(np.sqrt(np.mean(y ** 2))) + 1e-12) < -55:
                f.unlink()                                   # nothing in it (no ride in this song, etc.)
                continue
            name = f"{lane}.{part}"
            self.path("stems", f"wave_{name}.json").write_text(json.dumps(audio.rgb_waveform(y)))
            keep.append(name)
        if not keep:
            raise RuntimeError("The split came out empty")
        out = self.meta["out"]
        if lane not in out["stems"]:
            raise RuntimeError("The song was warped or split again meanwhile, so this split was dropped")
        i = out["stems"].index(lane)
        out["stems"] = out["stems"][:i] + keep + out["stems"][i + 1:]
        out.setdefault("split", {})[lane] = keep
        self.save()
        return keep

    def join_deeper(self, lane: str) -> None:
        """Put a split lane back together and remove its parts."""
        out = self.meta["out"]
        parts = out.get("split", {}).pop(lane, None)
        if not parts:
            raise ValueError(f"{lane} isn't split")
        stems = out["stems"]
        i = min(stems.index(p) for p in parts if p in stems)
        out["stems"] = [s for s in stems[:i] if s not in parts] + [lane] + [s for s in stems[i:] if s not in parts]
        shutil.rmtree(self.path("stems", lane), ignore_errors=True)
        for p in parts:
            self.path("stems", f"wave_{p}.json").unlink(missing_ok=True)
        self.save()

    # ------------------------------------------------------------ mixing / export
    def lane_names(self) -> list[str]:
        return list(self.lane_files()) + list(self.extra_lanes())

    def lane_label(self, name: str) -> str:
        if name == "mix":
            return "Full track"
        if name == "samples":
            return "Samples"
        if name.startswith("copy:"):
            return next((l["name"] for l in self.copy_lanes() if f"copy:{l['id']}" == name), "Copy")
        if name.startswith("steps:"):
            try:
                return self.step_lane(name[6:])["name"]
            except StopIteration:
                return "Steps"
        if "." in name:
            part = name.split(".", 1)[1]
            return instsep_labels().get(part, part.capitalize())
        return instsep_labels().get(name, name.replace("_", " ").capitalize())

    def processed_lane(self, name: str, st: dict, extra: dict | None = None) -> np.ndarray | None:
        """One lane as heard: arranged, through its EQ and gain (mute / solo not applied)."""
        if name in self.lane_files():
            d = self.lane_array(name)
        else:
            d = (extra if extra is not None else self.extra_lanes()).get(name)
            if d is None:
                return None
        if audio.eq_active(st):
            d, _ = audio.eq3(d, st)
        return d * float(10 ** (st.get("gain_db", 0) / 20))

    def mixdown(self, lanes: dict, progress=lambda p, m: None) -> np.ndarray:
        """All lanes as heard, with gain / EQ / mute / solo."""
        n = int(round(self.meta["out"]["duration"] * audio.SR))
        mix = np.zeros((n, 2), dtype=np.float32)
        solo = [k for k, s in lanes.items() if s.get("solo")]
        extra = self.extra_lanes()
        names = list(self.lane_files()) + list(extra)
        for i, name in enumerate(names):
            st = lanes.get(name, {})
            if not ((name in solo) if solo else not st.get("mute")):
                continue
            progress(0.1 + 0.8 * i / max(1, len(names)), f"Mixing {self.lane_label(name)}")
            d = self.processed_lane(name, st, extra)
            if d is not None:
                m = min(n, len(d))
                mix[:m] += d[:m]
        return mix

    def render(self, lanes: dict, progress=lambda p, m: None) -> Path:
        """Mix the lanes down with their gain / mute / solo settings."""
        mix = self.mixdown(lanes, progress)
        out = self.path("exports", f"{self.meta['name']} (Razor Rework).wav")
        audio.save(out, mix)
        progress(1.0, "Rendered")
        return out

    def export(self, opts: dict, lanes: dict, progress=lambda p, m: None) -> dict:
        """Export the mix, every lane as aligned stems, or one lane, to ~/Razormatic/exports/<song>/."""
        return export_mod.export(self, opts, lanes, progress)
