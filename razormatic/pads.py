"""DJS-1000 pad layout: sort samples into roles and lay them out on the 16 pads.

The layout (and pad settings) follow how the pads get played:
  1-4   core drums      kick, snare/clap, closed hat, one more drum     One-Shot, Quantize on
  5-8   perc & FX       shaker/perc, open hat, clap/perc, riser/crash   One-Shot (hats choke each other)
  9-12  bass & melodic  bass, chords, stabs, keys                       Gate, Master Tempo off (for Scale Mode)
  13-16 loops & vocals  loops, vocal phrases, stems                     Loop, Master Tempo on

A sample's role comes from, in order: what it's called ("kick", "OH", "vox"), which lane it
was cut from (Split deeper gives drums.kick, drums.hats …), and finally how it sounds.
"""
from __future__ import annotations

import re

import numpy as np

from . import audio

SECTIONS = [("Core drums", range(0, 4)), ("Perc & FX", range(4, 8)), ("Bass & melodic", range(8, 12)), ("Loops & vocals", range(12, 16))]

# preferred roles per pad, best first
SLOTS = [
    ["kick"], ["snare", "clap"], ["hat_closed", "shaker"], ["kick", "snare", "clap", "tom", "perc"],
    ["shaker", "perc", "tom"], ["hat_open", "ride"], ["clap", "perc", "snare", "tom"], ["crash", "riser", "fx", "ride"],
    ["bass"], ["chord", "melodic"], ["melodic", "chord"], ["melodic", "chord", "fx", "vocal_shot"],
    ["loop", "vocal"], ["loop", "vocal"], ["vocal", "loop"], ["loop", "vocal"],
]
SECTION_OF = {r: 0 for r in ("kick", "snare", "clap", "hat_closed", "tom")}
SECTION_OF.update({r: 1 for r in ("shaker", "perc", "hat_open", "ride", "crash", "riser", "fx")})
SECTION_OF.update({r: 2 for r in ("bass", "chord", "melodic", "vocal_shot")})
SECTION_OF.update({r: 3 for r in ("loop", "vocal")})

LABEL = {"kick": "Kick", "snare": "Snare", "clap": "Clap", "hat_closed": "Closed hat", "hat_open": "Open hat",
         "shaker": "Shaker", "perc": "Perc", "tom": "Tom", "crash": "Crash", "ride": "Ride", "riser": "Riser",
         "fx": "FX", "bass": "Bass", "chord": "Chord", "melodic": "Melodic", "vocal_shot": "Vocal hit",
         "loop": "Loop", "vocal": "Vocal"}
SHORT = {"kick": "KICK", "snare": "SNR", "clap": "CLAP", "hat_closed": "CH", "hat_open": "OH", "shaker": "SHK",
         "perc": "PERC", "tom": "TOM", "crash": "CRSH", "ride": "RIDE", "riser": "RISE", "fx": "FX", "bass": "BASS",
         "chord": "CHRD", "melodic": "MEL", "vocal_shot": "VOX", "loop": "LOOP", "vocal": "VOX"}

NAME_HINTS = [  # (pattern, role) — checked in order
    (r"\b(kick|kik|bd|bassdrum)\b", "kick"), (r"\b(snare|sd|snr)\b", "snare"), (r"\bclap\b", "clap"),
    (r"\b(oh|open ?hat|ohh)\b", "hat_open"), (r"\b(ch|closed ?hat|hh|hat|hihat|hi-hat)\b", "hat_closed"),
    (r"\b(shaker|shkr|tamb|tambourine)\b", "shaker"), (r"\b(tom|toms)\b", "tom"), (r"\b(crash|cymbal)\b", "crash"),
    (r"\bride\b", "ride"), (r"\b(riser|sweep|uplifter|whoosh)\b", "riser"), (r"\b(fx|sfx|impact|noise)\b", "fx"),
    (r"\b(perc|conga|bongo|rim|cowbell|clave)\b", "perc"), (r"\b(bass|sub|808)\b", "bass"),
    (r"\b(chord|stab|pad)\b", "chord"), (r"\b(keys|piano|rhodes|organ|synth|lead|guitar|gtr|horn|brass|string)\b", "melodic"),
    (r"\b(vox|vocal|voice|acapella|acap|shout|chant)\b", "vocal"), (r"\b(loop|groove|break|beat)\b", "loop"),
]
LANE_HINTS = {"drums.kick": "kick", "drums.snare": "snare", "drums.toms": "tom", "drums.ride": "ride",
              "drums.crash": "crash", "bass": "bass", "piano": "chord", "guitar": "melodic"}


def effective_seconds(x: np.ndarray, sr: int, floor_db: float = -40) -> float:
    """How long it actually sounds (until it drops 40 dB under its peak)."""
    m = np.abs(audio.mono(x))
    if not len(m) or m.max() <= 0:
        return 0.0
    hop = 256
    env = np.sqrt(np.convolve(m ** 2, np.ones(hop) / hop, mode="same"))[::hop]
    above = np.nonzero(env >= m.max() * 10 ** (floor_db / 20) * 0.7)[0]
    return float((above[-1] + 1) * hop / sr) if len(above) else 0.0


def features(x: np.ndarray, sr: int) -> dict:
    m = audio.mono(x).astype(np.float64)
    n = min(len(m), int(0.5 * sr))                  # judge a hit by its first half second
    seg = m[:n] if n > 256 else m
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
    freqs = np.fft.rfftfreq(len(seg), 1 / sr)
    total = spec.sum() + 1e-12
    centroid = float((freqs * spec).sum() / total)
    low = float(spec[freqs < 150].sum() / total)
    high = float(spec[freqs > 5000].sum() / total)
    # tonal: how much of the energy sits in a few sharp peaks (notes) rather than spread out (noise)
    k = max(5, int(len(spec) * 0.005))
    tonal = float(np.sort(spec)[-k:].sum() / total)
    return {"centroid": centroid, "low": low, "high": high, "tonal": tonal, "dur": effective_seconds(x, sr), "len": len(x) / sr}


def classify(s: dict, x: np.ndarray, sr: int = audio.SR, beat: float = 0.5) -> tuple[str, str]:
    """(role, why) for a sample or pad."""
    role, why = _classify(s, x, sr, beat)
    if (s.get("lane") or "").startswith("drums") and role in ("bass", "chord", "melodic", "vocal_shot"):
        role = "perc"                          # cut from the drums: a drum, even if it rings
    return role, why


def _classify(s: dict, x: np.ndarray, sr: int, beat: float) -> tuple[str, str]:
    name = re.sub(r"[_\-.]+", " ", (s.get("name") or "").lower())
    lane = s.get("lane") or ""
    looped = bool((s.get("params") or {}).get("loop") or s.get("loop"))
    f = features(x, sr)
    long = f["len"] >= max(1.2, 1.9 * beat)          # about two beats or more
    for pat, role in NAME_HINTS:
        if re.search(pat, name):
            if role == "vocal" and not long:
                return "vocal_shot", "name"
            if role in ("kick", "snare", "clap", "hat_closed", "hat_open", "perc", "tom") and long and looped:
                return "loop", "name + loop"
            if role in ("bass", "chord", "melodic") and long and looped:
                return "loop", "name + loop"          # a bass line going round is a loop, not a note to play
            return role, "name"
    if looped or (long and lane in ("drums", "mix", "other") and not lane.startswith("drums.")):
        return ("vocal" if lane.startswith("vocals") else "loop"), "loop"
    if lane.startswith("vocals"):
        return ("vocal" if long else "vocal_shot"), "lane"
    if lane in LANE_HINTS:
        return LANE_HINTS[lane], "lane"
    if lane == "drums.hats":
        return ("hat_open" if f["dur"] > 0.25 else "hat_closed"), "lane + length"
    # by sound
    if f["low"] > 0.45 and f["centroid"] < 900:
        return ("bass" if f["dur"] > 0.6 and f["tonal"] > 0.5 else "kick"), "sound"
    if f["high"] > 0.35 or f["centroid"] > 5000:
        if f["dur"] > 1.0:
            return "crash", "sound"
        return ("hat_open" if f["dur"] > 0.25 else "hat_closed"), "sound"
    if f["tonal"] < 0.3 and 900 < f["centroid"] <= 5000:
        return ("snare" if f["dur"] < 0.5 else "fx"), "sound"
    if f["tonal"] > 0.5 and f["dur"] > 0.3:
        return ("bass" if f["centroid"] < 300 else "chord" if f["dur"] > 0.8 else "melodic"), "sound"
    return "perc", "sound"


def layout(cands: list[dict]) -> list[dict | None]:
    """cands: [{key, role, ...}] in order of preference (newest first). Returns 16 pads."""
    pads: list[dict | None] = [None] * 16
    used = set()
    for i, prefs in enumerate(SLOTS):                       # best fit first, pad by pad
        for role in prefs:
            c = next((c for c in cands if c["key"] not in used and c["role"] == role), None)
            if c:
                pads[i] = c
                used.add(c["key"])
                break
    for c in cands:                                         # anything left: an empty pad in its own section
        if c["key"] in used:
            continue
        sec = SECTION_OF.get(c["role"], 1)
        free = next((i for i in SECTIONS[sec][1] if pads[i] is None), None)
        if free is not None:
            pads[free] = c
            used.add(c["key"])
    return pads


def settings(i: int, role: str | None) -> dict:
    """The pad's mode, the way the layout is meant to be played."""
    sec = i // 4
    if sec == 0:
        st = {"mode": "One-Shot", "quantize": True, "master_tempo": False}
    elif sec == 1:
        st = {"mode": "One-Shot", "quantize": True, "master_tempo": False}
    elif sec == 2:
        st = {"mode": "Gate" if role in ("bass", "melodic", "chord") else "One-Shot", "quantize": True, "master_tempo": False}
    else:
        st = {"mode": "Loop", "quantize": True, "master_tempo": True}
    st["choke"] = 1 if role in ("hat_closed", "hat_open") else None
    return st
