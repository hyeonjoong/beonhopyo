"""Which process is this, and is it still the same one?

A pid alone is not enough: after a process ends, its number is given to a new one. So a holder is remembered
as pid plus start time. identity(pid) returns None when no such process runs, and UNKNOWN when one runs but
the system will not say when it started.
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
from functools import cache

UNKNOWN = "?"


def identity(pid: int) -> str | None:
    if pid <= 0:
        return None
    if sys.platform.startswith("linux"):
        return _linux(pid)
    if sys.platform == "darwin":
        return _mac(pid)
    if sys.platform == "win32":
        return _windows(pid)
    return _exists(pid)


def alive(pid: int | None, was: str | None) -> bool:
    """Is the process that had this identity still running? In doubt the answer is yes."""
    if not pid:
        return False
    if sys.platform.startswith("linux") and was and was.count("/") == 2:
        boot, space, _ = was.split("/")
        here_boot, here_space = _linux_place()
        if boot != here_boot:
            return False  # the machine was restarted since
        if space != here_space:
            return True  # a process in another container, which cannot be seen from here
    now = identity(pid)
    if now is None:
        return False
    if now == UNKNOWN and was not in (None, UNKNOWN) and sys.platform == "win32":
        return False  # Windows let us look at the old process and refuses this one, so the number has a new owner
    return UNKNOWN in (now, was) or now == was


def _exists(pid: int) -> str | None:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        pass
    return UNKNOWN


@cache
def _linux_place() -> tuple[str, str]:
    try:
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
            boot = f.read().strip()
    except OSError:
        boot = "boot"
    try:
        space = os.readlink("/proc/self/ns/pid")
    except OSError:
        space = "pid"
    return boot, space.replace("/", "_")


def _linux(pid: int) -> str | None:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as f:
            rest = f.read().rpartition(")")[2].split()  # the name in brackets may itself hold spaces and brackets
    except (FileNotFoundError, ProcessLookupError):
        return _exists(pid) if not os.path.exists("/proc/self/stat") else None
    except OSError:
        return UNKNOWN
    if rest[0] in "ZX":  # ended, only waiting to be collected by its parent
        return None
    return "/".join((*_linux_place(), rest[19]))


@cache
def _libproc():
    return ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)


def _mac(pid: int) -> str | None:
    size = 136  # struct proc_bsdinfo, start time in the last two fields
    buf = ctypes.create_string_buffer(size)
    got = _libproc().proc_pidinfo(pid, 3, ctypes.c_uint64(0), buf, size)
    if got == size:
        sec, usec = struct.unpack_from("<QQ", buf.raw, 120)
        return f"{sec}.{usec:06d}"
    if ctypes.get_errno() == 3:  # "no such process", also given for ended ones
        return None
    return _mac_of_others(pid)


def _mac_of_others(pid: int) -> str | None:
    """proc_pidinfo only answers about our own processes. sysctl also gives the start time of those of other users."""
    size = 648  # struct kinfo_proc: start time first, state at 36, pid at 40
    buf, got = ctypes.create_string_buffer(size), ctypes.c_size_t(size)
    what = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
    if _libproc().sysctl(what, 4, buf, ctypes.byref(got), None, ctypes.c_size_t(0)) != 0:
        return UNKNOWN
    if got.value == 0:
        return None
    sec, usec = struct.unpack_from("<qi", buf.raw, 0)
    if got.value != size or struct.unpack_from("<i", buf.raw, 40)[0] != pid:
        return UNKNOWN
    return None if buf.raw[36] == 5 else f"{sec}.{usec:06d}"  # 5: ended, not yet collected


def _windows(pid: int) -> str | None:
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    h = k.OpenProcess(0x1000 | 0x100000, False, pid)  # query limited information, and wait
    if not h:
        return UNKNOWN if ctypes.get_last_error() == 5 else None  # 5 is "access denied": it runs, but is not ours
    try:
        if k.WaitForSingleObject(h, 0) == 0:
            return None  # ended, but someone still holds a handle to it
        t = [wintypes.FILETIME() for _ in range(4)]
        if not k.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
            return UNKNOWN
        return str(t[0].dwHighDateTime << 32 | t[0].dwLowDateTime)
    finally:
        k.CloseHandle(h)
