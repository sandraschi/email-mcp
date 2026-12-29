"""Where email-mcp keeps its files, and the one way to read and write its JSON stores.

From source (and as the NSSM service) the stores sit in the repo's src/ folder. In the
installed desktop app the code runs from a temp folder that PyInstaller deletes on exit, so
nothing may be stored relative to __file__: everything goes to %LOCALAPPDATA%\\ai.fleet.email-mcp
(BUG-046).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

APP_FOLDER = "ai.fleet.email-mcp"  # identifier in native/tauri.conf.json


class StoreError(RuntimeError):
    """A data file is damaged or cannot be read or written. The file on disk is unchanged."""


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_folder() -> Path | None:
    """Data folder of the installed app, None when running from source."""
    base = os.getenv("LOCALAPPDATA", "")
    if is_frozen():
        return (Path(base) if base else Path.home() / "AppData" / "Local") / APP_FOLDER
    if base and os.getenv("EMAIL_MCP_TAURI", "").lower() in ("1", "true", "yes"):
        return Path(base) / APP_FOLDER
    return None


def store_file(env_var: str, name: str) -> Path:
    """Path of one store: the env override, else the app folder, else the repo's src/."""
    override = os.getenv(env_var, "").strip()
    if override:
        return Path(override)
    return (app_folder() or Path(__file__).resolve().parent.parent) / name


def _retry_locked[R](action: Callable[[], R]) -> R:
    """Windows: a virus scanner or another reader can hold a file for a moment."""
    for _ in range(4):
        try:
            return action()
        except PermissionError:
            time.sleep(0.05)
    return action()


def lock_file(path: Path) -> IO[bytes] | None:
    """Lock a file until the handle is closed or the process ends. None if another process has it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "ab")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def read_json[T: (list[Any], dict[str, Any])](path: Path, kind: type[T]) -> T:
    """Read a store. A missing or empty file is an empty store, a damaged one raises StoreError.

    Never turn damage into an empty store: the next save would erase the user's data.
    """
    try:
        text = _retry_locked(lambda: path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return kind()
    except (OSError, UnicodeDecodeError) as exc:
        raise StoreError(f"Cannot read {path} ({type(exc).__name__}). The file was left unchanged.") from None
    if not text.strip():
        return kind()
    try:
        data = json.loads(text)
    except ValueError:
        data = None  # the exception carries the whole file text: keep it out of logs
    if not isinstance(data, kind):
        raise StoreError(f"{path} is damaged and was left unchanged. Repair it or move it away, then try again.")
    return data


def read_section(path: Path, key: str) -> dict[str, Any]:
    """Read a store of the form {key: {...}}, with the same rules as read_json."""
    data = read_json(path, dict)
    section = data.get(key, {}) if not data or key in data else None
    if not isinstance(section, dict):
        raise StoreError(f"{path} is damaged and was left unchanged. Repair it or move it away, then try again.")
    return section


def write_json(path: Path, data: Any) -> None:
    """Replace a store in one step, so an interrupted save leaves the old file."""
    text = json.dumps(data, indent=2, default=str) + "\n"
    tmp = ""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _retry_locked(lambda: os.replace(tmp, path))
    except OSError as exc:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        raise StoreError(f"Cannot save {path} ({type(exc).__name__}: {exc.strerror or exc}).") from exc
