"""FastAPI app: upload videos into a FIFO queue, watch progress, download.

Run:  uv run uvicorn app:app --port 8555
Open: http://localhost:8555

One CPU-bound worker drains the queue serially; uploads are accepted with
202 and a queue position. Job status is mirrored into SQLite so history
survives restarts, but execution itself is never resumed.
"""

from __future__ import annotations

import hmac
import io
import os
import queue
import shutil
import threading
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

import db
import pipeline
from config import settings

BASE = Path(__file__).parent
UPLOAD_DIR = BASE / "uploads"
WORK_DIR = BASE / "work"
RESULTS_DIR = BASE / "output"
for d in (UPLOAD_DIR, WORK_DIR, RESULTS_DIR):
    d.mkdir(exist_ok=True)

ALLOWED_EXT = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v", ".mpg", ".mpeg"}
MAX_FINISHED_JOBS = 20
AUTH_COOKIE = "transcriber_token"
FINISHED_STAGES = ("done", "error", "interrupted", "cancelled")

# In-memory registry: at most the active + queued Jobs plus the last
# MAX_FINISHED_JOBS finished ones. Full history lives in SQLite.
JOBS: dict[str, pipeline.JobState] = {}
_pending: list[str] = []          # not-yet-started ids, first is next
_state_lock = threading.RLock()
_job_queue: queue.Queue[object] = queue.Queue()
_STOP = object()
_worker: threading.Thread | None = None

# /health checks Ollama (a network call); the UI polls it every 30 s.
_health_cache: dict | None = None
_health_cache_at = 0.0
HEALTH_CACHE_SECONDS = 5.0


# --- worker -----------------------------------------------------------------

def _prune_jobs_locked() -> None:
    """Drop old finished Jobs from memory; queued/running ones are protected."""
    finished = [jid for jid, job in JOBS.items()
                if job.stage in FINISHED_STAGES]
    overflow = len(finished) - MAX_FINISHED_JOBS
    for jid in finished[:max(0, overflow)]:
        JOBS.pop(jid, None)


def _reposition_pending_locked() -> None:
    for position, jid in enumerate(_pending):
        job = JOBS.get(jid)
        if job is not None:
            job.set_position(position)


def _worker_loop() -> None:
    while True:
        item = _job_queue.get()
        try:
            if item is _STOP:
                return
            _run_job(str(item))
        except Exception:
            # Failure isolation: a broken Job (or a surprise in cleanup) must
            # never stop the single worker from draining the rest of the queue.
            pass
        finally:
            _job_queue.task_done()


def _run_job(job_id: str) -> None:
    with _state_lock:
        job = JOBS.get(job_id)
        if job_id in _pending:
            _pending.remove(job_id)
        _reposition_pending_locked()

    if job is None:                 # cannot happen while queued Jobs are protected
        return

    job.set("queued", 0.0, "Starting")
    ext = Path(job.filename).suffix.lower()
    video = UPLOAD_DIR / f"{job_id}{ext}"
    workdir = WORK_DIR / job_id
    try:
        pipeline.run_job(job, video, workdir, RESULTS_DIR)
    except Exception:
        # The failure is already recorded on JobState; isolate it so the
        # worker keeps draining the queue.
        pass
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        with _state_lock:
            _prune_jobs_locked()


def _start_worker() -> None:
    global _worker
    with _state_lock:
        if _worker is not None and _worker.is_alive():
            return
        _worker = threading.Thread(
            target=_worker_loop, name="transcriber-worker", daemon=True)
        _worker.start()


def _stop_worker() -> None:
    global _worker
    with _state_lock:
        worker, _worker = _worker, None
    if worker is None:
        return
    _job_queue.put(_STOP)
    # CPU work cannot be interrupted; wait briefly for an idle queue, then let
    # the daemon thread die with the process. Active Jobs are marked
    # `interrupted` by DB recovery on the next boot.
    worker.join(timeout=5)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init(settings.db_path)
    db.recover_interrupted()
    _start_worker()
    try:
        yield
    finally:
        _stop_worker()
        db.close()


app = FastAPI(title="Transcriber", lifespan=lifespan)


# --- auth (H4) --------------------------------------------------------------

@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    token = settings.auth_token
    if not token:
        return await call_next(request)

    # The UI shell and its bundled fonts contain no Job data. Serving them
    # without a token lets the page load far enough to show its token prompt;
    # every data route below still returns 401 until the token is valid.
    public_shell = (request.url.path == "/"
                    or request.url.path.startswith("/static/"))

    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    provided = value.strip() if scheme.lower() == "bearer" else ""
    # A validated query token bootstraps a browser session; API clients should
    # use the Authorization header. The cookie keeps asset/download links working.
    query_token = request.query_params.get("token", "")
    provided = provided or query_token or request.cookies.get(AUTH_COOKIE, "")

    # Compare bytes: compare_digest rejects non-ASCII strings, and a stray
    # percent-encoded token must read as "wrong", not crash the middleware.
    if not hmac.compare_digest(provided.encode(), token.encode()):
        if public_shell:
            return await call_next(request)
        return JSONResponse(
            {"detail": "Unauthorized"}, status_code=401,
            headers={"WWW-Authenticate": "Bearer"})

    response = await call_next(request)
    if query_token and hmac.compare_digest(query_token.encode(), token.encode()):
        response.set_cookie(
            AUTH_COOKIE, token, httponly=True, samesite="lax",
            secure=request.url.scheme == "https",
            max_age=60 * 60 * 24 * 7)
    return response


# --- payloads ---------------------------------------------------------------

def _job_payload(job: pipeline.JobState) -> dict:
    return {
        "job_id": job.job_id,
        "filename": job.filename,
        "created_at": job.created_at,
        "stage": job.stage,
        "progress": job.progress,
        "detail": job.detail,
        "position": job.position,
        "error": job.error,
        "result": job.result,
        "cancel_requested": job.cancel_requested,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
    }


def _row_payload(row: dict) -> dict:
    return {
        "job_id": row["id"],
        "filename": row["filename"],
        "created_at": row["created_at"],
        "stage": row["stage"],
        "progress": row["progress"],
        "detail": row["detail"],
        "position": row.get("position", 0),
        "error": row["error"],
        "result": row.get("result") or {},
        "cancel_requested": False,
    }


def _source_path(job_id: str, filename: str) -> Path:
    """Durable location of a Job's retained Source video."""
    return UPLOAD_DIR / f"{job_id}{Path(filename).suffix.lower()}"


def _enqueue(job: pipeline.JobState) -> int:
    with _state_lock:
        JOBS[job.job_id] = job
        job.position = len(_pending)
        position = job.position
        _pending.append(job.job_id)
        _prune_jobs_locked()
    try:
        db.save_job(job)
    except Exception:
        with _state_lock:
            JOBS.pop(job.job_id, None)
            if job.job_id in _pending:
                _pending.remove(job.job_id)
            _reposition_pending_locked()
        raise
    _job_queue.put(job.job_id)
    return position


# --- routes -----------------------------------------------------------------

@app.get("/health")
async def health():
    """Readiness for the UI: ffmpeg, Ollama, model, Whisper state, paths."""
    global _health_cache, _health_cache_at
    now = time.monotonic()
    with _state_lock:
        if _health_cache is not None and now - _health_cache_at < HEALTH_CACHE_SECONDS:
            return _health_cache

    snapshot = pipeline.health_snapshot()
    payload = {
        **snapshot,
        "auth_required": bool(settings.auth_token),
        "paths": {
            "uploads": str(UPLOAD_DIR.resolve()),
            "work": str(WORK_DIR.resolve()),
            "output": str(RESULTS_DIR.resolve()),
            "database": str(settings.db_path.resolve()),
        },
    }
    with _state_lock:
        _health_cache = payload
        _health_cache_at = time.monotonic()
    return payload


@app.post("/upload")
async def upload(request: Request):
    """Accept a video upload, enqueue it, and start it when a worker is free."""
    filename = request.headers.get("x-filename") or request.query_params.get("name") \
        or "video.mp4"
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(415, f"Unsupported file type '{ext}'. "
                                 f"Allowed: {', '.join(sorted(ALLOWED_EXT))}")

    # Fail fast: refuse the upload before writing any bytes if the machine is
    # not ready (ffmpeg missing, Ollama down, or the LLM model not pulled).
    problems = pipeline.check_dependencies()
    if problems:
        raise HTTPException(503, "Cannot start: " + "; ".join(problems))

    job_id = uuid.uuid4().hex[:8]
    video = _source_path(job_id, filename)
    with video.open("wb") as f:
        async for chunk in request.stream():
            f.write(chunk)

    job = pipeline.JobState(job_id=job_id, filename=filename,
                            on_change=db.save_job)
    try:
        position = _enqueue(job)
    except Exception as exc:
        video.unlink(missing_ok=True)
        raise HTTPException(500, f"Could not record Job: {exc}") from exc

    return JSONResponse(status_code=202,
                        content={"job_id": job_id, "position": position})


@app.get("/status/{job_id}")
async def status(job_id: str):
    with _state_lock:
        job = JOBS.get(job_id)
    if job is not None:
        return _job_payload(job)
    row = db.get_job(job_id)
    if row is None:
        raise HTTPException(404, "Unknown job id")
    return _row_payload(row)


@app.get("/jobs")
async def jobs(limit: int = 50):
    """Newest-first Job history (durable, includes the live Jobs)."""
    rows = db.list_jobs(limit)
    with _state_lock:
        payloads = []
        for row in rows:
            live = JOBS.get(row["id"])
            payloads.append(_job_payload(live) if live is not None
                            else _row_payload(row))
    return {"jobs": payloads}


@app.get("/jobs/{job_id}")
async def job_detail(job_id: str):
    with _state_lock:
        job = JOBS.get(job_id)
    if job is not None:
        return _job_payload(job)
    row = db.get_job(job_id)
    if row is None:
        raise HTTPException(404, "Unknown job id")
    return _row_payload(row)


def _result_stem(result: dict) -> str | None:
    """Derive a safe artifact stem from a Job's markdown URL."""
    markdown = result.get("markdown") if isinstance(result, dict) else None
    if not isinstance(markdown, str):
        return None
    prefix = "/output/"
    if not markdown.startswith(prefix) or not markdown.endswith(".md"):
        return None
    stem = markdown[len(prefix):-len(".md")]
    allowed = set("abcdefghijklmnopqrstuvwxyz"
                  "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
    if not stem or any(c not in allowed for c in stem):
        return None
    return stem


@app.get("/jobs/{job_id}/transcript")
async def job_transcript(job_id: str):
    """Both transcript texts and artifact links for the Results screen."""
    with _state_lock:
        job = JOBS.get(job_id)
    if job is not None:
        result = job.result or {}
    else:
        row = db.get_job(job_id)
        if row is None:
            raise HTTPException(404, "Unknown job id")
        result = row.get("result") or {}

    stem = _result_stem(result)
    if stem is None:
        raise HTTPException(404, "No transcript artifacts for this Job")

    polished_path = RESULTS_DIR / f"{stem}.md"
    if not polished_path.is_file():
        raise HTTPException(404, "Transcript artifact not found")
    verbatim_path = RESULTS_DIR / f"{stem}.verbatim.md"

    artifacts = {}
    for key, suffix in (("markdown", ".md"), ("pdf", ".pdf"),
                        ("verbatim", ".verbatim.md"),
                        ("segments_json", ".segments.json"),
                        ("summary", ".summary.md")):
        href = result.get(key)
        if href:
            artifacts[key] = href
        elif (RESULTS_DIR / f"{stem}{suffix}").is_file():
            artifacts[key] = f"/output/{stem}{suffix}"

    return {
        "job_id": job_id,
        "title": result.get("title") or stem,
        "verbatim": (verbatim_path.read_text(encoding="utf-8")
                     if verbatim_path.is_file() else ""),
        "polished": polished_path.read_text(encoding="utf-8"),
        "duration_seconds": result.get("duration_seconds"),
        "language": result.get("language"),
        "artifacts": artifacts,
    }


@app.delete("/jobs/{job_id}")
async def cancel_job(job_id: str):
    """Remove a queued Job, or ask a running one to stop after its stage.

    Membership in `_pending` is the authoritative "still queued" test, because
    the worker removes the id before it starts. A running Job is CPU-bound
    inside a stage, so cancellation is cooperative: the worker notices
    `cancel_requested` after extract/transcribe/polish/structure/summary.
    """
    with _state_lock:
        job = JOBS.get(job_id)
        if job is None:
            row = db.get_job(job_id)
            if row is None:
                raise HTTPException(404, "Unknown job id")
            raise HTTPException(409, "Job has already finished")

        if job_id in _pending:
            JOBS.pop(job_id, None)
            _pending.remove(job_id)
            _reposition_pending_locked()
            filename = job.filename
            queued = True
        elif job.stage in FINISHED_STAGES:
            raise HTTPException(409, "Job has already finished")
        else:
            job.cancel_requested = True
            queued = False

    if not queued:
        return JSONResponse(
            status_code=202,
            content={"cancelling": job_id,
                     "detail": "Cancels after the current step"})

    db.delete_job(job_id)
    _source_path(job_id, filename).unlink(missing_ok=True)
    return {"removed": job_id}


@app.post("/jobs/{job_id}/retry")
async def retry_job(job_id: str):
    """Create a fresh Job from the retained Source video of a failed one."""
    with _state_lock:
        job = JOBS.get(job_id)
    if job is not None:
        stage, filename = job.stage, job.filename
    else:
        row = db.get_job(job_id)
        if row is None:
            raise HTTPException(404, "Unknown job id")
        stage, filename = row["stage"], row["filename"]

    if stage not in ("error", "interrupted", "cancelled"):
        raise HTTPException(
            409, "Only failed, interrupted, or cancelled Jobs can be retried")

    source = _source_path(job_id, filename)
    if not source.is_file():
        raise HTTPException(
            409, "The retained Source video for this Job is no longer on disk")

    problems = pipeline.check_dependencies()
    if problems:
        raise HTTPException(503, "Cannot start: " + "; ".join(problems))

    ext = Path(filename).suffix.lower()
    new_id = uuid.uuid4().hex[:8]
    destination = UPLOAD_DIR / f"{new_id}{ext}"
    try:
        os.link(source, destination)      # same directory, no copy cost
    except OSError:
        shutil.copy2(source, destination)

    new_job = pipeline.JobState(job_id=new_id, filename=filename,
                                on_change=db.save_job)
    try:
        position = _enqueue(new_job)
    except Exception as exc:
        destination.unlink(missing_ok=True)
        raise HTTPException(500, f"Could not record Job: {exc}") from exc

    return JSONResponse(status_code=202,
                        content={"job_id": new_id, "position": position,
                                 "source_job_id": job_id})


@app.get("/output/{name}")
async def output(name: str):
    # restrict to files the pipeline produces
    if (".." in name or "/" in name or
            not name.endswith((".md", ".pdf", ".json", ".zip"))):
        raise HTTPException(403, "Not allowed")

    if name.endswith(".zip"):
        return _artifact_zip(name[:-len(".zip")])

    path = RESULTS_DIR / name
    if not path.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(path)


ARTIFACT_SUFFIXES = (".md", ".pdf", ".verbatim.md",
                     ".segments.json", ".summary.md")


def _artifact_zip(stem: str) -> Response:
    """Bundle one Job's artifact set, 404 when no artifact matches."""
    if not stem or any(c not in "abcdefghijklmnopqrstuvwxyz"
                              "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
                       for c in stem):
        raise HTTPException(403, "Not allowed")
    files = [RESULTS_DIR / f"{stem}{suffix}" for suffix in ARTIFACT_SUFFIXES]
    files = [path for path in files if path.is_file()]
    if not files:
        raise HTTPException(404, "File not found")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in files:
            archive.write(path, arcname=path.name)
    buffer.seek(0)
    return Response(
        content=buffer.getvalue(), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{stem}.zip"'})


app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


@app.get("/", response_class=HTMLResponse)
async def index():
    return (BASE / "static" / "index.html").read_text(encoding="utf-8")
