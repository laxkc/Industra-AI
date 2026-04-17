from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.config import DOCUMENTS_DIR, ensure_storage_dirs
from app.database import get_connection
from app.models.schema import run_migrations
from app.routers import documents, failure_reports, health, jobs, pipeline, sessions


@asynccontextmanager
async def lifespan(app: FastAPI):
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

# ── CORS — allow Next.js dev server ──────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Static file serving for extracted images ──────────────────────────────────
# Serves extracted images at /assets/documents/{doc_id}/images/...
DOCUMENTS_DIR.mkdir(parents=True, exist_ok=True)
app.mount(
    "/api/assets",
    StaticFiles(directory=str(DOCUMENTS_DIR.parent)),
    name="assets",
)

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(health.router, prefix="/api")
app.include_router(sessions.router, prefix="/api")
app.include_router(pipeline.router, prefix="/api")
app.include_router(documents.router, prefix="/api")
app.include_router(jobs.router, prefix="/api")
app.include_router(failure_reports.router, prefix="/api")
