"""Folder router: file a library item into the smart folder tree.

    ~/Razormatic/library/<Stem>/<BPM range>/<Tag>/<song>_<name>_<bpm>bpm_<camelot>.wav

e.g. library/Horns/120-129/horn stab/you-are-the-one_horn-stab_124bpm_8A.wav

Files are hard links to the audio inside the project: no extra disk space, instant, and the
same file Finder, Ableton or the DJS-1000 tools see. On another drive (where a hard link
can't reach) it's a copy. Re-tagging moves the link; removing deletes only the link.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

ROOT = Path.home() / "Razormatic" / "library"

# stem lane -> the top folder
STEM_FOLDERS = {"drums": "Drums", "bass": "Bass", "vocals": "Vocals", "other": "Other", "guitar": "Guitar",
                "acoustic": "Guitar", "piano": "Keys", "keys": "Keys", "horns": "Horns", "strings": "Strings",
                "mallets": "Mallets", "sitar": "Other", "fx": "FX", "rest": "Other", "mix": "Full mix",
                "import": "Imported", "kick": "Drums", "snare": "Drums", "toms": "Drums", "hats": "Drums",
                "ride": "Drums", "crash": "Drums", "lead": "Vocals", "backing": "Vocals"}


def stem_type(lane: str | None) -> str:
    """The top folder for a lane: 'drums.kick' -> Drums, 'other.horns' -> Horns, 'copy:x' -> its parent."""
    if not lane:
        return "Other"
    lane = lane.split(":", 1)[1] if lane.startswith("copy:") else lane
    parts = lane.split(".")
    for p in (parts[-1], parts[0]):    # the part split off ("other.horns" -> horns), else the stem
        if p in STEM_FOLDERS:
            return STEM_FOLDERS[p]
    return parts[0].capitalize()


# an imported sample has no stem: its folder comes from what CLAP heard (its first sound tag)
TAG_FOLDERS = (("horn", "Horns"), ("brass", "Horns"), ("sax", "Horns"), ("trumpet", "Horns"), ("flute", "Horns"),
               ("string", "Strings"), ("guitar", "Guitar"), ("piano", "Keys"), ("organ", "Keys"), ("clavinet", "Keys"),
               ("synth", "Keys"), ("arpeggio", "Keys"), ("vibraphone", "Mallets"), ("marimba", "Mallets"),
               ("bells", "Mallets"), ("effect", "FX"), ("riser", "FX"), ("sweep", "FX"))


def folder_from_tags(tags: list[str]) -> str:
    from .labeler import family
    for t in tags:
        fam = family(t)
        if fam != "melodic":
            return {"drums": "Drums", "bass": "Bass", "vocals": "Vocals"}[fam]
        for word, folder in TAG_FOLDERS:
            if word in t.lower():
                return folder
    return "Imported"


def bpm_range(bpm: float | None) -> str:
    if not bpm:
        return "No BPM"
    lo = int(round(bpm)) // 10 * 10
    return f"{lo}-{lo + 9}"


def slug(s: str, n: int = 40) -> str:
    s = re.sub(r"\(.*?\)|\[.*?\]", "", s or "")                      # "(Official Music Video)" etc.
    s = re.sub(r"[^\w\s.-]", "", s, flags=re.UNICODE).strip().lower().replace(".", "-")
    s = re.sub(r"[\s_]+", "-", s)
    return re.sub(r"-{2,}", "-", s).strip("-")[:n].strip("-") or "untitled"


def folder_tag(tags: list[str]) -> str:
    return tags[0] if tags else "untagged"


def target(item: dict) -> Path:
    bpm = item.get("bpm")
    song, name = slug(item.get("song") or ""), slug(item.get("name") or "")
    if song and name.startswith(song):          # sample names often start with the song's name
        name = name[len(song):].strip("-")
    if bpm:                                     # "funk-bass-118bpm" + "_118bpm": say it once
        name = re.sub(rf"-?{round(bpm)}-?bpm\b", "", name).strip("-") or name
    stem_name = "_".join(b for b in (song, name) if b) or "untitled"
    if bpm:
        stem_name += f"_{round(bpm)}bpm"
    if item.get("camelot"):
        stem_name += f"_{item['camelot']}"
    tag = re.sub(r"[/:]", "-", folder_tag(item.get("tags") or []))
    ext = Path(item.get("file_path") or "x.wav").suffix.lower() or ".wav"   # a linked file keeps its format
    return ROOT / item["stem_type"] / bpm_range(bpm) / tag / f"{stem_name}{ext}"


def link(src: Path, dst: Path) -> Path:
    """Hard-link src at dst (a copy if they're on different drives). Never overwrites another
    file: a clash gets ' 2', ' 3' ... on the end."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    out, n = dst, 2
    while out.exists():
        if out.samefile(src):
            return out
        out = dst.with_name(f"{dst.stem} {n}{dst.suffix}")
        n += 1
    try:
        os.link(src, out)
    except OSError:
        shutil.copy2(src, out)
    return out


def _same(src: Path, link: Path) -> bool:
    """Is this link still this file? (On another drive it's a copy: same size and time, then.)"""
    if link.samefile(src):
        return True
    a, b = src.stat(), link.stat()
    return a.st_dev != b.st_dev and a.st_size == b.st_size and abs(a.st_mtime - b.st_mtime) < 2


def unlink(path: str | None) -> None:
    """Remove a library link and any folders it leaves empty (never the project's own file)."""
    if not path:
        return
    p = Path(path)
    try:
        p.resolve().relative_to(ROOT.resolve())
    except ValueError:
        return
    p.unlink(missing_ok=True)
    d = p.parent
    while d != ROOT and d.is_dir() and not any(d.iterdir()):
        d.rmdir()
        d = d.parent


def route(item: dict) -> str:
    """Put the item where its metadata says it belongs (moving it if it was elsewhere)."""
    src = Path(item["file_path"])
    dst = target(item)
    old = item.get("lib_path")
    if old and Path(old).exists() and not _same(src, Path(old)):
        unlink(old)                 # the audio was made again (a new split): link the new one
        old = None
    if old and Path(old) == dst and dst.exists():
        return old
    new = link(src, dst)
    if old and Path(old) != new:
        unlink(old)
    return str(new)
