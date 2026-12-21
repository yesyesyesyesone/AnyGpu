"""Activity & game watcher: polls every 250ms and fires an eviction callback the moment the
host's owner touches their machine or launches a game.

Idle time sources
    macOS    ioreg -c IOHIDSystem  -> HIDIdleTime (nanoseconds)
    Windows  user32.GetLastInputInfo
    Linux    xprintidle (if installed), otherwise input watching is unavailable

Hysteresis: we pause when input is seen in the last `active_threshold` seconds, but only
resume after `resume_after` seconds of no input, so work doesn't flap on and off.
"""

from __future__ import annotations

import asyncio
import inspect
import platform
import re
import shutil
import subprocess
import time
from typing import Awaitable, Callable, Iterable

import psutil

# Lowercase process names, without .exe. Launchers (Steam, Epic) alone don't count as gaming.
GAME_PROCESSES = {
    "cs2", "csgo", "valorant-win64-shipping", "fortniteclient-win64-shipping", "league of legends",
    "r5apex", "r5apex_dx12", "overwatch", "rocketleague", "dota2", "gta5", "gta5_enhanced",
    "eldenring", "cyberpunk2077", "robloxplayerbeta", "minecraft", "javaw-minecraft",
    "rainbowsix", "destiny2", "bg3", "bg3_dx11", "witcher3", "palworld-win64-shipping",
    "helldivers2", "marvel-win64-shipping", "deadlock", "pubg", "tslgame", "warzone", "cod",
    "baldur's gate 3", "hogwartslegacy", "starfield", "forzahorizon5", "rdr2",
}

Callback = Callable[[str], Awaitable[None] | None]


def _parse_ioreg_idle(text: str) -> float | None:
    m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', text)
    return int(m.group(1)) / 1e9 if m else None


def _idle_macos() -> float | None:
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem", "-r", "-k", "HIDIdleTime"],
                             capture_output=True, text=True, timeout=1).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return _parse_ioreg_idle(out)


def _idle_windows() -> float | None:
    import ctypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):  # type: ignore[attr-defined]
        return None
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF  # type: ignore[attr-defined]
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0


def _idle_linux() -> float | None:
    if not shutil.which("xprintidle"):
        return None
    try:
        out = subprocess.run(["xprintidle"], capture_output=True, text=True, timeout=1).stdout
        return int(out.strip()) / 1000.0
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def system_idle_seconds() -> float | None:
    """Seconds since the last keyboard/mouse input, or None if this OS can't tell us."""
    system = platform.system()
    if system == "Darwin":
        return _idle_macos()
    if system == "Windows":
        return _idle_windows()
    if system == "Linux":
        return _idle_linux()
    return None


def running_processes() -> Iterable[str]:
    for proc in psutil.process_iter(["name"]):
        name = proc.info.get("name")
        if name:
            yield name


def find_game(names: Iterable[str], games: set[str] = GAME_PROCESSES) -> str | None:
    for name in names:
        key = name.lower().removesuffix(".exe")
        if key in games:
            return name
    return None


class ActivityWatcher:
    def __init__(
        self,
        on_active: Callback,
        on_idle: Callback,
        poll_interval: float = 0.25,
        active_threshold: float = 1.0,
        resume_after: float = 60.0,
        watch_input: bool = True,
        watch_games: bool = True,
        idle_fn: Callable[[], float | None] = system_idle_seconds,
        process_fn: Callable[[], Iterable[str]] = running_processes,
    ):
        self.on_active = on_active
        self.on_idle = on_idle
        self.poll_interval = poll_interval
        self.active_threshold = active_threshold
        self.resume_after = resume_after
        self.watch_input = watch_input
        self.watch_games = watch_games
        self.idle_fn = idle_fn
        self.process_fn = process_fn
        self.simulated = False
        self.reason: str | None = None  # why we're paused right now, or None
        self.last_check_ms = 0.0
        self._wake = asyncio.Event()
        self._stopped = False

    def simulate_gaming(self, on: bool) -> None:
        """The demo button: behaves exactly like a real game launch, without waiting for the next tick."""
        self.simulated = on
        self._wake.set()

    def _current_reason(self) -> str | None:
        if self.simulated:
            return "gaming (simulated)"
        if self.watch_games:
            game = find_game(self.process_fn())
            if game:
                return f"gaming: {game}"
        if self.watch_input:
            idle = self.idle_fn()
            if idle is not None:
                limit = self.resume_after if self.reason == "owner active" else self.active_threshold
                if idle < limit:
                    return "owner active"
        return None

    async def check_once(self) -> str | None:
        start = time.perf_counter()
        reason = await asyncio.to_thread(self._current_reason)
        self.last_check_ms = (time.perf_counter() - start) * 1000
        if reason and not self.reason:
            self.reason = reason
            await _call(self.on_active, reason)
        elif reason and reason != self.reason:
            self.reason = reason  # e.g. "owner active" -> "gaming: cs2", still paused
        elif not reason and self.reason:
            previous, self.reason = self.reason, None
            await _call(self.on_idle, previous)
        return self.reason

    async def run(self) -> None:
        while not self._stopped:
            await self.check_once()
            self._wake.clear()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.poll_interval)
            except asyncio.TimeoutError:
                pass

    def stop(self) -> None:
        self._stopped = True
        self._wake.set()


async def _call(cb: Callback, arg: str) -> None:
    result = cb(arg)
    if inspect.isawaitable(result):
        await result
