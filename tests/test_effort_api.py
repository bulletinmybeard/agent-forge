"""HTTP API for session reasoning effort."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from web.server import api as api_module
from web.server.app import app
from web.server.database import ChatDatabase


def test_effort_levels_and_session_effort(tmp_path: Path, monkeypatch):
    # Local config.yaml may list script keys. The gate runs before routing,
    # so a missing route is 401 instead of 404. This test is about the route.
    monkeypatch.setattr("app.security.settings.security.api_keys", [])
    monkeypatch.setenv("AGENTFORGE_API_KEYS", "")
    monkeypatch.delenv("AGENTFORGE_ADMIN_PASSWORD", raising=False)
    db = ChatDatabase(tmp_path / "effort-api.db")
    db.create_tables()
    with TestClient(app) as client:
        api_module.set_database(db)

        cfg = api_module.get_fw_config()
        monkeypatch.setattr(cfg, "_effort_order", ("low", "medium", "high"))
        medium_map = cfg._compute_active_map("ollama")
        monkeypatch.setattr(cfg, "_effort_maps", {"low": dict(medium_map), "high": dict(medium_map)})
        levels = client.get("/api/effort-levels")
        assert levels.status_code == 200
        body = levels.json()
        assert body["default"] == "medium"
        names = [level["name"] for level in body["levels"]]
        assert "medium" in names

        created = client.post("/api/sessions", json={"title": "t", "effort": "high"})
        assert created.status_code == 201
        created_body = created.json()
        assert created_body["effort"] == "high"
        session_id = created_body["id"]

        omitted = client.post("/api/sessions", json={"title": "t"})
        assert omitted.status_code == 201
        assert omitted.json()["effort"] is None

        blank = client.post("/api/sessions", json={"title": "t", "effort": ""})
        assert blank.status_code == 201
        assert blank.json()["effort"] is None

        unknown = client.post("/api/sessions", json={"title": "t", "effort": "nope"})
        assert unknown.status_code == 400
        assert "Allowed" in unknown.json()["detail"]

        renamed = client.patch(f"/api/sessions/{session_id}", json={"title": "renamed"})
        assert renamed.status_code == 200
        got = client.get(f"/api/sessions/{session_id}")
        assert got.status_code == 200
        got_body = got.json()
        assert got_body["effort"] == "high"
        assert got_body["title"] == "renamed"

        null_title = client.patch(f"/api/sessions/{session_id}", json={"title": None})
        assert null_title.status_code == 200
        assert null_title.json()["title"] == "renamed"
        assert null_title.json()["effort"] == "high"
        blank_title = client.patch(f"/api/sessions/{session_id}", json={"title": ""})
        assert blank_title.status_code == 200
        stored = client.get(f"/api/sessions/{session_id}").json()
        assert stored["title"] == "renamed"
        assert stored["effort"] == "high"

        cleared = client.patch(f"/api/sessions/{session_id}", json={"effort": None})
        assert cleared.status_code == 200
        assert cleared.json()["effort"] is None

        still_bad = client.patch(f"/api/sessions/{session_id}", json={"effort": "nope"})
        assert still_bad.status_code == 400
        assert "Allowed" in still_bad.json()["detail"]
        after = client.get(f"/api/sessions/{session_id}")
        assert after.json()["effort"] is None
        assert after.json()["title"] == "renamed"

        restored = client.patch(f"/api/sessions/{session_id}", json={"effort": "high"})
        assert restored.status_code == 200
        assert restored.json()["effort"] == "high"
        emptied = client.patch(f"/api/sessions/{session_id}", json={"effort": ""})
        assert emptied.status_code == 200
        assert emptied.json()["effort"] is None
        assert client.get(f"/api/sessions/{session_id}").json()["title"] == "renamed"
