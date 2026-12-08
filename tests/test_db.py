from __future__ import annotations

import pipeline
import db


def test_job_round_trip_and_result_json(tmp_path):
    db.init(tmp_path / "jobs.db")
    job = pipeline.JobState(filename="demo.mp4", job_id="abcd1234",
                            on_change=db.save_job)
    job.set("extract", 0.1, "Extracting")
    job.set_position(3)
    job.set_result({"title": "Done", "markdown": "/output/x.md"})
    job.set("done", 1.0, "Finished")

    row = db.get_job("abcd1234")
    assert row is not None
    assert row["filename"] == "demo.mp4"
    assert row["stage"] == "done"
    assert row["position"] == 3
    assert row["result"]["title"] == "Done"


def test_recover_marks_only_active_jobs_interrupted(tmp_path):
    db.init(tmp_path / "jobs.db")
    done = pipeline.JobState(filename="done.mp4", job_id="donejob",
                             on_change=db.save_job)
    done.set("done", 1.0, "Finished")

    queued = pipeline.JobState(filename="queued.mp4", job_id="queuedjob",
                               on_change=db.save_job)
    queued.set("queued", 0.0, "Queued")

    running = pipeline.JobState(filename="running.mp4", job_id="runjob",
                                on_change=db.save_job)
    running.set("polish", 0.5, "Polishing")

    assert db.recover_interrupted() == 2
    assert db.get_job("donejob")["stage"] == "done"
    assert db.get_job("queuedjob")["stage"] == "interrupted"
    assert db.get_job("runjob")["stage"] == "interrupted"
    assert "restarted" in db.get_job("runjob")["detail"]


def test_list_jobs_is_newest_first_and_limited(tmp_path):
    db.init(tmp_path / "jobs.db")
    for i in range(3):
        job = pipeline.JobState(filename=f"{i}.mp4", job_id=f"job{i}",
                                on_change=db.save_job)
        job.set("done", 1.0, "Finished")

    rows = db.list_jobs(limit=2)
    assert len(rows) == 2
    assert rows[0]["id"] == "job2"
    assert db.get_job("missing") is None
