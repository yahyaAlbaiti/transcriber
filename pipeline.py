"""Pipeline: video file -> polished markdown (+ verbatim transcript + PDF).

Stages (each reports progress through the job status dict):
  extract    - ffmpeg pulls 16 kHz mono WAV audio from the video
  transcribe - faster-whisper (CPU, int8) produces timestamped segments
  polish     - Ollama local LLM removes fillers / fixes grammar, chunk by chunk
  structure  - second LLM pass proposes title + section starts (JSON only);
               the markdown is then assembled deterministically, so body text
               can never be dropped or altered by the model
  summary    - optional derived chapters + summary (never part of the transcript)
  export     - writes .md, .verbatim.md, .json and renders a PDF

A running Job can be asked to stop between stages through `JobState.cancel_requested`;
a single CPU-bound stage (Whisper) still has to finish first, so cancellation is
cooperative and the UI says "cancels after the current step".

All model inference is local; no data ever leaves the machine.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import markdown as md_lib
import ollama
from faster_whisper import WhisperModel

import prompts
from config import settings

# --- tuning knobs -----------------------------------------------------------

WHISPER_MODEL = settings.whisper_model
WHISPER_DEVICE = settings.device
LLM_MODEL = settings.llm_model
CHUNK_CHARS = 1500           # transcript chars per LLM polish call
CHUNK_OVERLAP_CHARS = 150
AUDIO_NAME = "audio.wav"

# Structure pass windows (H1): a long transcript is sent in overlapping
# windows so one oversized prompt can never lose every heading at once.
STRUCTURE_WINDOW_BLOCKS = 40
STRUCTURE_WINDOW_CHARS = 6_000
STRUCTURE_WINDOW_OVERLAP = 2       # blocks repeated between adjacent windows
MIN_SECTION_GAP = 3                # blocks between accepted section starts

# Derived extras (H6a) use the same windowing shape, independently.
DERIVED_MIN_CHAPTER_GAP = 6


# --- job state --------------------------------------------------------------

class JobCancelled(RuntimeError):
    """Raised between stages when a running Job was asked to cancel."""


# Set once this process has successfully initialised a Whisper model. It is a
# diagnostic signal for /health, not a gate: Whisper may download lazily.
_whisper_loaded = False


@dataclass
class TranscriptSegment:
    start: float
    end: float
    text: str


@dataclass
class JobState:
    """Status record for one video.

    `on_change` is an optional write-through hook (app.py points it at the
    SQLite mirror). pipeline.py stays database-free; the callback is best
    effort and a failure in it never interrupts a Job.
    """

    filename: str
    job_id: str = ""
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    stage: str = "queued"            # queued/extract/transcribe/polish/structure/summary/export/done/error/interrupted/cancelled
    detail: str = ""
    progress: float = 0.0            # 0..1
    position: int = 0                # queued Jobs: how many are ahead (0 = next)
    error: str | None = None
    result: dict = field(default_factory=dict)

    # Cooperative cancellation: set by DELETE /jobs/{id} while the worker owns
    # the Job; checked after each stage in run_job().
    cancel_requested: bool = False

    # Optional result metadata (B2). Missing on old rows; the UI renders "—".
    started_at: str | None = None
    finished_at: str | None = None
    duration_seconds: float | None = None
    language: str | None = None
    source_bytes: int | None = None

    on_change: Callable[[JobState], None] | None = field(
        default=None, repr=False, compare=False)

    def _notify(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change(self)
            except Exception:
                # Persistence is a mirror; it must never break processing.
                pass

    def set(self, stage: str, progress: float, detail: str = "") -> None:
        self.stage = stage
        self.progress = progress
        self.detail = detail
        self._notify()

    def set_position(self, position: int) -> None:
        self.position = position
        self._notify()

    def fail(self, error: str) -> None:
        self.stage = "error"
        self.error = error
        self._notify()

    def cancel(self, detail: str = "Cancelled after the current step") -> None:
        self.stage = "cancelled"
        self.detail = detail
        self._notify()

    def set_result(self, result: dict) -> None:
        self.result = result
        self._notify()


# --- helpers ----------------------------------------------------------------

def slugify(name: str) -> str:
    name = Path(name).stem
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    name = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower()
    return name or "transcript"


def fmt_ts(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60:02d}:{s % 60:02d}"


def with_ollama_retry(fn, attempts: int = 3):
    last: Exception | None = None
    for _ in range(attempts):
        try:
            return fn()
        except Exception as e:  # connection hiccup with the local server
            last = e
    raise RuntimeError(f"Ollama call failed after {attempts} attempts: {last}")


def _normalize_model_name(name: str) -> str:
    """Drop an implicit `:latest` tag so `foo` and `foo:latest` compare equal.

    Ollama lists models with their full tag (e.g. `qwen2.5:3b`), while an
    explicit `:latest` may appear on either side of the comparison.
    """
    return name[: -len(":latest")] if name.endswith(":latest") else name


def _ollama_model_names() -> tuple[bool, list[str]]:
    """Return (reachable, model names) without raising."""
    try:
        listed = ollama.list()
    except Exception:
        return False, []

    models = getattr(listed, "models", None)
    if models is None and isinstance(listed, dict):
        models = listed.get("models")
    names: list[str] = []
    for model in models or []:
        name = getattr(model, "model", None) or getattr(model, "name", None)
        if name is None and isinstance(model, dict):
            name = model.get("model") or model.get("name")
        if name:
            names.append(str(name))
    return True, names


def health_snapshot() -> dict:
    """Granular readiness for GET /health and preflight.

    One call checks ffmpeg, Ollama, and the configured LLM model. `problems`
    keeps the upload preflight message identical to the previous behaviour.
    """
    ffmpeg_ok = shutil.which("ffmpeg") is not None
    ollama_ok, names = _ollama_model_names()
    wanted = _normalize_model_name(LLM_MODEL)
    llm_ok = ollama_ok and any(_normalize_model_name(n) == wanted for n in names)

    problems: list[str] = []
    if not ffmpeg_ok:
        problems.append("ffmpeg not found on PATH")
    if not ollama_ok:
        problems.append("Ollama is not reachable at localhost")
    elif not llm_ok:
        problems.append(
            f"model '{LLM_MODEL}' not pulled (run: ollama pull {LLM_MODEL})")

    return {
        "ffmpeg": {
            "ok": ffmpeg_ok,
            "detail": "ready" if ffmpeg_ok else "ffmpeg not found on PATH",
        },
        "ollama": {
            "ok": ollama_ok,
            "detail": "reachable" if ollama_ok else "Ollama is not reachable at localhost",
        },
        "llm": {"model": LLM_MODEL, "ok": llm_ok},
        "whisper": {"model": WHISPER_MODEL, "loaded": _whisper_loaded or None},
        "device": WHISPER_DEVICE,
        "backend": settings.backend,
        "problems": problems,
    }


def check_dependencies() -> list[str]:
    """Return human-readable problems; empty list means ready."""
    return health_snapshot()["problems"]


# --- stages -----------------------------------------------------------------

def extract_audio(video: Path, workdir: Path, job: JobState) -> Path:
    """ffmpeg extracts audio only — no video re-encoding, so it is fast."""
    audio = workdir / AUDIO_NAME
    job.set("extract", 0.02, "Extracting audio with ffmpeg")
    subprocess.run(
        ["ffmpeg", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(audio)],
        check=True, capture_output=True,
    )
    return audio


def _whisper_candidates() -> list[tuple[str, str]]:
    """(device, compute_type) attempts for the configured H5a mode."""
    if WHISPER_DEVICE == "cuda":
        return [("cuda", "float16")]
    if WHISPER_DEVICE == "auto":
        return [("cuda", "float16"), ("cpu", "int8")]
    return [("cpu", "int8")]


def load_whisper(job: JobState) -> WhisperModel:
    """Construct the Whisper model, falling back to CPU for `auto`."""
    global _whisper_loaded
    candidates = _whisper_candidates()
    last: Exception | None = None
    for i, (device, compute) in enumerate(candidates):
        job.set("transcribe", 0.1,
                f"Loading Whisper '{WHISPER_MODEL}' ({device}/{compute})")
        try:
            model = WhisperModel(WHISPER_MODEL, device=device,
                                 compute_type=compute)
        except Exception as e:
            last = e
            if i + 1 < len(candidates):
                job.set("transcribe", 0.1,
                        f"Whisper {device} unavailable ({type(e).__name__}); "
                        "falling back to CPU")
        else:
            _whisper_loaded = True
            return model
    raise RuntimeError(
        f"Could not initialise Whisper model '{WHISPER_MODEL}': {last}")


def transcribe(audio: Path, job: JobState) -> list[TranscriptSegment]:
    model = load_whisper(job)
    sequences, info = model.transcribe(str(audio), vad_filter=True)
    duration = max(info.duration, 1.0)
    job.duration_seconds = float(info.duration)
    job.language = getattr(info, "language", None)

    segments: list[TranscriptSegment] = []
    for seg in sequences:
        segments.append(TranscriptSegment(seg.start, seg.end, seg.text.strip()))
        frac = seg.end / duration
        job.set("transcribe", 0.1 + 0.35 * min(frac, 1.0),
                f"Transcribing… {fmt_ts(seg.end)} / {fmt_ts(duration)}")
    return segments


def split_chunks(segments: list[TranscriptSegment]) -> tuple[list[str], list[list[int]]]:
    """Split segment texts into ~CHUNK_CHARS chunks with light overlap.

    Returns (chunk_texts, chunk_index_ranges); each range lists the indices
    of the source segments (including the overlap tail) inside the chunk.
    """
    chunks: list[str] = []
    ranges: list[list[int]] = []
    i = next((k for k, s in enumerate(segments) if s.text), len(segments))
    while i < len(segments):
        buf, idx = [], []
        j = i
        while j < len(segments) and sum(len(t) + 1 for t in buf) <= CHUNK_CHARS:
            if segments[j].text:
                buf.append(segments[j].text)
                idx.append(j)
            j += 1
        chunks.append(" ".join(buf))
        ranges.append(idx)
        if j >= len(segments):
            break
        k, overlap = j - 1, 0
        while k > i and overlap < CHUNK_OVERLAP_CHARS:
            overlap += len(segments[k].text) + 1
            k -= 1
        i = k
    return chunks, ranges


POLISH_LEAD = re.compile(r"^[a-z\"'`(]")     # overlap continues a sentence


def polish_segments(segments: list[TranscriptSegment], job: JobState
                    ) -> tuple[str, list[dict]]:
    """Chunk-wise light polish; chunks overlap and are reassembled in order.

    Returns (cleaned_text, blocks) where each block is
    {"text": str, "start": float} — the approximate start time (seconds) of
    the block's first new content. The structure stage works on blocks, so
    the LLM can never drop or reorder body text.
    """
    chunks, ranges = split_chunks(segments)
    raw_blocks: list[tuple[str, int]] = []
    for n, (chunk, idx) in enumerate(zip(chunks, ranges)):
        job.set("polish", 0.45 + 0.4 * n / max(len(chunks), 1),
                f"Polishing chunk {n + 1}/{len(chunks)}")
        resp = with_ollama_retry(lambda: ollama.chat(
            model=LLM_MODEL,
            options={"temperature": 0.1},
            messages=[
                {"role": "system", "content": prompts.POLISH_SYSTEM},
                {"role": "user", "content": prompts.POLISH_USER.format(chunk=chunk)},
            ],
        ))
        text = resp["message"]["content"].strip().strip("`") \
            .removeprefix("markdown\n").strip()
        raw_blocks.append((text, ranges[n][0]))

    # Reassemble in chunk order. A block that begins mid-sentence (it
    # continues the previous chunk's overlap tail) merges into the previous
    # block instead of starting a new block.
    blocks: list[dict] = []
    for text, first_idx in raw_blocks:
        if not text or text in ("(empty)", "…"):
            continue
        if blocks and POLISH_LEAD.match(text[:1]):
            blocks[-1]["text"] = blocks[-1]["text"].rstrip() + " " + text
        else:
            blocks.append({"text": text, "start": segments[first_idx].start})
    if not blocks:  # degenerate: LLM returned nothing usable -> verbatim
        blocks = [{"text": " ".join(s.text for s in segments if s.text),
                   "start": segments[0].start if segments else 0.0}]
    cleaned = "\n\n".join(b["text"] for b in blocks)
    return cleaned, blocks


def block_windows(blocks: list[dict], *, max_blocks: int = STRUCTURE_WINDOW_BLOCKS,
                  max_chars: int = STRUCTURE_WINDOW_CHARS,
                  overlap: int = STRUCTURE_WINDOW_OVERLAP
                  ) -> list[tuple[int, int]]:
    """Partition blocks into contiguous [start, end) windows with overlap.

    A window closes when it reaches `max_blocks` or the next block would take
    it past `max_chars` (the first block of a window is always included, even
    if oversized). Adjacent windows repeat `overlap` blocks so a section that
    starts near a boundary is visible to both.
    """
    if not blocks:
        return []
    windows: list[tuple[int, int]] = []
    start = 0
    total = len(blocks)
    while start < total:
        end = start
        chars = 0
        while end < total and end - start < max_blocks:
            size = len(blocks[end].get("text", ""))
            if end > start and chars + size > max_chars:
                break
            chars += size
            end += 1
        windows.append((start, end))
        if end >= total:
            break
        start = max(end - overlap, start + 1)
    return windows


def _numbered_blocks(blocks: list[dict], start: int, end: int) -> str:
    """Render one window using GLOBAL 1-based block numbers (B1..Bn)."""
    return "\n\n".join(
        f"B{i} [{fmt_ts(blocks[i - 1]['start'])}] {blocks[i - 1]['text']}"
        for i in range(start + 1, end + 1))


def _call_json_llm(system: str, user: str, temperature: float) -> dict:
    resp = with_ollama_retry(lambda: ollama.chat(
        model=LLM_MODEL,
        format="json",
        options={"temperature": temperature},
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    ))
    data = json.loads(resp["message"]["content"])
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def _section_candidates(data: dict, start: int, end: int,
                        total_blocks: int) -> list[tuple[int, str]]:
    """Validate one window's sections against GLOBAL block indices."""
    out: list[tuple[int, str]] = []
    for sec in data.get("sections") or []:
        try:
            p = int(sec["before_block"])
            title = str(sec["title"]).strip().strip('"')
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if not title or p <= 1 or p > total_blocks:
            continue
        if not (start < p <= end):      # index belongs to another window
            continue
        out.append((p, title))
    out.sort(key=lambda item: item[0])
    return out


def _chapter_candidates(data: dict, start: int, end: int,
                        total_blocks: int) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for chapter in data.get("chapters") or []:
        try:
            p = int(chapter["before_block"])
            title = str(chapter["title"]).strip().strip('"')
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if not title or p <= 1 or p > total_blocks:
            continue
        if not (start < p <= end):
            continue
        out.append((p, title))
    out.sort(key=lambda item: item[0])
    return out


def merge_section_candidates(candidates: list[tuple[int, str]],
                             min_gap: int = MIN_SECTION_GAP) -> dict[int, str]:
    """Deterministic merge: first-seen wins, ascending, minimum gap.

    `candidates` arrive in window order with each window already sorted, so
    "first-seen" means the earliest window that proposed an index wins. A
    negative gap (an index behind an accepted one) is rejected, which also
    enforces monotonic order.
    """
    starts: dict[int, str] = {}
    last: int | None = None
    for position, title in candidates:
        if position in starts:
            continue
        if last is not None and position - last < min_gap:
            continue
        starts[position] = title
        last = position
    return starts


def add_structure(blocks: list[dict], job: JobState,
                  fallback_title: str) -> tuple[str, str]:
    """Build the final markdown deterministically, window by window.

    The LLM only proposes a title and where sections start (as JSON over
    globally numbered blocks). Body text is taken verbatim from the polished
    blocks — it is impossible for the model to drop or alter content here.
    A failed window is skipped; if every window fails, the job still succeeds
    with the slug title and no sections.
    """
    job.set("structure", 0.88, "Adding structure and headings")
    windows = block_windows(blocks)
    title = fallback_title
    have_title = False
    candidates: list[tuple[int, str]] = []
    succeeded = 0
    failed = 0

    for n, (start, end) in enumerate(windows, 1):
        job.set("structure", 0.88 + 0.02 * n / max(len(windows), 1),
                f"Structuring window {n}/{len(windows)}")
        numbered = _numbered_blocks(blocks, start, end)
        try:
            data = _call_json_llm(
                prompts.STRUCTURE_SYSTEM,
                prompts.STRUCTURE_USER.format(numbered=numbered),
                temperature=0.2,
            )
        except Exception:
            failed += 1
            continue
        succeeded += 1
        proposed = str(data.get("title") or "").strip().strip('"')
        if proposed and not have_title:
            title, have_title = proposed, True
        candidates.extend(
            _section_candidates(data, start, end, len(blocks)))

    starts = merge_section_candidates(candidates)
    if windows and succeeded == 0:
        # structure is cosmetic; never block the content on it
        job.set("structure", 0.9,
                f"Structure pass skipped after {failed} failed window(s) — "
                "using plain output")
    elif failed:
        job.set("structure", 0.9,
                f"Structure: {succeeded}/{len(windows)} windows succeeded; "
                f"{failed} skipped")

    parts = [f"# {title}"]
    for i, b in enumerate(blocks, 1):
        if i in starts:
            parts += ["", f"## [{fmt_ts(b['start'])}] — {starts[i]}"]
        parts += ["", b["text"]]
    return title, "\n".join(parts) + "\n"


def _reduce_summaries(summaries: list[str]) -> str:
    """Reduce per-window notes to one paragraph; fall back to concatenation."""
    if not summaries:
        return ""
    if len(summaries) == 1:
        return summaries[0]
    try:
        resp = with_ollama_retry(lambda: ollama.chat(
            model=LLM_MODEL,
            options={"temperature": 0.2},
            messages=[
                {"role": "system", "content": prompts.DERIVED_REDUCE_SYSTEM},
                {"role": "user", "content": prompts.DERIVED_REDUCE_USER.format(
                    summaries="\n\n".join(summaries))},
            ],
        ))
        text = resp["message"]["content"].strip()
        if text:
            return text
    except Exception:
        pass
    return "\n\n".join(summaries)


def generate_derived(blocks: list[dict], job: JobState) -> str | None:
    """Map-reduce chapters + summary. Returns markdown, or None if unusable.

    Derived extras are strictly auxiliary: they are never merged into the
    transcript and a failure here is non-fatal to the Job.
    """
    job.set("summary", 0.91, "Generating derived chapters and summary")
    windows = block_windows(blocks)
    summaries: list[str] = []
    candidates: list[tuple[int, str]] = []
    succeeded = 0

    for n, (start, end) in enumerate(windows, 1):
        job.set("summary", 0.91 + 0.02 * n / max(len(windows), 1),
                f"Summarising window {n}/{len(windows)}")
        numbered = _numbered_blocks(blocks, start, end)
        try:
            data = _call_json_llm(
                prompts.DERIVED_SYSTEM,
                prompts.DERIVED_USER.format(numbered=numbered),
                temperature=0.3,
            )
        except Exception:
            continue
        succeeded += 1
        summary = str(data.get("summary") or "").strip()
        if summary:
            summaries.append(summary)
        candidates.extend(
            _chapter_candidates(data, start, end, len(blocks)))

    if not summaries and not candidates:
        job.set("summary", 0.94,
                "Derived extras skipped — no usable output")
        return None

    chapters = merge_section_candidates(
        candidates, min_gap=DERIVED_MIN_CHAPTER_GAP)
    summary = _reduce_summaries(summaries).strip()

    lines = [
        "# Derived — not part of the transcript",
        "",
        "> Generated from the transcript for navigation. This file is not part",
        "> of the transcript and may paraphrase; the transcript remains the record.",
        "",
    ]
    if chapters:
        lines += ["## Chapters", ""]
        for position in sorted(chapters):
            start = blocks[position - 1]["start"]
            lines.append(f"- **[{fmt_ts(start)}]** — {chapters[position]}")
        lines.append("")
    if summary:
        lines += ["## Summary", "", summary, ""]

    job.set("summary", 0.94,
            f"Derived extras ready ({len(chapters)} chapters, "
            f"{succeeded}/{len(windows)} windows)")
    return "\n".join(lines)


def render_pdf(markdown_text: str, out_pdf: Path, title: str) -> None:
    html_body = md_lib.markdown(markdown_text, extensions=["toc", "tables"])
    html = f"""\
<!doctype html><html><head><meta charset="utf-8"><title>{title}</title>
<style>
  body {{ font-family: Georgia, serif; margin: 2.5cm; line-height: 1.55;
         color: #111; font-size: 11.5pt; }}
  h1 {{ font-size: 20pt; margin-bottom: .3em; }}
  h2 {{ font-size: 14pt; margin-top: 1.4em; border-bottom: 1px solid #ccc;
        padding-bottom: 2px; }}
  p {{ margin: .6em 0; }}
  blockquote {{ color: #555; border-left: 3px solid #bbb;
                margin-left: 0; padding-left: 12px; }}
</style></head><body>{html_body}</body></html>"""
    from weasyprint import HTML
    HTML(string=html, base_url=".").write_pdf(str(out_pdf))


def export(results_dir: Path, stem: str, segments: list[TranscriptSegment],
           title: str, doc: str, job: JobState,
           derived: str | None = None) -> dict:
    job.set("export", 0.95, "Writing markdown and PDF")
    results_dir = Path(results_dir)

    # Staging directory lives inside results_dir so the final publish step is
    # a same-filesystem rename (atomic), not a cross-device copy. The leading
    # dot keeps it hidden from the /output/{name} route, which only serves
    # names ending in .md/.pdf/.json, so half-written files are undownloadable.
    tmp = Path(tempfile.mkdtemp(prefix=f".{stem}-", dir=results_dir))
    published: list[Path] = []
    names = [f"{stem}.md", f"{stem}.pdf",
             f"{stem}.verbatim.md", f"{stem}.segments.json"]
    if derived is not None:
        names.append(f"{stem}.summary.md")
    try:
        (tmp / f"{stem}.md").write_text(doc, encoding="utf-8")

        verbatim = [f"# {title} (verbatim)", ""]
        verbatim += [f"**[{fmt_ts(s.start)}]** {s.text}" for s in segments if s.text]
        (tmp / f"{stem}.verbatim.md").write_text(
            "\n".join(verbatim) + "\n", encoding="utf-8")

        (tmp / f"{stem}.segments.json").write_text(
            json.dumps([asdict(s) for s in segments], indent=2), encoding="utf-8")

        render_pdf(doc, tmp / f"{stem}.pdf", title)

        if derived is not None:
            (tmp / f"{stem}.summary.md").write_text(
                derived, encoding="utf-8")

        # All files exist and are complete; publish them. If any rename fails,
        # the exception handler removes the ones already published so a
        # downloaded file always implies a complete artifact set.
        #
        # Invariant: stems embed a unique job_id, so concurrent runs can never
        # target the same published paths. The rollback below can therefore
        # only ever delete this run's own files, never another run's artifacts.
        for name in names:
            os.replace(tmp / name, results_dir / name)
            published.append(results_dir / name)
    except Exception:
        for path in published:
            path.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    result = {
        "title": title,
        "markdown": f"/output/{stem}.md",
        "pdf": f"/output/{stem}.pdf",
        "verbatim": f"/output/{stem}.verbatim.md",
        "segments_json": f"/output/{stem}.segments.json",
    }
    if derived is not None:
        result["summary"] = f"/output/{stem}.summary.md"
    # B2 metadata is additive: old rows simply lack these keys.
    if job.duration_seconds is not None:
        result["duration_seconds"] = round(float(job.duration_seconds), 2)
    if job.language:
        result["language"] = job.language
    if job.source_bytes is not None:
        result["source_bytes"] = int(job.source_bytes)
    return result


def _check_cancelled(job: JobState, stage_label: str) -> None:
    """Cooperative cancellation point between pipeline stages."""
    if job.cancel_requested:
        raise JobCancelled(stage_label)


def run_job(job: JobState, video: Path, workdir: Path, results_dir: Path) -> None:
    """Full pipeline for one video. Raises on error (caught by the worker)."""
    slug = slugify(job.filename)
    stem = f"{slug}-{job.job_id}" if job.job_id else slug
    try:
        # workdir may not exist yet for custom callers
        Path(workdir).mkdir(parents=True, exist_ok=True)
        job.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            job.source_bytes = Path(video).stat().st_size
        except OSError:
            job.source_bytes = None

        audio = extract_audio(video, workdir, job)
        _check_cancelled(job, "extract")

        segments = transcribe(audio, job)
        _check_cancelled(job, "transcribe")

        cleaned, blocks = polish_segments(segments, job)
        _check_cancelled(job, "polish")

        title, doc = add_structure(blocks, job, fallback_title=slug)
        _check_cancelled(job, "structure")

        # H6a derived extras are optional: any failure leaves the core
        # transcript artifacts untouched and the Job succeeds.
        derived: str | None = None
        try:
            derived = generate_derived(blocks, job)
        except Exception as e:
            job.set("summary", 0.94,
                    f"Derived extras skipped ({type(e).__name__}) — "
                    "transcript unaffected")
        _check_cancelled(job, "summary")

        result = export(results_dir, stem, segments, title, doc, job,
                        derived=derived)
        job.finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        result["started_at"] = job.started_at
        result["finished_at"] = job.finished_at
        job.set_result(result)
        job.set("done", 1.0, "Finished")
    except JobCancelled as exc:
        job.cancel(f"Cancelled after the {exc} step")
        raise
    except Exception as e:  # surfaced to the UI verbatim
        job.fail(str(e))
        raise
