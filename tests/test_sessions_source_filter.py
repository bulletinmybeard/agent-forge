"""GET /api/sessions ``source`` filter (single, comma-separated, all) and the version in /api/health."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from agentforge import __version__ as agentforge_version
from web.server import api as api_module
from web.server.app import app
from web.server.database import ChatDatabase


@pytest.fixture
def client(tmp_path):
    db = ChatDatabase(tmp_path / "sessions_source.db")
    db.create_tables()
    db.create_session("w1", source="web")
    db.create_session("c1", source="cli")
    db.create_session("f1", source="felix")
    with TestClient(app) as tc:
        api_module.set_database(db)
        yield tc


def _ids(tc: TestClient, query: str) -> set[str]:
    resp = tc.get(f"/api/sessions{query}")
    assert resp.status_code == 200
    return {s["id"] for s in resp.json()}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("", {"w1"}),
        ("?source=cli", {"c1"}),
        ("?source=web,cli", {"w1", "c1"}),
        ("?source=web,%20cli,", {"w1", "c1"}),
        ("?source=all", {"w1", "c1", "f1"}),
    ],
)
def test_source_filter(client, query, expected):
    assert _ids(client, query) == expected


def test_health_reports_version(client):
    assert client.get("/api/health").json()["version"] == agentforge_version
