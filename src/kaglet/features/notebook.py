"""Run a local .ipynb in the live kernel and keep its outputs."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..errors import UsageError
from ..runtime import OnInput, OnOutput, Runtime
from ..state import write_atomic


def load(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text("utf-8"))
        if value["nbformat"] != 4 or not isinstance(value["cells"], list):
            raise ValueError
    except FileNotFoundError:
        raise UsageError(f"No such notebook: {path}") from None
    except (ValueError, KeyError, TypeError):
        raise UsageError(f"Not a version 4 notebook: {path}") from None
    return dict(value)


def source(cell: dict[str, Any]) -> str:
    text = cell.get("source", "")
    return "".join(text) if isinstance(text, list) else str(text)


def choose(text: str | None, count: int) -> set[int]:
    """`3`, `2-5`, `4-` or `1,3-4`: cells counted from 1, as people do."""
    if not text:
        return set(range(1, count + 1))
    out: set[int] = set()
    try:
        for part in text.split(","):
            first, dash, last = part.strip().partition("-")
            out.update(range(int(first), (int(last) if last else count) + 1) if dash else [int(first)])
    except ValueError:
        raise UsageError(f"Not a list of cells: {text}", hint="Use 3, 2-5, 4- or 1,3-4") from None
    if not out or min(out) < 1 or max(out) > count:
        raise UsageError(f"The notebook has {count} cells; asked for {text}")
    return out


async def run(
    runtime: Runtime,
    path: Path,
    out: Path,
    *,
    cells: str | None = None,
    keep_going: bool = False,
    on_cell: Callable[[int, str], None],
    on_output: OnOutput,
    on_input: OnInput | None = None,
) -> int:
    """Returns how many cells failed. Saved after every cell, so a crash loses at most one."""
    book = load(path)
    failed = 0
    wanted = choose(cells, len(book["cells"]))
    for number, cell in enumerate(book["cells"], 1):
        code = source(cell)
        if cell.get("cell_type") != "code" or number not in wanted or not code.strip():
            continue
        on_cell(number, code)
        result = await runtime.execute(code, on_output, on_input)
        cell["outputs"], cell["execution_count"] = result.outputs, result.execution_count
        write_atomic(out, (json.dumps(book, indent=1, ensure_ascii=False) + "\n").encode())
        if not result.ok:
            failed += 1
            if not keep_going:
                break
    return failed
