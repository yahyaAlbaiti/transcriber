# Plan — UI/UX improvements, small to huge

Status: UI-S1…S8 and UI-M1…M8 implemented, including the three backend prerequisites; the 🔴 huge items remain proposed.
Scope: the interface only, built on the current backend (FIFO queue, SQLite history, optional auth). No framework, no build step, no CDN — the UI stays a single `static/index.html` with bundled fonts.
Core idea: replace the single progress panel with a **Queue Sheet** — one list where every uploaded video takes a visible seat, keeps it while it waits, runs, and finishes.

> Amendment: the single sheet now lives behind a **Home / History** navigation,
> with active seats in a collapsible **Queue** drawer. The same seat component
> and all S/M behaviours carry over; finished Jobs render in History.

## Current state (audit)

> Kept as the original problem statement; the Queue Sheet work below has since
> replaced this UI.

The backend already supports what the UI needs; the UI is the lagging part.

| Backend | Exists | UI uses it? |
|---|---|---|
| FIFO queue, `position` on each Job | yes (`app.py`, `_pending`) | only as one text line |
| `GET /jobs?limit=` with live + durable history | yes (`db.list_jobs`) | history only, refreshed on done/error |
| `queued` / `running` / `done` / `error` / `interrupted` stages | yes | partially |
| Optional bearer auth + cookie bootstrap | yes | **no** 401 handling |
| Derived summary link | yes | wireframe link exists |

Concrete UI gaps:

- `static/index.html:328` — the file input has **no `multiple`**; one file at a time.
- `static/index.html:402-423` — every upload **resets the single `#log` and progress bar** and starts another `poll(jobId)`. Two jobs share one panel and interleave.
- `static/index.html:425-444` — one poller per job; no single source of truth for the queue.
- `static/index.html:485-505` — one `#result` panel; the newest finished job replaces the previous one.
- `static/index.html:508-541` — history is fetched only after a transition, never live; it is visually separate from progress.
- No 401 path, no cancel, no retry, no refresh-resume.

**Non-goals:** React/Vue/build pipeline, external fonts/CDNs, dark-mode-only redesign, backend queue semantics beyond the small additions listed.

## Design guardrails (keep the identity)

- One paper sheet on a desk; mono type; warm ink; **record red only for live state**.
- Timestamps stay navigation (`[MM:SS]`); the queue reads like a call sheet, not a generic admin table.
- No icon soup, no spinners that replace content, no layout jump.
- Everything keyboard-operable, `prefers-reduced-motion` respected, mobile-first wrapping.
- No network calls from the UI beyond the local app.

---

## 🟢 Small UI — same architecture, one file, low risk

### UI-S1 — Multi-file intake
**Goal:** choose or drop several videos at once; each becomes a queued Job.
**Files:** `static/index.html`.
**Change:** `multiple` on `#file`; `setFile` → `setFiles(FileList)`; keep a local `pendingFiles` array; "Add to queue" uploads them **sequentially** (one `fetch` at a time), not in parallel. Dedupe by `name+size`. Show chips with a remove button.
**Done when:** selecting three files uploads three Jobs in order and shows three seats; duplicate picks are ignored.

### UI-S2 — The seat (job row) component
**Goal:** one reusable row renders any Job, live or historical.
**Change:** `jobRow(job)` → `<li>` with filename, `[#position]`, stage label, a thin per-row progress bar, and a disclosure area for the per-job log. Used by the queue and by history.
**Done when:** the same component renders a queued, a running, a done, an error, and an `interrupted` Job with distinct but consistent styling.

### UI-S3 — Replace the single progress panel with the Queue Sheet
**Goal:** a second upload adds a row instead of resetting the first.
**Change:** `#progress-wrap` becomes `#queue` (a `<ul>`); each upload appends a seat; the per-job poll updates **its own** row. Remove the global `logLine`/`setProgress` coupling.
**Done when:** uploading A then B shows two seats; A's log does not appear in B's row and vice versa.

### UI-S4 — Legible seat states
**Goal:** "where is my video?" answered at a glance.
**Change:** labels `next`, `#2 · 1 ahead`, `running`, `done`, `error`, `interrupted`; record red only on `running`; elapsed time on the running row; a failure row shows the error text inline with a Retry link (wired in M6).
**Done when:** a queued Job shows its exact position and the running Job is unmistakable.

### UI-S5 — History shares the row language
**Goal:** the past looks like the present.
**Change:** render `/jobs` into the same `jobRow` component under a **History** heading; exclude seats already on the sheet. Keep newest-first.
**Done when:** no two visual dialects for the same Job; history rows link to artifacts.

### UI-S6 — Auth without confusion
**Goal:** if `TRANSCRIBER_AUTH_TOKEN` is set, the UI asks once and remembers.
**Change:** on any `401`, show a token field; on submit, `fetch("/?token=…")` to bootstrap the cookie, then reload data. Never store the token in `localStorage` (cookie is `httponly`); the query is used once.
**Done when:** unauthenticated load shows the token prompt; entering the right token loads the sheet; wrong token explains itself.

### UI-S7 — Accessibility and motion pass
**Change:** queue as a real list with `aria-live="polite"` scoped to the running row only; `aria-current` on the running seat; visible focus on rows' actions; respect reduced motion for row entry and the REC blink.
**Done when:** a screen reader announces stage changes without re-reading the whole sheet.

### UI-S8 — Empty, loading, and error states
**Change:** "nothing queued yet" sheet state; skeleton row while the first status arrives; preflight 503 rendered as a plain, actionable sentence (it already arrives as `detail`).
**Done when:** no blank flashes and no raw JSON on screen.

---

## 🟡 Medium UI — one polling model, richer seats

### UI-M1 — One poll loop for the whole sheet
**Goal:** the queue is the source of truth, not N independent pollers.
**Files:** `static/index.html`, no backend change.
**Change:** poll `GET /jobs?limit=25` every ~1.5s **while any seat is active**; diff by `job_id` and patch rows. Stop polling when everything is `done`/`error`/`interrupted`. Keep `/status/{id}` as a fallback for a single seat.
**Done when:** three active Jobs update in one request per tick; no duplicate timers; idle page makes zero requests.

### UI-M2 — Expandable seat: preview and downloads in place
**Goal:** every finished Job has its own result, not just the newest.
**Change:** clicking a `done` seat expands an inline panel: title, `.md`/`.pdf`/verbatim/segments/summary links, and the markdown preview (lazy-fetched once, cached). One seat open at a time.
**Done when:** two finished Jobs can each be opened without losing the other; the preview is fetched only on first open.

### UI-M3 — The queue as a call sheet
**Goal:** the "seat" metaphor made concrete.
**Change:** a numbered gutter (`01`, `02`, …) on the sheet; the running seat lifted to a "now running" band; a header count (`3 queued · 1 running`); the dropzone stays available above the sheet.
**Done when:** position is readable from the gutter alone and the header summarises the sheet.

### UI-M4 — Refresh-resume
**Goal:** reloading the tab doesn't lose the view.
**Change:** `?job=<id>` for an open result; the sheet rebuilds from `/jobs` on load; finish/error state survives a server restart via the SQLite mirror (`interrupted` included). No token in the URL.
**Done when:** reloading mid-queue shows the same seats and resumes polling; an `interrupted` Job explains itself.

### UI-M5 — Cancel a queued Job
**Goal:** remove a seat before it starts.
**Depends on backend:** `DELETE /jobs/{id}` (allowed only for `queued`), plus removal from `_pending`/`_job_queue`.
**Change:** a quiet "remove" action on queued seats only; running Jobs cannot be cancelled (CPU work is not interruptible) — say so instead of pretending.
**Done when:** cancelling the third of three queued Jobs renumbers the rest and the worker never starts it.

### UI-M6 — Retry failed / interrupted Jobs
**Goal:** a failed run is one click from a retry, not a re-upload.
**Depends on backend:** `POST /jobs/{id}/retry` re-enqueues using the retained **Source video** (the reason uploads are kept).
**Change:** a Retry action on `error`/`interrupted` seats; new Job id, same filename, fresh seat at the back of the queue.
**Done when:** retry of an `error` Job creates a new id and a new artifact set; the old row stays in history.

### UI-M7 — Download all for one Job
**Goal:** a finished Job is one archive, not five clicks.
**Depends on backend:** `GET /output/{stem}.zip` (or client-side zip would need a dependency — prefer server-side).
**Change:** a "download all" action on the expanded seat.
**Done when:** the zip contains exactly the four transcript artifacts plus the summary when present.

### UI-M8 — Mobile queue
**Change:** seats collapse to two lines (name + stage/position); actions in an overflow row; the header count sticks; the preview panel goes full width.
**Done when:** the sheet is usable at 360 px with no horizontal scroll.

---

## 🔴 Huge UI — product-shaped interface work

### UI-H1 — Real-time updates (SSE) instead of polling
**Goal:** instant stage changes with no request storm.
**Depends on backend:** `GET /events` streaming Job stage transitions (server-sent events), with heartbeat and reconnect.
**Change:** replace the M1 poller with `EventSource`; keep one slow poll as a reconciliation fallback; handle reconnect/backoff and `interrupted` after restart.
**Done when:** a stage change appears in well under a second across all open tabs, and a dropped connection recovers without duplicate rows.
**Why huge:** new server endpoint, lifecycle, and failure model.

### UI-H2 — Reorder the queue (drag and priority)
**Goal:** the user decides what runs next.
**Depends on backend:** `queue.Queue` cannot reorder — replace it with a deque + condition variable and a `POST /jobs/{id}/move` endpoint. This changes the queue semantics recorded in ADR 0003's successor.
**Change:** drag handles on queued seats; keyboard "move up/down" as the accessible equivalent; positions recomputed server-side.
**Done when:** reordering is reflected in the next `poll`/event and the worker respects the new order.
**Why huge:** queue internals and concurrency, not just UI.

### UI-H3 — Dashboard: Queue / History / Artifacts
**Goal:** one place to see work, past runs, and produced files.
**Change:** tabbed sheet with search and filters (filename, stage, date); bulk selection (download, delete-from-history); counts per tab.
**Done when:** 50+ historical Jobs are navigable without scrolling the whole page; filters compose.
**Why huge:** information architecture; needs a deletion endpoint and careful "history is not execution" messaging.

### UI-H4 — Artifact library and storage policy
**Goal:** see what is on disk and clean it up.
**Depends on backend:** artifact listing with sizes, delete, retention policy (ties to the disk-growth decision M3/H5).
**Change:** per-Job size, totals, "delete artifacts" vs "delete history" as **separate** actions; a storage bar; an explicit "uploads are kept forever" explanation.
**Done when:** deleting artifacts never deletes history, and totals match the filesystem.
**Why huge:** deletion is destructive; needs a retention decision and an ADR.

### UI-H5 — In-browser transcript review (verbatim vs polished)
**Goal:** make the fidelity promise inspectable.
**Change:** side-by-side diff of the **Verbatim transcript** and the **Polished transcript**, per Block, with timestamps; optional "flag a drift" note that does not edit the artifact.
**Done when:** a reviewer can step through Blocks and see exactly what Polish changed, without modifying the file.
**Why huge:** new reading mode and a diff algorithm; directly serves ADR 0002 but is a real feature, not styling.

### UI-H6 — Multi-user surfaces
**Goal:** only if the auth posture ever becomes multi-tenant.
**Change:** per-user queues, quotas, and identity in the UI.
**Done when:** never, unless the single-token decision is reversed. Listed for completeness; do not build.

---

## Backend prerequisites (small additions the UI needs)

| UI item | Backend addition | Size |
|---|---|---|
| M5 | `DELETE /jobs/{id}` for `queued` only — implemented | S |
| M6 | `POST /jobs/{id}/retry` from retained Source video — implemented | S |
| M7 | `GET /output/{stem}.zip` — implemented | S |
| H1 | `GET /events` (SSE) | M |
| H2 | deque-based queue + `POST /jobs/{id}/move` | M |
| H3 | `DELETE /jobs/{id}` (history) + filters in `GET /jobs` | M |
| H4 | artifact listing/sizes + delete endpoints + retention decision | M–L |
| H5 | none (artifacts already on disk) | — |

## Suggested order

1. **UI-S1…S5** — multi-file intake, seat component, Queue Sheet, states, history merge. This alone delivers the "each video has a seat" behaviour.
2. **UI-S6…S8** — auth, accessibility, empty/error states.
3. **UI-M1** — one poll loop (prerequisite for a stable sheet).
4. **UI-M2…M4** — expandable seats, call-sheet polish, refresh-resume.
5. **UI-M5…M8** — cancel, retry, zip, mobile (each with its small backend addition).
6. **Huge items only on a product decision** — H1 and H2 are the natural next steps if the queue becomes the centre of the app; H3/H4 follow; H5 is a separate direction; H6 never without reversing the auth decision.

## Verification

No UI test harness exists. Minimum per item:

- **Manual matrix:** 0 uploads (empty state), 1 running, 3 queued, mixed done/error/interrupted, auth on/off, reload mid-run, 360 px width, keyboard-only, reduced motion.
- **DOM sanity:** exactly one polling timer while active; zero when idle; one row per `job_id`; no duplicated timers after repeated uploads.
- Optional later: a Playwright smoke test (separate dev dependency) covering upload → queue → done with a stubbed `/upload` and `/jobs`.

## Risks

| Risk | Mitigation |
|---|---|
| The sheet becomes a generic dashboard and loses the paper identity | guardrails above; record red only for live; no icon set |
| Multiple pollers return with multi-file intake | one poll loop (M1) before multi-file ships broadly |
| Reordering (H2) destabilises the worker | deque + condition, server-authoritative positions, no client-side order |
| Cancelling a running Job is expected but impossible | UI says "can't cancel a running Job" instead of hiding the action |
| `interrupted` mistaken for failure | distinct copy: "server restarted, not resumed", with Retry |
| Auth token leaks into shared URLs | one-time `?token=` bootstrap, then `httponly` cookie; never persist the token |
