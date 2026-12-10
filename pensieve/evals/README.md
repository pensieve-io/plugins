# Plugin evals

A `claude plugin eval` suite for the Pensieve plugin. Every Pensieve tool is
answered from `mocks/pensieve/`, so a run needs no Pensieve account and reads
no company. The mocked company, Harbour Analytics, is invented.

```sh
python3 pensieve/evals/run.py --ablation none --runs 1 --case company-question-reads-pensieve
python3 pensieve/evals/run.py
```

Every run and every `llm` grader is a real model call on your own account. The
first command is the cheapest check that the suite still loads; the second
runs each case three times with the plugin and three times without it.

| Case | What it holds |
| --- | --- |
| `company-question-reads-pensieve` | A company question is answered from a Pensieve read, not from memory |
| `answer-keeps-citation-link` | The answer carries the source's Pensieve link exactly as the tool returned it |
| `chief-of-staff-triggers` | A weekly operating brief loads the Chief of Staff skill, before it asks what changed |
| `head-of-product-triggers` | A customer-signal review loads the Head of Product skill |
| `head-of-growth-triggers` | A growth review loads the Head of Growth skill |
| `coding-question-skips-pensieve` | A question with no company in it searches and reads nothing |

Only the mocked read holds the facts the first two cases ask for; `search`
returns pointers. A mock answers every call the same way whatever it is asked,
so `read` returns one Page for any identifier: enough to grade whether the
agent read and cited, not how well it navigates a tree.

Run the suite through `run.py`, not `claude plugin eval pensieve` directly.
A mocked server reaches the plugin's `PreToolUse` hook as a session-added
server (`{"name": "plugin:pensieve:pensieve", "source": "dynamic"}`), and the
hook denies a plugin-named tool from any server but the plugin's own. Nothing
may switch that hook off, so `run.py` copies the plugin to a temporary
directory without `hooks/` and evaluates the copy; it passes its arguments to
`claude plugin eval`, which asks whether to trust that copy (`--trust-plugin`
answers for a run that cannot ask). The suite therefore measures the skills,
the agent and the server's tools as a client without hooks has them, and says
nothing about the briefing. Run directly with the hooks on, only
`coding-question-skips-pensieve` can pass. Only the eight read-only tools are
mocked, so no case can write.

Results are written to `results/`, which Git ignores.
