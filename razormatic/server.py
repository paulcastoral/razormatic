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
    from . import settings as _settings
    return {"rubberband": have_rubberband(), "demucs": stems_mod.demucs_available(),
            "stem_fission": stems_mod.fissionsep.available(),
            "deeper": deepsep.available(),
            "instruments": True, "labeler": labeler.available(),
            "structure": _structure_ok(),
            "has_gemini_key": _settings.has_gemini_api_key(),
            "player": player().status()}


@app.get("/api/projects")
def projects():
    return Project.all()


@app.post("/api/projects/remix")
def create_remix_project(body: dict = Body(default={})):
    """Create a fresh empty v2 Remix project (no initial upload required)."""
    import time
    from .project import PROJECTS, slug

    raw_name = str((body or {}).get("name") or f"Remix {time.strftime('%Y-%m-%d %H%M')}").strip()
    pid = f"{slug(raw_name)}-{uuid.uuid4().hex[:6]}"
    folder = PROJECTS / pid
    folder.mkdir(parents=True, exist_ok=True)
    p = Project(folder)
    p.meta = {
        "id": pid,
        "name": raw_name,
        "source": None,
        "created": time.time(),
        "stage": "remix",
        "schema_version": 2,
        "master": {
            "bpm": float((body or {}).get("bpm") or 126.0),
            "bpm_custom": "bpm" in (body or {}),
            "key": str((body or {}).get("key") or "8A"),
            "time_signature": [4, 4],
            "total_bars": int((body or {}).get("total_bars") or 160),
        },
        "sources": [],
        "arrangement": {"lanes": []},
    }
    p.save()
    return p.summary()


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
def reanalyze(pid: str, body: dict | None = None):
    p = get(pid)
    eng = (body or {}).get("engine")
    if eng is not None:
        from .analyze import BEAT_ENGINES
        if eng not in BEAT_ENGINES:
            raise HTTPException(400, f"Unknown beat engine: {eng}")
    return {"job": job(lambda progress: p.run_analysis(progress, engine=eng) or p.id)}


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
    data = settings.load()
    data.pop("gemini_api_key", None)
    return {
        **data,
        "has_gemini_key": settings.has_gemini_api_key(),
        "cloud_ready": ok,
        "cloud_why": why,
        "cloud_gpu": cloudsep.GPU,
    }


@app.patch("/api/settings")
def patch_settings(body: dict):
    from . import settings
    from .analyze import BEAT_ENGINES
    changes = {}
    if "beat_engine" in body:
        eng = body["beat_engine"]
        if eng not in BEAT_ENGINES:
            raise HTTPException(400, f"Unknown beat engine: {eng}")
        changes["beat_engine"] = eng
    if "gemini_model" in body and body["gemini_model"]:
        changes["gemini_model"] = str(body["gemini_model"]).strip()
    if "gemini_api_key" in body:
        changes["gemini_api_key"] = str(body["gemini_api_key"] or "").strip()
    out = settings.update(**changes) if changes else settings.load()
    out.pop("gemini_api_key", None)
    out["has_gemini_key"] = settings.has_gemini_api_key()
    return out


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


# ------------------------------------------------------------------ v2 Remix / Ableton .als
def _resolve_template_als(requested: str | None = None) -> Path:
    """Resolve razormatic_template.als across direct path or Live Project subfolder."""
    repo_root = Path(__file__).resolve().parent.parent
    candidates = []
    if requested:
        candidates.append(Path(requested))
    candidates.extend([
        repo_root / "templates" / "razormatic_template.als",
        repo_root / "templates" / "razormatic_template Project" / "razormatic_template.als",
    ])
    for c in candidates:
        if c.exists():
            return c
    raise FileNotFoundError(
        "Ableton template not found. Expected templates/razormatic_template.als "
        "(or templates/razormatic_template Project/razormatic_template.als)."
    )


_v2_src_lock = threading.Lock()


@app.get("/api/sources/library")
def list_source_library():
    """Return every reusable track (v1 projects + individual v2 sources) for the Remix pickers."""
    import json
    from .project import PROJECTS

    if not PROJECTS.exists():
        return []
    entries: list[dict] = []
    for d in PROJECTS.iterdir():
        meta_file = d / "project.json"
        if not meta_file.exists():
            continue
        try:
            m = json.loads(meta_file.read_text())
        except (OSError, ValueError):
            continue
        pid = d.name
        updated = float(m.get("updated") or 0.0)
        # 1. Include individual v2 sources by their real track label
        for s in m.get("sources") or []:
            lbl = str(s.get("label") or "").strip()
            if not lbl or lbl.lower().startswith("remix 20"):
                continue
            stem_keys = [k for k in (s.get("stems") or {}).keys() if k != "model"]
            entries.append({
                "id": pid,
                "source_id": s.get("source_id"),
                "name": lbl,
                "bpm": round(float(s["original_bpm"]), 1) if s.get("original_bpm") else None,
                "key": s.get("original_key") or None,
                "has_stems": len(stem_keys) > 0,
                "stem_count": len(stem_keys),
                "updated": updated,
            })
        # 2. Include v1 single-track projects (skip empty v2 Remix wrappers)
        pname = str(m.get("name") or "").strip()
        if m.get("source") and not pname.lower().startswith("remix 20"):
            out_m = m.get("out") or {}
            grid_m = m.get("grid") or {}
            an_m = m.get("analysis") or {}
            keys_m = an_m.get("keys") or []
            bpm = out_m.get("bpm") or grid_m.get("bpm") or an_m.get("bpm_grid")
            key = out_m.get("key") or grid_m.get("key") or (keys_m[0].get("camelot") if keys_m else None)
            stem_list = out_m.get("stems") or []
            entries.append({
                "id": pid,
                "source_id": None,
                "name": pname,
                "bpm": round(float(bpm), 1) if bpm else None,
                "key": key or None,
                "has_stems": len(stem_list) > 0,
                "stem_count": len(stem_list),
                "updated": updated,
            })

    # Deduplicate by normalized track name, preferring most stems then most recent
    best: dict[str, dict] = {}
    for e in entries:
        k = e["name"].strip().lower()
        cur = best.get(k)
        if cur is None or (e["stem_count"], e["updated"]) > (cur["stem_count"], cur["updated"]):
            best[k] = e
    return sorted(best.values(), key=lambda x: x["updated"], reverse=True)


@app.post("/api/projects/{pid}/sources/from-project")
def add_v2_source_from_project(pid: str, body: dict = Body(default={})):
    """Attach a previous Razormatic project (or specific v2 source_id inside it) as Track A or Track B."""
    p = get(pid)
    src_pid = str((body or {}).get("source_project_id") or "").strip()
    pick_sid = (body or {}).get("source_id")
    if not src_pid:
        raise HTTPException(400, "Provide source_project_id")
    src_proj = get(src_pid)
    role_val = str((body or {}).get("role") or "donor").strip().lower()
    if role_val not in ("primary", "donor", "sample"):
        raise HTTPException(400, "role must be 'primary', 'donor', or 'sample'")

    with _v2_src_lock:
        p.ensure_v2()
        existing_ids = {s.get("source_id") for s in p.meta.get("sources", [])}
        sources_root = p.path("sources")
        if sources_root.exists():
            existing_ids |= {d.name for d in sources_root.iterdir() if d.is_dir()}
        source_id = None
        for i in range(26):
            cand = f"src_{chr(ord('a') + i)}"
            if cand not in existing_ids:
                source_id = cand
                break
        if source_id is None:
            idx = 26
            while f"src_{idx}" in existing_ids:
                idx += 1
            source_id = f"src_{idx}"
        src_dir = p.path("sources", source_id)
        src_dir.mkdir(parents=True, exist_ok=True)

    sm = src_proj.meta
    so = sm.get("out") or {}
    sg = sm.get("grid") or {}
    sa = sm.get("analysis") or {}
    picked_v2 = None
    if pick_sid:
        picked_v2 = next((s for s in (sm.get("sources") or []) if s.get("source_id") == pick_sid), None)
        if picked_v2 is None:
            raise HTTPException(404, f"Source '{pick_sid}' not found in project '{src_pid}'")

    if picked_v2 is not None:
        src_warped = src_proj.path(picked_v2["warped_audio_path"]) if picked_v2.get("warped_audio_path") else src_proj.path("warped.wav")
        src_raw = src_proj.path(picked_v2["file_path"]) if picked_v2.get("file_path") else None
    else:
        src_warped = src_proj.path("warped.wav")
        src_raw = src_proj.path(sm["source"]) if sm.get("source") else None
        if src_raw is None or not src_raw.exists():
            if sm.get("sources"):
                s0 = sm["sources"][0]
                picked_v2 = s0
                if s0.get("warped_audio_path") and src_proj.path(s0["warped_audio_path"]).exists():
                    src_warped = src_proj.path(s0["warped_audio_path"])
                if s0.get("file_path") and src_proj.path(s0["file_path"]).exists():
                    src_raw = src_proj.path(s0["file_path"])
    if not src_warped.exists() and (src_raw is None or not src_raw.exists()):
        raise HTTPException(400, f"Project '{src_pid}' has no usable audio file.")

    raw_dest = src_dir / f"source{(src_raw or src_warped).suffix.lower() or '.wav'}"
    p._link_or_copy(src_raw if (src_raw and src_raw.exists()) else src_warped, raw_dest)
    warped_dest = src_dir / "warped.wav"
    p._link_or_copy(src_warped if src_warped.exists() else raw_dest, warped_dest)

    # Reuse existing stems if present
    stems_map: dict[str, str] = {}
    out_stems_dir = p.path("stems", source_id)
    found_stems: dict[str, Path] = {}
    if picked_v2 is not None and (picked_v2.get("stems") or {}):
        for sname, rel in (picked_v2.get("stems") or {}).items():
            if sname == "model":
                continue
            cand = src_proj.path(rel)
            if cand.exists():
                found_stems[sname] = cand
    if not found_stems:
        legacy_stems_dir = src_proj.path("stems")
        for sname in stems_mod.STEMS:
            cand = legacy_stems_dir / f"{sname}.wav"
            if cand.exists():
                found_stems[sname] = cand
    if found_stems:
        out_stems_dir.mkdir(parents=True, exist_ok=True)
        model_label = (picked_v2.get("stems") or {}).get("model") if picked_v2 else None
        stems_map["model"] = str(model_label or so.get("stems_quality") or "cached")
        for sname, fpath in found_stems.items():
            dest_wav = out_stems_dir / f"{sname}.wav"
            p._link_or_copy(fpath, dest_wav)
            stems_map[sname] = str(dest_wav.relative_to(p.dir))

    if picked_v2 is not None:
        bpm = float(picked_v2.get("original_bpm") or so.get("bpm") or p.meta["master"]["bpm"])
        key = picked_v2.get("original_key") or so.get("key")
        label = picked_v2.get("label") or sm.get("name") or src_pid
        downbeats = picked_v2.get("downbeats") or []
        beat_engine = picked_v2.get("beat_engine") or "cached"
        sections_out = picked_v2.get("sections") or []
    else:
        bpm = float(so.get("bpm") or sg.get("bpm") or (sm.get("master") or {}).get("bpm") or sa.get("bpm_grid") or p.meta["master"]["bpm"])
        key = so.get("key") or sg.get("key") or (sm.get("master") or {}).get("key") or ((sa.get("keys") or [{}])[0].get("camelot") if sa.get("keys") else None)
        label = sm.get("name") or src_pid
        downbeats = [round(float(d), 4) for d in (sa.get("downbeats") or [])]
        beat_engine = sa.get("beat_engine") or "cached"
        bar_sec = (60.0 / bpm) * 4.0
        sections_out = []
        for i, s in enumerate(so.get("sections") or []):
            if "start_bar" in s:
                sections_out.append(s)
            else:
                sections_out.append({
                    "id": f"sec_{i}",
                    "label": str(s.get("kind") or "section").lower(),
                    "start_bar": int(round(float(s.get("t0", 0.0)) / bar_sec)) + 1,
                    "end_bar": int(round(float(s.get("t1", 0.0)) / bar_sec)) + 1,
                    "start_sec": round(float(s.get("t0", 0.0)), 3),
                    "end_sec": round(float(s.get("t1", 0.0)), 3),
                    "energy": 0.8 if str(s.get("kind", "")).lower() in ("drop", "chorus") else 0.5,
                })

    src_obj = {
        "source_id": source_id,
        "role": role_val,
        "label": label,
        "file_path": str(raw_dest.relative_to(p.dir)),
        "beat_engine": beat_engine,
        "original_bpm": bpm,
        "original_key": key,
        "pitch_shift_semitones": 0,
        "warped_audio_path": str(warped_dest.relative_to(p.dir)),
        "downbeats": downbeats,
        "stems": stems_map,
        "sections": sections_out,
    }

    if role_val in ("primary", "donor"):
        p.meta["sources"] = [s for s in p.meta["sources"] if s.get("role") != role_val]
    p.meta["sources"].append(src_obj)
    if role_val == "primary":
        if not p.meta["master"].get("bpm_custom"):
            p.meta["master"]["bpm"] = round(bpm, 1)
        if key:
            p.meta["master"]["key"] = key
        if found_stems:
            linked = {k: p.path(v) for k, v in stems_map.items() if k != "model"}
            p._sync_primary_legacy_stems(src_obj, linked, str(stems_map.get("model") or "cached"), overwrite_waves=False)
    p.save()
    return {"source": src_obj, "master": p.meta["master"]}


@app.post("/api/projects/{pid}/sources")
def add_v2_source(
    pid: str,
    file: UploadFile | None = File(None),
    role: str = "donor",
    beat_engine: str | None = None,
    file_path: str | None = None,
    target_bpm: float | None = None,
    target_key: str | None = None,
):
    """Ingest a Track A (primary) or Track B (donor) source into project.json v2."""
    from . import settings as _settings
    from .analyze import detect_key, fit_grid, track_beats
    from .warp import warp_to_grid

    p = get(pid)
    role_val = str(role or "donor").strip().lower()
    if role_val not in ("primary", "donor", "sample"):
        raise HTTPException(400, "role must be 'primary', 'donor', or 'sample'")

    engine_val = str(beat_engine or _settings.get("beat_engine") or "auto").strip().lower()
    if engine_val not in ("auto", "phaseit", "beat_this", "librosa"):
        raise HTTPException(400, "beat_engine must be 'auto', 'phaseit', 'beat_this', or 'librosa'")

    with _v2_src_lock:
        p.ensure_v2(master_bpm=target_bpm, master_key=target_key)
        existing_ids = {s.get("source_id") for s in p.meta.get("sources", [])}
        sources_root = p.path("sources")
        if sources_root.exists():
            existing_ids |= {d.name for d in sources_root.iterdir() if d.is_dir()}
        source_id = None
        for i in range(26):
            cand = f"src_{chr(ord('a') + i)}"
            if cand not in existing_ids:
                source_id = cand
                break
        if source_id is None:
            idx = 26
            while f"src_{idx}" in existing_ids:
                idx += 1
            source_id = f"src_{idx}"
        src_dir = p.path("sources", source_id)
        src_dir.mkdir(parents=True, exist_ok=True)

    if file is not None:
        orig_name = file.filename or "source.wav"
        suffix = Path(orig_name).suffix.lower() or ".wav"
        raw_dest = src_dir / f"source{suffix}"
        with open(raw_dest, "wb") as out_f:
            shutil.copyfileobj(file.file, out_f)
        label = Path(orig_name).stem
    elif file_path:
        src_path = Path(file_path).expanduser().resolve()
        if not src_path.exists():
            raise HTTPException(404, f"Source file not found: {src_path}")
        raw_dest = src_dir / f"source{src_path.suffix.lower() or '.wav'}"
        shutil.copyfile(src_path, raw_dest)
        label = src_path.stem
    else:
        raise HTTPException(400, "Provide a multipart file upload or file_path")

    data = audio.load(raw_dest)
    wav_44k = src_dir / "source_44k.wav"
    audio.save(wav_44k, data)

    beats, downbeats, resolved_engine = track_beats(str(wav_44k), data, audio.SR, engine=engine_val)
    period, _ = fit_grid(beats) if len(beats) >= 2 else (60.0 / float(p.meta["master"]["bpm"]), 0.0)
    orig_bpm = round(60.0 / period, 3) if period > 0 else float(p.meta["master"]["bpm"])
    try:
        keys = detect_key(data, audio.SR)
        orig_key = keys[0]["camelot"] if keys else None
    except Exception:
        orig_key = None

    has_custom_bpm = bool(p.meta.get("master", {}).get("bpm_custom"))
    if target_bpm is not None:
        use_bpm = float(target_bpm)
    elif role_val == "primary" and not has_custom_bpm and orig_bpm > 0:
        use_bpm = round(float(orig_bpm), 1)
    else:
        use_bpm = float(p.meta["master"]["bpm"])
    use_key = target_key or p.meta["master"]["key"]
    bar1 = float(downbeats[0]) if len(downbeats) else (float(beats[0]) if len(beats) else 0.0)

    warp_res = warp_to_grid(data, beats, orig_bpm, use_bpm, bar1)
    warped_audio = warp_res.audio
    trim_samples = max(0, int(round(max(0.0, float(warp_res.bar1)) * audio.SR)))
    if 0 < trim_samples < len(warped_audio):
        warped_audio = warped_audio[trim_samples:]
    warped_path = src_dir / "warped.wav"
    audio.save(warped_path, warped_audio)

    src_obj = {
        "source_id": source_id,
        "role": role_val,
        "label": label,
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
    if role_val in ("primary", "donor"):
        p.meta["sources"] = [s for s in p.meta["sources"] if s.get("role") != role_val]
    p.meta["sources"].append(src_obj)
    p.meta["master"]["bpm"] = use_bpm
    if target_bpm is not None:
        p.meta["master"]["bpm_custom"] = True
    p.meta["master"]["key"] = use_key
    p.save()
    return {"source": src_obj, "master": p.meta["master"]}


@app.patch("/api/projects/{pid}/master")
def update_v2_master(pid: str, body: dict = Body(default={})):
    """Update master BPM/key/total_bars and optionally re-warp loaded v2 sources."""
    from .warp import warp_to_grid

    p = get(pid)
    p.ensure_v2()
    master = p.meta["master"]
    old_bpm = float(master.get("bpm") or 126.0)

    if "bpm" in body and body["bpm"] is not None:
        new_bpm = float(body["bpm"])
        if not (60.0 <= new_bpm <= 200.0):
            raise HTTPException(400, "BPM must be between 60 and 200.")
        master["bpm"] = round(new_bpm, 2)
        master["bpm_custom"] = True
    if body.get("key"):
        master["key"] = str(body["key"]).strip().upper()
    if body.get("total_bars") is not None:
        tb = int(body["total_bars"])
        if tb < 1:
            raise HTTPException(400, "total_bars must be >= 1.")
        master["total_bars"] = tb

    new_bpm = float(master["bpm"])
    rewarp = bool(body.get("rewarp", True))
    rewarped_sources: list[str] = []

    if rewarp and abs(new_bpm - old_bpm) >= 0.01:
        for src in p.meta.get("sources") or []:
            sid = src.get("source_id")
            if not sid:
                continue
            src_dir = p.path("sources", sid)
            raw_cand = src_dir / "source_44k.wav"
            if not raw_cand.exists() and src.get("file_path"):
                raw_cand = p.path(src["file_path"])
            if not raw_cand.exists():
                continue
            try:
                data = audio.load(raw_cand)
                orig_bpm = float(src.get("original_bpm") or old_bpm)
                dbs = src.get("downbeats") or []
                bar1 = float(dbs[0]) if dbs else 0.0
                # Re-warp audio using uniform beat spacing at orig_bpm if beat list isn't persisted
                dur = len(data) / float(audio.SR)
                step = 60.0 / max(orig_bpm, 1.0)
                beats = np.arange(bar1, dur, step, dtype=float)
                if len(beats) >= 2:
                    wr = warp_to_grid(data, beats, orig_bpm, new_bpm, bar1)
                    warped_path = src_dir / "warped.wav"
                    audio.save(warped_path, wr.audio)
                    src["warped_audio_path"] = str(warped_path.relative_to(p.dir))
                    rewarped_sources.append(sid)
            except Exception as e:
                log.warning("Re-warp failed for %s: %s", sid, e)

            # Time-stretch existing cached stems proportionally to keep them aligned
            stems_map = src.get("stems") or {}
            stem_ratio = new_bpm / old_bpm if old_bpm > 0 else 1.0
            if stems_map and abs(stem_ratio - 1.0) >= 0.001:
                try:
                    import pyrubberband as pyrb
                    for k, rel in list(stems_map.items()):
                        if k == "model":
                            continue
                        fp = p.path(rel)
                        if fp.exists():
                            y, sr = sf.read(str(fp), dtype="float32", always_2d=True)
                            stretched = pyrb.time_stretch(y, sr, stem_ratio)
                            sf.write(str(fp), stretched, sr, subtype="FLOAT")
                except Exception as e:
                    log.warning("Stem stretch skipped for %s: %s", sid, e)

        if isinstance(p.meta.get("out"), dict):
            p.meta["out"]["bpm"] = new_bpm
            if body.get("key"):
                p.meta["out"]["key"] = master["key"]

    p.save()
    return {**p.summary(), "rewarped_sources": rewarped_sources}


def _prep_one_source(
    pid: str,
    source_id: str,
    quality: str,
    force: bool,
    snap_bars: int,
    progress=lambda pr, msg: None,
) -> tuple[dict, bool]:
    """Prep one source (stems + sections + optional highlights). Thread-safe for parallel Modal runs."""
    from . import audio_intel, heavy, sections as sections_mod, settings as _settings
    from .project import _OPEN_LOCK

    proj = get(pid)
    src = proj.get_source(source_id)
    warped = proj.path(src["warped_audio_path"])
    bpm = float(proj.meta["master"]["bpm"])
    beats_per_bar = int(proj.meta["master"].get("time_signature", [4, 4])[0])

    # Stems: bypasses heavy.LOCK automatically for remote Modal calls (fission_cloud / inst)
    stem_map, cached = proj.split_source_stems(
        source_id=source_id,
        quality=quality,
        force=force,
        progress=lambda pr, msg: progress(0.05 + float(pr) * 0.75, msg),
    )

    # Local section detection always acquires heavy.LOCK
    with heavy.LOCK:
        progress(0.84, f"Detecting sections · {src.get('label', source_id)}")
        try:
            secs = sections_mod.detect_sections(
                wav_path=warped,
                bpm=bpm,
                downbeats=src.get("downbeats"),
                beats_per_bar=beats_per_bar,
                snap_bars=snap_bars,
            )
        except Exception as e:
            log.warning("allin1 detect_sections failed (%s); falling back to built-in sections.detect", e)
            y, sr = sf.read(str(warped), always_2d=False)
            raw_secs = sections_mod.detect(y, sr, bpm=bpm, bar1=0.0)
            bar_sec = (60.0 / bpm) * beats_per_bar
            secs = [
                {
                    "id": f"sec_{i}",
                    "label": str(s["kind"]).lower(),
                    "start_bar": int(round(s["t0"] / bar_sec)) + 1,
                    "end_bar": int(round(s["t1"] / bar_sec)) + 1,
                    "start_sec": round(float(s["t0"]), 3),
                    "end_sec": round(float(s["t1"]), 3),
                    "energy": 0.5,
                }
                for i, s in enumerate(raw_secs)
            ]

    highlights = None
    api_key = _settings.get_gemini_api_key()
    if api_key:
        progress(0.92, f"Listening for hooks & spoken word · {src.get('label', source_id)}")
        try:
            model = str(_settings.get("gemini_model") or "gemini-3.5-flash-lite")
            with _OPEN_LOCK:
                src_snapshot = dict(proj.get_source(source_id))
            highlights = audio_intel.analyze_source_highlights(
                source=src_snapshot,
                project_dir=proj.dir,
                bpm=bpm,
                api_key=api_key,
                model=model,
                beats_per_bar=beats_per_bar,
            )
        except Exception as e:
            log.warning("audio_intel highlight detection skipped for %s: %s", source_id, e)

    with _OPEN_LOCK:
        target = proj.get_source(source_id)
        target["sections"] = secs
        if highlights is not None:
            target["highlights"] = highlights
        else:
            target.setdefault("highlights", [])
        proj.save()
        out_src = dict(target)

    progress(1.0, f"Ready · {out_src.get('label', source_id)}")
    return out_src, cached


@app.post("/api/projects/{pid}/prep-all")
def prep_all_v2_sources(pid: str, body: dict = Body(default={})):
    """Prep all unprepped sources in a project; runs Track A & B in parallel on Modal."""
    from concurrent.futures import ThreadPoolExecutor

    p = get(pid)
    quality = str((body or {}).get("quality") or "fission_cloud").strip().lower()
    if quality not in ("fast", "clean", "demucs", "demucs_ft", "inst", "fission_cloud"):
        raise HTTPException(400, "quality must be 'demucs', 'demucs_ft', 'fast', 'clean', 'fission_cloud', or 'inst'")
    force = bool((body or {}).get("force", False))
    snap_bars = int((body or {}).get("snap_bars") or 4)

    quality_models = {
        "demucs": "htdemucs",
        "demucs_ft": "htdemucs_ft",
        "fast": "v1-Small",
        "clean": "v1-Large",
        "fission_cloud": "v1-Large (Modal)",
        "inst": "deformer",
    }
    want_model = quality_models.get(quality, quality)
    sources = list(p.meta.get("sources") or [])
    todo = []
    for s in sources:
        sid = s.get("source_id")
        if not sid:
            continue
        stem_keys = [k for k in (s.get("stems") or {}).keys() if k != "model"]
        cur_model = (s.get("stems") or {}).get("model") or ""
        has_secs = len(s.get("sections") or []) > 0
        if force or not stem_keys or not has_secs or cur_model != want_model:
            todo.append(sid)

    if not todo:
        return {"job": None, "already_ready": True, "count": 0}

    is_remote = quality in ("fission_cloud", "inst")

    def _run_all(progress=lambda pr, msg: None):
        results = []
        done_count = 0
        lock = threading.Lock()

        def _prog(sid: str):
            def _inner(pr: float, msg: str):
                progress(min(0.99, (done_count + float(pr)) / max(1, len(todo))), msg)
            return _inner

        if is_remote and len(todo) > 1:
            progress(0.02, "Splitting Track A & Track B in parallel on Modal…")
            with ThreadPoolExecutor(max_workers=2) as ex:
                futs = [
                    ex.submit(_prep_one_source, pid, sid, quality, force, snap_bars, _prog(sid))
                    for sid in todo
                ]
                for fut in futs:
                    src_out, cached = fut.result()
                    with lock:
                        done_count += 1
                    results.append({"source_id": src_out["source_id"], "cached": cached})
        else:
            for sid in todo:
                src_out, cached = _prep_one_source(pid, sid, quality, force, snap_bars, _prog(sid))
                done_count += 1
                results.append({"source_id": src_out["source_id"], "cached": cached})

        progress(1.0, f"Ready · prepped {len(results)} source(s)")
        return {"results": results, "parallel": is_remote and len(todo) > 1}

    return {"job": job(_run_all), "count": len(todo), "parallel": is_remote and len(todo) > 1}


@app.post("/api/projects/{pid}/sources/{source_id}/prep")
def prep_v2_source(pid: str, source_id: str, body: dict = Body(default={})):
    """Run stem separation + section detection in a background job with live progress."""
    p = get(pid)
    try:
        p.get_source(source_id)
    except KeyError:
        raise HTTPException(404, f"No source '{source_id}'")

    quality = str((body or {}).get("quality") or "demucs").strip().lower()
    if quality not in ("fast", "clean", "demucs", "demucs_ft", "inst", "fission_cloud"):
        raise HTTPException(400, "quality must be 'demucs', 'demucs_ft', 'fast', 'clean', 'fission_cloud', or 'inst'")
    force = bool((body or {}).get("force", False))
    snap_bars = int((body or {}).get("snap_bars") or 4)

    def _run_prep(progress=lambda pr, msg: None):
        src_out, cached = _prep_one_source(pid, source_id, quality, force, snap_bars, progress)
        return {"source": src_out, "stems_cached": cached}

    return {"job": job(_run_prep)}


@app.post("/api/projects/{pid}/export-als")
def export_v2_als(pid: str, body: dict = Body(default={})):
    """Export project.json v2 to projects/{pid}/exports/{pid}_remix.als."""
    from . import ableton_export

    p = get(pid)
    try:
        tpl_path = _resolve_template_als((body or {}).get("template_als_path"))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))

    out_path = p.path("exports", f"{pid}_remix.als")
    try:
        res = ableton_export.export_als(p.meta_path, tpl_path, out_path)
    except Exception as e:
        raise HTTPException(400, f"ALS export failed: {e}")
    return {"output_als_path": str(res), "template_als_path": str(tpl_path)}


@app.post("/api/projects/{pid}/remix-generate")
def remix_generate(pid: str, body: dict = Body(default={})):
    """Generate a v2 arrangement via Gemini API and optionally export an Ableton .als."""
    from . import ableton_export, remix_ai, settings as _settings

    p = get(pid)
    sources = p.meta.get("sources") or []
    prepped = [s for s in sources if (s.get("stems") and len([k for k in s["stems"] if k != "model"]) > 0)]
    if not prepped:
        raise HTTPException(400, "At least one source must have stems prepped before generating a remix.")

    api_key = _settings.get_gemini_api_key()
    if not api_key:
        raise HTTPException(
            400,
            "GEMINI_API_KEY is not configured. Export GEMINI_API_KEY in your shell or save it in Settings.",
        )

    prompt = str((body or {}).get("prompt") or "").strip()
    if not prompt:
        raise HTTPException(400, "Provide a remix prompt.")

    model = str((body or {}).get("model") or _settings.get("gemini_model") or "gemini-3.5-flash")
    auto_export = bool((body or {}).get("auto_export", True))

    try:
        arrangement = remix_ai.generate_arrangement(p.meta, prompt, api_key=api_key, model=model, project_dir=p.dir)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Gemini generation failed: {e}")

    p.ensure_v2()
    p.meta["arrangement"] = arrangement
    p.save()

    als_path_str: str | None = None
    if auto_export:
        try:
            tpl_path = _resolve_template_als((body or {}).get("template_als_path"))
            out_path = p.path("exports", f"{pid}_remix.als")
            als_path_str = str(ableton_export.export_als(p.meta_path, tpl_path, out_path))
        except FileNotFoundError:
            log.warning("Auto-export skipped: Ableton template not found.")

    lanes = arrangement.get("lanes") or []
    clip_count = sum(len(l.get("clips") or []) for l in lanes)
    return {
        "arrangement": arrangement,
        "lane_count": len(lanes),
        "clip_count": clip_count,
        "als_path": als_path_str,
    }


@app.patch("/api/projects/{pid}/samples/{sid}/remix")
def toggle_sample_for_remix(pid: str, sid: str, body: dict = Body(default={})):
    """Toggle include_in_remix flag on a Sampler chop so Remix AI pins it in arrangements."""
    p = get(pid)
    samples = p.samples()
    if sid not in samples:
        raise HTTPException(404, f"No sample '{sid}'")
    sm = samples[sid]
    include = bool((body or {}).get("include_in_remix", not bool(sm.get("include_in_remix"))))
    sm["include_in_remix"] = include
    if include:
        primary = next((s for s in (p.meta.get("sources") or []) if s.get("role") == "primary"), None)
        bpm = float((p.meta.get("master") or {}).get("bpm") or (p.meta.get("out") or {}).get("bpm") or 126.0)
        bar_sec = (60.0 / max(bpm, 1.0)) * 4.0
        sm["source_id"] = (body or {}).get("source_id") or sm.get("source_id") or (primary["source_id"] if primary else None)
        sm["stem"] = (body or {}).get("stem") or sm.get("stem") or sm.get("lane") or "vocals"
        if sm.get("t0") is not None:
            sm["start_bar"] = max(1, int(round(float(sm["t0"]) / bar_sec)) + 1)
        if sm.get("t1") is not None:
            sm["end_bar"] = max(int(sm.get("start_bar") or 1) + 1, int(round(float(sm["t1"]) / bar_sec)) + 1)
    p.save()
    return {"sample": sm}


@app.post("/api/projects/{pid}/open-als")
def open_v2_als(pid: str, body: dict = Body(default={})):
    """Reveal (or open) the exported .als file on macOS."""
    import subprocess

    p = get(pid)
    als_path = p.path("exports", f"{pid}_remix.als")
    if not als_path.exists():
        raise HTTPException(404, f"No exported .als found at {als_path}. Run Export to Ableton first.")
    mode = str((body or {}).get("mode") or "reveal")
    cmd = ["open", str(als_path)] if mode == "open" else ["open", "-R", str(als_path)]
    subprocess.Popen(cmd)
    return {"ok": True, "path": str(als_path), "mode": mode}


# ------------------------------------------------------------------ web
@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.exception_handler(Exception)
async def oops(request, exc):
    log.error(traceback.format_exc())
    return JSONResponse({"detail": str(exc)}, status_code=500)
