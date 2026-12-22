"""AnyGPU app server (http://localhost:8765).

Serves the app window and connects it to this computer's HostDaemon over /ws/host.
The Borrow side doesn't pass through here: the browser talks to the pairing relay itself.

The Lend side can approve scripts that run on this computer, so /ws/host only answers this
app's own page. We listen on loopback, refuse other Host names (DNS rebinding), and check
Origin, because browsers let any website open a WebSocket to localhost.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from host import hardware
from host.daemon import DEFAULT_RELAY, HostDaemon

UI_DIR = Path(__file__).resolve().parent
WEB_DIR = UI_DIR.parent / "web"  # the logo and icon are shared with the website
HARDWARE_EVERY_S = 3.0
NO_CACHE = {"Cache-Control": "no-cache"}  # always revalidate, so an updated app shows up on reload

log = logging.getLogger("anygpu.ui")


class Hub:
    """Sends the daemon's state and events to every open window, and runs their commands."""

    def __init__(self, daemon: HostDaemon):
        self.daemon = daemon
        self.windows: set[WebSocket] = set()
        daemon.on_event(self.broadcast)

    async def send(self, ws: WebSocket, msg: dict[str, Any]) -> None:
        try:
            await ws.send_text(json.dumps(msg))
        except (WebSocketDisconnect, RuntimeError):  # the window closed mid-send
            self.windows.discard(ws)

    async def broadcast(self, msg: dict[str, Any]) -> None:
        await asyncio.gather(*(self.send(ws, msg) for ws in list(self.windows)))

    async def hardware(self) -> dict[str, Any]:
        snap = await asyncio.to_thread(hardware.snapshot, self.daemon.ollama_url)
        return {"type": "hardware", "hardware": snap}

    async def hardware_loop(self) -> None:
        while True:
            if self.windows:
                await self.broadcast(await self.hardware())
            await asyncio.sleep(HARDWARE_EVERY_S)

    async def command(self, msg: dict[str, Any]) -> None:
        daemon, kind = self.daemon, msg.get("type")
        if kind == "answer_pair":
            await daemon.answer_pair(msg.get("allow") is True)
        elif kind == "approve_job":
            await daemon.approve_job(str(msg.get("job_id")), msg.get("allow") is True)
        elif kind == "simulate_gaming":
            daemon.simulate_gaming(msg.get("on") is True)
            await daemon.emit_state()
        elif kind == "panic_kick":
            await daemon.panic_kick()
        elif kind == "update_settings" and isinstance(msg.get("settings"), dict):
            await daemon.update_settings(msg["settings"])

    async def serve(self, ws: WebSocket) -> None:
        await ws.accept()
        self.windows.add(ws)
        try:
            await self.send(ws, {"type": "state", "state": self.daemon.state()})
            await self.send(ws, await self.hardware())
            while True:
                try:
                    msg = json.loads(await ws.receive_text())
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict):
                    await self.command(msg)
        except (WebSocketDisconnect, RuntimeError):  # RuntimeError: closed while we were sending
            pass
        finally:
            self.windows.discard(ws)


def own_page(ws: WebSocket) -> bool:
    """True for this app's page, and for local programs (they send no Origin)."""
    origin = ws.headers.get("origin")
    return origin is None or urlsplit(origin).netloc == ws.headers.get("host")


def _report_crash(task: asyncio.Task) -> None:
    if not task.cancelled() and task.exception():
        log.error("The host daemon stopped unexpectedly", exc_info=task.exception())


def create_app(relay_url: str = DEFAULT_RELAY, daemon: HostDaemon | None = None, **daemon_kwargs: Any) -> FastAPI:
    daemon = daemon or HostDaemon(relay_url=relay_url, **daemon_kwargs)
    hub = Hub(daemon)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        run = asyncio.create_task(daemon.run())
        run.add_done_callback(_report_crash)
        stats = asyncio.create_task(hub.hardware_loop())
        try:
            yield
        finally:
            stats.cancel()
            await daemon.stop()
            run.cancel()
            await asyncio.gather(stats, run, return_exceptions=True)

    app = FastAPI(title="AnyGPU", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])
    app.state.daemon = daemon

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "app": "anygpu", "connected": daemon.connected, "status": daemon.status}

    @app.get("/api/config")
    async def config() -> dict[str, Any]:
        return {"relay_url": daemon.relay_url, "host_name": daemon.name}

    @app.websocket("/ws/host")
    async def ws_host(ws: WebSocket) -> None:
        if own_page(ws):
            await hub.serve(ws)
        else:
            await ws.close(code=1008)

    def serve_file(url: str, path: Path) -> None:
        app.add_api_route(url, lambda: FileResponse(path, headers=NO_CACHE), methods=["GET"])

    serve_file("/", UI_DIR / "index.html")
    for name in ("logo.svg", "logo-dark.svg", "icon.svg"):
        serve_file(f"/{name}", WEB_DIR / name)
    for path in sorted(UI_DIR.iterdir()):
        if path.suffix in (".css", ".js"):
            serve_file(f"/static/{path.name}", path)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="AnyGPU app")
    parser.add_argument("--relay", default=DEFAULT_RELAY)
    parser.add_argument("--port", type=int, default=int(os.environ.get("ANYGPU_PORT", "8765")))
    parser.add_argument("--name", default=None, help="what your friend sees (default: this computer's name)")
    parser.add_argument("--demo", action="store_true", help="one-computer demo: don't pause when you touch the mouse or keyboard")
    args = parser.parse_args()

    import uvicorn

    uvicorn.run(create_app(relay_url=args.relay, name=args.name, demo=args.demo),
                host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
