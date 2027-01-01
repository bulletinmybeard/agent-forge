"""DesignDatabase: one page per chat session, and every version of it.

Same setup as ``CanvasDatabase``: the shared chat SQLite file, NullPool, raw SQL.
Rows go away with their session (``ChatDatabase._delete_designs``).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from web.server.canvas.database import _set_sqlite_pragmas
from web.server.database.migrate import upgrade as alembic_upgrade
from web.server.database.models import _iso


class StaleVersionError(Exception):
    """The page changed since the version an edit was based on."""

    def __init__(self, current: int) -> None:
        super().__init__(f"the current version is {current}")
        self.current = current


class DesignDatabase:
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

    @staticmethod
    def _ensure_design(session, session_id: str, now: str) -> None:
        session.execute(
            text("INSERT OR IGNORE INTO designs (session_id, created_at, updated_at) VALUES (:sid, :now, :now)"),
            {"sid": session_id, "now": now},
        )

    def set_catalogue(self, session_id: str, catalogue: dict) -> None:
        now = datetime.now().isoformat()
        with self.SessionLocal() as session:
            self._ensure_design(session, session_id, now)
            session.execute(
                text("UPDATE designs SET catalogue = :catalogue WHERE session_id = :sid"),
                {"sid": session_id, "catalogue": json.dumps(catalogue, ensure_ascii=False)},
            )
            session.commit()

    def get_catalogue(self, session_id: str) -> dict | None:
        with self.SessionLocal() as session:
            raw = session.execute(
                text("SELECT catalogue FROM designs WHERE session_id = :sid"), {"sid": session_id}
            ).scalar()
        return json.loads(raw) if raw else None

    def get(self, session_id: str, version: int = 0) -> dict | None:
        """One version with its HTML. Version 0 is the current one."""
        with self.SessionLocal() as session:
            row = session.execute(
                text("""
                    SELECT v.version, d.current_version, v.title, v.html, v.components, v.summary, v.reverted_from,
                           v.created_at
                    FROM design_versions v JOIN designs d ON d.session_id = v.session_id
                    WHERE v.session_id = :sid
                      AND v.version = CASE WHEN :version = 0 THEN d.current_version ELSE :version END
                """),
                {"sid": session_id, "version": version},
            ).one_or_none()
        if row is None:
            return None
        components = json.loads(row.components) if row.components else {}
        return {**row._mapping, "components": components, "created_at": _iso(row.created_at)}

    def history(self, session_id: str) -> list[dict]:
        """Every version without its HTML, newest first."""
        with self.SessionLocal() as session:
            rows = session.execute(
                text("""
                    SELECT v.version, d.current_version, v.title, v.summary, v.reverted_from, v.created_at
                    FROM design_versions v JOIN designs d ON d.session_id = v.session_id
                    WHERE v.session_id = :sid ORDER BY v.version DESC
                """),
                {"sid": session_id},
            ).all()
        return [{**row._mapping, "created_at": _iso(row.created_at)} for row in rows]

    def replace_current(
        self, session_id: str, *, title: str, html: str, summary: str | None, base_version: int, components: dict
    ) -> dict:
        """Change the current version itself. ``summary=None`` keeps the one it has."""
        now = datetime.now().isoformat()
        values = {"sid": session_id, "base": base_version, "title": title, "now": now}
        with self.SessionLocal() as session:
            moved = session.execute(
                text("""
                    UPDATE designs SET title = :title, updated_at = :now
                    WHERE session_id = :sid AND current_version = :base
                """),
                values,
            )
            if moved.rowcount == 0:
                current = session.execute(
                    text("SELECT current_version FROM designs WHERE session_id = :sid"), {"sid": session_id}
                ).scalar_one()
                raise StaleVersionError(current)
            session.execute(
                text("""
                    UPDATE design_versions
                    SET title = :title, html = :html, summary = COALESCE(:summary, summary), components = :components
                    WHERE session_id = :sid AND version = :base
                """),
                {**values, "html": html, "summary": summary, "components": json.dumps(components)},
            )
            session.commit()
        return self.get(session_id)

    def add_version(
        self,
        session_id: str,
        *,
        title: str,
        html: str,
        summary: str,
        base_version: int,
        reverted_from: int | None = None,
        components: dict | None = None,
    ) -> dict:
        """Store the next version, or raise ``StaleVersionError`` when ``base_version`` is not current."""
        now = datetime.now().isoformat()
        with self.SessionLocal() as session:
            self._ensure_design(session, session_id, now)
            # The guarded update takes SQLite's write lock, so two writers cannot both pass it.
            moved = session.execute(
                text("""
                    UPDATE designs SET current_version = :base + 1, title = :title, updated_at = :now
                    WHERE session_id = :sid AND current_version = :base
                """),
                {"sid": session_id, "base": base_version, "title": title, "now": now},
            )
            if moved.rowcount == 0:
                current = session.execute(
                    text("SELECT current_version FROM designs WHERE session_id = :sid"), {"sid": session_id}
                ).scalar_one()
                session.rollback()
                raise StaleVersionError(current)
            session.execute(
                text("""
                    INSERT INTO design_versions
                        (session_id, version, title, html, components, summary, reverted_from, created_at)
                    VALUES (:sid, :version, :title, :html, :components, :summary, :reverted_from, :now)
                """),
                {
                    "sid": session_id,
                    "version": base_version + 1,
                    "title": title,
                    "html": html,
                    "components": json.dumps(components, ensure_ascii=False) if components else None,
                    "summary": summary,
                    "reverted_from": reverted_from,
                    "now": now,
                },
            )
            session.commit()
        page = self.get(session_id, base_version + 1)
        assert page is not None
        return page
