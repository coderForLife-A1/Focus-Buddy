import base64
import hashlib
import hmac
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
from pydantic import BaseModel, Field
from sqlalchemy import func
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
    check_database,
    database_session,
    get_focus_calibration,
    get_user_calibration,
    initialize_database,
)
from api.focus_monitor import FocusMonitor, FocusState
from api.index import app as flask_app


logger = logging.getLogger(__name__)

CALIBRATION_SECONDS = 5.0
HEARTBEAT_TIMEOUT_SECONDS = 12.0
FROZEN_FRAME_VARIANCE = 0.1
FROZEN_FRAME_LIMIT = 8
FROZEN_FRAME_DELTA = 0.1
SESSION_LOCK = threading.RLock()
ACTIVE_SESSIONS: Dict[str, dict] = {}
ALLOWED_SESSION_TRANSITIONS = {
    "IDLE": {"CALIBRATING"},
    "CALIBRATING": {"ACTIVE", "TAMPERED", "PAUSED", "COMPLETED"},
    "ACTIVE": {"TAMPERED", "PAUSED", "COMPLETED"},
    "TAMPERED": {"COMPLETED"},
    "PAUSED": {"ACTIVE", "TAMPERED", "COMPLETED"},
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


class TelemetryPayload(BaseModel):
    sequence: int
    focus_score: float
    ear_average: float
    distraction_count: int
    state: str
    signature: str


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
    canonical = (
        f"{payload.sequence}|{payload.focus_score:.2f}|{payload.ear_average:.5f}|"
        f"{payload.distraction_count}|{payload.state}"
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


def _transition(db, run: FocusRun, next_state: str, details: Optional[str] = None):
    if run.state == next_state:
        return
    previous_state = run.state
    if next_state not in ALLOWED_SESSION_TRANSITIONS.get(previous_state, set()):
        raise RuntimeError(f"Invalid focus session transition: {previous_state}->{next_state}")
    run.state = next_state
    _record_event(db, run.id, run.user_id, "STATE_CHANGE", f"{previous_state}->{next_state}" + (
        f": {details}" if details else ""
    ))


def _mark_tampered(db, run: FocusRun, runtime: dict, reason: str):
    if run.state == "COMPLETED":
        return
    if run.state != "TAMPERED":
        _transition(db, run, "TAMPERED", reason)
        _record_event(db, run.id, run.user_id, "TAMPERED", reason)
    runtime["tamper_reason"] = reason


def _owned_run(db, run_id: str, user_id: str) -> FocusRun:
    run = db.get(FocusRun, run_id)
    if run is None or run.user_id != user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    return run


def _check_heartbeat(db, run: FocusRun, runtime: dict, now: float) -> bool:
    last_frame = runtime.get("last_frame_monotonic", runtime["started_monotonic"])
    if run.state == "ACTIVE" and now - last_frame > HEARTBEAT_TIMEOUT_SECONDS:
        _mark_tampered(db, run, runtime, "heartbeat_timeout")
        return False
    return run.state not in {"TAMPERED", "COMPLETED"}


def _session_response(run: FocusRun, runtime: Optional[dict] = None) -> dict:
    return {
        "session_id": run.id,
        "state": run.state,
        "started_at": run.started_at,
        "ended_at": run.ended_at,
        "focus_score": run.focus_score,
        "ear_average": run.ear_average,
        "distraction_count": run.distraction_count,
        "frame_count": run.frame_count,
        "tamper_reason": (runtime or {}).get("tamper_reason"),
    }


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        initialize_database()
    except Exception:
        logger.exception("SQLite initialization failed")
    yield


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
def start_focus_run(current_user: AuthenticatedUser = Depends(get_current_user)):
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
        state="CALIBRATING",
        started_at=started_at,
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
            "secret": secret,
            "monitor": monitor,
            "started_monotonic": now,
            "last_frame_monotonic": now,
            "calibration_complete": not calibration_required,
            "calibration_started": not calibration_required,
            "last_frame_gray": None,
            "low_variance_frames": 0,
            "tamper_reason": None,
        }
    return {
        **_session_response(run),
        "secret": secret,
        "heartbeat_interval_seconds": 5,
    }


@app.post("/api/sessions/{run_id}/frame")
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
                return {**_session_response(run, runtime), "focus_state": "ABSENT"}
            if run.state == "PAUSED":
                raise HTTPException(status_code=409, detail="Focus session is paused")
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
                _transition(db, run, "ACTIVE")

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
            run.frame_count += 1
            if result.state is FocusState.FOCUSED:
                run.focused_frame_count += 1
            run.last_heartbeat_at = _utc_now_iso()
            runtime["last_frame_monotonic"] = now

            ear_values = [value for value in (result.ear_left, result.ear_right) if value is not None]
            ear_average = sum(ear_values) / len(ear_values) if ear_values else None
            return {
                **_session_response(run, runtime),
                "focus_state": result.state.value,
                "ear_average": ear_average,
                "frame_variance": variance,
            }


@app.post("/api/sessions/{run_id}/telemetry")
def accept_focus_telemetry(
    run_id: str,
    payload: TelemetryPayload,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    runtime = ACTIVE_SESSIONS.get(run_id)
    if runtime is None or runtime["user_id"] != current_user.user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    if (
        not math.isfinite(payload.focus_score)
        or not 0 <= payload.focus_score <= 100
        or not math.isfinite(payload.ear_average)
        or not 0 <= payload.ear_average <= 1
        or payload.distraction_count < 0
        or payload.state not in {state.value for state in FocusState}
    ):
        raise HTTPException(status_code=422, detail="Invalid focus telemetry metrics")

    signature = hmac.new(
        runtime["secret"].encode("utf-8"),
        telemetry_signing_bytes(payload),
        hashlib.sha256,
    ).hexdigest()
    now = time.monotonic()
    rejection: Optional[tuple[int, str]] = None
    response = None
    with SESSION_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            if not hmac.compare_digest(signature, payload.signature.lower()):
                _mark_tampered(db, run, runtime, "invalid_telemetry_signature")
                rejection = (401, "Invalid telemetry signature")
            elif payload.sequence != run.sequence + 1:
                _mark_tampered(db, run, runtime, "invalid_telemetry_sequence")
                rejection = (409, "Telemetry sequence is not monotonic")
            elif not _check_heartbeat(db, run, runtime, now):
                rejection = (409, "Focus session is tampered or completed")
            elif run.state == "PAUSED":
                rejection = (409, "Focus session is paused")
            else:
                if (
                    now - runtime["started_monotonic"] >= CALIBRATION_SECONDS
                    and runtime["calibration_complete"]
                    and run.state == "CALIBRATING"
                ):
                    _transition(db, run, "ACTIVE")

                run.sequence = payload.sequence
                run.focus_score = payload.focus_score
                run.ear_average = payload.ear_average
                run.distraction_count += payload.distraction_count
                run.last_heartbeat_at = _utc_now_iso()
                db.add(
                    FocusTelemetry(
                        user_id=current_user.user_id,
                        run_id=run_id,
                        sequence=payload.sequence,
                        focus_score=payload.focus_score,
                        ear_average=payload.ear_average,
                        distraction_count=payload.distraction_count,
                        state=payload.state,
                        received_at=run.last_heartbeat_at,
                    )
                )
                response = _session_response(run, runtime)
    if rejection:
        raise HTTPException(status_code=rejection[0], detail=rejection[1])
    return response


@app.get("/api/sessions/{run_id}")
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
    runtime = ACTIVE_SESSIONS.get(run_id)
    if runtime is None or runtime["user_id"] != current_user.user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    heartbeat_expired = False
    with SESSION_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            heartbeat_expired = not _check_heartbeat(db, run, runtime, time.monotonic())
            if not heartbeat_expired and run.state != "ACTIVE":
                raise HTTPException(status_code=409, detail="Focus session cannot be paused")
            if not heartbeat_expired:
                _transition(db, run, "PAUSED")
                runtime["last_frame_monotonic"] = time.monotonic()
                response = _session_response(run, runtime)
    if heartbeat_expired:
        raise HTTPException(status_code=409, detail="Focus session heartbeat timed out")
    return response


@app.post("/api/sessions/{run_id}/resume")
def resume_focus_run(
    run_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    runtime = ACTIVE_SESSIONS.get(run_id)
    if runtime is None or runtime["user_id"] != current_user.user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    with SESSION_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            if run.state != "PAUSED":
                raise HTTPException(status_code=409, detail="Focus session is not paused")
            _transition(db, run, "ACTIVE")
            runtime["last_frame_monotonic"] = time.monotonic()
            return _session_response(run, runtime)


@app.post("/api/sessions/{run_id}/complete")
def complete_focus_run(
    run_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    runtime = ACTIVE_SESSIONS.get(run_id)
    if runtime is None or runtime["user_id"] != current_user.user_id:
        raise HTTPException(status_code=404, detail="Focus session not found")
    with SESSION_LOCK:
        with database_session() as db:
            run = _owned_run(db, run_id, current_user.user_id)
            if run.state == "COMPLETED":
                return _session_response(run, runtime)
            _check_heartbeat(db, run, runtime, time.monotonic())
            ended_at = _utc_now_iso()
            session_ms = max(
                0,
                int((datetime.fromisoformat(ended_at) - datetime.fromisoformat(run.started_at)).total_seconds() * 1000),
            )
            telemetry_count = db.query(FocusTelemetry).filter_by(run_id=run_id).count()
            if telemetry_count:
                mean_focus_score, mean_ear_average = db.query(
                    func.avg(FocusTelemetry.focus_score),
                    func.avg(FocusTelemetry.ear_average),
                ).filter_by(
                    run_id=run_id,
                    user_id=current_user.user_id,
                ).one()
                focus_rate = min(100.0, max(0.0, float(mean_focus_score or 0.0)))
                run.focus_score = focus_rate
                run.ear_average = float(mean_ear_average or 0.0)
            else:
                focus_rate = (
                    100.0 * run.focused_frame_count / run.frame_count if run.frame_count else 0.0
                )
            focus_ms = min(session_ms, round(session_ms * focus_rate / 100.0))
            saved_session = FocusSession(
                user_id=current_user.user_id,
                client_session_id=run_id,
                started_at=run.started_at,
                ended_at=ended_at,
                session_ms=session_ms,
                focus_ms=focus_ms,
                focus_rate=focus_rate,
                distraction_count=run.distraction_count,
                created_at=ended_at,
            )
            db.add(saved_session)
            run.ended_at = ended_at
            _transition(db, run, "COMPLETED")
            result = _session_response(run, runtime)
            result.update(
                {
                    "session_ms": session_ms,
                    "focus_ms": focus_ms,
                    "focus_rate": focus_rate,
                }
            )
        runtime["monitor"].close()
        ACTIVE_SESSIONS.pop(run_id, None)
        return result


app.add_api_route("/health", _health_response, methods=["GET"])
app.add_api_route("/api/health", _health_response, methods=["GET"])
app.mount("/", WSGIMiddleware(flask_app))
