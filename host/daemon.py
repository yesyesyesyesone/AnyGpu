"""Host daemon: connects to the relay, asks the owner to Allow/Deny, serves LLM and compute
requests, pauses instantly when the owner is back, enforces the safety sliders, and holds
finished outputs until the borrower downloads them (even if they closed their laptop).

Messages the borrower can send (after pairing, through the relay):
    hello            {client_id, name?}                stable id so outputs survive reconnects
    llm_request      {id, model, prompt}
    job_request      {id, kind: blender|python, filename, data_b64, frame_start?, frame_end?, timeout?}
    job_cancel       {id}
    output_download  {id}
    output_received  {id}                              host then deletes the temp folder

Messages the host sends back:
    hardware_stats, jobs, llm_token, llm_done, llm_error, job_status, job_log,
    job_output (chunked base64), job_output_done, auto_pause, live_stats

Run it headless (the dashboard in ui/ drives the same object):
    python -m host.daemon --relay ws://127.0.0.1:8766/ws [--demo]
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import inspect
import json
import os
import platform
import re
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable

import websockets

from . import hardware
from .watcher import ActivityWatcher
from .workers import ComputeRunner, Job, JobError, OllamaProxy, dir_size

DEFAULT_RELAY = os.environ.get("ANYGPU_RELAY", "ws://127.0.0.1:8766/ws")
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
CHUNK_BYTES = 8 * 1024 * 1024  # base64 grows 4/3, so a chunk stays under the 16 MB relay limit
OUTPUT_TTL_S = 24 * 3600  # held outputs are auto-deleted after a day

DEFAULT_SETTINGS: dict[str, Any] = {
    "max_gpu_temp_c": 75,
    "max_disk_gb": 5.0,
    "quiet_hours_enabled": False,
    "quiet_start": "23:00",
    "quiet_end": "07:00",
    "pause_on_input": True,
    "cloud_rate_usd_hr": 2.50,  # typical on-demand cloud GPU price, for the "saved" estimate
    "job_timeout_s": 1800,
}

Listener = Callable[[dict[str, Any]], Any]


def default_name() -> str:
    node = platform.node().split(".")[0].replace("-", " ").strip()
    return node or "A friend's rig"


def in_quiet_hours(start: str, end: str, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    try:
        s = datetime.strptime(start, "%H:%M").time()
        e = datetime.strptime(end, "%H:%M").time()
    except ValueError:
        return False
    t = now.time()
    return s <= t < e if s < e else (t >= s or t < e)  # window may cross midnight


class HostDaemon:
    def __init__(self, relay_url: str = DEFAULT_RELAY, ollama_url: str = hardware.OLLAMA_URL,
                 name: str | None = None, demo: bool = False, blender_path: str | None = None,
                 watcher_kwargs: dict[str, Any] | None = None):
        self.relay_url = relay_url
        self.ollama_url = ollama_url
        self.name = name or default_name()
        self.settings = dict(DEFAULT_SETTINGS, pause_on_input=not demo)
        self.ollama = OllamaProxy(ollama_url)
        self.runner = ComputeRunner(backend=hardware.gpu_info()["backend"], blender_path=blender_path)
        self.watcher = ActivityWatcher(
            on_active=lambda reason: self.pause("activity", reason),
            on_idle=lambda _: self.resume("activity"),
            watch_input=self.settings["pause_on_input"],
            **(watcher_kwargs or {}),
        )

        self.ws: Any = None
        self.connected = False
        self.code: str | None = None
        self.code_display: str | None = None
        self.code_expires = 0.0
        self.peer: dict[str, Any] | None = None
        self.pending_pair: dict[str, Any] | None = None

        self.jobs: dict[str, Job] = {}
        self.job_logs: dict[str, deque[str]] = {}
        self.queue: deque[str] = deque()
        self.current_job: Job | None = None
        self.llm_tasks: set[asyncio.Task] = set()

        self.pause_sources: dict[str, str] = {}
        self.last_flush_ms: float | None = None
        self.stats = {"tokens_total": 0, "last_tps": 0.0, "gpu_seconds": 0.0, "jobs_done": 0, "llm_requests": 0}

        self.listeners: list[Listener] = []
        self._queue_wake = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._stopping = False

    # ------------------------------------------------------------------ state for the UI

    @property
    def paused(self) -> bool:
        return bool(self.pause_sources)

    @property
    def status(self) -> str:
        if self.paused:
            return "paused"
        if self.current_job or self.llm_tasks:
            return "working"
        return "idle"

    @property
    def saved_usd(self) -> float:
        return round(self.stats["gpu_seconds"] / 3600 * self.settings["cloud_rate_usd_hr"], 4)

    def live_stats(self) -> dict[str, Any]:
        return {**self.stats, "gpu_seconds": round(self.stats["gpu_seconds"], 1), "saved_usd": self.saved_usd}

    def state(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "connected": self.connected,
            "code": self.code,
            "code_display": self.code_display,
            "code_expires_in": max(0, round(self.code_expires - time.time())) if self.code else None,
            "status": self.status,
            "pause_reason": "; ".join(self.pause_sources.values()) or None,
            "last_flush_ms": self.last_flush_ms,
            "simulating": self.watcher.simulated,
            "peer": self.peer,
            "pending_pair": self.pending_pair,
            "jobs": [j.public() for j in self.jobs.values()],
            "stats": self.live_stats(),
            "settings": self.settings,
        }

    def on_event(self, listener: Listener) -> None:
        self.listeners.append(listener)

    async def emit(self, event: dict[str, Any]) -> None:
        for listener in list(self.listeners):
            result = listener(event)
            if inspect.isawaitable(result):
                await result

    async def emit_state(self) -> None:
        await self.emit({"type": "state", "state": self.state()})

    # ------------------------------------------------------------------ relay plumbing

    async def _send_relay(self, msg: dict[str, Any]) -> None:
        ws = self.ws
        if ws is None:
            return
        try:
            await ws.send(json.dumps(msg))
        except websockets.ConnectionClosed:
            pass

    async def _to_peer(self, msg: dict[str, Any]) -> None:
        if self.peer:
            await self._send_relay(msg)

    async def _to_owner(self, job: Job, msg: dict[str, Any]) -> None:
        if self.peer and self.peer.get("client_id") == job.owner:
            await self._send_relay(msg)

    async def run_relay(self) -> None:
        backoff = 1.0
        while not self._stopping:
            try:
                async with websockets.connect(self.relay_url, max_size=MAX_MESSAGE_BYTES) as ws:
                    self.ws, self.connected, backoff = ws, True, 1.0
                    await self._send_relay({"type": "register_host", "name": self.name})
                    await self.emit_state()
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        await self._on_relay(msg)
            except (OSError, websockets.WebSocketException):
                pass
            finally:
                self.ws, self.connected, self.code = None, False, None
                if self.peer:
                    await self._peer_gone()
                self.pending_pair = None
                await self.emit_state()
            if not self._stopping:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10)

    async def _on_relay(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "code":
            self.code, self.code_display = msg["code"], msg["display"]
            self.code_expires = time.time() + float(msg.get("expires_in", 60))
            await self.emit_state()
        elif kind == "pair_request":
            self.pending_pair = {"borrower_id": msg.get("borrower_id"), "borrower_name": msg.get("borrower_name")}
            if self.settings["quiet_hours_enabled"] and in_quiet_hours(self.settings["quiet_start"], self.settings["quiet_end"]):
                await self.answer_pair(False)
                await self.emit({"type": "notice", "text": f"Auto-denied {msg.get('borrower_name')} (Quiet Hours)"})
                return
            await self.emit({"type": "pair_request", **self.pending_pair})
            await self.emit_state()
        elif kind == "pair_cancelled":
            self.pending_pair = None
            await self.emit_state()
        elif kind == "paired":
            self.pending_pair = None
            self.peer = {"name": msg.get("peer_name"), "id": msg.get("peer_id"), "client_id": msg.get("peer_id")}
            await self._send_hardware()
            if self.paused:
                await self._to_peer({"type": "auto_pause", "state": "paused", "reason": self.state()["pause_reason"]})
            await self.emit_state()
        elif kind == "peer_disconnected":
            await self._peer_gone()
        elif msg.get("from") == "borrower" and self.peer:
            await self._on_borrower(kind, msg)

    async def _peer_gone(self) -> None:
        # LLM streams have no one left to stream to; compute jobs keep running (close-laptop-safe).
        self.peer = None
        for task in list(self.llm_tasks):
            task.cancel()
        await self.emit_state()

    async def _send_hardware(self) -> None:
        snap = await asyncio.to_thread(hardware.snapshot, self.ollama_url)
        await self._to_peer({"type": "hardware_stats", "host_name": self.name, **snap,
                             "status": self.status, "stats": self.live_stats()})

    # ------------------------------------------------------------------ borrower requests

    async def _on_borrower(self, kind: str | None, msg: dict[str, Any]) -> None:
        assert self.peer is not None
        if kind == "hello":
            client_id = re.sub(r"[^A-Za-z0-9_-]", "", str(msg.get("client_id") or ""))[:64]
            if client_id:
                self.peer["client_id"] = client_id
            mine = [j.public() for j in self.jobs.values() if j.owner == self.peer["client_id"]]
            await self._to_peer({"type": "jobs", "jobs": mine})
            await self.emit_state()
        elif kind == "llm_request":
            await self._start_llm(msg)
        elif kind == "job_request":
            await self._job_request(msg)
        elif kind == "job_cancel":
            await self._job_cancel(str(msg.get("id")))
        elif kind == "output_download":
            job = self.jobs.get(str(msg.get("id")))
            if job and job.owner == self.peer["client_id"] and job.state == "done":
                self._spawn(self._send_outputs(job))
            else:
                await self._to_peer({"type": "error", "reason": "no_such_output", "id": msg.get("id")})
        elif kind == "output_received":
            job = self.jobs.get(str(msg.get("id")))
            if job and job.owner == self.peer["client_id"] and job.state == "done":
                self._forget_job(job)
                await self.emit_state()
        else:
            await self._to_peer({"type": "error", "reason": "unknown_type", "got": kind})

    async def _start_llm(self, msg: dict[str, Any]) -> None:
        rid = msg.get("id")
        model, prompt = msg.get("model"), msg.get("prompt")
        if not isinstance(model, str) or not isinstance(prompt, str) or len(prompt) > 200_000:
            await self._to_peer({"type": "llm_error", "id": rid, "reason": "bad request"})
            return
        if self.paused:
            await self._to_peer({"type": "llm_error", "id": rid, "reason": f"host paused: {self.state()['pause_reason']}"})
            return
        task = self._spawn(self._llm(rid, model, prompt))
        self.llm_tasks.add(task)
        task.add_done_callback(lambda t: (self.llm_tasks.discard(t), self._spawn(self.emit_state())))
        await self.emit_state()

    async def _llm(self, rid: Any, model: str, prompt: str) -> None:
        self.stats["llm_requests"] += 1

        async def on_token(token: str, tps: float) -> None:
            self.stats["tokens_total"] += 1
            self.stats["last_tps"] = round(tps, 1)
            await self._to_peer({"type": "llm_token", "id": rid, "token": token, "tps": round(tps, 1)})

        try:
            result = await self.ollama.generate(model, prompt, on_token)
            self.stats["gpu_seconds"] += result["seconds"]
            self.stats["last_tps"] = result["tps"]
            await self._to_peer({"type": "llm_done", "id": rid, **result, "saved_usd": self.saved_usd})
            await self._to_peer({"type": "live_stats", **self.live_stats()})
        except asyncio.CancelledError:
            reason = self.state()["pause_reason"] or "stopped"
            await self._to_peer({"type": "llm_error", "id": rid, "reason": f"host paused: {reason}" if self.paused else reason})
        except Exception as exc:  # Ollama down, unknown model, ...
            await self._to_peer({"type": "llm_error", "id": rid, "reason": str(exc) or type(exc).__name__})

    async def _job_request(self, msg: dict[str, Any]) -> None:
        assert self.peer is not None
        try:
            job = self.runner.create_job(msg, owner=self.peer["client_id"], owner_name=self.peer.get("name") or "",
                                         default_timeout=float(self.settings["job_timeout_s"]))
        except JobError as exc:
            await self._to_peer({"type": "job_status", "job": {"id": msg.get("id"), "state": "rejected", "error": str(exc)}})
            return
        if job.id in self.jobs:
            self.runner.cleanup(job)
            await self._to_peer({"type": "job_status", "job": {"id": job.id, "state": "rejected", "error": "duplicate id"}})
            return
        self.jobs[job.id] = job
        self.job_logs[job.id] = deque(maxlen=200)
        await self._to_peer({"type": "job_status", "job": job.public()})
        await self.emit({"type": "job_request", "job": job.public(), "size": job.input_path.stat().st_size})
        await self.emit_state()

    async def approve_job(self, job_id: str, allow: bool) -> None:
        job = self.jobs.get(job_id)
        if not job or job.state != "awaiting_approval":
            return
        if allow:
            job.state = "queued"
            self.queue.append(job.id)
            self._queue_wake.set()
        else:
            job.state = "denied"
            self._forget_job(job)
        await self._to_owner(job, {"type": "job_status", "job": job.public()})
        await self.emit_state()

    async def _job_cancel(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if not job or not self.peer or job.owner != self.peer["client_id"]:
            return
        if job is self.current_job:
            self.runner.stop(job, requeue=False)  # the job loop reports "cancelled"
            return
        if job.id in self.queue:
            self.queue.remove(job.id)
        job.state = "cancelled"
        await self._to_owner(job, {"type": "job_status", "job": job.public()})
        self._forget_job(job)
        await self.emit_state()

    def _forget_job(self, job: Job) -> None:
        self.runner.cleanup(job)
        self.jobs.pop(job.id, None)
        self.job_logs.pop(job.id, None)

    async def _send_outputs(self, job: Job) -> None:
        for out in job.outputs():
            path = job.outdir / out["name"]
            size = path.stat().st_size
            with open(path, "rb") as f:
                index = 0
                while True:
                    chunk = f.read(CHUNK_BYTES)
                    last = f.tell() >= size
                    await self._to_owner(job, {"type": "job_output", "id": job.id, "name": out["name"],
                                               "chunk": index, "last": last,
                                               "data_b64": base64.b64encode(chunk).decode()})
                    index += 1
                    if last:
                        break
        await self._to_owner(job, {"type": "job_output_done", "id": job.id, "files": job.outputs()})

    async def _job_log(self, job: Job, line: str) -> None:
        self.job_logs.setdefault(job.id, deque(maxlen=200)).append(line)
        await self._to_owner(job, {"type": "job_log", "id": job.id, "line": line})
        await self.emit({"type": "job_log", "id": job.id, "line": line})

    async def job_loop(self) -> None:
        while not self._stopping:
            await self._queue_wake.wait()
            self._queue_wake.clear()
            while self.queue and not self.paused:
                job = self.jobs.get(self.queue.popleft())
                if not job or job.state != "queued":
                    continue
                self.current_job = job
                job.state = "running"
                await self._to_owner(job, {"type": "job_status", "job": job.public()})
                await self.emit_state()
                before = job.runtime_s
                state = await self.runner.run(job, lambda line, j=job: self._job_log(j, line),
                                              max_disk_bytes=int(self.settings["max_disk_gb"] * 2**30))
                self.current_job = None
                self.stats["gpu_seconds"] += job.runtime_s - before
                if state == "queued":  # stopped by auto-pause: run again on resume
                    self.queue.appendleft(job.id)
                    await self._to_owner(job, {"type": "job_status", "job": {**job.public(), "state": "requeued"}})
                elif state == "done":
                    self.stats["jobs_done"] += 1
                    await self._to_owner(job, {"type": "job_status", "job": job.public()})
                    await self._to_owner(job, {"type": "live_stats", **self.live_stats()})
                else:
                    await self._to_owner(job, {"type": "job_status", "job": job.public()})
                    if state == "cancelled":
                        self._forget_job(job)
                await self.emit_state()

    # ------------------------------------------------------------------ host controls

    async def answer_pair(self, allow: bool) -> None:
        if not self.pending_pair:
            return
        self.pending_pair = None
        await self._send_relay({"type": "pair_response", "allow": bool(allow)})
        await self.emit_state()

    def simulate_gaming(self, on: bool) -> None:
        self.watcher.simulate_gaming(on)

    async def pause(self, source: str, reason: str) -> None:
        """Stop all borrowed work and flush VRAM. Target: well under 1 second."""
        already = self.paused
        self.pause_sources[source] = reason
        if already:
            await self.emit_state()
            return
        start = time.perf_counter()
        for task in list(self.llm_tasks):
            task.cancel()
        if self.current_job:
            self.runner.stop(self.current_job, requeue=True)
        await self.ollama.evict()
        self.last_flush_ms = round((time.perf_counter() - start) * 1000, 1)
        await self._to_peer({"type": "auto_pause", "state": "paused", "reason": reason, "flush_ms": self.last_flush_ms})
        await self.emit({"type": "notice", "text": f"Paused ({reason}): VRAM flushed in {self.last_flush_ms:.0f} ms"})
        await self.emit_state()

    async def resume(self, source: str) -> None:
        if self.pause_sources.pop(source, None) is None or self.paused:
            await self.emit_state()
            return
        await self._to_peer({"type": "auto_pause", "state": "resumed"})
        self._queue_wake.set()
        await self.emit_state()

    async def panic_kick(self) -> None:
        """Disconnect the borrower, stop everything, delete every temp folder."""
        await self._send_relay({"type": "kick"})
        self.peer = None
        self.pending_pair = None
        for task in list(self.llm_tasks):
            task.cancel()
        self.queue.clear()
        if self.current_job:
            self.runner.stop(self.current_job, requeue=False)
        await self.ollama.evict()
        for job in list(self.jobs.values()):
            if job is not self.current_job:
                self._forget_job(job)
        await self.emit({"type": "notice", "text": "Panic Kick: borrower disconnected, all jobs stopped and deleted"})
        await self.emit_state()

    async def update_settings(self, patch: dict[str, Any]) -> None:
        for key, value in patch.items():
            if key not in DEFAULT_SETTINGS:
                continue
            kind = type(DEFAULT_SETTINGS[key])
            try:
                value = kind(value) if kind is not bool else bool(value)
            except (TypeError, ValueError):
                continue
            if key in ("quiet_start", "quiet_end") and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
                continue
            self.settings[key] = value
        self.watcher.watch_input = self.settings["pause_on_input"]
        await self.check_safety()
        await self.emit_state()

    # ------------------------------------------------------------------ safety sliders

    async def check_safety(self) -> None:
        s = self.settings
        temp = await asyncio.to_thread(hardware.gpu_temp_c)
        if temp is not None and temp > s["max_gpu_temp_c"]:
            await self.pause("overheat", f"GPU {temp:.0f}°C over {s['max_gpu_temp_c']}°C cap")
        elif "overheat" in self.pause_sources and (temp is None or temp <= s["max_gpu_temp_c"] - 5):
            await self.resume("overheat")

        if s["quiet_hours_enabled"] and in_quiet_hours(s["quiet_start"], s["quiet_end"]):
            if "quiet_hours" not in self.pause_sources:
                await self.pause("quiet_hours", "Quiet Hours")
        elif "quiet_hours" in self.pause_sources:
            await self.resume("quiet_hours")

        # Disk auto-cleanup: expire old held outputs, then trim oldest until under the cap.
        now = time.time()
        held = sorted((j for j in self.jobs.values() if j.state in ("done", "failed", "timeout")),
                      key=lambda j: j.finished or j.created)
        for job in held:
            if job.finished and now - job.finished > OUTPUT_TTL_S:
                self._forget_job(job)
        cap = s["max_disk_gb"] * 2**30
        held = [j for j in held if j.id in self.jobs]
        while held and sum(dir_size(j.workdir) for j in held) > cap:
            self._forget_job(held.pop(0))

    async def safety_loop(self) -> None:
        tick = 0
        while not self._stopping:
            await self.check_safety()
            if tick % 5 == 0 and self.peer:
                await self._send_hardware()
            tick += 1
            await asyncio.sleep(1)

    # ------------------------------------------------------------------ lifecycle

    def _spawn(self, coro: Any) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.append(task)
        task.add_done_callback(lambda t: t in self._tasks and self._tasks.remove(t))
        return task

    async def run(self) -> None:
        self._stopping = False
        loops = [self.run_relay(), self.watcher.run(), self.job_loop(), self.safety_loop()]
        try:
            await asyncio.gather(*(self._spawn(c) for c in loops))
        except asyncio.CancelledError:
            pass

    async def stop(self) -> None:
        self._stopping = True
        self.watcher.stop()
        if self.current_job:
            self.runner.stop(self.current_job, requeue=False)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for job in list(self.jobs.values()):
            self.runner.cleanup(job)
        if self.ws:
            await self.ws.close()


# ---------------------------------------------------------------------- headless CLI


async def _cli(args: argparse.Namespace) -> None:
    daemon = HostDaemon(relay_url=args.relay, name=args.name, demo=args.demo)
    print(f"AnyGPU host '{daemon.name}' · relay {args.relay} · backend {daemon.runner.backend}")
    print("Commands: y/n = answer request · g = toggle simulated gaming · k = panic kick · q = quit")

    def show(event: dict[str, Any]) -> None:
        kind = event["type"]
        if kind == "state":
            st = event["state"]
            if st["code_display"] and st["code_display"] != getattr(show, "last", None):
                show.last = st["code_display"]  # type: ignore[attr-defined]
                print(f"\n  Your code: {st['code_display']}  (expires in {st['code_expires_in']}s)")
        elif kind == "pair_request":
            print(f"\n  {event['borrower_name']} wants to borrow your rig. Allow? [y/n]")
        elif kind == "job_request":
            job = event["job"]
            print(f"\n  Job request: {job['kind']} {job['filename']} ({event['size']} bytes). Run it? [y/n]")
        elif kind == "notice":
            print(f"  · {event['text']}")
        elif kind == "job_log":
            print(f"    [{event['id']}] {event['line']}")

    daemon.on_event(show)
    runner = asyncio.create_task(daemon.run())
    try:
        while True:
            line = (await asyncio.to_thread(input)).strip().lower()
            pending_jobs = [j for j in daemon.jobs.values() if j.state == "awaiting_approval"]
            if line in ("y", "n"):
                if daemon.pending_pair:
                    await daemon.answer_pair(line == "y")
                elif pending_jobs:
                    await daemon.approve_job(pending_jobs[0].id, line == "y")
            elif line == "g":
                daemon.simulate_gaming(not daemon.watcher.simulated)
            elif line == "k":
                await daemon.panic_kick()
            elif line == "q":
                break
    except (EOFError, KeyboardInterrupt):
        pass
    finally:
        await daemon.stop()
        runner.cancel()


def main() -> None:
    parser = argparse.ArgumentParser(description="AnyGPU host daemon")
    parser.add_argument("--relay", default=DEFAULT_RELAY)
    parser.add_argument("--name", default=None)
    parser.add_argument("--demo", action="store_true", help="single-laptop demo: don't pause on mouse/keyboard input")
    asyncio.run(_cli(parser.parse_args()))


if __name__ == "__main__":
    main()
