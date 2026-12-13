"""Local face-based focus monitoring and user-specific calibration."""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum
from typing import Optional, Sequence

import cv2
import mediapipe as mp
import numpy as np

from api import database


FPS = 30
CALIBRATION_SECONDS = 5.0
CALIBRATION_FRAMES = int(FPS * CALIBRATION_SECONDS)

LEFT_EYE = (33, 160, 158, 133, 153, 144)
RIGHT_EYE = (362, 385, 387, 263, 373, 380)
POSE_LANDMARKS = (1, 152, 33, 263, 61, 291)
POSE_MODEL_POINTS = np.array(
    [
        (0.0, 0.0, 0.0),
        (0.0, -63.6, -12.5),
        (-43.3, 32.7, -26.0),
        (43.3, 32.7, -26.0),
        (-28.9, -28.9, -24.1),
        (28.9, -28.9, -24.1),
    ],
    dtype=np.float64,
)


class FocusState(str, Enum):
    FOCUSED = "FOCUSED"
    DISTRACTED = "DISTRACTED"
    DROWSY = "DROWSY"
    ABSENT = "ABSENT"


STATE_CODES = {
    FocusState.FOCUSED: 1,
    FocusState.DISTRACTED: 2,
    FocusState.DROWSY: 3,
    FocusState.ABSENT: 4,
}


@dataclass(frozen=True)
class Calibration:
    user_id: str
    neutral_ear: float
    neutral_pitch: float
    neutral_yaw: float
    neutral_roll: float


@dataclass(frozen=True)
class FrameResult:
    state: FocusState
    ear_left: Optional[float] = None
    ear_right: Optional[float] = None
    pitch: Optional[float] = None
    yaw: Optional[float] = None
    roll: Optional[float] = None
    calibration: Optional[Calibration] = None


class FocusBuffer:
    """Fixed-capacity frame history; writing a frame never grows Python lists."""

    def __init__(self, fps: int = FPS, window_seconds: int = 10):
        if fps <= 0 or window_seconds <= 0:
            raise ValueError("fps and window_seconds must be positive")
        self.capacity = fps * window_seconds
        self.timestamps = np.zeros(self.capacity, dtype=np.float64)
        self.ear_left = np.zeros(self.capacity, dtype=np.float32)
        self.ear_right = np.zeros(self.capacity, dtype=np.float32)
        self.pitch = np.zeros(self.capacity, dtype=np.float32)
        self.yaw = np.zeros(self.capacity, dtype=np.float32)
        self.roll = np.zeros(self.capacity, dtype=np.float32)
        self.state = np.zeros(self.capacity, dtype=np.uint8)
        self.face_present = np.zeros(self.capacity, dtype=np.uint8)
        self.write_index = 0
        self.count = 0

    def write(
        self,
        timestamp: float,
        state: FocusState,
        ear_left: Optional[float] = None,
        ear_right: Optional[float] = None,
        pitch: Optional[float] = None,
        yaw: Optional[float] = None,
        roll: Optional[float] = None,
    ) -> None:
        index = self.write_index
        self.timestamps[index] = timestamp
        self.ear_left[index] = np.nan if ear_left is None else ear_left
        self.ear_right[index] = np.nan if ear_right is None else ear_right
        self.pitch[index] = np.nan if pitch is None else pitch
        self.yaw[index] = np.nan if yaw is None else yaw
        self.roll[index] = np.nan if roll is None else roll
        self.state[index] = STATE_CODES[state]
        self.face_present[index] = state is not FocusState.ABSENT
        self.write_index = (index + 1) % self.capacity
        self.count = min(self.count + 1, self.capacity)


class FocusMonitor:
    """OpenCV/MediaPipe face monitor with a camera-free landmark entry point."""

    def __init__(
        self,
        *,
        detector=None,
        calibration: Optional[Calibration] = None,
        fps: int = FPS,
        window_seconds: int = 10,
        yaw_threshold: float = 20.0,
        pitch_threshold: float = 18.0,
        roll_threshold: float = 20.0,
        gaze_threshold: float = 0.25,
        drowsy_seconds: float = 1.0,
    ):
        self.buffer = FocusBuffer(fps=fps, window_seconds=window_seconds)
        self.fps = fps
        self.yaw_threshold = yaw_threshold
        self.pitch_threshold = pitch_threshold
        self.roll_threshold = roll_threshold
        self.gaze_threshold = gaze_threshold
        self.drowsy_seconds = drowsy_seconds
        self.calibration = calibration
        self._detector = (
            detector
            if detector is not None
            else mp.solutions.face_mesh.FaceMesh(
                static_image_mode=False,
                max_num_faces=1,
                refine_landmarks=True,
                min_detection_confidence=0.5,
                min_tracking_confidence=0.5,
            )
        )
        self._owns_detector = detector is None
        self._camera_shape = None
        self._camera_matrix = None
        self._low_ear_since: Optional[float] = None
        self._calibrating_user: Optional[str] = None
        self._calibration_started_at: Optional[float] = None
        self._calibration_last_sample_at: Optional[float] = None
        self._calibration_buffer: Optional[FocusBuffer] = None

    def close(self) -> None:
        if self._owns_detector:
            self._detector.close()

    def __enter__(self) -> FocusMonitor:
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()

    def load_calibration(self, user_id: str) -> Optional[Calibration]:
        record = database.get_focus_calibration(user_id)
        if record is None:
            return None
        self.calibration = Calibration(
            user_id=record["user_id"],
            neutral_ear=record["neutral_ear"],
            neutral_pitch=record["neutral_pitch"],
            neutral_yaw=record["neutral_yaw"],
            neutral_roll=record["neutral_roll"],
        )
        return self.calibration

    def start_calibration(self, user_id: str, *, timestamp: Optional[float] = None) -> None:
        if not user_id:
            raise ValueError("user_id must not be empty")
        if self._calibrating_user is not None:
            raise RuntimeError("A focus calibration is already in progress")
        started_at = time.monotonic() if timestamp is None else timestamp
        self._calibrating_user = user_id
        self._calibration_started_at = started_at
        self._calibration_last_sample_at = None
        self._calibration_buffer = FocusBuffer(
            fps=self.fps, window_seconds=CALIBRATION_FRAMES // FPS
        )

    def process_frame(self, frame: np.ndarray, *, timestamp: Optional[float] = None) -> FrameResult:
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("frame must be a three-channel NumPy image")
        if frame.shape[0] == 0 or frame.shape[1] == 0:
            raise ValueError("frame must not be empty")

        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        detection = self._detector.process(rgb_frame)
        faces = getattr(detection, "multi_face_landmarks", None)
        if not faces:
            return self._record_absent(time.monotonic() if timestamp is None else timestamp)
        return self.process_landmarks(
            faces[0].landmark,
            frame.shape,
            timestamp=timestamp,
        )

    def process_landmarks(
        self,
        landmarks: Sequence,
        frame_shape: Sequence[int],
        *,
        timestamp: Optional[float] = None,
    ) -> FrameResult:
        """Process normalized MediaPipe landmarks or an (N, 2/3) NumPy array."""
        now = time.monotonic() if timestamp is None else timestamp
        height, width = int(frame_shape[0]), int(frame_shape[1])
        points = self._landmark_array(landmarks)
        if len(points) <= max(*LEFT_EYE, *RIGHT_EYE, *POSE_LANDMARKS):
            raise ValueError("Face landmarks do not contain the required Face Mesh indices")

        image_points = np.empty((len(POSE_LANDMARKS), 2), dtype=np.float64)
        for index, landmark_index in enumerate(POSE_LANDMARKS):
            image_points[index, 0] = points[landmark_index, 0] * width
            image_points[index, 1] = points[landmark_index, 1] * height
        pitch, yaw, roll = self._head_pose(image_points, width, height)
        ear_left = self._eye_aspect_ratio(points, LEFT_EYE, width, height)
        ear_right = self._eye_aspect_ratio(points, RIGHT_EYE, width, height)
        average_ear = (ear_left + ear_right) / 2.0

        if average_ear < self._ear_threshold():
            if self._low_ear_since is None:
                self._low_ear_since = now
            drowsy = now - self._low_ear_since >= self.drowsy_seconds
        else:
            self._low_ear_since = None
            drowsy = False

        if drowsy:
            state = FocusState.DROWSY
        elif self._is_distracted(points, pitch, yaw, roll):
            state = FocusState.DISTRACTED
        else:
            state = FocusState.FOCUSED

        self.buffer.write(now, state, ear_left, ear_right, pitch, yaw, roll)
        completed_calibration = self._record_calibration(
            now, average_ear, pitch, yaw, roll
        )
        return FrameResult(state, ear_left, ear_right, pitch, yaw, roll, completed_calibration)

    @staticmethod
    def _landmark_array(landmarks: Sequence) -> np.ndarray:
        if isinstance(landmarks, np.ndarray):
            points = np.asarray(landmarks, dtype=np.float64)
            if points.ndim != 2 or points.shape[1] < 2:
                raise ValueError("landmarks must have shape (N, 2) or (N, 3)")
            return points

        points = np.empty((len(landmarks), 3), dtype=np.float64)
        for index, landmark in enumerate(landmarks):
            points[index, 0] = landmark.x
            points[index, 1] = landmark.y
            points[index, 2] = getattr(landmark, "z", 0.0)
        return points

    @staticmethod
    def _eye_aspect_ratio(
        points: np.ndarray, indices: tuple[int, ...], width: int, height: int
    ) -> float:
        eye = np.empty((6, 2), dtype=np.float64)
        for point_index, landmark_index in enumerate(indices):
            eye[point_index, 0] = points[landmark_index, 0] * width
            eye[point_index, 1] = points[landmark_index, 1] * height
        vertical_one = np.linalg.norm(eye[1] - eye[5])
        vertical_two = np.linalg.norm(eye[2] - eye[4])
        horizontal = np.linalg.norm(eye[0] - eye[3])
        return float((vertical_one + vertical_two) / (2.0 * horizontal))

    def _head_pose(self, image_points: np.ndarray, width: int, height: int):
        shape = (width, height)
        if shape != self._camera_shape:
            focal_length = float(width)
            self._camera_matrix = np.array(
                [
                    [focal_length, 0.0, width / 2.0],
                    [0.0, focal_length, height / 2.0],
                    [0.0, 0.0, 1.0],
                ],
                dtype=np.float64,
            )
            self._camera_shape = shape

        success, rotation_vector, translation_vector = cv2.solvePnP(
            POSE_MODEL_POINTS,
            image_points,
            self._camera_matrix,
            np.zeros((4, 1), dtype=np.float64),
            flags=cv2.SOLVEPNP_ITERATIVE,
        )
        if not success:
            raise RuntimeError("OpenCV could not estimate head pose from face landmarks")
        rotation_matrix, _ = cv2.Rodrigues(rotation_vector)
        projection = np.hstack((rotation_matrix, translation_vector))
        angles = cv2.decomposeProjectionMatrix(projection)[-1].reshape(3)
        return float(angles[0]), float(angles[1]), float(angles[2])

    def _ear_threshold(self) -> float:
        baseline = self.calibration.neutral_ear if self.calibration else 0.30
        return max(0.18, baseline * 0.70)

    def _is_distracted(
        self, points: np.ndarray, pitch: float, yaw: float, roll: float
    ) -> bool:
        if self.calibration is None:
            neutral_pitch = neutral_yaw = neutral_roll = 0.0
        else:
            neutral_pitch = self.calibration.neutral_pitch
            neutral_yaw = self.calibration.neutral_yaw
            neutral_roll = self.calibration.neutral_roll
        if (
            abs(pitch - neutral_pitch) > self.pitch_threshold
            or abs(yaw - neutral_yaw) > self.yaw_threshold
            or abs(roll - neutral_roll) > self.roll_threshold
        ):
            return True

        if len(points) >= 478:
            left_ratio = self._iris_ratio(points, 468, 33, 133)
            right_ratio = self._iris_ratio(points, 473, 362, 263)
            if (
                abs(left_ratio - 0.5) > self.gaze_threshold
                or abs(right_ratio - 0.5) > self.gaze_threshold
            ):
                return True
        return False

    @staticmethod
    def _iris_ratio(points: np.ndarray, iris_start: int, corner_a: int, corner_b: int) -> float:
        iris_x = float(np.mean(points[iris_start : iris_start + 5, 0]))
        first_x = points[corner_a, 0]
        second_x = points[corner_b, 0]
        return float((iris_x - first_x) / (second_x - first_x))

    def _record_absent(self, timestamp: float) -> FrameResult:
        self._low_ear_since = None
        self.buffer.write(timestamp, FocusState.ABSENT)
        completed_calibration = self._record_calibration(timestamp, None, None, None, None)
        return FrameResult(FocusState.ABSENT, calibration=completed_calibration)

    def _record_calibration(
        self,
        timestamp: float,
        ear: Optional[float],
        pitch: Optional[float],
        yaw: Optional[float],
        roll: Optional[float],
    ) -> Optional[Calibration]:
        if self._calibrating_user is None:
            return None
        if (
            ear is not None
            and pitch is not None
            and yaw is not None
            and roll is not None
            and (
                self._calibration_last_sample_at is None
                or timestamp - self._calibration_last_sample_at >= 1.0 / self.fps
            )
        ):
            self._calibration_buffer.write(
                timestamp,
                FocusState.FOCUSED,
                ear,
                ear,
                pitch,
                yaw,
                roll,
            )
            self._calibration_last_sample_at = timestamp

        if timestamp - self._calibration_started_at < CALIBRATION_SECONDS:
            return None
        if self._calibration_buffer.count == 0:
            self._clear_calibration()
            raise RuntimeError("Calibration finished without any face landmarks")

        samples = self._calibration_buffer.count
        calibration = Calibration(
            user_id=self._calibrating_user,
            neutral_ear=float(np.nanmean(self._calibration_buffer.ear_left[:samples])),
            neutral_pitch=float(np.nanmean(self._calibration_buffer.pitch[:samples])),
            neutral_yaw=float(np.nanmean(self._calibration_buffer.yaw[:samples])),
            neutral_roll=float(np.nanmean(self._calibration_buffer.roll[:samples])),
        )
        database.save_focus_calibration(
            calibration.user_id,
            neutral_ear=calibration.neutral_ear,
            neutral_pitch=calibration.neutral_pitch,
            neutral_yaw=calibration.neutral_yaw,
            neutral_roll=calibration.neutral_roll,
        )
        self.calibration = calibration
        self._clear_calibration()
        return calibration

    def _clear_calibration(self) -> None:
        self._calibrating_user = None
        self._calibration_started_at = None
        self._calibration_last_sample_at = None
        self._calibration_buffer = None
