"""What the demo bundle needs from another client's configuration, for demo.sh.

    python3 client_info.py check CLIENT_TOML KNOWLEDGE_MD
    python3 client_info.py seed-env CLIENT_TOML RETENTION
    python3 client_info.py history CLIENT_TOML
    python3 client_info.py page CLIENT_TOML TEMPLATE CHAT_ORIGIN WEBSITE_TOKEN RETENTION
    python3 client_info.py logo OUT_DIR [LOGO]
    python3 client_info.py product-logo OUT_DIR [LOGO]

``check`` exits 1 with a reason when the configuration cannot run in the bundle.
``seed-env`` prints shell assignments (quoted for ``eval``) of the names Chatwoot
is seeded with. ``history`` prints ``true`` when the client reads the
conversation so far (``[history]`` with ``turns`` above 0) or writes suggested
answers (``[suggestions]`` with ``enabled = true``), which need the dedicated
agent the seed makes, and ``false`` otherwise.
``page`` prints the visitor's page for that client. RETENTION is
the sentence, without its full stop, that the widget's tagline and the page's
banner say about keeping conversations (demo.sh's, from DEMO_RESET_DAYS).
``logo`` puts the client's logo in OUT_DIR, the visitor page's directory, and
prints the name it is served by there; it prints nothing when there is no logo
or it cannot be used, and says why on stderr. ``product-logo`` does the same for
the product's logo, which the owner's dashboard shows.

A page.toml beside client.toml, when there is one, gives the visitor's page the
client's own look: colours, fonts, a line above the heading and a link to the
client's website (docs/demo.md). It may also name a logo and a font for the
organisation's word mark, which the deploy's changelog page (changelog.py)
shows beside the name. Chatwoot does not show it: the owner's dashboard carries
the product's name and logo instead (docs/demo.md). It is read here alone,
never by the service, whose configuration refuses keys it does not know.
Without it the page keeps the demo's own look.

The bundled shop (deploy/demo/client/) seeds the values written out in demo.sh,
and its page is page/index.html.tmpl filled in by ``page``. Standard library
only, like smoke.py, so it runs wherever demo.sh does. It reads only what the
seed and the page show; the service itself validates the whole configuration.
"""

from __future__ import annotations

import html
import os
import re
import shlex
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

PAGE_FILE = "page.toml"
# Chatwoot's own widget colour (channel_web_widgets.widget_color's default).
DEFAULT_WIDGET_COLOR = "#1f93ff"
AGENT_ICONS = ("heart", "star", "leaf", "sun")
"""The icons deploy/chatwoot/agent_icons has an image for, as inbox_core.config.AGENT_ICONS."""

# The colours a page.toml must give, and what each one paints.
COLORS = {
    "background": "the page behind everything",
    "surface": "the top bar, the cards and the footer",
    "text": "body text, on background and surface",
    "muted": "secondary text, on background and surface",
    "line": "borders",
    "brand": "the heading band and the top bar's link",
    "on_brand": "text on brand",
    "accent": "the line above the heading, on brand, and the chat button",
    "on_accent": "text on accent",
}
# (text, behind it, the least WCAG contrast ratio it needs). The line above the
# heading is set at 19px bold, large text, so 3:1 is enough there; everything
# else is normal-size text and needs 4.5:1 (WCAG 2.2, 1.4.3, level AA).
CONTRAST = (
    ("text", "background", 4.5),
    ("text", "surface", 4.5),
    ("muted", "background", 4.5),
    ("muted", "surface", 4.5),
    ("brand", "background", 4.5),
    ("brand", "surface", 4.5),
    ("on_brand", "brand", 4.5),
    ("on_accent", "accent", 4.5),
    ("accent", "brand", 3.0),
)
FALLBACK_FONTS = 'system-ui, -apple-system, "Segoe UI", sans-serif'
_COLOR = re.compile(r"#[0-9A-Fa-f]{6}")
_FONT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 -]{0,63}")
# A path relative to page.toml: plain names, after any leading "..", so it can
# reach a logo elsewhere in the client's repository but never an absolute path.
_RELATIVE = re.compile(r"(?:\.\./)*[A-Za-z0-9_-][A-Za-z0-9._-]*(?:/[A-Za-z0-9_-][A-Za-z0-9._-]*)*")
LOGO_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
MAX_LOGO_BYTES = 1024 * 1024
# The first bytes of each kind of logo the pages show, and its file suffix.
_IMAGES = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"))
_URL = re.compile(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?(?:/[A-Za-z0-9._~:/?#@!$&*+,;=%-]*)?")


def tagline(retention: str) -> str:
    """The widget's tagline, saying how long conversations are kept."""
    return f"A local test of inbox-core. {retention}."


class ClientError(Exception):
    """The configuration cannot run in the demo bundle."""


def load(path: Path) -> dict[str, Any]:
    """The parsed client configuration, with the parts the demo needs checked."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ClientError(f"cannot read {path}: {error.strerror}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ClientError(f"{path} is not valid TOML: {error}") from None
    organisation = data.get("organisation")
    if not isinstance(organisation, dict) or not str(organisation.get("name", "")).strip():
        raise ClientError(f"{path} has no [organisation] name")
    categories = (data.get("triage") or {}).get("categories")
    if not isinstance(categories, list) or not categories:
        raise ClientError(f"{path} has no [[triage.categories]]")
    if not all(isinstance(c, dict) and str(c.get("name", "")).strip() for c in categories):
        raise ClientError(f"{path} has a [[triage.categories]] entry without a name")
    return data


def check(config: Path, knowledge: Path) -> None:
    """Raise ClientError unless both files are there and the configuration is usable.

    A page.toml beside the configuration must be usable too.
    """
    load(config)
    load_look(config)
    if not knowledge.is_file():
        raise ClientError(f"no knowledge file at {knowledge}")
    if not knowledge.read_text(encoding="utf-8").strip():
        raise ClientError(f"the knowledge file {knowledge} is empty")


def _luminance(color: str) -> float:
    """The relative luminance of a #rrggbb colour (WCAG 2.2)."""
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(first: str, second: str) -> float:
    """The WCAG contrast ratio of two #rrggbb colours, from 1 to 21."""
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def _table(value: Any, where: str, allowed: set[str]) -> dict[str, Any]:
    """A table with only the allowed keys, so a misspelt key is not silently ignored."""
    if not isinstance(value, dict):
        raise ClientError(f"{where} must be a table")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ClientError(f"{where}: unknown key {unknown[0]!r}")
    return value


def _text(table: dict[str, Any], key: str, where: str) -> str:
    """An optional one-line text; empty when it is not given."""
    value = table.get(key, "")
    if not isinstance(value, str) or "\n" in value:
        raise ClientError(f"{where}.{key} must be one line of text")
    return value.strip()


def _fonts(table: dict[str, Any], key: str, where: str) -> str:
    """A CSS font stack: the named families, quoted, then the system's own."""
    families = table.get(key, [])
    if not isinstance(families, list) or not all(
        isinstance(f, str) and _FONT.fullmatch(f) for f in families
    ):
        raise ClientError(
            f"{where}.{key} must be a list of font family names (letters, digits, spaces, -)"
        )
    return ", ".join([*(f'"{family}"' for family in families), FALLBACK_FONTS])


def _logo(path: Path, logo: str, where: str) -> Path | None:
    """The logo page.toml names, beside page.toml; None without one.

    It need not be there: the deploy agent keeps the logo it fetched elsewhere
    and names that file to the changelog and to demo.sh (DEMO_LOGO), which
    leave the logo out when they cannot read one.
    """
    if not logo:
        return None
    if not _RELATIVE.fullmatch(logo):
        raise ClientError(f"{where}.logo must be a relative path of plain names, such as logo.png")
    if not logo.lower().endswith(LOGO_SUFFIXES):
        raise ClientError(f"{where}.logo must be a .png, .jpg, .jpeg or .webp image")
    return path.parent / logo


def load_look(config: Path) -> dict[str, Any] | None:
    """The client's page.toml beside its configuration, checked; None without one."""
    path = config.parent / PAGE_FILE
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ClientError(f"cannot read {path}: {error.strerror}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise ClientError(f"{path} is not valid TOML: {error}") from None
    page = _table(data, str(path), {"page"}).get("page")
    page = _table(
        page, f"{path}: [page]", {"eyebrow", "headline", "website", "logo", "colors", "fonts"}
    )
    where = f"{path}: page"
    look: dict[str, Any] = {
        "eyebrow": _text(page, "eyebrow", where),
        "headline": _text(page, "headline", where),
        "website": _text(page, "website", where),
    }
    if look["website"] and not _URL.fullmatch(look["website"]):
        raise ClientError(f"{where}.website must be an https:// address")
    look["logo"] = _logo(path, _text(page, "logo", where), where)
    colors = _table(page.get("colors"), f"{where}.colors", set(COLORS))
    for name in COLORS:
        value = colors.get(name)
        if not isinstance(value, str) or not _COLOR.fullmatch(value):
            raise ClientError(f"{where}.colors.{name} must be a colour like #4f6a3d")
    for front, back, least in CONTRAST:
        ratio = contrast(colors[front], colors[back])
        if ratio < least:
            raise ClientError(
                f"{where}.colors: {front} on {back} has a contrast of {ratio:.2f}:1, "
                f"under the {least}:1 it needs to be readable"
            )
    look["colors"] = {name: colors[name].lower() for name in COLORS}
    fonts = _table(
        page.get("fonts", {}), f"{where}.fonts", {"heading", "body", "wordmark", "stylesheet"}
    )
    look["heading_font"] = _fonts(fonts, "heading", f"{where}.fonts")
    look["body_font"] = _fonts(fonts, "body", f"{where}.fonts")
    # The name beside the logo; the heading's font unless named.
    look["wordmark_font"] = (
        _fonts(fonts, "wordmark", f"{where}.fonts") if "wordmark" in fonts else look["heading_font"]
    )
    look["stylesheet"] = _text(fonts, "stylesheet", f"{where}.fonts")
    if look["stylesheet"] and not _URL.fullmatch(look["stylesheet"]):
        raise ClientError(f"{where}.fonts.stylesheet must be an https:// address")
    return look


def seed_values(
    data: dict[str, Any], retention: str, look: dict[str, Any] | None = None
) -> dict[str, str]:
    """The names, texts and widget colour Chatwoot is seeded with for this client.

    The chat bubble takes the brand colour of the client's page.toml, or
    Chatwoot's own without one. LOGO_FILE is the logo page.toml names and
    BRAND_URL its website, each empty without one: demo.sh serves the logo
    beside the visitor's page, and Chatwoot's emails link to the website.
    """
    name = str(data["organisation"]["name"]).strip()
    agent = data.get("agent") or {}
    agent_name = str(agent.get("name") or "").strip()
    icon = str(agent.get("icon") or "")
    delivery = data.get("delivery") or {}
    holding = str((delivery.get("holding") or {}).get("en", "")).strip()
    fallback = holding or (
        f"Thanks for writing to {name}. Our assistant is unavailable right now; "
        "a person will read your message."
    )
    return {
        "ORG_NAME": name,
        "BOT_NAME": agent_name or f"{name} assistant",
        "BOT_ICON": icon if icon in AGENT_ICONS else "",
        "WIDGET_TAGLINE": tagline(retention),
        "CATEGORY_LABELS": " ".join(
            str(category["name"]).strip() for category in data["triage"]["categories"]
        ),
        "FALLBACK_TEXT": fallback,
        "BUSINESS_TIMEZONE": str(delivery.get("timezone", "UTC")).strip() or "UTC",
        "WIDGET_COLOR": look["colors"]["brand"] if look else DEFAULT_WIDGET_COLOR,
        "LOGO_FILE": str(look["logo"]) if look and look["logo"] else "",
        "BRAND_URL": look["website"] if look else "",
    }


def needs_reader(data: dict[str, Any]) -> bool:
    """Whether the client needs the dedicated agent whose token may list messages.

    Two settings need it: ``[history]`` with a whole number of ``turns`` above 0 (the
    conversation so far), and ``[suggestions]`` with ``enabled = true`` (suggested
    answers from people's replies, which send a team member's reply to the model
    provider, so only a client that says so gets a reader for it). Any other value
    gets no reader: the service refuses one it cannot use as it starts, and a
    reader it would not use is a token it should not hold.
    """
    history = data.get("history")
    if isinstance(history, dict):
        turns = history.get("turns", 0)
        if isinstance(turns, int) and not isinstance(turns, bool) and turns > 0:
            return True
    suggestions = data.get("suggestions")
    return isinstance(suggestions, dict) and suggestions.get("enabled") is True


def image_suffix(content: bytes) -> str | None:
    """The file suffix of a PNG, JPEG or WebP image; None for anything else."""
    for magic, suffix in _IMAGES:
        if content.startswith(magic):
            return suffix
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "webp"
    return None


def _read_logo(source: Path) -> tuple[bytes, str, str]:
    """The logo's bytes and file suffix, or why it cannot be used."""
    try:
        if source.stat().st_size > MAX_LOGO_BYTES:
            return b"", "", f"the logo {source} is over {MAX_LOGO_BYTES} bytes"
        content = source.read_bytes()
    except OSError:
        return b"", "", f"no logo at {source}"
    suffix = image_suffix(content)
    if suffix is None:
        return b"", "", f"the logo {source} is not a PNG, JPEG or WebP image"
    return content, suffix, ""


def write_logo(source: Path | None, out: Path, stem: str = "logo") -> tuple[str, str]:
    """Put the logo in out as <stem>.<suffix>: that name, and why there is none.

    The name is empty without a usable logo, and the reason empty unless one
    was named: a logo that is missing, over MAX_LOGO_BYTES, or not a PNG, JPEG
    or WebP image is left out. The suffix is the image's kind, read from its
    first bytes, so the page server names its type. Every other <stem>.* in
    out, from an earlier logo, is removed, so a logo taken away is no longer
    served.
    """
    content, suffix, reason = _read_logo(source) if source is not None else (b"", "", "")
    name = f"{stem}.{suffix}" if suffix else ""
    for old in out.glob(f"{stem}.*"):
        if old.name != name:
            old.unlink()
    if name:
        descriptor, temporary = tempfile.mkstemp(dir=out, prefix=f".{stem}.")
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
        os.chmod(temporary, 0o644)
        os.replace(temporary, out / name)
    return name, reason


def _look_parts(look: dict[str, Any] | None, name: str) -> dict[str, str]:
    """The page's markup for a client's own look; all empty for the default look.

    Every value in it was checked by load_look (colours, font names and
    addresses by pattern) or is escaped here, so none can close the style
    element or an attribute.
    """
    if look is None:
        return {"LOOK_HEAD": "", "TOP_BAR": "", "EYEBROW": "", "ACTIONS": "", "FOOTER": ""}
    esc = html.escape
    # background is the default look's --bg; the rest keep their names.
    colors = "".join(
        f" --{'bg' if key == 'background' else key.replace('_', '-')}: {value};"
        for key, value in look["colors"].items()
    )
    head = ""
    if look["stylesheet"]:
        head += f'<link rel="stylesheet" href="{esc(look["stylesheet"])}">\n'
    head += (
        "<style>\n"
        f"  :root {{ color-scheme: light;{colors}\n"
        f"    --heading-font: {look['heading_font']}; --body-font: {look['body_font']}; }}\n"
        f"{LOOK_CSS}</style>\n"
    )
    website = look["website"]
    host = re.sub(r"^www\.", "", website.split("/")[2]) if website else ""
    link = f'<a class="pill brand" href="{esc(website)}">{esc(host)}</a>' if website else ""
    outline = (
        f'<a class="pill outline" href="{esc(website)}">Visit {esc(host)}</a>' if website else ""
    )
    eyebrow = look["eyebrow"]
    return {
        "LOOK_HEAD": head,
        "TOP_BAR": (
            f'<div class="top-bar"><div class="inner">'
            f'<span class="wordmark">{esc(name)}</span>{link}</div></div>\n'
        ),
        "EYEBROW": f'    <p class="eyebrow">{esc(eyebrow)}</p>\n' if eyebrow else "",
        "ACTIONS": (
            '    <p class="actions"><button type="button" class="pill accent" data-open-chat>'
            f"Open the chat</button>{outline}</p>\n"
        ),
        "FOOTER": (
            f'<footer><div class="inner"><span class="wordmark">{esc(name)}</span>'
            + (f'<a href="{esc(website)}">{esc(host)}</a>' if website else "")
            + "</div></footer>\n"
        ),
    }


# The client's own look, laid over the default: a top bar with the name as a
# word mark, a heading band in the brand colour, rounded cards and pill buttons.
# Every colour and font comes from the custom properties page.toml sets.
LOOK_CSS = """\
  body { font: 17px/1.65 var(--body-font); }
  h1, h2, .wordmark { font-family: var(--heading-font); }
  .demo-banner { background: var(--surface); border-bottom-color: var(--line);
    border-top: 4px solid var(--accent); }
  .top-bar { background: var(--surface); border-bottom: 1px solid var(--line); }
  .top-bar .inner, header .inner, main, footer .inner { max-width: 880px; margin: 0 auto; }
  .top-bar .inner { display: flex; align-items: center; justify-content: space-between;
    gap: 16px; padding: 14px 16px; }
  .wordmark { color: var(--brand); font-weight: 700; font-size: 17px; line-height: 1.15;
    letter-spacing: 0.14em; text-transform: uppercase; }
  .pill { display: inline-block; border-radius: 999px; padding: 10px 22px; border: 2px solid
    transparent; font: 500 16px/1.4 var(--body-font); text-decoration: none; cursor: pointer; }
  .pill:focus-visible { outline: 3px solid var(--accent); outline-offset: 2px; }
  .pill.brand { background: var(--brand); color: var(--on-brand); }
  .pill.accent { background: var(--accent); color: var(--on-accent); font-weight: 700;
    padding: 13px 28px; }
  .pill.outline { border-color: var(--on-brand); color: var(--on-brand); font-weight: 700;
    padding: 13px 28px; }
  header { padding: 64px 16px 72px; }
  header .eyebrow { margin: 0 0 14px; color: var(--accent); font-weight: 700; font-size: 19px;
    letter-spacing: 0.14em; text-transform: uppercase; opacity: 1; }
  header h1 { font-size: clamp(36px, 7vw, 58px); line-height: 1.08; letter-spacing: -0.015em; }
  header p { font-size: 19px; max-width: 38em; margin-top: 18px; opacity: 1; }
  header .actions { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 30px; }
  main { padding: 48px 16px 64px; }
  section { border-radius: 18px; padding: 24px 28px; margin-bottom: 20px; }
  h2 { font-size: 26px; line-height: 1.2; color: var(--text); margin-bottom: 10px; }
  .muted { font-size: 15px; }
  footer { background: var(--surface); border-top: 1px solid var(--line);
    padding: 32px 16px 104px; }
  footer a { color: var(--brand); font-size: 15px; }
  footer .inner { display: flex; flex-wrap: wrap; align-items: center;
    justify-content: space-between; gap: 12px 24px; padding: 0 16px; }
  @media (max-width: 480px) {
    .top-bar .inner .pill { padding: 8px 16px; font-size: 15px; }
    header { padding: 44px 16px 52px; }
    header p { font-size: 18px; }
    section { padding: 20px; }
  }
"""


def page(
    data: dict[str, Any],
    template: str,
    chat_origin: str,
    website_token: str,
    retention: str,
    look: dict[str, Any] | None = None,
) -> str:
    """The visitor's page, with the organisation's name and summary escaped.

    With a look from the client's page.toml, the page takes the client's own
    colours, fonts and layout; without one it keeps the demo's own.
    """
    organisation = data["organisation"]
    name = str(organisation["name"]).strip()
    summary = str(organisation.get("summary", "")).strip()
    # The configuration's summary completes "<name> is ...": shown as a sentence.
    if summary and summary[-1] not in ".!?":
        summary += "."
    values = {
        "ORG_NAME": name,
        "HEADING": (look or {}).get("headline") or name,
        "SUMMARY": summary[:1].upper() + summary[1:],
        "CHATWOOT_ORIGIN": chat_origin,
        "WEBSITE_TOKEN": website_token,
        "RETENTION": retention,
    }
    parts = _look_parts(look, name)

    def fill(match: re.Match[str]) -> str:
        key = match.group(1)
        return parts[key] if key in parts else html.escape(values[key])

    # One pass, so a value that looks like a placeholder is never filled in.
    return re.sub(r"\{\{([A-Z_]+)\}\}", fill, template)


def main(argv: list[str]) -> int:
    """Run one command; exit 1 with a reason when the configuration cannot run."""
    try:
        match argv:
            case ["check", config, knowledge]:
                check(Path(config), Path(knowledge))
            case ["seed-env", config, retention]:
                values = seed_values(load(Path(config)), retention, load_look(Path(config)))
                for key, value in values.items():
                    print(f"{key}={shlex.quote(value)}")
            case ["history", config]:
                print("true" if needs_reader(load(Path(config))) else "false")
            case ["logo", out, *logo] if len(logo) <= 1:
                name, reason = write_logo(Path(logo[0]) if logo and logo[0] else None, Path(out))
                if reason:
                    print(f"{reason}; it is not served", file=sys.stderr)
                print(name)
            case ["product-logo", out, *logo] if len(logo) <= 1:
                source = Path(logo[0]) if logo and logo[0] else None
                name, reason = write_logo(source, Path(out), "product")
                if reason:
                    print(f"{reason}; the dashboard shows Chatwoot's own", file=sys.stderr)
                print(name)
            case ["page", config, template, chat_origin, website_token, retention]:
                text = Path(template).read_text(encoding="utf-8")
                look = load_look(Path(config))
                data = load(Path(config))
                print(page(data, text, chat_origin, website_token, retention, look), end="")
            case _:
                print(__doc__, file=sys.stderr)
                return 2
    except ClientError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
