"""The `kaglet` command."""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

import click

from .. import __version__
from ..redact import redact
from . import account, editor, files, session, work
from .app import App, reader_left

SECTIONS = {
    "Session": session.COMMANDS,
    "Work": work.COMMANDS,
    "Files": files.COMMANDS,
    "Terminal and editors": editor.COMMANDS,
    "Kaggle": account.COMMANDS,
}


class Group(click.Group):
    def format_commands(self, ctx: click.Context, formatter: click.HelpFormatter) -> None:
        for title, commands in SECTIONS.items():
            rows = [(c.name or "", c.get_short_help_str(90)) for c in commands if not c.hidden]
            with formatter.section(title):
                formatter.write_dl(rows)


class Redacting(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


@click.group(cls=Group, context_settings={"help_option_names": ["-h", "--help"], "max_content_width": 110})
@click.version_option(__version__, prog_name="kaglet")
@click.option(
    "-C",
    "--project",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=".",
    help="Project folder.",
)
@click.option("--json", "as_json", is_flag=True, help="Print one JSON object, for scripts.")
@click.option(
    "--wait", default=0.0, metavar="SECONDS", help="Wait this long for a busy kernel at the first connection."
)
@click.option("--no-up", is_flag=True, help="Fail when there is no session, instead of opening one.")
@click.option("-v", "--verbose", is_flag=True, help="Show what happens underneath.")
@click.pass_context
def cli(ctx: click.Context, project: Path, as_json: bool, wait: float, no_up: bool, verbose: bool) -> None:
    """Work on a live Kaggle runtime from your own editor and terminal."""
    handler = logging.StreamHandler()
    handler.setFormatter(Redacting("%(message)s"))
    log = logging.getLogger("kaglet")
    log.handlers[:] = [handler]
    log.setLevel(logging.DEBUG if verbose else logging.WARNING)
    ctx.obj = App(project, as_json, wait, not no_up)


for _commands in SECTIONS.values():
    for _command in _commands:
        cli.add_command(_command)


def main() -> Any:
    if sys.platform == "win32":  # some shells start background programs with Ctrl+C switched off
        ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(None, False)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        try:
            return cli.main(standalone_mode=False)
        finally:
            sys.stdout.flush()
    except OSError as e:
        if not reader_left(e):
            raise
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)  # so that Python's own last flush does not complain
        sys.exit(1)
    except click.exceptions.Exit as e:
        sys.exit(e.exit_code)
    except click.Abort:
        sys.exit(130)
    except click.ClickException as e:
        if "--json" in sys.argv[1:]:
            detail = {"code": "usage", "message": e.format_message(), "hint": None, "data": None}
            print(json.dumps({"ok": False, "error": detail}))
        else:
            e.show()
        sys.exit(e.exit_code)
