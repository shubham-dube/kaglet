"""Jupyter messages on a WebSocket: JSON, or binary when a message carries buffers."""

from __future__ import annotations

import itertools
import json
import struct
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

Message = dict[str, Any]


def make(kind: str, channel: str, content: dict[str, Any], session: str, buffers: Sequence[bytes] = ()) -> Message:
    header = {
        "msg_id": uuid.uuid4().hex,
        "msg_type": kind,
        "username": "kaglet",
        "session": session,
        "version": "5.3",
        "date": datetime.now(UTC).isoformat(),
    }
    return {
        "header": header,
        "parent_header": {},
        "metadata": {},
        "content": content,
        "channel": channel,
        "buffers": list(buffers),
    }


def encode(message: Message) -> str | bytes:
    buffers = message["buffers"]
    text = json.dumps({**message, "buffers": []})
    if not buffers:
        return text
    parts = [json.dumps({k: v for k, v in message.items() if k != "buffers"}).encode(), *buffers]
    offsets = [4 * (len(parts) + 1)]
    for part in parts[:-1]:
        offsets.append(offsets[-1] + len(part))
    return struct.pack(f"!{len(parts) + 1}I", len(parts), *offsets) + b"".join(parts)


def decode(raw: str | bytes) -> Message | None:
    """None for anything that is not a well-formed message: a bad frame must not end the connection."""
    try:
        buffers: list[bytes] = []
        if isinstance(raw, bytes):
            (count,) = struct.unpack_from("!I", raw)
            if not 1 <= count <= 1024:
                return None
            offsets = [*struct.unpack_from(f"!{count}I", raw, 4), len(raw)]
            if any(a > b for a, b in itertools.pairwise(offsets)):
                return None
            parts = [raw[a:b] for a, b in itertools.pairwise(offsets)]
            message, buffers = json.loads(parts[0]), parts[1:]
        else:
            message = json.loads(raw)
        if not isinstance(message["header"]["msg_type"], str) or not isinstance(message["content"], dict):
            return None
        message["parent_id"] = (message.get("parent_header") or {}).get("msg_id")
        message["buffers"] = buffers
        return message  # type: ignore[no-any-return]
    except (ValueError, KeyError, TypeError, AttributeError, struct.error):
        return None
