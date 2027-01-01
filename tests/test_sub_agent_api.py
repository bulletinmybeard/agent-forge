"""Routes for sub-agents and the places that have to stop them."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import web.server.api as api_module
from tests.sub_agent_world import build, finish, tasks
from web.server import api_user_data, auth_api
from web.server.queue.models import JobStatus
from web.server.sub_agents import api as sub_agents_api
from web.server.sub_agents import service


@pytest.fixture
def world(tmp_path, monkeypatch):
    built = build(tmp_path, monkeypatch)
    monkeypatch.setattr(api_module, "auth_enabled", lambda: False)
    monkeypatch.setattr(api_module, "get_db", lambda: built.chat)
    monkeypatch.setattr(api_module, "job_store", built.jobs)
    app = FastAPI()
    for router in (
        sub_agents_api.router,
        sub_agents_api.internal_router,
        api_module.router,
        api_module.internal,
        api_user_data.router,
    ):
        app.include_router(router)
    built.client = TestClient(app)
    yield built
    built.chat.engine.dispose()


def spawn(world, **body):
    return world.client.post(
        "/internal/sessions/s1/sub-agents", json={"tasks": tasks("a", "b"), "reason": "faster", **body}
    )


def test_spawn(world):
    assert spawn(world).json() == {"names": ["a", "b"], "start": "auto"}
    assert len(world.enqueued) == 2


def test_dry_run_starts_nothing(world):
    assert spawn(world, dry_run=True).status_code == 200
    assert world.db.groups("s1") == []


def test_refused_spawn(world):
    response = spawn(world, tasks=tasks("a"))
    assert response.status_code == 422
    assert "2 to 6" in response.json()["detail"]


def test_snapshot(world):
    spawn(world)
    first, second = world.enqueued
    world.chat.add_message(
        first.session_id,
        "assistant",
        "tool_calls",
        metadata={"calls": [{"name": "shell", "args": {"command": "df"}}]},
    )
    asyncio.run(finish(world, first, result="Fine"))
    world.buffer.events[second.session_id] = [{"type": "tool.call", "name": "shell", "args": {"command": "ls"}}]
    group = world.client.get("/api/sub-agents/s1").json()["groups"][0]
    done, running = group["runs"]
    assert (done["status"], done["summary"], done["session_id"]) == ("done", "Fine", first.session_id)
    assert done["tool_calls"] == [{"name": "shell", "args": {"command": "df"}}]
    assert running["tool_calls"] == [{"name": "shell", "args": {"command": "ls"}}]
    assert running["elapsed"] >= 0
    assert "overrides" not in group


def test_snapshot_of_a_child_names_its_parent(world):
    spawn(world)
    child = world.enqueued[0].session_id
    snapshot = world.client.get(f"/api/sub-agents/{child}").json()
    assert snapshot == {"groups": [], "parent": {"session_id": "s1", "name": "a", "status": "running"}}


def test_open_question(world):
    spawn(world)
    child = world.enqueued[0].session_id
    world.db.move_run(world.db.run_by_child(child)["id"], frm=("running",), to="waiting")
    ask = {"type": "confirm.request", "request_id": "cr_1", "prompt": "Restart?", "kind": "always"}
    world.chat.add_message(child, "assistant", "confirm_prompt", content="Restart?", metadata=ask)
    run = world.client.get("/api/sub-agents/s1").json()["groups"][0]["runs"][0]
    assert run["question"] == {"request_id": "cr_1", "prompt": "Restart?", "kind": "always"}


def test_stop_routes(world):
    spawn(world)
    group = world.db.groups("s1")[0]
    assert world.client.post(f"/api/sub-agents/runs/{group['runs'][0]['id']}/stop").status_code == 200
    assert world.client.post(f"/api/sub-agents/groups/{group['id']}/stop").status_code == 200
    assert world.db.group(group["id"])["status"] == "stopped"
    assert world.client.post("/api/sub-agents/runs/nope/stop").status_code == 404
    assert world.client.post("/api/sub-agents/groups/nope/stop").status_code == 404


def test_routes_answer_404_for_others(world, monkeypatch):
    spawn(world)
    group = world.db.groups("s1")[0]
    monkeypatch.setattr(sub_agents_api, "session_owned", lambda session_id: False)
    assert world.client.get("/api/sub-agents/s1").status_code == 404
    assert world.client.post(f"/api/sub-agents/runs/{group['runs'][0]['id']}/stop").status_code == 404
    assert world.client.post(f"/api/sub-agents/groups/{group['id']}/stop").status_code == 404
    assert world.db.group(group["id"])["status"] == "running"


def test_worker_status_ends_the_run(world):
    spawn(world)
    job = world.enqueued[0]
    world.chat.add_message(job.session_id, "assistant", "result", content="Fine")
    assert world.client.post(f"/internal/jobs/{job.job_id}/status", json={"status": "done"}).status_code == 200
    assert world.db.run_by_child(job.session_id)["status"] == "done"


def all_cancelled(world):
    return {world.jobs.get_job(job.job_id).status for job in world.enqueued} == {JobStatus.CANCELLED}


def test_deleting_the_parent_cancels_jobs(world):
    spawn(world)
    assert world.client.delete("/api/sessions/s1").status_code == 200
    assert all_cancelled(world)
    assert world.db.groups("s1") == []


def test_bulk_deletes_cancel_jobs(world, monkeypatch, tmp_path):
    spawn(world)
    monkeypatch.setattr(api_user_data, "get_db", lambda: world.chat)
    monkeypatch.setattr(api_user_data, "clear_session_attachments", lambda *a, **k: 0)
    monkeypatch.setattr(api_user_data, "_memory_status", lambda: "cleared")
    monkeypatch.setattr(api_user_data, "get_upload_base", lambda: tmp_path)
    path = next(path for r in api_user_data.router.routes if (path := getattr(r, "path", "")).endswith("/delete"))
    assert world.client.post(path, json={"confirm": "delete"}).status_code == 200
    assert all_cancelled(world)


def test_deleting_a_user_cancels_jobs(world, monkeypatch, tmp_path):
    spawn(world)
    children = [job.session_id for job in world.enqueued]
    monkeypatch.setattr(auth_api, "job_store", world.jobs)
    monkeypatch.setattr(auth_api, "_require_user", lambda: SimpleNamespace(is_admin=True))
    monkeypatch.setattr(auth_api, "get_db", lambda: SimpleNamespace(delete_user=lambda user_id: ["s1", *children]))
    monkeypatch.setattr(auth_api, "_drop_deleted_user_runtime", lambda user_id: None)
    monkeypatch.setattr(auth_api, "clear_session_attachments", lambda *a, **k: 0)
    monkeypatch.setattr(auth_api, "get_upload_base", lambda: tmp_path)
    monkeypatch.setattr(auth_api, "get_conversation_memory", lambda: None)
    monkeypatch.setattr(auth_api, "delete_personal_points", lambda user_id: None)
    auth_api.delete_user("u1")
    assert all_cancelled(world)


def test_stop_user_leaves_others_alone(world):
    mine = world.db.create_group("s1", reason="r", prompt="p", overrides={}, user_id="u1", tasks=tasks("a", "b"))
    other = world.db.create_group("s2", reason="r", prompt="p", overrides={}, user_id="u2", tasks=tasks("a", "b"))
    service.stop_user("u1")
    assert world.db.group(mine["id"])["status"] == "stopped"
    assert world.db.group(other["id"])["status"] == "running"
