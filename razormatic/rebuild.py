"""Rebuild: a blank timeline next to the song, for putting it back together your own way.

It has its own lanes and blocks. A block is a sample with a place (at), and optionally an offset
into it (off) and a length (len): longer than the sample, it loops; shorter, it's cut. Song material
is copied into samples marked "block", so later edits in Arrange don't change what's here.
Times are seconds from bar 1, at the tempo the song had when the rebuild was started.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid

import numpy as np

from . import audio

SR = audio.SR
EDGE = int(0.002 * SR)          # de-click where a block starts or stops mid-sound
JOIN = 0.002                    # blocks this close, carrying on from each other, play straight through
QUIET = 10 ** (-66 / 20)
SETTINGS = ("gain_db", "eq_low", "eq_mid", "eq_high")
_PEAKS: dict = {}


class RebuildMixin:
    def rebuild(self) -> dict:
        r = self.meta.setdefault("rebuild", {})
        r.setdefault("bpm", self.meta["out"]["bpm"])
        r.setdefault("name", f"{self.meta['name']} Rebuild")
        r.setdefault("lanes", [])
        r.setdefault("clips", [])
        if not r["clips"]:
            r["bpm"] = self.meta["out"]["bpm"]          # nothing in it yet: follow the song (it may have been warped again)
        return r

    def rebuild_state(self, prune: bool = False) -> dict:
        r = self.rebuild()
        if prune:                                       # blocks nothing uses any more (no undo to bring them back)
            used = {c["sid"] for c in r["clips"]}
            for sid in [s["id"] for s in self.samples().values() if s.get("block") and s["id"] not in used]:
                self.delete_sample(sid)
        return {**r, "song_bpm": self.meta["out"]["bpm"], "info": {sid: self.block_info(sid) for sid in {c["sid"] for c in r["clips"]}}}

    def block_info(self, sid: str) -> dict:
        s = self.samples()[sid]
        key = (self.id, sid, json.dumps(s["params"], sort_keys=True))
        if key not in _PEAKS:
            x = self.rendered_sample(sid)
            if len(_PEAKS) > 2000:
                _PEAKS.clear()
            _PEAKS[key] = {"secs": len(x) / SR, "peak": audio.rgb_waveform(x, per_second=100)["peak"]}
        return {**_PEAKS[key], "name": s["name"], "lane": s["lane"], "block": bool(s.get("block")),
                "t0": s["t0"], "part": s.get("part")}

    def put_rebuild(self, body: dict) -> set:
        """Save the timeline. Returns the ids of the lanes that sound different now."""
        r = self.rebuild()
        lanes = []
        for ln in body.get("lanes", r["lanes"]):
            lanes.append({"id": str(ln["id"])[:16], "name": str(ln.get("name") or "Lane")[:60], "src": ln.get("src"),
                          "mute": bool(ln.get("mute")), "solo": bool(ln.get("solo")),
                          **{k: float(ln.get(k) or 0) for k in SETTINGS}})
        ids = {ln["id"] for ln in lanes}
        clips = []
        for c in body.get("clips", r["clips"]):
            if c["sid"] not in self.samples():
                raise KeyError(f"no sample {c['sid']}")
            if c["lane"] not in ids:
                raise KeyError(f"no lane {c['lane']}")
            k = {"id": str(c["id"])[:16], "sid": c["sid"], "lane": c["lane"], "at": round(max(0.0, float(c["at"])), 6),
                 "off": round(max(0.0, float(c.get("off") or 0)), 6), "len": None if c.get("len") is None else round(float(c["len"]), 6)}
            if c.get("rev"):                            # plays backwards; off then counts from the sound's end
                k["rev"] = True
            if k["len"] is not None and k["len"] < 0.01:
                raise ValueError("That block would be empty")
            clips.append(k)
        if clips and max(self._clip_end(c) for c in clips) > 3600:
            raise ValueError("A rebuild can be up to an hour long")
        by = lambda cs: {i: sorted((json.dumps(c, sort_keys=True) for c in cs if c["lane"] == i)) for i in ids | {l["id"] for l in r["lanes"]}}
        old, new = by(r["clips"]), by(clips)
        r["lanes"], r["clips"] = lanes, clips
        if body.get("name"):
            r["name"] = str(body["name"]).strip()[:80] or r["name"]
        self.save()
        return {i for i in new if new[i] != old.get(i)}

    # ------------------------------------------------------------ song material
    def _song_lane(self, lane: str, cache: dict) -> np.ndarray:
        """A lane of the song as arranged: a stem, the full track, or one made in the app (samples, copies, steps)."""
        if lane not in cache:
            if lane in self.lane_files():
                cache[lane] = self.lane_array(lane)
            elif lane == "mix":
                cache[lane] = self.arranged_mix()
            else:
                cache.setdefault("+", self.extra_lanes())
                cache[lane] = cache["+"].get(lane)
        return cache[lane]

    def make_blocks(self, items: list[dict], part: str | None = None) -> list[dict]:
        """Copy stretches of the song: [{lane, t0, t1}]. Silent ones are left out.
        Returns [{sid, lane, t0, info}] in the same order."""
        o, cache, out = self.meta["out"], {}, []
        state = json.dumps([self.segs(), o.get("bpm")])
        for it in items:
            lane, t0, t1 = it["lane"], max(0.0, float(it["t0"])), float(it["t1"])
            x = self._song_lane(lane, cache)
            if x is None:
                continue
            seg = x[int(round(t0 * SR)): int(round(t1 * SR))]
            if len(seg) < 0.01 * SR or float(np.max(np.abs(seg))) < QUIET:
                continue
            sig = hashlib.md5(f"{state}|{lane}|{t0:.5f}|{t1:.5f}|".encode() + seg[::997].tobytes()).hexdigest()[:16]
            s = next((s for s in self.samples().values() if s.get("sig") == sig), None)      # added before: the same one
            if s is None:
                sid = uuid.uuid4().hex[:8]
                audio.save(self.path("samples", f"{sid}.wav"), seg)
                bar = lambda t: (t - o["bar1"]) / (240 / o["bpm"]) + 1
                s = {"id": sid, "name": f"{self.lane_label(lane)} {part or f'bar {bar(t0):.4g}'}", "lane": lane,
                     "t0": round(t0, 6), "t1": round(t1, 6), "duration": round(len(seg) / SR, 6), "pitch": None,
                     "label": f"{self.lane_label(lane)} · bars {bar(t0):.2f}–{bar(t1):.2f}",
                     "params": {"fade_in": 0.0, "fade_out": 0.0}, "created": time.time(), "block": True, "sig": sig}
                if part:
                    s["part"] = part
                self.samples()[sid] = s
            out.append({"sid": s["id"], "lane": lane, "t0": t0, "label": self.lane_label(lane), "info": self.block_info(s["id"])})
        self.save()
        return out

    def keep_block(self, sid: str) -> dict:
        """A block becomes an ordinary sample: in the Sampler's list, with its root note."""
        from . import sampler as smp
        s = self.samples()[sid]
        if s.pop("block", None):
            s["pitch"] = smp.detect_pitch(self.sample_raw(sid))
            self.save()
        return s

    # ------------------------------------------------------------ sound
    def _clip_len(self, c: dict) -> float:
        if c.get("len") is not None:
            return c["len"]
        return max(0.0, len(self.rendered_sample(c["sid"])) / SR - (c.get("off") or 0))

    def _clip_end(self, c: dict) -> float:
        return c["at"] + self._clip_len(c)

    def rebuild_seconds(self) -> float:
        """Its length, to the end of the last bar with something in it."""
        r = self.rebuild()
        end = max((self._clip_end(c) for c in r["clips"]), default=0.0)
        bar = 240.0 / r["bpm"]
        return math.ceil(end / bar - 1e-4) * bar

    def _carries_on(self, a: dict, b: dict) -> bool:
        """Does block b pick up exactly where a leaves off (the same audio, uncut)?"""
        if abs(self._clip_end(a) - b["at"]) > JOIN:
            return False
        if bool(a.get("rev")) != bool(b.get("rev")) or (a.get("rev") and a["sid"] != b["sid"]):
            return False
        sa, sb = self.samples()[a["sid"]], self.samples()[b["sid"]]
        ends, starts = (a.get("off") or 0) + self._clip_len(a), b.get("off") or 0
        if a["sid"] == b["sid"]:
            n = len(self.rendered_sample(a["sid"])) / SR
            d = abs(ends - starts) % n
            return min(d, n - d) < JOIN
        return bool(sa.get("block") and sb.get("block") and sa["lane"] == sb["lane"]
                    and ends <= sa["duration"] + JOIN and abs(sa["t0"] + ends - sb["t0"] - starts) < JOIN)

    def rebuild_lane(self, lid: str, n: int | None = None) -> np.ndarray | None:
        clips = sorted((c for c in self.rebuild()["clips"] if c["lane"] == lid), key=lambda c: c["at"])
        if not clips:
            return None
        n = n or int(round(self.rebuild_seconds() * SR))
        buf = np.zeros((n, 2), dtype=np.float32)
        for c in clips:
            x = self.rendered_sample(c["sid"])
            if c.get("rev"):
                x = x[::-1]
            start = int(round(c["at"] * SR))
            want = min(int(round(self._clip_end(c) * SR)) - start, n - start)      # to where the next one starts: no gap from rounding
            if want <= 0 or not len(x):
                continue
            o = int(round((c.get("off") or 0) * SR)) % len(x)
            # one play-through can be a sample short of the grid; a loop goes around by the sample's own length
            y = np.zeros((want, 2), dtype=np.float32)
            k = 0
            while k < want:
                m = min(want - k, len(x) - o)
                y[k:k + m] = x[o:o + m]
                k, o = k + m, 0
                if 0 < want - k <= 2:                  # a rounding leftover, not another time around
                    y[k:] = y[k - 1]
                    break
            e = min(EDGE, want // 2)
            if e and not any(self._carries_on(p, c) for p in clips if p is not c):
                y[:e] *= np.linspace(0, 1, e, dtype=np.float32)[:, None]
            if e and not any(self._carries_on(c, q) for q in clips if q is not c):
                y[-e:] *= np.linspace(1, 0, e, dtype=np.float32)[:, None]
            buf[start:start + want] += y
        return buf

    def rebuild_lanes(self) -> dict:
        """Lane audio for the player: rb:<lane id> -> samples."""
        n = int(round(self.rebuild_seconds() * SR))
        out = {}
        for ln in self.rebuild()["lanes"]:
            x = self.rebuild_lane(ln["id"], n)
            if x is not None:
                out[f"rb:{ln['id']}"] = x
        return out

    def rebuild_heard(self, progress=lambda p, m: None) -> list[tuple[dict, np.ndarray]]:
        """The lanes you'd hear, through their gain and EQ."""
        r = self.rebuild()
        solo = any(ln["solo"] for ln in r["lanes"])
        out = []
        for i, ln in enumerate(r["lanes"]):
            if not (ln["solo"] if solo else not ln["mute"]):
                continue
            progress(i / max(1, len(r["lanes"])), f"Rendering {ln['name']}")
            x = self.rebuild_lane(ln["id"])
            if x is None:
                continue
            if audio.eq_active(ln):
                x, _ = audio.eq3(x, ln)
            out.append((ln, x * float(10 ** (ln["gain_db"] / 20))))
        if not out:
            raise ValueError("There's nothing to hear in the rebuild yet")
        return out

    def rebuild_mix(self, progress=lambda p, m: None) -> np.ndarray:
        return np.sum([x for _, x in self.rebuild_heard(progress)], axis=0, dtype=np.float32)

    def export_rebuild(self, progress=lambda p, m: None) -> dict:
        from . import export as ex
        r = self.rebuild()
        mix = self.rebuild_mix(lambda p, m: progress(p * 0.8, m))
        folder = ex.EXPORTS / ex.safe(self.meta["name"])
        folder.mkdir(parents=True, exist_ok=True)
        key = self.meta["out"].get("key")
        f = folder / f"{ex.safe(r['name'])} {r['bpm']:g}{f' {key}' if key else ''}.wav"
        audio.save(f, mix)                             # 24-bit; turned down only if it would clip
        progress(1.0, "Exported")
        return {"path": str(f), "name": f.name}

    def _rebuild_sections(self, dur: float) -> list | None:
        """Section names for the new song, from the parts it was put together with (None: work them out as usual)."""
        from .sections import KINDS
        spans, clips = {}, self.rebuild()["clips"]
        for c in clips:
            part = self.samples()[c["sid"]].get("part")
            if part:
                k = (round(c["at"], 2), part)
                spans[k] = max(spans.get(k, 0), min(dur, self._clip_end(c)))
        starts = sorted(spans)
        if not starts or sum(e - k[0] for k, e in spans.items()) < dur / 2:
            return None
        starts = [s for i, s in enumerate(starts) if not i or s[0] - starts[i - 1][0] > 0.05]
        out = []
        for i, (t, name) in enumerate(starts):
            kind = next((k for k in KINDS if name.lower().startswith(k.lower())), next((k for k in KINDS if k.lower() in name.lower()), "Verse"))
            out.append({"t0": round(t, 4) if i else 0.0, "t1": round(starts[i + 1][0] if i + 1 < len(starts) else dur, 4), "kind": kind, "name": name[:30]})
        return out

    def rebuild_to_song(self, progress=lambda p, m: None) -> str:
        """The rebuild as a song of its own: a new project, warped and split already, its lanes the stems."""
        from . import project as proj
        r, o = self.rebuild(), self.meta["out"]
        heard = self.rebuild_heard(lambda p, m: progress(p * 0.5, m))
        peak = max(max(float(np.max(np.abs(x))) for _, x in heard), 1.0)        # turn them down together, so the balance stays
        lanes: dict[str, np.ndarray] = {}
        for ln, x in heard:
            base = re.sub(r"[^a-z0-9]+", "_", (ln.get("src") or ln["name"]).split(".")[-1].split(":")[0].lower()).strip("_") or "lane"
            if (ln.get("src") or "").startswith(("copy:", "steps:")) or base == "mix":
                base = re.sub(r"[^a-z0-9]+", "_", ln["name"].lower()).strip("_") or "lane"
            name, k = base, 2
            while name in lanes:
                name, k = f"{base}_{k}", k + 1
            lanes[name] = x / peak
        mix = np.sum(list(lanes.values()), axis=0, dtype=np.float32)
        pid = f"{proj.slug(r['name'])}-{uuid.uuid4().hex[:6]}"
        folder = proj.PROJECTS / pid
        (folder / "stems").mkdir(parents=True)
        progress(0.6, "Writing the new song")
        audio.save(folder / "source.wav", mix)
        audio.save(folder / "warped.wav", mix)
        (folder / "wave_source.json").write_text(json.dumps(audio.rgb_waveform(mix, per_second=400)))
        (folder / "wave_mix.json").write_text(json.dumps(audio.rgb_waveform(mix)))
        for i, (name, x) in enumerate(lanes.items()):
            progress(0.65 + 0.3 * i / len(lanes), f"Writing {name}")
            audio.save(folder / "stems" / f"{name}.wav", x)
            (folder / "stems" / f"wave_{name}.json").write_text(json.dumps(audio.rgb_waveform(x)))
        dur, beat = len(mix) / SR, 60.0 / r["bpm"]
        beats = [round(i * beat, 6) for i in range(int(dur / beat + 1e-6))]
        src = self.meta.get("analysis", {})
        p = proj.Project(folder)
        p.meta = {"id": pid, "name": r["name"], "source": "source.wav", "created": time.time(), "rebuilt_from": self.id,
                  "analysis": {**src, "duration": dur, "beats": beats, "downbeats": beats[::4], "bpm_detected": r["bpm"],
                               "bpm_grid": r["bpm"], "bar1": 0.0, "drift": [], "drift_max": 0.0, "beat_engine": "the rebuild's own grid"},
                  "grid": {**self.meta["grid"], "bpm": r["bpm"], "bar1": 0.0, "mode": "fixed", "key": o.get("key")},
                  "out": {"bpm": r["bpm"], "bar1": 0.0, "key": o.get("key"), "warp_engine": "none (a rebuild)", "duration": dur,
                          "src_duration": dur, "mode": "fixed", "stems": list(lanes)},
                  "stage": "ready"}
        secs = self._rebuild_sections(dur)
        if secs:
            p.meta["out"].update(sections=secs, sections_by="razormatic")
        p.save()
        progress(1.0, "Ready")
        return pid
