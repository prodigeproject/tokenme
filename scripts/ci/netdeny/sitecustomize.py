"""CI network deny (P0-1). Put this directory first on PYTHONPATH.

Every socket connect and DNS lookup in the interpreter raises, so a test or a
tiktoken load that reaches for the network fails loudly instead of quietly
downloading. tests/_support.sandbox_env keeps this directory on PYTHONPATH
for child processes when TOKENME_NETDENY_DIR names it. Loopback is denied
too: TokenMe has no reason to open any socket.
"""
from __future__ import annotations

import socket


class NetworkDenied(OSError):
    pass


def _deny(*args, **kwargs):
    raise NetworkDenied("network access denied in this CI job (scripts/ci/netdeny)")


socket.socket.connect = _deny          # type: ignore[assignment]
socket.socket.connect_ex = _deny       # type: ignore[assignment]
socket.create_connection = _deny       # type: ignore[assignment]
socket.getaddrinfo = _deny             # type: ignore[assignment]
socket.gethostbyname = _deny           # type: ignore[assignment]
socket.gethostbyname_ex = _deny        # type: ignore[assignment]
