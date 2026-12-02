import logging
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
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
from api.database import check_database, initialize_database
from api.index import app as flask_app


logger = logging.getLogger(__name__)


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


app.add_api_route("/health", _health_response, methods=["GET"])
app.add_api_route("/api/health", _health_response, methods=["GET"])
app.mount("/", WSGIMiddleware(flask_app))
