# Modern SaaS UI, honest pipeline states, and cooperative cancellation

The UI was rebuilt from the **Queue Sheet** identity (paper surface, record-red
accent, IBM Plex Mono everywhere, queue drawer) into a light SaaS workspace:
fixed sidebar, top bar with readiness, Inter for interface text, IBM Plex Mono
kept for transcripts and timestamps, and four product states — Home,
Processing, Results, History — plus read-only Settings. The backend contract
was extended additively (`GET /health`, `GET /jobs/{id}/transcript`, richer
result metadata, cooperative cancel); the FIFO queue, single worker, atomic
export, and local-only promise are unchanged. The visual change supersedes
`README.md`'s old UI-design section and the styling in
`docs/plans/ui-ux-improvements.md`; behaviour from that plan survives.

**Read-only previews.** The design showed an editable transcript with
"your changes will be included in the export". We removed that claim. The
transcript is the record (ADR 0002), and edit-and-re-export would need a new
write endpoint, conflict rules, and a PDF re-render. Results therefore states
`Read-only preview · download to edit`; exports are the editing surface.

**Six stages, one progress bar.** The comp illustrated four stages at 63 %.
The backend really has six stages plus queued/done, and only one overall
`progress` value. We render all six with honest pills (`Complete`,
`In progress`, `Waiting`, `Skipped`) and put a single overall bar on the active
stage; per-stage percentages are never invented. `summary` is marked
`Skipped` when derived extras are unavailable instead of turning a successful
transcript into a failure.

**Cooperative cancellation.** The design promised a safely cancellable job,
but a Whisper pass is CPU-bound and cannot be interrupted mid-segment. Rather
than disabling the button, `DELETE /jobs/{id}` sets `cancel_requested`; the
worker checks it between extract/transcribe/polish/structure/summary, raises
`JobCancelled`, and records the terminal `cancelled` stage. The UI copy is
exactly **"Cancels after the current step"**. Queued Jobs are still removed
immediately and their source/history deleted; cancelled historical Jobs keep
their source and can be retried. `cancelled` is terminal for DB recovery, so a
restart never revives it.

**Queue drawer retired.** The new Home queue card plus the top-bar `Queue N`
counter carries the same information without a modal, scrim, focus trap, or
duplicate row language. History is the durable list; the queue card is the
live one.

**Typography and assets.** Inter is vendored as latin woff2 at weights
400/500/600/700 (SIL OFL) so the app still works fully offline and makes no
CDN request. IBM Plex Mono remains for transcript text, timestamps, and
`segments.json` values. Brand mark, avatar, tiles, and the upload glyph are CSS
shapes plus one inline SVG; no exported art is required.

**Settings is real.** The sidebar item would otherwise be dead, so Settings
is a read-only diagnostics page fed by `/health` and `config.settings`: models,
device, backend, ffmpeg/Ollama status, resolved storage paths, and whether a
token is required. It never renders the token and has no mutation controls in
this version.

**Considered options**: keep the paper identity and only add views, rejected
because the design's information architecture (sidebar, readiness, stage list,
comparison, table) does not fit the sheet metaphor; collapse the six stages to
four, rejected as dishonest about the pipeline; disable cancellation while
running, rejected because the design copy and user expectation both assume
cancel is available; fake per-stage progress, rejected because it would invent
data; vendor a webfont from a CDN, rejected because the product must run
offline; implement transcript editing, rejected as a separate product decision
with its own ADR.
