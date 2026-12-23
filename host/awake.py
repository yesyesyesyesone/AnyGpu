"""Keeps the computer from falling asleep while it's lending around the clock. The screen can still turn off.

A laptop whose lid is closed sleeps anyway, unless it's plugged in with an external screen.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess


class KeepAwake:
    def __init__(self) -> None:
        self.on = False
        self._helper: subprocess.Popen | None = None

    def set(self, on: bool) -> None:
        if on == self.on:
            return
        self.on = on
        if platform.system() == "Windows":
            import ctypes

            continuous, system_required = 0x80000000, 0x00000001
            ctypes.windll.kernel32.SetThreadExecutionState(continuous | (system_required if on else 0))  # type: ignore[attr-defined]
        elif on:
            self._helper = self._start()
        elif self._helper:
            self._helper.terminate()
            self._helper.wait()
            self._helper = None

    @staticmethod
    def _start() -> subprocess.Popen | None:
        """Both of these also end by themselves if AnyGPU quits or crashes."""
        me = str(os.getpid())
        if platform.system() == "Darwin":
            cmd = ["/usr/bin/caffeinate", "-i", "-s", "-w", me]
        elif shutil.which("systemd-inhibit"):
            cmd = ["systemd-inhibit", "--what=idle:sleep", "--who=AnyGPU", "--why=Lending around the clock", "tail", f"--pid={me}", "-f", "/dev/null"]
        else:
            return None
        try:
            return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return None
