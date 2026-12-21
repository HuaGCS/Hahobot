# Upstream Parity Audit Log — 2026

> Historical archive. For the current audit boundary and actionable parity state, start with
> [`UPSTREAM_PARITY.md`](../../UPSTREAM_PARITY.md). This file preserves the detailed 2026 audit
> record so rationale does not live only in Git history.

This archive is intentionally append-oriented. Older entries describe the state at the date shown;
when a later audit supersedes an earlier conclusion, the current root ledger is authoritative.
In particular, older statements about Hahobot having no WebUI, AtomGit being web-fetch-only, or a
future source needing re-fetch may have been superseded by later implementation and clone-based
audits. They remain here as dated evidence, not current requirements.

## Scope

Primary upstreams tracked here:

- `HKUDS/nanobot`
- `lsdefine/GenericAgent`
- `thedotmack/claude-mem`
- `Dataojitori/nocturne_memory`
- `openJiuwen/jiuwenswarm` (https://atomgit.com/openJiuwen/jiuwenswarm)

Related inspiration that is intentionally **not** treated as a parity target:

- `shenmintao/NanoMate`
- Hermes Agent docs
- `soongenwong/claudecode`

These upstreams are not tracked in the same way:

- `nanobot` remains the main behavior-parity target for runtime, channel, provider, and config
  sync decisions.
- `GenericAgent` is tracked as an architectural/workflow upstream: planning SOPs, layered memory
  semantics, skill accumulation, and lightweight autonomous loops are worth auditing, but local
  implementation is not expected to mirror file layout or minimal-tool philosophy one-to-one.
- `claude-mem` is tracked as a memory-architecture inspiration source. Hahobot adopts compatible
  ideas such as structured observations, progressive-disclosure recall, file timelines, and private
  tags through its existing archive/Dream/admin surfaces rather than mirroring its Claude Code hook
  and hosted-service layout. The public repository has been Apache-2.0 since v13.0.0
  (`36b0929fa`); the hosted cloud service remains a separate reserved surface.
- `nocturne_memory` is tracked as a memory-architecture inspiration source (MIT-licensed). It is a
  graph-backed long-term memory MCP server (Node→Memory→Edge→Path, URI addressing, per-entry
  disclosure triggers, patch-only updates). Hahobot evaluates its ideas against the local
  file-first memory model: the graph/DB backend and separate service are intentional divergences,
  but individual write-safety/recall ideas such as patch-only memory writes are tracked for
  adoption through the existing Markdown/Dream/Consolidator surfaces.
- `jiuwenswarm` (Apache-2.0, openJiuwen/Huawei) is tracked as an architectural/ideas upstream,
  not a behavior-parity target. It is a multi-channel Python agent framework (Web, Feishu, Huawei
  Xiaoyi/小艺, Discord, WhatsApp; Huawei Cloud MaaS + other LLM providers) with PLAN/AGENT/CODE/TEAM
  operating modes, self-evolving skills, experience-based memory + context compression, a
  `jiuwenbox` sandbox execution environment, and multi-instance / distributed Team mode. Hahobot
  already ported its Huawei Xiaoyi A2A WebSocket channel (`channels.xiaoyi`); other ideas (mode
  switching, experience memory, sandboxed exec, Team mode) are evaluated against hahobot's existing
  skill/subagent/persona/exec surfaces rather than mirrored one-to-one. Because it is hosted on
  AtomGit (not GitHub), commit-level diffing uses a temporary isolated Git ref/clone rather than the
  GitHub API used for the other upstreams.

This file therefore records both:

- direct upstream parity work for `nanobot`
- explicit adoption / divergence decisions for `GenericAgent`, `claude-mem`, `nocturne_memory`,
  and `jiuwenswarm` where the ideas are relevant to hahobot's local runtime

## Status Legend

- `synced`: behavior already exists locally, possibly with extra local wiring or tests
- `local_extension`: local-only capability; upstream parity is not the main goal
- `intentional_divergence`: local behavior deliberately differs from upstream
- `watchlist`: area should be re-checked during the next upstream sync

## Dated Audit Log (Newest First)

### 2026-12-21

Compared the five branches against the December 11 ledger using isolated bare repositories
fetched with `--no-tags`. All five ancestry checks passed. No shallow cutoff intersects any
counted range. Counts reflect the audited branch tips, including merged commits.

| Upstream | Previous → audited | Commits | First-parent |
| --- | --- | ---: | ---: |
| nanobot main | `cd02b3dce..8360a44b7` | 247 | 247 |
| GenericAgent main | `e7352b344..6fcbae29a` | 42 | 41 |
| claude-mem main | `d29bfbbad..72eed313d` | 439 | 416 |
| nocturne_memory main | `f55f10d57..6a1f11c88` | 1 | 1 |
| jiuwenswarm develop | `3c0bb1113..164d0a83e` | 282 | 272 |
| **Total** | | **1,011** | **977** |

| Source and owner | Disposition | Local regression |
| --- | --- | --- |
| Email · nanobot `3c5482dca` | EmailChannel records inbound senders even when the subject is empty; explicit sends retain their existing override. | [test_subjectless_inbound_suppresses_automatic_but_allows_explicit_send](../../tests/channels/test_email_channel.py#L471) |
| Feishu · nanobot `2674567e9` | FeishuChannel surfaces upload failure to ChannelManager and retains acknowledged attachment and text/card positions for the same delivery. | [test_manager_retries_only_unacknowledged_feishu_parts](../../tests/channels/test_feishu_reply.py#L294) |
| Cron activation · jiuwenswarm `ec930c3`, `9d97c2c` | CronService verifies that an expression can produce a future occurrence before adding or enabling a job. Existing invalid schedules remain inspectable/repairable. | [test_new_or_enabled_cron_requires_reachable_occurrence](../../tests/cron/test_cron_service.py#L67) |
| Cron store · jiuwenswarm `ccd7af7` | Applied the config-normalization idea to CronJob and CronPayload flags. Admin and service read the same persisted booleans; an invalid flag prevents mutation of the original store. | [test_store_false_flags_do_not_run_deliver_or_delete](../../tests/cron/test_cron_service.py#L100) |
| MCP · nanobot `b8a5a5d99`, `19ef1f4ea` | MCPToolWrapper prefers content blocks, serializes structured-only results and keeps output failures outside reconnect replay. | [test_mcp_structured_output_fallback](../../tests/tools/test_mcp_tool.py#L304) |
| Raw SSE · GenericAgent `302f7a5` | The raw Responses event decoder admits JSON objects and continues after scalar and array frames. | [test_raw_sse_skips_non_object_frames_and_keeps_later_deltas](../../tests/providers/test_openai_responses.py#L475) |
| Archive search · claude-mem `3d178e8`, `e12a018`, `5f98070` | HistoryArchiveStore and its SQLite index sort recency by UTC instant and apply literal file filters. Unsegmented queries share a lexical scorer. Ordinary SQLite token searches retain BM25. | [test_history_search_backends_match_same_archive_sidecars](../../tests/agent/test_history_archive.py#L420) |
| Scheduled Dream · nanobot `61d0d3d50` | AgentLoop retains individual failure stages while running the other personas. The gateway propagates the summary to CronService’s existing error record. A no-work run succeeds. | [test_scheduled_dream_persists_partial_failure_then_retries_only_pending_persona](../../tests/test_persona_commands.py#L618) |
| Skill reads · jiuwenswarm `7791671` | ContextBuilder and SkillsLoader share skill metadata and active bodies within one prompt build; the next build sees edits. A temporary twenty-skill fixture reduced reads from eighty to twenty. | [test_system_prompt_reads_each_visible_skill_once_per_build](../../tests/agent/test_skills_loader.py#L366) |
| SVG · nanobot `5491f07ae`, `e2ad0bc1c` | Local SVG attachments become file references in chat and expose paginated text through read_file. Existing raster inputs remain supported. | [test_svg_attachment_remains_a_file_reference_alongside_raster](../../tests/agent/test_context_prompt_cache.py#L142) |
| Proxy routing · nanobot `a47ab1f71`, `1bd6cb208` | Environment proxy exemptions use the DNS-pinned base transport. Hahobot retains explicit tool proxy precedence. | [test_webfetch_env_exemptions_use_pinned_direct_transport](../../tests/security/test_security_network.py#L369) |
| Message normalization · nanobot `6bba05052` | LLMProvider inserts a blank line between non-empty adjacent text turns and preserves their original whitespace. | [test_preserves_indented_code_and_trailing_newlines_in_both_roles](../../tests/providers/test_enforce_role_alternation.py#L51) |

Already covered: corrupt cron stores reject mutations (`a6f0128`), colliding session filenames
verify stored ownership (`e9dbfb0`), exec waits for process exit after output EOF (`247d036`),
and session/history JSONL supports a leading BOM (`7adc463`). Nocturne changed only its README
language/layout. Revisit in-flight WebUI replay, local raster input budgets, optional embeddings
and branch scopes, and per-job cron timeouts when the corresponding runtime contracts are defined.

### 2026-12-11

Compared five branch heads in isolated Git repositories without importing tags. Git ancestry
checks passed for every range. Review grouped commits and paths by local owner and inspected
selected source changes. Counts include merged commits.

| Upstream | Previous → audited | Commits | First-parent |
| --- | --- | ---: | ---: |
| nanobot main | `7379c99f7..cd02b3dce` | 268 | 268 |
| GenericAgent main | `509f518ad..e7352b344` | 36 | 36 |
| claude-mem main | `a9db4e011..d29bfbbad` | 385 | 385 |
| nocturne_memory main | `f55f10d57..f55f10d57` | 0 | 0 |
| jiuwenswarm develop | `3f1bd45a4..3c0bb1113` | 432 | 412 |

- **Provider and runner.** GenericAgent `c7defafb18` and nanobot `e3bf0f6a3` map to
  `OpenAICompatProvider._parse_chunks` and `AgentRunner.run`. The tests in
  `tests/providers/test_litellm_kwargs.py` and `tests/agent/test_runner.py` cover colliding
  indexes, retained call identity, complete reissue and bounded recovery.
- **Session and archive.** claude-mem `d9d4f38` and jiuwenswarm `3d9f8904` map to
  `SessionManager`, `MemoryStore` and `HistoryArchiveStore`. Leading BOM and retry tests live
  in `tests/test_session_manager_persistence.py`, `tests/agent/test_history_tail_read.py`
  and `tests/agent/test_history_archive.py`.
- **Network.** Adapted the address-classification and proxy DNS portion of nanobot `502fdf49c`
  to `hahobot.security.network`. Resolver fixtures cover special ranges, mixed answers,
  explicit CIDRs and ambiguous names in `tests/security/test_security_network.py`.
- **WebUI.** nanobot `40daf1906` maps to the keydown handler in `gateway/webui/shell.html`.
  `test_webui_composer_ime_confirmation_preserves_draft` exercises composition events,
  WebKit’s key code, Shift+Enter and the subsequent send.
- **Retrieval.** claude-mem `c91550e` informed bounded off-loop reads in the local file and
  SQLite backends. `tests/agent/test_sqlite_backend.py` covers a real SQLite write lock,
  other-persona progress and cancellation before and after worker submission.

Desktop, hosted storage, portal and Team work retain their earlier dispositions. Candidate
follow-ups include archive-summary truncation (`34b9536a7`), long-message splitting
(`e7f5484da`) and explicit source-trust wording for foreground memory summaries (`ee3b5b2`).

### 2026-11-30

**Session compaction follow-up.** Adopted nanobot `2ad0da786` and `9650f4fd5` from the audited
`main@7379c99f7` range. `SessionManager` supplies the in-process turn lock for direct requests,
channels, manual compaction and `AutoCompact`. Idle archival rechecks expiry after locking and
checks for a conflicting write before truncating the live JSONL. Event-controlled regressions in
`tests/agent/test_auto_compact.py` cover a turn winning the lock, archival winning the lock,
opposite-target manual requests, and temporary sessions.

Fetched the five tracked branches without tags into isolated Git repositories and compared the
recorded September boundaries to the fetched objects. Every previous head is an ancestor.
Local Git comparisons use `nanobot-upstream/main`, `genericagent-upstream/main` and the existing
`upstream-scan` refs for the three other repositories. The April GenericAgent scan ref retains
its historical lineage.

| Upstream | Previous → audited | Commits | First-parent |
| --- | --- | ---: | ---: |
| nanobot | `6bf604d43..7379c99f7` (main) | 937 | 937 |
| GenericAgent | `9d1add778..509f518ad` (main) | 94 | 91 |
| claude-mem | `4520de9e0..a9db4e011` (main) | 2,406 | 2,168 |
| nocturne_memory | `ffb5c709b..f55f10d57` (main) | 7 | 7 |
| jiuwenswarm | `1b2221adf..3f1bd45a4` (develop) | 2,268 | 1,756 |

- **Provider and MCP.** Adapted nanobot `d9aa7cdda`, `5fd79c25f` and `932b06f0d` in the
  shared Responses parsers/converter and SDK callers. Raw SSE accepts an initial BOM, terminal
  events release the connection promptly, optional function fields stay optional and a content
  filter ends the agent turn without additional model calls or tool dispatch. Already-delivered text
  is retained, and an empty filtered segment receives a localized explanation. Adapted compound waits and explicit
  insufficient-credit errors (`084856506`, `663ba82f0`) in the retry owner. The MCP connection
  owner now completes paginated discovery before registration (`f62e0da9f`). Regressions are in
  `tests/providers/test_openai_responses.py`, `test_azure_openai_provider.py`,
  `test_provider_retry.py`, `tests/agent/test_runner.py` and `tests/tools/test_mcp_tool.py`.
- **File tools and email.** Adapted nanobot `f57eba2b0`, `cab3a360e`, `5a234e832`, `ae6801d3e`,
  `8052c3a46` in the filesystem/notebook tools. Page boundaries advance after an oversized first
  line. Writes preserve line endings, check existing file types, and recursive listings apply
  ignore names relative to the requested directory. Email skips MIME attachment subtrees for
  body extraction, handles unknown charsets and saves same-message filename collisions separately
  (`03b880f25`, `aef8127af`, `38c92558c`, `a389633b9`). See
  `tests/tools/test_filesystem_tools.py` and `tests/channels/test_email_channel.py`.
- **Scheduling and configuration.** Adapted nanobot `6dd3788e0` and `a3ead6158` onto the
  existing cross-process cron store. A restart keeps a valid interval deadline, including system
  jobs. A finishing callback reconciles its claim, deadline and schedule revision with edits before
  applying the next run or deleting a one-shot. Old job stores default the revision to zero. From jiuwenswarm, the cron tool rejects skipped/ambiguous local times
  (`e9bfbb7e6`, `a64caf423`), and `config set/unset` saves `skills.json` atomically,
  capping temporary and final POSIX permissions at 0600 (`80bae6b1b`, `b9a864237`).
  See `tests/cron/test_cron_service.py`, `tests/cron/test_cron_tool_list.py` and
  `tests/cli/test_config_commands.py`.
- **Memory.** Adapted claude-mem `057de1b9b`, `f4a7efc55`, `2ef944433` in
  `memory_facts_sqlite.py`. Mixed-script terms must occur in the same fragment. Archive search
  accepts inclusive UTC dates and rejects invalid bounds in JSONL and existing SQLite indexes
  (`66ef0f3e5`, `bee31efac`). See `tests/agent/test_memory_facts_sqlite.py` and
  `tests/agent/test_history_archive.py`. GenericAgent `84bd38964`, `847981df8` inform the
  bundled memory skill's guidance for reusable facts, corrections and volatile values.
  Nocturne's audit SOP (`1858957bf`) overlaps Dream's confidence metadata. Its Horon migration and
  maintenance announcement (`f53c789a5`, `b503939f6`) require no local data migration.
- **Deferred.** Session idle rechecks immediately before compaction, retaining partial streams
  across failures, Feishu attachment handling, and raw-tool evidence search have local owners to
  revisit. Provider presets, remote web/desktop stacks, hosted/team memory and jiuwenswarm's
  enterprise harness remain outside the corresponding Hahobot contracts. The source notes record
  the reasons, including the different transport used for Xiaoyi out-of-turn delivery.
- **Verification.** The final local Python suite (`.venv/bin/pytest -q -ra`) passed 2,625 tests.
  Four Discord/Matrix tests were skipped because their optional libraries were absent. Four
  dependency deprecation warnings were reported. Repository-wide Ruff and `git diff --check`
  passed. Provider and channel regressions used test transports and fixtures.

### Earlier audits

- `all tracked upstreams` (`2026-09-22`): fetched/audited without importing tags; every previous
  boundary remained an ancestor. Nanobot advanced 242 linear commits from `d81aa5a4a` to
  `main@6bf604d43`; GenericAgent advanced 9 linear commits from `71cf559fa` to
  `main@9d1add778`; claude-mem advanced 182 commits (164 first-parent) from `18b3dab76` to
  `main@4520de9e0`; nocturne_memory remained at `main@ffb5c709b`; jiuwenswarm advanced 454
  commits (346 first-parent) from `896664ce0` to `develop@1b2221adf`.
  - Adapted nanobot's generic splitting fixes (`01760b738`, `8509432dc`, `b04aeeac0`) in
    `hahobot/utils/helpers.py`: shared chunks preserve indentation and CRLF boundaries, never emit
    blank chunks, and always advance. Telegram retains its separate fence-aware owner. Adapted
    `eddfa0dd6` in `hahobot/utils/tool_hints.py` so plain registered values obey the configured
    hint cap. Regressions live in `tests/test_helpers.py` and `tests/agent/test_tool_hint.py`.
  - Adapted relative exec working-directory resolution (`7aaff4f66`) and globstar segment semantics
    (`104917aae`) in `hahobot/agent/tools/shell.py` and `search.py`. Relative directories now anchor
    at the configured workspace before the existing escape guard; `**` matches zero or more full
    path segments across both glob and grep filters. Focused coverage is in
    `tests/tools/test_exec_confirmation.py` and `tests/tools/test_search_tools.py`.
  - Adapted schedule validation (`835cac0ae`, `b1d54b2ca`) in the cron tool: add requires exactly
    one schedule form, positive intervals/nonblank expressions, and a future one-time instant.
    Jiuwenswarm `63b796bbe` independently reinforces the past-time boundary. Adapted nanobot's
    JSON `stream` type checks (`12c2c95cb`, `b6b7caafd`) without changing Hahobot's intentional
    non-streaming API: boolean false/null proceeds, true remains unsupported, and other JSON types
    fail before agent dispatch. Regressions live in `tests/cron/test_cron_tool_list.py` and
    `tests/test_openai_api.py`.
  - Adapted QQ inbound attachment hardening (`9b50a0227`, `0afebd474`) in
    `hahobot/channels/qq.py`: the initial URL is asynchronously SSRF-validated before creating a
    client session and redirects are refused. Adapted the email sender-form cluster (`47f77bdbc`)
    in `hahobot/channels/email.py`: valid international display-name defects remain acceptable,
    quoted `smtp.mailfrom` / `header.i` mailboxes are parsed, DKIM AUID is a fallback only when
    `header.d` is absent, and lossy IDNA 2003 mappings fail closed. Channel regressions cover the
    rejection and compatibility paths.
  - Adapted claude-mem's CJK retrieval fallback (`bfe469449`) onto the derived persona SQLite facts
    index. Queries containing Han, Japanese, Hangul, or Bopomofo bypass `unicode61` token matching
    for escaped literal `LIKE` matching while preserving tag, limit, and recency bounds. Markdown
    remains the source of truth; tests cover all four script families plus literal `%` / `_`.
  - Slow-client WebUI queue isolation, Matrix retained stream buffers, provider assistant content
    during tool calls, incremental UTF-8 exec decoding, provider-pool raised exceptions, Discord
    reply routing, and cron transaction/claim ownership were checked and are already covered
    locally. Nanobot's temporary/private diagnostic redaction (`264025107`, `d37d7c07c`) remains a
    watchlist item until one task-local policy can span runner, MCP, hooks, and every log sink.
  - GenericAgent's desktop/P2P and urllib3 cancellation changes have no equivalent local owner.
    Nocturne had no delta. Claude-mem's `filesRead` / `filesModified` evidence still requires a
    versioned sidecar migration/query contract. Jiuwenswarm's bulk Team/marketplace/UI work remains
    ideas-only; cross-process config transactions/secret redaction and single-gateway workspace
    ownership remain watchlist items.
  - Verification: 311 focused helper/tool/API/channel/memory regressions passed; the complete suite
    passed with `2549 passed, 4 skipped`, `.venv/bin/ruff check .` passed, and `git diff --check`
    passed. The four warnings are dependency deprecations from Lark/websockets rather than changed
    Hahobot paths.
- `all tracked upstreams` (`2026-09-03`): fetched/audited without importing tags; every previous
  boundary remained an ancestor, so no force-rewrite reconciliation was required. Nanobot advanced
  362 commits from `abfcdd481` to `main@d81aa5a4a`; GenericAgent advanced 31 commits (22
  first-parent) from `63f9db74e` to `main@71cf559fa`; claude-mem advanced 142 commits from
  `4702c337` to `main@18b3dab76`; nocturne_memory advanced 7 commits from `54c48eea` to
  `main@ffb5c709b`; jiuwenswarm advanced 348 commits (335 first-parent) from `fb43da6c` to
  `develop@896664ce0`.
  - Adapted nanobot's WebFetch credential-privacy cluster (`31a71d6cd`, `5f916bbd3`,
    `76f629e92`) in `hahobot/agent/tools/web.py`: URLs with userinfo or credential-like query keys,
    and any redirect chain containing them, remain on the local direct-fetch path rather than being
    sent to Jina. Eligible Jina URLs drop fragments; failures log only the origin and exception
    class. Regression coverage is in `tests/tools/test_web_fetch_jina_privacy.py` alongside the
    existing per-hop SSRF tests.
  - Adapted nanobot `9f5a56f1e` in `hahobot/utils/gitstore.py`: explicit Dream/GitStore paths are
    staged before status inspection, so Dulwich observes content changes even after rapid same-size,
    same-mtime rewrites; unrelated untracked files remain outside the commit. Regressions live in
    `tests/agent/test_git_store.py`.
  - Adapted nanobot's process-tree cleanup (`d64b84604`, `bcf5d8a6e`) to Hahobot's one-shot exec
    owner. POSIX children start in a new session and timeouts/cancellation kill the process group;
    Windows uses a suspended child assigned to a kill-on-close Job Object, with `taskkill /T` as a
    compatibility fallback (`hahobot/agent/tools/shell.py`,
    `hahobot/agent/tools/_windows_job.py`, and focused exec tests).
  - Follow-up ported nanobot's UID/header-first email cluster (`f573ecfe5`, `5c71ef6e4`) onto
    `hahobot/channels/email.py`: polling skips process-known UIDs before FETCH, checks bot-owned
    sender addresses, SPF/DKIM, and `allowFrom` against `BODY.PEEK[HEADER]`, and downloads the full
    body/attachments only for accepted messages. Rejected mail is process-deduped; Seen updates use
    UID STORE with a sequence-number fallback. Release preflight additionally made both STORE paths
    exception-safe so Seen failures cannot discard an already accepted message. The mailbox policy
    reads only the nearest `Authentication-Results` field, parses top-level pairs outside quoted
    reasons and nested comments, requires exact SPF/DKIM identity-domain matches with `From`, and
    rejects explicit DMARC failure; it still trusts the receiving service to remove forged headers
    and is not local cryptographic verification. `BaseChannel` authorization remains a second check.
    IMAP sockets use a 30-second timeout; missing, duplicate, group-form, or otherwise malformed
    From mail is process-deduped; and a changed or newly known UIDVALIDITY clears the old namespace
    so UID reuse cannot suppress a new message. Stop/restart uses a per-run cross-thread flag and
    serialized lifecycle ownership; any batch whose UID/Seen state was already committed is shielded
    and drained to the bus before the poll exits, even when cancellation lands during publication.
  - Follow-up adapted nanobot's bounded recursive search (`649e3958c`) to Hahobot's glob/grep tools.
    Explicit stable `scandir` traversal runs in a cooperative daemon worker, never descends through
    directory symlinks, skips special/out-of-workspace targets, and stops after 500,000 visited paths
    or a caller-enforced 30-second wall clock while preserving local filters, newest-first results,
    pagination, and output caps. A four-slot gate prevents non-cooperative filesystem calls from
    accumulating unbounded daemon threads; each worker captures and releases the exact semaphore it
    acquired so a later runtime/test replacement cannot corrupt slot accounting. Later searches
    fail fast while all slots are held. Grep
    uses the timeout-capable `regex` engine with concurrent matching plus a 10,000-character pattern
    cap, preventing pathological backtracking from retaining the GIL beyond the scan deadline.
  - Follow-up adapted nanobot's Telegram polling supervisor (`cc05fe6ed`, `302015fde`, `8a928592c`,
    `2b4a04fb7`) without replacing Hahobot's localized capability menu or stateful stream buffers.
    Completed getUpdates requests refresh a liveness timestamp; 120 seconds without a round trip
    triggers an app/pool rebuild. Transient starts retry with 5–300 second exponential backoff,
    invalid tokens and other terminal failures stop cleanly, terminal exceptions are sanitized
    before propagation so the manager's second log cannot reveal the token or proxy userinfo,
    PTB/HTTPX token-bearing request logs are suppressed, startup `RetryAfter` is normalized from
    either seconds or `timedelta`, outbound sends briefly wait for app readiness, request pools are
    registered incrementally before later construction can fail, and partial teardown is serialized
    with a five-second bound per step. A lifecycle owner and per-run stop event join the complete old
    supervisor/watchdog before stop returns or an immediate restart begins.
  - Follow-up adapted GenericAgent `7ffc95823` in the shared provider retry owner. A positive server
    `Retry-After` through 60 seconds is honored; an oversized or infinite hint makes standard mode
    return its current transient response without sleeping, enabling prompt pool failover, while
    persistent mode caps the wait at 60 seconds and continues its explicit recovery loop. The cap is
    a fixed safety boundary rather than a new configuration surface.
  - React WebUI/TUI, event projection, plugin marketplace, external session backends, pairing,
    broad provider additions, and runner/context reshaping remain architecture-specific or
    intentional divergences. Cron recovery and MCP readiness are already covered locally; Slack
    inbound-file SSRF and upstream Dream prompt de-duplication do not execute on equivalent
    Hahobot paths.
  - GenericAgent's conductor/desktop/Streamlit and loop changes produced no clean port: its summary
    heuristic, linear history trimming, stream-abort path, and native Claude header setup differ
    from Hahobot's owners. claude-mem's bounded injection intent is already covered by local top-k
    and character caps; hosted/telemetry/install/marketplace work stays out. Nocturne's memory
    performance reporting remains a doctor/admin idea. Jiuwenswarm MCP prewarm/failure isolation and
    context-window accounting are already covered; its orphaned-service cleanup reinforces the exec
    change, arbitrary local-path skill import is not exposed locally, and one-gateway-per-workspace
    ownership remains a deployment watchlist item.
  - Initial sync verification: 96 focused WebFetch/GitStore/exec tests passed; the complete suite
    passed with `2429 passed, 4 skipped`; `uv run ruff check .` also passed. Follow-up email/search/
    provider-retry/Telegram verification initially passed all 171 focused tests. Release-preflight
    email/Telegram/search hardening passed all 174 current focused tests; the final complete suite
    passed with `2502 passed, 4 skipped`, and `.venv/bin/ruff check .` plus tracked-source format and
    `git diff --check` gates passed.
- `nanobot` (`2026-08-13` follow-up adaptation; audit boundary unchanged at
  `main@abfcdd481`): ported the CLI-child environment isolation cluster (`ec3dfb21b` /
  `a0e60116a` / `abfcdd481`) onto Hahobot's local external-package owner. `/skill install`, `list`,
  and `update` still execute `npx clawhub@latest`, but the child now receives a fixed
  platform-aware environment instead of `os.environ.copy()`: runtime basics, common proxy/CA/npm
  registry settings, and standard ClawHub config locations remain available, while unrelated
  provider keys, auth tokens, arbitrary parent variables, and Node/loader injection are excluded
  from direct inheritance. Hahobot uses a random owner-only cache and forces color, TLS, retry, and
  timeout values so cache recovery cannot be redirected or TLS disabled by the parent env.
  Environment filtering intentionally does not claim filesystem, `.npmrc`, or ClawHub-config
  isolation; those files remain trusted operator inputs. All 26 focused regressions in
  `tests/test_skill_commands.py` pass; release validation outside the restricted local-socket
  sandbox completed with 2,400 passed and four environment skips. MCP runtime failure visibility
  (`d45c893f6`) and OpenRouter configured-tool merging (`57d81bc1c`) remain follow-ups.
- `nanobot` / `GenericAgent` (`2026-08-12`): fetched without tags. Nanobot advanced linearly by 19
  commits from `3778e7e62` to `main@abfcdd481`; GenericAgent advanced linearly by 7 commits from
  `d426d45e` to `main@63f9db74e`. Ported nanobot `99e07e138`: shared tool JSON Schema validation now
  rejects `NaN` and positive/negative infinity after schema-driven number casts, including nested
  array/object paths (`hahobot/agent/tools/base.py`, `tests/tools/test_tool_validation.py`). Follow-up
  ported Matrix thread session isolation (`057e8f7af`): inbound text and media events now pass
  `matrix[/instance]:<room>:thread:<root-event>` as the session override while retaining the room id
  for delivery; non-threaded room messages keep their prior session. Evidence: 69 focused Matrix
  adapter tests using a temporary non-E2EE dependency set (the locked E2EE `python-olm` build is
  incompatible with this environment's CMake), plus the full suite (`2390 passed, 4 skipped`).
  Follow-up ported provider credential environment isolation (`f5cf4dcd2`):
  `OpenAICompatProvider` still passes each configured key explicitly to its `AsyncOpenAI` client but
  no longer writes the provider registry's primary env key or compatibility aliases into
  `os.environ`; existing operator-provided env values remain unchanged. Evidence lives in
  `tests/providers/test_provider_env_isolation.py`, 47 focused provider tests, and the full suite
  (`2393 passed, 4 skipped`). Follow-up ported weather workflow portability (`b14ac4c40` /
  `72d3ce6b2`): the built-in skill now selects one current/today/forecast request, uses absolute
  HTTPS wttr.in URLs, calls `curl.exe` explicitly on PowerShell, and writes optional PNG output to
  the current directory instead of `/tmp`. Evidence lives in
  `tests/agent/test_builtin_weather_skill.py`; the full suite passed with 2394 tests and 4
  environment skips. CLI-child
  environment filtering (`ec3dfb21b` / `a0e60116a` / `abfcdd481`), OpenRouter configured-tool
  merging (`57d81bc1c`), and MCP runtime failure visibility (`d45c893f6`) remain follow-ups
  pending comparison with their local owners. Agent Plugins (`d5e0df696`..`247c474e6`) and React PWA
  (`43ca12960`..`1edfd268d`) are intentional divergences: they duplicate Hahobot's workspace skill /
  explicit MCP lifecycle or require the upstream SPA. GenericAgent's delta remains Hub/P2P,
  conductor, and world-model-specific; no portable local change was identified. Evidence: 58
  focused tool-validation tests and the full suite (`2390 passed, 4 skipped`).
- `local_extension` (`2026-08-12` WebUI recovery): implemented the project-aligned resilience idea
  identified while reviewing nanobot `71a99b078` / `05d73803e` without porting its React event
  projection or settings stack. Hahobot's server-rendered WebUI now keeps per-session drafts in
  browser session storage, disables send/persona switching until connected, uses jittered capped
  exponential reconnect backoff, and reconciles requests through accepted/active/completed ids.
  `WebUIBroadcaster` owns one detached turn per session so replacing a socket neither cancels nor
  duplicates the model call; it fans subsequent frames to the replacement connection and cancels
  outstanding turns on gateway cleanup. Evidence: `tests/test_webui.py` (45 focused tests) and the
  full suite (`2383 passed, 4 skipped`).
- `nanobot` (`2026-08-12` follow-up adaptation; audit boundary unchanged at
  `main@3778e7e62`): closed the one-shot exec-output watchlist item by adapting the bounded
  persistent-session buffer from `5e67fbf93` onto Hahobot's simpler one-shot runtime.
  `hahobot/agent/tools/shell.py` now concurrently drains real stdout/stderr `StreamReader`s,
  incrementally decodes UTF-8, retains only fixed head/tail previews per stream, preserves the
  existing combined 10,000-character truncation/exit-code response, and retains timeout/cancellation
  process cleanup. Lightweight test doubles keep a `communicate()` compatibility fallback; real
  subprocesses never buffer full output there. Evidence lives in `tests/tools/test_exec_output.py`,
  including a real two-stream 2 MiB subprocess plus UTF-8, timeout, and cancellation regressions.
  Final verification passed the complete suite: 2380 tests, with 4 environment skips.
- `nanobot` (`2026-08-11` second pass): fetched without tags and audited 16 commits from
  `55ecda27` through `main@3778e7e62` (`2026-08-10`). Ported `b3b051761` into
  `hahobot/agent/tools/filesystem.py`: `edit_file` now rejects identical old/new text before file
  I/O, with regression coverage in `tests/tools/test_filesystem_tools.py`. Failed HTTP MCP cleanup
  (`e62094415`) is already covered by Hahobot's same-task `_MCPConnectionOwner` lifecycle and
  timeout/registration-failure cleanup tests. Weixin forced-login fixes and QR dependency
  (`7b1646f58`, `8dd2059be`, `43511decc`) map to Hahobot's explicit saved-state deletion, fresh
  credential-free QR request, and existing `qrcode[pil]` dependency. React settings decomposition,
  authenticated-WebSocket mutation transport, event projection, and focus-ring changes are
  architecture-specific to nanobot's SPA; Hahobot keeps authenticated server-rendered POST routes
  and its shared accessible material system. Remote MCP browser OAuth (`8e77f3f8a`) remains a
  security-sensitive watchlist item pending local callback/token-storage/admin-session contracts.
  Final verification passed the complete suite: 2374 tests, with 4 environment skips.
- `nanobot` (`2026-08-11` follow-up port; audit boundary unchanged at `main@55ecda27`): superseded
  two dispositions from the 2026-08-10 pass. Unknown slash commands now stop in
  `hahobot/command/router.py` before model dispatch and use session-localized nearest-command
  guidance (`f45436b61`; regression coverage in `tests/command/test_catalog.py`). Temporary-chat
  behavior (`c9a614587`, `a5bc3bfbb`, `75e333a3c`, `af52fbcbc` and their audited follow-up fixes)
  is adapted to Hahobot's server-rendered architecture through
  `hahobot/session/temporary.py`, `SessionManager`, and `hahobot/gateway/webui/app.py`: temporary
  sessions are bounded/process-local, never write JSONL or automatic memory/skill state, cannot
  own scheduled jobs, disappear when closed or restarted, and become durable only through the
  explicit **Save copy** fork. Ordinary tool-created files and external side effects intentionally
  remain durable. Evidence lives in `tests/test_session_manager_persistence.py`,
  `tests/agent/test_loop_consolidation_tokens.py`, `tests/cron/test_cron_tool_list.py`, and
  `tests/test_webui.py`; the complete suite passed with 2373 tests and 4 environment skips. The
  React/Vite marketplace and cross-session mention UI remain unported.
- `nanobot` (`2026-08-10` pass): audited 188 commits from `cf1e801a` through
  `main@55ecda27` (`2026-08-09`). Adopted generated-image download hardening and IPv6 unspecified
  blocking (`4408cde0`, `cc3dbbe8`, `d73794bc`, `b3d3a3e6`) in
  `hahobot/security/network.py` + `hahobot/agent/tools/image_gen.py`; direct downloads pin validated
  DNS, redirects are revalidated, an explicit proxy may own unresolved public DNS, content is
  streamed under 32 MiB, and magic bytes determine the saved image type. Updated Gemini Flash
  hints to `generationConfig.imageConfig` (`08fe9f7b`) and Anthropic's versioned adaptive
  effort/disable rules (`4e8702a4`). Persistence ports cover pending Dream-history retention
  (`7fd28c9f`), malformed idle timestamp/summary and raw-archive records (`e633f867`, `39bb20c7`,
  `4c387f66`), and real Dulwich object IDs (`92361cbe`). Runtime/channel ports cover blank length
  recovery (`511c764f`), cron syntax validation (`73a00804`), Telegram special/single-line fences
  (`a13e29bf`, `170c7083`), and strict Matrix invite joins (`5c4c2cb8`). Evidence lives in
  `tests/security/test_security_network.py`, `tests/tools/test_image_gen_tool.py`,
  `tests/providers/test_anthropic_thinking.py`, `tests/agent/test_memory_store.py`,
  `tests/agent/test_auto_compact.py`, `tests/agent/test_git_store.py`, `tests/agent/test_runner.py`,
  `tests/cron/test_cron_service.py`, `tests/test_telegram_markdown_split.py`, and
  `tests/channels/test_matrix_channel.py`. Final verification passed the full suite: 2363 tests,
  with 4 tests skipped by the current environment. Reviewed but did not port React/Vite
  marketplace/temporary-chat/mention UI, pairing/triggers, whole-file session
  retention, provider breadth, and persistent exec-session machinery. One-shot exec capture and
  localized invalid slash-command rejection remain watchlist items.
- `GenericAgent` (`2026-08-10` pass): audited 30 linear commits from `5c3fc72d` through
  `main@d426d45e` (`2026-08-08`). Responses incomplete/failed terminal handling and maximum Claude
  effort are already mapped locally. Hub/P2P, Streamlit/desktop/TUI, conductor, and workspace-copy
  changes remain architecture-specific. `7ffc9582`'s oversized `Retry-After` cap is retained as a
  policy watchlist item rather than copied into only one of Hahobot's finite/persistent retry modes.
- `claude-mem` / `nocturne_memory` (`2026-08-10` pass): audited 11 commits from `132b4634` through
  `claude-mem main@4702c337` and 7 commits from `2cbfb8a` through
  `nocturne_memory main@54c48eea`. Chroma write-storm control and sensitive observations map to
  Hahobot's derived-cache concurrency plus private-tag boundaries; custom modes map to reviewed
  skills/subagent modes. Nocturne's bloat diagnostics and block-matched updates are useful doctor /
  Dream-hygiene candidates, but its graph store and maintenance UI remain intentional divergences.
- `jiuwenswarm` (`2026-08-10` pass): audited 271 commits from `develop@de623dd9` through
  `develop@fb43da6c`. Session-delete traversal fixes, secret masking, context compression,
  cancellation cleanup, cron reliability, and stream whitespace are already covered by local
  session-key encoding/scoped stores, redacted config/admin surfaces, bounded memory/runtime
  ownership, claimed atomic cron transactions, and channel streaming regressions. Team/warm-pool,
  Symphony, desktop/TUI, sandbox, PDF/PPT, and distributed authority changes were intentionally not
  copied.

- `nanobot` (`2026-07-27` pass): re-checked upstream `main` through `cf1e801a`
  (`2026-07-27`); 142 commits since `d5658dbc`. The portable fixes were adapted in coherent
  clusters rather than cherry-picked mechanically: oversized `read_file` inputs are rejected from
  `stat()` before loading (`cdb2df49`); config/admin writes use mode-preserving atomic replace
  (`28102382` / `b2cf37da`); provider-bound message values recursively sanitize malformed UTF-16
  surrogates (`89d8c055`); Qwen model families receive their model-level thinking wire format
  (`79d94553`); Gemini image requests follow the final model-specific aspect-ratio/image-size matrix
  (`4986590b`..`cf1e801a`). Persistence now accepts string cron timestamps and skips null run-history,
  session metadata, history rows, and skill requirement collections (`b81c0558` / `299bcf49` /
  `7c94ba96` / `745757cc` / `259d8a01`). Slack/Feishu preserve fenced Markdown tables and Feishu
  tolerates null post/card fields (`5851bd43` / `81951817` / `fb881543` / `aaf2eef5`); exec guards
  detect absolute paths after `=` (`78f4c132`); Telegram fence splitting now guarantees forward
  progress even for a minified one-line fence or tiny split budget (`017a4946` / `98d66177` /
  `7e9426d9`); MCP schemas hoist arbitrary URI-decoded local JSON Pointer refs into `$defs` without
  breaking recursion (`9aae7485` / `c1899e2c`); Dream advances its cursor only after a completed
  phase-2 batch (`4e2640f2` / `15e42059`). The full length-recovery chain
  (`b19039f9`..`b55b76d7`) was adapted so truncated segments survive into the final answer and stay
  one visible streamed message across channels. Reviewed but not copied: config watcher/env-ref
  work is already covered by Hahobot's runtime reload plus startup config resolution; pairing,
  triggers, the React/native WebUI, and broad new channel/provider surfaces do not map directly.
  DingTalk DM gating/sender labels and broader provider/channel additions remain demand-driven
  watchlist items.
- `GenericAgent` (`2026-07-27` pass): upstream `main` was force-rewritten; audited the new mainline
  by date/first-parent through `5c3fc72d` (`2026-07-25`) rather than pretending the previous
  `d69ec880` is an ancestor. Its empty-text-block fix is already covered by Hahobot's shared
  `_sanitize_empty_content` provider normalization. Desktop/Tauri packaging and conductor/runtime
  structure remain architecture-specific; no direct port this pass.
- `claude-mem` (`2026-07-27` pass): temporary-clone audit through `132b4634`
  (`2026-07-23`); 183 commits since `f5633c1f`. The range is dominated by hosted SyncHub/worker,
  Chroma, plugin, and release work, which does not fit Hahobot's local file-first memory source of
  truth. Explicit `filesRead` / `filesModified` evidence on archive observations is a useful recall
  idea and remains a focused watchlist item; it needs a local sidecar migration/query contract,
  not an incidental schema addition.
- `nocturne_memory` (`2026-07-27` pass): still `2cbfb8a` (`2026-07-21`), with no commits since the
  previous audit boundary; the patch-only/file-first decisions are unchanged.
- `jiuwenswarm` (`2026-07-27` pass): re-checked `develop@de623dd9` (`2026-07-26`); 116 commits since
  `caec89ca`. Two ideas map cleanly onto existing Hahobot surfaces and were adopted: the cron store
  now locks the complete cross-process read-modify-write transaction and commits by atomic replace
  (`1d5c54bdf`, adapted); async callers wait in a dedicated store worker pool, execution claims are
  distinct from replaceable timer sleepers, cancellation is linearized with atomic replace, and
  workspace rebind drains old automated ticks before publishing the new store. Server-rendered
  WebUI history restores persisted media after refresh through Hahobot's existing traversal-safe
  `/app/media` mapping (`94310a3ad`, adapted). Broader
  cross-process config transactions, secret redaction, Team/cluster authority, terminal/TUI, and
  jiuwenbox changes remain watchlist or architectural divergences rather than partial ports.
- `nanobot` (`2026-07-21` pass): re-checked upstream `main` through `d5658dbc`
  (`2026-07-21`); 56 commits since `5ed28a67`. **Five portable runtime-hardening clusters were
  adopted:** (1) exec allowlists now split `&&`, `||`, `;`, pipes, and background `&` at top-level
  shell boundaries and require every segment to `re.fullmatch` an allow pattern
  (`bbca32fe`..`d5658dbc`, adapted); Hahobot deliberately retains the stricter local rule that deny
  patterns run first and cannot be overridden by an allow entry. (2) persisted cron jobs load both
  camelCase and snake_case fields and normalize null/blank numeric timestamps/history durations
  (`afed32b0` / `0b1b02f1` / `b6156fdd`). (3) `SessionManager` uses a 128-entry strong LRU plus weak
  overflow references, bounding idle memory while preserving identity for sessions still held by
  active callers (`d35f99ab`, adapted to Hahobot's incremental JSONL store). (4) `split_message`
  returns non-positive budgets unsplit instead of entering a non-advancing loop (`7ac9a469`).
  (5) Moonshot Kimi K2.5/K2.6 omit `temperature` so server thinking mode selects the valid value,
  while K2.7 variants retain the required `1.0` override (`8a48af7c`). Reviewed and not ported:
  provider-pool failover on error responses is already broader locally; MCP cancellation already
  uses owner-task cleanup; the separate exec-session manager, React/Vite UI, channel-manifest,
  QQ reconnect, and native runtime changes do not map onto current Hahobot surfaces. Nanobot's
  session-file retention/archiver (`7cf3c71e`) remains a watchlist item because Hahobot persists
  incrementally and needs a local compaction design rather than a direct file rewrite port.
- `GenericAgent` (`2026-07-21` pass): re-checked upstream `main` through `d69ec880`
  (`2026-07-21`); 12 commits since `1e89c3ee`. Its concurrent prompt-file fix (`51f76929`) is
  already covered by Hahobot's `tempfile.mkstemp`-based atomic/session writes. Desktop/Tauri/STApp,
  conductor prompt, memory-template, and packaging changes remain architecture-specific; no direct
  code port this pass.
- `claude-mem` (`2026-07-21` pass): temporary-clone audit is unchanged at `f5633c1f`
  (`2026-07-12`); zero commits since the prior boundary, so the file-first/local-only divergence is
  unchanged.
- `nocturne_memory` (`2026-07-21` pass): re-checked upstream `main` through `2cbfb8a`
  (`2026-07-20`); five commits since `15930e09`. Requiring a title on structured memory writes is a
  useful schema idea, but Hahobot's Markdown/Dream memory path has no equivalent mandatory title
  field, so imposing one would be a new contract rather than a safe parity port. Agency-prompt and
  package/version churn were not copied.
- `jiuwenswarm` (`2026-07-21` pass): re-checked `develop@caec89ca` (`2026-07-21`); 64 commits since
  `c673d587`. The Web stream `metadata.ws_id` isolation fix (`be115f6c`) is already covered locally:
  `/app/ws` binds one immutable `session_key` per connection and `WebUIBroadcaster` indexes by that
  key with a single writer queue. Cron defaults already schedule `every` jobs from `now + interval`
  (`b698f77f` equivalent). Model-reload broadcast, background `/config set`, terminal-processor
  reclamation, SIGUSR1 state dumps, Team authority, and plan/fast-mode changes target
  jiuwenswarm's TUI/server/Team architecture; they remain reference ideas rather than direct ports.
- `nanobot` (`2026-07-15` pass): re-checked against upstream `main` through `5ed28a67`
  (`2026-07-15`); 46 commits since `45d1caba`. The range is mostly React/Vite WebUI polish,
  guided onboarding, prompt-override refactoring, docs/CI churn, Windows PowerShell work, and
  heartbeat/Dream changes that are already covered locally or remain architecture-specific.
  **Four portable hardening clusters were adopted:**
  (1) **Telegram streamed overflow is now bounded during the turn, not only at `stream_end`**
  (`67648774` / `87478b6e` / `a335ce07` / `3b14d59d`) — raw Markdown is split with fenced-code
  balancing, rendered HTML chunks are kept within Telegram's 4096-character boundary, completed
  chunks are flushed mid-stream, and the live buffer keeps the unrendered Markdown tail so later
  deltas can be rendered correctly. Telegram `BadRequest` HTML rejections fall back to plain text;
  retry state records the first unsent overflow chunk so already accepted chunks are not repeated.
  Tests: `tests/test_telegram_markdown_split.py` and `tests/channels/test_telegram_channel.py`.
  (2) **Restart completion waits for channel reconnection and retries to a deadline** (`88c38e9b`,
  adapted) — `ChannelManager` no longer sends the completion notice immediately after merely
  scheduling channel start tasks. It waits for the target's running state and retries transient
  delivery failures until the startup deadline. Telegram, Discord, Feishu, Matrix, DingTalk, QQ,
  WeCom, WhatsApp, Weixin, Xiaoyi, and WebSocket delivery paths now propagate not-ready/send failures
  instead of silently returning, so the manager can actually retry. Tests cover the manager and
  channel-specific failure contracts. WebSocket connection ids are still process-local, so a stable
  client identity for post-restart completion remains a follow-up design item rather than a false
  success; Slack media partial-success/retry semantics are also left for a focused pass. Stateful
  stream messages carry one stable `_delivery_id` across manager retries, and Telegram/Discord/
  Feishu/Matrix buffers deduplicate delta application and retain final follow-up progress.
  (3) **Streaming LLM calls get a wider finite wall-clock budget** (`11eb9d8c`, portable core) —
  non-streaming calls still use `HAHOBOT_LLM_TIMEOUT_S`, while streaming calls use
  `max(300, 2 * timeout)`; `0` still disables the wall-clock timeout. The separate nanobot reasoning
  close state (`4916fc07`) is not applicable because hahobot closes its stream through hook
  lifecycle callbacks. Test: `tests/agent/test_runner.py`.
  (4) **Windows timezone data is an explicit runtime dependency** (`1a1e6666`) — `tzdata>=2025.2`
  is installed on `win32`, matching hahobot's `ZoneInfo`-based cron/timezone features.
  The MCP shutdown symptom fix (`86f65587`) is retained as defense-in-depth, but the underlying
  cross-task ownership issue was fixed through the `jiuwenswarm` owner-task port recorded below.
  Reviewed and not ported: nanobot's SPA/native-runtime/document-attachment UI, Discord pairing,
  PowerShell-specific shell changes, custom evaluator prompt surface, and Codex onboarding defaults.
  Document-ingress ZIP/PDF resource limits (`fe0717b3`), Dream commit filtering/real-parent diffs
  (`8c9110fe`), and Docker loopback-only gateway publishing (`3824206a`) remain explicit watchlist
  items requiring a focused security/compatibility decision rather than an incidental parity port.
- `GenericAgent` (`2026-07-15` pass): re-checked against upstream `main` through `1e89c3ee`
  (`2026-07-14`). The range contains 354 reachable commits, but merge `1e89c3ee` introduced 346
  desktop-fork ancestors; only seven commits are linear mainline changes. Repo-root-pinned `/update`
  (`172889fc`) is already covered by `utils/self_update.py`; the routed session facade (`3d614d48`)
  matches hahobot's stateless session history plus `ProviderPoolProvider`; prefix retention
  (`db964659`) does not map onto hahobot's rebuilt system prompt, consolidation, and legal-suffix
  strategy. Automatic scaling of the fixed `maxToolResultChars` threshold (`3b5fdfb1`) and the
  desktop branch's stale-turn `active_turn_id` guard (`c921bad7`) are watchlisted for a focused local
  design. Tauri, desktop bridge, portable packaging, and external-core probing remain intentional
  divergences. No direct code port this pass.
- `claude-mem` (`2026-07-15` pass): re-checked via temporary clone through `f5633c1f`
  (`2026-07-12`, v13.11.0); 16 commits since `1a39fb80`, all in the hosted Cloud Sync cluster:
  durable DB queueing, worker-native debounce/single-flight/backoff, startup draining, schema
  self-heal, guarded sync stamps, and repair/requeue flows. Hahobot remains file-first and local-only,
  so no direct port is needed; DB-as-queue and compare-and-set stamping are reference ideas only if
  an explicit remote-sync surface is added later. This audit also corrected the ledger's stale
  license note: the public claude-mem repository has been Apache-2.0 since v13.0.0
  (`36b0929fa`), while its hosted cloud service remains separate.
- `nocturne_memory` (`2026-07-15` pass): re-checked upstream `main`; still `15930e09`
  (`2026-06-26`) with no new commits since the prior boundary.
- `jiuwenswarm` (`2026-07-15` pass): re-checked `develop@c673d587` (`2026-07-15`; `main` remains
  `ce25a7b6`); 43 commits since `9edd6ec`. **The stdio MCP owner-task fix was adapted from
  `aa5bf954`:** every MCP connection generation now owns its local `AsyncExitStack`, transport, and
  `ClientSession` inside one long-lived asyncio task; startup uses `asyncio.timeout` rather than
  `wait_for`, the shared runtime stack registers only task-safe `owner.close` callbacks, reconnect
  swaps to a new owner before closing the old generation, and registration/timeout/cancellation
  failures close without leaking. This removes the reproducible AnyIO failure
  `Attempted to exit cancel scope in a different task` and its CPU/resource-leak risk. Tests in
  `tests/tools/test_mcp_tool.py`, `tests/agent/test_mcp_reconnect.py`, and
  `tests/agent/test_mcp_runtime.py` enforce same-task enter/exit, timeout cleanup, reconnect, rollback,
  cancellation, and idempotent close. Cross-process config transactions (`42e8a0a9`) and active-task
  config-reload coordination (`a98d7adc` / `f90f4d04`) remain watchlist items; Team/Yuanrong,
  desktop, experience-index, and jiuwenbox changes remain architectural divergences.
- `nanobot` (`2026-07-13` pass): re-checked against upstream `main` through `45d1caba`
  (`2026-07-12`); 109 commits since `d04ad1a5`. The bulk is still nanobot-specific WebUI
  refinement (file-edit diff previews, prompt rail layout, bootstrap token handling, remote
  workspace scope reduction), agent runtime-context refactoring (`f75d3519` cluster), docs/search
  guide churn, and API-auth semantics that hahobot had already ported in the previous pass. **Three
  portable fixes were adopted:**
  (1) **DNS pinning for direct `web_fetch` requests** (`73bf299a` → `c5e053f8`) — hahobot now has
  `PinnedDNSAsyncTransport` / `pin_resolved_url_dns` in `hahobot/security/network.py`, and direct
  `WebFetchTool` HTTP clients use it so the IPs validated by the SSRF guard are the IPs used by the
  socket connect. Standard environment proxy settings are preserved through HTTPX mounts; explicit
  `tools.web.proxy` mode intentionally preserves existing proxy behavior. In proxied paths, target
  DNS belongs to the proxy side, so hahobot does not claim local DNS pinning there.
  Hahobot did **not** apply nanobot's MCP HTTP pinning one-to-one because this repo's MCP rule is
  different: operator-configured MCP hosts are trusted even when loopback/LAN, and the SSRF vector is
  only cross-host redirects. The existing `_make_mcp_redirect_validator` remains that boundary.
  Tests: `tests/security/test_security_network.py` and `tests/tools/test_web_fetch_security.py`.
  (2) **Matrix `mxc://` markdown image sources preserved** (`4137be62`) — `MatrixChannel` now builds
  its Mistune renderer with `HTMLRenderer(..., allow_harmful_protocols=("mxc://",))`; the existing
  nh3 cleaner still strips non-`mxc://` image sources, so Matrix media renders without allowing
  arbitrary remote image URLs. Covered by the existing Matrix optional-dependency test
  `test_send_keeps_only_mxc_image_sources` when `[matrix]` deps are installed.
  (3) **Exec kill path race hardening** (`c9e014fd` → `9a1d1e64`, portable core only) — hahobot's
  simpler `ExecTool` has no nanobot `exec_session.py`, but `_kill_process` now skips `kill()` when
  `returncode` is already set, suppresses `ProcessLookupError` races, and funnels cleanup through a
  `_reap_pid` helper. Tests: `tests/tools/test_shell_reap.py`.
  Reviewed and **not ported** this pass: nanobot's runtime-context provider / `my` skill
  request-metadata cluster is an internal contract refactor that overlaps hahobot's existing
  `*_runtime.py` collaborators and self-inspection surfaces; MCP owner-task cleanup (`f3d1b9ca` /
  `edf78e70`) is a valid watchlist item but does not map cleanly onto hahobot's current
  `_MCPServerConnection` + shared `AsyncExitStack` coordinator without a larger lifecycle rewrite;
  file-edit line-hint enforcement (`052fdc13` / `7675364e`) is useful UX but coupled to nanobot's
  enhanced edit-file surface, while hahobot's `edit_file` still uses exact/fuzzy text replacement
  with best-match line diffs; WebUI, CLI multiline, Docker optional-deps, Mattermost/docs, Dream
  no-op commit, and search guide changes are feature/UI/docs breadth or existing divergences. The
  API auth cluster (`6c59332a` → `88377635`) matches hahobot's current contract: local bind may stay
  unauthenticated, wildcard bind requires `api.authKey`.
- `GenericAgent` (`2026-07-13` pass): re-checked against upstream `main` through `e6bbc916`
  (`2026-07-12`); 12 commits since `15f7eb1a`. The useful ideas are mostly operational: stdin
  detachment for TUI tool subprocesses (`8e30ae10`, already aligned with hahobot exec stdin
  detachment), per-agent project-mode isolation (`ee5a474e`, hahobot already scopes state by
  session/workspace/persona), and preserving file newline style in `file_patch` / `file_write`
  (`e6bbc916`, hahobot's `edit_file` already preserves CRLF; `write_file` remains an explicit
  overwrite tool). `deliverable_audit_sop` is GenericAgent prompt taxonomy, `max` OpenAI reasoning
  effort is provider config breadth, and worldline / TUI history changes are intentional
  divergences. No direct code port this pass.
- `claude-mem` (`2026-07-13` pass): re-checked via temporary clone through `1a39fb80`
  (`2026-07-12`, v13.10.4); commits since `312d640` are mostly release bumps plus plugin/runtime
  hardening: non-blocking Claude memory hooks (`ce1f5253`), Codex plugin runtime marker placement
  (`41b6a8a9`), SQLite/settings write hardening (`b20024b7`), Chroma writer cleanup locking
  (`7d281423`), worker endpoint probing, and Windows spawn shims. These live in claude-mem's
  Claude-Code plugin / hosted-worker / Chroma stack and are not directly portable to hahobot's
  file-first memory model. The non-blocking-hook idea remains covered locally by
  `ExternalHookBridge`'s explicit event selection, timeout, and fail-open defaults; no direct code
  was copied in that pass.
- `nocturne_memory` (`2026-07-13` pass): re-checked upstream `HEAD`; still `15930e09`
  (`2026-06-26`) with no new commits since the prior audit.
- `jiuwenswarm` (`2026-07-13` pass): atomgit now works with git clone for this audit; default
  branch is `develop@9edd6ec` (`2026-07-13`; `main` is `ce25a7b6`). Recent changes include
  ask-user option previews (`9edd6ec`), Weixin numeric config validation (`ff2f5fa`), proactive cron
  delete guards (`095a784f`), embedding-index hot-reload rebuilds (`22eaab42`), and experience-skill
  de-duplication (`01554109`). Hahobot already has exact-id cron removal with protected system jobs,
  workspace-scoped cron storage, derived memory indexes as rebuildable caches, and skill
  `supersedes` / lint surfaces, so these are watchlist/architecture ideas rather than direct ports.
  The Weixin numeric-validation idea is worth revisiting if admin visual config starts accepting
  loosely typed channel fields outside Pydantic/admin conversion.
- `nanobot` (`2026-07-07` pass): re-checked against upstream `main` through `d04ad1a5`
  (`2026-07-06`); 75 commits since `c78421cf`, the bulk a new **session-bound local triggers**
  feature (`2a0cd19a` → `54bcdb5a`, ~15 commits: session-idle deferral, run-audit records,
  interrupted-delivery recovery, WebUI trigger panels), a **Mattermost channel** (`fff38f11` +
  cluster), Windows exec/PowerShell hardening (`33b1c6f6` + docs cluster), a Serper.dev web-search
  provider (`8a42a9c7` + `1cfa48ad`), and WebUI/gateway housekeeping. **Three contract-stable fixes
  ported this pass:**
  (1) **Anthropic `omit_temperature` widened to `sonnet-5`** (`00cc0da5`) — hahobot's
  `anthropic_provider._build_kwargs` omit list was `("opus-4-7", "opus-4-8", "fable")`, missing
  `sonnet-5` (a current top-tier default-eligible model). A configured `claude-sonnet-5` on any
  thinking/adaptive/none path would 400 on `temperature` — the exact class AGENTS.md line 129 warns
  the list must track. Added `sonnet-5`; tests in `tests/providers/test_anthropic_thinking.py`
  (`test_sonnet_5_omits_temperature`, none/adaptive/enabled paths).
  (2) **MCP-derived tool names capped at 64 chars** (`3f9fb63d`, length core) — hahobot built the
  model-facing tool name as raw `f"mcp_{server}_{tool}"` with no length cap, so a long
  server+tool name exceeds Anthropic's 64-char tool-name limit → 400 → session brick (same class as
  the duplicate/invalid tool-id guards). Added `_limit_tool_name` (short names unchanged; longer ones
  truncated + `sha1[:8]` suffix so distinct long names don't collide), applied at `MCPToolWrapper`
  construction and both `enabledTools`-matching sites so config listing a wrapped name still matches.
  The server is always called with `_original_name`, so the cap never affects dispatch. nanobot's
  companion `800d51ec` (reconnect/unregister prefix-matching fix) is **not applicable** — hahobot's
  reconnect/unregister matches on the `_MCPServerConnection` coordinator, not a name prefix, so a
  truncated name does not break teardown. Tests in `tests/agent/test_mcp_tool_name_limit.py`.
  (3) **Copilot token-refresh race guarded** (`28011413`) —
  `github_copilot_provider._get_copilot_access_token` had a check-then-act race: two concurrent
  `chat()` calls after token expiry both exchanged a new token and clobbered each other. Added
  `self._copilot_token_lock` with double-checked locking (re-check inside the lock) so only one fetch
  happens per expiry window. Tests in `tests/providers/test_copilot_token_refresh.py` (5 concurrent
  callers → exactly one exchange).
  Larger deltas reviewed and **not ported** this pass: the **local-triggers** cluster is a
  nanobot-specific session-bound automation surface that overlaps hahobot's existing cron + proactive
  WebUI delivery (`WebUIBroadcaster` / `_record_proactive_delivery`); feature-level, WebUI-coupled —
  intentional divergence / watchlist. `fff38f11`+cluster (**Mattermost** channel) and `8a42a9c7` +
  `1cfa48ad` (**Serper.dev** web search) are add-only-with-demand channel/provider breadth (same
  stance as the transcription / search-provider watchlist). `10b52cfb` (map workspace-relative
  `skills/<name>/...` reads onto `BUILTIN_SKILLS_DIR` when the workspace file is absent) is
  **watchlisted, low-confidence**: hahobot's skill summary already exposes the *absolute* bundled path
  for built-in skills and `ReadFileTool` allows it via `builtin_read_dirs=(BUILTIN_SKILLS_DIR,)`, so
  the relative-read miss nanobot fixes is unlikely to trigger; revisit if a built-in `skills/<name>`
  relative read is observed failing. `0d1221be` (wrap MCP result rendering in try/except) is **not
  applicable** — hahobot's `MCPToolWrapper.execute` renders inline (`str(block)` fallback over
  `result.content`) with none of nanobot's richer `_render_call_result` image-artifact failure
  surface. `6d28db32` + `614ea86a` (reconnect MCP on transient stream failures) overlaps hahobot's
  existing terminated-session auto-reconnect (`_refresh_session_after_termination` +
  `_MCPServerConnection`); watchlist. `105230cc` (print response text when interactive streaming
  fails) overlaps hahobot's own stream renderer; watchlist. `f0c989ba` (ground Dream memory-audit
  records in the real git diff), `f38fd7d5` + `c9c69e43` (workspace Dream prompt override + cap),
  `aecb5fbc` (avoid tool-compaction echo loops), `a119c35b` (serialize model presets as camelCase),
  `5283ceae` (optional nanobot plugin controls), `067e0c4a` (WebUI first-run launcher), and the
  Windows exec/PowerShell, mattermost-doc, feishu-divider, and gateway state-file/PID commits are
  Dream-feature / config / WebUI / plugin-runtime / channel breadth — intentional divergence or
  add-only-with-demand watchlist. `b19a7441` (nanobot's own default model → `claude-sonnet-4-6`) is
  **not applicable** — hahobot owns its own default-model line.
- `GenericAgent` (`2026-07-07` pass): re-checked against upstream `main` through `15f7eb1a`
  (`2026-07`); 2 commits since `fc4235da`. `15f7eb1a` (persistent worldline checkpoint-tree rewind
  `/rewind` + `/worldline` for `tui_v2`) is TUI-v2 session-tree machinery (intentional divergence —
  overlaps hahobot's `sessions`/`--continue` surface but is a TUI feature), and `eff6802b` simplifies
  GenericAgent's `mykey_template` provider-config template (GenericAgent-internal config layout). No
  portable contract-stable runtime/memory idea this pass.
- `claude-mem` (`2026-07-07` pass): re-checked against upstream `main` through `312d640`
  (`2026-07-06`, v13.10.2); work since `cbdce2d6` is a release/branch-management restructuring
  (`05d8cbc` + `9493c56` designate `main` stable + core-dev/community-edge release branches,
  `4c4d1e5` version bump, `accd986` docs/translations refresh). All docs / release-process / version
  housekeeping — intentional divergences for hahobot's file-first, zero-dependency memory model;
  nothing to adopt.
- `nocturne_memory` (`2026-07-07` pass): re-checked against upstream `main`; `15930e09`
  (`2026-06-26`, the prior boundary) is still `HEAD` — no new commits since the last pass.
- `jiuwenswarm` (`2026-07-07` pass): atomgit remains a client-rendered SPA with no public commit
  API, so commit-level diffing is unavailable (as in prior passes). The Huawei Xiaoyi A2A WebSocket
  channel (`channels.xiaoyi`) remains the ported surface; no new portable idea this pass.
- `nanobot` (`2026-07-01` pass): re-checked against upstream `main` through `c78421cf`
  (`2026-07-01`); 34 commits since `8df10020`, the bulk WebUI churn (dollar skill shortcuts, provider
  model catalog kind, prompt-rail minimap — intentional divergence), a typed-outbound-events bus
  refactor + legacy-metadata/stream-hook compat cluster (`5f4cfbcb` / `03be51ad` / `c78421cf` /
  `c757c546` — nanobot's channel-plugin runtime event contract, not a hahobot surface), a
  structured-tool-error refactor (`84935609` / `21aa900d` / `b0258e8b`), and session-recency cleanup
  (`a6a489e0` / `840ba5af` / `3403b876`). **Two contract-stable security fixes ported this pass:**
  (1) **MCP server URLs redacted before logging** (`780093d0` + `bfc2a74e` + `f9b02496`) — an MCP
  server URL can embed credentials (`https://user:token@host/sse` or a `?token=` query), and
  hahobot's `_make_mcp_redirect_validator` raised `httpx.RequestError` with the raw `request.url` in
  the message (which propagates to the connect-failure `logger.error`), leaking secrets to logs. Added
  `_redact_url` (origin only: scheme + host + port, path masked to `/...`, IPv6 brackets preserved,
  userinfo/query/fragment dropped) and applied it at the blocked-redirect raise. Tests in
  `tests/agent/test_mcp_ssrf.py` (`test_redact_url_strips_secrets`,
  `test_blocked_redirect_message_does_not_leak_credentials`).
  (2) **OpenAI-compatible API Bearer auth + wildcard-bind guard** (`ed483253` + docs `a6d5e4f3`) —
  hahobot's `serve` had **no auth at all** on the OpenAI-compatible API and only *warned* on a
  wildcard bind, so `api.host=0.0.0.0` exposed an unauthenticated agent to the network. Added an
  `api.authKey` schema field; `create_app` now installs an `auth_middleware` that requires
  `Authorization: Bearer <authKey>` on every request except `/health` (constant-time
  `hmac.compare_digest`) when a key is set, and the `serve` command refuses to start
  (`typer.Exit(1)`) on a `0.0.0.0` / `::` bind without a key. Empty `authKey` keeps the API open for
  local use (unchanged default). README/README_ZH/SECURITY updated. Tests in
  `tests/test_openai_api.py` (auth middleware) and `tests/cli/test_serve_auth_guard.py` (wildcard
  guard).
  Historical note superseded by the 2026-07-27 audit: `f6d1dba3` (tolerate `EINVAL` on parent-dir
  fsync in cron `_atomic_write`) was not applicable to the older memory-only atomic helper, but Cron
  and config/admin writes now use `utils.helpers._write_text_atomic`, which fsyncs the parent and
  tolerates platform `OSError` / `NotImplementedError` failures there. Other larger deltas reviewed
  and **not ported** in that pass: `070aed8a` (skip non-file-edit tools in `apply_final_call_ids`) is **not
  applicable** — hahobot has no `file_edit_events.py` / streamed file-edit-id remapping machinery.
  `84935609` + `21aa900d` + `b0258e8b` (structured tool error results / honor MCP tool error results
  / preserve legacy plugin tool errors) is nanobot's plugin tool-result-contract refactor, layered on
  its channel-plugin runtime event system hahobot does not mirror; watchlist. `44a5ed1b`
  (provider-scoped proxy config), `4beca25c` (GitHub Copilot enterprise endpoint overrides),
  `839d1ecf` (WhatsApp blue-tick read receipts — hahobot ships a TypeScript bridge, and this is the
  long-watchlisted read-receipt breadth), and `edada598` + `735a2438` (weixin stream-buffer reply
  retry) are provider/channel breadth — same add-only-with-demand stance. `4726ca04` (explicit
  gateway restart mode), `bfbae5a7` + `58cce14a` (oauth-login provider default models), `2527ce5d`
  (bwrap exec sandbox mounts), and the WebUI / bus-event-typing commits are out-of-scope
  housekeeping / intentional divergence. **WebUI note:** nanobot's React/Vite/Tailwind/shadcn SPA
  (`webui/` + the `nanobot/webui/` API package) remains an `intentional_divergence` — hahobot does
  not port the SPA. Instead, hahobot now ships a **server-rendered** chat WebUI (`local_extension`)
  at `/app` in the existing aiohttp/Jinja gateway runtime (`hahobot/gateway/webui/`), reusing the
  admin login session, `agent.process_direct` streaming, `SessionManager`, and the WebSocket
  channel's `ready`/`delta`/`stream_end` frame shape; the admin pages are folded in as its Settings
  area (`/app/settings`: runtime + last-turn token-usage panels, active-persona memory-layer summary,
  and links to every admin section). This maps nanobot's WebUI *feature surface* onto hahobot's
  server-rendered stack rather than mirroring its SPA architecture (target: nanobot feature parity,
  delivered in phases — chat + settings + inline media + in-chat persona switch + working-checkpoint
  panel + voice input (`/app/transcribe`) + session forking + mobile/scroll UX + **proactive push**
  landed. Proactive push closed the former automations gap: a `WebUIBroadcaster` connection registry
  (`hahobot/gateway/webui/broadcast.py`) + a single-writer bidirectional `/app/ws` + a `webui`
  pseudo-channel (`channel.py`) injected into `ChannelManager` route cron/heartbeat/`message`-tool
  output to live clients, with `_record_proactive_delivery` persistence as the offline fallback;
  scheduling reuses the existing cron tool (captures `channel=webui`). One nanobot WebUI item remains
  an **intentional divergence**: *workspace switching* conflicts with hahobot's single-workspace-per-
  instance model (use admin config's `agents.defaults.workspace`). A pixel-accurate minimap is out of
  scope; a scroll-to-latest affordance covers the practical need.
- `GenericAgent` (`2026-07-01` pass): re-checked against upstream `main` through `fc4235da`
  (`2026-06-30`); 3 commits since `b1e173dc`. `fc4235da` (background `ljqCtrl` GUI tool + GUI SOP
  guardrails) is desktop/AX automation (intentional divergence), `66f259c5` refines the UltraPlan
  orchestration workflow (GenericAgent's own multi-agent layer — maps onto hahobot's
  `spawn(mode=...)` / workflow tooling, no portable runtime idea), and `2eaca66e fix(llmcore):
  suppress intermediate error yield during retry and handle ChunkedEncodingError` is a 2-line fix in
  GenericAgent's monolithic `llmcore.py` streaming-retry path that yields the error string to the UI
  on every retry attempt — **not applicable**: hahobot retries inside `_run_with_retry` and only
  surfaces a result after retries/failover, so it never streams intermediate `!!!Error!!!` strings.
  No portable contract-stable fix this pass.
- `claude-mem` (`2026-07-01` pass): re-checked against upstream `main` through `cbdce2d6`
  (`2026-07-01`, v13.9.2); work since `2648d37d` is the hosted-server beta (`d4a7e42a` remote
  authenticated MCP recall endpoint, `82d6afb8` usage metering / rate-limiting / key issuance,
  `441c6377` + `482b4f0a` data-deletion / project-purge, `5def0529` docs) plus `29af0284`
  (`fix(providers): remove client-side context truncation`) — all Node worker / hosted-server /
  Claude-Code-Codex hook-layer internals. Intentional divergences for hahobot's file-first,
  zero-dependency memory model; nothing to adopt.
- `nocturne_memory` (`2026-07-01` pass): re-checked against upstream `main`; `15930e09`
  (`2026-06-26`, the prior boundary) is still `HEAD` — no new commits since the last pass.
- `jiuwenswarm` (`2026-07-01` pass): atomgit remains a client-rendered SPA with no public commit
  API, so commit-level diffing is unavailable (as in prior passes). The Huawei Xiaoyi A2A WebSocket
  channel (`channels.xiaoyi`) remains the ported surface; no new portable idea this pass.
- `nanobot` (`2026-06-30` pass): re-checked against upstream `main` through `8df10020`
  (`2026-06-30`); 46 commits since `06d5495b`, the bulk a neonize WhatsApp-bridge rewrite
  (`2a9e288d` + docker cluster — intentional divergence: hahobot keeps its TypeScript bridge),
  WebUI reconnect/minimap churn, and a context-replay-cap refactor. **Five contract-stable fixes
  ported this pass:**
  (1) **Exec allowlist bypass via chained commands** (`aa6c1bf3` + `2bf111f4`) — `ExecTool._guard_command`
  matched `allow_patterns` with `re.search`, so an allowlist like `^git status` was bypassed by
  chaining (`git status; <anything>`): the pattern still matched at the start while the appended
  command rode through. Changed to `re.fullmatch` so an allowlist entry must match the WHOLE
  lowercased command. hahobot's deny-first structure is unchanged (deny patterns still `re.search`,
  correctly matching anywhere); nanobot's intermediate shell-comment-stripping (`match_text`) was
  added then reverted upstream, so hahobot never adopts it. Tests in
  `tests/tools/test_exec_allow_patterns.py`. nanobot's companion `13c951aa` (flip exec login-shell
  default true→false) is **not applicable** — hahobot's `ExecTool` has no login-shell concept.
  (2) **Collision-resistant session storage keys** (`463f5367` + `cf2f5896` + `00a907c4` + `3ce77633`
  + `c90e4330` + `89dc34df`) — `SessionManager` derived the on-disk filename from
  `safe_filename(key.replace(":", "_"))`, which is lossy: distinct keys collapse onto one stem (e.g.
  `tg:a_b` and `tg:a:b` both became `tg_a_b`), so one session silently overwrote another. A new
  `_storage_key` (base64url, no padding) is reversible and collision-free; `_decode_storage_key`
  reverses it for `list_sessions`. `_load` now migrates from the legacy lossy workspace path and the
  legacy global path newest-scheme-first, guarding each migration by the file's stored metadata `key`
  so a lossy file shared by two colliding keys is only adopted by its rightful owner. `_repair`
  accepts an explicit `path=` so `list_sessions` can repair the actual on-disk file. nanobot's WebUI
  `session_list_index` coupling is **not applicable** (hahobot has no WebUI). Tests in
  `tests/test_session_collision.py`.
  (3) **Anthropic typeless content blocks coerced to text** (`efb792ff` + `00a7de01`) — the Messages
  API 400s on any content block missing a `type` ("content.0.type: Field required"). A tool that
  returned a bare dict (no `type`) was forwarded verbatim by both `_assistant_blocks` and
  `_convert_user_content`. Both now stringify a typeless dict through a new
  `_stringify_typeless_block` (JSON, `default=str`) instead of emitting a block the API rejects.
  Tests in `tests/providers/test_anthropic_typeless_block.py`.
  (4) **Tool-call id dedup on the non-streaming parse paths** (`3ca82ea8`) — `OpenAICompatProvider`'s
  streaming path already deduped reused tool_call ids (Zhipu/GLM reuse one id for parallel calls), but
  both non-stream `_parse` paths (dict-mapping and SDK-object) minted `ToolCallRequest`s straight from
  the upstream id, so a reused id produced ambiguous tool-result pairing. Both now run the same
  seen-id reassignment as the streaming path. Tests in `tests/providers/test_nonstream_tool_id_dedup.py`.
  (5) **Degenerate (nameless) tool calls dropped before persistence** (`8248d075`, portable core only)
  — a tool call with `name=None`/`""` cannot execute and, once saved, bricks the session on replay
  (Anthropic 400 "tool_use.name: Input should be a valid string") — the same session-bricking class
  as the duplicate-tool_use-id fix. Added `ToolCallRequest.has_valid_name()`; `AgentRunner` now filters
  invalid-name calls out of `response.tool_calls` (warning once) before they are persisted/executed, and
  `format_tool_hints` skips them instead of raising `AttributeError`. nanobot's bulk
  `context_governance.py` (+113) / `runner.py` (+97) governance machinery is nanobot-specific and **not
  ported**. Tests in `tests/agent/test_malformed_tool_call.py`.
  Larger deltas reviewed and **not ported** this pass: `2a9e288d` + `fbf96a35` + `5281e672` +
  `dbb53109` + `bfb42466` (replace the WhatsApp bridge with the Python `neonize` library + docker
  fallout) is a deliberate **intentional divergence** — hahobot ships and maintains its own TypeScript
  `bridge/` project. `40282e3b` + `dacc6992` + `c8638dee` + `57f0c859` + `5692f7a6` + `8fa9eed6`
  (scale the replay cap with the context window, retire the `maxMessages` setting, `RetentionResult`
  refactor) is nanobot-specific context/retention plumbing that overlaps hahobot's own
  `retain_recent_legal_suffix` / token-capped digest; watchlist. `3460ca3c` (gate microcompaction on
  context pressure) targets nanobot's microcompaction surface hahobot does not mirror; watchlist.
  `9b45fc11` (remove the `[Message Time: …]` replay prefixes) **reverses** the surface hahobot just
  added via `get_history(..., include_timestamps=True)` — hahobot's variant is opt-in and read-only,
  so this is watchlisted pending evidence the anchors hurt rather than help. `67ce6822` (deliver MCP
  tool image content as artifacts) is an MCP media feature; watchlist. `66fc5442` (include `_stream_id`
  in stream-delta coalescing key) sits in nanobot's `channels/manager.py` WebUI-stream path; watchlist.
  `e5dbb15c` (guard cron public APIs against an unavailable store), `194e9d5f` / `5005bca3` (WebUI
  reconnect), `8df10020` (WebUI minimap), and the docker/ci/docs commits are WebUI/housekeeping —
  intentional divergence / out of scope.
- `GenericAgent` (`2026-06-30` pass): re-checked against upstream `main` through `b1e173dc`
  (`2026-06-28`); 7 commits since `d2b24f76`. The bulk is the new **ultraplan** orchestrator
  (`eedc5e4f` phase/parallel/pipeline + phase-tree HTML monitor, `bcda2cef` `ga_httpapp` +
  `ultraplan_sop` whitelist, `18b4a791` loop controller / service discovery, `5b5a3e4b` httpapp output
  auth, `313e06d2` `--history` arg + in-memory intervene/keyinfo injection + `export_history`) plus
  `c25ea7c1` cap parallel `max_workers` to 3 and `b1e173dc` a turn-end summary fallback fix. ultraplan
  is GenericAgent's own multi-agent orchestration layer; it maps onto hahobot's existing
  `spawn(mode=...)` / subagent surface and the workflow tooling, and the `max_workers` cap overlaps the
  long-watchlisted `maxConcurrentSubagents` item. No portable contract-stable runtime/memory fix this
  pass.
- `claude-mem` (`2026-06-30` pass): re-checked against upstream `main` through `2648d37d`
  (`2026-06-29`, v13.9.1); work since `16b2c72d` is `348d9ee4` scope-memories-by-platform-source
  (recovery), `8d80ca4b` load Codex startup context through MCP, `c348d954` SDK job-terminal /
  chroma-flag fixes, `ad4bd6f7` observer prose/quota guards, and telemetry/version housekeeping — all
  Node worker / Claude-Code-Codex hook-layer / Chroma-backend internals. Intentional divergences for
  hahobot's file-first, zero-dependency memory model; nothing to adopt.
- `nocturne_memory` (`2026-06-30` pass): re-checked against upstream `main`; the only new commit since
  `beee74a3` is `15930e09` (`2026-06-26`, update `heartbeat_engine.py`) — an IDE-integration heartbeat
  surface on the graph-DB/separate-service backend hahobot rejects as intentional divergence. Nothing
  to adopt.
- `jiuwenswarm` (`2026-06-30` pass): atomgit remains a client-rendered SPA with no public commit API,
  so commit-level diffing is unavailable (as in prior passes). The Huawei Xiaoyi A2A WebSocket channel
  (`channels.xiaoyi`) remains the ported surface; no new portable idea this pass.
- `nanobot` (`2026-06-26` pass): re-checked against upstream `main` through `06d5495b`
  (`2026-06-25`); 75 commits since `e3c9aff4`, the bulk WebUI churn, provider/channel breadth, and a
  thinking-tag-normalization cluster (intentional divergence / watchlist). **Two contract-stable
  fixes ported this pass:**
  (1) **Anthropic duplicate `tool_use` id drop** (`6689e2d3`, first layer) — the Anthropic Messages
  API 400s ("tool_use ids must be unique") when one assistant turn carries two `tool_use` blocks
  sharing an id. A mis-assembled stream can surface the same block twice; persisting it verbatim
  re-sends the malformed turn on every subsequent request and permanently bricks the session (the
  agent silently stops replying). `anthropic_provider._parse_response` now drops the duplicate (keeps
  the first, warns) via a `seen_tool_ids` set as the response enters hahobot, so corruption is never
  persisted. Both `chat()` and `chat_stream()` funnel through `_parse_response` (the stream resolves
  to a final message first), so this one guard covers both paths. This is a genuine gap: hahobot's
  existing charset-level `_sanitize_tool_id` does not drop an identical *valid* id, and its
  duplicate-dedupe logic lived only in the openai-compat provider path, not the Anthropic provider.
  nanobot's second runner-persistence layer was not needed — hahobot persists from the already-deduped
  `LLMResponse`. Tests in `tests/providers/test_anthropic_duplicate_tool_id.py`.
  (2) **Dream legacy `cron` preserved on config save** (`319791cd`) — `DreamConfig.cron` used
  `exclude=True`, so it was always stripped from `model_dump`. hahobot's `save_config()` (loader.py)
  and admin saves re-dump the model, so an operator-set legacy cron was silently dropped on the next
  write (legacy-migration copy, admin save). Changed to `exclude_if=(value is None)` (pydantic 2.12
  supports it) so a configured cron survives the round-trip while default configs stay clean. The
  pre-existing `test_dream_config_dump_*` test that asserted a set cron was hidden was inverted to
  the new contract, plus a round-trip regression test.
  Larger deltas reviewed and **not ported** this pass: `6c880a66` + `f7b027a2` + `34f776b4`
  (fast-forward the dream cursor at startup when Dream is disabled, to stop unbounded prompt history
  injection) is **not applicable** — hahobot has no `dream.enabled` flag (Dream is always-on,
  registered unconditionally in `serve.py`), so the cursor always advances on schedule, and the
  recent-history digest is already double-capped (`_MAX_RECENT_HISTORY` entries + `_MAX_HISTORY_TOKENS`),
  so the unbounded-growth vector the fix targets does not exist. `246ea8ef` + `03302c75` + `42aa37cf`
  (gate MCP resource/prompt registration behind `enabledTools`, since they have no name filter) is
  **not applicable** — hahobot never registers MCP resources/prompts at connect time (the
  `MCPResourceWrapper` / `MCPPromptWrapper` classes exist but are unused in `connect_mcp_servers`), so
  there is no unfiltered-capability leak to close. `c66a0217` (pass `proxy` to the `ddgs` `DDGS`
  client) is **not applicable** — hahobot's `_search_duckduckgo` does not use the `ddgs` library; it
  implements DDG search directly through `httpx.AsyncClient(proxy=self.proxy)`, which already honors
  the configured proxy. `fbaa8511` (close MCP stdio transports from the agent task, wrapping the run
  loop in try/finally for anyio same-task teardown) is **watchlisted, not ported** — hahobot's
  `dispatch_runtime.run()` connects MCP in a *background* task (`schedule_background`) with a separate
  stack and reconnect coordinator, a materially different teardown architecture; porting an anyio
  task-affinity fix without reproducing the exact cross-task close failure risks regressions.
  `de4009ef` (exclude WebUI-archived session keys from heartbeat target selection + fallback session
  timestamps) is WebUI-archive-coupled (`read_webui_sidebar_state` / `archived_keys`), a surface
  hahobot does not have; watchlist. The remaining deltas are provider/channel/search breadth — same
  add-only-with-demand stance as prior passes: `ceae6d7b`+cluster (custom-provider `thinking_style`
  config), `523bb928`+`35bd1be1`+`98dd883c`+`1e229323`+`a584ffe9` (thinking-tag normalization in
  reasoning output), `44817b75`+`f9afc938` (Kimi Coding provider), `ddad6c5a` (OpenCode Zen/Go
  providers), `28c8c89a` (Xiaomi MiMo WebM→WAV transcription), `638af123` (DingTalk richText +
  timeout), `851a0ff5` (configurable subagent `fail_on_tool_error`), `9354b80a`+`78998572` (Keenable
  in onboard wizard — same Keenable-search watchlist), `c930aa37`+`e9289960`+`160cec23` (Telegram
  rich-messages opt-in), and `d481d5fb`+`d7f868b8` (pairing-store sender-id coercion). `0db9fbe2`
  (default context window 200k) is a config-default flip hahobot keeps at its own default; watchlist.
  The WebUI / gateway-lifecycle / docs commits are out-of-scope housekeeping (intentional divergence).
- `GenericAgent` (`2026-06-26` pass): re-checked against upstream `main` through `d2b24f76`
  (`2026-06-26`); 6 commits since `c85b59e0`. `92218901` + `70792af9` import a desktop client/bridge
  from a downstream fork (desktop — divergence), `769af50a` + `de27ccc0` revert the v2 worldline
  checkpoint-tree integration (TUI — already a divergence here), `889859d8` is a WeChat-QR doc bump,
  and `d2b24f76` adds a `--func` pure-function subagent mode + background-launch merge (GenericAgent's
  CLI subagent architecture, evaluated against hahobot's existing `spawn(mode=...)` surface — no
  portable runtime/memory idea). Nothing to adopt this pass.
- `claude-mem` (`2026-06-26` pass): re-checked against upstream `main` through `16b2c72d`
  (`2026-06-24`, v13.8.1); 2 commits since `87e4836a` — `16b2c72d` repairs Codex startup hooks / a
  stale MCP config (Claude-Code/Codex hook-layer internals) and `3fe0725a` a version bump. Both are
  intentional divergences for hahobot's file-first, zero-dependency memory model; nothing to adopt.
- `nocturne_memory` (`2026-06-26` pass): re-checked against upstream `main`; `beee74a3`
  (`2026-06-15`) is still `HEAD` — no new commits since the last pass.
- `jiuwenswarm` (`2026-06-26` pass): atomgit remains a client-rendered SPA with no public commit
  API, so commit-level diffing is unavailable (as in prior passes). The Huawei Xiaoyi A2A WebSocket
  channel (`channels.xiaoyi`) remains the ported surface; no new portable idea this pass.
- `nanobot` (`2026-06-22` pass): re-checked against upstream `main` through `e3c9aff4`
  (`2026-06-22`); ~60 commits since `a1a62783`, the bulk a quick-start / onboarding-wizard rework
  (`fc7971b3` → `e3c9aff4`, including `e3c9aff4` gateway background/service controls) plus WebUI
  churn (intentional divergence). **One contract-stable fix ported this pass:**
  (1) **History cursor stays monotonic + non-negative** (`be058c09` + `a81c5e70`) — builds directly
  on the `f85101f0` malformed-history port. `MemoryStore._next_cursor` trusted the `.cursor` sidecar
  blindly: a value that *lags* behind history.jsonl (truncation, an external writer that appended
  higher cursors without updating the sidecar) re-allocated an already-used cursor, so
  `read_unprocessed_history`'s `cursor > since` filter would skip or re-process entries through dream /
  consolidation; a negative sidecar value (`-7` → `-6`) or a malformed JSONL tail line (raw
  `last["cursor"]` → `KeyError`) were also unguarded. `_next_cursor` now takes
  `max(.cursor counter, history tail / max history cursor) + 1` through new `_valid_cursor`
  (non-negative int, rejects bool) and `_read_cursor_counter` helpers, and `_valid_history_payload`
  now rejects negative cursors too so the non-negative invariant holds across every read path. Tests
  in `tests/agent/test_memory_store.py` (`test_next_cursor_*`, `test_read_entries_drops_negative_cursor`).
  Larger deltas reviewed and **not ported** this pass: `d7abf391` (set an explicit `httpx.Timeout`
  on the streamableHttp transport instead of `timeout=None`) is **not applicable** — hahobot
  deliberately runs the MCP HTTP client with `timeout=None` (documented at the call site) because the
  outer tool-call timeout (`_tool_timeout`) and the owner task's `asyncio.timeout(connect_timeout)`
  already bound every MCP call/connect, so adopting the upstream httpx-level timeout would just
  re-introduce the inner preemption hahobot removed on purpose; intentional divergence. `33638417`
  (delete_session also
  unlinks the legacy `~/.nanobot/sessions/` path to prevent history revival) is **not applicable** —
  hahobot's `SessionManager` exposes no session-delete path at all (it only migrates legacy files on
  load), so there is nothing to leak. `f9511049` + `bbd7bbd7` (ignore malformed / shape-variant MCP
  progress notifications) is robustness against a custom progress handler hahobot does not register;
  watchlist. `a5768a4e` (reject unknown builtin tool parameters via `additionalProperties: false`)
  is a behavior change layered on nanobot's `ObjectSchema` / `validate_json_schema_value` registry,
  which hahobot's tool layer does not mirror; watchlist. `0bb1b0b3` + `345ef805` + `b6a9a972`
  (contextvars per-call SDK hooks to fix a concurrent `run()` race) is SDK-facade concurrency churn
  for nanobot's run-hook surface; watchlist. `7275a81e` + `98916a31` (cache tool schema token
  estimates) is a token-counting perf optimization; watchlist. `e9494c1d` + `a8c65b50` + `85036bac`
  (Telegram Bot API 10.1 `sendRichMessage` + fallback latch) is channel-feature breadth; watchlist.
  `74daa81a` + `d30f3d46` + `5feb6f48` (Keenable search without an API key) is the same Keenable
  search-provider breadth already watchlisted last pass. `9ed3905a` (non-descriptive placeholder
  when stripping images) overlaps hahobot's own direct-API image-placeholder contract; watchlist.
  `215379ac` + `dd4d410c` (Feishu table-card extraction), `99e158c0` (WhatsApp LID→phone seeding),
  and `adb737b6`/`44f7bbae` (OpenAI reference-image home expansion) are channel/provider breadth;
  watchlist. The quick-start/onboarding-wizard cluster and WebUI commits are out-of-scope
  housekeeping (intentional divergence).
- `GenericAgent` (`2026-06-22` pass): re-checked against upstream `main` through `c85b59e0`
  (`2026-06-20`). Deltas are `c85b59e0` generic `extra_sys_prompts` slot replacing a hardcoded
  commit-signature module (GenericAgent-internal prompt architecture), `942bd315`/`be063e13`-family
  `ljqCtrl` desktop/AX helpers (divergence), `b5a30f19` + `debf04cf` loop-mode + idle auto-action in
  `stapp` (autonomous-loop framing — intentional divergence), `2057d86a` cleanup-SOP wording, and
  `3dcca653`/`53b48aea` summary/log-field polish. No new portable runtime/memory idea this pass.
- `claude-mem` (`2026-06-22` pass): re-checked against upstream `main` through `87e4836a`
  (`2026-06-21`, v13.8.0). New work since `aafbb3a2` is a PostHog telemetry overhaul (`580621c9`
  per-session rollups + `ebe61330` observation-volume carry), the `edc5cf7d` "Ponytail audit"
  (−10.4k lines, worker-restart hardening — Node worker internals), and `87e4836a` a "what-the"
  Claude Code skill for plain-English breakdowns (Claude-Code hook-layer skill, not a hahobot
  runtime surface). Anonymous analytics and Node worker machinery remain intentional divergences for
  hahobot's file-first, zero-dependency memory model; nothing to adopt.
- `nocturne_memory` (`2026-06-22` pass): re-checked against upstream `main`; `beee74a3`
  (`2026-06-15`) is still `HEAD` — no new commits since the last pass.
- `jiuwenswarm` (`2026-06-22` pass): atomgit remains a client-rendered SPA with no public commit
  API, so commit-level diffing is unavailable (as in prior passes). The Huawei Xiaoyi A2A WebSocket
  channel (`channels.xiaoyi`) remains the ported surface; no new portable idea this pass.
- `nanobot` (`2026-06-18` pass): re-checked against upstream `main` through `a1a62783`
  (`2026-06-17`); ~65 commits since `3ce0cd97`, the bulk WebUI automation-management-view churn
  (intentional divergence). **Three contract-stable fixes ported this pass:**
  (1) **Anthropic tool_use/tool_result ID sanitization** (`4d7c2074` + `bdf21c93`) — the Anthropic
  Messages API 400s ("String should match pattern") on tool IDs not matching `^[a-zA-Z0-9_-]+$`,
  and IDs from other providers or restored multi-turn sessions can carry pipes/dots.
  `anthropic_provider` gained `_sanitize_tool_id` (collision-resistant: invalid IDs get a
  `sha1[:8]` suffix so two distinct bad IDs cannot collapse onto the same value and orphan the
  `tool_use`/`tool_result` pairing), applied at both wire-format conversion points
  (`_tool_result_block` `tool_use_id`, `_assistant_blocks` `tool_use` id). hahobot's existing
  `_sanitize_messages` id-normalization runs earlier in the pipeline, but applying the coercion at
  the Anthropic conversion boundary is the correct defense-in-depth spot (independent of upstream
  normalization, covers restored sessions). Tests in `tests/providers/test_anthropic_tool_id_sanitize.py`.
  (2) **Stream-idle timeout config validation** (`846410f9`) — `LLMProvider._stream_idle_timeout_s`
  parsed the float but trusted it blindly, so `HAHOBOT_STREAM_IDLE_TIMEOUT_S=0` (or negative) would
  make httpx time out the stream immediately and an absurd value defeated the idle guard entirely.
  It now falls back to the default on non-positive / non-numeric input and clamps anything above
  `3600`, warning once. Adapted to hahobot's native env var (no `NANOBOT_*` fallback — this is not a
  rename-transition knob). Tests in `tests/providers/test_stream_idle_timeout_config.py`.
  (3) **Recent-history digest capped by tokens, not characters** (`973a5ee5`) — `context.py`'s
  recent-history system-prompt section was capped at `_MAX_HISTORY_CHARS = 32_000`. Characters are a
  poor token proxy: ~32k English chars ≈ 8k tokens, but the same char count of CJK / code is several
  times that, so the section could blow well past its intended size — directly relevant for hahobot's
  default-Chinese users. A new `truncate_text_to_tokens()` helper (reusing the shared `cl100k_base`
  encoder, with a char-based fallback when the approximate encoder cannot round-trip `decode`) now
  caps the digest at `_MAX_HISTORY_TOKENS = 8_000`. Tests in `tests/utils/test_truncate_tokens.py`.
  Larger deltas reviewed and **not ported** this pass: `d75f8043` + `7bec0f6e` (don't re-persist the
  user turn on the API empty-response retry via `persist_user_message=False`) — hahobot's
  `serve` does call `process_direct` twice on an empty body, so the duplicate-user-turn exposure is
  real, but (a) hahobot already ships provider-level empty-response retry+failover (the GenericAgent
  `34d98955` port), so the API-level retry rarely fires, and (b) the fix needs `persist_user_message`
  threaded through hahobot's decomposed `process_direct` → `_process_message` → persistence path;
  **watchlisted** pending that plumbing. `4c5e3401` (enable idle auto-compact by default) is a config
  default flip — hahobot keeps `idleCompactAfterMinutes` opt-in; watchlist. `0023f6d9` + `72b8fc80`
  (drop custom cloud httpx client, disable proxy for local endpoints / respect env proxy for cloud)
  is the same family as the long-standing **Local/LAN provider transport** watchlist row; still
  watchlisted (hahobot's local-endpoint error reporting is strong, transport-pooling policy unchanged).
  `a630a789` + cluster (Keenable search provider), `d5f5eb43` (first-class Mistral — hahobot already
  ships a Mistral provider via openai-compat; the dedicated-provider upgrade is watchlist breadth),
  `25a55fe1` (Kimi K2.7 thinking), and `51bd3337` (bridge blue-tick read receipts) are
  provider/channel/search breadth — same add-only-with-demand stance as the existing transcription/
  search-provider watchlist. `15f218e9` + `515e418e` + `42ce2946` + `3f41605d` (exact-file
  filesystem write-allowlist hardening for Dream memory writes) is a nanobot-specific filesystem-tool
  allowlist surface hahobot does not mirror (hahobot centralizes write scoping in its own tool-policy
  layer); reviewed, no portable gap, watchlist. `fc635377` + `09962895` (replay/avoid older long
  turns, preserve user turns in replay) are the same auto-compact/replay family as the documented
  `retain_recent_legal_suffix` intentional divergence. The automation-management WebUI cluster,
  installer, and docs commits are out-of-scope housekeeping.
- `GenericAgent` (`2026-06-18` pass): re-checked against upstream `main` through `12655687`
  (`2026-06-18`). Deltas are `12655687` worldline checkpoint-tree rewind for TUI v2 (TUI feature,
  divergence), `f8ecfdbf` `/update` reconciles the working tree (overlaps hahobot's `/update`
  clean-worktree precheck + `git pull --ff-only`; the working-tree-reconcile idea is watchlisted
  against the existing `/update` surface), `37a58c0d` `/continue` preserve session workspace
  (overlaps hahobot's `--continue`/`--pick-session` resume, already covered), `650d0c5e` Codex
  metadata on Responses requests (minor request-shape breadth — watchlist), `3a6380ff` MiniMax M3
  default bump, and `be063e13` macOS AX crop helper (desktop, divergence). No new portable
  runtime/memory idea this pass.
- `claude-mem` (`2026-06-18` pass): re-checked against upstream `main` through `aafbb3a2`
  (`2026-06-17`, v13.6.2). All new work since `b7479f81` is opt-in telemetry (`11eb9a1b` 5-min
  PostHog rollup buffering), CI automation (`b1dfe1fd` auto-close tracked issues), and
  changelog/version/version-bump-handoff housekeeping. Anonymous analytics remains an intentional
  divergence for hahobot's file-first, zero-dependency memory model; nothing to adopt.
- `nocturne_memory` (`2026-06-18` pass): re-checked against upstream `main`; `beee74a3`
  (`2026-06-15`, the prior boundary) is still `HEAD` — no new commits since the last pass.
- `jiuwenswarm` (`2026-06-18` pass): atomgit remains a client-rendered SPA with no public commit
  API, so commit-level diffing is unavailable (as in prior passes). The Huawei Xiaoyi A2A WebSocket
  channel (`channels.xiaoyi`) remains the ported surface; no new portable idea this pass.
- `nanobot` (`2026-06-16` pass): re-checked against upstream `main` through `3ce0cd97`
  (`2026-06-15`); ~70 commits since `ffae1dca`, the bulk WebUI mobile-composer / cron-session
  WebUI churn (intentional divergence). **Three contract-stable fixes ported this pass:**
  (1) **Anthropic `omit_temperature` widened** (`29d71868`) — the temperature-suppression guard
  in `anthropic_provider._build_kwargs` was hardcoded to `"opus-4-7" in model_name`, so the API
  rejected `temperature` with a 400 on hahobot's own default `opus-4-8` (and `fable`). It now
  lowercases `model_name` and matches `("opus-4-7", "opus-4-8", "fable")`. Tests added to
  `tests/providers/test_anthropic_thinking.py` (opus-4-8 / fable across no-thinking + thinking
  paths, a mixed-case match, and a negative test that ordinary models still send temperature).
  (2) **Real LLM usage forwarded on the direct API path** (`9814a3b9`) — `hahobot serve`'s
  `_chat_completion_response` hardcoded `prompt_tokens`/`completion_tokens`/`total_tokens` to `0`.
  hahobot already tracks `AgentLoop._last_usage` (set by `run_runtime` after every run), so the
  helper now takes an optional `usage` dict (deriving `total_tokens` when the provider omits it)
  and the handler passes `getattr(agent_loop, "_last_usage", None)`. The streaming contract stays
  unchanged (hahobot `serve` is intentionally non-streaming). Tests in `tests/test_openai_api.py`;
  the MagicMock test agents gained `_last_usage = {}` so JSON serialization stays clean.
  (3) **Malformed history entries dropped** (`f85101f0`) — `MemoryStore._read_entries` skipped
  JSON-decode errors but not entries that parse as JSON with a malformed *shape*, and
  `read_unprocessed_history` accesses `e["cursor"]` directly, so a shape-bad external write could
  crash history slicing / dream / consolidation. `_read_entries` now drops entries failing a new
  `_valid_history_payload` (int cursor, str timestamp, str content) and warns once. Tests in
  `tests/agent/test_memory_store.py`.
  Larger deltas reviewed and **not ported** this pass: `3ce0cd97` (keep auto-compact suffix on user
  turn) + `0863e6e5` (summarize full session tail during idle compaction) are the same family as the
  long-documented `retain_recent_legal_suffix` intentional divergence — hahobot's `autocompact._archive`
  keeps the retained suffix *live* in `session.messages`, so a late correction in the kept suffix is
  never lost (it stays in context and is archived on the next pass), unlike nanobot's non-contiguous
  retention. `ac5e84d4` + `eb25df9b` + `2ebf7e2e` + `33e6da14` (save-boundary overshoot orphaning
  tool results) are watchlisted: hahobot already sanitizes assistant/tool-result pairing and
  tool-call ids on the outbound path. `a326ba40` + the large cron-session-binding cluster bind
  scheduled automations to origin sessions through the WebUI automations panel — feature-level and
  WebUI-coupled, overlapping hahobot's existing proactive-delivery session continuity; intentional
  divergence / watchlist. `a54e56c6` (ignore empty injected payloads in `runner._drain_injections`)
  is **not applicable** — hahobot has no `_drain_injections` mid-turn injection path; subagent
  follow-ups land through session-history persistence instead. `cb2620c8` (stop Codex image SSE read
  after `response.completed`) is **not applicable** — hahobot ships no Codex image-generation SSE
  path (`image_gen` has its own contract). `df0f9f4d` + `44ce220a` + `fbbb09e9` (`tools.file.enable`
  toggle for built-in filesystem tools + subagent toggle) is config-feature breadth — hahobot already
  centralizes tool enable/disable in its own policy layer; watchlist. `2d9260cb` (Slack
  `groupRequireMention`) is channel breadth (watchlist). `e9e1489c` + the named-custom-provider
  cluster (multiple custom OpenAI-compatible providers, WebUI settings) is provider/WebUI breadth
  (watchlist). `e36c43c9` (CLI `bot_icon` banner) is cosmetic and skipped.
- `GenericAgent` (`2026-06-16` pass): re-checked against upstream `main` through `31a8c4b5`
  (`2026-06-16`). Deltas are TUI v2/v3 polish (`4572854b` workspace project mode + `@`-file-reference
  completion, `e38f2331`/`a6c712b1` plan-card/tool-display cards, `aa93782a` CJK table copy),
  desktop-pet v2 / macOS AX accessibility (`8ca5a869` + `7b20f659`), wechat headless-login and QR
  churn, conductor/supervisor SOP updates, and `ae7b028f` `/continue` default in-place restore +
  per-session lock (copy-on-conflict). The `/continue` change overlaps hahobot's existing
  `hahobot agent --continue` / `--pick-session` session-resume surface; no new portable runtime/memory
  idea this pass (the TUI/desktop/macOS-AX churn is outside hahobot's scope).
- `claude-mem` (`2026-06-16` pass): re-checked against upstream `main` through `b7479f81`
  (`2026-06-15`, v13.6.1). All new work since `9586df67` is **opt-in telemetry** (`ccd907dc` +
  `a600b89d` PostHog historical backfill / anonymized daily rollups / inferred install date) plus
  `608611b6` stale-Claude-CLI observation guard and `c0b96288` worker-restart single-source-of-truth
  — Node worker-lifecycle internals. Anonymous analytics and the Node worker machinery are intentional
  divergences for hahobot's file-first, zero-dependency memory model; nothing to adopt.
- `nocturne_memory` (`2026-06-16` pass): re-checked against upstream `main` through `beee74a3`
  (`2026-06-15`). Deltas (`09b5e26f` PostgreSQL connection pool, `4ac6e449` Pydantic-annotated
  `create_memory`, `e17db589` non-negative priority validation, `beee74a3` SSE lifespan) all sit on
  the graph-DB / separate-service backend hahobot rejects as intentional divergence. The non-negative
  priority validation is schema-specific to nocturne's memory model; no new file-first idea to adopt.
- `jiuwenswarm` (`2026-06-16` pass): atomgit remains a client-rendered SPA with no public commit API,
  so commit-level diffing is unavailable (as in prior passes). The Huawei Xiaoyi A2A WebSocket channel
  (`channels.xiaoyi`) remains the ported surface; no new portable idea identified this pass.
- `nanobot` (`2026-06-12` pass): re-checked against upstream `main` through `ffae1dca`
  (`2026-06-10`); the new deltas since `1b5f5b94` are the Telegram fenced-code-block split cluster,
  one transcription-provider addition, and WebUI churn. One contract-stable fix ported this pass:
  the **Telegram fenced-code-block-aware outbound split** (`131446fa` + `a5a816ab` + `ffae1dca`,
  *adapted, scoped*). hahobot split long outbound markdown with the generic
  `split_message(text, TELEGRAM_MAX_MESSAGE_LEN)` at both the `send()` and stream-end edit paths,
  then rendered each chunk to Telegram HTML separately. A split landing inside a ```` ``` ```` fenced
  block left an unbalanced fence, so `_markdown_to_telegram_html`'s
  `re.sub(r"```[\w]*\n?([\s\S]*?)```", ...)` no longer matched and the code block rendered corrupted.
  A new module-level `_split_telegram_markdown(content, max_len)` (ported near-verbatim from nanobot)
  re-balances fences across chunks — closing ```` ``` ```` at a chunk boundary and re-opening with the
  original fence line in the next chunk — and now backs both outbound split sites. The generic
  `hahobot/utils/helpers.split_message` stays unchanged (still shared with Discord), and the
  now-unused telegram.py import was dropped. Tests in `tests/test_telegram_markdown_split.py`.
  nanobot's secondary `_split_telegram_markdown_html` (re-split so the *rendered* HTML fits the true
  4096 limit, `ffae1dca`) was reviewed but **not ported**: hahobot renders per-chunk in `_send_text`
  / the stream-end edit rather than pre-rendering one HTML blob, so an over-4096 chunk already
  degrades to the existing plain-text `_send_text` fallback instead of hard-failing; adopting the
  HTML-length re-split would mean restructuring the per-chunk render path, so it is watchlisted.
  Other deltas reviewed and watchlisted/skipped: `9ed638ad` + `b8a4ceb3` add **SiliconFlow** as a
  transcription provider (provider/transcription breadth — same stance as the existing
  AssemblyAI/MiMo/OpenRouter STT watchlist: add only with real demand plus schema/docs/admin wiring);
  the remaining `b8a4ceb3`/`e168bb27`/`999552b9`/`1f5ecf36`/`9d…` commits are WebUI
  segmented-transcript-store / session-index / hover-inset churn (intentional WebUI divergence).
- `GenericAgent` (`2026-06-12` pass): re-checked against upstream `main` through `260027c9`
  (`2026-06-11`). Deltas are TUI/Codex polish (`a6c712b1` tool-display cards + runtime `/model`
  and `/effort` switching, `260027c9` Codex native UA), `5e42bf3c` goal_mode continuation-prompt
  strengthening (autonomous-loop framing — intentional divergence), `eae6d1f3` pid-keyed
  project-mode anchor (extends the `19875716` project-mode plugin already covered last pass), and
  `34d98955` `llmcore` empty-response failover (treat an empty streamed response as a transient
  `ConnectionError` so the retry/mixin-failover path engages). That idea lives in GenericAgent's
  monolithic single-file `llmcore.py`, but the underlying gap was real in hahobot too — a successful
  but empty provider body (`finish_reason="stop"`, no content) was neither retried (the
  `_run_with_retry` loop only retries `finish_reason == "error"`) nor failed over (the pool only
  fails over on error), so it surfaced straight to the user as `empty_final_response`. **Ported this
  pass, adapted**: a shared `LLMProvider._is_blank_retryable_response` classifier (guarded against
  deliberate empties — `content_filter` / `length` / `tool_calls` / responses carrying reasoning)
  now drives a bounded empty-retry in `_run_with_retry` (up to `len(_CHAT_RETRY_DELAYS)` attempts,
  then the blank response is returned unchanged so `empty_final_response` UX is preserved) plus
  blank-as-failover in `ProviderPoolProvider._dispatch`. Tests in
  `tests/test_empty_response_retry.py`.
- `claude-mem` (`2026-06-12` pass): re-checked against upstream `main` through `9586df67`
  (`2026-06-11`, v13.5.6). All new work since `da703300` is **opt-in telemetry** (`384d3289`
  real token/cost/model data + install-state snapshot, `245c9b4e` ingest-side GeoIP, `4ce51efd`
  Plan 14 reliability signals — retrieval quality / compression trust / worker lifecycle / hook
  failures) plus `c0b96288` worker-restart internals and changelog/version bumps. Anonymous
  analytics and the Node worker-restart machinery are intentional divergences for hahobot's
  file-first, zero-dependency memory model; nothing to adopt.
- `nocturne_memory` (`2026-06-12` pass): re-checked against upstream `main` through `09b5e26f`
  (`2026-06-11`). Only delta since `a3d8b9ea` is `09b5e26f` PostgreSQL connection-pool
  configuration — graph-DB/separate-service backend hahobot already rejects as intentional
  divergence. No new file-first idea to adopt.
- `jiuwenswarm` (`2026-06-12` pass): atomgit is a client-rendered SPA with no public commit API,
  so `WebFetch` against the commits page returns no server-side commit history (as in prior passes,
  commit-level diffing is not available here). The Huawei Xiaoyi A2A WebSocket channel
  (`channels.xiaoyi`) remains the ported surface; no new portable idea identified this pass.
- `nanobot` (`2026-06-10` pass): re-checked against upstream `main` through `1b5f5b94`
  (`2026-06-10`); 51 commits since the last pass, the bulk WebUI fork-history / desktop-shell
  churn (intentional divergence). Three contract-stable items ported this pass: (1) the
  **MCP redirect-SSRF guard** (`ed0aeb1e`, *adapted, not mirrored*) — nanobot blocks any MCP HTTP
  URL that resolves to a private/internal address, *including the configured one*; that is wrong
  for hahobot because MCP server URLs are operator-configured in `config.json` and local servers
  (`http://127.0.0.1:3211/mcp` — hahobot's own README HTTP example) are the common case. Instead,
  both the SSE and streamableHttp httpx clients carry a host-scoped request `event_hooks` validator
  (`_make_mcp_redirect_validator(cfg.url)`) that trusts the configured host (incl. loopback/LAN) and
  rejects only a redirect to a *different* host resolving to a private/internal address
  (`validate_resolved_url`), closing the "configured-public server redirects to cloud metadata"
  vector without breaking local MCP. Tests in `tests/agent/test_mcp_ssrf.py`. (2) **Empty-string
  `reasoning_content` preservation**
  (`05de864f`) — `openai_compat_provider._parse` used truthiness checks (`not reasoning_content`)
  that coerced an explicit `""` (DeepSeek "no reasoning occurred") to `None`, dropping the key so
  strict providers reject the next request; the dict and SDK-object paths now use `is None`
  identity checks. Tests added to `tests/providers/test_reasoning_content.py`. (3) the nocturne
  **SQLite concurrency pragmas** (see below). Larger items reviewed and watchlisted/deferred:
  `0a396aa6` tool-call validation strictness (registry refactor + suggestions + "track only
  successful tool executions" — behavior change, hahobot's registry differs); `c574b028` +
  `894811db` Feishu word-boundary mention replacement + leading-bot-mention strip before command
  routing (channel-specific, untestable offline here); `ec5460d2` + `4369eb20` + `6de8d7f5` email
  IMAP MOVE / UID-expunge / `postActionExpunge` post-action handling; `28f3a20d` `extra_query` for
  OpenAI-compatible providers; `f3eb2aa0` AssemblyAI + `c20ecc52` Xiaomi MiMo ASR + `0eb3010e`
  configurable STT model / OpenRouter + `9c812803` shared voice-input (transcription/provider
  breadth); `748b28da` custom image-generation provider; `57fa37dc` SDK MCP-teardown; `3da68ac7`
  Weixin/Telegram DM pairing. WebUI fork-history, desktop-shell, and TeX-render commits are skipped
  as out-of-scope. See the borrow-candidates section below for the per-item tiering.
- `claude-mem` (`2026-06-10` pass): re-checked against upstream `main` through `da703300`
  (`2026-06-10`, v13.5.2). All new work since `8463689` is **opt-in usage telemetry**
  (`4bdea1e2` person profiles, `217e2809`/`be43fd18` deep instrumentation of observation types /
  token economics / compression metrics, `f1e84814` install-funnel platform capture) plus
  changelog/version bumps. No memory-architecture change and no new bundled skill. Anonymous
  analytics is an intentional divergence for hahobot's file-first, zero-dependency memory model;
  nothing to adopt.
- `nocturne_memory` (`2026-06-10` pass): re-checked against upstream `main` through `a3d8b9ea`
  (`2026-06-09`). One portable write-safety idea adopted: `52b47f4d` (PR #50) enables SQLite
  **WAL journal mode + `busy_timeout` + `synchronous=NORMAL`** to fix lock contention. hahobot's
  two derived FTS caches (`memory_facts_sqlite.py` `facts.sqlite`, `history_sqlite.py`
  `index.sqlite`) opened bare `sqlite3.connect()` with no busy timeout, so the gateway + CLI +
  Dream + `memory index rebuild` could race into "database is locked". Both now route through a
  module-local `_connect()` helper applying the same three pragmas (`timeout=5.0` +
  `busy_timeout=5000`). These remain rebuildable derived caches; markdown stays the source of
  truth. Remaining nocturne deltas (`a3d8b9ea` trusted-sender email classification, domain
  management) sit on the graph-DB/service backend hahobot rejects as intentional divergence.
- `GenericAgent` (`2026-06-10` pass): re-checked against upstream `main` through `19875716`
  (`2026-06-10`). Deltas are TUI v2/v3 polish (clipboard/OSC52, IME composition, pasted-placeholder
  expansion before slash dispatch), a Feishu/lark conductor IM plugin, scheduler dir-exists crash
  guard (`b3659458`), `goal_mode` prompt v2, and `19875716` a "project mode" plugin (cross-session
  project memory via two-layer injection). The project-mode idea overlaps hahobot's existing
  `PROFILE.md` / `INSIGHTS.md` / workspace-memory layering and the Memorix workspace-memory MCP;
  no new portable runtime idea this pass. The pasted-placeholder-before-slash-dispatch fix
  (`0970bd31`) is a TUI-input concern hahobot's CLI does not share.
- `nanobot` (`2026-06-05` pass): re-checked against upstream `main` through `fa423df` /
  `3945453` (`2026-06-04`). This pass ported one small contract-stable durability fix: nanobot
  `0307ee6` + `13178f3` harden the `last_consolidated` offset against corrupt session metadata.
  Local `Session.__post_init__` now resets a non-integer or out-of-range
  `last_consolidated` to `0` so a bad offset can neither crash history slicing nor silently hide
  every message (regression test in `tests/session/test_consolidated_offset_clamp.py`). This pass
  also ported the larger `e9145b7` + `d0eba7c` auto-reconnect for terminated MCP sessions (the
  long-watchlisted "MCP transient reconnect retry" item), originally adapted to hahobot's then-
  shared `AsyncExitStack` + three-wrapper layout: `_is_session_terminated`, a shared `_MCPWrapperBase`
  reconnect gate, a per-server `_MCPServerConnection` coordinator (lock + generation counter for
  single-rebuild-under-concurrency), and a factored-out `_open_session` transport helper, with
  tests in `tests/agent/test_mcp_reconnect.py`. The connection lifetime was later superseded by the
  same-task `_MCPConnectionOwner` design recorded in the 2026-07-15 audit; the reconnect markers,
  wrapper gate, lock, and generation semantics remain. This pass also investigated the session-archive
  durability cluster `72fb642e` (prevent duplicate archive + message loss), `baffd6ef` (correct
  `last_consolidated` tracking), `0e370241` (archive actual idle-compact drops) and found it
  **not applicable** to hahobot: all three nanobot bugs stem from nanobot's *non-contiguous*
  `retain_recent_legal_suffix` retention branch, whereas hahobot's `retain_recent_legal_suffix`
  always keeps a strictly *contiguous suffix* (and drops a contiguous prefix). That makes
  `_split_unconsolidated`'s `tail[:cut]` exactly the dropped set (no duplicate/loss) and
  `last_consolidated = max(0, lc - dropped)` correct in both the `dropped ≤ lc` and `dropped > lc`
  cases. A guard test `tests/session/test_retain_suffix_partition.py` locks in the contiguous-
  partition invariant so a future refactor toward non-contiguous retention would surface the bug
  here instead of silently losing messages. Other larger
  upstream items reviewed and intentionally watchlisted this pass: `2ea2260` + `8933da1` +
  `3945453` run-level agent hook lifecycle (a hook
  feature, not a fix); `0042f68f` close websocket turns after errors (coupled to nanobot's
  `_runtime_events()`/`turn_completed` event refactor that hahobot does not share);
  `7c38083` QQ C2C pairing-code send; `da0aafcf` DingTalk `group_user_isolation`;
  `ba3fa38` Azure AAD provider auth;
  `d1a94da` two-phase Dream → simple cron refactor; `be2e0172` sustained-goal iteration budget
  (depends on the not-yet-adopted `long_task`/`goal_active_predicate` feature). The
  `a37e58a`+`c2e9064`+`c77ca16`+`6d827ef` `/update` uv-pip fallback was reviewed and found **not
  applicable** (hahobot's `/update` is `uv`-exclusive and ships no CLI Apps installer — see the
  borrow-candidates section). WebUI / event-
  decoupling / docs commits are skipped as out-of-scope housekeeping.
- `GenericAgent` (`2026-06-05` pass): re-checked against upstream `main` through `fb4f24e`
  (`2026-06-04`). Deltas are TUI/run-loop internals (`5d122e2` per-instance print injection / EXIT
  sentinel / checklist poll cap), the `goal_hive` master-duty rewrite (`9d41f42`, autonomous
  scheduler — intentional divergence), plugin `__init__` packaging fixes, and `6f71212` robust
  session-preview for malformed logs. No new portable runtime/memory idea; `6f71212` reinforces the
  existing `fa8d7d62` `_fix_messages` / malformed-log-robustness watchlist item.
- `claude-mem` (`2026-06-05` pass): re-checked against upstream `main` through `8463689`
  (`2026-05-29`, v13.4.0). `d13fc43` adds a configurable OpenAI-compatible base URL (hahobot already
  supports per-provider base URLs), `cf8d361` closes a SQLite handle on schema-repair error paths in
  their TS impl, plus a plan-12 provider/extensibility roadmap doc and CLAUDE.md trimming. No new
  memory architecture change and no new bundled skill beyond the already-tracked `design-is`.
- `nocturne_memory` (`2026-06-05` pass): re-checked against upstream `main` through `a2f3123`
  (`2026-05-31`, v2.5.4). New work is domain-management API/UI, orphan-memory restore/sorting,
  email notifications, and access-log/namespace handling — all on the graph-DB + separate-service
  backend hahobot already rejects as intentional divergence. No new file-first idea to adopt.
- `jiuwenswarm` (`2026-06-05` pass): first entry in this ledger. Repository surveyed at
  https://atomgit.com/openJiuwen/jiuwenswarm (Apache-2.0). The Huawei Xiaoyi A2A WebSocket channel
  was already ported (`channels.xiaoyi`, commit `19b1bbe6`). Remaining ideas (PLAN/AGENT/CODE/TEAM
  mode switching, self-evolving skills, experience-based memory, `jiuwenbox` sandboxed exec,
  multi-instance / distributed Team mode) are recorded in the new "jiuwenswarm Architecture Review"
  section below; none are adopted blind this pass — each maps onto an existing hahobot surface or is
  an intentional divergence. See that section for the per-idea decisions.
- `nanobot`: re-checked against upstream `main` at `ac8bef76` (`2026-05-28`). This pass adopted
  one small contract-stable fix and renamed the streaming-idle env-var to a hahobot-native
  name instead of mirroring upstream. `LLMProvider._stream_idle_timeout_s()` reads
  `HAHOBOT_STREAM_IDLE_TIMEOUT_S` (default 90s), and the Codex provider — which was hardcoded
  to 60s and aborted streams sooner than its peers — now shares the same helper as the
  anthropic and openai_compat providers. The upstream nanobot env var is intentionally not
  honored: this is a fresh hahobot-only field, not a legacy rename-transition like
  `HAHOBOT_PATH_APPEND` / `HAHOBOT_LLM_TIMEOUT_S` (which kept their `NANOBOT_*` fallbacks for
  in-place migration). Larger upstream items
  reviewed and intentionally skipped or watchlisted this pass: `cfabc29f` propagates
  `maxConcurrentSubagents` to `SubagentManager` (hahobot does not yet expose any concurrent-
  subagent cap, so the wiring needs the knob first); `7bbd9c71` + `4f14f980` add sustained-goal
  continuation (`long_task` registers a goal, `goal_active_predicate` keeps the runner looping
  until `complete_goal`) — a real feature, not a fix, needing local design across runner / hook
  / session-lock surfaces; `a4a2c551` adds Telegram webhook mode plus per-session ordered
  reorder-window for incoming updates; `18567daa` is a large Codex transport-error refactor
  (structured status_code / error_type / error_code / should_retry on `_CodexHTTPError`);
  `172ec4d4` updates Kagi's v1 Search API contract — hahobot still does not ship Kagi (search
  provider breadth divergence); `418cb23d` unifies CLI apps and MCP behind a Settings-UI flow
  (WebUI divergence); `179acfe1` is doc-only StepFun Step Plan apiBase note; WebUI ESLint /
  rollup / docs-only commits are skipped as housekeeping.
- `GenericAgent`: re-checked against upstream `main` at `2f0b603b` (`2026-05-28`). One small
  defensive fix is already implicitly covered locally: `0908335c` adds Cloudflare 520-527 to
  the retryable status set; hahobot's `_is_transient_response` retries any `status >= 500` so
  this is effectively already in place. The rest is TUI v2 / v3 polish (slash bundle, /scheduler,
  /resume, shell magic), claude-cli UA / fake-cc tweaks, hive/incubator SOPs, salient-mining
  SOP for L4 memory, /update dual-branch sync, and a `_fix_messages` robustness refactor
  (`fa8d7d62` — defensive `.get`, dedup tool_results, clean orphan tool results from first user
  msg). The TUI/desktop/bridge churn is outside hahobot's scope; `fa8d7d62` and the salient-
  mining SOP go on watchlist for the next memory-write hygiene revisit.
- `claude-mem`: re-checked against upstream `main` at `bd96308a` (`2026-05-21`, post-v13.3.0).
  One new bundled skill since the last audit: `design-is` (Dieter Rams design audits, PR #2483).
  Joins the prior `oh-my-issues` and `weekly-digests` skill-layer watchlist; tracked pending
  operator demand. No memory architecture change.
- `nocturne_memory`: re-checked against upstream `main` at `f1d4a00` (`2026-05-27`). Only
  delta since the last audit is a configurable screenshot-mode env var for the AntiGravity
  heartbeat engine — IDE-integration-specific and outside hahobot's scope. No memory
  architecture change.

## Current Snapshot

| Area | Status | Local State |
| --- | --- | --- |
| Tool/runtime policy | `synced` | Runtime tool enable/disable checks are centralized, hot reload can add/remove tool families, doctor output reuses the same policy layer, and shell env passthrough stays explicit through `tools.exec.allowedEnvKeys`. |
| Read-only self inspection tool | `synced` | Local `self_inspect` exposes a JSON snapshot of runtime/session/tool/subagent state, bound to the actual session key and intentionally read-only instead of porting upstream's mutable `self.py` surface. |
| Notebook editing tool | `synced` | Local `notebook_edit` supports bounded `.ipynb` cell replace/insert/delete flows for the main agent and `spawn(mode="implement")` workers without porting upstream's broader file-state machinery. |
| Session persistence durability | `synced` | Session full rewrites use atomic replace, corrupt JSONL can be repaired for load/list flows, recovered sessions are forced through the next clean rewrite, and a persisted `metadata: null` is normalized to `{}` instead of crashing session construction. |
| Consolidated offset durability | `synced` | `Session.__post_init__` resets a non-integer or out-of-range `last_consolidated` offset to `0`, so corrupt session metadata can neither crash history slicing nor silently hide every message past the offset. Ported from nanobot `0307ee6` / `13178f3`. |
| Email progress-message suppression | `synced` | `EmailChannel.send()` returns early for any `_progress` message, so progress/tool-hint updates no longer send a near-empty email after each tool call. Brings email in line with the other channels' progress-aware send paths. Ported from nanobot `cbf1ede`. |
| Email outbound media attachments | `synced` | `EmailChannel._smtp_send_message` now attaches `OutboundMessage.media` files via `_attach_media` (mimetype-guessed, bounded by `max_attachments_per_email` / `max_attachment_size`), so agent-generated artifacts (`image_gen`, `/scene`, etc.) reach email users instead of being dropped. Missing/oversized files are skipped with a warning, body still sends. Ported from nanobot `25bb053` + `b2ae5d9`. |
| Session-archive retention partition | `intentional_divergence` | nanobot's session-archive cluster (`72fb642e` / `baffd6ef` / `0e370241`) fixed duplicate-archive/message-loss and `last_consolidated` miscounts caused by a *non-contiguous* `retain_recent_legal_suffix`. hahobot retains a strictly *contiguous suffix* (drops a contiguous prefix), so `tail[:cut]` is exactly the dropped set and `max(0, lc - dropped)` is the correct offset — the upstream bugs are structurally impossible. The invariant is guarded by `tests/session/test_retain_suffix_partition.py`. |
| Turn recovery / idle compact safety | `synced` | Session recovery now restores runtime checkpoints before the next request, `/stop` cancellation materializes the latest runtime checkpoint immediately instead of waiting for the next message, plain-text user turns are persisted early so crashes do not lose the prompt, orphaned pending user turns are closed cleanly, and proactive auto-compact still skips sessions with an in-flight task. |
| Subagent follow-up persistence | `synced` | Subagent announce messages now carry task metadata, are persisted into session history before prompt assembly, deduped by `subagent_task_id`, and avoid double-injecting the same follow-up as both history and current message. |
| Hook lifecycle semantics | `synced` | Hook fan-out supports `reraise` semantics and keeps compatibility behavior for legacy hooks. |
| OpenAI direct reasoning routing | `synced` | Direct OpenAI GPT-5/o-series requests prefer Responses API and fall back to Chat Completions only for compatibility errors. |
| Responses compatibility circuit breaker | `synced` | Repeated Responses-API compatibility failures now open a short-lived per-`(model, reasoningEffort)` circuit before re-probing automatically, so direct OpenAI fallback does not keep paying the same failing probe cost every turn. |
| Provider thinking toggles | `synced` | `ProviderSpec.thinking_style` owns provider-wide DashScope, DeepSeek, VolcEngine/BytePlus, and MiniMax wire formats; `_MODEL_THINKING_STYLES` adds model-level Qwen `enable_thinking` through any compatible endpoint. Legacy assistant turns receive empty `reasoning_content` when thinking mode is enabled mid-session, while model-scoped Qwen matching leaves unrelated models on the same endpoint unchanged. |
| Anthropic adaptive / Opus reasoning | `synced` | `reasoningEffort=adaptive` maps to Anthropic `thinking={"type":"adaptive"}`, Opus 4.7 requests omit deprecated `temperature`, and tool-result image blocks are normalized before Anthropic submission. |
| Anthropic temperature suppression for deprecated models | `synced` | `anthropic_provider._build_kwargs` lowercases `model_name` and omits `temperature` for `opus-4-7` / `opus-4-8` / `fable` (the Anthropic API 400s on the parameter for these models, on every thinking path). Previously hardcoded to `opus-4-7`, which 400'd on hahobot's own default `opus-4-8`. Ported from nanobot `29d71868`; tests in `tests/providers/test_anthropic_thinking.py`. |
| Anthropic message alternation recovery | `synced` | Anthropic request normalization now also enforces leading-user, strips trailing assistant prefill, and recovers the empty-array edge case without rerouting `tool_use`-carrying assistant blocks into invalid user turns. |
| Tool hint formatting / length control | `synced` | Exec hints handle quoted paths, path abbreviation, duplicate collapse, and hot-reloadable `agents.defaults.toolHintMaxLength` for channels that expose tool-call hints. |
| Exec `pathAppend` safety | `synced` | Local POSIX `tools.exec.pathAppend` now passes the appended path through `HAHOBOT_PATH_APPEND` instead of interpolating the raw config value into shell syntax, while Windows still appends through the subprocess env. |
| Exec stdin isolation | `synced` | `ExecTool._spawn` launches both the POSIX bash and Windows COMSPEC subprocesses with `stdin=asyncio.subprocess.DEVNULL`, so a shell command that reads from stdin returns immediately instead of hanging on the inherited terminal. |
| Exec assignment-form path guard | `synced` | Workspace restriction extracts absolute paths after `=` as well as whitespace (for example `--output=/tmp/x`), while treating `=~` in regex/query syntax as an operator rather than a home path. Adapted from nanobot `78f4c132`. |
| Tool-call id uniqueness | `synced` | Streaming responses deduplicate reused `tool_call` ids before building `LLMResponse` (some providers reuse one id for parallel calls), and `_sanitize_messages` assigns each `tool_call` within a message a unique normalized id while routing tool results back through a per-id FIFO so duplicate ids cannot create an ambiguous assistant/tool pairing. Non-streaming response parsing now also preserves the original upstream `tool_call` id when present (instead of always minting a fresh `_short_tool_id`), so log correlation and downstream tool-result linkage stay readable. |
| OpenAI Responses replay item id dedup | `synced` | `openai_responses.converters.convert_messages` now routes every assistant `message` and `function_call` item id through `_unique_item_id`, so resumed conversations with duplicate `msg_*` / `fc_*` items no longer get rejected by the Responses API while `call_id` (tool-result linkage) remains untouched. |
| Per-hop WebFetch redirect SSRF check | `synced` | `WebFetchTool` now walks redirect chains manually via `_get_with_safe_redirects`, validating each `Location` against the SSRF policy before issuing the next request. httpx's `follow_redirects=True` could otherwise briefly hit a disallowed intermediate hop even when the final URL passed validation. |
| MCP HTTP/SSE redirect-SSRF check | `intentional_divergence` | nanobot `ed0aeb1e` blocks any MCP HTTP URL resolving to a private/internal address, including the operator-configured one. hahobot does **not** block the configured `cfg.url` (MCP servers are operator-configured and local servers like `http://127.0.0.1:3211/mcp` are the common case). Both transport httpx clients instead carry a host-scoped `_make_mcp_redirect_validator(cfg.url)` request `event_hooks` validator that trusts the configured host and rejects only a redirect to a *different* host resolving to a private/internal address (`validate_resolved_url`). Tests in `tests/agent/test_mcp_ssrf.py`. |
| Empty-string `reasoning_content` preservation | `synced` | `openai_compat_provider._parse` now uses `is None` identity checks (not truthiness) for `reasoning_content` on both the dict and SDK-object paths, so a provider's explicit `""` (DeepSeek "no reasoning occurred") is preserved instead of coerced to `None` and dropped — which made strict providers reject the next request. Ported from nanobot `05de864f`. |
| Malformed history-entry guard | `synced` | `MemoryStore._read_entries` drops `history.jsonl` values that are not objects or carry a malformed shape (non-int cursor, non-string timestamp/content), warning once. This covers both syntax errors and valid JSON scalars/null, so external or older writers cannot crash Dream/consolidation. Ported from nanobot `f85101f0` / `745757cc`; tests in `tests/agent/test_memory_store.py`. |
| SQLite derived-cache concurrency pragmas | `synced` | `memory_facts_sqlite.py` and `history_sqlite.py` open their derived FTS caches through a `_connect()` helper that sets `journal_mode=WAL`, `busy_timeout=5000`, `synchronous=NORMAL`, and `timeout=5.0`, so concurrent gateway/CLI/Dream/`memory index rebuild` access no longer races into "database is locked". Adopted as a nocturne_memory idea (`52b47f4d`); the markdown/JSONL sidecars remain the source of truth and the caches stay rebuildable. |
| Finite LLM request timeout | `synced` | `AgentRunner` wraps provider calls and finalization retries with a finite timeout (`HAHOBOT_LLM_TIMEOUT_S`, legacy `NANOBOT_LLM_TIMEOUT_S`, default 300s, `0` disables) so hung gateways return a timeout error instead of starving a session lock. Non-streaming requests use the configured value directly; streaming requests use `max(300, 2 * timeout)` in addition to provider idle timeouts, adapted from nanobot `11eb9d8c`. |
| Length-truncated response recovery | `synced` | Consecutive `finish_reason="length"` segments are anchored by a short delivered tail, accumulated into the final answer, and emitted as one logical streamed message. Recovery state resets when tool work begins; missing terminal deltas and max-iteration closure are delivered once without repeating the visible prefix. Adapted from nanobot `b19039f9`..`b55b76d7`; tests cover runner, dispatch stream ids, and channel-manager coalescing. |
| Windows IANA timezone data | `synced` | `pyproject.toml` includes `tzdata>=2025.2; sys_platform == 'win32'`, so `ZoneInfo`-based cron, heartbeat, and user timezone handling also work on Windows hosts that do not ship the IANA database. Ported from nanobot `1a1e6666`. |
| Streaming-idle httpx timeout | `synced` | `LLMProvider._stream_idle_timeout_s()` reads `HAHOBOT_STREAM_IDLE_TIMEOUT_S` (default 90s). The anthropic, openai_compat, and openai_codex providers all share the helper, so the previously hardcoded 60s on the Codex provider no longer aborts streams sooner than its peers. The upstream nanobot env var is intentionally not honored here — this is a hahobot-native knob, not a legacy rename-transition. The override is now validated: non-numeric / non-positive input falls back to the default and anything above `3600` is clamped (warned once), so `HAHOBOT_STREAM_IDLE_TIMEOUT_S=0` no longer makes httpx abort streams instantly. Hardened per nanobot `846410f9`; tests in `tests/providers/test_stream_idle_timeout_config.py`. |
| Anthropic tool-id pattern sanitization | `synced` | `anthropic_provider._sanitize_tool_id` coerces tool IDs to Anthropic's required `^[a-zA-Z0-9_-]+$` at both wire-format conversion points (`_tool_result_block` `tool_use_id`, `_assistant_blocks` `tool_use` id), appending a `sha1[:8]` suffix to invalid IDs so two distinct bad IDs cannot collapse onto the same value and orphan the `tool_use`/`tool_result` pairing. Prevents a 400 ("String should match pattern") when tool IDs from other providers or restored sessions carry pipes/dots. Defense-in-depth past the earlier `_sanitize_messages` id-normalization. Ported from nanobot `4d7c2074` / `bdf21c93`; tests in `tests/providers/test_anthropic_tool_id_sanitize.py`. |
| Anthropic duplicate `tool_use` id drop | `synced` | `anthropic_provider._parse_response` drops a duplicate `tool_use` id within one assistant turn (keeps the first, warns) via a `seen_tool_ids` set, so a mis-assembled stream surfacing the same block twice is never persisted and cannot brick the session with a repeated 400 ("tool_use ids must be unique"). Both `chat()` and `chat_stream()` funnel through `_parse_response`, so one guard covers both paths. Independent of the charset-level `_sanitize_tool_id` and the openai-compat-path dedupe (neither drops an identical *valid* Anthropic id). Ported from nanobot `6689e2d3`; tests in `tests/providers/test_anthropic_duplicate_tool_id.py`. |
| Dream legacy `cron` preserved on config save | `synced` | `DreamConfig.cron` uses `exclude_if=(value is None)` instead of `exclude=True`, so an operator-set legacy cron survives a `save_config()` / admin-save `model_dump` round-trip instead of being silently dropped on the next write (only the default `None` stays out of the dump). Ported from nanobot `319791cd`; tests in `tests/config/test_dream_config.py`. |
| Dream batch retryability | `synced` | Dream advances its archive cursor and compacts processed history only when phase 2 completed, including a valid no-op completion. Failed or max-iteration batches retain their cursor and source entries for the next run instead of silently dropping memory work. Ported from nanobot `4e2640f2` / `15e42059`. |
| Recent-history digest token cap | `synced` | `context.py`'s recent-history system-prompt section is capped by a token budget (`_MAX_HISTORY_TOKENS = 8_000`) via the new `truncate_text_to_tokens()` helper (shared `cl100k_base` encoder, char-based fallback when the approximate encoder cannot `decode`), replacing the previous `_MAX_HISTORY_CHARS = 32_000`. Characters under-count tokens for CJK / code (relevant for hahobot's default-Chinese users), where 32k chars could be far more than the intended ~8k tokens. Ported from nanobot `973a5ee5`; tests in `tests/utils/test_truncate_tokens.py`. |
| Session timestamp anchors in model context | `synced` | `Session.get_history(..., include_timestamps=True)` can annotate user/assistant text with `[Message Time: ...]`, and normal prompt assembly plus compaction probes use that timestamped view while persisted session format stays unchanged. |
| Ask-user clarification tool | `watchlist` | Upstream added an `ask_user` tool plus CLI/WebUI choice rendering. Local hahobot should only adopt this after mapping the UX across CLI, gateway channels, buttons, and session-lock semantics. |
| CLI input Unicode sanitization | `synced` | Interactive CLI input and prompt history writes replace malformed surrogate code points before dispatch/persistence while preserving valid surrogate pairs as normal Unicode characters. |
| Provider request sanitization | `synced` | Role alternation repair recovers a trailing assistant message as `user` when otherwise only `system` content would remain, multimodal normalization drops whitespace-only text blocks, and the shared provider boundary recursively replaces lone UTF-16 surrogate code points in nested string values before JSON encoding. |
| Local/LAN provider transport behavior | `watchlist` | Upstream tightened local endpoint detection and disables HTTP keepalive for local/LAN endpoints to avoid stale socket failures. Local provider error reporting is strong, but transport pooling policy should be rechecked for Ollama/vLLM/custom LAN endpoints. |
| Provider factory ownership | `watchlist` | Upstream moved provider snapshot/refresh creation into a factory layer and subsystem owners. Local provider pool/runtime config code is richer; borrow only if it reduces duplication without weakening hot reload. |
| On-demand context microcompact | `synced` | Older tool results are compacted before the next model call when a long tool-heavy turn would otherwise crowd out system prompt memory or the freshest working context. |
| Skill filtering / idle compact / MCP tool filtering | `synced` | `agents.defaults.disabledSkills`, `agents.defaults.idleCompactAfterMinutes` (plus `sessionTtlMinutes` alias), and `tools.mcpServers.<name>.enabledTools` are wired through local runtime, tests, and docs. Skill metadata loading treats null/wrong-shaped `requires.bins` / `requires.env` as empty instead of crashing discovery. |
| MCP resources / prompts as tool surfaces | `synced` | MCP connections already wrap remote tools, resources, and prompts into native hahobot tool entries, keeping non-mutating resource/prompt calls read-only while preserving local timeout/error handling and `enabledTools` filtering. |
| MCP local JSON Pointer schemas | `synced` | OpenAI-facing MCP schemas preserve existing `#/$defs/...` entries and hoist arbitrary local refs such as `#/components/schemas/...` into `$defs`, URI-decode pointer tokens, and resolve recursive schemas without infinite traversal. Adapted from nanobot `9aae7485` / `c1899e2c`. |
| Config write durability | `synced` | Main config and admin saves write a sibling temporary file, flush/fsync, preserve an existing POSIX mode, and atomically replace the target; interrupted saves cannot truncate the active JSON file. Ported from nanobot `28102382` / `b2cf37da`. |
| Cron state / scheduler behavior | `synced` | Cron preserves last-run status plus merged run history, accepts camel/snake-case numeric timestamps encoded as integers or strings, and skips null history elements. Every mutation locks a companion file for the complete fresh read-modify-write transaction and commits by atomic replace, so concurrent gateway/CLI processes do not lose each other's jobs; malformed stores abort mutations without being overwritten, and external replacement detection uses `(mtime_ns, inode, size)`. Due/manual runs persist an expiring token claim before external work; only the matching outcome clears it and append-merges the new run record, preventing simultaneous execution and detached snapshots from overwriting fresh history. Async entry points pin the submission store and perform lock/fsync work in a dedicated worker pool, while direct event-loop mutations remain nonblocking. Cancellation is linearized with replace: pre-replace cancellation leaves no commit, while replace-in-progress returns its successful result. Timer sleepers and active executions are tracked separately so ordinary re-arming cannot cancel an in-flight side effect; workspace rebind additionally drains old automated ticks before publishing the initialized target and successful publication wins over cancellation so runtime reload continues. A completed callback whose outcome commit fails retains its lease instead of immediately replaying, but delivery is explicitly at-least-once across ambiguous crash/network boundaries. The scheduler still periodically reloads external edits via `gateway.cron.maxSleepMs`. Nanobot `b81c0558` / `299bcf49`; lock design adapted from jiuwenswarm `1d5c54bdf`. |
| Proactive delivery session continuity | `synced` | Cross-session `message` tool sends, cron delivery, and heartbeat notify now record delivered assistant text into the target `channel:chat` session so later user replies can see what was actually sent. |
| Restart completion after channel reconnect | `synced` | The new process waits for the originating channel's `is_running` state, then retries the completion notice until a startup deadline. Telegram, Discord, Feishu, Matrix, DingTalk, QQ, WeCom, WhatsApp, Weixin, Xiaoyi, and WebSocket propagate transient not-ready/send failures so the manager does not mistake a logged-and-returned failure for delivery. WebSocket's process-local connection id still prevents targeting the replacement connection after a full restart; stable client identity remains watchlisted. Adapted from nanobot `88c38e9b`. |
| Configurable consolidation ratio | `watchlist` | Upstream exposes a bounded `consolidationRatio` for token compaction targets. Local compaction has richer archive/Dream behavior; adding the knob may help large-context users if docs/admin make the tradeoff clear. |
| Telegram / Discord streaming | `synced` | Telegram uses configurable `channels.telegram.streamEditInterval`; Discord keeps edit-based streaming enabled by default, and the related runtime knobs are exposed in local schema/docs/admin surfaces. |
| Telegram fenced-code-block split | `synced` | Outbound Telegram markdown is split through `_split_telegram_markdown(content, max_len)` at both the `send()` and stream-end edit paths, re-balancing fences across chunks. Hard-cut fallbacks guarantee the cursor advances for minified single-line fences, a cut landing on the opener prefix, leading spaces, and budgets too small to fit a synthetic closer. The generic `split_message` stays shared with Discord. Ported from nanobot `131446fa` / `a5a816ab` / `ffae1dca` plus `017a4946` / `98d66177` / `7e9426d9`. |
| Telegram rendered-HTML length and mid-stream overflow | `synced` | `_split_telegram_markdown_html_chunks` bounds every rendered HTML payload to Telegram's true 4096-character limit. `_flush_stream_overflow` sends completed chunks once the raw stream exceeds 4000 characters, falls back from rejected HTML to plain text, and keeps the remaining raw Markdown tail for later deltas and `stream_end`. Ported from nanobot `67648774` / `87478b6e` / `a335ce07` / `3b14d59d`; tests cover rendered expansion, fenced code, fallback, and continued streaming. |
| Telegram inline buttons | `synced` | `channels.telegram.inlineKeyboards` can render `OutboundMessage.buttons` as Telegram inline keyboards, caps callback payload bytes, and falls back to inline text when native keyboards are disabled. |
| Feishu topic reply routing | `synced` | Topic/thread replies keep every split outbound part on the Reply API path using the root/message id, so card/table chunks do not fall out of the active topic after the first segment. |
| Slack/Feishu fenced tables and null payloads | `synced` | Slack and Feishu protect fenced code before table conversion so pipe-delimited code is not rendered as a table. Feishu post/card extraction also treats null text/list/`multi_url` fields as empty instead of raising. Ported from nanobot `5851bd43` / `81951817` / `fb881543` / `aaf2eef5`. |
| WebSocket server channel | `synced` | Local runtime already ships `channels.websocket`, including tokenless local mode, optional `tokenIssuePath` / `tokenIssueSecret`, and the simple `ready` / `message` / `delta` / `stream_end` frame contract. |
| Legacy rename compatibility | `synced` | `nanobot` CLI/module/import compatibility stays live, and default config fallback is preserved. |
| Config fallback behavior | `intentional_divergence` | When no config path is passed, hahobot checks `~/.hahobot/config.json` first, then copies `~/.nanobot/config.json` into the hahobot location instead of migrating in place. |
| Web search backend mix | `synced` | Built-in web search now supports Brave, SearXNG, and DuckDuckGo; DuckDuckGo runs as an exclusive tool so concurrent tool batches do not group multiple searches together. |
| Search provider breadth | `watchlist` | Upstream now also carries additional search backends such as Kagi/Olostep; local runtime still intentionally limits `tools.web.search.provider` to Brave, SearXNG, and DuckDuckGo until there is real demand for another backend plus matching config/admin/docs wiring. |
| MCP terminated-session reconnect and task ownership | `synced` | `_is_session_terminated` still triggers one generation-guarded reconnect for concurrent wrappers (nanobot `e9145b7` + `d0eba7c`), but each generation is now owned by `_MCPConnectionOwner`: the same task enters and exits its local `AsyncExitStack`, transport, and `ClientSession`; startup uses `asyncio.timeout`; the shared runtime stack stores only idempotent `owner.close` callbacks; and reconnect swaps wrappers before closing the old owner. External cancellation is re-raised while SDK-leaked cleanup cancellation remains tolerable. Adapted from jiuwenswarm `aa5bf954` plus nanobot `edf78e70` / `86f65587`; tests in `tests/tools/test_mcp_tool.py`, `tests/agent/test_mcp_reconnect.py`, and `tests/agent/test_mcp_runtime.py`. |
| OpenAI-compatible API file inputs | `synced` | `hahobot serve` now accepts both JSON and `multipart/form-data`, extracts text-like uploaded or inline base64 file payloads into the prompt, and emits stable placeholders for binary/image attachments while keeping the direct API path single-message and non-streaming. |
| OpenAI-compatible API usage forwarding | `synced` | `hahobot serve`'s `_chat_completion_response` no longer hardcodes usage to zero. It accepts an optional `usage` dict (deriving `total_tokens` when the provider omits it) and the handler forwards `getattr(agent_loop, "_last_usage", None)` — already tracked by `run_runtime` after every LLM call. Non-streaming only, matching the existing API contract. Ported from nanobot `9814a3b9`; tests in `tests/test_openai_api.py`. |
| OpenAI-compatible API streaming | `intentional_divergence` | Upstream now supports SSE when `stream=true`; local `hahobot serve` intentionally stays non-streaming until the API contract is deliberately expanded across docs, tests, and client expectations together. |
| API empty-response retry user-turn dedup | `watchlist` | nanobot `d75f8043` + `7bec0f6e` pass `persist_user_message=False` on the non-streaming API empty-response retry so the retry recovers a response without re-recording the user turn. `hahobot serve` does call `process_direct` twice on an empty body, so the duplicate-user-turn exposure is real — but provider-level empty-response retry+failover (the GenericAgent `34d98955` port) means the API-level retry rarely fires, and the fix needs `persist_user_message` threaded through `process_direct` → `_process_message` → the persistence point. Tracked pending that plumbing. |
| Memory/history pollution caps | `synced` | Recent-history prompt injection, raw archive fallback, and consolidated history entries now have explicit size caps so failed summarization or oversized legacy entries cannot bloat every future prompt. |
| claude-mem-style private tags | `synced` | `<private>...</private>` blocks are stripped before session persistence, history archives, `HISTORY.md` entries, and Mem0 writes so marked secrets do not become long-term memory. |
| claude-mem-style observations | `synced` | Archive sidecars now include observation metadata (`type`, `facts`, `concepts`, `files`, title/subtitle/narrative) derived from summarized turns and tool traces. |
| Progressive memory recall | `synced` | `history_search` returns compact observation indexes, `history_timeline` gives chronological/file context, and `history_expand` remains the explicit transcript expansion step. |
| Document read support | `synced` | `read_file` extracts text from `.docx`, `.xlsx`, and `.pptx` through a small local OOXML parser, while a 100 MiB `stat()` preflight rejects oversized inputs before any text/image/document loader allocates their contents. Adapted from nanobot `cdb2df49`. |
| Lazy document parser imports | `watchlist` | Upstream lazy-loads heavier document parser dependencies. Local OOXML parsing is already small, but startup/import cost should be checked before adding more document formats. |
| Video/media envelope parity | `watchlist` | Upstream added Telegram/WebSocket video and WebUI media rendering. Local QQ already handles local `.mp4` uploads and image/voice paths; Telegram/WebSocket/video parity should be considered only with channel-specific delivery tests. |
| Transcription language hints / retry | `synced` | `channels.transcriptionLanguage` validates ISO-639-like language hints, hot-reloads into running channels, is passed to Groq/OpenAI transcription requests, and transient Whisper failures retry before returning an empty transcription. |
| Mid-turn follow-up injection | `watchlist` | Local dispatch stays per-session serialized and crash-safe, but it does not splice new user turns into an already running session; upstream-style active-turn injection would touch locks, checkpoints, streaming, `/stop`, and compaction semantics together. |
| Dream skill discovery automation | `intentional_divergence` | Upstream lets Dream discover/write reusable skills automatically; local skill accumulation stays operator-visible and reviewable through `/skill derive` instead of unattended Dream promotion. |
| GenericAgent-style SOP workflow | `synced` | Hahobot now ships built-in workflow skills (`workflow-core`, `plan`, `verify`), subagent execution modes (`explore` / `implement` / `verify`), persisted `working_checkpoint` state across session/admin/status surfaces, and an independent-review gate for plans/TODOs that create future autonomous work. |
| GenericAgent-style skill accumulation | `synced` | Hahobot now supports local skill derivation through `/skill derive <name> [brief] [--force]`, turning recent successful session workflow into a reusable workspace skill draft. |
| Skill lifecycle hygiene / prompt budget control | `local_extension` | Runtime skill summaries are now query-aware top-k views, `supersedes` can hide replaced skills from the shared summary, `/skill supersede` plus `remove` / `clear` maintain that metadata explicitly, and `/skill lint` reports overlap or missing supersedes targets before local skill growth turns chaotic. |
| Skill usage writeback | `local_extension` | Workspace skill `last_used` / `success_count` now update from real runtime `read_file` usage instead of staying frozen at derive-time defaults. |
| GenericAgent layered memory semantics | `synced` | hahobot already separates conversation archive, `MEMORY.md`, `PROFILE.md`, and `INSIGHTS.md`, with Dream + archive sidecars providing a stronger implementation than GenericAgent's simpler layered-memory framing. |
| Hermes-inspired workspace wiki skill | `local_extension` | Built-in `llm-wiki` treats the repo itself as a local concept/config/architecture wiki, using docs + code + tests as the evidence chain without adding another runtime service. |
| Persona / companion workflow | `local_extension` | `PROFILE.md`, `INSIGHTS.md`, `STYLE.md`, `LORE.md`, companion commands, SillyTavern imports, voice overrides, and scene generation are local-first features. |
| Memory architecture | `local_extension` | Dream maintenance, archive sidecars, Mem0 backend/shadow-write, and structured profile/insight hygiene go beyond upstream nanobot. |
| claude-mem SQLite FTS archive index | `synced` | Hahobot now supports `memory.archive.indexBackend="sqlite"` as a persona-local derived FTS cache for `history_search` / `history_timeline`, rebuildable with `hahobot memory index rebuild` from JSON sidecars. |
| claude-mem Chroma/service backend | `intentional_divergence` | Hahobot keeps markdown/archive JSON sidecars as the source of truth plus optional Mem0 instead of adopting a separate Chroma/vector memory service; local recall remains inspectable and persona-scoped. |
| nocturne patch-only memory writes | `synced` | The Consolidator `save_memory` tool no longer takes a full `memory_update` rewrite of `MEMORY.md`. It now takes an optional `new_facts` fragment that is *appended* via `MemoryStore.append_memory` (capped, private-stripped); `write_memory` is atomic. Deduplication/compaction is handled by Dream — `dream_phase1.md` / `dream_phase2.md` were updated to explicitly flag and merge append-accumulated MEMORY.md redundancy. A truncated or lossy LLM response can no longer overwrite existing long-term memory. |
| nocturne disclosure triggers | `watchlist` | nocturne attaches a "recall when X" condition to each memory unit. hahobot loads core memory files always-on and uses query-aware top-k for skills; per-entry recall triggers for `PROFILE.md` / `INSIGHTS.md` bullets could help prompt budget but add a retrieval step and complexity. Low priority. |
| nocturne graph memory backend | `intentional_divergence` | nocturne stores memory in a graph DB (Node/Memory/Edge/Path) behind a FastAPI/MCP service. hahobot keeps human-readable, git-diffable Markdown as the source of truth; a graph/DB backend is rejected for the same source-first reason as the claude-mem Chroma divergence. |
| nocturne boot protocol / active recall | `intentional_divergence` | nocturne requires every session to call `read_memory("system://boot")` and depends on the agent reliably invoking recall tools. hahobot loads identity/relationship/profile layers into the system prompt always-on, which does not depend on model recall discipline. |
| Gateway/admin/runtime ops | `local_extension` | Admin UI, `/status`, Star-Office push, companion doctor, runtime doctor, session inspection, and gateway-backed `/session` / `/repo` / `/review` / `/compact` controls are local operational surfaces. |
| Browser WebUI architecture | `intentional_divergence` | Hahobot ships chat at `/app` inside the existing aiohttp/Jinja gateway rather than adopting nanobot's separate React/Vite SPA. Its server-rendered initial history now restores persisted local/remote media (including media-only messages) with the same traversal-safe URL mapping as live WebSocket frames, adapted from jiuwenswarm `94310a3ad`. |
| Extension model | `local_extension` | Skills, MCP, built-in companion helpers, and `ExternalHookBridge` are the main extension surfaces; there is no separate plugin framework today. |
| Chinese rate-limit transient error markers | `synced` | `providers/base.py` now recognizes `"访问量过大"` as a general transient error and `"速率限制"` as a retryable 429 signal, matching nanobot's Chinese-provider retry handling. |
| Consolidator session-refresh guard | `synced` | `maybe_consolidate_by_tokens` now refreshes the session reference with `get_or_create` after acquiring the consolidation lock, preventing stale-reference overwrites when AutoCompact truncates concurrently. |
| Background task LLM runtime resolver | `watchlist` | nanobot introduced `LLMRuntime`/`LLMRuntimeResolver` so heartbeat/background tasks fetch a fresh provider+model at call time. hahobot's `apply_runtime_config` covers model hot-reload; pool-provider rotation benefit remains. |
| Ant Ling provider | `watchlist` | Upstream added `ant_ling` as an OpenAI-compatible provider (`https://api.ant-ling.com/v1`, models `Ling-2.6-flash`, `Ling-2.6-1T`). Add when there is real demand with schema/docs/admin wiring. |
| Novita / Skywork / APIFree providers | `watchlist` | Upstream added three more OpenAI-compatible providers (Novita AI, Skywork via the APIFree agent endpoint, APIFree). Same stance as Ant Ling: add per-provider only with real demand plus schema/docs/admin wiring, not as speculative breadth. |
| Gemini image-generation requests | `synced` | Local `tools.imageGen` already supports Gemini; request hints now follow the final model capability matrix so supported image models receive `responseFormat.image.aspectRatio`, and only the models that accept it receive `imageSize`. Adapted from nanobot `4986590b`..`cf1e801a`. StepFun/MiniMax and other speculative backend breadth remain watchlisted until config/admin/docs and delivery tests are added together. |
| Signal channel | `watchlist` | Upstream added a Signal channel (signal-cli SSE receive loop, DM pairing-code flow, configurable attachments dir, UTF-16 textStyle offsets). Local channel set does not include Signal; add only with a concrete operator need and full schema/docs/multi-instance treatment. |
| Kimi/MiMo OpenRouter reasoning injection | `watchlist` | Upstream injects OpenRouter's unified `reasoning.effort` for Kimi/MiMo thinking models and drops the redundant top-level `reasoning_effort` for Moonshot Kimi (which 400s on both). Local `moonshot`/`xiaomi_mimo` specs carry no `thinking_style`, so there is no native thinking injection to reconcile yet; revisit if Kimi/MiMo thinking toggles are added locally. |
| Weixin silent message-drop hardening | `watchlist` | Upstream hardened the weixin iLink channel against silent drops (log inbound poll exceptions, check both `ret` and `errcode` on send, proactively refresh `context_token` via `getconfig` when older than 60s). Re-check local `channels/weixin.py` against this if weixin message loss is reported in practice. |
| Exec config timeout uncap (`timeout=0` = no limit) | `watchlist` | Upstream lifted the 600s `_MAX_TIMEOUT` cap from the **config-level** exec timeout so operators can set `tools.exec.timeout=0` to disable the limit entirely (per-call LLM-supplied timeout still caps at `_MAX_TIMEOUT`). Local `ExecToolConfig.timeout` still clamps via `min(timeout or self.timeout, self._MAX_TIMEOUT)`; this loosens a safety boundary, so adopt only with explicit operator docs and an admin-surface explanation. |
| Per-subagent sampling temperature | `watchlist` | Upstream `spawn` now accepts an optional `temperature` argument so a model can pick determinism per subtask. Local `spawn(mode=...)` already enforces role boundaries through tool registry; add only if there is a concrete persona/subagent need that the model-level temperature default can't cover. |
| OpenAI provider `apiType` + `extraBody` | `watchlist` | Upstream added an `apiType` (chat-completions vs responses) selector and `extraBody` passthrough for the OpenAI provider, with admin/WebUI settings wiring. Local `openai_compat_provider` already routes GPT-5/o-series to Responses via heuristics + circuit breaker; an explicit `apiType` would make it operator-controllable. Adopt with schema/admin/docs treatment together. |
| OpenAI / OpenAI Codex / Zhipu / Ollama image-generation providers | `watchlist` | Upstream landed image-gen for OpenAI, OpenAI-Codex, Zhipu (智谱), and Ollama plus an HTTP-handling refactor and MiniMax mime-detection fix. Local `tools.imageGen` has its own contract — adopt per-provider only with config/docs/admin treatment and per-provider delivery tests. |
| SiliconFlow transcription provider | `watchlist` | Upstream added SiliconFlow (硅基流动) as a speech-to-text provider (`9ed638ad` + `b8a4ceb3`). Local transcription set is Groq/OpenAI; same stance as the other STT-breadth watchlist items — add per-provider only with real demand plus schema/docs/admin wiring, not as speculative breadth. |
| GenericAgent empty-response failover | `synced` | Adapted from GenericAgent `34d98955` (treat an empty streamed response as transient so retry/failover engages). `LLMProvider._is_blank_retryable_response` flags a non-error response with no content, no `tool_calls`, no `reasoning_content`/`thinking_blocks`, and a non-deliberate `finish_reason` (excludes `content_filter` / `length` / `tool_calls` so a deterministic empty is not re-requested). `_run_with_retry` now retries such a blank response up to `len(_CHAT_RETRY_DELAYS)` (3) times in both standard and persistent modes before returning it unchanged (so the runner's `empty_final_response` outcome is preserved on a genuinely empty model); `ProviderPoolProvider._dispatch` treats a blank-retryable response as a failover signal so the next pool entry is tried. Tests in `tests/test_empty_response_retry.py`. |
| Transcription `apiBase` normalization | `watchlist` | Upstream now accepts chat-style transcription bases (e.g. `https://api.groq.com/openai/v1`) and appends `audio/transcriptions` automatically, with `OPENAI_TRANSCRIPTION_BASE_URL` / `GROQ_BASE_URL` env hooks. Local `OpenAITranscriptionProvider` / `GroqTranscriptionProvider` use hardcoded URLs and do not expose `apiBase` config; adopt only when a `channels.transcriptionApiBase` (or equivalent) is added with schema/admin/docs treatment. |
| Apply-patch edits-only tool | `intentional_divergence` | Upstream removed the legacy unified-diff `patch` mode from `apply_patch` and now accepts only the structured `edits` array. Hahobot does not ship the `apply_patch` tool — file edits go through `notebook_edit` (for `.ipynb`) plus general `read_file` / shell write flows — so there is nothing to converge here. |
| MCP preset setup / capability mentions | `intentional_divergence` | Upstream added a Settings-UI driven MCP preset wizard (`mcp_presets_api` + WebUI). Hahobot keeps MCP wiring under `tools.mcpServers.*` (file-first config with `enabledTools`); adopting a preset wizard would imply pulling in the WebUI settings stack and is rejected for the same reason as the standalone browser SPA divergence. |
| Save-boundary orphaned tool results | `watchlist` | nanobot `ac5e84d4` + `eb25df9b` + `2ebf7e2e` + `33e6da14` anchor the session save boundary to prompt-prefix size and never persist tool results without a declared tool call (a save-boundary overshoot otherwise orphaned them). hahobot already sanitizes assistant/tool-result pairing and normalizes/dedupes tool-call ids on the outbound path; re-check the persistence-side boundary if orphaned-tool-result errors surface locally. |
| Cron session-binding | `intentional_divergence` | nanobot `a326ba40` + cluster bind scheduled automations to their origin sessions and surface/manage them through the WebUI automations panel. hahobot already records proactive cron/heartbeat deliveries into the target `channel:chat` session for reply continuity and keeps cron under the workspace-scoped `cron/jobs.json` scheduler; the WebUI-coupled binding UX is a divergence. Revisit only if origin-session routing for cron needs first-class config. |
| Built-in filesystem tool toggle | `watchlist` | nanobot `df0f9f4d` + `44ce220a` + `fbbb09e9` add `tools.file.enable` (default true) to disable built-in filesystem tools, with a subagent-aware toggle. hahobot centralizes tool enable/disable in its own policy layer; add a file-tool switch only with real demand plus schema/docs/admin wiring. |
| Slack group mention gating | `watchlist` | nanobot `2d9260cb` adds `channels.slack.groupRequireMention` to require an explicit mention before responding in allowlisted channels. Local Slack config does not expose this; add with schema/docs/admin treatment if group-channel noise is reported. |
| Named custom OpenAI-compatible providers | `watchlist` | nanobot `e9e1489c` + the dynamic-custom-provider cluster support multiple named custom OpenAI-compatible providers with alias-conflict rejection, endpoint validation, and WebUI settings exposure. hahobot's `providers.custom` is single-slot plus the provider pool; adopt a multi-named-custom shape only with schema/admin/docs treatment together. |
| Future upstream channel/provider churn | `watchlist` | Re-audit `channels/`, `providers/`, `cron/`, `agent/hook.py`, `config/schema.py`, and runtime doctor whenever upstream lands new runtime toggles or transport behavior. |

## GenericAgent Detailed Matrix

This section tracks the more granular adoption/divergence decisions for `lsdefine/GenericAgent`.
It is intentionally finer-grained than the top-level snapshot so we can tell which ideas are
already productized locally and which ones are still only partially reflected in hahobot.

| GenericAgent Theme | Status | Local Surface | Remaining Gap / Notes |
| --- | --- | --- | --- |
| Workflow SOP packaged as built-in guidance | `synced` | Bundled `workflow-core`, `plan`, `verify`, and `skill-derive` skills under `hahobot/skills/`, including independent review before executing generated future-task plans/TODOs | Hahobot keeps SOPs as skills instead of hard-wiring a GenericAgent-style monolithic agent loop. |
| Explicit plan / verify execution roles | `synced` | `spawn(mode="explore" \| "implement" \| "verify")`, mode-aware subagent tool registry, and mode-specific subagent prompt sections | Hahobot enforces the boundary through tool availability, not only prompt wording. |
| Working-state checkpoint during long turns | `synced` | `working_checkpoint` metadata persisted by runner/checkpoint runtime and rendered in CLI sessions, admin sessions, and browser `/status` | The checkpoint is intentionally lightweight runtime metadata, not a second long-term memory store. |
| User-visible "current step / next step" runtime visibility | `synced` | Browser `/status` recent-task card, admin session list, and `hahobot sessions show` output | GenericAgent keeps this mostly inside loop state; hahobot surfaces it to local ops pages as well. |
| Skill accumulation from successful executions | `synced` | `/skill derive <name> [brief] [--force]` writes reviewable drafts under `<workspace>/skills/<slug>/SKILL.md` | The flow is deterministic and local-first; it does not auto-publish or auto-enable skills without operator review. |
| Skill lifecycle hygiene after derivation | `local_extension` | Derived drafts now seed local lifecycle metadata, runtime summaries use query-aware top-k selection plus `supersedes` hiding, and `/skill lint` reports overlap / missing supersedes targets | This is explicitly aimed at avoiding skill explosion and ambiguous skill choice without copying Hermes-style unattended self-learning loops. |
| Layered memory semantics | `synced` | `SOUL.md`, `USER.md`, `PROFILE.md`, `INSIGHTS.md`, `memory/MEMORY.md`, history archive, Dream, optional Mem0 | Local implementation is richer than GenericAgent's framing and intentionally not collapsed back down. |
| Memory-layer terminology ownership | `synced` | `README.md`, `README_ZH.md`, `AGENTS.md`, Dream templates, admin persona page, and `/status` all use the same split: `PROFILE.md` for stable user facts/preferences, `INSIGHTS.md` for proven collaboration guidance | This keeps operator-facing docs and runtime surfaces aligned instead of letting each page invent its own labels. |
| Dream prompt sees current memory layers plus metadata summaries | `synced` | Dream prompt injects current `PROFILE.md` / `INSIGHTS.md` contents and their metadata summaries before reflection/edit phases | Reflective maintenance therefore works from the same layered-memory framing shown to operators elsewhere. |
| Admin persona page surfaces memory-layer metadata | `synced` | Persona detail page shows `PROFILE.md` / `INSIGHTS.md` metadata cards, confidence/verification counts, and example `hahobot-meta` usage | The admin surface stays read-only for metadata summary; it does not introduce a second metadata schema. |
| `/status` surfaces memory-layer summary without breaking machine JSON | `synced` | Chat `/status` now includes the active session persona's memory-layer summary; browser `/status` shows the recent persona's `PROFILE.md` / `INSIGHTS.md` summary card while JSON `/status` remains unchanged | Status is intentionally summary-only and operational; it does not dump full persona memory files into the status endpoint. |
| Structured write rules for profile/insight bullets | `synced` | Dream phase docs, admin/help text, and `/status` guidance all converge on `<!-- hahobot-meta: confidence=... last_verified=YYYY-MM-DD -->` with legacy `(verify)` markers kept compatibility-only | The rule is to touch one canonical bullet per fact/pattern rather than accumulating duplicate variants. |
| Memory-maintenance SOP as background hygiene | `synced` | Dream phase 1/2 reflection, idle compact, archive sidecars, metadata hygiene for profile/insight bullets | The local maintenance path is heavier-weight than GenericAgent's simpler autonomous memory loop. |
| Narrow autonomous background workflow loop | `local_extension` | Heartbeat, cron scheduler, Dream system job, gateway runtime status, and Star-Office push | Hahobot splits these responsibilities across cron / Dream / heartbeat rather than copying one GenericAgent autonomous scheduler abstraction. |
| Minimal single-surface local architecture | `intentional_divergence` | Hahobot keeps CLI, gateway, admin, status pages, channel adapters, and OpenAI-compatible API together | Richer operational surfaces are treated as part of the product, not as accidental complexity to remove for parity. |
| Skill derivation beyond draft creation | `watchlist` | Current flow stops at local draft creation and explicit overwrite via `--force` | Re-check whether we want later steps such as review helpers, packaging shortcuts, or admin UI promotion once there is real usage pressure. |
| Autonomous self-improvement beyond operator-visible jobs | `watchlist` | Current background behavior is bounded to Dream / heartbeat / cron and explicit config-driven jobs | Re-check only if GenericAgent's unattended improvement loop becomes concrete enough to justify a safe local analog. |

## Borrow Candidates From 2026-04-27 Audit

High-priority candidates now implemented locally:

- **Exec `pathAppend` hardening**: POSIX path append is env-backed through `HAHOBOT_PATH_APPEND`
  instead of raw shell interpolation.
- **LLM request timeout**: provider awaits are bounded by `HAHOBOT_LLM_TIMEOUT_S` /
  `NANOBOT_LLM_TIMEOUT_S` with a 300s default and `0` escape hatch.
- **Session timestamp anchors**: prompt history and compaction probes can include persisted message
  timestamps without changing the session file format.
- **Proactive session continuity**: cross-session message sends plus cron/heartbeat delivery record
  delivered assistant text into the target channel session.

Medium-priority candidates:

- **Local/LAN keepalive policy**: re-check custom/Ollama/vLLM endpoint detection and disable HTTP
  keepalive only where it demonstrably reduces stale socket failures.
- **Configurable consolidation ratio**: expose a bounded `agents.defaults.consolidationRatio` only
  if it can be explained in docs/admin and tested against archive/Dream behavior.
- **Lazy document imports and media envelopes**: useful quality/performance improvements, but should
  be ported per channel/filetype with focused tests rather than as broad WebUI parity.

Lower-priority / deliberate caution:

- **`ask_user` tool**: attractive for clarification flows, but adopting it safely requires a channel
  UX contract for CLI, Telegram/Discord/Slack/Feishu/etc., timeout/cancel behavior, and session-lock
  handling. Keep on watchlist until that cross-channel contract is designed.
- **Provider factory refactor**: borrow only if it materially reduces local provider-pool/runtime
  duplication; avoid churn that makes hahobot's richer hot-reload paths harder to reason about.

## Borrow Candidates From 2026-05-07 Audit

Implemented locally in this pass:

- **Tool-hint length control**: adopted upstream's `agents.defaults.toolHintMaxLength` so operators
  can widen or shorten tool-call progress hints without disabling `channels.sendToolHints`.
- **Whisper transcription retry and validation**: Groq/OpenAI audio transcription now retries
  transient HTTP/network failures, preserves `language` across attempts, and turns malformed
  successful responses into safe empty transcriptions.

Still worth re-checking before porting:

- **Per-channel progress overrides**: local runtime has global `channels.sendProgress` /
  `channels.sendToolHints`; borrow per-channel overrides only if a concrete channel needs a quieter
  or noisier default than the global setting.
- **Soft workspace / SSRF boundaries**: upstream now favors recoverable boundary failures in more
  places; local security errors are stricter and should be softened only where the agent can safely
  continue.
- **Provider/search additions**: Bedrock, Hugging Face, LongCat, OpenAI-compatible `extraBody`, and
  Olostep-style search need schema/provider/docs/admin treatment before becoming local features.
- **GenericAgent ACP/BBS/worker experiments**: watch for stable protocol ideas, but do not import
  another frontend or team-worker architecture into hahobot without a matching local ops need.

## Borrow Candidates From 2026-05-08 Audit

Implemented locally in this pass:

- **Future-task plan review gate**: mapped GenericAgent's subagent-review hardening onto
  hahobot's built-in workflow skills. `workflow-core`, `plan`, and `verify` now require
  independent review before executing generated future-task plans/TODOs and explicitly reject
  self-review as sufficient approval.

Intentionally skipped / watchlist:

- **OpenAI-compatible API SSE compression fix**: upstream removed aiohttp compression for real SSE
  streaming. Local `hahobot serve` still returns 400 for `stream=true`, so this remains covered by
  the existing non-streaming API divergence.
- **GenericAgent Textual TUI and ACP/frontend churn**: useful upstream product direction, but
  hahobot keeps runtime surfaces in CLI/gateway/admin/status and should not import another frontend
  stack without a local operator need.
- **claude-mem changelog-only update**: no new memory architecture idea to adopt.

## Borrow Candidates From 2026-05-19 Audit

Implemented locally in this pass:

- **Chinese rate-limit transient error markers**: nanobot added `"访问量过大"` (traffic overload) to
  its transient error marker list. Local `providers/base.py` now includes it in
  `_TRANSIENT_ERROR_MARKERS`, and the matching Chinese rate-limit phrase `"速率限制"` in
  `_RETRYABLE_429_TEXT_MARKERS`, so Chinese-endpoint rate-limit responses trigger retry instead of
  surfacing as hard failures.
- **Consolidator session-refresh guard**: nanobot fixed a race condition where
  `maybe_consolidate_by_tokens` could proceed with a stale session reference after AutoCompact
  truncated the session while the consolidation lock was being acquired. Local
  `agent/memory.py:maybe_consolidate_by_tokens` now refreshes the session via
  `self.sessions.get_or_create(session.key)` immediately after acquiring the lock.

Reviewed and intentionally skipped:

- **WebUI streaming / live file-edit activity / session-title polish**: WebUI-only changes; hahobot
  keeps runtime surfaces in the existing gateway/admin/status shell.
- **Ant Ling provider** (`ant_ling`, `https://api.ant-ling.com/v1`): new OpenAI-compatible provider
  (Ling-2.6-flash, Ling-2.6-1T). Add when there is real demand; requires schema/docs/admin wiring.
- **Model Preset wizard in onboard**: CLI onboarding wizard for selecting a model preset. hahobot
  has its own onboarding flow; revisit only if the interactive selection UX has concrete adoption
  pressure.
- **CLI reasoning token buffering**: nanobot buffers streaming reasoning tokens and flushes on
  newlines / sentence punctuation / 60+ chars to avoid one-token-per-line display. hahobot's CLI
  uses `_print_cli_progress_line` which does not yet have per-token reasoning streaming; revisit
  when reasoning streaming is added to the interactive CLI.
- **Background task LLM runtime resolver** (`LLMRuntime` + `LLMRuntimeResolver`): nanobot
  introduced a resolver abstraction so heartbeat and background tasks always fetch a fresh
  provider/model snapshot at call time instead of holding a static startup reference. hahobot's
  `HeartbeatService.apply_runtime_config` already handles model hot-reload; the resolver would
  additionally benefit pool-provider rotation. Port as part of a broader hot-reload or pool-provider
  improvement rather than in isolation.
- **GenericAgent TUI v2, ACP/BBS, hive-worker changes**: no runtime or memory ideas to adopt.

## Borrow Candidates From 2026-05-22 Audit

Implemented locally in this pass:

- **Exec stdin isolation**: `ExecTool._spawn` now launches the POSIX bash and Windows COMSPEC
  subprocesses with `stdin=asyncio.subprocess.DEVNULL`. A shell command that reads from stdin
  previously inherited the parent terminal and could hang the per-session lock; it now sees EOF
  immediately.
- **Streaming tool_call id dedup**: `OpenAICompatProvider.chat_stream` deduplicates reused
  `tool_call` ids before building `LLMResponse`. Some providers (Zhipu/GLM) reuse one id for
  parallel streaming tool calls, which would otherwise collide downstream tool messages.
- **History tool_call id dedup**: `_sanitize_messages` now assigns each `tool_call` within a
  message a unique normalized id and routes tool results back through a per-raw-id FIFO, so an
  assistant message carrying duplicate `tool_call` ids no longer produces an ambiguous
  assistant/tool-result pairing.

Reviewed and intentionally skipped / left on watchlist:

- **Shell guard URL path detection**: upstream added a negative lookbehind so `https://` URLs are
  not extracted as Windows drive paths. The local `_extract_absolute_paths` Windows regex still
  requires a backslash after the drive letter (`[A-Za-z]:\\...`), so URLs never matched locally and
  no change is needed.
- **Novita / Skywork / APIFree providers, Gemini/StepFun/MiniMax image generation, Signal
  channel**: new provider/channel surfaces; tracked on the watchlist, add only with real demand and
  full schema/docs/admin wiring.
- **Kimi/MiMo OpenRouter `reasoning.effort` injection and the Moonshot `reasoning_effort` drop**:
  both depend on upstream's Kimi/MiMo native-thinking injection, which has no local equivalent
  (`moonshot`/`xiaomi_mimo` carry no `thinking_style`). Revisit only if Kimi/MiMo thinking toggles
  are added locally.
- **Gateway cold-start optimization**: useful upstream perf work, but it is entangled with the
  WebUI/lazy-import boundary churn; re-check only if local gateway startup latency becomes a
  measured problem.
- **Coding-workflow tool contract / patch+session workflow changes**: upstream internalized a
  general tool-workflow contract prompt and tightened apply-patch/session tooling. Hahobot keeps
  workflow guidance in bundled skills (`workflow-core`, `plan`, `verify`); re-check only if a
  concrete local tool-recovery gap appears.

## Borrow Candidates From 2026-05-09 Audit

Implemented locally in this pass:

- **CLI surrogate sanitization**: mapped nanobot's Windows/prompt_toolkit history hardening onto
  hahobot's `SafeFileHistory` and interactive CLI dispatch path, preserving valid emoji while
  replacing malformed surrogate code points before persistence or message-bus entry.
- **Feishu topic multipart replies**: when Feishu metadata indicates a topic/thread, every split
  outbound part now uses the Reply API with the topic root/message id instead of only the first
  segment.
- **Whitespace-only provider text blocks**: adopted GenericAgent's stricter request cleanup by
  dropping blank multimodal text blocks before OpenAI-compatible/Anthropic/Responses conversion
  sees the request.

Reviewed and intentionally skipped / left on watch:

- **nanobot replay-window consolidation fix**: local token consolidation and persona rollover
  archive from the full unconsolidated tail (`session.messages[last_consolidated:]`) rather than
  from a replay-window slice, so there is no matching local replay-window gap to port.
- **nanobot WebUI/settings/image-generation churn**: useful upstream direction, but hahobot keeps
  local ops in the existing gateway/admin/status runtime and already has its own image-gen tool
  contract.
- **GenericAgent configure wizard, goal mode, and frontend churn**: no direct local parity target;
  revisit only if the ideas become runtime contracts rather than frontend implementation detail.
- **claude-mem homepage metadata fix**: tracked for audit freshness; no memory architecture change
  to adopt.

## Borrow Candidates From 2026-05-25 Audit

Implemented locally in this pass:

- **Preserve OpenAI-compat `tool_call` ids in non-streaming responses**: nanobot's
  `openai_compat_provider` non-streaming response parser now passes the upstream `tc_map.get("id")`
  (or `getattr(tc, "id", None)`) into `ToolCallRequest` instead of always minting a fresh
  `_short_tool_id`. Local `_sanitize_messages` will still normalize/dedupe ids before the next
  outbound request, so this is purely a "preserve correlation in the first stored assistant turn"
  change — useful for logs and any downstream consumer that compares pre-/post-sanitization ids.
- **Responses replay item-id dedup**: ported the upstream `_unique_item_id` helper into
  `hahobot/providers/openai_responses/converters.py`. Resumed conversations with duplicate
  `msg_*` / `fc_*` ids no longer get rejected by Codex while `call_id` (tool-result linkage)
  stays unchanged.
- **Per-hop WebFetch redirect SSRF check**: replaced the existing "validate only the final
  resolved URL after httpx followed redirects" behavior with `_get_with_safe_redirects`, which
  walks the chain manually (`follow_redirects=False`) and revalidates each `Location` against
  the SSRF policy before issuing the next request. Applied to both the image-pre-fetch and the
  readability fallback paths in `WebFetchTool`.

Reviewed and intentionally skipped / left on watchlist:

- **Exec config `timeout=0` = no limit** (`5b71f61f`): loosens a safety boundary
  (`_MAX_TIMEOUT=600` no longer caps the config-level value). Adopt only with explicit operator
  docs and admin-surface explanation; per-call LLM-supplied timeout stays capped either way.
- **Per-subagent sampling `temperature`** (`7a6cc657`): nice-to-have; `spawn(mode=...)` already
  enforces role boundaries via tool registry. Add only with a concrete persona/subagent need.
- **OpenAI `apiType` + `extraBody`** (`d4725954`, `c433d606`): operator-controllable Responses-vs-
  Chat-Completions selection plus an `extraBody` passthrough. Local routing already prefers
  Responses for GPT-5/o-series via heuristics + circuit breaker; adopt with schema/admin/docs
  treatment together.
- **Transcription `apiBase` normalization** (`ef2ef4f7`): only matters if a `channels.transcriptionApiBase`
  is added; local providers use hardcoded URLs today.
- **Image-gen provider breadth** (`3483121e` OpenAI/Codex, `3e6f9907` Zhipu, `84603f4c` Ollama,
  `e6587a8d` MiniMax mime, `a7b34422` Gemini base): per-provider adopt only with config/docs/admin
  treatment plus per-provider delivery tests.
- **MCP preset setup + capability mentions** (`704ac558`): WebUI Settings-driven flow. Same
  stance as the standalone browser-chat SPA divergence.
- **Apply-patch refactor + edits-only tightening** (`3d9f50a0`, `b0d30696`): hahobot does not
  ship the `apply_patch` tool; nothing to converge.
- **CLI Apps settings MVP + WebUI churn** (`e2d00ffc`, locale fills, activity-cluster polish):
  WebUI-only; hahobot keeps local ops in CLI/gateway/admin/status.
- **Shell-guard URL path detection revert** (`3f789bd9` revert of `65cecc01`): no change to
  port either direction; local regex was already URL-safe.
- **`claude-mem` `oh-my-issues` + `weekly-digests` skills** (v13.3.0): potentially portable as
  hahobot bundled workflow skills (GitHub issue clustering, ISO-week serial narrative). Track on
  watchlist pending operator demand; adapt selectively through hahobot's existing skill surfaces.
- **`nocturne_memory` boot URI presets + AntiGravity heartbeat** (v2.5.3): boot URI presets sit
  on top of the mandatory boot protocol that hahobot has already rejected as intentional
  divergence; AntiGravity heartbeat is IDE-integration-specific. Nothing to adopt.

## Borrow Candidates From 2026-06-10 Audit

Implemented locally in this pass:

- **MCP HTTP/SSE redirect-SSRF guard** (nanobot `ed0aeb1e`, adapted): nanobot blocks any MCP HTTP
  URL resolving to a private/internal address. Ported with an intentional narrowing — MCP server
  URLs are operator-configured in `config.json`, so blocking the configured URL would break local
  MCP servers (hahobot's own README HTTP example is `http://127.0.0.1:3211/mcp`). Both transport
  httpx clients carry a host-scoped `_make_mcp_redirect_validator(cfg.url)` request `event_hooks`
  validator that trusts the configured host (incl. loopback/LAN) and rejects only a redirect to a
  *different* host resolving to a private/internal address. This still closes the genuine vector (a
  configured-public server that redirects into the internal network / cloud metadata) without
  breaking the common local-MCP case. Tests in `tests/agent/test_mcp_ssrf.py`.
- **Empty-string `reasoning_content` preservation** (nanobot `05de864f`): replaced truthiness
  checks with `is None` in `openai_compat_provider._parse` (dict path lines around `msg0` plus the
  SDK-object `getattr(msg, "reasoning_content", None) or None` path) so an explicit `""` survives.
  hahobot's request-side already backfills `""` for assistant turns missing the key, but the parse
  side now also faithfully preserves it. Tests added to `tests/providers/test_reasoning_content.py`.
- **SQLite derived-cache concurrency pragmas** (nocturne `52b47f4d`): added a `_connect()` helper to
  `memory_facts_sqlite.py` and `history_sqlite.py` applying `journal_mode=WAL` / `busy_timeout=5000`
  / `synchronous=NORMAL` (+ `timeout=5.0`). Purely defensive for rebuildable derived caches; markdown
  stays the source of truth.

Reviewed and intentionally skipped / left on watchlist:

- **Tool-call validation strictness** (nanobot `0a396aa6`): registry refactor — reject near-miss
  tool names without executing the suggestion, require object-shaped params, and count only
  *successful* tool executions in `tools_used`. hahobot's `ToolRegistry.prepare_call` differs and the
  "track only successful executions" piece is a behavior change to skill `success_count` accounting.
  Re-evaluate when touching the registry; port the success-only counting carefully against hahobot's
  skill-usage writeback.
- **Feishu mention hardening** (nanobot `c574b028` + `894811db`): word-boundary mention replacement
  (`re.escape(key)(?=\s|$)` instead of bare `text.replace(key, ...)`) and a `_strip_leading_bot_mention`
  pass before slash-command routing. hahobot's `_replace_mention` / `_is_bot_mentioned` are shaped
  differently and this is command-routing behavior that cannot be tested against real Feishu offline.
  Port with a focused channel test when a Feishu operator need appears.
- **Email IMAP post-action handling** (nanobot `ec5460d2` + `4369eb20` + `6de8d7f5`): configurable
  IMAP MOVE / UID-expunge / `postActionExpunge` gating of broad expunge. A real email-channel feature;
  adopt with schema/docs/admin treatment when there is operator demand (matches the email-channel
  stance).
- **OpenAI-compatible `extra_query`** (nanobot `28f3a20d`): per-request query-param passthrough.
  Same stance as the already-watchlisted `apiType` + `extraBody` — adopt with schema/admin/docs
  together, not as speculative breadth.
- **Transcription provider breadth** (nanobot `f3eb2aa0` AssemblyAI, `c20ecc52` Xiaomi MiMo ASR,
  `0eb3010e` configurable STT model + OpenRouter, `9c812803` shared voice-input refactor): provider
  breadth; add per-provider only with real demand and full schema/docs/admin wiring.
- **Custom image-generation provider** (nanobot `748b28da` + hardening `ae17a79b` / `d435cb0b`):
  same per-provider image-gen stance as the already-watchlisted OpenAI/Codex/Zhipu/Ollama/Gemini
  backends — needs the local `tools.imageGen` contract plus delivery tests.
- **SDK MCP-connection teardown** (nanobot `57fa37dc`): closes MCP connections from the `Nanobot`
  facade. hahobot manages MCP lifetimes through the shared `AsyncExitStack`; re-check only if the
  SDK facade grows an explicit close/teardown contract.
- **Weixin/Telegram DM pairing** (nanobot `3da68ac7`): pairing-flow fix; hahobot has no equivalent
  pairing concept, same stance as the deferred QQ C2C pairing-code item.

Reject — intentional divergence:

- **claude-mem opt-in usage telemetry** (`4bdea1e2` + `217e2809` + `f1e84814`, v13.5.x): anonymous
  analytics / person profiles / install-funnel capture. hahobot's memory is the local workspace with
  zero runtime dependency; outbound usage analytics is rejected for the same source-first / local-only
  reason as the graph-DB and standalone-WebUI divergences.
- **WebUI chat-fork history** (nanobot `03bca4c0` … `1b5f5b94`) and **desktop shell** (`ab9f4997`):
  standalone browser-chat / desktop-app surfaces; same divergence as the existing standalone WebUI row.

## Borrow Candidates From 2026-06-05 Audit

Implemented locally in this pass:

- **Consolidated offset durability** (nanobot `0307ee6` + `13178f3`): `Session.__post_init__` now
  resets a non-integer or out-of-range `last_consolidated` to `0`. A corrupt offset previously
  could either crash `get_history()` slicing (non-int) or silently hide every message (offset past
  the message tail). Regression coverage in `tests/session/test_consolidated_offset_clamp.py`.
- **MCP terminated-session auto-reconnect** (nanobot `e9145b7` + `d0eba7c`): the long-watchlisted
  "MCP transient reconnect retry" item, originally ported onto hahobot's then-shared
  `AsyncExitStack` + three-wrapper layout rather than copied verbatim. `hahobot/agent/tools/mcp.py`
  added
  `_is_session_terminated` (markers "session terminated"/"connection closed" in `str(exc)` and
  `exc.error.message`), a shared `_MCPWrapperBase._refresh_session_after_termination` that
  reconnects at most once per `execute()`, a per-server `_MCPServerConnection` coordinator
  (`asyncio.Lock` + generation counter so concurrent terminated calls cause exactly one rebuild and
  the rest adopt the fresh session), and a factored-out `_open_session(name, cfg, stack)` transport
  helper shared by initial connect and reconnect. The 2026-07-15 owner-task hardening replaced the
  shared transport lifetime while preserving these reconnect semantics. Tests remain in
  `tests/agent/test_mcp_reconnect.py`. Minor side effect:
  a misconfigured server (no command/url, unknown transport) now surfaces through the outer
  connect-error handler instead of a dedicated skip-warning; functionally equivalent (server is
  still skipped and the loop continues).

- **Session-archive durability cluster** (nanobot `72fb642e` duplicate-archive/message-loss,
  `baffd6ef` `last_consolidated` tracking, `0e370241` idle-compact drop archival): investigated
  hahobot's `agent/autocompact.py` `_split_unconsolidated` + `session/manager.py`
  `retain_recent_legal_suffix` and found the cluster **not applicable**. All three upstream bugs
  come from nanobot's non-contiguous retention branch; hahobot retains a strictly contiguous suffix,
  so `tail[:cut]` is exactly the dropped set and `max(0, lc - dropped)` is the correct offset in
  both `dropped ≤ lc` and `dropped > lc` cases. No code change needed; added guard test
  `tests/session/test_retain_suffix_partition.py` to lock the contiguous-partition invariant so a
  future non-contiguous refactor would surface the bug locally instead of silently losing messages.
- **Email progress-message suppression** (nanobot `cbf1ede`): `EmailChannel.send()` now returns
  early for any `_progress` message (after logging at debug), so progress/tool-hint updates no
  longer send a near-empty email after each tool call. Email was the only channel whose send path
  did not already guard `_progress` (matrix/slack/weixin/feishu/telegram/discord all do). The bug is
  reachable with `channels.sendProgress=True` (default) or `channels.sendToolHints=True`, since
  non-delta progress messages reach `EmailChannel.send()` via `ChannelManager._send_once`. Tests in
  `tests/channels/test_email_channel.py::test_send_skips_progress_messages`.

Reviewed and intentionally skipped / left on watchlist:

- **Run-level agent hook lifecycle** (nanobot `2ea2260` + `8933da1` + `3945453`): a hook feature
  (per-run snapshot isolation), not a fix. Map onto hahobot's `agent/hook.py` only if a concrete
  per-run hook-isolation need appears.
- **WebSocket turn-close-after-error** (nanobot `0042f68f`): depends on nanobot's
  `_runtime_events()` / `turn_completed` event-decoupling refactor that hahobot does not share;
  re-check only if the local websocket channel grows the same runtime-event contract.
- **QQ C2C pairing-code send** (`7c38083`) and **DingTalk `group_user_isolation`** (`da0aafcf`):
  channel features; adopt per channel only with schema/docs/multi-instance treatment and a concrete
  operator need. See the new-feature evaluation section below for the per-item verdicts. (Email
  *progress* suppression `cbf1ede` and email *outbound media* `25bb053`+`b2ae5d9` were both ported
  this pass — see above and the snapshot rows.)
- **`/update` uv-pip fallback** (nanobot `a37e58a` + `c2e9064` + `c77ca16` + `6d827ef`): verified
  **not applicable**. The upstream fix lives in nanobot's CLI Apps installer
  (`apps/cli/service.py`), which installs third-party app packages via `pip` and now falls back to
  `uv pip` when `pip` is unimportable. hahobot ships no CLI Apps feature (no `hahobot/apps`; Apps/
  WebUI is an intentional divergence), and its `/update` (`hahobot/utils/self_update.py`
  `perform_self_update`) is `uv`-exclusive (`git pull --ff-only` + `uv sync --locked --all-extras`)
  with no pip code path — it already errors cleanly via `update_error_uv_missing` when `uv` is
  absent. The only `pip` strings in the codebase are user-facing "Run: pip install ..." hints for
  optional deps, never executed. Nothing to port.
- **Azure AAD provider auth** (nanobot `ba3fa38`) and **two-phase Dream → simple cron refactor**
  (`d1a94da`): provider-breadth / Dream-internal churn; track only with concrete demand. hahobot
  recently folded `/dream-{log,restore}` into `/dream` subcommands (`65773ece`) on its own design.
- **GenericAgent `6f71212` malformed-log session preview**: reinforces the existing
  `fa8d7d62` `_fix_messages` watchlist item for the next memory-write/history-robustness revisit.
- **claude-mem `cf8d361` SQLite handle-close-on-repair**: defensive idea for their TS impl; if the
  local `memory.archive.indexBackend="sqlite"` derived cache ever grows a schema-repair path, mirror
  the close-on-error discipline. No action this pass.

## Watchlist New-Feature Evaluation (2026-06-05)

After the small-fix ports above, the remaining nanobot watchlist items are *new features* (not
fixes). They were evaluated against hahobot's existing surfaces and tiered by whether they fill a
real local gap, how cleanly they fit, effort, and risk. Only Tier 1 was implemented this pass.

**Tier 1 — real capability gap, implemented this pass:**

- **Email outbound media attachments** (`25bb053` + `b2ae5d9` size bound + `82a3fd0` tests):
  `OutboundMessage.media: list[str]` already exists and every other channel can deliver media, but
  `EmailChannel._smtp_send_message` ignored `msg.media`, so agent-generated artifacts (`image_gen`,
  `/scene`, etc.) sent to an email user were silently dropped. Email already handles *inbound*
  attachments; this closes the outbound side. Smallest, most fix-like item — selected and
  implemented this pass (see the snapshot row and the Already-Synced list). Adopted the `b2ae5d9`
  per-file size bound from the start.

**Tier 2 — clean fit, but defer until a concrete need exists:**

- **Azure AAD provider auth** (`ba3fa38`): hahobot already ships `azure_openai_provider.py` +
  registry + schema, so this is a self-contained enhancement (fall back to `DefaultAzureCredential`
  when `apiKey` is empty; async bearer token scoped to `cognitiveservices.azure.com`). ~60–100 LOC
  but pulls in the heavier optional `azure-identity` dependency and only matters for enterprise
  Azure managed-identity / Entra ID deployments. Adopt on demand with schema/docs treatment, per the
  provider-breadth stance.
- **Run-level agent hook lifecycle** (`2ea2260` + `8933da1` + `3945453`): nanobot adds
  `before_run`/`after_run`/`on_error`/`on_finally` + `AgentRunHookContext`, wrapping `_run_core()`
  in try/except/finally — self-contained (~150–250 LOC), low risk. hahobot's `AgentHook` is
  iteration-level only (`before_iteration`/`on_stream`/`after_iteration`/…). No current hook needs
  run-level metrics (local hooks are SubagentHook injection + progress), so adding four no-op
  methods now is speculative API surface. Build it when a consumer appears (e.g. run-level events
  for `ExternalHookBridge`).

**Tier 3 — defer (niche or locally coupled):**

- **DingTalk `group_user_isolation`** (`da0aafcf`): ~3 lines upstream, but NOT a 3-line port locally.
  hahobot's group `chat_id = f"group:{conversation_id}"` doubles as both the session key and the
  reply-routing target (send strips the prefix via `chat_id[6:]` to get the conversation id). A naive
  `group:{cid}:{sender}` key would feed an invalid conversation id to the reply path and break group
  replies. Proper support must decouple session key from reply target, and ideally be a cross-channel
  per-user-in-group policy (feishu/slack/etc.), not a DingTalk-only flag. Defer until requested.
- **QQ C2C pairing-code for unauthorized users** (`7c38083`): handles QQ's official C2C
  "user must pair first" restriction by invoking the handler with empty content + `is_dm=True`.
  hahobot's QQ channel has no authorization/pairing concept today, so this is not a small port but a
  new framework. Niche, platform-specific, hard to test offline. Defer until a QQ official C2C
  deployment actually hits the unauthorized-user case.

**Reject — intentional divergence:**

- **Two-phase Dream → simple cron + `process_direct(ephemeral=True)`** (`d1a94da`): this is nanobot
  *simplifying* its Dream (removing the ~300-line two-phase class). hahobot's Dream is intentionally
  richer — `dream_phase1.md` / `dream_phase2.md`, the `hahobot-meta` confidence/last_verified
  contract, PROFILE/INSIGHTS layering, and the recently reworked `/dream` subcommands (`65773ece`).
  Adopting the simplification would *remove* hahobot's more advanced memory hygiene. The `ephemeral`
  TurnContext idea (run an agent turn without history writes) is mildly interesting but not worth the
  loop/context/template churn. Mark as intentional divergence. (`be2e0172` sustained-goal iteration
  budget likewise depends on the not-yet-adopted `long_task` / `goal_active_predicate` feature.)

## jiuwenswarm Architecture Review (2026-06-05)

`openJiuwen/jiuwenswarm` (Apache-2.0, hosted on atomgit) is a multi-channel Python agent framework
from the Huawei/openJiuwen ecosystem. It integrates Web, Feishu, Huawei Xiaoyi (小艺), Discord, and
WhatsApp; targets Huawei Cloud MaaS plus other LLM providers; and ships PLAN/AGENT/CODE/TEAM
operating modes, self-evolving skills, experience-based memory with context compression, a
`jiuwenbox` sandbox execution environment, and multi-instance / distributed Team mode.

Decisions from this review:

- **Already adopted: Huawei Xiaoyi A2A channel.** Ported as `channels.xiaoyi`
  (`hahobot/channels/xiaoyi.py`, commit `19b1bbe6`): outbound A2A WebSocket client, HMAC-SHA256
  `x-sign` auth, `clawd_bot_init` handshake, 20s app heartbeat + 5s per-session heartbeat, inbound
  `message/stream` → bus, outbound `artifact-update` envelopes. This is the one direct code port.
- **Map onto existing surfaces (not mirrored): PLAN/AGENT/CODE/TEAM modes.** hahobot expresses the
  same separation through bundled workflow skills (`plan`, `verify`, `workflow-core`) plus
  `spawn(mode="explore"|"implement"|"verify")` and subagent role models rather than a single
  global mode switch. Re-evaluate only if a coarse user-facing mode toggle proves clearer than the
  skill/subagent split.
- **Map onto existing surfaces: self-evolving skills + experience memory.** hahobot already has
  operator-reviewed `/skill derive`, lifecycle metadata (`triggers` / `success_count` / `last_used`
  / `supersedes`), query-aware top-k skill summaries, and an `experience` memory tag for distilled
  task patterns. jiuwenswarm's automatic skill evolution is the same family as the Dream
  auto-promotion that hahobot intentionally keeps operator-visible — see the Dream skill-discovery
  divergence row. No change.
- **Watchlist: `jiuwenbox` sandboxed execution.** A dedicated sandbox runtime for tool/code
  execution is stronger isolation than hahobot's current `tools.exec` (workspace restriction +
  explicit env allowlist + stdin isolation). Track as a possible future hardening target; do not
  adopt a separate sandbox service speculatively.
- **Watchlist / likely divergence: distributed Team mode.** Multi-agent distributed orchestration
  across machines is a much larger architecture than hahobot's local-first cron / heartbeat / Dream
  / `spawn` model. Treat as inspiration only; a distributed coordinator is out of scope without a
  concrete operator need.
- **Intentional divergence: Huawei Cloud MaaS as a first-class platform assumption.** hahobot stays
  provider-neutral through `providers.*` / `providerPool`; a MaaS backend would be just another
  OpenAI-compatible provider entry if demand appears, not a platform assumption.

Net: jiuwenswarm overlaps hahobot heavily in intent (multi-channel local agent with memory and
skills) but diverges in platform framing (Huawei MaaS, distributed Team mode, dedicated sandbox).
The one concrete code dependency is the Xiaoyi channel, already ported. Everything else is tracked
as ideas mapped onto hahobot's existing skill/subagent/memory/exec surfaces.

## GenericAgent Adoption Notes

- Hahobot now covers the two previously open GenericAgent gaps that motivated adding it as an
  upstream here: first-class workflow SOP skills and local skill derivation from successful runs.
- The workflow skills now also include a guardrail from the 2026-05-08 GenericAgent audit:
  generated future-task plans/TODOs remain drafts until independently reviewed, preferably through
  `spawn(..., mode="verify")`, and self-review must not be treated as permission to execute them.
- Local follow-up work on skill accumulation now intentionally adds lifecycle guardrails instead of
  pushing further toward Hermes-style unattended self-growth:
  - derived skills seed explicit lifecycle metadata
  - runtime skill exposure is query-scoped and top-k bounded
  - `supersedes` can hide replaced skills from the shared summary
  - `/skill lint` stays read-only and operator-visible
- The adopted parts were intentionally mapped onto existing hahobot surfaces:
  - skills for SOP distribution
  - subagent modes for bounded role separation
  - `working_checkpoint` for in-flight task state
  - `/skill derive` for operator-reviewed skill accumulation
- Memory-layer visibility is now also aligned end-to-end:
  - Dream prompt sees current `PROFILE.md` / `INSIGHTS.md` plus metadata summaries
  - admin persona page shows the same layers' metadata cards
  - chat and browser `/status` expose summary-only operational views of those layers
  - docs/runtime guidance all converge on the same `hahobot-meta` write contract
- Areas still left on the watchlist are not "missing parity bugs"; they are explicit product
  choices to avoid introducing unattended self-modification or an extra autonomous loop before the
  operational need is proven.

## nocturne_memory Memory-Architecture Review (2026-05-19)

`Dataojitori/nocturne_memory` is a graph-backed long-term memory MCP server: `Node` (concept,
persistent UUID) → `Memory` (versioned content, chained via `migrated_to`) → `Edge` (parent→child
relationship) → `Path` (materialized URI cache). It uses URI addressing (`core://nocturne/identity`),
per-entry disclosure triggers, patch-only updates, a changeset audit trail, and a React review
dashboard. It explicitly rejects vector RAG in favor of agent-controlled first-person memory.

Decisions from this review:

- **Adopted: append-only memory writes.** nocturne's `update_memory` has no full-replacement mode
  by design. hahobot's Consolidator `save_memory` previously requested a full `memory_update`
  markdown blob, so a truncated or malformed LLM response could overwrite all of `MEMORY.md`.
  `save_memory` now takes an optional `new_facts` fragment appended via `MemoryStore.append_memory`
  (length-capped, private-stripped), and `MemoryStore.write_memory` is atomic. The Consolidator
  path is fast append-only archival; deduplication and compaction stay with Dream's incremental
  edits. Because that division of labor depends on Dream actually compacting the append-grown
  file, the `dream_phase1.md` / `dream_phase2.md` prompts were also updated to explicitly flag
  overlapping/near-duplicate MEMORY.md bullets and repeated headers and merge them into a coherent
  structure — making "Consolidator appends, Dream compacts" an explicit guarantee rather than
  implicit best-effort. Implemented 2026-05-19.
- **Consider later (watchlist): addressable memory entries.** Making each `PROFILE.md` /
  `INSIGHTS.md` bullet a unit with a stable id + metadata (extending the existing `hahobot-meta`
  comment) would enable per-entry versioning, ranked recall, and optional disclosure triggers
  without leaving Markdown. Larger scope; pair with a recall refactor in `context.py`.
- **Reject (intentional divergence): graph DB backend.** Same source-first reasoning as the
  claude-mem Chroma divergence — human-readable, git-diffable Markdown stays the source of truth;
  any index (FTS, embeddings, relationships) must be a rebuildable derived layer.
- **Reject (intentional divergence): separate memory service + mandatory boot protocol.** hahobot's
  memory is the workspace (zero runtime dependency) and core layers load always-on, which does not
  depend on the model remembering to call a recall tool.

Net: nocturne validates hahobot's layered, file-first memory direction. The actionable takeaway is
write safety on the Consolidator path, not a backend replacement. The optimal target stays the
four-layer model (always-on identity / Dream-maintained semantic layer / append-only episodic
archive / rebuildable derived index) over inspectable Markdown — an in-place evolution, not a
replacement.

## Already Synced From Upstream nanobot

These are the upstream-facing items that are already present locally and should normally be treated
as "do not re-port unless upstream changes again":

- Telegram streamed reply throttling is config-backed through `channels.telegram.streamEditInterval`.
- Discord streamed final replies use the same edit-then-finalize model and keep related UX knobs
  together.
- Cron job state keeps persisted last-run status plus bounded run-history records instead of
  dropping manual/external execution context on reload.
- Hook composition supports explicit `reraise` semantics while preserving compatibility behavior.
- Direct OpenAI reasoning requests use Responses-first routing with compatibility fallback.
- Runtime tool hints format shell commands more robustly, including quoted paths, repeated calls, and
  configurable visible length through `agents.defaults.toolHintMaxLength`.
- Groq/OpenAI Whisper transcription retries transient failures and validates malformed responses
  before channel adapters fall back to an empty transcription.
- The main agent now has a read-only `self_inspect` tool that exposes runtime/session/tool/subagent state without allowing in-band self-mutation.
- Shell exec passthrough remains explicit through `tools.exec.allowedEnvKeys`, and local admin/docs
  surfaces expose that knob instead of hiding it in raw JSON only.
- The runtime now supports bounded `.ipynb` cell edits through `notebook_edit`, and implement-mode
  subagents receive the same tool while explore/verify workers stay read-only.
- Session storage now keeps atomic full rewrites for rewrite-heavy paths and can recover usable
  history from corrupt JSONL during load/list flows.
- Interrupted turns are recovered before the next request: runtime checkpoints are replayed,
  plain-text user prompts are persisted up front, and orphaned early-persisted user turns are
  closed with an interruption placeholder instead of leaving illegal session tails.
- Subagent completion follow-ups are written into durable session history before the next model
  call, keyed by `subagent_task_id` so retries/recovery do not duplicate the same announce block.
- Proactive auto-compact skips sessions that still have an active agent task, so long-running
  turns are not archived out from under themselves.
- Older tool results are compacted on demand before the next model call when long turns threaten
  prompt budget.
- Provider request sanitation recovers a trailing assistant message as a user message when that is
  the only non-system content left after alternation repair.
- Direct OpenAI Responses fallback now uses a short-lived compatibility circuit breaker so repeated
  unsupported-probe failures do not recur every turn.
- Provider-specific thinking toggles are centralized through `ProviderSpec.thinking_style`, covering
  DashScope `enable_thinking`, DeepSeek/VolcEngine/BytePlus `thinking.type`, MiniMax
  `reasoning_split`, and DeepSeek's legacy assistant `reasoning_content` backfill.
- GitHub Copilot GPT-5/o-series routing uses the Responses path rather than falling back to an
  incompatible chat-completions probe.
- Anthropic message normalization now matches the stricter upstream invariants: no leading
  assistant, no trailing assistant prefill, and no empty message array fallback unless rerouting
  would create an invalid `tool_use`-inside-user request.
- Anthropic requests already support `reasoningEffort=adaptive`, mapping it to Anthropic adaptive
  thinking without inflating token budgets or leaving incompatible temperature handling behind.
- Anthropic Opus 4.7 requests omit the now-rejected `temperature` parameter, and `tool_result`
  blocks convert nested `image_url` content before API submission.
- Memory/history prompt pollution is bounded: recent history, LLM-written summaries, and raw archive
  fallbacks all have defensive character caps before they can enter future prompts.
- `/stop` cancellation now materializes the latest runtime checkpoint into session history
  immediately instead of waiting for the next inbound turn to trigger recovery.
- Web search supports Brave, SearXNG, and DuckDuckGo, and DuckDuckGo searches are serialized at the
  tool-runner layer when concurrent tool execution is enabled.
- The built-in WebSocket server channel is available through `channels.websocket`.
- Telegram inline keyboards are available through `channels.telegram.inlineKeyboards`, with safe
  callback-data truncation and text fallback when keyboards are disabled.
- `read_file` can extract text from `.docx`, `.xlsx`, and `.pptx` documents without changing the
  binary/image delivery contract.
- Voice transcription can pass optional ISO-639 hints through `channels.transcriptionLanguage`, and
  the field hot-reloads alongside `channels.transcriptionProvider`.
- The built-in OpenAI-compatible API accepts JSON or multipart requests with inline/uploaded file
  payloads; text-like attachments are extracted into prompt context, while binary/image inputs are
  kept as stable placeholders on the direct path.
- `agents.defaults.disabledSkills` excludes selected skills from main-agent and subagent summaries.
- Idle session auto compact is available through `agents.defaults.idleCompactAfterMinutes`, with
  the legacy `sessionTtlMinutes` alias still accepted on load.
- MCP server configs support `enabledTools` so one server can register all, none, or only a named
  subset of wrapped/raw MCP tools.
- MCP server connections already expose tools, resources, and prompts through the same local tool
  registry, with resource/prompt wrappers kept read-only.
- Version resolution prefers `importlib.metadata` and falls back to `pyproject.toml` in source trees.
- Workspace/runtime behavior keeps the rename compatibility layer alive for `nanobot` entrypoints and
  imports.
- Chinese rate-limit responses from providers that return `"访问量过大"` or `"速率限制"` are now
  treated as transient/retryable errors rather than hard failures.
- `maybe_consolidate_by_tokens` refreshes its session reference after acquiring the consolidation
  lock, preventing AutoCompact from being silently undone by a concurrent consolidation run holding
  a stale session object.
- Shell exec subprocesses are spawned with `stdin=asyncio.subprocess.DEVNULL` so a command reading
  from stdin sees EOF immediately instead of hanging on the inherited terminal.
- Reused `tool_call` ids are deduplicated both in streaming responses and during history
  sanitization, so providers that emit one id for parallel calls cannot create an ambiguous
  assistant/tool-result pairing.
- Non-streaming OpenAI-compat response parsing preserves the original upstream `tool_call` id
  when present (instead of always minting a fresh `_short_tool_id`), so log correlation and
  downstream tool-result linkage stay readable.
- Responses-API converter routes assistant `message` and `function_call` items through
  `_unique_item_id`, so resumed Codex conversations with duplicate `msg_*` / `fc_*` items no
  longer get rejected while `call_id` linkage stays intact.
- `WebFetchTool` validates every redirect hop's resolved IP via `_get_with_safe_redirects`
  before issuing the next request, not just the final URL after httpx has silently followed
  the chain.
- The Codex streaming httpx client no longer hardcodes a 60s timeout — anthropic,
  openai_compat, and openai_codex providers share `LLMProvider._stream_idle_timeout_s()`,
  which reads `HAHOBOT_STREAM_IDLE_TIMEOUT_S` (default 90s). The upstream `NANOBOT_*` env
  var is intentionally not honored.
- `Session.__post_init__` resets a non-integer or out-of-range `last_consolidated` offset to `0`,
  so corrupt session metadata cannot crash history slicing or silently hide every message past the
  offset (ported from nanobot `0307ee6` / `13178f3`).
- Terminated MCP sessions auto-reconnect once per tool/resource/prompt call before falling back to
  the existing error-string behavior, with a per-server coordinator ensuring a single rebuild under
  concurrency (ported from nanobot `e9145b7` / `d0eba7c`).
- The email channel skips `_progress` messages in `send()`, so progress/tool-hint updates do not
  send a near-empty email after each tool call (ported from nanobot `cbf1ede`).
- The email channel attaches `OutboundMessage.media` files to outbound SMTP messages (mimetype-
  guessed, bounded by `max_attachments_per_email` / `max_attachment_size`), so agent-generated
  artifacts reach email users (ported from nanobot `25bb053` + `b2ae5d9`).
- MCP `sse`/`streamableHttp` connections trust the operator-configured server host (incl.
  localhost/LAN) but reject a redirect to a *different* host resolving to a private/internal address
  via a host-scoped httpx request event hook, closing the redirect-to-internal vector without
  breaking local MCP servers (adapted from nanobot `ed0aeb1e`).
- `openai_compat_provider._parse` preserves an explicit empty-string `reasoning_content` instead of
  coercing it to `None`, so strict providers that require the key on every assistant turn do not
  reject the next request (ported from nanobot `05de864f`).
- The derived SQLite FTS caches (`facts.sqlite`, archive `index.sqlite`) open with
  `journal_mode=WAL` / `busy_timeout=5000` / `synchronous=NORMAL`, so concurrent
  gateway/CLI/Dream/`memory index rebuild` access no longer races into "database is locked"
  (adopted as a nocturne_memory idea, `52b47f4d`).

## Intentional Local Differences

These are local choices. When upstream behaves differently, that is not automatically a bug:

- Hahobot is not a thin mirror of `nanobot`; it is a workspace-first local runtime with companion
  and persona workflows layered on top.
- The rename transition is conservative: legacy config is copied into the hahobot path instead of
  moved, and existing legacy default workspaces are preserved.
- The local project keeps `PROFILE.md` and `INSIGHTS.md` as separate memory layers rather than
  treating all long-term user/context data as one flat store.
- `GenericAgent` is treated as an ideas upstream, not a strict structural upstream: hahobot keeps
  richer runtime surfaces such as multi-channel delivery, admin/status pages, review/doctor
  commands, MCP wiring, and hot-reloadable tool/runtime policy instead of converging on a
  deliberately minimal single-loop architecture.
- Admin, gateway status, Star-Office integration, companion doctor, and local session inspection
  are first-class local ops features even when upstream does not have equivalents.
- Hermes-style dashboard/webui is intentionally not mirrored as a second UI stack; equivalent local
  operational surfaces stay in the existing gateway admin and `/status` endpoints, and related
  page layouts are folded into the local Jinja-admin shell instead of shipping upstream's separate
  browser chat SPA.
- Dream-driven skill accumulation stays operator-reviewed through `/skill derive`; local default is
  not to let Dream auto-write or auto-promote new skills in the background.
- Skill hygiene also stays operator-reviewed: local runtime may hide superseded skills from prompt
  summaries, but it does not auto-delete, auto-merge, or silently rewrite skills in the
  background.
- The local OpenAI-compatible API intentionally remains non-streaming even though upstream added SSE
  support for `stream=true`; keeping the contract stable matters more than feature parity there.
- Gateway chat surfaces intentionally expose local `/session`, `/repo`, `/review`, and `/compact`
  controls even though upstream parity is tracked primarily at the runtime/tool layer.
- Extension priority is currently `skills + MCP + hook bridge`; do not add a separate plugin
  framework unless there is a concrete gap those surfaces cannot cover cleanly.
- Memory stays file-first: human-readable, git-diffable Markdown is the source of truth, and any
  index (FTS, embeddings, graph relationships) is a rebuildable derived layer. Graph-DB or
  separate-service memory backends (nocturne_memory style) are rejected for the same reason as the
  claude-mem Chroma divergence; core memory layers also load always-on rather than behind a
  model-invoked boot/recall protocol.
- Versioning and release tags are decoupled from `nanobot`. Hahobot runs its own `v0.x` line
  starting at `v0.1.0`; upstream nanobot version tags (`v0.1.x`–`v0.2.x`) are **not carried** in
  this repo and were removed from local/origin. The `nanobot-upstream` / `genericagent-upstream`
  remotes are set with `tagOpt = --no-tags`, so `git fetch` never re-imports their tags and the
  `v*` tag namespace stays exclusively hahobot's. GitHub Releases are cut from `origin`
  (HuaGCS/Hahobot) against `v*` tags. The nanobot version history itself lives only here, as this
  note — not as tags in the repo.

## Watchlist For Next Upstream Sync

- The 2026-06-10 pass ported the MCP HTTP/SSE URL SSRF guard (nanobot `ed0aeb1e`), empty-string
  `reasoning_content` preservation (nanobot `05de864f`), and the SQLite derived-cache concurrency
  pragmas (nocturne `52b47f4d`). Next nanobot pass should weigh: tool-call validation strictness
  (`0a396aa6`, registry refactor + success-only `tools_used` counting), the Feishu mention hardening
  (`c574b028` + `894811db`, port with a channel test), the email IMAP post-action handling
  (`ec5460d2` + `4369eb20` + `6de8d7f5`), OpenAI-compatible `extra_query` (`28f3a20d`, pair with the
  existing `apiType`/`extraBody` item), the transcription provider breadth (`f3eb2aa0` AssemblyAI /
  `c20ecc52` Xiaomi MiMo ASR / `0eb3010e` configurable STT + OpenRouter / `9c812803` shared
  voice-input), the custom image-generation provider (`748b28da`), the SDK MCP-teardown
  (`57fa37dc`), and Weixin/Telegram DM pairing (`3da68ac7`). claude-mem v13.5.x added only opt-in
  usage telemetry (rejected as a local-only/source-first divergence). GenericAgent `19875716`
  added a cross-session "project mode" memory plugin that overlaps hahobot's `PROFILE.md` /
  `INSIGHTS.md` / Memorix workspace-memory layering — re-evaluate only if a coarser project-memory
  toggle proves clearer than the existing layering. See the 2026-06-10 borrow-candidates section
  for per-item rationale.
- The 2026-06-05 pass ported the `last_consolidated` offset clamp (nanobot `0307ee6` / `13178f3`)
  and the terminated-MCP-session auto-reconnect layer (nanobot `e9145b7` / `d0eba7c`), and verified
  the session-archive durability cluster (`72fb642e` / `baffd6ef` / `0e370241`) is **not applicable**
  to hahobot's contiguous retention (guard test added; see the snapshot row and borrow-candidates
  section), and verified the `/update` uv-pip fallback (`a37e58a` + `c2e9064` + `c77ca16` +
  `6d827ef`) is **not applicable** — hahobot's `/update` is `uv`-exclusive and ships no CLI Apps
  installer. Next nanobot pass should weigh:
  run-level agent hook lifecycle (`2ea2260` + `8933da1` + `3945453`) and the QQ/DingTalk channel
  features (email *progress* suppression `cbf1ede` and *outbound media* `25bb053`+`b2ae5d9` were
  ported this pass), Azure AAD
  provider auth, and the two-phase Dream → simple-cron refactor. See the new-feature evaluation
  section for the Tier-2/3/reject rationale on the deferred items. The WebSocket turn-close-after-error
  fix (`0042f68f`) is coupled to nanobot's `_runtime_events()` refactor and is not portable as-is.
- `jiuwenswarm` (atomgit) entered the ledger this pass with its own architecture review. The one
  concrete code dependency (Huawei Xiaoyi A2A channel) is already ported. Re-check its
  `jiuwenbox` sandbox exec and distributed Team mode only if local exec hardening or multi-machine
  orchestration becomes a concrete need; PLAN/AGENT/CODE/TEAM modes and self-evolving skills are
  already mapped onto hahobot's skill/subagent surfaces. Because it is hosted on atomgit, future
  diffing relies on web fetches rather than the GitHub commit API.
- The 2026-05-28 pass synced the Codex streaming-idle timeout under
  `HAHOBOT_STREAM_IDLE_TIMEOUT_S` (intentionally not mirroring the upstream `NANOBOT_*` name).
  Remaining nanobot items to track: `cfabc29f` propagation of `maxConcurrentSubagents` to
  `SubagentManager` (hahobot does not expose any concurrent-subagent cap yet — needs the
  schema knob first), `7bbd9c71` + `4f14f980` sustained-goal continuation (`long_task` plus
  `goal_active_predicate` so the runner does not exit until `complete_goal`; a real feature
  spanning runner / hook / session-lock semantics), `a4a2c551` Telegram webhook mode with
  per-session reorder window for ordered delivery, `18567daa` Codex transport-error refactor
  (structured `status_code` / `error_type` / `error_code` / `should_retry` on
  `_CodexHTTPError`), `172ec4d4` Kagi v1 Search API update (search-provider breadth divergence
  remains), and `179acfe1` StepFun Step Plan apiBase note. Upstream Cloudflare 520-527 retry
  set additions (`GenericAgent 0908335c`) are already effectively covered locally because
  `_is_transient_response` retries any `status >= 500`. The `claude-mem` `design-is` skill
  (Dieter Rams audits) joins the prior `oh-my-issues` / `weekly-digests` skill-layer watchlist
  pending operator demand. `GenericAgent fa8d7d62` (`_fix_messages` defensive refactor —
  defensive `.get`, dedup tool_results, clean orphan tool results from the first user msg)
  and `976699a0` (salient-mining SOP for L4 memory) go on watchlist for the next memory-write
  hygiene revisit.
- The 2026-05-25 pass synced non-streaming `tool_call` id preservation, Responses replay item-id
  dedup, and per-hop WebFetch redirect SSRF validation. Next pass should track the exec config
  timeout uncap (loosens a safety boundary; needs operator-facing docs first), per-subagent
  sampling temperature, OpenAI `apiType` + `extraBody` (with schema/admin/docs treatment), the
  transcription `apiBase` normalization (only if `channels.transcriptionApiBase` is added), and
  the OpenAI/Codex/Zhipu/Ollama image-generation providers (only with per-provider delivery
  tests). The MCP preset wizard and CLI Apps settings MVP are explicit WebUI divergences and
  should not be ported as parity work.
- The 2026-05-22 pass synced exec stdin isolation and streaming/history `tool_call` id dedup; the
  background-task LLM runtime resolver (pool-provider rotation benefit), the Novita/Skywork/APIFree
  providers and Signal channel (when there is an operator need), the weixin silent message-drop
  hardening (if weixin message loss is reported), and CLI reasoning token buffering (when reasoning
  streaming is added to the interactive CLI) remain on the watchlist.
- claude-mem v13.3.0 added two new workflow skills (`oh-my-issues` for GitHub issue clustering,
  `weekly-digests` for ISO-week serial narrative). Consider porting as hahobot bundled workflow
  skills only when operator demand exists; adapt them through hahobot's existing skill surfaces.
- The 2026-05-19 pass synced Chinese rate-limit markers and the Consolidator session-refresh guard.
- Re-check `thedotmack/claude-mem` directly on the next pass; the 2026-05-19 audit could not
  fetch reliable content and was deferred.
- The `nocturne_memory` append-only memory-write idea is now synced (Consolidator `save_memory`
  appends `new_facts` instead of full-rewriting `MEMORY.md`). The remaining nocturne idea on watch
  is addressable memory entries (stable id + metadata per `PROFILE.md` / `INSIGHTS.md` bullet for
  per-entry versioning and ranked recall); pair it with a `context.py` recall refactor if pursued.
  Re-review `nocturne_memory` itself only if it grows runtime ideas beyond the graph-DB/service
  model already evaluated.
- The 2026-04-27 high-priority nanobot candidates (`pathAppend` hardening, finite LLM request
  timeout, session timestamp anchors, proactive delivery continuity) are now synced; next pass should
  focus on optional consolidation-ratio/media/provider-factory polish.
- Re-check GenericAgent's file-read `PARTIAL` hints and proxy-env hygiene when touching local
  `read_file`, WebSocket/SSE, or Weixin/WeCom long-poll code; the ideas are portable even if the
  frontend implementations are not.
- Re-check upstream `channels/*` when new transport defaults, streaming semantics, or multi-instance
  behavior changes land.
- Re-check upstream `providers/*` when request routing, retry behavior, or error surfaces change.
- Re-check upstream `session/manager.py` whenever JSONL durability or recovery semantics change
  again; local append-only persistence means the rewrite/repair tradeoffs are slightly different.
- Re-check upstream multimodal/WebUI upload and `channels.websocket` media-envelope work only if the
  local gateway/admin UX grows a matching browser-chat surface; hahobot currently treats upstream's
  standalone WebUI as intentional divergence.
- Re-check upstream search-provider additions (for example Kagi) against local config/admin/docs
  before expanding `tools.web.search.provider`.
- Local `agent/tools/mcp.py` now auto-reconnects terminated MCP sessions (nanobot `e9145b7` /
  `d0eba7c`). Re-check it if upstream extends reconnect to additional failure markers, adds backoff,
  or changes the transport/`ClientSession` lifecycle in a way that affects the shared `_open_session`
  helper.
- Re-check upstream tool-context isolation changes in `agent/tools/cron.py`, `message.py`, and
  `spawn.py` if concurrent cross-session routing leakage appears; local runtime still relies on
  per-turn `set_context()` updates instead of ContextVar-backed tool state.
- Re-check upstream `cron/service.py` and `cron/types.py` whenever run-state persistence or wake-up
  semantics change.
- Re-check upstream `agent/hook.py`, `agent/runner.py`, and related tests whenever lifecycle
  contracts move.
- Re-check any upstream active-turn follow-up injection carefully before porting it locally; the
  interaction surface spans session locks, checkpoint recovery, streamed deltas, `/stop`, and
  idle-compaction safety.
- Re-check upstream `config/schema.py` only when behavior changes; avoid meaningless field-order
  churn.
- Re-check docs/admin/AGENTS together whenever an upstream config toggle becomes user-visible in the
  local runtime.
- Re-check upstream Dream/skill-discovery automation only if it becomes an operator-reviewable flow;
  local default should stay explicit `/skill derive`, not unattended skill promotion.
- Re-check upstream `agent/tools/self.py` only if there is a concrete reason to expand beyond the
  current read-only `self_inspect` surface; keep local behavior bounded to inspection, not
  self-modification.
- Re-check `lsdefine/GenericAgent` when its planning SOPs, memory-management SOPs, skill
  accumulation flow, or autonomous scheduler meaningfully change, and decide whether hahobot should
  adopt the idea through local skills / Dream / heartbeat / admin surfaces rather than copying the
  implementation verbatim.

## Historical Update Checklist

This checklist is retained with the old ledger for context. New audits must follow the
[`Update Protocol`](../../UPSTREAM_PARITY.md#update-protocol): update the concise root boundary,
the single source-specific canonical note, and this dated archive without copying the whole result
back into every section.

When syncing from upstream `nanobot`, or when recording a meaningful `GenericAgent`
adoption/divergence decision, preserve these evidence requirements:

1. Identify whether the upstream change is `synced`, `local_extension`, `intentional_divergence`,
   or `watchlist`.
2. Record the concrete local surface that now owns the behavior: code path, command, config field,
   or doc section.
3. If local behavior intentionally differs, write the reason here instead of leaving the difference
   implicit.
4. If a change affects user-visible behavior or contributor workflow, update `README.md`,
   `README_ZH.md`, and `AGENTS.md` together.
