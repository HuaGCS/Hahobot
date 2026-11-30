---
name: memory
description: Two-layer memory system with structured archive recall and grep fallback.
always: true
---

# Memory

## Structure

- `memory/MEMORY.md` — Long-term facts (preferences, project context, relationships). Always loaded into your context.
- `memory/HISTORY.md` — Append-only event log. NOT loaded into context. Search it with grep-style tools or in-memory filters. Each entry starts with [YYYY-MM-DD HH:MM].
- `memory/archive/index.jsonl` + `memory/archive/chunks/*.json` — Structured archived conversation observations for `history_search` / `history_timeline` / `history_expand`. Optional `memory/archive/index.sqlite` is a rebuildable derived FTS cache when `memory.archive.indexBackend` is `sqlite`.

## Search Past Events

`memory/history.jsonl` is JSONL format — each line is a JSON object with `cursor`, `timestamp`, `content`.

- Preferred: use `history_search` first, `history_timeline` for chronological/file context, then `history_expand` on a promising archive id
- Small `memory/HISTORY.md`: use `read_file`, then search in-memory
- Large or long-lived `memory/HISTORY.md`: use the `exec` tool for targeted search

Examples:
- `history_search(query="providerPool admin", limit=5)`
- `history_timeline(file="hahobot/agent/loop.py", limit=8)`
- `history_expand(id="20260330T120501_cli_direct_a1b2c3", maxMessages=20)`
- **Linux/macOS:** `grep -i "keyword" memory/HISTORY.md`
- **Windows:** `findstr /i "keyword" memory\HISTORY.md`
- **Cross-platform Python:** `python -c "from pathlib import Path; text = Path('memory/HISTORY.md').read_text(encoding='utf-8'); print('\n'.join([l for l in text.splitlines() if 'keyword' in l.lower()][-20:]))"`

Prefer structured archive tools first. Fall back to targeted command-line search when the answer is likely only in `HISTORY.md` or you need raw grep behavior.

## Private Memory Tags

Content inside `<private>...</private>` is stripped before session, archive, and long-term memory persistence. Use it for secrets, one-off credentials, or details that should not become long-term memory.

Content inside `<persona-private>...</persona-private>` remains in the current persona's local memory and, when layered Mem0 is enabled, syncs through only that persona's private Mem0 namespace. The wrapper is removed before persistence. Use it for cross-device memories that must not enter the public Hermes-visible namespace.

## When to Update MEMORY.md

Honor explicit requests to remember information, using the privacy rules above.
When choosing what to retain yourself, ask which future task will need the fact.
Record durable preferences, project decisions, and relationships that will help with that task.
Update the existing entry when a fact changes. For a value that changes often, keep the
source location if it will help you check the current value later. One-off results belong in history.

## Auto-consolidation

Old conversations are automatically summarized into `HISTORY.md`, extracted into `MEMORY.md`, and written to structured archive chunks under `memory/archive/`. You usually do not need to manage this manually.
