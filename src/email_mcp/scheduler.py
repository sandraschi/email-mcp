"""Scheduled send -- queue emails to be sent at a specific time.

Status of an entry: scheduled -> sending -> sent | failed. "missed" means its time passed
while the app was closed, or the app stopped in the middle of sending: it is kept and
listed, but never sent automatically.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import time
from pathlib import Path
from typing import IO, Any

from .storage import is_frozen, lock_file, read_json, store_file, write_json

_SCHEDULED: list[dict[str, Any]] = []
_PROCESS_START = time.time()
_task: asyncio.Task | None = None
_lock: IO[bytes] | None = None  # held until the process ends

logger = logging.getLogger(__name__)


def _file() -> Path:
    return store_file("EMAIL_MCP_SCHEDULED_FILE", "scheduled.json")


def _load() -> None:
    global _SCHEDULED
    _SCHEDULED = read_json(_file(), list)


def _save() -> None:
    write_json(_file(), _SCHEDULED)


def schedule_send(to: str, subject: str, body: str, send_at: float, service: str = "default") -> dict[str, Any]:
    _load()
    entry = {
        "id": str(__import__("uuid").uuid4())[:12],
        "to": to,
        "subject": subject,
        "body": body,
        "service": service,
        "send_at": send_at,
        "status": "scheduled",
        "created_at": time.time(),
    }
    _SCHEDULED.append(entry)
    _save()
    return {"success": True, "scheduled": entry}


def list_scheduled() -> list[dict[str, Any]]:
    _load()
    return sorted(_SCHEDULED, key=lambda e: e.get("send_at", 0))


def cancel_scheduled(scheduled_id: str) -> dict[str, Any]:
    _load()
    for i, e in enumerate(_SCHEDULED):
        if e["id"] == scheduled_id:
            del _SCHEDULED[i]
            _save()
            return {"success": True, "message": "Cancelled"}
    return {"success": False, "error": f"Scheduled send {scheduled_id!r} not found"}


def _set_status(scheduled_id: str, expected: str, **changes: Any) -> bool:
    """Update one entry on disk if it still has the expected status (it may be cancelled by now)."""
    _load()
    for e in _SCHEDULED:
        if e["id"] == scheduled_id and e["status"] == expected:
            e.update(changes)
            _save()
            return True
    return False


def _hold_missed() -> None:
    """Hold back what an earlier run left behind, instead of sending it late or twice."""
    _load()
    now = time.time()
    held = 0
    for e in _SCHEDULED:
        if e["status"] == "sending":
            e.update(status="missed", error="The app stopped while sending. It may or may not have been sent.")
        elif e["status"] == "scheduled" and e["send_at"] <= now and e.get("created_at", 0) < _PROCESS_START:
            e.update(status="missed", error="The app was not running at the scheduled time. Not sent.")
        else:
            continue
        held += 1
    if held:
        _save()
        logger.warning("%d scheduled mail(s) missed their time and were not sent", held)


async def _process_queue(mcp_app) -> None:
    """Background loop: send due emails every 15 seconds."""
    from .web import _extract_tool_result

    while True:
        try:
            _load()
            now = time.time()
            due = [e for e in _SCHEDULED if e["status"] == "scheduled" and e["send_at"] <= now]
            for entry in due:
                # On disk before sending: a crash or a failed save must not lead to a second mail.
                if not _set_status(entry["id"], "scheduled", status="sending"):
                    continue
                result: dict[str, Any]
                try:
                    reply = await mcp_app.call_tool(
                        "send_email",
                        {
                            "to": entry["to"],
                            "subject": entry["subject"],
                            "body": entry["body"],
                            "service": entry["service"],
                        },
                    )
                    # send_email reports a failure in its result, it does not raise
                    outcome = _extract_tool_result(reply)
                    if outcome.get("success") is False:
                        raise RuntimeError(outcome.get("error") or outcome.get("message") or "send_email failed")
                    result = {"status": "sent", "sent_at": time.time()}
                    logger.info("Scheduled send delivered: %s", entry["id"])
                except Exception as e:
                    result = {"status": "failed", "error": str(e)}
                    logger.warning("Scheduled send failed: %s", e)
                _set_status(entry["id"], "sending", **result)
        except Exception as e:
            logger.warning("Scheduler cycle error: %s", e)
        await asyncio.sleep(15)


def start_scheduler(mcp_app) -> dict[str, Any]:
    global _task, _lock
    if _task is not None and not _task.done():
        return {"running": True, "message": "Already running"}
    # One sender per outbox file. Another backend that has the lock also sends what we add.
    _lock = _lock or lock_file(_file().with_name(_file().name + ".lock"))
    if _lock is None:
        return {"running": True, "message": "Another email-mcp process sends the scheduled mail"}
    _hold_missed()
    loop = asyncio.get_event_loop()
    _task = loop.create_task(_process_queue(mcp_app))
    return {"running": True, "message": "Scheduler started"}


def resume_scheduler(mcp_app) -> dict[str, Any]:
    """Called at startup: the installed app goes on with mail scheduled in an earlier run.

    Only its HTTP backend. Several source processes (service, dev, stdio clients) can share one
    outbox file, and each of them resuming would send the same mail more than once.
    """
    if is_frozen() and "--http" in sys.argv and any(e["status"] in ("scheduled", "sending") for e in list_scheduled()):
        return start_scheduler(mcp_app)
    return {"running": False, "message": "Nothing to resume"}
