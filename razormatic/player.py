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
    pv = None          # sampler preview (class defaults so a bare Player still works)
    pv_pos = 0
    pv_loop = False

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
        self.loop: tuple[int, int] | None = None   # loop region in samples
        self.audition: str | None = None             # play only this lane (looping a selection)
        self.pv: np.ndarray | None = None            # sampler preview, played over the top
        self.pv_pos = 0
        self.pv_loop = False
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
        """Load a song's lanes. Reloading the same song (after an edit) keeps it playing."""
        with self.lock:
            if self.loaded != key:
                self.playing = False
        lanes = {name: (f if isinstance(f, np.ndarray) else audio.load(f)) for name, f in files.items()}
        with self.lock:
            self.lanes = lanes
            self.state = {n: self.state.get(n, {}) if self.loaded == key else {} for n in lanes}
            self.length = max((len(d) for d in lanes.values()), default=0)
            self.pos = min(self.pos, self.length) if self.loaded == key else 0
            self.grid = grid
            self.loop = None if self.loaded != key else self.loop
            self.audition = None if self.loaded != key else self.audition
            self.loaded = key

    def set_lane_audio(self, name: str, data: np.ndarray | None):
        """Swap one lane's audio while playing (the samples lane after an edit)."""
        with self.lock:
            if data is None:
                self.lanes.pop(name, None)
            else:
                self.lanes[name] = data
                self.state.setdefault(name, {})
            self.eqz.pop(name, None)
            self.length = max((len(d) for d in self.lanes.values()), default=0)

    def set(self, **kw):
        with self.lock:
            if "lane" in kw:
                self.state.setdefault(kw["lane"], {}).update(kw.get("settings", {}))
            if "pos" in kw:
                self.pos = int(max(0, min(self.length, float(kw["pos"]) * self.sr)))
                self.eqz = {}
            if "playing" in kw:
                self.playing = bool(kw["playing"]) and self.length > 0
            if "loop" in kw:
                lp = kw["loop"]
                if lp and float(lp[1]) - float(lp[0]) > 0.01:
                    new = (int(float(lp[0]) * self.sr), int(min(float(lp[1]) * self.sr, self.length)))
                    old = self.loop
                    # keep looping when the loop is shortened or moved: if the playhead was
                    # inside the old loop (or is past the new end), fold it into the new one
                    length = new[1] - new[0]
                    inside_old = old and old[0] <= self.pos < old[1] + 4096
                    if inside_old and not (new[0] <= self.pos < new[1]):
                        # same place in the bar, inside the new loop, so it stays in time
                        self.pos = new[0] + (self.pos - old[0]) % length
                    elif not old and new[0] <= self.pos and self.pos >= new[1]:
                        self.pos = new[0] + (self.pos - new[0]) % length
                    self.loop = new
                else:
                    self.loop = None
            if "audition" in kw:
                self.audition = kw["audition"] or None
            if "click" in kw:
                self.click = bool(kw["click"])
            if "grid" in kw:
                self.grid = tuple(kw["grid"])

    def preview(self, data: np.ndarray | None = None, loop: bool | None = None):
        """Play a sample (the sampler's preview) through the same output, from the top."""
        with self.lock:
            if loop is not None:
                self.pv_loop = bool(loop)
            if data is not None:
                self.pv, self.pv_pos = data, 0

    def preview_stop(self):
        with self.lock:
            self.pv = None

    def _mix_preview(self, out: np.ndarray, frames: int) -> None:
        d, done = self.pv, 0
        while done < frames and d is not None:
            m = min(frames - done, len(d) - self.pv_pos)
            if m > 0:
                out[done:done + m] += d[self.pv_pos:self.pv_pos + m]
                done += m
                self.pv_pos += m
            if self.pv_pos >= len(d):
                if self.pv_loop and len(d):
                    self.pv_pos = 0          # gapless: straight back to the start
                else:
                    self.pv = d = None

    def status(self) -> dict:
        with self.lock:
            return {"available": self.available, "playing": self.playing, "pos": self.pos / self.sr,
                "loop": [self.loop[0] / self.sr, self.loop[1] / self.sr] if self.loop else None,
                    "duration": self.length / self.sr, "loaded": self.loaded, "click": self.click, "error": self.error,
                    "preview": {"pos": self.pv_pos / self.sr, "len": len(self.pv) / self.sr, "loop": self.pv_loop}
                    if self.pv is not None else None}

    def _mix(self, out: np.ndarray, a: int, b: int) -> None:
        """Mix source samples [a, b) into `out` (len b - a)."""
        n = b - a
        solo = [k for k, v in self.state.items() if v.get("solo")]
        audition = getattr(self, "audition", None)
        for name, d in self.lanes.items():
            st = self.state.get(name, {})
            if audition and audition in self.lanes:
                on = name == audition
            else:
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
            k = int(np.ceil((a - bar1 * self.sr - len(self._hi)) / period))
            while True:
                s = int(round(bar1 * self.sr + k * period))
                if s >= b:
                    break
                snd = self._hi if k % 4 == 0 else self._lo
                lo, hi = max(s, a), min(s + len(snd), b)
                if hi > lo:
                    out[lo - a:hi - a] += snd[lo - s:hi - s, None]
                k += 1

    def _cb(self, out, frames, time_info, status):
        out.fill(0)
        with self.lock:
            if self.playing:
                self._play_song(out, frames)
            if self.pv is not None:
                self._mix_preview(out, frames)
            np.clip(out, -1, 1, out=out)

    def _play_song(self, out, frames):
        """Play the song lanes into out (lock held)."""
        done = 0
        while done < frames:
            loop = self.loop
            # inside or before the loop: play up to its end, then jump back to its start
            end = loop[1] if loop and self.pos < loop[1] else self.length
            take = min(frames - done, end - self.pos)
            if take > 0:
                self._mix(out[done:done + take], self.pos, self.pos + take)
                done += take
                self.pos += take
            if loop and self.pos >= loop[1] and end == loop[1]:
                self.pos = loop[0]
            elif take <= 0:
                self.playing = False
                break
        if self.pos >= self.length:
            self.playing = False
