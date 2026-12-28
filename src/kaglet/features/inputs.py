"""Datasets, models and competitions on a running session."""

from __future__ import annotations

from ..agent.link import AgentLink


def kind_of(handle: str) -> str:
    """titanic · owner/dataset · owner/model/framework/variation"""
    return {1: "competition", 2: "dataset"}.get(len(handle.split("/")), "model")


async def attach(agent: AgentLink, handle: str, kind: str | None = None) -> str:
    reply = await agent.call("input.attach", kind=kind or kind_of(handle), handle=handle, timeout=660)
    return str(reply.data["path"])
