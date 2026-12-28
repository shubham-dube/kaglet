"""One-way sync, your folder → the runtime (ADR-0005)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import os
import tarfile
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO, cast

from pathspec import GitIgnoreSpec

from ..agent.link import AgentLink
from ..config import Config
from ..errors import Conflict, KagletError, UsageError
from ..state import is_link
from .files import Progress, sha_of, upload

DEFAULT_IGNORE = """
__pycache__/
*.py[cod]
.ipynb_checkpoints/
.venv/
venv/
node_modules/
.mypy_cache/
.pytest_cache/
.ruff_cache/
.tox/
*.egg-info/
.DS_Store
Thumbs.db
.idea/
.vscode/
wandb/
/outputs/
*.executed.ipynb
""".splitlines()

# Never sent, whatever the ignore files say.
NEVER = GitIgnoreSpec.from_lines(
    """
.git
.kaglet/
.*.part
.env
.env.*
!.env.example
!.env.sample
.netrc
.pypirc
kaggle.json
credentials.json
id_rsa*
id_ed25519*
*.pem
""".splitlines()
)


@dataclass
class Scan:
    files: dict[str, Path] = field(default_factory=dict)
    too_big: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)
    total: int = 0


class Ignore:
    """git's rules: later and deeper files win."""

    def __init__(self, config: Config):
        self.root = config.root
        results = [f"/{name}/" for name in config.results]  # they only ever come back
        self.last = GitIgnoreSpec.from_lines([*_lines(config.root / ".kagletignore"), *config.ignore, *results])
        self.specs: list[tuple[PurePosixPath, GitIgnoreSpec]] = []
        self.default = GitIgnoreSpec.from_lines(DEFAULT_IGNORE)
        self.above: list[tuple[str, GitIgnoreSpec]] = []
        prefix = ""
        for folder in (config.root, *config.root.parents):
            if folder != config.root:
                self.above.insert(0, (prefix, GitIgnoreSpec.from_lines(_lines(folder / ".gitignore"))))
            if (folder / ".git").exists():
                break
            prefix = f"{folder.name}/{prefix}"
        else:
            self.above = []  # not in a git repository: files above the project have no say

    def enter(self, rel: str) -> None:
        lines = _lines(self.root / rel / ".gitignore")
        if lines:
            self.specs.append((PurePosixPath(rel), GitIgnoreSpec.from_lines(lines)))

    def ignored(self, rel: str, folder: bool) -> bool:
        path = rel + "/" if folder else rel
        if NEVER.match_file(path):
            return True
        verdict = bool(self.default.check_file(path).include)
        for prefix, spec in self.above:
            verdict = _decide(spec, prefix + path, verdict)
        for base, spec in self.specs:
            if base == PurePosixPath(".") or PurePosixPath(rel).is_relative_to(base):
                inner = path if base == PurePosixPath(".") else path[len(str(base)) + 1 :]
                verdict = _decide(spec, inner, verdict)
        return _decide(self.last, path, verdict)


def _decide(spec: GitIgnoreSpec, path: str, so_far: bool) -> bool:
    include = spec.check_file(path).include
    return so_far if include is None else include


def _lines(path: Path) -> list[str]:
    try:
        return path.read_text("utf-8").splitlines()
    except (FileNotFoundError, NotADirectoryError):
        return []
    except (OSError, UnicodeDecodeError) as e:
        raise UsageError(f"Cannot read {path}: {e}") from None


def scan(config: Config) -> Scan:
    if not config.root.is_dir():
        raise UsageError(f"No such folder: {config.root}")
    out, ignore = Scan(), Ignore(config)
    limit = config.max_file_mb * 2**20
    stack = [""]
    while stack:
        folder = stack.pop()
        ignore.enter(folder or ".")
        with os.scandir(config.root / folder) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                rel = f"{folder}/{entry.name}" if folder else entry.name
                if is_link(entry):
                    if not ignore.ignored(rel, False):
                        out.links.append(rel)
                    continue
                is_dir = entry.is_dir()
                if ignore.ignored(rel, is_dir):
                    continue
                if is_dir:
                    stack.append(rel)
                elif entry.is_file():
                    size = entry.stat().st_size
                    if size > limit:
                        out.too_big.append(rel)
                        continue
                    out.files[rel] = Path(entry.path)
                    out.total += size
    if out.total > config.max_total_mb * 2**20:
        raise KagletError(
            f"The project is {out.total / 2**20:.0f} MB; the limit is {config.max_total_mb} MB.",
            code="too_big",
            hint="Ignore data and models in .kagletignore (use a Kaggle dataset for them), or raise sync.max_total_mb.",
        )
    return out


@dataclass
class SyncResult:
    root: str
    sent: list[str]
    deleted: list[str]
    kept: list[str]  # deleted here, but changed on the runtime, so left there
    loaded: list[str]  # modules in the kernel's memory that are now out of date
    skipped: list[str]  # too big
    links: list[str]
    bytes: int = 0
    dry_run: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.sent or self.deleted)


async def sync(
    agent: AgentLink, config: Config, *, force: bool = False, dry_run: bool = False, progress: Progress | None = None
) -> SyncResult:
    found = await asyncio.to_thread(scan, config)
    hashes = await asyncio.to_thread(_hash, found.files)
    root = config.remote_dir
    plan = (await agent.call("sync.plan", root=root, files=hashes, force=force, timeout=300)).data
    if plan["conflicts"]:
        raise _conflict(plan["conflicts"])
    result = SyncResult(plan["root"], plan["upload"], plan["delete"], plan["kept"], [], found.too_big, found.links)
    if dry_run:
        result.dry_run = True
        return result
    bundle = None
    with tempfile.TemporaryFile() as temp:
        if plan["upload"]:
            await asyncio.to_thread(_pack, temp, found.files, plan["upload"], hashes)
            result.bytes = temp.tell()
            temp.seek(0)
            bundle = f"/tmp/kaglet/sync-{uuid.uuid4().hex}.tar"  # noqa: S108  a path on the runtime
            await upload(agent, cast(BinaryIO, temp), bundle, progress)
    try:
        # Sent even when nothing changed: it also puts the project on Python's import path.
        done = (await agent.call("sync.apply", root=root, files=hashes, bundle=bundle, force=force, timeout=600)).data
    except Conflict as e:
        raise _conflict(e.data["paths"]) if e.code == "conflict" else e from None
    result.sent, result.deleted = done["sent"], done["deleted"]
    result.kept, result.loaded = done["kept"], done["loaded"]
    return result


def _conflict(paths: list[str]) -> Conflict:
    shown = ", ".join(paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")
    return Conflict(
        f"Changed on the runtime, not by kaglet: {shown}. Nothing was synced.",
        hint="Look with `kaglet cat`, bring it here with `kaglet get`, or replace it with `kaglet sync --force`.",
        data={"paths": paths},
    )


def _hash(files: dict[str, Path]) -> dict[str, str]:
    out = {}
    for rel, path in files.items():
        try:
            out[rel] = sha_of(path)
        except FileNotFoundError:
            continue  # deleted since the scan
        except PermissionError:
            raise KagletError(f"Cannot read {rel}: another program has it open", code="unreadable") from None
    return out


def _pack(out: object, files: dict[str, Path], wanted: list[str], hashes: dict[str, str]) -> None:
    with tarfile.open(fileobj=out, mode="w:gz", compresslevel=1) as tar:  # type: ignore[call-overload]
        for rel in wanted:
            data = files[rel].read_bytes()
            hashes[rel] = hashlib.sha256(data).hexdigest()  # saved again since the scan? send what we read
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = 0o755 if data.startswith(b"#!") else 0o644
            tar.addfile(info, io.BytesIO(data))
