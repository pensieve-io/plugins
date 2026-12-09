---
name: tree
description: Opens the company's Page tree in a pane beside the conversation. A command the member types themselves, as `/pensieve:tree` in Claude Code; the Pensieve hooks module answers it before any agent runs. Other clients have no pane.
license: Proprietary
disable-model-invocation: true
metadata:
  summary: Opens the company's Page tree in a pane beside the conversation in Claude Code.
  view: tree
---

# Pensieve Page tree

The pane was **not** opened. Say so plainly.

The Pensieve hooks module in Claude Code answers this command itself, before
any agent sees it, by opening the Page tree in a pane. You are reading this
file, so it did not act: this client draws no panes (Codex and the other
clients do not), this Claude Code build is too old to load the module, or the
command arrived with other text.

Tell the user the tree pane is available in a current Claude Code, where the
command is sent on its own, exactly as `/pensieve:tree`. Then offer to show the
top of the Page tree here in the conversation instead, and if they agree, read
it with the Pensieve `get_tree` tool.
