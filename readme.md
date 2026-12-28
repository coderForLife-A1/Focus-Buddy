# Focus Buddy

Focus Buddy is a productivity workspace for focused work, task planning, and personal progress tracking. Its Cipher command assistant brings timer controls and AI-powered help into a single dashboard.

## What Can Be Done

- **Focus with Cipher:** Use the hardened Cipher CLI (`help`, `clear`, `timer <1-240>`, `pause`/`resume`/`reset`, `session start [taskId]`/`session end`, `tasks`/`task add`/`task done`/`task delete`, `summarize`, `humanize`, `ask`) with `ArrowUp`/`ArrowDown` command history, state-aware session guardrails, typed terminal output logging, or supported browser speech recognition (“Hey Cipher”).

- **Plan your work:** Create, edit, complete, and schedule tasks with optional due dates, priorities, and time estimates.

- **Review your progress:** Browse focus-session history, per-session AI/local summaries, and view task and focus-time trends in the Velocity dashboard.

- **Keep a calendar:** Schedule persistent focus blocks, link them to tasks, and see them alongside Indian public holidays.

- **Summarize documents:** Paste text or upload a PDF or text file, adjust summary length, then copy or download the result as a PDF.

- **Manage your account:** Register and sign in with local credentials; Microsoft sign-in can be enabled by configuring MSAL.

- **Consistent UI & status feedback:** Unified semantic status palette (`FOCUSED`/success, `DISTRACTED`/`DROWSY`/warning, `TAMPERED`/error, `CALIBRATING`/info, `ABSENT`/idle) with loading skeletons, empty-state CTAs, and dismissible inline error banners.

## Technology

- **Frontend:** React 18, React Router, Vite, Tailwind CSS. 

- **Backend:** FastAPI application with the Flask API mounted for shared route handling. 

- **Persistence:** SQLite managed with SQLAlchemy; database tables are initialized and migrated automatically. 

- **Local focus monitoring:** OpenCV and MediaPipe Face Landmarker with EAR, solvePnP head-pose classification, fixed-size NumPy buffers, and per-user calibration stored in SQLite. 

- **Session integrity:** Authenticated camera sessions with signed five-second telemetry batches, monotonic sequences, and frame/heartbeat tamper detection. 

- **AI:** OpenRouter for Cipher and generated summaries, with an extractive local fallback for summaries. 

- **Deployment:** Vercel routing is configured in `vercel.json`.

## Getting Started

Simple start of backend flask server which is connected with the frontend and authentication. For easy access check the vercel deployment or else for running the local build follow the steps below.

### Requirements

- Node.js 18 or later and npm
- Python 3.10-3.13 (required by the local MediaPipe Face Landmarker runtime)

### Install and run

1. Install the Python dependencies:

   ```bash
   python -m pip install -r api/requirements.txt
   ```

   The local camera monitor is available from `api.focus_monitor.FocusMonitor`. It opens
   MediaPipe Face Landmarker when constructed without a detector and caches the model
   under `~/.cache/focus-buddy/mediapipe`; set `FOCUSBUDDY_FACE_LANDMARKER_MODEL` to use
   a local model asset. Tests can inject a detector or call `process_landmarks` without
   a webcam. Calibration profiles contain 150 neutral-posture frame samples and are
   scoped to the authenticated user.

2. Create the backend environment file:

   ```bash
   cp api/.env.example api/.env
   ```

   Configure the values described below as needed. A strong, persistent `JWT_SECRET_KEY` is recommended, especially for deployments.

3. Start the API from the repository root:

   ```bash
   python -m uvicorn api.main:app --reload
   ```

   The API is available at `http://127.0.0.1:8000`.

4. In a separate terminal, install frontend dependencies and start Vite:

   ```bash
   npm ci
   npm run dev
   ```

5. Open `http://localhost:5173`. Vite proxies `/api` requests to the local backend.

## Configuration

`api/.env.example` lists the supported backend settings:

| Variable | Purpose |
| --- | --- |
| `JWT_SECRET_KEY` | Secret used to sign access tokens. Set a long, random value for a stable secret across restarts and deployments. |
| `JWT_EXPIRES_SECONDS` | Access-token lifetime in seconds. Defaults to `43200` (12 hours). |
| `FOCUSBUDDY_DB_PATH` | Optional SQLite database path. By default, the database is stored at `api/focusbuddy.db`. |
| `OPENROUTER_API_KEY` | Optional API key for AI-generated Cipher replies and summaries. Without it, summaries use a local extractive fallback. |
| `CORS_ALLOW_ORIGINS` | Optional comma-separated list of allowed browser origins. Local Vite origins are allowed by default. |
| `MSAL_CLIENT_ID` | Optional Microsoft application client ID. Configure this together with the client secret to enable Microsoft sign-in. |
| `MSAL_CLIENT_SECRET` | Optional Microsoft application client secret. |
| `MSAL_TENANT_ID` | Microsoft tenant ID; defaults to `common`. |
| `MSAL_REDIRECT_URI` | Optional Microsoft sign-in callback URI. |

Local email-and-password authentication works without Microsoft configuration. Keep secrets in `api/.env` and do not commit them.

## API Overview

The local FastAPI server and Vercel Flask entry point expose the following routes:

| Area | Routes |
| --- | --- |
| Health | `GET /api/health` |
| Authentication | `GET /api/auth/config`, `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` |
| Microsoft sign-in | `GET /api/auth/msal/login`, `GET /api/auth/msal/callback`, `POST /api/auth/msal/exchange` |
| Calibration | `GET /api/calibration`, `POST /api/calibration` |
| Focus monitoring | `POST /api/sessions/start`, `POST /api/sessions/{id}/frame`, `POST /api/sessions/{id}/telemetry`, `GET /api/sessions` (optional `from`/`to` dates in `YYYY-MM-DD`), `GET /api/sessions/{id}`, `POST /api/sessions/{id}/complete`, `GET /api/sessions/{id}/summary` |
| Cipher and AI | `GET /api/ai-config`, `POST /api/ai-summarize`, `POST /api/cipher`, `POST /api/cipher/intent` |
| Focus and insights | `GET`, `POST`, and `DELETE /api/focus-sessions`; `GET /api/analytics/overview`; `GET /api/velocity` |
| Tasks | Authenticated `GET`, `POST /tasks`; `PATCH`, `DELETE /tasks/{id}` (also available under `/api`) |
| Calendar focus blocks | Authenticated `GET`, `POST /calendar/events`; `PATCH`, `DELETE /calendar/events/{id}` (also available under `/api`) |

Authenticated API requests use bearer tokens. Tasks, calendar events, and focus sessions are scoped to the signed-in account. Focus sessions started from a task retain that task's ID.
The analytics overview aggregates per-user focus minutes, average focus score, active-day streak, tamper incidents, task completion rate, and the last seven days of focus time. Dashboard and History consume these authenticated aggregates and session records; users with no activity receive zero-valued metrics and an empty chart.
The focus monitor starts a per-user calibration when no saved baseline exists, then accepts signed HMAC-SHA256 metric batches with strictly increasing sequence numbers. The session producer receives its per-session `hmac_secret` once from the authenticated start response; each five-second batch signs `session_id`, `seq`, millisecond `timestamp`, focused/distracted/drowsy/absent seconds, `avg_ear`, and `tamper_flags`. Signatures use UTF-8 fields separated by `|`, with durations formatted to three decimal places, `avg_ear` to five decimal places, and `tamper_flags` serialized as compact JSON. The backend persists the secret and aggregates in SQLite, rejects invalid signatures/replays with `403`, and marks sustained frozen frames or telemetry gaps over eight seconds as tampering. Tampered sessions cannot receive further focus credit and remain tampered when finalized.

Completed focus sessions receive a persisted, user-scoped summary with a focus grade, signal breakdown, integrity status, and next-session actions. Summary generation uses the local deterministic engine; it may optionally ask an Ollama runtime at `127.0.0.1:11434` to rephrase the narrative. It does not send session data to cloud AI providers.

## Tests and Build

Run the backend CV and end-to-end session tests with `pytest`:

```bash
python -m pytest tests/test_cv_engine.py tests/test_session_e2e.py -v
```

Run the full backend unit test suite:

```bash
python -m unittest discover -s api -p 'test_*.py'
python -m unittest discover -s tests -p 'test_*.py'
```

Run the Cipher CLI parser & guardrail unit tests (Node.js 18+):

```bash
node --test src/lib/cipherCommands.test.js
```

Create a production frontend build:

```bash
npm run build
```

## Project Layout

```text
src/
  components/       Shared UI, CommandBar, FocusSessionMonitor, UiFeedback, and dashboards
  context/          Authentication state
  lib/              API/auth helpers, Cipher CLI parser/guardrails (cipherCommands.js), and shared theme (uiTheme.js)
  pages/            Login and productivity pages
api/
  auth.py           Local and Microsoft authentication
  database.py       SQLite models, setup, and migrations
  focus_monitor.py  Local OpenCV/MediaPipe focus engine and calibration
  index.py          Flask API routes
  main.py           FastAPI server (Pydantic v2) and Flask integration
  schema.sql        Database schema reference
  test_*.py         Backend tests, including headless focus-monitor tests
tests/
  test_cv_engine.py Headless CV classification and calibration tests
  test_session_e2e.py Session lifecycle and HMAC anti-tamper E2E tests
```
