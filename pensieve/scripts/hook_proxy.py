"""Which proxy a hook may use to reach Pensieve. Standard library only.

On a member's own machine none: a hook never hands its key or a transcript to a
proxy the shell happens to name. A Claude Code cloud session has no other way
out: its own egress proxy resolves names and applies the environment's allowed
hosts, so a direct connection fails there whatever the member has allowed.
"""

from __future__ import annotations

import os
from urllib.request import getproxies_environment


def proxies() -> dict[str, str]:
    """HTTPS only, so a loopback HTTP fixture is always reached directly."""
    if os.environ.get("CLAUDE_CODE_REMOTE") != "true":
        return {}
    proxy = getproxies_environment().get("https")
    return {"https": proxy} if proxy else {}
