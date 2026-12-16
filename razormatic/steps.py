"""Drum step lanes: a 16th-note pattern of samples, repeated over a stretch of bars.

A lane is {id, name, bars, swing, start, end, rows: [{sid, gain_db, choke, mute, steps}]}.
A row made from a sampler pad also keeps the pad's `params` and `name` (a slice of
its sample); otherwise it plays the sample with the sample's own settings.
where `steps` holds one velocity (0 = off, up to 1) per 16th, `bars` is the pattern
length (1, 2 or 4), and `start` / `end` are bar numbers (0 = bar 1) the pattern
repeats across. Swing pushes every second 16th late by that fraction of a 16th.
"""
from __future__ import annotations

import numpy as np

STEPS_PER_BAR = 16
MAX_ROWS = 12
CHOKE_FADE = 0.004   # seconds: how fast a choked hit fades when the next one lands


def new_lane(lid: str, name: str, total_bars: int) -> dict:
    return {"id": lid, "name": name, "bars": 1, "swing": 0.0, "start": 0,
            "end": max(1, total_bars), "rows": []}


def clean_row(r: dict, bars: int) -> dict:
    n = bars * STEPS_PER_BAR
    st = [round(min(1.0, max(0.0, float(v))), 3) for v in (r.get("steps") or [])][:n]
    st += [0.0] * (n - len(st))
    out = {"sid": str(r["sid"]), "gain_db": float(r.get("gain_db", 0.0)),
           "choke": bool(r.get("choke", True)), "mute": bool(r.get("mute", False)), "steps": st}
    if isinstance(r.get("params"), dict):
        out["params"] = dict(r["params"])
        out["name"] = str(r.get("name") or "")[:60]
    return out


def clean_lane(lane: dict, patch: dict, total_bars: int) -> dict:
    """Apply an edit to a lane, keeping every value in range."""
    out = dict(lane)
    if "name" in patch:
        out["name"] = str(patch["name"])[:40] or lane["name"]
    if "bars" in patch:
        out["bars"] = int(patch["bars"]) if int(patch["bars"]) in (1, 2, 4) else lane["bars"]
    if "swing" in patch:
        out["swing"] = round(min(0.75, max(0.0, float(patch["swing"]))), 3)
    if "start" in patch:
        out["start"] = int(max(0, min(total_bars - 1, int(patch["start"]))))
    if "end" in patch:
        out["end"] = int(patch["end"])
    out["end"] = int(max(out["start"] + 1, min(total_bars, out["end"])))
    rows = patch["rows"] if "rows" in patch else lane["rows"]
    if "bars" in patch and "rows" not in patch and out["bars"] != lane["bars"]:
        # growing the pattern repeats what's there; shrinking keeps the start
        n = out["bars"] * STEPS_PER_BAR
        rows = [dict(r, steps=[r["steps"][i % len(r["steps"])] for i in range(n)]) for r in rows]
    out["rows"] = [clean_row(r, out["bars"]) for r in rows[:MAX_ROWS]]
    return out


def hit_times(lane: dict, bpm: float, bar1: float, duration: float) -> list[list[tuple[float, float]]]:
    """Per row: (seconds, velocity) for every hit the lane plays."""
    six = 60.0 / bpm / 4
    bar = 16 * six
    out = []
    for r in lane["rows"]:
        hits = []
        if not r.get("mute"):
            for b in range(lane["start"], lane["end"]):
                pb = (b - lane["start"]) % lane["bars"]
                for s in range(STEPS_PER_BAR):
                    v = r["steps"][pb * STEPS_PER_BAR + s]
                    if v <= 0:
                        continue
                    t = bar1 + b * bar + s * six + (lane["swing"] * six if s % 2 else 0.0)
                    if 0 <= t < duration:
                        hits.append((t, v))
        out.append(hits)
    return out


def render_lane(lane: dict, samples, bpm: float, bar1: float, duration: float, sr: int) -> np.ndarray | None:
    """The lane as one stereo buffer the length of the track.
    `samples` gives each row's audio: a dict of sid -> audio, or a function of the row."""
    get = samples if callable(samples) else (lambda r: samples.get(r["sid"]))
    n = int(round(duration * sr))
    buf = np.zeros((n, 2), dtype=np.float32)
    fade = max(1, int(CHOKE_FADE * sr))
    anything = False
    for r, hits in zip(lane["rows"], hit_times(lane, bpm, bar1, duration)):
        x = get(r)
        if x is None or not len(x) or not hits:
            continue
        g = float(10 ** (r.get("gain_db", 0) / 20))
        starts = [int(round(t * sr)) for t, _ in hits]
        for i, ((_, v), a) in enumerate(zip(hits, starts)):
            m = min(len(x), n - a)
            cut = r.get("choke", True) and i + 1 < len(starts) and starts[i + 1] - a < m
            if cut:
                m = max(1, starts[i + 1] - a)
            seg = x[:m] * (g * v)
            if cut:
                k = min(fade, m)
                seg = seg.copy()
                seg[-k:] *= np.linspace(1, 0, k, dtype=np.float32)[:, None]
            buf[a:a + m] += seg
            anything = True
    return buf if anything else None
