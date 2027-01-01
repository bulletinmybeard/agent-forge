"""Prompt attachments are stored on the query row so a reloaded session shows them."""

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from web.server import api as api_module
from web.server.api import internal as internal_router
from web.server.api import set_database
from web.server.database import ChatDatabase
from web.server.database.manager import query_attachment_metadata, set_query_attachments

UPLOADS = [
    {
        "name": "SCR-fake.png",
        "path": "/app/data/uploads/s1/SCR-fake.png",
        "size": 1024,
        "content_type": "image/png",
        "is_image": True,
        "url": "/uploads/s1/SCR-fake.png",
    },
    {
        "name": "transactions.pdf",
        "path": "/app/data/uploads/s1/transactions.pdf",
        "extracted_path": "/app/data/uploads/s1/transactions.extracted.md",
        "size": 2048,
        "content_type": "application/pdf",
    },
]


def _db(tmp_path):
    db = ChatDatabase(tmp_path / "chat.db")
    db.create_tables()
    db.create_session("s1")
    return db


def _metas(db, msg_type):
    return [json.loads(m.metadata_json) for m in db.get_messages("s1") if m.type == msg_type]


def test_metadata_keeps_display_fields_and_drops_server_paths():
    entries = query_attachment_metadata(UPLOADS + [{"path": "/nameless"}, "junk"])
    assert entries == [
        {
            "name": "SCR-fake.png",
            "url": "/uploads/s1/SCR-fake.png",
            "size": 1024,
            "content_type": "image/png",
            "is_image": True,
        },
        {"name": "transactions.pdf", "size": 2048, "content_type": "application/pdf"},
    ]


def test_next_query_row_takes_the_attachments_once(tmp_path):
    db = _db(tmp_path)
    set_query_attachments("s1", UPLOADS)
    db.add_message("s1", "user", "query", "Compare these", metadata={"type": "query", "text": "Compare these"})
    db.add_message("s1", "assistant", "result", "Done", metadata={"type": "result"})
    db.add_message("s1", "user", "query", "Thanks", metadata={"type": "query", "text": "Thanks"})

    first, second = _metas(db, "query")
    assert [a["name"] for a in first["attachments"]] == ["SCR-fake.png", "transactions.pdf"]
    assert "attachments" not in second
    assert "attachments" not in _metas(db, "result")[0]


def test_prompt_without_attachments_clears_a_stale_entry(tmp_path):
    db = _db(tmp_path)
    set_query_attachments("s1", UPLOADS)
    set_query_attachments("s1", [])
    db.add_message("s1", "user", "query", "Hi", metadata={"type": "query", "text": "Hi"})
    assert _metas(db, "query") == [{"type": "query", "text": "Hi"}]


def test_worker_posted_query_row_carries_the_attachments(tmp_path, monkeypatch):
    # Worker modes (agent, ...) persist the query through /internal/sessions/{id}/event.
    monkeypatch.setattr(api_module, "auth_enabled", lambda: False)
    db = _db(tmp_path)
    previous_db = api_module._db
    app = FastAPI()
    app.include_router(internal_router)
    set_database(db)
    try:
        set_query_attachments("s1", UPLOADS)
        response = TestClient(app).post(
            "/internal/sessions/s1/event",
            json={
                "msg": {"type": "query", "text": "Compare these"},
                "role": "user",
                "msg_type": "query",
                "content": "Compare these",
            },
        )
        assert response.status_code == 200
    finally:
        set_database(previous_db)
    assert [a["name"] for a in _metas(db, "query")[0]["attachments"]] == ["SCR-fake.png", "transactions.pdf"]
