"""Browser runs and steps in the chat database, and the verdict."""

from __future__ import annotations

import pytest

from web.server.browser.database import BrowserDatabase, verdict
from web.server.database import ChatDatabase


def step(step_kind="check", ok=True, **detail):
    return {"kind": step_kind, "ok": ok, "detail": detail}


def missed():
    return step(ok=False, kind="value", expected="2", no_target=True)


@pytest.mark.parametrize(
    ("steps", "ended", "expected"),
    [
        ([], None, "not checked"),
        ([step("act"), step("secret")], None, "not checked"),
        ([step()], None, "passed"),
        ([step(), step(ok=False)], None, "failed"),
        ([step(ok=False, kind_="text"), step(kind_="text")], None, "failed"),
        ([step("act", ok=False), step()], None, "passed"),
        # A check that named no element is made good by the next one, when nothing was done in between.
        ([missed(), step(kind="value", expected="2")], None, "passed"),
        ([missed(), missed(), step(kind="value", expected="2")], None, "passed"),
        ([missed(), step(ok=False, kind="value", expected="2")], None, "failed"),
        ([missed()], None, "failed"),
        ([missed(), step(kind="value", expected="3")], None, "failed"),
        ([missed(), step(kind="text", expected="2")], None, "failed"),
        ([missed(), step("act"), step(kind="value", expected="2")], None, "failed"),
        ([step("request", ok=False)], None, "not checked"),
        ([step("request", ok=False, expect_status=200)], None, "failed"),
        ([step("request", expect_status=200)], None, "passed"),
        ([step()], "stopped", "stopped"),
        ([step(ok=False)], "lost", "lost"),
    ],
)
def test_verdict(steps, ended, expected):
    assert verdict(steps, ended) == expected


@pytest.fixture
def world(tmp_path):
    chat = ChatDatabase(tmp_path / "chat.db")
    chat.create_tables()
    chat.create_session("s1", title="One")
    chat.create_session("s2", title="Two")
    yield chat, BrowserDatabase(tmp_path / "chat.db")
    chat.engine.dispose()


def add(db, run_id, ok=True, kind="check"):
    return db.add_step(run_id, kind=kind, detail={"a": "ä"}, ok=ok, url="http://x", elapsed_ms=5, picture=None)


def test_run_and_steps(world):
    _, db = world
    run = db.create_run("s1", "laptop", "http://x")
    assert (run["status"], run["verdict"], run["steps"]) == ("running", None, [])
    first, second = add(db, run["id"]), add(db, run["id"], ok=False)
    assert (first["number"], second["number"]) == (1, 2)
    assert db.step(second["id"])["run_id"] == run["id"]
    assert [found["id"] for found in db.open_runs()] == [run["id"]]
    done = db.finish_run(run["id"], ended=None, summary="nope")
    assert (done["status"], done["verdict"], done["summary"]) == ("done", "failed", "nope")
    assert done["steps"][0]["detail"] == {"a": "ä"} and done["steps"][1]["ok"] is False
    assert db.finish_run(run["id"], ended="lost", summary="") is None
    assert db.run(run["id"])["verdict"] == "failed"
    assert db.open_runs() == [] and len(db.runs("s1")) == 1 and db.runs("s2") == []


@pytest.mark.parametrize("delete", [lambda chat: chat.delete_session("s1"), lambda chat: chat.delete_user_chat_data()])
def test_goes_away_with_the_chat(world, delete):
    chat, db = world
    step_id = add(db, db.create_run("s1", "laptop", "")["id"])["id"]
    delete(chat)
    assert db.runs("s1") == [] and db.step(step_id) is None
