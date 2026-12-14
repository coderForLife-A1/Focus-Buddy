import gc
import math
import os
import tempfile
import time
import tracemalloc
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import api.database as db_module
from api.auth import AuthenticatedUser, create_access_token
from api.calibration import CALIBRATION_SAMPLE_COUNT, CalibrationRunner
from api.database import User, get_user_calibration
from api.focus_monitor import (
    LEFT_EYE,
    POSE_MODEL_POINTS,
    RIGHT_EYE,
    FocusBuffer,
    FocusMonitor,
    FocusState,
)
from api.main import app


FRAME_SHAPE = (120, 160, 3)
POSE_LANDMARKS = (1, 152, 33, 263, 61, 291)


def make_landmarks(ear=0.32, yaw=0.0):
    height, width = FRAME_SHAPE[:2]
    focal_length = float(width)
    camera = np.array(
        [
            [focal_length, 0.0, width / 2.0],
            [0.0, focal_length, height / 2.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    rotation = np.array([[0.0], [math.radians(yaw)], [0.0]], dtype=np.float64)
    translation = np.array([[0.0], [0.0], [600.0]], dtype=np.float64)
    projected, _ = cv2.projectPoints(
        POSE_MODEL_POINTS, rotation, translation, camera, np.zeros((4, 1))
    )
    points = np.zeros((478, 3), dtype=np.float64)
    for point_index, landmark_index in enumerate(POSE_LANDMARKS):
        points[landmark_index, :2] = projected[point_index, 0] / (width, height)

    left_outer = points[33, :2] * (width, height)
    right_outer = points[263, :2] * (width, height)
    eye_width = (right_outer[0] - left_outer[0]) * 0.30

    left_inner_x = left_outer[0] + eye_width
    left_height = ear * eye_width / 2.0
    left_eye = (
        (left_outer[0], left_outer[1]),
        (left_outer[0] + eye_width / 3.0, left_outer[1] - left_height),
        (left_outer[0] + eye_width * 2.0 / 3.0, left_outer[1] - left_height),
        (left_inner_x, left_outer[1]),
        (left_outer[0] + eye_width * 2.0 / 3.0, left_outer[1] + left_height),
        (left_outer[0] + eye_width / 3.0, left_outer[1] + left_height),
    )
    right_inner_x = right_outer[0] - eye_width
    right_height = ear * eye_width / 2.0
    right_eye = (
        (right_inner_x, right_outer[1]),
        (right_inner_x + eye_width / 3.0, right_outer[1] - right_height),
        (right_inner_x + eye_width * 2.0 / 3.0, right_outer[1] - right_height),
        (right_outer[0], right_outer[1]),
        (right_inner_x + eye_width * 2.0 / 3.0, right_outer[1] + right_height),
        (right_inner_x + eye_width / 3.0, right_outer[1] + right_height),
    )
    for indices, eye_points in ((LEFT_EYE, left_eye), (RIGHT_EYE, right_eye)):
        for landmark_index, coordinates in zip(indices, eye_points):
            points[landmark_index, :2] = np.asarray(coordinates) / (width, height)
    points[468:473, 0] = (points[33, 0] + points[133, 0]) / 2.0
    points[473:478, 0] = (points[362, 0] + points[263, 0]) / 2.0
    return points


class FakeFaceMesh:
    def __init__(self, landmarks=None):
        self.landmarks = landmarks

    def process(self, _rgb_frame):
        if self.landmarks is None:
            return SimpleNamespace(multi_face_landmarks=None)
        return SimpleNamespace(
            multi_face_landmarks=[SimpleNamespace(landmark=self.landmarks)]
        )


class FocusBufferTests(unittest.TestCase):
    def test_ring_metrics_track_recent_states_and_wrap(self):
        buffer = FocusBuffer(fps=2, window_seconds=2)
        states = (
            FocusState.FOCUSED,
            FocusState.DISTRACTED,
            FocusState.DROWSY,
            FocusState.ABSENT,
            FocusState.FOCUSED,
        )
        for frame, state in enumerate(states):
            buffer.write(float(frame), state, 0.30, 0.34)

        metrics = buffer.get_window_metrics()
        self.assertEqual(buffer.capacity, 4)
        self.assertEqual(buffer.idx, 1)
        self.assertEqual(metrics["frame_count"], 4)
        self.assertEqual(metrics["focus_ratio"], 0.25)
        self.assertAlmostEqual(metrics["average_ear"], 0.32)
        self.assertEqual(metrics["distraction_count"], 1)
        self.assertEqual(metrics["state_distribution"]["FOCUSED"], 1)
        self.assertEqual(metrics["state_distribution"]["ABSENT"], 1)
        self.assertEqual(int(buffer.state[0]), 0)
        self.assertEqual(int(buffer.state[1]), 1)

    def test_900_writes_and_aggregations_remain_fixed_size_and_fast(self):
        buffer = FocusBuffer()
        arrays = (
            buffer.timestamps,
            buffer.ear,
            buffer.pitch,
            buffer.yaw,
            buffer.roll,
            buffer.state,
        )
        identities = tuple(id(array) for array in arrays)
        sizes = tuple(array.nbytes for array in arrays)
        allocated_buffer_bytes = sum(sizes)

        gc.collect()
        tracemalloc.start()
        before_bytes = tracemalloc.get_traced_memory()[0]
        started = time.perf_counter()
        for frame in range(900):
            state = (FocusState.FOCUSED, FocusState.DISTRACTED)[frame % 2]
            buffer.write(frame / 30.0, state, 0.30, 0.32, 0.0, 0.0, 0.0)
            buffer.get_window_metrics()
        elapsed = time.perf_counter() - started
        gc.collect()
        retained_growth = tracemalloc.get_traced_memory()[0] - before_bytes
        tracemalloc.stop()

        frames_per_second = 900 / elapsed
        latency_ms = elapsed * 1000 / 900
        buffer_memory_growth = sum(array.nbytes for array in arrays) - allocated_buffer_bytes
        print(
            f"FocusBuffer benchmark: {frames_per_second:.1f} FPS, "
            f"{latency_ms:.4f} ms/frame, fixed-array memory growth "
            f"{buffer_memory_growth} bytes, "
            f"retained Python allocations {retained_growth} bytes"
        )
        self.assertGreater(frames_per_second, 30.0)
        self.assertLess(latency_ms, 33.3)
        self.assertEqual(buffer_memory_growth, 0)
        self.assertLess(retained_growth, 32_768)
        self.assertEqual(tuple(id(array) for array in arrays), identities)
        self.assertEqual(tuple(array.nbytes for array in arrays), sizes)
        self.assertEqual(buffer.count, 900)
        self.assertEqual(buffer.idx, 0)


class FocusClassificationTests(unittest.TestCase):
    def test_face_landmarker_uses_cached_task_model(self):
        from mediapipe.tasks.python import vision as mp_vision

        with tempfile.TemporaryDirectory() as temp_dir:
            model_path = Path(temp_dir) / "face_landmarker.task"
            model_path.write_bytes(b"cached model")
            sentinel = object()
            with patch.dict(
                os.environ, {"FOCUSBUDDY_FACE_LANDMARKER_MODEL": str(model_path)}
            ), patch.object(
                mp_vision.FaceLandmarker,
                "create_from_options",
                return_value=sentinel,
            ) as create_from_options:
                detector = FocusMonitor._create_detector()

        self.assertIs(detector, sentinel)
        options = create_from_options.call_args.args[0]
        self.assertEqual(options.base_options.model_asset_path, str(model_path))
        self.assertEqual(options.running_mode, mp_vision.RunningMode.VIDEO)

    def test_head_pose_ear_consecutive_drowsy_and_absent_states(self):
        monitor = FocusMonitor(detector=FakeFaceMesh(make_landmarks()))
        synthetic_frame = np.zeros(FRAME_SHAPE, dtype=np.uint8)
        frame_result = monitor.process_frame(synthetic_frame, timestamp=0.0)
        self.assertEqual(frame_result.state, FocusState.FOCUSED)

        neutral = make_landmarks()
        focused = monitor.process_landmarks(neutral, FRAME_SHAPE, timestamp=0.1)
        self.assertEqual(focused.state, FocusState.FOCUSED)
        self.assertAlmostEqual((focused.ear_left + focused.ear_right) / 2, 0.32, places=2)

        distracted = monitor.process_landmarks(
            make_landmarks(yaw=35.0), FRAME_SHAPE, timestamp=0.2
        )
        self.assertEqual(distracted.state, FocusState.DISTRACTED)

        low_ear = make_landmarks(ear=0.05)
        results = [
            monitor.process_landmarks(
                low_ear, FRAME_SHAPE, timestamp=1.0 + frame / 30.0
            )
            for frame in range(30)
        ]
        self.assertTrue(all(result.state is FocusState.FOCUSED for result in results[:-1]))
        self.assertEqual(results[-1].state, FocusState.DROWSY)

        monitor._detector.landmarks = None
        absent = monitor.process_frame(
            np.zeros(FRAME_SHAPE, dtype=np.uint8), timestamp=3.0
        )
        self.assertEqual(absent.state, FocusState.ABSENT)
        monitor.close()


class CalibrationDatabaseMixin:
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.test_engine = create_engine(
            f"sqlite:///{Path(self.temp_dir.name) / 'calibration.db'}",
            connect_args={"check_same_thread": False},
        )
        self.session_factory = sessionmaker(bind=self.test_engine, expire_on_commit=False)
        self.patches = [
            patch.object(db_module, "engine", self.test_engine),
            patch.object(db_module, "SessionFactory", self.session_factory),
        ]
        for patcher in self.patches:
            patcher.start()
        db_module._initialized_engines.clear()
        db_module.initialize_database(self.test_engine)
        with self.session_factory() as session:
            session.add(User(id="calibration-test-user"))
            session.commit()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        db_module._initialized_engines.clear()
        self.test_engine.dispose()
        self.temp_dir.cleanup()


class CalibrationPersistenceTests(CalibrationDatabaseMixin, unittest.TestCase):
    def test_calibration_runner_rejects_outlier_and_persists_profile(self):
        runner = CalibrationRunner("calibration-test-user")
        for frame in range(CALIBRATION_SAMPLE_COUNT):
            if frame == 40:
                runner.add_sample(ear=0.95, pitch=75.0, yaw=-75.0)
            else:
                runner.add_sample(ear=0.31, pitch=2.0, yaw=-3.0)

        saved = runner.finish()
        loaded = get_user_calibration("calibration-test-user")
        self.assertEqual(saved, loaded)
        self.assertEqual(saved["user_id"], "calibration-test-user")
        self.assertAlmostEqual(saved["baseline_ear"], 0.31)
        self.assertAlmostEqual(saved["baseline_pitch"], 2.0)
        self.assertAlmostEqual(saved["baseline_yaw"], -3.0)
        self.assertAlmostEqual(saved["ear_threshold"], 0.217)
        self.assertIsNotNone(saved["updated_at"])
        monitor = FocusMonitor(detector=FakeFaceMesh())
        loaded_profile = monitor.load_calibration("calibration-test-user")
        self.assertIsNotNone(loaded_profile)
        self.assertAlmostEqual(loaded_profile.ear_threshold, saved["ear_threshold"])
        self.assertAlmostEqual(loaded_profile.yaw_tolerance, saved["yaw_tolerance"])
        monitor.close()


class CalibrationApiTests(CalibrationDatabaseMixin, unittest.TestCase):
    def test_authenticated_calibration_get_and_post(self):
        token, _ = create_access_token(
            AuthenticatedUser(user_id="calibration-test-user")
        )
        headers = {"Authorization": f"Bearer {token}"}
        client = TestClient(app)

        unauthorized = client.get("/calibration")
        self.assertEqual(unauthorized.status_code, 401)

        initial = client.get("/calibration", headers=headers)
        self.assertEqual(initial.status_code, 200, initial.text)
        self.assertFalse(initial.json()["calibrated"])
        self.assertEqual(initial.json()["ear_threshold"], 0.21)

        response = client.post(
            "/calibration",
            headers=headers,
            json={
                "samples": [
                    {"ear": 0.30, "pitch": 0.0, "yaw": 0.0}
                    for _ in range(CALIBRATION_SAMPLE_COUNT)
                ]
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["calibrated"])
        self.assertEqual(response.json()["user_id"], "calibration-test-user")

        loaded = client.get("/calibration", headers=headers)
        self.assertEqual(loaded.status_code, 200)
        self.assertTrue(loaded.json()["calibrated"])
        self.assertAlmostEqual(loaded.json()["baseline_ear"], 0.30)


if __name__ == "__main__":
    unittest.main()
