import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import api.database as db_module
import api.main as main_module
from api.database import FocusRun, FocusSession, FocusSessionEvent, FocusTelemetry
from api.focus_monitor import FocusState, FrameResult
from api.main import app, telemetry_signing_bytes


class FakeFocusMonitor:
    def process_frame(self, _frame, *, timestamp=None):
        return FrameResult(FocusState.FOCUSED, ear_left=0.31, ear_right=0.33)

    def close(self):
        pass


class FocusSessionApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_engine = create_engine(
            f"sqlite:///{Path(self.temp_dir.name) / 'sessions.db'}",
            connect_args={"check_same_thread": False},
        )
        self.session_factory = sessionmaker(bind=self.test_engine, expire_on_commit=False)
        self.patches = [
            patch.object(db_module, "engine", self.test_engine),
            patch.object(db_module, "SessionFactory", self.session_factory),
            patch.dict(os.environ, {"JWT_SECRET_KEY": "test-only-session-secret-987654321"}),
            patch.object(main_module, "FocusMonitor", FakeFocusMonitor),
        ]
        for patcher in self.patches:
            patcher.start()
        db_module._initialized_engines.clear()
        main_module.ACTIVE_SESSIONS.clear()
        db_module.initialize_database(self.test_engine)
        self.client = TestClient(app)
        registration = self.client.post(
            "/api/auth/register",
            json={"email": "focus@example.com", "password": "SessionPassword1!"},
        )
        self.assertEqual(registration.status_code, 201)
        self.token = registration.json()["access_token"]
        self.user_id = registration.json()["user"]["id"]
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        main_module.ACTIVE_SESSIONS.clear()
        db_module._initialized_engines.clear()
        self.test_engine.dispose()
        self.temp_dir.cleanup()

    def start_run(self):
        response = self.client.post("/api/sessions/start", headers=self.headers, json={})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def signed_telemetry(self, run, sequence=1):
        payload = {
            "sequence": sequence,
            "focus_score": 80.25,
            "ear_average": 0.31234,
            "distraction_count": 2,
            "state": "FOCUSED",
        }
        import hashlib
        import hmac

        payload["signature"] = hmac.new(
            run["secret"].encode(),
            telemetry_signing_bytes(main_module.TelemetryPayload(**payload, signature="")),
            hashlib.sha256,
        ).hexdigest()
        return payload

    def test_signed_telemetry_is_live_and_final_metrics_are_user_scoped(self):
        run = self.start_run()
        main_module.ACTIVE_SESSIONS[run["session_id"]]["started_monotonic"] -= 6
        telemetry = self.signed_telemetry(run)
        response = self.client.post(
            f"/api/sessions/{run['session_id']}/telemetry",
            headers=self.headers,
            json=telemetry,
        )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["state"], "ACTIVE")
        self.assertEqual(response.json()["focus_score"], 80.25)
        self.assertEqual(response.json()["ear_average"], 0.31234)
        self.assertEqual(response.json()["distraction_count"], 2)

        completed = self.client.post(
            f"/api/sessions/{run['session_id']}/complete",
            headers=self.headers,
        )
        self.assertEqual(completed.status_code, 200, completed.text)
        with self.session_factory() as db:
            saved_session = db.scalar(
                select(FocusSession).where(FocusSession.client_session_id == run["session_id"])
            )
            saved_run = db.get(FocusRun, run["session_id"])
            stored_batch = db.scalar(
                select(FocusTelemetry).where(FocusTelemetry.run_id == run["session_id"])
            )
            self.assertEqual(saved_session.user_id, self.user_id)
            self.assertEqual(saved_session.focus_rate, 80.25)
            self.assertEqual(saved_session.distraction_count, 2)
            self.assertEqual(saved_run.state, "COMPLETED")
            self.assertEqual(stored_batch.user_id, self.user_id)
            self.assertEqual(stored_batch.ear_average, 0.31234)

    def test_bad_hmac_and_replayed_sequence_are_rejected_and_record_tampering(self):
        bad_signature_run = self.start_run()
        bad_payload = self.signed_telemetry(bad_signature_run)
        bad_payload["signature"] = "0" * 64
        bad_response = self.client.post(
            f"/api/sessions/{bad_signature_run['session_id']}/telemetry",
            headers=self.headers,
            json=bad_payload,
        )
        self.assertEqual(bad_response.status_code, 401)

        sequence_run = self.start_run()
        good_payload = self.signed_telemetry(sequence_run)
        accepted = self.client.post(
            f"/api/sessions/{sequence_run['session_id']}/telemetry",
            headers=self.headers,
            json=good_payload,
        )
        self.assertEqual(accepted.status_code, 200)
        replay = self.client.post(
            f"/api/sessions/{sequence_run['session_id']}/telemetry",
            headers=self.headers,
            json=good_payload,
        )
        self.assertEqual(replay.status_code, 409)

        with self.session_factory() as db:
            events = db.scalars(
                select(FocusSessionEvent).where(
                    FocusSessionEvent.user_id == self.user_id,
                    FocusSessionEvent.event_type == "TAMPERED",
                )
            ).all()
            self.assertEqual(len(events), 2)
            self.assertEqual(
                {event.details for event in events},
                {"invalid_telemetry_signature", "invalid_telemetry_sequence"},
            )

    def test_session_routes_require_authentication(self):
        self.assertEqual(self.client.post("/api/sessions/start", json={}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
