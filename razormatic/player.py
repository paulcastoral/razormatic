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


def _system_output():
    """The Mac's current sound output (its CoreAudio device id), so a change can be noticed.
    None where that can't be asked (not a Mac): then only a stream that stops is noticed."""
    import sys
    if sys.platform != "darwin":
        return None
    try:
        import ctypes
        ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")

        class Addr(ctypes.Structure):
            _fields_ = [("sel", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("elem", ctypes.c_uint32)]
        cc = lambda s: int.from_bytes(s.encode(), "big")
        addr = Addr(cc("dOut"), cc("glob"), 0)       # default output device, global scope, main element
        dev, size = ctypes.c_uint32(0), ctypes.c_uint32(4)
        if ca.AudioObjectGetPropertyData(1, ctypes.byref(addr), 0, None, ctypes.byref(size), ctypes.byref(dev)) != 0:
            return None
        return dev.value
    except Exception:
        return None


_SNAPSHOT = r"""
import json, sounddevice as sd
outs = [d["name"] for d in sd.query_devices() if d["max_output_channels"] >= 2]
try:
    default = sd.query_devices(kind="output")["name"]
except Exception:
    default = None
print(json.dumps({"devices": list(dict.fromkeys(outs)), "default": default}))
"""


def _snapshot() -> dict | None:
    """The sound outputs connected right now, and which one the Mac uses. Asked in a separate
    process: this one's audio library only sees the devices it found when it started, and
    making it look again would interrupt what's playing."""
    import json
    import subprocess
    import sys
    try:
        r = subprocess.run([sys.executable, "-c", _SNAPSHOT], capture_output=True, text=True, timeout=8)
        return json.loads(r.stdout.strip().splitlines()[-1]) if r.returncode == 0 and r.stdout.strip() else None
    except Exception:
        return None


class Player:
    pv = None          # sampler preview (class defaults so a bare Player still works)
    pv_pos = 0
    pv_loop = False

    def __init__(self):
        self.lock = threading.Lock()
        self.dev_lock = threading.RLock()   # one (re)open at a time: the watcher and the menu both do it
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
        self.choice: str | None = None      # a device the user picked by name; None = follow the Mac's output
        self.device_name = None
        self.on_choice = True               # False while the picked device is unplugged (playing on the Mac's output)
        self._sys_out = _system_output()
        self.snap = _snapshot() or {"devices": [], "default": None}
        self._open()
        # headphones in or out, AirPods connecting, a device asleep: reopen on the new output
        threading.Thread(target=self._watch, daemon=True, name="razormatic-output").start()

    @property
    def available(self) -> bool:
        return self.stream is not None

    # ------------------------------------------------------------ the output device
    def _open(self, refresh: bool = False) -> bool:
        """(Re)open the output stream on the chosen device, or the Mac's current output."""
        with self.dev_lock:
            return self._reopen(refresh)

    def _reopen(self, refresh: bool) -> bool:
        try:
            import sounddevice as sd
        except Exception as e:
            self.error = str(e)
            log.warning("no audio output (%s); the browser will play instead", e)
            return False
        old, self.stream = self.stream, None
        if old is not None:
            try:
                old.abort(ignore_errors=True)
                old.close(ignore_errors=True)
            except Exception:
                pass
        if refresh:          # PortAudio only sees devices that existed when it started: look again
            try:
                sd._terminate()
                sd._initialize()
            except Exception as e:
                log.warning("couldn't refresh audio devices: %s", e)
        device = None
        if self.choice:
            match = [i for i, d in enumerate(sd.query_devices()) if d["name"] == self.choice and d["max_output_channels"] >= 2]
            device = match[0] if match else None
            self.on_choice = device is not None      # unplugged: the Mac's output until it's back
        try:
            st = sd.OutputStream(samplerate=self.sr, channels=2, dtype="float32", blocksize=1024, callback=self._cb,
                                 device=device)
            st.start()
            idx = device if device is not None else sd.default.device[1]
            self.device_name = sd.query_devices(idx)["name"] if idx is not None and idx >= 0 else "default output"
            self.stream, self.error = st, None
            log.info("audio out: %s", self.device_name)
            return True
        except Exception as e:
            self.error = str(e)
            log.warning("no audio output (%s); the browser will play instead", e)
            return False

    def _watch(self):
        """Every second: has the Mac's output changed (CoreAudio, cheap)? Every 3 s: what's
        plugged in now (a fresh look, in another process)? Reopen when either says so."""
        import time
        tick = 0
        while True:
            time.sleep(1.0)
            tick += 1
            try:
                why = None
                now = _system_output()
                if now != self._sys_out:
                    self._sys_out = now
                    if not self.choice or not self.on_choice:
                        why = "the Mac's sound output changed"
                if self.stream is not None and not self.stream.active:
                    why = "the output stopped"
                if tick % 3 == 0:
                    snap = _snapshot()
                    if snap:
                        old, self.snap = self.snap, snap
                        if not self.choice and snap["default"] != old.get("default"):
                            why = f"the Mac now plays through {snap['default']}"
                        if self.choice and not self.on_choice and self.choice in snap["devices"]:
                            why = f"{self.choice} is back"
                        if self.choice and self.on_choice and self.choice not in snap["devices"]:
                            why = f"{self.choice} was unplugged"
                        if self.stream is None and snap["devices"]:
                            why = "an output is available"
                if why:
                    log.info("audio: %s, reopening", why)
                    self._open(refresh=True)
            except Exception as e:      # never let the watcher die
                log.warning("output watcher: %s", e)

    def outputs(self, fresh: bool = False) -> dict:
        """What's plugged in (looked at again when the menu opens), and what's playing."""
        if fresh:
            self.snap = _snapshot() or self.snap
        names = list(self.snap.get("devices") or [])
        if self.choice and self.choice not in names:
            names.append(self.choice)        # keep showing the picked one while it's unplugged
        current = self.device_name
        if current in (None, "default output") and self.snap.get("default"):
            current = self.snap["default"]
        return {"devices": names, "current": current, "choice": self.choice, "mac": self.snap.get("default"),
                "connected": self.choice in (self.snap.get("devices") or []) if self.choice else True,
                "available": self.available, "error": self.error}

    def set_output(self, name: str | None) -> dict:
        """Play through this device by name (None / "": follow the Mac's sound output)."""
        self.choice = name or None
        self._sys_out = _system_output()
        self._open(refresh=True)
        return self.outputs(fresh=True)

    def test_tone(self):
        """A short two-note chime through the current output."""
        t = np.arange(int(0.18 * self.sr)) / self.sr
        env = np.exp(-t * 14)[:, None]
        a = np.sin(2 * np.pi * 660 * t)[:, None] * env
        b = np.sin(2 * np.pi * 990 * t)[:, None] * env
        tone = (np.concatenate([a, b]) * 0.3).repeat(2, axis=1).astype(np.float32)
        self.preview(tone, loop=False)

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
                self.state.pop(name, None)       # a soloed lane that's gone mustn't mute the rest
            else:
                self.lanes[name] = data
                self.state.setdefault(name, {})
            self.eqz.pop(name, None)
            self.length = max((len(d) for d in self.lanes.values()), default=0)

    def set(self, **kw):
        with self.lock:
            # a late setting for the timeline that isn't loaded any more is dropped (a solo there would mute this one)
            if "lane" in kw and str(kw["lane"]).startswith("rb:") == str(self.loaded or "").endswith(":rebuild"):
                self.state.setdefault(kw["lane"], {}).update(kw.get("settings", {}))
            if "pos" in kw:
                self.pos = int(max(0, min(self.length, float(kw["pos"]) * self.sr)))
                self.eqz = {}
            if "playing" in kw:
                self.playing = bool(kw["playing"]) and self.length > 0
            if "loop" in kw:
                lp = kw["loop"]
                new = (int(float(lp[0]) * self.sr), int(min(float(lp[1]) * self.sr, self.length))) if lp else (0, 0)
                if new[1] - new[0] > 0.01 * self.sr:       # (one past the end of the song is no loop)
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
                a = kw["audition"]
                self.audition = (frozenset(a) if isinstance(a, (list, tuple)) else frozenset([a])) if a else None
            if "click" in kw:
                self.click = bool(kw["click"])
            if "grid" in kw:
                self.grid = tuple(kw["grid"])

    def preview(self, data: np.ndarray | None = None, loop: bool | None = None, carry: bool = False):
        """Play a sample (the sampler's preview) through the same output, from the top.
        carry: swap the sound under what's playing and stay at the same spot (nothing playing: stay quiet)."""
        with self.lock:
            if carry:
                if self.pv is None or data is None or not len(data):
                    return
                self.pv, self.pv_pos = data, self.pv_pos % len(data)
                self.pv_loop = bool(loop)
                return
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
                    "output": self.device_name,
                "loop": [self.loop[0] / self.sr, self.loop[1] / self.sr] if self.loop else None,
                    "duration": self.length / self.sr, "loaded": self.loaded, "click": self.click, "error": self.error,
                    "preview": {"pos": self.pv_pos / self.sr, "len": len(self.pv) / self.sr, "loop": self.pv_loop}
                    if self.pv is not None else None}

    def _mix(self, out: np.ndarray, a: int, b: int) -> None:
        """Mix source samples [a, b) into `out` (len b - a)."""
        n = b - a
        solo = [k for k, v in self.state.items() if v.get("solo") and k in self.lanes]
        audition = getattr(self, "audition", None)
        for name, d in self.lanes.items():
            st = self.state.get(name, {})
            if audition and not audition.isdisjoint(self.lanes):
                on = name in audition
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
