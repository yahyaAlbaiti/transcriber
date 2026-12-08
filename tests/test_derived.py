from __future__ import annotations

import pipeline


def make_blocks(n: int) -> list[dict]:
    return [{"text": f"word {i}", "start": float(i * 10)} for i in range(1, n + 1)]


def test_generate_derived_builds_labelled_summary_and_chapters(monkeypatch):
    def fake_llm(system, user, temperature):
        return {
            "summary": "A window summary.",
            "chapters": [
                {"before_block": 2, "title": "Opening"},
                {"before_block": 10, "title": "Later"},
            ],
        }

    monkeypatch.setattr(pipeline, "_call_json_llm", fake_llm)
    job = pipeline.JobState(filename="demo.mp4")
    derived = pipeline.generate_derived(make_blocks(20), job)

    assert derived is not None
    assert derived.startswith("# Derived — not part of the transcript")
    assert "## Chapters" in derived
    assert "## Summary" in derived
    assert "A window summary." in derived
    assert "Opening" in derived
    assert "Later" in derived
    assert "2 chapters" in job.detail


def test_generate_derived_failure_is_non_fatal_and_returns_none(monkeypatch):
    def always_fail(system, user, temperature):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(pipeline, "_call_json_llm", always_fail)
    job = pipeline.JobState(filename="demo.mp4")
    assert pipeline.generate_derived(make_blocks(5), job) is None
    assert "skipped" in job.detail


def test_run_job_survives_derived_failure(tmp_path, monkeypatch):
    segments = [pipeline.TranscriptSegment(0.0, 1.0, "hi")]
    blocks = [{"text": "hi", "start": 0.0}]

    monkeypatch.setattr(pipeline, "extract_audio",
                        lambda video, workdir, job: tmp_path / "audio.wav")
    monkeypatch.setattr(pipeline, "transcribe",
                        lambda audio, job: segments)
    monkeypatch.setattr(pipeline, "polish_segments",
                        lambda segs, job: ("hi", blocks))
    monkeypatch.setattr(pipeline, "add_structure",
                        lambda blocks, job, fallback_title: ("Title", "# Title\n"))

    def explode(blocks, job):
        raise RuntimeError("summary model down")

    monkeypatch.setattr(pipeline, "generate_derived", explode)

    def fake_export(results_dir, stem, segments, title, doc, job, derived=None):
        assert derived is None
        return {"title": title, "markdown": f"/output/{stem}.md"}

    monkeypatch.setattr(pipeline, "export", fake_export)
    job = pipeline.JobState(filename="demo.mp4", job_id="abcd1234")
    pipeline.run_job(job, tmp_path / "v.mp4", tmp_path / "work", tmp_path)

    assert job.stage == "done"
    assert job.error is None
    assert job.result["title"] == "Title"
