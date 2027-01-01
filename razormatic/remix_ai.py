"""Direct Gemini API arrangement generation for Razormatic v2.

Uses the official `google-genai` SDK with structured JSON output (Pydantic
response_schema) and strictly validates every returned source_id and stem
against the project's sources[] before returning.
"""
from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

ABLETON_BUSES = ("DRUMS", "BASS", "VOCALS", "SYNTHS", "FX")
AUTOMATION_PARAMS = ("volume_db", "hpf_freq_norm", "lpf_freq_norm")


class ClipSchema(BaseModel):
    clip_id: str = Field(description="Unique clip identifier, e.g. clip_1")
    source_id: str = Field(description="Must match a source_id from the provided project context")
    stem: str = Field(description="Must match an available stem key on that source")
    src_start_bar: float = Field(ge=1.0, description="1-indexed start bar within the source stem")
    src_length_bars: float = Field(gt=0.0, description="Length in bars to read from the source stem")
    dest_start_bar: float = Field(ge=1.0, description="1-indexed start bar on the arrangement timeline")
    dest_length_bars: float = Field(gt=0.0, description="Length in bars on the arrangement timeline")
    loop: bool = Field(default=False)
    gain_db: float = Field(default=0.0, ge=-60.0, le=12.0)


class AutomationPointSchema(BaseModel):
    bar: float = Field(ge=1.0, description="1-indexed bar position")
    value: float = Field(description="dB for volume_db, or 0.0-1.0 normalized for filter params")


class AutomationSchema(BaseModel):
    param: Literal["volume_db", "hpf_freq_norm", "lpf_freq_norm"]
    points: list[AutomationPointSchema]


class LaneSchema(BaseModel):
    lane_id: str
    name: str
    ableton_bus: Literal["DRUMS", "BASS", "VOCALS", "SYNTHS", "FX"]
    clips: list[ClipSchema] = Field(default_factory=list)
    automation: list[AutomationSchema] = Field(default_factory=list)


class ArrangementSchema(BaseModel):
    lanes: list[LaneSchema]


SYSTEM_INSTRUCTION = (
    "You are an expert club remix producer in the Razormaid! tradition. "
    "Design a musical, grid-locked multi-track club arrangement as a JSON object "
    "with top-level key 'lanes'. "
    "Rules:\n"
    "1. Use ONLY source_id values and stem names that exist in the provided project context.\n"
    "2. Keep all bar numbers 1-indexed and within valid bounds (no negative bars, lengths > 0).\n"
    "3. Use ableton_bus values strictly from: DRUMS, BASS, VOCALS, SYNTHS, FX.\n"
    "4. Use automation param values strictly from: volume_db, hpf_freq_norm, lpf_freq_norm.\n"
    "5. Prefer clean 4/8/16/32-bar phrase boundaries for club DJ usability (intros, drops, breaks, outros).\n"
)


def build_project_context(project: dict[str, Any]) -> dict[str, Any]:
    """Build a compact context payload from project.json v2."""
    master = project.get("master") or {}
    sources_ctx = []
    for s in project.get("sources") or []:
        stem_keys = [k for k in (s.get("stems") or {}).keys() if k != "model"]
        secs = [
            {
                "id": sec.get("id"),
                "label": sec.get("label"),
                "start_bar": sec.get("start_bar"),
                "end_bar": sec.get("end_bar"),
                "energy": sec.get("energy"),
            }
            for sec in (s.get("sections") or [])
        ]
        sources_ctx.append({
            "source_id": s.get("source_id"),
            "role": s.get("role"),
            "label": s.get("label"),
            "stems": stem_keys,
            "sections": secs,
        })
    return {
        "master": {
            "bpm": master.get("bpm", 126.0),
            "key": master.get("key", "8A"),
            "time_signature": master.get("time_signature", [4, 4]),
            "total_bars": master.get("total_bars", 160),
        },
        "sources": sources_ctx,
    }


def validate_arrangement(arrangement: dict[str, Any], project: dict[str, Any]) -> dict[str, Any]:
    """Validate that every clip references an existing source_id and stem key."""
    sources = project.get("sources") or []
    valid_stems: dict[str, set[str]] = {
        s["source_id"]: {k for k in (s.get("stems") or {}).keys() if k != "model"}
        for s in sources
        if s.get("source_id")
    }
    parsed = ArrangementSchema.model_validate(arrangement)
    result = parsed.model_dump()

    for lane in result["lanes"]:
        for clip in lane["clips"]:
            sid = clip["source_id"]
            stem = clip["stem"]
            if sid not in valid_stems:
                raise ValueError(f"Arrangement references unknown source_id '{sid}' (valid: {sorted(valid_stems)})")
            if stem not in valid_stems[sid]:
                raise ValueError(
                    f"Arrangement references unavailable stem '{stem}' on source '{sid}' "
                    f"(valid: {sorted(valid_stems[sid])})"
                )
    return result


def generate_arrangement(
    project: dict[str, Any],
    user_prompt: str,
    api_key: str,
    model: str = "gemini-2.5-flash",
) -> dict[str, Any]:
    """Generate and validate a v2 arrangement dict using the google-genai SDK."""
    if not api_key or not api_key.strip():
        raise ValueError("Missing GEMINI_API_KEY.")

    from google import genai
    from google.genai import types

    context = build_project_context(project)
    prompt = (
        f"Project context (JSON):\n{json.dumps(context, indent=2)}\n\n"
        f"Remix brief:\n{user_prompt.strip()}\n"
    )

    client = genai.Client(api_key=api_key.strip())
    resp = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=ArrangementSchema,
            temperature=0.4,
        ),
    )

    text = getattr(resp, "text", None) or ""
    if not text.strip():
        raise RuntimeError("Gemini returned an empty response.")

    raw = json.loads(text)
    return validate_arrangement(raw, project)
