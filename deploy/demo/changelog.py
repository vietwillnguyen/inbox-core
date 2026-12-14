"""The demo's changelog: one CalVer entry per deploy, shown as a page in the client's look.

    python3 changelog.py record FILE --config CLIENT_TOML --core-repo DIR --core-tag TAG
        [--core-since TAG] [--client-repo DIR --client-commit COMMIT --client-path PATH
        [--client-since COMMIT]]
    python3 changelog.py page FILE CLIENT_TOML OUT_DIR [--logo FILE]

The deploy agent (deploy/gitops/inbox-core-deploy) runs ``record`` after a deploy
passes its smoke test, then ``page``. Nothing here is written by hand.

``record`` appends one entry to FILE, a JSON Lines file that is the changelog's
source of truth, when the release tag or the client's commit differs from the
last entry's: the user-visible changes since then, read from the commit
subjects (features, fixes and speed-ups; documentation, tests and chores are
left out), for inbox-core and for the client's directory. An entry is named by
the date it went live in the client's time zone (``[delivery] timezone``), such
as 2026.12.14, with .2, .3 and so on for a second and third deploy that day.
The same deploy recorded again adds nothing, so a retry is safe. The order of
the entries is the order they were recorded in, never a clock's.

``page`` writes OUT_DIR/index.html, newest first, in the look of the client's
page.toml (client_info.py): its colours, fonts and logo, or the demo's own look
without one. The logo is the file --logo names (where the deploy agent keeps
the one it fetched), else the one page.toml names; it is copied beside the page
only when it is a PNG, JPEG or WebP image of at most MAX_LOGO_BYTES.

Standard library only, like client_info.py, so it runs wherever demo.sh does,
also with ``python3 -I``.
"""

from __future__ import annotations

import argparse
import html
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from datetime import UTC, date, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# The most changes one part of an entry lists; the rest are counted.
MAX_CHANGES = 25
# The most entries the page shows; older ones stay in the file.
MAX_ENTRIES = 100
MAX_LOGO_BYTES = 1024 * 1024
# Each git command's time limit, in seconds: it reads a local repository only.
GIT_TIMEOUT = 60

# Commit types whose changes a visitor or the client would notice, and what
# the page calls each. Any other type (docs, test, chore, ci, refactor, a
# pipeline's own fix-ups) is left out; a subject with no type is a change.
KINDS = {"feat": "new", "fix": "fixed", "hotfix": "fixed", "perf": "improved"}
LABELS = {"new": "New", "fixed": "Fixed", "improved": "Improved", "changed": "Changed"}
_TYPED = re.compile(r"(?P<type>[A-Za-z][\w-]*)(?:\([^)]*\))?!?:\s*(?P<text>.*)")
_PR = re.compile(r"\s*\(#\d+\)$")
_VERSION = re.compile(r"\d{4}\.\d{2}\.\d{2}(?:\.(?P<n>\d+))?")
# The first bytes of each kind of logo the page shows, and its file suffix.
_IMAGES = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"))


def _client_info() -> ModuleType:
    """client_info.py from beside this file, so ``python3 -I`` can run it."""
    spec = importlib.util.spec_from_file_location(
        "client_info", Path(__file__).with_name("client_info.py")
    )
    if spec is None or spec.loader is None:
        raise ImportError("client_info.py must be beside changelog.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client_info = _client_info()


# --- recording -------------------------------------------------------------------


def plain(subject: str) -> dict[str, str] | None:
    """A commit subject as a plain line and its kind; None when no one would notice it.

    The Conventional Commits type and scope and a trailing pull request
    number are dropped, and the rest is made a sentence.
    """
    text = subject.strip()
    if not text or text.startswith("Merge "):
        return None
    kind = "changed"
    typed = _TYPED.fullmatch(text)
    if typed:
        found = KINDS.get(typed.group("type").lower())
        if found is None:
            return None
        kind, text = found, typed.group("text")
    text = _PR.sub("", text).strip().rstrip(".")
    if not text:
        return None
    return {"kind": kind, "text": text[:1].upper() + text[1:] + "."}


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    """One git command in repo; None when git cannot be run there or takes too long."""
    try:
        return subprocess.run(  # noqa: S603
            ["git", "-C", str(repo), *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _exists(repo: Path, rev: str) -> bool:
    """True when rev names a commit repo has."""
    result = _git(repo, "rev-parse", "--quiet", "--verify", f"{rev}^{{commit}}")
    return result is not None and result.returncode == 0


def _is_ancestor(repo: Path, older: str, newer: str) -> bool:
    """True when older is in newer's history, as far as repo has it."""
    result = _git(repo, "merge-base", "--is-ancestor", older, newer)
    return result is not None and result.returncode == 0


def _section(repo: Path, since: str | None, to: str, path: str | None) -> dict[str, Any]:
    """What shipped from since to to in repo (under path), as one part of an entry.

    Without since, or when repo lacks it, nothing is listed rather than risk
    listing what shipped before: the part is marked partial. A history cut
    short by a shallow fetch lists what it has and is marked partial too.
    """
    section: dict[str, Any] = {
        "from": since,
        "to": to,
        "changes": [],
        "more": 0,
        "partial": False,
        "unreadable": False,
        "earlier": False,
    }
    if not _exists(repo, to):
        section["unreadable"] = True
        return section
    if since is None or not _exists(repo, since):
        section["partial"] = True
        return section
    if _is_ancestor(repo, to, since):
        section["earlier"] = True
        return section
    section["partial"] = not _is_ancestor(repo, since, to)
    args = ["log", "--no-merges", "--format=%s", f"{since}..{to}"]
    if path:
        args += ["--", path]
    result = _git(repo, *args)
    if result is None or result.returncode != 0:
        section["unreadable"] = True
        return section
    changes = [c for c in (plain(line) for line in result.stdout.splitlines()) if c]
    section["changes"] = changes[:MAX_CHANGES]
    section["more"] = max(0, len(changes) - MAX_CHANGES)
    return section


def _timezone(config: Path) -> ZoneInfo:
    """The client's time zone from its configuration; UTC when it names none usable."""
    try:
        data = tomllib.loads(config.read_text(encoding="utf-8"))
        name = str((data.get("delivery") or {}).get("timezone", "UTC")).strip() or "UTC"
        return ZoneInfo(name)
    except (
        OSError,
        UnicodeDecodeError,
        tomllib.TOMLDecodeError,
        ValueError,
        ZoneInfoNotFoundError,
    ):
        return ZoneInfo("UTC")


def load(path: Path) -> list[dict[str, Any]]:
    """The entries in path, oldest first; a line that is not an entry is skipped."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("state"), dict):
            entries.append(entry)
    return entries


def _version(entries: list[dict[str, Any]], day: date) -> str:
    """The day as YYYY.MM.DD, with .2, .3 and on for a second or later entry that day."""
    base = day.strftime("%Y.%m.%d")
    taken = 0
    for entry in entries:
        version = str(entry.get("version", ""))
        match = _VERSION.fullmatch(version)
        if match and version[:10] == base:
            taken = max(taken, int(match.group("n") or 1))
    return base if taken == 0 else f"{base}.{taken + 1}"


def _write(path: Path, text: str, mode: int) -> None:
    """Replace path with text in one step, so a reader never sees half a file."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def record(
    path: Path,
    *,
    config: Path,
    core_repo: Path,
    core_tag: str,
    core_since: str | None,
    client_repo: Path | None,
    client_commit: str | None,
    client_since: str | None,
    client_path: str | None,
    now: datetime,
) -> dict[str, Any] | None:
    """Append the entry for a deploy of core_tag (and client_commit); None when nothing shipped.

    What shipped is counted from the last entry's tag and commit, so a deploy
    whose entry was never written is folded into the next one. The since
    arguments are used only for the first entry.
    """
    entries = load(path)
    state = entries[-1]["state"] if entries else {"core": core_since, "client": client_since}
    core = None
    if state.get("core") != core_tag:
        core = _section(core_repo, state.get("core"), core_tag, None)
    client = None
    if client_commit and client_repo and state.get("client") != client_commit:
        client = _section(client_repo, state.get("client"), client_commit, client_path)
    if core is None and client is None:
        return None
    day = now.astimezone(_timezone(config)).date()
    entry = {
        "version": _version(entries, day),
        "date": day.isoformat(),
        "recorded": now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "core": core,
        "client": client,
        "state": {"core": core_tag, "client": client_commit},
    }
    lines = [json.dumps(e, ensure_ascii=False, sort_keys=True) for e in [*entries, entry]]
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, "\n".join(lines) + "\n", 0o644)
    return entry


# --- the page --------------------------------------------------------------------


def _logo(source: Path | None) -> tuple[bytes, str] | None:
    """The logo's bytes and file suffix; None unless it is a small PNG, JPEG or WebP."""
    if source is None:
        return None
    try:
        if source.stat().st_size > MAX_LOGO_BYTES:
            print(f"changelog: the logo {source} is over {MAX_LOGO_BYTES} bytes", file=sys.stderr)
            return None
        content = source.read_bytes()
    except OSError:
        print(f"changelog: no logo at {source}; the page has none", file=sys.stderr)
        return None
    for magic, suffix in _IMAGES:
        if content.startswith(magic):
            return content, suffix
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return content, "webp"
    print(f"changelog: the logo {source} is not a PNG, JPEG or WebP image", file=sys.stderr)
    return None


def _display_date(entry: dict[str, Any]) -> tuple[str, str]:
    """The entry's date as ISO and as words, such as 14 December 2026."""
    try:
        day = date.fromisoformat(str(entry.get("date", "")))
    except ValueError:
        return "", ""
    return day.isoformat(), f"{day.day} {day:%B %Y}"


def _part(title: str, section: dict[str, Any] | None) -> str:
    """One part of an entry: its title and its changes, or why there are none."""
    if not section:
        return ""
    esc = html.escape
    items = "".join(
        f'<li><span class="tag {esc(str(c.get("kind")))}">'
        f"{esc(LABELS.get(str(c.get('kind')), 'Changed'))}</span>"
        f'<span class="text">{esc(str(c.get("text", "")))}</span></li>'
        for c in section.get("changes", [])
        if isinstance(c, dict)
    )
    notes = []
    if section.get("earlier"):
        notes.append("Went back to an earlier version.")
    elif section.get("unreadable"):
        notes.append("The list of changes could not be read.")
    elif not items and not section.get("partial"):
        notes.append("Behind-the-scenes improvements only.")
    if section.get("more"):
        notes.append(f"And {int(section['more'])} more.")
    if section.get("partial") and not section.get("earlier"):
        notes.append("Earlier changes are not listed.")
    body = f'<ul class="changes">{items}</ul>' if items else ""
    body += "".join(f'<p class="note">{esc(note)}</p>' for note in notes)
    return f'<div class="part"><h3>{esc(title)}</h3>{body}</div>'


def _entry(entry: dict[str, Any], name: str, latest: bool) -> str:
    """One entry of the page, as an article."""
    esc = html.escape
    version = str(entry.get("version", ""))
    iso, words = _display_date(entry)
    state = entry.get("state") or {}
    refs = [f"inbox-core {state['core']}"] if state.get("core") else []
    if state.get("client"):
        refs.append(f"{name} {str(state['client'])[:7]}")
    badge = '<span class="latest">Latest</span>' if latest else ""
    when = f'<time datetime="{esc(iso)}">{esc(words)}</time>' if iso else ""
    return (
        f'<article class="release{" is-latest" if latest else ""}" id="v{esc(version)}">'
        '<header class="release-head">'
        f'<h2 class="version">{esc(version)}</h2>{badge}{when}</header>'
        f"{_part('The assistant', entry.get('core'))}"
        f"{_part(f'{name} settings and answers', entry.get('client'))}"
        f'<p class="refs">{esc(" · ".join(refs))}</p>'
        "</article>"
    )


def render(
    entries: list[dict[str, Any]], data: dict[str, Any], look: dict[str, Any] | None, logo: str
) -> str:
    """The changelog page: entries newest first, in the client's look or the demo's own.

    logo is the file name of the logo beside the page, or empty for none.
    """
    esc = html.escape
    name = str(data["organisation"]["name"]).strip()
    shown = list(reversed(entries))[:MAX_ENTRIES]
    if shown:
        body = "".join(_entry(entry, name, index == 0) for index, entry in enumerate(shown))
    else:
        body = '<p class="empty">Nothing has been deployed yet.</p>'
    head = DEFAULT_LOOK
    website = ""
    if look:
        colors = "".join(
            f" --{'bg' if key == 'background' else key.replace('_', '-')}: {value};"
            for key, value in look["colors"].items()
        )
        head = (
            f'<link rel="stylesheet" href="{esc(look["stylesheet"])}">\n'
            if look["stylesheet"]
            else ""
        )
        head += (
            "<style>\n"
            f"  :root {{ color-scheme: light;{colors}\n"
            "    --eyebrow: var(--accent); --link: var(--brand); --accent-line: var(--accent);\n"
            f"    --heading-font: {look['heading_font']}; --body-font: {look['body_font']};\n"
            f"    --wordmark-font: {look['wordmark_font']}; }}\n"
            "</style>\n"
        )
        website = look["website"]
    lockup = f'<img class="logo" src="{esc(logo)}" alt="" width="48" height="48">' if logo else ""
    lockup += f'<span class="wordmark">{esc(name)}</span>'
    footer_link = f'<a href="{esc(website)}">{esc(website.split("/")[2])}</a>' if website else ""
    values = {
        "NAME": esc(name),
        "LOOK": head,
        "LOCKUP": lockup,
        "ENTRIES": body,
        "FOOTER_LINK": footer_link,
    }
    # One pass, so a value that looks like a placeholder is never filled in.
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values[m.group(1)], TEMPLATE)


def write_page(path: Path, config: Path, out: Path, logo: Path | None) -> None:
    """Write out/index.html from the entries in path, and the logo beside it.

    logo, when given, wins over the one the client's page.toml names.
    """
    data = client_info.load(config)
    look = client_info.load_look(config)
    found = _logo(logo if logo is not None else (look or {}).get("logo"))
    out.mkdir(parents=True, exist_ok=True)
    out.chmod(0o755)
    name = f"logo.{found[1]}" if found else ""
    for old in out.glob("logo.*"):
        if old.name != name:
            old.unlink()
    if found:
        descriptor, temporary = tempfile.mkstemp(dir=out, prefix=".logo.")
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(found[0])
        os.chmod(temporary, 0o644)
        os.replace(temporary, out / name)
    _write(out / "index.html", render(load(path), data, look, name), 0o644)


# The demo's own look, as the visitor's page has it, light and dark.
DEFAULT_LOOK = """\
<style>
  :root {
    color-scheme: light dark;
    --bg: #f5f3ee; --surface: #ffffff; --text: #1f2328; --muted: #57606a; --line: #dcd7cc;
    --brand: #23514a; --on-brand: #ffffff; --accent: #fff4d6; --on-accent: #1f2328;
    --eyebrow: #fff4d6; --link: #23514a; --accent-line: #e6c86e;
    --heading-font: system-ui, -apple-system, "Segoe UI", sans-serif;
    --body-font: var(--heading-font); --wordmark-font: var(--heading-font);
  }
  @media (prefers-color-scheme: dark) {
    :root {
      --bg: #15181c; --surface: #1d2227; --text: #e6e8eb; --muted: #a3acb6; --line: #313840;
      --brand: #2f6b62; --on-brand: #ffffff; --accent: #2e2a1c; --on-accent: #e6e8eb;
      --eyebrow: #e6c86e; --link: #7cc4b8; --accent-line: #7a6631;
    }
  }
</style>
"""

TEMPLATE = """\
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>What's new - {{NAME}}</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; font: 17px/1.6 var(--body-font); color: var(--text); background: var(--bg); }
  a { color: var(--link); }
  a:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
  .inner { max-width: 760px; margin: 0 auto; padding: 0 20px; }
  .masthead { background: var(--surface); border-bottom: 1px solid var(--line); }
  .masthead .inner { display: flex; align-items: center; justify-content: space-between;
    gap: 16px; padding-top: 14px; padding-bottom: 14px; }
  .lockup { display: flex; align-items: center; gap: 12px; min-width: 0; }
  .logo { width: 48px; height: 48px; object-fit: contain; flex: none; }
  .wordmark { font: 600 22px/1.15 var(--wordmark-font); color: var(--brand);
    letter-spacing: -0.005em; }
  .back { font-size: 15px; font-weight: 600; white-space: nowrap; }
  .hero { background: var(--brand); color: var(--on-brand); padding: 52px 0 56px; }
  .eyebrow { margin: 0 0 10px; color: var(--eyebrow); font-weight: 700; font-size: 15px;
    letter-spacing: 0.14em; text-transform: uppercase; }
  h1, h2, h3 { font-family: var(--heading-font); }
  h1 { margin: 0; font-size: clamp(34px, 6vw, 48px); line-height: 1.08; letter-spacing: -0.015em; }
  .hero p.lede { margin: 14px 0 0; font-size: 18px; max-width: 34em; }
  main { padding: 36px 0 72px; }
  .release { background: var(--surface); border: 1px solid var(--line); border-radius: 16px;
    padding: 22px 26px 18px; margin: 0 0 18px; }
  .release.is-latest { border-top: 5px solid var(--accent-line); }
  .release-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 14px;
    margin-bottom: 4px; }
  .version { margin: 0; font-size: 24px; line-height: 1.2; color: var(--text);
    font-variant-numeric: tabular-nums; }
  .latest { background: var(--accent); color: var(--on-accent); border-radius: 999px;
    padding: 1px 10px; font-size: 13px; font-weight: 700; letter-spacing: 0.04em; }
  time { color: var(--muted); font-size: 15px; }
  .part h3 { margin: 16px 0 8px; font-size: 13px; letter-spacing: 0.12em; text-transform: uppercase;
    color: var(--muted); font-weight: 700; }
  .changes { list-style: none; margin: 0; padding: 0; }
  .changes li { display: flex; align-items: baseline; gap: 12px; padding: 7px 0;
    border-top: 1px solid var(--line); }
  .changes li:first-child { border-top: 0; }
  .tag { flex: none; min-width: 76px; text-align: center; border-radius: 999px; padding: 1px 10px;
    font-size: 13px; font-weight: 700; border: 1.5px solid var(--line); color: var(--text); }
  .tag.new { background: var(--accent); border-color: var(--accent); color: var(--on-accent); }
  .tag.fixed { border-color: var(--brand); }
  .note { margin: 6px 0 0; color: var(--muted); font-size: 15px; }
  .refs { margin: 16px 0 0; color: var(--muted); font-size: 13px; }
  .empty { color: var(--muted); }
  footer { background: var(--surface); border-top: 1px solid var(--line);
    padding: 26px 0 40px; }
  footer .inner { display: flex; flex-wrap: wrap; align-items: center;
    justify-content: space-between; gap: 10px 24px; }
  footer .wordmark { font-size: 18px; }
  footer a { font-size: 15px; }
  @media (max-width: 520px) {
    .wordmark { font-size: 19px; }
    .logo { width: 40px; height: 40px; }
    .hero { padding: 40px 0 44px; }
    .release { padding: 18px 18px 14px; border-radius: 14px; }
    .changes li { flex-direction: column; gap: 4px; }
    .tag { min-width: 0; }
  }
</style>
{{LOOK}}</head>
<body>
<header class="masthead"><div class="inner">
  <span class="lockup">{{LOCKUP}}</span>
  <a class="back" href="/">Back to the chat</a>
</div></header>
<section class="hero"><div class="inner">
  <p class="eyebrow">Changelog</p>
  <h1>What's new</h1>
  <p class="lede">Every update to the {{NAME}} assistant, newest first,
    named by the day it went live.</p>
</div></section>
<main><div class="inner">
{{ENTRIES}}
</div></main>
<footer><div class="inner"><span class="wordmark">{{NAME}}</span>{{FOOTER_LINK}}</div></footer>
</body>
</html>
"""


def main(argv: list[str]) -> int:
    """Run one command; exit 1 with a reason when the client's configuration cannot be used."""
    parser = argparse.ArgumentParser(prog="changelog.py", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    rec = commands.add_parser("record", help="append the entry for the deploy that just passed")
    rec.add_argument("file", type=Path)
    rec.add_argument("--config", type=Path, required=True)
    rec.add_argument("--core-repo", type=Path, required=True)
    rec.add_argument("--core-tag", required=True)
    rec.add_argument("--core-since")
    rec.add_argument("--client-repo", type=Path)
    rec.add_argument("--client-commit")
    rec.add_argument("--client-since")
    rec.add_argument("--client-path")
    page = commands.add_parser("page", help="write the changelog page")
    page.add_argument("file", type=Path)
    page.add_argument("config", type=Path)
    page.add_argument("out", type=Path)
    page.add_argument("--logo", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            entry = record(
                args.file,
                config=args.config,
                core_repo=args.core_repo,
                core_tag=args.core_tag,
                core_since=args.core_since or None,
                client_repo=args.client_repo,
                client_commit=args.client_commit or None,
                client_since=args.client_since or None,
                client_path=args.client_path or None,
                now=datetime.now(UTC),
            )
            print(f"recorded {entry['version']}" if entry else "nothing new to record")
        else:
            write_page(args.file, args.config, args.out, args.logo)
    except client_info.ClientError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
