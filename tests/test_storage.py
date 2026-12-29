"""BUG-046: what the installed app writes must survive closing it, and damage must not erase data."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "email_mcp"

# Runs in a child process that looks like the PyInstaller onefile backend: sys.frozen is set
# and the package sits in a _MEI folder that is deleted between the two runs.
CHILD = r"""
import asyncio, base64, json, sys, time
import httpx
import fastmcp.client  # pywin32 looks up its DLLs differently once sys.frozen is set
sys.frozen = True
from email_mcp import autorespond, contacts, mailing_lists_store, persistence, scheduler, signatures, templates, watcher
from email_mcp.server import app

assert "_MEI" in contacts.__file__, contacts.__file__
AUTH = {"Authorization": "Basic " + base64.b64encode(b"sandra:vienna2026").decode()}

async def call(method, url, **kw):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.request(method, url, headers=AUTH, **kw)
        r.raise_for_status()
        return r.json()

if sys.argv[1] == "write":
    contacts.add_contact("Alice", "alice@example.com")
    templates.add_template("greeting", "Hi")
    signatures.set_signature("default", "Regards")
    scheduler.schedule_send("a@example.com", "later", "body", time.time() + 86400)
    mailing_lists_store.upsert_user_preset({"id": "news"})
    persistence.save_persisted_service("mine", "smtp", {"smtp_server": "smtp.example.com"})
    autorespond.add_rule("rule1", match_pattern="x")
    watcher._save_persisted_config({"enabled": False, "interval": 77})
    asyncio.run(call("POST", "/api/drafts", json={"id": "d1", "subject": "draft"}))
else:
    print("RESULT" + json.dumps({
        "contacts": [c["name"] for c in contacts.list_contacts()],
        "templates": [t["name"] for t in templates.list_templates()],
        "signature": signatures.get_signature("default")["signature"],
        "scheduled": [e["subject"] for e in scheduler.list_scheduled()],
        "lists": list(mailing_lists_store.load_user_presets()),
        "services": list(persistence.load_persisted_services()),
        "rules": [r["name"] for r in autorespond.list_rules()],
        "watcher": (watcher._load_persisted_config() or {}).get("interval"),
        "drafts": [d["id"] for d in asyncio.run(call("GET", "/api/drafts"))["drafts"]],
    }))
"""


def _run_installed_app(tmp_path: Path, mei_name: str, mode: str, *, tauri: bool) -> subprocess.CompletedProcess[str]:
    mei = tmp_path / "temp" / mei_name
    shutil.copytree(PACKAGE, mei / "email_mcp", ignore=shutil.ignore_patterns("__pycache__"))
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EMAIL_", "SMTP_", "IMAP_"))}
    env |= {"PYTHONPATH": str(mei), "LOCALAPPDATA": str(tmp_path / "local"), "PYTHONDONTWRITEBYTECODE": "1"}
    if tauri:
        env["EMAIL_MCP_TAURI"] = "1"
    result = subprocess.run(
        [sys.executable, str(script), mode], env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, result.stderr[-3000:]
    shutil.rmtree(tmp_path / "temp")  # PyInstaller deletes _MEI on exit; a temp cleanup takes the rest
    return result


@pytest.mark.parametrize("tauri", [True, False], ids=["started-by-shell", "exe-started-directly"])
def test_installed_app_keeps_everything_after_exit(tmp_path, tauri):
    _run_installed_app(tmp_path, "_MEI1", "write", tauri=tauri)
    out = _run_installed_app(tmp_path, "_MEI2", "read", tauri=tauri).stdout
    assert json.loads(out.split("RESULT", 1)[1]) == {
        "contacts": ["Alice"],
        "templates": ["greeting"],
        "signature": "Regards",
        "scheduled": ["later"],
        "lists": ["news"],
        "services": ["mine"],
        "rules": ["rule1"],
        "watcher": 77,
        "drafts": ["d1"],
    }


# -- Source runs and the NSSM service keep their files where they are -------------------------


def test_source_run_keeps_its_paths(monkeypatch):
    from email_mcp import contacts, scheduler, signatures, templates, web

    monkeypatch.delenv("EMAIL_MCP_TAURI", raising=False)
    for path_of, name in (
        (contacts._file, "contacts"),
        (scheduler._file, "scheduled"),
        (templates._file, "templates"),
        (signatures._file, "signatures"),
        (web._drafts_file, "drafts"),
    ):
        monkeypatch.delenv(f"EMAIL_MCP_{name.upper()}_FILE")
        assert path_of() == PACKAGE.parent / f"{name}.json"


def test_source_run_keeps_credentials_and_lists_paths(monkeypatch):
    from email_mcp import mailing_lists_store, persistence

    for var in ("EMAIL_MCP_TAURI", "EMAIL_MCP_CREDENTIALS_FILE", "EMAIL_MCP_MAILING_LISTS_USER_FILE"):
        monkeypatch.delenv(var, raising=False)
    assert persistence.credentials_file() == PACKAGE.parent / "service_credentials.json"
    assert mailing_lists_store.user_file() == PACKAGE.parent / "mailing_lists_user.json"


def test_installed_app_reads_only_its_own_env_file(monkeypatch, tmp_path):
    """In the frozen app the "repo root" is %TEMP%: a stray .env there must not configure mail."""
    from email_mcp import server

    fake_module = tmp_path / "temp" / "_MEI1" / "email_mcp" / "server.py"
    (tmp_path / "temp").mkdir()
    (tmp_path / "temp" / ".env").write_text("BUG046_STRAY=1\n", encoding="utf-8")
    app_dir = tmp_path / "local" / "ai.fleet.email-mcp"
    app_dir.mkdir(parents=True)
    (app_dir / ".env").write_text("BUG046_OWN=1\n", encoding="utf-8")
    monkeypatch.setattr(server, "__file__", str(fake_module))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("BUG046_STRAY", "x")  # registers both names for cleanup
    monkeypatch.setenv("BUG046_OWN", "x")
    del os.environ["BUG046_STRAY"], os.environ["BUG046_OWN"]
    server._load_env_file()
    assert "BUG046_STRAY" not in os.environ
    assert os.environ["BUG046_OWN"] == "1"


# -- A damaged file is an error and stays as it is ---------------------------------------------


def _contacts():
    from email_mcp import contacts

    return importlib.reload(contacts).add_contact("B", "b@example.com")


def _schedule():
    from email_mcp import scheduler

    return importlib.reload(scheduler).schedule_send("b@example.com", "s", "b", time.time() + 999)


def _template():
    from email_mcp import templates

    return importlib.reload(templates).add_template("t")


def _signature():
    from email_mcp import signatures

    return importlib.reload(signatures).set_signature("default", "s")


def _credentials():
    from email_mcp import persistence

    return persistence.save_persisted_service("b", "smtp", {})


def _mailing_list():
    from email_mcp import mailing_lists_store

    return mailing_lists_store.upsert_user_preset({"id": "b"})


def _token():
    from email_mcp import oauth

    return oauth.save_token(oauth.OAuthToken("b@example.com", "x", "x", oauth.GRAPH_SCOPE, 0))


WRITERS = {
    "EMAIL_MCP_CONTACTS_FILE": _contacts,
    "EMAIL_MCP_SCHEDULED_FILE": _schedule,
    "EMAIL_MCP_TEMPLATES_FILE": _template,
    "EMAIL_MCP_SIGNATURES_FILE": _signature,
    "EMAIL_MCP_CREDENTIALS_FILE": _credentials,
    "EMAIL_MCP_MAILING_LISTS_USER_FILE": _mailing_list,
    "EMAIL_MCP_OAUTH_TOKEN_FILE": _token,
}


@pytest.mark.parametrize("content", ['[{"id": "a", "name": "secret-ma', '"wrong type"'], ids=["cut-off", "wrong-type"])
@pytest.mark.parametrize("env_var", WRITERS)
def test_damaged_file_is_an_error_and_not_overwritten(monkeypatch, tmp_path, env_var, content):
    path = tmp_path / "store.json"
    path.write_text(content, encoding="utf-8")
    monkeypatch.setenv(env_var, str(path))
    with pytest.raises(RuntimeError) as err:
        WRITERS[env_var]()
    assert path.read_text(encoding="utf-8") == content
    assert str(path) in str(err.value)
    assert "secret-ma" not in str(err.value)
    assert os.listdir(tmp_path) == ["store.json"]


@pytest.mark.parametrize("attr", ["_RULES_FILE", "_PENDING_FILE"])
def test_damaged_autorespond_files(monkeypatch, tmp_path, attr):
    from email_mcp import autorespond

    path = tmp_path / "store.json"
    path.write_text("[{", encoding="utf-8")
    monkeypatch.setattr(autorespond, attr, path)
    with pytest.raises(RuntimeError):
        if attr == "_RULES_FILE":
            autorespond.add_rule("r")
        else:
            autorespond.add_pending({}, "b", "s", "r")
    assert path.read_text(encoding="utf-8") == "[{"


def test_stopping_the_watcher_keeps_a_damaged_config(monkeypatch, tmp_path):
    from email_mcp import watcher

    class Task:
        cancelled = False

        def done(self):
            return False

        def cancel(self):
            self.cancelled = True

    path = tmp_path / "watcher.json"
    path.write_text('{"enabled": tr', encoding="utf-8")
    task = Task()
    monkeypatch.setattr(watcher, "_PERSIST_FILE", path)
    monkeypatch.setattr(watcher, "_watcher_task", task)
    assert watcher.stop_watcher()["running"] is False
    assert task.cancelled
    assert path.read_text(encoding="utf-8") == '{"enabled": tr'
    assert watcher.watcher_status()["persisted_enabled"] is False


async def test_api_reports_damaged_drafts(client, auth, monkeypatch, tmp_path):
    path = tmp_path / "drafts.json"
    path.write_text('{"d1": {"id"', encoding="utf-8")
    monkeypatch.setenv("EMAIL_MCP_DRAFTS_FILE", str(path))
    for method, kw in (("GET", {}), ("POST", {"json": {"subject": "new"}})):
        resp = await client.request(method, "/api/drafts", headers=auth, **kw)
        assert resp.status_code == 500
        assert "drafts.json" in resp.json()["detail"]
    assert path.read_text(encoding="utf-8") == '{"d1": {"id"'


def test_server_starts_with_damaged_credentials(monkeypatch, tmp_path):
    from email_mcp.server import EmailMCP

    path = tmp_path / "creds.json"
    path.write_text("{", encoding="utf-8")
    monkeypatch.setenv("EMAIL_MCP_CREDENTIALS_FILE", str(path))
    EmailMCP()
    assert path.read_text(encoding="utf-8") == "{"


def test_empty_file_counts_as_no_data(monkeypatch, tmp_path):
    """Nothing in it to lose, and the live service has an empty token file."""
    path = tmp_path / "store.json"
    path.write_bytes(b"")
    monkeypatch.setenv("EMAIL_MCP_OAUTH_TOKEN_FILE", str(path))
    _token()
    assert len(json.loads(path.read_text(encoding="utf-8"))) == 1


def test_saving_keeps_entries_it_does_not_understand(monkeypatch, tmp_path):
    path = tmp_path / "store.json"
    path.write_text('{"services": {"odd": {"config": null}}}', encoding="utf-8")
    monkeypatch.setenv("EMAIL_MCP_CREDENTIALS_FILE", str(path))
    _credentials()
    assert set(json.loads(path.read_text(encoding="utf-8"))["services"]) == {"odd", "b"}


def test_interrupted_save_keeps_the_old_file(monkeypatch, tmp_path):
    path = tmp_path / "store.json"
    monkeypatch.setenv("EMAIL_MCP_CONTACTS_FILE", str(path))
    _contacts()
    before = path.read_bytes()

    def broken(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    from email_mcp import contacts

    with pytest.raises(RuntimeError):
        contacts.add_contact("C", "c@example.com")
    assert path.read_bytes() == before
    assert os.listdir(tmp_path) == ["store.json"]


# -- Scheduled mail: never late in a burst, never twice ----------------------------------------


class FakeMcp:
    def __init__(self, during_send=None):
        self.sent: list[str] = []
        self.during_send = during_send

    async def call_tool(self, _name, args):
        self.sent.append(args["subject"])
        if self.during_send:
            self.during_send()


@pytest.fixture
def outbox(monkeypatch, tmp_path):
    from email_mcp import scheduler

    path = tmp_path / "scheduled.json"
    monkeypatch.setenv("EMAIL_MCP_SCHEDULED_FILE", str(path))
    importlib.reload(scheduler)

    def write(*entries):
        base = {"to": "a@example.com", "body": "b", "service": "default", "status": "scheduled", "created_at": 1}
        path.write_text(json.dumps([base | {"id": e["subject"], **e} for e in entries]), encoding="utf-8")

    def status():
        return {e["subject"]: e["status"] for e in json.loads(path.read_text(encoding="utf-8"))}

    yield scheduler, write, status
    if scheduler._task:
        scheduler._task.cancel()


async def _one_cycle(scheduler, mcp):
    scheduler.start_scheduler(mcp)
    await asyncio.sleep(0.2)


async def test_mail_overdue_from_an_earlier_run_is_not_sent(outbox):
    scheduler, write, status = outbox
    write(
        {"subject": "old", "send_at": time.time() - 3600},
        {"subject": "cut-off", "send_at": time.time() - 3600, "status": "sending"},
        {"subject": "future", "send_at": time.time() + 3600},
    )
    mcp = FakeMcp()
    await _one_cycle(scheduler, mcp)
    assert mcp.sent == []
    assert status() == {"old": "missed", "cut-off": "missed", "future": "scheduled"}


async def test_mail_scheduled_in_this_run_is_sent_once(outbox):
    scheduler, _write, status = outbox
    scheduler.schedule_send("a@example.com", "now", "b", time.time() - 1)
    # Another request reads the store while the mail is being sent.
    mcp = FakeMcp(during_send=scheduler.list_scheduled)
    await _one_cycle(scheduler, mcp)
    assert mcp.sent == ["now"]
    assert status() == {"now": "sent"}


async def test_nothing_is_sent_when_the_outbox_cannot_be_saved(outbox, monkeypatch):
    scheduler, _write, status = outbox
    scheduler.schedule_send("a@example.com", "now", "b", time.time() - 1)

    def broken(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    mcp = FakeMcp()
    await _one_cycle(scheduler, mcp)
    assert mcp.sent == []
    assert status() == {"now": "scheduled"}


async def test_a_failed_save_after_sending_does_not_send_again(outbox, monkeypatch):
    scheduler, _write, status = outbox
    scheduler.schedule_send("a@example.com", "now", "b", time.time() - 1)

    def broken(*_args):
        raise OSError("disk full")

    mcp = FakeMcp(during_send=lambda: monkeypatch.setattr(os, "replace", broken))
    await _one_cycle(scheduler, mcp)
    monkeypatch.undo()
    assert mcp.sent == ["now"]
    assert status() == {"now": "sending"}  # held as missed on the next start


async def test_a_reported_send_failure_is_not_recorded_as_sent(outbox):
    scheduler, _write, status = outbox
    scheduler.schedule_send("a@example.com", "now", "b", time.time() - 1)

    class Failing(FakeMcp):
        async def call_tool(self, name, args):
            await super().call_tool(name, args)
            return {"success": False, "error": "no such service"}

    await _one_cycle(scheduler, Failing())
    assert status() == {"now": "failed"}


async def test_only_one_process_sends_from_an_outbox(outbox, tmp_path):
    scheduler, write, status = outbox
    write({"subject": "due", "send_at": time.time() - 5})
    code = (
        "import sys, pathlib; from email_mcp.storage import lock_file; "
        "h = lock_file(pathlib.Path(sys.argv[1])); print(h is not None, flush=True); sys.stdin.read()"
    )
    env = os.environ | {"PYTHONPATH": str(PACKAGE.parent)}
    other = subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path / "scheduled.json.lock")],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert other.stdout.readline().strip() == "True"
        mcp = FakeMcp()
        await _one_cycle(scheduler, mcp)
        assert mcp.sent == [] and scheduler._task is None
        assert status() == {"due": "scheduled"}  # left to the other process
    finally:
        other.communicate("")
    await _one_cycle(scheduler, mcp)  # the lock is free once that process ended
    assert status() == {"due": "missed"}


async def test_send_at_must_be_a_number(client, auth):
    body = {"to": "a@example.com", "subject": "s", "body": "b", "send_at": "tomorrow"}
    assert (await client.post("/api/schedule", json=body, headers=auth)).status_code == 422


def test_a_briefly_locked_file_is_read_again(monkeypatch, tmp_path):
    from email_mcp import storage

    path = tmp_path / "store.json"
    path.write_text("[1]", encoding="utf-8")
    real, calls = Path.read_text, []

    def flaky(self, *args, **kw):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError
        return real(self, *args, **kw)

    monkeypatch.setattr(Path, "read_text", flaky)
    assert storage.read_json(path, list) == [1]


async def test_installed_app_resumes_the_outbox(outbox, monkeypatch):
    scheduler, write, _status = outbox
    write({"subject": "future", "send_at": time.time() + 3600})
    assert scheduler.resume_scheduler(FakeMcp())["running"] is False  # source run: unchanged
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "argv", ["run_server.py", "--stdio"])
    assert scheduler.resume_scheduler(FakeMcp())["running"] is False
    monkeypatch.setattr(sys, "argv", ["run_server.py", "--http"])
    assert scheduler.resume_scheduler(FakeMcp())["running"] is True
