"""A test song with a clear structure: intro 8, drop 16, break 8, build 4, drop 16, outro 8 (bars)."""
import numpy as np
SR = 44100
def song(bpm=124.0, seed=2):
    rng = np.random.default_rng(seed)
    bar = 240 / bpm; beat = bar / 4
    plan = [("intro", 8), ("drop", 16), ("break", 8), ("build", 4), ("drop", 16), ("outro", 8)]
    n = int(sum(b for _, b in plan) * bar * SR) + SR
    y = np.zeros(n, np.float32)
    tk = np.arange(int(0.25 * SR)) / SR
    kick = np.sin(2 * np.pi * (50 + 120 * np.exp(-tk * 30)) * tk) * np.exp(-tk * 9)
    th = np.arange(int(0.04 * SR)) / SR
    hat = rng.standard_normal(len(th)) * np.exp(-th * 90) * 0.15
    tc = np.arange(int(0.12 * SR)) / SR
    clap = rng.standard_normal(len(tc)) * np.exp(-tc * 35) * 0.35
    def add(sig, t, g=1.0):
        s = int(t * SR); e = min(n, s + len(sig)); y[s:e] += sig[: e - s] * g
    t = 0.0; truth = []
    for kind, bars in plan:
        truth.append((kind, round(t / bar)))
        for b in range(bars):
            for k in range(4):
                tt = t + b * bar + k * beat
                if kind in ("drop",):
                    add(kick, tt); add(hat, tt + beat / 2)
                    if k in (1, 3): add(clap, tt)
                elif kind in ("intro", "outro"):
                    add(hat, tt + beat / 2, 0.7)
                    if kind == "outro": add(kick, tt, 0.5)
                elif kind == "build":
                    for s16 in range(4): add(clap, tt + s16 * beat / 4, 0.3 + 0.15 * b)
        seg = np.arange(int(bars * bar * SR)) / SR
        chord = (220.0, 261.63, 329.63) if kind != "break" else (196.0, 246.94, 293.66)
        padg = {"intro": 0.04, "drop": 0.06, "break": 0.08, "build": 0.05, "outro": 0.03}[kind]
        pad = sum(np.sin(2 * np.pi * f * seg) for f in chord) * padg
        if kind == "drop":
            pad += np.sin(2 * np.pi * 55 * seg) * 0.25 * (np.sin(2 * np.pi * seg / beat) > 0)   # bass
        s0 = int(t * SR); y[s0:s0 + len(pad)] += pad.astype(np.float32)
        t += bars * bar
    y /= np.abs(y).max() * 1.1
    return np.stack([y, y], 1), bpm, truth


def pop_song(bpm=112.0, seed=3):
    """Intro 4, verse 8, pre 4, chorus 8, verse 8, pre 4, chorus 8, bridge 8, chorus 8, outro 4 (bars),
    with a separate 'vocals' track so the labeler can hear the singing."""
    rng = np.random.default_rng(seed)
    bar = 240 / bpm; beat = bar / 4
    plan = [("intro", 4), ("verse", 8), ("pre", 4), ("chorus", 8), ("verse", 8), ("pre", 4), ("chorus", 8),
            ("bridge", 8), ("chorus", 8), ("outro", 4)]
    chords = {"intro": (196.0, 246.94, 293.66), "verse": (220.0, 261.63, 329.63), "pre": (174.61, 220.0, 261.63),
              "chorus": (261.63, 329.63, 392.0), "bridge": (146.83, 185.0, 220.0), "outro": (196.0, 246.94, 293.66)}
    n = int(sum(b for _, b in plan) * bar * SR) + SR
    band = np.zeros(n, np.float32); vox = np.zeros(n, np.float32); drums = np.zeros(n, np.float32)
    tk = np.arange(int(0.2 * SR)) / SR
    kick = np.sin(2 * np.pi * (55 + 100 * np.exp(-tk * 30)) * tk) * np.exp(-tk * 12)
    tc = np.arange(int(0.12 * SR)) / SR
    snare = rng.standard_normal(len(tc)) * np.exp(-tc * 30) * 0.3
    def add(buf, sig, t, g=1.0):
        s = int(t * SR); e = min(n, s + len(sig)); buf[s:e] += sig[: e - s] * g
    t = 0.0; truth = []
    for kind, bars in plan:
        truth.append((kind, round(t / bar)))
        seg = np.arange(int(bars * bar * SR)) / SR
        lvl = {"intro": 0.5, "verse": 0.6, "pre": 0.75, "chorus": 1.0, "bridge": 0.6, "outro": 0.4}[kind]
        band[int(t * SR):int(t * SR) + len(seg)] += (sum(np.sin(2 * np.pi * f * seg) for f in chords[kind]) * 0.05 * lvl).astype(np.float32)
        for b in range(bars):
            for k in range(4):
                tt = t + b * bar + k * beat
                if kind != "intro" or b >= 2:
                    add(drums, kick, tt, lvl)
                    if k in (1, 3): add(drums, snare, tt, lvl)
        if kind in ("verse", "pre", "chorus", "bridge"):
            melody = chords[kind][2] * (2 if kind == "chorus" else 1.5)
            v = np.sin(2 * np.pi * melody * seg * (1 + 0.01 * np.sin(2 * np.pi * 5 * seg))) * (0.12 if kind == "chorus" else 0.08)
            vox[int(t * SR):int(t * SR) + len(seg)] += v.astype(np.float32)
        t += bars * bar
    mix = band + vox + drums
    g = 1 / (np.abs(mix).max() * 1.1)
    st = lambda x: np.stack([x * g, x * g], 1)
    return st(mix), bpm, truth, {"vocals": st(vox), "drums": st(drums)}
