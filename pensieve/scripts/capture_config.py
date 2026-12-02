"""Private, client-scoped plugin credentials. Standard library, Python 3.9+."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

CONFIG_PATH = Path.home() / ".config/pensieve/capture.json"
MAX_CONFIG_BYTES = 65536
CLIENTS = {"codex", "claude", "cursor"}


class ReconnectRequired(ValueError):
    """An obsolete local setup must be replaced by native MCP authentication."""

    def __init__(self):
        super().__init__("Authenticate the Pensieve plugin MCP server to connect this app.")


def encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode()


def private_file(path: Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
        ):
            raise ValueError("capture config/state must be an owned regular file with mode 0600")
        data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError("capture config exceeds its size limit")
        return data


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError("capture state directory must be owned, private (0700), and not a symlink")


@contextmanager
def private_lock(path: Path, wait: float = 0):
    """Serialise hook/setup writers; BlockingIOError once `wait` seconds have not freed it.

    The default never waits, so nothing queues inside a host hook deadline.
    """
    private_directory(path.parent)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("capture lock must be an owned private file")
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.01)
        yield
    finally:
        os.close(fd)


def save_private_json(path: Path, value: object) -> None:
    private_directory(path.parent)
    if path.exists() or path.is_symlink():
        private_file(path, MAX_CONFIG_BYTES)
    raw = encoded(value)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("Capture config exceeds its size limit")
    fd, temporary = tempfile.mkstemp(prefix=".capture-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def valid_uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def validate_profile(profile: object) -> dict:
    if not isinstance(profile, dict) or set(profile) - {"context_id", "briefing_enabled"} != {
        "user_id",
        "client",
        "upload_key",
        "installation_id",
        "runtime",
        "host_version",
    }:
        raise ValueError("invalid capture profile")
    if type(profile.get("briefing_enabled", False)) is not bool:
        raise ValueError("invalid briefing permission")
    context = profile.get("context_id")
    if context is not None and (type(context) is not int or context <= 0):
        raise ValueError("invalid capture context")
    key = profile["upload_key"]
    if (
        not valid_uuid(profile["user_id"])
        or profile["client"] not in CLIENTS
        or not isinstance(key, str)
        or not 16 <= len(key) <= 4096
        or any(character.isspace() for character in key)
        or not valid_uuid(profile["installation_id"])
        or not isinstance(profile["runtime"], str)
        or len(profile["runtime"]) > 100
        or not isinstance(profile["host_version"], str)
        or len(profile["host_version"]) > 100
    ):
        raise ValueError("invalid capture profile")
    return profile


def _read_config(path: Path) -> dict:
    try:
        value = json.loads(private_file(path, MAX_CONFIG_BYTES))
    except FileNotFoundError:
        return {"version": 3, "profiles": []}
    if not isinstance(value, dict) or set(value) != {"version", "profiles"}:
        raise ValueError("capture config must contain version and profiles")
    if not isinstance(value["profiles"], list) or value["version"] not in {2, 3}:
        raise ValueError("unsupported capture config")
    return value


def _validate_config(value: dict) -> dict:
    if value["version"] != 3:
        raise ReconnectRequired()
    seen = set()
    for profile in value["profiles"]:
        if isinstance(profile, dict) and profile.get("installation_id") is None:
            raise ReconnectRequired()
        validate_profile(profile)
        identity = (profile["user_id"], profile["client"], profile.get("context_id"))
        if identity in seen:
            raise ValueError("duplicate capture profile")
        seen.add(identity)
    return value


def load_config(path: Path, client: str) -> dict:
    """Read only paired credentials. Never migrate or rewrite an old setup."""
    if client not in CLIENTS:
        raise ValueError("invalid capture client")
    value = _read_config(path)
    if value["version"] == 2:
        seen = set()
        for profile in value["profiles"]:
            if not isinstance(profile, dict) or set(profile) != {"user_id", "upload_key"}:
                raise ValueError("Invalid legacy profile")
            owner, key = profile["user_id"], profile["upload_key"]
            if (
                not valid_uuid(owner)
                or owner in seen
                or not isinstance(key, str)
                or not 16 <= len(key) <= 4096
                or any(c.isspace() for c in key)
            ):
                raise ValueError("Invalid legacy profile")
            seen.add(owner)
        return value
    return _validate_config(value)


def config_lock(path: Path):
    return private_lock(path.with_name(path.name + ".lock"))


def profile_identity(owner: str, context: int | None) -> str:
    return owner if context is None else f"{owner}:{context}"


def key_for(configured: dict, owner: str, context: int | None) -> str | None:
    return configured.get(profile_identity(owner, context)) or configured.get(owner)


def profiles(path: Path, client: str = "codex") -> dict[str, str]:
    # Preserve capture-off as a read-only fast path, without making directories.
    if not path.exists() and not path.is_symlink():
        return {}
    with config_lock(path):
        value = load_config(path, client)
    return {
        profile_identity(item["user_id"], item.get("context_id")): item["upload_key"]
        for item in value["profiles"]
        if value["version"] == 2 or item["client"] == client
    }


def install_profile(path: Path, profile: dict, *, replace_client: bool = False) -> None:
    """Install an authenticated profile, replacing obsolete credential entries only."""
    validate_profile(profile)
    with config_lock(path):
        value = _read_config(path)
        # This is reached only after the server confirms the authenticated owner. Old account
        # keys are not reused or assigned to a client. Existing paired profiles
        # survive reconnects; transcript spools are not opened or changed here.
        value = _validate_config(
            {
                "version": 3,
                "profiles": []
                if value["version"] == 2
                else [
                    item
                    for item in value["profiles"]
                    if not (isinstance(item, dict) and item.get("installation_id") is None)
                ],
            }
        )
        identity = (profile["user_id"], profile["client"], profile.get("context_id"))
        value["profiles"] = [
            item
            for item in value["profiles"]
            if not (
                (replace_client and item["client"] == profile["client"])
                or (
                    (item["user_id"], item["client"]) == identity[:2]
                    and item.get("context_id") in {None, profile.get("context_id")}
                )
            )
        ] + [profile]
        save_private_json(path, value)


def observe_credentials(root: Path, client: str, configured: dict) -> None:
    """Remember scope removals across every local session, including dormant ones."""
    if not configured and not root.exists():
        return
    path = root / f"credentials-{client}.json"
    with private_lock(path.with_suffix(".lock")):
        try:
            previous = json.loads(private_file(path, MAX_CONFIG_BYTES))
        except FileNotFoundError:
            previous = {"profiles": {}, "revocations": {}}
        fingerprints = {
            scope: hashlib.sha256(key.encode()).hexdigest() for scope, key in configured.items()
        }
        revoked = dict(previous["revocations"])
        changed = {
            scope
            for scope, digest in previous["profiles"].items()
            if fingerprints.get(scope) != digest
        }
        # An empty first observation also fences spools from older plugin builds.
        if not configured and not previous["profiles"] and "*" not in revoked:
            changed.add("*")
        for scope in changed:
            revoked[scope] = str(uuid.uuid4())
        value = {
            "profiles": fingerprints,
            "revocations": revoked,
            # Dormant spools from older builds compare against the first
            # observation even if a removed key is restored before they run.
            "initial_profiles": previous.get("initial_profiles", fingerprints),
        }
        if value != previous:
            save_private_json(path, value)


def credential_revocations(root: Path, client: str, *, legacy_profiles=False) -> dict:
    try:
        observation = json.loads(
            private_file(root / f"credentials-{client}.json", MAX_CONFIG_BYTES)
        )
    except FileNotFoundError:
        return {}
    revoked = dict(observation["revocations"])
    if legacy_profiles is not False:
        initial = observation.get("initial_profiles", observation["profiles"])
        changed = (
            {scope for scope, digest in legacy_profiles.items() if initial.get(scope) != digest}
            if legacy_profiles is not None
            else {"*"}
        )
        for scope in changed:
            revoked.setdefault(scope, "legacy-baseline")
    return revoked
