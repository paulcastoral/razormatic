"""razormatic command line.

  razormatic                 open the app in your browser
  razormatic analyze FILE    print tempo, bar 1, drift and key
  razormatic warp FILE       write FILE (Razor grid).wav warped to a fixed grid
  razormatic stems FILE      split FILE into drums / bass / vocals / other
"""
from __future__ import annotations

import argparse
import json
import logging
import threading
import webbrowser
from pathlib import Path


def _cmd_app(args):
    import uvicorn

    url = f"http://127.0.0.1:{args.port}"
    print(f"Razormatic is running at {url}  (Ctrl-C to quit)")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run("razormatic.server:app", host="127.0.0.1", port=args.port, log_level="warning")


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
    files = separate(Path(args.file), out, progress=_progress)
    for k, v in files.items():
        print(f"  {k:<7} {v}")


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(prog="razormatic", description="Rework machine for songs.")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("app", help="open the app (default)")
    a.add_argument("--port", type=int, default=8765)
    a.add_argument("--no-browser", action="store_true")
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
    d = sub.add_parser("stems", help="split into 4 stems")
    d.add_argument("file")
    d.add_argument("--out")
    d.set_defaults(fn=_cmd_stems)
    args = ap.parse_args(argv)
    if not args.cmd:
        args = ap.parse_args(["app"] + (argv or []))
    args.fn(args)


if __name__ == "__main__":
    main()
