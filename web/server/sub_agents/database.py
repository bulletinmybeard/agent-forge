"""SubAgentDatabase: groups of sub-agents and their runs.

Same setup as ``DesignDatabase``: the shared chat SQLite file, NullPool, raw SQL.
Rows go away with the parent session (``ChatDatabase._delete_sub_agents``).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from web.server.canvas.database import _set_sqlite_pragmas
from web.server.database.migrate import upgrade as alembic_upgrade

ACTIVE_RUN = ("queued", "running", "waiting")
FINAL_RUN = ("done", "error", "timeout", "stopped")
ACTIVE_GROUP = ("running", "merging", "ready")
# Stands in for the user turn before a combined reply. Nobody typed one.
SUB_AGENTS_FINISHED = "[Automatic: the sub-agents finished]"

_RUN_FIELDS = {"child_session_id", "job_id", "current", "summary", "error", "started_at", "finished_at"}
_GROUP_FIELDS = {"reply", "posted_at"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SubAgentDatabase:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).expanduser()
        self.engine = create_engine(
            f"sqlite:///{self.db_path}",
            poolclass=NullPool,
            connect_args={"check_same_thread": False},
        )
        event.listen(self.engine, "connect", _set_sqlite_pragmas)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def create_tables(self) -> None:
        alembic_upgrade(self.db_path, database="chat")

    def _rows(self, sql: str, **values) -> list[dict]:
        with self.SessionLocal() as session:
            return [dict(row._mapping) for row in session.execute(text(sql), values)]

    def _groups(self, where: str, **values) -> list[dict]:
        groups = self._rows(f"SELECT * FROM sub_agent_groups WHERE {where} ORDER BY created_at, rowid", **values)  # noqa: S608
        for group in groups:
            group["overrides"] = json.loads(group["overrides"])
            group["runs"] = self._rows(
                "SELECT * FROM sub_agent_runs WHERE group_id = :gid ORDER BY seq", gid=group["id"]
            )
        return groups

    def _run(self, column: str, value: str) -> dict | None:
        rows = self._rows(f"SELECT * FROM sub_agent_runs WHERE {column} = :value", value=value)  # noqa: S608
        return rows[0] if rows else None

    def create_group(
        self,
        session_id: str,
        *,
        reason: str,
        prompt: str,
        overrides: dict,
        user_id: str | None,
        tasks: list[dict],
    ) -> dict:
        group_id = uuid4().hex
        with self.SessionLocal() as session:
            session.execute(
                text("""
                    INSERT INTO sub_agent_groups
                        (id, session_id, user_id, reason, prompt, overrides, status, created_at)
                    VALUES (:id, :sid, :user, :reason, :prompt, :overrides, 'running', :now)
                """),
                {
                    "id": group_id,
                    "sid": session_id,
                    "user": user_id,
                    "reason": reason,
                    "prompt": prompt,
                    "overrides": json.dumps(overrides, ensure_ascii=False),
                    "now": now_iso(),
                },
            )
            for task in tasks:
                session.execute(
                    text("""
                        INSERT INTO sub_agent_runs (id, group_id, name, task, status)
                        VALUES (:id, :gid, :name, :task, 'queued')
                    """),
                    {"id": uuid4().hex, "gid": group_id, "name": task["name"], "task": task["task"]},
                )
            session.commit()
        group = self.group(group_id)
        assert group is not None
        return group

    def group(self, group_id: str) -> dict | None:
        groups = self._groups("id = :id", id=group_id)
        return groups[0] if groups else None

    def groups(self, session_id: str) -> list[dict]:
        return self._groups("session_id = :sid", sid=session_id)

    def active_group(self, session_id: str) -> dict | None:
        groups = self._groups("session_id = :sid AND status IN ('running', 'merging', 'ready')", sid=session_id)
        return groups[-1] if groups else None

    def open_groups(self) -> list[dict]:
        return self._groups("status IN ('running', 'merging', 'ready')")

    def run(self, run_id: str) -> dict | None:
        return self._run("id", run_id)

    def run_by_child(self, child_session_id: str) -> dict | None:
        return self._run("child_session_id", child_session_id)

    def next_queued(self) -> dict | None:
        rows = self._rows("SELECT * FROM sub_agent_runs WHERE status = 'queued' ORDER BY seq LIMIT 1")
        return rows[0] if rows else None

    def count_running(self) -> int:
        return self._rows("SELECT COUNT(*) AS n FROM sub_agent_runs WHERE status IN ('running', 'waiting')")[0]["n"]

    def _move(self, table: str, row_id: str, frm: tuple[str, ...], to: str, fields: dict) -> bool:
        sets = "".join(f", {name} = :{name}" for name in fields)
        states = {f"frm{i}": status for i, status in enumerate(frm)}
        marks = ", ".join(f":{name}" for name in states)
        with self.SessionLocal() as session:
            moved = session.execute(
                text(f"UPDATE {table} SET status = :to{sets} WHERE id = :id AND status IN ({marks})"),  # noqa: S608
                {**fields, **states, "to": to, "id": row_id},
            )
            session.commit()
        return moved.rowcount == 1

    def move_run(self, run_id: str, *, frm: tuple[str, ...], to: str, **fields) -> bool:
        """Change the status only when it is one of ``frm``. False when it was not."""
        assert fields.keys() <= _RUN_FIELDS
        return self._move("sub_agent_runs", run_id, frm, to, fields)

    def move_group(self, group_id: str, *, frm: tuple[str, ...], to: str, **fields) -> bool:
        assert fields.keys() <= _GROUP_FIELDS
        return self._move("sub_agent_groups", group_id, frm, to, fields)

    def add_call(self, run_id: str, current: str | None = None) -> int:
        with self.SessionLocal() as session:
            session.execute(
                text("UPDATE sub_agent_runs SET tool_calls = tool_calls + 1, current = :current WHERE id = :id"),
                {"id": run_id, "current": current},
            )
            session.commit()
        run = self.run(run_id)
        return run["tool_calls"] if run else 0
