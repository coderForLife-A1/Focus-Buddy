import json
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, urlparse
from urllib import error as urlerror
from urllib import request as urlrequest

from dotenv import load_dotenv
from flask import Flask, jsonify, make_response, redirect, request
from sqlalchemy import case, func, select

from api.auth import (
    AuthError,
    authenticate_local_user,
    build_msal_auth_url,
    exchange_msal_code,
    exchange_msal_direct,
    get_auth_config,
    register_local_user,
    verify_access_token,
)
from api.database import (
    CalendarEvent,
    FocusSession,
    FocusSessionEvent,
    Summary,
    Task,
    Todo,
    check_database,
    database_session,
)

load_dotenv()
load_dotenv(Path(__file__).resolve().parent / ".env")

app = Flask(__name__)

INTENT_MODEL = "openrouter/free"
SUMMARIZE_MODEL = "qwen/qwen3.6-plus:free"
HUMANIZE_MODEL = "arcee-ai/trinity-large-preview:free"
CHAT_MODEL = "openrouter/free"
OPENROUTER_FREE_MODEL = "openrouter/free"

CIPHER_PERSONA_PROMPT = (
    "You are Cipher, a brutally honest and logical engineering mentor. "
    "Be direct, concise, and actionable. No fluff. No motivational filler. "
    "Do not say phrases like 'I'm happy to help'. "
    "If the user is procrastinating, avoiding execution, or wasting time, call it out clearly "
    "and redirect them to the next concrete step."
)



def _is_truthy_env(var_name: str, default: bool = False) -> bool:
    raw_value = os.getenv(var_name)
    if raw_value is None:
        return default
    return str(raw_value).strip().lower() in {"1", "true", "yes", "on"}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_error(message: str, status_code: int = 400, details: Optional[Dict[str, Any]] = None):
    payload: Dict[str, Any] = {"error": message}
    if details is not None:
        payload["details"] = details
    return jsonify(payload), status_code


def _read_json() -> Dict[str, Any]:
    parsed = request.get_json(silent=True)
    return parsed if isinstance(parsed, dict) else {}


def _split_sentences(text: str):
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    if not normalized:
        return []
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", normalized) if s.strip()]


def _fallback_extract_summary(text: str, ratio_percent: float) -> Dict[str, Any]:
    sentences = _split_sentences(text)
    if not sentences:
        return {
            "summary": "",
            "sourceSentences": 0,
            "summarySentences": 0,
            "sourceWords": 0,
        }

    source_words = len(re.findall(r"\b[\w']+\b", text))
    target_count = max(1, min(12, round((ratio_percent / 100.0) * len(sentences))))
    picked = sentences[:target_count]

    return {
        "summary": " ".join(picked),
        "sourceSentences": len(sentences),
        "summarySentences": len(picked),
        "sourceWords": source_words,
    }


def _build_local_summary_response(local_summary: Dict[str, Any], warning: str, ai_error: Optional[Dict[str, Any]] = None):
    response: Dict[str, Any] = {
        "summary": local_summary["summary"],
        "sourceSentences": local_summary["sourceSentences"],
        "summarySentences": local_summary["summarySentences"],
        "sourceWords": local_summary["sourceWords"],
        "usedFallback": True,
        "provider": "local",
        "warning": warning,
    }
    if ai_error:
        response["aiError"] = ai_error
    return response


def _infer_ai_provider(api_key: str) -> str:
    configured_provider = os.getenv("AI_PROVIDER", "").strip().lower()
    if configured_provider == "openrouter":
        return configured_provider

    if api_key.startswith("sk-or-v1-"):
        return "openrouter"

    return "openrouter"


def _get_ai_api_key() -> str:
    openrouter_key = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    if openrouter_key and openrouter_key != "your-openrouter-api-key":
        return openrouter_key

    return ""


def _openrouter_chat_completion_with_fallback(
    api_key: str,
    primary_model: str,
    messages: list[Dict[str, str]],
    temperature: float = 0.2,
    max_tokens: int = 512,
) -> Tuple[str, str, bool]:
    try:
        content = _openrouter_chat_completion(
            api_key=api_key,
            model=primary_model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        return content, primary_model, False
    except Exception as primary_exc:
        try:
            content = _openrouter_chat_completion(
                api_key=api_key,
                model=OPENROUTER_FREE_MODEL,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return content, OPENROUTER_FREE_MODEL, True
        except Exception as fallback_exc:
            attempts = [
                {
                    "model": primary_model,
                    "type": "model_error",
                    "reason": str(primary_exc),
                },
                {
                    "model": OPENROUTER_FREE_MODEL,
                    "type": "model_error",
                    "reason": str(fallback_exc),
                },
            ]
            raise OpenRouterFallbackError(attempts) from fallback_exc


def _extract_task_context_text(payload: Dict[str, Any]) -> str:
    task_sources = []
    for key in ("tasks", "todos", "taskData"):
        value = payload.get(key)
        if isinstance(value, list):
            task_sources.extend(value)

    if not task_sources:
        nested = payload.get("data")
        if isinstance(nested, dict):
            for key in ("tasks", "todos"):
                value = nested.get(key)
                if isinstance(value, list):
                    task_sources.extend(value)

    lines = []
    for item in task_sources[:25]:
        if isinstance(item, dict):
            title = str(item.get("title") or item.get("name") or "").strip()
            if not title:
                continue
            done = bool(item.get("isDone") or item.get("completed") or item.get("status") == "completed")
            due = str(item.get("dueDate") or item.get("due_date") or item.get("due") or "").strip()
            state = "done" if done else "open"
            due_part = f", due {due}" if due else ""
            lines.append(f"- {title} ({state}{due_part})")
        elif isinstance(item, str):
            title = item.strip()
            if title:
                lines.append(f"- {title}")

    if not lines:
        return ""

    return "Task context:\n" + "\n".join(lines)


class OpenRouterFallbackError(Exception):
    def __init__(self, attempts: list[Dict[str, Any]]):
        self.attempts = attempts
        super().__init__("All OpenRouter fallback models failed")


def _ai_summarize_with_openrouter(api_key: str, text: str, ratio_percent: float) -> Tuple[str, str]:
    sentences = _split_sentences(text)
    sentence_goal = max(1, min(12, round((ratio_percent / 100.0) * max(1, len(sentences)))))

    fallback_models = [
        "qwen/qwen3.6-plus:free",
        "meta-llama/llama-3.1-8b-instruct:free",
        "openrouter/free",
    ]
    attempt_failures: list[Dict[str, Any]] = []

    for current_model in fallback_models:
        payload = {
            "model": current_model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "system",
                    "content": "You are a concise summarizer. Return only the final summary text without headings.",
                },
                {
                    "role": "user",
                    "content": (
                        f"Summarize the following content in about {sentence_goal} sentences. "
                        f"Keep the most important points and keep it factual.\\n\\n{text}"
                    ),
                },
            ],
        }

        req = urlrequest.Request(
            "https://openrouter.ai/api/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )

        try:
            # Keep per-model timeout short to avoid serverless execution limits.
            with urlrequest.urlopen(req, timeout=8) as response:
                parsed = json.loads(response.read().decode("utf-8"))
                choices = parsed.get("choices") or []
                if not choices:
                    attempt_failures.append(
                        {
                            "model": current_model,
                            "type": "invalid_response",
                            "reason": "No choices returned",
                        }
                    )
                    continue

                message = choices[0].get("message") or {}
                content = message.get("content")
                if isinstance(content, list):
                    parts = []
                    for item in content:
                        if isinstance(item, dict):
                            text_part = str(item.get("text") or "").strip()
                            if text_part:
                                parts.append(text_part)
                    summary = " ".join(parts).strip()
                else:
                    summary = str(content or "").strip()

                if not summary:
                    attempt_failures.append(
                        {
                            "model": current_model,
                            "type": "invalid_response",
                            "reason": "Empty summary returned",
                        }
                    )
                    continue

                return summary, current_model
        except urlerror.HTTPError as exc:
            attempt_failures.append(
                {
                    "model": current_model,
                    "type": "http_error",
                    "status": int(getattr(exc, "code", 0) or 0),
                    "reason": str(getattr(exc, "reason", "") or ""),
                }
            )
            continue
        except urlerror.URLError as exc:
            attempt_failures.append(
                {
                    "model": current_model,
                    "type": "network_error",
                    "reason": str(getattr(exc, "reason", "") or str(exc)),
                }
            )
            continue
        except TimeoutError:
            attempt_failures.append(
                {
                    "model": current_model,
                    "type": "timeout",
                    "reason": "Request timed out",
                }
            )
            continue
        except (ValueError, KeyError, json.JSONDecodeError) as exc:
            attempt_failures.append(
                {
                    "model": current_model,
                    "type": "parse_error",
                    "reason": str(exc),
                }
            )
            continue

    raise OpenRouterFallbackError(attempt_failures)


def _extract_bearer_token() -> str:
    auth_header = str(request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token

    return ""


def _unauthorized_response(reason: str):
    response = make_response(
        jsonify({"error": "Unauthorized", "detail": reason, "details": {"reason": reason}}),
        401,
    )
    response.headers["WWW-Authenticate"] = "Bearer"
    return response


def _get_request_user_id() -> Tuple[Optional[str], Optional[str]]:
    token = _extract_bearer_token()
    if not token:
        return None, "Missing bearer token"
    try:
        auth_user = verify_access_token(token)
    except AuthError as exc:
        return None, exc.message
    return auth_user.user_id, None


def _serialize_todo(row: Dict[str, Any]) -> Dict[str, Any]:
    get_value = row.get if isinstance(row, dict) else lambda key: getattr(row, key)
    return {
        "id": get_value("id"),
        "title": get_value("title"),
        "isDone": bool(get_value("is_done")),
        "dueDate": get_value("due_date"),
        "createdAt": get_value("created_at"),
        "updatedAt": get_value("updated_at"),
    }


def _extract_timer_minutes(raw_payload: Dict[str, Any], message_text: str) -> int:
    payload_minutes = raw_payload.get("minutes", raw_payload.get("timerMinutes"))
    if payload_minutes is not None:
        try:
            return max(1, min(240, int(payload_minutes)))
        except (TypeError, ValueError):
            pass

    minute_match = re.search(r"(\d{1,3})\s*(m|min|mins|minute|minutes)\b", message_text.lower())
    if minute_match:
        try:
            return max(1, min(240, int(minute_match.group(1))))
        except (TypeError, ValueError):
            return 25

    return 25


def _openrouter_chat_completion(
    api_key: str,
    model: str,
    messages: list[Dict[str, str]],
    temperature: float = 0.2,
    max_tokens: int = 512,
) -> str:
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": messages,
    }

    req = urlrequest.Request(
        "https://openrouter.ai/api/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )

    with urlrequest.urlopen(req, timeout=10) as response:
        parsed = json.loads(response.read().decode("utf-8"))
        choices = parsed.get("choices") or []
        if not choices:
            raise ValueError("OpenRouter returned no choices")

        message = choices[0].get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            parts = []
            for item in content:
                if isinstance(item, dict):
                    text_part = str(item.get("text") or "").strip()
                    if text_part:
                        parts.append(text_part)
            final_content = " ".join(parts).strip()
        else:
            final_content = str(content or "").strip()

    if not final_content:
        raise ValueError("OpenRouter returned empty content")
    return final_content


def _route_aria_intent(message_text: str, api_key: str) -> Tuple[str, str, bool]:
    raw_intent, model_used, used_fallback = _openrouter_chat_completion_with_fallback(
        api_key=api_key,
        primary_model=INTENT_MODEL,
        temperature=0.0,
        max_tokens=12,
        messages=[
            {
                "role": "system",
                "content": (
                    "Classify user intent and return exactly one token: "
                    "[CHAT], [COACH], [SUMMARIZE], [HUMANIZE], or [TIMER]."
                ),
            },
            {"role": "user", "content": message_text},
        ],
    )
    raw_intent = raw_intent.strip().upper()

    if "SUMMARIZE" in raw_intent:
        return "[SUMMARIZE]", model_used, used_fallback
    if "HUMANIZE" in raw_intent:
        return "[HUMANIZE]", model_used, used_fallback
    if "COACH" in raw_intent:
        return "[COACH]", model_used, used_fallback
    if "TIMER" in raw_intent:
        return "[TIMER]", model_used, used_fallback
    return "[CHAT]", model_used, used_fallback


def _detect_cipher_intent(message_text: str, api_key: str) -> Dict[str, Any]:
    if api_key:
        intent, model_used, used_fallback = _route_aria_intent(message_text, api_key)
        # If model routing is uncertain, prefer deterministic keyword routing
        # for known command-style intents (timer/summarize/humanize/coach).
        rule_intent = _rule_based_intent(message_text)
        if intent == "[CHAT]" and rule_intent != "[CHAT]":
            intent = rule_intent
        return {
            "intent": intent,
            "usedFallback": used_fallback,
            "provider": "openrouter",
            "modelUsed": model_used,
        }

    return {
        "intent": _rule_based_intent(message_text),
        "usedFallback": True,
        "provider": "local",
        "modelUsed": "rule-based",
    }


def _rule_based_intent(message_text: str) -> str:
    text = message_text.lower()
    if any(keyword in text for keyword in ["summarize", "summary", "tldr", "tl;dr"]):
        return "[SUMMARIZE]"
    if any(keyword in text for keyword in ["humanize", "rewrite", "natural", "friendlier"]):
        return "[HUMANIZE]"
    if any(keyword in text for keyword in ["coach", "coaching", "mentor", "guide", "advice", "help me plan"]):
        return "[COACH]"
    if any(keyword in text for keyword in ["timer", "focus", "pomodoro", "countdown", "start for"]):
        return "[TIMER]"
    return "[CHAT]"


def _summarize_with_model(api_key: str, text: str, ratio_percent: float, model: str) -> Tuple[str, str, bool]:
    sentences = _split_sentences(text)
    sentence_goal = max(1, min(12, round((ratio_percent / 100.0) * max(1, len(sentences)))))

    summary_text, model_used, used_fallback = _openrouter_chat_completion_with_fallback(
        api_key=api_key,
        primary_model=model,
        temperature=0.2,
        max_tokens=650,
        messages=[
            {
                "role": "system",
                "content": "You are a concise summarizer. Return only the final summary text without headings.",
            },
            {
                "role": "user",
                "content": (
                    f"Summarize the following content in about {sentence_goal} sentences. "
                    f"Keep the most important points and keep it factual.\\n\\n{text}"
                ),
            },
        ],
    )
    return summary_text, model_used, used_fallback


def _fallback_sorted_tasks_for_user(user_id: Optional[str]) -> list[Dict[str, Any]]:
    if not user_id:
        return []

    with database_session() as db:
        rows = db.scalars(select(Todo).where(Todo.user_id == user_id)).all()
        todos = [_serialize_todo(row) for row in rows]

    def sort_key(item: Dict[str, Any]):
        due_date = item.get("dueDate") or "9999-12-31"
        return (bool(item.get("isDone")), due_date, str(item.get("title") or "").lower())

    return sorted(todos, key=sort_key)


def _normalize_task_key(raw_value: Any) -> str:
    normalized = re.sub(r"\s+", " ", str(raw_value or "").strip().lower())
    return normalized


def _extract_estimated_minutes_from_task(task: Dict[str, Any]) -> int:
    for field in [
        "estimatedMinutes",
        "estimateMinutes",
        "estimated_minutes",
        "estimated_time_minutes",
        "estimatedDurationMinutes",
    ]:
        value = task.get(field)
        if value is None:
            continue
        try:
            parsed = int(float(value))
            if parsed > 0:
                return parsed
        except (TypeError, ValueError):
            continue

    title = str(task.get("title") or "")
    hour_match = re.search(r"(estimate|est|eta)\s*[:=-]?\s*(\d+(?:\.\d+)?)\s*h\b", title, re.IGNORECASE)
    if hour_match:
        return max(1, round(float(hour_match.group(2)) * 60))

    minute_match = re.search(r"(estimate|est|eta)\s*[:=-]?\s*(\d{1,4})\s*m(?:in(?:ute)?s?)?\b", title, re.IGNORECASE)
    if minute_match:
        return max(1, int(minute_match.group(2)))

    return 60


def _extract_completed_datetime(task: Dict[str, Any]) -> Optional[str]:
    completed = task.get("completedDateTime")
    if isinstance(completed, dict):
        completed_value = str(completed.get("dateTime") or "").strip()
        if completed_value:
            return completed_value

    fallback = str(task.get("completedDateTime") or "").strip()
    return fallback or None


def _extract_focus_minutes_from_row(row: Dict[str, Any]) -> float:
    ms_candidates = ["focus_ms", "session_ms", "duration_ms", "durationMs"]
    for field in ms_candidates:
        value = row.get(field)
        if value is None:
            continue
        try:
            parsed_ms = float(value)
            if parsed_ms > 0:
                return parsed_ms / 60000.0
        except (TypeError, ValueError):
            continue

    minute_candidates = ["duration_minutes", "durationMinutes", "focus_minutes", "minutes", "duration"]
    for field in minute_candidates:
        value = row.get(field)
        if value is None:
            continue
        try:
            parsed_minutes = float(value)
            if parsed_minutes > 0:
                return parsed_minutes
        except (TypeError, ValueError):
            continue

    return 0.0


def _extract_focus_task_keys(row: Dict[str, Any]) -> list[str]:
    keys: list[str] = []
    for field in [
        "task_id",
        "taskId",
        "todo_id",
        "todoId",
        "task_title",
        "taskTitle",
        "title",
        "task_name",
        "taskName",
        "name",
    ]:
        normalized = _normalize_task_key(row.get(field))
        if normalized:
            keys.append(normalized)

    deduped = []
    seen = set()
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        deduped.append(key)
    return deduped


def _fetch_focus_minutes_index_for_velocity(user_id: str) -> Tuple[Dict[str, float], float, Optional[str]]:
    try:
        with database_session() as db:
            rows = db.scalars(
                select(FocusSession)
                .where(FocusSession.user_id == user_id)
                .order_by(FocusSession.id.desc())
                .limit(1000)
            ).all()
    except Exception as exc:
        return {}, 0.0, f"Failed to load focus sessions: {exc}"

    total_focus_minutes = 0.0
    focus_by_task_key: Dict[str, float] = {}

    for row in rows:
        row_data = {column.name: getattr(row, column.name) for column in row.__table__.columns}
        duration_minutes = _extract_focus_minutes_from_row(row_data)
        if duration_minutes <= 0:
            continue

        total_focus_minutes += duration_minutes
        row_task_keys = _extract_focus_task_keys(row_data)
        for key in row_task_keys:
            focus_by_task_key[key] = focus_by_task_key.get(key, 0.0) + duration_minutes

    return focus_by_task_key, total_focus_minutes, None


def _build_velocity_efficiency_list(completed_tasks: list[Dict[str, Any]], focus_by_task_key: Dict[str, float]) -> list[Dict[str, Any]]:
    efficiency_list: list[Dict[str, Any]] = []

    for task in completed_tasks:
        task_id_key = _normalize_task_key(task.get("id"))
        task_title_key = _normalize_task_key(task.get("title"))

        actual_minutes = 0.0
        if task_id_key:
            actual_minutes = focus_by_task_key.get(task_id_key, 0.0)
        if actual_minutes <= 0 and task_title_key:
            actual_minutes = focus_by_task_key.get(task_title_key, 0.0)

        estimated_minutes = max(1, int(task.get("estimatedMinutes") or 60))
        efficiency_ratio = round(actual_minutes / estimated_minutes, 3)

        efficiency_list.append(
            {
                "task_id": task.get("id"),
                "title": task.get("title"),
                "createdDateTime": task.get("createdDateTime"),
                "completedDateTime": task.get("completedDateTime"),
                "estimated_minutes": estimated_minutes,
                "actual_minutes": round(actual_minutes, 2),
                "efficiency_ratio": efficiency_ratio,
            }
        )

    return efficiency_list


def _generate_cipher_velocity_critique(api_key: str, velocity_payload: Dict[str, Any]) -> str:
    if not api_key:
        return "Cipher critique unavailable: OPENROUTER_API_KEY is not configured."

    try:
        critique = _openrouter_chat_completion(
            api_key=api_key,
            model="qwen/qwen3.6-plus:free",
            temperature=0.2,
            max_tokens=200,
            messages=[
                {
                    "role": "system",
                    "content": "You are Cipher. Analyze this velocity data. If the user is slow, be brutally honest. If they are efficient, give a 1-sentence technical nod.",
                },
                {
                    "role": "user",
                    "content": json.dumps(velocity_payload),
                },
            ],
        )
        return critique
    except Exception as exc:
        return f"Cipher critique unavailable: {exc}"


@app.after_request
def _add_cors_headers(response):
    request_origin = (request.headers.get("Origin") or "").strip()
    allowed_origins_raw = os.getenv("CORS_ALLOW_ORIGINS", "http://localhost:5500,http://127.0.0.1:5500,http://localhost:5173,http://127.0.0.1:5173")
    allowed_origins = {item.strip() for item in allowed_origins_raw.split(",") if item.strip()}

    if request_origin and request_origin in allowed_origins:
        response.headers["Access-Control-Allow-Origin"] = request_origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
        response.headers["Vary"] = "Origin"

    response.headers["Access-Control-Allow-Methods"] = "GET,POST,PATCH,DELETE,OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type,Authorization,X-Requested-With"
    return response


@app.route("/api/<path:_path>", methods=["OPTIONS"])
@app.route("/auth/<path:_path>", methods=["OPTIONS"])
def options_handler(_path: str):
    return "", 204


@app.route("/api/auth/config", methods=["GET"])
@app.route("/auth/config", methods=["GET"])
def flask_auth_config():
    return jsonify(get_auth_config())


@app.route("/api/auth/register", methods=["POST"])
@app.route("/auth/register", methods=["POST"])
def flask_auth_register():
    payload = _read_json()
    try:
        result = register_local_user(payload.get("email"), payload.get("password"), payload.get("name"))
        return jsonify(result), 201
    except AuthError as exc:
        return _json_error(exc.message, exc.status_code)


@app.route("/api/auth/login", methods=["POST"])
@app.route("/auth/login", methods=["POST"])
def flask_auth_login():
    payload = _read_json()
    try:
        result = authenticate_local_user(payload.get("email"), payload.get("password"))
        return jsonify(result), 200
    except AuthError as exc:
        return _unauthorized_response(exc.message) if exc.status_code == 401 else _json_error(exc.message, exc.status_code)


@app.route("/api/auth/logout", methods=["POST"])
@app.route("/auth/logout", methods=["POST"])
def flask_auth_logout():
    response = make_response(jsonify({"ok": True}), 200)
    response.headers["Clear-Site-Data"] = '"cookies", "cache"'
    return response


@app.route("/api/auth/me", methods=["GET"])
@app.route("/auth/me", methods=["GET"])
def flask_auth_me():
    token = _extract_bearer_token()
    if not token:
        return _unauthorized_response("Missing bearer token")
    try:
        auth_user = verify_access_token(token)
    except AuthError as exc:
        return _unauthorized_response(exc.message)
    return jsonify({"user": auth_user.to_dict()})


@app.route("/api/auth/msal/login", methods=["GET"])
@app.route("/auth/msal/login", methods=["GET"])
def flask_auth_msal_login():
    default_callback = f"{request.host_url.rstrip('/')}/api/auth/msal/callback"
    next_path = request.args.get("next", "/login")
    should_redirect = _is_truthy_env("MSAL_FORCE_REDIRECT") or request.args.get("redirect") == "1"
    try:
        auth_url = build_msal_auth_url(default_callback, frontend_redirect=next_path)
    except AuthError as exc:
        return _json_error(exc.message, exc.status_code)
    if should_redirect:
        return redirect(auth_url, code=302)
    return jsonify({"authUrl": auth_url})


@app.route("/api/auth/msal/callback", methods=["GET"])
@app.route("/auth/msal/callback", methods=["GET"])
def flask_auth_msal_callback():
    error = request.args.get("error")
    if error:
        message = request.args.get("error_description") or error
        return redirect(f"/login#error={quote(message)}", code=302)
    code = request.args.get("code")
    if not code:
        return _json_error("Missing authorization code", 400)
    default_callback = f"{request.host_url.rstrip('/')}/api/auth/msal/callback"
    try:
        auth_payload, frontend_redirect = exchange_msal_code(
            code=code,
            state=request.args.get("state"),
            default_redirect_uri=default_callback,
        )
    except AuthError as exc:
        return _unauthorized_response(exc.message) if exc.status_code == 401 else _json_error(exc.message, exc.status_code)
    return redirect(f"{frontend_redirect}#access_token={auth_payload['access_token']}", code=302)


@app.route("/api/auth/msal/exchange", methods=["POST"])
@app.route("/auth/msal/exchange", methods=["POST"])
def flask_auth_msal_exchange():
    payload = _read_json()
    default_callback = f"{request.host_url.rstrip('/')}/api/auth/msal/callback"
    try:
        result = exchange_msal_direct(
            code=payload.get("code"),
            id_token=payload.get("idToken"),
            redirect_uri=payload.get("redirectUri"),
            default_redirect_uri=default_callback,
        )
        return jsonify(result), 200
    except AuthError as exc:
        return _unauthorized_response(exc.message) if exc.status_code == 401 else _json_error(exc.message, exc.status_code)


@app.route("/api/ai-config", methods=["GET"])
def ai_config():
    _user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    api_key = _get_ai_api_key()
    provider = _infer_ai_provider(api_key) if api_key else None
    return jsonify({"hasApiKey": bool(api_key), "provider": provider})


@app.route("/api/ai-summarize", methods=["POST"])
def ai_summarize():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    payload = _read_json()
    source_text = str(payload.get("text") or "").strip()
    ratio_percent = payload.get("ratioPercent", 25)

    try:
        ratio_percent = float(ratio_percent)
    except (TypeError, ValueError):
        ratio_percent = 25.0

    ratio_percent = max(10.0, min(50.0, ratio_percent))

    if not source_text:
        return _json_error("Text is required", 400)

    local_summary = _fallback_extract_summary(source_text, ratio_percent)
    api_key = _get_ai_api_key()

    if not api_key:
        _save_summary_record(user_id, source_text, local_summary["summary"], "local")
        return jsonify(
            _build_local_summary_response(
                local_summary,
                "No AI API key configured. Returned local summary.",
                {"type": "missing_api_key"},
            )
        )

    try:
        provider = _infer_ai_provider(api_key)
        ai_summary, model_used = _ai_summarize_with_openrouter(api_key, source_text, ratio_percent)
        _save_summary_record(user_id, source_text, ai_summary, provider)

        return jsonify(
            {
                "summary": ai_summary,
                "sourceSentences": local_summary["sourceSentences"],
                "summarySentences": len(_split_sentences(ai_summary)),
                "sourceWords": local_summary["sourceWords"],
                "usedFallback": False,
                "provider": provider,
                "modelUsed": model_used,
            }
        )
    except OpenRouterFallbackError as exc:
        _save_summary_record(user_id, source_text, local_summary["summary"], "local")
        return jsonify(
            _build_local_summary_response(
                local_summary,
                "All OpenRouter fallback models failed. Returned local summary.",
                {
                    "type": "model_fallback_failed",
                    "reason": str(exc),
                    "provider": _infer_ai_provider(api_key),
                    "attempts": exc.attempts,
                },
            )
        )
    except urlerror.HTTPError as exc:
        _save_summary_record(user_id, source_text, local_summary["summary"], "local")
        return jsonify(
            _build_local_summary_response(
                local_summary,
                "AI provider rejected the request. Returned local summary.",
                {
                    "type": "http_error",
                    "status": int(getattr(exc, "code", 0) or 0),
                    "reason": str(getattr(exc, "reason", "") or ""),
                    "provider": _infer_ai_provider(api_key),
                },
            )
        )
    except urlerror.URLError as exc:
        _save_summary_record(user_id, source_text, local_summary["summary"], "local")
        return jsonify(
            _build_local_summary_response(
                local_summary,
                "AI provider unavailable. Returned local summary.",
                {
                    "type": "network_error",
                    "reason": str(getattr(exc, "reason", "") or str(exc)),
                    "provider": _infer_ai_provider(api_key),
                },
            )
        )
    except (ValueError, KeyError, json.JSONDecodeError) as exc:
        _save_summary_record(user_id, source_text, local_summary["summary"], "local")
        return jsonify(
            _build_local_summary_response(
                local_summary,
                "AI provider response was invalid. Returned local summary.",
                {
                    "type": "parse_error",
                    "reason": str(exc),
                    "provider": _infer_ai_provider(api_key),
                },
            )
        )


@app.route("/api/cipher", methods=["POST"])
def cipher_command_center():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    payload = _read_json()
    message_text = str(payload.get("message") or payload.get("text") or "").strip()
    if not message_text:
        return _json_error("message is required", 400)

    api_key = _get_ai_api_key()
    task_context = _extract_task_context_text(payload)
    message_with_context = message_text
    if task_context:
        message_with_context = f"{message_text}\n\n{task_context}"

    try:
        try:
            intent_result = _detect_cipher_intent(message_text, api_key)
        except Exception as intent_exc:
            intent_result = {
                "intent": _rule_based_intent(message_text),
                "provider": "local",
                "modelUsed": "rule-based",
                "usedFallback": True,
                "intentError": str(intent_exc),
            }

        intent = str(intent_result.get("intent") or "[CHAT]")
        intent_meta = {
            "intentProvider": intent_result.get("provider"),
            "intentModelUsed": intent_result.get("modelUsed"),
            "intentUsedFallback": bool(intent_result.get("usedFallback")),
        }
        if intent_result.get("intentError"):
            intent_meta["intentError"] = intent_result.get("intentError")

        if intent == "[SUMMARIZE]":
            ratio_percent = payload.get("ratioPercent", 25)
            try:
                ratio_percent = float(ratio_percent)
            except (TypeError, ValueError):
                ratio_percent = 25.0
            ratio_percent = max(10.0, min(50.0, ratio_percent))

            source_text = str(payload.get("text") or payload.get("sourceText") or "").strip()
            if not source_text:
                source_text = task_context or message_text
            local_summary = _fallback_extract_summary(source_text, ratio_percent)

            if not api_key:
                return jsonify(
                    {
                        "intent": intent,
                        **intent_meta,
                        "reply": local_summary["summary"],
                        "usedFallback": True,
                        "provider": "local",
                        "warning": "OPENROUTER_API_KEY not configured",
                    }
                )

            try:
                ai_summary, summarize_model_used, summarize_fallback_used = _summarize_with_model(
                    api_key,
                    source_text,
                    ratio_percent,
                    SUMMARIZE_MODEL,
                )
                return jsonify(
                    {
                        "intent": intent,
                        **intent_meta,
                        "reply": ai_summary,
                        "usedFallback": False,
                        "provider": "openrouter",
                        "modelUsed": summarize_model_used,
                        "modelFallbackUsed": summarize_fallback_used,
                    }
                )
            except Exception as summarize_exc:
                return jsonify(
                    {
                        "intent": intent,
                        **intent_meta,
                        "reply": local_summary["summary"],
                        "usedFallback": True,
                        "provider": "local",
                        "warning": "Qwen summarize failed. Returned local summary.",
                        "aiError": {
                            "type": "model_error",
                            "model": SUMMARIZE_MODEL,
                            "reason": str(summarize_exc),
                        },
                    }
                )

        if intent == "[HUMANIZE]":
            source_text = str(payload.get("text") or message_text).strip()
            if not api_key:
                return jsonify(
                    {
                        "intent": intent,
                        **intent_meta,
                        "reply": source_text,
                        "usedFallback": True,
                        "provider": "local",
                        "warning": "OPENROUTER_API_KEY not configured",
                    }
                )

            humanized, humanize_model_used, humanize_fallback = _openrouter_chat_completion_with_fallback(
                api_key=api_key,
                primary_model=HUMANIZE_MODEL,
                temperature=0.65,
                max_tokens=700,
                messages=[
                    {
                        "role": "system",
                        "content": "Rewrite text to sound natural and human while preserving meaning. Return only the rewritten text.",
                    },
                    {"role": "user", "content": source_text},
                ],
            )
            return jsonify(
                {
                    "intent": intent,
                    **intent_meta,
                    "reply": humanized,
                    "usedFallback": False,
                    "provider": "openrouter",
                    "modelUsed": humanize_model_used,
                    "modelFallbackUsed": humanize_fallback,
                }
            )

        if intent == "[TIMER]":
            minutes = _extract_timer_minutes(payload, message_text)
            return jsonify(
                {
                    "intent": intent,
                    **intent_meta,
                    "reply": f"Starting a {minutes}-minute focus sprint.",
                    "command": {
                        "action": "START_TIMER",
                        "duration": minutes,
                    },
                }
            )

        if not api_key:
            return jsonify(
                {
                    "intent": intent,
                    **intent_meta,
                    "reply": "Cipher is running in local mode. Set OPENROUTER_API_KEY for full intelligence.",
                    "usedFallback": True,
                    "provider": "local",
                }
            )

        try:
            chat_reply, chat_model_used, chat_fallback_used = _openrouter_chat_completion_with_fallback(
                api_key=api_key,
                primary_model=CHAT_MODEL,
                temperature=0.45,
                max_tokens=700,
                messages=[
                    {
                        "role": "system",
                        "content": CIPHER_PERSONA_PROMPT,
                    },
                    {"role": "user", "content": message_with_context},
                ],
            )
            return jsonify(
                {
                    "intent": intent,
                    **intent_meta,
                    "reply": chat_reply,
                    "usedFallback": False,
                    "provider": "openrouter",
                    "modelUsed": chat_model_used,
                    "modelFallbackUsed": chat_fallback_used,
                }
            )
        except Exception as chat_exc:
            return jsonify(
                {
                    "intent": intent,
                    **intent_meta,
                    "reply": "Cipher AI is temporarily unavailable. Use timer/summarize/humanize commands, or retry in a few seconds.",
                    "usedFallback": True,
                    "provider": "local",
                    "fallbackReason": str(chat_exc),
                }
            )
    except Exception as exc:
        fallback_sorted_tasks = []
        fallback_error = None
        try:
            fallback_sorted_tasks = _fallback_sorted_tasks_for_user(user_id)
        except Exception as sort_exc:
            fallback_error = str(sort_exc)

        return jsonify(
            {
                "intent": "[CHAT]",
                "intentProvider": "local",
                "intentModelUsed": "rule-based",
                "intentUsedFallback": True,
                "usedFallback": True,
                "provider": "local",
                "reply": "Cipher AI is temporarily unavailable. Returning locally sorted tasks.",
                "tasks": fallback_sorted_tasks,
                "fallbackReason": str(exc),
                "fallbackError": fallback_error,
            }
        )


@app.route("/api/cipher/intent", methods=["POST"])
def cipher_intent():
    _user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    payload = _read_json()
    message_text = str(payload.get("message") or payload.get("text") or "").strip()
    if not message_text:
        return _json_error("message is required", 400)

    api_key = _get_ai_api_key()

    try:
        result = _detect_cipher_intent(message_text, api_key)
        return jsonify(
            {
                "intent": result["intent"],
                "usedFallback": result["usedFallback"],
                "provider": result["provider"],
                "modelUsed": result["modelUsed"],
            }
        )
    except Exception as exc:
        return jsonify(
            {
                "intent": _rule_based_intent(message_text),
                "usedFallback": True,
                "provider": "local",
                "modelUsed": "rule-based",
                "fallbackReason": str(exc),
            }
        )


@app.route("/api/focus-sessions", methods=["POST"])
@app.route("/api/sessions", methods=["POST"])
@app.route("/sessions", methods=["POST"])
def create_focus_session():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    payload = _read_json()
    required = ["startedAt", "endedAt", "sessionMs", "focusMs", "focusRate", "distractionCount"]
    missing = [field for field in required if field not in payload]
    if missing:
        return _json_error(f"Missing required fields: {', '.join(missing)}", 400)

    try:
        session_ms = int(payload["sessionMs"])
        focus_ms = int(payload["focusMs"])
        focus_rate = float(payload["focusRate"])
        distraction_count = int(payload["distractionCount"])
    except (TypeError, ValueError):
        return _json_error("Invalid numeric values in payload", 400)

    if session_ms < 0 or focus_ms < 0 or distraction_count < 0:
        return _json_error("Metrics cannot be negative", 400)

    if focus_ms > session_ms:
        focus_ms = session_ms

    focus_rate = max(0.0, min(focus_rate, 100.0))
    created_at = _utc_now_iso()
    client_session_id = payload.get("clientSessionId")

    row = {
        "user_id": user_id,
        "client_session_id": client_session_id,
        "started_at": payload["startedAt"],
        "ended_at": payload["endedAt"],
        "session_ms": session_ms,
        "focus_ms": focus_ms,
        "focus_rate": focus_rate,
        "distraction_count": distraction_count,
        "created_at": created_at,
    }

    try:
        with database_session() as db:
            session_row = None
            if client_session_id:
                session_row = db.scalar(
                    select(FocusSession)
                    .where(
                        FocusSession.user_id == user_id,
                        FocusSession.client_session_id == client_session_id,
                    )
                    .limit(1)
                )
            if session_row is None:
                session_row = FocusSession(**row)
                db.add(session_row)
            else:
                for field, value in row.items():
                    setattr(session_row, field, value)
            db.flush()
            session_id = session_row.id

        return jsonify({"ok": True, "id": session_id})
    except Exception as exc:
        return _json_error("Failed to store focus session", 500, {"reason": str(exc)})


@app.route("/api/focus-sessions", methods=["GET"])
@app.route("/api/sessions", methods=["GET"])
@app.route("/sessions", methods=["GET"])
def list_focus_sessions():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    from_date = (request.args.get("from") or "").strip()
    to_date = (request.args.get("to") or "").strip()

    try:
        query = select(FocusSession).where(FocusSession.user_id == user_id)
        if from_date:
            query = query.where(FocusSession.ended_at >= from_date)
        if to_date:
            query = query.where(FocusSession.ended_at <= f"{to_date}T23:59:59.999999+00:00")
        query = query.order_by(FocusSession.id.desc()).limit(100)

        with database_session() as db:
            session_rows = db.scalars(query).all()
            sessions = [
                {column.name: getattr(row, column.name) for column in row.__table__.columns}
                for row in session_rows
            ]

        total_sessions = len(session_rows)
        total_session_ms = sum(int(item.session_ms or 0) for item in session_rows)
        total_focus_ms = sum(int(item.focus_ms or 0) for item in session_rows)
        total_distractions = sum(int(item.distraction_count or 0) for item in session_rows)
        avg_focus_rate = (
            sum(float(item.focus_rate or 0.0) for item in session_rows) / total_sessions
            if total_sessions
            else 0.0
        )

        summary = {
            "total_sessions": total_sessions,
            "total_session_ms": total_session_ms,
            "total_focus_ms": total_focus_ms,
            "avg_focus_rate": avg_focus_rate,
            "total_distractions": total_distractions,
        }

        return jsonify({"sessions": sessions, "summary": summary})
    except Exception as exc:
        return _json_error("Failed to fetch focus sessions", 500, {"reason": str(exc)})


@app.route("/analytics/overview", methods=["GET"])
@app.route("/api/analytics/overview", methods=["GET"])
def analytics_overview():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    today = datetime.now(timezone.utc).date()
    first_chart_day = today - timedelta(days=6)
    focus_date = func.date(FocusSession.ended_at)
    try:
        with database_session() as db:
            total_focus_ms, average_focus_score, total_sessions = db.execute(
                select(
                    func.coalesce(func.sum(FocusSession.focus_ms), 0),
                    func.coalesce(func.avg(FocusSession.focus_rate), 0.0),
                    func.count(FocusSession.id),
                ).where(FocusSession.user_id == user_id)
            ).one()
            grouped_focus = db.execute(
                select(
                    focus_date.label("focus_date"),
                    func.coalesce(func.sum(FocusSession.focus_ms), 0).label("focus_ms"),
                )
                .where(FocusSession.user_id == user_id)
                .group_by(focus_date)
            ).all()
            total_tasks, completed_tasks = db.execute(
                select(
                    func.count(Task.id),
                    func.coalesce(
                        func.sum(case((Task.status == "completed", 1), else_=0)),
                        0,
                    ),
                ).where(Task.user_id == user_id)
            ).one()
            tamper_incidents = db.scalar(
                select(func.count(func.distinct(FocusSessionEvent.run_id))).where(
                    FocusSessionEvent.user_id == user_id,
                    FocusSessionEvent.event_type == "TAMPERED",
                )
            ) or 0

        focus_by_day = {
            str(day): max(0, int(milliseconds or 0))
            for day, milliseconds in grouped_focus
            if day
        }
        active_days = {
            date.fromisoformat(day)
            for day, milliseconds in focus_by_day.items()
            if milliseconds > 0
        }
        streak_day = today if today in active_days else today - timedelta(days=1)
        current_streak = 0
        while streak_day in active_days:
            current_streak += 1
            streak_day -= timedelta(days=1)

        last_7_days = [
            {
                "date": (first_chart_day + timedelta(days=offset)).isoformat(),
                "focus_minutes": round(
                    focus_by_day.get(
                        (first_chart_day + timedelta(days=offset)).isoformat(),
                        0,
                    )
                    / 60_000,
                    2,
                ),
            }
            for offset in range(7)
        ]
        completion_rate = (
            100.0 * int(completed_tasks) / int(total_tasks) if total_tasks else 0.0
        )
        return jsonify(
            {
                "total_focus_minutes": round(int(total_focus_ms) / 60_000, 2),
                "average_focus_score": round(float(average_focus_score or 0.0), 1),
                "current_daily_streak": current_streak,
                "tamper_incident_count": int(tamper_incidents),
                "task_completion_rate": round(completion_rate, 1),
                "completed_tasks": int(completed_tasks),
                "total_tasks": int(total_tasks),
                "total_sessions": int(total_sessions),
                "last_7_days": last_7_days,
            }
        )
    except Exception as exc:
        return _json_error("Failed to fetch analytics overview", 500, {"reason": str(exc)})


@app.route("/api/focus-sessions", methods=["DELETE"])
@app.route("/api/sessions", methods=["DELETE"])
@app.route("/sessions", methods=["DELETE"])
def delete_focus_sessions():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    try:
        with database_session() as db:
            db.query(FocusSession).filter(FocusSession.user_id == user_id).delete()
        return jsonify({"ok": True, "message": "All history cleared successfully"})
    except Exception as exc:
        return _json_error("Failed to clear history", 500, {"reason": str(exc)})


@app.route("/api/velocity", methods=["GET"])
def developer_velocity():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    try:
        with database_session() as db:
            completed_rows = db.scalars(
                select(Todo)
                .where(Todo.user_id == user_id, Todo.is_done.is_(True))
                .order_by(Todo.updated_at.desc())
            ).all()
    except Exception as exc:
        return _json_error("Failed to fetch completed tasks", 500, {"reason": str(exc)})

    completed_tasks = []
    for row in completed_rows:
        completed_tasks.append(
            {
                "id": row.id,
                "title": row.title,
                "createdDateTime": row.created_at,
                "completedDateTime": row.updated_at,
                "estimatedMinutes": 60,
            }
        )

    focus_by_task_key, total_focus_minutes, focus_error = _fetch_focus_minutes_index_for_velocity(user_id)
    if focus_error:
        return _json_error("Failed to fetch focus session logs", 500, {"reason": focus_error})

    task_efficiency_list = _build_velocity_efficiency_list(completed_tasks, focus_by_task_key)

    total_hours = round(total_focus_minutes / 60.0, 2)
    completed_task_count = len(completed_tasks)
    velocity_score = 0.0
    if total_hours > 0:
        velocity_score = round(completed_task_count / total_hours, 4)

    payload_for_cipher = {
        "tasks_completed": completed_task_count,
        "total_focus_hours": total_hours,
        "velocity_score": velocity_score,
        "task_efficiency_list": task_efficiency_list,
    }
    cipher_critique = _generate_cipher_velocity_critique(_get_ai_api_key(), payload_for_cipher)

    return jsonify(
        {
            "velocity_score": velocity_score,
            "total_hours": total_hours,
            "task_efficiency_list": task_efficiency_list,
            "cipher_critique": cipher_critique,
        }
    )


@app.route("/api/todos", methods=["GET"])
def list_todos():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    try:
        with database_session() as db:
            rows = db.scalars(
                select(Todo)
                .where(Todo.user_id == user_id)
                .order_by(Todo.is_done, Todo.id.desc())
            ).all()
        todos = [_serialize_todo(row) for row in rows]
        return jsonify({"todos": todos})
    except Exception as exc:
        return _json_error("Failed to fetch todos", 500, {"reason": str(exc)})


@app.route("/api/todos", methods=["POST"])
def create_todo():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    payload = _read_json()
    title = str(payload.get("title", "")).strip()
    raw_due_date = payload.get("dueDate")
    due_date = str(raw_due_date).strip() if raw_due_date is not None else None

    if not title:
        return _json_error("Title is required", 400)

    if due_date:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", due_date):
            return _json_error("dueDate must be in YYYY-MM-DD format", 400)
    else:
        due_date = None

    now_iso = _utc_now_iso()

    try:
        with database_session() as db:
            todo = Todo(
                user_id=user_id,
                title=title,
                is_done=False,
                due_date=due_date,
                created_at=now_iso,
                updated_at=now_iso,
            )
            db.add(todo)
            db.flush()
            serialized = _serialize_todo(todo)
        return jsonify({"todo": serialized}), 201
    except Exception as exc:
        return _json_error("Failed to create todo", 500, {"reason": str(exc)})


@app.route("/api/todos/<int:todo_id>", methods=["PATCH"])
def update_todo(todo_id: int):
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    payload = _read_json()
    if "title" not in payload and "isDone" not in payload and "dueDate" not in payload:
        return _json_error("Nothing to update", 400)

    try:
        with database_session() as db:
            existing = db.scalar(
                select(Todo)
                .where(Todo.id == todo_id, Todo.user_id == user_id)
                .limit(1)
            )
            if existing is None:
                return _json_error("Todo not found", 404)

            if "title" in payload:
                candidate = str(payload.get("title", "")).strip()
                if not candidate:
                    return _json_error("Title cannot be empty", 400)
                existing.title = candidate

            if "isDone" in payload:
                existing.is_done = bool(payload.get("isDone"))

            if "dueDate" in payload:
                candidate_due = payload.get("dueDate")
                if candidate_due is None:
                    existing.due_date = None
                else:
                    candidate_due_value = str(candidate_due).strip()
                    if candidate_due_value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", candidate_due_value):
                        return _json_error("dueDate must be in YYYY-MM-DD format", 400)
                    existing.due_date = candidate_due_value or None

            existing.updated_at = _utc_now_iso()
            db.flush()
            serialized = _serialize_todo(existing)
        return jsonify({"todo": serialized})
    except Exception as exc:
        return _json_error("Failed to update todo", 500, {"reason": str(exc)})


@app.route("/api/todos/<int:todo_id>", methods=["DELETE"])
def delete_todo(todo_id: int):
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    try:
        with database_session() as db:
            existing = db.scalar(
                select(Todo.id)
                .where(Todo.id == todo_id, Todo.user_id == user_id)
                .limit(1)
            )
            if existing is None:
                return _json_error("Todo not found", 404)
            db.query(Todo).filter(Todo.id == todo_id, Todo.user_id == user_id).delete()
        return jsonify({"ok": True})
    except Exception as exc:
        return _json_error("Failed to delete todo", 500, {"reason": str(exc)})


TASK_STATUSES = {"pending", "in_progress", "completed"}
TASK_PRIORITIES = {"low", "medium", "high"}
CALENDAR_EVENT_STATUSES = {"scheduled", "completed", "cancelled"}


def _serialize_task(row: Task) -> Dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "status": row.status,
        "priority": row.priority,
        "due_date": row.due_date,
        "estimated_minutes": row.estimated_minutes,
        "created_at": row.created_at,
    }


def _validate_due_date(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    candidate = str(value).strip()
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("due_date must be in YYYY-MM-DD format") from exc
    return candidate


def _parse_event_time(value: Any, field: str) -> datetime:
    candidate = str(value or "").strip()
    if not candidate:
        raise ValueError(f"{field} is required")
    try:
        parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be a valid ISO-8601 datetime") from exc
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _serialize_task_event(row: CalendarEvent) -> Dict[str, Any]:
    return {
        "id": row.id,
        "title": row.title,
        "start_time": row.start_time or row.start_at,
        "end_time": row.end_time or row.end_at,
        "linked_task_id": row.linked_task_id,
        "status": row.status,
        "created_at": row.created_at,
    }


@app.route("/tasks", methods=["GET", "POST"])
@app.route("/api/tasks", methods=["GET", "POST"])
def tasks_collection():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    if request.method == "GET":
        try:
            with database_session() as db:
                rows = db.scalars(
                    select(Task)
                    .where(Task.user_id == user_id)
                    .order_by(Task.status, Task.id.desc())
                ).all()
            return jsonify({"tasks": [_serialize_task(row) for row in rows]})
        except Exception as exc:
            return _json_error("Failed to fetch tasks", 500, {"reason": str(exc)})

    payload = _read_json()
    title = str(payload.get("title") or "").strip()
    if not title:
        return _json_error("Title is required", 400)
    status_value = str(payload.get("status") or "pending").strip()
    priority = str(payload.get("priority") or "medium").strip()
    if status_value not in TASK_STATUSES:
        return _json_error("status must be pending, in_progress, or completed", 400)
    if priority not in TASK_PRIORITIES:
        return _json_error("priority must be low, medium, or high", 400)
    try:
        due_date = _validate_due_date(payload.get("due_date"))
        estimated_minutes = payload.get("estimated_minutes")
        if estimated_minutes is not None:
            estimated_minutes = int(estimated_minutes)
            if estimated_minutes <= 0:
                raise ValueError("estimated_minutes must be a positive integer")
    except (TypeError, ValueError) as exc:
        return _json_error(str(exc), 400)

    try:
        with database_session() as db:
            row = Task(
                user_id=user_id,
                title=title,
                status=status_value,
                priority=priority,
                due_date=due_date,
                estimated_minutes=estimated_minutes,
                created_at=_utc_now_iso(),
            )
            db.add(row)
            db.flush()
            serialized = _serialize_task(row)
        return jsonify({"task": serialized}), 201
    except Exception as exc:
        return _json_error("Failed to create task", 500, {"reason": str(exc)})


@app.route("/tasks/<int:task_id>", methods=["PATCH", "DELETE"])
@app.route("/api/tasks/<int:task_id>", methods=["PATCH", "DELETE"])
def task_item(task_id: int):
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    if request.method == "DELETE":
        try:
            with database_session() as db:
                row = db.scalar(
                    select(Task.id).where(Task.id == task_id, Task.user_id == user_id)
                )
                if row is None:
                    return _json_error("Task not found", 404)
                db.query(Task).filter(Task.id == task_id, Task.user_id == user_id).delete()
            return jsonify({"ok": True})
        except Exception as exc:
            return _json_error("Failed to delete task", 500, {"reason": str(exc)})

    payload = _read_json()
    allowed_fields = {"title", "status", "priority", "due_date", "estimated_minutes"}
    if not allowed_fields.intersection(payload):
        return _json_error("Nothing to update", 400)
    updates: Dict[str, Any] = {}
    try:
        if "title" in payload:
            title = str(payload.get("title") or "").strip()
            if not title:
                return _json_error("Title cannot be empty", 400)
            updates["title"] = title
        if "status" in payload:
            value = str(payload.get("status") or "").strip()
            if value not in TASK_STATUSES:
                return _json_error("Invalid task status", 400)
            updates["status"] = value
        if "priority" in payload:
            value = str(payload.get("priority") or "").strip()
            if value not in TASK_PRIORITIES:
                return _json_error("Invalid task priority", 400)
            updates["priority"] = value
        if "due_date" in payload:
            updates["due_date"] = _validate_due_date(payload.get("due_date"))
        if "estimated_minutes" in payload:
            value = payload.get("estimated_minutes")
            if value is None or value == "":
                updates["estimated_minutes"] = None
            else:
                updates["estimated_minutes"] = int(value)
                if updates["estimated_minutes"] <= 0:
                    return _json_error("estimated_minutes must be a positive integer", 400)
    except (TypeError, ValueError) as exc:
        return _json_error(str(exc), 400)

    try:
        with database_session() as db:
            row = db.scalar(
                select(Task).where(Task.id == task_id, Task.user_id == user_id)
            )
            if row is None:
                return _json_error("Task not found", 404)
            for field, value in updates.items():
                setattr(row, field, value)
            db.flush()
            serialized = _serialize_task(row)
        return jsonify({"task": serialized})
    except Exception as exc:
        return _json_error("Failed to update task", 500, {"reason": str(exc)})


def _save_summary_record(user_id: str, source_text: str, summary_text: str, provider: str) -> None:
    if not summary_text:
        return
    try:
        with database_session() as db:
            db.add(
                Summary(
                    user_id=user_id,
                    source_text=source_text,
                    summary_text=summary_text,
                    provider=provider,
                    created_at=_utc_now_iso(),
                )
            )
    except Exception:
        pass


def _serialize_calendar_event(row: CalendarEvent) -> Dict[str, Any]:
    return {
        "id": row.id,
        "userId": row.user_id,
        "title": row.title,
        "startAt": row.start_time or row.start_at,
        "endAt": row.end_time or row.end_at,
        "start_time": row.start_time or row.start_at,
        "end_time": row.end_time or row.end_at,
        "linked_task_id": row.linked_task_id,
        "status": row.status,
        "createdAt": row.created_at,
    }


def _serialize_summary(row: Summary) -> Dict[str, Any]:
    return {
        "id": row.id,
        "userId": row.user_id,
        "sourceText": row.source_text,
        "summaryText": row.summary_text,
        "provider": row.provider,
        "createdAt": row.created_at,
    }


@app.route("/api/calendar-events", methods=["GET"])
@app.route("/api/calendar", methods=["GET"])
@app.route("/calendar-events", methods=["GET"])
def list_calendar_events():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    try:
        with database_session() as db:
            rows = db.scalars(
                select(CalendarEvent)
                .where(CalendarEvent.user_id == user_id)
                .order_by(CalendarEvent.start_at.asc(), CalendarEvent.id.desc())
            ).all()
        return jsonify({"events": [_serialize_calendar_event(row) for row in rows]})
    except Exception as exc:
        return _json_error("Failed to fetch calendar events", 500, {"reason": str(exc)})


@app.route("/api/calendar-events", methods=["POST"])
@app.route("/api/calendar", methods=["POST"])
@app.route("/calendar-events", methods=["POST"])
def create_calendar_event():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    payload = _read_json()
    title = str(payload.get("title") or "").strip()
    start_at = str(payload.get("startAt") or payload.get("start_at") or "").strip()
    raw_end = payload.get("endAt", payload.get("end_at"))
    end_at = str(raw_end).strip() if raw_end is not None else None

    if not title or not start_at:
        return _json_error("title and startAt are required", 400)

    try:
        with database_session() as db:
            event_row = CalendarEvent(
                user_id=user_id,
                title=title,
                start_at=start_at,
                end_at=end_at or None,
                start_time=start_at,
                end_time=end_at or None,
                status="scheduled",
                created_at=_utc_now_iso(),
            )
            db.add(event_row)
            db.flush()
            serialized = _serialize_calendar_event(event_row)
        return jsonify({"event": serialized}), 201
    except Exception as exc:
        return _json_error("Failed to create calendar event", 500, {"reason": str(exc)})


@app.route("/api/calendar-events/<int:event_id>", methods=["DELETE"])
@app.route("/api/calendar/<int:event_id>", methods=["DELETE"])
@app.route("/calendar-events/<int:event_id>", methods=["DELETE"])
def delete_calendar_event(event_id: int):
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    try:
        with database_session() as db:
            existing = db.scalar(
                select(CalendarEvent.id)
                .where(CalendarEvent.id == event_id, CalendarEvent.user_id == user_id)
                .limit(1)
            )
            if existing is None:
                return _json_error("Calendar event not found", 404)
            db.query(CalendarEvent).filter(
                CalendarEvent.id == event_id, CalendarEvent.user_id == user_id
            ).delete()
        return jsonify({"ok": True})
    except Exception as exc:
        return _json_error("Failed to delete calendar event", 500, {"reason": str(exc)})


@app.route("/calendar/events", methods=["GET", "POST"])
@app.route("/api/calendar/events", methods=["GET", "POST"])
def scheduled_events_collection():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    if request.method == "GET":
        try:
            with database_session() as db:
                rows = db.scalars(
                    select(CalendarEvent)
                    .where(CalendarEvent.user_id == user_id)
                    .order_by(CalendarEvent.start_time, CalendarEvent.id.desc())
                ).all()
            return jsonify({"events": [_serialize_task_event(row) for row in rows]})
        except Exception as exc:
            return _json_error("Failed to fetch calendar events", 500, {"reason": str(exc)})

    payload = _read_json()
    title = str(payload.get("title") or "").strip()
    try:
        start = _parse_event_time(payload.get("start_time"), "start_time")
        end = _parse_event_time(payload.get("end_time"), "end_time")
        if end <= start:
            raise ValueError("end_time must be after start_time")
    except ValueError as exc:
        return _json_error(str(exc), 400)
    if not title:
        return _json_error("Title is required", 400)

    status_value = str(payload.get("status") or "scheduled").strip()
    if status_value not in CALENDAR_EVENT_STATUSES:
        return _json_error("Invalid calendar event status", 400)
    linked_task_id = payload.get("linked_task_id")
    if linked_task_id is not None:
        try:
            linked_task_id = int(linked_task_id)
        except (TypeError, ValueError):
            return _json_error("linked_task_id must be an integer", 400)

    try:
        with database_session() as db:
            if linked_task_id is not None:
                task = db.scalar(
                    select(Task.id).where(Task.id == linked_task_id, Task.user_id == user_id)
                )
                if task is None:
                    return _json_error("Linked task not found", 404)
            start_value = str(payload["start_time"]).strip()
            end_value = str(payload["end_time"]).strip()
            row = CalendarEvent(
                user_id=user_id,
                title=title,
                start_at=start_value,
                end_at=end_value,
                start_time=start_value,
                end_time=end_value,
                linked_task_id=linked_task_id,
                status=status_value,
                created_at=_utc_now_iso(),
            )
            db.add(row)
            db.flush()
            serialized = _serialize_task_event(row)
        return jsonify({"event": serialized}), 201
    except Exception as exc:
        return _json_error("Failed to create calendar event", 500, {"reason": str(exc)})


@app.route("/calendar/events/<int:event_id>", methods=["PATCH", "DELETE"])
@app.route("/api/calendar/events/<int:event_id>", methods=["PATCH", "DELETE"])
def scheduled_event_item(event_id: int):
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    if request.method == "DELETE":
        try:
            with database_session() as db:
                existing = db.scalar(
                    select(CalendarEvent.id).where(
                        CalendarEvent.id == event_id,
                        CalendarEvent.user_id == user_id,
                    )
                )
                if existing is None:
                    return _json_error("Calendar event not found", 404)
                db.query(CalendarEvent).filter(
                    CalendarEvent.id == event_id,
                    CalendarEvent.user_id == user_id,
                ).delete()
            return jsonify({"ok": True})
        except Exception as exc:
            return _json_error("Failed to delete calendar event", 500, {"reason": str(exc)})

    payload = _read_json()
    allowed_fields = {"title", "start_time", "end_time", "linked_task_id", "status"}
    if not allowed_fields.intersection(payload):
        return _json_error("Nothing to update", 400)
    updates: Dict[str, Any] = {}
    if "title" in payload:
        title = str(payload.get("title") or "").strip()
        if not title:
            return _json_error("Title cannot be empty", 400)
        updates["title"] = title
    for field in ("start_time", "end_time"):
        if field in payload:
            updates[field] = str(payload.get(field) or "").strip()
    if "status" in payload:
        value = str(payload.get("status") or "").strip()
        if value not in CALENDAR_EVENT_STATUSES:
            return _json_error("Invalid calendar event status", 400)
        updates["status"] = value
    if "linked_task_id" in payload:
        value = payload.get("linked_task_id")
        if value in (None, ""):
            updates["linked_task_id"] = None
        else:
            try:
                updates["linked_task_id"] = int(value)
            except (TypeError, ValueError):
                return _json_error("linked_task_id must be an integer", 400)

    try:
        with database_session() as db:
            row = db.scalar(
                select(CalendarEvent).where(
                    CalendarEvent.id == event_id,
                    CalendarEvent.user_id == user_id,
                )
            )
            if row is None:
                return _json_error("Calendar event not found", 404)
            linked_task_id = updates.get("linked_task_id")
            if linked_task_id is not None:
                task = db.scalar(
                    select(Task.id).where(
                        Task.id == linked_task_id,
                        Task.user_id == user_id,
                    )
                )
                if task is None:
                    return _json_error("Linked task not found", 404)
            next_start = updates.get("start_time", row.start_time or row.start_at)
            next_end = updates.get("end_time", row.end_time or row.end_at)
            try:
                start = _parse_event_time(next_start, "start_time")
                end = _parse_event_time(next_end, "end_time")
                if end <= start:
                    return _json_error("end_time must be after start_time", 400)
            except ValueError as exc:
                return _json_error(str(exc), 400)
            for field, value in updates.items():
                setattr(row, field, value)
            if "start_time" in updates:
                row.start_at = row.start_time
            if "end_time" in updates:
                row.end_at = row.end_time or None
            db.flush()
            serialized = _serialize_task_event(row)
        return jsonify({"event": serialized})
    except Exception as exc:
        return _json_error("Failed to update calendar event", 500, {"reason": str(exc)})


@app.route("/api/summaries", methods=["GET"])
@app.route("/summaries", methods=["GET"])
def list_summaries():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    try:
        with database_session() as db:
            rows = db.scalars(
                select(Summary)
                .where(Summary.user_id == user_id)
                .order_by(Summary.id.desc())
                .limit(100)
            ).all()
        return jsonify({"summaries": [_serialize_summary(row) for row in rows]})
    except Exception as exc:
        return _json_error("Failed to fetch summaries", 500, {"reason": str(exc)})


@app.route("/api/summaries", methods=["POST"])
@app.route("/summaries", methods=["POST"])
def create_summary():
    user_id, user_error = _get_request_user_id()
    if user_error:
        return _unauthorized_response(user_error)

    payload = _read_json()
    source_text = str(payload.get("sourceText") or payload.get("source_text") or "").strip()
    summary_text = str(payload.get("summaryText") or payload.get("summary_text") or "").strip()
    provider = str(payload.get("provider") or "local").strip() or "local"
    if not source_text or not summary_text:
        return _json_error("sourceText and summaryText are required", 400)

    try:
        with database_session() as db:
            row = Summary(
                user_id=user_id,
                source_text=source_text,
                summary_text=summary_text,
                provider=provider,
                created_at=_utc_now_iso(),
            )
            db.add(row)
            db.flush()
            serialized = _serialize_summary(row)
        return jsonify({"summary": serialized}), 201
    except Exception as exc:
        return _json_error("Failed to store summary", 500, {"reason": str(exc)})


@app.route("/api/health", methods=["GET"])
def health():
    try:
        check_database()
    except Exception as exc:
        return jsonify({"ok": False, "database": "unavailable", "error": str(exc)}), 503
    return jsonify({"ok": True, "database": "available"})


@app.errorhandler(404)
def not_found(_error):
    return _json_error("Not found", 404)


@app.errorhandler(405)
def method_not_allowed(_error):
    return _json_error("Method not allowed", 405)


@app.errorhandler(500)
def internal_error(_error):
    return _json_error("Internal server error", 500)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")), debug=True)
