"""Email templates -- save, manage, and use reusable email templates."""

from __future__ import annotations

import time
import uuid
from pathlib import Path
from typing import Any

from .storage import read_json, store_file, write_json

_TEMPLATES: list[dict[str, Any]] = []


def _file() -> Path:
    return store_file("EMAIL_MCP_TEMPLATES_FILE", "templates.json")


def _load() -> None:
    global _TEMPLATES
    _TEMPLATES = read_json(_file(), list)


def _save() -> None:
    write_json(_file(), _TEMPLATES)


def list_templates() -> list[dict[str, Any]]:
    _load()
    return _TEMPLATES


def add_template(name: str, subject: str = "", body: str = "", html: str = "", category: str = "") -> dict[str, Any]:
    _load()
    tmpl = {
        "id": str(uuid.uuid4())[:12],
        "name": name.strip(),
        "subject": subject.strip(),
        "body": body.strip(),
        "html": html.strip(),
        "category": category.strip(),
        "created_at": int(time.time()),
    }
    _TEMPLATES.append(tmpl)
    _save()
    return {"success": True, "template": tmpl}


def delete_template(template_id: str) -> dict[str, Any]:
    _load()
    for i, t in enumerate(_TEMPLATES):
        if t["id"] == template_id:
            del _TEMPLATES[i]
            _save()
            return {"success": True, "message": f"Deleted template {t['name']!r}"}
    return {"success": False, "error": f"Template {template_id!r} not found"}
