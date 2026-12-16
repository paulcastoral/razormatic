"""DJS-1000 project writing: format round trip, pad settings, and a full write to a fake stick."""
from __future__ import annotations

import numpy as np
import soundfile as sf

from razormatic import djs
from razormatic.djs import format as fmt


def test_template_round_trips_byte_for_byte():
    data = fmt.TEMPLATE.read_bytes()
    tree = fmt.parse(data)
    assert fmt.serialize(tree, compress=False) == fmt.raw_tree(data)
    assert tree.name == "ProjectData"
    scene = tree.child("SceneData0")
    assert [c.name for c in scene.children[:16]] == [f"TrackData{i}" for i in range(16)]


def test_numbers_of_every_size_round_trip():
    for v in (0, 1, 255, 256, 65535, 1 << 20, 1 << 40):
        enc = fmt._enc_num(v)
        assert fmt._num(enc, 0) == (v, len(enc))


def test_sidecar():
    d = fmt.parse(fmt.sample_dat(4.0, 352800))
    assert d.name == "SampleAdjunctData"
    assert d.fields == {"bar": 4.0, "bpm": 0.0, "sampleNum": 352800}


def test_clean_bars():
    assert djs.clean_bars(8.0, 120) == 4.0           # 4 bars at 120
    assert djs.clean_bars(8.05, 120) == 4.0          # within 1.5 %
    assert djs.clean_bars(9.0, 120) is None          # 4.5 bars
    assert djs.clean_bars(0.5, 120) == 0.25


def test_stick_pad_follows_the_layout_settings():
    from razormatic import pads as pads_mod
    kick = djs.stick_pad(1, pads_mod.settings(0, "kick"), 0.3, 120)
    assert kick == {"pad": 1, "mode": "One-Shot", "stretch": "Off", "bars": None}
    bass = djs.stick_pad(9, pads_mod.settings(8, "bass"), 1.0, 120)
    assert bass["mode"] == "Gate" and bass["stretch"] == "Off"
    loop = djs.stick_pad(14, pads_mod.settings(13, "loop"), 8.0, 120)
    assert loop == {"pad": 14, "mode": "Loop", "stretch": "MT", "bars": 4.0}
    odd = djs.stick_pad(15, pads_mod.settings(14, "vocal"), 9.0, 120)   # not a clean length: BPM sidecar
    assert odd["mode"] == "Loop" and odd["bars"] is None


def test_project_name_is_fat32_safe():
    assert djs.project_name('Disco: "Edit" / v2?') == "Disco Edit v2"
    assert len(djs.project_name("x" * 80)) == 32
    assert djs.project_name("///") == "Razormatic"


def test_write_to_a_fake_stick(tmp_path):
    root = tmp_path / "STICK" / djs.SAMPLER_DIR
    src = tmp_path / "src"
    src.mkdir()
    pads = []
    for n, (secs, mode, stretch, bars) in {1: (0.25, "One-Shot", "Off", None), 9: (1.0, "Gate", "Off", None),
                                           14: (8.0, "Loop", "MT", 4.0)}.items():
        x = (np.random.default_rng(n).standard_normal((int(secs * 44100), 2)) * 0.1).astype(np.float32)
        f = src / f"{n:02d} pad.wav"
        sf.write(f, x, 44100, subtype="PCM_16")
        pads.append({"pad": n, "src": str(f), "fname": f.name, "samples": len(x), "mode": mode,
                     "stretch": stretch, "bars": bars, "bpm": 120.0})

    r = djs.write_usb(root, "Test Edit", pads, 120.0, app=djs.APP_FOLDER)
    folder = root / "Samples" / "Razormatic" / "Test Edit"
    assert (folder / "01 pad.wav").exists() and (folder / "14 pad.wav.dat").exists()
    assert fmt.parse((folder / "14 pad.wav.dat").read_bytes()).fields["bar"] == 4.0
    assert fmt.parse((folder / "01 pad.wav.dat").read_bytes()).fields["bpm"] == 120.0

    proj = fmt.parse((root / "Projects" / "Test Edit.prj").read_bytes())
    assert r["pads"] == 3
    assert proj["projectBpm"] == 120.0
    assert proj["projectFilePath"].endswith(f"{djs.SAMPLER_DIR}/Projects/Test Edit.prj")
    scene = proj.child("SceneData0")
    assert scene["name"] == "Test Edit"
    kick, bass, loop = (scene.child(f"TrackData{i}") for i in (0, 8, 13))
    assert kick["triggerMode"] == "OneShot" and kick.child("PlaybackData")["bLoop"] is False
    assert bass["triggerMode"] == "Gate" and bass.child("PlaybackData")["stretchMode"] == "Off"
    lp = loop.child("PlaybackData")
    assert lp["bLoop"] is True and lp["stretchMode"] == "MT"
    assert lp["lengthSample"] == 8 * 44100
    assert lp["audioSourceUrl"] == "$Ext0/%Smp/Razormatic/Test Edit/14 pad.wav"
    assert scene.child("TrackData1").child("PlaybackData")["audioSourceUrl"] == ""   # untouched pads stay empty

    # writing again keeps the old project as a backup
    djs.write_usb(root, "Test Edit", pads, 120.0, app=djs.APP_FOLDER)
    assert (root / "Projects" / "Test Edit.prj.bak").exists()
