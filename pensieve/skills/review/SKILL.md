---
name: review
description: Turns review of Page changes on or off, or says which it is. A command the member types themselves, as `/pensieve:review on` or `/pensieve:review off` in Claude Code; the Pensieve hooks module answers it before any agent runs. Other clients have no review step.
license: Proprietary
disable-model-invocation: true
metadata:
  summary: Turns review of Page changes on or off in Claude Code, or says which it is.
  view: review
---

# Review Page changes

The setting was **not** read or changed. Say so plainly, and do not say or
guess whether review is on.

The Pensieve hooks module in Claude Code answers this command itself, before
any agent sees it. You are reading this file, so it did not act: this client
has no review step (Codex and the other clients do not), this Claude Code
build is too old to load the module, or the command arrived with other text.

Tell the user that review of Page changes works in a current Claude Code,
where the command is sent on its own, exactly as `/pensieve:review on` or
`/pensieve:review off`. There they can also set `"review_page_changes": true`
in `~/.config/pensieve/settings.json` themselves. Do nothing else: you must not
read or edit Pensieve's local files.
