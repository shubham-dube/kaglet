"""The project file, `kaglet.toml`."""

from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import UsageError

FILE = "kaglet.toml"
WORKING = "/kaggle/working"


@dataclass
class Config:
    root: Path
    notebook: str | None = None
    accelerator: str | None = None
    internet: bool = True
    remote_dir: str = ""
    ignore: list[str] = field(default_factory=list)
    max_file_mb: int = 50
    max_total_mb: int = 200
    env: dict[str, str] = field(default_factory=dict)
    auto_up: bool = True
    results: list[str] = field(default_factory=lambda: ["outputs"])
    inputs: list[str] = field(default_factory=list)
    setup: str = ""

    def __post_init__(self) -> None:
        if not self.remote_dir:
            self.remote_dir = f"{WORKING}/{slug(self.root.name)}"

    @property
    def exists(self) -> bool:
        return (self.root / FILE).is_file()


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "project"


def parse_notebook(text: str) -> str:
    """`owner/name`, from that or from a Kaggle notebook link."""
    match = re.fullmatch(
        r"(?:https://(?:www\.)?kaggle\.com/code/)?([\w-]+)/([\w-]+)(?:/edit)?/?(?:[?#].*)?", text.strip()
    )
    if not match:
        raise UsageError(
            f"Not a Kaggle notebook: {text}", hint="Use owner/name or its https://www.kaggle.com/code/ link."
        )
    return f"{match[1]}/{match[2]}"


def find_root(start: Path) -> Path:
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / FILE).is_file():
            return folder
    return start


_SHAPE: dict[str, dict[str, type]] = {
    "": {"notebook": str, "accelerator": str, "internet": bool, "remote_dir": str, "auto_up": bool},
    "sync": {"ignore": list, "max_file_mb": int, "max_total_mb": int},
    "run": {"env": dict, "results": list},
    "session": {"inputs": list, "setup": str},
}


def load(start: Path) -> Config:
    root = find_root(start)
    try:
        raw = tomllib.loads((root / FILE).read_text("utf-8"))
    except FileNotFoundError:
        return Config(root)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise UsageError(f"{FILE} cannot be read: {e}") from None
    values: dict[str, Any] = {}
    for section, keys in _SHAPE.items():
        table = raw.get(section, {}) if section else {k: v for k, v in raw.items() if k not in _SHAPE}
        for key, value in table.items():
            if key not in keys:
                raise UsageError(f"{FILE}: unknown setting {section + '.' if section else ''}{key}")
            if type(value) is not keys[key]:
                raise UsageError(f"{FILE}: {key} must be {keys[key].__name__}")
            values[key] = value
    if values.get("notebook"):
        values["notebook"] = parse_notebook(values["notebook"])
    if remote := values.get("remote_dir"):
        if not remote.startswith("/") or ".." in remote.split("/") or remote.rstrip("/") in ("", "/kaggle", WORKING):
            raise UsageError(f"{FILE}: remote_dir must be a folder of its own, such as {WORKING}/my-project")
        values["remote_dir"] = remote.rstrip("/")
    for name in values.get("results", []):
        if not isinstance(name, str) or not re.fullmatch(
            r"(?!\.\.?(/|$))[^/\\*?:]+(/(?!\.\.?(/|$))[^/\\*?:]+)*", name.rstrip("/")
        ):
            raise UsageError(f"{FILE}: run.results are folders inside the project, such as outputs, not {name!r}")
    values["results"] = [name.rstrip("/") for name in values.get("results", ["outputs"])]
    values["env"] = {k: str(v) for k, v in values.get("env", {}).items()}
    return Config(root, **values)


def render(config: Config) -> str:
    def q(text: str) -> str:
        return json.dumps(text)

    lines = [
        f"notebook = {q(config.notebook)}" if config.notebook else '# notebook = "you/your-notebook"',
        f"remote_dir = {q(config.remote_dir)}",
        f"accelerator = {q(config.accelerator)}" if config.accelerator else '# accelerator = "NvidiaTeslaT4"',
        f"internet = {str(config.internet).lower()}",
        "auto_up = true  # commands that need a session open one by themselves",
        "",
        "[sync]",
        "# .gitignore and .kagletignore are followed too",
        "ignore = []",
        "",
        "[run]",
        "# Folders your code writes results to. They come back here during and after a run.",
        'results = ["outputs"]',
        "",
        "[session]",
        "# Done on every new session, because each one is an empty machine.",
        "inputs = []  # e.g. uciml/iris, titanic",
        'setup = ""  # e.g. pip install -q -r requirements.txt',
        "",
        "[run.env]",
        '# WANDB_MODE = "offline"',
        "",
    ]
    return "\n".join(lines)
