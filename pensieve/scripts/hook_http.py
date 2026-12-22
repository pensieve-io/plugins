"""The one way a hook opens a connection to Pensieve. Standard library only.

It never follows a redirect. On a member's own machine it also uses no proxy: a
hook never hands its key or a transcript to one the shell happens to name.

A Claude Code cloud session uses its own egress proxy, the route that follows the
environment's allowed hosts. A direct connection keeps the rules the machine
started with, so allowing Pensieve during a session would not reach the hooks.
"""

from __future__ import annotations

import os
from urllib.request import (
    HTTPRedirectHandler,
    OpenerDirector,
    ProxyHandler,
    build_opener,
    getproxies_environment,
)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def proxies() -> dict[str, str]:
    """HTTPS only, so a loopback HTTP fixture is always reached directly."""
    if os.environ.get("CLAUDE_CODE_REMOTE") != "true":
        return {}
    proxy = getproxies_environment().get("https")
    return {"https": proxy} if proxy else {}


def opener() -> OpenerDirector:
    return build_opener(ProxyHandler(proxies()), NoRedirects())
