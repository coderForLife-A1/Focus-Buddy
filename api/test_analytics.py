import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import api.database as db_module
from api.database import FocusRun, FocusSession, FocusSessionEvent, Task
from api.main import app


class AnalyticsApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            f"sqlite:///{Path(self.temp_dir.name) / 'analytics.db'}",
            connect_args={"check_same_thread": False},
        )
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.patches = [
            patch.object(db_module, "engine", self.engine),
            patch.object(db_module, "SessionFactory", self.session_factory),
            patch.dict(os.environ, {"JWT_SECRET_KEY": "test-analytics-secret-9876543210"}),
        ]
        for patcher in self.patches:
            patcher.start()
        db_module._initialized_engines.clear()
        db_module.initialize_database(self.engine)
        self.client = TestClient(app)
        self.user_a = self.register("analytics-a@example.com")
        self.user_b = self.register("analytics-b@example.com")
        self.headers_a = {"Authorization": f"Bearer {self.user_a['access_token']}"}
        self.headers_b = {"Authorization": f"Bearer {self.user_b['access_token']}"}

    def tearDown(self):
        db_module._initialized_engines.clear()
        for patcher in reversed(self.patches):
            patcher.stop()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def register(self, email):
        response = self.client.post(
            "/api/auth/register",
            json={"email": email, "password": "StrongPassword1!"},
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def add_analytics_rows(self):
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            for days_ago, focus_ms, focus_rate in (
                (0, 1_800_000, 80.0),
                (1, 600_000, 70.0),
                (3, 1_200_000, 90.0),
            ):
                ended = (now - timedelta(days=days_ago)).isoformat()
                db.add(
                    FocusSession(
                        user_id=self.user_a["user"]["id"],
                        started_at=(now - timedelta(days=days_ago, minutes=25)).isoformat(),
                        ended_at=ended,
                        session_ms=1_500_000,
                        focus_ms=focus_ms,
                        focus_rate=focus_rate,
                        distraction_count=1,
                        final_state="COMPLETED",
                        created_at=ended,
                    )
                )
            run = FocusRun(
                id="tampered-analytics-run",
                user_id=self.user_a["user"]["id"],
                state="TAMPERED",
                started_at=now.isoformat(),
                tamper_reason="frozen_or_covered_camera",
            )
            db.add(run)
            db.flush()
            db.add(
                FocusSessionEvent(
                    user_id=self.user_a["user"]["id"],
                    run_id=run.id,
                    event_type="TAMPERED",
                    details=run.tamper_reason,
                    occurred_at=now.isoformat(),
                )
            )
            db.add_all(
                [
                    Task(
                        user_id=self.user_a["user"]["id"],
                        title="Completed task",
                        status="completed",
                        created_at=now.isoformat(),
                    ),
                    Task(
                        user_id=self.user_a["user"]["id"],
                        title="Open task",
                        status="pending",
                        created_at=now.isoformat(),
                    ),
                    Task(
                        user_id=self.user_b["user"]["id"],
                        title="Other user's task",
                        status="completed",
                        created_at=now.isoformat(),
                    ),
                ]
            )
            db.commit()

    def test_overview_returns_real_user_scoped_aggregates_and_seven_days(self):
        self.add_analytics_rows()

        response = self.client.get("/api/analytics/overview", headers=self.headers_a)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["total_focus_minutes"], 60.0)
        self.assertEqual(data["average_focus_score"], 80.0)
        self.assertEqual(data["current_daily_streak"], 2)
        self.assertEqual(data["tamper_incident_count"], 1)
        self.assertEqual(data["task_completion_rate"], 50.0)
        self.assertEqual(data["completed_tasks"], 1)
        self.assertEqual(data["total_tasks"], 2)
        self.assertEqual(len(data["last_7_days"]), 7)
        self.assertEqual(
            [row["date"] for row in data["last_7_days"]],
            sorted(row["date"] for row in data["last_7_days"]),
        )
        self.assertEqual(
            sum(row["focus_minutes"] for row in data["last_7_days"]),
            60.0,
        )

        sessions = self.client.get("/api/sessions", headers=self.headers_a)
        self.assertEqual(sessions.status_code, 200, sessions.text)
        self.assertEqual(sessions.json()["summary"]["total_sessions"], 3)
        self.assertEqual(len(sessions.json()["sessions"]), 3)
        overview_b = self.client.get("/analytics/overview", headers=self.headers_b).json()
        self.assertEqual(overview_b["total_focus_minutes"], 0.0)
        self.assertEqual(overview_b["tamper_incident_count"], 0)
        self.assertEqual(overview_b["total_tasks"], 1)
        self.assertEqual(overview_b["task_completion_rate"], 100.0)
        sessions_b = self.client.get("/api/sessions", headers=self.headers_b)
        self.assertEqual(sessions_b.json()["sessions"], [])

    def test_new_user_has_zero_aggregates_and_requires_authentication(self):
        response = self.client.get("/analytics/overview", headers=self.headers_b)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(data["total_focus_minutes"], 0.0)
        self.assertEqual(data["average_focus_score"], 0.0)
        self.assertEqual(data["current_daily_streak"], 0)
        self.assertEqual(data["tamper_incident_count"], 0)
        self.assertEqual(data["task_completion_rate"], 0.0)
        self.assertEqual(len(data["last_7_days"]), 7)
        self.assertTrue(all(row["focus_minutes"] == 0.0 for row in data["last_7_days"]))
        self.assertEqual(self.client.get("/api/analytics/overview").status_code, 401)
        self.assertEqual(self.client.get("/api/sessions").status_code, 401)

    def test_session_history_date_filters_are_applied_by_fastapi_route(self):
        self.add_analytics_rows()
        today = datetime.now(timezone.utc).date().isoformat()
        response = self.client.get(
            f"/api/sessions?from={today}&to={today}",
            headers=self.headers_a,
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["summary"]["total_sessions"], 1)
        invalid = self.client.get(
            "/api/sessions?from=not-a-date",
            headers=self.headers_a,
        )
        self.assertEqual(invalid.status_code, 400)


if __name__ == "__main__":
    unittest.main()
