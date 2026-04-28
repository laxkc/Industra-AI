import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import ALLOWED_ORIGINS, DOCUMENTS_DIR, ensure_storage_dirs
from app.database import get_connection
from app.ingestion.chunker import ALL_CHUNK_TYPES
from app.middleware import APIKeyMiddleware, register_error_handlers
from app.migrations import run_migrations
from app.responder.intent import _ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES
from app.skills import assert_skill_registry
from app.routers import (
    compute_from_table,
    documents,
    failure_reports,
    health,
    history,
    jobs,
    pipeline,
    query,
    sessions,
)

logging.basicConfig(
    level=logging.INFO,
    format='{"time":"%(asctime)s","level":"%(levelname)s","msg":%(message)s}',
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logger = logging.getLogger("app")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_storage_dirs()
    conn = get_connection()
    run_migrations(conn)
    # Reap zombie jobs.  A queued/running row whose updated_at is older
    # than 2 minutes almost certainly belonged to a process that was
    # killed (Ctrl-C, restart, crash).  Leaving it in 'running' confuses
    # the idempotency guard in pipeline._trigger_phase — new /process-
    # stream requests would attach to the dead job and hang forever.
    try:
        reaped = conn.execute(
            """
            UPDATE jobs
            SET    status     = 'failed',
                   error      = COALESCE(error, 'abandoned (server restart)'),
                   updated_at = NOW()
            WHERE  status IN ('queued', 'running')
              AND  updated_at < NOW() - INTERVAL '2 minutes'
            """
        ).rowcount
        if reaped:
            logger.info('"reaped_zombie_jobs":%d', reaped)
    except Exception as exc:
        logger.warning('"zombie_reap_failed":"%s"', exc)
    conn.close()
    # Refuse to serve traffic when any required skill markdown is
    # missing.  Aborts startup rather than exposing a responder that
    # silently falls back to the default skill.
    assert_skill_registry()
    # Catch dispatch-map drift at boot: every chunk-type referenced by
    # Phase C reroute must actually be emitted by the chunker, otherwise
    # an artifact intent will silently over-reroute to ``question``.
    referenced = set().union(*_ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES.values())
    unknown = referenced - ALL_CHUNK_TYPES
    if unknown:
        raise RuntimeError(
            f"_ARTIFACT_INTENT_REQUIRED_CHUNK_TYPES references chunk types "
            f"not emitted by chunker.py: {sorted(unknown)!r}. "
            f"Either rename to match chunker.ALL_CHUNK_TYPES or add the "
            f"missing emitters."
        )
    yield


app = FastAPI(
    title="Industra AI RAG API",
    description="Multimodal Hybrid RAG system for technical PDF manuals",
    version="0.1.0",
    lifespan=lifespan,
)

# Middleware order: the last add_middleware() call is outermost. So CORS
# runs first (handles OPTIONS preflight), then APIKey, then inner handlers.
app.add_middleware(APIKeyMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next):  # type: ignore[no-untyped-def]
    start = time.monotonic()
    response = await call_next(request)
    duration_ms = round((time.monotonic() - start) * 1000, 1)
    logger.info(
        '"method":"%s","path":"%s","status":%d,"duration_ms":%s',
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


register_error_handlers(app)

# Static file serving for extracted images. Public URL pattern is
# /api/assets/documents/{document_id}/images/... — the frontend
# apiAssetUrl helper prepends http://localhost:8000/api to stored
# /assets/... paths, so the mount must match.
DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount(
    "/api/assets",
    StaticFiles(directory=str(DOCUMENTS_DIR.parent)),
    name="assets",
)

# All routers mounted under /api — single public contract.
API_PREFIX = "/api"
app.include_router(health.router, prefix=API_PREFIX)
app.include_router(sessions.router, prefix=API_PREFIX)
app.include_router(query.router, prefix=API_PREFIX)
app.include_router(history.router, prefix=API_PREFIX)
app.include_router(pipeline.router, prefix=API_PREFIX)
app.include_router(documents.router, prefix=API_PREFIX)
app.include_router(jobs.router, prefix=API_PREFIX)
app.include_router(failure_reports.router, prefix=API_PREFIX)
app.include_router(compute_from_table.router, prefix=API_PREFIX)
