import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker

import api.database as db_module
import api.main as main_module
from api.database import CalendarEvent, FocusRun, Task
from api.main import app


class FakeFocusMonitor:
    def load_calibration(self, _user_id):
        return object()

    def close(self):
        pass


class TaskCalendarApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            f"sqlite:///{Path(self.temp_dir.name) / 'tasks-calendar.db'}",
            connect_args={"check_same_thread": False},
        )
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.patches = [
            patch.object(db_module, "engine", self.engine),
            patch.object(db_module, "SessionFactory", self.session_factory),
            patch.dict(os.environ, {"JWT_SECRET_KEY": "test-only-tasks-calendar-secret-987654321"}),
            patch.object(main_module, "FocusMonitor", FakeFocusMonitor),
        ]
        for patcher in self.patches:
            patcher.start()
        db_module._initialized_engines.clear()
        main_module.ACTIVE_SESSIONS.clear()
        db_module.initialize_database(self.engine)
        self.client = TestClient(app)
        self.token_a = self.register("tasks-a@example.com")["access_token"]
        self.token_b = self.register("tasks-b@example.com")["access_token"]
        self.headers_a = {"Authorization": f"Bearer {self.token_a}"}
        self.headers_b = {"Authorization": f"Bearer {self.token_b}"}

    def tearDown(self):
        main_module.ACTIVE_SESSIONS.clear()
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

    def test_tasks_full_crud_and_user_isolation(self):
        created = self.client.post(
            "/api/tasks",
            headers=self.headers_a,
            json={
                "title": "Write tests",
                "status": "pending",
                "priority": "high",
                "due_date": "2026-12-22",
                "estimated_minutes": 45,
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        task = created.json()["task"]
        task_id = task["id"]
        self.assertEqual(task["status"], "pending")
        self.assertEqual(task["priority"], "high")

        listed_a = self.client.get("/tasks", headers=self.headers_a)
        self.assertEqual(listed_a.status_code, 200)
        self.assertEqual([row["id"] for row in listed_a.json()["tasks"]], [task_id])
        self.assertEqual(
            self.client.get("/tasks", headers=self.headers_b).json()["tasks"],
            [],
        )

        updated = self.client.patch(
            f"/api/tasks/{task_id}",
            headers=self.headers_a,
            json={"status": "completed", "estimated_minutes": 60},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["task"]["status"], "completed")
        self.assertEqual(updated.json()["task"]["estimated_minutes"], 60)

        self.assertEqual(
            self.client.patch(
                f"/api/tasks/{task_id}",
                headers=self.headers_b,
                json={"title": "Not yours"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(f"/api/tasks/{task_id}", headers=self.headers_b).status_code,
            404,
        )
        self.assertEqual(
            len(self.client.get("/api/tasks", headers=self.headers_a).json()["tasks"]),
            1,
        )

        deleted = self.client.delete(f"/tasks/{task_id}", headers=self.headers_a)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self.client.get("/tasks", headers=self.headers_a).json()["tasks"], [])

    def test_calendar_event_full_crud_and_user_isolation(self):
        task_response = self.client.post(
            "/api/tasks",
            headers=self.headers_a,
            json={"title": "Task for focus block"},
        )
        task_id = task_response.json()["task"]["id"]
        created = self.client.post(
            "/api/calendar/events",
            headers=self.headers_a,
            json={
                "title": "Focus block",
                "start_time": "2026-12-22T09:00:00+00:00",
                "end_time": "2026-12-22T09:45:00+00:00",
                "linked_task_id": task_id,
                "status": "scheduled",
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        event = created.json()["event"]
        event_id = event["id"]
        self.assertEqual(event["linked_task_id"], task_id)
        cross_user_link = self.client.post(
            "/api/calendar/events",
            headers=self.headers_b,
            json={
                "title": "Invalid linked block",
                "start_time": "2026-12-22T11:00:00",
                "end_time": "2026-12-22T11:30:00",
                "linked_task_id": task_id,
            },
        )
        self.assertEqual(cross_user_link.status_code, 404)

        listed_a = self.client.get("/calendar/events", headers=self.headers_a)
        self.assertEqual(listed_a.status_code, 200)
        self.assertEqual([row["id"] for row in listed_a.json()["events"]], [event_id])
        self.assertEqual(
            self.client.get("/calendar/events", headers=self.headers_b).json()["events"],
            [],
        )

        updated = self.client.patch(
            f"/calendar/events/{event_id}",
            headers=self.headers_a,
            json={"title": "Deep focus block", "status": "completed"},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["event"]["title"], "Deep focus block")
        self.assertEqual(updated.json()["event"]["status"], "completed")

        self.assertEqual(
            self.client.patch(
                f"/calendar/events/{event_id}",
                headers=self.headers_b,
                json={"title": "Not yours"},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.delete(f"/calendar/events/{event_id}", headers=self.headers_b).status_code,
            404,
        )
        self.assertEqual(
            len(
                self.client.get("/calendar/events", headers=self.headers_a).json()["events"]
            ),
            1,
        )

        deleted = self.client.delete(
            f"/api/calendar/events/{event_id}",
            headers=self.headers_a,
        )
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(
            self.client.get("/api/calendar/events", headers=self.headers_a).json()["events"],
            [],
        )

    def test_tasks_and_calendar_schema_and_focus_link(self):
        columns = {
            table: {column["name"] for column in inspect(self.engine).get_columns(table)}
            for table in ("tasks", "calendar_events", "focus_runs")
        }
        self.assertTrue(
            {
                "id",
                "user_id",
                "title",
                "status",
                "priority",
                "due_date",
                "estimated_minutes",
                "created_at",
            }.issubset(columns["tasks"])
        )
        self.assertTrue(
            {
                "id",
                "user_id",
                "title",
                "start_time",
                "end_time",
                "linked_task_id",
                "status",
                "created_at",
            }.issubset(columns["calendar_events"])
        )

        task_response = self.client.post(
            "/api/tasks",
            headers=self.headers_a,
            json={"title": "Linked focus work"},
        )
        task_id = task_response.json()["task"]["id"]
        run_response = self.client.post(
            "/api/sessions/start",
            headers=self.headers_a,
            json={"task_id": task_id},
        )
        self.assertEqual(run_response.status_code, 201, run_response.text)
        self.assertEqual(run_response.json()["task_id"], task_id)
        with self.session_factory() as db:
            run = db.scalar(select(FocusRun).where(FocusRun.id == run_response.json()["session_id"]))
            self.assertEqual(run.task_id, task_id)

    def test_focus_start_rejects_another_users_task(self):
        task_response = self.client.post(
            "/api/tasks",
            headers=self.headers_a,
            json={"title": "Private focus work"},
        )
        response = self.client.post(
            "/api/sessions/start",
            headers=self.headers_b,
            json={"task_id": task_response.json()["task"]["id"]},
        )
        self.assertEqual(response.status_code, 404)

    def test_task_and_calendar_routes_require_authentication(self):
        for method, path in (
            ("GET", "/tasks"),
            ("POST", "/tasks"),
            ("GET", "/calendar/events"),
            ("POST", "/calendar/events"),
        ):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.client.request(method, path).status_code, 401)

    def test_existing_todos_and_calendar_events_migrate_forward(self):
        legacy_engine = create_engine(
            f"sqlite:///{Path(self.temp_dir.name) / 'legacy.db'}",
            connect_args={"check_same_thread": False},
        )
        try:
            with legacy_engine.begin() as connection:
                connection.exec_driver_sql("CREATE TABLE users (id TEXT PRIMARY KEY)")
                connection.exec_driver_sql(
                    """CREATE TABLE todos (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        title TEXT NOT NULL,
                        is_done BOOLEAN NOT NULL DEFAULT 0,
                        due_date TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )"""
                )
                connection.exec_driver_sql(
                    """CREATE TABLE calendar_events (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        title TEXT NOT NULL,
                        start_at TEXT NOT NULL,
                        end_at TEXT,
                        created_at TEXT NOT NULL
                    )"""
                )
                connection.exec_driver_sql("INSERT INTO users (id) VALUES ('legacy-user')")
                connection.exec_driver_sql(
                    """INSERT INTO todos
                        (id, user_id, title, is_done, due_date, created_at, updated_at)
                    VALUES (8, 'legacy-user', 'Migrated task', 1, '2026-12-22', 'created', 'updated')"""
                )
                connection.exec_driver_sql(
                    """INSERT INTO calendar_events
                        (id, user_id, title, start_at, end_at, created_at)
                    VALUES (11, 'legacy-user', 'Migrated event',
                        '2026-12-22T09:00:00', '2026-12-22T10:00:00', 'created')"""
                )

            db_module.initialize_database(legacy_engine)
            with sessionmaker(bind=legacy_engine)() as db:
                migrated_task = db.get(Task, 8)
                migrated_event = db.get(CalendarEvent, 11)
                self.assertEqual(migrated_task.status, "completed")
                self.assertEqual(migrated_task.due_date, "2026-12-22")
                self.assertEqual(migrated_event.start_time, "2026-12-22T09:00:00")
                self.assertEqual(migrated_event.end_time, "2026-12-22T10:00:00")
        finally:
            db_module._initialized_engines.discard(id(legacy_engine))
            legacy_engine.dispose()


if __name__ == "__main__":
    unittest.main()
