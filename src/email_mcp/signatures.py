"""Per-account email signatures -- automatically appended to compose."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .storage import read_json, store_file, write_json

_SIGNATURES: dict[str, str] = {}


def _file() -> Path:
    return store_file("EMAIL_MCP_SIGNATURES_FILE", "signatures.json")


def _load() -> None:
    global _SIGNATURES
    _SIGNATURES = read_json(_file(), dict)


def _save() -> None:
    write_json(_file(), _SIGNATURES)


def get_signature(service: str = "default") -> dict[str, Any]:
    _load()
    return {"service": service, "signature": _SIGNATURES.get(service, "")}


def set_signature(service: str, signature: str) -> dict[str, Any]:
    _load()
    _SIGNATURES[service] = signature.strip()
    _save()
    return {"success": True, "service": service}


def delete_signature(service: str) -> dict[str, Any]:
    _load()
    _SIGNATURES.pop(service, None)
    _save()
    return {"success": True}
