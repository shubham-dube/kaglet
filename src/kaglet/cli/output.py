"""Everything that is printed goes through here: people on one side, scripts (`--json`) on the other."""

from __future__ import annotations

import contextlib
import json
import sys
from collections.abc import Callable, Iterator
from typing import Any

from rich.console import Console
from rich.progress import BarColumn, DownloadColumn, Progress, TextColumn, TransferSpeedColumn
from rich.table import Table

from ..errors import KagletError
from ..redact import redact


class Out:
    def __init__(self, as_json: bool):
        self.as_json = as_json
        self.console = Console(highlight=False, soft_wrap=True)
        self.err = Console(stderr=True, highlight=False, soft_wrap=True)
        self.data: dict[str, Any] = {}

    def say(self, text: str) -> None:
        """Progress for a person. Never mixed into the result."""
        if not self.as_json:
            self.err.print(redact(text), style="dim", markup=False)

    def done(self, text: str) -> None:
        if not self.as_json:
            self.console.print(redact(text), markup=False)

    def warn(self, text: str) -> None:
        if self.as_json:
            self.data.setdefault("warnings", []).append(redact(text))
        else:
            self.err.print(redact(text), style="yellow", markup=False)

    def table(self, rows: list[list[str]], *head: str) -> None:
        if self.as_json:
            return
        table = Table(box=None, pad_edge=False, header_style="dim")
        for title in head:
            table.add_column(title, overflow="fold")  # a path that is cut short is of no use
        for row in rows:
            table.add_row(*[redact(cell) for cell in row])
        self.console.print(table)

    def raw(self, data: bytes) -> None:
        """A program's own output, as it is."""
        if self.as_json:
            self.data["output"] = self.data.get("output", "") + data.decode("utf-8", "replace")
            return
        sys.stdout.flush()
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()

    def result(self) -> None:
        if self.as_json:
            print(json.dumps({"ok": True, **self.data}))

    def failure(self, error: KagletError) -> None:
        message, hint = redact(str(error)), redact(error.hint) if error.hint else None
        if self.as_json:
            detail = {"code": error.code, "message": message, "hint": hint, "data": error.data}
            print(json.dumps({"ok": False, "error": detail, **self.data}))
            return
        self.err.print(message, style="bold red", markup=False)
        if hint:
            self.err.print(hint, markup=False)

    @contextlib.contextmanager
    def progress(self, label: str, total: int) -> Iterator[Callable[[int], None] | None]:
        if self.as_json or not self.err.is_terminal or total < 1_000_000:
            yield None
            return
        columns = (TextColumn("{task.description}"), BarColumn(), DownloadColumn(), TransferSpeedColumn())
        with Progress(*columns, console=self.err, transient=True) as bar:
            task = bar.add_task(label, total=total)
            yield lambda n: bar.update(task, advance=n)


def size(count: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if count < 1024 or unit == "GB":
            return f"{count:.0f} {unit}" if unit in ("B", "KB") else f"{count:.1f} {unit}"
        count /= 1024
    return ""


def one_line(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 60 else text[:59] + "…"
