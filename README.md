# Razormatic

A rework machine for songs. Drop in a track and Razormatic reads its tempo, bar 1
and key. It warps the track onto a straight, fixed grid and splits it into stems,
ready for edits, new drums and samples. Everything runs locally on the Mac.

## Setup (M2 Mac)

```sh
brew install rubberband ffmpeg   # Rubber Band = pitch-locked warping
git clone https://github.com/paulcastoral/razormatic
cd razormatic
uv run razormatic                # opens in its own window (--browser for a tab)
```

The first run takes a few minutes. uv installs Python 3.12, PyTorch, Beat This!,
[Stem Fission](https://github.com/facebookresearch/stem-fission) and Demucs. The first analysis downloads
Beat This! (~80 MB), and the first 4-stem split downloads Stem Fission (`v1-Small` ~1.8 GB for **Fast · 4**,
or `v1-Large` ~4.1 GB for **Clean · 4**; both MIT-licensed, cached in `~/.cache/torch/hub/checkpoints`).
After that, everything works offline except the optional Instruments split.

**Instruments (12-stem split, optional).** The Grid tab's **Instruments** option, and **⇣** on
the Other lane, use Meta's [DeFormer](https://github.com/facebookresearch/DeFormer) to split a
song into piano, keys, guitar, acoustic, horns & wind, strings, mallets and more (CC-BY-NC 4.0,
non-commercial). It only runs on a rented GPU (Modal, an H100), never on the Mac, where it was slow
and took over the machine. A whole song takes a few minutes and costs cents. It uses your Modal
sign-in (`uv run modal setup` if Razormatic says you aren't signed in). The first split, and the
first after some updates, sets up Razormatic's app on Modal, which takes a few minutes.
`RAZORMATIC_MODAL_GPU` picks another GPU (L40S is about half the price, a bit slower), and
`RAZORMATIC_DEFORMER=m` uses the bigger model (a little cleaner, slower).

## Library

Nothing is filed on its own. Hit **＋ Add to library** on a sample (Sampler), **＋ Pads to library**,
**＋** on a stem row (Stems tab), or **＋ Library** on a selection, and only that goes in:

- **Smart tags.** LAION-CLAP (`laion/larger_clap_music_and_speech`, about 800 MB, downloaded once)
  listens and picks tags from `~/Razormatic/tags.txt` (**Edit tag list**): one each for what it is,
  how it feels and how it's recorded. Sound tags are kept to ones that fit the stem (bass words
  for the bass). It runs one sound at a time after any stem split, on the M2's GPU. Edit tags by
  hand under the sample's name. The first tag is the folder.
- **Index.** `~/Razormatic/library.db` (SQLite): song, BPM, key / Camelot, stem, tags and where
  the file lives.
- **Import a folder.** **Import samples to library…** (Home, or **Import folder…** in the
  Sampler) takes a pack or an old kit folder: each file is checked for loop or one-shot, BPM and
  key, tagged (a file named "…Kick…" only gets drum words) and filed. Duplicates and files
  already in the library are skipped; the files are linked as they are, in their own format.
- **Folders.** Hard links into `~/Razormatic/library/<Stem>/<BPM range>/<Tag>/`, named
  `song_name_124bpm_8A.wav`. No extra disk space. Re-tagging moves the link, and **Remove**
  deletes only the link.

## Using it

1. **Load:** drop a WAV, AIFF, FLAC or MP3 on the home screen.
2. **Set the grid:** check that the red downbeat lines sit on the kicks.
   - Click the waveform to place the playhead. **Play with click** (or space) plays the track with a click on the grid.
   - Bar 1 on the wrong beat? Use **← 1 beat / 1 beat →**, or **Set bar 1 at playhead**.
   - Lines a hair early or late? Use **10 ms** nudges.
   - Wrong tempo? Use **½× / 2×**, type a BPM, or tap.
   - Pick another key if the top guess sounds wrong.
   - **Fixed grid** warps every beat onto the straight grid. **Keep the feel** leaves the original timing.
3. **Warp & split stems:** a 6–7 minute track takes a few minutes on the M2.
4. **Rework:** the stems appear as lanes on a locked grid.
   - Each lane has mute, solo and gain.
   - Click the overview or a lane to move the playhead, and change the view from 8 bars to the whole track.
   - Shift-scroll moves through the track.
   - **Render mix** writes `<name> (Razor Rework).wav`.

5. **Sampler:** drag on any lane to select a range. It snaps to beats; hold alt to ignore the grid, or use the 1–128 beat-select pads.
   - **Send to Sampler** grabs the selection from that stem.
   - In the sampler you can drag the S / E handles and set pitch (**Repitch** changes speed like a classic sampler, **Keep length** keeps formants), cents and **Snap to key**.
   - Shape it with the envelope, HP / LP, gain, fades, reverse and normalize.
   - **Slice** by transients or by 1/4, 1/8 or 1/16 of a bar onto the 16 pads. Click a pad to play it, ＋ puts the current sample on it, and alt-click clears it.
   - **Save to bank** writes a WAV to `~/Razormatic/bank/`.
   - **Write to DJS stick** puts the 16 pads on a DJS-1000 USB stick as a ready-to-load project, with no stop in Project Creator: samples (16-bit, 64 s max) with their `.dat` sidecars in `PIONEER DJ SAMPLER/Samples/Razormatic/<name>/`, and `Projects/<name>.prj` at the song's BPM. Each pad gets its layout settings (One-Shot / Gate / Loop, Master Tempo); a Loop pad that lasts a clean number of bars gets that bar count, so it locks to tempo. A project with the same name is kept as `.prj.bak`. Eject the stick, then load the project on the DJS.
   - **Export kit folder** writes `~/Razormatic/kits/<name>/01–16 *.wav` (16-bit, 64 s max per pad) plus a Pad sheet, for DJS-TSP Project Creator.
   - Grabs are never changed; every setting is a recipe you can undo.
   - **Rebuild** (tab 5): a blank timeline next to the song. Add song parts with ＋, press R on a selection in Arrange or
     Stems, or drag in samples; then export a WAV, or **Make it a song** for a new project with the rebuild's lanes as stems.

Projects live in `~/Razormatic/projects/<track>/`: the source, `warped.wav`, `stems/`, `exports/` and `project.json`.

## Command line

```sh
uv run razormatic analyze track.wav     # tempo, bar 1, drift, key
uv run razormatic warp track.wav        # writes "track (Razor grid).wav"
uv run razormatic stems track.wav       # drums / bass / vocals / other (Stem Fission; --quality clean for Large)
uv run pytest                           # engine tests on a synthetic drifting track
```

## How it works

| Step | Engine | Fallback |
|---|---|---|
| Beats & downbeats | [Beat This!](https://github.com/CPJKU/beat_this) (ISMIR 2024), on the M2 GPU | librosa beat tracker |
| Beat timing | each beat snapped onto its transient (~1.5 ms resolution) | |
| Grid | straight-line fit through every beat, rounded to a clean BPM | |
| Key | harmonic part of the track → chroma → Krumhansl key profiles, top 3 | |
| Warp | Rubber Band time-map: every beat moved onto its grid line, pitch locked | varispeed (drift under 1% moves pitch a few cents) |
| Stems | Meta [Stem Fission](https://github.com/facebookresearch/stem-fission) (`v1-Small` / `v1-Large`), run after warping so stems sit on the grid | Demucs `htdemucs` / `htdemucs_ft`, or one full-track lane |
| Playback | Python plays through the Mac's audio output, with the same mixer as Render | browser plays `warped.wav` |
| Waveforms | rekordbox-style: lows red, mids green, highs blue | |

## Roadmap

- [x] **Phase 1:** load, analyze, set the grid, warp, stems, lanes, playback, render
- [ ] **Phase 2:** beat-select edit mode (1–128 beats; copy, paste, insert, repeat), on the whole track or one stem
- [x] **Phase 3:** sampler editor (pitch / repitch, trim, envelope, filter, slice, pads, DJS-1000 kit export)
- [ ] **Phase 3b:** auto-suggested samples on the lanes, grabbing from a second source
- [ ] **Phase 4:** extra lanes: drum steps, one-shots, loops, key-snapped samples; second source slot
- [ ] **Phase 5:** mastering: reference matching (Matchering), loudness targets, A/B, export options

The UI mockups for every phase are on the design canvas.
