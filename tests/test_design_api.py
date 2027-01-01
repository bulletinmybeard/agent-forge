"""Routes behind the design panel and the design tools."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import web.server.api as api_module
from tests.test_design_page_check import CAT, OK_PAGE
from web.server.database import ChatDatabase
from web.server.design import api as design_api
from web.server.design import service
from web.server.design.database import DesignDatabase


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


@pytest.fixture
def world(tmp_path, monkeypatch):
    chat = ChatDatabase(tmp_path / "chat.db")
    chat.create_tables()
    chat.create_session("s1", title="One")
    db = DesignDatabase(tmp_path / "chat.db")
    monkeypatch.setattr(service, "_db", db)
    monkeypatch.setattr(api_module, "auth_enabled", lambda: False)
    ws = FakeWS()
    monkeypatch.setitem(api_module.state.active_ws, "s1", ws)
    app = FastAPI()
    app.include_router(design_api.router)
    app.include_router(design_api.internal_router)
    service.store_catalogue("s1", CAT)
    yield TestClient(app), db, ws
    chat.engine.dispose()


def save(client, html=OK_PAGE, base=0, session_id="s1"):
    return client.post(
        f"/internal/sessions/{session_id}/design/save",
        json={"title": "Contact", "html": html, "summary": "Contact form", "base_version": base},
    )


def edit(client, edits, base=1):
    return client.post(
        "/internal/sessions/s1/design/edit",
        json={"edits": [{"old": old, "new": new} for old, new in edits], "summary": "Edit", "base_version": base},
    )


def test_component_endpoint_saves_and_notifies(world):
    client, _, ws = world
    body = {"name": "rating", "tsx": "export function Rating() {}", "css": "", "summary": "Add", "base_version": 0}
    response = client.post("/internal/sessions/s1/design/component", json=body)
    assert response.json() == {"version": 1, "title": "Components"}
    assert client.get("/api/design/s1").json()["current"]["components"]["rating"]["css"] == ""
    assert len(ws.sent) == 1
    edit_body = {"edits": [{"old": "Rating", "new": "Stars", "file": "rating"}], "summary": "s", "base_version": 1}
    assert client.post("/internal/sessions/s1/design/edit", json=edit_body).status_code == 200
    assert "Stars" in client.get("/internal/sessions/s1/design").json()["components"]["rating"]["tsx"]


def current(client):
    return client.get("/api/design/s1").json()["current"]


def test_save_then_read(world):
    client, _, _ = world
    assert current(client) is None
    assert save(client).json() == {"version": 1, "title": "Contact"}
    body = client.get("/api/design/s1").json()
    assert body["current"]["html"] == OK_PAGE
    assert [version["version"] for version in body["versions"]] == [1]
    assert client.get("/internal/sessions/s1/design").json()["html"] == OK_PAGE
    assert client.get("/internal/sessions/s1/design/history").json()["versions"][0]["summary"] == "Contact form"


def test_rejected_page_is_not_stored(world):
    client, _, _ = world
    response = save(client, "<iframe></iframe>")
    assert response.status_code == 422
    assert "<iframe>" in response.json()["errors"][0]
    assert current(client) is None


def test_save_without_catalogue(world):
    client, _, _ = world
    response = save(client, session_id="s2")
    assert response.status_code == 422
    assert "web UI" in response.json()["errors"][0]


def test_edit_applies_all_or_none(world):
    client, _, _ = world
    save(client)
    assert edit(client, [("Contact us", "Write to us"), ("missing", "x")]).status_code == 422
    assert current(client)["html"] == OK_PAGE
    assert edit(client, [("Contact us", "Write to us"), ("Clear", "Reset")]).json()["version"] == 2
    page = current(client)["html"]
    assert "Write to us" in page and "Reset" in page


def test_edit_needs_a_unique_match(world):
    client, _, _ = world
    save(client)
    response = edit(client, [("tinker-component name=", "x")])
    assert response.status_code == 422
    assert "3 times" in response.json()["errors"][0]
    assert edit(client, [("", "x")]).status_code == 422


def test_edit_result_is_checked(world):
    client, _, _ = world
    save(client)
    assert edit(client, [("<h1>", '<h1 onclick="1">')]).status_code == 422


def test_edit_before_the_first_page(world):
    client, _, _ = world
    assert edit(client, [("a", "b")], base=0).status_code == 404


def test_stale_edit(world):
    client, _, _ = world
    save(client)
    save(client, base=1)
    response = edit(client, [("Contact us", "x")], base=1)
    assert response.status_code == 409
    assert response.json()["current_version"] == 2


def test_revert_copies(world):
    client, _, _ = world
    save(client, "<p>one</p>")
    save(client, "<p>two</p>", base=1)
    save(client, "<p>three</p>", base=2)
    page = client.post("/api/design/s1/revert", json={"version": 1}).json()
    assert (page["version"], page["html"], page["reverted_from"]) == (4, "<p>one</p>", 1)
    assert client.get("/api/design/s1/versions/3").json()["html"] == "<p>three</p>"


def test_agent_revert_checks_the_base_version(world):
    client, _, _ = world
    save(client, "<p>one</p>")
    save(client, "<p>two</p>", base=1)
    url = "/internal/sessions/s1/design/revert"
    assert client.post(url, json={"version": 1, "base_version": 1}).status_code == 409
    assert client.post(url, json={"version": 9, "base_version": 2}).status_code == 404
    assert client.post(url, json={"version": 2, "base_version": 2}).status_code == 422
    assert client.post(url, json={"version": 1, "base_version": 2}).json() == {"version": 3, "title": "Contact"}


def test_revert_works_when_a_component_is_gone(world):
    client, _, _ = world
    save(client)
    save(client, "<p>two</p>", base=1)
    service.store_catalogue("s1", {"Stats": CAT["Stats"]})
    assert client.post("/api/design/s1/revert", json={"version": 1}).json()["html"] == OK_PAGE


def test_unknown_versions_are_404(world):
    client, _, _ = world
    save(client)
    for path in ("/api/design/s1/versions/9", "/api/design/s1/versions/0", "/api/design/s1/versions/-1"):
        assert client.get(path).status_code == 404
    assert client.get("/internal/sessions/s2/design").status_code == 404


def test_other_user_gets_404(world, monkeypatch):
    client, _, _ = world
    save(client)
    monkeypatch.setattr(design_api, "session_owned", lambda session_id: False)
    assert client.get("/api/design/s1").status_code == 404
    assert client.get("/api/design/s1/versions/1").status_code == 404
    assert client.post("/api/design/s1/revert", json={"version": 1}).status_code == 404


def test_live_event(world):
    client, _, ws = world
    save(client, "<p>one</p>")
    save(client, "<p>two</p>", base=1)
    client.post("/api/design/s1/revert", json={"version": 1})
    client.post("/internal/sessions/s1/design/revert", json={"version": 2, "base_version": 3})
    save(client, "<iframe>", base=4)
    assert ws.sent == [{"type": "design.updated", "version": version, "title": "Contact"} for version in (1, 2, 3, 4)]


def test_invalid_catalogue_keeps_the_stored_one(world):
    assert service.store_catalogue("s1", {"Button": {"props": 1}}) == CAT
    assert service.store_catalogue("s1", None) == CAT
    assert service.store_catalogue("s2", None) is None
