"""Standalone frameless floating desktop launcher for Razormatic (macOS WKWebView).

Starts the local FastAPI/Uvicorn server on a daemon thread, redirects logs to
~/.razormatic/server.log, and opens a frameless, resizable, draggable, always-on-top
pywebview window with a tiny Pin/Close JS bridge.
"""
from __future__ import annotations

import logging
import os
import socket
import sys
import threading
import time
from pathlib import Path

LOG_DIR = Path.home() / ".razormatic"
LOG_FILE = LOG_DIR / "server.log"


def _redirect_logs() -> None:
    """Redirect stdout/stderr to ~/.razormatic/server.log when no TTY is attached."""
    if sys.stdout is not None and sys.stdout.isatty():
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_f = open(LOG_FILE, "a", encoding="utf-8", buffering=1)
    sys.stdout = log_f
    sys.stderr = log_f


def _free_port(start: int = 8765) -> int:
    for p in range(start, start + 20):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return start


class WindowAPI:
    """Minimal JS bridge exposed as window.pywebview.api."""

    def __init__(self) -> None:
        self._window = None
        self._server = None
        self._on_top = False

    def attach(self, window, server) -> None:
        self._window = window
        self._server = server

    def is_on_top(self) -> bool:
        return bool(self._on_top)

    def toggle_on_top(self) -> bool:
        self._on_top = not self._on_top
        if self._window is not None:
            try:
                self._window.on_top = self._on_top
            except Exception:
                pass
        return bool(self._on_top)

    def close(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._window is not None:
            try:
                self._window.destroy()
            except Exception:
                pass


def launch(port: int = 8765, url: str | None = None, start_server: bool = True) -> None:
    """Launch Razormatic in a frameless, floating, resizable WKWebView window."""
    import uvicorn
    import webview

    _redirect_logs()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    server = None
    if start_server:
        if url is None:
            port = _free_port(port)
            url = f"http://127.0.0.1:{port}"
        server = uvicorn.Server(
            uvicorn.Config("razormatic.server:app", host="127.0.0.1", port=port, log_level="warning")
        )
        threading.Thread(target=server.run, daemon=True, name="razormatic-server").start()
        for _ in range(150):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)

    if url is None:
        url = f"http://127.0.0.1:{port}"

    try:
        webview.settings["ALLOW_DOWNLOADS"] = True
    except Exception:
        pass

    api = WindowAPI()
    win = webview.create_window(
        "Razormatic",
        url,
        frameless=True,
        easy_drag=False,
        resizable=True,
        on_top=False,
        width=1280,
        height=820,
        min_size=(960, 620),
        background_color="#0b0b0c",
        text_select=False,
        js_api=api,
    )
    api.attach(win, server)

    def _on_closed():
        if server is not None:
            server.should_exit = True

    try:
        win.events.closed += _on_closed
    except Exception:
        pass

    webview.start()
    if server is not None:
        server.should_exit = True
    os._exit(0)


if __name__ == "__main__":
    launch()
