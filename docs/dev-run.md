# Running locally — post gateway-refactor Phase 1

## Port layout

| Service | Port | Scope | Who hits it |
|---|---|---|---|
| Next.js (`web/`) | 3000 | Public | Browser |
| Gateway (`gateway/`) | 8000 | Public | Browser → `NEXT_PUBLIC_API_BASE_URL=http://localhost:8000/api` |
| App (`app/`) | **8001** | Internal | Gateway only |
| Postgres | 5432 | Internal | App |
| Redis | 6379 | Internal | App |
| Weaviate | 8080 | Internal | App |

Before Phase 1, `app/` ran on `:8000` with routes mounted at `/api/*`.
Now `app/` serves internal paths (no `/api` prefix) on `:8001`. The
gateway on `:8000` owns the public `/api` prefix and forwards to `app/`.

## Start order (three terminals)

### 1. Infra

```bash
docker compose up postgres redis weaviate text2vec-model2vec
```

### 2. App (internal backend) on :8001

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8001 --reload
```

Notes:
- **Must** be `--port 8001`. `:8000` is now the gateway.
- **Phase 3 changed CORS and auth.** `CORSMiddleware` is deleted from
  `app/main.py` — the app no longer answers cross-origin requests. It
  now mounts `InternalTokenMiddleware`, which is a no-op when
  `INTERNAL_TOKEN` is unset in env (dev default). If you set it, the
  same value must be set on the gateway.
- App reads its own env vars from `.env` (ANTHROPIC_API_KEY, DB URL,
  etc.) — unchanged by Phase 1.
- Hitting `http://localhost:8001/sessions` directly still works in
  dev mode (token unset). In production both sides must set the same
  `INTERNAL_TOKEN`; direct hits then fail with 401.

### 3. Gateway (public BFF) on :8000

```bash
BACKEND_URL=http://localhost:8001 \
GATEWAY_PORT=8000 \
uv run uvicorn gateway.main:app --host 0.0.0.0 --port 8000 --reload
```

Or via the script entrypoint at the bottom of `gateway/main.py`:

```bash
BACKEND_URL=http://localhost:8001 \
uv run python -m gateway.main
```

Env vars:
- `BACKEND_URL` — where `app/` lives (default `http://localhost:8001`)
- `GATEWAY_PORT` — the public port (default `8000`)
- `API_KEY_SECRET` — public-facing auth. Leave unset in dev → auth disabled
- `INTERNAL_TOKEN` — gateway → app internal auth. Leave unset in dev
  → internal auth disabled. In prod, set the *same* value on both
  services so the gateway can authenticate to the app.
- `ALLOWED_ORIGINS` — comma-separated; default already covers `:3000`

### Token summary

| Token | Where set | Checked by | Header |
|---|---|---|---|
| `API_KEY_SECRET` | gateway | gateway `APIKeyMiddleware` | `X-API-Key` |
| `INTERNAL_TOKEN` | **both** gateway and app | app `InternalTokenMiddleware` | `X-Internal-Token` |
| `ANTHROPIC_API_KEY` | app | app (Anthropic client) | — |

### 4. Frontend on :3000

```bash
cd web && npm run dev
```

`NEXT_PUBLIC_API_BASE_URL` defaults to `http://localhost:8000/api`
(the gateway) — no change needed in `web/.env.local`.

## Smoke test (Phase 1 exit criterion)

With all four services up:

```bash
# Gateway → app round-trip
curl -s http://localhost:8000/api/health | jq .

# Direct to app (should also work through Phase 2; locked down in Phase 3)
curl -s http://localhost:8001/health | jq .
```

Both should return the same `HealthResponse` body. Watch both terminals
— you should see a request log line in the gateway *and* in the app
for the gateway round-trip, but only in the app for the direct hit.

Hit a few more endpoints to shake out the catch-all proxy:

```bash
curl -s http://localhost:8000/api/sessions?limit=5 | jq .
curl -s http://localhost:8000/api/sessions/latest | jq .
```

And an SSE endpoint (Ctrl-C after a couple of events):

```bash
curl -N http://localhost:8000/api/jobs/SOME_JOB_ID/stream
```

## What's done by phase

- **Phase 1** — app moved to internal paths (no `/api`), gateway owns
  the public `/api/*` contract.
- **Phase 2** — endpoint parity verified; all contract rows work
  through the gateway, SSE streams unbuffered.
- **Phase 3** — CORS removed from app, `InternalTokenMiddleware` added
  (no-op without `INTERNAL_TOKEN`), gateway injects the header on
  every forward.

## What's not done yet

- **No Docker image for app or gateway.** Local-dev only. Docker
  Compose entries come in Phase 6 of the gateway refactor plan.
- **Frontend `lib/api.ts` still has `isGateway` branches.** Cleanup in
  Phase 4 — safe to leave for now since the branches resolve to the
  same path through the gateway.

## Rollback

If something breaks and you need the old setup back:
- `git revert` the commit that drops `/api` from `app/main.py`.
- Restart `app/` on `:8000`, frontend keeps working unchanged, gateway
  stays dormant again.
