"""AnyGPU pairing relay.

One WebSocket endpoint (/ws). Every message is a JSON object with a "type".

Host flow
    -> {"type": "register_host", "name": "Jeremy's Mac Studio"}
    <- {"type": "code", "code": "482910", "display": "482 910", "expires_in": 60}
       (a fresh code is pushed whenever the old one expires, is used, or is burned)
    <- {"type": "pair_request", "borrower_id": "...", "borrower_name": "..."}
    -> {"type": "pair_response", "allow": true | false}
    -> {"type": "kick"}                                  Panic Kick

Borrower flow
    -> {"type": "connect", "code": "482 910", "name": "Sam's MacBook Air"}
    <- {"type": "waiting_approval", "host_name": "..."}
    <- {"type": "paired", "peer_name": "..."}  or  {"type": "denied", "reason": "..."}

Security
    * Codes are 6 random digits, single-use, and expire after CODE_TTL (60s).
    * 3 wrong guesses from one IP lock that IP out for LOCKOUT_SECONDS, and every
      unclaimed code on the relay is burned and replaced, so the guesses are wasted.
    * Nothing is linked until the host explicitly answers Allow.

After pairing, any message whose type is not a control type below is forwarded to
the peer unchanged, with "from": "host" | "borrower" added (hardware stats, LLM
streams, job requests, logs, outputs, auto-pause status...).
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

CONTROL_TYPES = {"register_host", "connect", "pair_response", "kick", "ping"}
MAX_MESSAGE_BYTES = 16 * 1024 * 1024  # job outputs travel base64-encoded


class Peer:
    def __init__(self, ws: WebSocket, ip: str):
        self.ws = ws
        self.ip = ip
        self.id = secrets.token_hex(8)
        self.role: str | None = None  # "host" | "borrower"
        self.name = ""
        self.partner: Peer | None = None
        # host only
        self.code: str | None = None
        self.code_expires = 0.0
        self.pending: Peer | None = None  # borrower waiting for Allow/Deny
        self.rotate_task: asyncio.Task | None = None
        self.approval_task: asyncio.Task | None = None
        # borrower only
        self.waiting_on: Peer | None = None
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
        code_ttl: float = 60,
        max_strikes: int = 3,
        lockout_seconds: float = 300,
        approval_timeout: float = 60,
    ):
        self.code_ttl = code_ttl
        self.max_strikes = max_strikes
        self.lockout_seconds = lockout_seconds
        self.approval_timeout = approval_timeout
        self.codes: dict[str, Peer] = {}
        self.strikes: dict[str, tuple[int, float]] = {}  # ip -> (count, last strike time)
        self.locked_until: dict[str, float] = {}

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
        code = self._new_code()
        host.code = code
        host.code_expires = time.monotonic() + self.code_ttl
        self.codes[code] = host
        if host.rotate_task and host.rotate_task is not asyncio.current_task():
            host.rotate_task.cancel()
        host.rotate_task = asyncio.create_task(self._rotate_after_ttl(host, code))
        await host.send({
            "type": "code",
            "code": code,
            "display": f"{code[:3]} {code[3:]}",
            "expires_in": self.code_ttl,
        })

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
        host = self._lookup(code) if len(code) == 6 else None
        if host is None:
            await borrower.send(await self._strike(borrower.ip))
            return

        self.strikes.pop(borrower.ip, None)
        self._drop_code(host)  # single-use
        borrower.role = "borrower"
        borrower.name = str(msg.get("name") or "A friend")[:60]
        borrower.waiting_on = host
        host.pending = borrower
        host.approval_task = asyncio.create_task(self._approval_timeout(host, borrower))
        await borrower.send({"type": "waiting_approval", "host_name": host.name})
        await host.send({"type": "pair_request", "borrower_id": borrower.id, "borrower_name": borrower.name})

    async def _approval_timeout(self, host: Peer, borrower: Peer) -> None:
        await asyncio.sleep(self.approval_timeout)
        if host.pending is borrower:
            await self._reject(host, borrower, "timeout")
            await host.send({"type": "pair_cancelled", "reason": "timeout"})
            await self.issue_code(host)

    async def _reject(self, host: Peer, borrower: Peer, reason: str) -> None:
        host.pending = None
        borrower.waiting_on = None
        await borrower.send({"type": "denied", "reason": reason})

    async def pair_response(self, host: Peer, msg: dict[str, Any]) -> None:
        if host.role != "host":
            await host.send({"type": "error", "reason": "not_host"})
            return
        borrower = host.pending
        if borrower is None:
            await host.send({"type": "error", "reason": "no_pending_request"})
            return
        if host.approval_task and host.approval_task is not asyncio.current_task():
            host.approval_task.cancel()

        if msg.get("allow") is True:
            host.pending = None
            borrower.waiting_on = None
            host.partner, borrower.partner = borrower, host
            await host.send({"type": "paired", "peer_name": borrower.name, "peer_id": borrower.id})
            await borrower.send({"type": "paired", "peer_name": host.name, "peer_id": host.id})
        else:
            await self._reject(host, borrower, "host_denied")
            await self.issue_code(host)

    async def kick(self, host: Peer) -> None:
        if host.role != "host":
            await host.send({"type": "error", "reason": "not_host"})
            return
        if host.pending:
            await self._reject(host, host.pending, "host_denied")
        borrower = host.partner
        if borrower:
            host.partner = borrower.partner = None
            await borrower.send({"type": "kicked"})
        await self.issue_code(host)

    # ---------- lifecycle ----------

    async def register_host(self, peer: Peer, msg: dict[str, Any]) -> None:
        if peer.role == "borrower":
            await peer.send({"type": "error", "reason": "already_borrower"})
            return
        peer.role = "host"
        peer.name = str(msg.get("name") or "A friend's rig")[:60]
        if peer.partner or peer.pending:
            return
        await self.issue_code(peer)

    async def disconnect(self, peer: Peer) -> None:
        peer.closed = True
        for task in (peer.rotate_task, peer.approval_task):
            if task:
                task.cancel()
        if peer.role == "host":
            self._drop_code(peer)
            if peer.pending:
                await self._reject(peer, peer.pending, "host_offline")
            if peer.partner:
                peer.partner.partner = None
                await peer.partner.send({"type": "peer_disconnected"})
        elif peer.role == "borrower":
            host = peer.waiting_on or peer.partner
            if host and host.pending is peer:
                host.pending = None
                if host.approval_task:
                    host.approval_task.cancel()
                await host.send({"type": "pair_cancelled", "reason": "borrower_left"})
                await self.issue_code(host)
            elif host and host.partner is peer:
                host.partner = None
                await host.send({"type": "peer_disconnected"})
                await self.issue_code(host)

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
            await self.kick(peer)
        elif peer.partner is None:
            await peer.send({"type": "error", "reason": "not_paired"})
        else:
            msg["from"] = peer.role
            await peer.partner.send(msg)


def client_ip(ws: WebSocket) -> str:
    # Behind Render/Fly the socket peer is the proxy; only trust the header when told to.
    if os.environ.get("ANYGPU_TRUST_PROXY") == "1":
        forwarded = ws.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return ws.client.host if ws.client else "unknown"


def create_app(**settings: Any) -> FastAPI:
    app = FastAPI(title="AnyGPU Relay")
    relay = Relay(**settings)
    app.state.relay = relay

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
