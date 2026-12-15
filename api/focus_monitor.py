"""Local face-based focus monitoring and user-specific calibration."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Optional, Sequence
from urllib.request import urlretrieve

import cv2
import mediapipe as mp
import numpy as np

from api import database
from api.calibration import CalibrationRunner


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
FACE_LANDMARKER_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/face_landmarker/"
    "face_landmarker/float16/1/face_landmarker.task"
)


class FocusState(str, Enum):
    FOCUSED = "FOCUSED"
    DISTRACTED = "DISTRACTED"
    DROWSY = "DROWSY"
    ABSENT = "ABSENT"


STATE_CODES = {
    FocusState.FOCUSED: 0,
    FocusState.DISTRACTED: 1,
    FocusState.DROWSY: 2,
    FocusState.ABSENT: 3,
}


@dataclass(frozen=True)
class Calibration:
    user_id: str
    baseline_ear: float
    baseline_pitch: float
    baseline_yaw: float
    ear_threshold: float = 0.21
    yaw_tolerance: float = 20.0
    pitch_tolerance: float = 18.0
    updated_at: Optional[str] = None

    @property
    def neutral_ear(self) -> float:
        return self.baseline_ear

    @property
    def neutral_pitch(self) -> float:
        return self.baseline_pitch

    @property
    def neutral_yaw(self) -> float:
        return self.baseline_yaw

    @property
    def neutral_roll(self) -> float:
        return 0.0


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

    def __init__(self, fps: int = FPS, window_seconds: int = 30):
        if fps <= 0 or window_seconds <= 0:
            raise ValueError("fps and window_seconds must be positive")
        self.capacity = fps * window_seconds
        self.timestamps = np.zeros(self.capacity, dtype=np.float64)
        self.ear = np.zeros(self.capacity, dtype=np.float32)
        self.ear_left = np.zeros(self.capacity, dtype=np.float32)
        self.ear_right = np.zeros(self.capacity, dtype=np.float32)
        self.pitch = np.zeros(self.capacity, dtype=np.float32)
        self.yaw = np.zeros(self.capacity, dtype=np.float32)
        self.roll = np.zeros(self.capacity, dtype=np.float32)
        self.state = np.zeros(self.capacity, dtype=np.uint8)
        self.state_codes = self.state
        self.face_present = np.zeros(self.capacity, dtype=np.uint8)
        self.idx = 0
        self.count = 0

    @property
    def write_index(self) -> int:
        return self.idx

    def clear(self) -> None:
        self.idx = 0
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
        index = self.idx
        self.timestamps[index] = timestamp
        self.ear_left[index] = np.nan if ear_left is None else ear_left
        self.ear_right[index] = np.nan if ear_right is None else ear_right
        self.ear[index] = (
            np.nan
            if ear_left is None or ear_right is None
            else (ear_left + ear_right) / 2.0
        )
        self.pitch[index] = np.nan if pitch is None else pitch
        self.yaw[index] = np.nan if yaw is None else yaw
        self.roll[index] = np.nan if roll is None else roll
        self.state[index] = STATE_CODES[state]
        self.face_present[index] = state is not FocusState.ABSENT
        self.idx = (index + 1) % self.capacity
        self.count = min(self.count + 1, self.capacity)

    def get_window_metrics(self) -> dict:
        """Return vectorized summaries for the populated ring-buffer window."""
        state_counts = {state.name: 0 for state in FocusState}
        if self.count == 0:
            return {
                "frame_count": 0,
                "focus_ratio": 0.0,
                "average_ear": None,
                "distraction_count": 0,
                "state_distribution": state_counts,
            }

        oldest = (self.idx - self.count) % self.capacity
        first_length = min(self.count, self.capacity - oldest)
        slices = (slice(oldest, oldest + first_length),)
        if first_length < self.count:
            slices += (slice(0, self.count - first_length),)

        focused = sum(
            int(np.count_nonzero(self.state[part] == STATE_CODES[FocusState.FOCUSED]))
            for part in slices
        )
        distracted = sum(
            int(np.count_nonzero(self.state[part] == STATE_CODES[FocusState.DISTRACTED]))
            for part in slices
        )
        ear_sum = 0.0
        ear_count = 0
        for part in slices:
            state_values = self.state[part]
            for state in FocusState:
                state_counts[state.name] += int(
                    np.count_nonzero(state_values == STATE_CODES[state])
                )
            ear_values = self.ear[part]
            valid_ear = np.isfinite(ear_values) & (self.face_present[part] != 0)
            ear_sum += float(np.sum(ear_values, where=valid_ear))
            ear_count += int(np.count_nonzero(valid_ear))
        return {
            "frame_count": self.count,
            "focus_ratio": focused / self.count,
            "average_ear": ear_sum / ear_count if ear_count else None,
            "distraction_count": distracted,
            "state_distribution": state_counts,
        }

class FocusMonitor:
    """OpenCV/MediaPipe face monitor with a camera-free landmark entry point."""

    def __init__(
        self,
        *,
        detector=None,
        calibration: Optional[Calibration] = None,
        fps: int = FPS,
        window_seconds: int = 30,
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
        self._detector = detector if detector is not None else self._create_detector()
        self._owns_detector = detector is None
        self._last_task_timestamp_ms = -1
        self._camera_shape = None
        self._camera_matrix = None
        self._low_ear_frames = 0
        self._calibrating_user: Optional[str] = None
        self._calibration_runner: Optional[CalibrationRunner] = None

    def close(self) -> None:
        if self._owns_detector:
            self._detector.close()

    def __enter__(self) -> FocusMonitor:
        return self

    def __exit__(self, *_exc_info) -> None:
        self.close()

    @staticmethod
    def _model_path() -> Path:
        configured_path = Path(
            os.environ.get(
                "FOCUSBUDDY_FACE_LANDMARKER_MODEL",
                str(Path.home() / ".cache" / "focus-buddy" / "mediapipe" / "face_landmarker.task"),
            )
        ).expanduser()
        if configured_path.is_file() and configured_path.stat().st_size:
            return configured_path

        configured_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = configured_path.with_suffix(".task.download")
        try:
            urlretrieve(FACE_LANDMARKER_MODEL_URL, temporary_path)
            if not temporary_path.is_file() or temporary_path.stat().st_size == 0:
                raise RuntimeError("Downloaded MediaPipe face model is empty")
            temporary_path.replace(configured_path)
        except Exception:
            temporary_path.unlink(missing_ok=True)
            raise
        return configured_path

    @classmethod
    def _create_detector(cls):
        if hasattr(mp, "solutions"):
            return mp.solutions.face_mesh.FaceMesh(
                static_image_mode=False,
                max_num_faces=1,
                refine_landmarks=True,
                min_detection_confidence=0.5,
                min_tracking_confidence=0.5,
            )

        from mediapipe.tasks import python as mp_tasks
        from mediapipe.tasks.python import vision as mp_vision

        options = mp_vision.FaceLandmarkerOptions(
            base_options=mp_tasks.BaseOptions(model_asset_path=str(cls._model_path())),
            running_mode=mp_vision.RunningMode.VIDEO,
            num_faces=1,
            min_face_detection_confidence=0.5,
            min_face_presence_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        return mp_vision.FaceLandmarker.create_from_options(options)

    def load_calibration(self, user_id: str) -> Optional[Calibration]:
        record = database.get_user_calibration(user_id)
        if record is None:
            legacy = database.get_focus_calibration(user_id)
            if legacy is None:
                self.calibration = None
                return None
            record = {
                "user_id": legacy["user_id"],
                "baseline_ear": legacy["neutral_ear"],
                "baseline_pitch": legacy["neutral_pitch"],
                "baseline_yaw": legacy["neutral_yaw"],
                "ear_threshold": max(0.18, legacy["neutral_ear"] * 0.70),
                "yaw_tolerance": self.yaw_threshold,
                "pitch_tolerance": self.pitch_threshold,
                "updated_at": legacy["calibrated_at"],
            }
        self.calibration = Calibration(
            user_id=record["user_id"],
            baseline_ear=record["baseline_ear"],
            baseline_pitch=record["baseline_pitch"],
            baseline_yaw=record["baseline_yaw"],
            ear_threshold=record["ear_threshold"],
            yaw_tolerance=record["yaw_tolerance"],
            pitch_tolerance=record["pitch_tolerance"],
            updated_at=record["updated_at"],
        )
        return self.calibration

    def start_calibration(self, user_id: str, *, timestamp: Optional[float] = None) -> None:
        if not user_id:
            raise ValueError("user_id must not be empty")
        if self._calibrating_user is not None:
            raise RuntimeError("A focus calibration is already in progress")
        self._calibrating_user = user_id
        self._calibration_runner = CalibrationRunner(user_id)

    def process_frame(self, frame: np.ndarray, *, timestamp: Optional[float] = None) -> FrameResult:
        if not isinstance(frame, np.ndarray) or frame.ndim != 3 or frame.shape[2] != 3:
            raise ValueError("frame must be a three-channel NumPy image")
        if frame.shape[0] == 0 or frame.shape[1] == 0:
            raise ValueError("frame must not be empty")

        rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        if hasattr(self._detector, "detect_for_video"):
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)
            frame_time_ms = int(
                (time.monotonic() if timestamp is None else timestamp) * 1000
            )
            frame_time_ms = max(self._last_task_timestamp_ms + 1, frame_time_ms)
            self._last_task_timestamp_ms = frame_time_ms
            detection = self._detector.detect_for_video(image, frame_time_ms)
            faces = getattr(detection, "face_landmarks", None)
        elif hasattr(self._detector, "detect"):
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)
            detection = self._detector.detect(image)
            faces = getattr(detection, "face_landmarks", None)
        else:
            detection = self._detector.process(rgb_frame)
            faces = getattr(detection, "multi_face_landmarks", None)
        if not faces:
            return self._record_absent(time.monotonic() if timestamp is None else timestamp)
        detected_landmarks = faces[0]
        if hasattr(detected_landmarks, "landmark"):
            detected_landmarks = detected_landmarks.landmark
        return self.process_landmarks(detected_landmarks, frame.shape, timestamp=timestamp)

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
            self._low_ear_frames += 1
            drowsy = self._low_ear_frames >= max(
                1, int(round(self.fps * self.drowsy_seconds))
            )
        else:
            self._low_ear_frames = 0
            drowsy = False

        if drowsy:
            state = FocusState.DROWSY
        elif self._is_distracted(points, pitch, yaw, roll):
            state = FocusState.DISTRACTED
        else:
            state = FocusState.FOCUSED

        self.buffer.write(now, state, ear_left, ear_right, pitch, yaw, roll)
        completed_calibration = self._record_calibration(
            average_ear, pitch, yaw, roll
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
        return self.calibration.ear_threshold if self.calibration else 0.21

    def _is_distracted(
        self, points: np.ndarray, pitch: float, yaw: float, roll: float
    ) -> bool:
        if self.calibration is None:
            neutral_pitch = neutral_yaw = 0.0
            pitch_tolerance = self.pitch_threshold
            yaw_tolerance = self.yaw_threshold
        else:
            neutral_pitch = self.calibration.baseline_pitch
            neutral_yaw = self.calibration.baseline_yaw
            pitch_tolerance = self.calibration.pitch_tolerance
            yaw_tolerance = self.calibration.yaw_tolerance
        if (
            abs(pitch - neutral_pitch) > pitch_tolerance
            or abs(yaw - neutral_yaw) > yaw_tolerance
            or abs(roll) > self.roll_threshold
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
        self._low_ear_frames = 0
        self.buffer.write(timestamp, FocusState.ABSENT)
        completed_calibration = self._record_calibration(None, None, None, None)
        return FrameResult(FocusState.ABSENT, calibration=completed_calibration)

    def _record_calibration(
        self,
        ear: Optional[float],
        pitch: Optional[float],
        yaw: Optional[float],
        roll: Optional[float],
    ) -> Optional[Calibration]:
        if self._calibrating_user is None or self._calibration_runner is None:
            return None
        if (
            ear is not None
            and pitch is not None
            and yaw is not None
            and roll is not None
            and ear >= self._ear_threshold()
            and abs(pitch) <= self.pitch_threshold
            and abs(yaw) <= self.yaw_threshold
            and abs(roll) <= self.roll_threshold
        ):
            self._calibration_runner.add_sample(ear=ear, pitch=pitch, yaw=yaw)

        if self._calibration_runner.sample_count < CALIBRATION_FRAMES:
            return None
        profile = self._calibration_runner.finish()
        calibration = Calibration(
            user_id=profile["user_id"],
            baseline_ear=profile["baseline_ear"],
            baseline_pitch=profile["baseline_pitch"],
            baseline_yaw=profile["baseline_yaw"],
            ear_threshold=profile["ear_threshold"],
            yaw_tolerance=profile["yaw_tolerance"],
            pitch_tolerance=profile["pitch_tolerance"],
            updated_at=profile["updated_at"],
        )
        self.calibration = calibration
        self._clear_calibration()
        return calibration

    def _clear_calibration(self) -> None:
        self._calibrating_user = None
        self._calibration_runner = None
