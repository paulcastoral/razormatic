"""Direct Gemini API arrangement generation for Razormatic v2.

Uses the official `google-genai` SDK with structured JSON output (Pydantic
response_schema) and strictly validates every returned source_id and stem
against the project's sources[] before returning.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

ABLETON_BUSES = ("DRUMS", "DRUMS_2", "BASS", "BASS_2", "VOCALS", "SYNTHS", "FX")
AUTOMATION_PARAMS = ("volume_db", "hpf_freq_norm", "lpf_freq_norm")


class ClipSchema(BaseModel):
    clip_id: str = Field(description="Unique clip identifier, e.g. clip_1")
    source_id: str = Field(description="Must match a source_id from the provided project context")
    stem: str = Field(description="Must match an available stem key on that source")
    src_start_bar: float = Field(description="1-indexed start bar within the source stem (>= 1.0)")
    src_length_bars: float = Field(description="Length in bars to read from the source stem (> 0)")
    dest_start_bar: float = Field(description="1-indexed start bar on the arrangement timeline (>= 1.0)")
    dest_length_bars: float = Field(description="Length in bars on the arrangement timeline (> 0)")
    loop: bool = Field(default=False)
    gain_db: float = Field(default=0.0, description="Clip gain in dB (-60.0 to 12.0)")
    label: str = Field(default="", description="Optional short section/chop label, e.g. Chorus, Outro, Spoken Hook")


class AutomationPointSchema(BaseModel):
    bar: float = Field(description="1-indexed bar position (>= 1.0)")
    value: float = Field(description="dB for volume_db, or 0.0-1.0 normalized for filter params")


class AutomationSchema(BaseModel):
    param: Literal["volume_db", "hpf_freq_norm", "lpf_freq_norm"]
    points: list[AutomationPointSchema]


class LaneSchema(BaseModel):
    lane_id: str
    name: str
    ableton_bus: Literal["DRUMS", "DRUMS_2", "BASS", "BASS_2", "VOCALS", "SYNTHS", "FX"]
    clips: list[ClipSchema] = Field(default_factory=list)
    automation: list[AutomationSchema] = Field(default_factory=list)


class ArrangementSchema(BaseModel):
    lanes: list[LaneSchema]


SYSTEM_INSTRUCTION = (
    "You are an expert club remix producer in the Razormaid! tradition. "
    "Design a musical, grid-locked multi-track club arrangement as a JSON object "
    "with top-level key 'lanes'.\n"
    "STRICT RULES:\n"
    "1. Valid IDs & Stems: Use ONLY source_id values and stem names that exist in the provided project context.\n"
    "2. Role Fidelity: Never confuse TRACK A (primary) and TRACK B (donor). When the user asks for "
    "'Track B's drums and bass', use ONLY the donor source_id for the DRUMS and BASS lanes. "
    "When the user asks for 'Track A's vocals/synths', use ONLY the primary source_id.\n"
    "3. No Silent Slices: ONLY pick src_start_bar from sections where that specific stem is listed "
    "in that section's `active_stems` array (RMS > -35 dBFS). Never pull a drum, bass, or vocal loop "
    "from a section where that stem is silent.\n"
    "4. Complete Arrangement Arc: Plan the full bar timeline first (e.g., Intro 1-33, Verse 33-65, "
    "Chorus 65-81, Breakdown 81-97, Final Chorus 97-113, Outro 113-129) and ensure EVERY requested "
    "section—especially the final chorus and drum outro—is populated on the correct lanes.\n"
    "5. Looping: When extending a short 8-bar or 16-bar drum/bass groove across a longer section "
    "(e.g. 32 bars), set `loop: true` with `src_length_bars` matching the clean groove section.\n"
    "6. Grid & Bounds: Keep all bar numbers 1-indexed and within valid bounds (no negative bars, lengths > 0). "
    "Prefer clean 4/8/16/32-bar phrase boundaries for DJ usability.\n"
    "7. Buses & Automation: Use ableton_bus values strictly from: DRUMS, DRUMS_2, BASS, BASS_2, VOCALS, SYNTHS, FX. "
    "Use automation param values strictly from: volume_db, hpf_freq_norm, lpf_freq_norm.\n"
    "8. Highlights & Creativity: Pay special attention to `highlights` (especially `spoken_word` samples "
    "and `vocal_hook`s). Use them creatively to break formulaic patterns—such as teasing a spoken-word "
    "sample during the intro, dropping the drums for 1-2 bars before a drop so a spoken line hits solo, "
    "or weaving dialogue into the breakdown.\n"
    "9. Pinned Chops: If `pinned_chops` are provided, you MUST incorporate those specific user-selected "
    "chops into the arrangement at musically appropriate moments (intros, pre-drop teases, breakdowns, "
    "or hooks) and pass their `name` as the clip's `label` so they are clearly named in Ableton.\n"
    "10. Exact Bar-Count Precision: Follow exact bar counts requested by the user. A 16-bar intro is "
    "bars 1-17 (length 16), NOT 1-33. A 16-bar outro is length 16, NOT 32. Never invent src_start_bar "
    "or src_end values past a source's `total_bars`.\n"
    "11. Secondary Layering Buses: You now have secondary layering buses (`DRUMS_2` and `BASS_2`). "
    "When the user asks to layer, blend, or subtly mix Track B's drums/bass with Track A's original "
    "drums/bass, keep Track A on `DRUMS`/`BASS` and place Track B on `DRUMS_2`/`BASS_2` simultaneously—"
    "using volume automation (e.g., -4 dB to -6 dB) or gentle filter sweeps on the secondary layer so "
    "it glues underneath without overpowering the primary track. Only use `DRUMS_2` and `BASS_2` when "
    "layering is musically appropriate or requested; for clean drum swaps, continue using `DRUMS` and `BASS`.\n"
)


def _compute_active_stems_map(
    source: dict[str, Any],
    project_dir: Path | None,
    bpm: float,
    beats_per_bar: int = 4,
    threshold_db: float = -35.0,
) -> dict[str, list[str]]:
    """Return {section_id: [stem_names with RMS > threshold_db]} for a source."""
    if project_dir is None:
        return {}
    sections = source.get("sections") or []
    stems = source.get("stems") or {}
    if not sections or not stems:
        return {}

    import numpy as np
    import soundfile as sf

    bar_sec = (60.0 / max(float(bpm), 1.0)) * float(beats_per_bar)
    active: dict[str, list[str]] = {
        str(sec.get("id") or f"sec_{i}"): [] for i, sec in enumerate(sections)
    }

    for stem_name, rel_path in stems.items():
        if stem_name == "model" or not rel_path:
            continue
        wav_path = Path(project_dir) / str(rel_path)
        if not wav_path.exists():
            continue
        try:
            with sf.SoundFile(str(wav_path), "r") as f:
                sr = f.samplerate
                total_frames = len(f)
                for i, sec in enumerate(sections):
                    sec_id = str(sec.get("id") or f"sec_{i}")
                    t0 = sec.get("start_sec")
                    t1 = sec.get("end_sec")
                    if t0 is None:
                        t0 = (float(sec.get("start_bar", 1)) - 1.0) * bar_sec
                    if t1 is None:
                        t1 = (float(sec.get("end_bar", 1)) - 1.0) * bar_sec
                    i0 = max(0, min(total_frames, int(round(float(t0) * sr))))
                    i1 = max(i0, min(total_frames, int(round(float(t1) * sr))))
                    if i1 <= i0:
                        continue
                    f.seek(i0)
                    # Sample up to 60s if a section is huge to keep scan fast
                    chunk = f.read(min(i1 - i0, sr * 60), dtype="float32", always_2d=True)
                    if chunk.size == 0:
                        continue
                    mono = chunk.mean(axis=1)
                    rms = float(np.sqrt(np.mean(mono * mono)))
                    db = 20.0 * math.log10(max(rms, 1e-12))
                    if db > threshold_db:
                        active[sec_id].append(stem_name)
        except Exception:
            continue
    return active


def _source_total_bars(source: dict[str, Any], project_dir: Path | None, bpm: float, beats_per_bar: int = 4) -> int | None:
    if project_dir is None:
        return None
    import soundfile as sf
    bar_sec = (60.0 / max(float(bpm), 1.0)) * float(beats_per_bar)
    candidates: list[str] = []
    if source.get("warped_audio_path"):
        candidates.append(str(source["warped_audio_path"]))
    for k, rel in (source.get("stems") or {}).items():
        if k != "model" and rel:
            candidates.append(str(rel))
    for rel in candidates:
        fp = project_dir / rel
        if fp.exists():
            try:
                dur = float(sf.info(str(fp)).duration)
                return max(1, int(math.floor(dur / bar_sec)))
            except Exception:
                continue
    return None


def _stem_bar_rms_db(wav_path: Path, bpm: float, beats_per_bar: int = 4) -> tuple[list[float], int]:
    """Return (per_bar_rms_db, max_bars) for a WAV file."""
    import numpy as np
    import soundfile as sf

    bar_sec = (60.0 / max(float(bpm), 1.0)) * float(beats_per_bar)
    db_vals: list[float] = []
    with sf.SoundFile(str(wav_path), "r") as f:
        sr = f.samplerate
        bar_frames = max(1, int(round(bar_sec * sr)))
        total_frames = len(f)
        max_bars = max(1, total_frames // bar_frames)
        for _ in range(max_bars):
            chunk = f.read(bar_frames, dtype="float32", always_2d=True)
            if chunk.size == 0:
                db_vals.append(-120.0)
                continue
            mono = chunk.mean(axis=1)
            rms = float(np.sqrt(np.mean(mono * mono)))
            db_vals.append(20.0 * math.log10(max(rms, 1e-12)))
    return db_vals, max_bars


def repair_arrangement_audio(
    arrangement: dict[str, Any],
    project: dict[str, Any],
    project_dir: str | Path | None,
    threshold_db: float = -35.0,
) -> dict[str, Any]:
    """Deterministically clamp out-of-bounds clips and relocate silent/sparse slices."""
    if project_dir is None:
        return arrangement
    pdir = Path(project_dir)
    master = project.get("master") or {}
    bpm = float(master.get("bpm") or 126.0)
    beats_per_bar = int((master.get("time_signature") or [4, 4])[0])
    sources_by_id = {s.get("source_id"): s for s in (project.get("sources") or []) if s.get("source_id")}
    rms_cache: dict[str, tuple[list[float], int]] = {}

    for lane in arrangement.get("lanes") or []:
        for clip in lane.get("clips") or []:
            sid = clip.get("source_id")
            stem = clip.get("stem")
            src = sources_by_id.get(sid)
            if not src or not stem:
                continue
            rel = (src.get("stems") or {}).get(stem)
            if not rel:
                continue
            wav_path = pdir / str(rel)
            if not wav_path.exists():
                continue

            cache_key = str(wav_path.resolve())
            if cache_key not in rms_cache:
                try:
                    rms_cache[cache_key] = _stem_bar_rms_db(wav_path, bpm, beats_per_bar)
                except Exception:
                    continue
            bar_dbs, max_bars = rms_cache[cache_key]
            if max_bars <= 0:
                continue

            # 1. Bounds check (1-indexed bars: start=1, len=max_bars covers [0, max_bars))
            src_len = max(1, int(round(float(clip.get("src_length_bars") or 1))))
            if src_len > max_bars:
                src_len = max_bars
                clip["src_length_bars"] = float(src_len)
            src_start = max(1, int(round(float(clip.get("src_start_bar") or 1))))
            if src_start + src_len - 1 > max_bars:
                src_start = max(1, max_bars - src_len + 1)
                clip["src_start_bar"] = float(src_start)

            # 2. Active-bar density check
            i0 = src_start - 1
            window = bar_dbs[i0 : i0 + src_len]
            if not window:
                continue
            active_ratio = sum(1 for db in window if db > threshold_db) / float(len(window))
            needs_repair = (active_ratio == 0.0) or (stem in ("drums", "bass") and active_ratio < 0.60)
            if not needs_repair:
                continue

            best_start_idx = i0
            best_score = (active_ratio >= 0.80, active_ratio, sum(window) / float(len(window)))
            for cand_i in range(0, max_bars - src_len + 1):
                cw = bar_dbs[cand_i : cand_i + src_len]
                c_ratio = sum(1 for db in cw if db > threshold_db) / float(len(cw))
                c_mean = sum(cw) / float(len(cw))
                score = (c_ratio >= 0.80, c_ratio, c_mean)
                if score > best_score:
                    best_score = score
                    best_start_idx = cand_i

            if best_start_idx != i0:
                clip["src_start_bar"] = float(best_start_idx + 1)

    return arrangement


def build_project_context(project: dict[str, Any], project_dir: str | Path | None = None) -> dict[str, Any]:
    """Build a compact context payload from project.json v2 with active_stems and clear A/B roles."""
    master = project.get("master") or {}
    bpm = float(master.get("bpm") or 126.0)
    beats_per_bar = int((master.get("time_signature") or [4, 4])[0])
    pdir = Path(project_dir) if project_dir is not None else None

    role_labels = {
        "primary": "TRACK A (Primary)",
        "donor": "TRACK B (Club Donor)",
        "sample": "SAMPLE",
    }

    sources_ctx = []
    for s in project.get("sources") or []:
        role = str(s.get("role") or "donor")
        stem_keys = [k for k in (s.get("stems") or {}).keys() if k != "model"]
        active_map = _compute_active_stems_map(s, pdir, bpm, beats_per_bar=beats_per_bar)
        secs = []
        for i, sec in enumerate(s.get("sections") or []):
            sec_id = str(sec.get("id") or f"sec_{i}")
            entry = {
                "id": sec_id,
                "label": sec.get("label"),
                "start_bar": sec.get("start_bar"),
                "end_bar": sec.get("end_bar"),
                "energy": sec.get("energy"),
            }
            if sec_id in active_map:
                entry["active_stems"] = active_map[sec_id]
            secs.append(entry)
        src_entry: dict[str, Any] = {
            "track_label": role_labels.get(role, role.upper()),
            "source_id": s.get("source_id"),
            "role": role,
            "label": s.get("label"),
            "stems": stem_keys,
            "sections": secs,
            "highlights": s.get("highlights") or [],
        }
        tb = _source_total_bars(s, pdir, bpm, beats_per_bar=beats_per_bar)
        if tb is not None:
            src_entry["total_bars"] = tb
        sources_ctx.append(src_entry)
    pinned_chops: list[dict[str, Any]] = []
    # Explicit project-level pinned_chops list
    for ch in project.get("pinned_chops") or []:
        if isinstance(ch, dict):
            pinned_chops.append({
                "source_id": ch.get("source_id"),
                "stem": ch.get("stem"),
                "start_bar": ch.get("start_bar"),
                "end_bar": ch.get("end_bar"),
                "name": ch.get("name"),
            })
    # Also collect any Sampler samples flagged with include_in_remix=True
    primary_id = next((s.get("source_id") for s in (project.get("sources") or []) if s.get("role") == "primary"), None)
    samples_dict = project.get("samples") or {}
    if isinstance(samples_dict, dict):
        bar_sec = (60.0 / max(bpm, 1.0)) * float(beats_per_bar)
        for sid, sm in samples_dict.items():
            if not isinstance(sm, dict) or not sm.get("include_in_remix"):
                continue
            s_bar = sm.get("start_bar")
            e_bar = sm.get("end_bar")
            if s_bar is None and sm.get("t0") is not None:
                s_bar = max(1, int(round(float(sm["t0"]) / bar_sec)) + 1)
            if e_bar is None and sm.get("t1") is not None:
                e_bar = max(int(s_bar or 1) + 1, int(round(float(sm["t1"]) / bar_sec)) + 1)
            pinned_chops.append({
                "source_id": sm.get("source_id") or primary_id,
                "stem": sm.get("stem") or sm.get("lane") or "vocals",
                "start_bar": s_bar,
                "end_bar": e_bar,
                "name": sm.get("name") or sid,
            })

    ctx: dict[str, Any] = {
        "master": {
            "bpm": bpm,
            "key": master.get("key", "8A"),
            "time_signature": master.get("time_signature", [4, 4]),
            "total_bars": master.get("total_bars", 160),
        },
        "sources": sources_ctx,
    }
    if pinned_chops:
        ctx["pinned_chops"] = pinned_chops
    return ctx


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
            if clip["src_start_bar"] < 1.0 or clip["dest_start_bar"] < 1.0:
                raise ValueError(f"Clip '{clip['clip_id']}' has bar number < 1.0")
            if clip["src_length_bars"] <= 0.0 or clip["dest_length_bars"] <= 0.0:
                raise ValueError(f"Clip '{clip['clip_id']}' has non-positive length")
            clip["gain_db"] = max(-60.0, min(12.0, float(clip["gain_db"])))
    return result


def generate_arrangement(
    project: dict[str, Any],
    user_prompt: str,
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
    project_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Generate and validate a v2 arrangement dict using the google-genai SDK."""
    if not api_key or not api_key.strip():
        raise ValueError("Missing GEMINI_API_KEY.")

    from google import genai
    from google.genai import types

    context = build_project_context(project, project_dir=project_dir)
    prompt = (
        f"Project context (JSON):\n{json.dumps(context, indent=2)}\n\n"
        f"Remix brief:\n{user_prompt.strip()}\n"
    )

    client = genai.Client(api_key=api_key.strip())
    cfg_kwargs: dict[str, Any] = {
        "system_instruction": SYSTEM_INSTRUCTION,
        "response_mime_type": "application/json",
        "response_schema": ArrangementSchema,
        "temperature": 0.4,
    }
    if hasattr(types, "HttpOptions"):
        cfg_kwargs["http_options"] = types.HttpOptions(timeout=60000)
    resp = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(**cfg_kwargs),
    )

    text = getattr(resp, "text", None) or ""
    if not text.strip():
        raise RuntimeError("Gemini returned an empty response.")

    raw = json.loads(text)
    validated = validate_arrangement(raw, project)
    return repair_arrangement_audio(validated, project, project_dir)
