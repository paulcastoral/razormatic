"""Local web app: the browser is the screen, Python does the audio."""
from __future__ import annotations

import io
import sys
import logging
import shutil
import tempfile
import threading
import traceback
import uuid
from pathlib import Path

from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.trustedhost import TrustedHostMiddleware
import numpy as np
import soundfile as sf

from . import audio, deepsep, labeler, library, sorter, stems as stems_mod
from .player import Player
from .project import Project
from .warp import have_rubberband

log = logging.getLogger("razormatic")
WEB = Path(__file__).parent / "web"

app = FastAPI(title="Razormatic")
JOBS: dict[str, dict] = {}
_player: Player | None = None
_player_lock = threading.Lock()
# only this Mac's own pages: a web page that points its own name at 127.0.0.1 gets nothing
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])


def player() -> Player:
    global _player
    with _player_lock:                 # the page's first requests come together: still one player
        if _player is None:
            _player = Player()
        return _player


def job(fn, *args) -> str:
    jid = uuid.uuid4().hex[:8]
    JOBS[jid] = {"id": jid, "state": "running", "progress": 0.0, "message": "Starting", "result": None}

    def progress(p, m):
        JOBS[jid].update(progress=round(float(p), 3), message=m)

    def run():
        try:
            JOBS[jid]["result"] = fn(*args, progress=progress)
            JOBS[jid].update(state="done", progress=1.0)
        except Exception as e:
            log.error(traceback.format_exc())
            JOBS[jid].update(state="error", message=str(e))

    threading.Thread(target=run, daemon=True).start()
    return jid


def get(pid: str) -> Project:
    try:
        return Project.get(pid)
    except KeyError:
        raise HTTPException(404, "No such project")


# ------------------------------------------------------------------ api
@app.get("/api/status")
def status():
    return {"rubberband": have_rubberband(), "demucs": stems_mod.demucs_available(),
            "stem_fission": stems_mod.fissionsep.available(),
            "deeper": deepsep.available(),
            "instruments": True, "labeler": labeler.available(),
            "structure": _structure_ok(),
            "player": player().status()}


@app.get("/api/projects")
def projects():
    return Project.all()


@app.post("/api/projects")
def create(file: UploadFile = File(...)):
    with tempfile.NamedTemporaryFile(delete=False, suffix=Path(file.filename or "x.wav").suffix) as tmp:
        shutil.copyfileobj(file.file, tmp)
    try:
        p = Project.create(Path(tmp.name), file.filename or "track.wav")
    finally:
        Path(tmp.name).unlink(missing_ok=True)
    return {"id": p.id, "job": job(lambda progress: p.run_analysis(progress) or p.id)}


@app.get("/api/projects/{pid}")
def project(pid: str):
    return get(pid).summary()


@app.post("/api/projects/{pid}/analyze")
def reanalyze(pid: str):
    p = get(pid)
    return {"job": job(lambda progress: p.run_analysis(progress) or p.id)}


@app.patch("/api/projects/{pid}/grid")
def set_grid(pid: str, body: dict):
    p = get(pid)
    g = p.meta.setdefault("grid", {})
    for k in ("bpm", "bar1", "key", "mode", "warp", "stems"):
        if k in body:
            g[k] = body[k]
    p.save()
    if player().loaded == f"{pid}:source":
        player().set(grid=(g["bpm"], g["bar1"]))
    return g


@app.get("/api/projects/{pid}/warp-plan")
def warp_plan(pid: str, style: str = "auto", bpm: float | None = None, bar1: float | None = None):
    p = get(pid)
    g = p.meta["grid"]
    return p.warp_plan(style, bpm or g["bpm"], g["bar1"] if bar1 is None else bar1)


@app.post("/api/projects/{pid}/warp-preview")
def warp_preview(pid: str, body: dict):
    """Play 8 warped bars from the playhead through the speakers (looping), to hear a warp style."""
    p = get(pid)
    g = p.meta["grid"]
    if body.get("stop"):
        player().preview_stop()
        return {"ok": True}
    try:
        y = p.warp_preview(body.get("style", "auto"), float(body.get("bpm") or g["bpm"]),
                           float(g["bar1"] if body.get("bar1") is None else body["bar1"]),
                           float(body.get("at", 0)), int(body.get("bars", 8)))
    except ValueError as e:
        raise HTTPException(400, str(e))
    if body.get("wav") or not player().status().get("available"):
        buf = io.BytesIO()
        sf.write(buf, y, audio.SR, format="WAV", subtype="PCM_16")
        return Response(buf.getvalue(), media_type="audio/wav", headers={"Cache-Control": "no-store"})
    player().set(playing=False)
    player().preview(y, loop=True)
    return {"ok": True, "seconds": round(len(y) / audio.SR, 3)}


@app.post("/api/projects/{pid}/process")
def process(pid: str, body: dict | None = None):
    p = get(pid)
    do_stems = (body or {}).get("stems", True)
    if do_stems == "inst":
        _need_cloud()
    return {"job": job(lambda progress: p.run_process(do_stems, progress) or p.id)}


@app.get("/api/projects/{pid}/sections")
def get_sections(pid: str, redo: bool = False):
    p = get(pid)
    if not p.meta.get("out"):
        raise HTTPException(400, "Warp the track first")
    # a song that's never had sections gets the quick ones on open; all-in-one runs on a new split,
    # or from "Detect all sections again" (the job below)
    return p.sections(redo, quick=True)


@app.post("/api/projects/{pid}/sections/redo")
def redo_sections(pid: str):
    """Detect the sections again (all-in-one when it's installed): a job, it takes about a minute."""
    p = get(pid)
    if not p.meta.get("out"):
        raise HTTPException(400, "Warp the track first")
    return {"job": job(lambda progress: {"sections": p.sections(True, progress),
                                         "by": p.meta["out"].get("sections_by"),
                                         "note": p.meta["out"].get("sections_note")})}


@app.put("/api/projects/{pid}/sections")
def put_sections(pid: str, body: list = Body(...)):
    return get(pid).set_sections(body)


@app.post("/api/projects/{pid}/deeper")
def split_deeper(pid: str, body: dict):
    """Split a stem lane deeper: drums -> kick / snare / toms / hats / ride / crash, vocals -> lead / backing."""
    p = get(pid)
    lane = body.get("lane", "")
    if lane not in deepsep.DEEPER or lane not in p.meta.get("out", {}).get("stems", []):
        raise HTTPException(400, f"The {lane} lane can't be split deeper")
    return {"job": job(lambda progress: p.split_deeper(lane, progress))}


@app.post("/api/projects/{pid}/join")
def join_deeper(pid: str, body: dict):
    p = get(pid)
    try:
        p.join_deeper(body.get("lane", ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return p.summary()


@app.post("/api/projects/{pid}/render")
def render(pid: str, body: dict | None = None):
    p = get(pid)
    lanes = (body or {}).get("lanes", {})
    return {"job": job(lambda progress: str(p.render(lanes, progress)))}


@app.post("/api/projects/{pid}/export")
def export(pid: str, body: dict):
    p = get(pid)
    lanes = body.get("lanes", {})
    return {"job": job(lambda progress: p.export(body, lanes, progress))}


def _in_exports(path: str) -> Path:
    """An exported file: anywhere in your home folder (exports can go to e.g. the rekordbox folder)."""
    f = Path(path).resolve()
    if Path.home().resolve() not in f.parents or not f.is_file():
        raise HTTPException(404, "Not an export")
    return f


@app.get("/api/exports/file")
def export_file(path: str):
    f = _in_exports(path)
    return FileResponse(f, filename=f.name, headers={"Cache-Control": "no-store"})


@app.post("/api/exports/reveal")
def export_reveal(body: dict):
    """Show the file in Finder (Mac only)."""
    import subprocess
    import sys
    f = _in_exports(body["path"])
    if sys.platform != "darwin":
        raise HTTPException(400, "Reveal in Finder works on the Mac")
    subprocess.Popen(["open", "-R", str(f)])
    return {"ok": True}


@app.get("/api/jobs/{jid}")
def job_status(jid: str):
    if jid not in JOBS:
        raise HTTPException(404)
    return JOBS[jid]


@app.get("/api/projects/{pid}/file/{name:path}")
def file(pid: str, name: str):
    p = get(pid)
    f = (p.dir / name).resolve()
    if p.dir.resolve() not in f.parents or not f.exists():
        raise HTTPException(404)
    if f.suffix == ".json":
        return FileResponse(f, media_type="application/json")
    return FileResponse(f, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ sampler
def _sample_or_404(p: Project, sid: str):
    if sid not in p.samples():
        raise HTTPException(404, "No such sample")


@app.get("/api/projects/{pid}/samples")
def samples(pid: str):
    p = get(pid)
    mine = [s for s in p.samples().values() if not s.get("block")]         # not the pieces of a rebuild
    return {"samples": sorted(mine, key=lambda s: s.get("created", 0), reverse=True), "pads": p.pads()}


@app.get("/api/projects/{pid}/library")
def project_library(pid: str):
    return {"items": get(pid).library_items(), "labeler": labeler.available()}


@app.post("/api/projects/{pid}/library")
def add_to_library(pid: str, body: dict):
    """Add samples / pads / stems to the library: [{kind, ref}]. A job (CLAP listens to each)."""
    p = get(pid)
    refs = body.get("items") or []
    if not refs:
        raise HTTPException(400, "Nothing to add")
    for r in refs:
        try:
            p._lib_source(r["kind"], str(r["ref"])) if r["kind"] == "stem" else None
        except (KeyError, ValueError) as e:
            raise HTTPException(400, str(e))
    return {"job": job(lambda progress: {"items": p.add_to_library(refs, progress)})}


@app.patch("/api/projects/{pid}/library/{iid}")
def library_tags(pid: str, iid: str, body: dict):
    try:
        with _edit_lock:
            return get(pid).set_library_tags(iid, body.get("tags") or [])
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/projects/{pid}/library/{iid}")
def library_remove(pid: str, iid: str):
    try:
        get(pid).remove_from_library(iid)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.get("/api/library")
def library_search(q: str = "", stem: str | None = None, bpm_lo: float | None = None, bpm_hi: float | None = None,
                   camelot: str | None = None):
    bpm = (bpm_lo or 0, bpm_hi or 999) if bpm_lo or bpm_hi else None
    return {"items": library.search(q, stem, bpm, camelot), "root": str(sorter.ROOT), "vocab": str(labeler.VOCAB)}


def _structure_ok() -> bool:
    from . import structure
    return structure.available()


def _need_cloud():
    """The instrument split only runs on the cloud GPU: say so before any work if Modal isn't signed in."""
    from . import cloudsep
    ok, why = cloudsep.available()
    if not ok:
        raise HTTPException(400, f"The Instruments split runs on a cloud GPU. {why}")


@app.get("/api/settings")
def get_settings():
    from . import cloudsep, settings
    ok, why = cloudsep.available()
    return {**settings.load(), "cloud_ready": ok, "cloud_why": why, "cloud_gpu": cloudsep.GPU}


@app.get("/api/library/vocab")
def library_vocab():
    """The words the smart labeler picks from (~/Razormatic/tags.txt), for tag suggestions."""
    return {"vocab": labeler.vocabulary(), "path": str(labeler.VOCAB)}


@app.post("/api/library/pick-folder")
def library_pick_folder():
    """The Mac's own folder picker (Razormatic runs on this Mac, so it can open one)."""
    import subprocess
    if sys.platform != "darwin":
        raise HTTPException(400, "Type or paste the folder's path instead")
    r = subprocess.run(["osascript", "-e", 'POSIX path of (choose folder with prompt "Import samples to the Razormatic library")'],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return {"path": None}          # cancelled
    return {"path": r.stdout.strip()}


@app.post("/api/library/import")
def library_import(body: dict):
    """Analyze, tag and file every audio file in a folder (a job)."""
    from . import libimport
    path = Path(str(body.get("path") or "").strip()).expanduser()
    if not str(path) or not path.is_dir():
        raise HTTPException(400, f"No folder at {path}")
    return {"job": job(lambda progress: libimport.import_folder(path, bool(body.get("recursive", True)), progress))}


@app.patch("/api/library/items/{iid}")
def library_item_tags(iid: str, body: dict):
    from . import libimport
    try:
        with _edit_lock:
            return libimport.set_tags(iid, body.get("tags") or [])
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.delete("/api/library/items/{iid}")
def library_item_remove(iid: str):
    from . import libimport
    try:
        libimport.remove(iid)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return {"ok": True}


@app.post("/api/library/reveal")
def library_reveal(body: dict):
    """Show a library file (or the library folder, or tags.txt) in Finder."""
    import subprocess
    path = Path(body.get("path") or sorter.ROOT)
    if body.get("vocab"):
        labeler.vocabulary()
        path = labeler.VOCAB
    try:
        path.resolve().relative_to((Path.home() / "Razormatic").resolve())
    except ValueError:
        raise HTTPException(400, "Not a Razormatic file")
    if not path.exists():
        raise HTTPException(404, "It isn't there any more")
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", str(path)] if path.is_file() and not body.get("vocab") else ["open", str(path)], check=False)
    return {"path": str(path)}


@app.get("/api/projects/{pid}/harvest")
def get_harvest(pid: str):
    """Return the last saved Harvest scan for this project (or {} if none)."""
    p = get(pid)
    return p.saved_harvest() or {}


@app.post("/api/projects/{pid}/harvest")
def harvest(pid: str):
    """Scan the song for samples worth keeping (a job: it reads every stem)."""
    p = get(pid)
    return {"job": job(lambda progress: p.harvest(progress))}


@app.post("/api/projects/{pid}/audition")
def audition(pid: str, body: dict):
    """Hear a stretch of a lane through the speakers (or as a WAV without an audio device)."""
    p = get(pid)
    lane, t0, t1 = body.get("lane", ""), float(body.get("t0", 0)), float(body.get("t1", 0))
    if body.get("stop"):
        player().preview_stop()
        return {"ok": True}
    try:
        x = p.lane_array(lane) if lane in p.lane_files() else p.arranged_mix() if lane == "mix" else None
    except Exception as e:
        raise HTTPException(400, str(e))
    if x is None:
        raise HTTPException(400, f"No lane {lane}")
    y = x[int(max(0, t0) * audio.SR): int(t1 * audio.SR)].copy()
    k = min(len(y), int(0.004 * audio.SR))
    if k:
        ramp = np.linspace(1, 0, k, dtype=np.float32)
        y[-k:] *= ramp[:, None] if y.ndim == 2 else ramp
    if body.get("wav") or not player().status().get("available"):
        buf = io.BytesIO()
        sf.write(buf, y, audio.SR, format="WAV", subtype="PCM_16")
        return Response(buf.getvalue(), media_type="audio/wav", headers={"Cache-Control": "no-store"})
    player().preview(y.astype(np.float32), loop=bool(body.get("loop")))
    return {"ok": True}


@app.patch("/api/projects/{pid}/pads/{i}")
def edit_pad(pid: str, i: int, body: dict):
    """Move a pad's slice start / end (dragging a slice marker)."""
    p = get(pid)
    pads = p.pads()
    if not 0 <= i < 16 or not pads[i]:
        raise HTTPException(404, "Empty pad")
    new = {**pads[i]["params"], **{k: round(max(0.0, float(body[k])), 6) for k in ("start", "end") if k in body}}
    if new.get("end") and new["end"] - (new.get("start") or 0) < 0.005:
        raise HTTPException(400, "That slice would be empty")
    pads[i]["params"] = new
    p.save()
    return {"pads": pads}


@app.post("/api/projects/{pid}/samples")
def grab(pid: str, body: dict):
    try:
        with _edit_lock:          # two quick grabs (tray + Sampler) must not overwrite each other
            p = get(pid)
            s = p.grab(body.get("lanes") or body["lane"], body["t0"], body["t1"], body.get("name"))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    return p.preview(s["id"])


AUDIO_EXT = {".wav", ".aif", ".aiff", ".flac", ".mp3", ".m4a", ".ogg"}


@app.post("/api/projects/{pid}/samples/import")
def import_samples(pid: str, files: list[UploadFile] = File(...)):
    """Drop audio files in as samples (one-shots, or loops fitted to the song tempo)."""
    p = get(pid)
    out, errors = [], []
    for f in files:
        suffix = Path(f.filename or "x.wav").suffix.lower()
        if suffix not in AUDIO_EXT:
            errors.append(f"{f.filename}: not an audio file")
            continue
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            shutil.copyfileobj(f.file, tmp)
        try:
            out.append(p.import_sample(Path(tmp.name), Path(f.filename or "sample").stem))
        except Exception as e:
            errors.append(f"{f.filename}: {e}")
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return {"samples": out, "errors": errors}


@app.get("/api/bank")
def bank_list():
    """What's in ~/Razormatic/bank (and folders inside it)."""
    from .sampler import BANK
    if not BANK.exists():
        return {"folder": str(BANK), "files": []}
    files = [{"path": str(f.relative_to(BANK)), "name": f.stem, "folder": str(f.parent.relative_to(BANK)),
              "size": f.stat().st_size}
             for f in sorted(BANK.rglob("*")) if f.is_file() and f.suffix.lower() in AUDIO_EXT]
    return {"folder": str(BANK), "files": files[:2000]}


@app.post("/api/projects/{pid}/samples/import-bank")
def import_from_bank(pid: str, body: dict):
    from .sampler import BANK
    p = get(pid)
    out, errors = [], []
    for rel in body.get("files", [])[:64]:
        f = (BANK / rel).resolve()
        if BANK.resolve() not in f.parents or not f.exists():
            errors.append(f"{rel}: not in the bank")
            continue
        try:
            out.append(p.import_sample(f))
        except Exception as e:
            errors.append(f"{rel}: {e}")
    return {"samples": out, "errors": errors}


@app.patch("/api/projects/{pid}/samples/{sid}")
def edit_sample(pid: str, sid: str, body: dict):
    p = get(pid)
    _sample_or_404(p, sid)
    p.update_sample(sid, body.get("params"), body.get("name"))
    out = p.preview(sid)
    if any(c["sid"] == sid for c in p.clips()):
        _sync_samples_lane(p)
    for lane in p.step_lanes():
        if any(r["sid"] == sid for r in lane["rows"]):
            _sync_step_lane(p, lane["id"])
    return out


@app.get("/api/projects/{pid}/samples/{sid}")
def sample(pid: str, sid: str):
    p = get(pid)
    _sample_or_404(p, sid)
    return p.preview(sid)


@app.delete("/api/projects/{pid}/samples/{sid}")
def delete_sample(pid: str, sid: str):
    p = get(pid)
    p.delete_sample(sid)
    _sync_samples_lane(p)
    for lane in p.step_lanes():
        _sync_step_lane(p, lane["id"])
    return {"ok": True, "pads": p.pads(), "clips": p.clips(), "steps": p.step_lanes()}


@app.post("/api/projects/{pid}/samples/{sid}/extract")
def extract(pid: str, sid: str, body: dict):
    p = get(pid)
    _sample_or_404(p, sid)
    try:
        s = p.extract(sid, body["a"], body["b"])
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    return p.preview(s["id"])


@app.post("/api/projects/{pid}/samples/{sid}/bank")
def to_bank(pid: str, sid: str):
    p = get(pid)
    _sample_or_404(p, sid)
    return {"path": p.save_sample_to_bank(sid)}


@app.post("/api/projects/{pid}/samples/{sid}/slice")
def slice_sample(pid: str, sid: str, body: dict | None = None):
    p = get(pid)
    _sample_or_404(p, sid)
    b = body or {}
    return {"pads": p.slice_sample(sid, b.get("mode", "transient"), int(b.get("division", 4)))}


@app.put("/api/projects/{pid}/pads/{i}")
def set_pad(pid: str, i: int, body: dict):
    p = get(pid)
    if not 0 <= i < 16:
        raise HTTPException(400, "Pads are 1-16")
    return {"pads": p.assign_pad(i, body.get("sid"))}


@app.get("/api/projects/{pid}/pads/{i}/audio")
def pad_audio(pid: str, i: int):
    p = get(pid)
    try:
        return FileResponse(p.pad_audio(i), headers={"Cache-Control": "no-store"})
    except (KeyError, IndexError) as e:
        raise HTTPException(404, str(e))


@app.post("/api/projects/{pid}/pads/auto")
def pads_auto(pid: str):
    """Lay the song's samples out on the 16 pads the DJS-1000 way."""
    return get(pid).auto_layout()


@app.post("/api/projects/{pid}/pads/undo")
def pads_undo(pid: str):
    try:
        return {"pads": get(pid).undo_layout()}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/projects/{pid}/kit")
def kit(pid: str, body: dict | None = None):
    p = get(pid)
    try:
        return {"path": p.export_kit((body or {}).get("name"))}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/djs/sticks")
def djs_sticks():
    """Mounted drives, ones that already hold a 'PIONEER DJ SAMPLER' folder first."""
    from . import djs
    return {"sticks": djs.usb_roots()}


@app.post("/api/projects/{pid}/djs")
def djs_write(pid: str, body: dict):
    p = get(pid)
    from . import djs
    root = (body or {}).get("root")
    if root not in {s["root"] for s in djs.usb_roots()}:
        raise HTTPException(400, "Pick a mounted USB stick")
    try:
        return p.write_djs(root, body.get("name"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except OSError as e:
        raise HTTPException(500, f"Couldn't write to the stick: {e}")


_edit_lock = threading.Lock()


def _sync_samples_lane(p: Project) -> None:
    """Re-render the clip lanes (the Samples lane and every copy lane) into the player."""
    if _player is not None and _player.loaded == f"{p.id}:mix":
        for l in p.copy_lanes():
            _player.set_lane_audio(f"copy:{l['id']}", p.sample_lane_audio(f"copy:{l['id']}"))
    _sync_samples_only(p)


def _sync_samples_only(p: Project) -> None:
    if _player is not None and _player.loaded == f"{p.id}:mix":
        _player.set_lane_audio("samples", p.sample_lane_audio())


def _sync_step_lane(p: Project, lid: str, gone: bool = False) -> None:
    if _player is not None and _player.loaded == f"{p.id}:mix":
        _player.set_lane_audio(f"steps:{lid}", None if gone else p.step_lane_audio(lid))


# ------------------------------------------------------------------ step lanes
@app.get("/api/projects/{pid}/steps")
def step_lanes(pid: str):
    return get(pid).step_lanes()


@app.post("/api/projects/{pid}/steps")
def add_step_lane(pid: str, body: dict | None = None):
    p = get(pid)
    b = body or {}
    try:
        lane = p.add_step_lane(b.get("name"), {k: v for k, v in b.items() if k != "name"} or None)
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    _sync_step_lane(p, lane["id"])
    return lane


@app.patch("/api/projects/{pid}/steps/{lid}")
def edit_step_lane(pid: str, lid: str, body: dict):
    p = get(pid)
    try:
        lane = p.update_step_lane(lid, body)
    except StopIteration:
        raise HTTPException(404, "No such step lane")
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    _sync_step_lane(p, lid)
    return lane


@app.get("/api/projects/{pid}/steps/{lid}/rows/{ri}/audio")
def step_row_audio(pid: str, lid: str, ri: int):
    """One row's sound, to hear it in the step editor."""
    p = get(pid)
    try:
        r = p.step_lane(lid)["rows"][ri]
        x = p.rendered_sample(r["sid"], r.get("params"))
    except (StopIteration, IndexError, KeyError):
        raise HTTPException(404, "No such row")
    buf = io.BytesIO()
    sf.write(buf, x, audio.SR, format="WAV", subtype="PCM_16")
    return Response(buf.getvalue(), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.delete("/api/projects/{pid}/steps/{lid}")
def delete_step_lane(pid: str, lid: str):
    p = get(pid)
    p.delete_step_lane(lid)
    _sync_step_lane(p, lid, gone=True)
    return p.step_lanes()


# ------------------------------------------------------------------ flip sequencer
@app.get("/api/projects/{pid}/flip")
def get_flip(pid: str):
    p = get(pid)
    return p.meta.get("flip") or {}


@app.put("/api/projects/{pid}/flip")
def put_flip(pid: str, body: dict):
    with _edit_lock:
        p = get(pid)
        if not isinstance(body, dict):
            raise HTTPException(400, "Invalid flip state")
        p.meta["flip"] = body
        p.save()
        return {"ok": True}


@app.post("/api/projects/{pid}/flip/drum-pattern")
def flip_drum_pattern(pid: str, body: dict | None = None):
    """Extract a 1-bar 16-step drum pattern from the drums stem (or mix) locked to BPM/bar 1."""
    from .flip_pattern import extract_drum_pattern

    p = get(pid)
    out = p.meta.get("out")
    if not out:
        raise HTTPException(400, "Warp the track first")
    files = p.lane_files()
    source = "drums" if "drums" in files else "mix"
    y = p.lane_array("drums") if source == "drums" else p.arranged_mix()
    bar = (body or {}).get("bar")
    try:
        res = extract_drum_pattern(y, audio.SR, float(out["bpm"]), float(out["bar1"]),
                                   bar=None if bar is None else int(bar))
    except ValueError as e:
        raise HTTPException(400, str(e))
    res["source"] = source
    return res


# ------------------------------------------------------------------ edit mode
@app.get("/api/projects/{pid}/arranged.wav")
def arranged_wav(pid: str):
    p = get(pid)
    if not p.meta["out"].get("arrangement"):
        return FileResponse(p.path("warped.wav"), headers={"Cache-Control": "no-store"})
    buf = io.BytesIO()
    sf.write(buf, p.arranged_mix(), audio.SR, format="WAV", subtype="PCM_16")
    return Response(buf.getvalue(), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/api/projects/{pid}/edit")
def edit(pid: str, body: dict):
    p = get(pid)
    try:
        with _edit_lock:
            state = p.edit(body["op"], body.get("a"), body.get("b"), body.get("at"), body.get("times", 1),
                           body.get("parts", "drums"))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    if body["op"] != "copy" and _player is not None and _player.loaded == f"{p.id}:mix":
        files = p.lane_arrays()
        files.update(p.extra_lanes())
        o = p.meta["out"]
        _player.load(f"{p.id}:mix", files, (o["bpm"], o["bar1"]))   # same song: keeps playing
    return state


@app.post("/api/projects/{pid}/copy")
def copy_to_lane(pid: str, body: dict):
    """Copy a lane selection onto a copy lane under that lane (a new one with new_lane)."""
    p = get(pid)
    try:
        r = p.copy_to_lane(body.get("lanes") or body["lane"], body["t0"], body["t1"], bool(body.get("new_lane")))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    _sync_samples_lane(p)
    return {**r, "clips": p.clips(), "copy_lanes": p.copy_lanes()}


@app.delete("/api/projects/{pid}/copy/{lid}")
def delete_copy_lane(pid: str, lid: str):
    p = get(pid)
    p.delete_copy_lane(lid)
    if _player is not None and _player.loaded == f"{p.id}:mix":
        _player.set_lane_audio(f"copy:{lid}", None)
    return {"clips": p.clips(), "copy_lanes": p.copy_lanes()}


@app.get("/api/projects/{pid}/clips")
def clips(pid: str):
    return get(pid).clips()


@app.post("/api/projects/{pid}/clips")
def add_clip(pid: str, body: dict):
    p = get(pid)
    try:
        p.add_clip(body["sid"], body["at"], body.get("repeats", 1), body.get("gain_db", 0), body.get("lane", "samples"))
    except KeyError:
        raise HTTPException(404, "No such sample")
    _sync_samples_lane(p)
    return p.clips()


@app.patch("/api/projects/{pid}/clips/{cid}")
def edit_clip(pid: str, cid: str, body: dict):
    p = get(pid)
    try:
        p.update_clip(cid, **{k: v for k, v in body.items() if k in ("at", "repeats", "gain_db")})
    except StopIteration:
        raise HTTPException(404, "No such clip")
    _sync_samples_lane(p)
    return p.clips()


@app.post("/api/projects/{pid}/clips/batch")
def clip_batch(pid: str, body: dict):
    """Delete / move / add several clips in one go: {delete: [ids], move: [{id, at}], add: [{sid, at, ...}]}."""
    p = get(pid)
    try:
        made = p.clip_batch(body.get("delete"), body.get("move"), body.get("add"))
    except KeyError as e:
        raise HTTPException(400, f"Unknown sample or lane {e}")
    _sync_samples_lane(p)
    return {"clips": p.clips(), "added": [c["id"] for c in made]}


@app.delete("/api/projects/{pid}/clips/{cid}")
def delete_clip(pid: str, cid: str):
    p = get(pid)
    p.delete_clip(cid)
    _sync_samples_lane(p)
    return p.clips()


# ------------------------------------------------------------------ player
# ------------------------------------------------------------------ rebuild
@app.get("/api/projects/{pid}/rebuild")
def rebuild(pid: str, prune: bool = False):
    p = get(pid)
    if not p.meta.get("out"):
        raise HTTPException(400, "Warp the track first")
    return p.rebuild_state(prune)


@app.put("/api/projects/{pid}/rebuild")
def put_rebuild(pid: str, body: dict):
    p = get(pid)
    try:
        was = p.rebuild_seconds()
        changed = p.put_rebuild(body)
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e))
    if _player is not None and _player.loaded == f"{p.id}:rebuild":
        for lid in changed:
            _player.set_lane_audio(f"rb:{lid}", p.rebuild_lane(lid))
    return {"seconds": p.rebuild_seconds(), "was": was, "changed": sorted(changed)}


@app.post("/api/projects/{pid}/rebuild/blocks")
def rebuild_blocks(pid: str, body: dict):
    """Copy song material into blocks: {items: [{lane, t0, t1}], part?}."""
    return get(pid).make_blocks(body.get("items", []), body.get("part"))


@app.get("/api/projects/{pid}/rebuild/info/{sid}")
def rebuild_info(pid: str, sid: str):
    p = get(pid)
    _sample_or_404(p, sid)
    return p.block_info(sid)


@app.post("/api/projects/{pid}/rebuild/keep/{sid}")
def rebuild_keep(pid: str, sid: str):
    p = get(pid)
    _sample_or_404(p, sid)
    return p.keep_block(sid)


@app.get("/api/projects/{pid}/rebuild.wav")
def rebuild_wav(pid: str):
    try:
        x = get(pid).rebuild_mix()
    except ValueError:
        x = np.zeros((audio.SR // 10, 2), dtype=np.float32)
    buf = io.BytesIO()
    sf.write(buf, x, audio.SR, format="WAV", subtype="PCM_16")
    return Response(buf.getvalue(), media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/api/projects/{pid}/rebuild/export")
def rebuild_export(pid: str):
    p = get(pid)
    return {"job": job(p.export_rebuild)}


@app.post("/api/projects/{pid}/rebuild/song")
def rebuild_song(pid: str):
    """Make the rebuild a project of its own."""
    p = get(pid)
    return {"job": job(p.rebuild_to_song)}


@app.post("/api/player/load")
def player_load(body: dict):
    p = get(body["project"])
    which = body.get("which", "source")
    if which == "source":
        files = {"source": p.playback_source()}
        g = p.meta["grid"]
        grid = (g["bpm"], g["bar1"])
    elif which == "rebuild":
        files, grid = p.rebuild_lanes(), (p.rebuild()["bpm"], 0.0)
    else:
        files = p.lane_arrays()
        files.update(p.extra_lanes())
        o = p.meta["out"]
        grid = (o["bpm"], o["bar1"])
    player().load(f"{p.id}:{which}", files, grid)
    return player().status()


@app.get("/api/player/output")
def player_outputs(fresh: bool = False):
    return player().outputs(fresh)


@app.post("/api/player/output")
def player_output(body: dict):
    """Pick the sound output by name ("" follows the Mac), or {test: true} for a test chime."""
    pl = player()
    if body.get("test"):
        if not pl.available:
            raise HTTPException(400, pl.error or "No sound output")
        pl.test_tone()
        return pl.outputs()
    return pl.set_output(body.get("name") or None)


@app.post("/api/player/preview")
def player_preview(body: dict):
    """The sampler's preview, through the same output as the lanes."""
    if body.get("stop"):
        player().preview_stop()
    elif body.get("sid"):
        p = get(body["project"])
        _sample_or_404(p, body["sid"])
        params = None
        if body.get("sel"):                    # the highlighted part, looped, with the sample's settings
            a, b = sorted(float(v) for v in body["sel"])
            params = {**p.samples()[body["sid"]]["params"], "start": max(0.0, a), "end": b, "loop": True}
            if b - a < 0.01:
                raise HTTPException(400, "Selection is too short")
        player().preview(p.rendered_sample(body["sid"], params), body.get("loop"), carry=bool(body.get("carry")))
    elif body.get("pad") is not None or body.get("step"):     # a pad, or a step row: {step: [lane, row]}
        p = get(body["project"])
        try:
            r = p.pads()[int(body["pad"])] if body.get("pad") is not None else p.step_lane(body["step"][0])["rows"][int(body["step"][1])]
            x = p.rendered_sample(r["sid"], r.get("params"))
        except (KeyError, IndexError, StopIteration, TypeError):
            raise HTTPException(404, "Nothing there to play")
        player().preview(x, loop=False)
    else:
        player().preview(loop=body.get("loop"))
    return player().status()


@app.post("/api/player")
def player_set(body: dict):
    player().set(**body)
    return player().status()


@app.get("/api/player")
def player_status():
    return player().status()


# ------------------------------------------------------------------ web
@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.exception_handler(Exception)
async def oops(request, exc):
    log.error(traceback.format_exc())
    return JSONResponse({"detail": str(exc)}, status_code=500)
