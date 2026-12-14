import math
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import api.database as db_module
from api.database import User
from api.focus_monitor import (
    LEFT_EYE,
    POSE_MODEL_POINTS,
    RIGHT_EYE,
    FocusMonitor,
    FocusState,
)


FRAME_SHAPE = (120, 160, 3)


def make_landmarks(ear=0.32, yaw=0.0, gaze=0.5):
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
    for point_index, landmark_index in enumerate((1, 152, 33, 263, 61, 291)):
        points[landmark_index, :2] = projected[point_index, 0] / (width, height)

    left_outer = points[33, :2] * (width, height)
    right_outer = points[263, :2] * (width, height)
    eye_span = right_outer[0] - left_outer[0]
    eye_width = eye_span * 0.30

    left_inner_x = left_outer[0] + eye_width
    left_center_y = left_outer[1]
    left_height = ear * eye_width / 2.0
    left_eye = (
        (left_outer[0], left_center_y),
        (left_outer[0] + eye_width / 3.0, left_center_y - left_height),
        (left_outer[0] + eye_width * 2.0 / 3.0, left_center_y - left_height),
        (left_inner_x, left_center_y),
        (left_outer[0] + eye_width * 2.0 / 3.0, left_center_y + left_height),
        (left_outer[0] + eye_width / 3.0, left_center_y + left_height),
    )
    right_inner_x = right_outer[0] - eye_width
    right_center_y = right_outer[1]
    right_height = ear * eye_width / 2.0
    right_eye = (
        (right_inner_x, right_center_y),
        (right_inner_x + eye_width / 3.0, right_center_y - right_height),
        (right_inner_x + eye_width * 2.0 / 3.0, right_center_y - right_height),
        (right_outer[0], right_center_y),
        (right_inner_x + eye_width * 2.0 / 3.0, right_center_y + right_height),
        (right_inner_x + eye_width / 3.0, right_center_y + right_height),
    )
    for eye_indices, eye_points in ((LEFT_EYE, left_eye), (RIGHT_EYE, right_eye)):
        for landmark_index, coordinates in zip(eye_indices, eye_points):
            points[landmark_index, :2] = np.asarray(coordinates) / (width, height)

    points[468:473, 0] = (
        points[33, 0] + gaze * (points[133, 0] - points[33, 0])
    )
    points[473:478, 0] = (
        points[362, 0] + gaze * (points[263, 0] - points[362, 0])
    )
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


class FocusMonitorTests(unittest.TestCase):
    def setUp(self):
        self.test_engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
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
            session.add(User(id="focus-test-user"))
            session.commit()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        db_module._initialized_engines.clear()
        self.test_engine.dispose()

    def test_mediapipe_processes_synthetic_frame_without_a_webcam(self):
        with FocusMonitor(detector=FakeFaceMesh()) as monitor:
            result = monitor.process_frame(np.zeros(FRAME_SHAPE, dtype=np.uint8))

        self.assertEqual(result.state, FocusState.ABSENT)

    def test_synthetic_numpy_frames_exceed_30_fps(self):
        monitor = FocusMonitor(detector=FakeFaceMesh(make_landmarks()))
        frame = np.zeros(FRAME_SHAPE, dtype=np.uint8)
        started = time.perf_counter()
        result = None
        for index in range(360):
            result = monitor.process_frame(frame, timestamp=index / 30.0)
        elapsed = time.perf_counter() - started

        self.assertEqual(result.state, FocusState.FOCUSED)
        self.assertGreaterEqual(360 / elapsed, 30.0)
        self.assertEqual(monitor.buffer.capacity, 900)
        self.assertEqual(monitor.buffer.count, 360)
        self.assertEqual(monitor.buffer.write_index, 360)

    def test_classifies_gaze_head_pose_drowsiness_and_absence(self):
        monitor = FocusMonitor(detector=FakeFaceMesh())
        neutral = make_landmarks()
        self.assertEqual(
            monitor.process_landmarks(neutral, FRAME_SHAPE, timestamp=0).state,
            FocusState.FOCUSED,
        )
        self.assertEqual(
            monitor.process_landmarks(
                make_landmarks(gaze=0.95), FRAME_SHAPE, timestamp=0.1
            ).state,
            FocusState.DISTRACTED,
        )
        self.assertEqual(
            monitor.process_landmarks(
                make_landmarks(yaw=35), FRAME_SHAPE, timestamp=0.2
            ).state,
            FocusState.DISTRACTED,
        )

        closed_eyes = make_landmarks(ear=0.05)
        results = [
            monitor.process_landmarks(
                closed_eyes, FRAME_SHAPE, timestamp=1.0 + index / 30.0
            )
            for index in range(30)
        ]
        self.assertTrue(all(result.state is FocusState.FOCUSED for result in results[:-1]))
        self.assertEqual(results[-1].state, FocusState.DROWSY)
        monitor._detector.landmarks = None
        self.assertEqual(
            monitor.process_frame(np.zeros(FRAME_SHAPE, dtype=np.uint8), timestamp=3).state,
            FocusState.ABSENT,
        )

    def test_five_second_calibration_is_saved_and_reloadable(self):
        landmarks = make_landmarks()
        monitor = FocusMonitor(detector=FakeFaceMesh(landmarks))
        monitor.start_calibration("focus-test-user", timestamp=0)
        frame = np.zeros(FRAME_SHAPE, dtype=np.uint8)
        result = None
        completed_calibration = None
        for index in range(151):
            result = monitor.process_frame(frame, timestamp=index / 30.0)
            if result.calibration is not None:
                completed_calibration = result.calibration

        self.assertIsNotNone(completed_calibration)
        self.assertEqual(completed_calibration.user_id, "focus-test-user")
        self.assertAlmostEqual(completed_calibration.neutral_ear, 0.32, places=2)
        saved = db_module.get_focus_calibration("focus-test-user")
        self.assertAlmostEqual(saved["neutral_ear"], 0.32, places=2)

        another_monitor = FocusMonitor(detector=FakeFaceMesh())
        loaded = another_monitor.load_calibration("focus-test-user")
        self.assertEqual(loaded, completed_calibration)


if __name__ == "__main__":
    unittest.main()
