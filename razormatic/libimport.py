"""Import a folder of samples into the library: packs, old kits, a downloads folder.

Every audio file in the folder (and its subfolders) is analyzed and filed:

  loop or one-shot   a name like "funk_98bpm" or a length that's a whole number of beats
  tempo              a loop's BPM (from the name, else the length); one-shots have none
  key                for loops and long tonal sounds, when the detector is confident
  smart tags         CLAP, from ~/Razormatic/tags.txt; a file named "...Kick..." is only
                     asked about drum words, "...Bass..." bass words, "...Vox..." vocal words
  folder             <what CLAP heard>/<BPM range>/<first tag>/<pack>_<file>_<bpm>bpm_<key>.<ext>

The files are hard-linked as they are (no conversion, no extra space; a copy on another drive),
and a file already in the library is skipped, even under another name.
"""
from __future__ import annotations

import hashlib
import logging
import re
from pathlib import Path

from . import audio, labeler, library, sorter
from . import sampler as smp

log = logging.getLogger("razormatic")

AUDIO = {".wav", ".aif", ".aiff", ".flac", ".mp3", ".m4a", ".ogg"}
MAX_SECONDS = 5 * 60          # longer than this is a song, not a sample
LIBRARY_PROJECT = ""          # library rows that belong to no song


def find_audio(folder: Path, recursive: bool = True) -> list[Path]:
    it = folder.rglob("*") if recursive else folder.iterdir()
    files = [p for p in it if p.is_file() and p.suffix.lower() in AUDIO and not p.name.startswith((".", "._"))]
    # never re-import the library into itself
    root = sorter.ROOT.resolve()
    return sorted(p for p in files if root not in p.resolve().parents)


def fingerprint(path: Path) -> str:
    """Same audio file, same id: size plus the first and last 256 KB."""
    h = hashlib.sha1()
    size = path.stat().st_size
    h.update(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(1 << 18))
        if size > 1 << 19:
            f.seek(-(1 << 18), 2)
            h.update(f.read())
    return h.hexdigest()[:16]


def stem_hint(name: str) -> str | None:
    """What the file name says it is: 'Big Room Kick 03' -> Drums."""
    words = re.sub(r"[_\-.]+", " ", name)
    fam = labeler.family(words)
    return {"drums": "Drums", "bass": "Bass", "vocals": "Vocals"}.get(fam)


def analyze(path: Path) -> dict:
    """Loop or one-shot, tempo, key, length."""
    x = audio.load(path)
    dur = len(x) / audio.SR
    if dur > MAX_SECONDS:
        raise ValueError(f"{dur / 60:.0f} minutes long: that's a song, not a sample")
    if dur < 0.01:
        raise ValueError("empty")
    loop = smp.loop_info(x, path.stem)
    key = None
    hint = stem_hint(path.stem)
    if (loop or dur > 2.0) and hint != "Drums":                   # drum hits and drum loops have no key
        from .analyze import detect_key
        keys = detect_key(x)
        if keys and keys[0]["confidence"] >= 0.5:
            key = keys[0]["camelot"]
    return {"seconds": round(dur, 3), "loop": bool(loop), "bpm": round(loop["bpm"], 2) if loop else None,
            "beats": loop.get("beats") if loop else None, "key": key, "hint": hint}


def import_folder(folder: str | Path, recursive: bool = True, progress=lambda p, m: None) -> dict:
    folder = Path(folder).expanduser()
    if not folder.is_dir():
        raise ValueError(f"No folder at {folder}")
    files = find_audio(folder, recursive)
    if not files:
        raise ValueError(f"No audio files in {folder.name}")
    progress(0.01, f"Found {len(files)} files")
    todo, skipped, failed, seen = [], [], [], set()
    for i, f in enumerate(files):
        progress(0.02 + 0.38 * i / len(files), f"Analyzing {i + 1} of {len(files)} · {f.name}")
        try:
            iid = library.item_id(LIBRARY_PROJECT, "file", fingerprint(f))
            if iid in seen or library.get(iid):       # already in, or the same file twice in this folder
                skipped.append(f.name)
                continue
            seen.add(iid)
            todo.append((iid, f, analyze(f)))
        except Exception as e:      # a broken file shouldn't stop the other 300
            log.warning("import %s: %s", f, e)
            failed.append({"file": f.name, "why": str(e) or "can't read this file (damaged, or not really audio)"})
    labels = [{"tags": [], "scores": {}} for _ in todo]
    if todo and labeler.available():
        labels = labeler.label([f for _, f, _ in todo], lambda p, m: progress(0.4 + 0.55 * p, m),
                               stems=[a["hint"] or "Imported" for _, _, a in todo])
    progress(0.96, "Filing into the library")
    added, folders = [], {}
    for (iid, f, a), lab in zip(todo, labels):
        pack = f.parent.name if f.parent != folder else folder.name
        stem = a["hint"] or sorter.folder_from_tags(lab["tags"])
        item = {"id": iid, "kind": "file", "project": LIBRARY_PROJECT, "song": pack, "ref": str(f),
                "name": f.stem, "stem_type": stem, "lane": "import", "bpm": a["bpm"], "key": a["key"],
                "camelot": a["key"], "seconds": a["seconds"], "smart_tags": lab["tags"], "tags": lab["tags"],
                "scores": lab["scores"], "file_path": str(f), "lib_path": None}
        try:
            item["lib_path"] = sorter.route(item)
        except OSError as e:
            failed.append({"file": f.name, "why": str(e)})
            continue
        added.append(library.put(item))
        top = str(Path(item["lib_path"]).relative_to(sorter.ROOT).parent)
        folders[top] = folders.get(top, 0) + 1
    progress(1.0, "Done")
    return {"folder": str(folder), "found": len(files), "added": len(added), "skipped": len(skipped),
            "failed": failed, "folders": dict(sorted(folders.items(), key=lambda kv: -kv[1])),
            "items": added[:200], "loops": sum(1 for a in added if a["bpm"]), "root": str(sorter.ROOT)}


def set_tags(iid: str, tags: list[str]) -> dict:
    it = library.get(iid)
    if not it:
        raise KeyError("Not in the library")
    it["tags"] = list(dict.fromkeys(t.strip() for t in tags if t and t.strip()))
    if it.get("lane") == "import":
        it["stem_type"] = stem_hint(it["name"]) or sorter.folder_from_tags(it["tags"])
    it["lib_path"] = sorter.route(it)
    return library.put(it)


def remove(iid: str) -> None:
    it = library.get(iid)
    if not it:
        raise KeyError("Not in the library")
    sorter.unlink(it["lib_path"])
    library.remove(iid)
