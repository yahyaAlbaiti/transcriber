from __future__ import annotations

import re

import pytest

import pipeline


def make_blocks(n: int) -> list[dict]:
    return [{"text": f"word {i}", "start": float(i * 10)} for i in range(1, n + 1)]


def test_block_windows_partition_with_overlap():
    blocks = make_blocks(100)
    windows = pipeline.block_windows(blocks)
    assert windows == [(0, 40), (38, 78), (76, 100)]


def test_block_windows_respect_char_budget():
    blocks = [{"text": "x" * 6, "start": 0.0} for _ in range(10)]
    windows = pipeline.block_windows(
        blocks, max_blocks=100, max_chars=13, overlap=0)
    assert all(end - start <= 2 for start, end in windows)
    assert windows[0] == (0, 2)


def test_merge_is_first_seen_ascending_and_gapped():
    merged = pipeline.merge_section_candidates(
        [(2, "a"), (2, "ignored"), (4, "too-close"), (5, "b"), (9, "c")],
        min_gap=3)
    assert merged == {2: "a", 5: "b", 9: "c"}


def test_section_candidates_validate_global_window_bounds():
    data = {"sections": [
        {"before_block": 0, "title": "zero"},
        {"before_block": 1, "title": "title-block"},
        {"before_block": 39, "title": "before-window"},
        {"before_block": 40, "title": "in-window"},
        {"before_block": 60, "title": "also-in-window"},
        {"before_block": 79, "title": "after-window"},
        {"before_block": 101, "title": "past-end"},
        {"before_block": "x", "title": "bad"},
    ]}
    assert pipeline._section_candidates(data, 39, 78, 100) == [
        (40, "in-window"), (60, "also-in-window")]


def test_structure_skips_failed_window_and_merges_rest(monkeypatch):
    blocks = make_blocks(100)
    calls: list[str] = []

    def fake_llm(system, user, temperature):
        calls.append(user)
        if len(calls) == 1:
            raise RuntimeError("window one failed")
        ids = [int(n) for n in re.findall(r"B(\d+)", user)]
        return {
            "title": "Recovered title" if len(calls) == 2 else "",
            "sections": [{"before_block": ids[1], "title": "A section"}],
        }

    monkeypatch.setattr(pipeline, "_call_json_llm", fake_llm)
    job = pipeline.JobState(filename="demo.mp4")
    title, doc = pipeline.add_structure(blocks, job, fallback_title="demo")

    assert len(calls) == 3
    assert title == "Recovered title"
    assert "## [" in doc
    assert "window" in job.detail and "succeeded" in job.detail


def test_structure_total_failure_falls_back_to_slug(monkeypatch):
    def always_fail(system, user, temperature):
        raise RuntimeError("ollama down")

    monkeypatch.setattr(pipeline, "_call_json_llm", always_fail)
    job = pipeline.JobState(filename="demo.mp4")
    title, doc = pipeline.add_structure(make_blocks(10), job, fallback_title="demo")

    assert title == "demo"
    assert doc.startswith("# demo\n")
    assert "## [" not in doc
    assert "Structure pass skipped" in job.detail


def test_json_llm_rejects_non_object(monkeypatch):
    monkeypatch.setattr(pipeline, "with_ollama_retry",
                        lambda fn, attempts=3: fn())
    monkeypatch.setattr(
        pipeline.ollama, "chat",
        lambda **kwargs: {"message": {"content": "[]"}})

    with pytest.raises(ValueError, match="JSON object"):
        pipeline._call_json_llm("system", "user", 0.2)
