"""Song sections (intro / verse / build / drop / break / outro), like rekordbox's phrase analysis.

Works on the warped track, where the grid is straight, so everything happens bar by bar:
  1. per bar: loudness, low end (kick + bass), top end, harmony (chroma) and timbre (MFCC);
     with stems, also how loud the drums, bass and vocals are
  2. boundaries go on 4-bar phrase lines where the music changes most: the phrase after
     the line is compared with the phrase before it, and the clear peaks are kept
  3. each section is named from its energy, its drums and vocals, what it repeats, and where it sits.
     Songs with singing (pop, disco, funk) get song names: Intro, Verse, Pre-chorus, Chorus
     (the loudest vocal part that comes back), Bridge (a vocal part heard once, late),
     Instrumental / Break (no vocals), Outro. Tracks without much vocal get dance names:
     Intro, Build, Drop, Break, Outro.
Sections are kept in seconds of the warped track, so edit-mode copies of a drop show as a drop.
"""
from __future__ import annotations

import numpy as np

KINDS = ["Intro", "Verse", "Pre-chorus", "Chorus", "Bridge", "Instrumental", "Solo", "Build", "Drop", "Break", "Outro"]
SR = 22050
MIN_CHANGE = 0.75   # about a 4-5 dB shift in the drums / vocals / low end, or a clear change of chords


def _bar_times(duration: float, bpm: float, bar1: float) -> np.ndarray:
    bar = 240.0 / bpm
    k0 = -int(np.floor(bar1 / bar))                     # a pickup before bar 1 gets its own bars
    ts = bar1 + np.arange(k0, int(np.ceil((duration - bar1) / bar)) + 1) * bar
    ts = np.clip(ts, 0, duration)
    return np.unique(ts)


def _db(x):
    return 20 * np.log10(np.maximum(x, 1e-6))


def bar_features(y: np.ndarray, sr: int, edges: np.ndarray, stems: dict | None = None):
    """Per bar: (named levels dict of arrays, timbre/harmony matrix)."""
    import librosa

    m = y.mean(axis=1) if y.ndim == 2 else y
    if sr != SR:
        m = librosa.resample(m.astype(np.float32), orig_sr=sr, target_sr=SR)
    hop = 512
    S = np.abs(librosa.stft(m, n_fft=2048, hop_length=hop))
    freqs = librosa.fft_frequencies(sr=SR, n_fft=2048)
    t = librosa.frames_to_time(np.arange(S.shape[1]), sr=SR, hop_length=hop)
    power = S ** 2
    low = power[freqs < 150].sum(0)
    high = power[freqs > 5000].sum(0)
    total = power.sum(0)
    chroma = librosa.feature.chroma_stft(S=power, sr=SR)
    mfcc = librosa.feature.mfcc(S=librosa.power_to_db(librosa.feature.melspectrogram(S=power, sr=SR)), n_mfcc=13)
    n = len(edges) - 1
    lv = {k: np.zeros(n) for k in ("rms", "low", "high")}
    vec = np.zeros((n, 12 + 12))
    for i in range(n):
        sel = (t >= edges[i]) & (t < edges[i + 1])
        if not sel.any():
            sel = np.argmin(np.abs(t - edges[i]))
        lv["rms"][i] = _db(np.sqrt(np.mean(total[sel])))
        lv["low"][i] = _db(np.sqrt(np.mean(low[sel])))
        lv["high"][i] = _db(np.sqrt(np.mean(high[sel])))
        c = chroma[:, sel].mean(1) if np.ndim(sel) else chroma[:, sel]
        f = mfcc[:, sel].mean(1) if np.ndim(sel) else mfcc[:, sel]
        vec[i] = np.concatenate([c / (np.linalg.norm(c) + 1e-9), f[1:] / 100])   # skip MFCC 0 (just loudness)
    for name, a in (stems or {}).items():
        s = a.mean(axis=1) if a.ndim == 2 else a
        lv[name] = np.array([_db(np.sqrt(np.mean(s[int(edges[i] * sr):max(int(edges[i] * sr) + 1, int(edges[i + 1] * sr))] ** 2)))
                             for i in range(n)])
    for k in lv:                       # silence is just "quiet": 50 dB under the loudest bar
        lv[k] = np.maximum(lv[k], lv[k].max() - 50)
    return lv, vec


def _z(a):
    a = np.asarray(a, float)
    s = a.std()
    return (a - a.mean()) / s if s > 1e-9 else a * 0


def boundaries(lv: dict, vec: np.ndarray, first_bar: int, phrase: int = 4) -> list[int]:
    """Bar indices where sections start (always includes 0)."""
    n = len(vec)
    # harmony counts most, timbre a little (it wanders inside a section too);
    # levels in units of 6 dB, so a change means the same thing in every song
    feats = [vec[:, :12] * 2.0, vec[:, 12:] * 0.5] + [(lv[k] / 6.0)[:, None] * w for k, w in
                           (("rms", 1.0), ("low", 1.0), ("high", 0.5), ("drums", 1.0), ("vocals", 1.0), ("bass", 0.7))
                           if k in lv]
    F = np.hstack(feats)
    cands = [b for b in range(first_bar + phrase, n - phrase + 1) if (b - first_bar) % phrase == 0]
    if not cands:
        return [0]
    # how different the phrase after each line is from the phrase before it
    score = {b: float(np.linalg.norm(F[b - phrase:b].mean(0) - F[b:b + phrase].mean(0))) for b in cands}
    # a real change is big enough to hear, and bigger than the change at a neighbouring phrase line
    chosen = []
    for b in cands:
        near = [score[c] for c in (b - phrase, b + phrase) if c in score]
        if score[b] >= MIN_CHANGE and (not near or score[b] >= 1.3 * min(near)):
            chosen.append(b)
    starts = sorted(set([0] + chosen))
    return starts


def _groups(vec: np.ndarray, segs: list, lv: dict, same: float = 0.8, level_db: float = 3.0) -> list[int]:
    """Which sections are the same part coming back: a group number per section.
    Same chords (compared against the song's average harmony, so shared notes don't count)
    and about the same loudness."""
    ch = np.array([vec[a:b, :12].mean(0) for a, b in segs])
    ch = ch - ch.mean(0)
    ch = ch / (np.linalg.norm(ch, axis=1, keepdims=True) + 1e-9)
    loud = np.array([lv["rms"][a:b].mean() for a, b in segs])
    out, reps = [], []
    for i in range(len(segs)):
        best, bi = -1.0, -1
        for g, j in enumerate(reps):
            sim = float(np.dot(ch[i], ch[j]))
            if sim >= same and abs(loud[i] - loud[j]) <= level_db and sim > best:
                best, bi = sim, g
        if bi < 0:
            reps.append(i)
            bi = len(reps) - 1
        out.append(bi)
    return out


def label(lv: dict, starts: list[int], n: int, vec: np.ndarray) -> list[str]:
    segs = list(zip(starts, starts[1:] + [n]))
    loud = np.array([lv["rms"][a:b].mean() for a, b in segs])
    kick = np.array([(lv["drums"] if "drums" in lv else lv["low"])[a:b].mean() for a, b in segs])
    voc = np.array([lv["vocals"][a:b].mean() for a, b in segs]) if "vocals" in lv else None
    energy = 0.6 * _z(loud) + 0.4 * _z(kick)
    rng = energy.max() - energy.min()
    e = (energy - energy.min()) / rng if rng > 1e-9 else np.full(len(segs), 0.5)
    drums_on = kick > (np.max(kick) - 12)                    # within 12 dB of the loudest drums
    vocals_on = (voc > np.max(voc) - 15) & (voc > -50) if voc is not None else np.zeros(len(segs), bool)
    last = len(segs) - 1

    def rising(a, b):              # louder at the end than the start: a build-up
        h = max(1, (b - a) // 2)
        return lv["rms"][a + h:b].mean() > lv["rms"][a:a + h].mean() + 1.5

    def ends(i):
        if i == 0 and last and (e[i] < 0.6 or not drums_on[i]) and not (vocals_on[i] and e[i] >= 0.6):
            return "Intro"
        if i == last and last and e[i] < 0.6:
            return "Outro"
        return None

    if voc is not None and vocals_on.mean() >= 0.3:
        return _song_names(segs, e, vocals_on, _groups(vec, segs, lv), ends)
    out = []
    for i, (a, b) in enumerate(segs):
        k = ends(i)
        if k:
            out.append(k)
        elif e[i] >= 0.7:
            out.append("Drop")
        elif i + 1 < len(segs) and e[i + 1] >= 0.7 and b - a <= 8 and (rising(a, b) or (i and e[i] > e[i - 1])):
            out.append("Build")
        elif e[i] < 0.35 or not drums_on[i]:
            out.append("Break")
        else:
            out.append("Verse")
    return out


def _song_names(segs, e, vocals_on, group, ends) -> list[str]:
    """Pop / disco / funk names, from which vocal parts come back and how loud they are."""
    n = len(segs)
    names: list[str | None] = [ends(i) for i in range(n)]
    sung = [i for i in range(n) if vocals_on[i] and names[i] is None]
    # the chorus: the loudest group of sung sections, preferring one that comes back
    by_group: dict[int, list[int]] = {}
    for i in sung:
        by_group.setdefault(group[i], []).append(i)
    chorus_group = None
    if by_group:
        def strength(g):
            idx = by_group[g]
            return (len(idx) >= 2, float(np.mean([e[i] for i in idx])))
        chorus_group = max(by_group, key=strength)
    chorus = {i for i in sung if group[i] == chorus_group}
    if chorus and max(e[i] for i in chorus) < 0.5:          # nothing stands out: it's all verse
        chorus = set()
    first_chorus = min(chorus) if chorus else n
    for i in range(n):
        if names[i]:
            continue
        nxt = i + 1 < n and (i + 1) in chorus
        if i in chorus:
            names[i] = "Chorus"
        elif vocals_on[i]:
            once = sum(group[j] == group[i] for j in sung) == 1
            if nxt and (segs[i][1] - segs[i][0]) <= 8 and i > 0 and not (i - 1 in chorus):
                names[i] = "Pre-chorus"
            elif once and i > first_chorus and any(j in chorus for j in range(i)) and \
                    sum(1 for j in chorus if j < i) >= 2:
                names[i] = "Bridge"
            else:
                names[i] = "Verse"
        else:
            names[i] = "Instrumental" if e[i] >= 0.5 else "Break"
    return [k or "Verse" for k in names]


def detect(y: np.ndarray, sr: int, bpm: float, bar1: float, stems: dict | None = None) -> list[dict]:
    """Sections as [{t0, t1, kind, name}] in seconds of the warped track."""
    duration = len(y) / sr
    edges = _bar_times(duration, bpm, bar1)
    if len(edges) < 3:
        return [{"t0": 0.0, "t1": round(duration, 4), "kind": "Verse", "name": "Verse"}]
    lv, vec = bar_features(y, sr, edges, stems)
    n = len(edges) - 1
    first_bar = int(np.argmin(np.abs(edges - bar1)))
    starts = boundaries(lv, vec, first_bar)
    kinds = label(lv, starts, n, vec)
    secs, count = [], {}
    for (a, b), k in zip(zip(starts, starts[1:] + [n]), kinds):
        count[k] = count.get(k, 0) + 1
        secs.append({"t0": round(float(edges[a]), 4), "t1": round(float(edges[b]), 4), "kind": k, "name": k})
    # number the ones that repeat: Drop 1, Drop 2 …
    for k, c in count.items():
        if c > 1:
            i = 0
            for s in secs:
                if s["kind"] == k:
                    i += 1
                    s["name"] = f"{k} {i}"
    secs[0]["t0"] = 0.0
    secs[-1]["t1"] = round(duration, 4)
    return secs


def clean(secs: list, duration: float) -> list[dict]:
    """Keep hand edits tidy: sorted, no gaps or overlaps, covering the whole track."""
    out = []
    for s in sorted(secs, key=lambda s: float(s["t0"])):
        t0, t1 = float(s["t0"]), float(s["t1"])
        if out:
            t0 = out[-1]["t1"]
        if t1 - t0 < 0.05:
            continue
        kind = s.get("kind") if s.get("kind") in KINDS else "Verse"
        out.append({"t0": round(t0, 4), "t1": round(min(t1, duration), 4), "kind": kind,
                    "name": str(s.get("name") or kind)[:30]})
    if not out:
        return [{"t0": 0.0, "t1": round(duration, 4), "kind": "Verse", "name": "Verse"}]
    out[0]["t0"] = 0.0
    out[-1]["t1"] = round(duration, 4)
    return out


# ---------------------------------------------------------------- v2 (allin1)

def _build_bar_grid(duration: float, bpm: float, downbeats: list[float] | None, beats_per_bar: int = 4) -> np.ndarray:
    """Return a 0-indexed bar boundary grid (in seconds) spanning [0, duration]."""
    nominal_bar = (60.0 / float(bpm)) * float(beats_per_bar)
    if downbeats and len(downbeats) >= 2:
        dbs = sorted(float(d) for d in downbeats if 0.0 <= float(d) <= duration)
        if len(dbs) >= 2:
            diffs = np.diff(dbs)
            med_bar = float(np.median(diffs[diffs > 0])) if np.any(diffs > 0) else nominal_bar
            if med_bar <= 0:
                med_bar = nominal_bar
            grid = list(dbs)
            if grid[0] > med_bar * 0.5:
                grid.insert(0, 0.0)
            while grid[-1] + med_bar * 0.5 < duration:
                grid.append(grid[-1] + med_bar)
            if grid[-1] < duration:
                grid.append(duration)
            return np.asarray(grid, dtype=float)
    n_bars = max(1, int(np.ceil(duration / nominal_bar)))
    grid = np.arange(n_bars + 1, dtype=float) * nominal_bar
    grid[-1] = max(grid[-1], duration)
    return np.unique(np.clip(grid, 0.0, duration))


def _snap_bar_index(t_sec: float, grid: np.ndarray, snap_bars: int) -> int:
    """Snap a timestamp in seconds to the nearest snap_bars-quantized bar index."""
    raw_idx = int(np.argmin(np.abs(grid - t_sec)))
    if snap_bars <= 1:
        return raw_idx
    snapped = int(round(raw_idx / snap_bars) * snap_bars)
    return max(0, min(len(grid) - 1, snapped))


def detect_sections(
    wav_path: str | Path,
    bpm: float,
    downbeats: list[float] | None = None,
    beats_per_bar: int = 4,
    snap_bars: int = 4,
    device: str = "cpu",
    merge_adjacent_same_label: bool = True,
) -> list[dict]:
    """Detect song structure using allin1, snap to phrase bars, merge, and compute normalized RMS energy.

    Returns v2 schema section dicts with 1-indexed start_bar/end_bar:
        [{"id": "sec_0", "label": "intro", "start_bar": 1, "end_bar": 17,
          "start_sec": 0.0, "end_sec": 30.476, "energy": 0.42}, ...]
    """
    from pathlib import Path as _Path
    import logging
    import soundfile as sf
    import allin1  # type: ignore

    log = logging.getLogger("razormatic")
    path_str = str(_Path(wav_path))

    try:
        analysis = allin1.analyze(paths=path_str, device=device, keep_byproducts=False)
    except Exception as e:
        if device != "cpu":
            log.warning("allin1 on %s failed (%s); falling back to cpu", device, e)
            analysis = allin1.analyze(paths=path_str, device="cpu", keep_byproducts=False)
        else:
            raise

    # allin1.analyze may return a single AnalysisResult or a list of them
    if isinstance(analysis, list):
        analysis = analysis[0]
    raw_segments = getattr(analysis, "segments", None)
    if raw_segments is None and isinstance(analysis, dict):
        raw_segments = analysis.get("segments", [])
    raw_segments = raw_segments or []

    y, sr = sf.read(path_str, always_2d=False)
    mono = y.mean(axis=1) if getattr(y, "ndim", 1) == 2 else y
    mono = np.asarray(mono, dtype=np.float64)
    duration = len(mono) / float(sr) if sr else 0.0

    grid = _build_bar_grid(duration, bpm, downbeats, beats_per_bar=beats_per_bar)
    max_bar = len(grid) - 1

    # 1. Snap raw segment boundaries to nearest snap_bars-quantized bar index
    snapped: list[dict] = []
    for seg in raw_segments:
        if isinstance(seg, dict):
            s_start = float(seg["start"])
            s_end = float(seg["end"])
            s_label = str(seg.get("label") or "unknown").strip().lower()
        else:
            s_start = float(seg.start)
            s_end = float(seg.end)
            s_label = str(getattr(seg, "label", "unknown") or "unknown").strip().lower()
        b0 = _snap_bar_index(s_start, grid, snap_bars)
        b1 = _snap_bar_index(s_end, grid, snap_bars)
        if b1 <= b0:
            continue  # drop zero-length slivers
        snapped.append({"label": s_label, "b0": b0, "b1": b1})

    if not snapped:
        if max_bar <= 0:
            return []
        snapped = [{"label": "verse", "b0": 0, "b1": max_bar}]

    # 2. Close gaps so sections are contiguous
    snapped[0]["b0"] = 0
    for i in range(1, len(snapped)):
        if snapped[i]["b0"] != snapped[i - 1]["b1"]:
            snapped[i]["b0"] = snapped[i - 1]["b1"]
    snapped = [s for s in snapped if s["b1"] > s["b0"]]
    if snapped:
        snapped[-1]["b1"] = max(snapped[-1]["b1"], max_bar)

    # 3. Merge adjacent segments with identical labels
    if merge_adjacent_same_label and snapped:
        merged: list[dict] = [snapped[0]]
        for s in snapped[1:]:
            if s["label"] == merged[-1]["label"]:
                merged[-1]["b1"] = max(merged[-1]["b1"], s["b1"])
            else:
                merged.append(s)
        snapped = merged

    # 4. Compute mono RMS energy per section and normalize by max RMS (0.0-1.0)
    rms_vals: list[float] = []
    for s in snapped:
        t0 = float(grid[min(s["b0"], max_bar)])
        t1 = float(grid[min(s["b1"], max_bar)])
        i0 = max(0, int(round(t0 * sr)))
        i1 = min(len(mono), int(round(t1 * sr)))
        if i1 <= i0:
            rms_vals.append(0.0)
        else:
            chunk = mono[i0:i1]
            rms_vals.append(float(np.sqrt(np.mean(chunk ** 2))))
    max_rms = max(rms_vals) if rms_vals else 0.0

    out: list[dict] = []
    for idx, (s, rms) in enumerate(zip(snapped, rms_vals)):
        t0 = float(grid[min(s["b0"], max_bar)])
        t1 = float(grid[min(s["b1"], max_bar)])
        energy = (rms / max_rms) if max_rms > 1e-12 else 0.0
        out.append({
            "id": f"sec_{idx}",
            "label": s["label"],
            "start_bar": int(s["b0"]) + 1,
            "end_bar": int(s["b1"]) + 1,
            "start_sec": round(t0, 3),
            "end_sec": round(t1, 3),
            "energy": round(float(np.clip(energy, 0.0, 1.0)), 4),
        })
    return out
