"""Unit tests for Ableton Live 12 .als export (clips + automation envelopes)."""
from __future__ import annotations

import gzip
import json
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import soundfile as sf

from razormatic.ableton_export import export_als


def _write_synthetic_template(path: Path) -> Path:
    xml = """<?xml version="1.0" encoding="UTF-8"?>
<Ableton MajorVersion="5" MinorVersion="12.0_12402" Creator="Ableton Live 12">
  <LiveSet>
    <MainTrack>
      <DeviceChain>
        <Mixer>
          <Tempo>
            <Manual Value="120" />
            <AutomationTarget Id="8" />
          </Tempo>
        </Mixer>
      </DeviceChain>
      <AutomationEnvelopes>
        <Envelopes>
          <AutomationEnvelope Id="1">
            <EnvelopeTarget><PointeeId Value="8" /></EnvelopeTarget>
            <Automation>
              <Events><FloatEvent Id="0" Time="-63072000" Value="120" /></Events>
            </Automation>
          </AutomationEnvelope>
        </Envelopes>
      </AutomationEnvelopes>
    </MainTrack>
    <Tracks>
      <AudioTrack Id="10">
        <Name><UserName Value="DRUMS" /><EffectiveName Value="DRUMS" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <Mixer><Volume><Manual Value="1" /><AutomationTarget Id="101" /></Volume></Mixer>
          <DeviceChain><Devices /></DeviceChain>
          <MainSequencer><Sample><ArrangerAutomation><Events /></ArrangerAutomation></Sample></MainSequencer>
        </DeviceChain>
      </AudioTrack>
      <AudioTrack Id="20">
        <Name><UserName Value="SYNTHS" /><EffectiveName Value="SYNTHS" /></Name>
        <AutomationEnvelopes><Envelopes /></AutomationEnvelopes>
        <DeviceChain>
          <Mixer><Volume><Manual Value="1" /><AutomationTarget Id="201" /></Volume></Mixer>
          <DeviceChain>
            <Devices>
              <AutoFilter2 Id="0">
                <Filter_Frequency><Manual Value="1000" /><AutomationTarget Id="202" /></Filter_Frequency>
              </AutoFilter2>
            </Devices>
          </DeviceChain>
          <MainSequencer><Sample><ArrangerAutomation><Events /></ArrangerAutomation></Sample></MainSequencer>
        </DeviceChain>
      </AudioTrack>
      <AudioTrack Id="99">
        <Name><UserName Value="_CLIP_TEMPLATE" /><EffectiveName Value="_CLIP_TEMPLATE" /></Name>
        <DeviceChain>
          <MainSequencer>
            <Sample>
              <ArrangerAutomation>
                <Events>
                  <AudioClip Id="500" Time="0">
                    <Name Value="template" />
                    <CurrentStart Value="0" />
                    <CurrentEnd Value="1" />
                    <Loop>
                      <LoopStart Value="0" />
                      <LoopEnd Value="1" />
                      <StartRelative Value="0" />
                      <LoopOn Value="false" />
                      <OutMarker Value="1" />
                      <HiddenLoopStart Value="0" />
                      <HiddenLoopEnd Value="1" />
                    </Loop>
                    <IsWarped Value="true" />
                    <WarpMarkers>
                      <WarpMarker Id="0" SecTime="0" BeatTime="0" />
                      <WarpMarker Id="1" SecTime="0.5" BeatTime="1" />
                    </WarpMarkers>
                    <SampleVolume Value="1" />
                    <SampleRef>
                      <FileRef>
                        <RelativePathType Value="0" />
                        <RelativePath Value="" />
                        <Path Value="/old/template.wav" />
                        <OriginalFileSize Value="123" />
                        <OriginalCrc Value="456" />
                      </FileRef>
                      <LastModDate Value="0" />
                      <DefaultDuration Value="22050" />
                      <DefaultSampleRate Value="44100" />
                    </SampleRef>
                  </AudioClip>
                </Events>
              </ArrangerAutomation>
            </Sample>
          </MainSequencer>
        </DeviceChain>
      </AudioTrack>
    </Tracks>
  </LiveSet>
</Ableton>
"""
    with gzip.open(path, "wb") as f:
        f.write(xml.encode("utf-8"))
    return path


def test_export_als_clones_clips_injects_automation_and_removes_template(tmp_path):
    sr = 44100
    drums_wav = tmp_path / "drums.wav"
    synths_wav = tmp_path / "synths.wav"
    sf.write(drums_wav, np.zeros((sr * 4, 2), dtype=np.float32), sr)
    sf.write(synths_wav, np.zeros((sr * 4, 2), dtype=np.float32), sr)

    tpl = _write_synthetic_template(tmp_path / "template.als")
    proj_json = tmp_path / "project.json"
    proj_json.write_text(json.dumps({
        "schema_version": 2,
        "master": {"bpm": 128.0, "key": "8A", "time_signature": [4, 4], "total_bars": 64},
        "sources": [
            {
                "source_id": "src_a",
                "label": "03 Kanye West - FATHER - 9A - 107.wav",
                "stems": {"drums": str(drums_wav), "other": str(synths_wav)},
            }
        ],
        "arrangement": {
            "lanes": [
                {
                    "lane_id": "lane_drums",
                    "name": "Drums",
                    "ableton_bus": "DRUMS",
                    "clips": [
                        {
                            "clip_id": "c1",
                            "source_id": "src_a",
                            "stem": "drums",
                            "src_start_bar": 1,
                            "src_length_bars": 8,
                            "dest_start_bar": 5,
                            "dest_length_bars": 8,
                            "loop": True,
                            "gain_db": -6.0,
                            "label": "Chorus",
                        }
                    ],
                    "automation": [
                        {
                            "param": "volume_db",
                            "points": [{"bar": 1, "value": -6.0}, {"bar": 5, "value": 0.0}],
                        },
                        {
                            # DRUMS has no AutoFilter2; should skip gracefully
                            "param": "lpf_freq_norm",
                            "points": [{"bar": 1, "value": 0.5}],
                        },
                    ],
                },
                {
                    "lane_id": "lane_synths",
                    "name": "Synths",
                    "ableton_bus": "SYNTHS",
                    "clips": [
                        {
                            "clip_id": "c2",
                            "source_id": "src_a",
                            "stem": "other",
                            "src_start_bar": 1,
                            "src_length_bars": 4,
                            "dest_start_bar": 1,
                            "dest_length_bars": 4,
                            "loop": False,
                            "gain_db": 0.0,
                        }
                    ],
                    "automation": [
                        {
                            "param": "lpf_freq_norm",
                            "points": [{"bar": 1, "value": 0.0}, {"bar": 5, "value": 1.0}],
                        }
                    ],
                },
            ]
        },
    }))

    out_als = tmp_path / "out.als"
    export_als(proj_json, tpl, out_als)

    with gzip.open(out_als, "rb") as f:
        root = ET.parse(f).getroot()

    # Master tempo & baseline automation updated
    assert root.find(".//MainTrack/DeviceChain/Mixer/Tempo/Manual").attrib["Value"] == "128.0000"
    assert root.find(".//MainTrack/AutomationEnvelopes/Envelopes/AutomationEnvelope/Automation/Events/FloatEvent").attrib["Value"] == "128.0000"

    # _CLIP_TEMPLATE removed
    names = [
        tr.find("./Name/UserName").attrib["Value"]
        for tr in root.findall(".//Tracks/AudioTrack")
    ]
    assert "_CLIP_TEMPLATE" not in names
    assert names == ["DRUMS", "SYNTHS"]

    drums_tr = root.findall(".//Tracks/AudioTrack")[0]
    synths_tr = root.findall(".//Tracks/AudioTrack")[1]

    d_clip = drums_tr.find(".//MainSequencer/Sample/ArrangerAutomation/Events/AudioClip")
    assert d_clip.find("./Name").attrib["Value"] == "Kanye West - FATHER · Drums (Chorus)"
    assert d_clip.attrib["Time"] == "16.000000"
    assert d_clip.find("./CurrentEnd").attrib["Value"] == "48.000000"
    assert d_clip.find("./Loop/LoopOn").attrib["Value"] == "true"
    assert math.isclose(float(d_clip.find("./SampleVolume").attrib["Value"]), 10 ** (-6.0 / 20.0), rel_tol=1e-4)
    assert d_clip.find("./SampleRef/FileRef/Path").attrib["Value"] == str(drums_wav.resolve())
    assert d_clip.find("./SampleRef/FileRef/OriginalCrc").attrib["Value"] == "0"
    assert d_clip.find("./SampleRef/DefaultDuration").attrib["Value"] == str(sr * 4)

    # DRUMS volume_db automation present, lpf skipped gracefully
    d_envs = drums_tr.findall("./AutomationEnvelopes/Envelopes/AutomationEnvelope")
    assert len(d_envs) == 1
    assert d_envs[0].find("./EnvelopeTarget/PointeeId").attrib["Value"] == "101"
    d_pts = d_envs[0].findall("./Automation/Events/FloatEvent")
    assert len(d_pts) == 3  # baseline (-63072000) + 2 timed points
    assert d_pts[0].attrib["Time"] == "-63072000"
    assert d_pts[1].attrib["Time"] == "0.000000"
    assert d_pts[2].attrib["Time"] == "16.000000"

    # SYNTHS AutoFilter2 Filter_Frequency automation mapped 20..19999 Hz
    s_envs = synths_tr.findall("./AutomationEnvelopes/Envelopes/AutomationEnvelope")
    assert len(s_envs) == 1
    assert s_envs[0].find("./EnvelopeTarget/PointeeId").attrib["Value"] == "202"
    s_pts = s_envs[0].findall("./Automation/Events/FloatEvent")
    assert s_pts[0].attrib["Time"] == "-63072000"
    assert math.isclose(float(s_pts[1].attrib["Value"]), 20.0, rel_tol=1e-4)
    assert math.isclose(float(s_pts[2].attrib["Value"]), 19999.0, rel_tol=1e-4)


def test_export_als_skips_missing_secondary_buses_gracefully(tmp_path, caplog):
    import logging

    sr = 44100
    drums_wav = tmp_path / "drums.wav"
    sf.write(drums_wav, np.zeros((sr * 2, 2), dtype=np.float32), sr)

    # Template lacks DRUMS_2 and BASS_2
    tpl = _write_synthetic_template(tmp_path / "template_old.als")
    proj_json = tmp_path / "project_layer.json"
    proj_json.write_text(json.dumps({
        "schema_version": 2,
        "master": {"bpm": 124.0, "key": "8A", "time_signature": [4, 4], "total_bars": 32},
        "sources": [{"source_id": "src_a", "label": "Track A", "stems": {"drums": str(drums_wav)}}],
        "arrangement": {
            "lanes": [
                {
                    "lane_id": "layer_d2",
                    "name": "Layer Drums",
                    "ableton_bus": "DRUMS_2",
                    "clips": [{
                        "clip_id": "c1",
                        "source_id": "src_a",
                        "stem": "drums",
                        "src_start_bar": 1,
                        "src_length_bars": 4,
                        "dest_start_bar": 1,
                        "dest_length_bars": 4,
                    }],
                    "automation": [],
                },
                {
                    "lane_id": "layer_b2",
                    "name": "Layer Bass",
                    "ableton_bus": "BASS_2",
                    "clips": [],
                    "automation": [],
                },
            ]
        },
    }))

    out_als = tmp_path / "out_layer.als"
    with caplog.at_level(logging.WARNING, logger="razormatic"):
        export_als(proj_json, tpl, out_als)

    assert out_als.exists()
    assert "DRUMS_2" in caplog.text
    assert "BASS_2" in caplog.text


def test_export_als_aligns_leading_downbeat_silence(tmp_path):
    sr = 44100
    drums_wav = tmp_path / "drums.wav"
    sf.write(drums_wav, np.zeros((sr * 10, 2), dtype=np.float32), sr)

    tpl = _write_synthetic_template(tmp_path / "template_align.als")
    proj_json = tmp_path / "project_align.json"
    proj_json.write_text(json.dumps({
        "schema_version": 2,
        "master": {"bpm": 120.0, "key": "8A", "time_signature": [4, 4], "total_bars": 32},
        "sources": [{
            "source_id": "src_a",
            "label": "Track A",
            "first_downbeat_sec": 0.35,  # at 120 BPM (2 beats/sec) => +0.70 beats
            "zero_aligned": False,
            "stems": {"drums": str(drums_wav)},
        }],
        "arrangement": {
            "lanes": [{
                "lane_id": "lane_d",
                "name": "Drums",
                "ableton_bus": "DRUMS",
                "clips": [{
                    "clip_id": "c1",
                    "source_id": "src_a",
                    "stem": "drums",
                    "src_start_bar": 1,
                    "src_length_bars": 4,
                    "dest_start_bar": 1,
                    "dest_length_bars": 4,
                    "loop": True,
                }],
                "automation": [],
            }]
        },
    }))

    out_als = tmp_path / "out_align.als"
    export_als(proj_json, tpl, out_als)

    with gzip.open(out_als, "rb") as f:
        root = ET.parse(f).getroot()

    drums_tr = root.findall(".//Tracks/AudioTrack")[0]
    clip = drums_tr.find(".//MainSequencer/Sample/ArrangerAutomation/Events/AudioClip")
    assert clip.find("./IsWarped").attrib["Value"] == "true"
    assert clip.find("./Loop/LoopStart").attrib["Value"] == "0.700000"
    assert clip.find("./Loop/LoopEnd").attrib["Value"] == "16.700000"
    assert clip.find("./Loop/OutMarker").attrib["Value"] == "16.700000"
    wms = clip.findall("./WarpMarkers/WarpMarker")
    assert len(wms) == 2
    assert wms[0].attrib["SecTime"] == "0" and wms[0].attrib["BeatTime"] == "0"
    assert math.isclose(float(wms[1].attrib["SecTime"]), 0.5, rel_tol=1e-6)
    assert wms[1].attrib["BeatTime"] == "1"
