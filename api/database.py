import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from sqlalchemy import (
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
    select,
    text,
)
from sqlalchemy.engine import Engine, URL
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


_configured_database_path = Path(
    os.getenv("FOCUSBUDDY_DB_PATH", str(Path(__file__).with_name("focusbuddy.db")))
).expanduser()
DATABASE_PATH = (
    _configured_database_path
    if _configured_database_path.is_absolute()
    else Path(__file__).parent / _configured_database_path
).resolve()
DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    URL.create("sqlite", database=str(DATABASE_PATH)),
    connect_args={"check_same_thread": False},
)
event.listen(
    engine,
    "connect",
    lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"),
)
SessionFactory = sessionmaker(bind=engine, expire_on_commit=False)
_initialization_lock = threading.RLock()
_initialized_engines: set[int] = set()


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    __table_args__ = (Index("ix_users_email", "email", unique=True),)

    id: Mapped[str] = mapped_column(String, primary_key=True)
    email: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    name: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    password_hash: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    auth_provider: Mapped[str] = mapped_column(String, nullable=False, default="local")
    created_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    updated_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)


class FocusSession(Base):
    __tablename__ = "focus_sessions"
    __table_args__ = (
        CheckConstraint("session_ms >= 0", name="ck_focus_sessions_session_ms"),
        CheckConstraint("focus_ms >= 0", name="ck_focus_sessions_focus_ms"),
        CheckConstraint("focus_rate >= 0 AND focus_rate <= 100", name="ck_focus_sessions_focus_rate"),
        CheckConstraint("distraction_count >= 0", name="ck_focus_sessions_distractions"),
        UniqueConstraint("user_id", "client_session_id", name="uq_focus_session_user_client"),
        Index("ix_focus_sessions_user_ended", "user_id", "ended_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    task_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    client_session_id: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    started_at: Mapped[str] = mapped_column(String, nullable=False)
    ended_at: Mapped[str] = mapped_column(String, nullable=False)
    session_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    focus_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    focus_rate: Mapped[float] = mapped_column(Float, nullable=False)
    distraction_count: Mapped[int] = mapped_column(Integer, nullable=False)
    final_state: Mapped[str] = mapped_column(String, nullable=False, default="COMPLETED")
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class FocusRun(Base):
    __tablename__ = "focus_runs"
    __table_args__ = (
        Index("ix_focus_runs_user_started", "user_id", "started_at"),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    task_id: Mapped[Optional[int]] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    state: Mapped[str] = mapped_column(String, nullable=False)
    tamper_reason: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    started_at: Mapped[str] = mapped_column(String, nullable=False)
    ended_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    last_heartbeat_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    hmac_secret: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    focus_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ear_average: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    focused_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    distracted_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    drowsy_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    absent_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    distraction_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    frame_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    focused_frame_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class FocusTelemetry(Base):
    __tablename__ = "focus_telemetry"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_focus_telemetry_run_sequence"),
        Index("ix_focus_telemetry_user_run", "user_id", "run_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[str] = mapped_column(ForeignKey("focus_runs.id", ondelete="CASCADE"), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    focus_score: Mapped[float] = mapped_column(Float, nullable=False)
    ear_average: Mapped[float] = mapped_column(Float, nullable=False)
    distraction_count: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    received_at: Mapped[str] = mapped_column(String, nullable=False)
    timestamp: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    focused_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    distracted_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    drowsy_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    absent_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    tamper_flags: Mapped[str] = mapped_column(Text, nullable=False, default="[]")


class FocusSessionEvent(Base):
    __tablename__ = "focus_session_events"
    __table_args__ = (
        Index("ix_focus_session_events_user_run", "user_id", "run_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    run_id: Mapped[str] = mapped_column(ForeignKey("focus_runs.id", ondelete="CASCADE"), nullable=False)
    event_type: Mapped[str] = mapped_column(String, nullable=False)
    details: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[str] = mapped_column(String, nullable=False)


class SessionSummary(Base):
    __tablename__ = "session_summaries"
    __table_args__ = (
        UniqueConstraint("session_id", name="uq_session_summaries_session"),
        Index("ix_session_summaries_user_session", "user_id", "session_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("focus_runs.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False)
    focus_grade: Mapped[str] = mapped_column(String, nullable=False)
    action_items_json: Mapped[str] = mapped_column(Text, nullable=False)
    engine_used: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class FocusCalibration(Base):
    __tablename__ = "focus_calibrations"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    neutral_ear: Mapped[float] = mapped_column(Float, nullable=False)
    neutral_pitch: Mapped[float] = mapped_column(Float, nullable=False)
    neutral_yaw: Mapped[float] = mapped_column(Float, nullable=False)
    neutral_roll: Mapped[float] = mapped_column(Float, nullable=False)
    calibrated_at: Mapped[str] = mapped_column(String, nullable=False)


class UserCalibration(Base):
    __tablename__ = "user_calibrations"

    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    baseline_ear: Mapped[float] = mapped_column(Float, nullable=False)
    baseline_pitch: Mapped[float] = mapped_column(Float, nullable=False)
    baseline_yaw: Mapped[float] = mapped_column(Float, nullable=False)
    ear_threshold: Mapped[float] = mapped_column(Float, nullable=False)
    yaw_tolerance: Mapped[float] = mapped_column(Float, nullable=False)
    pitch_tolerance: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


class Todo(Base):
    __tablename__ = "todos"
    __table_args__ = (
        Index("ix_todos_user_done_id", "user_id", "is_done", "id"),
        Index("ix_todos_user_due_date", "user_id", "due_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    is_done: Mapped[bool] = mapped_column(nullable=False, default=False)
    due_date: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)
    updated_at: Mapped[str] = mapped_column(String, nullable=False)


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_user_status_id", "user_id", "status", "id"),
        Index("ix_tasks_user_due_date", "user_id", "due_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="pending", server_default="pending"
    )
    priority: Mapped[str] = mapped_column(
        String, nullable=False, default="medium", server_default="medium"
    )
    due_date: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    estimated_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class CalendarEvent(Base):
    __tablename__ = "calendar_events"
    __table_args__ = (Index("ix_calendar_events_user_start_time", "user_id", "start_time"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    start_at: Mapped[str] = mapped_column(String, nullable=False)
    end_at: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    start_time: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    end_time: Mapped[Optional[str]] = mapped_column(String, nullable=True)
    linked_task_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="scheduled", server_default="scheduled"
    )
    created_at: Mapped[str] = mapped_column(String, nullable=False)


class Summary(Base):
    __tablename__ = "summaries"
    __table_args__ = (Index("ix_summaries_user_created", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    summary_text: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[str] = mapped_column(String, nullable=False)


def _column_expr(columns: set[str], column: str, fallback: str) -> str:
    if column == "user_id":
        return "COALESCE(user_id, 'legacy')" if column in columns else "'legacy'"
    return column if column in columns else fallback


def _migrate_user_scoped_table(connection, table_name: str) -> None:
    inspector = inspect(connection)
    if table_name not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns(table_name)}
    if "user_id" in columns:
        connection.exec_driver_sql(
            f"INSERT OR IGNORE INTO users (id) "
            f"SELECT DISTINCT user_id FROM {table_name} "
            "WHERE user_id IS NOT NULL AND user_id != ''"
        )
    user_column = next(
        (column for column in inspector.get_columns(table_name) if column["name"] == "user_id"),
        None,
    )
    foreign_keys = inspector.get_foreign_keys(table_name)
    has_user_foreign_key = any(
        key.get("referred_table") == "users" and key.get("constrained_columns") == ["user_id"]
        for key in foreign_keys
    )
    if user_column and not user_column["nullable"] and has_user_foreign_key:
        return

    connection.exec_driver_sql(f"DROP TABLE IF EXISTS {table_name}__new")
    if table_name == "focus_sessions":
        connection.exec_driver_sql(
            """CREATE TABLE focus_sessions__new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                client_session_id TEXT,
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                session_ms INTEGER NOT NULL CHECK (session_ms >= 0),
                focus_ms INTEGER NOT NULL CHECK (focus_ms >= 0),
                focus_rate REAL NOT NULL CHECK (focus_rate >= 0 AND focus_rate <= 100),
                distraction_count INTEGER NOT NULL CHECK (distraction_count >= 0),
                created_at TEXT NOT NULL,
                UNIQUE (user_id, client_session_id)
            )"""
        )
        columns_to_copy = [
            ("id", "NULL"),
            ("user_id", "'legacy'"),
            ("client_session_id", "NULL"),
            ("started_at", "''"),
            ("ended_at", "''"),
            ("session_ms", "0"),
            ("focus_ms", "0"),
            ("focus_rate", "0"),
            ("distraction_count", "0"),
            ("created_at", "CURRENT_TIMESTAMP"),
        ]
    else:
        connection.exec_driver_sql(
            """CREATE TABLE todos__new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                is_done BOOLEAN NOT NULL DEFAULT 0,
                due_date TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        columns_to_copy = [
            ("id", "NULL"),
            ("user_id", "'legacy'"),
            ("title", "''"),
            ("is_done", "0"),
            ("due_date", "NULL"),
            ("created_at", "CURRENT_TIMESTAMP"),
            ("updated_at", "CURRENT_TIMESTAMP"),
        ]

    target_columns = ", ".join(column for column, _ in columns_to_copy)
    source_expressions = ", ".join(
        _column_expr(columns, column, fallback) for column, fallback in columns_to_copy
    )
    connection.exec_driver_sql(
        f"INSERT INTO {table_name}__new ({target_columns}) "
        f"SELECT {source_expressions} FROM {table_name}"
    )
    connection.exec_driver_sql(f"DROP TABLE {table_name}")
    connection.exec_driver_sql(f"ALTER TABLE {table_name}__new RENAME TO {table_name}")


def _migrate_users_table(connection) -> None:
    inspector = inspect(connection)
    if "users" not in inspector.get_table_names():
        return

    existing_columns = {column["name"] for column in inspector.get_columns("users")}
    migrations = [
        ("email", "TEXT"),
        ("name", "TEXT"),
        ("password_hash", "TEXT"),
        ("auth_provider", "TEXT NOT NULL DEFAULT 'local'"),
        ("created_at", "TEXT"),
        ("updated_at", "TEXT"),
    ]
    for column_name, column_def in migrations:
        if column_name not in existing_columns:
            connection.exec_driver_sql(f"ALTER TABLE users ADD COLUMN {column_name} {column_def}")


def initialize_database(database_engine: Engine = engine) -> None:
    engine_key = id(database_engine)
    with _initialization_lock:
        if engine_key in _initialized_engines:
            return

        tasks_table_existed = "tasks" in inspect(database_engine).get_table_names()
        Base.metadata.create_all(database_engine)
        with database_engine.begin() as connection:
            _migrate_users_table(connection)
            connection.exec_driver_sql(
                "INSERT OR IGNORE INTO users (id, auth_provider) VALUES ('legacy', 'legacy')"
            )
            _migrate_user_scoped_table(connection, "focus_sessions")
            _migrate_user_scoped_table(connection, "todos")
            _migrate_tasks_table(connection)
            _migrate_calendar_event_columns(connection)
            _migrate_focus_run_tables(connection)
            _migrate_task_link_columns(connection)
            if not tasks_table_existed:
                _migrate_todos_to_tasks(connection)

        for table in Base.metadata.tables.values():
            for index in table.indexes:
                index.create(bind=database_engine, checkfirst=True)
        _initialized_engines.add(engine_key)


def _migrate_focus_run_tables(connection) -> None:
    inspector = inspect(connection)
    migrations = {
        "focus_runs": {
            "hmac_secret": "TEXT",
            "tamper_reason": "TEXT",
            "focused_seconds": "REAL NOT NULL DEFAULT 0",
            "distracted_seconds": "REAL NOT NULL DEFAULT 0",
            "drowsy_seconds": "REAL NOT NULL DEFAULT 0",
            "absent_seconds": "REAL NOT NULL DEFAULT 0",
        },
        "focus_sessions": {
            "final_state": "TEXT NOT NULL DEFAULT 'COMPLETED'",
        },
        "focus_telemetry": {
            "timestamp": "INTEGER",
            "focused_seconds": "REAL NOT NULL DEFAULT 0",
            "distracted_seconds": "REAL NOT NULL DEFAULT 0",
            "drowsy_seconds": "REAL NOT NULL DEFAULT 0",
            "absent_seconds": "REAL NOT NULL DEFAULT 0",
            "tamper_flags": "TEXT NOT NULL DEFAULT '[]'",
        },
    }
    for table_name, columns in migrations.items():
        existing = {column["name"] for column in inspector.get_columns(table_name)}
        for column_name, definition in columns.items():
            if column_name not in existing:
                connection.exec_driver_sql(
                    f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}"
                )


def _migrate_tasks_table(connection) -> None:
    inspector = inspect(connection)
    if "tasks" not in inspector.get_table_names():
        return

    existing = {column["name"] for column in inspector.get_columns("tasks")}
    migrations = {
        "status": "TEXT NOT NULL DEFAULT 'pending'",
        "priority": "TEXT NOT NULL DEFAULT 'medium'",
        "due_date": "TEXT",
        "estimated_minutes": "INTEGER",
        "created_at": "TEXT NOT NULL DEFAULT ''",
    }
    for column_name, definition in migrations.items():
        if column_name not in existing:
            connection.exec_driver_sql(
                f"ALTER TABLE tasks ADD COLUMN {column_name} {definition}"
            )
    connection.exec_driver_sql(
        "UPDATE tasks SET created_at = CURRENT_TIMESTAMP WHERE created_at = ''"
    )


def _migrate_todos_to_tasks(connection) -> None:
    if "todos" not in inspect(connection).get_table_names():
        return
    columns = {column["name"] for column in inspect(connection).get_columns("todos")}
    if not {"id", "user_id", "title"}.issubset(columns):
        return
    status_expression = (
        "CASE WHEN is_done THEN 'completed' ELSE 'pending' END"
        if "is_done" in columns
        else "'pending'"
    )
    due_date_expression = "due_date" if "due_date" in columns else "NULL"
    created_at_expression = "created_at" if "created_at" in columns else "CURRENT_TIMESTAMP"
    connection.exec_driver_sql(
        f"""INSERT OR IGNORE INTO tasks
            (id, user_id, title, status, priority, due_date, estimated_minutes, created_at)
        SELECT id, user_id, title, {status_expression},
            'medium', {due_date_expression}, NULL, {created_at_expression}
        FROM todos"""
    )


def _migrate_calendar_event_columns(connection) -> None:
    inspector = inspect(connection)
    if "calendar_events" not in inspector.get_table_names():
        return

    existing = {column["name"] for column in inspector.get_columns("calendar_events")}
    migrations = {
        "start_time": "TEXT",
        "end_time": "TEXT",
        "linked_task_id": "INTEGER REFERENCES tasks(id) ON DELETE SET NULL",
        "status": "TEXT NOT NULL DEFAULT 'scheduled'",
    }
    for column_name, definition in migrations.items():
        if column_name not in existing:
            connection.exec_driver_sql(
                f"ALTER TABLE calendar_events ADD COLUMN {column_name} {definition}"
            )
    connection.exec_driver_sql(
        "UPDATE calendar_events SET start_time = start_at WHERE start_time IS NULL"
    )
    connection.exec_driver_sql(
        "UPDATE calendar_events SET end_time = end_at WHERE end_time IS NULL"
    )


def _migrate_task_link_columns(connection) -> None:
    inspector = inspect(connection)
    for table_name in ("focus_runs", "focus_sessions"):
        if table_name not in inspector.get_table_names():
            continue
        existing = {column["name"] for column in inspector.get_columns(table_name)}
        if "task_id" not in existing:
            connection.exec_driver_sql(
                f"ALTER TABLE {table_name} ADD COLUMN task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL"
            )


@contextmanager
def database_session() -> Iterator[Session]:
    initialize_database()
    session = SessionFactory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def ensure_user(
    user_id: str,
    *,
    email: Optional[str] = None,
    name: Optional[str] = None,
    auth_provider: Optional[str] = None,
) -> User:
    with database_session() as db:
        user = db.get(User, user_id)
        if user is None:
            user = User(
                id=user_id,
                email=email,
                name=name,
                auth_provider=auth_provider or "local",
            )
            db.add(user)
            db.flush()
            return user

        if email and not user.email:
            user.email = email
        if name and not user.name:
            user.name = name
        if auth_provider and not user.auth_provider:
            user.auth_provider = auth_provider
        db.flush()
        return user


def save_focus_calibration(
    user_id: str,
    *,
    neutral_ear: float,
    neutral_pitch: float,
    neutral_yaw: float,
    neutral_roll: float,
) -> dict[str, float | str]:
    with database_session() as db:
        if db.get(User, user_id) is None:
            raise ValueError(f"Cannot save focus calibration for unknown user: {user_id}")

        calibration = db.get(FocusCalibration, user_id)
        if calibration is None:
            calibration = FocusCalibration(user_id=user_id)
            db.add(calibration)
        calibration.neutral_ear = neutral_ear
        calibration.neutral_pitch = neutral_pitch
        calibration.neutral_yaw = neutral_yaw
        calibration.neutral_roll = neutral_roll
        calibration.calibrated_at = datetime.now(timezone.utc).isoformat()
        db.flush()
        return {
            "user_id": calibration.user_id,
            "neutral_ear": calibration.neutral_ear,
            "neutral_pitch": calibration.neutral_pitch,
            "neutral_yaw": calibration.neutral_yaw,
            "neutral_roll": calibration.neutral_roll,
            "calibrated_at": calibration.calibrated_at,
        }


def get_focus_calibration(user_id: str) -> Optional[dict[str, float | str]]:
    with database_session() as db:
        calibration = db.get(FocusCalibration, user_id)
        if calibration is None:
            return None
        return {
            "user_id": calibration.user_id,
            "neutral_ear": calibration.neutral_ear,
            "neutral_pitch": calibration.neutral_pitch,
            "neutral_yaw": calibration.neutral_yaw,
            "neutral_roll": calibration.neutral_roll,
            "calibrated_at": calibration.calibrated_at,
        }


def save_user_calibration(
    user_id: str,
    *,
    baseline_ear: float,
    baseline_pitch: float,
    baseline_yaw: float,
    ear_threshold: float,
    yaw_tolerance: float,
    pitch_tolerance: float,
) -> dict[str, float | str]:
    with database_session() as db:
        if db.get(User, user_id) is None:
            raise ValueError(f"Cannot save calibration for unknown user: {user_id}")

        updated_at = datetime.now(timezone.utc).isoformat()
        calibration = db.get(UserCalibration, user_id)
        if calibration is None:
            calibration = UserCalibration(user_id=user_id)
            db.add(calibration)
        calibration.baseline_ear = baseline_ear
        calibration.baseline_pitch = baseline_pitch
        calibration.baseline_yaw = baseline_yaw
        calibration.ear_threshold = ear_threshold
        calibration.yaw_tolerance = yaw_tolerance
        calibration.pitch_tolerance = pitch_tolerance
        calibration.updated_at = updated_at

        # Keep the original session-calibration record readable by existing clients.
        legacy = db.get(FocusCalibration, user_id)
        if legacy is None:
            legacy = FocusCalibration(
                user_id=user_id,
                neutral_ear=baseline_ear,
                neutral_pitch=baseline_pitch,
                neutral_yaw=baseline_yaw,
                neutral_roll=0.0,
                calibrated_at=updated_at,
            )
            db.add(legacy)
        else:
            legacy.neutral_ear = baseline_ear
            legacy.neutral_pitch = baseline_pitch
            legacy.neutral_yaw = baseline_yaw
            legacy.calibrated_at = updated_at
        db.flush()
        return {
            "user_id": calibration.user_id,
            "baseline_ear": calibration.baseline_ear,
            "baseline_pitch": calibration.baseline_pitch,
            "baseline_yaw": calibration.baseline_yaw,
            "ear_threshold": calibration.ear_threshold,
            "yaw_tolerance": calibration.yaw_tolerance,
            "pitch_tolerance": calibration.pitch_tolerance,
            "updated_at": calibration.updated_at,
        }


def get_user_calibration(user_id: str) -> Optional[dict[str, float | str]]:
    with database_session() as db:
        calibration = db.get(UserCalibration, user_id)
        if calibration is None:
            return None
        return {
            "user_id": calibration.user_id,
            "baseline_ear": calibration.baseline_ear,
            "baseline_pitch": calibration.baseline_pitch,
            "baseline_yaw": calibration.baseline_yaw,
            "ear_threshold": calibration.ear_threshold,
            "yaw_tolerance": calibration.yaw_tolerance,
            "pitch_tolerance": calibration.pitch_tolerance,
            "updated_at": calibration.updated_at,
        }


def check_database() -> None:
    with engine.connect() as connection:
        connection.execute(select(text("1"))).scalar_one()
        existing_tables = set(inspect(connection).get_table_names())
        required_tables = {
            "users",
            "focus_sessions",
            "focus_calibrations",
            "user_calibrations",
            "user_calibrations",
            "focus_runs",
            "focus_telemetry",
            "focus_session_events",
            "session_summaries",
            "todos",
            "tasks",
            "calendar_events",
            "summaries",
        }
        missing_tables = sorted(required_tables - existing_tables)
        if missing_tables:
            raise RuntimeError(f"Required database tables are missing: {', '.join(missing_tables)}")
