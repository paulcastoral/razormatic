"""Song sections from all-in-one (mir-aidj), via the all-in-one-infer fork.

all-in-one hears a song's structure from its stems: intro, verse, chorus, bridge, break,
instrumental, solo, outro. Razormatic keeps Beat This!'s grid and uses all-in-one only for where
sections start and what they are: each start is moved to the nearest bar line of the grid, and
its BPM and beats are ignored.

The fork replaces NATTEN (whose current releases no longer have what all-in-one needs, and whose
last one that does won't build with today's PyTorch) with plain PyTorch, and madmom with a pip
package, so it installs with `uv sync`. It runs on the CPU (it doesn't do MPS), in its own process,
one heavy model at a time (heavy.py), on the song's own stems, so no second Demucs run.
"""
from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path

import numpy as np

log = logging.getLogger("razormatic")

# all-in-one's labels -> Razormatic's section kinds ("start" / "end" are the silence around the song)
KIND = {"intro": "Intro", "verse": "Verse", "chorus": "Chorus", "bridge": "Bridge", "break": "Break",
        "inst": "Instrumental", "solo": "Solo", "outro": "Outro"}


def available() -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec("allin1_infer") is not None
    except Exception:
        return False


def four_stems(lanes: dict[str, Path], mix: Path, out_dir: Path) -> dict[str, Path]:
    """all-in-one wants drums / bass / vocals / other. Split-deeper parts are summed back into their
    stem; anything else (guitar, piano, the instrument lanes) goes into "other"."""
    import soundfile as sf
    groups: dict[str, list[Path]] = {"drums": [], "bass": [], "vocals": [], "other": []}
    for name, f in lanes.items():
        top = name.split(".", 1)[0]
        if "." in name and name.split(".", 1)[0] in lanes:
            continue                                   # a part of a stem we already have whole
        groups[top if top in ("drums", "bass", "vocals") else "other"].append(f)
    out_dir.mkdir(parents=True, exist_ok=True)
    x_mix, sr = sf.read(str(mix), dtype="float32", always_2d=True)
    n, ch = x_mix.shape

    def load(f: Path) -> np.ndarray:                   # any stem, lined up with the mix (length, channels)
        z, _ = sf.read(str(f), dtype="float32", always_2d=True)
        z = z[:n]
        if len(z) < n:
            z = np.pad(z, ((0, n - len(z)), (0, 0)))
        return z[:, :ch] if z.shape[1] >= ch else np.repeat(z[:, :1], ch, 1)

    files = {}
    for k, fs in groups.items():
        y = sum((load(f) for f in fs), np.zeros_like(x_mix))
        if k == "other" and not fs:                    # no "other" lane: what the three don't cover
            y = x_mix - sum((load(f) for g in ("drums", "bass", "vocals") for f in groups[g]), np.zeros_like(x_mix))
        files[k] = out_dir / f"{k}.wav"
        sf.write(str(files[k]), y.astype(np.float32), sr, subtype="FLOAT")
    return files


def to_sections(segments: list[dict], duration: float, bpm: float, bar1: float) -> list[dict]:
    """all-in-one's segments -> [{t0, t1, kind, name}] on the grid: starts on bar lines, the
    silence before / after merged into the first / last section, repeats numbered."""
    bar = 240.0 / bpm
    snap = lambda t: max(0.0, bar1 + round((t - bar1) / bar) * bar)
    starts: list[tuple[float, str]] = []
    for seg in sorted(segments, key=lambda x: float(x["start"])):
        kind = KIND.get(str(seg["label"]).lower())
        if kind is None:                                   # "start" / "end": silence around the song
            continue
        t = 0.0 if not starts else snap(float(seg["start"]))
        if starts and t - starts[-1][0] < bar * 0.99:      # within a bar of the last start: not a new section
            continue
        starts.append((t, kind))
    if not starts:
        return [{"t0": 0.0, "t1": round(duration, 4), "kind": "Verse", "name": "Verse"}]
    secs = []
    for i, (t, k) in enumerate(starts):
        t1 = starts[i + 1][0] if i + 1 < len(starts) else duration
        if t1 - t > 1e-3:
            secs.append({"t0": round(t, 4), "t1": round(t1, 4), "kind": k, "name": k})
    secs[0]["t0"] = 0.0
    secs[-1]["t1"] = round(duration, 4)
    count: dict[str, int] = {}
    for s in secs:
        count[s["kind"]] = count.get(s["kind"], 0) + 1
    seen: dict[str, int] = {}
    for s in secs:
        if count[s["kind"]] > 1:
            seen[s["kind"]] = seen.get(s["kind"], 0) + 1
            s["name"] = f"{s['kind']} {seen[s['kind']]}"
    return secs


def analyze(stems: dict[str, Path], work: Path, progress=lambda p, m: None) -> list[dict]:
    """all-in-one's raw segments [{start, end, label}] for these four stems."""
    from . import heavy
    req = {"stems": {k: str(v) for k, v in stems.items()}, "work": str(work)}
    with heavy.LOCK:
        progress(0.0, "Finding the song's sections (all-in-one)")
        proc = subprocess.Popen([sys.executable, "-m", "razormatic.structure"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps(req))
        proc.stdin.close()
        last, result = "", None
        for line in proc.stdout:
            line = line.strip()
            if line.startswith("RESULT "):
                result = json.loads(line[7:])
            elif line:
                last = line
        code = proc.wait()
    if code != 0 or result is None:
        raise RuntimeError(f"all-in-one failed: {last or f'exit code {code}'}")
    return result


def _worker() -> None:
    import allin1_infer as a1
    req = json.loads(sys.stdin.read())
    work = Path(req["work"])
    s = {k: Path(v) for k, v in req["stems"].items()}
    si = a1.StemsInput(bass=s["bass"], drums=s["drums"], other=s["other"], vocals=s["vocals"], identifier="song")
    r = a1.analyze(stems_input=si, out_dir=str(work / "out"), demix_dir=str(work / "demix"),
                   spec_dir=str(work / "spec"), device="cpu", multiprocess=False, overwrite=True)
    r = r[0] if isinstance(r, list) else r
    segs = [{"start": float(x.start), "end": float(x.end), "label": str(x.label)} for x in r.segments]
    print("RESULT " + json.dumps(segs), flush=True)


if __name__ == "__main__":
    _worker()
