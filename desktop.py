"""The AnyGPU desktop app: the same app window as start.sh, in a window of its own, with nothing to install.

    python desktop.py                 try it without packaging it
    pyinstaller desktop.spec          make AnyGPU.app or the Windows folder (mac-app.sh and .github/workflows/app.yml do this)

Mac and Windows get a real window. Anywhere else, or if that fails, it opens in the browser.
"""

from __future__ import annotations

import json
import os
import runpy
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from typing import TextIO

RUN_SCRIPT = "--anygpu-run-script"  # the same words as in host/workers.py
WINDOW = "--anygpu-window"
WINDOWS = sys.platform == "win32"


def run_script(path: str) -> None:
    """A borrowed Python job, when this computer has no Python of its own. We're already inside the sandbox here."""
    for stream in (sys.stdout, sys.stderr):
        if stream:  # a Windows program without a console may have none
            stream.reconfigure(line_buffering=True)  # type: ignore[union-attr]
    sys.argv = [path]
    sys.path.insert(0, os.path.dirname(path))
    runpy.run_path(path, run_name="__main__")


def already_open(port: int) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return json.load(opener.open(f"http://127.0.0.1:{port}/health", timeout=1)).get("app") == "anygpu"
    except (OSError, ValueError):
        return False


def pick_port(wanted: int) -> int:
    for port in (wanted, 0):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
                return probe.getsockname()[1]
            except OSError:
                continue
    raise OSError("no free port")


def main() -> None:
    write_to_log()
    wanted = int(os.environ.get("ANYGPU_PORT", "8765"))
    server = thread = None
    if already_open(wanted):  # a second copy, or start.sh: show that one, instead of lending this computer twice
        port = wanted
    else:
        import uvicorn

        from host.daemon import CONFIG_PATH
        from ui.server import create_app

        port = pick_port(wanted)
        app = create_app(relay_url=os.environ.get("ANYGPU_RELAY"), relay_port=int(os.environ.get("ANYGPU_RELAY_PORT", "8766")),
                         wifi_port=int(os.environ.get("ANYGPU_WIFI_PORT", "8767")), config_path=CONFIG_PATH)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started and thread.is_alive():
            time.sleep(0.05)
        if not server.started:
            raise SystemExit("AnyGPU couldn't start.")

    url = f"http://localhost:{port}/"
    try:
        show(url, ours=server is not None)
    finally:
        if server and thread:  # say goodbye properly: stops borrowed work and deletes its folders
            server.should_exit = True
            thread.join(timeout=8)


def show(url: str, ours: bool) -> None:
    """The app, until the person quits it. If its window can't open, the same page opens in the browser."""
    problem = separate_window(url, ours) if WINDOWS else window(url, ours)
    if not problem:
        return
    note(f"{problem}. Using the browser instead of a window.")
    webbrowser.open(url)
    print(f"AnyGPU is running at {url}  (press Ctrl+C to stop)")
    if ours:
        wait_to_quit()


def window(url: str, ours: bool) -> str:
    """Shows the window until it's closed. Returns what went wrong, or nothing."""
    try:
        import webview

        if sys.platform == "win32":
            from webview.platforms.winforms import is_chromium
            if not is_chromium:  # it would use Internet Explorer, which can't show our page
                return "This PC has no WebView2 for the window"
        webview.settings["ALLOW_DOWNLOADS"] = True  # finished renders are saved through the page
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        window = webview.create_window("AnyGPU", url, width=1240, height=860, min_size=(380, 560), text_select=True, confirm_close=ours)
        check = None
        if os.environ.get("ANYGPU_TEST_WINDOW"):  # the build's own check: draw the page, say so, and close
            def check() -> None:
                time.sleep(float(os.environ["ANYGPU_TEST_WINDOW"]))
                print("WINDOW", window.evaluate_js("document.title + ' ' + document.getElementById('code').textContent"), flush=True)
                window.confirm_close = False
                window.destroy()
        webview.start(check, private_mode=False, storage_path=None, localization={
            "global.quitConfirmation": "Quit AnyGPU? Anyone using this computer will be disconnected.",
            "global.quit": "Quit", "global.cancel": "Keep Running", "global.ok": "Quit"})
    except Exception as error:
        return f"The window didn't open: {type(error).__name__}: {error}"
    return "" if window.events.shown.is_set() else "The window didn't open"


def separate_window(url: str, ours: bool) -> str:
    """On Windows, a window that fails kills the program it's in. So it gets its own, and borrowed work goes on without it."""
    app = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(__file__)]
    code = subprocess.call([*app, WINDOW, url, "ours" if ours else "theirs"])
    return f"The window stopped (code {code})" if code else ""


def wait_to_quit() -> None:
    """There's no window to close, so on Windows a small box quits the app. In a terminal, it's Ctrl+C."""
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import ctypes

        box = ctypes.windll.user32.MessageBoxW
        while box(None, "AnyGPU is open in your browser. Leave this box here while you use it.\n\nTo quit AnyGPU, click OK.", "AnyGPU", 0x40):
            if box(None, "Quit AnyGPU? Anyone using this computer will be disconnected.", "AnyGPU", 0x4 | 0x20 | 0x100) == 6:  # Yes
                return
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def open_log() -> TextIO:
    """desktop.log, beside the settings: what to ask for when somebody says the app doesn't open."""
    from host.daemon import CONFIG_PATH

    path = CONFIG_PATH.parent / "desktop.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 1_000_000:
            path.unlink()
        return open(path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return open(os.devnull, "w", encoding="utf-8")


def write_to_log() -> None:
    """A Windows program opened with a double-click has nowhere to print, and libraries that try to would crash it."""
    if sys.stdout is None or sys.stderr is None:
        log = open_log()
        sys.stdout, sys.stderr = sys.stdout or log, sys.stderr or log


def note(text: str) -> None:
    with open_log() as log:
        log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == RUN_SCRIPT:
        run_script(sys.argv[2])
    elif len(sys.argv) == 4 and sys.argv[1] == WINDOW:
        write_to_log()
        problem = window(sys.argv[2], ours=sys.argv[3] == "ours")
        if problem:
            note(problem)
        os._exit(3 if problem else 0)  # at once: a slip while Python tidies up mustn't look like a failed window
    else:
        main()
