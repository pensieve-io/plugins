---
name: status
description: Shows whether the Pensieve plugin is set up here (hooks, sign-in, company context) and whether this conversation's transcript is being saved. A command the member types themselves, as `/pensieve:status` in Claude Code or `$pensieve:status` in Codex; the Pensieve hooks answer it before any agent runs.
license: Proprietary
disable-model-invocation: true
metadata:
  summary: Shows whether the plugin is set up here and whether this conversation's transcript is being saved.
  control: status
---

# Pensieve status

The status was **not** read. Say so plainly, and do not say or guess whether
the plugin is signed in, whether company context was loaded or whether this
conversation is being saved.

The Pensieve capture hook answers this command itself, before any agent sees
it. You are reading this file, so the hook did not act: either its hooks are
not running in this client, or the command arrived with other text or by
another route.

Tell the user to send the command on its own, exactly as `/pensieve:status` in
Claude Code or `$pensieve:status` in Codex. If they already did, tell them the
Pensieve hooks are not running here, so you cannot tell them whether the plugin
is set up or this conversation saved, and that transcript sharing for this context is shown in
Pensieve under Data → Connectors. Do nothing else: you must not read or edit
Pensieve's local files to work it out.
