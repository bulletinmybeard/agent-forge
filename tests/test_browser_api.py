"""Routes for browser tests, and the places that have to end a run."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import web.server.api as api_module
from tests.browser_world import SITE, build
from web.server import api_user_data
from web.server.browser import api
from web.server.browser import service as service_module


@pytest.fixture
def world(tmp_path, monkeypatch):
    built = build(tmp_path, monkeypatch)
    monkeypatch.setattr(api_module, "auth_enabled", lambda: False)
    monkeypatch.setattr(api_module, "get_db", lambda: built.chat)
    monkeypatch.setattr(api_module, "job_store", built.jobs)
    monkeypatch.setattr(api_user_data, "get_db", lambda: built.chat)
    monkeypatch.setattr(api_user_data, "get_upload_base", lambda: None)
    monkeypatch.setattr(api_user_data, "_memory_status", lambda: "cleared")
    monkeypatch.setattr(api_user_data.sub_agents, "stop_user", lambda _actor: None)
    monkeypatch.setattr(api_module.sub_agents, "sync_child", _nothing)
    monkeypatch.setattr(api_module.sub_agents, "stop_session", _nothing)
    monkeypatch.setattr(api_module.sub_agents, "pump", _nothing)
    app = FastAPI()
    for router in (api.router, api.internal_router, api_module.router, api_module.internal, api_user_data.router):
        app.include_router(router)
    built.client = TestClient(app)
    yield built
    built.chat.engine.dispose()


async def _nothing(*_args):
    return None


def tool(world, name, args=None, session_id="s1", **query):
    return world.client.post(f"/internal/sessions/{session_id}/browser/{name}", json=args or {}, params=query)


def test_run_over_http(world):
    assert tool(world, "check", {"kind": "text", "expected": "a"}).status_code == 422
    assert tool(world, "start", {"url": SITE}, dry_run=True).json() == {"question": None}
    tool(world, "start", {"url": SITE})
    tool(world, "check", {"kind": "text", "expected": "a"})
    body = world.client.get("/api/browser/s1").json()
    step = body["runs"][0]["steps"][1]
    assert body["open"]["machine"] == "laptop" and step["picture"] is True
    picture = world.client.get(f"/api/browser/s1/pictures/{step['id']}")
    assert picture.content == b"\xff\xd8jpeg" and picture.headers["content-type"] == "image/jpeg"
    assert world.client.get(f"/api/browser/s2/pictures/{step['id']}").status_code == 404
    assert world.client.get("/api/browser/hosts").json()["machines"][0]["busy"] is True
    assert world.client.get("/api/browser/s1/log/network").json() == {"text": "page text"}
    assert world.client.get("/api/browser/s1/log/page").status_code == 422
    assert world.client.post("/api/browser/s1/stop").json() == {"ok": True}
    assert world.client.post("/api/browser/s1/close").json() == {"ok": True}
    assert world.client.get("/api/browser/s1").json()["open"] is None


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", ""), ("get", "/pictures/x"), ("get", "/log/network"), ("post", "/stop"), ("post", "/close")],
)
def test_someone_elses_chat(world, monkeypatch, method, path):
    monkeypatch.setattr(api, "session_owned", lambda session_id: session_id != "s1")
    assert getattr(world.client, method)(f"/api/browser/s1{path}").status_code == 404
    if path != "/pictures/x":
        assert getattr(world.client, method)(f"/api/browser/s2{path}").status_code == 200


def test_the_job_ends_the_run(world):
    tool(world, "start", {"url": SITE})
    world.client.post("/internal/jobs/job-s1/status", json={"status": "running"})
    assert world.db.runs("s1")[0]["status"] == "running"
    world.client.post("/internal/jobs/job-s1/status", json={"status": "done"})
    assert world.db.runs("s1")[0]["verdict"] == "not checked"
    assert world.service.open_browser("s1")


def test_deleting_a_chat_closes_its_browser(world):
    tool(world, "start", {"url": SITE})
    assert world.client.delete("/api/sessions/s1").status_code == 200
    assert world.service.open_browser("s1") is None and world.hub.of("close") and world.db.runs("s1") == []


def test_deleting_all_chats(world):
    tool(world, "start", {"url": SITE})
    tool(world, "check", {"kind": "text", "expected": "a"})
    folder = world.pictures / world.db.runs("s1")[0]["id"]
    assert folder.is_dir()
    assert world.client.post("/api/user-data/delete", json={"confirm": "delete"}).status_code == 200
    assert not folder.exists()


def test_not_started(world, monkeypatch):
    monkeypatch.setattr(service_module, "_service", None)
    assert world.client.get("/api/browser/s1").status_code == 404
    assert tool(world, "start", {"url": SITE}).status_code == 422
    assert asyncio.run(api.get_hosts())["machines"] == []
