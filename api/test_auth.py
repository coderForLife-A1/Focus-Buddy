import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import jwt
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import sessionmaker

import api.database as db_module
from api.auth import AuthenticatedUser, create_access_token, get_jwt_issuer, get_jwt_secret
from api.database import CalendarEvent, Summary, User
from api.main import app


class AuthEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "auth_test.db"
        self.test_engine = create_engine(
            f"sqlite:///{self.db_path}",
            connect_args={"check_same_thread": False},
        )
        self.test_session_factory = sessionmaker(bind=self.test_engine, expire_on_commit=False)

        self.patches = [
            patch.object(db_module, "engine", self.test_engine),
            patch.object(db_module, "SessionFactory", self.test_session_factory),
            patch.dict(os.environ, {"JWT_SECRET_KEY": "test-only-strong-jwt-secret-key-987654321"}),
        ]
        for p in self.patches:
            p.start()

        db_module._initialized_engines.clear()
        db_module.initialize_database(self.test_engine)
        self.client = TestClient(app)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.test_engine.dispose()
        self.temp_dir.cleanup()

    def test_protected_endpoints_reject_missing_token_with_401(self):
        endpoints = [
            ("GET", "/api/auth/me"),
            ("GET", "/auth/me"),
            ("GET", "/calibration"),
            ("POST", "/calibration"),
            ("GET", "/api/calibration"),
            ("POST", "/api/calibration"),
            ("GET", "/sessions"),
            ("POST", "/sessions"),
            ("DELETE", "/sessions"),
            ("GET", "/api/sessions"),
            ("GET", "/api/focus-sessions"),
            ("POST", "/api/focus-sessions"),
            ("DELETE", "/api/focus-sessions"),
            ("GET", "/api/todos"),
            ("POST", "/api/todos"),
            ("GET", "/api/tasks"),
            ("GET", "/api/calendar-events"),
            ("POST", "/api/calendar-events"),
            ("GET", "/api/summaries"),
            ("POST", "/api/summaries"),
            ("GET", "/api/velocity"),
            ("POST", "/api/cipher"),
            ("POST", "/api/ai-summarize"),
        ]
        for method, path in endpoints:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path)
                self.assertEqual(response.status_code, 401)

    def test_rejects_malformed_tampered_alg_none_and_expired_tokens(self):
        now = int(time.time())
        secret = get_jwt_secret()
        issuer = get_jwt_issuer()

        expired_token = jwt.encode(
            {
                "sub": "user-123",
                "type": "access",
                "iss": issuer,
                "iat": now - 7200,
                "exp": now - 60,
            },
            secret,
            algorithm="HS256",
        )
        bad_sig_token = jwt.encode(
            {
                "sub": "user-123",
                "type": "access",
                "iss": issuer,
                "iat": now,
                "exp": now + 3600,
            },
            "wrong-signing-secret-at-least-32-bytes-long",
            algorithm="HS256",
        )
        wrong_type_token = jwt.encode(
            {
                "sub": "user-123",
                "type": "msal_state",
                "iss": issuer,
                "iat": now,
                "exp": now + 3600,
            },
            secret,
            algorithm="HS256",
        )
        empty_sub_token = jwt.encode(
            {
                "sub": "",
                "type": "access",
                "iss": issuer,
                "iat": now,
                "exp": now + 3600,
            },
            secret,
            algorithm="HS256",
        )
        alg_none_token = "eyJhbGciOiJub25lIiwidHlwIjoiSldUIn0.eyJzdWIiOiJhZG1pbiIsImV4cCI6OTk5OTk5OTk5OX0."

        bad_tokens = [
            "not-a-jwt",
            "a.b",
            expired_token,
            bad_sig_token,
            wrong_type_token,
            empty_sub_token,
            alg_none_token,
        ]
        for token in bad_tokens:
            with self.subTest(token=token[:24]):
                for path in ("/sessions", "/api/focus-sessions"):
                    response = self.client.get(
                        path,
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    self.assertEqual(response.status_code, 401)

    def test_register_login_and_user_isolation(self):
        # Register User A
        reg_a = self.client.post(
            "/api/auth/register",
            json={"email": "alice@example.com", "password": "StrongPassword1!", "name": "Alice"},
        )
        self.assertEqual(reg_a.status_code, 201)
        data_a = reg_a.json()
        self.assertIn("access_token", data_a)
        user_a_id = data_a["user"]["id"]
        self.assertEqual(data_a["user"]["email"], "alice@example.com")

        # Duplicate registration fails with 409
        dup = self.client.post(
            "/api/auth/register",
            json={"email": "ALICE@example.com", "password": "StrongPassword1!"},
        )
        self.assertEqual(dup.status_code, 409)

        # Wrong password fails with 401
        bad_login = self.client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "WrongPassword"},
        )
        self.assertEqual(bad_login.status_code, 401)

        # Valid login via /auth/login alias
        login_a = self.client.post(
            "/auth/login",
            json={"email": "alice@example.com", "password": "StrongPassword1!"},
        )
        self.assertEqual(login_a.status_code, 200)
        token_a = login_a.json()["access_token"]

        # Register User B
        reg_b = self.client.post(
            "/auth/register",
            json={"email": "bob@example.com", "password": "StrongPassword2!"},
        )
        self.assertEqual(reg_b.status_code, 201)
        token_b = reg_b.json()["access_token"]
        user_b_id = reg_b.json()["user"]["id"]
        self.assertNotEqual(user_a_id, user_b_id)

        # Verify /api/auth/me resolves exact user_id
        me_a = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token_a}"})
        self.assertEqual(me_a.status_code, 200)
        self.assertEqual(me_a.json()["user"]["id"], user_a_id)

        # User A creates a focus session and a todo
        session_res = self.client.post(
            "/api/focus-sessions",
            headers={"Authorization": f"Bearer {token_a}"},
            json={
                "clientSessionId": "sess-1",
                "startedAt": "2026-12-02T10:00:00+00:00",
                "endedAt": "2026-12-02T10:25:00+00:00",
                "sessionMs": 1500000,
                "focusMs": 1450000,
                "focusRate": 96.7,
                "distractionCount": 1,
            },
        )
        self.assertEqual(session_res.status_code, 200)

        todo_res = self.client.post(
            "/api/todos",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"title": "Alice private task"},
        )
        self.assertEqual(todo_res.status_code, 201)
        todo_id = todo_res.json()["todo"]["id"]

        # Verify User A sees their session and todo, and DB user_id matches sub
        list_a = self.client.get("/sessions", headers={"Authorization": f"Bearer {token_a}"})
        self.assertEqual(list_a.status_code, 200)
        self.assertEqual(len(list_a.json()["sessions"]), 1)
        self.assertEqual(list_a.json()["sessions"][0]["user_id"], user_a_id)

        # Verify bcrypt hash & created_at in SQLite users table
        with self.test_session_factory() as db:
            db_user = db.scalar(select(User).where(User.id == user_a_id))
            self.assertIsNotNone(db_user)
            self.assertTrue(str(db_user.password_hash).startswith("$2"))
            self.assertIsNotNone(db_user.created_at)

        # User A creates calendar event & summary, persisted under user_a_id
        cal_res = self.client.post(
            "/api/calendar-events",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"title": "Sprint review", "startAt": "2026-12-14T10:00:00Z"},
        )
        self.assertEqual(cal_res.status_code, 201)
        self.assertEqual(cal_res.json()["event"]["userId"], user_a_id)

        sum_res = self.client.post(
            "/api/ai-summarize",
            headers={"Authorization": f"Bearer {token_a}"},
            json={"text": "First sentence here. Second sentence follows. Third sentence concludes."},
        )
        self.assertEqual(sum_res.status_code, 200)

        with self.test_session_factory() as db:
            cal_row = db.scalar(select(CalendarEvent).where(CalendarEvent.user_id == user_a_id))
            sum_row = db.scalar(select(Summary).where(Summary.user_id == user_a_id))
            self.assertIsNotNone(cal_row)
            self.assertIsNotNone(sum_row)

        # Verify User B does NOT see User A's session or todo and cannot patch User A's todo
        list_b = self.client.get("/api/focus-sessions", headers={"Authorization": f"Bearer {token_b}"})
        self.assertEqual(list_b.status_code, 200)
        self.assertEqual(len(list_b.json()["sessions"]), 0)

        todos_b = self.client.get("/api/todos", headers={"Authorization": f"Bearer {token_b}"})
        self.assertEqual(todos_b.status_code, 200)
        self.assertEqual(len(todos_b.json()["todos"]), 0)

        patch_b = self.client.patch(
            f"/api/todos/{todo_id}",
            headers={"Authorization": f"Bearer {token_b}"},
            json={"isDone": True},
        )
        self.assertEqual(patch_b.status_code, 404)

    def test_token_issued_helper_extracts_sub_as_user_id(self):
        token, _ = create_access_token(
            AuthenticatedUser(user_id="sub-check-user", email="sub@example.com", name="Sub")
        )
        res = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["user"]["id"], "sub-check-user")

    def test_msal_flow_when_configured(self):
        mock_msal_app = MagicMock()
        mock_msal_app.get_authorization_request_url.return_value = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize?state=abc"
        mock_msal_app.acquire_token_by_authorization_code.return_value = {
            "id_token_claims": {
                "oid": "ms-oid-42",
                "preferred_username": "entra@example.com",
                "name": "Entra User",
            }
        }

        with patch.dict(
            os.environ,
            {
                "MSAL_CLIENT_ID": "real-client-id-123",
                "MSAL_CLIENT_SECRET": "real-client-secret-456",
                "MSAL_TENANT_ID": "common",
            },
        ), patch("msal.ConfidentialClientApplication", return_value=mock_msal_app):
            cfg = self.client.get("/api/auth/config")
            self.assertEqual(cfg.status_code, 200)
            self.assertTrue(cfg.json()["msalEnabled"])

            login_url_res = self.client.get("/api/auth/msal/login")
            self.assertEqual(login_url_res.status_code, 200)
            self.assertIn("login.microsoftonline.com", login_url_res.json()["authUrl"])

            exchange_res = self.client.post(
                "/api/auth/msal/exchange",
                json={"code": "auth-code-xyz"},
            )
            self.assertEqual(exchange_res.status_code, 200)
            body = exchange_res.json()
            self.assertEqual(body["user"]["id"], "msal:ms-oid-42")
            self.assertEqual(body["user"]["provider"], "microsoft")

            me_res = self.client.get(
                "/api/auth/me",
                headers={"Authorization": f"Bearer {body['access_token']}"},
            )
            self.assertEqual(me_res.status_code, 200)
            self.assertEqual(me_res.json()["user"]["id"], "msal:ms-oid-42")

    def test_legacy_users_table_migration_adds_auth_columns(self):
        legacy_db = Path(self.temp_dir.name) / "old_users.db"
        legacy_engine = create_engine(f"sqlite:///{legacy_db}")
        with legacy_engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE users (id TEXT PRIMARY KEY)")
            conn.exec_driver_sql("INSERT INTO users (id) VALUES ('old-user')")

        db_module.initialize_database(legacy_engine)
        cols = {c["name"] for c in inspect(legacy_engine).get_columns("users")}
        for expected in ("email", "name", "password_hash", "auth_provider", "created_at", "updated_at"):
            self.assertIn(expected, cols)
        legacy_engine.dispose()


if __name__ == "__main__":
    unittest.main()
