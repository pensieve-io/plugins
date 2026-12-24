# Client hook probes

## Briefing after a Pensieve call — 24 December 2026

`probe_claude_hooks.py` gained one case and three checks, run on **Claude Code
2.1.358** with the packaged hooks and the usual synthetic local services. All
twenty-one hook and briefing checks passed.

| Question | Observed |
| --- | --- |
| Does `PostToolUse` `additionalContext` after an MCP call reach the model in the same turn? | Yes. With the service still awaiting a company at the prompt, the briefing was in the model request that followed the call. |
| How does the transcript record it? | As a `hook_additional_context` attachment with `hookEvent` `PostToolUse` and `hookName` `PostToolUse:<tool>`, where the other two events use the bare event name. The receipt reader returned its token. |
| Is a conversation whose company is settled asked again? | No. Its call was followed by no briefing request. |

Not probed: a real cloud session pairing on its first call, Cowork and desktop.

## OpenAI plugin setup and skill discovery — 10 December 2026

Installed the candidate from a local marketplace in two fresh, isolated Codex
homes using the standalone CLI (0.175.0) and the Codex runtime bundled with
ChatGPT desktop 26.1201.41126 (0.174.0-alpha.17). After install, `plugin/read`
returned `pensieve:get-started` as the enabled onboarding skill on both. Each
listed nine skills including tree and the capture controls, the Pensieve MCP
server and the subagent hook.
An uninstalled marketplace preview returned a null onboarding skill.

The compatibility manifest uses `extensions.com.openai.onboardingSkill` and
includes the skill's directory in `skills`. The two runtimes resolved its
display metadata. This exercised package activation and discovery. It did not
exercise the desktop setup button or render an MCP App in ChatGPT.

The candidate subagent hook was also invoked directly for an actual paired
Codex parent conversation. It returned its bound context. The earlier
model-run test below used fixture pairing files.

## Codex plugin primitives and subagent briefing — 9 December 2026

Run by hand on **Codex CLI 0.175.0** against the real model, with a throwaway
plugin in a separate `CODEX_HOME` (`codex exec`, hook trust bypassed). Not part
of `probe_codex_hooks.py`, whose synthetic model has no subagent case.

| Question | Observed |
| --- | --- |
| Can a plugin ship a subagent role? | No. A role file in the plugin's `agents/` folder, in Codex's TOML or Claude's Markdown, named by an `agents` manifest field, was not offered: `spawn_agent` had no role selector. The same TOML file in `$CODEX_HOME/agents/` was offered and followed. |
| Which plugin hooks fire? | `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `SubagentStart`, `SubagentStop` and `Stop`. `PreToolUse` covers MCP tools (`mcp__<server>__<tool>`), the shell and the collaboration tools. |
| Does `SubagentStart` `additionalContext` reach the subagent? | Yes. With `context_briefing.py --client codex` answering the hook from stand-in local state, the subagent named the bound context and its `context_id`. The hook's `session_id` is the parent's. |
| Can `PreToolUse` refuse an MCP tool? | Yes. `permissionDecision: "deny"` blocked the call, the model was given the reason, and the server received nothing. The binary rejects `allow` without `updatedInput` and `ask` as unsupported. |

So `hooks/codex.json` now registers `SubagentStart`, and the plugin ships no
subagent role. Not probed: the Codex desktop app, and
`PermissionRequest`.

## Subagent briefing and read-only approval — 9 December 2026

`probe_claude_hooks.py` gained three cases and four checks, run on **Claude Code
2.1.340** with the packaged hooks and the usual synthetic local services. All
eighteen hook and briefing checks passed.

| Question | Observed |
| --- | --- |
| Does a subagent receive its parent's `SessionStart` context? | No. The synthetic briefing marker was absent from the subagent's model request. |
| Does `SubagentStart` `additionalContext` reach the subagent's own model input? | Yes. The primer and the bound `context_id` were in the subagent's first model request, with no delivery token or capture marker. The hook's `session_id` is the parent's. |
| Does `permissionDecision: "allow"` run a tool that is not pre-approved? | Yes. Under `--permission-mode dontAsk` with only `ordinary` allowed, `search` reached the MCP server once its binding had arrived. |
| Is a tool the hook does not list left alone? | Yes. `save_data`, bound and not approved, was refused by the host and never reached the server. |

The subagent case lets the model fixture call the built-in `Agent` tool with
`subagent_type: general-purpose`; every other case still runs with no built-in
tools. The fixture's briefing reply now carries `context`, as a service does
for `hook_revision` 2.

Not probed here: Codex, whose fixture has no subagent case (see the section
above for its probe by hand). Desktop, Cowork and cloud sessions were not
exercised.

`claude plugin validate pensieve` passed with the new `evals/` directory, and `probe_codex_hooks_manifest.py` still found the plugin's
hooks, MCP server and skills. One eval case was run once
(`company-question-reads-pensieve`, `--ablation none --runs 1`). Run against
the plugin directly it scored 0: the binding hook denied the mocked tools,
which arrive as `{"name": "plugin:pensieve:pensieve", "source": "dynamic"}`,
not as the plugin's own server. `claude plugin eval` has no option to run a
case without the plugin's hooks, and the hook has no switch, so
`pensieve/evals/run.py` evaluates a copy made without `hooks/`; through it the
case scored 1.00. The other five cases were loaded and not run. See
[the eval README](../pensieve/evals/README.md).

Headless Claude Code names the claude.ai connector's tools
`mcp__claude_ai_pensieve__*`, lower-case: four real calls in local transcripts
from `sdk-cli` runs on 2.1.332 and 2.1.340. The matcher and the helper are both
case-sensitive and listed only `claude_ai_Pensieve`, so those calls were never
bound; both now list the two spellings.

## Codex startup definitions regression — 11 November 2026

Codex can persist a developer `response_item` of type `additional_tools` before
the first user turn. Those tool definitions are startup configuration, like its
system/developer instructions and labelled AGENTS/environment messages. The
capture baseline accepts that exact record shape; ordinary user/assistant work,
unknown record shapes, forks and inherited history still fail closed. Tool
definitions are never captured as visible conversation events.

The installed helper rejected the initial 12-record, 259,447-byte prefix of a
fresh Codex 0.167.1 conversation because of this record. Its next prompt then
overwrote `unproven_history` with `unproven_start`, falsely suggesting the startup
hook had been missed. Preserve the first terminal reason on subsequent hooks.
The same actual prefix passes the corrected baseline check; regression tests
cover successful first-turn capture and retained rejection of inherited work and
malformed definitions. These checks do not claim a deployed desktop upload.

The package suite passed 603 tests, with Ruff lint and formatting clean. The
native Codex 0.167.1 CLI capture fixture exited zero with all ten capture checks
passing (including exact-byte retry and completion), using synthetic local
services. The test subprocess set `SUPERWHISPER_CODEX_HOOK=/usr/bin/true` to
isolate the unrelated global voice hook; no installed settings were changed.

Existing stopped conversations remain stopped: the fix neither clears private
spools nor uploads historical work. Verify a fresh real conversation after the
updated plugin is installed, through an accepted upload receipt and member read.

## Subagent capture and plugin tool preference — 15 October 2026

The combined plugins #20/#21 candidate passed the packaged Claude Code 2.1.300
probe: all 15 hook/briefing checks and 20 capture checks. Native model input
received the plugin-tool preference on startup and after compaction. Exact-call
binding, resume, clear, receipt acknowledgement/reset, byte-identical retries,
fork exclusion and interrupted-turn handling all passed. The complete Python
3.9 and 3.12 package suites passed 412 tests each, including deferred subagent observations,
pathless exits, concurrent hooks, citation-only direct/child company reads and
the local version-3 upgrade fence. Upload wire protocol remains version 2 and
the deployed compatibility check passed.

These probes use synthetic credentials and local model/MCP services. They
establish native CLI hook delivery, not live desktop agent selection of the
preferred server or desktop capture acceptance. Opaque desktop connectors are
never forcibly redirected. Existing conversations parsed by an older capture
boundary stop saving on upgrade; a new conversation starts under the new guard.

## Native authentication and private-header validation

`python3 scripts/probe_native_oauth.py` runs installed Claude against a disposable
OAuth authorization server with PKCE and the packaged header helper. It uses only
synthetic credentials, then verifies a packaged briefing hook uses the registered
proof. On Claude Code 2.1.287 this passed: native token exchange, authenticated
initialize/tools-list with the private header, and hook briefing. Interactive
login uses a PTY; login launched from a noninteractive hook is unsupported.

`probe_claude_hooks.py --capture` now checks both native-auth and installation
headers on HTTP MCP calls and passed all 14 lifecycle/binding checks plus capture,
retry, account-secret exclusion and compaction checks on 2.1.287. These fixtures
verify client behavior independently of the real backend. Backend tests exercise
actual FastMCP discovery middleware and isolated Postgres grants/consent. Deployed
fresh-install acceptance remains a separate release gate.

Codex CLI 0.159.3 passed the final HTTP/private-header probe and the persisted
capture probe: initialize/list/ordinary call, model-visible briefing, receipt ACK,
all ten capture assertions and no credential in model input. One persisted run
timed out after its final response; a diagnostic retry completed successfully,
including host completion and persisted-history backfill. This intermittent host
probe timeout has no established plugin cause and remains recorded here.


The current probes execute the packaged command briefing helper against a local
HTTP endpoint. They provide a private synthetic `briefing_enabled` credential
and expose no briefing MCP tool. The Claude fixture requires a matching
PreToolUse binding before accepting its ordinary MCP call. Credential, receipt
and optional capture boundaries remain separately asserted. Older dated results
below describe the previous native MCP-hook implementation.

## Command briefing verification — 30 September 2026

Claude Code 2.1.285 passed fourteen briefing, exact-call binding and receipt
checks plus all capture checks using the packaged command hooks. This covers
startup, resume, compaction, clear, fork, failed briefing retry and interruption.
The fixture exposes only an ordinary MCP tool and rejects its execution unless
the matching PreToolUse call binding has already arrived.

Codex CLI 0.159.0 passed first-run and compaction probes, each with ten capture
checks, and resume with eleven checks including its existing parent turn.
Compaction observed both receipt ACK and reset. Response, message and call IDs
are unique per synthetic run so resumed history cannot collide with the fixture. Both hosts kept device
credentials out of model input and preserved native capture identities.
These are synthetic local services and credentials: live browser approval,
production rollout and desktop execution still need separate acceptance.

## Claude Code

Run from the repository root with Python 3.12 and the installed Claude Code CLI:

```sh
python3 scripts/probe_claude_hooks.py > /tmp/pensieve-claude-probe.json
python3 scripts/probe_claude_hooks.py --capture > /tmp/pensieve-claude-capture-probe.json
```

Verified on 15 September 2026 with Claude Code 2.1.267. The probe uses the
packaged hook adapter and helper with disposable local MCP/model endpoints
and a temporary `CLAUDE_CONFIG_DIR`. It does not load Pensieve credentials,
change personal settings or make paid model calls.

Its twelve assertions cover first-prompt grounding, the local startup primer,
conversation identity across resume and transport reconnection, grounding after
compaction and clear, ordinary-tool metadata, failed-hook retry, and receipt
acknowledgement/reset containing only the token and operation. Exit status zero
requires all twelve to pass; the JSON report records each result.

`--capture` adds a private synthetic upload config, durable local spool and
loopback upload service. Eight additional assertions cover the first user turn,
visible prompts/answers, exact-byte retry, inactivity flush, credential and
internal-payload exclusion, distinct event identities, and one segment across
the first prompt, resume and post-compaction prompt. All checks passed on the
same installed version. Claude creates a fresh transcript after `SessionStart`;
the capture helper records its proven empty baseline before that file exists.
Claude's typed compaction summaries and local command records are excluded.

## Codex CLI

These fixtures use the installed Codex executable, synthetic local MCP tools and
a local Responses server. They make no billed model calls and do not modify
the user's configuration or install a plugin. Run from the repository root:

```sh
python3 scripts/probe_codex_hooks.py --output /tmp/pensieve-hooks-start
python3 scripts/probe_codex_hooks.py --output /tmp/pensieve-hooks-compact --compact
python3 scripts/probe_codex_hooks_manifest.py pensieve --output /tmp/pensieve-hooks-manifest
python3 scripts/probe_codex_hooks_manifest.py pensieve --output /tmp/pensieve-hooks-portable --portable
```

Every output directory must be new. For a resume probe, add `--persist` to the
first runtime command, then run a second probe with `--persist --resume ID`,
using the returned `thread_id`. This explicitly writes the synthetic conversation
to the normal Codex session store; ephemeral probes do not persist it. Inspect
only the packaged session named in `mcp.jsonl`, rather than searching user chats.

### Verified on 15 September 2026

Installed `codex-cli 0.154.0`; matching upstream tag `rust-v0.154.0`, commit
`6b9826e3aa83b1a5947db50f4332cb9c65f1b340`.

| Boundary | Observed result |
| --- | --- |
| Startup | The first model request contains the bundled helper's local primer and the UserPromptSubmit MCP briefing. No startup MCP briefing runs. The deliberately different `structuredContent` marker is absent. |
| Ordinary tool identity | The hook and ordinary MCP call both received `_meta.threadId`, matching Codex's durable thread identifier. They used the same MCP process. |
| Resume | A new MCP process receives the original thread identifier, with the local primer and first-prompt briefing restored. |
| Compaction | SessionStart with `source=compact` supplies the briefing before the next model request. |
| Generated plugin | The real plugin reader found nine hooks (five grounding/receipt and four capture), the `pensieve` MCP server and all three skills using `.codex-plugin/plugin.json`. |
| Portable root manifest | Adding a valid root Agent Plugins manifest suppressed hook discovery. The portable MCP configuration still loaded; this is a hook limitation. |

The runtime fixture consumes the packaged `hooks/codex.json` and bundled
receipt helper. It substitutes only the temporary plugin path and loopback
receipt endpoint; the synthetic MCP server retains the packaged server/tool
names. Matchers, inputs, timeouts and command syntax stay unchanged. The separate
manifest probe verifies discovery; the runtime probe executes the adapters.
The process deadline allows Codex's two 45-second shutdown waits after a
completed turn. Grounding/receipt hooks retain five-second deadlines; capture
uses a shorter budget, including a three-second `SessionEnd` adapter. A timeout
preserves `events.jsonl` and `stderr.txt` for distinguishing delivery from exit.

### Optional capture runtime

```sh
python3 scripts/probe_codex_hooks.py --persist --capture --output /tmp/pensieve-capture-start
python3 scripts/probe_codex_hooks.py --persist --capture --resume ID --capture-state /tmp/pensieve-capture-start/capture-spool --output /tmp/pensieve-capture-resume
python3 scripts/probe_codex_hooks.py --persist --capture --fork ID --capture-state /tmp/pensieve-capture-start/capture-spool --output /tmp/pensieve-capture-fork
python3 scripts/probe_codex_hooks.py --persist --capture --interrupt --output /tmp/pensieve-capture-interrupt
python3 scripts/probe_codex_hooks.py --persist --capture --compact --output /tmp/pensieve-capture-compact
python3 scripts/probe_codex_hooks.py --persist --capture --context-switch code-mode --output /tmp/pensieve-capture-switch
```

Use the first command's returned thread ID in the second. Six capture assertions
cover visible prompts/answers, exact-byte retry after a synthetic 503, captured visible work,
credential exclusion, internal-payload exclusion and distinct identities.
Actual start/resume uploads used the same one segment for two distinct user
turns. The compaction run also passed. No real upload key or hosted capture
service is used by these probes.

The context-switch variant calls an ordinary source-context tool and then
`set_context` in one code-mode wrapper. It checks destination attribution and
that combined output does not cross context boundaries. On 16 September 2026,
the updated version-2 fixtures passed on installed Codex 0.154.0 for fresh
capture, resume and code-mode context switching (all ten switch checks passed).
Claude Code 2.1.273 passed all eight capture checks and twelve grounding/receipt
checks, including resumed segment identity and compaction. These probes use
synthetic services and credentials; they do not prove live personal-settings
setup, account consent or production acceptance. On 17 September, the same
Claude suite and Codex code-mode switch checks passed again with one
account-scoped setup credential shared across clients.

Codex 0.154.0 persists visible user turns as `event_msg` / `item_completed`
records whose `item.type` is `UserMessage`; they carry thread and turn IDs and
precede accepted hook context. Generic role-user `response_item` records also
contain harness instructions and are not an accepted user source. Assistant
capture permits visible commentary/final channels and excludes analysis and
reasoning records. Capture requires a local `transcript_path`; `--persist` is
therefore required for these fixtures.

### Turn capture verification — 21 September 2026

The adapter candidate was exercised on **Codex CLI 0.155.1** and
**Claude Code 2.1.278** with local synthetic services. Package tests run on
Python 3.9 and 3.12 (168 passed on each). Native upload bodies were also validated against
Pensieve #973's actual `UploadBatch` schema.

The capture probes now assert native turn identity, ordered predecessor links,
tool-call/result identity and explicit completion, alongside the existing
privacy, attribution and exact retry checks. Codex covers fresh capture,
resume, fork, compaction, code-mode context switches and SIGINT during inference.
Claude covers startup, resume, compaction, clear, fork, a visible ordinary tool,
failed grounding and a stream-control interruption. Claude's report includes
synthetic upload batches and a content-free native lifecycle inventory.

Protocol-2 review on 2026-10-04 used Codex CLI 0.160.0 and Claude Code 2.1.289
with local synthetic HTTP/model fixtures. Claude's lifecycle and capture checks
passed, including refused fork uploads. Codex fresh capture, exact-byte retry,
and direct/code-mode second-company stops passed. Deployed native OAuth and
consent acceptance remain release gates, recorded in the app release ledger.

Both fork fixtures require zero uploads, including the first fork prompt and
answer. A later resume of the tracked source remains independent. Codex's direct
and code-mode switch fixtures call company tools with explicit context ids and
require zero uploads for the switching turn. All capability fixtures advertise
capture protocol 2. Codex interruptions carry
`interrupted`; Claude's observed interruption has no trustworthy terminal
record and remains incomplete. Neither is marked completed.

The interruption variant uses the native interrupt mechanism while the local
model fixture waits. It intentionally omits the synthetic 503 on Codex so that
the best-effort exit flush can be inspected without another resumed process.
Codex exit code 1 is expected for that case; the probe exits zero only when its
interruption assertions pass. Other variants retain the exact-byte 503 retry.
Use a new source session captured by this candidate for `--fork`, sharing its
`--capture-state`; an older plugin's spool has no ordinal index.

### Final transcript contract verification — 23 September 2026

The final candidate passed 256 package tests and Ruff checks. Installed Codex CLI
0.156.1 passed all ten capture checks on a fresh persisted synthetic conversation;
Claude Code 2.1.280 passed all twelve grounding checks and twenty-one capture checks,
including resume, compaction, fork handling and interruption. Both local upload
fixtures returned `expires_at: null`. All thirteen Claude batches and three Codex
upload attempts also validated against the merged application's `UploadBatch` model.
These probes use local synthetic services and credentials. They do not validate
hosted approval, a production installation/update, desktop or cloud capture.

### Fork capture verification — 21 December 2026

Forks now save as branches, so both fork fixtures assert the opposite of the
earlier "zero uploads": only the fork's own turn uploads, under its own
identity, and its first event names the source's last shared event. On
**Codex CLI 0.175.0** `--fork` passed all thirteen capture checks
(`fork_branches_from_its_source`, `inherited_turns_never_reuploaded`); its
transcript carries `forked_from_id`, `forked_from_ordinal_exclusive` and no
copied history. On **Claude Code 2.1.353** the suite passed all capture and
eighteen grounding checks (`fork_saved_as_a_branch`); `--fork-session` writes no
`derived-from` record and stamps copied answers with `requestSessionId`, and
its first hook (`UserPromptSubmit`) ran before the transcript existed. The
desktop app's rewind form was checked against one real transcript, not by a
fixture. Both runs relied on the local parent spool. Both fixture servers now
serve `/hooks/fork` so future probes can exercise child registration.
The Codex fixture leaves its synthetic rollouts in the
real `~/.codex/sessions`; remove them after a run.

### Delivery acknowledgement boundary

Accepted context is a top-level JSONL `response_item` whose payload is a
`message` with role `developer`. Its `content` holds `input_text`, and
`internal_chat_message_metadata_passthrough.content_item_kinds` identifies
`hooks.additional_context`. Hook execution notifications alone do not establish
that the context was accepted.

A top-level `compacted` record replaces history. Its `guardian_history` can
contain old hook text even when `replacement_history` has dropped that text;
receipt readers must respect this boundary and avoid recursively searching every
JSON string. Ephemeral or non-local sessions can have `transcript_path=null` and
must use the conservative delivery fallback.

Handlers for the same event run concurrently. The current briefing command
acknowledges receipts and fetches context sequentially within one helper, while
capture handlers can run concurrently. An HTTP reply does not itself acknowledge
that the host injected the briefing.

## Limits

These probes establish CLI behaviour and read-only package discovery. They do
not install the package into a desktop client, exercise live Pensieve OAuth, or
prove multiple conversations multiplexed through one desktop MCP transport.
Those remain separate delivery checks. `plugin-creator`'s older manifest
validator rejects `hooks`; the installed CLI reader and matching source are the
authority for the format exercised here.

Source boundaries: [hook MCP executor](https://github.com/openai/codex/blob/rust-v0.154.0/codex-rs/core/src/hook_mcp_executor.rs),
[plugin loader](https://github.com/openai/codex/blob/rust-v0.154.0/codex-rs/core-plugins/src/loader.rs#L954),
[hook dispatch](https://github.com/openai/codex/blob/rust-v0.154.0/codex-rs/hooks/src/engine/dispatcher.rs),
and [PostCompact schema](https://github.com/openai/codex/blob/rust-v0.154.0/codex-rs/hooks/schema/generated/post-compact.command.output.schema.json).

## Live client acceptance

Synthetic probes establish local client behaviour. Before publishing the first
hooks release, record the candidate plugin commit, deployed backend commit,
client/version, operating system, install route and result for each tested host.
Use a local package or the candidate Git branch until these checks pass.

1. **Fresh install:** authenticate through the client's normal OAuth flow, enable
   hooks, use a company and confirm grounding arrives before the next answer.
2. **Existing install:** update the marketplace/plugin without uninstalling;
   confirm sign-in, company briefing, skills, branding and hook permissions.
3. **Conversation isolation:** open two conversations on different companies,
   alternate reads, and confirm each briefing follows its own conversation's
   tool calls, including when the client shares one MCP connection. Confirm a
   second company in one conversation stops its saving.
4. **Lifecycle:** resume, compact and clear; verify context returns where needed
   and a changed company briefing refreshes before the next answer.
5. **Delivery failure:** interrupt a briefing request and confirm a later prompt
   retries without treating undelivered context as acknowledged.

Record results separately for CLI, desktop and workspace imports. A successful
marketplace import or a displayed icon does not prove hooks executed. Where a
host does not support hooks, verify MCP and skill use and keep hook support
marked unavailable. Desktop and live OAuth checks are currently pending.

The nested-call follow-up passed 173 package tests on Python 3.9 and 3.12.
The installed Codex code-mode probe also passed with one synthetic `edit_page`
on each side of `set_context`: both captured native IDs matched the IDs observed
by the local MCP server, exactly once and in the expected context. Arguments and
combined results remain omitted. This proves native correlation, not publication
or a live authenticated write to Pensieve.
