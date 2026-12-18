"""Smart labeler: describe a sound with tags from your own vocabulary, using LAION-CLAP.

CLAP scores how well a piece of audio matches a line of text. We ask it about every tag in
~/Razormatic/tags.txt (edit it freely) and keep, per [group], the tag it's most sure about:
what the sound is ([sound]), how it feels ([feel]), how it's recorded ([texture]).

Model: laion/larger_clap_music_and_speech (Apache-2.0, ~800 MB, downloaded once). LAION's
music-only checkpoint loads broken in transformers (every text comes out the same), this one
is trained on music too and works.

Runs in its own process (the model's memory goes back when it's done), on the M2's GPU when it
can, and only while no stem split is running (heavy.LOCK).
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from pathlib import Path

from . import heavy

log = logging.getLogger("razormatic")

MODEL = "laion/larger_clap_music_and_speech"
VOCAB = Path.home() / "Razormatic" / "tags.txt"
WINDOW = 10.0        # CLAP hears 10 s at a time; longer audio is heard as a few of its loudest 10 s
MAX_WINDOWS = 4

DEFAULT_VOCAB = """\
# Razormatic smart tags: one tag per line (or several, comma-separated).
# A [group] line starts a group. Each group gets the one tag CLAP is most sure about,
# if it's sure enough, so put tags in the same group when only one of them can be true.
# Edit freely: add the words you'd search for. Changes apply to the next sound you label.

[sound]
kick, snare, clap, hi-hat, open hi-hat, cymbal crash, ride cymbal, toms, shaker, tambourine, conga, bongos, cowbell
drum break, drum loop, percussion loop
bassline, synth bass, slap bass, sub bass
lead vocal, vocal chop, backing vocals, choir, spoken word, vocal ad-lib
strings, string stab, horn stab, brass section, saxophone, trumpet, flute
piano, electric piano, organ, clavinet, synth pad, synth lead, synth stab, arpeggio
funk guitar, guitar riff, guitar chords, acoustic guitar, wah guitar
vibraphone, marimba, bells
sound effect, riser, noise sweep

[feel]
funky, disco, groovy, soulful, jazzy, dreamy, dark, uplifting, aggressive, mellow, tense, happy

[texture]
dry, roomy, reverb-heavy, distorted, filtered, lo-fi, clean, punchy
"""
# how to ask CLAP about a tag in each group, and how sure it must be (probability within the group)
PROMPTS = {"sound": "the sound of {}", "feel": "{} music", "texture": "{} sound"}
SURE = {"sound": 0.20, "feel": 0.22, "texture": 0.30}


def vocabulary() -> dict[str, list[str]]:
    """{group: [tags]} from ~/Razormatic/tags.txt (written with the defaults the first time)."""
    if not VOCAB.exists():
        VOCAB.parent.mkdir(parents=True, exist_ok=True)
        VOCAB.write_text(DEFAULT_VOCAB)
    groups: dict[str, list[str]] = {}
    group = "sound"
    for line in VOCAB.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.fullmatch(r"\[(.+)\]", line)
        if m:
            group = m.group(1).strip().lower()
            continue
        for tag in line.split(","):
            tag = tag.strip()
            if tag and tag not in groups.setdefault(group, []):
                groups[group].append(tag)
    return {g: t for g, t in groups.items() if t}


# Which [sound] tags fit a stem: a tag belongs to a family by its words. A sound cut from the
# bass stem is only asked about bass tags, so CLAP can't call it a vocal ad-lib.
FAMILIES = {
    "drums": ("kick", "snare", "clap", "hat", "cymbal", "ride", "tom", "shaker", "tambourine", "conga", "bongo",
              "cowbell", "drum", "percussion", "break", "rim", "808"),
    "bass": ("bass",),
    "vocals": ("vocal", "choir", "spoken", "voice", "sing", "ad-lib", "acapella", "rap"),
}
STEM_FAMILY = {"Drums": "drums", "Bass": "bass", "Vocals": "vocals"}
MELODIC = ("Other", "Guitar", "Keys", "Horns", "Strings", "Mallets", "FX")


def family(tag: str) -> str:
    t = tag.lower()
    for fam, words in FAMILIES.items():     # at the start of a word: "hi-hat" is drums, "marimba" isn't
        if any(re.search(rf"\b{re.escape(w)}", t) for w in words):
            return fam
    return "melodic"


def fits(tags: list[str], stem: str | None) -> list[str]:
    """The [sound] tags that make sense for audio from this stem folder (all of them for a full
    track or an imported file, or if your list has none that fit)."""
    if stem in STEM_FAMILY:
        ok = [t for t in tags if family(t) == STEM_FAMILY[stem]]
    elif stem in MELODIC:
        ok = [t for t in tags if family(t) == "melodic"]
    else:
        ok = tags
    return ok or tags


def available() -> bool:
    try:
        import transformers  # noqa: F401
        return True
    except ImportError:
        return False


def label(paths: list[Path], progress=lambda p, m: None, stems: list[str | None] | None = None) -> list[dict]:
    """Tags for each audio file: [{"tags": [...], "scores": {tag: probability}}], in order.
    stems: each file's stem folder (Drums, Bass ...), to keep its [sound] tags to ones that fit."""
    if not paths:
        return []
    if not available():
        raise RuntimeError("The smart labeler needs transformers. Run `uv sync` in the Razormatic folder.")
    vocab = vocabulary()
    stems = stems or [None] * len(paths)
    req = {"paths": [str(p) for p in paths], "vocab": vocab, "model": MODEL,
           "allow": [fits(vocab.get("sound", []), st) for st in stems]}
    if not heavy.LOCK.acquire(blocking=False):       # a split is running: say so, then wait our turn
        progress(0.0, "Waiting for the stem split to finish")
        heavy.LOCK.acquire()
    progress(0.01, "Starting the labeler")
    try:
        cmd = [sys.executable, "-m", "razormatic.labeler"]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
        assert proc.stdin and proc.stdout
        proc.stdin.write(json.dumps(req))
        proc.stdin.close()
        last, result = "", None
        for line in proc.stdout:
            line = line.strip()
            m = re.match(r"PROGRESS ([\d.]+) (.*)", line)
            if m:
                progress(float(m.group(1)), m.group(2))
            elif line.startswith("RESULT "):
                result = json.loads(line[7:])
            elif line:
                last = line
        if proc.wait() != 0 or result is None:
            raise RuntimeError(f"Labeling failed: {last}")
    finally:
        heavy.LOCK.release()
    return result


def pick(probs: dict[str, dict[str, float]]) -> dict:
    """From per-group probabilities, the tags to keep: each group's best, if it's sure enough
    (and a close runner-up in [sound], since a sound can be both 'drum break' and 'funky')."""
    tags, scores = [], {}
    for g, pr in probs.items():
        ranked = sorted(pr.items(), key=lambda kv: -kv[1])
        if not ranked:
            continue
        best, p = ranked[0]
        if p >= SURE.get(g, 0.25):
            tags.append(best)
            scores[best] = round(p, 3)
            if g == "sound" and len(ranked) > 1 and ranked[1][1] >= 0.6 * p and ranked[1][1] >= SURE["sound"]:
                tags.append(ranked[1][0])
                scores[ranked[1][0]] = round(ranked[1][1], 3)
    return {"tags": tags, "scores": scores}


# ------------------------------------------------------------ the worker process
def _windows(x, sr: int):
    """Up to MAX_WINDOWS of the loudest WINDOW-second stretches (the whole thing if it's short)."""
    import numpy as np
    n = int(WINDOW * sr)
    if len(x) <= n:
        return [x]
    hop = n // 2
    starts = list(range(0, len(x) - n + 1, hop))
    loud = [float(np.sqrt(np.mean(x[s:s + n] ** 2))) for s in starts]
    chosen = []
    for i in np.argsort(loud)[::-1]:
        if all(abs(starts[i] - c) >= n for c in chosen):
            chosen.append(starts[i])
        if len(chosen) >= MAX_WINDOWS:
            break
    return [x[s:s + n] for s in sorted(chosen)]


def _worker() -> None:
    import numpy as np
    import soundfile as sf
    import torch
    from transformers import ClapModel, ClapProcessor

    def say(p, m):
        print(f"PROGRESS {p:.3f} {m}", flush=True)

    req = json.loads(sys.stdin.read())
    say(0.02, "Loading CLAP (first time: downloading ~800 MB)")
    model = ClapModel.from_pretrained(req["model"]).eval()
    proc = ClapProcessor.from_pretrained(req["model"])
    dev = "mps" if torch.backends.mps.is_available() else "cpu"
    try:
        model.to(dev)
    except Exception:
        dev = "cpu"
    sr = proc.feature_extractor.sampling_rate
    scale = float(model.logit_scale_a.exp())
    if scale < 5:          # a checkpoint that loaded without its trained scale: CLAP's usual
        scale = 100.0

    with torch.no_grad():
        text = {}
        for g, tags in req["vocab"].items():
            tpl = PROMPTS.get(g, "{}")
            tok = proc.tokenizer([tpl.format(t) for t in tags], return_tensors="pt", padding=True).to(dev)
            e = model.get_text_features(**tok)
            e = e if torch.is_tensor(e) else e.pooler_output
            text[g] = torch.nn.functional.normalize(e, dim=-1)
        out = []
        for i, path in enumerate(req["paths"]):
            say(0.1 + 0.88 * i / len(req["paths"]), f"Listening {i + 1} of {len(req['paths'])}")
            x, fsr = sf.read(path, dtype="float32", always_2d=True)
            x = x.mean(1)
            if fsr != sr:
                import librosa
                x = librosa.resample(x, orig_sr=fsr, target_sr=sr)
            peak = float(np.max(np.abs(x))) if len(x) else 0.0
            if peak < 1e-4:
                out.append({"tags": [], "scores": {}})
                continue
            x = x / peak * 0.5
            feats = proc.feature_extractor(_windows(x, sr), sampling_rate=sr, return_tensors="pt").to(dev)
            a = model.get_audio_features(**feats)
            a = a if torch.is_tensor(a) else a.pooler_output
            a = torch.nn.functional.normalize(torch.nn.functional.normalize(a, dim=-1).mean(0, keepdim=True), dim=-1)
            probs = {}
            for g, t in text.items():
                names = req["vocab"][g]
                if g == "sound" and req.get("allow"):       # only the tags that fit this stem
                    keep = [k for k, n in enumerate(names) if n in set(req["allow"][i])]
                    t, names = t[keep], [names[k] for k in keep]
                p = (scale * a @ t.T).softmax(-1)[0].tolist()
                probs[g] = dict(zip(names, p))
            out.append(pick(probs))
    print("RESULT " + json.dumps(out), flush=True)


if __name__ == "__main__":
    _worker()
