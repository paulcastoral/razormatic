"""Playback through the Mac's audio output. The same engine plays and renders.

Lanes play in sync from memory, with gain / mute / solo, and an optional click on
the grid. If no audio device is available, the browser plays a single file instead.
"""
from __future__ import annotations

import logging
import threading

import numpy as np

from . import audio

log = logging.getLogger("razormatic")


def _click(sr: int, freq: float, ms: float = 25) -> np.ndarray:
    n = int(sr * ms / 1000)
    t = np.arange(n) / sr
    return (np.sin(2 * np.pi * freq * t) * np.exp(-t * 160)).astype(np.float32) * 0.6


class Player:
    def __init__(self):
        self.lock = threading.Lock()
        self.lanes: dict[str, np.ndarray] = {}
        self.state: dict[str, dict] = {}
        self.pos = 0
        self.length = 0
        self.playing = False
        self.click = False
        self.grid = (120.0, 0.0)   # bpm, bar1 seconds
        self.loaded = None
        self.eqz: dict[str, tuple] = {}   # EQ filter state per lane
        self.stream = None
        self.error = None
        self.sr = audio.SR
        self._hi, self._lo = _click(self.sr, 1600), _click(self.sr, 1000)
        try:
            import sounddevice as sd
            self.stream = sd.OutputStream(samplerate=self.sr, channels=2, dtype="float32", blocksize=1024, callback=self._cb)
            self.stream.start()
        except Exception as e:
            self.error = str(e)
            log.warning("no audio output (%s); the browser will play instead", e)

    @property
    def available(self) -> bool:
        return self.stream is not None

    def load(self, key: str, files: dict, grid: tuple[float, float]):
        with self.lock:
            self.playing = False
        lanes = {name: audio.load(f) for name, f in files.items()}
        with self.lock:
            self.lanes = lanes
            self.state = {n: self.state.get(n, {}) if self.loaded == key else {} for n in lanes}
            self.length = max((len(d) for d in lanes.values()), default=0)
            self.pos = min(self.pos, self.length) if self.loaded == key else 0
            self.grid = grid
            self.loaded = key

    def set(self, **kw):
        with self.lock:
            if "lane" in kw:
                self.state.setdefault(kw["lane"], {}).update(kw.get("settings", {}))
            if "pos" in kw:
                self.pos = int(max(0, min(self.length, float(kw["pos"]) * self.sr)))
                self.eqz = {}
            if "playing" in kw:
                self.playing = bool(kw["playing"]) and self.length > 0
            if "click" in kw:
                self.click = bool(kw["click"])
            if "grid" in kw:
                self.grid = tuple(kw["grid"])

    def status(self) -> dict:
        with self.lock:
            return {"available": self.available, "playing": self.playing, "pos": self.pos / self.sr,
                    "duration": self.length / self.sr, "loaded": self.loaded, "click": self.click, "error": self.error}

    def _cb(self, out, frames, time_info, status):
        out.fill(0)
        with self.lock:
            if not self.playing:
                return
            a, b = self.pos, min(self.pos + frames, self.length)
            n = b - a
            solo = [k for k, v in self.state.items() if v.get("solo")]
            for name, d in self.lanes.items():
                st = self.state.get(name, {})
                on = (name in solo) if solo else not st.get("mute")
                if not on or a >= len(d):
                    continue
                g = 10 ** (st.get("gain_db", 0) / 20)
                m = min(n, len(d) - a)
                chunk = d[a:a + m]
                if audio.eq_active(st):
                    chunk, self.eqz[name] = audio.eq3(chunk, st, self.sr, self.eqz.get(name))
                else:
                    self.eqz.pop(name, None)
                out[:m] += chunk * g
            if self.click:
                bpm, bar1 = self.grid
                period = 60.0 / bpm * self.sr
                first = int(np.ceil((a - bar1 * self.sr - len(self._hi)) / period))
                k = first
                while True:
                    s = int(round(bar1 * self.sr + k * period))
                    if s >= b:
                        break
                    snd = self._hi if k % 4 == 0 else self._lo
                    lo, hi = max(s, a), min(s + len(snd), b)
                    if hi > lo:
                        out[lo - a:hi - a] += snd[lo - s:hi - s, None]
                    k += 1
            np.clip(out, -1, 1, out=out)
            self.pos = b
            if self.pos >= self.length:
                self.playing = False
