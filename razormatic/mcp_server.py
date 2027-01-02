"""Minimal zero-dependency MCP (Model Context Protocol) server over stdio for Razormatic.

Run with:
    uv run razormatic mcp

Implements JSON-RPC 2.0 MCP methods (initialize, notifications/initialized, ping,
tools/list, tools/call) so Claude Desktop, Cursor, Antigravity, or any MCP client
can inspect projects, read/save Harvest scans, copy drum patterns, update Flip,
place drums in Arrange step lanes, and assign DJS-1000 pads.
"""
from __future__ import annotations

import json
import sys
import traceback
from typing import Any

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "razormatic", "version": "0.1.0"}


def _project(pid: str):
    from .project import Project
    return Project.get(pid)


def _tool_list_projects(_args: dict) -> Any:
    from .project import Project
    return Project.all()


def _tool_get_project(args: dict) -> Any:
    p = _project(args["project_id"])
    summary = p.summary()
    summary["flip"] = p.meta.get("flip") or {}
    summary["has_harvest"] = p.saved_harvest() is not None
    return summary


def _tool_get_harvest(args: dict) -> Any:
    p = _project(args["project_id"])
    if args.get("scan"):
        return p.harvest()
    saved = p.saved_harvest()
    if saved is None:
        return {"empty": True, "message": "No saved Harvest scan yet. Call get_harvest with scan=true to scan the song."}
    return saved


def _tool_list_samples(args: dict) -> Any:
    p = _project(args["project_id"])
    return p.samples()


def _tool_keep_harvest_item(args: dict) -> Any:
    p = _project(args["project_id"])
    s = p.grab(args["lane"], float(args["t0"]), float(args["t1"]), args.get("name"))
    return {"sample": s}


def _tool_copy_drum_pattern(args: dict) -> Any:
    from . import audio
    from .flip_pattern import extract_drum_pattern

    p = _project(args["project_id"])
    out = p.meta.get("out")
    if not out:
        raise ValueError("Project hasn't been warped yet")
    files = p.lane_files()
    source = "drums" if "drums" in files else "mix"
    y = p.lane_array("drums") if source == "drums" else p.arranged_mix()
    bar = args.get("bar")
    res = extract_drum_pattern(y, audio.SR, float(out["bpm"]), float(out["bar1"]),
                               bar=None if bar is None else int(bar))
    res["source"] = source

    if args.get("apply_to_flip"):
        flip = dict(p.meta.get("flip") or {})
        lanes = flip.get("drumLanes") or [
            {"name": "KICK", "src": "synth", "muted": False, "solo": False, "source": None, "steps": [False] * 16},
            {"name": "SNARE", "src": "synth", "muted": False, "solo": False, "source": None, "steps": [False] * 16},
            {"name": "HAT", "src": "synth", "muted": False, "solo": False, "source": None, "steps": [False] * 16},
            {"name": "PERC", "src": "synth", "muted": False, "solo": False, "source": None, "steps": [False] * 16},
        ]
        for i, row in enumerate(res["steps"]):
            if i < len(lanes):
                lanes[i]["steps"] = row
        flip["drumLanes"] = lanes
        flip["velocities"] = res["velocities"]
        flip["mode"] = "rhythm"
        p.meta["flip"] = flip
        p.save()
        res["applied_to_flip"] = True
    return res


def _tool_get_flip(args: dict) -> Any:
    p = _project(args["project_id"])
    return p.meta.get("flip") or {}


def _tool_update_flip(args: dict) -> Any:
    p = _project(args["project_id"])
    cur = dict(p.meta.get("flip") or {})
    patch = args.get("state") or {}
    if not isinstance(patch, dict):
        raise ValueError("state must be an object")
    cur.update(patch)
    p.meta["flip"] = cur
    p.save()
    return {"ok": True, "flip": cur}


def _tool_list_step_lanes(args: dict) -> Any:
    p = _project(args["project_id"])
    return p.step_lanes()


def _tool_place_drums(args: dict) -> Any:
    p = _project(args["project_id"])
    name = str(args.get("name") or "Drums")
    lane_id = args.get("lane_id")
    if lane_id:
        existing = [l for l in p.step_lanes() if l["id"] == lane_id]
        if not existing:
            raise ValueError(f"No step lane with id {lane_id}")
        lid = lane_id
    else:
        created = p.add_step_lane(name)
        lid = created["id"]
    patch: dict[str, Any] = {"name": name}
    for k in ("bars", "swing", "start", "end", "rows"):
        if k in args and args[k] is not None:
            patch[k] = args[k]
    updated = p.update_step_lane(lid, patch)
    return {"lane": updated}


def _tool_list_pads(args: dict) -> Any:
    p = _project(args["project_id"])
    return p.pads()


def _tool_assign_pad(args: dict) -> Any:
    p = _project(args["project_id"])
    idx = int(args["pad"]) - 1  # 1-indexed for humans
    if not 0 <= idx < 16:
        raise ValueError("pad must be between 1 and 16")
    sid = args.get("sample_id")
    pads = p.pads()
    if sid is None:
        pads[idx] = None
    else:
        matches = [s for s in p.samples() if s["id"] == sid]
        if not matches:
            raise ValueError(f"No sample with id {sid}")
        s = matches[0]
        pads[idx] = {"sid": s["id"], "name": s["name"], "params": dict(s.get("params") or {})}
    p.save()
    return {"pads": pads}


# ---------------------------------------------------------------- v2 macro tools

def _tool_add_source_track(args: dict) -> Any:
    import shutil
    from pathlib import Path
    from . import audio, settings as _settings
    from .analyze import track_beats, detect_key, fit_grid, suggest_bpm
    from .warp import warp_to_grid

    p = _project(args["pid"])
    src_file = Path(args["file_path"]).expanduser().resolve()
    if not src_file.exists():
        raise FileNotFoundError(f"Source file not found: {src_file}")

    role = str(args.get("role") or "donor")
    if role not in ("primary", "donor", "sample"):
        raise ValueError("role must be 'primary', 'donor', or 'sample'")

    beat_engine = str(args.get("beat_engine") or _settings.get("beat_engine") or "auto")
    if beat_engine not in ("auto", "phaseit", "beat_this", "librosa"):
        raise ValueError("beat_engine must be 'auto', 'phaseit', 'beat_this', or 'librosa'")

    p.ensure_v2(master_bpm=args.get("target_bpm"), master_key=args.get("target_key"))
    source_id = p.next_source_id()
    src_dir = p.path("sources", source_id)
    src_dir.mkdir(parents=True, exist_ok=True)

    raw_dest = src_dir / f"source{src_file.suffix.lower()}"
    shutil.copyfile(src_file, raw_dest)
    data = audio.load(raw_dest)
    wav_44k = src_dir / "source_44k.wav"
    audio.save(wav_44k, data)

    beats, downbeats, resolved_engine = track_beats(str(wav_44k), data, audio.SR, engine=beat_engine)
    period, _ = fit_grid(beats) if len(beats) >= 2 else (60.0 / float(p.meta["master"]["bpm"]), 0.0)
    orig_bpm = round(60.0 / period, 3) if period > 0 else float(p.meta["master"]["bpm"])
    try:
        keys = detect_key(data, audio.SR)
        orig_key = keys[0]["camelot"] if keys else None
    except Exception:
        orig_key = None

    target_bpm = float(args["target_bpm"]) if args.get("target_bpm") is not None else float(p.meta["master"]["bpm"])
    target_key = args.get("target_key") or p.meta["master"]["key"]
    bar1 = float(downbeats[0]) if len(downbeats) else (float(beats[0]) if len(beats) else 0.0)

    warp_res = warp_to_grid(data, beats, orig_bpm, target_bpm, bar1)
    warped_audio = warp_res.audio
    trim_samples = max(0, int(round(max(0.0, float(warp_res.bar1)) * audio.SR)))
    if 0 < trim_samples < len(warped_audio):
        warped_audio = warped_audio[trim_samples:]
    warped_path = src_dir / "warped.wav"
    audio.save(warped_path, warped_audio)

    src_obj = {
        "source_id": source_id,
        "role": role,
        "label": src_file.stem,
        "file_path": str(raw_dest.relative_to(p.dir)),
        "beat_engine": resolved_engine,
        "original_bpm": orig_bpm,
        "original_key": orig_key,
        "pitch_shift_semitones": 0,
        "warped_audio_path": str(warped_path.relative_to(p.dir)),
        "first_downbeat_sec": 0.0,
        "zero_aligned": True,
        "downbeats": [round(float(d), 4) for d in downbeats],
        "stems": {},
        "sections": [],
    }
    p.meta["sources"].append(src_obj)
    if target_bpm:
        p.meta["master"]["bpm"] = target_bpm
    if target_key:
        p.meta["master"]["key"] = target_key
    p.save()
    return {"source": src_obj, "master": p.meta["master"]}


def _tool_reanalyze_source_beats(args: dict) -> Any:
    from . import audio
    from .analyze import track_beats, fit_grid
    from .warp import warp_to_grid

    p = _project(args["pid"])
    src = p.get_source(args["source_id"])
    engine = str(args["engine"])
    if engine not in ("auto", "phaseit", "beat_this", "librosa"):
        raise ValueError("engine must be 'auto', 'phaseit', 'beat_this', or 'librosa'")

    src_dir = p.path("sources", src["source_id"])
    wav_44k = src_dir / "source_44k.wav"
    raw_path = wav_44k if wav_44k.exists() else p.path(src["file_path"])
    data = audio.load(raw_path)

    beats, downbeats, resolved_engine = track_beats(str(raw_path), data, audio.SR, engine=engine)
    period, _ = fit_grid(beats) if len(beats) >= 2 else (60.0 / float(p.meta["master"]["bpm"]), 0.0)
    orig_bpm = round(60.0 / period, 3) if period > 0 else float(src.get("original_bpm") or p.meta["master"]["bpm"])
    target_bpm = float(p.meta["master"]["bpm"])
    bar1 = float(downbeats[0]) if len(downbeats) else (float(beats[0]) if len(beats) else 0.0)

    warp_res = warp_to_grid(data, beats, orig_bpm, target_bpm, bar1)
    warped_path = src_dir / "warped.wav"
    audio.save(warped_path, warp_res.audio)

    src["beat_engine"] = resolved_engine
    src["original_bpm"] = orig_bpm
    src["downbeats"] = [round(float(d), 4) for d in downbeats]
    src["warped_audio_path"] = str(warped_path.relative_to(p.dir))
    p.save()
    return {"source": src}


def _tool_split_source_stems(args: dict) -> Any:
    p = _project(args["pid"])
    source_id = args["source_id"]
    quality = str(args.get("quality") or "fast")
    if quality not in ("fast", "clean", "demucs", "demucs_ft", "fission_cloud", "inst"):
        raise ValueError("quality must be 'fast', 'clean', 'demucs', 'demucs_ft', 'fission_cloud', or 'inst'")
    force = bool(args.get("force", False))

    stem_map, cached = p.split_source_stems(source_id, quality=quality, force=force)
    return {"source_id": source_id, "stems": stem_map, "cached": cached}


def _tool_detect_sections(args: dict) -> Any:
    from . import heavy, sections as sections_mod

    p = _project(args["pid"])
    src = p.get_source(args["source_id"])
    snap_bars = int(args.get("snap_bars", 4))
    wav_path = p.path(src["warped_audio_path"])
    bpm = float(p.meta["master"]["bpm"])
    beats_per_bar = int(p.meta["master"].get("time_signature", [4, 4])[0])

    with heavy.LOCK:
        secs = sections_mod.detect_sections(
            wav_path=wav_path,
            bpm=bpm,
            downbeats=src.get("downbeats"),
            beats_per_bar=beats_per_bar,
            snap_bars=snap_bars,
        )
    src["sections"] = secs
    p.save()
    return {"source_id": src["source_id"], "sections": secs}


def _tool_upsert_lane(args: dict) -> Any:
    p = _project(args["pid"])
    lane = p.upsert_lane(args["lane_id"], args["name"], args["ableton_bus"])
    return {"lane": lane}


def _tool_place_clips(args: dict) -> Any:
    p = _project(args["pid"])
    mode = str(args.get("mode") or "append")
    lane = p.place_clips(args["lane_id"], args["clips"], mode=mode)
    return {"lane": lane}


def _tool_set_automation(args: dict) -> Any:
    p = _project(args["pid"])
    lane = p.set_automation(args["lane_id"], args["param"], args["points"])
    return {"lane": lane}


def _tool_export_ableton_als(args: dict) -> Any:
    from . import ableton_export

    p = _project(args["pid"])
    template_als = args.get("template_als_path") or "templates/razormatic_template.als"
    out_als = ableton_export.export_als(
        project_json_path=p.meta_path,
        template_als_path=template_als,
        output_als_path=args["output_als_path"],
    )
    return {"output_als_path": str(out_als)}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_projects",
        "description": "List all Razormatic projects with their id, name, stage, and last updated timestamp.",
        "inputSchema": {"type": "object", "properties": {}},
        "handler": _tool_list_projects,
    },
    {
        "name": "get_project",
        "description": "Get detailed info about a Razormatic project (BPM, key, stems, sections, samples, Flip state, DJS pads).",
        "inputSchema": {
            "type": "object",
            "properties": {"project_id": {"type": "string", "description": "Project ID from list_projects"}},
            "required": ["project_id"],
        },
        "handler": _tool_get_project,
    },
    {
        "name": "get_harvest",
        "description": "Get the saved Harvest scan (drum hits, loops, riffs, vocals) for a project, or run a fresh scan.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "scan": {"type": "boolean", "description": "If true, run a fresh Harvest scan and save it."},
            },
            "required": ["project_id"],
        },
        "handler": _tool_get_harvest,
    },
    {
        "name": "list_samples",
        "description": "List all kept samples in a Razormatic project.",
        "inputSchema": {
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
        "handler": _tool_list_samples,
    },
    {
        "name": "keep_harvest_item",
        "description": "Save a Harvest item (by lane, t0, t1) as a kept project sample.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "lane": {"type": "string", "description": "Stem lane name (e.g. drums, bass, vocals, mix)"},
                "t0": {"type": "number", "description": "Start time in seconds"},
                "t1": {"type": "number", "description": "End time in seconds"},
                "name": {"type": "string", "description": "Display name for the kept sample"},
            },
            "required": ["project_id", "lane", "t0", "t1"],
        },
        "handler": _tool_keep_harvest_item,
    },
    {
        "name": "copy_drum_pattern",
        "description": "Extract a 1-bar 16-step drum pattern (kick, snare, hat, perc + velocities) from a project's drums stem (or mix). Optionally apply it directly to the Flip sequencer.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "bar": {"type": "integer", "description": "0-based bar index (omit to auto-pick an energetic bar)"},
                "apply_to_flip": {"type": "boolean", "description": "If true, save the extracted pattern directly into the Flip tab"},
            },
            "required": ["project_id"],
        },
        "handler": _tool_copy_drum_pattern,
    },
    {
        "name": "get_flip",
        "description": "Get the current Flip Sequencer state (mode, swing, melodyGrid, chordsGrid, drumLanes, velocities).",
        "inputSchema": {
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
        "handler": _tool_get_flip,
    },
    {
        "name": "update_flip",
        "description": "Patch the project's Flip Sequencer state (mode, swing, melodyGrid, chordsGrid, drumLanes, velocities).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "state": {"type": "object", "description": "Partial or full Flip state object to merge and save"},
            },
            "required": ["project_id", "state"],
        },
        "handler": _tool_update_flip,
    },
    {
        "name": "list_step_lanes",
        "description": "List all Arrange drum step lanes for a project.",
        "inputSchema": {
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
        "handler": _tool_list_step_lanes,
    },
    {
        "name": "place_drums",
        "description": "Create or update a drum step lane in Arrange with 16th-note sample rows, swing, and bar range.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "lane_id": {"type": "string", "description": "Existing lane id to update (omit to create a new lane)"},
                "name": {"type": "string"},
                "bars": {"type": "integer", "enum": [1, 2, 4]},
                "swing": {"type": "number", "description": "0.0 to 0.75"},
                "start": {"type": "integer", "description": "Start bar index (0 = bar 1)"},
                "end": {"type": "integer", "description": "End bar index (exclusive)"},
                "rows": {
                    "type": "array",
                    "description": "Rows of {sid, steps: [0..1 velocities], gain_db?, choke?, mute?}",
                    "items": {"type": "object"},
                },
            },
            "required": ["project_id"],
        },
        "handler": _tool_place_drums,
    },
    {
        "name": "list_pads",
        "description": "List all 16 DJS-1000 pad assignments for a project.",
        "inputSchema": {
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
        "handler": _tool_list_pads,
    },
    {
        "name": "assign_pad",
        "description": "Assign a kept sample to a DJS-1000 pad (1–16), or clear it by omitting sample_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string"},
                "pad": {"type": "integer", "minimum": 1, "maximum": 16},
                "sample_id": {"type": ["string", "null"]},
            },
            "required": ["project_id", "pad"],
        },
        "handler": _tool_assign_pad,
    },
    # ---------------------------------------------------------------- v2 macro tools
    {
        "name": "add_source_track",
        "description": "Import a source audio track into a v2 project, track beats/key, and warp to master BPM.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pid": {"type": "string", "description": "Project ID"},
                "file_path": {"type": "string", "description": "Path to audio file"},
                "role": {"type": "string", "enum": ["primary", "donor", "sample"], "default": "donor"},
                "beat_engine": {"type": "string", "enum": ["auto", "phaseit", "beat_this", "librosa"]},
                "target_bpm": {"type": "number"},
                "target_key": {"type": "string"},
            },
            "required": ["pid", "file_path"],
        },
        "handler": _tool_add_source_track,
    },
    {
        "name": "reanalyze_source_beats",
        "description": "Re-run beat tracking on a source with the specified engine and re-warp its audio.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pid": {"type": "string"},
                "source_id": {"type": "string"},
                "engine": {"type": "string", "enum": ["auto", "phaseit", "beat_this", "librosa"]},
            },
            "required": ["pid", "source_id", "engine"],
        },
        "handler": _tool_reanalyze_source_beats,
    },
    {
        "name": "split_source_stems",
        "description": "Split a warped source into stems saved locally to projects/{pid}/stems/{source_id}/. Reuses cached WAVs unless force=true; syncs primary source stems to legacy top-level fields.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pid": {"type": "string"},
                "source_id": {"type": "string"},
                "quality": {"type": "string", "enum": ["fast", "clean", "demucs", "demucs_ft", "fission_cloud", "inst"], "default": "fast"},
                "force": {"type": "boolean", "default": False, "description": "If true, re-run stem splitting even if local WAVs already exist."},
            },
            "required": ["pid", "source_id"],
        },
        "handler": _tool_split_source_stems,
    },
    {
        "name": "detect_sections",
        "description": "Detect bar-snapped song sections for a source using allin1 under heavy.LOCK.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pid": {"type": "string"},
                "source_id": {"type": "string"},
                "snap_bars": {"type": "integer", "default": 4},
            },
            "required": ["pid", "source_id"],
        },
        "handler": _tool_detect_sections,
    },
    {
        "name": "upsert_lane",
        "description": "Create or update a v2 arrangement lane mapped to an Ableton bus.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pid": {"type": "string"},
                "lane_id": {"type": "string"},
                "name": {"type": "string"},
                "ableton_bus": {"type": "string", "enum": ["DRUMS", "DRUMS_2", "BASS", "BASS_2", "VOCALS", "SYNTHS", "FX"]},
            },
            "required": ["pid", "lane_id", "name", "ableton_bus"],
        },
        "handler": _tool_upsert_lane,
    },
    {
        "name": "place_clips",
        "description": "Append or replace clip objects on a v2 arrangement lane.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pid": {"type": "string"},
                "lane_id": {"type": "string"},
                "clips": {"type": "array", "items": {"type": "object"}},
                "mode": {"type": "string", "enum": ["append", "replace"], "default": "append"},
            },
            "required": ["pid", "lane_id", "clips"],
        },
        "handler": _tool_place_clips,
    },
    {
        "name": "set_automation",
        "description": "Set automation envelope points (volume_db, hpf_freq_norm, lpf_freq_norm) on a v2 arrangement lane.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pid": {"type": "string"},
                "lane_id": {"type": "string"},
                "param": {"type": "string", "enum": ["volume_db", "hpf_freq_norm", "lpf_freq_norm"]},
                "points": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"bar": {"type": "number"}, "value": {"type": "number"}},
                        "required": ["bar", "value"],
                    },
                },
            },
            "required": ["pid", "lane_id", "param", "points"],
        },
        "handler": _tool_set_automation,
    },
    {
        "name": "export_ableton_als",
        "description": "Export a v2 project.json to an Ableton Live 12 Standard .als file using a template.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pid": {"type": "string"},
                "template_als_path": {"type": "string", "default": "templates/razormatic_template.als"},
                "output_als_path": {"type": "string"},
            },
            "required": ["pid", "output_als_path"],
        },
        "handler": _tool_export_ableton_als,
    },
]

_TOOL_MAP = {t["name"]: t["handler"] for t in TOOLS}


def handle_message(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process one JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
    method = msg.get("method", "")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        public_tools = [{k: v for k, v in t.items() if k != "handler"} for t in TOOLS]
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": public_tools}}
    if method == "tools/call":
        name = params.get("name", "")
        arguments = params.get("arguments") or {}
        fn = _TOOL_MAP.get(name)
        if fn is None:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        try:
            data = fn(arguments)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(data, indent=2, default=str)}],
                    "isError": False,
                },
            }
        except Exception as e:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {e}\n{traceback.format_exc(limit=3)}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio() -> None:
    """Run the MCP server over stdin/stdout (newline-delimited JSON-RPC 2.0)."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {e}"}}
        else:
            resp = handle_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    serve_stdio()
