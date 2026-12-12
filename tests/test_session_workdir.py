"""CLI session folder: stored write-once, filtered in /api/sessions, used as the shell default cwd."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agentforge.config import set_request_workdir
from agentforge.tools.shell import shell
from web.server import api as api_module
from web.server.app import app
from web.server.database import ChatDatabase
from web.server.ws_endpoint import _session_workdir_for, _with_workdir, _workdir_prompt_line


@pytest.fixture
def db(tmp_path: Path) -> ChatDatabase:
    database = ChatDatabase(tmp_path / "workdir.db")
    database.create_tables()
    return database


def test_create_session_stores_workdir_and_host(db):
    db.create_session("c1", source="cli", workdir=" /work/a ", workdir_host="mac")
    row = db.get_session("c1")
    assert (row.workdir, row.workdir_host) == ("/work/a", "mac")
    assert row.to_dict()["workdir"] == "/work/a"


def test_host_without_workdir_is_dropped(db):
    db.create_session("c1", source="cli", workdir_host="mac")
    assert db.get_session("c1").workdir_host is None


def test_overlong_workdir_is_dropped_not_cut(db):
    db.create_session("c1", source="cli", workdir="/" + "x" * 1100)
    assert db.get_session("c1").workdir is None


def test_sessions_api_filters_by_workdir(db):
    db.create_session("a1", source="cli", workdir="/work/a", workdir_host="mac")
    db.create_session("a2", source="cli", workdir="/work/a", workdir_host="box")
    db.create_session("b1", source="cli", workdir="/work/b", workdir_host="mac")
    with TestClient(app) as tc:
        api_module.set_database(db)
        ids = {s["id"] for s in tc.get("/api/sessions?source=cli&workdir=/work/a").json()}
        on_mac = {s["id"] for s in tc.get("/api/sessions?source=cli&workdir=/work/a&host=mac").json()}
    assert ids == {"a1", "a2"}
    assert on_mac == {"a1"}


def test_shell_defaults_to_session_workdir(tmp_path: Path):
    set_request_workdir(str(tmp_path))
    try:
        assert Path(shell("pwd").strip().splitlines()[-1]).resolve() == tmp_path.resolve()
    finally:
        set_request_workdir(None)


def test_shell_ignores_a_workdir_missing_on_this_host(tmp_path: Path):
    set_request_workdir(str(tmp_path / "not-here"))
    try:
        assert "does not exist" not in shell("pwd")
    finally:
        set_request_workdir(None)


def test_worker_payload_wins_over_the_session_row(db):
    db.create_session("c1", source="cli", workdir="/work/row")
    assert _session_workdir_for(db, "c1", {"_session_workdir": "/work/payload"}) == "/work/payload"
    assert _session_workdir_for(db, "c1", {}) == "/work/row"
    assert _workdir_prompt_line(None) == ""
    line = _workdir_prompt_line("/work/row")
    assert line.startswith("Working directory: /work/row.")
    assert "Search this directory and its children" in line
    assert _with_workdir("prompt", None) == "prompt"
    assert _with_workdir("prompt", "/work/row") == f"prompt\n\n{line}"
