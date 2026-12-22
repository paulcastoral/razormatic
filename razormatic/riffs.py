"""Riffs for Harvest: the bass line, the guitar part, the keys: whatever stems the song has.

Each lane is turned into a picture of what's played on every 16th (which notes, how strongly).
Comparing those bar by bar shows which 1, 2 or 4-bar figures the song keeps coming back to.
A good riff to sample is one that
  - recurs (it's the hook, not a one-off fill)
  - loops: after its last bar the part goes back to its first one, so the seam is musical
  - is played strongly, with some movement, and with as little of the band under it as possible
Then a couple of single notes or stabs per lane, that start clean and ring on their own.

Everything is in song time, on the grid, ready for Project.grab(lane, t0, t1).
"""
from __future__ import annotations

import numpy as np

from . import audio
from . import sampler as smp
from .harvest import _db, _rms, bar_label

SAME = 0.82            # two bars this alike are the same figure
MIN_SCORE = 0.42
STEPS = 16


class LanePicture:
    """What a lane plays, per 16th: level (dB) and notes."""

    def __init__(self, x: np.ndarray, bpm: float, bar1: float, sr: int = audio.SR, low: bool = False):
        import librosa
        self.m = audio.mono(x).astype(np.float32)
        self.sr, self.bar1, self.bar = sr, bar1, 240.0 / bpm
        self.n = max(0, int((len(self.m) / sr - bar1) / self.bar + 1e-3))          # whole bars from bar 1
        self.level = step_levels(self.m, self.n, bar1, self.bar, sr)
        self.top = float(np.percentile(self.level, 95)) if self.n else -120.0
        self.moves = np.zeros(self.n)
        self.feat = np.zeros((self.n, 1), np.float32)
        if not self.n or self.top < -55:
            return
        y = librosa.resample(self.m, orig_sr=sr, target_sr=22050)
        hop = 512
        C = np.abs(librosa.cqt(y, sr=22050, hop_length=hop, fmin=librosa.note_to_hz("C1" if low else "C2"),
                               n_bins=48 if low else 60, bins_per_octave=12)).astype(np.float32)
        edges = (bar1 + np.arange(self.n * STEPS + 1) * self.bar / STEPS) * 22050 / hop
        cum = np.concatenate([np.zeros((C.shape[0], 1)), np.cumsum(C, axis=1)], axis=1)
        e = np.clip(np.round(edges).astype(int), 0, C.shape[1])
        S = (cum[:, e[1:]] - cum[:, e[:-1]]) / np.maximum(1, e[1:] - e[:-1])        # notes x 16ths
        S = np.log1p(S / (np.percentile(S.max(axis=0), 90) + 1e-9) * 20)
        lv = np.clip((self.level.reshape(-1) - (self.top - 30)) / 30, 0, 1)
        rise = np.maximum(0, np.diff(lv, prepend=0.0))
        # a note starting or changing: the level jumps, or the picture does
        turn = 1 - np.sum(S[:, 1:] * S[:, :-1], axis=0) / (np.linalg.norm(S[:, 1:], axis=0) * np.linalg.norm(S[:, :-1], axis=0) + 1e-6)
        turn = np.concatenate([[1.0], turn])
        self.moves = (((rise > 0.12) | (turn > 0.35)) & (lv > 0.3)).reshape(self.n, STEPS).sum(axis=1)
        S = S - S.mean(axis=1, keepdims=True)                 # what's always there says nothing
        S /= np.sqrt(np.mean(S ** 2)) + 1e-9
        r = (rise - rise.mean()) / (rise.std() + 1e-9) * np.sqrt(C.shape[0]) * 0.6
        F = np.concatenate([S, r[None]], axis=0).T.reshape(self.n, -1)
        self.feat = (F / (np.linalg.norm(F, axis=1, keepdims=True) + 1e-9)).astype(np.float32)
        self.sim = self.feat @ self.feat.T


def step_levels(m: np.ndarray, bars: int, bar1: float, bar: float, sr: int) -> np.ndarray:
    """RMS in dB of every 16th: [bars, 16]."""
    if not bars:
        return np.zeros((0, STEPS))
    cum = np.concatenate([[0.0], np.cumsum(m.astype(np.float64) ** 2)])
    e = np.clip(np.round((bar1 + np.arange(bars * STEPS + 1) * bar / STEPS) * sr).astype(int), 0, len(m))
    return (10 * np.log10((cum[e[1:]] - cum[e[:-1]]) / np.maximum(1, e[1:] - e[:-1]) + 1e-12)).reshape(bars, STEPS)


def _section(blocks: list[dict], t: float) -> dict | None:
    return next((b for b in blocks if b["a"] - 0.05 <= t < b["b"] - 0.05), None)


def find_riffs(pic: LanePicture, blocks: list[dict], rest: np.ndarray | None, most: int = 3) -> list[dict]:
    """The lane's best figures: [{b, bars, times, score}], best first. rest: step_levels of everything else."""
    if pic.n < 2 or pic.top < -55:
        return []
    sim, found = pic.sim, []
    loud = pic.level.max(axis=1)
    power = 10 * np.log10(np.mean(10 ** (pic.level / 10), axis=1) + 1e-12)
    ref = float(np.percentile(power, 90))
    for b in range(pic.n):
        for L in (1, 2, 4):
            if b + L > pic.n or np.min(loud[b:b + L]) < pic.top - 14:       # it has to play in every bar
                continue
            bl = _section(blocks, pic.bar1 + b * pic.bar)
            if bl and pic.bar1 + (b + L) * pic.bar > bl["b"] + 0.1:         # and stay inside one section
                continue
            # a figure that's really a shorter one going round twice is offered as the shorter one
            if L > 1 and np.mean([sim[b + i, b + i + L // 2] for i in range(L // 2)]) > 0.9:
                continue
            moves = float(np.mean(pic.moves[b:b + L]))
            if moves < 1:
                continue
            p = np.arange(0, pic.n - L + 1)
            match = np.mean([sim[b + i, p + i] for i in range(L)], axis=0)
            times, last = 1, None                                          # how often it's played, not counting overlaps
            for q in p[match > SAME]:
                if abs(q - b) >= L and (last is None or q - last >= L):
                    times, last = times + 1, q
            after = float(sim[b, b + L]) if b + L < pic.n else 0.0          # does the part itself go round here?
            before = float(sim[b - 1, b + L - 1]) if b else 0.0
            clean = 0.5
            if rest is not None and len(rest) >= b + L:
                clean = float(np.clip((power[b:b + L].mean() - 10 * np.log10(np.mean(10 ** (rest[b:b + L] / 10)) + 1e-12) + 15) / 20, 0, 1))
            off = (b - round((bl["a"] - pic.bar1) / pic.bar)) % L if bl else b % L
            score = (0.27 * min(1.0, np.log2(times) / 3) + 0.22 * max(0.0, after, before)
                     + 0.2 * float(np.clip(1 + (power[b:b + L].mean() - ref) / 12, 0, 1))
                     + 0.16 * min(1.0, moves / 5) + 0.15 * clean
                     + (0.06 if off == 0 else 0.0) + (0.05 if L == 2 else 0.0 if L == 4 else -0.04))
            found.append({"b": b, "bars": L, "times": times, "score": round(float(score), 3)})
    found.sort(key=lambda f: -f["score"])
    out: list[dict] = []
    for f in found:
        if f["score"] < MIN_SCORE or len(out) >= most:
            break
        # not another go at one that's already in the list (even starting from another of its bars)
        if all(np.mean([max(sim[f["b"] + i, c["b"] + j] for j in range(c["bars"])) for i in range(f["bars"])]) < 0.75 for c in out):
            out.append(f)
    return out


def find_notes(x: np.ndarray, pic: LanePicture, rest: np.ndarray | None, bpm: float, bar1: float, most: int = 2) -> list[dict]:
    """Single notes / stabs that start clean and have room to ring: different pitches, best first."""
    if pic.top < -55:
        return []
    m, sr = pic.m, pic.sr
    on = [t for t, _ in smp.onsets(x, sr, percussive=False)]
    top = float(np.percentile(np.abs(m), 99.5))
    cands, hop = [], 256
    for i, t in enumerate(on):
        nxt = on[i + 1] if i + 1 < len(on) else len(m) / sr
        a = max(0, int((t - 0.002) * sr))
        b = min(len(m), a + int(min(nxt - t - 0.01, 1.6, 240 / bpm) * sr))
        if b - a < 0.18 * sr:
            continue
        seg = m[a:b]
        n = len(seg) // hop
        env = np.sqrt(np.mean(seg[:n * hop].reshape(n, hop) ** 2, axis=1))
        pk = float(env.max())
        if float(np.max(np.abs(seg))) < top * 0.4 or int(np.argmax(env)) * hop > 0.12 * sr:      # quiet, or it swells in
            continue
        above = np.nonzero(env > pk * 10 ** (-32 / 20))[0]
        b = a + min(len(seg), (int(above[-1]) + 2) * hop)
        first = np.nonzero(np.abs(seg) > np.max(np.abs(seg)) * 0.05)[0][0]        # right on the attack: a pad has to feel tight
        a += max(0, int(first) - int(0.003 * sr))
        secs = (b - a) / sr
        if secs < 0.15:
            continue
        ring = _db(pk) - _db(_rms(m, a - int(0.03 * sr), a - int(0.004 * sr)))       # how quiet it was just before
        if ring < 9:
            continue
        s = 0.0
        if rest is not None:
            k = int((t - bar1) / (240 / bpm) * STEPS)
            flat = rest.reshape(-1)
            if 0 <= k < len(flat):
                s = float(np.clip((_db(pk) - flat[k] + 10) / 20, 0, 1))
        cands.append({"t0": round(a / sr, 4), "t1": round(b / sr, 4), "a": a, "b": b,
                      "score": round(min(ring, 40) / 40 + min(secs, 0.9) / 0.9 * 0.7 + s * 0.6 + pk / (top + 1e-9) * 0.3, 3)})
    cands.sort(key=lambda c: -c["score"])
    out, seen = [], set()
    for c in cands[:10]:                                        # pitch is the slow part: only for the best few
        p = smp.detect_pitch(m[c["a"]:c["b"]], sr)
        note = p["note"] if p else None
        if note in seen:
            continue
        seen.add(note)
        c["note"] = f"{note}{int(round(p['midi'])) // 12 - 1}" if p and p["confidence"] == "clear" else note
        out.append(c)
        if len(out) >= most:
            break
    return out


def find(lanes: dict, labels: dict, everything: dict, blocks: list[dict], bpm: float, bar1: float, sr: int = audio.SR,
         progress=lambda p, m: None) -> list[dict]:
    """lanes: {name: audio} to look in; labels: what to call each; everything: {name: audio}, the whole band."""
    out = []
    bar = 240.0 / bpm
    bars = max((int((len(x) / sr - bar1) / bar + 1e-3) for x in everything.values()), default=0)
    power = {n: 10 ** (step_levels(audio.mono(x), bars, bar1, bar, sr) / 10) for n, x in everything.items()} if bars > 0 else {}
    whole = sum(power.values()) if power else None
    loudest = max((float(np.sqrt(np.mean(audio.mono(x) ** 2))) for x in lanes.values()), default=0.0)
    for i, (lane, x) in enumerate(lanes.items()):
        who = labels[lane]
        progress(i / max(1, len(lanes)), f"Finding {who.lower()} parts")
        if float(np.sqrt(np.mean(audio.mono(x) ** 2))) < loudest * 10 ** (-32 / 20):        # only leftovers in this stem
            continue
        kind = "bass" if lane.split(".")[-1] == "bass" else "melody"
        pic = LanePicture(x, bpm, bar1, sr, low=kind == "bass")
        rest = 10 * np.log10(np.maximum(whole - power.get(lane, 0), 0) + 1e-12) if whole is not None else None
        few = len(lanes) > 5
        for n, f in enumerate(find_riffs(pic, blocks, rest, 3 if kind == "bass" or not few else 2)):
            t0 = max(0.0, bar1 + f["b"] * bar)
            sec = _section(blocks, t0)
            out.append({"kind": kind, "role": "loop", "loop": True, "lane": lane, "t0": round(t0, 4), "t1": round(bar1 + (f["b"] + f["bars"]) * bar, 4),
                        "times": f["times"], "score": f["score"], "at": bar_label(t0, bpm, bar1),
                        "label": " · ".join(filter(None, [f"{who} riff {n + 1}", sec["name"] if sec else f"bar {f['b'] + 1}", f"{f['bars']} bar{'s' if f['bars'] > 1 else ''}"]))})
        for n, c in enumerate(find_notes(x, pic, rest, bpm, bar1, 3 if kind == "bass" else 2)):
            out.append({"kind": kind, "role": "bass" if kind == "bass" else "chord", "loop": False, "lane": lane, "t0": c["t0"], "t1": c["t1"],
                        "score": c["score"], "at": bar_label(c["t0"] + 0.02, bpm, bar1),
                        "label": " · ".join(filter(None, [f"{who} {'note' if kind == 'bass' else 'stab'} {c['note'] or n + 1}", f"{c['t1'] - c['t0']:.1f}s"]))})
    out.sort(key=lambda f: f["kind"] != "bass")          # bass first, then the rest in lane order
    return out
