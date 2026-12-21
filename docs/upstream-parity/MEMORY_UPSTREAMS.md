# Memory Upstream Notes

Hahobot tracks [`thedotmack/claude-mem`](https://github.com/thedotmack/claude-mem) and
[`Dataojitori/nocturne_memory`](https://github.com/Dataojitori/nocturne_memory) as
memory-architecture inspirations. Neither is a storage-layout parity target.

## Current Boundaries

| Upstream | Audited ref | Previous boundary | Audit result |
| --- | --- | --- | --- |
| `claude-mem` | `main@72eed313d` | `d29bfbbad` | 439 commits, 416 first-parent, audited 2026-12-21. |
| `nocturne_memory` | `main@6a1f11c88` | `f55f10d57` | One commit, also first-parent, audited 2026-12-21. README language/layout only. |

`claude-mem`'s public repository has been Apache-2.0 since v13.0.0 (`36b0929fa`); its hosted service
is a separate reserved surface. `nocturne_memory` is MIT-licensed.

`history_search` adapts `3d178e8`, `e12a018` and `5f98070` to the local JSONL sidecar
and its derived SQLite archive index. Search compares UTC instants even without date bounds,
requires a content match before applying session preference to non-empty queries, and
matches paths literally after normalizing slashes. Chinese substring recall shares a lexical
scorer across both backends. Ordinary tokenized SQLite searches retain FTS5/BM25. The
[paired regression](../../tests/agent/test_history_archive.py) reads the same sidecars through
both backends. Embeddings and Git branch scoping remain on the watchlist.

The `d9d4f38` BOM fix maps to the start of session, history and archive-index JSONL files.
`c91550e` informed the four-thread local memory I/O pool. The SQLite backend and Markdown
fallback share admission in each event loop and keep same-persona reads serialized through
cancellation. Lock-contention and cancellation tests live in `tests/agent/test_sqlite_backend.py`.
The upstream Chroma ranking, hosted services and PostgreSQL search changes do not require a
local storage migration.

## Adopted Ideas

| Idea | Hahobot adaptation |
| --- | --- |
| Structured observations | Session/archive JSON sidecars store searchable observations alongside human-readable Markdown. |
| Progressive disclosure | History search returns compact matches; history expansion loads the selected chunk when needed. |
| File timelines | Archive metadata and optional SQLite FTS support session/file/time filtering. |
| Private model-only context | Existing private tags are stripped from user-visible delivery while remaining available to runtime memory logic. |
| Patch/append-oriented writes | Consolidation appends new facts instead of asking a model to rewrite the complete memory file. |
| Concurrent derived indexes | Rebuildable SQLite caches use WAL, busy timeout, and normal synchronous mode. |
| Layered memory maintenance | Dream maintains `PROFILE.md` and `INSIGHTS.md` with confidence/verification metadata. |
| Bounded startup recall | Ranked archive/Memorix context already has top-k and character limits, covering the portable intent of claude-mem's bounded injection. |
| Unsegmented-script recall (`bfe469449`, `057de1b9b`, `f4a7efc55`, `2ef944433`) | Persona SQLite facts search matches all query terms within one fragment, in any order, when it detects Han (including supplementary planes), kana (including extended and halfwidth), Bopomofo, Hangul, Thai, Lao, Myanmar or Khmer. Alphanumeric script boundaries split joined terms such as `SQLite队列`. A token containing punctuation stays literal, including `%`, `_` and backslashes. Above 500 distinct terms, the complete input becomes a single literal substring. Existing tag, recency and result limits apply. See `hahobot/agent/memory_facts_sqlite.py` and `tests/agent/test_memory_facts_sqlite.py`. |
| Archive search dates (`66ef0f3e5`, `bee31efac`) | `history_search` rejects invalid or reversed bounds before archive lookup. JSONL and SQLite compare UTC instants with inclusive microsecond bounds. A date-only upper bound includes the entire day. Existing SQLite timestamps are normalized during bounded reads. See `hahobot/agent/history_dates.py`, `hahobot/agent/history_archive.py`, `hahobot/agent/history_sqlite.py` and `tests/agent/test_history_archive.py`. |

## Intentional Divergences

- claude-mem's Chroma/Postgres ranking and backfill, hosted team sync, work viewer, client-specific
  hook installers, import and telemetry target separate services. Its opt-in raw-tool evidence
  search (`622961f65`) remains a watchlist item pending a local capture, privacy and retention
  contract. Existing Hahobot archive capture already removes private content before indexing.
- Nocturne's graph audit guidance (`1858957bf`) distinguishes observations from inferences. The
  Dream prompts already distinguish directly stated facts and tentative claims using confidence and
  re-verification metadata. Nocturne's Horon migration and cloud successor announcement
  (`f53c789a5`, `b503939f6`) apply to its own graph store. Its SQLAlchemy asyncio dependency change
  (`f55f10d57`) targets an engine Hahobot's local SQLite indexes do not use.
- Markdown files remain the source of truth: readable, editable, and Git-diffable.
- Chroma, graph databases, embeddings, and SQLite may serve only as replaceable derived indexes.
- Hahobot does not require a hosted sync service, Claude Code hook pipeline, or standalone memory MCP
  service for core recall.
- Core persona memory loads through the local runtime rather than a model-invoked boot/recall
  protocol.
- `PROFILE.md` and `INSIGHTS.md` stay separate so stable user facts and collaboration patterns can
  evolve under different verification rules.

## Active Watchlist

- `claude-mem` `filesRead` / `filesModified` evidence is useful, but adoption requires a versioned
  sidecar migration, write path, and query contract.
- Stable addressable memory-entry IDs from graph-oriented systems may help ranked recall, but must
  not replace Markdown bullets as the canonical representation.
- Nocturne's bloat report is a candidate for local doctor/admin diagnostics; its byte threshold and
  graph maintenance UI are not copied directly.
- Add observation/recall performance counters only when they can be exposed through the existing
  local doctor/admin surfaces without introducing a second frontend or telemetry channel.
- Block-matched patching may inform future Dream edit hygiene, but Hahobot keeps explicit file edits
  and Markdown review rather than adopting graph-node mutation semantics.
- New workflow skills from memory upstreams are demand-driven; they are not automatically bundled.
- Revisit either source when it changes memory semantics, not for hosted UI, telemetry, or release
  churn alone.

See the [current root ledger](../../UPSTREAM_PARITY.md) and the
[complete 2026 audit log](AUDIT_LOG_2026.md) for historical evaluations.
