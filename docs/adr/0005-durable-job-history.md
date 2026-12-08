# Durable Job history, non-resumable execution

Job metadata and final status are mirrored into a local SQLite database, so history and completed artifact links survive a server restart. The live execution state is still an in-memory `JobState` owned by the single worker; the database is a write-through mirror, not a scheduler. On boot, any Job left in `queued` or a running stage is marked `interrupted` with a descriptive message instead of being resumed. Restarting cannot recreate the Whisper/Ollama work in progress, and silently re-running would surprise the user and could duplicate artifacts.

The schema is versioned. `JobState` receives an optional `on_change` callback from `app.py`, so `pipeline.py` stays free of database imports and the write path is one place. The outputs in `output/` remain the durable record of content; the database is the durable record of *what happened* and enables `GET /jobs` / `GET /jobs/{id}`.

**Considered Options**: ephemeral in-memory state only (the previous decision), rejected because the UI lost all context on restart and completed Jobs became invisible; full SQLite-backed resumable execution, rejected as disproportionate for a single-user tool because it requires stage checkpointing and idempotent re-entry; a status file per Job, rejected because it duplicates the schema without giving queries or recovery.
