# End-to-End Test Plan — Prox Web UI

## Stack & Setup

**Tool:** Playwright (TypeScript)
**Base URL:** `http://localhost:3000`
**Backend mock:** Playwright network route intercepts per scenario
**Fixtures:** Playwright `test.extend` — `page`, `authenticatedPage`, `pageWithSession`, `pageWithDocument`
**Config:** Chromium (primary) · Firefox · WebKit · Viewport 1440×900 · 375×812 (mobile)

---

## File Structure

```
e2e/
├── fixtures/
│   ├── base.fixture.ts
│   ├── session.fixture.ts
│   └── document.fixture.ts
├── helpers/
│   ├── api-mock.ts
│   ├── selectors.ts
│   └── assertions.ts
├── specs/
│   01-bootstrap.spec.ts
│   02-session-picker.spec.ts
│   03-sidebar.spec.ts
│   04-welcome-screen.spec.ts
│   05-file-upload.spec.ts
│   06-document-pipeline.spec.ts
│   07-document-tray.spec.ts
│   08-query-submit.spec.ts
│   09-answer-workspace.spec.ts
│   10-message-list.spec.ts
│   11-history-view.spec.ts
│   12-chat-input.spec.ts
│   13-error-handling.spec.ts
│   14-streaming.spec.ts
│   15-responsive.spec.ts
│   16-persistence.spec.ts
└── playwright.config.ts
```

---

## Suite 1 — App Bootstrap
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 1.1 | First-ever visit — no sessions | Navigate to `/`. Mock `GET /sessions → []`, `POST /sessions` | WelcomeScreen renders; no picker |
| 1.2 | Returning user — valid stored session | Set localStorage; mock `GET /sessions/s1` | Session loads silently |
| 1.3 | Returning user — session deleted on server | Store "s1"; mock `GET /sessions/s1 → 404` | localStorage cleared; recovery flow |
| 1.4 | Multiple existing sessions — picker shown | No localStorage; mock `GET /sessions → [s1,s2,s3]` | SessionPickerModal with 3 sessions |
| 1.5 | Bootstrap network error — fallback session | Mock network error; `POST /sessions` succeeds | App recovers; WelcomeScreen shown |
| 1.6 | Bootstrap timeout | Delay `GET /sessions` 5s | Loading persists; unblocks after |
| 1.7 | No console errors on cold start | Observe console | Zero errors |
| 1.8 | POST /sessions fires exactly once | Check network | Single session creation request |

## Suite 2 — Session Picker Modal
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 2.1 | Modal visible when picker open | Bootstrap with 2+ sessions | "Pick up where you left off" heading |
| 2.2 | Selecting session closes modal | Click session | Modal gone; sidebar updated |
| 2.3 | New Session button creates session | Click "New Session" | POST fires; modal closes |
| 2.4 | New Session disabled during bootstrap | Delay POST | Button disabled |
| 2.5 | Empty sessions list | pickerSessions empty | "No previous sessions found." |
| 2.6 | Time display | Session 2h ago | "2h ago" shown |
| 2.7 | Modal not closeable by Escape | Press Escape | Modal stays open |

## Suite 3 — Session Sidebar
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 3.1 | Expanded by default | Load app | "Prox" text visible |
| 3.2 | Collapse / expand toggle | Click collapse | Sidebar shrinks to 52px |
| 3.3 | Tooltips in collapsed state | Hover icon | Tooltip appears |
| 3.4 | New Task creates session | Click "New Task" | New session; WelcomeScreen |
| 3.5 | New Task disabled during bootstrap | Check button | disabled attribute |
| 3.6 | Chat nav switches to chat view | Click "Current Chat" | ChatPanel visible |
| 3.7 | History nav switches to history | Click "History" | HistoryView renders |
| 3.8 | Active nav highlighted | Click History | bg-sidebar-accent applied |
| 3.9 | Queries section hidden when no entries | Fresh session | No "QUERIES" label |
| 3.10 | Queries section visible with entries | Submit query | "QUERIES" label + entry |
| 3.11 | Clicking query entry selects it | Click query | Answer workspace opens |
| 3.12 | Queries hidden when collapsed | Collapse + entries | No queries section |
| 3.13 | Session display name shown | Load session | Name in nav |

## Suite 4 — Welcome Screen
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 4.1 | Initial render — no documents | Fresh session | Heading + textarea disabled |
| 4.2 | Placeholder with no docs | Check | "Upload a document…" placeholder |
| 4.3 | Placeholder with embedded doc | Seed doc | "Ask anything about your document…" |
| 4.4 | Textarea disabled — no embedded docs | No docs | disabled attribute |
| 4.5 | Textarea enabled — embedded doc | Seed doc | not disabled |
| 4.6 | Disabled reason text | No docs | "Upload and process a document first" |
| 4.7 | Send disabled when empty | Empty textarea | disabled |
| 4.8 | Send enabled with text + doc | Type query | enabled |
| 4.9 | Enter submits | Type + Enter | Query submitted |
| 4.10 | Shift+Enter adds newline | Shift+Enter | Newline; no submit |
| 4.11 | Input clears after submit | Submit | Textarea empty |
| 4.12 | Uploading disables upload button | Slow upload | disabled |
| 4.13 | Document list appears after upload | Upload file | Filename shown |
| 4.14 | Uploaded doc shows Parse button | status uploaded | "Parse" button |
| 4.15 | Embedded doc shows "Ready" | status embedded | "Ready" label |
| 4.16 | Parse button starts pipeline | Click Parse | process-stream request |
| 4.17 | Parse button disabled if another processing | Two docs | Second Parse disabled |

## Suite 5 — File Upload
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 5.1 | PDF upload succeeds | Upload PDF | Doc in list |
| 5.2 | TXT upload succeeds | Upload .txt | Doc in list |
| 5.3 | MD upload succeeds | Upload .md | Doc in list |
| 5.4 | Upload loading state | Slow mock | Spinner; button disabled |
| 5.5 | Upload clears input — same file twice | Upload same file twice | Both trigger |
| 5.6 | Upload error — server 500 | Mock 500 | Error in DocumentTray |
| 5.7 | Upload error — network offline | Offline | Error displayed |
| 5.8 | Pipeline starts after upload | Upload | process-stream fires |

## Suite 6 — Document Pipeline
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 6.1 | Phase progress updates | Stream progress events | Progress bar updates |
| 6.2 | Phase transitions | Stream phase_start events | Phase label updates |
| 6.3 | Pipeline done clears state | Stream pipeline_done | "Ready" shown |
| 6.4 | Pipeline error shows global banner | Stream pipeline_error | Error banner |
| 6.5 | Pipeline error — 500 response | Mock 500 | Error banner |
| 6.6 | Cannot cancel pipeline | Pipeline running | No cancel visible |
| 6.7 | One doc at a time | Start pipeline; second doc | Second Parse disabled |
| 6.8 | Status → embedded after done | Pipeline done | canQuery becomes true |
| 6.9 | Failed doc shows Failed status | status failed | "Failed" + XCircle |

## Suite 7 — Document Tray
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 7.1 | "No documents" when empty | No docs | Label shown |
| 7.2 | Filename when selected | Single doc | Filename in bar |
| 7.3 | "{N} documents ready" in all mode | all selected | Badge count |
| 7.4 | Ready/total badge | 1 of 2 ready | "1/2" badge |
| 7.5 | Click expands | Click | List visible |
| 7.6 | Click again collapses | Click expanded | List hidden |
| 7.7 | All documents button for 2+ | 2 ready docs | Button shown |
| 7.8 | Select doc updates target | Click Use | "Selected" label |
| 7.9 | Add file triggers upload | Click | File dialog |
| 7.10 | Upload error in tray | Mock 500 | Alert shown |
| 7.11 | Error clears on retry | Error + retry | Alert gone |

## Suite 8 — Query Streaming
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 8.1 | Query appears immediately | Submit | Bubble in message list |
| 8.2 | Thinking shown before chunks | Delay first chunk | "Thinking…" text |
| 8.3 | Text streams progressively | 3 chunks | Text builds up |
| 8.4 | Cursor during streaming | While streaming | Pulse cursor visible |
| 8.5 | Cancel button shown | While streaming | Spinner cancel button |
| 8.6 | Input disabled during streaming | While streaming | Textarea disabled |
| 8.7 | Cancel aborts stream | Click cancel | Stream stops |
| 8.8 | Entry finalised on done | done event | Loading clears |
| 8.9 | Sources after metadata | metadata event | Source badges |
| 8.10 | Artifact after artifact event | artifact event | Component renders |
| 8.11 | Empty query blocked | Empty textarea | No request |
| 8.12 | Error badge on stream error | error event | "Error" badge |
| 8.13 | Network error during query | Kill connection | Error shown |
| 8.14 | Multiple queries stack | 3 queries | 3 bubbles |

## Suite 9 — Answer Workspace
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 9.1 | Empty state — no entry | No active | "Ask to see the answer here" |
| 9.2 | Capability preview items | Empty | Diagrams, Calculators visible |
| 9.3 | Opens on answer click | Click message | Workspace slides in |
| 9.4 | Closes when deselected | Clear active | Workspace gone |
| 9.5 | LoadingWorkspace during initial stream | Streaming + empty | Loading skeleton |
| 9.6 | Spinner in heading during stream | Streaming + partial | Loader2 icon |
| 9.7 | Sources hidden when none | No sources | No Sources section |
| 9.8 | Sources shown max 3 | 5 sources | Only 3 badges |
| 9.9 | Source badge with page | page: 5 | "filename p.5" |
| 9.10 | ChatPanel width adjusts | Workspace open | ChatPanel 380px |

## Suite 10 — Message List
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 10.1 | Empty state | No entries | "Ready to help" |
| 10.2 | Question rendered | Entry added | Question text visible |
| 10.3 | Answer preview clamped | Long answer | Ellipsis visible |
| 10.4 | Markdown stripped in preview | Bold + heading | Symbols absent |
| 10.5 | Click sets active entry | Click answer | Workspace opens |
| 10.6 | Active highlighted | Click | bg-accent applied |
| 10.7 | Thinking for streaming | Streaming + empty | "Thinking…" |
| 10.8 | Error badge for failed | status error | "Error" badge |
| 10.9 | Auto-scroll on new entry | Add entry | Scrolled to bottom |

## Suite 11 — History View
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 11.1 | Accessible via sidebar | Click History | HistoryView renders |
| 11.2 | Loading state | Delay GET /sessions | Spinner shown |
| 11.3 | Error state | Mock 500 | "Failed to load sessions." |
| 11.4 | Empty state | Mock [] | "No sessions yet" |
| 11.5 | Grouped by Today | Today session | "TODAY" header |
| 11.6 | Grouped by Yesterday | Yesterday session | "YESTERDAY" header |
| 11.7 | Current session marked active | Current in list | "active" badge |
| 11.8 | Select session updates current | Click other | localStorage updated |
| 11.9 | New Session button works | Click | Session created |
| 11.10 | Refresh re-fetches | Click refresh | GET fires again |
| 11.11 | Time display | 3h ago | "3h ago" |

## Suite 12 — Chat Input
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 12.1 | Placeholder with doc | Embedded doc | "Ask anything…" |
| 12.2 | Disabled placeholder | No docs | "Upload and process…" |
| 12.3 | Enter submits | Type + Enter | Submitted |
| 12.4 | Shift+Enter is newline | Shift+Enter | Newline |
| 12.5 | Cancel shows during streaming | Submit | Cancel button |
| 12.6 | Cancel aborts | Click cancel | Stream aborted |
| 12.7 | Input cleared after submit | Submit | Empty |
| 12.8 | Input disabled during query | Streaming | disabled |

## Suite 13 — Error Handling
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 13.1 | Global banner on 401 | Mock 401 | Auth error banner |
| 13.2 | Global banner on 503 | Mock 503 | Service unavailable banner |
| 13.3 | Banner auto-dismisses | Error shown | Gone after ~8s |
| 13.4 | Query error event | error SSE | Error badge on entry |
| 13.5 | Pipeline error event | pipeline_error SSE | Global banner |
| 13.6 | Upload 500 in tray | Mock 500 | Alert in tray |
| 13.7 | Session 404 on bootstrap | Stored → 404 | Recovery; no crash |
| 13.8 | Backend detail error | {detail: msg} | Message shown |

## Suite 14 — Streaming Edge Cases
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 14.1 | Malformed JSON ignored | Bad JSON line | No crash |
| 14.2 | Empty data line skipped | Blank data: | Continues |
| 14.3 | Large chunk (50KB) | Stream big text | Renders |
| 14.4 | Special characters | HTML, emoji, RTL | Correct render |
| 14.5 | Disconnect mid-stream | Close connection | Partial answer stays |
| 14.6 | Cancel then submit | Cancel + submit | Only new query runs |

## Suite 15 — Responsive
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 15.1 | Mobile 375px sidebar | 375px | Collapsed sidebar |
| 15.2 | Long name truncated | 100-char name | Ellipsis |
| 15.3 | Long filename truncated | 80-char filename | Truncated |

## Suite 16 — Persistence & Reload
| # | Scenario | Steps | Expected |
|---|----------|-------|----------|
| 16.1 | Session persists on reload | Load; reload | Same session |
| 16.2 | localStorage cleared on clearSession | Clear | Picker on reload |
| 16.3 | History loaded on reload | 2 queries; reload | Both entries |
| 16.4 | History hydrated once | Reload | No duplicates |
| 16.5 | Session switch resets conversation | Switch | Old entries gone |
| 16.6 | New Task resets conversation | New Task | Empty list |

---

**Total: ~170 tests across 16 suites**
