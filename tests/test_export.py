from __future__ import annotations

import os
from pathlib import Path

import pytest

import pipeline


SEGMENTS = [pipeline.TranscriptSegment(0.0, 1.5, "hello"),
            pipeline.TranscriptSegment(1.5, 2.0, "world")]


def _job() -> pipeline.JobState:
    return pipeline.JobState(filename="demo.mp4", job_id="abcd1234")


def _fake_pdf(doc, out_pdf, title):
    Path(out_pdf).write_bytes(b"%PDF-1.4 fake")


def test_export_publishes_core_and_derived(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "render_pdf", _fake_pdf)
    job = _job()
    job.duration_seconds = 1122.4
    job.language = "en"
    job.source_bytes = 257949696
    result = pipeline.export(
        tmp_path, "demo-abcd1234", SEGMENTS, "Title",
        "# Title\n\nbody\n", job, derived="# Derived\n\nsummary\n")

    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == sorted([
        "demo-abcd1234.md",
        "demo-abcd1234.pdf",
        "demo-abcd1234.verbatim.md",
        "demo-abcd1234.segments.json",
        "demo-abcd1234.summary.md",
    ])
    assert result["summary"] == "/output/demo-abcd1234.summary.md"
    assert result["duration_seconds"] == 1122.4
    assert result["language"] == "en"
    assert result["source_bytes"] == 257949696
    assert (tmp_path / "demo-abcd1234.summary.md").read_text().startswith(
        "# Derived")


def test_export_without_derived_omits_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "render_pdf", _fake_pdf)
    result = pipeline.export(
        tmp_path, "demo-abcd1234", SEGMENTS, "Title",
        "# Title\n\nbody\n", _job())
    assert "summary" not in result
    # Old Jobs without metadata still render; the keys are simply absent.
    assert "duration_seconds" not in result
    assert "language" not in result
    assert "source_bytes" not in result
    assert not (tmp_path / "demo-abcd1234.summary.md").exists()


def test_pdf_failure_leaves_no_residue(tmp_path, monkeypatch):
    def boom(doc, out_pdf, title):
        Path(out_pdf).write_bytes(b"partial")
        raise RuntimeError("weasyprint exploded")

    monkeypatch.setattr(pipeline, "render_pdf", boom)
    with pytest.raises(RuntimeError, match="weasyprint exploded"):
        pipeline.export(tmp_path, "fail-abcd1234", SEGMENTS, "Title",
                        "# Title\n\nbody\n", _job())
    assert list(tmp_path.iterdir()) == []


def test_mid_publish_failure_rolls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "render_pdf", _fake_pdf)
    real_replace = os.replace

    def flaky_replace(src, dst):
        if str(dst).endswith(".pdf"):
            raise OSError("rename failed")
        return real_replace(src, dst)

    monkeypatch.setattr(pipeline.os, "replace", flaky_replace)
    with pytest.raises(OSError, match="rename failed"):
        pipeline.export(tmp_path, "pub-abcd1234", SEGMENTS, "Title",
                        "# Title\n\nbody\n", _job())
    assert list(tmp_path.iterdir()) == []
