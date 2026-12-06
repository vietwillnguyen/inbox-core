"""What the demo bundle needs from another client's configuration, for demo.sh.

    python3 client_info.py check CLIENT_TOML KNOWLEDGE_MD
    python3 client_info.py seed-env CLIENT_TOML
    python3 client_info.py page CLIENT_TOML TEMPLATE CHAT_ORIGIN WEBSITE_TOKEN

``check`` exits 1 with a reason when the configuration cannot run in the bundle.
``seed-env`` prints shell assignments (quoted for ``eval``) of the names Chatwoot
is seeded with. ``page`` prints the visitor's page for that client.

The bundled shop (deploy/demo/client/) does not go through this: its seed values
and page are written out in demo.sh and page/index.html.tmpl. Standard library
only, like smoke.py, so it runs wherever demo.sh does. It reads only what the
seed and the page show; the service itself validates the whole configuration.
"""

from __future__ import annotations

import html
import re
import shlex
import sys
import tomllib
from pathlib import Path
from typing import Any

TAGLINE = "A local test of inbox-core. Conversations are deleted within a day."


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
    """Raise ClientError unless both files are there and the configuration is usable."""
    load(config)
    if not knowledge.is_file():
        raise ClientError(f"no knowledge file at {knowledge}")
    if not knowledge.read_text(encoding="utf-8").strip():
        raise ClientError(f"the knowledge file {knowledge} is empty")


def seed_values(data: dict[str, Any]) -> dict[str, str]:
    """The names and texts Chatwoot is seeded with for this client."""
    name = str(data["organisation"]["name"]).strip()
    delivery = data.get("delivery") or {}
    holding = str((delivery.get("holding") or {}).get("en", "")).strip()
    fallback = holding or (
        f"Thanks for writing to {name}. Our assistant is unavailable right now; "
        "a person will read your message."
    )
    return {
        "ORG_NAME": name,
        "BOT_NAME": f"{name} assistant",
        "WIDGET_TAGLINE": TAGLINE,
        "CATEGORY_LABELS": " ".join(
            str(category["name"]).strip() for category in data["triage"]["categories"]
        ),
        "FALLBACK_TEXT": fallback,
        "BUSINESS_TIMEZONE": str(delivery.get("timezone", "UTC")).strip() or "UTC",
    }


def page(data: dict[str, Any], template: str, chat_origin: str, website_token: str) -> str:
    """The visitor's page, with the organisation's name and summary escaped."""
    organisation = data["organisation"]
    summary = str(organisation.get("summary", "")).strip()
    # The configuration's summary completes "<name> is ...": shown as a sentence.
    if summary and summary[-1] not in ".!?":
        summary += "."
    values = {
        "ORG_NAME": str(organisation["name"]).strip(),
        "SUMMARY": summary[:1].upper() + summary[1:],
        "CHATWOOT_ORIGIN": chat_origin,
        "WEBSITE_TOKEN": website_token,
    }
    # One pass, so a value that looks like a placeholder is never filled in.
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: html.escape(values[m.group(1)]), template)


def main(argv: list[str]) -> int:
    """Run one command; exit 1 with a reason when the configuration cannot run."""
    try:
        match argv:
            case ["check", config, knowledge]:
                check(Path(config), Path(knowledge))
            case ["seed-env", config]:
                for key, value in seed_values(load(Path(config))).items():
                    print(f"{key}={shlex.quote(value)}")
            case ["page", config, template, chat_origin, website_token]:
                text = Path(template).read_text(encoding="utf-8")
                print(page(load(Path(config)), text, chat_origin, website_token), end="")
            case _:
                print(__doc__, file=sys.stderr)
                return 2
    except ClientError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
