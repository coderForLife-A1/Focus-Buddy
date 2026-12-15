import hashlib
import hmac
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import api.database as db_module
import api.main as main_module
from api.database import FocusRun, FocusSession, FocusTelemetry
from api.main import app, telemetry_signing_bytes


class FakeFocusMonitor:
    def load_calibration(self, _user_id):
        return object()

    def close(self):
        pass


class SessionEndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.engine = create_engine(
            f"sqlite:///{Path(self.temp_dir.name) / 'session-e2e.db'}",
            connect_args={"check_same_thread": False},
        )
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.patches = [
            patch.object(db_module, "engine", self.engine),
            patch.object(db_module, "SessionFactory", self.session_factory),
            patch.dict(os.environ, {"JWT_SECRET_KEY": "test-e2e-session-secret-987654321"}),
            patch.object(main_module, "FocusMonitor", FakeFocusMonitor),
        ]
        for patcher in self.patches:
            patcher.start()
        db_module._initialized_engines.clear()
        main_module.ACTIVE_SESSIONS.clear()
        db_module.initialize_database(self.engine)
        self.client = TestClient(app)
        registered = self.client.post(
            "/api/auth/register",
            json={"email": "e2e@example.com", "password": "SessionPassword1!"},
        )
        self.assertEqual(registered.status_code, 201, registered.text)
        logged_in = self.client.post(
            "/api/auth/login",
            json={"email": "e2e@example.com", "password": "SessionPassword1!"},
        )
        self.assertEqual(logged_in.status_code, 200, logged_in.text)
        self.headers = {"Authorization": f"Bearer {logged_in.json()['access_token']}"}

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        main_module.ACTIVE_SESSIONS.clear()
        db_module._initialized_engines.clear()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def start_session(self):
        response = self.client.post("/sessions/start", headers=self.headers, json={})
        self.assertEqual(response.status_code, 201, response.text)
        session = response.json()
        main_module.ACTIVE_SESSIONS[session["session_id"]]["started_monotonic"] -= 6
        return session

    def signed_telemetry(self, session, seq=1, **overrides):
        payload = {
            "session_id": session["session_id"],
            "seq": seq,
            "timestamp": int(time.time() * 1000) + seq,
            "focused_seconds": 4,
            "distracted_seconds": 1,
            "drowsy_seconds": 0,
            "absent_seconds": 0,
            "avg_ear": 0.31234,
            "tamper_flags": [],
        }
        payload.update(overrides)
        model = main_module.TelemetryPayload(**payload, signature="")
        payload["signature"] = hmac.new(
            session["hmac_secret"].encode(),
            telemetry_signing_bytes(model),
            hashlib.sha256,
        ).hexdigest()
        return payload

    def test_signed_batches_persist_and_clean_completion_appears_in_history(self):
        session = self.start_session()
        status = self.client.get(
            f"/sessions/{session['session_id']}",
            headers=self.headers,
        )
        self.assertEqual(status.status_code, 200, status.text)
        self.assertNotIn("hmac_secret", status.json())
        with self.session_factory() as db:
            saved_run = db.get(FocusRun, session["session_id"])
            self.assertEqual(saved_run.hmac_secret, session["hmac_secret"])

        for seq, focused in ((1, 4), (2, 3)):
            response = self.client.post(
                f"/sessions/{session['session_id']}/telemetry",
                headers=self.headers,
                json=self.signed_telemetry(
                    session,
                    seq,
                    focused_seconds=focused,
                    distracted_seconds=5 - focused,
                ),
            )
            self.assertEqual(response.status_code, 200, response.text)

        with self.session_factory() as db:
            saved_run = db.get(FocusRun, session["session_id"])
            packets = db.scalars(
                select(FocusTelemetry)
                .where(FocusTelemetry.run_id == session["session_id"])
                .order_by(FocusTelemetry.sequence)
            ).all()
            self.assertEqual(saved_run.focused_seconds, 7)
            self.assertEqual(saved_run.distracted_seconds, 3)
            self.assertEqual(saved_run.focus_score, 70.0)
            self.assertEqual([packet.sequence for packet in packets], [1, 2])
            self.assertTrue(all(packet.timestamp > 0 for packet in packets))

        completed = self.client.post(
            f"/sessions/{session['session_id']}/complete",
            headers=self.headers,
        )
        self.assertEqual(completed.status_code, 200, completed.text)
        self.assertEqual(completed.json()["state"], "COMPLETED")

        history = self.client.get("/sessions", headers=self.headers)
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(history.json()["summary"]["total_sessions"], 1)
        self.assertAlmostEqual(history.json()["sessions"][0]["focus_rate"], 70.0)
        self.assertEqual(history.json()["sessions"][0]["final_state"], "COMPLETED")
        with self.session_factory() as db:
            saved_session = db.scalar(
                select(FocusSession).where(
                    FocusSession.client_session_id == session["session_id"]
                )
            )
            self.assertAlmostEqual(saved_session.focus_rate, 70.0)

    def test_forged_signature_and_replay_tamper_without_recording_more_credit(self):
        forged_session = self.start_session()
        forged = self.signed_telemetry(forged_session)
        forged["focused_seconds"] = 5
        response = self.client.post(
            f"/sessions/{forged_session['session_id']}/telemetry",
            headers=self.headers,
            json=forged,
        )
        self.assertEqual(response.status_code, 403)
        with self.session_factory() as db:
            forged_run = db.get(FocusRun, forged_session["session_id"])
            self.assertEqual(forged_run.state, "TAMPERED")
            self.assertEqual(forged_run.focused_seconds, 0)

        replay_session = self.start_session()
        valid = self.signed_telemetry(replay_session)
        accepted = self.client.post(
            f"/sessions/{replay_session['session_id']}/telemetry",
            headers=self.headers,
            json=valid,
        )
        self.assertEqual(accepted.status_code, 200, accepted.text)
        replay = self.client.post(
            f"/sessions/{replay_session['session_id']}/telemetry",
            headers=self.headers,
            json=valid,
        )
        self.assertEqual(replay.status_code, 403)
        with self.session_factory() as db:
            replay_run = db.get(FocusRun, replay_session["session_id"])
            packets = db.scalars(
                select(FocusTelemetry).where(
                    FocusTelemetry.run_id == replay_session["session_id"]
                )
            ).all()
            self.assertEqual(replay_run.state, "TAMPERED")
            self.assertEqual(replay_run.focused_seconds, 4)
            self.assertEqual(len(packets), 1)


if __name__ == "__main__":
    unittest.main()
