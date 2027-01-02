"""Razormatic's own preferences: ~/Razormatic/settings.json."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

PATH = Path.home() / "Razormatic" / "settings.json"
DEFAULTS = {
    "cloud_deployed": None,        # fingerprint of the cloudsep.py last deployed to Modal
    "fission_cloud_deployed": None,  # fingerprint of cloudfission.py last deployed to Modal
    "beat_engine": "beat_this",    # "phaseit", "beat_this", "librosa", or "auto"
    "gemini_model": "gemini-3.5-flash-lite",
    "gemini_api_key": "",
}
_lock = threading.Lock()


def get_gemini_api_key() -> str:
    """Resolve Gemini API key from env first, falling back to settings.json."""
    return (os.environ.get("GEMINI_API_KEY") or get("gemini_api_key") or "").strip()


def has_gemini_api_key() -> bool:
    return bool(get_gemini_api_key())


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
