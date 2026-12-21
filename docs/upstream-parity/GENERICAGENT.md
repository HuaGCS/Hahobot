# GenericAgent Adoption Notes

[`lsdefine/GenericAgent`](https://github.com/lsdefine/GenericAgent) is an architecture and workflow
ideas upstream, not a behavior-parity target. Hahobot borrows concepts through existing skills,
memory, hooks, subagents, Dream, heartbeat, and admin surfaces.

## Current Boundary

- Audited ref: `main@6fcbae29a` (audited 2026-12-21)
- Previous boundary: `e7352b344`, verified as an ancestor
- Range: 42 commits, 41 on the first-parent path
- Remote rule: keep `remote.genericagent-upstream.tagOpt = --no-tags`

`302f7a5` maps to the raw Responses SSE parser. A valid JSON scalar or array between response events
is ignored, so later text and terminal frames still take effect. See the [wire-stream regression](../../tests/providers/test_openai_responses.py).
The existing exec tool already waits for process exit as well as output EOF (`247d036`). Desktop
Hub and realtime media remain out of scope. Raster upload budgets (`f8a2bb1`, `45173fb`) need
local quality/size measurements before changing supported inputs.

The OpenAI-compatible stream parser adapts `c7defafb18`: it distinguishes different call
IDs in the same index and attaches later fragments to the corresponding call. Anonymous
continuations use the active call at that index. The parser retains per-call provider metadata.
See `tests/providers/test_litellm_kwargs.py`. The Hub pairing, desktop and conductor changes
remain outside the Hahobot runtime. The local memory skill already covers future-use criteria.

## Current Mapping

| GenericAgent idea | Hahobot owner | Status |
| --- | --- | --- |
| Planning and verification SOPs | Bundled `workflow-core`, `plan`, and `verify` skills plus `spawn(mode=verify)` | `synced` |
| Skill accumulation | `/skill derive`, lifecycle metadata, supersede/lint, and operator review | `local_extension` |
| Layered user/context memory | `USER.md`, `PROFILE.md`, `INSIGHTS.md`, archive sidecars, and Dream | `synced` |
| Memory maintenance | Dream phase 1/2, idle compact, history archive, metadata hygiene | `local_extension` |
| Hookable execution | `AgentHook`, composite hooks, and the external hook bridge | `synced` |
| Background workflows | Explicit cron, heartbeat, Dream, runtime status, and Star-Office push | `local_extension` |
| Provider retry-delay safety | Shared `LLMProvider._run_with_retry` finite/persistent policy | `synced` |
| Minimal autonomous loop | Richer Hahobot runtime surfaces remain first-class | `intentional_divergence` |

The bundled `memory` skill adapts the admission guidance from `84bd38964` and `847981df8`.
Explicit requests to remember information retain precedence. For discretionary writes, keep facts
with a concrete future use, update an existing entry when it changes, and keep a source pointer for
a volatile value when useful. One-off outcomes remain in history. Hahobot retains its existing
archive and Dream retention policies.

Gemini tool-call thought signatures (`509f518ad`) already round-trip through Hahobot's provider
metadata and agent history. See `tests/agent/test_gemini_thought_signature.py`.
GenericAgent's text-tail retry (`5d17ade1b`) belongs to its text tool protocol. Hahobot consumes
structured tool-call fields and accepts a normal text reply that happens to end in an XML tag.
Desktop/Harness packaging, multi-hub P2P routing, OCR and Conductor pagination remain outside the
local gateway. Hahobot's per-connection WebUI queues isolate slow clients, so the upstream
Streamlit unbounded-queue change (`a275570fc`) is an intentional divergence.

## Intentional Divergences

- Hahobot does not copy GenericAgent's file layout, minimal-tool philosophy, conductor runtime, or
  desktop/Tauri applications.
- Multi-channel delivery, gateway/admin/status pages, review/doctor commands, MCP, and hot reload are
  deliberate product surfaces rather than complexity to remove for parity.
- Plans and derived skills remain drafts until independently reviewed; unattended self-improvement
  is not enabled merely because an upstream workflow can generate it.
- Hahobot splits background behavior across explicit services instead of introducing a second
  autonomous scheduler abstraction.

## Active Watchlist

- Adopt workflow or memory SOP improvements only when they map cleanly to current Hahobot skills and
  preserve operator review.
- Revisit richer skill promotion/packaging only after `/skill derive` has concrete usage pressure.
- Re-evaluate autonomous background behavior only with explicit authority, visibility, and failure
  boundaries.
- Treat future force-pushes as new audit lineages and record the comparison method in the root ledger.

See the [current root ledger](../../UPSTREAM_PARITY.md) and the
[complete 2026 audit log](AUDIT_LOG_2026.md) for the older detailed matrix and dated decisions.
