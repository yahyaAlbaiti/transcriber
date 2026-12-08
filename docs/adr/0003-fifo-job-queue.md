# FIFO Job queue, one worker

Uploads are accepted immediately and placed on a FIFO queue drained by a single background worker. `POST /upload` returns **202** with a `job_id` and queue `position`; it no longer returns **409** when work is already running. This trades the old "one active Job, no queue" rejection for forgiving intake while keeping the CPU-bound guarantee: exactly one Job transcribes at a time, so Jobs do not compete for the same cores or double peak memory. A failed Job is isolated — the worker records its error and moves to the next item.

Only a bounded set of finished Jobs is kept in memory (the last 20); queued and running Jobs are never pruned. Durable history lives in SQLite (ADR 0005). Queue state itself is not durable: after a restart, Jobs that were queued or running are marked `interrupted` rather than resumed, because a dead worker thread cannot be revived and a partially processed video would need a full re-run anyway.

**Considered Options**: keeping the single-job **409** guard, rejected because it makes the user wait and retry by hand for no resource benefit; running Jobs concurrently, rejected because each would slow the others and multiply memory use; a persistent queue with resumable Jobs, rejected for now because it requires checkpointing every pipeline stage — the source video and artifacts on disk already let the user re-upload.
