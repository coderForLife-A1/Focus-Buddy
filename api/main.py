import base64
import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import secrets
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Dict, Optional

import cv2
import numpy as np
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from starlette.middleware.wsgi import WSGIMiddleware

from api.auth import (
    AuthError,
    AuthenticatedUser,
    authenticate_local_user,
    build_msal_auth_url,
    exchange_msal_code,
    exchange_msal_direct,
    get_auth_config,
    get_current_user,
    register_local_user,
)
from api.calibration import CALIBRATION_SAMPLE_COUNT, CalibrationRunner
from api.database import (
    FocusRun,
    FocusSession,
    FocusSessionEvent,
    FocusTelemetry,
    SessionSummary,
    Task,
    check_database,
    database_session,
    get_focus_calibration,
    get_user_calibration,
    initialize_database,
)
from api.focus_monitor import FocusMonitor, FocusState
from api.summarizer import SummarizerService
from api.index import app as flask_app


logger = logging.getLogger(__name__)

CALIBRATION_SECONDS = 5.0
HEARTBEAT_TIMEOUT_SECONDS = 8.0
HEARTBEAT_INTERVAL_SECONDS = 5
FROZEN_FRAME_VARIANCE = 0.1
FROZEN_FRAME_LIMIT = 8
FROZEN_FRAME_DELTA = 0.1
SESSION_LOCK = threading.RLock()
SESSION_SUMMARY_LOCK = threading.RLock()
ACTIVE_SESSIONS: Dict[str, dict] = {}
ALLOWED_SESSION_TRANSITIONS = {
    "IDLE": {"CALIBRATING"},
    "CALIBRATING": {"ACTIVE", "TAMPERED", "COMPLETED"},
    "ACTIVE": {"TAMPERED", "COMPLETED"},
    "TAMPERED": set(),
    "COMPLETED": set(),
}


class RegisterPayload(BaseModel):
    email: str
    password: str
    name: Optional[str] = None


class LoginPayload(BaseModel):
    email: str
    password: str


class MsalExchangePayload(BaseModel):
    code: Optional[str] = None
    idToken: Optional[str] = None
    redirectUri: Optional[str] = None


class FramePayload(BaseModel):
    image: str = Field(min_length=1, max_length=3_000_000)


class FocusRunStartPayload(BaseModel):
    task_id: Optional[int] = Field(default=None, gt=0)


class TelemetryPayload(BaseModel):
    session_id: str
    seq: int = Field(ge=1)
    timestamp: int = Field(gt=0)
    focused_seconds: float = Field(ge=0)
    distracted_seconds: float = Field(ge=0)
    drowsy_seconds: float = Field(ge=0)
    absent_seconds: float = Field(ge=0)
    avg_ear: float = Field(ge=0, le=1)
    tamper_flags: list[str] = Field(max_length=16)
    signature: str

    model_config = ConfigDict(extra="forbid")


class CalibrationSamplePayload(BaseModel):
    ear: float = Field(gt=0, le=1)
    pitch: float = Field(ge=-90, le=90)
    yaw: float = Field(ge=-90, le=90)


class CalibrationPayload(BaseModel):
    samples: list[CalibrationSamplePayload] = Field(
        min_length=CALIBRATION_SAMPLE_COUNT,
        max_length=CALIBRATION_SAMPLE_COUNT,
    )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def telemetry_signing_bytes(payload: TelemetryPayload) -> bytes:
    canonical = "|".join(
        (
            payload.session_id,
            str(payload.seq),
            str(payload.timestamp),
            f"{payload.focused_seconds:.3f}",
            f"{payload.distracted_seconds:.3f}",
            f"{payload.drowsy_seconds:.3f}",
            f"{payload.absent_seconds:.3f}",
            f"{payload.avg_ear:.5f}",
            json.dumps(payload.tamper_flags, separators=(",", ":"), ensure_ascii=False),
        )
    )
    return canonical.encode("utf-8")


def _record_event(db, run_id: str, user_id: str, event_type: str, details: Optional[str] = None):
    db.add(
        FocusSessionEvent(
            run_id=run_id,
            user_id=user_id,
            event_type=event_type,
            details=details,
            occurred_at=_utc_now_iso(),
        )
    )


class SessionGuard:
    @staticmethod
    def transition(db, run: FocusRun, next_state: str, details: Optional[str] = None) -> None:
        if run.state == next_state:
            return
        previous_state = run.state
        if next_state not in ALLOWED_SESSION_TRANSITIONS.get(previous_state, set()):
            raise RuntimeError(f"Invalid focus session transition: {previous_state}->{next_state}")
        run.state = next_state
        description = f"{previous_state}->{next_state}"
        if details:
            description += f": {details}"
        _record_event(db, run.id, run.user_id, "STATE_CHANGE", description)

    @classmethod
    def mark_tampered(cls, db, run: FocusRun, runtime: dict, reason: str) -> None:
        if run.state in {"COMPLETED", "TAMPERED"}:
            return
        cls.transition(db, run, "TAMPERED", reason)
        run.tamper_reason = reason
        _record_event(db, run.id, run.user_id, "TAMPERED", reason)
        runtime["tamper_reason"] = reason

    @classmethod
    def check_heartbeat(cls, db, run: FocusRun, runtime: dict, now: float) -> bool:
        if run.state == "ACTIVE":
            baseline = runtime.get("last_telemetry_monotonic")
            if baseline is None:
                baseline = runtime.get("active_monotonic", runtime["started_monotonic"])
            if now - baseline > HEARTBEAT_TIMEOUT_SECONDS:
                cls.mark_tampered(db, run, runtime, "heartbeat_timeout")
                return False
        return run.state not in {"TAMPERED", "COMPLETED"}

    @classmethod
    def validate_sequence(cls, db, run: FocusRun, runtime: dict, payload: TelemetryPayload) -> bool:
        if payload.seq != run.sequence + 1:
            cls.mark_tampered(db, run, runtime, "invalid_telemetry_sequence")
            return False
        previous_timestamp = runtime.get("last_client_timestamp")
        if previous_timestamp is not None and payload.timestamp <= previous_timestamp:
            cls.mark_tampered(db, run, runtime, "invalid_telemetry_timestamp")
            return False
        if previous_timestamp is not None and (
            payload.timestamp - previous_timestamp > HEARTBEAT_TIMEOUT_SECONDS * 1000
        ):
            cls.mark_tampered(db, run, runtime, "heartbeat_timeout")
            return False
        return True


_transition = SessionGuard.transition
_mark_tampered = SessionGuard.mark_tampered
_check_heartbeat = SessionGuard.check_heartbeat


def _owned_run(db, run_id: str, user_id: str) -> FocusRun:
    run = db.get(FocusRun, run_id)
    if run is None or run.user_id != user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    return run


def _session_response(run: FocusRun, runtime: Optional[dict] = None) -> dict:
    return {
        "session_id": run.id,
        "task_id": run.task_id,
        "state": run.state,
        "started_at": run.started_at,
        "ended_at": run.ended_at,
        "focus_score": run.focus_score,
        "ear_average": run.ear_average,
        "distraction_count": run.distraction_count,
        "frame_count": run.frame_count,
        "focused_seconds": run.focused_seconds,
        "distracted_seconds": run.distracted_seconds,
        "drowsy_seconds": run.drowsy_seconds,
        "absent_seconds": run.absent_seconds,
        "focus_rate": run.focus_score,
        "focus_state": (runtime or {}).get("last_focus_state", "ABSENT"),
        "tamper_reason": (runtime or {}).get("tamper_reason") or run.tamper_reason,
    }


def _session_summary_response(summary: SessionSummary, run: FocusRun) -> dict:
    return {
        "id": summary.id,
        "session_id": summary.session_id,
        "user_id": summary.user_id,
        "summary_text": summary.summary_text,
        "focus_score": round(float(run.focus_score or 0.0), 1),
        "focus_grade": summary.focus_grade,
        "action_items": json.loads(summary.action_items_json),
        "engine_used": summary.engine_used,
        "created_at": summary.created_at,
    }


def _get_or_create_session_summary(db, run: FocusRun) -> dict:
    summary = db.scalar(
        select(SessionSummary).where(
            SessionSummary.session_id == run.id,
            SessionSummary.user_id == run.user_id,
        )
    )
    if summary is None:
        generated = SummarizerService().generate(run)
        summary = SessionSummary(
            session_id=run.id,
            user_id=run.user_id,
            summary_text=generated["summary_text"],
            focus_grade=generated["focus_grade"],
            action_items_json=json.dumps(generated["action_items"], ensure_ascii=False),
            engine_used=generated["engine_used"],
            created_at=_utc_now_iso(),
        )
        db.add(summary)
        db.flush()
    return _session_summary_response(summary, run)


def _activate_focus_run(db, run: FocusRun, runtime: dict, now: float) -> None:
    _transition(db, run, "ACTIVE")
    runtime["active_monotonic"] = now
    focus_buffer = getattr(runtime["monitor"], "buffer", None)
    if focus_buffer is not None:
        focus_buffer.clear()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        initialize_database()
    except Exception:
        logger.exception("SQLite initialization failed")
    watchdog = asyncio.create_task(_heartbeat_watchdog())
    try:
        yield
    finally:
        watchdog.cancel()
        try:
            await watchdog
        except asyncio.CancelledError:
            pass


async def _heartbeat_watchdog() -> None:
    while True:
        await asyncio.sleep(1)
        with SESSION_LOCK:
            for run_id, runtime in list(ACTIVE_SESSIONS.items()):
                try:
                    with database_session() as db:
                        run = db.get(FocusRun, run_id)
                        if run is not None and run.user_id == runtime["user_id"]:
                            _check_heartbeat(db, run, runtime, time.monotonic())
                except Exception:
                    logger.exception("Could not check heartbeat for focus session %s", run_id)


app = FastAPI(title="FocusBuddy API", lifespan=lifespan)

_allowed_origins_raw = os.getenv(
    "CORS_ALLOW_ORIGINS",
    "http://localhost:5500,http://127.0.0.1:5500,http://localhost:5173,http://127.0.0.1:5173",
)
_allowed_origins = [item.strip() for item in _allowed_origins_raw.split(",") if item.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Requested-With"],
)


def _health_response():
    try:
        check_database()
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "database": "unavailable", "error": str(exc)},
        )
    return {"ok": True, "database": "available"}


def _auth_error_response(exc: AuthError) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": exc.message, "detail": exc.message},
        headers=headers,
    )


@app.get("/api/auth/config")
@app.get("/auth/config")
def auth_config():
    return get_auth_config()


@app.post("/api/auth/register")
@app.post("/auth/register")
def auth_register(payload: RegisterPayload):
    try:
        result = register_local_user(payload.email, payload.password, payload.name)
        return JSONResponse(status_code=201, content=result)
    except AuthError as exc:
        return _auth_error_response(exc)


@app.post("/api/auth/login")
@app.post("/auth/login")
def auth_login(payload: LoginPayload):
    try:
        result = authenticate_local_user(payload.email, payload.password)
        return JSONResponse(status_code=200, content=result)
    except AuthError as exc:
        return _auth_error_response(exc)


@app.post("/api/auth/logout")
@app.post("/auth/logout")
def auth_logout():
    return JSONResponse(
        status_code=200,
        content={"ok": True},
        headers={"Clear-Site-Data": '"cookies", "cache"'},
    )


@app.get("/api/auth/me")
@app.get("/auth/me")
def auth_me(current_user: AuthenticatedUser = Depends(get_current_user)):
    return {"user": current_user.to_dict()}


@app.get("/api/auth/msal/login")
@app.get("/auth/msal/login")
def auth_msal_login(
    request: Request,
    next_path: Optional[str] = Query(default="/login", alias="next"),
    redirect: bool = Query(default=False),
):
    default_callback = str(request.url_for("auth_msal_callback"))
    try:
        auth_url = build_msal_auth_url(default_callback, frontend_redirect=next_path)
    except AuthError as exc:
        return _auth_error_response(exc)

    if redirect:
        return RedirectResponse(url=auth_url, status_code=302)
    return {"authUrl": auth_url}


@app.get("/api/auth/msal/callback")
@app.get("/auth/msal/callback")
def auth_msal_callback(
    request: Request,
    code: Optional[str] = Query(default=None),
    state: Optional[str] = Query(default=None),
    error: Optional[str] = Query(default=None),
    error_description: Optional[str] = Query(default=None),
):
    if error:
        message = error_description or error
        return RedirectResponse(url=f"/login#error={message}", status_code=302)
    if not code:
        return JSONResponse(status_code=400, content={"error": "Missing authorization code"})

    default_callback = str(request.url_for("auth_msal_callback"))
    try:
        auth_payload, frontend_redirect = exchange_msal_code(
            code=code,
            state=state,
            default_redirect_uri=default_callback,
        )
    except AuthError as exc:
        return _auth_error_response(exc)

    token = auth_payload["access_token"]
    return RedirectResponse(url=f"{frontend_redirect}#access_token={token}", status_code=302)


@app.post("/api/auth/msal/exchange")
@app.post("/auth/msal/exchange")
def auth_msal_exchange(request: Request, payload: MsalExchangePayload):
    default_callback = str(request.url_for("auth_msal_callback"))
    try:
        result = exchange_msal_direct(
            code=payload.code,
            id_token=payload.idToken,
            redirect_uri=payload.redirectUri,
            default_redirect_uri=default_callback,
        )
        return JSONResponse(status_code=200, content=result)
    except AuthError as exc:
        return _auth_error_response(exc)


@app.get("/api/calibration")
@app.get("/calibration")
def read_calibration(current_user: AuthenticatedUser = Depends(get_current_user)):
    calibration = get_user_calibration(current_user.user_id)
    if calibration is None:
        legacy = get_focus_calibration(current_user.user_id)
        if legacy is not None:
            return {
                "user_id": legacy["user_id"],
                "calibrated": True,
                "baseline_ear": legacy["neutral_ear"],
                "baseline_pitch": legacy["neutral_pitch"],
                "baseline_yaw": legacy["neutral_yaw"],
                "ear_threshold": max(0.18, legacy["neutral_ear"] * 0.70),
                "yaw_tolerance": 20.0,
                "pitch_tolerance": 18.0,
                "updated_at": legacy["calibrated_at"],
            }
        return {
            "user_id": current_user.user_id,
            "calibrated": False,
            "baseline_ear": 0.30,
            "baseline_pitch": 0.0,
            "baseline_yaw": 0.0,
            "ear_threshold": 0.21,
            "yaw_tolerance": 20.0,
            "pitch_tolerance": 18.0,
            "updated_at": None,
        }
    return {**calibration, "calibrated": True}


@app.post("/api/calibration")
@app.post("/calibration")
def create_calibration(
    payload: CalibrationPayload,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    try:
        calibration = CalibrationRunner.from_samples(
            current_user.user_id,
            [sample.model_dump() for sample in payload.samples],
            sample_count=CALIBRATION_SAMPLE_COUNT,
        )
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**calibration, "calibrated": True}


@app.post("/api/sessions/start", status_code=201)
@app.post("/sessions/start", status_code=201, include_in_schema=False)
def start_focus_run(
    payload: Optional[FocusRunStartPayload] = None,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    task_id = payload.task_id if payload else None
    if task_id is not None:
        with database_session() as db:
            task = db.scalar(
                select(Task).where(Task.id == task_id, Task.user_id == current_user.user_id)
            )
            if task is None:
                raise HTTPException(status_code=404, detail="Task not found")

    run_id = str(uuid.uuid4())
    secret = secrets.token_urlsafe(32)
    started_at = _utc_now_iso()
    monitor = None
    try:
        monitor = FocusMonitor()
        calibration = monitor.load_calibration(current_user.user_id)
    except Exception as exc:
        if monitor is not None:
            monitor.close()
        logger.exception("Could not initialize focus monitor")
        raise HTTPException(status_code=503, detail="Focus monitor is unavailable") from exc

    now = time.monotonic()
    calibration_required = calibration is None
    run = FocusRun(
        id=run_id,
        user_id=current_user.user_id,
        task_id=task_id,
        state="CALIBRATING",
        started_at=started_at,
        hmac_secret=secret,
    )
    try:
        with database_session() as db:
            db.add(run)
            _record_event(db, run_id, current_user.user_id, "STATE_CHANGE", "IDLE->CALIBRATING")
    except Exception:
        monitor.close()
        logger.exception("Could not create focus session")
        raise HTTPException(status_code=500, detail="Could not create focus session")

    with SESSION_LOCK:
        ACTIVE_SESSIONS[run_id] = {
            "user_id": current_user.user_id,
            "monitor": monitor,
            "started_monotonic": now,
            "last_frame_monotonic": now,
            "last_telemetry_monotonic": None,
            "active_monotonic": None,
            "last_client_timestamp": None,
            "calibration_complete": not calibration_required,
            "calibration_started": not calibration_required,
            "last_frame_gray": None,
            "low_variance_frames": 0,
            "tamper_reason": None,
            "last_focus_state": "ABSENT",
        }
    return {
        **_session_response(run),
        "hmac_secret": secret,
        "heartbeat_interval_seconds": HEARTBEAT_INTERVAL_SECONDS,
    }


@app.post("/api/sessions/{run_id}/frame")
@app.post("/sessions/{run_id}/frame", include_in_schema=False)
def process_focus_frame(
    run_id: str,
    payload: FramePayload,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    runtime = ACTIVE_SESSIONS.get(run_id)
    if runtime is None or runtime["user_id"] != current_user.user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    encoded = payload.image.partition(",")[2] if "," in payload.image else payload.image
    try:
        image_bytes = base64.b64decode(encoded, validate=True)
        frame = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
    except (ValueError, cv2.error) as exc:
        raise HTTPException(status_code=400, detail="Invalid camera frame") from exc
    if frame is None or frame.size == 0:
        raise HTTPException(status_code=400, detail="Invalid camera frame")

    now = time.monotonic()
    with SESSION_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            if not _check_heartbeat(db, run, runtime, now):
                return {**_session_response(run, runtime), "focus_state": run.state}
            if run.state == "COMPLETED":
                raise HTTPException(status_code=409, detail="Focus session is completed")
            try:
                if not runtime["calibration_started"]:
                    runtime["monitor"].start_calibration(current_user.user_id, timestamp=now)
                    runtime["calibration_started"] = True
                result = runtime["monitor"].process_frame(frame, timestamp=now)
            except Exception:
                logger.exception("Focus monitor failed while processing a frame")
                raise HTTPException(status_code=500, detail="Focus monitor failed to process frame")

            if result.calibration is not None:
                runtime["calibration_complete"] = True
            if (
                run.state == "CALIBRATING"
                and now - runtime["started_monotonic"] >= CALIBRATION_SECONDS
                and runtime["calibration_complete"]
            ):
                _activate_focus_run(db, run, runtime, now)

            gray_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            variance = float(gray_frame.var())
            if run.state == "ACTIVE":
                previous_gray = runtime.get("last_frame_gray")
                repeated_frame = (
                    previous_gray is not None
                    and float(cv2.absdiff(gray_frame, previous_gray).mean()) <= FROZEN_FRAME_DELTA
                )
                runtime["low_variance_frames"] = (
                    runtime["low_variance_frames"] + 1
                    if variance <= FROZEN_FRAME_VARIANCE or repeated_frame
                    else 0
                )
                if runtime["low_variance_frames"] >= FROZEN_FRAME_LIMIT:
                    _mark_tampered(db, run, runtime, "frozen_or_covered_camera")

            runtime["last_frame_gray"] = gray_frame
            if run.state == "ACTIVE":
                run.frame_count += 1
                if result.state is FocusState.FOCUSED:
                    run.focused_frame_count += 1
                if (
                    result.state is FocusState.DISTRACTED
                    and runtime["last_focus_state"] != FocusState.DISTRACTED.value
                ):
                    run.distraction_count += 1
            runtime["last_focus_state"] = result.state.value
            run.last_heartbeat_at = _utc_now_iso()
            runtime["last_frame_monotonic"] = now

            ear_values = [value for value in (result.ear_left, result.ear_right) if value is not None]
            ear_average = sum(ear_values) / len(ear_values) if ear_values else None
            response = {
                **_session_response(run, runtime),
                "focus_state": "TAMPERED" if run.state == "TAMPERED" else result.state.value,
                "ear_average": ear_average,
                "frame_variance": variance,
            }
            focus_buffer = getattr(runtime["monitor"], "buffer", None)
            if run.state == "ACTIVE" and focus_buffer is not None:
                metrics = focus_buffer.get_window_metrics()
                response["focus_score"] = metrics["focus_ratio"] * 100.0
                response["ear_average"] = metrics["average_ear"]
            return response


@app.post("/api/sessions/{run_id}/telemetry")
@app.post("/sessions/{run_id}/telemetry", include_in_schema=False)
def accept_focus_telemetry(
    run_id: str,
    payload: TelemetryPayload,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    runtime = ACTIVE_SESSIONS.get(run_id)
    if runtime is None or runtime["user_id"] != current_user.user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    now = time.monotonic()
    rejection: Optional[tuple[int, str]] = None
    response = None
    with SESSION_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            signature = hmac.new(
                (run.hmac_secret or "").encode("utf-8"),
                telemetry_signing_bytes(payload),
                hashlib.sha256,
            ).hexdigest()
            try:
                supplied_signature = bytes.fromhex(payload.signature)
            except ValueError:
                supplied_signature = b""
            valid_signature = hmac.compare_digest(
                bytes.fromhex(signature),
                supplied_signature,
            )
            if run.state == "TAMPERED":
                rejection = (403, "Focus session is tampered")
            elif run.state == "COMPLETED":
                rejection = (403, "Focus session is completed")
            elif payload.session_id != run_id:
                _mark_tampered(db, run, runtime, "invalid_telemetry_session")
                rejection = (403, "Telemetry session ID does not match")
            elif not valid_signature:
                _mark_tampered(db, run, runtime, "invalid_telemetry_signature")
                rejection = (403, "Invalid telemetry signature")
            elif not all(
                math.isfinite(value)
                for value in (
                    payload.avg_ear,
                    payload.focused_seconds,
                    payload.distracted_seconds,
                    payload.drowsy_seconds,
                    payload.absent_seconds,
                )
            ):
                rejection = (422, "Invalid focus telemetry metrics")
            elif not SessionGuard.validate_sequence(db, run, runtime, payload):
                reason = runtime.get("tamper_reason", "invalid_telemetry_sequence")
                rejection = (403, f"Invalid telemetry packet: {reason}")
            elif payload.tamper_flags:
                _mark_tampered(db, run, runtime, "client_reported_tampering")
                rejection = (403, "Telemetry reported tampering")
            elif sum(
                (
                    payload.focused_seconds,
                    payload.distracted_seconds,
                    payload.drowsy_seconds,
                    payload.absent_seconds,
                )
            ) > HEARTBEAT_TIMEOUT_SECONDS:
                _mark_tampered(db, run, runtime, "invalid_telemetry_duration")
                rejection = (403, "Telemetry duration exceeds the heartbeat interval")
            elif not _check_heartbeat(db, run, runtime, now):
                rejection = (403, "Focus session heartbeat timed out")
            else:
                if (
                    now - runtime["started_monotonic"] >= CALIBRATION_SECONDS
                    and runtime["calibration_complete"]
                    and run.state == "CALIBRATING"
                ):
                    _activate_focus_run(db, run, runtime, now)
                if run.state != "ACTIVE":
                    rejection = (409, "Focus session is still calibrating")

                if run.state == "ACTIVE":
                    run.sequence = payload.seq
                    run.focused_seconds += payload.focused_seconds
                    run.distracted_seconds += payload.distracted_seconds
                    run.drowsy_seconds += payload.drowsy_seconds
                    run.absent_seconds += payload.absent_seconds
                    total_seconds = (
                        run.focused_seconds
                        + run.distracted_seconds
                        + run.drowsy_seconds
                        + run.absent_seconds
                    )
                    run.focus_score = (
                        100.0 * run.focused_seconds / total_seconds if total_seconds else 0.0
                    )
                    batch_seconds = sum(
                        (
                            payload.focused_seconds,
                            payload.distracted_seconds,
                            payload.drowsy_seconds,
                            payload.absent_seconds,
                        )
                    )
                    previous_seconds = total_seconds - batch_seconds
                    if total_seconds:
                        run.ear_average = (
                            payload.avg_ear
                            if previous_seconds == 0
                            else (
                                run.ear_average * previous_seconds
                                + payload.avg_ear * batch_seconds
                            )
                            / total_seconds
                        )
                    run.last_heartbeat_at = _utc_now_iso()
                    runtime["last_telemetry_monotonic"] = now
                    runtime["last_client_timestamp"] = payload.timestamp
                    latest_state = runtime.get("last_focus_state", "ABSENT")
                    db.add(
                        FocusTelemetry(
                            user_id=current_user.user_id,
                            run_id=run_id,
                            sequence=payload.seq,
                            focus_score=run.focus_score,
                            ear_average=payload.avg_ear,
                            distraction_count=run.distraction_count,
                            state=latest_state,
                            received_at=run.last_heartbeat_at,
                            timestamp=payload.timestamp,
                            focused_seconds=payload.focused_seconds,
                            distracted_seconds=payload.distracted_seconds,
                            drowsy_seconds=payload.drowsy_seconds,
                            absent_seconds=payload.absent_seconds,
                            tamper_flags=json.dumps(payload.tamper_flags),
                        )
                    )
                    response = _session_response(run, runtime)
    if rejection:
        raise HTTPException(status_code=rejection[0], detail=rejection[1])
    return response


@app.get("/api/sessions")
@app.get("/sessions", include_in_schema=False)
def list_focus_runs(
    from_date: Optional[str] = Query(default=None, alias="from"),
    to_date: Optional[str] = Query(default=None, alias="to"),
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    for label, value in (("from", from_date), ("to", to_date)):
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"{label} must be in YYYY-MM-DD format",
                ) from exc

    with database_session() as db:
        query = select(FocusSession).where(FocusSession.user_id == current_user.user_id)
        if from_date:
            query = query.where(func.date(FocusSession.ended_at) >= from_date)
        if to_date:
            query = query.where(func.date(FocusSession.ended_at) <= to_date)
        rows = db.scalars(query.order_by(FocusSession.id.desc()).limit(100)).all()
        sessions = [
            {
                column.name: getattr(row, column.name)
                for column in row.__table__.columns
            }
            for row in rows
        ]
    session_count = len(rows)
    return {
        "sessions": sessions,
        "summary": {
            "total_sessions": session_count,
            "total_session_ms": sum(row.session_ms for row in rows),
            "total_focus_ms": sum(row.focus_ms for row in rows),
            "avg_focus_rate": (
                sum(row.focus_rate for row in rows) / session_count if session_count else 0.0
            ),
            "total_distractions": sum(row.distraction_count for row in rows),
        },
    }


@app.get("/api/sessions/{run_id}")
@app.get("/sessions/{run_id}", include_in_schema=False)
def get_focus_run(
    run_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    runtime = ACTIVE_SESSIONS.get(run_id)
    if runtime is not None and runtime["user_id"] != current_user.user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    with SESSION_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            if runtime is not None:
                _check_heartbeat(db, run, runtime, time.monotonic())
            events = db.query(FocusSessionEvent).filter_by(
                user_id=current_user.user_id, run_id=run_id
            ).order_by(FocusSessionEvent.id).all()
            response = _session_response(run, runtime)
            response["events"] = [
                {
                    "event_type": event.event_type,
                    "details": event.details,
                    "occurred_at": event.occurred_at,
                }
                for event in events
            ]
            return response


@app.post("/api/sessions/{run_id}/pause")
def pause_focus_run(
    run_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    with database_session() as db:
        _owned_run(db, run_id, current_user.user_id)
    raise HTTPException(status_code=409, detail="Pause is unavailable for integrity-protected sessions")


@app.post("/api/sessions/{run_id}/resume")
def resume_focus_run(
    run_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    with database_session() as db:
        _owned_run(db, run_id, current_user.user_id)
    raise HTTPException(status_code=409, detail="Resume is unavailable for integrity-protected sessions")


@app.post("/api/sessions/{run_id}/complete")
@app.post("/sessions/{run_id}/complete", include_in_schema=False)
def complete_focus_run(
    run_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    runtime = ACTIVE_SESSIONS.get(run_id)
    if runtime is not None and runtime["user_id"] != current_user.user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    with SESSION_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            saved_session = db.scalar(
                select(FocusSession).where(
                    FocusSession.client_session_id == run_id,
                    FocusSession.user_id == current_user.user_id,
                )
            )
            if run.ended_at and saved_session is not None:
                result = _session_response(run, runtime)
                result.update(
                    {
                        "session_ms": saved_session.session_ms,
                        "focus_ms": saved_session.focus_ms,
                        "focus_rate": saved_session.focus_rate,
                    }
                )
            else:
                if runtime is not None:
                    _check_heartbeat(db, run, runtime, time.monotonic())
                ended_at = _utc_now_iso()
                session_ms = max(
                    0,
                    int(
                        (
                            datetime.fromisoformat(ended_at)
                            - datetime.fromisoformat(run.started_at)
                        ).total_seconds()
                        * 1000
                    ),
                )
                monitored_seconds = (
                    run.focused_seconds
                    + run.distracted_seconds
                    + run.drowsy_seconds
                    + run.absent_seconds
                )
                if monitored_seconds:
                    focus_rate = 100.0 * run.focused_seconds / monitored_seconds
                    run.focus_score = focus_rate
                else:
                    focus_rate = (
                        100.0 * run.focused_frame_count / run.frame_count
                        if run.frame_count
                        else 0.0
                    )
                focus_ms = min(session_ms, round(session_ms * focus_rate / 100.0))
                saved_session = FocusSession(
                    user_id=current_user.user_id,
                    task_id=run.task_id,
                    client_session_id=run_id,
                    started_at=run.started_at,
                    ended_at=ended_at,
                    session_ms=session_ms,
                    focus_ms=focus_ms,
                    focus_rate=focus_rate,
                    distraction_count=run.distraction_count,
                    final_state="TAMPERED" if run.state == "TAMPERED" else "COMPLETED",
                    created_at=ended_at,
                )
                db.add(saved_session)
                run.ended_at = ended_at
                if run.state != "TAMPERED":
                    _transition(db, run, "COMPLETED")
                result = _session_response(run, runtime)
                result.update(
                    {
                        "session_ms": session_ms,
                        "focus_ms": focus_ms,
                        "focus_rate": focus_rate,
                    }
                )
    if runtime is not None:
        runtime["monitor"].close()
    ACTIVE_SESSIONS.pop(run_id, None)
    with SESSION_SUMMARY_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            result["summary"] = _get_or_create_session_summary(db, run)
    return result


@app.get("/api/sessions/{run_id}/summary")
@app.get("/sessions/{run_id}/summary", include_in_schema=False)
def get_focus_session_summary(
    run_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    with SESSION_SUMMARY_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            if not run.ended_at:
                raise HTTPException(
                    status_code=409,
                    detail="Session summary is not available until completion",
                )
            return _get_or_create_session_summary(db, run)


app.add_api_route("/health", _health_response, methods=["GET"])
app.add_api_route("/api/health", _health_response, methods=["GET"])
app.mount("/", WSGIMiddleware(flask_app))
