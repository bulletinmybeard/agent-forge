"""Session reasoning effort stored on chat_sessions."""

from pathlib import Path

from web.server.database.manager import ChatDatabase


def test_session_effort_round_trip(tmp_path: Path):
    db = ChatDatabase(tmp_path / "effort.db")
    db.create_tables()
    db.create_session("s1", effort="high")

    row = db.get_session("s1")
    assert row is not None
    assert row.effort == "high"
    assert row.to_dict()["effort"] == "high"

    renamed = db.update_session("s1", title="renamed")
    assert renamed is not None
    assert renamed.title == "renamed"
    assert renamed.effort == "high"

    cleared = db.update_session("s1", effort=None)
    assert cleared is not None
    assert cleared.effort is None
    assert cleared.to_dict()["effort"] is None

    lowered = db.update_session("s1", effort="low")
    assert lowered is not None
    assert lowered.effort == "low"
    assert lowered.to_dict()["effort"] == "low"
