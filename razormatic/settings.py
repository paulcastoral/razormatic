"""Razormatic's own preferences: ~/Razormatic/settings.json."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

PATH = Path.home() / "Razormatic" / "settings.json"
DEFAULTS = {
    "instruments_on": "mac",       # where the 12-instrument split runs: "mac" or "cloud" (Modal)
    "cloud_deployed": None,        # fingerprint of the cloudsep.py last deployed to Modal
}
_lock = threading.Lock()


def load() -> dict:
    try:
        return {**DEFAULTS, **json.loads(PATH.read_text())}
    except (OSError, ValueError):
        return dict(DEFAULTS)


def get(key: str):
    return load().get(key, DEFAULTS.get(key))


def update(**changes) -> dict:
    with _lock:
        s = load()
        s.update({k: v for k, v in changes.items() if k in DEFAULTS})
        PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(s, indent=1))
        os.replace(tmp, PATH)
        return s
