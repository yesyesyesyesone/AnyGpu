"""Host daemon: connects to the relay, asks the owner to Allow/Deny, serves LLM and compute
requests, pauses instantly when the owner is back, enforces the safety sliders, and holds
finished outputs until the borrower downloads them (even if they closed their laptop).

It can lend to one friend at a time with one-time codes, or keep an open door for many people
with a code that stays the same. PRESETS sets all of that up in one go.

Messages the borrower can send (after pairing, through the relay):
    hello            {client_id, name?}                stable id so outputs survive reconnects
    llm_request      {id, model, prompt}
    job_request      {id, kind: blender|python, filename, data_b64, frame_start?, frame_end?, timeout?}
    job_cancel       {id}
    output_download  {id}
    output_received  {id}                              host then deletes the temp folder

Messages the host sends back:
    hardware_stats, jobs, llm_token, llm_done, llm_error, job_status, job_log,
    job_output (chunked base64), job_output_done, auto_pause, live_stats,
    llm_queued {id, ahead}                             everyone gets a turn; this one has to wait

Run it headless (the dashboard in ui/ drives the same object):
    python -m host.daemon --relay ws://127.0.0.1:8766/ws [--preset ai_server] [--demo]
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
import secrets
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import websockets

from . import hardware, sandbox
from .awake import KeepAwake
from .watcher import ActivityWatcher
from .workers import ComputeRunner, Job, JobError, OllamaProxy, dir_size

DEFAULT_RELAY = os.environ.get("ANYGPU_RELAY", "ws://127.0.0.1:8766/ws")
MAX_MESSAGE_BYTES = 16 * 1024 * 1024
CHUNK_BYTES = 8 * 1024 * 1024  # base64 grows 4/3, so a chunk stays under the 16 MB relay limit
OUTPUT_TTL_S = 24 * 3600  # held outputs are auto-deleted after a day
CONFIG_PATH = Path(os.environ.get("ANYGPU_CONFIG") or Path.home() / ".anygpu" / "config.json")
MAX_WAITING_CHATS = 3  # per person

DEFAULT_SETTINGS: dict[str, Any] = {
    "max_gpu_temp_c": 75,
    "max_disk_gb": 5.0,
    "quiet_hours_enabled": False,
    "quiet_start": "23:00",
    "quiet_end": "07:00",
    "pause_on_input": True,
    "cloud_rate_usd_hr": 2.50,  # typical on-demand cloud GPU price, for the "saved" estimate
    "job_timeout_s": 8 * 3600,  # the longest a render or script may run, 0 for no limit
    "need_sandbox": True,       # refuse scripts on a computer that has no sandbox
    "accept_jobs": True,        # False: AI chat only
    "seats": 1,                 # how many people at once
    "standing_code": False,     # one code that stays the same, instead of a new one per friend
    "door": "ask",              # who gets in: ask | remember (ask once per person) | anyone (with a standing code)
    "chats_at_once": 1,         # AI chats answered side by side; the rest wait their turn
    "keep_loaded": False,       # keep the AI model in memory between questions
    "keep_awake": False,
    "wifi": False,              # let people on this network join from a browser (ui/doors.py opens that door)
    "relay_url": "",            # a relay on the internet, or "" for the one this computer runs itself
}
CHOICES = {"door": ("ask", "remember", "anyone")}
LIMITS = {"seats": (1, 50), "chats_at_once": (1, 16), "job_timeout_s": (0, 30 * 24 * 3600), "max_gpu_temp_c": (40, 100), "max_disk_gb": (0.1, 1000)}

ONE_FRIEND: dict[str, Any] = {
    "seats": 1, "standing_code": False, "door": "ask", "accept_jobs": True, "job_timeout_s": 8 * 3600, "chats_at_once": 1,
    "pause_on_input": True, "quiet_hours_enabled": False, "keep_loaded": False, "keep_awake": False, "wifi": False,
}
OPEN_DOOR = {**ONE_FRIEND, "seats": 5, "standing_code": True, "door": "remember", "keep_awake": True, "wifi": True}
PRESETS: dict[str, dict[str, Any]] = {
    "friend": ONE_FRIEND,
    # A spare laptop that does nothing but answer questions, day and night. No renders or scripts, so nobody has to be there to approve them.
    "ai_server": {**OPEN_DOOR, "seats": 25, "door": "anyone", "accept_jobs": False, "pause_on_input": False, "chats_at_once": 2, "keep_loaded": True},
    # The computer you use all day, lent out while you sleep: Quiet Hours cover the day.
    "overnight": {**OPEN_DOOR, "quiet_hours_enabled": True, "quiet_start": "08:00", "quiet_end": "23:00"},
    "render_box": {**OPEN_DOOR, "pause_on_input": False, "job_timeout_s": 0},
}

Listener = Callable[[dict[str, Any]], Any]


def default_name() -> str:
    node = platform.node().split(".")[0].replace("-", " ").strip()
    return node or "A friend's rig"


def relay_address(text: str) -> str | None:
    """What people paste ("my-relay.onrender.com", "https://…/") as a WebSocket address. "" stays "", nonsense is None."""
    text = text.strip()
    if not text:
        return ""
    match = re.fullmatch(r"(?:(wss?|https?)://)?([A-Za-z0-9.-]+(?::\d{1,5})?)(?:/(?:ws/?)?)?", text)
    if not match:
        return None
    return f"{'ws' if match[1] in ('ws', 'http') else 'wss'}://{match[2]}/ws"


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
                 watcher_kwargs: dict[str, Any] | None = None, config_path: Path | None = None):
        self.demo = demo
        self.config_path = config_path  # None: remember nothing (tests)
        self.door_code, self.door_key = "", ""  # the standing code, and the key that proves it's ours
        self.trusted: dict[str, str] = {}       # client_id -> name, let in without asking when the door is "remember"
        self.blocked: set[str] = set()          # client_ids of people who were kicked
        self.own_relay = relay_url              # used while the owner hasn't set another one
        self.ollama_url = ollama_url
        self.name = name or default_name()
        self.settings = dict(DEFAULT_SETTINGS, pause_on_input=not demo)
        self._load()
        self.ollama = OllamaProxy(ollama_url)
        self.runner = ComputeRunner(backend=hardware.gpu_info()["backend"], blender_path=blender_path)
        self.awake = KeepAwake()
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
        self.code_ttl: float | None = None  # None: a standing code, it doesn't run out
        self.code_expires = 0.0
        self.serves_page = False            # the relay also shows the Borrow page to a plain browser
        self.peers: dict[str, dict[str, Any]] = {}    # everyone connected
        self.pending: dict[str, dict[str, Any]] = {}  # everyone waiting for Allow or Deny

        self.jobs: dict[str, Job] = {}
        self.job_logs: dict[str, deque[str]] = {}
        self.queue: deque[str] = deque()
        self.current_job: Job | None = None
        self.llm_tasks: dict[asyncio.Task, str] = {}  # -> peer id
        self.chat_slots = asyncio.Semaphore(self.settings["chats_at_once"])
        self.chats_waiting = 0

        self.pause_sources: dict[str, str] = {}
        self.last_flush_ms: float | None = None
        self.stats = {"tokens_total": 0, "last_tps": 0.0, "gpu_seconds": 0.0, "jobs_done": 0, "llm_requests": 0}

        self.listeners: list[Listener] = []
        self._queue_wake = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._stopping = False

    @property
    def relay_url(self) -> str:
        return self.settings["relay_url"] or self.own_relay

    # ------------------------------------------------------------------ remembered between runs

    def _load(self) -> None:
        try:
            saved = json.loads(self.config_path.read_text(encoding="utf-8")) if self.config_path else {}
            self._change(saved.get("settings", {}))
            self.door_code, self.door_key = str(saved.get("door_code", "")), str(saved.get("door_key", ""))
            self.trusted = {str(who): str(name) for who, name in saved.get("trusted", {}).items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError, TypeError):
            print(f"Couldn't read {self.config_path}, so AnyGPU starts with its usual settings.")
        if self.demo:
            self.settings["pause_on_input"] = False

    def _save(self) -> None:
        if not self.config_path:
            return
        data = {"settings": self.settings, "door_code": self.door_code, "door_key": self.door_key, "trusted": self.trusted}
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            fresh = self.config_path.with_suffix(".tmp")
            with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
                json.dump(data, file, indent=2)
            os.replace(fresh, self.config_path)
        except OSError as exc:
            print(f"Couldn't save your settings: {exc}")

    # ------------------------------------------------------------------ state for the UI

    @property
    def peer(self) -> dict[str, Any] | None:
        return next(iter(self.peers.values()), None)

    @property
    def pending_pair(self) -> dict[str, Any] | None:
        return next(iter(self.pending.values()), None)

    def _preset(self, name: str) -> dict[str, Any]:
        return {key: value for key, value in PRESETS[name].items() if not (self.demo and key == "pause_on_input")}

    @property
    def preset(self) -> str:
        """The preset the settings match, or "custom" once something was changed by hand."""
        return next((name for name in PRESETS if all(self.settings[key] == value for key, value in self._preset(name).items())), "custom")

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
            "code_expires_in": max(0, round(self.code_expires - time.time())) if self.code and self.code_ttl else None,
            "code_ttl": self.code_ttl,
            "serves_page": self.serves_page,
            "status": self.status,
            "pause_reason": "; ".join(self.pause_sources.values()) or None,
            "last_flush_ms": self.last_flush_ms,
            "simulating": self.watcher.simulated,
            "peers": [{"id": who["id"], "name": who["name"], "chatting": who["id"] in self.llm_tasks.values()} for who in self.peers.values()],
            "pending": [{"id": who["id"], "name": who["name"]} for who in self.pending.values()],
            "chats_waiting": self.chats_waiting,
            "preset": self.preset,
            "sandbox": sandbox.kind(),
            "relay_url": self.relay_url,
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

    async def _to_peer(self, peer_id: str, msg: dict[str, Any]) -> None:
        if peer_id in self.peers:
            await self._send_relay({**msg, "to": peer_id})

    async def _to_everyone(self, msg: dict[str, Any]) -> None:
        if self.peers:
            await self._send_relay(msg)

    async def _to_owner(self, job: Job, msg: dict[str, Any]) -> None:
        for peer in list(self.peers.values()):
            if peer["client_id"] == job.owner:
                await self._to_peer(peer["id"], msg)

    async def _register(self) -> None:
        """Tell the relay how many people may come in, and by which code. Can be sent again at any time."""
        msg: dict[str, Any] = {"type": "register_host", "name": self.name, "seats": self.settings["seats"]}
        if self.settings["standing_code"]:
            if not self.door_code:
                self._new_door()
            msg.update(standing=self.door_code, key=self.door_key)
        await self._send_relay(msg)

    def _new_door(self) -> None:
        self.door_code, self.door_key = f"{secrets.randbelow(10**9):09d}", secrets.token_urlsafe(32)
        self.trusted.clear()
        self.blocked.clear()
        self._save()

    async def change_code(self) -> None:
        """A new standing code. Whoever is connected stays; everyone else needs the new one, and is asked about again."""
        self._new_door()
        await self._register()
        await self.emit_state()

    async def run_relay(self) -> None:
        backoff = 1.0
        while not self._stopping:
            try:
                async with websockets.connect(self.relay_url, max_size=MAX_MESSAGE_BYTES) as ws:
                    self.ws, self.connected, backoff = ws, True, 1.0
                    await self._register()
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
                await self._peer_gone()
                self.pending.clear()
                await self.emit_state()
            if not self._stopping:
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10)

    async def _on_relay(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "code":
            self.code, self.code_display = msg["code"], msg["display"]
            self.code_ttl, self.serves_page = msg.get("expires_in"), bool(msg.get("page"))
            self.code_expires = time.time() + float(self.code_ttl or 0)
            await self.emit_state()
        elif kind == "pair_request":
            await self._pair_request(msg)
        elif kind == "pair_cancelled":
            self.pending.pop(msg.get("borrower_id"), None)
            await self.emit_state()
        elif kind == "paired":
            peer_id = msg["peer_id"]
            self.pending.pop(peer_id, None)
            self.peers[peer_id] = {"name": msg.get("peer_name"), "id": peer_id, "client_id": msg.get("client_id") or peer_id}
            if len(self.peers) >= self.settings["seats"] and not self.settings["standing_code"]:
                self.code = None  # it was used, and the next one comes when there's room again
            self._spawn(self._send_hardware(peer_id))
            if self.paused:
                await self._to_peer(peer_id, {"type": "auto_pause", "state": "paused", "reason": self.state()["pause_reason"]})
            await self.emit_state()
        elif kind == "peer_disconnected":
            await self._peer_gone(msg.get("peer_id"))
        elif kind == "error" and msg.get("reason") == "code_taken":
            self._new_door()
            await self._register()
        elif msg.get("from") == "borrower" and msg.get("peer_id") in self.peers:
            await self._on_borrower(kind, msg, self.peers[msg["peer_id"]])

    async def _pair_request(self, msg: dict[str, Any]) -> None:
        s, who = self.settings, str(msg.get("client_id") or "")
        asking = {"id": msg.get("borrower_id"), "name": msg.get("borrower_name"), "client_id": who}
        self.pending[asking["id"]] = asking
        if s["quiet_hours_enabled"] and in_quiet_hours(s["quiet_start"], s["quiet_end"]):
            await self.answer_pair(False, asking["id"], reason="closed")
            await self.emit({"type": "notice", "text": f"Turned {asking['name']} away (Quiet Hours)"})
        elif who and who in self.blocked:
            await self.answer_pair(False, asking["id"])
        elif s["standing_code"] and (s["door"] == "anyone" or (s["door"] == "remember" and who in self.trusted)):
            await self.answer_pair(True, asking["id"])
        else:
            await self.emit({"type": "pair_request", "borrower_id": asking["id"], "borrower_name": asking["name"]})
            await self.emit_state()

    async def _peer_gone(self, peer_id: str | None = None) -> None:
        """One person left, or (without an id) everyone. Chats have no one left to answer; renders and scripts keep going."""
        gone = [peer_id] if peer_id else list(self.peers)
        for who in gone:
            self.peers.pop(who, None)
        for task, who in list(self.llm_tasks.items()):
            if who in gone:
                task.cancel()
        await self.emit_state()

    async def _send_hardware(self, peer_id: str | None = None) -> None:
        snap = await asyncio.to_thread(hardware.snapshot, self.ollama_url)
        msg = {"type": "hardware_stats", "host_name": self.name, **snap, "status": self.status, "stats": self.live_stats(),
               "accept_jobs": self.settings["accept_jobs"], "sandbox": sandbox.kind(), "job_timeout_s": self.settings["job_timeout_s"]}
        await (self._to_peer(peer_id, msg) if peer_id else self._to_everyone(msg))

    # ------------------------------------------------------------------ borrower requests

    async def _on_borrower(self, kind: str | None, msg: dict[str, Any], peer: dict[str, Any]) -> None:
        if kind == "hello":
            client_id = re.sub(r"[^A-Za-z0-9_-]", "", str(msg.get("client_id") or ""))[:64]
            if client_id:
                peer["client_id"] = client_id
            mine = [j.public() for j in self.jobs.values() if j.owner == peer["client_id"]]
            await self._to_peer(peer["id"], {"type": "jobs", "jobs": mine})
            await self.emit_state()
        elif kind == "llm_request":
            await self._start_llm(msg, peer["id"])
        elif kind == "job_request":
            await self._job_request(msg, peer)
        elif kind == "job_cancel":
            await self._job_cancel(str(msg.get("id")), peer)
        elif kind == "output_download":
            job = self.jobs.get(str(msg.get("id")))
            if job and job.owner == peer["client_id"] and job.state == "done":
                self._spawn(self._send_outputs(job))
            else:
                await self._to_peer(peer["id"], {"type": "error", "reason": "no_such_output", "id": msg.get("id")})
        elif kind == "output_received":
            job = self.jobs.get(str(msg.get("id")))
            if job and job.owner == peer["client_id"] and job.state == "done":
                self._forget_job(job)
                await self.emit_state()
        else:
            await self._to_peer(peer["id"], {"type": "error", "reason": "unknown_type", "got": kind})

    async def _start_llm(self, msg: dict[str, Any], peer_id: str) -> None:
        rid = msg.get("id")
        model, prompt = msg.get("model"), msg.get("prompt")
        problem = None
        if not isinstance(model, str) or not isinstance(prompt, str) or len(prompt) > 200_000:
            problem = "bad request"
        elif self.paused:
            problem = f"host paused: {self.state()['pause_reason']}"
        elif list(self.llm_tasks.values()).count(peer_id) >= MAX_WAITING_CHATS:
            problem = "you already have questions waiting"
        if problem:
            await self._to_peer(peer_id, {"type": "llm_error", "id": rid, "reason": problem})
            return
        task = self._spawn(self._llm(peer_id, rid, model, prompt))
        self.llm_tasks[task] = peer_id
        task.add_done_callback(lambda t: (self.llm_tasks.pop(t, None), self._spawn(self.emit_state())))
        await self.emit_state()

    async def _llm(self, peer_id: str, rid: Any, model: str, prompt: str) -> None:
        async def on_token(token: str, tps: float) -> None:
            self.stats["tokens_total"] += 1
            self.stats["last_tps"] = round(tps, 1)
            await self._to_peer(peer_id, {"type": "llm_token", "id": rid, "token": token, "tps": round(tps, 1)})

        slots = self.chat_slots
        try:
            if slots.locked():
                await self._to_peer(peer_id, {"type": "llm_queued", "id": rid, "ahead": self.chats_waiting})
            self.chats_waiting += 1
            try:
                await slots.acquire()  # first come, first served
            finally:
                self.chats_waiting -= 1
            try:
                self.stats["llm_requests"] += 1
                result = await self.ollama.generate(model, prompt, on_token, keep_loaded=self.settings["keep_loaded"])
            finally:
                slots.release()
            self.stats["gpu_seconds"] += result["seconds"]
            self.stats["last_tps"] = result["tps"]
            await self._to_peer(peer_id, {"type": "llm_done", "id": rid, **result, "saved_usd": self.saved_usd})
            await self._to_peer(peer_id, {"type": "live_stats", **self.live_stats()})
        except asyncio.CancelledError:
            reason = self.state()["pause_reason"] or "stopped"
            await self._to_peer(peer_id, {"type": "llm_error", "id": rid, "reason": f"host paused: {reason}" if self.paused else reason})
        except Exception as exc:  # Ollama down, unknown model, ...
            await self._to_peer(peer_id, {"type": "llm_error", "id": rid, "reason": str(exc) or type(exc).__name__})

    async def _job_request(self, msg: dict[str, Any], peer: dict[str, Any]) -> None:
        self.runner.need_sandbox = self.settings["need_sandbox"]
        try:
            if not self.settings["accept_jobs"]:
                raise JobError("this computer only takes AI chats")
            job = self.runner.create_job(msg, owner=peer["client_id"], owner_name=peer.get("name") or "",
                                         default_timeout=float(self.settings["job_timeout_s"]))
        except JobError as exc:
            await self._to_peer(peer["id"], {"type": "job_status", "job": {"id": msg.get("id"), "state": "rejected", "error": str(exc)}})
            return
        if job.id in self.jobs:
            self.runner.cleanup(job)
            await self._to_peer(peer["id"], {"type": "job_status", "job": {"id": job.id, "state": "rejected", "error": "duplicate id"}})
            return
        self.jobs[job.id] = job
        self.job_logs[job.id] = deque(maxlen=200)
        await self._to_peer(peer["id"], {"type": "job_status", "job": job.public()})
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

    async def _job_cancel(self, job_id: str, peer: dict[str, Any]) -> None:
        job = self.jobs.get(job_id)
        if not job or job.owner != peer["client_id"]:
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
            try:
                file = job.open_output(out["name"])
            except OSError:
                continue
            with file as f:
                size, index = os.fstat(f.fileno()).st_size, 0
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

    async def answer_pair(self, allow: bool, borrower_id: str | None = None, reason: str | None = None) -> None:
        asking = self.pending.pop(borrower_id, None) if borrower_id else self.pending_pair
        if not asking:
            return
        self.pending.pop(asking["id"], None)
        if allow and self.settings["door"] == "remember" and len(asking["client_id"]) >= 16:
            self.trusted[asking["client_id"]] = asking["name"]
            self._save()
        await self._send_relay({"type": "pair_response", "borrower_id": asking["id"], "allow": bool(allow), **({"reason": reason} if reason else {})})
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
        await self._to_everyone({"type": "auto_pause", "state": "paused", "reason": reason, "flush_ms": self.last_flush_ms})
        await self.emit({"type": "notice", "text": f"Paused ({reason}): VRAM flushed in {self.last_flush_ms:.0f} ms"})
        await self.emit_state()

    async def resume(self, source: str) -> None:
        if self.pause_sources.pop(source, None) is None or self.paused:
            await self.emit_state()
            return
        await self._to_everyone({"type": "auto_pause", "state": "resumed"})
        self._queue_wake.set()
        await self.emit_state()

    async def panic_kick(self) -> None:
        """Disconnect everyone, stop everything, delete every temp folder, and change a standing code so nobody walks back in."""
        await self._send_relay({"type": "kick"})
        self.peers.clear()
        self.pending.clear()
        if self.settings["standing_code"]:
            self._new_door()
            await self._register()
        for task in list(self.llm_tasks):
            task.cancel()
        self.queue.clear()
        if self.current_job:
            self.runner.stop(self.current_job, requeue=False)
        await self.ollama.evict()
        for job in list(self.jobs.values()):
            if job is not self.current_job:
                self._forget_job(job)
        await self.emit({"type": "notice", "text": "Panic Kick: everyone disconnected, all jobs stopped and deleted"})
        await self.emit_state()

    async def kick(self, peer_id: str) -> None:
        """Disconnect one person, stop and delete their work, and don't let them back in with this code."""
        peer = self.peers.get(peer_id)
        if not peer:
            return
        await self._send_relay({"type": "kick", "peer_id": peer_id})
        self.blocked.add(peer["client_id"])
        if self.trusted.pop(peer["client_id"], None):
            self._save()
        for job in [job for job in self.jobs.values() if job.owner == peer["client_id"]]:
            if job is self.current_job:
                self.runner.stop(job, requeue=False)
            else:
                self._forget_job(job)
        await self._peer_gone(peer_id)

    async def use_preset(self, name: str) -> None:
        if name in PRESETS:
            await self.update_settings(self._preset(name))

    def _change(self, patch: dict[str, Any]) -> None:
        """Take over the values that make sense and skip the rest."""
        for key, value in patch.items():
            if key not in DEFAULT_SETTINGS:
                continue
            kind = type(DEFAULT_SETTINGS[key])
            try:
                value = kind(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if key in ("quiet_start", "quiet_end") and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
                continue
            if key in CHOICES and value not in CHOICES[key]:
                continue
            if key == "relay_url" and (value := relay_address(value)) is None:
                continue
            if key in LIMITS:
                low, high = LIMITS[key]
                if value != value:  # not a number
                    continue
                value = kind(min(max(value, low), high))
            self.settings[key] = value

    async def update_settings(self, patch: dict[str, Any]) -> None:
        before = dict(self.settings)
        self._change(patch)
        s = self.settings
        self._save()
        self._apply()
        if s["chats_at_once"] != before["chats_at_once"]:
            self.chat_slots = asyncio.Semaphore(s["chats_at_once"])  # answers under way finish on the old one
        if s["relay_url"] != before["relay_url"] and self.ws:
            await self.ws.close()  # run_relay connects again, to the new one
        elif any(s[key] != before[key] for key in ("seats", "standing_code")):
            await self._register()
        await self.check_safety()
        await self.emit_state()

    def _apply(self) -> None:
        self.watcher.watch_input = self.settings["pause_on_input"]
        self.awake.set(self.settings["keep_awake"])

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
            if tick % 5 == 0 and self.peers:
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
        self._apply()
        loops = [self.run_relay(), self.watcher.run(), self.job_loop(), self.safety_loop()]
        try:
            await asyncio.gather(*(self._spawn(c) for c in loops))
        except asyncio.CancelledError:
            pass

    async def stop(self) -> None:
        self._stopping = True
        self.awake.set(False)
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
    daemon = HostDaemon(relay_url=args.relay, name=args.name, demo=args.demo, config_path=CONFIG_PATH)
    if args.preset:
        await daemon.use_preset(args.preset)
    print(f"AnyGPU host '{daemon.name}' · relay {args.relay} · backend {daemon.runner.backend}")
    print("Commands: y/n = answer request · g = toggle simulated gaming · k = panic kick · q = quit")

    def show(event: dict[str, Any]) -> None:
        kind = event["type"]
        if kind == "state":
            st = event["state"]
            if st["code_display"] and st["code_display"] != getattr(show, "last", None):
                show.last = st["code_display"]  # type: ignore[attr-defined]
                print(f"\n  Your code: {st['code_display']}  ({'new one in ' + str(round(st['code_expires_in'] / 60)) + ' min' if st['code_expires_in'] else 'stays the same'})")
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
    parser.add_argument("--preset", choices=list(PRESETS), default=None)
    parser.add_argument("--demo", action="store_true", help="single-laptop demo: don't pause on mouse/keyboard input")
    asyncio.run(_cli(parser.parse_args()))


if __name__ == "__main__":
    main()
