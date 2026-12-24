"""deploy/demo/client_info.py: what the demo bundle seeds and shows for another client."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "deploy" / "demo"
# The sentences docs/demo.md#keeping-conversations lists for DEMO_RESET_DAYS=1 and off.
ONE_DAY = "Conversations are deleted within a day"
KEPT = "Conversations are kept until deleted on request"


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
    values = client_info.seed_values(client_info.load(client / "client.toml"), ONE_DAY)
    assert values == {
        "ORG_NAME": "Rosa's <Club> & Co",
        "BOT_NAME": "Rosa's <Club> & Co assistant",
        "BOT_ICON": "",
        "WIDGET_TAGLINE": "A local test of inbox-core. Conversations are deleted within a day.",
        "CATEGORY_LABELS": "faq donation",
        "FALLBACK_TEXT": "Thanks, a person from the club will reply.",
        "BUSINESS_TIMEZONE": "Asia/Ho_Chi_Minh",
        "WIDGET_COLOR": "#1f93ff",
        "LOGO_FILE": "",
        "BRAND_URL": "",
    }


def test_the_agents_name_and_icon_become_the_bots_name_and_avatar(tmp_path: Path) -> None:
    config = tmp_path / "client.toml"
    config.write_text(
        '[organisation]\nname = "Club"\n[agent]\nname = "Mai"\nicon = "heart"\n'
        '[[triage.categories]]\nname = "faq"\n',
        encoding="utf-8",
    )
    values = client_info.seed_values(client_info.load(config), ONE_DAY)
    assert (values["BOT_NAME"], values["BOT_ICON"]) == ("Mai", "heart")


def test_every_icon_the_config_offers_has_an_image_for_the_seed() -> None:
    from inbox_core.config import AGENT_ICONS

    assert client_info.AGENT_ICONS == AGENT_ICONS
    icons = DEMO.parent / "chatwoot" / "agent_icons"
    for name in AGENT_ICONS:
        assert (icons / f"{name}.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


def test_without_a_holding_message_the_fallback_names_the_organisation(tmp_path: Path) -> None:
    config = tmp_path / "client.toml"
    config.write_text(
        '[organisation]\nname = "Club"\n[[triage.categories]]\nname = "faq"\n', encoding="utf-8"
    )
    values = client_info.seed_values(client_info.load(config), ONE_DAY)
    assert values["FALLBACK_TEXT"].startswith("Thanks for writing to Club.")
    assert values["BUSINESS_TIMEZONE"] == "UTC"


def test_seed_env_round_trips_through_the_shell_demo_sh_evals_it_in(client: Path) -> None:
    script = (
        f'eval "$({sys.executable} {DEMO / "client_info.py"} seed-env '
        f'{client / "client.toml"} x)"; '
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
        client_info.load(client / "client.toml"),
        template,
        "http://chat.x:1",
        "tok{{ORG_NAME}}",
        ONE_DAY,
    )
    assert "<h1>Rosa&#x27;s &lt;Club&gt; &amp; Co</h1>" in page
    assert "<p>A made-up club that meets on Tuesdays.</p>" in page
    assert 'var BASE_URL = "http://chat.x:1";' in page
    # Filled in one pass: a value that looks like a placeholder stays as it is.
    assert 'websiteToken: "tok{{ORG_NAME}}"' in page
    assert "{{" not in page.replace("tok{{ORG_NAME}}", "")
    assert "This is a demo" in page


def test_the_tagline_and_banner_say_what_the_reset_period_does(client: Path) -> None:
    data = client_info.load(client / "client.toml")
    template = (DEMO / "page" / "client.html.tmpl").read_text(encoding="utf-8")
    assert client_info.seed_values(data, KEPT)["WIDGET_TAGLINE"] == (
        "A local test of inbox-core. Conversations are kept until deleted on request."
    )
    kept = client_info.page(data, template, "http://chat.x:1", "tok", KEPT)
    assert f"{KEPT}; please do not type personal details." in kept
    assert "deleted within" not in kept


@pytest.mark.parametrize("notice", [ONE_DAY, KEPT])
def test_the_bundled_shops_page_says_the_notice_demo_sh_passes(
    notice: str, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["page", str(DEMO / "client" / "client.toml"), str(DEMO / "page" / "index.html.tmpl")]
    assert client_info.main([*args, "http://chat.x:1", "tok", notice]) == 0
    page = capsys.readouterr().out
    assert f"{notice}; please do not type personal details." in page
    assert 'var BASE_URL = "http://chat.x:1";' in page
    assert 'websiteToken: "tok"' in page
    assert "{{" not in page
    if notice == KEPT:
        assert "deleted within" not in page


def test_the_commands_take_the_notice_demo_sh_passes(
    client: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = str(client / "client.toml")
    template = str(DEMO / "page" / "client.html.tmpl")
    assert client_info.main(["seed-env", config, KEPT]) == 0
    assert f"WIDGET_TAGLINE='A local test of inbox-core. {KEPT}.'" in capsys.readouterr().out
    assert client_info.main(["page", config, template, "http://c", "tok", KEPT]) == 0
    assert f"{KEPT}; please" in capsys.readouterr().out
    assert client_info.main(["seed-env", config, KEPT, "extra"]) == 2
    assert client_info.main(["seed-env", config]) == 2
    assert client_info.main(["page", config, template, "http://c", "tok"]) == 2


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


@pytest.mark.parametrize(
    ("history", "reads"),
    [
        ("", "false"),
        ("[history]\nturns = 6\n", "true"),
        ("[history]\nturns = 1\nmax_chars = 400\n", "true"),
        ("[history]\nturns = 0\n", "false"),
        ("[history]\nmax_chars = 400\n", "false"),
        ("[history]\nturns = true\n", "false"),
        ('[history]\nturns = "6"\n', "false"),
        ("history = 6\n", "false"),
        ("[suggestions]\nenabled = true\n", "true"),
        ("[suggestions]\nenabled = false\n", "false"),
        ('[suggestions]\nenabled = "true"\n', "false"),
        ("[history]\nturns = 0\n\n[suggestions]\nenabled = true\n", "true"),
    ],
)
def test_the_seed_makes_a_reader_only_when_the_client_reads_messages_or_writes_suggestions(
    client: Path, history: str, reads: str, capsys: pytest.CaptureFixture[str]
) -> None:
    config = client / "client.toml"
    config.write_text(history + CONFIG, encoding="utf-8")

    assert client_info.main(["history", str(config)]) == 0

    assert capsys.readouterr().out == f"{reads}\n"


def test_the_bundled_shop_reads_no_history(capsys: pytest.CaptureFixture[str]) -> None:
    assert client_info.main(["history", str(DEMO / "client" / "client.toml")]) == 0
    assert capsys.readouterr().out == "false\n"
    assert client_info.main(["history"]) == 2
    assert client_info.main(["history", "/nope/client.toml"]) == 1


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


LOOK = """
[page]
eyebrow = "Choose <love>"
headline = "Every child deserves to learn."
website = "https://www.example.org/about"

[page.colors]
background = "#fffdf7"
surface = "#f8f1dc"
text = "#3b4736"
muted = "#5e6a57"
line = "#e3d8bb"
brand = "#4F6A3D"
on_brand = "#fffdf7"
accent = "#e4b158"
on_accent = "#3b4736"

[page.fonts]
heading = ["League Spartan", "DM Sans"]
body = ["DM Sans"]
stylesheet = "https://fonts.example.com/css2?family=DM+Sans&display=swap"
"""


@pytest.fixture
def themed(client: Path) -> Path:
    (client / "page.toml").write_text(LOOK, encoding="utf-8")
    return client


def _render(client: Path) -> str:
    config = client / "client.toml"
    template = (DEMO / "page" / "client.html.tmpl").read_text(encoding="utf-8")
    return str(
        client_info.page(
            client_info.load(config),
            template,
            "http://chat.x:1",
            "tok",
            ONE_DAY,
            client_info.load_look(config),
        )
    )


def test_without_a_page_toml_the_page_keeps_the_default_look(client: Path) -> None:
    assert client_info.load_look(client / "client.toml") is None
    page = _render(client)
    assert "<h1>Rosa&#x27;s &lt;Club&gt; &amp; Co</h1>" in page
    for part in ("top-bar", "eyebrow", "data-open-chat>", "<footer", "--heading-font", "<link"):
        assert part not in page


def test_a_page_toml_gives_the_page_the_clients_colours_fonts_and_links(themed: Path) -> None:
    page = _render(themed)
    # Colours as custom properties, the background as the default look's --bg.
    assert "--bg: #fffdf7;" in page
    assert "--brand: #4f6a3d;" in page
    assert "--on-accent: #3b4736;" in page
    assert '--heading-font: "League Spartan", "DM Sans", system-ui' in page
    assert (
        '<link rel="stylesheet" href="https://fonts.example.com/css2?family=DM+Sans&amp;display=swap">'
        in page
    )
    assert '<p class="eyebrow">Choose &lt;love&gt;</p>' in page
    assert "<h1>Every child deserves to learn.</h1>" in page
    # The name as a word mark, in the top bar and the footer, escaped.
    assert page.count('<span class="wordmark">Rosa&#x27;s &lt;Club&gt; &amp; Co</span>') == 2
    assert '<a class="pill brand" href="https://www.example.org/about">example.org</a>' in page
    assert "Visit example.org</a>" in page
    assert '<button type="button" class="pill accent" data-open-chat>Open the chat</button>' in page
    assert "This is a demo" in page
    assert "{{" not in page


def test_the_chat_bubble_takes_the_brand_colour(themed: Path) -> None:
    config = themed / "client.toml"
    values = client_info.seed_values(
        client_info.load(config), ONE_DAY, client_info.load_look(config)
    )
    assert values["WIDGET_COLOR"] == "#4f6a3d"


def test_a_look_without_fonts_or_links_uses_the_systems_fonts(client: Path) -> None:
    colors = LOOK[LOOK.index("[page.colors]") : LOOK.index("[page.fonts]")]
    (client / "page.toml").write_text(colors, encoding="utf-8")
    look = client_info.load_look(client / "client.toml")
    assert look is not None
    assert look["body_font"] == client_info.FALLBACK_FONTS
    page = _render(client)
    assert "<link" not in page
    assert "<h1>Rosa&#x27;s &lt;Club&gt; &amp; Co</h1>" in page
    assert "pill brand" not in page
    assert "pill outline" not in page


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("[page]", "[page]\ntheme = 1", "unknown key 'theme'"),
        ('body = ["DM Sans"]', 'body = ["DM Sans"]\nsize = 3', "unknown key 'size'"),
        ('brand = "#4F6A3D"', 'brand = "green"', "page.colors.brand must be a colour"),
        ('accent = "#e4b158"\n', "", "page.colors.accent must be a colour"),
        ('muted = "#5e6a57"', 'muted = "#a0a0a0"', "muted on background has a contrast of"),
        (
            'accent = "#e4b158"\non_accent = "#3b4736"',
            'accent = "#d9a24a"\non_accent = "#2f3a2b"',
            "accent on brand has a contrast of 2.66:1, under the 3.0:1",
        ),
        ("https://www.example.org/about", "http://example.org", "website must be an https://"),
        ('"https://www.example.org/about"', "'https://x.org/\"><script>'", "must be an https://"),
        ('body = ["DM Sans"]', 'body = ["DM Sans\\"; }"]', "must be a list of font family names"),
        ('body = ["DM Sans"]', 'body = "DM Sans"', "must be a list of font family names"),
        ("https://fonts.example.com", "javascript://fonts.example.com", "stylesheet must be"),
        ('eyebrow = "Choose <love>"', 'eyebrow = "a\\nb"', "must be one line of text"),
        ("[page]", "[page", "is not valid TOML"),
    ],
)
def test_check_refuses_a_page_toml_the_page_cannot_use(
    client: Path, old: str, new: str, reason: str
) -> None:
    assert old in LOOK
    (client / "page.toml").write_text(LOOK.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(client_info.ClientError, match=re.escape(reason)):
        client_info.check(client / "client.toml", client / "knowledge.md")


def test_contrast_matches_wcag() -> None:
    assert client_info.contrast("#000000", "#ffffff") == pytest.approx(21)
    assert client_info.contrast("#777777", "#777777") == pytest.approx(1)
    assert client_info.contrast("#3b4736", "#fffdf7") == pytest.approx(9.64, abs=0.01)


@pytest.mark.parametrize("text", ["page = 1\n", "[other]\n"])
def test_check_refuses_a_page_toml_without_a_page_table(client: Path, text: str) -> None:
    (client / "page.toml").write_text(text, encoding="utf-8")
    with pytest.raises(client_info.ClientError, match=re.escape("page.toml")):
        client_info.check(client / "client.toml", client / "knowledge.md")


def test_a_look_names_a_logo_and_a_word_mark_font_for_the_changelog(client: Path) -> None:
    text = LOOK.replace(
        'website = "https://www.example.org/about"',
        'website = "https://www.example.org/about"\nlogo = "../static/club-logo.png"',
    ).replace('body = ["DM Sans"]', 'body = ["DM Sans"]\nwordmark = ["Fraunces"]')
    (client / "page.toml").write_text(text, encoding="utf-8")
    look = client_info.load_look(client / "client.toml")
    assert look is not None
    # Resolved beside page.toml, and never required to be there: the deploy
    # agent keeps the logo elsewhere and names it to the changelog.
    assert look["logo"] == (client / ".." / "static" / "club-logo.png")
    assert look["wordmark_font"] == f'"Fraunces", {client_info.FALLBACK_FONTS}'
    client_info.check(client / "client.toml", client / "knowledge.md")
    # The visitor's page does not use either yet.
    page = _render(client)
    assert "club-logo" not in page
    assert "Fraunces" not in page


def test_the_seed_brands_the_dashboard_with_the_looks_logo_and_website(client: Path) -> None:
    text = LOOK.replace("[page]\n", '[page]\nlogo = "../static/club-logo.png"\n', 1)
    (client / "page.toml").write_text(text, encoding="utf-8")
    config = client / "client.toml"
    values = client_info.seed_values(
        client_info.load(config), ONE_DAY, client_info.load_look(config)
    )
    assert values["LOGO_FILE"] == str(client / ".." / "static" / "club-logo.png")
    assert values["BRAND_URL"] == "https://www.example.org/about"


def test_a_look_without_a_logo_leaves_chatwoots_branding(themed: Path) -> None:
    config = themed / "client.toml"
    values = client_info.seed_values(
        client_info.load(config), ONE_DAY, client_info.load_look(config)
    )
    assert values["LOGO_FILE"] == ""
    assert values["BRAND_URL"] == "https://www.example.org/about"


# The first bytes of each kind of logo, and the name it is served by.
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"\x00" * 8


@pytest.mark.parametrize(
    ("content", "name"), [(PNG, "logo.png"), (JPEG, "logo.jpg"), (WEBP, "logo.webp")]
)
def test_the_logo_is_served_beside_the_page_named_by_its_content(
    tmp_path: Path, content: bytes, name: str
) -> None:
    source = tmp_path / "mark.png"
    source.write_bytes(content)
    page = tmp_path / "page"
    page.mkdir()
    (page / "logo.gif").write_bytes(b"from an earlier logo")
    assert client_info.write_logo(source, page) == (name, "")
    assert (page / name).read_bytes() == content
    # The page server runs as another user.
    assert (page / name).stat().st_mode & 0o777 == 0o644
    assert sorted(p.name for p in page.iterdir()) == [name]


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"<svg onload=alert(1)>", "is not a PNG, JPEG or WebP image"),
        (b"GIF89a" + b"\x00" * 8, "is not a PNG, JPEG or WebP image"),
        (b"", "is not a PNG, JPEG or WebP image"),
        (PNG + b"\x00" * client_info.MAX_LOGO_BYTES, "is over 1048576 bytes"),
        (None, "no logo at"),
    ],
)
def test_a_logo_that_cannot_be_used_is_left_out_with_the_reason(
    tmp_path: Path, content: bytes | None, reason: str
) -> None:
    source = tmp_path / "mark.png"
    if content is not None:
        source.write_bytes(content)
    page = tmp_path / "page"
    page.mkdir()
    (page / "logo.png").write_bytes(PNG)
    name, why = client_info.write_logo(source, page)
    assert name == ""
    assert reason in why
    # A logo served before is not left behind.
    assert not list(page.glob("logo.*"))


def test_without_a_logo_none_is_served(tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    (tmp_path / "index.html").write_text("page", encoding="utf-8")
    assert client_info.write_logo(None, tmp_path) == ("", "")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["index.html"]


def test_the_logo_command_prints_the_name_demo_sh_serves_it_by(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "mark"
    source.write_bytes(PNG)
    page = tmp_path / "page"
    page.mkdir()
    assert client_info.main(["logo", str(page), str(source)]) == 0
    assert capsys.readouterr().out == "logo.png\n"
    # An empty name, as demo.sh passes without a logo, and a missing file.
    assert client_info.main(["logo", str(page), ""]) == 0
    assert capsys.readouterr().out == "\n"
    assert client_info.main(["logo", str(page), str(tmp_path / "gone.png")]) == 0
    printed = capsys.readouterr()
    assert printed.out == "\n"
    assert "no logo at" in printed.err
    assert client_info.main(["logo", str(page), "a", "b"]) == 2


def test_the_product_logo_is_served_beside_the_clients_under_its_own_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "mark"
    source.write_bytes(PNG)
    page = tmp_path / "page"
    page.mkdir()
    (page / "logo.png").write_bytes(JPEG)
    (page / "product.webp").write_bytes(b"from an earlier product logo")
    assert client_info.main(["product-logo", str(page), str(source)]) == 0
    assert capsys.readouterr().out == "product.png\n"
    # The client's logo is left alone, an earlier product logo removed.
    assert sorted(p.name for p in page.iterdir()) == ["logo.png", "product.png"]
    assert (page / "product.png").read_bytes() == PNG
    # Without one the dashboard shows Chatwoot's own, and says why.
    assert client_info.main(["product-logo", str(page), str(tmp_path / "gone.png")]) == 0
    printed = capsys.readouterr()
    assert printed.out == "\n"
    assert "the dashboard shows Chatwoot's own" in printed.err
    assert sorted(p.name for p in page.iterdir()) == ["logo.png"]


def test_the_bundled_product_mark_is_a_square_png_the_seed_can_serve() -> None:
    mark = Path(__file__).resolve().parents[2] / "deploy" / "demo" / "brand" / "inbox-core.png"
    content = mark.read_bytes()
    assert client_info.image_suffix(content) == "png"
    assert len(content) <= client_info.MAX_LOGO_BYTES
    # The PNG header's width and height.
    assert content[16:24] == (512).to_bytes(4, "big") * 2


def test_without_a_logo_or_word_mark_font_the_word_mark_takes_the_heading_font(
    themed: Path,
) -> None:
    look = client_info.load_look(themed / "client.toml")
    assert look is not None
    assert look["logo"] is None
    assert look["wordmark_font"] == look["heading_font"]


@pytest.mark.parametrize(
    ("logo", "reason"),
    [
        ("/etc/logo.png", "page.logo must be a relative path"),
        ("static//logo.png", "page.logo must be a relative path"),
        ("static/./logo.png", "page.logo must be a relative path"),
        ("static/../logo.png", "page.logo must be a relative path"),
        ("static/logo .png", "page.logo must be a relative path"),
        ("static/logo.svg", "page.logo must be a .png, .jpg, .jpeg or .webp image"),
        ("static/logo", "page.logo must be a .png, .jpg, .jpeg or .webp image"),
    ],
)
def test_check_refuses_a_logo_outside_plain_paths_or_of_another_kind(
    client: Path, logo: str, reason: str
) -> None:
    text = LOOK.replace("[page]\n", f"[page]\nlogo = {logo!r}\n".replace("'", '"'), 1)
    (client / "page.toml").write_text(text, encoding="utf-8")
    with pytest.raises(client_info.ClientError, match=re.escape(reason)):
        client_info.check(client / "client.toml", client / "knowledge.md")


def test_the_bundled_shop_keeps_its_bot_name_from_its_own_configuration() -> None:
    """demo.sh reads the bundled shop's bot name from [agent], so Chatwoot and the console agree."""
    values = client_info.seed_values(client_info.load(DEMO / "client" / "client.toml"), ONE_DAY)
    assert values["BOT_NAME"] == "Quillmoor assistant"
    assert values["BOT_ICON"] == ""
