"""razormatic command line.

  razormatic                 open the app in its own window (--browser: a browser tab)
  razormatic analyze FILE    print tempo, bar 1, drift and key
  razormatic warp FILE       write FILE (Razor grid).wav warped to a fixed grid
  razormatic stems FILE      split FILE into drums / bass / vocals / other
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import webbrowser
from pathlib import Path


def _cmd_app(args):
    import uvicorn

    running = _is_razormatic(args.port)
    if not running:
        port = _free_port(args.port)
        if port != args.port:
            print(f"Another program has port {args.port}, so using {port}")
            args.port = port
    url = f"http://127.0.0.1:{args.port}"
    if running:                             # already open: another view of it, not a second copy
        print(f"Razormatic is already running at {url}, so this opens that one (quit it first to load an update)")
        if not args.no_browser:
            webbrowser.open(url)
        return
    from . import sampler
    warm = threading.Timer(3, sampler.free_pyin)      # ready before the first Keep
    warm.daemon = True
    warm.start()
    if args.no_browser or args.browser or not _have_window():
        print(f"Razormatic is running at {url}  (Ctrl-C to quit)")
        if not args.no_browser:
            threading.Timer(1.2, lambda: webbrowser.open(url)).start()
        uvicorn.run("razormatic.server:app", host="127.0.0.1", port=args.port, log_level="warning")
        return
    _run_window(url, args.port)


def _is_razormatic(port: int) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=3) as r:
            return "rubberband" in json.load(r)
    except Exception:
        return False


def _free_port(port: int) -> int:
    """This port, or the next free one: otherwise the window would open on whatever already has it."""
    import socket
    for p in range(port, port + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return port


def _have_window() -> bool:
    try:
        import webview  # noqa: F401  (pywebview)
        return True
    except ImportError:
        return False


def _run_window(url: str, port: int) -> None:
    """Razormatic in its own Mac window (no tabs, no address bar): the server runs alongside,
    and closing the window quits."""
    import os
    import socket
    import time

    import uvicorn
    import webview

    server = uvicorn.Server(uvicorn.Config("razormatic.server:app", host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True, name="razormatic-server").start()
    for _ in range(150):                    # wait for the server (up to ~15 s on a cold start)
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    print(f"Razormatic is open in its own window (also at {url}). Close the window to quit.")
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True      # the stem / export download links
    except Exception:
        pass
    webview.create_window("Razormatic", url, width=1480, height=920, min_size=(1100, 680),
                          background_color="#0b0b0c", text_select=False)
    webview.start()
    server.should_exit = True
    os._exit(0)                             # the player and job threads go with the window


def _progress(p, m):
    print(f"  {int(p * 100):3d}%  {m}", flush=True)


def _cmd_analyze(args):
    from . import audio
    from .analyze import analyze

    data = audio.load(args.file)
    a = analyze(args.file, data, progress=_progress)
    d = a.to_dict()
    if args.json:
        print(json.dumps(d, indent=1))
        return
    print(f"\n{Path(args.file).name}")
    print(f"  beats       {len(a.beats)} via {a.beat_engine}")
    print(f"  tempo       {a.bpm_detected:.3f} BPM detected -> grid {a.bpm_grid}")
    print(f"  bar 1       {a.bar1:.3f} s")
    print(f"  drift       up to ±{a.drift_max:.2f} BPM per bar")
    for k in a.keys:
        print(f"  key         {k['camelot']:>3}  {k['name']:<10} {k['confidence']*100:.0f}%")


def _cmd_warp(args):
    from . import audio
    from .analyze import analyze
    from .warp import warp_to_grid

    data = audio.load(args.file)
    a = analyze(args.file, data, progress=_progress)
    bpm = args.bpm or a.bpm_grid
    r = warp_to_grid(data, a.beats, a.bpm_detected, bpm, a.bar1)
    out = Path(args.out or Path(args.file).with_name(Path(args.file).stem + " (Razor grid).wav"))
    audio.save(out, r.audio)
    print(f"\nWrote {out}\n  {bpm} BPM, bar 1 at {r.bar1:.3f} s, warped with {r.engine}")


def _cmd_stems(args):
    from .stems import separate

    out = Path(args.out or Path(args.file).with_name(Path(args.file).stem + " stems"))
    files = separate(Path(args.file), out, progress=_progress, quality=args.quality)
    for k, v in files.items():
        print(f"  {k:<7} {v}")


def _cmd_mcp(_args):
    from .mcp_server import serve_stdio
    serve_stdio()


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(prog="razormatic", description="Rework machine for songs.")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("app", help="open the app (default)")
    a.add_argument("--port", type=int, default=8765)
    a.add_argument("--no-browser", action="store_true", help="just run the server")
    a.add_argument("--browser", action="store_true", help="open in a browser tab instead of its own window")
    a.set_defaults(fn=_cmd_app)
    b = sub.add_parser("analyze", help="tempo, bar 1, drift and key")
    b.add_argument("file")
    b.add_argument("--json", action="store_true")
    b.set_defaults(fn=_cmd_analyze)
    c = sub.add_parser("warp", help="warp to a fixed grid")
    c.add_argument("file")
    c.add_argument("--bpm", type=float)
    c.add_argument("--out")
    c.set_defaults(fn=_cmd_warp)
    d = sub.add_parser("stems", help="split into stems (Stem Fission by default)")
    d.add_argument("file")
    d.add_argument("--out")
    d.add_argument("--quality", default="fast",
                   choices=("fast", "clean", "demucs", "demucs_ft", "six", "inst"),
                   help="fast=Stem Fission Small (default), clean=Stem Fission Large, demucs/demucs_ft=Demucs, six=6-stem, inst=DeFormer")
    d.set_defaults(fn=_cmd_stems)
    e = sub.add_parser("mcp", help="run the Razormatic MCP server over stdio")
    e.set_defaults(fn=_cmd_mcp)
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help"):
        argv = ["app"] + argv              # `razormatic --browser` is `razormatic app --browser`
    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
