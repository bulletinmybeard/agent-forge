"""Designs and their versions in the chat database."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from web.server.database import ChatDatabase
from web.server.design import service
from web.server.design.database import DesignDatabase, StaleVersionError


@pytest.fixture
def world(tmp_path):
    chat = ChatDatabase(tmp_path / "chat.db")
    chat.create_tables()
    chat.create_session("s1", title="One")
    chat.create_session("child", parent_session_id="s1", title="Child")
    chat.create_session("other", title="Other")
    yield chat, DesignDatabase(tmp_path / "chat.db")
    chat.engine.dispose()


def add(db: DesignDatabase, session_id: str, base: int, html: str | None = None, **extra) -> dict:
    return db.add_version(
        session_id, title="Form", html=html or f"<p>{base + 1}</p>", summary="s", base_version=base, **extra
    )


def rows(chat: ChatDatabase, table: str) -> list[str]:
    with chat.SessionLocal() as session:
        return [row[0] for row in session.execute(text(f"SELECT session_id FROM {table}"))]  # noqa: S608


def test_first_version(world):
    _, db = world
    assert add(db, "s1", 0, "<p>x</p>")["version"] == 1
    page = db.get("s1")
    assert (page["version"], page["current_version"], page["html"], page["title"]) == (1, 1, "<p>x</p>", "Form")
    assert db.get("s1", 2) is None


def test_catalogue_without_page(world):
    _, db = world
    db.set_catalogue("s1", {"Button": {}})
    db.set_catalogue("s1", {"Badge": {}})
    assert db.get_catalogue("s1") == {"Badge": {}}
    assert db.get_catalogue("other") is None
    assert db.get("s1") is None
    assert db.history("s1") == []


def test_stale_save_is_refused(world):
    _, db = world
    for base in range(3):
        add(db, "s1", base)
    with pytest.raises(StaleVersionError) as caught:
        add(db, "s1", 2)
    assert caught.value.current == 3
    assert [version["version"] for version in db.history("s1")] == [3, 2, 1]


def test_restore_during_run(world):
    _, db = world
    for base in range(3):
        add(db, "s1", base)
    restored = add(db, "s1", 3, "<p>1</p>", reverted_from=1)
    assert (restored["version"], restored["reverted_from"]) == (4, 1)
    with pytest.raises(StaleVersionError):
        add(db, "s1", 3, "<p>from the run</p>")
    assert db.get("s1")["html"] == "<p>1</p>"


def test_old_versions_do_not_change(world):
    _, db = world
    for base in range(4):
        add(db, "s1", base)
    assert [db.get("s1", version)["html"] for version in (1, 2, 3)] == ["<p>1</p>", "<p>2</p>", "<p>3</p>"]
    assert all("html" not in version for version in db.history("s1"))


def test_saving_keeps_the_catalogue(world):
    _, db = world
    db.set_catalogue("s1", {"Button": {}})
    add(db, "s1", 0)
    assert db.get_catalogue("s1") == {"Button": {}}


def test_delete_session(world):
    chat, db = world
    for session_id in ("s1", "child", "other"):
        add(db, session_id, 0)
    assert chat.delete_session("s1")
    assert rows(chat, "designs") == ["other"]
    assert rows(chat, "design_versions") == ["other"]


def test_delete_user_chat_data(world):
    chat, db = world
    for session_id in ("s1", "child", "other"):
        add(db, session_id, 0)
    chat.delete_user_chat_data()
    assert rows(chat, "designs") == []
    assert rows(chat, "design_versions") == []


def draft(tsx: str = "export function Rating() { return null }", css: str = "") -> dict:
    return {"tsx": tsx, "css": css, "sha": {"tsx": None, "css": None}}


def test_drafts_follow_versions_and_revert(world, monkeypatch):
    _, db = world
    monkeypatch.setattr(service, "_db", db)
    service.save_component("s1", name="rating", tsx="one", css=".a{}", summary="s", base_version=None)
    first = db.get("s1")
    assert (first["version"], first["title"], first["html"]) == (1, "Components", "<p>No page yet.</p>")
    # Versions start counting with the first page.
    db.add_version("s1", title="t", html="<p></p>", summary="s", base_version=1, components=first["components"])
    service.save_component("s1", name="rating", tsx="two", css="", summary="s", base_version=2)
    assert db.get("s1")["components"]["rating"]["tsx"] == "two"
    service.revert("s1", version=2)
    assert db.get("s1")["components"]["rating"]["tsx"] == "one"


def test_edit_changes_a_draft(world, monkeypatch):
    _, db = world
    monkeypatch.setattr(service, "_db", db)
    db.set_catalogue("s1", {})
    add(db, "s1", 0, components={"rating": draft("const size = 1")})
    service.edit("s1", edits=[("size = 1", "size = 2", "rating")], summary="s", base_version=1)
    page = db.get("s1")
    assert (page["html"], page["components"]["rating"]["tsx"]) == ("<p>1</p>", "const size = 2")


def test_rejects_bad_name_and_oversize_drafts(world, monkeypatch):
    _, db = world
    monkeypatch.setattr(service, "_db", db)
    for name, tsx in (("index", "x"), ("../x", "x"), ("big", "x" * (service.MAX_DRAFT_BYTES + 1))):
        with pytest.raises(service.PageRejectedError):
            service.save_component("s1", name=name, tsx=tsx, css="", summary="s", base_version=None)
    assert db.get("s1") is None
