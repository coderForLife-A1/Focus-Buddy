import base64
import hashlib
import hmac
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

import api.database as db_module
import api.main as main_module
from api.database import (
    FocusRun,
    FocusSession,
    FocusSessionEvent,
    FocusTelemetry,
    SessionSummary,
)
from api.focus_monitor import FocusState, FrameResult
from api.main import app, telemetry_signing_bytes
from api.summarizer import SummarizerService


class FakeFocusMonitor:
    def load_calibration(self, _user_id):
        return object()

    def start_calibration(self, _user_id, *, timestamp=None):
        pass

    def process_frame(self, _frame, *, timestamp=None):
        return FrameResult(FocusState.FOCUSED, ear_left=0.31, ear_right=0.33)

    def close(self):
        pass


class UncalibratedFakeFocusMonitor(FakeFocusMonitor):
    def load_calibration(self, _user_id):
        return None

    def start_calibration(self, _user_id, *, timestamp=None):
        self.calibration_started_at = timestamp

    def process_frame(self, _frame, *, timestamp=None):
        calibration = (
            object()
            if timestamp - self.calibration_started_at >= main_module.CALIBRATION_SECONDS
            else None
        )
        return FrameResult(
            FocusState.FOCUSED,
            ear_left=0.31,
            ear_right=0.33,
            calibration=calibration,
        )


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
            patch.object(SummarizerService, "_ollama_narrative", return_value=None),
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

    def signed_telemetry(self, run, sequence=1, **metrics):
        payload = {
            "session_id": run["session_id"],
            "seq": sequence,
            "timestamp": int(time.time() * 1000) + sequence,
            "focused_seconds": 4,
            "distracted_seconds": 1,
            "drowsy_seconds": 0,
            "absent_seconds": 0,
            "avg_ear": 0.31234,
            "tamper_flags": [],
        }
        payload.update(metrics)

        payload["signature"] = hmac.new(
            run["hmac_secret"].encode(),
            telemetry_signing_bytes(
                main_module.TelemetryPayload(**payload, signature="")
            ),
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
        self.assertEqual(response.json()["focus_score"], 80.0)
        self.assertEqual(response.json()["ear_average"], 0.31234)
        self.assertEqual(response.json()["distraction_count"], 0)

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
            self.assertEqual(saved_session.focus_rate, 80.0)
            self.assertEqual(saved_session.distraction_count, 0)
            self.assertEqual(saved_session.final_state, "COMPLETED")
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
        self.assertEqual(bad_response.status_code, 403)

        sequence_run = self.start_run()
        main_module.ACTIVE_SESSIONS[sequence_run["session_id"]]["started_monotonic"] -= 6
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
        self.assertEqual(replay.status_code, 403)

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

    def test_fifteen_second_session_persists_exact_signed_metrics_and_tampering(self):
        run = self.start_run()
        runtime = main_module.ACTIVE_SESSIONS[run["session_id"]]
        runtime["started_monotonic"] -= 15
        with self.session_factory() as db:
            saved_run = db.get(FocusRun, run["session_id"])
            saved_run.started_at = (
                datetime.fromisoformat(saved_run.started_at) - timedelta(seconds=15)
            ).isoformat()

        measured_batches = [
            (3, 2, 0.25, "DISTRACTED"),
            (4, 1, 0.31234, "FOCUSED"),
            (5, 0, 0.34, "FOCUSED"),
        ]
        runtime = main_module.ACTIVE_SESSIONS[run["session_id"]]
        for sequence, (focused, distracted, ear, state) in enumerate(measured_batches, start=1):
            runtime["last_focus_state"] = state
            payload = self.signed_telemetry(
                run,
                sequence,
                focused_seconds=focused,
                distracted_seconds=distracted,
                avg_ear=ear,
            )
            response = self.client.post(
                f"/api/sessions/{run['session_id']}/telemetry",
                headers=self.headers,
                json=payload,
            )
            self.assertEqual(response.status_code, 200, response.text)

        replay = self.client.post(
            f"/api/sessions/{run['session_id']}/telemetry",
            headers=self.headers,
            json=self.signed_telemetry(
                run,
                3,
                focused_seconds=5,
                distracted_seconds=0,
                avg_ear=0.34,
            ),
        )
        self.assertEqual(replay.status_code, 403)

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
            rows = db.scalars(
                select(FocusTelemetry)
                .where(FocusTelemetry.run_id == run["session_id"])
                .order_by(FocusTelemetry.sequence)
            ).all()
            tampering = db.scalars(
                select(FocusSessionEvent).where(
                    FocusSessionEvent.user_id == self.user_id,
                    FocusSessionEvent.run_id == run["session_id"],
                    FocusSessionEvent.event_type == "TAMPERED",
                )
            ).all()

        self.assertEqual(saved_session.user_id, self.user_id)
        self.assertAlmostEqual(saved_session.focus_rate, 80.0)
        self.assertEqual(saved_session.distraction_count, 0)
        self.assertAlmostEqual(saved_run.focus_score, saved_session.focus_rate)
        self.assertAlmostEqual(
            saved_run.ear_average,
            sum((focused + distracted) * ear for focused, distracted, ear, _ in measured_batches)
            / 15,
        )
        self.assertEqual(
            [
                (row.sequence, row.focus_score, row.ear_average, row.distraction_count, row.state, row.user_id)
                for row in rows
            ],
            [
                (sequence, score, ear, 0, state, self.user_id)
                for sequence, (score, ear, state) in enumerate(
                    (
                        (60.0, 0.25, "DISTRACTED"),
                        (70.0, 0.31234, "FOCUSED"),
                        (80.0, 0.34, "FOCUSED"),
                    ),
                    start=1,
                )
            ],
        )
        self.assertEqual([event.details for event in tampering], ["invalid_telemetry_sequence"])

    def test_repeated_camera_frames_and_missing_heartbeat_mark_session_tampered(self):
        frozen_run = self.start_run()
        frozen_runtime = main_module.ACTIVE_SESSIONS[frozen_run["session_id"]]
        frozen_runtime["started_monotonic"] -= 6
        frame = np.arange(120 * 160 * 3, dtype=np.uint8).reshape((120, 160, 3))
        success, encoded = cv2.imencode(".jpg", frame)
        self.assertTrue(success)
        image_payload = {"image": base64.b64encode(encoded).decode("ascii")}
        for _ in range(main_module.FROZEN_FRAME_LIMIT + 1):
            response = self.client.post(
                f"/api/sessions/{frozen_run['session_id']}/frame",
                headers=self.headers,
                json=image_payload,
            )
            self.assertEqual(response.status_code, 200, response.text)
        frozen_frame_count = response.json()["frame_count"]
        blocked_frame = self.client.post(
            f"/api/sessions/{frozen_run['session_id']}/frame",
            headers=self.headers,
            json=image_payload,
        )
        self.assertEqual(blocked_frame.status_code, 200, blocked_frame.text)
        self.assertEqual(blocked_frame.json()["state"], "TAMPERED")
        self.assertEqual(blocked_frame.json()["frame_count"], frozen_frame_count)

        heartbeat_run = self.start_run()
        main_module.ACTIVE_SESSIONS[heartbeat_run["session_id"]]["started_monotonic"] -= 6
        accepted = self.client.post(
            f"/api/sessions/{heartbeat_run['session_id']}/telemetry",
            headers=self.headers,
            json=self.signed_telemetry(heartbeat_run),
        )
        self.assertEqual(accepted.status_code, 200)
        main_module.ACTIVE_SESSIONS[heartbeat_run["session_id"]]["last_telemetry_monotonic"] -= (
            main_module.HEARTBEAT_TIMEOUT_SECONDS + 1
        )
        status = self.client.get(
            f"/api/sessions/{heartbeat_run['session_id']}",
            headers=self.headers,
        )
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["state"], "TAMPERED")
        self.assertEqual(status.json()["tamper_reason"], "heartbeat_timeout")

        with self.session_factory() as db:
            events = db.scalars(
                select(FocusSessionEvent).where(
                    FocusSessionEvent.user_id == self.user_id,
                    FocusSessionEvent.event_type == "TAMPERED",
                )
            ).all()
        details = {event.details for event in events}
        self.assertIn("frozen_or_covered_camera", details)
        self.assertIn("heartbeat_timeout", details)

    def test_new_user_calibrates_from_first_camera_frame_before_activation(self):
        with patch.object(main_module, "FocusMonitor", UncalibratedFakeFocusMonitor):
            run = self.start_run()
            runtime = main_module.ACTIVE_SESSIONS[run["session_id"]]
            frame = np.arange(120 * 160 * 3, dtype=np.uint8).reshape((120, 160, 3))
            success, encoded = cv2.imencode(".jpg", frame)
            self.assertTrue(success)
            image_payload = {"image": base64.b64encode(encoded).decode("ascii")}

            first_frame = self.client.post(
                f"/api/sessions/{run['session_id']}/frame",
                headers=self.headers,
                json=image_payload,
            )
            self.assertEqual(first_frame.status_code, 200, first_frame.text)
            self.assertEqual(first_frame.json()["state"], "CALIBRATING")
            self.assertTrue(runtime["calibration_started"])

            runtime["monitor"].calibration_started_at -= main_module.CALIBRATION_SECONDS
            runtime["started_monotonic"] -= main_module.CALIBRATION_SECONDS
            second_frame = self.client.post(
                f"/api/sessions/{run['session_id']}/frame",
                headers=self.headers,
                json=image_payload,
            )

        self.assertEqual(second_frame.status_code, 200, second_frame.text)
        self.assertEqual(second_frame.json()["state"], "ACTIVE")

    def test_session_routes_require_authentication(self):
        self.assertEqual(self.client.post("/api/sessions/start", json={}).status_code, 401)
        self.assertEqual(
            self.client.get("/api/sessions/session-id/summary").status_code,
            401,
        )

    def test_completion_persists_summary_and_retrieval_is_user_scoped(self):
        run = self.start_run()
        with self.session_factory() as db:
            saved_run = db.get(FocusRun, run["session_id"])
            saved_run.state = "TAMPERED"
            saved_run.tamper_reason = "frozen_or_covered_camera"
            saved_run.focus_score = 65.0
            saved_run.focused_seconds = 65
            saved_run.distracted_seconds = 20
            saved_run.drowsy_seconds = 10
            saved_run.absent_seconds = 5
            db.commit()

        completed = self.client.post(
            f"/api/sessions/{run['session_id']}/complete",
            headers=self.headers,
        )
        self.assertEqual(completed.status_code, 200, completed.text)
        summary = completed.json()["summary"]
        self.assertEqual(summary["focus_grade"], "D")
        self.assertEqual(summary["focus_score"], 65.0)
        self.assertEqual(summary["engine_used"], "rule_based_local")
        self.assertIn("Distraction: 20.0s", summary["summary_text"])
        self.assertIn("Drowsiness: 10.0s", summary["summary_text"])
        self.assertIn("Absence: 5.0s", summary["summary_text"])
        self.assertIn("frozen or covered camera", summary["summary_text"])
        self.assertGreaterEqual(len(summary["action_items"]), 2)
        self.assertLessEqual(len(summary["action_items"]), 3)

        retrieved = self.client.get(
            f"/sessions/{run['session_id']}/summary",
            headers=self.headers,
        )
        self.assertEqual(retrieved.status_code, 200, retrieved.text)
        self.assertEqual(retrieved.json()["id"], summary["id"])

        repeated_completion = self.client.post(
            f"/api/sessions/{run['session_id']}/complete",
            headers=self.headers,
        )
        self.assertEqual(repeated_completion.status_code, 200, repeated_completion.text)
        self.assertEqual(repeated_completion.json()["summary"]["id"], summary["id"])

        second_user = self.client.post(
            "/api/auth/register",
            json={"email": "other-summary@example.com", "password": "SessionPassword1!"},
        )
        self.assertEqual(second_user.status_code, 201, second_user.text)
        other_headers = {
            "Authorization": f"Bearer {second_user.json()['access_token']}"
        }
        cross_user = self.client.get(
            f"/api/sessions/{run['session_id']}/summary",
            headers=other_headers,
        )
        self.assertEqual(cross_user.status_code, 404)

        with self.session_factory() as db:
            rows = db.query(SessionSummary).filter_by(session_id=run["session_id"]).all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].user_id, self.user_id)


if __name__ == "__main__":
    unittest.main()
