"""Run the eval suite against a copy of the plugin that has no hooks.

`claude plugin eval` answers the plugin's tools from mock files. The mocked
server reaches the plugin's `PreToolUse` hook as a session-added server, not as
the plugin's own, and the hook rightly denies a plugin-named tool from any
other server. The shipped hook has no switch to stand it down, so this copies
the plugin to a temporary directory, leaves `hooks/` out and evaluates the
copy. Nothing here is loaded by an installed plugin.

    python3 pensieve/evals/run.py --ablation none --runs 1 --case company-question-reads-pensieve

Every argument is passed to `claude plugin eval`. Results are written to
`evals/results/` beside this file unless `--output-dir` says otherwise.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


def main() -> int:
    arguments = sys.argv[1:]
    if not any(argument.startswith("--output-dir") for argument in arguments):
        results = PLUGIN / "evals/results" / time.strftime("%Y-%m-%dT%H-%M-%S")
        arguments += ["--output-dir", str(results)]
    with tempfile.TemporaryDirectory(prefix="pensieve-evals-") as directory:
        copy = Path(directory) / PLUGIN.name
        shutil.copytree(PLUGIN, copy, ignore=shutil.ignore_patterns("hooks", "results"))
        return subprocess.run(["claude", "plugin", "eval", str(copy), *arguments]).returncode


if __name__ == "__main__":
    raise SystemExit(main())
