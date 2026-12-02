# FocusBuddy

FocusBuddy is a productivity web app with a static frontend and a Python API backend.

## Current Stack

- Frontend: React + Vite + Tailwind (`src/`)
- Backend: FastAPI entrypoint in `api/main.py`, with existing Flask routes mounted for compatibility
- Database: local SQLite database managed by SQLAlchemy
- Deployment routing: `vercel.json` routes `/api/*` to `api/index.py` and serves SPA from `dist/`

## Project Structure

```
Focus Buddy/
├── src/
│   ├── App.jsx
│   ├── main.jsx
│   ├── index.css
│   └── components/
│       └── Dashboard.jsx
├── api/
│   ├── .env
│   ├── index.py
│   ├── main.py
│   ├── database.py
│   ├── requirements.txt
│   └── schema.sql
├── frontend/
│   ├── index.html
│   ├── todo.html
│   ├── history.html
│   ├── calendar.html
│   └── ai_summarizer.html
├── index.html
├── package.json
├── vite.config.js
├── tailwind.config.js
├── postcss.config.js
├── vercel.json
├── LICENSE
└── readme.md
```

## Features

- Focus dashboard with Cipher command routing
- Hey Cipher wake-word voice listening in the dashboard
- Focus history analytics (React route)
- Todo management with due dates (React route)
- Calendar view with holiday overlay (React route)
- AI summarizer with provider inference and local fallback (React route)

## API Routes

All backend routes are exposed under `/api`:

- OPTIONS `/api/<path>`
- GET `/api/health`
- GET `/api/ai-config`
- POST `/api/ai-summarize`
- POST `/api/cipher`
- POST `/api/cipher/intent` (intent classification via `meta-llama/llama-3.1-8b-instruct:free`)
- GET `/api/focus-sessions`
- POST `/api/focus-sessions`
- DELETE `/api/focus-sessions`
- GET `/api/todos`
- POST `/api/todos`
- PATCH `/api/todos/{id}`
- DELETE `/api/todos/{id}`
- GET `/api/tasks` (alias of todos)
- POST `/api/tasks` (alias of todos)
- PATCH `/api/tasks/{id}` (alias of todos)
- DELETE `/api/tasks/{id}` (alias of todos)

## Environment Variables

The SQLite database is created and migrated automatically. Optionally set `FOCUSBUDDY_DB_PATH` in `api/.env` to choose another database file.

Optional variables:

- `OPENROUTER_API_KEY`
- `AI_PROVIDER` (`openrouter`)
- `FLASK_SECRET_KEY` or `SESSION_SECRET` (strongly recommended for stable app sessions)
- `CORS_ALLOW_ORIGINS` (comma-separated, for example `http://localhost:5500`)
- `PORT` (default `5000`, used by the legacy Flask entrypoint)

`api/schema.sql` documents the SQLite schema. Existing local session and task tables are migrated automatically; rows without an owner are assigned to the `legacy` user.
The current login is a local demo gate, not account authentication. API data is isolated by a signed, cookie-backed guest ID; bearer-token authentication is not enabled.

## Local Development

1. Install backend dependencies:

```bash
python -m pip install -r api/requirements.txt
```

2. Start backend API:

```bash
python -m uvicorn api.main:app --reload
```

3. Install frontend dependencies:

```bash
npm install
```

4. Start Vite frontend:

```bash
npm run dev
```

5. Open app:

```text
http://localhost:5173
```

## Troubleshooting

- API health check:

```bash
curl http://127.0.0.1:8000/health
```

The health endpoint runs `SELECT 1` and verifies the required SQLite tables, returning HTTP 503 with error details when the check fails.

- Database route checks:

```bash
curl http://127.0.0.1:8000/api/todos
curl http://127.0.0.1:8000/api/focus-sessions
```

If both routes return JSON (not 500 errors), database connectivity and schema are configured correctly.
