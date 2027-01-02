from __future__ import annotations

import copy
import gzip
import json
import logging
import math
import os
import re
import wave
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

log = logging.getLogger("razormatic")


def _db_to_linear(db: float) -> float:
    return math.pow(10.0, db / 20.0)


def _find_next_id(root: ET.Element) -> int:
    """Return an unused Ableton XML Id integer."""
    max_id = 1000
    for elem in root.iter():
        val = elem.attrib.get("Id")
        if val and val.isdigit():
            max_id = max(max_id, int(val))
    return max_id + 1


def _find_track_by_name(root: ET.Element, name: str) -> ET.Element | None:
    for track in root.findall(".//Tracks/AudioTrack"):
        user_name = track.find("./Name/UserName")
        eff_name = track.find("./Name/EffectiveName")
        t_name = (
            (user_name.attrib.get("Value") if user_name is not None else "")
            or (eff_name.attrib.get("Value") if eff_name is not None else "")
        )
        if t_name.strip().upper() == name.strip().upper():
            return track
    return None


def _get_template_clip(root: ET.Element) -> ET.Element:
    tpl_track = _find_track_by_name(root, "_CLIP_TEMPLATE")
    if tpl_track is None:
        raise ValueError("Template .als is missing the '_CLIP_TEMPLATE' AudioTrack.")
    clip = tpl_track.find(".//MainSequencer/Sample/ArrangerAutomation/Events/AudioClip")
    if clip is None:
        raise ValueError("'_CLIP_TEMPLATE' track must contain at least one AudioClip on the Arrangement timeline.")
    return clip


def _set_master_bpm(root: ET.Element, bpm: float) -> None:
    main = root.find(".//MasterTrack")
    if main is None:
        # Live 12 renamed MasterTrack to MainTrack
        main = root.find(".//MainTrack")
    if main is None:
        return

    tempo_node = main.find("./DeviceChain/Mixer/Tempo")
    if tempo_node is None:
        return

    manual = tempo_node.find("./Manual")
    if manual is not None:
        manual.attrib["Value"] = f"{bpm:.4f}"

    # Live 12 also stores a baseline FloatEvent in MainTrack's AutomationEnvelopes
    # pointing to Tempo/AutomationTarget/@Id, which overrides Manual on load.
    auto_target = tempo_node.find("./AutomationTarget")
    if auto_target is not None:
        target_id = auto_target.attrib.get("Id")
        if target_id:
            for env in main.findall(".//AutomationEnvelope"):
                pointee = env.find("./EnvelopeTarget/PointeeId")
                if pointee is not None and pointee.attrib.get("Value") == target_id:
                    for ev in env.findall("./Automation/Events/FloatEvent"):
                        if ev.attrib.get("Time") == "-63072000":
                            ev.attrib["Value"] = f"{bpm:.4f}"


def _read_wav_metadata(wav_path: Path) -> tuple[int, int, int, int]:
    """Return (file_size_bytes, mtime_int, n_frames, sample_rate) for any WAV (PCM or float)."""
    st = os.stat(wav_path)
    file_size = int(st.st_size)
    mtime = int(st.st_mtime)
    n_frames = 0
    sample_rate = 44100
    try:
        import soundfile as sf

        info = sf.info(str(wav_path))
        n_frames = int(info.frames)
        sample_rate = int(info.samplerate)
    except Exception:
        try:
            with wave.open(str(wav_path), "rb") as wf:
                n_frames = int(wf.getnframes())
                sample_rate = int(wf.getframerate())
        except Exception:
            pass
    return file_size, mtime, n_frames, sample_rate


def _configure_clip(
    template_clip: ET.Element,
    clip_id: int,
    wav_path: Path,
    clip_name: str,
    dest_start_beats: float,
    dest_length_beats: float,
    src_start_beats: float,
    src_length_beats: float,
    loop: bool,
    gain_db: float,
    master_bpm: float,
) -> ET.Element:
    clip = copy.deepcopy(template_clip)
    clip.attrib["Id"] = str(clip_id)
    clip.attrib["Time"] = f"{dest_start_beats:.6f}"

    def set_val(path: str, value: str) -> None:
        node = clip.find(path)
        if node is not None:
            node.attrib["Value"] = value

    set_val("./Name", clip_name)
    set_val("./CurrentStart", f"{dest_start_beats:.6f}")
    set_val("./CurrentEnd", f"{dest_start_beats + dest_length_beats:.6f}")

    # Loop & region bounds (in beats, matched to IsWarped=true + WarpMarkers below)
    set_val("./Loop/LoopStart", f"{src_start_beats:.6f}")
    set_val("./Loop/LoopEnd", f"{src_start_beats + src_length_beats:.6f}")
    set_val("./Loop/StartRelative", "0")
    set_val("./Loop/LoopOn", "true" if loop else "false")
    set_val("./Loop/OutMarker", f"{src_start_beats + src_length_beats:.6f}")
    set_val("./Loop/HiddenLoopStart", f"{src_start_beats:.6f}")
    set_val("./Loop/HiddenLoopEnd", f"{src_start_beats + src_length_beats:.6f}")

    # Keep IsWarped=true with exact 1:1 WarpMarkers for master_bpm so Live interprets
    # LoopStart/LoopEnd/OutMarker in beats instead of seconds.
    set_val("./IsWarped", "true")
    warp_markers = clip.find("./WarpMarkers")
    if warp_markers is not None:
        warp_markers.clear()
        sec_per_beat = 60.0 / master_bpm
        ET.SubElement(warp_markers, "WarpMarker", {"Id": "0", "SecTime": "0", "BeatTime": "0"})
        ET.SubElement(
            warp_markers,
            "WarpMarker",
            {"Id": "1", "SecTime": f"{sec_per_beat:.8f}", "BeatTime": "1"},
        )

    # Clip gain (Live uses linear gain on SampleVolume)
    set_val("./SampleVolume", f"{_db_to_linear(gain_db):.6f}")

    # Point FileRef & SampleRef metadata to the actual pre-warped WAV
    resolved_wav = wav_path.resolve()
    abs_path = str(resolved_wav)
    file_size, mtime, n_frames, sample_rate = _read_wav_metadata(resolved_wav)

    sample_ref = clip.find("./SampleRef")
    if sample_ref is not None:
        file_ref = sample_ref.find("./FileRef")
        if file_ref is not None:
            path_node = file_ref.find("./Path")
            if path_node is not None:
                path_node.attrib["Value"] = abs_path
            rel_node = file_ref.find("./RelativePath")
            if rel_node is not None:
                rel_node.attrib["Value"] = ""
            rel_type = file_ref.find("./RelativePathType")
            if rel_type is not None:
                rel_type.attrib["Value"] = "0"
            orig_size = file_ref.find("./OriginalFileSize")
            if orig_size is not None:
                orig_size.attrib["Value"] = str(file_size)
            orig_crc = file_ref.find("./OriginalCrc")
            if orig_crc is not None:
                orig_crc.attrib["Value"] = "0"

        last_mod = sample_ref.find("./LastModDate")
        if last_mod is not None:
            last_mod.attrib["Value"] = str(mtime)
        if n_frames > 0:
            def_dur = sample_ref.find("./DefaultDuration")
            if def_dur is not None:
                def_dur.attrib["Value"] = str(n_frames)
        def_sr = sample_ref.find("./DefaultSampleRate")
        if def_sr is not None:
            def_sr.attrib["Value"] = str(sample_rate)

    return clip


def _norm_to_freq_hz(norm: float) -> float:
    """Map normalized 0.0-1.0 value to Auto Filter frequency (20-19999 Hz) on a log scale."""
    clamped = max(0.0, min(1.0, float(norm)))
    return max(20.0, min(19999.0, 20.0 * (1000.0 ** clamped)))


def _find_autofilter_cutoff_target_id(track: ET.Element) -> str | None:
    """Return the AutomationTarget Id for AutoFilter/AutoFilter2 cutoff, or None if missing."""
    devices_parent = track.find("./DeviceChain/DeviceChain/Devices")
    if devices_parent is None:
        devices_parent = track.find("./DeviceChain/Devices")
    if devices_parent is None:
        return None
    for dev in devices_parent:
        if dev.tag in ("AutoFilter", "AutoFilter2"):
            for param_tag in ("Cutoff", "Filter_Frequency", "Frequency"):
                param = dev.find(f"./{param_tag}")
                if param is not None:
                    at = param.find("./AutomationTarget")
                    if at is not None and at.attrib.get("Id"):
                        return at.attrib["Id"]
    return None


def _inject_automation(
    track: ET.Element,
    bus_name: str,
    automations: list[dict[str, Any]],
    beats_per_bar: float,
    next_id: int,
) -> int:
    """Inject AutomationEnvelope nodes for volume_db / hpf_freq_norm / lpf_freq_norm."""
    if not automations:
        return next_id

    auto_envelopes = track.find("./AutomationEnvelopes")
    if auto_envelopes is None:
        auto_envelopes = ET.SubElement(track, "AutomationEnvelopes")
    envelopes = auto_envelopes.find("./Envelopes")
    if envelopes is None:
        envelopes = ET.SubElement(auto_envelopes, "Envelopes")

    for auto in automations:
        param = auto.get("param", "")
        points = auto.get("points") or []
        if not points:
            continue

        if param == "volume_db":
            at = track.find("./DeviceChain/Mixer/Volume/AutomationTarget")
            target_id = at.attrib.get("Id") if at is not None else None
            if not target_id:
                log.warning("Track '%s' has no Mixer/Volume/AutomationTarget; skipping volume_db automation.", bus_name)
                continue
            convert = lambda v: max(0.0, min(1.995262, _db_to_linear(float(v))))
        elif param in ("hpf_freq_norm", "lpf_freq_norm"):
            target_id = _find_autofilter_cutoff_target_id(track)
            if not target_id:
                log.warning("Track '%s' has no AutoFilter device; skipping %s automation.", bus_name, param)
                continue
            convert = _norm_to_freq_hz
        else:
            log.warning("Unknown automation param '%s' on track '%s'; skipping.", param, bus_name)
            continue

        # Remove any existing envelope targeting the same PointeeId to avoid duplicates
        for existing in list(envelopes.findall("./AutomationEnvelope")):
            pt = existing.find("./EnvelopeTarget/PointeeId")
            if pt is not None and pt.attrib.get("Value") == target_id:
                envelopes.remove(existing)

        env = ET.SubElement(envelopes, "AutomationEnvelope", {"Id": str(next_id)})
        next_id += 1
        env_target = ET.SubElement(env, "EnvelopeTarget")
        ET.SubElement(env_target, "PointeeId", {"Value": str(target_id)})
        automation_el = ET.SubElement(env, "Automation")
        events_el = ET.SubElement(automation_el, "Events")

        sorted_pts = sorted(points, key=lambda p: float(p["bar"]))
        baseline_val = convert(sorted_pts[0]["value"])
        # Live 12 requires a baseline FloatEvent at Time="-63072000" before timed points.
        ET.SubElement(
            events_el,
            "FloatEvent",
            {"Id": "0", "Time": "-63072000", "Value": f"{baseline_val:.6f}"},
        )
        for pt_idx, pt in enumerate(sorted_pts, start=1):
            beats = (float(pt["bar"]) - 1.0) * beats_per_bar
            val = convert(pt["value"])
            ET.SubElement(
                events_el,
                "FloatEvent",
                {
                    "Id": str(pt_idx),
                    "Time": f"{beats:.6f}",
                    "Value": f"{val:.6f}",
                },
            )

        view_state = ET.SubElement(automation_el, "AutomationTransformViewState")
        ET.SubElement(view_state, "IsTransformPending", {"Value": "false"})
        ET.SubElement(view_state, "TimeAndValueTransforms")

    return next_id


def _short_track_title(label: str | None, fallback: str) -> str:
    """Turn a raw filename/label into a short, clean Ableton clip title (~24 chars)."""
    raw = str(label or "").strip()
    if not raw:
        return fallback
    # Strip audio file extension
    raw = re.sub(r"\.(wav|mp3|flac|m4a|aiff?|ogg)$", "", raw, flags=re.IGNORECASE)
    # Strip leading track numbers (e.g. "03 ", "1. ", "01 - ", "2-08_")
    raw = re.sub(r"^\s*\d{1,2}(?:[-_]\d{1,2})?[\s._-]+", "", raw)
    # Strip trailing Camelot key / BPM tags (e.g. " - 9A - 107", " - 126 BPM")
    raw = re.sub(r"(?:\s*[-–—]\s*(?:[1-9]|1[0-2])[AB])?(?:\s*[-–—]\s*\d{2,3}(?:\.\d+)?(?:\s*BPM)?)+\s*$", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*[-–—]\s*(?:[1-9]|1[0-2])[AB]\s*$", "", raw, flags=re.IGNORECASE)
    # Clean underscores and collapse whitespace
    raw = re.sub(r"[_]+", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip(" -–—")
    if not raw:
        return fallback
    if len(raw) > 24:
        cut = raw[:24].rsplit(" ", 1)[0].strip()
        raw = cut if len(cut) >= 8 else raw[:24].strip()
    return raw


def _format_clip_name(src: dict[str, Any], stem: str, clip_obj: dict[str, Any]) -> str:
    """Format clip name as '{ShortTrackTitle} · {StemTitle} ({label})'."""
    src_id = str(src.get("source_id") or "")
    label = src.get("label")
    if not label:
        return f"{src_id}_{stem}"
    short_title = _short_track_title(label, src_id)
    stem_title = stem.replace("_", " ").capitalize()
    base = f"{short_title} · {stem_title}"
    clip_label = str(clip_obj.get("label") or "").strip()
    if clip_label:
        return f"{base} ({clip_label})"
    return base


def export_als(
    project_json_path: str | Path,
    template_als_path: str | Path,
    output_als_path: str | Path,
) -> Path:
    project_path = Path(project_json_path).resolve()
    project_dir = project_path.parent
    project: dict[str, Any] = json.loads(project_path.read_text(encoding="utf-8"))

    master = project["master"]
    bpm = float(master["bpm"])
    beats_per_bar = float(master.get("time_signature", [4, 4])[0])

    sources_by_id = {s["source_id"]: s for s in project.get("sources", [])}

    with gzip.open(template_als_path, "rb") as f:
        tree = ET.parse(f)
    root = tree.getroot()

    _set_master_bpm(root, bpm)
    template_clip = _get_template_clip(root)
    next_id = _find_next_id(root)

    for lane in project.get("arrangement", {}).get("lanes", []):
        bus_name = str(lane.get("ableton_bus", "SYNTHS")).strip().upper()
        track = _find_track_by_name(root, bus_name)
        if track is None:
            if bus_name in ("DRUMS_2", "BASS_2"):
                log.warning(
                    "Template .als is missing secondary layering track '%s'; skipping lane '%s'. "
                    "Add a '%s' AudioTrack to templates/razormatic_template.als to enable layering.",
                    bus_name,
                    lane.get("lane_id") or lane.get("name") or bus_name,
                    bus_name,
                )
                continue
            raise ValueError(f"Track '{bus_name}' not found in template .als")

        events = track.find(".//MainSequencer/Sample/ArrangerAutomation/Events")
        if events is None:
            raise ValueError(f"Track '{bus_name}' has no ArrangerAutomation/Events node.")

        for c in sorted(lane.get("clips", []), key=lambda x: float(x["dest_start_bar"])):
            src = sources_by_id[c["source_id"]]
            stem_rel = src["stems"][c["stem"]]
            wav_path = (project_dir / stem_rel).resolve()

            # Compute leading pre-downbeat offset in beats if the source isn't zero-aligned
            if src.get("zero_aligned"):
                offset_beats = 0.0
            else:
                fd_sec = src.get("first_downbeat_sec")
                if fd_sec is None:
                    dbs = src.get("downbeats") or []
                    fd_sec = float(dbs[0]) if dbs else 0.0
                offset_beats = max(0.0, float(fd_sec)) * (bpm / 60.0)

            dest_start_beats = (float(c["dest_start_bar"]) - 1.0) * beats_per_bar
            dest_len_beats = float(c["dest_length_bars"]) * beats_per_bar
            src_start_beats = (float(c["src_start_bar"]) - 1.0) * beats_per_bar + offset_beats
            src_len_beats = float(c["src_length_bars"]) * beats_per_bar

            clip_elem = _configure_clip(
                template_clip=template_clip,
                clip_id=next_id,
                wav_path=wav_path,
                clip_name=_format_clip_name(src, c["stem"], c),
                dest_start_beats=dest_start_beats,
                dest_length_beats=dest_len_beats,
                src_start_beats=src_start_beats,
                src_length_beats=src_len_beats,
                loop=bool(c.get("loop", False)),
                gain_db=float(c.get("gain_db", 0.0)),
                master_bpm=bpm,
            )
            events.append(clip_elem)
            next_id += 1

        next_id = _inject_automation(
            track=track,
            bus_name=bus_name,
            automations=lane.get("automation") or [],
            beats_per_bar=beats_per_bar,
            next_id=next_id,
        )

    # Remove the _CLIP_TEMPLATE track from the exported set
    tracks_parent = root.find(".//Tracks")
    tpl_track = _find_track_by_name(root, "_CLIP_TEMPLATE")
    if tracks_parent is not None and tpl_track is not None:
        tracks_parent.remove(tpl_track)

    # Keep NextPointeeId strictly above every assigned Id in the XML
    next_pointee = root.find(".//NextPointeeId")
    if next_pointee is not None:
        next_pointee.attrib["Value"] = str(max(next_id, _find_next_id(root)))

    out_path = Path(output_als_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out_path, "wb") as f:
        tree.write(f, encoding="utf-8", xml_declaration=True)

    return out_path
