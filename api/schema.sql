PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  email TEXT UNIQUE,
  name TEXT,
  password_hash TEXT,
  auth_provider TEXT NOT NULL DEFAULT 'local',
  created_at TEXT,
  updated_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ix_users_email
  ON users (email);

CREATE TABLE IF NOT EXISTS focus_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  client_session_id TEXT,
  started_at TEXT NOT NULL,
  ended_at TEXT NOT NULL,
  session_ms INTEGER NOT NULL CHECK (session_ms >= 0),
  focus_ms INTEGER NOT NULL CHECK (focus_ms >= 0),
  focus_rate REAL NOT NULL CHECK (focus_rate >= 0 AND focus_rate <= 100),
  distraction_count INTEGER NOT NULL CHECK (distraction_count >= 0),
  final_state TEXT NOT NULL DEFAULT 'COMPLETED',
  created_at TEXT NOT NULL,
  UNIQUE (user_id, client_session_id)
);

CREATE TABLE IF NOT EXISTS focus_runs (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  state TEXT NOT NULL,
  started_at TEXT NOT NULL,
  ended_at TEXT,
  last_heartbeat_at TEXT,
  hmac_secret TEXT,
  tamper_reason TEXT,
  sequence INTEGER NOT NULL DEFAULT 0,
  focus_score REAL NOT NULL DEFAULT 0,
  ear_average REAL NOT NULL DEFAULT 0,
  focused_seconds REAL NOT NULL DEFAULT 0,
  distracted_seconds REAL NOT NULL DEFAULT 0,
  drowsy_seconds REAL NOT NULL DEFAULT 0,
  absent_seconds REAL NOT NULL DEFAULT 0,
  distraction_count INTEGER NOT NULL DEFAULT 0,
  frame_count INTEGER NOT NULL DEFAULT 0,
  focused_frame_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS focus_telemetry (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  run_id TEXT NOT NULL REFERENCES focus_runs(id) ON DELETE CASCADE,
  sequence INTEGER NOT NULL,
  focus_score REAL NOT NULL,
  ear_average REAL NOT NULL,
  distraction_count INTEGER NOT NULL,
  state TEXT NOT NULL,
  received_at TEXT NOT NULL,
  timestamp INTEGER,
  focused_seconds REAL NOT NULL DEFAULT 0,
  distracted_seconds REAL NOT NULL DEFAULT 0,
  drowsy_seconds REAL NOT NULL DEFAULT 0,
  absent_seconds REAL NOT NULL DEFAULT 0,
  tamper_flags TEXT NOT NULL DEFAULT '[]',
  UNIQUE (run_id, sequence)
);

CREATE TABLE IF NOT EXISTS focus_session_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  run_id TEXT NOT NULL REFERENCES focus_runs(id) ON DELETE CASCADE,
  event_type TEXT NOT NULL,
  details TEXT,
  occurred_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_summaries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL UNIQUE REFERENCES focus_runs(id) ON DELETE CASCADE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  summary_text TEXT NOT NULL,
  focus_grade TEXT NOT NULL,
  action_items_json TEXT NOT NULL,
  engine_used TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS focus_calibrations (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  neutral_ear REAL NOT NULL,
  neutral_pitch REAL NOT NULL,
  neutral_yaw REAL NOT NULL,
  neutral_roll REAL NOT NULL,
  calibrated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_calibrations (
  user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  baseline_ear REAL NOT NULL,
  baseline_pitch REAL NOT NULL,
  baseline_yaw REAL NOT NULL,
  ear_threshold REAL NOT NULL,
  yaw_tolerance REAL NOT NULL,
  pitch_tolerance REAL NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS todos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  is_done BOOLEAN NOT NULL DEFAULT 0,
  due_date TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  priority TEXT NOT NULL DEFAULT 'medium',
  due_date TEXT,
  estimated_minutes INTEGER,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calendar_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  start_at TEXT NOT NULL,
  end_at TEXT,
  start_time TEXT,
  end_time TEXT,
  linked_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  status TEXT NOT NULL DEFAULT 'scheduled',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS summaries (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  source_text TEXT NOT NULL,
  summary_text TEXT NOT NULL,
  provider TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_focus_sessions_user_ended
  ON focus_sessions (user_id, ended_at);
CREATE INDEX IF NOT EXISTS ix_focus_runs_user_started
  ON focus_runs (user_id, started_at);
CREATE INDEX IF NOT EXISTS ix_focus_telemetry_user_run
  ON focus_telemetry (user_id, run_id);
CREATE INDEX IF NOT EXISTS ix_focus_session_events_user_run
  ON focus_session_events (user_id, run_id);
CREATE INDEX IF NOT EXISTS ix_session_summaries_user_session
  ON session_summaries (user_id, session_id);
CREATE INDEX IF NOT EXISTS ix_todos_user_done_id
  ON todos (user_id, is_done, id);
CREATE INDEX IF NOT EXISTS ix_todos_user_due_date
  ON todos (user_id, due_date);
CREATE INDEX IF NOT EXISTS ix_tasks_user_status_id
  ON tasks (user_id, status, id);
CREATE INDEX IF NOT EXISTS ix_tasks_user_due_date
  ON tasks (user_id, due_date);
CREATE INDEX IF NOT EXISTS ix_calendar_events_user_start
  ON calendar_events (user_id, start_at);
CREATE INDEX IF NOT EXISTS ix_calendar_events_user_start_time
  ON calendar_events (user_id, start_time);
CREATE INDEX IF NOT EXISTS ix_summaries_user_created
  ON summaries (user_id, created_at);
