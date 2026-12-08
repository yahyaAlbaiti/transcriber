# Transcriber

A local, single-user tool that turns an uploaded video into a readable text document without letting any model change what was said.

## Language

**Verbatim transcript**:
The speech-recognition output exactly as produced, before any editing; kept as the audit baseline for a **Polished transcript**.
_Avoid_: raw transcript, dirty transcript, cleaned text

**Polished transcript**:
The document produced from a **Verbatim transcript** by **Polish** and the **Structure pass**; what the user reads and downloads.
_Avoid_: cleaned transcript, final text, summary

**Segment**:
One timestamped utterance emitted by speech recognition, with a start, an end, and its text. Not the same as a **Block**.
_Avoid_: line, utterance, subtitle

**Block**:
A contiguous run of **Polished transcript** text carrying the start time of its first **Segment**; may hold one or more paragraphs. The unit a **Section** begins before.
_Avoid_: paragraph (when meaning the numbered unit), chunk

**Polish**:
The fidelity-preserving edit that fixes grammar, punctuation and mis-transcriptions and removes fillers and stutters without changing content.
_Avoid_: clean, improve, fix up, edit, rewrite

**Structure pass**:
The stage that chooses a title and where **Sections** start; it never writes body text.
_Avoid_: outline, formatting, segmentation

**Section**:
A titled span of a **Polished transcript**, marked where a topic begins.
_Avoid_: chapter, part, heading

**Heading**:
The markdown rendering of a **Section**, showing its title and start time.
_Avoid_: header

**Derived extras**:
Chapters and a summary generated from a **Polished transcript** as a separate, prominently labelled artifact; never part of the transcript and never used as evidence.
_Avoid_: summary transcript, alternate transcript

**Queue position**:
The number of **Jobs** ahead of a queued Job; zero means it is next.
_Avoid_: rank, slot

**Interrupted**:
The terminal state of a **Job** that was queued or running when the server restarted; it is not resumed.
_Avoid_: failed, cancelled

**Cancelled**:
The terminal state of a **Job** stopped by user request. A queued Job is removed immediately and its **Source video** and history row are deleted; a running Job stops after its current stage (cancellation is cooperative), keeps its row and **Source video**, and can be retried. Distinct from **Interrupted** (a server restart) and **error** (a run that failed).
_Avoid_: interrupted, failed, deleted history

**Processing view**:
The screen that shows one active **Job**: its file, the six pipeline stages, overall progress, a stage log, and the cancel action. Becomes **Results view** on the same route when the Job finishes.
_Avoid_: job page, queue seat

**Results view**:
The screen for a finished **Job**: recording metadata, a read-only verbatim/cleaned comparison, and the export downloads. Also renders the error, interrupted, and cancelled variants.
_Avoid_: preview page, output page

**Settings view**:
The read-only diagnostics screen for models, runtime, storage paths, and access posture. It never renders the auth token.
_Avoid_: preferences, config editor

**Source video**:
The uploaded video a **Job** turns into a **Verbatim transcript**; retained after the Job ends.
_Avoid_: input file, upload

**Job**:
One **Source video** processed into one artifact set, identified by its job id.
_Avoid_: task, run, request

**Slug**:
The filesystem-safe, human-readable name derived from the uploaded filename, used for display and file names but not as identity.
_Avoid_: id, key
