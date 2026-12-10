# Contributing

This repository owns the installable plugin. Edit the files here directly:

- `pensieve/skills/`: role instructions in Agent Skills format, and `company-context`, the
  standing guidance for clients that run no hooks.
- `pensieve/agents/researcher.md`: a Claude Code subagent holding the read-only tools. A package
  test keeps its `tools` equal to `READ_ONLY_TOOLS` in `context_briefing.py`. Codex's manifest
  does not name the directory, and Claude chat ignores it.
- `pensieve/evals/`: a `claude plugin eval` suite with mocked tools, run through `evals/run.py`
  against a copy of the plugin without hooks; see its [README](pensieve/evals/README.md).
  Running it makes paid model calls, so CI does not.
- `pensieve/.mcp.json`: the hosted Pensieve MCP connection, without credentials.
- `pensieve/.claude-plugin/` and `pensieve/.codex-plugin/`: client manifests.
- `pensieve/assets/`: bundled Pensieve branding used by supported client fields.
- `docs/distribution.md`: canonical directory metadata, listing copy and submission checks.
- `pensieve/hooks/`: host-specific hook adapters.
- `pensieve/hooks/register.tsx`, `views.tsx` and `parse.ts`: the Claude Code hooks module, named
  under `modules` in `hooks/hooks.json` beside the command hooks. It draws the indicator beside
  the prompt, the tree pane, the reader, the sources line, the save toast, the status card and
  Page review, and registers no command or tool. `pensieve/types/index.d.ts` declares the state
  it keeps (`"types"` in the Claude manifest) and `pensieve/tests/` holds its tests, whose
  fixtures are about the invented company of `pensieve/evals/mocks`. Codex reads
  `hooks/codex.json` and none of these; a Claude Code build whose hooks API is older skips the
  module and still runs the command hooks.
- `pensieve/scripts/context_briefing.py`: authenticated command hook, native MCP installation authorization and Claude call binding.
  It also answers two local-only hooks: approval of read-only tools (Claude Code) and the
  subagent briefing (Claude Code and Codex).
- `pensieve/scripts/context_receipt.py`: bounded native delivery receipt recognition.
- `pensieve/scripts/conversation_capture.py`: file checkpoints and immutable upload outbox.
- `pensieve/scripts/capture_adapters.py` and `capture_state.py`: native parsing and shared capture phases.
- `pensieve/scripts/capture_protocol.py`: public compatibility guard before private requests. See
  [conversation-capture.md](docs/conversation-capture.md).
- `pensieve/scripts/capture_pause.py` with `pensieve/skills/pause`, `resume` and `status`: the
  per-conversation pause and status commands. The skills exist so each host completes the command; the capture hook answers it.
  They carry `metadata.control`, not `metadata.role`, and are not role skills: keep them out of the
  hosted skill catalogue when importing a revision into the application repository.
- `pensieve/skills/tree` and `review`: the hooks module's own commands, `/pensieve:tree` and
  `/pensieve:review`. A hooks module cannot register a command with a colon in its name, so each
  is a skill the module answers on `UserPromptExpansion` before any agent runs; its file is read
  when the module is unavailable. Tree then uses MCP and review explains its host requirement. They carry `metadata.view`, not
  `metadata.role`: keep them out of the hosted skill catalogue too.
- `pensieve/scripts/capture_onboarding.py`: asks once, on an Approve/Deny page, whether to share transcripts; preferences are managed in Data → Connectors.
- `pensieve/scripts/plugin_headers.py`: private proof generation/read, shared by hooks and MCP headers.
- `pensieve/scripts/plugin_connection.py`: authenticated owner lookup and explicit connection reset.
- `scripts/build_mcp_config.py`: generates the MCP manifest with the same header helper embedded for Codex.
- `tests/` and `scripts/probe_*`: package tests and synthetic client probes.

The application repository owns the hosted MCP implementation, authentication,
database and server-side briefing/delivery endpoints. It imports reviewed skills
at a full Git commit SHA with file hashes. Nothing in that repository generates
or publishes this plugin.

## Checks

The installed helper requires Python 3.9 or newer and has no package dependencies.
For development, use a virtual environment:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install 'pytest>=8,<9' 'PyYAML>=6,<7' ruff
python -m pytest
ruff check .
ruff format --check .
```

The hooks module has its own checks, which CI does not run. Claude Code writes its type
declarations to `pensieve/.claude-plugin/types/` (ignored by git) when it loads the plugin from
this folder with hot reload; `pensieve/tsconfig.json` extends the file it lays there.

```sh
claude plugin validate pensieve
claude plugin test pensieve
npx -p typescript@5.6 tsc -p pensieve
```

CI runs the package, receipt and capture tests on Python 3.9 and 3.12. The tests cover
manifest paths, the MCP connection, the skill roster and the receipt helper's
conversation identity, accepted-context and privacy boundaries. Capture tests
also cover account/company isolation, disabled intervals, private storage,
stable retry receipts, full-spool recovery, indefinite receipts and deletion tombstones. Keep the README
roster current when adding or removing a skill.

The Codex manifest lists its supported skill directories explicitly. The tree
skill also works through MCP when the Claude pane is unavailable. Review is
Claude-only. Keep OpenAI setup in `pensieve/openai-skills/get-started` so
Claude and the hosted skills importer discover only the shared skills.
Setup, tree and the capture commands use the OpenAI explicit-invocation policy.

Use native host metadata. Codex's `interface` supplies artwork, descriptions,
publisher details and starter prompts; Claude's manifest uses its own supported
fields. Package tests verify that advertised artwork stays inside the plugin
and is a real PNG. Codex and ChatGPT also accept the Claude-compatible
marketplace, but head it with its raw name, `pensieve`. The Codex catalogue in
`.agents/plugins/marketplace.json` exists only to give that heading a display
name; a package test keeps its name and plugin the same as the Claude one.

Artwork uses `assets/branding/logos/logo-fill-grey-rounded.png` from the
application repository, copied unchanged to `pensieve/assets/icon.png`.
`composerIcon`, `logo` and `logoDark` all reference this one white mark on its
own grey background. Keep the background: some client surfaces, including
ChatGPT's plugin detail MCP row, use only `logo` even in dark mode and add no
background of their own. The same asset must remain legible in both themes.
The accent colour follows the product's light-mode `--primary` token. Update
the bundled copy deliberately; the plugin has no runtime dependency on the
application checkout.

Installed Claude/Codex CLI probes use synthetic local services and no paid model
calls. See [client-probes.md](docs/client-probes.md) and the
[hook/server contract](docs/hook-protocol.md). They establish client
behaviour separately from live OAuth and desktop checks.

## Release order

The script-briefing change replaces a native MCP hook with authenticated HTTP
endpoints and removes the MCP tool. Coordinate the backend and plugin releases:
the new plugin requires `/hooks/briefing`, `/hooks/tool-binding` and
`/hooks/connection`, with installation registration through the private header
alongside native OAuth; old installed hooks cannot keep calling a removed tool. Run fresh-install and existing-key upgrade acceptance before
publishing. Do not silently grant old upload-only keys read access. Transcript
sharing must remain optional throughout this upgrade.

Merging this change to `main` publishes the new hooks to Git marketplace installs
and updates. Keep the plugin PR unmerged until the compatible application
schema/API/MCP is deployed and fresh-install plus existing-device reconnection
acceptance has passed using the candidate branch. Record the deployed application
SHA and tested plugin SHA before merging.

The historical capture-only protocol guard allowed plugin #11 to merge before
application #996 deployed; it does not make script briefings safe to publish
before their endpoints exist. The capture helper checks the MCP capability manifest before sending
upload requests and waits with exact queued work intact when the
contract is unavailable. Do not remove this guard, downgrade queued envelopes or
claim capture works merely because both repositories merged.

Release the complete app/API/MCP/worker stack and its canonical-body migration
using the application release ledger. Then run:

```sh
python3 scripts/check_capture_compatibility.py
```

The manual **Capture compatibility** workflow runs the same unauthenticated probe.
The upload service must advertise protocol 1, supported clients and upload bounds. This
probe transfers no private data and checks a declared contract; follow it with
an authenticated fresh installation and existing-install update, native MCP sign-in plus installation registration,
real upload acknowledgement and member read. Package tests and synthetic native
probes exercise different boundaries and do not replace that acceptance.

Older installed helpers lack this guard. The coordinated retention/body migration
still holds ingress and drains old workers while preserving consent and queued
work. Toggling consent off/on rotates generation and is not a migration mechanism.

The first hooks release requires the server-side work from Pensieve PR #881.
Keep the hooks PR in draft until these checks are complete:

1. Merge the application repository migration that removes the old plugin
   mirror and the hosted support PR. Merging application code does not deploy it:
   stage and release compatible MCP support through the application's normal
   pipeline, including the additive schema migration.
2. Run the public package tests and both installed CLI probes.
3. Test an authenticated fresh install and an update of an existing install;
   use the candidate branch/local package before public publication. Confirm the
   user's context, hook permissions and desktop compatibility using the
   [live acceptance checks](docs/client-probes.md#live-client-acceptance).
4. Merge the plugin PR to `main`. Git-based clients can then receive its hooks
   through their normal marketplace update flow. No mirror push is involved.

Preserve the `pensieve` marketplace, plugin and MCP server names. This package
omits a fixed manifest version so Claude Code can use the Git revision for
updates. Never publish credentials or install a server implementation locally.

Public directory releases also follow [distribution.md](docs/distribution.md).
Keep Claude's connector and plugin identities aligned; OpenAI takes one combined
MCP-and-skills submission for ChatGPT and Codex. Directory imports must preserve
the required adapter/helper and pass native hook checks before claiming the same
automatic context behaviour as the Git package. OpenAI's imported skill snapshot
requires a new scan or upload for updates; a Git push does not update it live.

Local/synthetic package tests need no application release. Live tests against
`mcp.pensieve.uk` require the compatible backend to be released first. A staging
test can run earlier with a disposable package: change `.mcp.json` and the
helpers' `BRIEFING_ENDPOINT`, `BINDING_ENDPOINT`, `ENROLMENT_ENDPOINT` and
`DELIVERY_ENDPOINT` constants to the staging MCP, briefing, binding, connection and
receipt endpoints. Use a disposable HOME/config/state directory for both the MCP
header helper and hook scripts. Authenticate the staged plugin through native
MCP and verify discovery registers its installation before any model tool call.
The production endpoints in the shipped package stay fixed.
