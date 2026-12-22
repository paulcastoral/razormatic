"""Harvest: scan a song for things worth sampling.

  hits    clean one-shot drum hits (kick, snare / clap, hats, perc, crash) from the drum stem
          (or its split-deeper parts), cleanest first: loud against what's around them
  loops   one per section kind, on the downbeat: a 2-bar drum loop (called a Break when the
          rest of the band drops out) and a 4-bar groove of the whole mix
  riffs   bass lines, guitar and keys parts, single notes and stabs (riffs.py)
  vocals  sung phrases from the vocal stem, from where they start to where they breathe

Everything is in song time (after edit-mode changes), ready for Project.grab(lane, t0, t1).
"""
from __future__ import annotations

import numpy as np

from . import audio
from . import pads as pads_mod
from . import sampler as smp

HIT_ROLES = ("kick", "snare", "clap", "hat_closed", "hat_open", "perc", "tom", "crash", "ride", "shaker")
PER_ROLE = 3


def _db(x: float) -> float:
    return 20 * np.log10(max(x, 1e-9))


def _rms(m: np.ndarray, a: int, b: int) -> float:
    seg = m[max(0, a):max(a + 1, b)]
    return float(np.sqrt(np.mean(seg ** 2))) if len(seg) else 0.0


def bar_label(t: float, bpm: float, bar1: float) -> str:
    beats = (t - bar1) / (60 / bpm)
    b = int(np.floor(beats + 1e-6))
    return f"{b // 4 + 1}.{b % 4 + 1}"


def find_hits(lanes: dict, others: np.ndarray | None, bpm: float, bar1: float, sr: int = audio.SR) -> list[dict]:
    """lanes: {lane name: audio} to look for hits in."""
    out = []
    om = audio.mono(others) if others is not None else None
    for lane, x in lanes.items():
        m = audio.mono(x).astype(np.float32)
        if not len(m) or np.max(np.abs(m)) < 1e-4:
            continue
        on = [t for t, _ in smp.onsets(x, sr, percussive=True)]       # drum hits: aubio's hfc if it's there
        on = [t for t in on if t * sr < len(m) - sr * 0.05]
        peak_all = float(np.max(np.abs(m)))
        hop = 256
        for i, t in enumerate(on):
            nxt = on[i + 1] if i + 1 < len(on) else len(m) / sr
            length = float(np.clip(nxt - t, 0.06, min(0.8, 60 / bpm)))
            a, b = int((t - 0.003) * sr), int((t + length) * sr)
            if a < 0:
                continue
            # end it where the hit has died away (−40 dB from its peak), not at the next hit
            ms = m[a:b]
            pk = float(np.max(np.abs(ms)))
            n = len(ms) // hop
            if n > 2:
                env = np.sqrt(np.mean(ms[:n * hop].reshape(n, hop) ** 2, axis=1))
                above = np.nonzero(env > pk * 0.01)[0]
                if len(above):
                    b = a + min(len(ms), (above[-1] + 2) * hop)
                    length = max(0.06, (b - a) / sr - 0.003)
            seg = x[a:b]
            if pk < peak_all * 0.12:                      # too quiet to be a main hit
                continue
            role, _ = pads_mod.classify({"lane": lane, "name": ""}, seg, sr, 60 / bpm)
            if role not in HIT_ROLES:
                continue
            before = _rms(m, a - int(0.03 * sr), a)        # what's still ringing just before it
            bleed = _rms(om, a, b) if om is not None else 0.0
            clean = _db(pk) - max(_db(before), _db(bleed) - 6)
            out.append({"kind": "hit", "role": role, "lane": lane, "t0": round(t - 0.003, 4), "t1": round(t + length, 4),
                        "score": round(float(clean), 1), "label": pads_mod.LABEL[role], "at": bar_label(t, bpm, bar1)})
    # the cleanest few of each kind, not all from the same spot
    best = []
    for role in HIT_ROLES:
        picks = sorted((h for h in out if h["role"] == role), key=lambda h: -h["score"])
        chosen = []
        for h in picks:
            if all(abs(h["t0"] - c["t0"]) > 1.0 for c in chosen):
                chosen.append(h)
            if len(chosen) >= PER_ROLE:
                break
        for n, h in enumerate(chosen):          # Kick, Kick 2, Kick 3 (where they sit is in "at")
            if n:
                h["label"] = f"{h['label']} {n + 1}"
        best += chosen
    return best


def find_loops(blocks: list[dict], lanes: dict, bpm: float, bar1: float, sr: int = audio.SR) -> list[dict]:
    """blocks: song sections in song time [{a, b, name, kind}]."""
    bar = 240.0 / bpm
    out, seen = [], set()
    drums = lanes.get("drums")
    rest = [v for k, v in lanes.items() if k not in ("drums",) and not k.startswith("drums.") and k != "mix"]
    for bl in blocks:
        a = bar1 + np.ceil((bl["a"] - bar1) / bar - 1e-6) * bar      # first downbeat in the section
        bars = int((bl["b"] - a) / bar + 1e-6)
        if bars < 2 or bl["kind"] in seen:
            continue
        seen.add(bl["kind"])
        if drums is not None:
            n = 2
            d = _rms(audio.mono(drums), int(a * sr), int((a + n * bar) * sr))
            r = max((_rms(audio.mono(v), int(a * sr), int((a + n * bar) * sr)) for v in rest), default=0.0)
            if d > 1e-3:
                brk = _db(d) - _db(r) > 12                             # the band drops out: a break
                out.append({"kind": "loop", "role": "loop", "lane": "drums", "t0": round(a, 4), "t1": round(a + n * bar, 4),
                            "score": round(float(_db(d) - _db(r)), 1),
                            "label": f"{'Break' if brk else 'Drum loop'} · {bl['name']} · {n} bars"})
        if "mix" in lanes and bars >= 4:
            out.append({"kind": "loop", "role": "loop", "lane": "mix", "t0": round(a, 4), "t1": round(a + 4 * bar, 4),
                        "score": 0.0, "label": f"Groove · {bl['name']} · 4 bars"})
    out.sort(key=lambda l: (not l["label"].startswith("Break"), l["lane"] != "drums"))
    return out


def _split_long(env: np.ndarray, i: int, j: int, most: int) -> list[tuple[int, int]]:
    """A run of singing longer than `most` frames is cut at its quietest dip (a breath), again
    and again, until every piece fits."""
    if j - i <= most:
        return [(i, j)]
    lo, hi = i + (j - i) // 5, j - (j - i) // 5
    sm = np.convolve(env[lo:hi], np.ones(5) / 5, mode="same")
    k = lo + int(np.argmin(sm))
    return _split_long(env, i, k, most) + _split_long(env, k, j, most)


def find_vocals(x: np.ndarray | None, lane: str, bpm: float, bar1: float, sr: int = audio.SR, most: int = 10) -> list[dict]:
    if x is None:
        return []
    m = audio.mono(x)
    hop = int(0.02 * sr)
    n = len(m) // hop
    if not n:
        return []
    env = np.sqrt(np.mean(m[:n * hop].reshape(n, hop) ** 2, axis=1))
    top = float(np.percentile(env, 99))
    if top < 10 ** (-50 / 20):             # nobody sings on this one: only leftovers in the stem
        return []
    on = env > top * 10 ** (-24 / 20)
    # join little gaps (breaths inside a phrase), drop blips
    phrases, i = [], 0
    while i < n:
        if not on[i]:
            i += 1
            continue
        j = i
        while j < n and (on[j] or (j + 12 < n and on[j:j + 12].any())):
            j += 1
        for u, v in _split_long(env, i, j, int(8 * sr / hop)):
            if (v - u) * hop / sr >= 0.4:
                phrases.append((u * hop / sr, v * hop / sr, float(env[u:v].mean())))
        i = j + 1
    six = 60 / bpm / 4
    out = []
    for a, b, lvl in sorted(phrases, key=lambda p: -p[2])[:most]:
        g = bar1 + round((a - bar1) / six) * six                         # onto a 16th when it's close
        start = g if abs(g - a) < 0.06 else a - 0.01
        out.append({"kind": "vocal", "role": "vocal" if b - a > 1.2 else "vocal_shot", "lane": lane,
                    "t0": round(max(0.0, start), 4), "t1": round(b + 0.15, 4), "score": round(float(_db(lvl)), 1),
                    "at": bar_label(a, bpm, bar1), "label": f"{b - a:.1f}s"})
    out.sort(key=lambda v: v["t0"])
    for n, v in enumerate(out):
        v["label"] = f"Vocal {n + 1} · {v['label']}"
    return out
