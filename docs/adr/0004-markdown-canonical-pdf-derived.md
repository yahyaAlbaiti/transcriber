# Markdown is canonical, PDF is derived

Every **Job** publishes one artifact set: the Polished transcript as markdown and as a PDF rendered from it, plus the Verbatim transcript and the raw segments JSON for auditing. Markdown is the source of truth; the PDF is a rendering and is never edited by hand. Artifacts are named `<slug>-<job_id>` so a Job is the identity and the same filename uploaded twice cannot overwrite an earlier result.

**Considered Options**: PDF as the primary deliverable, rejected because it is opaque and not diffable; storing artifacts under `output/<job_id>/`, rejected because the flat download route stays simpler. Artifact publishing is all-or-nothing so a downloaded file always implies a complete run.
