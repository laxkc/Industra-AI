# Postman collection

## Files

- `industra-ai.postman_collection.json` — all live endpoints (Health / Sessions /
  Documents / Jobs / Pipeline / Failure Reports / Assets).
- `industra-ai.postman_environment.json` — local-dev environment targeting the
  app on `:8000`.

## Import

Postman → **Import** → drop both files in. Pick the Industra AI local environment
in the dropdown at the top right.

## Variables

| Key | Default | Populated by |
|---|---|---|
| `base_url` | `http://localhost:8000/api` | manual (change for staging / prod) |
| `api_key` | *(empty)* | manual (fill when `API_KEY_SECRET` is set) |
| `session_id` | *(empty)* | `POST /sessions` test script |
| `document_id` | *(empty)* | `POST /sessions/:id/documents` test script |
| `job_id` | *(empty)* | `POST /documents/:id/process` test script |
| `report_id` | *(empty)* | `POST /failure-reports` test script |

IDs are captured automatically via `pm.environment.set(…)` in each
request's **Tests** tab — just run the requests in folder order and
later requests pick up the latest IDs.

## Happy-path walkthrough

1. **Health** → `GET /health` — confirms the app is up.
2. **Sessions** → `POST /sessions` — captures `session_id`.
3. **Sessions** → `POST /sessions/:id/documents` — upload a PDF,
   captures `document_id`.
4. **Pipeline** → `GET …/process-stream` (SSE) — watch the 5 phases
   complete. Open in **desktop** Postman; the web client doesn't
   render SSE.
5. **Sessions** → `POST /sessions/:id/query_stream` (SSE) — ask a
   question, watch the `plan → evidence → (token|artifact) → done`
   events.
6. **Sessions** → `GET /sessions/:id/queries` — confirm the turn
   landed in history.

## Notes

- **SSE in Postman.** The three streaming endpoints
  (`/query_stream`, `/jobs/:id/stream`, `/process-stream`) only
  render live in the desktop app, not the web client. For quick
  terminal checks, `curl -N -H 'Accept: text/event-stream' <url>`
  works too.
- **Auth.** Collection-level auth uses `X-API-Key: {{api_key}}`. In
  dev (unset `API_KEY_SECRET`) leave it blank.
- **Error shape.** Every 4xx/5xx returns
  `{"error":{"code":"…","message":"…"}}` — guaranteed by
  `app/middleware.py`.
- **Asset URLs.** `/assets/**` returns binary PNGs; Postman's preview
  tab renders them but the request body tab stays empty.
