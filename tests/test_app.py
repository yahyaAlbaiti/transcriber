from __future__ import annotations

import io
import threading
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

import app as app_module
import pipeline
from config import settings


def wait_for_stage(client, job_id, stage="done", timeout=5.0):
    deadline = time.time() + timeout
    payload = None
    while time.time() < deadline:
        payload = client.get(f"/status/{job_id}").json()
        if payload["stage"] == stage:
            return payload
        if payload["stage"] in ("error", "interrupted", "cancelled"):
            return payload
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} never reached {stage}: {payload}")


@pytest.fixture
def client(tmp_path, monkeypatch):
    settings.db_path = tmp_path / "jobs.db"
    settings.auth_token = ""

    uploads, work, results = (tmp_path / "uploads", tmp_path / "work",
                              tmp_path / "output")
    for directory in (uploads, work, results):
        directory.mkdir()
    monkeypatch.setattr(app_module, "UPLOAD_DIR", uploads)
    monkeypatch.setattr(app_module, "WORK_DIR", work)
    monkeypatch.setattr(app_module, "RESULTS_DIR", results)
    monkeypatch.setattr(app_module.pipeline, "check_dependencies", lambda: [])

    def fake_run(job, video, workdir, results_dir):
        job.set_result({"title": "Done", "markdown": "/output/x.md",
                        "pdf": "/output/x.pdf"})
        job.set("done", 1.0, "Finished")

    monkeypatch.setattr(app_module.pipeline, "run_job", fake_run)

    with app_module._state_lock:
        app_module.JOBS.clear()
        app_module._pending.clear()
    while True:
        try:
            app_module._job_queue.get_nowait()
            app_module._job_queue.task_done()
        except Exception:
            break

    with TestClient(app_module.app) as test_client:
        yield test_client

    with app_module._state_lock:
        app_module.JOBS.clear()
        app_module._pending.clear()


def test_upload_is_accepted_enqueued_and_completes(client):
    response = client.post("/upload?name=demo.mp4", content=b"video bytes")
    assert response.status_code == 202
    body = response.json()
    assert body["position"] == 0

    job_id = body["job_id"]
    status = wait_for_stage(client, job_id)
    assert status["stage"] == "done"
    assert status["result"]["title"] == "Done"

    detail = client.get(f"/jobs/{job_id}")
    assert detail.status_code == 200
    assert detail.json()["job_id"] == job_id

    history = client.get("/jobs").json()["jobs"]
    assert any(row["job_id"] == job_id for row in history)


def test_validation_and_preflight_happen_before_bytes_are_written(
        client, monkeypatch):
    assert client.post("/upload?name=bad.txt", content=b"x").status_code == 415

    monkeypatch.setattr(app_module.pipeline, "check_dependencies",
                        lambda: ["model 'x' not pulled"])
    response = client.post("/upload?name=demo.mp4", content=b"x")
    assert response.status_code == 503
    assert "Cannot start" in response.json()["detail"]
    assert list(app_module.UPLOAD_DIR.iterdir()) == []


def test_second_upload_queues_instead_of_409(client, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def blocking_run(job, video, workdir, results_dir):
        order.append(job.filename)
        if job.filename == "first.mp4":
            job.set("extract", 0.1, "Working")
            started.set()
            assert release.wait(5)
        job.set_result({"title": job.filename, "markdown": "/output/x.md"})
        job.set("done", 1.0, "Finished")

    monkeypatch.setattr(app_module.pipeline, "run_job", blocking_run)

    first = client.post("/upload?name=first.mp4", content=b"one")
    assert first.status_code == 202
    assert started.wait(3)

    second = client.post("/upload?name=second.mp4", content=b"two")
    third = client.post("/upload?name=third.mp4", content=b"three")
    assert second.status_code == 202          # no 409 while first runs
    assert third.status_code == 202
    second_id, third_id = second.json()["job_id"], third.json()["job_id"]

    assert client.get(f"/status/{second_id}").json()["position"] == 0
    assert client.get(f"/status/{third_id}").json()["position"] == 1
    assert client.get(f"/status/{second_id}").json()["stage"] == "queued"

    release.set()
    assert wait_for_stage(client, third_id)["stage"] == "done"
    assert order == ["first.mp4", "second.mp4", "third.mp4"]


def test_optional_bearer_token_protects_data_routes(client):
    settings.auth_token = "secret-token"

    # The shell and its assets load so the page can show its token prompt,
    # but no data route is readable without the token.
    assert client.get("/").status_code == 200
    assert client.get("/static/index.html").status_code == 200
    assert client.get("/jobs").status_code == 401

    assert client.get("/jobs", headers={
        "Authorization": "Bearer secret-token"}).status_code == 200

    assert client.get("/?token=secret-token").status_code == 200
    assert client.get("/jobs").status_code == 200      # cookie bootstrapped

    fresh = TestClient(app_module.app)
    try:
        assert fresh.get("/jobs", headers={
            "Authorization": "Bearer wrong"}).status_code == 401
        assert fresh.get("/?token=wrong").status_code == 200
        assert fresh.get("/jobs").status_code == 401
        # Non-ASCII tokens are simply wrong; they must not break the middleware.
        assert fresh.get("/jobs?token=%E2%98%83").status_code == 401
    finally:
        fresh.close()


def test_cancel_removes_a_queued_job_and_cooperatively_cancels_a_running_one(
        client, monkeypatch):
    started = threading.Event()
    release = threading.Event()
    order: list[str] = []

    def blocking_run(job, video, workdir, results_dir):
        order.append(job.filename)
        if job.filename == "first.mp4":
            job.set("extract", 0.1, "Working")
            started.set()
            assert release.wait(5)
            if job.cancel_requested:
                job.cancel("Cancelled after the extract step")
                raise app_module.pipeline.JobCancelled("extract")
        job.set_result({"title": job.filename, "markdown": "/output/x.md"})
        job.set("done", 1.0, "Finished")

    monkeypatch.setattr(app_module.pipeline, "run_job", blocking_run)

    first = client.post("/upload?name=first.mp4", content=b"one")
    assert first.status_code == 202
    assert started.wait(3)

    second = client.post("/upload?name=second.mp4", content=b"two")
    third = client.post("/upload?name=third.mp4", content=b"three")
    second_id, third_id = second.json()["job_id"], third.json()["job_id"]

    # A running Job accepts a cooperative cancel request and reports 202.
    request = client.delete(f"/jobs/{first.json()['job_id']}")
    assert request.status_code == 202
    assert request.json()["detail"] == "Cancels after the current step"
    assert client.get(f"/status/{first.json()['job_id']}").json()[
        "cancel_requested"] is True

    removed = client.delete(f"/jobs/{third_id}")
    assert removed.status_code == 200
    assert client.get(f"/status/{third_id}").status_code == 404
    assert client.get(f"/jobs/{third_id}").status_code == 404
    assert not (app_module.UPLOAD_DIR / f"{third_id}.mp4").exists()
    # The remaining queued Job moves up to the front.
    assert client.get(f"/status/{second_id}").json()["position"] == 0

    release.set()
    assert wait_for_stage(client, first.json()["job_id"])["stage"] == "cancelled"
    assert wait_for_stage(client, second_id)["stage"] == "done"
    assert order == ["first.mp4", "second.mp4"]

    # Settled Jobs cannot be cancelled again.
    assert client.delete(f"/jobs/{first.json()['job_id']}").status_code == 409


def test_retry_reuses_the_retained_source_video(client, monkeypatch):
    calls: list[str] = []

    def once_failing_run(job, video, workdir, results_dir):
        calls.append(job.filename)
        if len(calls) == 1:
            job.fail("boom")
            raise RuntimeError("boom")
        job.set_result({"title": "Done", "markdown": "/output/x.md"})
        job.set("done", 1.0, "Finished")

    monkeypatch.setattr(app_module.pipeline, "run_job", once_failing_run)

    response = client.post("/upload?name=broken.mp4", content=b"bytes")
    old_id = response.json()["job_id"]
    assert wait_for_stage(client, old_id)["stage"] == "error"

    retry = client.post(f"/jobs/{old_id}/retry")
    assert retry.status_code == 202
    new_id = retry.json()["job_id"]
    assert new_id != old_id
    assert retry.json()["source_job_id"] == old_id
    assert wait_for_stage(client, new_id)["stage"] == "done"
    assert calls == ["broken.mp4", "broken.mp4"]

    # Both Source video paths are retained, and the old row stays in history.
    assert (app_module.UPLOAD_DIR / f"{old_id}.mp4").is_file()
    assert (app_module.UPLOAD_DIR / f"{new_id}.mp4").is_file()
    assert client.get(f"/jobs/{old_id}").json()["stage"] == "error"

    # Only failed or interrupted Jobs may be retried.
    assert client.post(f"/jobs/{new_id}/retry").status_code == 409


def test_retry_refuses_when_the_source_video_is_gone(client, monkeypatch):
    def failing_run(job, video, workdir, results_dir):
        job.fail("boom")
        raise RuntimeError("boom")

    monkeypatch.setattr(app_module.pipeline, "run_job", failing_run)
    response = client.post("/upload?name=gone.mp4", content=b"bytes")
    job_id = response.json()["job_id"]
    assert wait_for_stage(client, job_id)["stage"] == "error"

    (app_module.UPLOAD_DIR / f"{job_id}.mp4").unlink()
    retry = client.post(f"/jobs/{job_id}/retry")
    assert retry.status_code == 409
    assert "Source video" in retry.json()["detail"]


def test_zip_endpoint_bundles_only_present_artifacts(client):
    stem = "demo-abc12345"
    suffixes = (".md", ".pdf", ".verbatim.md", ".segments.json")
    for suffix in suffixes:
        (app_module.RESULTS_DIR / f"{stem}{suffix}").write_text(suffix)

    response = client.get(f"/output/{stem}.zip")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {
            f"{stem}{suffix}" for suffix in suffixes}

    (app_module.RESULTS_DIR / f"{stem}.summary.md").write_text("summary")
    response = client.get(f"/output/{stem}.zip")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert f"{stem}.summary.md" in archive.namelist()

    assert client.get("/output/missing.zip").status_code == 404
    assert client.get("/output/bad$name.zip").status_code == 403


def test_health_shape_and_cache(client, monkeypatch):
    calls = {"n": 0}

    def snapshot():
        calls["n"] += 1
        return {
            "ffmpeg": {"ok": True, "detail": "ready"},
            "ollama": {"ok": True, "detail": "reachable"},
            "llm": {"model": settings.llm_model, "ok": True},
            "whisper": {"model": settings.whisper_model, "loaded": None},
            "device": settings.device,
            "backend": settings.backend,
            "problems": [],
        }

    monkeypatch.setattr(app_module.pipeline, "health_snapshot", snapshot)
    app_module._health_cache = None

    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ffmpeg"]["ok"] is True
    assert body["llm"]["model"] == settings.llm_model
    assert body["auth_required"] is False
    assert set(body["paths"]) == {"uploads", "work", "output", "database"}
    assert body["problems"] == []

    # A second call inside the 5 s window does not hit Ollama again.
    assert client.get("/health").status_code == 200
    assert calls["n"] == 1

    app_module._health_cache = None
    settings.auth_token = "secret-token"
    try:
        assert client.get("/health").status_code == 401
        assert client.get("/health", headers={
            "Authorization": "Bearer secret-token"}).status_code == 200
    finally:
        settings.auth_token = ""
        app_module._health_cache = None


def test_transcript_endpoint_returns_both_texts_and_artifacts(
        client, monkeypatch):
    def fake_run(job, video, workdir, results_dir):
        stem = f"demo-{job.job_id}"
        (results_dir / f"{stem}.md").write_text(
            "# Title\n\nSo, basically hello.\n", encoding="utf-8")
        (results_dir / f"{stem}.verbatim.md").write_text(
            "# Title (verbatim)\n\n**[00:00]** hello\n", encoding="utf-8")
        (results_dir / f"{stem}.segments.json").write_text("[]", encoding="utf-8")
        job.set_result({
            "title": "Title",
            "markdown": f"/output/{stem}.md",
            "verbatim": f"/output/{stem}.verbatim.md",
            "segments_json": f"/output/{stem}.segments.json",
            "duration_seconds": 12.5,
            "language": "en",
        })
        job.set("done", 1.0, "Finished")

    monkeypatch.setattr(app_module.pipeline, "run_job", fake_run)
    response = client.post("/upload?name=demo.mp4", content=b"bytes")
    job_id = response.json()["job_id"]
    assert wait_for_stage(client, job_id)["stage"] == "done"

    detail = client.get(f"/jobs/{job_id}/transcript")
    assert detail.status_code == 200
    body = detail.json()
    assert body["job_id"] == job_id
    assert body["title"] == "Title"
    assert "basically hello" in body["polished"]
    assert "**[00:00]** hello" in body["verbatim"]
    assert body["duration_seconds"] == 12.5
    assert body["language"] == "en"
    assert body["artifacts"]["markdown"].endswith(".md")
    assert "summary" not in body["artifacts"]


def test_transcript_endpoint_404_when_artifacts_are_missing(
        client, monkeypatch):
    def fake_run(job, video, workdir, results_dir):
        job.set_result({"title": "No files"})
        job.set("done", 1.0, "Finished")

    monkeypatch.setattr(app_module.pipeline, "run_job", fake_run)
    response = client.post("/upload?name=demo.mp4", content=b"bytes")
    job_id = response.json()["job_id"]
    assert wait_for_stage(client, job_id)["stage"] == "done"

    assert client.get(f"/jobs/{job_id}/transcript").status_code == 404
    assert client.get("/jobs/missing/transcript").status_code == 404


@pytest.mark.parametrize("cancel_after", [
    "extract", "transcribe", "polish", "structure", "summary",
])
def test_pipeline_cancels_between_stages(tmp_path, monkeypatch, cancel_after):
    calls: list[str] = []
    segments = [pipeline.TranscriptSegment(0.0, 1.0, "hi")]
    blocks = [{"text": "hi", "start": 0.0}]

    def mark(stage):
        calls.append(stage)
        if stage == cancel_after:
            job.cancel_requested = True

    def fake_extract(video, workdir, job):
        mark("extract")
        return tmp_path / "audio.wav"

    def fake_transcribe(audio, job):
        mark("transcribe")
        return segments

    def fake_polish(segs, job):
        mark("polish")
        return "hi", blocks

    def fake_structure(blocks, job, fallback_title):
        mark("structure")
        return "Title", "# Title\n"

    def fake_derived(blocks, job):
        mark("summary")
        return None

    def fake_export(results_dir, stem, segments, title, doc, job, derived=None):
        calls.append("export")
        return {"title": title, "markdown": f"/output/{stem}.md"}

    monkeypatch.setattr(pipeline, "extract_audio", fake_extract)
    monkeypatch.setattr(pipeline, "transcribe", fake_transcribe)
    monkeypatch.setattr(pipeline, "polish_segments", fake_polish)
    monkeypatch.setattr(pipeline, "add_structure", fake_structure)
    monkeypatch.setattr(pipeline, "generate_derived", fake_derived)
    monkeypatch.setattr(pipeline, "export", fake_export)

    job = pipeline.JobState(filename="demo.mp4", job_id="abcd1234")
    with pytest.raises(pipeline.JobCancelled):
        pipeline.run_job(job, tmp_path / "v.mp4", tmp_path / "work", tmp_path)

    assert job.stage == "cancelled"
    assert cancel_after in job.detail
    assert "export" not in calls
    expected_next = {
        "extract": "transcribe",
        "transcribe": "polish",
        "polish": "structure",
        "structure": "summary",
    }.get(cancel_after)
    if expected_next:
        assert expected_next not in calls
