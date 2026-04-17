from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.config import DOCUMENTS_DIR, ensure_storage_dirs
from app.database import get_connection
from app.middleware.internal_token import InternalTokenMiddleware
from app.models.schema import run_migrations
from app.routers import documents, failure_reports, health, jobs, pipeline, sessions


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Startup
    ensure_storage_dirs()
    conn = get_connection()
    run_migrations(conn)
    conn.close()
    yield
    # Shutdown — nothing to clean up


app = FastAPI(
    title="Prox RAG API",
    description="Multimodal Hybrid RAG system for technical PDF manuals",
    version="0.1.0",
    lifespan=lifespan,
)

# ── Internal-token auth ──────────────────────────────────────────────────────
# App is internal-only behind the gateway. When INTERNAL_TOKEN is set in env,
# requests must carry X-Internal-Token. Dev mode leaves it unset = no-op.
# CORS deliberately removed — the gateway is the only public entry point.
app.add_middleware(InternalTokenMiddleware)

# ── Static file serving for extracted images ──────────────────────────────────
# Internal mount at /assets — the public URL is /api/assets via the gateway.
DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount(
    "/assets",
    StaticFiles(directory=str(DOCUMENTS_DIR.parent)),
    name="assets",
)

# ── Routers ───────────────────────────────────────────────────────────────────
# Internal paths — no /api prefix. The gateway owns the public contract and
# forwards /api/** to this service. See docs/api-contract.md and
# docs/gateway-refactor-plan.md.
app.include_router(health.router)
app.include_router(sessions.router)
app.include_router(pipeline.router)
app.include_router(documents.router)
app.include_router(jobs.router)
app.include_router(failure_reports.router)
