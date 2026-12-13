import base64
import json
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import jwt
from dotenv import load_dotenv
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from passlib.context import CryptContext
from sqlalchemy import select

from api.database import User, database_session, ensure_user

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

load_dotenv()
load_dotenv(Path(__file__).resolve().parent / ".env")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PLACEHOLDER_VALUES = {
    "",
    "dev-secret-change-me",
    "your-random-flask-secret",
    "your-jwt-secret",
    "your-msal-client-id",
    "your-msal-client-secret",
    "change-me",
    "secret",
}
_SECRET_FILE = Path(__file__).resolve().parent / ".secrets"
_CACHED_SECRET: Optional[str] = None
_JWKS_CLIENTS: Dict[str, jwt.PyJWKClient] = {}

http_bearer = HTTPBearer(auto_error=False)


class AuthError(Exception):
    def __init__(self, message: str, status_code: int = 401):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: str
    email: Optional[str] = None
    name: Optional[str] = None
    provider: str = "local"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.user_id,
            "email": self.email,
            "name": self.name,
            "provider": self.provider,
        }


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clean_env(name: str) -> str:
    value = str(os.getenv(name) or "").strip()
    if value.lower() in _PLACEHOLDER_VALUES:
        return ""
    return value


def get_jwt_issuer() -> str:
    return str(os.getenv("JWT_ISSUER") or "focusbuddy-api").strip() or "focusbuddy-api"


def get_jwt_ttl_seconds() -> int:
    raw = str(os.getenv("JWT_EXPIRES_SECONDS") or "43200").strip()
    try:
        parsed = int(raw)
        return max(300, min(604800, parsed))
    except ValueError:
        return 43200


def get_jwt_secret() -> str:
    global _CACHED_SECRET

    for env_name in ("JWT_SECRET_KEY", "JWT_SECRET", "FLASK_SECRET_KEY", "SESSION_SECRET"):
        candidate = _clean_env(env_name)
        if candidate:
            return candidate

    if _CACHED_SECRET:
        return _CACHED_SECRET

    if _SECRET_FILE.exists():
        stored = _SECRET_FILE.read_text(encoding="utf-8").strip()
        if stored and stored.lower() not in _PLACEHOLDER_VALUES:
            _CACHED_SECRET = stored
            return _CACHED_SECRET

    generated = secrets.token_urlsafe(48)
    _SECRET_FILE.write_text(generated, encoding="utf-8")
    try:
        os.chmod(_SECRET_FILE, 0o600)
    except OSError:
        pass
    _CACHED_SECRET = generated
    return _CACHED_SECRET


def get_msal_settings() -> Dict[str, str]:
    client_id = _clean_env("MSAL_CLIENT_ID") or _clean_env("AZURE_CLIENT_ID")
    client_secret = _clean_env("MSAL_CLIENT_SECRET") or _clean_env("AZURE_CLIENT_SECRET")
    tenant_id = _clean_env("MSAL_TENANT_ID") or _clean_env("AZURE_TENANT_ID") or "common"
    redirect_uri = _clean_env("MSAL_REDIRECT_URI") or _clean_env("AZURE_REDIRECT_URI")
    return {
        "client_id": client_id,
        "client_secret": client_secret,
        "tenant_id": tenant_id,
        "redirect_uri": redirect_uri,
    }


def is_msal_configured() -> bool:
    settings = get_msal_settings()
    return bool(settings["client_id"] and settings["client_secret"])


def get_auth_config() -> Dict[str, Any]:
    return {
        "localAuthEnabled": True,
        "msalEnabled": is_msal_configured(),
    }


def create_access_token(
    user: User | AuthenticatedUser,
    *,
    expires_seconds: Optional[int] = None,
) -> Tuple[str, int]:
    now = int(time.time())
    ttl = expires_seconds if expires_seconds is not None else get_jwt_ttl_seconds()
    user_id = user.user_id if isinstance(user, AuthenticatedUser) else user.id
    provider = user.provider if isinstance(user, AuthenticatedUser) else (user.auth_provider or "local")

    payload: Dict[str, Any] = {
        "sub": user_id,
        "email": user.email,
        "name": user.name,
        "provider": provider,
        "type": "access",
        "iss": get_jwt_issuer(),
        "iat": now,
        "exp": now + ttl,
    }
    token = jwt.encode(payload, get_jwt_secret(), algorithm="HS256")
    return token, ttl


def _get_jwks_client(jwks_uri: str) -> jwt.PyJWKClient:
    client = _JWKS_CLIENTS.get(jwks_uri)
    if client is None:
        client = jwt.PyJWKClient(jwks_uri)
        _JWKS_CLIENTS[jwks_uri] = client
    return client


def _read_jwt_claims_unverified(token: str) -> Dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("Malformed authorization token")
    payload_segment = parts[1]
    padding = "=" * (-len(payload_segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode((payload_segment + padding).encode("ascii"))
        parsed = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuthError("Malformed authorization token") from exc
    if not isinstance(parsed, dict):
        raise AuthError("Malformed authorization token")
    return parsed


def _verify_microsoft_jwt(token: str) -> AuthenticatedUser:
    settings = get_msal_settings()
    client_id = settings["client_id"]
    tenant_id = settings["tenant_id"]
    if not client_id:
        raise AuthError("Microsoft OAuth2 is not configured", 401)

    unverified_claims = _read_jwt_claims_unverified(token)

    issuer = str(unverified_claims.get("iss") or "")
    if not (
        issuer.startswith("https://login.microsoftonline.com/")
        or issuer.startswith("https://sts.windows.net/")
    ):
        raise AuthError("Invalid authorization token")

    token_tenant = str(unverified_claims.get("tid") or tenant_id or "common").strip()
    if not re.fullmatch(r"[a-zA-Z0-9-]+", token_tenant):
        raise AuthError("Invalid token tenant")
    if tenant_id != "common" and token_tenant != tenant_id:
        raise AuthError("Token tenant mismatch")

    jwks_uri = f"https://login.microsoftonline.com/{token_tenant}/discovery/v2.0/keys"
    try:
        signing_key = _get_jwks_client(jwks_uri).get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            audience=client_id,
            options={
                "require": ["exp", "sub", "iss"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_aud": True,
                "verify_iss": True,
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Token has expired") from exc
    except jwt.PyJWTError as exc:
        raise AuthError("Invalid authorization token") from exc

    verified_issuer = str(claims.get("iss") or "")
    if verified_issuer not in {
        f"https://login.microsoftonline.com/{token_tenant}/v2.0",
        f"https://sts.windows.net/{token_tenant}/",
    }:
        raise AuthError("Invalid token issuer")

    subject = str(claims.get("oid") or claims.get("sub") or "").strip()
    if not subject:
        raise AuthError("Token subject is missing")

    email = str(
        claims.get("email")
        or claims.get("preferred_username")
        or claims.get("upn")
        or ""
    ).strip().lower() or None
    name = str(claims.get("name") or "").strip() or None
    user_id = f"msal:{subject}"
    ensure_user(user_id, email=email, name=name, auth_provider="microsoft")
    return AuthenticatedUser(user_id=user_id, email=email, name=name, provider="microsoft")


def verify_access_token(token: str) -> AuthenticatedUser:
    raw = str(token or "").strip()
    if not raw or raw.count(".") != 2:
        raise AuthError("Missing or malformed authorization token")

    try:
        claims = jwt.decode(
            raw,
            get_jwt_secret(),
            algorithms=["HS256"],
            issuer=get_jwt_issuer(),
            options={
                "require": ["exp", "iat", "sub"],
                "verify_signature": True,
                "verify_exp": True,
                "verify_iat": True,
                "verify_iss": True,
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Token has expired") from exc
    except jwt.InvalidTokenError as local_exc:
        if is_msal_configured():
            try:
                header = jwt.get_unverified_header(raw)
                if str(header.get("alg") or "").upper() == "RS256":
                    return _verify_microsoft_jwt(raw)
            except AuthError:
                raise
            except jwt.PyJWTError:
                pass
        raise AuthError("Invalid authorization token") from local_exc

    if claims.get("type") != "access":
        raise AuthError("Invalid token type")

    user_id = str(claims.get("sub") or "").strip()
    if not user_id:
        raise AuthError("Token subject is missing")

    email = str(claims.get("email") or "").strip().lower() or None
    name = str(claims.get("name") or "").strip() or None
    provider = str(claims.get("provider") or "local").strip() or "local"

    user = ensure_user(user_id, email=email, name=name, auth_provider=provider)
    return AuthenticatedUser(
        user_id=user.id,
        email=user.email or email,
        name=user.name or name,
        provider=user.auth_provider or provider,
    )


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(http_bearer),
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed authorization token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return verify_access_token(credentials.credentials.strip())
    except AuthError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.message,
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc


async def get_current_user_id(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> str:
    return current_user.user_id


def _normalize_email(raw_email: Any) -> str:
    email = str(raw_email or "").strip().lower()
    if not email or not _EMAIL_RE.fullmatch(email):
        raise AuthError("A valid email address is required", status_code=400)
    return email


def register_local_user(email: Any, password: Any, name: Any = None) -> Dict[str, Any]:
    normalized_email = _normalize_email(email)
    raw_password = str(password or "")
    if len(raw_password) < 8:
        raise AuthError("Password must be at least 8 characters long", status_code=400)

    display_name = str(name or "").strip() or None
    now_iso = _utc_now_iso()

    with database_session() as db:
        existing = db.scalar(select(User).where(User.email == normalized_email).limit(1))
        if existing is not None:
            raise AuthError("An account with this email already exists", status_code=409)

        user = User(
            id=str(uuid.uuid4()),
            email=normalized_email,
            name=display_name or normalized_email.split("@")[0],
            password_hash=_pwd_context.hash(raw_password),
            auth_provider="local",
            created_at=now_iso,
            updated_at=now_iso,
        )
        db.add(user)
        db.flush()
        auth_user = AuthenticatedUser(
            user_id=user.id,
            email=user.email,
            name=user.name,
            provider=user.auth_provider,
        )

    token, expires_in = create_access_token(auth_user)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": auth_user.to_dict(),
    }


def authenticate_local_user(email: Any, password: Any) -> Dict[str, Any]:
    normalized_email = _normalize_email(email)
    raw_password = str(password or "")
    if not raw_password:
        raise AuthError("Email and password are required", status_code=400)

    with database_session() as db:
        user = db.scalar(select(User).where(User.email == normalized_email).limit(1))
        if user is None or not user.password_hash:
            raise AuthError("Invalid email or password", status_code=401)
        try:
            password_valid = _pwd_context.verify(raw_password, user.password_hash)
        except ValueError:
            password_valid = False
        if not password_valid:
            raise AuthError("Invalid email or password", status_code=401)

        auth_user = AuthenticatedUser(
            user_id=user.id,
            email=user.email,
            name=user.name,
            provider=user.auth_provider or "local",
        )

    token, expires_in = create_access_token(auth_user)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": auth_user.to_dict(),
    }


def _build_msal_client():
    import msal

    settings = get_msal_settings()
    if not settings["client_id"] or not settings["client_secret"]:
        raise AuthError("Microsoft OAuth2 is not configured", status_code=503)

    authority = f"https://login.microsoftonline.com/{settings['tenant_id']}"
    return (
        msal.ConfidentialClientApplication(
            settings["client_id"],
            authority=authority,
            client_credential=settings["client_secret"],
        ),
        settings,
    )


def _sanitize_frontend_redirect(raw_redirect: Optional[str]) -> str:
    candidate = str(raw_redirect or "").strip()
    if candidate.startswith("/") and not candidate.startswith("//"):
        return candidate
    return "/login"


def build_msal_auth_url(default_redirect_uri: str, frontend_redirect: Optional[str] = None) -> str:
    msal_app, settings = _build_msal_client()
    redirect_uri = settings["redirect_uri"] or default_redirect_uri
    now = int(time.time())
    state_payload = {
        "type": "msal_state",
        "nonce": secrets.token_urlsafe(16),
        "redirect_uri": redirect_uri,
        "frontend_redirect": _sanitize_frontend_redirect(frontend_redirect),
        "iss": get_jwt_issuer(),
        "iat": now,
        "exp": now + 600,
    }
    state_token = jwt.encode(state_payload, get_jwt_secret(), algorithm="HS256")
    return msal_app.get_authorization_request_url(
        scopes=["User.Read"],
        state=state_token,
        redirect_uri=redirect_uri,
    )


def _upsert_microsoft_user(claims: Dict[str, Any]) -> AuthenticatedUser:
    subject = str(claims.get("oid") or claims.get("sub") or "").strip()
    if not subject:
        raise AuthError("Microsoft account claims did not include a subject identifier", status_code=401)

    email = str(
        claims.get("email")
        or claims.get("preferred_username")
        or claims.get("upn")
        or ""
    ).strip().lower() or None
    name = str(claims.get("name") or "").strip() or (email.split("@")[0] if email else "Microsoft User")
    now_iso = _utc_now_iso()

    with database_session() as db:
        user = db.get(User, f"msal:{subject}")
        if user is None and email:
            user = db.scalar(select(User).where(User.email == email).limit(1))
        if user is None:
            user = User(
                id=f"msal:{subject}",
                email=email,
                name=name,
                auth_provider="microsoft",
                created_at=now_iso,
                updated_at=now_iso,
            )
            db.add(user)
        else:
            if email and not user.email:
                user.email = email
            if name:
                user.name = name
            user.updated_at = now_iso
        db.flush()
        return AuthenticatedUser(
            user_id=user.id,
            email=user.email,
            name=user.name,
            provider=user.auth_provider or "microsoft",
        )


def exchange_msal_code(code: str, state: Optional[str], default_redirect_uri: str) -> Tuple[Dict[str, Any], str]:
    msal_app, settings = _build_msal_client()
    redirect_uri = settings["redirect_uri"] or default_redirect_uri
    frontend_redirect = "/login"

    if state:
        try:
            state_claims = jwt.decode(
                state,
                get_jwt_secret(),
                algorithms=["HS256"],
                issuer=get_jwt_issuer(),
                options={"require": ["exp", "type"], "verify_signature": True, "verify_exp": True},
            )
        except jwt.PyJWTError as exc:
            raise AuthError("Invalid or expired OAuth state", status_code=400) from exc
        if state_claims.get("type") != "msal_state":
            raise AuthError("Invalid OAuth state token", status_code=400)
        redirect_uri = str(state_claims.get("redirect_uri") or redirect_uri)
        frontend_redirect = _sanitize_frontend_redirect(state_claims.get("frontend_redirect"))

    result = msal_app.acquire_token_by_authorization_code(
        code,
        scopes=["User.Read"],
        redirect_uri=redirect_uri,
    )
    if not isinstance(result, dict) or result.get("error"):
        error_desc = (
            (result.get("error_description") or result.get("error"))
            if isinstance(result, dict)
            else "Microsoft token exchange failed"
        )
        raise AuthError(str(error_desc), status_code=401)

    claims = result.get("id_token_claims")
    if not isinstance(claims, dict):
        raise AuthError("Microsoft token exchange did not return ID token claims", status_code=401)

    auth_user = _upsert_microsoft_user(claims)
    token, expires_in = create_access_token(auth_user)
    return (
        {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": expires_in,
            "user": auth_user.to_dict(),
        },
        frontend_redirect,
    )


def exchange_msal_direct(
    *,
    code: Optional[str] = None,
    id_token: Optional[str] = None,
    redirect_uri: Optional[str] = None,
    default_redirect_uri: str = "",
) -> Dict[str, Any]:
    if code:
        payload, _ = exchange_msal_code(
            code=str(code).strip(),
            state=None,
            default_redirect_uri=redirect_uri or default_redirect_uri,
        )
        return payload

    if id_token:
        auth_user = _verify_microsoft_jwt(str(id_token).strip())
        token, expires_in = create_access_token(auth_user)
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_in": expires_in,
            "user": auth_user.to_dict(),
        }

    raise AuthError("Either authorization code or idToken is required", status_code=400)
