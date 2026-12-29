"""Persistent service credentials (Settings-saved services survive restarts).

RATIONALE: services configured at runtime (Settings UI, quick-setup, MCP
configure_service via REST) lived only in memory - a backend restart wiped
them and the user had to re-enter passwords. That is not "save". This module
stores them in service_credentials.json (src/ when run from source, gitignored;
the app folder in the installed app, see storage.py) and reloads them at startup.
Explicit environment config (.env / EMAIL_SERVICES) always wins over this file
(setdefault semantics).

Format: {"services": {"<name>": {"type": str, "enabled": bool, "config": {...}}}}
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .storage import read_section, store_file, write_json


def credentials_file() -> Path:
    """Path of the persisted credentials file (overridable for tests)."""
    return store_file("EMAIL_MCP_CREDENTIALS_FILE", "service_credentials.json")


def load_persisted_services() -> dict[str, dict[str, Any]]:
    """Return {name: {type, enabled, config}} from disk, {} when absent.

    Raises StoreError when the file is damaged.
    """
    valid: dict[str, dict[str, Any]] = {}
    for name, entry in read_section(credentials_file(), "services").items():
        if isinstance(entry, dict) and isinstance(entry.get("config"), dict):
            valid[str(name)] = {
                "type": str(entry.get("type", "smtp")),
                "enabled": bool(entry.get("enabled", True)),
                "config": dict(entry["config"]),
            }
    return valid


def save_persisted_service(name: str, type: str, config: dict[str, Any], enabled: bool = True) -> bool:
    """Persist one service. Raises StoreError when it could not be saved."""
    path = credentials_file()
    services = read_section(path, "services")
    services[name] = {"type": type, "enabled": enabled, "config": dict(config)}
    write_json(path, {"services": services})
    return True


def remove_persisted_service(name: str) -> bool:
    """Drop one service from the persisted file. True when the file was updated."""
    path = credentials_file()
    services = read_section(path, "services")
    if name not in services:
        return False
    del services[name]
    write_json(path, {"services": services})
    return True
