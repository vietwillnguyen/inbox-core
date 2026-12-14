"""deploy/demo/changelog.py: one CalVer entry per deploy, shown in the client's look."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "deploy" / "demo"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("changelog", DEMO / "changelog.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


changelog = _load()

CONFIG = """
[organisation]
name = "Rosa's <Club> & Co"
summary = "a made-up club that meets on Tuesdays"

[[triage.categories]]
name = "faq"

[delivery]
timezone = "Asia/Ho_Chi_Minh"
"""

LOOK = """
[page]
website = "https://www.example.org"
logo = "../static/club-logo.png"

[page.colors]
background = "#fffdf7"
surface = "#f8f1dc"
text = "#3b4736"
muted = "#5e6a57"
line = "#e3d8bb"
brand = "#4f6a3d"
on_brand = "#fffdf7"
accent = "#e4b158"
on_accent = "#3b4736"

[page.fonts]
heading = ["League Spartan"]
body = ["DM Sans"]
wordmark = ["Fraunces"]
stylesheet = "https://fonts.example.com/css2?family=Fraunces:wght@600&display=swap"
"""

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
# 20:00 UTC on the 13th is 03:00 on the 14th in Ho Chi Minh City.
EVENING = datetime(2026, 12, 13, 20, 0, tzinfo=UTC)


class Repo:
    """A throwaway git repository with commits and tags."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True)
        self.git("init", "--quiet", "-b", "main")
        self.count = 0

    def git(self, *args: str) -> str:
        env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        result = subprocess.run(  # noqa: S603
            ["git", "-C", str(self.path), *args],  # noqa: S607
            check=True,
            capture_output=True,
            text=True,
            env=env,
        )
        return result.stdout.strip()

    def commit(self, subject: str, path: str = "file.txt") -> str:
        self.count += 1
        target = self.path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"{self.count}\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", subject)
        return self.git("rev-parse", "HEAD")

    def tag(self, name: str) -> None:
        self.git("tag", name)


@pytest.fixture
def config(tmp_path: Path) -> Path:
    client = tmp_path / "client"
    client.mkdir()
    (client / "client.toml").write_text(CONFIG, encoding="utf-8")
    return client / "client.toml"


@pytest.fixture
def core(tmp_path: Path) -> Repo:
    repo = Repo(tmp_path / "core")
    repo.commit("feat: first release")
    repo.tag("demo-v0.1.0")
    repo.commit("feat(delivery): say the assistant is automated at the start (#50)")
    repo.commit("fix(store): let two processes create the schema at once (#49)")
    repo.commit("docs(aws): fill runbook gaps (#42)")
    repo.commit("chore: bump a dependency")
    repo.commit("perf(knowledge): answer faster from a large knowledge base")
    repo.tag("demo-v0.2.0")
    return repo


@pytest.fixture
def client_repo(tmp_path: Path) -> Repo:
    repo = Repo(tmp_path / "client-repo")
    repo.commit("feat(inbox): add the club's opening hours", "inbox/knowledge.md")
    return repo


def _record(path: Path, config: Path, core: Repo, tag: str, **kwargs: object) -> object:
    options: dict[str, object] = {
        "config": config,
        "core_repo": core.path,
        "core_tag": tag,
        "core_since": None,
        "client_repo": None,
        "client_commit": None,
        "client_since": None,
        "client_path": None,
        "now": EVENING,
        **kwargs,
    }
    return changelog.record(path, **options)


def _entries(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(
    ("subject", "expected"),
    [
        (
            "feat(delivery): say the assistant is automated (#50)",
            ("new", "Say the assistant is automated."),
        ),
        ("feat!: drop the old mode", ("new", "Drop the old mode.")),
        (
            "fix(store): let two processes start at once (#49)",
            ("fixed", "Let two processes start at once."),
        ),
        ("perf: answer faster", ("improved", "Answer faster.")),
        ("hotfix: keep the widget up.", ("fixed", "Keep the widget up.")),
        ("Update the opening hours", ("changed", "Update the opening hours.")),
        ("docs(aws): fill runbook gaps (#42)", None),
        ("chore(deps): bump a dependency", None),
        ("test: cover the reset", None),
        ("ci: run the agent test", None),
        ("refactor: split the store", None),
        ("no-mistakes(review): tighten the matcher", None),
        ("Merge branch 'main'", None),
        ("", None),
    ],
)
def test_a_commit_subject_becomes_a_plain_line_or_is_left_out(
    subject: str, expected: tuple[str, str] | None
) -> None:
    change = changelog.plain(subject)
    if expected is None:
        assert change is None
    else:
        assert change == {"kind": expected[0], "text": expected[1]}


def test_a_deploy_lists_the_visible_changes_since_the_tag_before_it(
    tmp_path: Path, config: Path, core: Repo
) -> None:
    path = tmp_path / "changelog.jsonl"
    entry = _record(path, config, core, "demo-v0.2.0", core_since="demo-v0.1.0")
    assert isinstance(entry, dict)
    # Dated in the client's own time zone, not the host's.
    assert entry["version"] == "2026.12.14"
    assert entry["recorded"] == "2026-12-13T20:00:00Z"
    section = entry["core"]
    assert section["to"] == "demo-v0.2.0"
    assert section["from"] == "demo-v0.1.0"
    # Newest first, as git log gives them; documentation and chores are left out.
    assert section["changes"] == [
        {"kind": "improved", "text": "Answer faster from a large knowledge base."},
        {"kind": "fixed", "text": "Let two processes create the schema at once."},
        {"kind": "new", "text": "Say the assistant is automated at the start."},
    ]
    assert section["partial"] is False
    assert entry["client"] is None
    assert _entries(path) == [entry]


def test_a_second_deploy_the_same_day_gets_a_suffix_and_the_next_day_none(
    tmp_path: Path, config: Path, core: Repo
) -> None:
    path = tmp_path / "changelog.jsonl"
    _record(path, config, core, "demo-v0.2.0", core_since="demo-v0.1.0")
    core.commit("fix: one more")
    core.tag("demo-v0.2.1")
    core.commit("fix: and another")
    core.tag("demo-v0.2.2")
    core.commit("fix: next day")
    core.tag("demo-v0.2.3")
    later = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    second = _record(path, config, core, "demo-v0.2.1", now=later)
    third = _record(path, config, core, "demo-v0.2.2", now=later)
    next_day = _record(
        path, config, core, "demo-v0.2.3", now=datetime(2026, 12, 14, 18, 0, tzinfo=UTC)
    )
    assert [e["version"] for e in _entries(path)] == [
        "2026.12.14",
        "2026.12.14.2",
        "2026.12.14.3",
        "2026.12.15",
    ]
    # Each lists only what it shipped, from the entry before it.
    assert isinstance(second, dict)
    assert isinstance(third, dict)
    assert isinstance(next_day, dict)
    assert second["core"]["changes"] == [{"kind": "fixed", "text": "One more."}]
    assert third["core"]["changes"] == [{"kind": "fixed", "text": "And another."}]
    assert next_day["core"]["from"] == "demo-v0.2.2"


def test_the_same_deploy_recorded_again_adds_nothing(
    tmp_path: Path, config: Path, core: Repo
) -> None:
    path = tmp_path / "changelog.jsonl"
    _record(path, config, core, "demo-v0.2.0", core_since="demo-v0.1.0")
    before = path.read_bytes()
    assert _record(path, config, core, "demo-v0.2.0", core_since="demo-v0.1.0") is None
    assert path.read_bytes() == before


def test_a_new_client_commit_lists_the_changes_in_its_directory_only(
    tmp_path: Path, config: Path, core: Repo, client_repo: Repo
) -> None:
    path = tmp_path / "changelog.jsonl"
    first = client_repo.git("rev-parse", "HEAD")
    client = {"client_repo": client_repo.path, "client_path": "inbox"}
    _record(
        path, config, core, "demo-v0.2.0", core_since="demo-v0.1.0", client_commit=first, **client
    )
    client_repo.commit("feat: serve a terms page on the website", "site/terms.html")
    client_repo.commit("feat(inbox): answer event questions from event posts", "inbox/events.toml")
    client_repo.commit("docs(inbox): explain the eval runner", "inbox/README.md")
    head = client_repo.commit(
        "fix(inbox): promise a reply within a day (#110)", "inbox/client.toml"
    )
    # The tag is the same: only the client moved, so only it is listed.
    entry = _record(
        path, config, core, "demo-v0.2.0", core_since="demo-v0.2.0", client_commit=head, **client
    )
    assert isinstance(entry, dict)
    assert entry["core"] is None
    assert entry["client"]["from"] == first
    assert entry["client"]["to"] == head
    assert entry["client"]["changes"] == [
        {"kind": "fixed", "text": "Promise a reply within a day."},
        {"kind": "new", "text": "Answer event questions from event posts."},
    ]


def test_the_first_entry_lists_no_client_changes_without_a_commit_before_it(
    tmp_path: Path, config: Path, core: Repo, client_repo: Repo
) -> None:
    path = tmp_path / "changelog.jsonl"
    head = client_repo.git("rev-parse", "HEAD")
    entry = _record(
        path,
        config,
        core,
        "demo-v0.2.0",
        core_since="demo-v0.1.0",
        client_repo=client_repo.path,
        client_commit=head,
        client_since=head,
        client_path="inbox",
    )
    assert isinstance(entry, dict)
    assert entry["client"] is None
    assert entry["state"] == {"core": "demo-v0.2.0", "client": head}


def test_a_change_of_mode_alone_records_nothing(tmp_path: Path, config: Path, core: Repo) -> None:
    path = tmp_path / "changelog.jsonl"
    _record(path, config, core, "demo-v0.2.0", core_since="demo-v0.1.0")
    assert _record(path, config, core, "demo-v0.2.0", core_since="demo-v0.2.0") is None
    assert len(_entries(path)) == 1


def test_without_a_tag_before_it_the_first_entry_lists_nothing_and_says_so(
    tmp_path: Path, config: Path, core: Repo
) -> None:
    entry = _record(tmp_path / "changelog.jsonl", config, core, "demo-v0.1.0")
    assert isinstance(entry, dict)
    assert entry["core"]["from"] is None
    assert entry["core"]["changes"] == []
    assert entry["core"]["partial"] is True


def test_a_commit_before_that_is_missing_lists_nothing_rather_than_guess(
    tmp_path: Path, config: Path, core: Repo, client_repo: Repo
) -> None:
    head = client_repo.commit("feat(inbox): add a holiday notice", "inbox/knowledge.md")
    entry = _record(
        tmp_path / "changelog.jsonl",
        config,
        core,
        "demo-v0.2.0",
        core_since="demo-v0.1.0",
        client_repo=client_repo.path,
        client_commit=head,
        client_since="0123456789abcdef0123456789abcdef01234567",
        client_path="inbox",
    )
    assert isinstance(entry, dict)
    assert entry["client"]["partial"] is True
    assert entry["client"]["changes"] == []


def test_a_range_cut_short_by_a_shallow_history_lists_what_it_has_and_is_marked_partial(
    tmp_path: Path, config: Path, core: Repo, client_repo: Repo
) -> None:
    # As on the host: the commit before was fetched alone, the new one with
    # a little history, which does not reach back to it.
    since = client_repo.git("rev-parse", "HEAD")
    client_repo.commit("feat(inbox): add a holiday notice", "inbox/a.md")
    client_repo.commit("fix(inbox): correct the holiday dates", "inbox/b.md")
    head = client_repo.commit("feat(inbox): answer in a warmer voice", "inbox/c.md")
    shallow = Repo(tmp_path / "shallow")
    url = f"file://{client_repo.path}"
    shallow.git("fetch", "--quiet", "--depth", "1", url, since)
    shallow.git("fetch", "--quiet", "--depth", "2", url, head)
    entry = _record(
        tmp_path / "changelog.jsonl",
        config,
        core,
        "demo-v0.2.0",
        core_since="demo-v0.1.0",
        client_repo=shallow.path,
        client_commit=head,
        client_since=since,
        client_path="inbox",
    )
    assert isinstance(entry, dict)
    assert entry["client"]["partial"] is True
    assert entry["client"]["changes"] == [
        {"kind": "new", "text": "Answer in a warmer voice."},
        {"kind": "fixed", "text": "Correct the holiday dates."},
    ]


def test_going_back_to_an_earlier_tag_says_so(tmp_path: Path, config: Path, core: Repo) -> None:
    path = tmp_path / "changelog.jsonl"
    _record(path, config, core, "demo-v0.2.0", core_since="demo-v0.1.0")
    entry = _record(path, config, core, "demo-v0.1.0")
    assert isinstance(entry, dict)
    assert entry["core"]["earlier"] is True
    assert entry["core"]["changes"] == []
    assert entry["version"] == "2026.12.14.2"


def test_a_long_list_keeps_the_newest_and_counts_the_rest(
    tmp_path: Path, config: Path, core: Repo
) -> None:
    for number in range(changelog.MAX_CHANGES + 3):
        core.commit(f"fix: number {number}")
    core.tag("demo-v0.3.0")
    entry = _record(
        tmp_path / "changelog.jsonl", config, core, "demo-v0.3.0", core_since="demo-v0.2.0"
    )
    assert isinstance(entry, dict)
    assert len(entry["core"]["changes"]) == changelog.MAX_CHANGES
    assert entry["core"]["changes"][0]["text"] == f"Number {changelog.MAX_CHANGES + 2}."
    assert entry["core"]["more"] == 3


def test_a_repository_that_cannot_be_read_still_records_the_deploy(
    tmp_path: Path, config: Path
) -> None:
    gone = Repo(tmp_path / "gone")
    entry = _record(
        tmp_path / "changelog.jsonl", config, gone, "demo-v9.9.9", core_since="demo-v9.9.8"
    )
    assert isinstance(entry, dict)
    assert entry["core"]["unreadable"] is True
    assert entry["core"]["changes"] == []


def test_an_unknown_time_zone_dates_the_entry_in_utc(tmp_path: Path, core: Repo) -> None:
    other = tmp_path / "other.toml"
    other.write_text(CONFIG.replace("Asia/Ho_Chi_Minh", "Nowhere/Atlantis"), encoding="utf-8")
    entry = _record(
        tmp_path / "changelog.jsonl", other, core, "demo-v0.2.0", core_since="demo-v0.1.0"
    )
    assert isinstance(entry, dict)
    assert entry["version"] == "2026.12.13"


# --- the page --------------------------------------------------------------------


@pytest.fixture
def recorded(tmp_path: Path, config: Path, core: Repo, client_repo: Repo) -> Path:
    path = tmp_path / "changelog.jsonl"
    first = client_repo.git("rev-parse", "HEAD")
    client = {"client_repo": client_repo.path, "client_path": "inbox"}
    _record(
        path, config, core, "demo-v0.2.0", core_since="demo-v0.1.0", client_commit=first, **client
    )
    head = client_repo.commit("feat(inbox): answer <b>bold</b> & brave questions", "inbox/x.md")
    _record(
        path, config, core, "demo-v0.2.0", core_since="demo-v0.2.0", client_commit=head, **client
    )
    return path


def test_the_page_lists_entries_newest_first_with_the_clients_name_escaped(
    tmp_path: Path, config: Path, recorded: Path
) -> None:
    out = tmp_path / "page" / "changelog"
    changelog.write_page(recorded, config, out, None)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert page.index("2026.12.14.2") < page.index("2026.12.14<")
    assert "Rosa&#x27;s &lt;Club&gt; &amp; Co" in page
    assert "Answer &lt;b&gt;bold&lt;/b&gt; &amp; brave questions." in page
    assert "<b>bold</b>" not in page
    assert "14 December 2026" in page
    assert "Say the assistant is automated at the start." in page
    # Readable by the page server, which runs as another user.
    assert (out / "index.html").stat().st_mode & 0o777 == 0o644
    assert out.stat().st_mode & 0o777 == 0o755
    assert "{{" not in page


def test_without_a_page_toml_the_page_keeps_the_demos_own_look(
    tmp_path: Path, config: Path, recorded: Path
) -> None:
    out = tmp_path / "changelog"
    changelog.write_page(recorded, config, out, None)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert "prefers-color-scheme: dark" in page
    assert "<img" not in page
    assert "<link" not in page
    assert not list(out.glob("logo.*"))


def test_a_page_toml_gives_the_page_the_clients_colours_fonts_and_logo(
    tmp_path: Path, config: Path, recorded: Path
) -> None:
    (config.parent / "page.toml").write_text(LOOK, encoding="utf-8")
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "club-logo.png").write_bytes(PNG)
    out = tmp_path / "changelog"
    changelog.write_page(recorded, config, out, None)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert "--brand: #4f6a3d;" in page
    assert "--accent: #e4b158;" in page
    assert '--wordmark-font: "Fraunces", system-ui' in page
    assert (
        '<link rel="stylesheet" href="https://fonts.example.com/css2?family=Fraunces:wght@600&amp;display=swap">'
        in page
    )
    assert "prefers-color-scheme: dark" not in page
    assert '<img class="logo" src="logo.png" alt=""' in page
    assert (out / "logo.png").read_bytes() == PNG
    assert (out / "logo.png").stat().st_mode & 0o777 == 0o644
    assert 'href="https://www.example.org"' in page


def test_the_logo_the_agent_fetched_wins_and_is_named_by_its_content(
    tmp_path: Path, config: Path, recorded: Path
) -> None:
    (config.parent / "page.toml").write_text(LOOK, encoding="utf-8")
    fetched = tmp_path / "fetched-logo"
    fetched.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 16)
    out = tmp_path / "changelog"
    (out).mkdir()
    (out / "logo.png").write_bytes(PNG)
    changelog.write_page(recorded, config, out, fetched)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert 'src="logo.jpg"' in page
    assert (out / "logo.jpg").read_bytes() == fetched.read_bytes()
    # The logo from before is not left behind.
    assert not (out / "logo.png").exists()


@pytest.mark.parametrize(
    "content",
    [b"<svg onload=alert(1)>", b"GIF89a" + b"\x00" * 8, b""],
)
def test_a_logo_that_is_not_a_png_jpeg_or_webp_is_left_out(
    tmp_path: Path, config: Path, recorded: Path, content: bytes
) -> None:
    (config.parent / "page.toml").write_text(LOOK, encoding="utf-8")
    fetched = tmp_path / "fetched-logo"
    fetched.write_bytes(content)
    out = tmp_path / "changelog"
    changelog.write_page(recorded, config, out, fetched)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert "<img" not in page
    assert not list(out.glob("logo.*"))


def test_a_logo_over_the_size_limit_is_left_out(
    tmp_path: Path, config: Path, recorded: Path
) -> None:
    fetched = tmp_path / "fetched-logo"
    fetched.write_bytes(PNG + b"\x00" * changelog.client_info.MAX_LOGO_BYTES)
    out = tmp_path / "changelog"
    changelog.write_page(recorded, config, out, fetched)
    assert "<img" not in (out / "index.html").read_text(encoding="utf-8")


def test_a_missing_logo_leaves_the_page_without_one(
    tmp_path: Path, config: Path, recorded: Path
) -> None:
    (config.parent / "page.toml").write_text(LOOK, encoding="utf-8")
    out = tmp_path / "changelog"
    changelog.write_page(recorded, config, out, tmp_path / "no-such-logo")
    assert "<img" not in (out / "index.html").read_text(encoding="utf-8")


def test_the_page_says_when_nothing_was_deployed_yet(tmp_path: Path, config: Path) -> None:
    out = tmp_path / "changelog"
    changelog.write_page(tmp_path / "none.jsonl", config, out, None)
    assert "Nothing has been deployed yet" in (out / "index.html").read_text(encoding="utf-8")


def test_the_page_explains_partial_unreadable_and_earlier_sections(
    tmp_path: Path, config: Path, core: Repo
) -> None:
    path = tmp_path / "changelog.jsonl"
    _record(path, config, core, "demo-v0.1.0")
    _record(path, config, core, "demo-v0.2.0")
    _record(path, config, core, "demo-v0.1.0")
    out = tmp_path / "changelog"
    changelog.write_page(path, config, out, None)
    page = (out / "index.html").read_text(encoding="utf-8")
    assert "Earlier changes are not listed." in page
    assert "Went back to an earlier version." in page


def test_the_command_line_records_and_writes_the_page_in_isolated_mode(
    tmp_path: Path, config: Path, core: Repo
) -> None:
    path = tmp_path / "changelog.jsonl"
    record = [
        sys.executable,
        "-I",
        str(DEMO / "changelog.py"),
        "record",
        str(path),
        "--config",
        str(config),
        "--core-repo",
        str(core.path),
        "--core-tag",
        "demo-v0.2.0",
        "--core-since",
        "demo-v0.1.0",
    ]
    result = subprocess.run(record, capture_output=True, text=True, check=False)  # noqa: S603
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("recorded ")
    again = subprocess.run(record, capture_output=True, text=True, check=False)  # noqa: S603
    assert again.returncode == 0
    assert again.stdout.startswith("nothing new")
    out = tmp_path / "changelog"
    page = [
        sys.executable,
        "-I",
        str(DEMO / "changelog.py"),
        "page",
        str(path),
        str(config),
        str(out),
    ]
    result = subprocess.run(page, capture_output=True, text=True, check=False)  # noqa: S603
    assert result.returncode == 0, result.stderr
    assert (out / "index.html").is_file()
    bad = subprocess.run(  # noqa: S603
        [sys.executable, "-I", str(DEMO / "changelog.py"), "page"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode == 2
