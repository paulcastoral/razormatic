"""AI audio highlight detection (spoken word, vocal hooks, chants, ad-libs, chops).

Encodes a lightweight mono 16 kHz clip from the source's vocals stem (or warped
mix fallback), sends it to Gemini via `google-genai`, and converts the returned
timestamps into accurate 1-indexed bar numbers using the track's BPM.
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Literal

import numpy as np
import soundfile as sf
from pydantic import BaseModel, Field

HIGHLIGHT_TYPES = ("spoken_word", "vocal_hook", "chant", "ad_lib", "instrumental_hook")


class RawHighlightSchema(BaseModel):
    type: Literal["spoken_word", "vocal_hook", "chant", "ad_lib", "instrumental_hook"]
    start_sec: float = Field(description="Start timestamp in seconds")
    end_sec: float = Field(description="End timestamp in seconds")
    transcript_or_desc: str = Field(description="Short quote or concise description of the moment")
    stem: Literal["vocals", "other"] = Field(default="vocals")
    remix_tip: str = Field(default="", description="Brief producer tip for how to use this highlight")


class HighlightsResponseSchema(BaseModel):
    highlights: list[RawHighlightSchema] = Field(default_factory=list)


def _sec_to_bar(sec: float, bpm: float, beats_per_bar: int = 4) -> int:
    bar_sec = (60.0 / max(float(bpm), 1.0)) * float(beats_per_bar)
    return max(1, int(round(max(0.0, float(sec)) / bar_sec)) + 1)


def _encode_lightweight_audio(wav_path: Path, target_sr: int = 16000) -> tuple[bytes, str, float]:
    """Return (audio_bytes, mime_type, duration_sec) for fast Gemini upload."""
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            mp3_path = Path(tmp.name)
        try:
            r = subprocess.run(
                [
                    ffmpeg, "-y", "-i", str(wav_path),
                    "-ac", "1", "-ar", str(target_sr), "-b:a", "48k",
                    "-t", "420",
                    str(mp3_path),
                ],
                capture_output=True,
                timeout=60,
            )
            if r.returncode == 0 and mp3_path.exists() and mp3_path.stat().st_size > 0:
                info = sf.info(str(wav_path))
                return mp3_path.read_bytes(), "audio/mp3", min(float(info.duration), 420.0)
        finally:
            mp3_path.unlink(missing_ok=True)

    # Pure-Python fallback: mono 16 kHz PCM16 WAV capped at 180s to stay compact
    y, sr = sf.read(str(wav_path), dtype="float32", always_2d=True)
    mono = y.mean(axis=1)
    max_samples = int(sr * 180)
    if len(mono) > max_samples:
        mono = mono[:max_samples]
    duration = len(mono) / float(sr) if sr else 0.0
    if sr != target_sr and len(mono) > 1:
        new_len = max(1, int(round(len(mono) * target_sr / float(sr))))
        idx = np.linspace(0, len(mono) - 1, num=new_len)
        mono = np.interp(idx, np.arange(len(mono)), mono).astype(np.float32)
        sr = target_sr
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        out_wav = Path(tmp.name)
    try:
        sf.write(str(out_wav), mono, sr, subtype="PCM_16")
        return out_wav.read_bytes(), "audio/wav", duration
    finally:
        out_wav.unlink(missing_ok=True)


def _locate_audio(source: dict[str, Any], project_dir: Path) -> tuple[Path, str]:
    stems = source.get("stems") or {}
    if stems.get("vocals"):
        vp = project_dir / str(stems["vocals"])
        if vp.exists():
            return vp, "vocals"
    if source.get("warped_audio_path"):
        wp = project_dir / str(source["warped_audio_path"])
        if wp.exists():
            return wp, "other"
    if source.get("file_path"):
        fp = project_dir / str(source["file_path"])
        if fp.exists():
            return fp, "other"
    raise FileNotFoundError(f"No audio file found for source '{source.get('source_id')}'")


def analyze_source_highlights(
    source: dict[str, Any],
    project_dir: str | Path,
    bpm: float,
    api_key: str,
    model: str = "gemini-3.5-flash",
    beats_per_bar: int = 4,
) -> list[dict[str, Any]]:
    """Detect remix-worthy audio highlights using Gemini and map timestamps to 1-indexed bars."""
    if not api_key or not api_key.strip():
        raise ValueError("Missing GEMINI_API_KEY.")

    pdir = Path(project_dir)
    audio_path, default_stem = _locate_audio(source, pdir)
    audio_bytes, mime_type, duration = _encode_lightweight_audio(audio_path)

    from google import genai
    from google.genai import types

    prompt = (
        f"Listen to this audio stem ({default_stem}, duration ~{duration:.1f}s, "
        f"tempo {float(bpm):.2f} BPM, {beats_per_bar}/4 time). "
        "Identify up to 10 distinct, remix-worthy standout moments:\n"
        "- spoken_word (dialogue, spoken intros, monologues, talk-over lines)\n"
        "- vocal_hook (catchy sung chorus lines or memorable phrases)\n"
        "- chant (crowd chants, repetitive vocal hooks)\n"
        "- ad_lib (punchy shouts, breaths, drops, tags)\n"
        "- instrumental_hook (standout riffs or synth stabs if audible)\n"
        "Return exact start_sec and end_sec timestamps in seconds, a short quote or "
        "description in transcript_or_desc, stem ('vocals' or 'other'), and a brief remix_tip."
    )

    client = genai.Client(api_key=api_key.strip())
    cfg_kwargs: dict[str, Any] = {
        "response_mime_type": "application/json",
        "response_schema": HighlightsResponseSchema,
        "temperature": 0.3,
    }
    if hasattr(types, "HttpOptions"):
        cfg_kwargs["http_options"] = types.HttpOptions(timeout=60000)

    part = types.Part.from_bytes(data=audio_bytes, mime_type=mime_type)
    resp = client.models.generate_content(
        model=model,
        contents=[part, prompt],
        config=types.GenerateContentConfig(**cfg_kwargs),
    )

    text = getattr(resp, "text", None) or ""
    if not text.strip():
        return []

    parsed = HighlightsResponseSchema.model_validate(json.loads(text))
    bar_sec = (60.0 / max(float(bpm), 1.0)) * float(beats_per_bar)

    out: list[dict[str, Any]] = []
    for h in parsed.highlights:
        s_sec = max(0.0, float(h.start_sec))
        e_sec = max(s_sec, float(h.end_sec))
        s_bar = _sec_to_bar(s_sec, bpm, beats_per_bar)
        e_bar = max(s_bar + 1, _sec_to_bar(e_sec, bpm, beats_per_bar))
        if e_sec - s_sec < 0.1 and bar_sec > 0:
            continue
        out.append({
            "type": h.type,
            "start_sec": round(s_sec, 3),
            "end_sec": round(e_sec, 3),
            "start_bar": s_bar,
            "end_bar": e_bar,
            "transcript_or_desc": h.transcript_or_desc.strip(),
            "stem": h.stem if default_stem == "vocals" else "other",
            "remix_tip": h.remix_tip.strip(),
        })
    return out
