"""deploy/demo/client_info.py: what the demo bundle seeds and shows for another client."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "deploy" / "demo"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("client_info", DEMO / "client_info.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client_info = _load()

CONFIG = """
[organisation]
name = "Rosa's <Club> & Co"
summary = "a made-up club that meets on Tuesdays"

[[triage.categories]]
name = "faq"
auto_answer = true

[[triage.categories]]
name = "donation"

[delivery]
timezone = "Asia/Ho_Chi_Minh"

[delivery.holding]
en = "Thanks, a person from the club will reply."
vi = "Cảm ơn bạn."
"""


@pytest.fixture
def client(tmp_path: Path) -> Path:
    (tmp_path / "client.toml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "knowledge.md").write_text("## Hours\nTuesdays.\n", encoding="utf-8")
    return tmp_path


def test_the_seed_takes_the_clients_names_categories_holding_message_and_timezone(
    client: Path,
) -> None:
    values = client_info.seed_values(client_info.load(client / "client.toml"))
    assert values == {
        "ORG_NAME": "Rosa's <Club> & Co",
        "BOT_NAME": "Rosa's <Club> & Co assistant",
        "WIDGET_TAGLINE": client_info.TAGLINE,
        "CATEGORY_LABELS": "faq donation",
        "FALLBACK_TEXT": "Thanks, a person from the club will reply.",
        "BUSINESS_TIMEZONE": "Asia/Ho_Chi_Minh",
    }


def test_without_a_holding_message_the_fallback_names_the_organisation(tmp_path: Path) -> None:
    config = tmp_path / "client.toml"
    config.write_text(
        '[organisation]\nname = "Club"\n[[triage.categories]]\nname = "faq"\n', encoding="utf-8"
    )
    values = client_info.seed_values(client_info.load(config))
    assert values["FALLBACK_TEXT"].startswith("Thanks for writing to Club.")
    assert values["BUSINESS_TIMEZONE"] == "UTC"


def test_seed_env_round_trips_through_the_shell_demo_sh_evals_it_in(client: Path) -> None:
    script = (
        f'eval "$({sys.executable} {DEMO / "client_info.py"} seed-env {client / "client.toml"})"; '
        'printf "%s|%s" "$ORG_NAME" "$CATEGORY_LABELS"'
    )
    out = subprocess.run(  # noqa: S603 - fixed arguments
        ["bash", "-c", script],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out == "Rosa's <Club> & Co|faq donation"


def test_the_page_escapes_the_clients_text_and_keeps_the_banner_smoke_looks_for(
    client: Path,
) -> None:
    template = (DEMO / "page" / "client.html.tmpl").read_text(encoding="utf-8")
    page = client_info.page(
        client_info.load(client / "client.toml"), template, "http://chat.x:1", "tok{{ORG_NAME}}"
    )
    assert "<h1>Rosa&#x27;s &lt;Club&gt; &amp; Co</h1>" in page
    assert "<p>A made-up club that meets on Tuesdays.</p>" in page
    assert 'var BASE_URL = "http://chat.x:1";' in page
    # Filled in one pass: a value that looks like a placeholder stays as it is.
    assert 'websiteToken: "tok{{ORG_NAME}}"' in page
    assert "{{" not in page.replace("tok{{ORG_NAME}}", "")
    assert "This is a demo" in page


@pytest.mark.parametrize(
    ("config", "reason"),
    [
        ("[organisation\n", "is not valid TOML"),
        ('[organisation]\nsummary = "x"\n', "has no [organisation] name"),
        ('[organisation]\nname = "x"\n', "has no [[triage.categories]]"),
        (
            '[organisation]\nname = "x"\n[[triage.categories]]\nauto_answer = true\n',
            "without a name",
        ),
    ],
)
def test_check_refuses_a_configuration_the_seed_cannot_use(
    tmp_path: Path, config: str, reason: str
) -> None:
    (tmp_path / "client.toml").write_text(config, encoding="utf-8")
    (tmp_path / "knowledge.md").write_text("## A\nB\n", encoding="utf-8")
    with pytest.raises(client_info.ClientError, match=reason.replace("[", r"\[")):
        client_info.check(tmp_path / "client.toml", tmp_path / "knowledge.md")


def test_check_refuses_a_missing_or_empty_knowledge_file(client: Path) -> None:
    with pytest.raises(client_info.ClientError, match="no knowledge file"):
        client_info.check(client / "client.toml", client / "nope.md")
    (client / "empty.md").write_text("\n", encoding="utf-8")
    with pytest.raises(client_info.ClientError, match="is empty"):
        client_info.check(client / "client.toml", client / "empty.md")


def test_the_bundled_shop_would_pass_the_check_too() -> None:
    client_info.check(DEMO / "client" / "client.toml", DEMO / "client" / "knowledge.md")
    assert client_info.main(["check", str(DEMO / "client" / "client.toml"), "/nope"]) == 1
    assert client_info.main(["unknown"]) == 2
