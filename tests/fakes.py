"""Test doubles so CI runs without a GPU: a fake Ollama server, a fake Blender binary,
and a helper that serves any ASGI app on a free localhost port in a background thread."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import stat
import sys
import textwrap
import threading
import time
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

TOKENS = ["Hello", " from", " your", " friend's", " GPU", "!"]


def fake_ollama_app() -> FastAPI:
    app = FastAPI()
    app.state.loaded = set()
    app.state.unloads = []  # (model, perf_counter) for every keep_alive: 0
    app.state.cancelled = 0

    @app.get("/api/tags")
    async def tags():
        return {"models": [
            {"name": "llama3.2:3b", "size": 2_019_393_189, "details": {"parameter_size": "3.2B"}},
            {"name": "qwen2.5-coder:7b", "size": 4_683_087_332, "details": {"parameter_size": "7.6B"}},
        ]}

    @app.get("/api/ps")
    async def ps():
        return {"models": [{"name": m} for m in sorted(app.state.loaded)]}

    @app.post("/api/generate")
    async def generate(request: Request):
        body = await request.json()
        model = body["model"]
        if body.get("keep_alive") == 0 and not body.get("prompt"):
            app.state.loaded.discard(model)
            app.state.unloads.append((model, time.perf_counter()))
            return {"model": model, "done": True, "done_reason": "unload"}
        app.state.loaded.add(model)
        tokens = TOKENS * 100 if "long" in body.get("prompt", "") else TOKENS
        delay = 0.02

        async def stream():
            try:
                for t in tokens:
                    await asyncio.sleep(delay)
                    yield json.dumps({"model": model, "response": t, "done": False}) + "\n"
                yield json.dumps({"model": model, "response": "", "done": True,
                                  "eval_count": len(tokens),
                                  "eval_duration": int(len(tokens) * delay * 1e9)}) + "\n"
            except asyncio.CancelledError:
                app.state.cancelled += 1
                raise

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    return app


FAKE_BLENDER = r'''
import os, sys
args = sys.argv[1:]
# Same rule the real runner relies on: --disable-autoexec before the .blend path.
blend = next(a for a in args if a.endswith(".blend"))
assert args.index("--disable-autoexec") < args.index(blend), "autoexec flag after .blend!"
assert args[args.index("--") + 1] == "--cycles-device"
out = args[args.index("--render-output") + 1]
if "--render-anim" in args:
    frames = range(int(args[args.index("--frame-start") + 1]), int(args[args.index("--frame-end") + 1]) + 1)
else:
    frames = [int(args[args.index("--render-frame") + 1])]
print(f"Blender 5.1.0 (fake) device={args[-1]}", flush=True)
for f in frames:
    print(f"Fra:{f} Mem:42.00M | Rendering 1 / 1 samples", flush=True)
    path = out.replace("####", f"{f:04d}") + ".png"
    with open(path, "wb") as fh:
        fh.write(b"\x89PNG\r\n\x1a\n" + bytes([f]) * 64)
    print(f"Saved: '{path}'", flush=True)
'''


def make_fake_blender(directory: Path) -> str:
    script = directory / "fake_blender.py"
    script.write_text(FAKE_BLENDER)
    launcher = directory / "blender"
    launcher.write_text(f"#!/bin/sh\nexec {sys.executable} {script} \"$@\"\n")
    launcher.chmod(launcher.stat().st_mode | stat.S_IEXEC)
    return str(launcher)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class BackgroundServer:
    def __init__(self, app, port: int | None = None):
        self.port = port or free_port()
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning",
                                ws_max_size=16 * 1024 * 1024)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("server didn't start")
            time.sleep(0.02)
        return self

    def __exit__(self, *exc):
        self.server.should_exit = True
        self.thread.join(timeout=5)

    @property
    def http(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"
