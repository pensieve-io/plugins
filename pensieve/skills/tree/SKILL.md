---
name: tree
description: Shows the company's Page tree when a member explicitly asks to browse it. Claude Code opens the tree in a pane. Other hosts use the Pensieve get_tree tool.
license: Proprietary
disable-model-invocation: true
metadata:
  summary: Browse the Pages in the selected company context.
  view: tree
---

# Browse the company tree

Claude Code handles `/pensieve:tree` in its hooks module when available.
When this skill runs, use the Pensieve `get_tree` tool to show the top of
the selected company's tree. Pass its `context_id` and start with depth 1.
If no context is chosen, call `list_contexts`. Use the sole context or ask
which one to open when there are several.

If the host renders the tree, let the member browse it there. In a text
conversation, show the top-level subjects from the result. Use a deeper
branch when the member asks for it. Preserve any links exactly as returned.
