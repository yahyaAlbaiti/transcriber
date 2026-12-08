from __future__ import annotations

import pytest

import pipeline


class FakeWhisper:
    calls: list[tuple[str, str]] = []

    def __init__(self, model, device, compute_type):
        FakeWhisper.calls.append((device, compute_type))
        if device == "cuda" and FakeWhisper.cuda_fails:
            raise RuntimeError("no CUDA")

    cuda_fails = True


def test_auto_mode_falls_back_to_cpu(monkeypatch):
    FakeWhisper.calls = []
    FakeWhisper.cuda_fails = True
    monkeypatch.setattr(pipeline, "WHISPER_DEVICE", "auto")
    monkeypatch.setattr(pipeline, "WhisperModel", FakeWhisper)
    job = pipeline.JobState(filename="demo.mp4")

    pipeline.load_whisper(job)

    assert FakeWhisper.calls == [("cuda", "float16"), ("cpu", "int8")]


def test_auto_mode_uses_cuda_when_available(monkeypatch):
    FakeWhisper.calls = []
    FakeWhisper.cuda_fails = False
    monkeypatch.setattr(pipeline, "WHISPER_DEVICE", "auto")
    monkeypatch.setattr(pipeline, "WhisperModel", FakeWhisper)

    pipeline.load_whisper(pipeline.JobState(filename="demo.mp4"))

    assert FakeWhisper.calls == [("cuda", "float16")]


def test_explicit_cuda_fails_instead_of_downgrading(monkeypatch):
    FakeWhisper.calls = []
    FakeWhisper.cuda_fails = True
    monkeypatch.setattr(pipeline, "WHISPER_DEVICE", "cuda")
    monkeypatch.setattr(pipeline, "WhisperModel", FakeWhisper)

    with pytest.raises(RuntimeError, match="Could not initialise Whisper"):
        pipeline.load_whisper(pipeline.JobState(filename="demo.mp4"))
    assert FakeWhisper.calls == [("cuda", "float16")]
