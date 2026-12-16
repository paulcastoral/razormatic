"""Read and write Pioneer DJS-1000 project files (.prj) and sample sidecars (.wav.dat).

Brought over from the Sample Picker's djsproj.py; the template is an empty project
saved by DJS-TSP Project Creator.

Format (worked out from projects saved by DJS-TSP Project Creator):
  file    = b"vltrgzip" + zlib(tree)            (.dat sidecars are the tree, uncompressed)
  node    = name\\0, num(fields), field × n, num(children), node × n
  field   = key\\0, num(len), payload[len]                payload[0] is the type:
  num     = one byte k = how many bytes follow, then a k-byte little-endian integer (k=0 → 0)
            1 int32 · 2 true · 3 false · 4 double · 5 string\\0 · 6/7 arrays (kept as raw bytes)
"""
from __future__ import annotations

import struct
import zlib

MAGIC = b"vltrgzip"


# ---------------------------------------------------------------- low level
def _num(b: bytes, i: int) -> tuple[int, int]:
    k = b[i]
    return int.from_bytes(b[i + 1:i + 1 + k], "little"), i + 1 + k


def _enc_num(v: int) -> bytes:
    if v == 0:
        return b"\0"
    k = (v.bit_length() + 7) // 8
    return bytes([k]) + v.to_bytes(k, "little")


def _cstr(b: bytes, i: int) -> tuple[str, int]:
    j = b.index(b"\0", i)
    return b[i:j].decode("utf-8"), j + 1


class Raw:
    """A value we don't interpret; written back byte for byte."""
    def __init__(self, payload: bytes):
        self.payload = payload

    def __repr__(self):
        return f"Raw({self.payload[:12].hex()}{'…' if len(self.payload) > 12 else ''})"


def _decode(p: bytes):
    if not p:
        return Raw(b"")
    t = p[0]
    if t == 1 and len(p) == 5:
        return struct.unpack("<i", p[1:])[0]
    if t == 2 and len(p) == 1:
        return True
    if t == 3 and len(p) == 1:
        return False
    if t == 4 and len(p) == 9:
        return struct.unpack("<d", p[1:])[0]
    if t == 5 and p.endswith(b"\0"):
        return p[1:-1].decode("utf-8")
    return Raw(p)


def _encode(v) -> bytes:
    if isinstance(v, Raw):
        return v.payload
    if isinstance(v, bool):
        return b"\x02" if v else b"\x03"
    if isinstance(v, int):
        return b"\x01" + struct.pack("<i", v)
    if isinstance(v, float):
        return b"\x04" + struct.pack("<d", v)
    if isinstance(v, str):
        return b"\x05" + v.encode("utf-8") + b"\0"
    raise TypeError(v)


class Node:
    def __init__(self, name: str, fields=None, children=None):
        self.name = name
        self.fields: dict = dict(fields or {})
        self.children: list[Node] = list(children or [])

    # access helpers
    def __getitem__(self, k):
        return self.fields[k]

    def __setitem__(self, k, v):
        if k in self.fields and not isinstance(self.fields[k], Raw) and type(self.fields[k]) is not type(v):
            if isinstance(self.fields[k], float) and isinstance(v, int):
                v = float(v)
            elif isinstance(self.fields[k], int) and not isinstance(self.fields[k], bool) and isinstance(v, float):
                v = int(round(v))
        self.fields[k] = v

    def child(self, name: str) -> "Node":
        for c in self.children:
            if c.name == name:
                return c
        raise KeyError(name)

    def find(self, name: str):
        for c in self.children:
            if c.name == name:
                return c
        return None

    def copy(self) -> "Node":
        return Node(self.name, self.fields, [c.copy() for c in self.children])

    def dump(self, depth=0, out=None):
        out = [] if out is None else out
        out.append("  " * depth + f"[{self.name}]")
        for k, v in self.fields.items():
            out.append("  " * depth + f"  {k} = {v!r}")
        for c in self.children:
            c.dump(depth + 1, out)
        return out


def _read_node(b: bytes, i: int) -> tuple[Node, int]:
    name, i = _cstr(b, i)
    fields = {}
    n, i = _num(b, i)
    for _ in range(n):
        k, i = _cstr(b, i)
        ln, i = _num(b, i)
        fields[k] = _decode(b[i:i + ln]); i += ln
    kids = []
    n, i = _num(b, i)
    for _ in range(n):
        c, i = _read_node(b, i)
        kids.append(c)
    return Node(name, fields, kids), i


def _write_node(n: Node, out: bytearray):
    out += n.name.encode("utf-8") + b"\0" + _enc_num(len(n.fields))
    for k, v in n.fields.items():
        p = _encode(v)
        out += k.encode("utf-8") + b"\0" + _enc_num(len(p)) + p
    out += _enc_num(len(n.children))
    for c in n.children:
        _write_node(c, out)


def parse(data: bytes) -> Node:
    if data.startswith(MAGIC):
        data = zlib.decompress(data[len(MAGIC):])
    node, i = _read_node(data, 0)
    if i != len(data):
        raise ValueError(f"trailing bytes: parsed {i} of {len(data)}")
    return node


def serialize(node: Node, compress: bool = True) -> bytes:
    out = bytearray()
    _write_node(node, out)
    return MAGIC + zlib.compress(bytes(out), 9) if compress else bytes(out)


def raw_tree(data: bytes) -> bytes:
    return zlib.decompress(data[len(MAGIC):]) if data.startswith(MAGIC) else data


# ---------------------------------------------------------------- sidecar for a sample
def sample_dat(bars: float, samples: int, bpm: float = 0.0) -> bytes:
    """<file>.wav.dat: the DJS works a loop's tempo out from bars ÷ length."""
    return serialize(Node("SampleAdjunctData", {"bar": float(bars), "bpm": float(bpm),
                                                "sampleNum": int(samples)}),
                     compress=False)


# ---------------------------------------------------------------- write a whole project to a USB stick
from pathlib import Path  # noqa: E402

SAMPLER_DIR = "PIONEER DJ SAMPLER"
TEMPLATE = Path(__file__).with_name("djs-template.prj")
# how each pad mode is set up on the DJS-1000
MODES = {
    "One-Shot": dict(triggerMode="OneShot", bLoop=False, stretchMode="Off"),
    "Gate":     dict(triggerMode="Gate",    bLoop=False, stretchMode="Off"),
    "Loop":     dict(triggerMode="OneShot", bLoop=True,  stretchMode="MT"),   # Master Tempo ON
}
# pad colours by row (DJS palette index), roughly like Pioneer's own kits
PAD_COLOUR = {1: 0, 2: 1, 3: 7, 4: 0, 5: 7, 6: 7, 7: 1, 8: 15,
              9: 10, 10: 11, 11: 13, 12: 13, 13: 3, 14: 5, 15: 3, 16: 5}


def usb_roots() -> list[dict]:
    """Mounted drives that hold a DJS-1000 'PIONEER DJ SAMPLER' folder (or could)."""
    out = []
    vols = Path("/Volumes")
    if not vols.exists():
        return out
    for v in sorted(vols.iterdir()):
        try:
            if v.is_symlink() or not v.is_dir():      # the startup disk shows up as a symlink
                continue
            has = (v / SAMPLER_DIR).is_dir()
            projects = sorted(p.stem for p in (v / SAMPLER_DIR / "Projects").glob("*.prj")) if has else []
            out.append({"volume": v.name, "root": str(v / SAMPLER_DIR), "ready": has, "projects": projects})
        except OSError:
            continue
    out.sort(key=lambda r: not r["ready"])
    return out


def build_project(name: str, pads: list[dict], bpm: float, template: Path = TEMPLATE) -> bytes:
    """pads: [{pad 1–16, url 'Folder/file.wav' under Samples/, samples, mode, name, stretch?}] → .prj bytes.
    The bank goes in scene 1; pad N is track N."""
    proj = parse(template.read_bytes())
    proj["projectBpm"] = float(round(bpm, 2))
    proj["projectFilePath"] = f"/media/usb1/sda1/{SAMPLER_DIR}/Projects/{name}.prj"
    proj["sceneIndex"] = 0
    scene = proj.child("SceneData0")
    scene["name"] = name[:32]
    for p in pads:
        t = scene.child(f"TrackData{int(p['pad']) - 1}")
        m = MODES.get(p.get("mode", "One-Shot"), MODES["One-Shot"])
        t["triggerMode"] = m["triggerMode"]
        t["colourIndex"] = PAD_COLOUR.get(int(p["pad"]), t["colourIndex"])
        pb = t.child("PlaybackData")
        pb["startSample"] = 0
        pb["loopStartSample"] = 0
        pb["lengthSample"] = int(p["samples"])
        pb["bLoop"] = m["bLoop"]
        pb["stretchMode"] = p.get("stretch") or m["stretchMode"]     # "MT" = Master Tempo on, "Off"
        pb["audioSourceUrl"] = "$Ext0/%Smp/" + p["url"]
    return serialize(proj)


def write_usb(root: str | Path, name: str, pads: list[dict], bpm: float, app: str = "Sample Picker") -> dict:
    """pads: [{pad, src (a WAV on disk), fname, samples, mode, bars|None, bpm, stretch?}] — copies the WAVs to
    Samples/<app>/<name>/ with their .dat sidecars and writes Projects/<name>.prj."""
    import shutil
    root = Path(root)
    folder = root / "Samples" / app / name
    if folder.exists():
        for f in folder.iterdir():
            if f.suffix in (".wav", ".dat") or f.name.startswith("._"):
                f.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    (root / "Projects").mkdir(parents=True, exist_ok=True)
    out = []
    for p in pads:
        dst = folder / p["fname"]
        shutil.copyfile(p["src"], dst)
        if p.get("mode") == "Loop" and p.get("bars"):
            dat = sample_dat(p["bars"], p["samples"])               # tempo = bars ÷ length, exact
        elif p.get("bpm"):
            dat = sample_dat(0.0, p["samples"], bpm=p["bpm"])
        else:   # no tempo known: a bar guess like Project Creator makes (¼ bar for a short hit)
            b = p["samples"] / (240 * 44100 / (bpm or 120.0))
            guess = min((0.25, 0.5, 1, 2, 4, 8, 16, 32), key=lambda x: abs(x - b))
            dat = sample_dat(float(guess), p["samples"])
        (folder / (p["fname"] + ".dat")).write_bytes(dat)
        out.append({**p, "url": f"{app}/{name}/{p['fname']}"})
    prj = root / "Projects" / f"{name}.prj"
    if prj.exists():
        shutil.copyfile(prj, prj.with_suffix(".prj.bak"))
    prj.write_bytes(build_project(name, out, bpm))
    return {"project": str(prj), "samples": str(folder), "pads": len(out)}
