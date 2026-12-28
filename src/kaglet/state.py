"""The private store: saved connections. Never inside the project folder.

Windows: encrypted for the current user with DPAPI. Elsewhere: 0600 files in a 0700 folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .errors import KagletError


def home() -> Path:
    if override := os.environ.get("KAGLET_HOME"):
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "kaglet"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kaglet"


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if sys.platform != "win32":
        path.chmod(0o700)
    return path


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = (("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char)))

    def _crypt(name: str, value: bytes) -> bytes:
        function = getattr(ctypes.WinDLL("crypt32", use_last_error=True), name)
        source, out = _Blob(len(value), ctypes.create_string_buffer(value, len(value))), _Blob()
        no_prompt = 0x1
        if not function(ctypes.byref(source), None, None, None, None, no_prompt, ctypes.byref(out)):
            raise OSError(ctypes.get_last_error(), "Windows could not protect or read the saved connection")
        try:
            return ctypes.string_at(out.data, out.size)
        finally:
            local_free = ctypes.WinDLL("kernel32").LocalFree
            local_free.argtypes = [ctypes.c_void_p]
            local_free(out.data)

    def protect(value: bytes) -> bytes:
        return _crypt("CryptProtectData", value)

    def unprotect(value: bytes) -> bytes:
        return _crypt("CryptUnprotectData", value)

else:

    def protect(value: bytes) -> bytes:
        return value

    def unprotect(value: bytes) -> bytes:
        return value


def replace_file(source: str | Path, target: Path) -> None:
    """os.replace, with patience for Windows, where a virus scanner may hold the file for a moment."""
    for delay in (0.02, 0.05, 0.1, 0.2, None):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if delay is None or sys.platform != "win32":
                raise
            time.sleep(delay)


def write_atomic(target: Path, data: bytes) -> None:
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.")  # created 0600
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        replace_file(temp, target)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


@dataclass
class Route:
    """How to reach a session. `base_url` is a password."""

    base_url: str = field(repr=False)
    run_id: str
    kernel_id: str
    saved_at: float = field(default_factory=time.time)  # when this folder first saw this session
    folder: str = ""
    prepared: bool = False  # inputs attached and setup done


class Store:
    def __init__(self, project: Path):
        name = hashlib.sha256(os.path.normcase(str(project.resolve())).encode()).hexdigest()[:24]
        self.project = str(project.resolve())
        self._path = home() / "routes" / name
        self.results = home() / "results" / f"{name}.json"  # what came back, to tell it from a person's own edits

    def load(self) -> Route | None:
        try:
            return Route(**json.loads(unprotect(self._path.read_bytes())))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError):
            return None  # damaged or from another Windows account: the same as not connected

    def save(self, route: Route) -> None:
        try:
            route.folder = self.project
            private_dir(home())
            private_dir(self._path.parent)
            write_atomic(self._path, protect(json.dumps(asdict(route)).encode()))
        except OSError as e:
            raise KagletError(f"Could not save the connection: {e.strerror or e}", code="state") from None

    def clear(self) -> None:
        self._path.unlink(missing_ok=True)


def all_stores() -> list[Store]:
    """Every folder that has a saved session."""
    found = []
    for path in sorted((home() / "routes").glob("*")) if (home() / "routes").is_dir() else []:
        try:
            folder = json.loads(unprotect(path.read_bytes())).get("folder")
        except (OSError, ValueError, AttributeError):
            continue
        if folder:
            found.append(Store(Path(folder)))
    return found


class Lock:
    """Held by one kaglet process at a time; freed by the system if that process dies."""

    def __init__(self, name: str):
        self.path = home() / name
        self._file: Any = None

    def take(self) -> bool:
        private_dir(home())
        file = self.path.open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            file.close()
            return False
        self._file = file
        return True

    def free(self) -> None:
        if self._file:
            self._file.close()
            self._file = None


def is_link(path: Path | os.DirEntry[str]) -> bool:
    """A symlink, or a Windows junction (is_junction needs Python 3.12). False if there is nothing."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(found.st_mode) or getattr(found, "st_reparse_tag", 0) == 0xA0000003  # MOUNT_POINT
