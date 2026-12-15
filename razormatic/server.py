"""Local web app: the browser is the screen, Python does the audio."""
from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import traceback
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import stems as stems_mod
from .player import Player
from .project import Project
from .warp import have_rubberband

log = logging.getLogger("razormatic")
WEB = Path(__file__).parent / "web"

app = FastAPI(title="Razormatic")
JOBS: dict[str, dict] = {}
_player: Player | None = None


def player() -> Player:
    global _player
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
    return {"rubberband": have_rubberband(), "demucs": stems_mod.available(), "player": player().status()}


@app.get("/api/projects")
def projects():
    return Project.all()


@app.post("/api/projects")
async def create(file: UploadFile = File(...)):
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
    for k in ("bpm", "bar1", "key", "mode"):
        if k in body:
            g[k] = body[k]
    p.save()
    if player().loaded == f"{pid}:source":
        player().set(grid=(g["bpm"], g["bar1"]))
    return g


@app.post("/api/projects/{pid}/process")
def process(pid: str, body: dict | None = None):
    p = get(pid)
    do_stems = (body or {}).get("stems", True)
    return {"job": job(lambda progress: p.run_process(do_stems, progress) or p.id)}


@app.post("/api/projects/{pid}/render")
def render(pid: str, body: dict | None = None):
    p = get(pid)
    lanes = (body or {}).get("lanes", {})
    return {"job": job(lambda progress: str(p.render(lanes, progress)))}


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
    return FileResponse(f)


# ------------------------------------------------------------------ player
@app.post("/api/player/load")
def player_load(body: dict):
    p = get(body["project"])
    which = body.get("which", "source")
    if which == "source":
        files = {"source": p.playback_source()}
        g = p.meta["grid"]
        grid = (g["bpm"], g["bar1"])
    else:
        files = p.lane_files()
        o = p.meta["out"]
        grid = (o["bpm"], o["bar1"])
    player().load(f"{p.id}:{which}", files, grid)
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
