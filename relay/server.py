"""AnyGPU pairing relay.

One WebSocket endpoint (/ws). Every message is a JSON object with a "type".

Host flow
    -> {"type": "register_host", "name": "Jeremy's Mac Studio"}          one friend at a time
    -> {"type": "register_host", "name": "...", "seats": 25,             an open door for many people:
        "standing": "482910337", "key": "..."}                           a 9-digit code that stays the same
       (sent again at any time to change these; nobody connected is dropped)
    <- {"type": "code", "code": "482910", "display": "482 910", "expires_in": 600, "page": true}
       (a fresh code is pushed whenever a one-time code expires, is used, or is burned.
       A standing code has no expires_in. page: this relay also serves the Borrow page)
    <- {"type": "pair_request", "borrower_id": "...", "borrower_name": "...", "client_id": "..."}
    -> {"type": "pair_response", "borrower_id": "...", "allow": true | false}
    -> {"type": "kick"}                                  everyone, or with "peer_id" one person

Borrower flow
    -> {"type": "connect", "code": "482 910", "name": "Sam's MacBook Air", "client_id": "..."}
    <- {"type": "waiting_approval", "host_name": "..."}
    <- {"type": "paired", "peer_name": "..."}  or  {"type": "denied", "reason": "..."}

Security
    * One-time codes are 6 random digits, work once, and expire after code_ttl (10 minutes).
    * Standing codes are 9 digits. The host makes one up and holds it with a secret key, so
      nobody else can answer to that code while the host is away.
    * 3 wrong guesses from one IP lock that IP out for lockout_seconds, and every unclaimed
      one-time code on the relay is burned and replaced, so the guesses are wasted.
    * Nothing is linked until the host answers Allow (its owner can have it answer by itself).

After pairing, any message whose type is not a control type below is forwarded. To the host it
gains "from": "borrower" and "peer_id". To a borrower it gains "from": "host"; the host names the
borrower in "to", or leaves that out to reach everyone.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse

CONTROL_TYPES = {"register_host", "connect", "pair_response", "kick", "ping"}
MAX_MESSAGE_BYTES = 16 * 1024 * 1024  # job outputs travel base64-encoded
MAX_SEATS = 50
STANDING_DIGITS = 9
UI_DIR, WEB_DIR = (Path(__file__).resolve().parent.parent / name for name in ("ui", "web"))


class Peer:
    def __init__(self, ws: WebSocket, ip: str):
        self.ws = ws
        self.ip = ip
        self.id = secrets.token_hex(8)
        self.role: str | None = None  # "host" | "borrower"
        self.name = ""
        # host only
        self.code: str | None = None
        self.code_expires = float("inf")
        self.seats = 1
        self.standing: str | None = None  # the code it keeps, instead of one-time codes
        self.partners: dict[str, Peer] = {}
        self.pending: dict[str, Peer] = {}  # borrowers waiting for Allow/Deny
        self.rotate_task: asyncio.Task | None = None
        # borrower only
        self.partner: Peer | None = None
        self.waiting_on: Peer | None = None
        self.client_id = ""
        self.approval_task: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self.closed = False

    async def send(self, msg: dict[str, Any]) -> None:
        if self.closed:
            return
        async with self._send_lock:
            try:
                await self.ws.send_text(json.dumps(msg))
            except Exception:
                self.closed = True


class Relay:
    def __init__(
        self,
        code_ttl: float = 600,
        max_strikes: int = 3,
        lockout_seconds: float = 300,
        approval_timeout: float = 300,
        page: bool = False,
    ):
        self.page = page
        self.code_ttl = code_ttl
        self.max_strikes = max_strikes
        self.lockout_seconds = lockout_seconds
        self.approval_timeout = approval_timeout
        self.codes: dict[str, Peer] = {}
        self.strikes: dict[str, tuple[int, float]] = {}  # ip -> (count, last strike time)
        self.locked_until: dict[str, float] = {}
        self.keys: dict[str, bytes] = {}  # standing code -> hash of its host's key

    # ---------- codes ----------

    def _new_code(self) -> str:
        while True:
            code = f"{secrets.randbelow(1_000_000):06d}"
            if code not in self.codes:
                return code

    def _drop_code(self, host: Peer) -> None:
        if host.code and self.codes.get(host.code) is host:
            del self.codes[host.code]
        host.code = None

    async def issue_code(self, host: Peer) -> None:
        self._drop_code(host)
        if host.closed:
            return
        code = host.standing or self._new_code()
        host.code = code
        self.codes[code] = host
        if host.rotate_task and host.rotate_task is not asyncio.current_task():
            host.rotate_task.cancel()
        if host.standing:
            host.rotate_task, host.code_expires = None, float("inf")
        else:
            host.code_expires = time.monotonic() + self.code_ttl
            host.rotate_task = asyncio.create_task(self._rotate_after_ttl(host, code))
        await host.send({
            "type": "code",
            "code": code,
            "display": " ".join(code[i:i + 3] for i in range(0, len(code), 3)),
            "expires_in": None if host.standing else self.code_ttl,
            "page": self.page,
        })

    def _claim(self, host: Peer, code: str, key: str) -> bool:
        """Give a host the standing code it asks for, unless someone else holds it."""
        if len(code) != STANDING_DIGITS or not code.isdigit() or len(key) < 16:
            return False
        holder, proof = self.codes.get(code), hashlib.sha256(key.encode()).digest()
        if not secrets.compare_digest(self.keys.get(code, proof), proof):
            return False
        if holder and holder is not host:  # the same host coming back before its old connection was noticed as dead
            self._drop_code(holder)
        if len(self.keys) > 10_000:
            self.keys = {c: k for c, k in self.keys.items() if c in self.codes}
        self.keys[code] = proof
        return True

    async def _rotate_after_ttl(self, host: Peer, code: str) -> None:
        await asyncio.sleep(self.code_ttl)
        if host.code == code and not host.closed:
            await self.issue_code(host)

    def _lookup(self, code: str) -> Peer | None:
        host = self.codes.get(code)
        if host is None or host.closed or time.monotonic() > host.code_expires:
            return None
        return host

    # ---------- brute-force lockout ----------

    def _lock_remaining(self, ip: str) -> float:
        until = self.locked_until.get(ip, 0)
        remaining = until - time.monotonic()
        if remaining <= 0:
            self.locked_until.pop(ip, None)
            return 0
        return remaining

    async def _strike(self, ip: str) -> dict[str, Any]:
        now = time.monotonic()
        count, last = self.strikes.get(ip, (0, now))
        if now - last > self.lockout_seconds:
            count = 0
        count += 1
        if count < self.max_strikes:
            self.strikes[ip] = (count, now)
            return {"type": "error", "reason": "invalid_code", "strikes_left": self.max_strikes - count}

        self.strikes.pop(ip, None)
        self.locked_until[ip] = now + self.lockout_seconds
        # Burn every unclaimed code so nothing learned from the misses is useful.
        for host in list(self.codes.values()):
            if not host.standing:  # those are too long to stumble on, and people have saved them
                await self.issue_code(host)
        if len(self.locked_until) > 10_000:
            self.locked_until = {k: v for k, v in self.locked_until.items() if v > now}
        return {"type": "error", "reason": "locked", "retry_in": round(self.lockout_seconds)}

    # ---------- pairing ----------

    async def connect(self, borrower: Peer, msg: dict[str, Any]) -> None:
        if borrower.role == "host":
            await borrower.send({"type": "error", "reason": "already_host"})
            return
        if borrower.partner or borrower.waiting_on:
            await borrower.send({"type": "error", "reason": "already_connected"})
            return
        remaining = self._lock_remaining(borrower.ip)
        if remaining:
            await borrower.send({"type": "error", "reason": "locked", "retry_in": round(remaining)})
            return

        code = "".join(ch for ch in str(msg.get("code", "")) if ch.isdigit())
        host = self._lookup(code) if len(code) in (6, STANDING_DIGITS) else None
        if host is None:
            await borrower.send(await self._strike(borrower.ip))
            return

        self.strikes.pop(borrower.ip, None)
        if len(host.partners) + len(host.pending) >= host.seats:
            await borrower.send({"type": "error", "reason": "full", "seats": host.seats})
            return
        if not host.standing:
            self._drop_code(host)  # works once
        borrower.role = "borrower"
        borrower.name = str(msg.get("name") or "A friend")[:60]
        borrower.client_id = str(msg.get("client_id") or "")[:64]
        borrower.waiting_on = host
        host.pending[borrower.id] = borrower
        borrower.approval_task = asyncio.create_task(self._approval_timeout(host, borrower))
        await borrower.send({"type": "waiting_approval", "host_name": host.name})
        await host.send({"type": "pair_request", "borrower_id": borrower.id, "borrower_name": borrower.name, "client_id": borrower.client_id})

    async def _approval_timeout(self, host: Peer, borrower: Peer) -> None:
        await asyncio.sleep(self.approval_timeout)
        if borrower.id in host.pending:
            await self._reject(host, borrower, "timeout")
            await host.send({"type": "pair_cancelled", "reason": "timeout", "borrower_id": borrower.id})
            await self._refresh(host)

    def _answered(self, host: Peer, borrower: Peer) -> None:
        host.pending.pop(borrower.id, None)
        borrower.waiting_on = None
        if borrower.approval_task and borrower.approval_task is not asyncio.current_task():
            borrower.approval_task.cancel()

    async def _reject(self, host: Peer, borrower: Peer, reason: str) -> None:
        self._answered(host, borrower)
        await borrower.send({"type": "denied", "reason": reason})

    async def _refresh(self, host: Peer) -> None:
        """A one-time code was used up: hand out the next one, once there's room for someone."""
        if not host.code and len(host.partners) + len(host.pending) < host.seats:
            await self.issue_code(host)

    async def pair_response(self, host: Peer, msg: dict[str, Any]) -> None:
        if host.role != "host":
            await host.send({"type": "error", "reason": "not_host"})
            return
        wanted = msg.get("borrower_id")
        borrower = host.pending.get(str(wanted)) if wanted else next(iter(host.pending.values()), None)
        if borrower is None:
            await host.send({"type": "error", "reason": "no_pending_request"})
            return
        if msg.get("allow") is True:
            self._answered(host, borrower)
            host.partners[borrower.id], borrower.partner = borrower, host
            await host.send({"type": "paired", "peer_name": borrower.name, "peer_id": borrower.id, "client_id": borrower.client_id})
            await borrower.send({"type": "paired", "peer_name": host.name, "peer_id": host.id})
        else:
            await self._reject(host, borrower, "closed" if msg.get("reason") == "closed" else "host_denied")
        await self._refresh(host)

    async def kick(self, host: Peer, msg: dict[str, Any]) -> None:
        if host.role != "host":
            await host.send({"type": "error", "reason": "not_host"})
            return
        one = msg.get("peer_id")
        for borrower in list(host.pending.values()):
            if one in (None, borrower.id):
                await self._reject(host, borrower, "host_denied")
        for borrower in list(host.partners.values()):
            if one in (None, borrower.id):
                del host.partners[borrower.id]
                borrower.partner = None
                await borrower.send({"type": "kicked"})
        if one is None:
            await self.issue_code(host)
        else:
            await self._refresh(host)

    # ---------- lifecycle ----------

    async def register_host(self, peer: Peer, msg: dict[str, Any]) -> None:
        if peer.role == "borrower":
            await peer.send({"type": "error", "reason": "already_borrower"})
            return
        first, before = peer.role is None, peer.standing
        peer.role = "host"
        peer.name = str(msg.get("name") or "A friend's rig")[:60]
        seats = msg.get("seats", 1)
        peer.seats = max(1, min(seats, MAX_SEATS)) if isinstance(seats, int) else 1
        code = str(msg.get("standing") or "")
        if code and not self._claim(peer, code, str(msg.get("key") or "")):
            await peer.send({"type": "error", "reason": "code_taken"})
            code = ""
        peer.standing = code or None
        if first or peer.standing != before:
            self._drop_code(peer)
        await self._refresh(peer)

    async def disconnect(self, peer: Peer) -> None:
        peer.closed = True
        for task in (peer.rotate_task, peer.approval_task):
            if task:
                task.cancel()
        if peer.role == "host":
            self._drop_code(peer)
            for borrower in list(peer.pending.values()):
                await self._reject(peer, borrower, "host_offline")
            for borrower in peer.partners.values():
                borrower.partner = None
                await borrower.send({"type": "peer_disconnected"})
        elif host := peer.waiting_on or peer.partner:
            if host.pending.pop(peer.id, None):
                await host.send({"type": "pair_cancelled", "reason": "borrower_left", "borrower_id": peer.id})
            elif host.partners.pop(peer.id, None):
                await host.send({"type": "peer_disconnected", "peer_id": peer.id})
            await self._refresh(host)

    async def _forward(self, peer: Peer, msg: dict[str, Any]) -> None:
        msg["from"] = peer.role
        if peer.partner:
            await peer.partner.send({**msg, "peer_id": peer.id})
            return
        to = msg.pop("to", None)
        for borrower in [peer.partners[to]] if to in peer.partners else [] if to else list(peer.partners.values()):
            await borrower.send(msg)

    async def handle(self, peer: Peer, raw: str) -> None:
        if len(raw) > MAX_MESSAGE_BYTES:
            await peer.send({"type": "error", "reason": "too_large"})
            return
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            msg = None
        if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
            await peer.send({"type": "error", "reason": "bad_json"})
            return

        kind = msg["type"]
        if kind == "ping":
            await peer.send({"type": "pong"})
        elif kind == "register_host":
            await self.register_host(peer, msg)
        elif kind == "connect":
            await self.connect(peer, msg)
        elif kind == "pair_response":
            await self.pair_response(peer, msg)
        elif kind == "kick":
            await self.kick(peer, msg)
        elif peer.partner or peer.partners:
            await self._forward(peer, msg)
        else:
            await peer.send({"type": "error", "reason": "not_paired"})


def client_ip(ws: WebSocket) -> str:
    # Behind Render/Fly the socket peer is the proxy; only trust the header when told to.
    if os.environ.get("ANYGPU_TRUST_PROXY") == "1":
        forwarded = ws.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return ws.client.host if ws.client else "unknown"


def serve_page(app: FastAPI) -> None:
    """The Borrow half of the app window, so a friend needs only a browser. The Lend half is never served from here:
    its controls live on /ws/host, which only the owner's own app has."""
    page = (UI_DIR / "index.html").read_text(encoding="utf-8").replace("<html ", "<html data-join ", 1)
    fresh = {"Cache-Control": "no-cache"}

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        return HTMLResponse(page, headers=fresh)

    def serve_file(url: str, path: Path) -> None:
        app.add_api_route(url, lambda: FileResponse(path, headers=fresh), methods=["GET"])

    for path in sorted(UI_DIR.iterdir()):
        if path.suffix in (".css", ".js"):
            serve_file(f"/static/{path.name}", path)
    for name in ("logo-mono.svg", "logo-mono-dark.svg", "icon.svg", "gaming-pc.webp", "topography-bg.js"):
        serve_file(f"/{name}", WEB_DIR / name)


def create_app(**settings: Any) -> FastAPI:
    app = FastAPI(title="AnyGPU Relay", docs_url=None, redoc_url=None, openapi_url=None)
    page = UI_DIR.is_dir() and WEB_DIR.is_dir()  # a relay can also be put online on its own
    relay = Relay(page=page, **settings)
    app.state.relay = relay
    if page:
        serve_page(app)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        peer = Peer(ws, client_ip(ws))
        try:
            while True:
                await relay.handle(peer, await ws.receive_text())
        except WebSocketDisconnect:
            pass
        finally:
            await relay.disconnect(peer)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    # Render/Fly set PORT and need 0.0.0.0; locally we stay on loopback.
    port = int(os.environ.get("PORT", "8766"))
    host = os.environ.get("HOST", "0.0.0.0" if "PORT" in os.environ else "127.0.0.1")
    uvicorn.run(app, host=host, port=port, ws_max_size=MAX_MESSAGE_BYTES)
