<div align="center">

# Transcriber

**Drop in a video. Get a clean, readable transcript — without sending a single byte off your machine.**

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/downloads/)
[![Managed with uv](https://img.shields.io/badge/managed%20with-uv-6E56CF?style=flat-square)](https://docs.astral.sh/uv/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![faster-whisper](https://img.shields.io/badge/faster--whisper-local-5A67D8?style=flat-square)](https://github.com/SYSTRAN/faster-whisper)
[![Ollama](https://img.shields.io/badge/Ollama-local%20LLM-000000?style=flat-square)](https://ollama.com/)
[![100% local](https://img.shields.io/badge/100%25-local-2F855A?style=flat-square)](#why)

</div>

Transcriber is a local web app for turning recordings into Markdown and PDF you can actually read, search, and archive. It runs entirely on your computer: [faster-whisper](https://github.com/SYSTRAN/faster-whisper) handles speech recognition, a local Ollama model does the copy-editing, and WeasyPrint renders the PDF. No API keys, no account, no cloud, no "your data helps us improve our services."

And because a transcript is a record, it never silently rewrites what was said.

## Contents

- [Why it's different](#why)
- [What you get](#outputs)
- [Quickstart & Troubleshooting](#quickstart)
- [How the pipeline works](#pipeline)
- [Uploads, queues, and retries](#queues)
- [GPU](#gpu)
- [Remote access](#remote)
- [Configuration](#config)
- [HTTP API](#api)
- [The UI](#ui)
- [Tests](#tests)
- [Honest limitations](#limitations)
- [Project layout](#layout)
- [License](#license)

<a id="why"></a>

## Why it's different

Most "AI transcript" tools ask you to trust a summary of a summary. This one keeps the receipts:

- **The verbatim transcript is always saved.** Every job writes `<name>.verbatim.md` next to the polished version, so you can diff the two.
- **Polish is a strict copy editor.** It fixes grammar, punctuation, and obvious mis-transcriptions, and removes fillers and stutters. It does **not** summarize, reorder, or drop content from the transcript.
- **Headings can't touch the body text.** The structure pass only chooses a title and where sections start, over globally numbered blocks. The body is assembled programmatically from the polished blocks.
- **Derived extras stay in their lane.** Chapters and a summary are written to a separate `<name>.summary.md`, clearly labelled *Derived — not part of the transcript*. If that pass fails, the job still succeeds.

> [!IMPORTANT]
> If the transcript and the recording ever disagree, the verbatim file is the evidence.

<a id="outputs"></a>

## What you get

Each finished job publishes an artifact set:

| File | What it is |
|---|---|
| `<slug>-<job_id>.md` | Polished transcript with section headings |
| `<slug>-<job_id>.pdf` | The same transcript, rendered for reading/printing |
| `<slug>-<job_id>.verbatim.md` | Timestamped speech-recognition output, untouched |
| `<slug>-<job_id>.segments.json` | Every segment with start/end times and text |
| `<slug>-<job_id>.summary.md` | Optional derived chapters + summary, clearly separate |
| `<slug>-<job_id>.zip` | On-demand bundle of whichever artifacts exist |

Artifacts accumulate in `output/`; nothing is auto-deleted.

<a id="quickstart"></a>

## Quickstart & Troubleshooting (Check → Fix → Run)

You need three things: **uv**, **ffmpeg**, and **Ollama with a model pulled**. Check them in that order.

### 1. Check uv

```sh
uv --version
```

**Fix:** install uv from [docs.astral.sh/uv](https://docs.astral.sh/uv/getting-started/installation/) (or your package manager). Python 3.12 is required; `uv` can fetch it for you.

### 2. Check ffmpeg

```sh
ffmpeg -version
```

**Fix:** install ffmpeg and make sure it is on your `PATH` — `brew install ffmpeg`, `sudo apt install ffmpeg`, `winget install ffmpeg`, or your distro's equivalent.

### 3. Check Ollama and the model

```sh
ollama --version
ollama list
```

Start Ollama if it isn't running, then pull the default model:

```sh
ollama serve          # if not already running as a service
ollama pull qwen2.5:3b
```

**Fix:** if Ollama is unreachable or the configured model isn't pulled, the app rejects uploads with **HTTP 503 before writing a byte** and tells you what's missing. That's deliberate — no half-started jobs.

### 4. Run it

```sh
uv run uvicorn app:app --port 8555
```

Open **http://localhost:8555**. Any free port works; 8555 is just a suggestion. On first use, Whisper downloads and caches the `small` weights.

> [!TIP]
> **Still stuck?** Hit `GET /health` (or open Settings in the UI) for a readiness snapshot of ffmpeg, Ollama, the LLM model, Whisper, and paths.

<a id="pipeline"></a>

## How the pipeline works

```mermaid
flowchart LR
    V([Video]) --> A[Extract audio]
    A --> T[Transcribe]
    T --> P[Polish]
    P --> S[Structure]
    S --> D[Derived extras]
    S --> E[Export]
    D -. optional .-> E
    E --> O[(Markdown / PDF<br/>Verbatim / Segments / Summary)]

    classDef local fill:#ecfdf5,stroke:#2f855a,stroke-width:1px,color:#064e3b;
    classDef optional fill:#fef3c7,stroke:#b7791f,stroke-width:1px,color:#78350f;
    classDef out fill:#e0f2fe,stroke:#0369a1,stroke-width:1px,color:#0c4a6e;
    class V,A,T,P,S,E local;
    class D optional;
    class O out;
```

1. **Extract audio.** `ffmpeg` pulls 16 kHz mono audio into `work/<job_id>/audio.wav` — video is not re-encoded.
2. **Transcribe.** `faster-whisper` with the VAD filter produces timestamped segments. CPU uses int8; CUDA uses float16.
3. **Polish.** Ollama edits overlapping chunks (≤1,500 characters, 150-character overlap) with a strict copy-editor prompt. Chunk boundaries are stitched back together; a chunk that starts mid-sentence merges into the previous block.
4. **Structure.** Overlapping windows of ~40 blocks / 6,000 characters each propose a title and global `before_block` indices. Results are merged deterministically (dedupe, minimum gap, ascending). One bad window is skipped; if every window fails, you get a slug title and no sections, and the job still succeeds.
5. **Derive (optional).** A map-reduce pass generates chapters + a summary from the same blocks. Best effort, never part of the transcript.
6. **Export.** Markdown → PDF via WeasyPrint. Everything is written to a hidden staging directory inside `output/` and published by same-filesystem rename only when complete. A failed job publishes nothing.
7. **Remember.** Job state is mirrored to SQLite. Restarting the server keeps history but marks queued/running jobs `interrupted`; they are never silently resumed.

<a id="queues"></a>

## Uploads, queues, and retries

One FIFO queue, one background worker, one job at a time. Uploads never fight over the worker:

- `POST /upload` returns **202** with `{job_id, position}`. Position `0` means next.
- Drop several videos at once — they upload one at a time and appear in the **Processing queue** card. The dropzone stays usable while jobs run.
- **Queued** jobs can be removed; the history row and retained source video are deleted.
- **Running** jobs accept cooperative cancellation: the current stage finishes, then the job stops. The UI says *"Cancels after the current step"* rather than pretending.
- **Failed / interrupted / cancelled** jobs can be retried from the retained source video. Retry creates a new job; the old row and artifacts remain.
- History survives restarts. `output/` and `uploads/` are kept; `work/` is cleaned after each job.

<a id="gpu"></a>

## GPU

CPU is the default and the target. A local GPU is optional:

```sh
TRANSCRIBER_DEVICE=auto uv run uvicorn app:app --port 8555
```

`auto` tries CUDA/float16 first and falls back to CPU/int8 if the model can't initialize. `cuda` fails loudly instead of silently downgrading. Whisper weights stay local; there is still no cloud inference path.

<a id="remote"></a>

## Remote access

For another machine on your network, put a TLS-terminating reverse proxy (Nginx/Caddy) in front and set a shared token:

```sh
TRANSCRIBER_AUTH_TOKEN='choose-a-long-random-token' \
  uv run uvicorn app:app --host 0.0.0.0 --port 8555
```

API clients send `Authorization: Bearer <token>`. In a browser, open:

```
http://host:8555/?token=<token>
```

That exchanges the token for an HttpOnly cookie, so the UI, bundled fonts, and download links work. The shell and static assets stay public so the token prompt can render; they contain no job data. The token is never written to `localStorage`.

This is one shared secret for one user, not multi-tenant auth. The app speaks plain HTTP — use the reverse proxy for TLS if the machine is reachable over a network.

> [!WARNING]
> Treat the token like a password. It grants access to every job, artifact, and retained source video. Don't expose the app directly to the internet without TLS in front.

<a id="config"></a>

## Configuration

Validated once at startup by `config.py`. Invalid values stop the process immediately.

| Variable | Default | Notes |
|---|---|---|
| `TRANSCRIBER_WHISPER_MODEL` | `small` | `tiny` / `base` are faster but lower quality |
| `TRANSCRIBER_LLM_MODEL` | `qwen2.5:3b` | Used for polish, structure, and derived passes |
| `TRANSCRIBER_DEVICE` | `cpu` | `cpu` (int8), `cuda` (float16), or `auto` (CUDA with CPU fallback) |
| `TRANSCRIBER_AUTH_TOKEN` | unset | Optional bearer token; unset keeps localhost-only behavior |
| `TRANSCRIBER_DB` | `transcriber.db` | SQLite job-history path |
| `TRANSCRIBER_BACKEND` | `local` | Only `local` is implemented; `cloud` is rejected |

<a id="api"></a>

## HTTP API

| Route | Purpose |
|---|---|
| `POST /upload` | Raw video bytes; filename via `?name=` or `x-filename`. Accepted: `.mp4 .mkv .mov .webm .avi .m4v .mpg .mpeg`; anything else → **415**. Missing ffmpeg/Ollama/model → **503** before bytes are written. Returns **202** `{job_id, position}`. |
| `GET /health` | Readiness snapshot for ffmpeg, Ollama, the LLM model, Whisper, device/backend, auth, paths, and a `problems` list. Cached 5 s. |
| `GET /status/{job_id}` | Poll `stage`, `progress`, `detail`, `position`, `error`, `result`, cancel/start/finish times. |
| `GET /jobs` | Newest-first durable history (`?limit=`, default 50, max 200). |
| `GET /jobs/{job_id}` | One durable job record. |
| `GET /jobs/{job_id}/transcript` | Verbatim + polished text, title, duration, language, artifact links. **404** when no artifacts exist. |
| `DELETE /jobs/{job_id}` | Remove a queued job (**200**), request cooperative cancel of a running job (**202**), or **409** once settled. |
| `POST /jobs/{job_id}/retry` | Re-enqueue a failed/interrupted/cancelled job as a new job. **409** otherwise. |
| `GET /output/{name}` | Download an artifact. `..`, `/`, or a non-`.md/.pdf/.json/.zip` name → **403**. |
| `GET /output/{stem}.zip` | Bundle the present artifacts for one job. |
| `GET /` | The single-page UI shell (public even with auth enabled). |
| `/static/*` | UI assets and bundled fonts (public; no job data). |

<a id="ui"></a>

## The UI

A single file (`static/index.html`), no framework, no CDNs, no external requests. Inter and IBM Plex Mono are bundled in `static/fonts/`, so the interface keeps the same "nothing leaves this machine" promise.

- **Home** — four readiness cards from `/health` (FFmpeg, Whisper, Qwen, runtime), drag-and-drop intake, and the processing queue.
- **Processing** — the current recording, six real stages (`Extract audio → Transcribe speech → Polish transcript → Structure sections → Derived summary → Prepare exports`), progress, a reliable-only ETA, and a collapsed stage log. Derived summary shows **Skipped** when unavailable.
- **Results** — metadata strip, side-by-side verbatim/cleaned comparison, and exports: PDF, Markdown, `Download all (.zip)`, plus the conditional summary. The preview is explicitly *read-only — download to edit*.
- **History** — `All jobs / Completed / Failed` filters, debounced filename search, relative dates, durations, status pills, and export badges.
- **Settings** — read-only models, runtime, storage paths, and access posture. The token is never rendered.

One consolidated poll loop runs only while a job is active. `/health` refreshes on boot, tab focus, and every 30 s. Hash routes (`#home`, `#history`, `#settings`, `#job/<id>`, `#queue`) survive reload and the back button, and `?job=<id>` redirects to the matching job. Queued rows can be removed; running jobs offer cooperative cancel; failed, interrupted, and cancelled jobs offer retry. Keyboard-operable, `prefers-reduced-motion` respected, and below 900 px the sidebar goes off-canvas with History collapsing to cards.

<a id="tests"></a>

## Tests

```sh
uv run pytest
```

The suite covers atomic export/rollback, windowed structure merging, derived failure isolation, SQLite recovery, GPU fallback, configuration validation, queue positions, cancel/retry, artifact zips, and optional auth.

<a id="limitations"></a>

## Honest limitations

- **CPU is the comfortable default.** Videos under ~15 minutes are the sweet spot; longer recordings work but are slow.
- **First transcription is slower** while Whisper downloads its weights.
- **Cancellation is cooperative.** A CPU-bound stage (usually Whisper) finishes before the job stops.
- **Structure is cosmetic.** A window can return no useful headings. Other windows survive; the transcript is unaffected.
- **The derived summary is a navigation aid, not evidence.** Trust the transcript and verbatim file.
- **No upload size cap and no CORS policy.** There is also no TLS in the app; use a reverse proxy.
- **Cloud inference isn't in this build.** `TRANSCRIBER_BACKEND=cloud` is rejected at startup.
- **Filenames are slugified** for output names.

<a id="layout"></a>

## Project layout

| Path | Role |
|---|---|
| `app.py` | FastAPI surface: upload, FIFO queue/worker, status/history/health/transcript routes, cancel, retry, downloads, static UI, optional bearer-token middleware, lifespan |
| `pipeline.py` | Stages, chunking, block assembly, windowed structure, derived extras, atomic export, PDF rendering, health snapshot, cancellation checkpoints, `JobState` |
| `prompts.py` | Copy-editor (polish), structure, and derived prompts |
| `config.py` | Validated environment configuration |
| `db.py` | SQLite job-history mirror and interrupted recovery |
| `static/index.html` | Zero-framework single-page UI |
| `static/fonts/` | Bundled Inter and IBM Plex Mono woff2 files |
| `static/fonts/LICENSE-*.txt` | SIL OFL 1.1 licenses for the bundled fonts |
| `tests/` | Pytest harness for export, windowing, DB, and queue/API behavior |
| `uploads/`, `work/`, `output/` | Runtime dirs (gitignored); `work/` is auto-cleaned |
| `transcriber.db` | Runtime job history (gitignored) |
| `pyproject.toml` / `uv.lock` | uv-managed dependencies |
| `LICENSE` | MIT project license |

<a id="license"></a>

## License

MIT — see [`LICENSE`](LICENSE).

The bundled fonts are distributed under the SIL Open Font License 1.1:

- **Inter** — copyright © 2016 The Inter Project Authors; see [`static/fonts/LICENSE-Inter.txt`](static/fonts/LICENSE-Inter.txt).
- **IBM Plex Mono** — copyright © 2017 IBM Corp.; see [`static/fonts/LICENSE-IBMPlexMono.txt`](static/fonts/LICENSE-IBMPlexMono.txt).

---

Built for the case where the recording matters and the transcript has to stay honest.
