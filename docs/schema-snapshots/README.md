# Schema snapshots

Phase F of `docs/web-refactor-plan-v4.md` — backend-authored JSON-schema snapshots, one file per endpoint key from `web/lib/schemas/__registry__.ts::SCHEMA_REGISTRY`.

## How snapshots land here

The backend is responsible for generating each snapshot:

```sh
# pseudocode — actual generator lives in the app repo
python -m app.schemas.snapshot --out docs/schema-snapshots/
```

Each file is named for the endpoint key with `/`, `:`, and spaces replaced:

| Endpoint key                      | Snapshot filename                       |
|----------------------------------|-----------------------------------------|
| `GET /sessions/:id`              | `get__sessionsid.json`                  |
| `POST /documents/:id/reset`      | `post__documentsidreset.json`           |
| `SessionQueryHistoryItem row`    | `sessionqueryhistoryitem_row.json`      |

The naming convention is defined in `web/scripts/check-schema-drift.mjs::snapshotKeyFor`.

## How the frontend enforces drift detection

`web/scripts/check-schema-drift.mjs` imports `lib/schemas/__registry__.ts`, converts every zod schema to JSON Schema via `zod-to-json-schema`, and diffs each one against the corresponding `*.json` under this folder. A mismatch (field added, removed, or retyped) fails CI with a precise diff.

## Maintenance rule

Any PR — backend or web — that changes a schema field type, adds or removes a field, or tightens a constraint must update both the Python schema **and** the snapshot in this folder. The CI gate will fail the PR otherwise.

A PR that touches `web/lib/schemas/` without updating the backend is also caught because the drift-gate runs on web PRs too.
