"""The AnyGPU desktop app: the same app window as start.sh, in a window of its own, with nothing to install.

    python desktop.py                 try it without packaging it
    pyinstaller desktop.spec          make AnyGPU.app or the Windows folder (mac-app.sh and .gitlab-ci.yml do this)

Mac and Windows get a real window. Anywhere else, or if that fails, it opens in the browser.
"""

from __future__ import annotations

import json
import os
import runpy
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

RUN_SCRIPT = "--anygpu-run-script"  # the same words as in host/workers.py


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
    try:
        import webview
    except ImportError:
        webview = None
    if webview is None:
        webbrowser.open(url)
        print(f"AnyGPU is running at {url}  (press Ctrl+C to stop)")
        try:
            while ours:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return
    webview.settings["ALLOW_DOWNLOADS"] = True  # finished renders are saved through the page
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    window = webview.create_window("AnyGPU", url, width=1240, height=860, min_size=(380, 560), text_select=True, confirm_close=ours)
    if os.environ.get("ANYGPU_TEST_WINDOW"):  # the build's own check: draw the page, say so, and close
        def check() -> None:
            time.sleep(float(os.environ["ANYGPU_TEST_WINDOW"]))
            print("WINDOW", window.evaluate_js("document.title + ' ' + document.getElementById('code').textContent"), flush=True)
            window.confirm_close = False
            window.destroy()
        webview.start(check)
        return
    webview.start(private_mode=False, storage_path=None, localization={
        "global.quitConfirmation": "Quit AnyGPU? Anyone using this computer will be disconnected.",
        "global.quit": "Quit", "global.cancel": "Keep Running", "global.ok": "Quit"})


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == RUN_SCRIPT:
        run_script(sys.argv[2])
    else:
        main()
