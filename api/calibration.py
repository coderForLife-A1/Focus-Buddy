"""Robust per-user calibration from neutral-posture frame measurements."""

from __future__ import annotations

from typing import Optional

import numpy as np

from api import database


FPS = 30
CALIBRATION_SECONDS = 5
CALIBRATION_SAMPLE_COUNT = FPS * CALIBRATION_SECONDS


class CalibrationRunner:
    """Collect a fixed five-second sample and persist its robust profile."""

    def __init__(self, user_id: str, sample_count: int = CALIBRATION_SAMPLE_COUNT):
        if not user_id:
            raise ValueError("user_id must not be empty")
        if sample_count < 1:
            raise ValueError("sample_count must be positive")
        self.user_id = user_id
        self.capacity = sample_count
        self.ears = np.zeros(sample_count, dtype=np.float64)
        self.pitches = np.zeros(sample_count, dtype=np.float64)
        self.yaws = np.zeros(sample_count, dtype=np.float64)
        self.sample_count = 0

    def add_sample(self, *, ear: float, pitch: float, yaw: float) -> None:
        if self.sample_count >= self.capacity:
            raise RuntimeError("Calibration sample is already full")
        values = np.asarray((ear, pitch, yaw), dtype=np.float64)
        if not np.all(np.isfinite(values)):
            raise ValueError("Calibration measurements must be finite")
        if ear <= 0.0 or ear > 1.0:
            raise ValueError("EAR must be greater than 0 and at most 1")
        if abs(pitch) > 90.0 or abs(yaw) > 90.0:
            raise ValueError("Calibration head pose is outside the safe range")

        index = self.sample_count
        self.ears[index] = ear
        self.pitches[index] = pitch
        self.yaws[index] = yaw
        self.sample_count += 1

    @staticmethod
    def _inlier_mask(samples: np.ndarray, minimum_deviation: float) -> np.ndarray:
        median = float(np.median(samples))
        deviations = np.abs(samples - median)
        mad = float(np.median(deviations))
        robust_limit = max(minimum_deviation, 3.5 * 1.4826 * mad)
        return deviations <= robust_limit

    @classmethod
    def _robust_baseline(cls, samples: np.ndarray, minimum_deviation: float) -> tuple[float, float]:
        mask = cls._inlier_mask(samples, minimum_deviation)
        inliers = samples[mask]
        if inliers.size < max(3, int(np.ceil(samples.size * 0.75))):
            raise ValueError("Calibration contains too many outlier frames")
        baseline = float(np.median(inliers))
        mad = float(np.median(np.abs(inliers - baseline)))
        return baseline, 1.4826 * mad

    def finish(self) -> dict[str, float | str]:
        if self.sample_count != self.capacity:
            raise RuntimeError(
                f"Calibration requires {self.capacity} samples; received {self.sample_count}"
            )

        baseline_ear, _ = self._robust_baseline(self.ears, 0.025)
        baseline_pitch, pitch_sigma = self._robust_baseline(self.pitches, 2.0)
        baseline_yaw, yaw_sigma = self._robust_baseline(self.yaws, 2.0)
        ear_threshold = max(0.18, baseline_ear * 0.70)
        yaw_tolerance = float(np.clip(4.5 * yaw_sigma, 12.0, 30.0))
        pitch_tolerance = float(np.clip(4.5 * pitch_sigma, 10.0, 25.0))
        return database.save_user_calibration(
            self.user_id,
            baseline_ear=baseline_ear,
            baseline_pitch=baseline_pitch,
            baseline_yaw=baseline_yaw,
            ear_threshold=ear_threshold,
            yaw_tolerance=yaw_tolerance,
            pitch_tolerance=pitch_tolerance,
        )

    @classmethod
    def from_samples(
        cls,
        user_id: str,
        samples: list[dict[str, float]],
        *,
        sample_count: Optional[int] = None,
    ) -> dict[str, float | str]:
        runner = cls(user_id, sample_count or len(samples))
        for sample in samples:
            runner.add_sample(
                ear=sample["ear"],
                pitch=sample["pitch"],
                yaw=sample["yaw"],
            )
        return runner.finish()
