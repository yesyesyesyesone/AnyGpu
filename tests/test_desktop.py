"""The desktop app keeps running, in the browser, when its own window can't open.

On Windows a window that fails kills the program it's in, and no try/except sees it. A stand-in for the window library does the same here."""

import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from tests.fakes import free_port

ROOT = Path(__file__).parent.parent
FAKE_WEBVIEW = """
import os, types
settings = {}
shown = types.SimpleNamespace(is_set=lambda: HOW == "closed")
def create_window(*a, **k): return types.SimpleNamespace(events=types.SimpleNamespace(shown=shown))
def start(*a, **k):
    if HOW == "killed": os._exit(134)
    if HOW == "error": raise RuntimeError("no screen")
"""
START = """
import sys, webbrowser, desktop
desktop.WINDOWS = {windows}
webbrowser.open = lambda url: print("BROWSER", url, flush=True)
sys.argv = ["desktop.py"]
desktop.main()
print("QUIT", flush=True)
"""


@pytest.fixture
def start(tmp_path):
    started = []

    def run(how: str, windows: bool):
        (tmp_path / "webview.py").write_text(f"HOW = {how!r}\n{FAKE_WEBVIEW}")
        ports = {name: str(free_port()) for name in ("ANYGPU_PORT", "ANYGPU_RELAY_PORT", "ANYGPU_WIFI_PORT")}
        env = {**os.environ, **ports, "ANYGPU_CONFIG": str(tmp_path / "config.json"), "PYTHONPATH": f"{tmp_path}{os.pathsep}{ROOT}"}
        app = subprocess.Popen([sys.executable, "-c", START.format(windows=windows)], cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
        started.append(app)
        return app, f"http://localhost:{ports['ANYGPU_PORT']}/"

    yield run
    for app in started:
        app.kill()
        app.wait()
        app.stdout.close()


@pytest.mark.parametrize("how, windows", [("killed", True), ("error", True), ("error", False)])
def test_when_the_window_fails_the_app_keeps_running_in_the_browser(start, tmp_path, how, windows):
    app, url = start(how, windows)
    line = next((line for line in app.stdout if line.startswith(("BROWSER", "QUIT"))), "the whole app died")
    assert line.strip() == f"BROWSER {url}"
    assert json.load(urllib.request.urlopen(url + "health", timeout=5))["app"] == "anygpu"
    assert app.poll() is None
    assert "window" in (tmp_path / "desktop.log").read_text()  # says why


@pytest.mark.parametrize("windows", [True, False])
def test_closing_the_window_quits_the_app(start, windows):
    app, _ = start("closed", windows)
    said = app.communicate(timeout=30)[0]
    assert "QUIT" in said and "BROWSER" not in said and app.returncode == 0


DOUBLE_CLICK = """
import sys, urllib.request, desktop
said = open({said!r}, "w", buffering=1)
sys.stdout = sys.stderr = sys.__stdout__ = sys.__stderr__ = None
desktop.WINDOWS = False
desktop.window = lambda url, ours: said.write(urllib.request.urlopen(url + "health", timeout=5).read().decode()) and ""
sys.argv = ["desktop.py"]
desktop.main()
"""


def test_it_starts_without_a_console(tmp_path):
    """A Windows program opened with a double-click has no stdout or stderr, and uvicorn's logging expects them."""
    ports = {name: str(free_port()) for name in ("ANYGPU_PORT", "ANYGPU_RELAY_PORT", "ANYGPU_WIFI_PORT")}
    env = {**os.environ, **ports, "ANYGPU_CONFIG": str(tmp_path / "config.json"), "PYTHONPATH": str(ROOT)}
    said = tmp_path / "said.txt"
    done = subprocess.run([sys.executable, "-c", DOUBLE_CLICK.format(said=str(said))], cwd=ROOT, env=env, timeout=30)
    assert done.returncode == 0
    assert json.loads(said.read_text())["app"] == "anygpu"
