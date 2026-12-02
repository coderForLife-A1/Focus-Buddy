import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import sessionmaker

from api.database import FocusSession, User, initialize_database
from api.main import app


class DatabaseInitializationTests(unittest.TestCase):
    def test_migrates_legacy_tables_and_persists_user_scoped_session(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "legacy.db"
            test_engine = create_engine(f"sqlite:///{database_path}")
            with test_engine.begin() as connection:
                connection.exec_driver_sql(
                    """CREATE TABLE focus_sessions (
                        id INTEGER PRIMARY KEY,
                        client_session_id TEXT UNIQUE,
                        started_at TEXT NOT NULL,
                        ended_at TEXT NOT NULL,
                        session_ms INTEGER NOT NULL,
                        focus_ms INTEGER NOT NULL,
                        focus_rate REAL NOT NULL,
                        distraction_count INTEGER NOT NULL,
                        created_at TEXT NOT NULL
                    )"""
                )
                connection.exec_driver_sql(
                    """INSERT INTO focus_sessions VALUES
                       (1, 'old-session', '2026-01-01', '2026-01-01',
                        60000, 50000, 83.3, 1, '2026-01-01')"""
                )
                connection.exec_driver_sql(
                    """CREATE TABLE todos (
                        id INTEGER PRIMARY KEY,
                        title TEXT NOT NULL,
                        is_done BOOLEAN NOT NULL DEFAULT 0,
                        due_date TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )"""
                )
                connection.exec_driver_sql(
                    """INSERT INTO todos VALUES
                       (1, 'legacy task', 0, NULL, '2026-01-01', '2026-01-01')"""
                )

            initialize_database(test_engine)
            session_factory = sessionmaker(bind=test_engine, expire_on_commit=False)
            with session_factory() as db:
                legacy_session = db.get(FocusSession, 1)
                self.assertEqual(legacy_session.user_id, "legacy")
                db.add(User(id="mock-user"))
                db.add(
                    FocusSession(
                        user_id="mock-user",
                        client_session_id="mock-session",
                        started_at="2026-12-02T10:00:00+00:00",
                        ended_at="2026-12-02T10:01:00+00:00",
                        session_ms=60000,
                        focus_ms=55000,
                        focus_rate=91.6,
                        distraction_count=0,
                        created_at="2026-12-02T10:01:00+00:00",
                    )
                )
                db.commit()
                saved = db.scalar(
                    select(FocusSession).where(
                        FocusSession.user_id == "mock-user",
                        FocusSession.client_session_id == "mock-session",
                    )
                )
                self.assertIsNotNone(saved)
                self.assertEqual(saved.focus_ms, 55000)

            inspector = inspect(test_engine)
            for table_name in ("focus_sessions", "todos", "calendar_events", "summaries"):
                user_column = next(
                    column
                    for column in inspector.get_columns(table_name)
                    if column["name"] == "user_id"
                )
                self.assertFalse(user_column["nullable"])
                self.assertTrue(
                    any(
                        key.get("referred_table") == "users"
                        and key.get("constrained_columns") == ["user_id"]
                        for key in inspector.get_foreign_keys(table_name)
                    )
                )
            with test_engine.connect() as connection:
                self.assertEqual(connection.execute(text("SELECT 1")).scalar_one(), 1)
            test_engine.dispose()

    def test_health_returns_503_with_database_error_details(self):
        with patch("api.main.check_database", side_effect=RuntimeError("database unavailable")):
            response = TestClient(app).get("/health")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json(),
            {
                "ok": False,
                "database": "unavailable",
                "error": "database unavailable",
            },
        )


if __name__ == "__main__":
    unittest.main()
