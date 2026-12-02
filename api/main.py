import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.middleware.wsgi import WSGIMiddleware

from api.database import check_database, initialize_database
from api.index import app as flask_app


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        initialize_database()
    except Exception:
        logger.exception("SQLite initialization failed")
    yield


app = FastAPI(title="FocusBuddy API", lifespan=lifespan)


def _health_response():
    try:
        check_database()
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={"ok": False, "database": "unavailable", "error": str(exc)},
        )
    return {"ok": True, "database": "available"}


app.add_api_route("/health", _health_response, methods=["GET"])
app.add_api_route("/api/health", _health_response, methods=["GET"])
app.mount("/", WSGIMiddleware(flask_app))
