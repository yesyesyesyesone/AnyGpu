"""The sandbox borrowed jobs run in. The operating system enforces it, not Python.

A job can read the system, its own program (Python or Blender) and its own folder. It can only
write inside that folder. It can't see the owner's files, use the network, or talk to other apps.

    macOS    Seatbelt (sandbox-exec), built in
    Linux    bubblewrap (bwrap), an ordinary package on every distribution
    Windows  nothing built in that fits, so kind() is None and the daemon refuses Python scripts
             unless the owner turns that rule off
"""

from __future__ import annotations

import glob
import os
import platform
import shutil
from functools import lru_cache
from pathlib import Path
from typing import Iterable

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
SHADERS = "anygpu-jobs"

# Everything is denied unless it's listed. Paths and app names come in as parameters, never pasted into the text.
SEATBELT = """(version 1)
(deny default)
(allow process-fork)
(allow signal (target same-sandbox))
(allow process-info* (target same-sandbox))
(allow sysctl-read)
(allow ipc-posix-shm (ipc-posix-name-prefix "/psm_") (ipc-posix-name-prefix "/mp-") (ipc-posix-name-prefix "/torch_"))
(allow ipc-posix-sem)
(allow ipc-posix-shm-read-data (ipc-posix-name "apple.shm.notification_center"))

(allow file-read* (literal "/") (subpath "/usr") (subpath "/bin") (subpath "/sbin") (subpath "/System")
  (subpath "/Library/Apple") (subpath "/Library/Fonts") (subpath "/Library/Preferences/Logging")
  (subpath "/private/var/db/dyld") (subpath "/private/var/db/timezone") (literal "/private/etc/localtime")
  (literal "/dev/null") (literal "/dev/zero") (literal "/dev/random") (literal "/dev/urandom") (literal "/dev/dtracehelper"))
(allow file-read-metadata (literal "/etc") (literal "/tmp") (literal "/var") (literal "/private") (literal "/private/etc") (literal "/private/var"))
(allow file-write-data (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper"))
(allow file-ioctl (literal "/dev/dtracehelper"))
(allow process-exec (subpath "/usr") (subpath "/bin"))

; the graphics card
(allow iokit-open (iokit-registry-entry-class-prefix "AGX") (iokit-registry-entry-class "IOSurfaceRoot")
  (iokit-registry-entry-class "IOAccelerator") (iokit-user-client-class "IOSurfaceRootUserClient")
  (iokit-user-client-class "AGXDeviceUserClient") (iokit-user-client-class "AGXSharedUserClient"))
(allow iokit-get-properties)
(allow mach-lookup (xpc-service-name-prefix "com.apple.MTLCompilerService") (global-name "com.apple.bsd.dirhelper")
  (global-name "com.apple.cvmsServ") (global-name "com.apple.gpumemd.source")
  (global-name "com.apple.system.logger") (global-name "com.apple.logd") (global-name "com.apple.system.notification_center")
  (global-name "com.apple.system.opendirectoryd.libinfo"))
"""


@lru_cache(maxsize=1)
def kind() -> str | None:
    """The sandbox this computer has: "seatbelt", "bubblewrap" or None."""
    system = platform.system()
    if system == "Darwin" and os.path.exists(SANDBOX_EXEC):
        return "seatbelt"
    if system == "Linux" and shutil.which("bwrap"):
        return "bubblewrap"
    return None


def _real(paths: Iterable[str | Path]) -> list[str]:
    """Each path and what it points to, without repeats. The kernel checks the real one."""
    found: dict[str, None] = {}
    for path in paths:
        for one in (os.path.abspath(path), os.path.realpath(path)):
            if os.path.exists(one) and one != "/":
                found[one] = None
    return list(found)


def _parents(paths: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(str(parent) for path in paths for parent in Path(path).parents if str(parent) != "/"))


def _shader_folders() -> list[str]:
    """Metal keeps compiled shaders in the user's cache folder. Jobs get their own corner of it, so they never touch other apps' shaders."""
    folders = []
    for which in (65537, 65538):  # _CS_DARWIN_USER_TEMP_DIR and _CS_DARWIN_USER_CACHE_DIR
        folder = os.path.join(os.confstr(which) or "/nonexistent", SHADERS)
        try:
            os.makedirs(folder, mode=0o700, exist_ok=True)
        except OSError:
            continue
        folders.append(folder)
    return folders


def seatbelt(cmd: list[str], workdir: Path, readable: Iterable[str | Path]) -> list[str]:
    work, reads = _real([workdir, *_shader_folders()]), _real(readable)
    rules, params = [SEATBELT], []

    def name(path: str) -> str:
        params.extend(["-D", f"P{len(params) // 2}={path}"])
        return f'(param "P{len(params) // 2 - 1}")'

    for path in reads:
        rules.append(f"(allow file-read* process-exec file-map-executable file-issue-extension (subpath {name(path)}))")
    for path in work:
        rules.append(f"(allow file-read* file-write* process-exec file-map-executable file-issue-extension (subpath {name(path)}))")
    for path in _parents(work + reads):  # enough to walk down to them, not to list what's beside them
        rules.append(f"(allow file-read-metadata (literal {name(path)}))")
    return [SANDBOX_EXEC, "-p", "\n".join(rules), *params, "/usr/bin/env", f"DIRHELPER_USER_DIR_SUFFIX={SHADERS}", *cmd]


def bubblewrap(cmd: list[str], workdir: Path, readable: Iterable[str | Path]) -> list[str]:
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc/ld.so.cache", "/etc/ld.so.conf", "/etc/ld.so.conf.d",
                 "/etc/fonts", "/etc/localtime", "/etc/alternatives", "/etc/OpenCL", "/etc/vulkan", "/sys/devices", "/sys/dev/char", "/sys/bus/pci"):
        args += ["--ro-bind-try", path, path]
    for path in _real(readable):
        args += ["--ro-bind", path, path]
    for device in sorted(glob.glob("/dev/nvidia*")) + ["/dev/dri", "/dev/kfd"]:  # the graphics card
        args += ["--dev-bind-try", device, device]
    work = os.path.realpath(workdir)
    return [*args, "--bind", work, work, "--chdir", work, "--", *cmd]


def wrap(cmd: list[str], workdir: Path, readable: Iterable[str | Path]) -> list[str]:
    """The same command, sealed in. Raises RuntimeError on a computer with no sandbox."""
    which = kind()
    if which == "seatbelt":
        return seatbelt(cmd, workdir, readable)
    if which == "bubblewrap":
        return bubblewrap(cmd, workdir, readable)
    raise RuntimeError("this computer has no sandbox")
