"""Hardware detection: OS, chip/GPU, CPU cores, RAM, GPU temperature, and local Ollama models.

Everything degrades gracefully: a missing tool (nvidia-smi, Ollama) yields None, never an exception.
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from functools import lru_cache
from typing import Any

import httpx
import psutil

NO_CONSOLE = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # on Windows, or a black window flashes up each time the app starts one of these
OLLAMA_URL = os.environ.get("ANYGPU_OLLAMA", "http://127.0.0.1:11434")


def _run(cmd: list[str], timeout: float = 5) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True, creationflags=NO_CONSOLE)
        return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def os_name() -> str:
    system = platform.system()
    if system == "Darwin":
        return f"macOS {platform.mac_ver()[0]}".strip()
    if system == "Windows":
        return f"Windows {platform.release()}"
    if system == "Linux":
        if os.path.exists("/dev/.cros_machine_id") or "cros" in platform.release().lower():
            return "ChromeOS (Linux)"
        return "Linux"
    return system


def _nvidia() -> dict[str, Any] | None:
    if not shutil.which("nvidia-smi"):
        return None
    out = _run(["nvidia-smi", "--query-gpu=name,memory.total,temperature.gpu", "--format=csv,noheader,nounits"])
    if not out:
        return None
    name, mem_mb, temp = [p.strip() for p in out.splitlines()[0].split(",")]
    return {"name": name, "vram_gb": round(float(mem_mb) / 1024, 1), "temp_c": float(temp)}


@lru_cache(maxsize=1)
def gpu_info() -> dict[str, Any]:
    """Static GPU description plus which render backend this machine should use."""
    system = platform.system()
    if system == "Darwin":
        info: dict[str, Any] = {"name": _run(["sysctl", "-n", "machdep.cpu.brand_string"]) or "Apple GPU",
                                "backend": "METAL", "gpu_cores": None, "vram_gb": None, "unified_memory": True}
        raw = _run(["system_profiler", "SPDisplaysDataType", "-json"], timeout=10)
        try:
            gpu = json.loads(raw or "")["SPDisplaysDataType"][0]
            info["name"] = gpu.get("sppci_model", info["name"])
            info["gpu_cores"] = int(gpu["sppci_cores"]) if gpu.get("sppci_cores") else None
        except (ValueError, KeyError, IndexError):
            pass
        if platform.machine() != "arm64":
            info["backend"] = "CPU"  # Intel Macs: Cycles Metal needs Apple Silicon or AMD
        return info

    nv = _nvidia()
    if nv:
        # OptiX needs RT cores (RTX cards); older NVIDIA cards fall back to CUDA.
        backend = "OPTIX" if "RTX" in nv["name"].upper() else "CUDA"
        return {"name": nv["name"], "backend": backend, "gpu_cores": None,
                "vram_gb": nv["vram_gb"], "unified_memory": False}

    name = None
    if system == "Windows":
        name = _run(["powershell", "-NoProfile", "-Command",
                     "(Get-CimInstance Win32_VideoController | Select-Object -First 1).Name"])
    elif system == "Linux":
        out = _run(["sh", "-c", "lspci | grep -iE 'vga|3d' | head -1"])
        name = out.split(": ", 1)[-1] if out else None
    return {"name": name or "Integrated GPU", "backend": "CPU", "gpu_cores": None,
            "vram_gb": None, "unified_memory": False}


def gpu_temp_c() -> float | None:
    """Current GPU temperature, or None where it can't be read without root (e.g. macOS)."""
    nv = _nvidia()
    return nv["temp_c"] if nv else None


@lru_cache(maxsize=1)
def cpu_name() -> str:
    system = platform.system()
    if system == "Darwin":
        return _run(["sysctl", "-n", "machdep.cpu.brand_string"]) or platform.processor()
    if system == "Linux":
        try:
            with open("/proc/cpuinfo") as f:
                for line in f:
                    if line.startswith("model name"):
                        return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()


def ollama_models(base_url: str = OLLAMA_URL, timeout: float = 1.0) -> list[dict[str, Any]] | None:
    """Models installed in the local Ollama, or None if Ollama isn't running."""
    try:
        r = httpx.get(f"{base_url}/api/tags", timeout=timeout)
        r.raise_for_status()
        return [
            {"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1),
             "params": m.get("details", {}).get("parameter_size")}
            for m in r.json().get("models", [])
        ]
    except (httpx.HTTPError, ValueError, KeyError):
        return None


def snapshot(base_url: str = OLLAMA_URL) -> dict[str, Any]:
    """Everything the Lend panel shows, in one JSON-friendly dict."""
    vm = psutil.virtual_memory()
    return {
        "os": os_name(),
        "platform": platform.system().lower(),
        "cpu": cpu_name(),
        "cpu_cores": psutil.cpu_count(logical=False) or psutil.cpu_count(),
        "cpu_threads": psutil.cpu_count(),
        "ram_gb": round(vm.total / 2**30),
        "ram_used_pct": vm.percent,
        "cpu_pct": psutil.cpu_percent(interval=None),
        "gpu": gpu_info(),
        "gpu_temp_c": gpu_temp_c(),
        "ollama": ollama_models(base_url),
    }


if __name__ == "__main__":
    print(json.dumps(snapshot(), indent=2))
