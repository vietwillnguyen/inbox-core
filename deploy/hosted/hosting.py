#!/usr/bin/env python3
"""A hosted client's hosting.toml: checked, and printed as shell variables.

    hosting.py env FILE NAME [--domain DOMAIN]   KEY='value' lines for the host agent

The file is the list's record of how one client is hosted (docs/hosted.md): the
Chatwoot account, the tab's host name, where its configuration comes from, the
delivery modes, retention and the model limits. Standard library only, so it
runs on the server without installing anything. Nothing here reads a secret,
and a message's text never reaches it.
"""

from __future__ import annotations

import posixpath
import re
import shlex
import sys
import tomllib
from pathlib import Path

NAME = re.compile(r"[a-z][a-z0-9-]{1,30}")
HOST = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
EMAIL = re.compile(r"[^\s@<>\"']+@[^\s@<>\"']+\.[a-z]{2,63}", re.IGNORECASE)
COMMIT = re.compile(r"[0-9a-f]{40}")
BRANCH_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
FILE_PART = re.compile(r"[A-Za-z0-9._-]+")
SITE = re.compile(r"https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{1,5})?")
URL = re.compile(r"[A-Za-z0-9._~:/@%+-]+")
MODES = ("off", "draft", "auto")
CHANNELS = ("web_widget", "messenger", "instagram", "whatsapp", "email", "zalo")
ROUTES = ("gemini", "openrouter", "stand-in")
SECTIONS = {"chatwoot", "tab", "source", "modes", "retention", "limits"}
KEYS = {
    "chatwoot": {"account_name", "admin_email", "handoff_email", "site_origin"},
    "tab": {"host"},
    "source": {"repository", "directory", "commit", "branch", "knowledge"},
    "modes": {"default", "channels", "inboxes"},
    "retention": {"days", "audit_days"},
    "limits": {"daily_cap_usd", "routes"},
}


class HostingError(ValueError):
    """The file is not a usable hosting.toml; the message says which line of it."""


def plain_path(value: str) -> bool:
    """True for a relative path of plain names, with nothing that leaves its folder."""
    return (
        bool(value)
        and not value.startswith("/")
        and all(FILE_PART.fullmatch(part) and part not in (".", "..") for part in value.split("/"))
    )


def plain_branch(value: str) -> bool:
    """True for a branch name git takes, from plain characters, and not a reserved word."""
    parts = value.split("/")
    return (
        all(BRANCH_PART.fullmatch(part) for part in parts)
        and ".." not in value
        and not any(part.endswith((".", ".lock")) for part in parts)
        and value not in ("off", "default")
    )


def _table(data: dict[str, object], key: str) -> dict[str, object]:
    value = data.get(key, {})
    if not isinstance(value, dict):
        raise HostingError(f"[{key}] must be a table")
    return value


def _text(table: dict[str, object], key: str, where: str, default: str = "") -> str:
    value = table.get(key, default)
    if not isinstance(value, str):
        raise HostingError(f"{where}.{key} must be text")
    return value.strip()


def parse(text: str, name: str, domain: str = "") -> dict[str, str]:
    """The checked settings of client ``name`` from hosting.toml's ``text``, as text values.

    ``domain`` is the wildcard's parent (the host setting DOMAIN): when given, the
    tab's host name must be one label under it, which the wildcard record and
    tunnel rule already cover (no DNS change).
    """
    if not NAME.fullmatch(name):
        raise HostingError(
            f"the client name {name!r} must be 2-31 lowercase letters, digits or hyphens"
        )
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise HostingError(f"not valid TOML: {error}") from error
    unknown = set(data) - SECTIONS
    if unknown:
        raise HostingError(f"unknown section [{sorted(unknown)[0]}]")
    for section, allowed in KEYS.items():
        extra = set(_table(data, section)) - allowed
        if extra:
            raise HostingError(f"unknown key {section}.{sorted(extra)[0]}")

    chatwoot, tab = _table(data, "chatwoot"), _table(data, "tab")
    source, modes = _table(data, "source"), _table(data, "modes")
    account_name = _text(chatwoot, "account_name", "chatwoot")
    if not account_name or len(account_name) > 100 or "\n" in account_name:
        raise HostingError("chatwoot.account_name is required (one line, at most 100 characters)")
    admin = _text(chatwoot, "admin_email", "chatwoot")
    if not EMAIL.fullmatch(admin):
        raise HostingError("chatwoot.admin_email must be the account administrator's email address")
    handoff = _text(chatwoot, "handoff_email", "chatwoot")
    if handoff and not EMAIL.fullmatch(handoff):
        raise HostingError("chatwoot.handoff_email must be an email address")
    site = _text(chatwoot, "site_origin", "chatwoot")
    if site and not SITE.fullmatch(site):
        raise HostingError("chatwoot.site_origin must be the website's address, https://host")
    host = _text(tab, "host", "tab")
    if not HOST.fullmatch(host):
        raise HostingError("tab.host must be a lowercase host name")
    if domain and not (host.endswith(f".{domain}") and "." not in host[: -len(domain) - 1]):
        raise HostingError(
            f"tab.host must be one name under {domain}, which the wildcard record covers"
        )

    repository = _text(source, "repository", "source")
    if repository and not URL.fullmatch(repository):
        raise HostingError("source.repository must be a plain URL")
    directory = _text(source, "directory", "source")
    if directory and not plain_path(directory):
        raise HostingError("source.directory must be a relative path of plain names")
    commit, branch = _text(source, "commit", "source"), _text(source, "branch", "source")
    if commit and branch:
        raise HostingError("source names a commit or a branch, not both")
    if commit and not COMMIT.fullmatch(commit):
        raise HostingError("source.commit must be a full commit id, never a branch or tag")
    if branch and not plain_branch(branch):
        raise HostingError("source.branch must be a plain branch name, such as main")
    if (commit or branch) and not repository:
        raise HostingError("source.commit and source.branch need source.repository")
    knowledge = _text(source, "knowledge", "source", "knowledge.md")
    if not plain_path(knowledge):
        raise HostingError("source.knowledge must be a relative path of plain names")

    default_mode = _text(modes, "default", "modes", "draft")
    if default_mode not in MODES:
        raise HostingError("modes.default must be off, draft or auto")
    channels = modes.get("channels", {})
    inboxes = modes.get("inboxes", {})
    if not isinstance(channels, dict) or not isinstance(inboxes, dict):
        raise HostingError("modes.channels and modes.inboxes must be tables")
    channel_pairs = []
    for kind, mode in channels.items():
        if kind not in CHANNELS or mode not in MODES:
            raise HostingError(
                f"modes.channels.{kind} must be one of {', '.join(CHANNELS)} = off, draft or auto"
            )
        channel_pairs.append(f"{kind}={mode}")
    inbox_pairs = []
    for inbox, mode in inboxes.items():
        if not re.fullmatch(r"[1-9][0-9]{0,17}", str(inbox)) or mode not in MODES:
            raise HostingError("modes.inboxes takes an inbox's number = off, draft or auto")
        inbox_pairs.append(f"{inbox}={mode}")

    retention = _table(data, "retention")
    days = retention.get("days", 30)
    if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 3650:
        raise HostingError("retention.days must be a whole number of days, 1 to 3650")
    # inbox_core.retention's AUDIT_DAYS and MIN_AUDIT_DAYS: this file imports no package.
    audit_days = retention.get("audit_days", 400)
    if (
        isinstance(audit_days, bool)
        or not isinstance(audit_days, int)
        or not 62 <= audit_days <= 3650
    ):
        raise HostingError("retention.audit_days must be a whole number of days, 62 to 3650")
    limits = _table(data, "limits")
    cap = limits.get("daily_cap_usd", "")
    if cap != "" and (
        isinstance(cap, bool) or not isinstance(cap, (int, float)) or not 0 < cap <= 100000
    ):
        raise HostingError("limits.daily_cap_usd must be a number of US dollars above 0")
    routes = limits.get("routes", [])
    if (
        not isinstance(routes, list)
        or not all(route in ROUTES for route in routes)
        or len(set(routes)) != len(routes)
    ):
        raise HostingError(
            "limits.routes must name each route once, first route first: gemini, openrouter "
            "(billed) or stand-in (tests only)"
        )

    return {
        "ACCOUNT_NAME": account_name,
        "ADMIN_EMAIL": admin,
        "HANDOFF_EMAIL": handoff,
        "SITE_ORIGIN": site or f"https://{host}",
        "SITE_RESTRICTED": "true" if site else "false",
        "TAB_HOST": host,
        "SRC_REPOSITORY": repository,
        "SRC_DIRECTORY": posixpath.normpath(directory) if directory else "",
        "SRC_COMMIT": commit,
        "SRC_BRANCH": branch,
        "KNOWLEDGE": knowledge,
        "MODE": default_mode,
        "MODE_CHANNELS": ",".join(channel_pairs),
        "MODE_INBOXES": ",".join(inbox_pairs),
        "RETENTION_DAYS": str(days),
        "AUDIT_DAYS": str(audit_days),
        "DAILY_CAP_USD": "" if cap == "" else str(cap),
        "ROUTES": ",".join(routes),
    }


def main(argv: list[str]) -> int:
    """Run the command line; the exit status is 2 for a usage error, 1 for an invalid file."""
    if len(argv) >= 3 and argv[0] == "env":
        domain = argv[argv.index("--domain") + 1] if "--domain" in argv else ""
        try:
            values = parse(Path(argv[1]).read_text(encoding="utf-8"), argv[2], domain)
        except (HostingError, OSError, UnicodeDecodeError) as error:
            print(f"hosting.py: {argv[1]}: {error}", file=sys.stderr)
            return 1
        for key, value in values.items():
            print(f"{key}={shlex.quote(value)}")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
