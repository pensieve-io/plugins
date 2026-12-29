# Optional work conversation capture

Capture saves new visible work as immutable original events in Postgres.
Ordered Neo4j `TranscriptTurn` nodes and search passages are rebuildable projections.
Postgres also owns consent, upload receipts and deletion. Saved conversations are visible to context members through Sources and the
Context viewer. Existing agent search/read tools support them; agent searches
include transcripts only when explicitly requested. Installing the plugin alone never enables sharing.

## Connect an installation

Native MCP authentication authorizes the installed hooks during connection
initialization/discovery. The supported header helper sends a private installation
proof alongside the harness's OAuth bearer; it creates the proof before connecting,
so login does not depend on a prior hook. The server binds its hash to the verified
user and harness. Scripts can then load briefings without a model tool or a second
device-login page. The helper never reads the harness's OAuth credentials.

On the first undecided user/context/harness use, the plugin opens a separate
Approve/Deny page. Both answers persist across conversations and devices. Closing
without choosing allows a later prompt in another conversation after ten minutes.
The page checks that the browser account matches the authenticated hook account.
Declining keeps briefing enabled. Uploads require a fresh enabled-consent marker;
the server also checks explicit consent and its generation on every batch.
Extraction requires the separately gated application worker.

The header proof lives in `~/.config/pensieve/mcp-headers-{client}.json`, with the
authenticated profile in `~/.config/pensieve/capture.json` (files `0600`, directory
`0700`). It is client-bound, not context-bound: tools name their context on each
call, and a different context does not create a key. No secret enters model
text, tool arguments or the consent page. The script resolves its owner through `/hooks/connection`, then
uses the same proof for briefing, exact Claude call binding and opted-in upload.

Native login never widens existing upload-only keys. After verified registration,
obsolete local profiles are replaced and credential cutovers prevent old work
being imported. A revoked proof cannot be reactivated by reconnecting. Use the
[explicit reset command](../README.md#reset-a-connection) to rotate it, remove that
harness's profile and fence dormant queues before reauthentication. Native account
mismatch revokes the previous installation. Clearing OAuth alone does not revoke
this persistent installation credential; revoke it in Pensieve to stop hooks.

**Data → Connectors** shows a shared card per harness. It is Connected when any
current member has linked a hook, even if everyone has sharing off. The people count
expands current contributors. Your + becomes a cog when sharing is on. Both open the
same modal, changing only your user/context/harness preference. Without a registered
hook, the toggle and Save are disabled with a plugin-setup tooltip and docs link.
After either choice on the sharing page, you can change sharing directly with the toggle
and Save. No separate connection button or repeat approval is needed. Turning off
stops your uploads and extraction across installations; your hook stays linked,
MCP access and other members' sharing stay unchanged, and enabling starts fresh.

Keys cannot read transcripts or call MCP tools. Briefing-enabled keys may
fetch the Context briefing and register Claude tool-call correlation. The server checks client,
context, membership, current consent generation and key status on every batch.
`PENSIEVE_CAPTURE_CONFIG` and `PENSIEVE_CAPTURE_STATE` override script paths for
fixtures; a custom MCP configuration must point its helper at the same config
directory. Production manifests use the fixed private home directory and contain
no credential values.

### Offline and reconnect behaviour

MCP OAuth expiry alone does not revoke the separate upload key. Already
attributed durable batches retry on later hooks after a network interruption.
New turns need their own authenticated context marker; work without one is not
silently assigned to the last context or backfilled on MCP reconnect. Revoking the installation in Pensieve
revokes uploads, including queued retries. A new credential cannot authorise unread
work from before its cutover. Already durable batches retain their exact bytes and
original consent generation; the server accepts retries only while that scope and
generation remain authorised.

Only a separate history request can import earlier conversations. Transcripts remain until explicitly deleted. Turning
sharing off can retain or delete your existing raw transcripts in that context;
extracted company knowledge remains.

## Local history import

The member chooses how far back to go in the browser: 30 days, 90 days or
everything. Every chat in that time is imported, personal ones and those
with no recorded company included; the web page says so above the choices.
The approval covers every computer they use this client on, including one
connected later, and each imports its own chats. A cloud session holds no
earlier chats and is never asked.

On its next briefing each computer launches a short-lived worker. It checks
approval before scanning `~/.claude/projects` or
`~/.codex/{sessions,archived_sessions}`, and checks a whole chat for company use
before uploading the visible prompts, replies and turn ends inside the dates.
Tools, attachments and hidden reasoning stay local. A Claude turn from before the
Stop hook existed counts as finished when its last reply ended with `end_turn`.

Each new session looks again. The checkpoint names every chat already dealt with
and when it last changed, so only these are read:

- a chat that was still being written, or whose live turns were still queued;
- a chat where live saving gave turns up (`unsaved_turns`) or stopped for a
  reason of its own, such as `unproven_start`. Its work from after the approval
  is recovered only if the chat carries this context's sharing marker, and the
  service accepts it only for a chat it has recorded in this context.

A pause is never mistaken for a failure. Pausing, and every other choice of the
member's, leaves its own lasting mark in the chat's spool (`history_excluded`,
`conversation_paused`, a `.paused` file or a stop reason), and a marked chat is
left out whole, even after it is resumed.

A chat is left out if it used another company or account, was paused or stopped,
follows a fork point that cannot be proven, or opens with
a compaction whose original records are missing. Compaction later in a chat, a
Codex rewind and a large record do not exclude it. A paused machine holds the
entire import. Live hooks retain an exclusion after a pause so a later re-import
cannot publish that interval. Older hosts can lack evidence of past pauses.

Imports reuse the live normaliser, secret masking, native event IDs and bounded
upload receipts. An exact shared ancestor links a branch. Each private
checkpoint holds counts, a request ID and each chat's ID and time, never text. If
it is lost, everything is sent again and the service deduplicates on native IDs.
A later prompt retries interrupted work while the approval stands. Reopen the
web settings to see progress, stop it or import again.

## What is saved

- Visible user and assistant messages.
- Tool names, inputs and visible text results. Codex function arguments and
  custom-tool input, and Claude `tool_use.input`, pass through the same redaction
  and truncation as message bodies. Missing input is not inferred from results.
- The images a member put in a prompt: PNG, JPEG, GIF or WebP up to 8 MiB. The
  prompt's text names each by the SHA-256 of its bytes, as
  `![image](pensieve-image:<digest>)`, where the image sat. Claude Code leaves
  `[Image #N]` where an image was pasted and records the image after the text,
  so the name takes that placeholder's place. Once the service has
  accepted that prompt, the bytes are read again from the host transcript (or,
  for Codex, the image file its record names) and sent to
  `/hooks/conversations/images`; the spool holds the name, never the bytes. An
  image the service cannot take yet waits for a later hook; one it refuses, or
  whose record is gone, is forgotten and reads as an omitted attachment.
- Artifact references and omission notices for every other attachment, and for
  images in tool results or replies, without opening files.

Reasoning, system/developer instructions, hook payloads and compaction internals
are excluded. Credentials are masked on the member's machine before anything
is queued: configured upload keys, known provider formats (adapted from
Gitleaks via OpenCrawl; see `pensieve/THIRD_PARTY_NOTICES.md`), private keys,
JWTs, `Bearer`/`Basic` values, passwords in URLs, and values held by
credential-named fields or flags, including inside JSON encoded in tool
arguments. JSON nested too deeply to check is withheld whole. There is no
entropy rule, so an unknown format in ordinary prose can still contain a
secret. The provider formats, private keys and URL passwords live in
`pensieve/scripts/credential_formats.txt`, a copy of the list the Pensieve server
scrubs source text and uploaded transcripts with (exported from the server's
`backend/shared/config/credential_formats.txt`; change it there, not here);
the field, flag, header and broad `sk-`/GitHub rules, and URL passwords holding
`?` or `#`, apply to transcripts only, because in business documents they
misfire. Events are limited to 32,000 characters with explicit truncation;
batches hold at most 100 events / 256 KiB. Raw transcript records over 1 MiB
are skipped without decoding their contents. The helper checkpoints that skip
within its scan budget, even across hook runs, then waits for a fresh user prompt
with its matching context marker before saving again. Earlier queued uploads
keep their original bytes and attribution.

## Attribution and reliability

Authenticated version-2 prompt markers carry account, client, conversation,
context and current consent generation (or null when disabled). Only recognised
native hook records supply attribution. Codex also matches its turn ID. Only an
observed user prompt may wait for its own marker: provisionally, or from
Pensieve when its briefing failed (below). Other unassignable work is discarded.
Codex code mode uses native completed MCP-call records and omits combined
`exec`/`wait` output that could span contexts.

### A turn whose briefing failed

A prompt's marker arrives with its briefing. When the briefing fails (Pensieve
was unreachable or too slow for the hook), the turn's answer comes before any
marker. That turn is not discarded on the spot: its events wait in the private
spool, unsent, while the capture hook asks `/hooks/marker` for the marker the
briefing would have carried. It asks at the turn's `Stop` and, until Pensieve
answers, at every later capture hook (an interrupted turn has no `Stop`), the
last time just before the next prompt is read. The answer passes every check a
prompt marker does, against the keys as they were when the turn began, so a key
changed or removed since still refuses it. The route records nothing and names
only a destination the conversation already has; a turn with none is held like
any other (below).

A late marker states sharing as it is when asked, not when the turn was
written. One whose consent generation differs from the conversation's newest
marker for the same account and company saves nothing and is not counted:
sharing changed in between, perhaps while the turn was written. A
conversation's first turn has no earlier marker to differ from.

Only the turn awaiting it can take that marker. Codex asks with the turn's own
ID, a marker written into the transcript after the turn's first answer is still
ignored, and no later turn can attribute an earlier one. The turn is given up
when Pensieve answers without a marker (or with another Codex turn's), when
there is no installation proof to ask with, when the next prompt is read before
an answer, past 2 MiB unsent, or when the spool lacks room. It is counted in
the spool with any held turns dropped with it, `--status` reports it, and the
next prompt carries one notice when the conversation's newest marker shows
sharing on.

### Turns before the first company

A member of several contexts starts a conversation with no destination: the
marker's `context_id` stays null until the conversation first reads or uses a
company. Those turns are not lost. Each turn whose own authenticated marker
names no destination yet is held in the private spool, unsent, and joins the
conversation's segment when a later marker names the first company with sharing
on. The segment then starts at the conversation's first held turn, in order,
with that turn's prompt as its title.

The same wait applies while the member has not yet answered the sharing page
for that company (the hook's consent marker reports `unknown`): approving saves
the conversation from its first held turn. A declined choice, or a marker with
no readable choice, retains nothing and discards what was held.

Held turns are discarded, never saved, when:

- the next marker belongs to another account;
- a second company appears, which stops the conversation as before;
- an upload key is removed, changed or reset, or saving is paused on the machine;
- any boundary that already blocks capture occurs (a turn given up because no
  marker reached it, an oversized record, an unknown boundary);
- they exceed 2 MiB, after which that conversation holds nothing further;
- the conversation's next marked turn comes more than seven days after the
  newest held one. Later turns may be held again.

A turn with no marker of its own is still never held or backfilled; one that
Pensieve later gave the marker its briefing missed has one. Nothing
leaves the machine before a destination and an enabled consent generation
exist, and the server checks both again on upload. At turn end both Claude and Codex ask
`/hooks/marker` to confirm the first company if exactly one was observed.
Claude checks subagents first. Codex uses the original turn ID and can ask
at Stop even before task completion reaches the file. A one-prompt chat
therefore need not wait for another user prompt. The next hook retries when
the service cannot confirm the destination.

### One context per conversation

A conversation is saved to one context: the first company whose briefing or
company tool content it receives. A sticky root briefing counts even when the
first tool then targets another company. The server records exposure only for
calls it can tie to the conversation (Codex's thread ID or a bound Claude
tool-use ID), so the helper also reads company tool calls' `context_id`, or the
context carried by canonical `https://app.pensieve.uk/r/...` URLs in
`read.identifier` when the separate id is omitted. A batch of URLs must all
identify the same context, matching the server's implicit read routing. A valid
explicit id takes precedence. This applies whichever connection carried them:
any MCP server whose name contains
"pensieve", and Pensieve's company tool names on any other server. This is the
backstop when a binding hook fails open or a connection is never bound, which
is every call through Claude desktop's connectors. Claude subagents' transcripts
(`<session>/subagents/agent-*.jsonl`) are read for company calls too: they are
never captured, but their results return to the conversation. Nothing uploads
while unread subagent bytes remain; a replaced subagent file is reread whole, and
records too large to decode are skipped: they are tool results, since a model's
own call is far smaller. A second company discovered in a subagent discards every
pending parent turn and unacknowledged batch, including turns held across scan
budgets. Subagent observations arrive out of parent-turn order, so withdrawing
only the current turn cannot establish a safe boundary. Already accepted server
history is unchanged. Generic
help and `list_contexts()` are discovery, not company exposure.
Each conversation's scan, observation and upload share one nonblocking private
lock, including recovery and pathless exit hooks. A concurrent hook retries on
the next lifecycle event instead of appending unverified turns to an upload
whose subagent observation has already completed.
Authenticated briefing contexts persist across account and consent changes;
turning sharing off does not remove a briefing from the model's working memory.
A Codex native failure without a result or error carries no company content.
A managed connector explicitly identifying another provider is separate too.
A partial result, error text or opaque server alias cannot establish that.
The local guard therefore still counts ambiguous calls, including attempts
through a renamed Pensieve server.

When the exposure parser changes, unverifiable pending bytes are discarded.
The helper checks prior records with the current parser before saving new
turns. Previously accepted history stays in Pensieve. The local boundary
version is independent of wire protocol 2.
When a second company appears, saving stops for the rest of the host conversation.
The current turn's unsent events are withdrawn and later markers cannot restart
saving, even for the first company, because both companies remain in the model's
working memory. A batch already accepted before the switch stays accepted.

Codex nested native MCP records are checked for reads as well as writes, on any
server and in any turn of the thread. If a native record omits arguments, the
server, which receives Codex's thread ID, still fences the conversation before
returning the company result. Uploads check that live fence under a row lock, so
a marker from the start of the switching turn cannot admit its later bytes.
An exact accepted batch can replay its receipt, but no new batch can enter a
stopped conversation. `/clear` or a new conversation starts saving again.

### Turn identity and lineage

Newly observed turns carry the additive `capture` envelope from
[Pensieve #973](https://github.com/pensieve-io/pensieve/pull/973): a turn ID,
an exact preceding captured event reference, native tool-call IDs on tool
events, and separate empty `turn_end` events when completion is known.
Codex supplies its native turn ID; Claude uses the initiating user message UUID.
Older records without a usable native ID use the stable prompt event ID.
Existing event IDs remain file-position based, so repeated identical text
remains distinct. Input-bearing calls add `capture.tool_name` and put their input
in the event's bounded `content`; older name-only calls keep their original shape.
Empty input is distinct from missing input. Inputs never enter the identity
metadata, and queued retry bytes and already acknowledged events remain unchanged.
The protocol guard requires a service accepting this field before any upload.

Predecessors describe retained visible events, not every internal host record.
They survive upload acknowledgement and resume. Account, context, consent,
deletion and unknown attribution boundaries break the chain. A consent generation
change within the same context waits for a fresh prompt. A second company stops
capture for the conversation. Protocol-2 upgrades discard pending bytes from
older helpers whose company exposure history cannot be verified; existing
server transcripts and receipts remain. Metadata for new work starts with its
next observed prompt. These references are client reports, not authorization
or server-authenticated evidence of a successful tool write.

### Forks

A fork saves as a branch of its parent. It uploads only the turns after the
copied history, and its first event names the last saved event it still holds
as `capture.parent`, so Pensieve shows the shared history above it without a
second copy. The hosts make forks in three ways, all handled by
`capture_fork.py`:

| Host | How the fork is known | Where its own turns begin |
| --- | --- | --- |
| Claude desktop app (rewinding or editing an earlier message) | A leading `derived-from` record names the source session | The first record whose `uuid` the parent's transcript never wrote |
| Claude Code `--fork-session` | No source record: each copied answer carries `requestSessionId`, the conversation that requested it, and the last one names the source | The same |
| Codex `fork` | `session_meta.forked_from_id`, with `forked_from_ordinal_exclusive` | Its transcript holds no copied history (Codex 0.175.0); everything written before its first hook is skipped |

Until 2026-12-21 every fork was refused, because an exact parent event proves
ancestry but not which companies the copied window exposed. The window is now
proven before anything is saved:

- The parent's own spool on this machine is read (read-only). It must have been
  written by the current exposure parser, not be stopped, and still describe
  the parent's transcript; the parent's turns written since its last hook (up
  to 4 MiB) are read again for company use.
- The fork's copied history is read again with the same parser, and so are the
  parent's subagents.
- With installation proof, the helper registers a placed fork at
  [`POST /hooks/fork`](hook-protocol.md) even with local evidence. Otherwise
  the service could keep returning a marker with no destination. The service
  can confirm the company when the local spool is gone. When neither knows the
  parent, a complete copied history (Claude's: it opens with a prompt and was
  never compacted) is its own proof; anything less stays pending.

**Which turn it follows.** The nearest saved one before the fork point, so a
last turn that was never uploaded costs the branch that turn, not its history:

- Each fork keeps the saved events it inherited (`inherited` in its spool), so
  rewinding a rewind to before its own turns follows the original conversation.
- A conversation that stopped saving keeps the anchors of what Pensieve had
  accepted, so a fork of it still follows them. Events it never sent are
  erased and never named.
- Codex names only the ordinal it forked at. Turns it had rolled back by then
  are not in the window, so only events after the last `thread_rolled_back`
  count. Where the parent's transcript cannot be read, only an event at the
  exact fork point does.
- With no such event the new turns stand alone.

**A paused parent.** A fork of a conversation whose member paused it starts
paused, says so once, and saves only after its own resume command. The parent's
pause is read once, when the fork is first seen: pausing or resuming either
conversation later leaves the other alone.

A switch on the parent **after** the last copied event need not stop the
child. The plugin requires an ordered switch, a local anchor before it and a
compatible copied window. It sends that exact event ID for confirmation by
the service under the same account. An unordered subagent switch cannot
establish such a boundary. A second company in the inherited window or new
turns still stops saving.

A missing file, partial header, unavailable service or incomplete subagent
scan leaves verification pending. A later hook resumes subagent observation.
Codex remembers the original file boundary across lookup retries. Claude
checks copied record identities and refuses a copy after the first new turn.
A pause is remembered even before there is a spool. At resume, earlier
records still count for company exposure but cannot be queued or uploaded.

### Joining or resuming an existing conversation

An empty verified history can start immediately. A late installation, parser
upgrade or previously refused start can verify a native log in bounded passes
without uploading any prior text. The review retains company use, marker owner
and parser progress. A missing opening prompt, compacted history without proof,
a different account or mixed companies prevent resumption. A fresh marked
prompt after verification is required. Interruptions, revocations, and
unverifiable old queued data never grant permission to backfill.

Stored predecessor references remain readable within the same author, client,
context and consent generation. In-place Codex rollback breaks the local chain.

Codex's native `task_complete` and `turn_aborted` records certify completed and
interrupted turns respectively. Claude completion requires an `end_turn`
assistant message followed by a successful native Stop summary with no
continuation reason. A Stop invocation, tool result or process exit alone never
certifies completion. Claude interruption and unrecognised failure signals
remain incomplete. Claude's `[Request interrupted by user…]` notice, like its
local `/compact` and `/clear` output, is recognised by its prefix on a record
without prompt provenance and never opens a new turn, so an interruption keeps
the conversation in one segment. An invoked skill (`<command-message>`) also
lacks provenance but still opens its turn. A message the member sends while
Claude is working, and the running turn takes in, is written as a
`queued_command` attachment, not a user record. It is saved as the member's
words inside that turn, in order: it opens no turn and needs no receipt of its
own. Only a prompt whose `origin.kind` is `human` counts, since a subagent's
report and a background task's notice take the same shape. If an interruption
puts the message back to run as its own turn, under the same ID, that turn
opens without repeating it. A user record whose `origin.kind` is
`task-notification` was typed by nobody, but opens its turn, so the reply needs
its own receipt. When its text begins with the `<task-notification>` tag it is a
background task's completion notice, and is never captured. Any other text is
the instruction a scheduled run began with: it is saved as a `user` event with
`capture.scheduled` set to true. Claude can run Stop before its final reply reaches the
transcript and write it while the hook runs (about 0.1 s later in interactive
sessions on Claude Code 2.1.332; in `-p` mode it was already written). When
Stop reports a final message, the capture hook waits up to 0.75 s for the
newest assistant record to end its turn, then reads as usual. The hook stays
synchronous: an asynchronous Stop hook never ran in `-p` mode. Native terminal
records written later still upload at a later checkpoint (including bounded
recovery from another chat).

SessionStart establishes a baseline, prompt/Stop checkpoints work, and
SessionEnd attempts a short best-effort flush. Immutable events and exact-byte
receipts tolerate retries, resume and out-of-order delivery. There are no
message edit revisions or active/inactive updates. The private SQLite spool is
bounded at 16 MiB per conversation, retaining valid unacknowledged work when
full. Ordinary hooks reserve 0.6 seconds of their existing 2.5-second budget to retry up to eight other same-client spools, using a private round-robin cursor. Recovery uses only stored paths and native session identities; it never discovers host history. Missing or replaced transcript files cannot prevent already durable batches from uploading, while unseen content still requires the original file. Busy or damaged spools are skipped. SessionEnd performs no cross-session recovery; it keeps a 0.9-second budget on Claude and uses the full 2.5 seconds on Codex, whose turn-completion record is written after Stop and would otherwise wait for a later conversation. There is no background daemon; recovery needs another hook on the same device.
Each upload may use the remaining hook budget, so ordinary hosted receipt
latency does not pin the queue to an already accepted batch. The host deadlines
remain unchanged apart from Codex's SessionEnd, which has three seconds; Claude's
SessionEnd still uses its shorter best-effort budget.

Saved transcripts remain **until explicitly deleted**; they do not expire after
90 days. Deletion erases raw content and keeps content-free tombstones against retry
resurrection. Members can remove their own transcripts through Sources or the
connector's stop-sharing-and-delete choice. Extracted company knowledge remains.
Account/context deletion also removes its stored content.

## Supported clients and verification

The pilot targets local macOS Codex CLI and Claude Code. Desktop, ChatGPT Work,
Cowork, ordinary chat tabs, Windows and ephemeral sessions without a local
transcript require separate verification. MCP connectivity does not prove capture.

Package tests cover credential import, private storage, client/consent boundaries,
retry, deletion, indefinite retention, held turns before the first company,
late markers for a failed briefing's turn and no backfill from a later turn's
marker or of disabled work. Synthetic installed-client probes are
in [client-probes.md](client-probes.md). Live MCP sign-in registration, the sharing page, Connector settings, fresh installation, updates and
resumed sessions remain release checks.
The guarded helper may be merged before the companion application release:
it checks protocol support and preserves pending work until compatible services
are deployed. Functional acceptance still requires the complete application stack
through [Pensieve #996](https://github.com/pensieve-io/Pensieve/pull/996), its verified
body migration and current API/MCP/worker builds. See
[release order](../CONTRIBUTING.md#release-order). Storage, retrieval, verified
write links, extraction and naming remain application responsibilities.

### Capture state and saving status

`capture_adapters.py` converts native records into one typed event stream;
`capture_state.py` owns the six phases `ready`, `awaiting_attribution`, `unmarked`
(answered before any marker, waiting for Pensieve to give one), `holding`, `capturing` and
`blocked`. Native tool/turn bookkeeping is separate from file positions,
credential cutovers and durable SQLite events/batches. Local legacy flags are
migrated without rewriting queued bytes or identities.

`capture_config.py` persists client-wide credential removals by scope. Each spool
applies a byte-position cutover when it next opens its known source, so restoring
the same key cannot import a disabled interval from a dormant conversation.
Unchanged scopes continue normally; frozen attributed batches retain their receipts.
The first observation also fences older spools across partial removal/restoration.
Removing an owner-wide fallback leaves unchanged explicit context keys authorised;
an explicit context revocation still wins. A new empty Claude file snapshots both
credentials and removal epochs so past revocations cannot discard its first turn.
No filesystem scan of host conversation history is introduced.

Before upload requests, `capture_protocol.py` checks the public
service `/capabilities` manifest: protocol 2, service type, native clients and
request bounds. No credentials are sent on this check. Absent/malformed/incompatible
manifests or service/network failure preserve exact batches.
Redirects and arbitrary service origins remain disallowed. Each process caches
checks for at most 30 seconds; the next lifecycle hook starts fresh. Servers also
reject unsupported `X-Pensieve-Capture-Protocol` versions with 426. A deleted or disabled segment returns a scoped 410; deployment route 404 remains retryable.
A context whose service is paused (billing hold or operator pause) returns 403
with `reason: "service_hold"`. Its batches are retained unchanged and recorded as
`service_hold`, distinct from a refused key (`forbidden`), so they upload once
service resumes.

Connectors distinguishes Sharing enabled from Last saved, which records a
retained accepted server upload, not proof of an empty device queue. For a known
native session, inspect private local delivery status without network or body reads:

```sh
python3 pensieve/scripts/conversation_capture.py --client codex --status SESSION_UUID
```

The result contains per-segment context, queued count, last attempted delivery
status and last validated acknowledgement time (up to 100 segments).
`held_turns` counts marked turns waiting for the conversation's first company
(see [turns before the first company](#turns-before-the-first-company)), and
`unsaved_turns` counts turns given up because no marker reached them (see
[a turn whose briefing failed](#a-turn-whose-briefing-failed)). A stopped
or blocked conversation adds `stopped` and `blocked_reason` (for example
`unproven_start`, `conversation_stopped` or `multiple_contexts`), `health`
carries the client's upload health below, and `paused` / `paused_at` report a
pause on this machine (`paused_at` is null when the pause file holds no valid
time); `conversation_paused` is present while the member has paused this
conversation. It never prints transcript text or
keys, creates a spool or infers saving from MCP login.

#### Upload health

Every upload attempt records `health-<client>.json` beside the spools
(`~/.local/state/pensieve/capture`, file `0600`), written atomically:

```json
{"last_attempt_at": "…", "last_outcome": "uploaded", "last_success_at": "…", "consecutive_failures": 0}
```

`last_outcome` is `uploaded`, `service_hold`, `capture_disabled`, `deleted`,
`conversation_stopped`, `forbidden`, `incompatible`, `invalid_receipt`,
`network_error` or `http_<code>`, or the local refusal `unproven_start`.
`consecutive_failures` counts attempts in a row where the service itself failed:
`incompatible`, `invalid_receipt`, `network_error` and `http_<code>` add one, and
`uploaded` resets it. The local refusal and the service's answers about one
context or conversation (`service_hold`, `forbidden`, `capture_disabled`,
`deleted`, `conversation_stopped`) leave it alone: each has its own notice, and a
held context or a refused key is retried on every recovery pass, which would
otherwise run up the count for every conversation on the machine. The file is
per client, covering recovery of other conversations too, and holds outcome
names and times only: no transcript content, key or conversation identity. A
busy health file is skipped rather than delaying an upload.

#### Not-saving notice

When a conversation stops saving for a reason its member would want to know,
the next `UserPromptSubmit` capture hook adds one short `additionalContext`
notice saying why, how to fix it and the `--status` command above:

| Reason | When |
| --- | --- |
| `unproven_start` | The start cannot be verified, and the latest marker shows sharing on |
| `unproven_history` | The earlier history cannot be verified |
| `inherited_history` | The inherited records conflict with the fork boundary or cannot be verified |
| `capture_upgrade` | An earlier version stopped capture on upgrade. The next scan can recheck this history |
| `conversation_stopped` | The service stopped the conversation (a second company or an account change) |
| `service_hold` | The latest upload was held because the context's service is paused |
| `capture_disabled` | The latest upload was refused because sharing is off |
| `forbidden` | The latest upload was refused because the service did not accept the context's upload key |
| `upload_failing` | The latest upload failed and at least three in a row have |
| `paused` | Saving is paused on this machine, and the conversation's newest marker shows sharing on |

Each reason is shown at most once per conversation, recorded in that
conversation's spool. When no reason applies but turns were given up since the
last notice ([a turn whose briefing failed](#a-turn-whose-briefing-failed)), and
the conversation's newest marker shows sharing on, the notice instead says how
many earlier turns Pensieve could not be reached in time to save. A stop the
conversation caused itself, such as using a second company, adds no notice.

#### Pausing one conversation

The member pauses the conversation they are in by sending a command on its own:
`/pensieve:pause` in Claude Code, `$pensieve:pause` in Codex, and
`/pensieve:resume` or `$pensieve:resume` to lift it. Each is a plugin skill
(`pensieve/skills/pause`, `resume`), which is what makes the host complete it,
but the skill never runs. The capture hook recognises the command, changes the
state and blocks the prompt with a reason the host shows the member, so no model
is called and the confirmation comes from the script that made the change.

| Host | Hook | How the command is recognised |
| --- | --- | --- |
| Claude Code | `UserPromptExpansion`, matched on `^pensieve:(pause\|resume\|status)$` | `command_name`, which Claude resolves, so the bare `/pause` alias counts and another plugin's `/pause` does not |
| Codex | `UserPromptSubmit` | A prompt that is nothing but `$pensieve:pause`, `$pensieve:resume` or `$pensieve:status`. Codex has no custom slash commands and no expansion event; a skill mention reaches the hook as the prompt's text |

A failure to record the change raises instead of confirming it. The prompt is
then not blocked and reaches the model as the skill, whose whole text says
saving was **not** changed. The same happens where the hooks do not run at all
(an older Claude Code without `UserPromptExpansion`, a client without hooks, the
skill installed alone), so an agent's reply to the command always means it did
nothing. The skills set `disable-model-invocation`, so a Claude agent cannot
call them itself.

The pause is `conversation_paused` in that conversation's spool:

- **At the pause**, the hook first reads the transcript as any capture hook
  does, so turns written before it are whole. Turns already queued still
  upload while paused, because a paused conversation may never be resumed and
  they were saved with their consent. This differs from the machine-wide pause
  below, which holds queued work until resume.
- **While paused**, the capture hooks read nothing from the transcript, for
  this conversation's own hooks and for another conversation's recovery pass.
  The anchor hook sends and queues nothing for it. Briefings still load.
- **At the resume**, the hook reads the transcript again with a fence at its
  current end: everything written while paused is read for the companies it
  names, so a second company there still stops saving for good, but none of it
  is attributed, spooled or uploaded. Saving restarts with the next prompt,
  which needs its own fresh marker.

A pause is forward-only. It does not withdraw turns already uploaded; deleting
the conversation in Pensieve does. `--status` reports `conversation_paused:
true` while it holds. The reply also says when the conversation was not being
saved anyway (sharing off, stopped earlier, or paused on the machine), so
"paused" is never read as "was saving until now".

`/pensieve:status` or `$pensieve:status` is a third command (skill
`pensieve/skills/status`), recognised and answered the same way, that changes
nothing. Its reply is a title, `Pensieve status`, then one `Name: value` line
per fact. Three setup lines lead, so it also serves as the last step of setup:
`Hooks` (always `running`, since the reply is the hook's own), `Signed in`
(`yes` once a hook has connected with the member's sign-in, else
`not confirmed yet` with what to try: the hooks cannot see the host's sign-in
itself, and an older setup that still saves reads this way too) and
`Company context` (`loaded` once the briefing hook has delivered a briefing to
this conversation for that account, read from `briefed_user_id` in the
briefing state and not from `needs_refresh`, which is set whenever a request
is in flight, as it is when Codex answers this command). Then `Saving` (`on`,
`off`, `not yet` or
`paused for this conversation`), then only those that apply: `Reason` (paused
on this machine, no company used yet, a second company, stopped earlier, sharing
off, or the service holding or refusing uploads), `Held` (turns kept on the
machine until they can be saved, such as before the first company), `Resume`, `Context` (`Name - id`, or the id alone until a
briefing has delivered the name; see [hook-protocol.md](hook-protocol.md)), `Last saved`, `Queued`, `Not saved`
(turns given up because Pensieve could not be reached in time), `Uploads` (a
run of failed uploads) and `Transcript`, the conversation's link in Pensieve,
shown once anything has been saved whatever its state now. It
reads the same local state as `--status` and the transcript's newest marker,
scans and sends nothing, so its times are those of the last capture hook. If it
cannot read that state it raises, and the skill's text says the status was not
read.

Neither the command nor its answer can be saved. Claude Code records a blocked
command as a `queue-operation` and an informational `system` record, neither of
which the capture adapter reads, and writes no marker for it; Codex writes no
prompt record at all (observed on Claude Code 2.1.326 and Codex 0.167.1).
`suppressOriginalPrompt` keeps the typed command out of the block message
Claude shows. Codex refuses hook output fields it does not know, so its answer
carries `decision` and `reason` alone.

#### Pausing on this machine

`pensieve pause` writes `paused.json` beside the spools (in
`PENSIEVE_CAPTURE_STATE`, or `~/.local/state/pensieve/capture`), holding
`{"paused_at": "<ISO-8601 UTC>"}`; `pensieve resume` deletes it. While the file
exists, saving is paused for every client on the machine. Its presence is what
counts: a file that cannot be read, is not a regular file or holds malformed
JSON still pauses saving, failing closed.

While paused, the capture hooks scan no transcript, read no upload credential
and attempt no upload; only the not-saving notice reads the transcript's newest
capture marker, and a spool it creates holds just that notice record. They observe the pause exactly as removing every
credential is observed (the client-wide observation in
[capture state](#capture-state-and-saving-status)): each spool is fenced at the
transcript position it next reads, so no turn written while paused is ever
attributed, spooled or uploaded, even after resume. The fence is placed when a
hook first runs after resume, so the turn in progress then is fenced too;
saving restarts with a later prompt carrying its own fresh marker. A
conversation started while paused can save new prompts only after the
plugin verifies its history and excludes the paused interval. Briefings and branch recall still load, and the anchor hook sends
and queues nothing.

Work spooled before the pause, whether queued turns or pending anchors, is held
unsent while paused and uploads after resume under the consent it was captured
with. Holding it keeps the promise that nothing leaves the machine while paused,
and discarding it would lose work the member had already agreed to share.

A pause that begins and ends while no hook of a client runs, for example within
one long agent turn, is invisible to that client: the presence file records no
history, so that turn uploads at its Stop as usual.

#### Conversation anchors

A saved conversation is also linked to the commits, pushes and pull requests
its own agent makes, through the `PostToolUse` hook described in
[conversation anchors](hook-protocol.md#conversation-anchors). Anchors carry
repository identities only, never transcript text, and are made only for a
conversation whose transcript is being shared. One made before the
conversation's first upload waits in `<client>-<session>.anchors.json` beside
the spool and is sent once that upload is accepted.

Those anchors are how a later conversation finds this one. After each shell
command the same hook checks the branch the command worked in and, on a branch
new to the conversation, the host adds the other saved conversations anchored
there to the model's context straight after the command; see
[branch recall](hook-protocol.md#branch-recall). Recall only reads, so it needs
no transcript sharing and still runs while saving is paused, like the briefing.


### Nested Codex write calls

The native `item_completed/McpToolCall` record identifies nested Pensieve
Page writes and `save_data` calls within an active `exec`/`wait` wrapper.
Capture retains the tool name and native call ID once, without arguments or
result bodies. It does not interpret a completed call as a successful write:
Pensieve #977 matches server changeset/job receipts before creating provenance.
Native records must match this thread and turn and identify the Pensieve server.

Codex emits these records at completion. A call naming another context stops
capture instead (see [one context per conversation](#one-context-per-conversation));
no combined output or timing heuristic assigns a call to a context. Old captured
events remain immutable; this adds no backfill and changes no existing retry bytes.

### Remembered harness preferences

Consent belongs to a user, context and harness type. The authenticated native marker
carries approved/declined/unknown status. Declining sharing suppresses further
sharing offers; upgrading an old upload-only key separately requires a fresh
registration through MCP sign-in. Once a private profile exists, changing the
sharing preference never re-pairs it. Same-machine apps of one harness reuse
`~/.config/pensieve/capture.json`. A new computer connects through its own MCP
sign-in and applies the remembered choice; merely visiting the sharing page cannot
authorise a helper. Cloud runtimes are not supported by this macOS-only sharing prompt.

## Protocol 2 cutover

Protocol 2 requires this helper. Version 1 and absent upload headers are refused.
An exposure parser upgrade discards unverified queued bytes. After a
successful local review only future turns can save. Accepted turns stay saved.
A helper installed before the coordinated server deploy waits for protocol 2.
