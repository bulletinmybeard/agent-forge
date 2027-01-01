"""BrowserDatabase: test runs of a chat and their steps.

Same setup as ``SubAgentDatabase``: the shared chat SQLite file, NullPool, raw SQL.
Rows go away with the session (``ChatDatabase._delete_browser_runs``).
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


def is_check(step: dict) -> bool:
    return step["kind"] == "check" or (step["kind"] == "request" and bool(step["detail"].get("expect_status")))


def counted_checks(steps: list[dict]) -> list[dict]:
    """The checks, less those that named no single element and were then repeated with the right one.

    Only when nothing was done in between. Otherwise a check could make good for another page.
    """
    kept: list[dict] = []
    missed: list[dict] = []
    for step in steps:
        if not is_check(step):
            missed = []
            continue
        detail = step["detail"]
        if detail.get("kind") in ("value", "changed"):
            replaced = [old for old in missed if old["detail"].get("expected") == detail.get("expected")]
            kept = [old for old in kept if not any(old is other for other in replaced)]
        if detail.get("no_target"):
            missed.append(step)
        kept.append(step)
    return kept


def unchecked_values(steps: list[dict]) -> list[str]:
    """Values that were entered and then replaced, or left at the end, without any check."""
    found: list[str] = []
    waiting: dict[str, str] = {}
    for step in steps:
        detail = step["detail"]
        if is_check(step):
            if not detail.get("no_target"):
                waiting = {}
        elif step["ok"] and detail.get("action") in ("fill", "select") and detail.get("value"):
            target = detail.get("target")
            names = target if isinstance(target, dict) else {"text": str(target or "")}
            field = next((str(names[key]) for key in ("name", "label", "text", "css") if names.get(key)), "field")
            key, entry = json.dumps(target, sort_keys=True), f'{field}: "{str(detail["value"])[:80]}"'
            if waiting.get(key, entry) != entry:
                found.append(waiting[key])
            waiting[key] = entry
    return [*found, *waiting.values()]


def is_next_case(steps: list[dict], target: object, value: str) -> bool:
    """Whether *value* follows another one in the same field that was already checked."""
    checked = False
    for step in reversed(steps):
        detail = step["detail"]
        if is_check(step):
            checked = True
        elif step["ok"] and detail.get("action") in ("fill", "select") and detail.get("target") == target:
            return checked and detail.get("value") not in (None, value)
    return False


def verdict(steps: list[dict], ended: str | None) -> str:
    """The checks decide. ``ended`` is None, "stopped", "lost", or "failed" for a replay that could not go on."""
    if ended:
        return ended
    checks = [step["ok"] for step in counted_checks(steps)]
    if not checks:
        return "not checked"
    return "passed" if all(checks) else "failed"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BrowserDatabase:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path).expanduser()
        self.engine = create_engine(
            f"sqlite:///{self.db_path}", poolclass=NullPool, connect_args={"check_same_thread": False}
        )
        event.listen(self.engine, "connect", _set_sqlite_pragmas)
        self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

    def create_tables(self) -> None:
        alembic_upgrade(self.db_path, database="chat")

    def _rows(self, sql: str, **values) -> list[dict]:
        with self.SessionLocal() as session:
            return [dict(row._mapping) for row in session.execute(text(sql), values)]

    def _write(self, sql: str, **values) -> int:
        with self.SessionLocal() as session:
            changed = session.execute(text(sql), values).rowcount  # type: ignore[attr-defined]
            session.commit()
        return changed

    @staticmethod
    def _step(row: dict) -> dict:
        return {**row, "detail": json.loads(row["detail"]), "ok": bool(row["ok"])}

    def _runs(self, where: str, **values) -> list[dict]:
        runs = self._rows(f"SELECT * FROM browser_runs WHERE {where} ORDER BY seq", **values)  # noqa: S608
        for run in runs:
            rows = self._rows("SELECT * FROM browser_steps WHERE run_id = :id ORDER BY number", id=run["id"])
            run["steps"] = [self._step(row) for row in rows]
        return runs

    def create_run(self, session_id: str, machine: str, start_url: str) -> dict:
        run_id = uuid4().hex
        self._write(
            "INSERT INTO browser_runs (id, session_id, machine, start_url, status, summary, created_at)"
            " VALUES (:id, :sid, :machine, :url, 'running', '', :now)",
            id=run_id,
            sid=session_id,
            machine=machine,
            url=start_url,
            now=_now(),
        )
        run = self.run(run_id)
        assert run is not None
        return run

    def add_step(
        self, run_id: str, *, kind: str, detail: dict, ok: bool, url: str, elapsed_ms: int, picture: str | None = None
    ) -> dict:
        step_id = uuid4().hex
        self._write(
            "INSERT INTO browser_steps (id, run_id, number, kind, detail, ok, url, elapsed_ms, picture)"
            " SELECT :id, :run, COALESCE(MAX(number), 0) + 1, :kind, :detail, :ok, :url, :ms, :picture"
            " FROM browser_steps WHERE run_id = :run",
            id=step_id,
            run=run_id,
            kind=kind,
            detail=json.dumps(detail, ensure_ascii=False),
            ok=ok,
            url=url,
            ms=elapsed_ms,
            picture=picture,
        )
        step = self.step(step_id)
        assert step is not None
        return step

    def set_picture(self, step_id: str, picture: str) -> None:
        self._write("UPDATE browser_steps SET picture = :picture WHERE id = :id", id=step_id, picture=picture)

    def step(self, step_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM browser_steps WHERE id = :id", id=step_id)
        return self._step(rows[0]) if rows else None

    def finish_run(self, run_id: str, *, ended: str | None, summary: str) -> dict | None:
        """None when the run had already ended."""
        run = self.run(run_id)
        if run is None:
            return None
        moved = self._write(
            "UPDATE browser_runs SET status = 'done', verdict = :verdict, summary = :summary, finished_at = :now"
            " WHERE id = :id AND status = 'running'",
            id=run_id,
            verdict=verdict(run["steps"], ended),
            summary=summary,
            now=_now(),
        )
        return self.run(run_id) if moved else None

    def run(self, run_id: str) -> dict | None:
        runs = self._runs("id = :id", id=run_id)
        return runs[0] if runs else None

    def runs(self, session_id: str) -> list[dict]:
        return self._runs("session_id = :sid", sid=session_id)

    def run_ids(self, session_ids: set[str] | None) -> list[str]:
        """Of these chats, or of all."""
        rows = self._rows("SELECT id, session_id FROM browser_runs")
        return [row["id"] for row in rows if session_ids is None or row["session_id"] in session_ids]

    def last_machine(self) -> str | None:
        rows = self._rows("SELECT machine FROM browser_runs ORDER BY seq DESC LIMIT 1")
        return rows[0]["machine"] if rows else None

    def open_runs(self) -> list[dict]:
        return self._runs("status = 'running'")
