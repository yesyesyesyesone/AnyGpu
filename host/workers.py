"""Native workers: an Ollama proxy with instant VRAM flush, and a compute runner for
Blender renders and host-approved Python scripts.

Nothing here runs in Docker: Blender and Ollama run natively so Macs get Metal and
NVIDIA PCs get CUDA/OptiX.

Security note: jobs run inside the operating system's own sandbox (see sandbox.py): no access to
the host's files, the network or other apps. Whatever they leave in their output folder is still
theirs, so it's opened without following links. Where there is no sandbox (Windows), Python jobs
are refused unless the owner turns that rule off, and Blender runs with scripts disabled.
"""

from __future__ import annotations

import asyncio
import base64
import glob
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Awaitable, BinaryIO, Callable

import httpx
import psutil

from . import sandbox
from .hardware import NO_CONSOLE, OLLAMA_URL

LogFn = Callable[[str], Awaitable[None] | None]


# --------------------------------------------------------------------------- Ollama


class OllamaProxy:
    """Streams /api/generate from the host's Ollama and can flush VRAM on demand."""

    def __init__(self, base_url: str = OLLAMA_URL):
        self.base_url = base_url.rstrip("/")
        self._streams: set[asyncio.Task] = set()
        self._used_models: set[str] = set()

    async def generate(self, model: str, prompt: str, on_token: Callable[[str, float], Awaitable[None]],
                       keep_loaded: bool = False) -> dict[str, Any]:
        """Stream tokens to on_token(token, live_tps). Returns final stats. keep_loaded: the model stays in memory, ready for the next person.

        Cancelled (raises CancelledError) if evict() is called mid-stream.
        """
        task = asyncio.current_task()
        assert task is not None
        self._streams.add(task)
        self._used_models.add(model)
        start = time.perf_counter()
        count = 0
        final: dict[str, Any] = {}
        body: dict[str, Any] = {"model": model, "prompt": prompt, "stream": True, **({"keep_alive": -1} if keep_loaded else {})}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=300)) as client:
                async with client.stream("POST", f"{self.base_url}/api/generate", json=body) as r:
                    if r.status_code != 200:
                        text = (await r.aread()).decode(errors="replace")[:300]
                        raise RuntimeError(f"Ollama returned {r.status_code}: {text}")
                    async for line in r.aiter_lines():
                        if not line.strip():
                            continue
                        chunk = json.loads(line)
                        if chunk.get("error"):
                            raise RuntimeError(chunk["error"])
                        token = chunk.get("response", "")
                        if token:
                            count += 1
                            elapsed = time.perf_counter() - start
                            await on_token(token, count / elapsed if elapsed > 0 else 0.0)
                        if chunk.get("done"):
                            final = chunk
                            break
        finally:
            self._streams.discard(task)

        seconds = time.perf_counter() - start
        eval_count = final.get("eval_count") or count
        eval_ns = final.get("eval_duration") or 0
        tps = eval_count / (eval_ns / 1e9) if eval_ns else (count / seconds if seconds else 0.0)
        return {"tokens": eval_count, "tps": round(tps, 1), "seconds": round(seconds, 2)}

    async def loaded_models(self) -> list[str]:
        try:
            async with httpx.AsyncClient(timeout=1.0) as client:
                r = await client.get(f"{self.base_url}/api/ps")
                return [m["name"] for m in r.json().get("models", [])]
        except (httpx.HTTPError, ValueError, KeyError):
            return []

    async def evict(self) -> float:
        """Stop every in-flight stream and unload models with keep_alive: 0. Returns ms taken."""
        start = time.perf_counter()
        for task in list(self._streams):
            task.cancel()
        models = set(await self.loaded_models()) | self._used_models
        if models:
            async with httpx.AsyncClient(timeout=2.0) as client:
                async def unload(model: str) -> None:
                    try:
                        await client.post(f"{self.base_url}/api/generate",
                                          json={"model": model, "keep_alive": 0})
                    except httpx.HTTPError:
                        pass  # Ollama not running: nothing to flush
                await asyncio.gather(*(unload(m) for m in models))
        self._used_models.clear()
        return (time.perf_counter() - start) * 1000


# --------------------------------------------------------------------------- Compute jobs

SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")
RUN_SCRIPT = "--anygpu-run-script"
NO_LINKS = getattr(os, "O_NOFOLLOW", 0)


def find_blender() -> str | None:
    env = os.environ.get("ANYGPU_BLENDER")
    if env:
        return env
    found = shutil.which("blender")
    if found:
        return found
    system = platform.system()
    if system == "Darwin":
        app = "/Applications/Blender.app/Contents/MacOS/Blender"
        return app if os.path.exists(app) else None
    if system == "Windows":
        hits = sorted(glob.glob(r"C:\Program Files\Blender Foundation\Blender*\blender.exe"))
        return hits[-1] if hits else None
    return None


def blender_command(blender: str, blend_file: str, output_dir: str, backend: str,
                    frame_start: int = 1, frame_end: int | None = None) -> list[str]:
    """Headless render. --disable-autoexec MUST come before the .blend path, or the file's
    embedded Python scripts get a chance to run while it loads."""
    cmd = [blender, "--background", "--disable-autoexec", blend_file,
           "--render-output", os.path.join(output_dir, "frame_####"),
           "--render-format", "PNG"]
    if frame_end is None or frame_end == frame_start:
        cmd += ["--render-frame", str(frame_start)]
    else:
        cmd += ["--frame-start", str(frame_start), "--frame-end", str(frame_end), "--render-anim"]
    # Arguments after "--" go to Cycles; Eevee ignores them and uses the GPU anyway.
    cmd += ["--", "--cycles-device", backend]
    return cmd


@lru_cache(maxsize=1)
def find_python() -> str:
    """The Python that runs scripts. The desktop app is not a Python itself, so it looks for one that may have the
    owner's packages (PyTorch and so on), and otherwise uses the plain one it carries."""
    if os.environ.get("ANYGPU_PYTHON"):
        return os.environ["ANYGPU_PYTHON"]
    if not getattr(sys, "frozen", False):
        return sys.executable
    if platform.system() == "Windows":
        found = shutil.which("python")
        return found if found and "WindowsApps" not in found else sys.executable  # that one only opens the Microsoft Store
    for folder in ("/Library/Frameworks/Python.framework/Versions/Current/bin", "/opt/homebrew/bin", "/usr/local/bin"):
        if os.path.exists(f"{folder}/python3"):
            return f"{folder}/python3"
    return sys.executable


def python_command(script: str) -> list[str]:
    python = find_python()
    if getattr(sys, "frozen", False) and python == sys.executable:
        return [python, RUN_SCRIPT, script]  # desktop.py runs it
    # -I: isolated mode (ignores PYTHON* env vars and user site-packages); -u: unbuffered logs.
    return [python, "-I", "-u", script]


@lru_cache(maxsize=1)
def python_folders() -> list[str]:
    """What the sandbox lets a script read so that Python can start: its own installation and packages."""
    python = find_python()
    if python == sys.executable:
        if getattr(sys, "frozen", False):
            here = Path(sys.executable).resolve()
            return [str(here.parents[2] if here.parent.name == "MacOS" else here.parent)]  # the .app, or the program's folder
        return [sys.prefix, sys.base_prefix]
    out = subprocess.run([python, "-I", "-c", "import sys; print(sys.prefix); print(sys.base_prefix)"], capture_output=True, text=True, timeout=20, creationflags=NO_CONSOLE)
    return [*out.stdout.split("\n")[:2], os.path.dirname(os.path.realpath(python))]


def blender_folders(blender: str) -> list[str]:
    real = Path(blender).resolve()
    app = next((str(parent) for parent in real.parents if parent.suffix == ".app"), None)
    return [app or str(real.parent)]


def stripped_env(workdir: Path, outdir: Path) -> dict[str, str]:
    """A minimal environment: no API keys, tokens, or cloud credentials leak into jobs."""
    tmp = workdir / "tmp"
    tmp.mkdir(exist_ok=True)
    env = {
        "PATH": os.pathsep.join(p for p in ("/usr/local/bin", "/usr/bin", "/bin") if os.path.isdir(p)),
        "HOME": str(workdir),
        "TMPDIR": str(tmp),
        "TEMP": str(tmp),
        "TMP": str(tmp),
        "LANG": "en_US.UTF-8",
        "PYTHONUNBUFFERED": "1",
        "ANYGPU_OUTPUT_DIR": str(outdir),
    }
    if platform.system() == "Windows":
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC"):
            if key in os.environ:
                env[key] = os.environ[key]
        env["PATH"] = os.environ.get("SYSTEMROOT", r"C:\Windows") + r"\System32"
        env["USERPROFILE"] = str(workdir)
    return env


def dir_size(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


@dataclass
class Job:
    id: str
    kind: str  # "blender" | "python"
    filename: str
    owner: str  # borrower client_id, so outputs survive the borrower closing their laptop
    owner_name: str = ""
    params: dict[str, Any] = field(default_factory=dict)
    timeout: float = 0  # seconds, 0 for no limit
    size: int = 0  # bytes of the submitted file
    state: str = "awaiting_approval"  # -> queued -> running -> done | failed | timeout | cancelled
    workdir: Path = field(default_factory=lambda: Path(tempfile.mkdtemp(prefix="anygpu-job-")))
    exit_code: int | None = None
    error: str | None = None
    runtime_s: float = 0.0
    attempts: int = 0
    created: float = field(default_factory=time.time)
    finished: float | None = None
    stop_reason: str | None = None
    proc: asyncio.subprocess.Process | None = None

    @property
    def outdir(self) -> Path:
        return self.workdir / "output"

    @property
    def input_path(self) -> Path:
        return self.workdir / self.filename

    def outputs(self) -> list[dict[str, Any]]:
        """The files the job made. Links are left out: a job could point one at the owner's files, and we aren't in its sandbox."""
        if self.outdir.is_symlink() or not self.outdir.is_dir():
            return []
        found = [(p.name, p.lstat()) for p in sorted(self.outdir.iterdir())]
        return [{"name": name, "size": info.st_size} for name, info in found if stat.S_ISREG(info.st_mode)]

    def open_output(self, name: str) -> BinaryIO:
        """Open one of outputs(), refusing links again in case the job swapped something in since."""
        if self.outdir.is_symlink():
            raise OSError("the output folder was replaced")
        fd = os.open(self.outdir / os.path.basename(name), os.O_RDONLY | NO_LINKS | getattr(os, "O_BINARY", 0))
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise OSError("not a file")
        return os.fdopen(fd, "rb")

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "filename": self.filename, "state": self.state,
                "owner_name": self.owner_name, "error": self.error, "exit_code": self.exit_code,
                "params": self.params, "timeout": self.timeout, "size": self.size,
                "runtime_s": round(self.runtime_s, 1), "attempts": self.attempts,
                "outputs": self.outputs() if self.state == "done" else []}


class JobError(ValueError):
    pass


class ComputeRunner:
    def __init__(self, backend: str = "CPU", blender_path: str | None = None,
                 max_input_bytes: int = 200 * 2**20, need_sandbox: bool = True):
        self.need_sandbox = need_sandbox  # refuse scripts on a computer that has no sandbox
        self.backend = backend
        self.blender_path = blender_path
        self.max_input_bytes = max_input_bytes

    def create_job(self, request: dict[str, Any], owner: str, owner_name: str = "",
                   default_timeout: float = 0) -> Job:
        """default_timeout is the owner's limit in seconds, 0 for none. The borrower can only ask for less."""
        kind = request.get("kind")
        if kind not in ("blender", "python"):
            raise JobError("kind must be 'blender' or 'python'")
        if kind == "python" and self.need_sandbox and not sandbox.kind():
            raise JobError("this computer has no sandbox, so it doesn't take Python scripts")
        filename = SAFE_NAME.sub("_", os.path.basename(str(request.get("filename") or "")))[:100]
        expected = ".blend" if kind == "blender" else ".py"
        if not filename.endswith(expected) or filename.startswith("."):
            raise JobError(f"{kind} jobs need a {expected} file")
        try:
            data = base64.b64decode(request.get("data_b64") or "", validate=True)
        except ValueError as exc:
            raise JobError("data_b64 is not valid base64") from exc
        if not data:
            raise JobError("empty file")
        if len(data) > self.max_input_bytes:
            raise JobError(f"file too large (max {self.max_input_bytes // 2**20} MB)")

        params: dict[str, Any] = {}
        if kind == "blender":
            try:
                start = int(request.get("frame_start", 1))
                end = int(request.get("frame_end", start))
            except (TypeError, ValueError) as exc:
                raise JobError("frame_start/frame_end must be integers") from exc
            if not (0 <= start <= end <= start + 10_000):
                raise JobError("bad frame range")
            params = {"frame_start": start, "frame_end": end}

        try:
            asked = max(0.0, float(request.get("timeout") or 0))
        except (TypeError, ValueError) as exc:
            raise JobError("timeout must be a number") from exc
        timeout = min((limit for limit in (asked, default_timeout) if limit), default=0)
        job = Job(id=str(request.get("id") or uuid.uuid4().hex[:12]), kind=kind, filename=filename,
                  owner=owner, owner_name=owner_name, params=params, timeout=timeout, size=len(data))
        job.outdir.mkdir(parents=True, exist_ok=True)
        job.input_path.write_bytes(data)
        return job

    def command(self, job: Job) -> list[str]:
        if job.kind == "blender":
            blender = self.blender_path or find_blender()
            if not blender:
                raise JobError("Blender isn't installed on the host")
            cmd = blender_command(blender, str(job.input_path), str(job.outdir), self.backend,
                                  job.params["frame_start"], job.params["frame_end"])
            return sandbox.wrap(cmd, job.workdir, blender_folders(blender)) if sandbox.kind() else cmd
        cmd = python_command(str(job.input_path))
        return sandbox.wrap(cmd, job.workdir, python_folders()) if sandbox.kind() else cmd

    async def run(self, job: Job, on_log: LogFn, max_disk_bytes: int = 5 * 2**30) -> str:
        """Run the job to completion. Returns the final state.

        If stop() is called with requeue=True the state goes back to "queued".
        """
        # A stop() that landed before the process existed must still win.
        if job.stop_reason == "cancel":
            job.state, job.finished = "cancelled", time.time()
            return job.state
        if job.stop_reason == "requeue":
            job.stop_reason, job.state = None, "queued"
            return job.state
        job.attempts += 1
        job.state = "running"
        job.error = None
        try:
            cmd = self.command(job)
        except JobError as exc:
            job.state, job.error = "failed", str(exc)
            return job.state

        kwargs: dict[str, Any] = {}
        if platform.system() == "Windows":
            kwargs["creationflags"] = 0x00000200 | NO_CONSOLE  # CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        start = time.perf_counter()
        job.proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(job.workdir), env=stripped_env(job.workdir, job.outdir),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, **kwargs)
        if job.stop_reason:  # stop() raced with process start
            kill_tree(job.proc)

        async def pump() -> None:
            assert job.proc and job.proc.stdout
            while True:
                line = await job.proc.stdout.readline()
                if not line:
                    break
                result = on_log(line.decode(errors="replace").rstrip()[:2000])
                if asyncio.iscoroutine(result):
                    await result

        async def guard_disk() -> None:
            while True:
                await asyncio.sleep(1)
                if dir_size(job.workdir) > max_disk_bytes:
                    job.stop_reason = "disk_limit"
                    kill_tree(job.proc)
                    return

        pump_task = asyncio.create_task(pump())
        disk_task = asyncio.create_task(guard_disk())
        try:
            await asyncio.wait_for(exited(job.proc), timeout=job.timeout or None)
        except asyncio.TimeoutError:
            job.stop_reason = "timeout"
            kill_tree(job.proc)
            await exited(job.proc)
        finally:
            disk_task.cancel()
            kill_group(job.proc.pid)  # anything it left running behind it
            try:
                await asyncio.wait_for(pump_task, timeout=2)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pump_task.cancel()
            job.runtime_s += time.perf_counter() - start

        job.exit_code = job.proc.returncode
        job.proc = None
        reason = job.stop_reason
        job.stop_reason = None
        if reason == "requeue":
            job.state = "queued"
        elif reason == "cancel":
            job.state = "cancelled"
        elif reason == "timeout":
            job.state, job.error = "timeout", f"stopped at its {job.timeout:.0f} second timeout"
        elif reason == "disk_limit":
            job.state, job.error = "failed", "exceeded the host's disk limit"
        elif job.exit_code == 0:
            job.state = "done"
        else:
            job.state, job.error = "failed", f"exited with code {job.exit_code}"
        if job.state in ("done", "failed", "timeout", "cancelled"):
            job.finished = time.time()
        return job.state

    def stop(self, job: Job, requeue: bool) -> None:
        job.stop_reason = "requeue" if requeue else "cancel"
        kill_tree(job.proc)

    @staticmethod
    def cleanup(job: Job) -> None:
        shutil.rmtree(job.workdir, ignore_errors=True)


async def exited(proc: asyncio.subprocess.Process) -> None:
    """proc.wait() also waits for anything the job left running that still holds its output open. This doesn't."""
    while proc.returncode is None:
        await asyncio.sleep(0.03)


def kill_group(pid: int) -> None:
    """The job leads its own process group, so this reaches what it started even after it has quit."""
    if platform.system() != "Windows":
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def kill_tree(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    try:
        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            child.kill()
        parent.kill()
    except psutil.Error:
        pass
