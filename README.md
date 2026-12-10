# Pensieve Plugins

Give your AI a shared, cited understanding of your company. The Pensieve plugin
connects it to your company's context layer and bundles three things:

- **MCP tools** to read the company map, follow citations to sources and contribute
  knowledge through Pensieve.
- **Role skills** that give the agent a way to work as your Chief of Staff, Head
  of Product or Head of Growth.
- **Context hooks** that load company context automatically, refresh it as the
  company map changes and restore it when the client shortens conversation history.

One plugin installs the tools, skills and hooks together. Sign in to your
[Pensieve workspace](https://pensieve.uk) and choose the company context you
want the agent to use. Automatic context loading requires a client that runs
plugin hooks, such as Claude Code or Codex CLI.

## Role skills

Each skill defines a role's judgement and recurring tasks, while Pensieve
provides the company knowledge it works from.

| Skill | Role | What it does |
| --- | --- | --- |
| `chief-of-staff` | Chief of Staff | Reads the whole company and tells the leadership team what changed, what needs deciding, and who owes what by when. |
| `head-of-product` | Head of Product | Turns customer evidence into the few things product should act on, and knows what has already been tried or declined. |
| `head-of-growth` | Head of Growth | Judges each channel on what it actually returned, and names the next mechanism worth trying rather than the next idea. |

A fourth skill, `company-context`, is not a role. It carries the plugin's
standing guidance for any company question: start from the root Page, read down
the tree before searching, open the cited source, keep citation links intact
and write back what is new. Where hooks run, the briefing already says this;
the skill is how a client without hooks, such as Claude chat, gets it.

In Claude Code the plugin also adds a `researcher` subagent (an experiment).
Claude can hand it a company question; it reads Pensieve on a low-cost model
with the read-only tools alone and returns a short, cited answer, so the Pages
and sources it opened stay out of the main conversation.

## In Claude Code

In Claude Code the plugin also draws a few things of its own. Each one stands
aside when it cannot draw, and Claude Code's own display takes its place.

- **Indicator:** beside the prompt, the Pensieve mark, the context this
  conversation works in and a dot for whether it is being saved, once
  something of Pensieve is known to the session.
- **Tree pane:** `/pensieve:tree` opens the company's Page tree beside the
  conversation. Open a branch, add a Page to your prompt or open it in the
  reader. Restricted Pages are marked. With several contexts and none yet
  chosen for the conversation, the pane asks which one to show.
- **Reader:** opens a Page beside the conversation, from the tree or the
  sources line, with its child Pages, its citations and a link to the same
  item in Pensieve. A source or Decision linked in it opens in the same pane,
  with a way back. The terminal has one reader pane; every other surface
  gives each Page opened from the tree or the sources line a tab of its own.
- **Sources line:** after an answer that used Pensieve, one line counts the
  Pages, sources and Decisions Claude read and what it wrote; open it to see
  them.
- **Save toast:** a short notice when Claude saves a source or proposes or
  changes a Page.
- **Status card:** `/pensieve:status`, `/pensieve:pause` and
  `/pensieve:resume` answer in a card that shows whether this conversation is
  being saved and to which context, with a button to pause or resume.
- **Page review:** `/pensieve:review on` shows you each change to a Page
  before it happens; see [Review Page changes](#review-page-changes).

## In Codex

After installation, choose **Set up** in hosts that offer it, or invoke
`$pensieve:get-started`. Pick your company and see a fact from its overview
with the original citation. In an existing conversation, setup uses the company
already selected.

`$pensieve:tree` opens the selected company's top-level Page tree through MCP.
A text client shows the outline in the conversation. Hosts that render the
Pensieve tree view can display it inline. Page-change review is a Claude Code
command.

## Install

**Install this plugin and sign in; you do not need to add a standalone Pensieve
connector as well.** A connector on its own supplies MCP access without native
skills or hooks. In Claude, the directory connector and plugin can coexist
without duplicating tools when they use the same server URL. Other clients may
handle extra manual connections differently.

[Open Claude plugins](https://claude.ai/customize/plugins) ·
[Open ChatGPT plugins](https://chatgpt.com/plugins) ·
[Client setup guide](https://docs.pensieve.uk/mcp-server/clients)

These links open setup screens. Use the Git marketplace instructions below to
install this package; a link does not install or authenticate it automatically.

### Codex CLI

Run these commands in a terminal:

```sh
codex plugin marketplace add pensieve-io/plugins
codex plugin add pensieve@pensieve
codex mcp login pensieve
```

The first command registers this catalogue, the second installs the complete
plugin, and the third signs you in. Complete the browser sign-in, enable the
plugin's hooks if prompted, then start a new chat.

### Claude Code

Run these in your terminal:

```sh
claude plugin marketplace add pensieve-io/plugins
claude plugin install pensieve@pensieve
```

Open Claude Code, run `/mcp` to sign in to Pensieve, and enable the plugin's hooks.
Start a new conversation to use the installed plugin.

For both command-line clients, `python3` (3.9 or newer) must be available to the
client's command runner for the bundled hook helper.

### Desktop and workspace clients

**Claude web, Desktop and Cowork** (paid plans with plugins enabled):

1. Open [Claude plugins](https://claude.ai/customize/plugins). In Cowork, open
   the Cowork tab first, then **Customize → Plugins**.
2. Choose **+ → Add marketplace → Add from a repository**.
3. Paste `https://github.com/pensieve-io/plugins` and sync the marketplace.
4. Open the Pensieve marketplace, install **Pensieve**, sign in when prompted
   and start a new conversation.

**ChatGPT desktop / Codex desktop:** with the
[Codex CLI](https://learn.chatgpt.com/docs/codex/cli) installed on the same
computer, run the three Codex commands above. Restart the desktop app, open
**Plugins**, select the Pensieve marketplace and enable the installed plugin.
Review any hook permissions, then start a new chat in Work or Codex.

**Managed ChatGPT workspaces:** an admin opens **Admin → Plugins → Add → Import
marketplace**, enters `https://github.com/pensieve-io/plugins` as **Source**, and
leaves **Path** and **Branch** empty. After import, make Pensieve available to
the workspace. Members open **Plugins**, choose their workspace and install
Pensieve. Complete sign-in when prompted. A plugin marked **Desktop only** must
be installed and used in the desktop app.

These routes use our public GitHub marketplace. Add it first; publishing a
GitHub repository does not add a plugin to either client's public directory.
The catalogue and plugin are both named `pensieve`. A settings link opens the
host's setup screen; it does not install the plugin for you.

Claude lists its MCP connector and full plugin separately. OpenAI uses one
universal public plugin directory shared by ChatGPT and Codex; our public
submission should contain both the MCP connection and these skills. See
[directory distribution and branding](docs/distribution.md) for the canonical
listing fields and publishing process. Git publication and directory approval
are separate steps.

The components available depend on the client and workspace settings:

| Client | Installation and skills | Automatic context hooks | Verification |
| --- | --- | --- | --- |
| Codex CLI | Git marketplace; bundled MCP connection and skills | Supported by the packaged Codex adapter | Synthetic probes on 0.154.0; live install/update pending |
| Claude Code | Git marketplace; bundled MCP connection and skills | Supported by the packaged Claude adapter | Synthetic probes on 2.1.267; live install/update pending |
| Codex desktop app | Plugin marketplace; availability depends on account/workspace | Requires the app to run the packaged hooks and helper | Pending |
| ChatGPT Desktop / managed workspace | Workspace admins can import this GitHub marketplace; app access and authentication are separate | Package import alone does not establish hook execution | Pending |
| Claude Desktop Chat / web chat | Plugin skills and connectors where enabled | Claude documents hooks as unavailable in Chat | Pending |
| Claude Cowork | Custom Git marketplace or plugin upload; skills and connectors | Claude documents hook support; this adapter still needs a live check | Pending |
| Other MCP clients | Connect the hosted MCP service; install skills separately where supported | Requires a compatible hook runner | Client-specific |

Connecting only through MCP does not install skill files or lifecycle hooks.
ChatGPT imports that declare MCP servers can be marked **Desktop only**, even
when the server is remote. See [OpenAI's marketplace import guide](https://learn.chatgpt.com/docs/enterprise/plugin-management)
and [Claude's plugin support guide](https://support.claude.com/en/articles/13837440-use-plugins-in-claude)
for host capabilities. The table records package verification as of 15 September
2026; it does not imply production or desktop acceptance.

Follow the [client setup guide](https://docs.pensieve.uk/mcp-server/clients)
for MCP connections and standing instructions. Developers can run the
[client probes and live acceptance checks](docs/client-probes.md) before publication.

## Updates

New skills and hooks arrive as updates to the same `pensieve` plugin. Refresh
the marketplace and update the installed plugin, then start a new conversation
and enable any newly requested hooks. Uninstalling first is unnecessary.

In Claude Code, open `/plugin` → **Marketplaces** → **pensieve** →
**Enable auto-update** to receive updates automatically. Third-party
marketplaces have auto-update off by default. See
[Claude Code's update guide](https://code.claude.com/docs/en/discover-plugins#configure-auto-updates).

For a local Codex Git marketplace, refresh and install the latest bundle:

```sh
codex plugin marketplace upgrade pensieve
codex plugin add pensieve@pensieve
```

Desktop clients manage marketplace syncing separately. Use your client's
marketplace sync or plugin update controls; automatic updates depend on its
settings. Receiving the package also requires a host that supports its hooks.

## Automatic company context

After you sign in to the Pensieve MCP server, the hooks connect this device
automatically when the authenticated MCP connection is established; company
briefings load on the next session or prompt hook. Transcript sharing is an independent choice and can remain off.
Existing upload-only installations receive a new restricted hook credential;
old credentials never gain extra access.

Before the first response after connection, command hooks load a briefing containing the selected
company's overview, top-level topics, available source trees and guidance for
further reading. The agent uses MCP tools to open the detail and its sources.

The plugin checks for an updated briefing before subsequent prompts and
restores it after the client compacts the conversation. A conversation works in
one context: the first one it reads or uses. With a single context, the briefing
loads it from the start; with several, a new conversation's briefing lists them
and names the most recently used, until the agent opens one. A saved
conversation goes to that context and stops saving if the agent uses a second.

In Claude Code and Codex, a subagent does not receive its parent's briefing. When one
starts in a briefed conversation, a hook gives it the standing guidance and the
context that conversation works in, from local state: no request is made and no
company content is passed.

A bundled script fetches briefings; agents see only ordinary company tools.
The context hooks send delivery receipts for the briefing the client received.
Optional [work conversation capture](docs/conversation-capture.md) requires your
approval per user, context and harness type. Each device connects its own private
credential through MCP sign-in. Once connected, the plugin asks once on a separate
Approve/Deny page; **Data → Connectors in the context** manages sharing after either choice. No setup
skill, credential download or terminal command is needed. New visible work
belongs to the conversation's context for team handoffs. Previous chats are not imported.

### Pausing one conversation

To stop saving part of a conversation, send the pause command on its own:
`/pensieve:pause` in Claude Code or `$pensieve:pause` in Codex. Send
`/pensieve:resume` or `$pensieve:resume` to start saving again. Both complete
as you type them. The plugin's hook answers them itself, so no agent runs and
the reply you read confirms what was done.

`/pensieve:status` or `$pensieve:status` says whether the plugin's hooks are
running, whether it is signed in and whether company context was loaded into
this conversation: send it as the last step of setup. It also says whether
this conversation is being saved, to which context, when it last saved and, if
it is not, why. A
member of several contexts sees `not yet` until the conversation uses one. Once
something is saved it also gives the link to the saved transcript.

A pause covers this conversation only and looks forward only. Turns before it
stay saved; to remove those, delete the conversation in Pensieve. Nothing
written while paused is saved, even after you resume. If an agent replies to
the command instead, saving was not paused: the hooks are not running in that
client.

## Tool permissions

In Claude Code, the plugin approves calls to Pensieve's **read-only** tools without
a permission prompt: `search`, `read`, `get_tree`, `list_contexts`,
`list_trees`, `info`, `search_changes` and `read_change`. These only read what
your Pensieve account can already see. Every tool that writes or changes
permissions (`save_data`, `create_page`, `edit_page`, `delete_page`,
`merge_pages`, `move_page`, `set_lock`, `change_*`, `dismiss_*`) keeps Claude
Code's normal prompt, and so does any tool added later until a plugin release
lists it as read-only. A call is approved only once the hook has tied it to its
conversation, and your own deny and ask rules still apply. The same holds for
the claude.ai Pensieve connector's tools (`mcp__claude_ai_Pensieve__*`). A
server you added by hand keeps its prompts, since any server can be given the
name `pensieve`. Codex is unchanged.

To switch this off, create `~/.config/pensieve/settings.json`:

```json
{"auto_approve_reads": false}
```

`auto_approve_reads` restores the prompt for the read-only tools. If the file
exists and cannot be read as JSON, approval is treated as off.

### Review Page changes

Off by default. Run `/pensieve:review on` (or set `"review_page_changes": true`
in `~/.config/pensieve/settings.json`) to have Claude show you each edit,
merge, move or deletion of a Page, with Save and Skip, before it happens.
Saved sources and proposed Pages are never held: curation reviews those.

## What the plugin sends, and where

The plugin runs local command hooks and a header helper (Python scripts in
`pensieve/scripts`). They talk to one destination: Pensieve's hosted service at
`https://mcp.pensieve.uk`, the same service the MCP tools use. The sharing
choice opens a page on `https://app.pensieve.uk` in your browser. Nothing is
sent to any other party. Our [privacy policy](https://pensieve.uk/privacy)
covers how Pensieve handles what it receives.

**Sent once you sign in, whether or not you share conversations:**

| What | When | Contents |
| --- | --- | --- |
| Installation proof | Each MCP connection | A random value created on your machine, sent as the `X-Pensieve-Plugin` header beside the client's own OAuth sign-in |
| Briefing request | Session start and each prompt | Client name, the client's session id, the hook event name and a delivery id. No prompt text and no file contents |
| Delivery receipt | After a briefing is shown | An opaque token from that briefing |
| Tool binding (Claude Code) | Before each Pensieve tool call | The session id and that call's tool-use id |
| Branch recall | After a shell command on a branch new to the conversation | The repository's remote URL, with any embedded credentials removed, and the branch name |

**Sent only after you approve sharing, which is off until you choose:**

| What | When | Contents |
| --- | --- | --- |
| Work conversation | At prompt, stop and session-end hooks | Visible user and assistant messages, the images you put in your prompts, tool names, tool inputs and visible text results, and references to artifacts. Reasoning, system instructions and hook payloads are left out; configured credentials and common secret patterns are redacted, though ordinary prose can still contain a secret |
| Conversation anchors | After `git commit`, `git push` or `gh pr create` | Repository URL, branch, commit SHA and pull request number and URL. No transcript text |

Saved conversations are visible to the members of the Pensieve context they
belong to, and stay until deleted. To read them, the capture hook reads the
client's own transcript file for the current conversation. The only other file
it opens is an image you attached to a prompt, where the client recorded a path
to it; every other attachment is noted without being opened.

**Kept on your machine:** the installation proof, connection profile, your
optional `settings.json` and a small per-conversation record (briefing state) in
`~/.config/pensieve` (directory `0700`, files `0600`), and a bounded queue of
unsent conversation events with upload status in `~/.local/state/pensieve/capture`.
The scripts never read the client's OAuth tokens, and company content is not
cached locally.

**Your controls:** approve or decline sharing per context and client on the
Approve/Deny page, and change it later in **Data → Connectors**. Revoking the
installation in Pensieve stops the
hooks; removing the plugin removes them. Delete a saved conversation from
Sources. [Conversation capture](docs/conversation-capture.md) and the
[hook protocol](docs/hook-protocol.md) give the full detail.

## Reset a connection

Revoked installations stay revoked. To connect again or switch Pensieve accounts,
close active sessions, run the bundled script from your installed plugin directory,
then authenticate/reconnect the plugin's MCP server:

```sh
python3 /path/to/pensieve/scripts/plugin_connection.py --client claude --reset
# For Codex, use --client codex, then: codex mcp login pensieve
```

Reset rotates the local installation proof, removes that harness's cached
credential and fences its queued transcripts. It does not delete saved transcripts
or change your sharing choices. Reconnect never automatically undoes revocation.
A native OAuth account change also revokes the old hook installation.

The installation credential is separate from OAuth: clearing native MCP login
alone does not disconnect hooks or opted-in capture. Revoke the installation in
Pensieve to stop both; Data → Connectors turns transcript sharing off independently.

For Codex, remove a standalone `mcp_servers.pensieve` entry when installing the
full plugin: a manual server with the same name overrides the plugin configuration
and its header helper. Authenticate the plugin server with `codex mcp login pensieve`.
Claude exposes it as `plugin:pensieve:pensieve` in `/mcp`. A hook can direct you
there; it cannot launch Claude's interactive login from a background hook.

## Other ways to use the skills

Scheduled tasks inherit installed skills, so a role can run on a cadence — a Monday operating brief, a weekly customer-signal review — with the destination and schedule named in the task, never in the skill.

`npx skills add pensieve-io/plugins` installs the skill files alone into harnesses
that read Agent Skills. MCP clients connected to the
[Pensieve server](https://docs.pensieve.uk/mcp-server/clients) are also offered
each skill as a prompt and a `skill://` resource.

The [hosted skill index](https://pensieve.uk/.well-known/agent-skills/index.json)
publishes checksums for the application release's pinned skill snapshot. That
snapshot can lag this repository's latest revision; its checksums do not verify
an arbitrary latest Git install.

## Docs

Each skill's page shows the file in full, with setup for the scheduled agent step by step:

- [Build your AI team](https://docs.pensieve.uk/agents)
- [Directory distribution and shared branding](docs/distribution.md)
- [Hire a Chief of Staff](https://docs.pensieve.uk/agents/chief-of-staff)
- [Hire a Head of Product](https://docs.pensieve.uk/agents/head-of-product)
- [Hire a Head of Growth](https://docs.pensieve.uk/agents/head-of-growth)

## Contributing

This repository is the source of truth for the installable Pensieve plugin.
Edit skills, client manifests, MCP connection configuration, hooks and the local
helper here. Claude and Codex share the skills and helper, with separate
manifests and hook adapters where their clients require different formats.

Pensieve's hosted MCP server, authentication and company data remain in the
application repository. Its backend and docs import a pinned copy of the skills
from this repository; they do not publish or overwrite the plugin.

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks, client probes, the
[eval suite](pensieve/evals/README.md) and release order.

### Connect conversations

Native MCP sign-in authorises the installation during connection discovery. In Claude's cloud
sessions (Claude Code on the web, Cowork, chat) it pairs on the first Pensieve tool
call instead, with no click. A Claude Code cloud environment must allow
`mcp.pensieve.uk` in its network access (**Edit cloud environment → Network
access → Allowed domains**). The default environment blocks it: Pensieve's tools
still answer, but the plugin cannot load the briefing, pair or save.
The private header helper runs before login and shares only an installation
proof; OAuth tokens remain in the harness. The
plugin then asks once, on a separate Approve/Deny page, whether to save
conversations for your harness type in that context. Compatible apps of the same harness share your
preference, while another context or harness has its own choice. Declining keeps MCP tools available
and does not trigger repeated prompts. After either choice, change sharing directly in **Data → Connectors in the context**. Declining keeps the hook linked with saving off; no reconnect action is needed.
Normal hooks complete pending setup and retry authorised uploads. V1 saves new
work in fresh conversations, with no history import. Forks and conversations
whose earlier company exposure was not observed cannot save; start a fresh chat, and the
plugin tells the agent once when a conversation is not being saved. A saved conversation is
also linked to the commits, pushes and pull requests its agent makes. Saved transcripts remain until
explicitly deleted.

The MCP manifest embeds the same private header helper for Codex, whose HTTP
helper has no plugin-relative working directory. After editing
`pensieve/scripts/plugin_headers.py`, run `python3 scripts/build_mcp_config.py`.
The package test rejects drift between source and embedded command.
