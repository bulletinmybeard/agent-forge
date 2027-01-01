"""Sub-agent groups and runs in the chat database."""

from __future__ import annotations

import pytest

from web.server.database import ChatDatabase
from web.server.sub_agents.database import SubAgentDatabase

TASKS = [{"name": "web-02", "task": "Check web-02"}, {"name": "web-01", "task": "Check web-01"}]


@pytest.fixture
def world(tmp_path):
    chat = ChatDatabase(tmp_path / "chat.db")
    chat.create_tables()
    chat.create_session("s1", title="One")
    chat.create_session("s2", title="Two")
    yield chat, SubAgentDatabase(tmp_path / "chat.db")
    chat.engine.dispose()


def add(db, session_id="s1"):
    return db.create_group(
        session_id, reason="faster", prompt="Check all", overrides={"a": 1}, user_id=None, tasks=TASKS
    )


def test_group_keeps_task_order(world):
    _, db = world
    group = add(db)
    assert [run["name"] for run in group["runs"]] == ["web-02", "web-01"]
    assert {run["status"] for run in group["runs"]} == {"queued"}
    assert (group["status"], group["overrides"], group["prompt"]) == ("running", {"a": 1}, "Check all")
    assert db.active_group("s1")["id"] == group["id"]
    assert db.active_group("s2") is None


def test_next_queued_is_the_oldest(world):
    _, db = world
    first = add(db)
    add(db, "s2")
    assert db.next_queued()["id"] == first["runs"][0]["id"]


def test_move_run_only_from_expected_status(world):
    _, db = world
    run_id = add(db)["runs"][0]["id"]
    assert db.move_run(run_id, frm=("queued",), to="running", child_session_id="c1", job_id="j1")
    assert db.run_by_child("c1")["id"] == run_id
    assert db.count_running() == 1
    assert db.move_run(run_id, frm=("running",), to="done", summary="fine")
    assert not db.move_run(run_id, frm=("running",), to="done", summary="other")
    assert db.run(run_id)["summary"] == "fine"
    assert db.count_running() == 0


def test_two_connections_cannot_both_move_a_group(world, tmp_path):
    _, db = world
    group_id = add(db)["id"]
    other = SubAgentDatabase(tmp_path / "chat.db")
    assert [d.move_group(group_id, frm=("running",), to="merging") for d in (db, other)] == [True, False]


def test_calls_are_counted(world):
    _, db = world
    run_id = add(db)["runs"][0]["id"]
    assert [db.add_call(run_id), db.add_call(run_id)] == [1, 2]


def test_deleting_the_parent_deletes_groups_and_runs(world):
    chat, db = world
    gone, kept = add(db), add(db, "s2")
    assert chat.delete_session("s1")
    assert db.group(gone["id"]) is None
    assert db.run(gone["runs"][0]["id"]) is None
    assert len(db.group(kept["id"])["runs"]) == 2
