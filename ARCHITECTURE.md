# Architecture

How the Transcriber is put together. Behavior belongs to `README.md`; rationale belongs to `docs/adr/`; vocabulary belongs to `GLOSSARY.md`. This file owns **structure**: modules, data flow, state, endpoints, artifacts, and concurrency.

Single bounded context: the whole app.

## Modules

| File | Responsibility |
|---|---|
| `app.py` | FastAPI surface: upload intake, FIFO queue + single worker, status/history/health/transcript routes, cooperative cancel, downloads, static UI, optional bearer-token middleware, lifespan shutdown. Owns the in-memory `JOBS` registry and queue. |
| `pipeline.py` | The pipeline stages, chunking, block assembly, windowed **Structure pass**, derived extras, atomic artifact export, PDF rendering, health snapshot, cancellation checkpoints, and `JobState`. |
| `prompts.py` | System/user prompts for **Polish**, **Structure pass**, and derived summary/chapters. |
| `config.py` | Single startup configuration layer: validates every environment knob once and exposes `settings`. |
| `db.py` | SQLite job-history mirror: schema versioning, write-through `save_job`, history queries, interrupted recovery. `cancelled` is terminal, so recovery never revives it. |
| `static/index.html` | Single-page modern SaaS UI: fixed sidebar and top bar, Home (readiness + intake + queue), Processing (six-stage timeline), Results (verbatim/cleaned comparison + exports), History table, read-only Settings, one consolidated poll loop, token prompt. Hash routes (`#home`, `#history`, `#settings`, `#job/<id>`, `#queue`). No framework, no external network calls. |
| `static/fonts/` | Inter woff2 for UI (400/500/600/700) and IBM Plex Mono woff2 for transcripts/timestamps (400/500/600), served locally. |

## Data flow

```
upload (video bytes) → 202 {job_id, position}
  → queue:      FIFO, one worker, one active Job
  → uploads/<job_id><ext>            durable source video, kept
  → extract:    work/<job_id>/audio.wav   16 kHz mono, ffmpeg -vn
  → transcribe: [Segment]                faster-whisper; CPU int8 or CUDA float16
  → split:      [Chunk]                  ~1500 chars, 150-char overlap
  → Polish:     [Block]                  one LLM call per Chunk, stitched in order
  → Structure:  title + section starts    JSON per overlapping Block window
  → Derived:    chapters + summary        map-reduce, optional, separate artifact
  → export:     output/<slug>-<job_id>.{md,pdf,verbatim.md,segments.json[,summary.md]}
  → cleanup:    work/<job_id>/ deleted    uploads/ and output/ kept
```

A **Chunk** exists only here, never in the glossary: it is an implementation window over **Segments**, not a domain unit. Overlap exists so a sentence split across chunks can be rejoined; a chunk whose text starts mid-sentence merges into the previous **Block** instead of starting a new one.

The **Structure pass** and derived extras window **Blocks** separately from the polish chunks: about 40 blocks or 6,000 characters per window, with a 2-block overlap. Window results are merged deterministically (validated against global block indices, first-seen wins, minimum gap, ascending).

## State and lifecycle

- One **Job** = one upload → one artifact set, identified by `job_id` (8 hex chars).
- `JobState` lives in the in-memory `JOBS` registry, owned by one worker thread. The registry keeps the active and queued Jobs plus the last 20 finished Jobs; older finished records are dropped from memory but remain in SQLite.
- Uploads are never rejected for concurrency: `POST /upload` enqueues and returns **202** with a queue `position`. One worker drains the queue serially.
- `db.py` mirrors every state change write-through via `JobState.on_change`; `pipeline.py` has no database imports.
- On startup, any Job left in `queued` or a running stage is marked `interrupted`; execution is never resumed.
- A **queued** Job can be removed before the worker claims it (`DELETE /jobs/{id}`): membership in `_pending` is the authoritative test. The history row and retained Source video are deleted and later positions are recomputed.
- A **running** Job can be cancelled cooperatively. `DELETE /jobs/{id}` sets `cancel_requested` and returns **202** `"Cancels after the current step"`. `run_job` checks the flag after extract, transcribe, polish, structure, and summary, raises `JobCancelled`, and records the terminal `cancelled` stage. A single CPU-bound stage (Whisper) still runs to completion, so cancellation is between stages, not inside one.
- A failed, interrupted, or cancelled Job can be retried (`POST /jobs/{id}/retry`): a new Job id is enqueued at the back of the queue from the retained Source video (hard-linked when possible, copied otherwise). The old history row and its artifacts remain.
- Stages: `queued → extract → transcribe → polish → structure → summary → export → done`, or terminal `error`/`interrupted`/`cancelled`.
- `progress` is 0..1, carried in the same record as `stage`, `detail`, and `position`. `JobState` also records `started_at`/`finished_at`, and the export result carries optional `duration_seconds`, `language`, and `source_bytes` metadata for Results/History; old rows simply lack them.

## Failure policy

| Failure | Result |
|---|---|
| Preflight: `ffmpeg` missing, Ollama unreachable, or the configured LLM model not pulled | Upload refused with **503** before any bytes are written; the message names the problem and its fix |
| ffmpeg, Whisper, **Polish**, or export fails | Job → `error`; message surfaced verbatim; **no artifacts published** |
| One **Structure pass** window fails or returns bad JSON | Remaining windows still contribute; if every window fails, slug title and no **Sections** |
| Derived chapter/summary pass fails | Job still succeeds; core transcript artifacts are unaffected and no summary file is published |
| **Structure pass** returns an out-of-window index or block 1 | That candidate is discarded; other valid sections survive |

Artifact publishing is all-or-nothing: the transcript files, PDF, and optional derived summary are written to a hidden staging directory inside `output/`, then published by same-filesystem rename only after every step succeeds; partials are removed on error.

Preflight is active: before a **Job** is accepted, the app checks that `ffmpeg` is on PATH, the Ollama server is reachable, and the configured LLM model is pulled. Whisper is deliberately not preflighted (its weights download lazily); a Whisper failure remains a mid-run error.

## Concurrency and shutdown

- One `queue.Queue` and one daemon worker thread; `position` is recomputed as Jobs start, with 0 meaning next.
- A failed Job does not kill the worker; the exception is recorded and the loop continues.
- FastAPI `lifespan` starts the worker and DB on boot, and on shutdown sends a sentinel, joins briefly, then closes SQLite. Active CPU work cannot be interrupted; an unfinished Job is marked `interrupted` on the next boot.
- Queued Jobs can be removed; running Jobs accept a cooperative cancel between stages. Retry creates a new Job rather than resuming an old one. There is no concurrent inference.

## Deployment posture

Default posture is localhost, single-machine, no authentication. If `TRANSCRIBER_AUTH_TOKEN` is unset, that behavior is unchanged. If set, every **data** route needs a valid bearer token (constant-time comparison); `?token=...` bootstraps an HttpOnly cookie for browser downloads. The UI shell and bundled static assets are served without a token so the page can render its token prompt; they contain no Job data. This is a single-user shared secret, not multi-tenant isolation. TLS is not implemented: exposing the app beyond a trusted machine requires a reverse proxy (Nginx/Caddy) terminating TLS, with the app remaining on plain HTTP behind it. There is still no upload size cap and no CORS policy.

## HTTP surface

| Route | Purpose |
|---|---|
| `POST /upload` | Raw video bytes; filename from `x-filename` header or `?name=`. Allowed extensions: `.mp4 .mkv .mov .webm .avi .m4v .mpg .mpeg`; anything else → 415. Enqueues and returns **202** `{job_id, position}`. |
| `GET /health` | Readiness snapshot: ffmpeg, Ollama, configured LLM model, Whisper model/loaded flag, device, backend, auth-required, resolved paths, and a `problems` list. Server-cached for 5 s. |
| `GET /status/{job_id}` | Poll `stage`, `progress`, `detail`, `position`, `error`, `result`, `cancel_requested`, `started_at`, `finished_at`; falls back to history for finished Jobs. Unknown id → 404. |
| `GET /jobs` | Newest-first durable Job history (`?limit=`, max 200). |
| `GET /jobs/{job_id}` | One durable Job record. |
| `GET /jobs/{job_id}/transcript` | Verbatim and polished texts, title, duration, language, and artifact links for Results. 404 when no artifacts exist. |
| `DELETE /jobs/{job_id}` | Remove a **queued** Job and its Source video (200); set `cancel_requested` on a running Job and return **202** `"Cancels after the current step"`; **409** once settled. |
| `POST /jobs/{job_id}/retry` | Re-enqueue a failed, interrupted, or cancelled Job as a new Job from the retained Source video; **409** otherwise. |
| `GET /output/{name}` | Download an artifact. Names with `..` or `/`, or not ending `.md/.pdf/.json/.zip`, → 403. |
| `GET /output/{stem}.zip` | Bundle the present transcript artifacts (`.md`, `.pdf`, `.verbatim.md`, `.segments.json`, `.summary.md`) for one Job. |
| `GET /` | The single-page UI shell (public even when auth is enabled, so the token prompt can render). |
| `/static/*` | UI assets and bundled fonts (public; no Job data). |

Downloads stay flat on purpose: `<slug>-<job_id>.<ext>` needs no route change.

## Retention

| Location | Policy |
|---|---|
| `uploads/` | Every Source video kept indefinitely; manual cleanup only. Removing a queued Job deletes its upload. Retrying hard-links (or copies) the retained Source video under the new Job id. |
| `work/` | Per-Job scratch audio; deleted when the Job ends. |
| `output/` | Artifacts accumulate; one unique set per Job; never auto-deleted. |
| `transcriber.db` | Job history and final status; kept across restarts. |

There is no size cap on uploads (no 413) and no pruning of files; disk growth is managed manually. A failed or interrupted **Job** can be re-run from its retained **Source video** through `POST /jobs/{id}/retry`; a successful Job is re-processed by re-uploading it. Keeping the file is for the user's archive, not only app state.

## Limitations

- **Long videos.** Windowed structure prevents a single oversized prompt from losing every heading, but the model can still return no useful section for a window; other windows survive. The ~15-minute range remains the comfortable target, with no hard duration cap.
- **Derived extras are best effort.** A failed window is skipped and the summary may be shorter; the transcript is never affected.
- **Cancellation is cooperative.** A running Job stops between stages, so the current CPU-bound stage (typically Whisper) still completes; the UI says `"Cancels after the current step"` instead of pretending otherwise.
- **GPU is optional.** `TRANSCRIBER_DEVICE=auto` tries CUDA then falls back to CPU if model initialisation fails; `cuda` fails rather than silently downgrading. Compute types are `int8` for CPU and `float16` for CUDA.
- **Cloud inference is not in this build.** `TRANSCRIBER_BACKEND=cloud` is rejected at startup; no data leaves the machine.
- **CPU-bound by default.** Long recordings on CPU are slow rather than impossible.

## Tuning knobs

Environment (validated by `config.py`): `TRANSCRIBER_WHISPER_MODEL` (default `small`), `TRANSCRIBER_LLM_MODEL` (default `qwen2.5:3b`), `TRANSCRIBER_DEVICE` (`cpu`/`cuda`/`auto`, default `cpu`), `TRANSCRIBER_AUTH_TOKEN`, `TRANSCRIBER_DB`, `TRANSCRIBER_BACKEND` (`local` only).

Constants in `pipeline.py`: `CHUNK_CHARS=1500`, `CHUNK_OVERLAP_CHARS=150`, structure windows `40` blocks / `6,000` chars / `2` overlap, minimum section gap `3`, derived chapter gap `6`, Polish temperature `0.1`, Structure temperature `0.2`, Ollama retry attempts `3`.
