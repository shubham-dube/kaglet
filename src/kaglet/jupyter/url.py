"""Reading a connection address. The address is a password: errors never repeat it."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from ..errors import UsageError

ORIGIN = "https://www.kaggle.com"
_HELP = "In the notebook: Run → Kaggle Jupyter Server → copy the VS Code Compatible URL."
_PROXY_PATH = re.compile(r"/k/(\d+)/([\w.~=-]+)/proxy(?:/.*)?")


def kernel_in(text: str) -> str | None:
    """The kernel, when the address goes all the way to one, as the page's own WebSocket does."""
    found = re.search(r"/api/kernels/([0-9a-f-]{36})(?:/|\?|$)", text.strip())
    return found[1] if found else None


def parse_address(text: str) -> tuple[str, str]:
    """Return (base url, run id). Accepts Kaggle's address, in its https or wss form, or a loopback server."""
    try:
        parts = urlsplit(text.strip().strip("\"'"))
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        raise UsageError("That is not an address.", hint=_HELP) from None
    if parts.username or parts.password:
        raise UsageError("The address must not contain a user name.", hint=_HELP)
    path = _PROXY_PATH.fullmatch(parts.path)
    base = f"/k/{path[1]}/{path[2]}/proxy" if path else ""
    if host in ("localhost", "127.0.0.1", "::1"):
        if parts.scheme not in ("http", "ws") or not path:
            raise UsageError("A local address must look like http://127.0.0.1:8888/k/1/token/proxy")
        netloc = f"[{host}]" if ":" in host else host
        return f"http://{netloc}:{port or 80}{base}", path[1]
    kaggle = host.endswith(".jupyter-proxy.kaggle.net") or host == "jupyter-proxy.kaggle.net"
    if parts.scheme not in ("https", "wss") or not kaggle or port not in (None, 443) or not path:
        raise UsageError("That is not a Kaggle Jupyter address.", hint=_HELP)
    return f"https://{host}{base}", path[1]
