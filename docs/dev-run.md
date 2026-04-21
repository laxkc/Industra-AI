# Running locally

## Port layout

| Service | Port | Scope | Who hits it |
|---|---|---|---|
| Next.js (`web/`) | 3000 | Public | Browser |
| App (`app/`) | **8000** | Public | Browser → `NEXT_PUBLIC_API_BASE_URL=http://localhost:8000/api` |
| Postgres | 5432 | Internal | App |
| Redis | 6379 | Internal | App |
| Weaviate | 8080 | Internal | App |

The app is one FastAPI process. Every public route is mounted under
`/api/*`; `GET /api/health` is the only unauthenticated path.

## Start order (two terminals)

### 1. Infra

```bash
docker compose up postgres redis weaviate text2vec-model2vec
```

### 2. App on :8000

```bash
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Env vars:
- `ANTHROPIC_API_KEY` — required.
- `API_KEY_SECRET` — when set, every non-`/api/health` request must
  carry `X-API-Key`. Unset in dev = auth disabled.
- `ALLOWED_ORIGINS` — comma-separated CORS allow-list; default covers
  `:3000`.

### 3. Frontend on :3000

```bash
cd web && npm run dev
```

`NEXT_PUBLIC_API_BASE_URL` defaults to `http://localhost:8000/api` — no
change needed in `web/.env.local`.

## Smoke test

```bash
curl -s http://localhost:8000/api/health | jq .
curl -s http://localhost:8000/api/sessions?limit=5 | jq .
curl -N http://localhost:8000/api/jobs/SOME_JOB_ID/stream
```
