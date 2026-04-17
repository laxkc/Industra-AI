# Frontend Refactor Plan — Zustand + SWR + Axios + API Gateway

## Goals

| Current | Target |
|---|---|
| 15 state vars in one 600-line component | 4 focused Zustand stores |
| Raw `fetch()` with manual error parsing | Axios instance with interceptors |
| No caching, every mount refetches | SWR handles caching, revalidation, dedup |
| Prop drilling 4 levels deep | Components read stores directly |
| No AbortController | Every stream has a cancel function |
| Silent failures | Axios interceptor normalises all errors |

## New Dependencies

```
zustand   — global state management
swr       — data fetching + caching (already installed)
axios     — HTTP client with interceptors
```

Testing:
```
jest, jest-environment-jsdom, @testing-library/react,
@testing-library/jest-dom, @testing-library/user-event,
msw, ts-jest, @types/jest
```

---

## Architecture

```
Browser
  └── app/layout.tsx         (SWRConfig + GlobalErrorBanner)
       └── app/page.tsx       (layout only, ~80 lines)
            ├── store/session.ts       } Zustand stores
            ├── store/documents.ts     }
            ├── store/conversation.ts  }
            ├── store/ui.ts            }
            ├── hooks/use-bootstrap.ts
            ├── hooks/use-session.ts   } SWR hooks
            ├── hooks/use-sessions.ts  }
            ├── hooks/use-health.ts    }
            ├── hooks/use-session-queries.ts }
            ├── hooks/use-query-stream.ts    } SSE hooks
            ├── hooks/use-pipeline-stream.ts }
            └── lib/
                 ├── env.ts         validated env constants
                 ├── axios.ts       shared Axios instance
                 ├── swr-config.tsx SWR global config
                 └── api/
                      ├── sessions.ts  Axios wrappers
                      └── assets.ts    asset URL helper
```

---

## Step 1 — Infrastructure

### Files
- `lib/env.ts` — validated env constants
- `lib/axios.ts` — shared Axios instance + interceptors
- `lib/swr-config.tsx` — SWR global provider
- `app/layout.tsx` — add SWRConfig + GlobalErrorBanner

### lib/env.ts
- Exports: `API_BASE_URL`, `API_KEY`, `IS_GATEWAY`
- `IS_GATEWAY = true` when URL ends with `/api` — replaces port-sniffing hack

### lib/axios.ts
- `baseURL = API_BASE_URL`
- Request interceptor: attach `X-API-Key` when `API_KEY` set, auto `multipart/form-data` for FormData
- Response interceptor: normalise gateway `{error:{code,message}}` and backend `{detail}` shapes into `AppError`
- On 401 → `useUIStore.setGlobalError("Auth failed")`
- On 503 → `useUIStore.setGlobalError("Backend unavailable")`

### lib/swr-config.tsx
- `fetcher = url => apiClient.get(url).then(r => r.data)`
- `revalidateOnFocus = false`
- `revalidateOnReconnect = true`
- `shouldRetryOnError = false`
- `dedupingInterval = 5000` (matches gateway TTL)
- `onError` → `useUIStore.setGlobalError()`

### Tests — 18 tests
| # | Test |
|---|---|
| 1.1–1.5 | env.ts reads vars, defaults, IS_GATEWAY flag |
| 1.6–1.13 | axios.ts interceptors: auth header, error shapes, FormData |
| 1.14–1.16 | swr-config.tsx: fetcher, error handler, config values |
| 1.17–1.18 | layout.tsx: renders children, GlobalErrorBanner mounted |

---

## Step 2 — Zustand Stores

### store/session.ts
State: `session`, `bootstrapping`, `showPicker`, `pickerSessions`
Actions: `setSession`, `clearSession`, `openPicker`, `closePicker`, `setBootstrapping`
Side effect: `setSession` writes to `localStorage`

### store/documents.ts
State: `documents`, `selectedDocumentId`, `jobsByDocument`, `uploadLoading`, `processingDocumentId`
Actions: `setDocuments`, `setSelectedDocumentId`, `setJob`, `removeJob`, `setUploadLoading`, `setProcessingDocumentId`
Computed: `readyDocuments`, `queryDocumentIds`, `canQuery()`

### store/conversation.ts
State: `entries`, `activeEntryId`, `queryLoading`, `pendingStreamId`, `activeAbortController`
Actions: `addEntry`, `updateEntry`, `finaliseEntry`, `removeEntry`, `setActiveEntryId`,
         `setQueryLoading`, `setAbortController`, `cancelActiveStream`, `hydrateFromHistory`, `clear`

### store/ui.ts
State: `activeView`, `globalError`, `sidebarCollapsed`
Actions: `setActiveView`, `setGlobalError`, `clearGlobalError`, `setSidebarCollapsed`

### Tests — 36 tests
- session.test.ts (7 tests): state defaults, setSession+localStorage, clearSession, picker
- documents.test.ts (11 tests): CRUD, computed readyDocuments/queryDocumentIds
- conversation.test.ts (13 tests): entry lifecycle, stream cancel, hydration
- ui.test.ts (5 tests): nav, error banner state

---

## Step 3 — API Modules

### lib/api/sessions.ts
- `createSession()` — POST /sessions
- `uploadDocument(sessionId, file)` — POST /sessions/:id/documents (FormData)
- `loadSessionFromStorage()` — read localStorage → GET /sessions/:id → handle 404

### lib/api/assets.ts
- `apiAssetUrl(path)` — prepend API_BASE_URL

### Tests — 13 tests
- sessions.test.ts (10): create, upload, loadFromStorage variants (valid, 404, empty)
- assets.test.ts (3): url building, null/empty handling

---

## Step 4 — SWR Hooks

### hooks/use-health.ts
- Key: `/health`, `refreshInterval: 60_000`, no auth

### hooks/use-sessions.ts
- Key: `/sessions?limit=${limit}`
- Returns: `{ sessions, isLoading, isError, refresh }`

### hooks/use-session.ts
- Key: `/sessions/${sessionId}` (null when no session)
- Gateway enriched response includes `documents[]`
- Side effect: updates `useDocumentStore` when data arrives

### hooks/use-session-queries.ts
- Key: `/sessions/${sessionId}/queries`
- Side effect: calls `hydrateFromHistory` on conversation store once

### Tests — 19 tests
- use-health.test.ts (5): data, loading, error, poll interval
- use-sessions.test.ts (5): list, loading, refresh, empty, error
- use-session.test.ts (5): enriched data, store update, null skip, 404, refresh
- use-session-queries.test.ts (4): history, hydrate called once, null skip

---

## Step 5 — Stream Hooks

SSE streams use `fetch` + `AbortSignal`. Axios NOT used for streams.

### hooks/use-pipeline-stream.ts
- Endpoint: `GET /sessions/:id/documents/:docId/process-stream`
- State: `state`, `phase`, `progress`
- `start(sessionId, docId)` — creates AbortController, stores in ConversationStore
- Events: `phase_start` → update phase, `phase_progress` → setJob, `phase_done` → mutate session,
          `pipeline_done` → removeJob + mutate, `pipeline_error` → setGlobalError
- `cancel()` — abort + cleanup

### hooks/use-query-stream.ts
- Endpoint: `POST /sessions/:id/query`
- State: `state`
- `submit(sessionId, question, docIds, limit)` — AbortController stored in ConversationStore
- Events: `chunk` → updateEntry (append), `metadata` → updateEntry, `artifact` → updateEntry,
          `done` → finaliseEntry + mutate queries
- `cancel()` — cancelActiveStream in store

### hooks/use-bootstrap.ts
- Orchestrates app init: localStorage → getSession → createSession / openPicker
- Calls `useSessionQueries` to hydrate conversation
- Returns `{ bootstrapping }`

### Tests — 29 tests (+ mock-sse-stream helper)
- use-pipeline-stream.test.ts (13): state machine, all events, cancel, unmount cleanup
- use-query-stream.test.ts (16): state machine, chunk append, cancel, concurrent stream handling

---

## Step 6 — Component Refactor (bottom-up)

All components lose props and read stores directly.

| Component | Props before | Props after | What changes |
|---|---|---|---|
| DocumentTray | 9 | 0 | reads documentStore, uses usePipelineStream |
| MessageList | 3 | 0 | reads conversationStore, adds React.memo |
| WelcomeScreen | 12 | 0 | reads all stores, uses useQueryStream |
| HistoryView | 3 | 0 | uses useSessions SWR hook |
| SessionSidebar | 8 | 0 | reads all stores |
| AnswerWorkspace | 2 | 1 (entryId) | reads entry from store by ID |
| ChatPanel | 13 | 0 | layout only, children read stores |
| SessionPickerModal | 4 | 0 | reads sessionStore |
| page.tsx | 600 lines | ~80 lines | uses useBootstrap, layout only |

New component: `GlobalErrorBanner` — reads `useUIStore.globalError`, auto-dismiss 8s

### Tests — 62 tests
- DocumentTray (9), MessageList (8), WelcomeScreen (8), HistoryView (8)
- SessionSidebar (8), AnswerWorkspace (9), ChatPanel (3), GlobalErrorBanner (4)
- page.tsx (6)

---

## Step 7 — Integration Tests + Cleanup

### tests/integration/session-flow.test.tsx (10 tests)
Full bootstrap → upload → process → query flow. Real stores, MSW mock API.

### tests/integration/error-handling.test.tsx (5 tests)
503 banner, upload 415, query drop, pipeline error, cancel.

### Cleanup
- Delete phase functions from `lib/api.ts` (processDocument, structureDocument etc.)
- Delete `watchJob` (replaced by pipeline stream hook)
- Remove all prop-drilling props from component interfaces
- Enable Settings button with UIStore modal state

---

## File Map

```
web/
├── lib/
│   ├── env.ts                     NEW
│   ├── axios.ts                   NEW
│   ├── swr-config.tsx             NEW
│   └── api/
│       ├── sessions.ts            NEW
│       └── assets.ts              NEW
├── store/
│   ├── session.ts                 NEW
│   ├── documents.ts               NEW
│   ├── conversation.ts            NEW
│   └── ui.ts                      NEW
├── hooks/
│   ├── use-health.ts              NEW
│   ├── use-sessions.ts            NEW
│   ├── use-session.ts             NEW
│   ├── use-session-queries.ts     NEW
│   ├── use-pipeline-stream.ts     NEW
│   ├── use-query-stream.ts        NEW
│   └── use-bootstrap.ts           NEW
├── components/
│   ├── ui/GlobalErrorBanner.tsx   NEW
│   ├── chat/DocumentTray.tsx      REWRITE
│   ├── chat/MessageList.tsx       REWRITE
│   ├── chat/WelcomeScreen.tsx     REWRITE
│   ├── chat/ChatPanel.tsx         SIMPLIFY
│   ├── shell/HistoryView.tsx      REWRITE
│   ├── shell/SessionSidebar.tsx   REWRITE
│   ├── shell/SessionPickerModal.tsx SIMPLIFY
│   └── workspace/AnswerWorkspace.tsx SIMPLIFY
└── app/
    ├── layout.tsx                 UPDATE
    └── page.tsx                   REWRITE (~80 lines)

tests/
├── msw/
│   ├── handlers.ts
│   └── server.ts
├── factories.ts
├── helpers/
│   └── mock-sse-stream.ts
└── integration/
    ├── session-flow.test.tsx
    └── error-handling.test.tsx
```

---

## Implementation Order

```
Step 1  Infrastructure + tests 1.1–1.18
Step 2  Zustand stores + tests 2.1–2.36
Step 3  API modules + tests 3.1–3.12
Step 4  SWR hooks + tests 4.1–4.19
Step 5  Stream hooks + tests 5.1–5.36
Step 6  Components (bottom-up) + tests 6.1–6.62
Step 7  Integration tests 7.1–7.15 + cleanup
```

Each step is independently testable. Steps 1–5 make zero UI changes.
Total: 122 tests across 22 test files.
