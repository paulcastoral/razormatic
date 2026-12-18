"""The library index: ~/Razormatic/library.db, one row per thing you chose to add.

Nothing is added on its own. A sample, a pad's slice or a whole stem goes in when you hit
"Add to library", so a song pulled in for its drums adds the drums and nothing else.

Each row knows the song, BPM, key (and Camelot), what kind of stem it came from, its smart
tags, where the audio lives in the project and where sorter.py linked it into the folder tree.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

DB = Path.home() / "Razormatic" / "library.db"
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id         TEXT PRIMARY KEY,      -- project:kind:ref
  kind       TEXT NOT NULL,         -- sample | pad | stem
  project    TEXT NOT NULL,
  song       TEXT,
  ref        TEXT,                  -- sample id, pad number or lane name
  name       TEXT,
  stem_type  TEXT,                  -- Drums, Vocals, Horns ... (the folder at the top of the tree)
  lane       TEXT,
  bpm        REAL,
  key        TEXT,
  camelot    TEXT,
  seconds    REAL,
  smart_tags TEXT,                  -- JSON list, CLAP's picks (kept even after you edit)
  tags       TEXT,                  -- JSON list, the tags in use (CLAP's, or yours once you edit)
  scores     TEXT,                  -- JSON {tag: probability}
  file_path  TEXT,                  -- the audio inside the project
  lib_path   TEXT,                  -- its link in ~/Razormatic/library
  added      REAL,
  updated    REAL
);
CREATE INDEX IF NOT EXISTS items_project ON items(project);
CREATE INDEX IF NOT EXISTS items_stem ON items(stem_type);
"""
JSON_COLS = ("smart_tags", "tags", "scores")


def _conn() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def item_id(project: str, kind: str, ref: str) -> str:
    return f"{project}:{kind}:{ref}"


def _row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    for k in JSON_COLS:
        d[k] = json.loads(d[k]) if d.get(k) else ([] if k != "scores" else {})
    return d


def put(item: dict) -> dict:
    """Insert or replace one row (keeps the original 'added' time)."""
    now = time.time()
    with _lock, _conn() as c:
        old = c.execute("SELECT added FROM items WHERE id = ?", (item["id"],)).fetchone()
        row = {**item, "added": old["added"] if old else now, "updated": now}
        for k in JSON_COLS:
            row[k] = json.dumps(row.get(k) or ([] if k != "scores" else {}))
        cols = ["id", "kind", "project", "song", "ref", "name", "stem_type", "lane", "bpm", "key", "camelot", "seconds",
                "smart_tags", "tags", "scores", "file_path", "lib_path", "added", "updated"]
        c.execute(f"INSERT OR REPLACE INTO items ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                  [row.get(k) for k in cols])
    return get(item["id"])


def get(iid: str) -> dict | None:
    with _conn() as c:
        return _row(c.execute("SELECT * FROM items WHERE id = ?", (iid,)).fetchone())


def remove(iid: str) -> dict | None:
    it = get(iid)
    if it:
        with _lock, _conn() as c:
            c.execute("DELETE FROM items WHERE id = ?", (iid,))
    return it


def for_project(project: str) -> list[dict]:
    with _conn() as c:
        return [_row(r) for r in c.execute("SELECT * FROM items WHERE project = ? ORDER BY added", (project,))]


def search(text: str = "", stem: str | None = None, bpm: tuple | None = None, camelot: str | None = None,
           limit: int = 500) -> list[dict]:
    """Rows matching all given filters; text matches name, song or any tag."""
    q, args = "SELECT * FROM items WHERE 1=1", []
    if text:
        q += " AND (name LIKE ? OR song LIKE ? OR tags LIKE ?)"
        args += [f"%{text}%"] * 3
    if stem:
        q += " AND stem_type = ?"
        args.append(stem)
    if bpm:
        q += " AND bpm BETWEEN ? AND ?"
        args += list(bpm)
    if camelot:
        q += " AND camelot = ?"
        args.append(camelot)
    q += " ORDER BY added DESC LIMIT ?"
    args.append(limit)
    with _conn() as c:
        return [_row(r) for r in c.execute(q, args)]
