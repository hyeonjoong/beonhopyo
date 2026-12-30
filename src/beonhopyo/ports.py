"""Is a TCP port really free? Ask the system by binding it, on every local address a server is likely to use."""

from __future__ import annotations

import errno
import socket
import sys

ADDRESSES = [(socket.AF_INET, "0.0.0.0"), (socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::"), (socket.AF_INET6, "::1")]


def is_free(port: int) -> bool:
    return all(_can_bind(family, host, port) for family, host in ADDRESSES)


def _can_bind(family: int, host: str, port: int) -> bool:
    try:
        s = socket.socket(family, socket.SOCK_STREAM)
    except OSError:
        return True  # this machine has no IPv6
    with s:
        if sys.platform == "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # Without this, a port stays "busy" for up to a minute after its server has ended.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if family == socket.AF_INET6:
            s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        try:
            s.bind((host, port))
        except OSError as e:
            if e.errno == errno.EACCES and sys.platform != "win32":
                # A low port such as 80, which only root may bind. The command may be allowed to, so ask in another way.
                return not _answers(family, host, port)
            return family == socket.AF_INET6 and e.errno in _NO_IPV6
        return True


def _answers(family: int, host: str, port: int) -> bool:
    with socket.socket(family, socket.SOCK_STREAM) as s:
        s.settimeout(1)
        return s.connect_ex((host, port)) == 0


def _errnos(*names: str) -> set[int]:
    return {getattr(errno, n) for n in names if hasattr(errno, n)}


_NO_IPV6 = _errnos("EADDRNOTAVAIL", "EAFNOSUPPORT", "WSAEADDRNOTAVAIL", "WSAEAFNOSUPPORT")
