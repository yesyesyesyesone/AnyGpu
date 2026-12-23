"""The relay this app runs for itself, and the ways in to it.

Normally only this computer can reach it. When the owner turns on Wi-Fi sharing, the same relay is
also opened to the local network, where it shows the Borrow page to any browser. The owner's own
controls (ui/server.py) are never opened to the network.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
from typing import Any

import psutil
import uvicorn

from relay.server import MAX_MESSAGE_BYTES
from relay.server import create_app as create_relay

NOT_WIFI = re.compile(r"^(lo|utun|tun|tap|ppp|ipsec|wg|bridge|br-|docker|veth|vmnet|vbox|virbr|awdl|llw|zt|tailscale)|vEthernet|Loopback", re.I)


class QuietServer(uvicorn.Server):
    """Leaves Ctrl+C to the main server."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


class Door:
    """One address the relay listens on."""

    def __init__(self, app: Any, host: str, port: int):
        self.app, self.host, self.port = app, host, port
        self.server: QuietServer | None = None
        self.task: asyncio.Task | None = None

    async def open(self) -> int:
        """Start listening and return the port: the usual one, or any free one if another program has it."""
        sock = socket.socket()
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self.host, self.port))
        except OSError:
            sock.bind((self.host, 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(self.app, log_level="warning", lifespan="off", ws_max_size=MAX_MESSAGE_BYTES)
        self.server = QuietServer(config)
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        while not self.server.started and not self.task.done():
            await asyncio.sleep(0.01)
        return port

    async def close(self) -> None:
        if self.server and self.task:
            self.server.should_exit = self.server.force_exit = True
            await asyncio.gather(self.task, return_exceptions=True)
        self.server = self.task = None


def network_address() -> str | None:
    """This computer's address on the Wi-Fi or cable, not a VPN's."""
    usable = {}
    stats = psutil.net_if_stats()
    for name, addresses in psutil.net_if_addrs().items():
        if NOT_WIFI.search(name) or not (name in stats and stats[name].isup):
            continue
        for address in addresses:
            if address.family == socket.AF_INET and ipaddress.ip_address(address.address).is_private and not address.address.startswith(("127.", "169.254.")):
                usable[address.address] = name
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))  # sends nothing: it only asks which address would be used
        if probe.getsockname()[0] in usable:
            return probe.getsockname()[0]
    return next(iter(usable), None)


class LocalRelay:
    def __init__(self, port: int = 8766, wifi_port: int = 8767):
        self.app = create_relay()
        self.inside, self.wifi = Door(self.app, "127.0.0.1", port), Door(self.app, "0.0.0.0", wifi_port)
        self.wifi_port: int | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> str:
        return f"ws://127.0.0.1:{await self.inside.open()}/ws"

    async def share(self, on: bool) -> None:
        async with self._lock:
            if on and self.wifi_port is None:
                self.wifi_port = await self.wifi.open()
            elif not on and self.wifi_port is not None:
                self.wifi_port = None
                await self.wifi.close()

    def wifi_url(self) -> str | None:
        address = network_address() if self.wifi_port else None
        return f"http://{address}:{self.wifi_port}/" if address else None

    async def stop(self) -> None:
        await self.share(False)
        await self.inside.close()
