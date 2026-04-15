"""
Prox API Gateway — BFF layer between Next.js frontend and FastAPI backend.
Listens on :8080 by default.
"""

import logging
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator

import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from gateway.config import ALLOWED_ORIGINS, GATEWAY_PORT
from gateway.middleware.auth import APIKeyMiddleware
from gateway.routers import health, pipeline, proxy, query, sessions

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format='{"time":"%(asctime)s","level":"%(levelname)s","msg":%(message)s}',
    datefmt="%Y-%m-%dT%H:%M:%S",
)
logger = logging.getLogger("gateway")


# ── Lifespan ──────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    logger.info('"Gateway starting"')
    yield
    logger.info('"Gateway shutdown"')


# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(title="Prox Gateway", version="0.1.0", lifespan=lifespan)

# Auth (add first → becomes inner layer — runs after CORS)
app.add_middleware(APIKeyMiddleware)

# CORS (add last → becomes outermost layer — runs first, handles OPTIONS preflight)
# In Starlette the last add_middleware call wraps everything before it.
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Request logging middleware ────────────────────────────────────────────────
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


# ── 404 handler ───────────────────────────────────────────────────────────────
@app.exception_handler(404)
async def not_found_handler(_request: Request, _exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=404,
        content={"error": {"code": "not_found", "message": "The requested resource was not found."}},
    )


# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(health.router, prefix="/api")
app.include_router(sessions.router, prefix="/api")
app.include_router(pipeline.router, prefix="/api")
app.include_router(query.router, prefix="/api")
# Catch-all: forward any unmatched /api/** to backend (must be last)
app.include_router(proxy.router, prefix="/api")


# ── Entrypoint ────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    uvicorn.run("gateway.main:app", host="0.0.0.0", port=GATEWAY_PORT, reload=True)
