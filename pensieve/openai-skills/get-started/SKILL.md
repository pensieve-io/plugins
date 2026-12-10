---
name: get-started
description: Walk a member through their first Pensieve read when they choose to set up the plugin.
license: Proprietary
---

# Get started with Pensieve

Show the member the company context they can read. Begin with `list_contexts`. If it returns a setup step, give the
member the returned link and explain that step. If sign-in is required, direct
them to sign in to the Pensieve connection in this host.

Use the context already chosen in this conversation, or the only one listed.
When several are available and none was chosen, ask which company they want
before reading any of them. Read that context's exact root Page link with its
`context_id`.

Give the member one concrete fact from the overview with its original citation,
then suggest a question they could ask about a subject the overview actually
covers. If the root is still being built or has no cited facts, explain what it
shows and use `info(help="setup")` for the relevant next step.

Name the context you read. If the plugin has supplied this conversation's
sharing status, report it in one line. Otherwise, in Codex, the member can type
`$pensieve:status` on its own to check whether the hooks are running and this
conversation is being saved. A successful MCP read establishes access only.
Setup itself only reads.
