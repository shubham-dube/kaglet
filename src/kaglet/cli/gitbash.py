"""Git Bash turns an argument like /kaggle/input into C:/Program Files/Git/kaggle/input before we see it. Undo that."""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import click


def restore(text: str) -> str:
    """For anything that is meant for the runtime. On the runtime, Git's own folder means nothing."""
    if sys.platform != "win32" or not os.environ.get("MSYSTEM"):
        return text
    tool = shutil.which("cygpath")  # <Git>/usr/bin/cygpath.exe
    if tool:
        text = _swap(text, Path(tool).parents[2], "/")
    return _swap(text, Path(tempfile.gettempdir()), "/tmp/")  # noqa: S108


def _swap(text: str, folder: Path, real: str) -> str:
    return re.sub(re.escape(folder.as_posix().rstrip("/")) + r"(?:/|$)", real, text, flags=re.IGNORECASE)


class RemotePath(click.ParamType[str]):
    name = "path"

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> str:
        path = restore(str(value))
        if re.match(r"[A-Za-z]:[/\\]", path):
            self.fail(f"{path} is a path on your machine, not on the runtime. Example: /kaggle/working", param, ctx)
        return path


REMOTE = RemotePath()
