"""The ``[knowledge]`` section of a client configuration."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

from inbox_core.config import (
    ClientConfig,
    ConfigError,
    KnowledgePolicy,
    KnowledgeSource,
    load_config,
)

BASE = """
[organisation]
name = "Made-up Org"
summary = "a made-up organisation"

[triage]
confidence_threshold = 0.6
fallback_category = "other"
languages = { en = "English" }

[[triage.categories]]
name = "faq"
auto_answer = true
description = "a general question"

[[triage.categories]]
name = "other"
description = "anything else"
"""

APPROVED = """
[knowledge]
phone_regions = ["VN", "US"]
allow = ["hello@example.org"]

[[knowledge.sources]]
id = "site"
type = "website"
url = "https://www.example.org"
include = ["/*"]
exclude = ["/careers/*"]
exclude_sections = ["(?i)donat"]

[[knowledge.sources]]
id = "public-docs"
type = "google_drive"
folder = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz?usp=sharing"
exclude = ["Internal FAQ and Onboarding"]
link_to_source = false

[[knowledge.sources]]
id = "answers"
type = "markdown"
path = "knowledge/answers.md"
"""


def parse(extra: str) -> ClientConfig:
    return ClientConfig.from_mapping(tomllib.loads(BASE + extra), "client.toml")


def problems(extra: str) -> str:
    with pytest.raises(ConfigError) as caught:
        parse(extra)
    return str(caught.value)


class TestTheApprovedShape:
    def test_it_loads_with_the_documented_defaults(self) -> None:
        knowledge = parse(APPROVED).knowledge
        site, docs, answers = knowledge.sources
        assert site == KnowledgeSource(
            id="site",
            type="website",
            url="https://www.example.org",
            include=("/*",),
            exclude=("/careers/*",),
            exclude_sections=("(?i)donat",),
        )
        assert site.links_to_source is True
        assert docs.folder_id == "1AbCdEfGhIjKlMnOpQrStUvWxYz"
        assert docs.links_to_source is False
        assert answers.path == "knowledge/answers.md"
        assert knowledge.phone_regions == ("VN", "US")
        assert knowledge.allow == ("hello@example.org",)
        assert knowledge.enabled

    def test_a_bare_folder_id_is_accepted(self) -> None:
        source = KnowledgeSource(id="docs", type="google_drive", folder="1AbCdEfGhIjKlMnOpQrSt")
        assert source.folder_id == "1AbCdEfGhIjKlMnOpQrSt"

    def test_the_section_is_optional_and_off_by_default(self) -> None:
        knowledge = parse("").knowledge
        assert knowledge == KnowledgePolicy()
        assert not knowledge.enabled
        assert knowledge.phone_regions == ("US",)
        assert knowledge.min_score is None

    def test_a_file_loads(self, tmp_path: Path) -> None:
        path = tmp_path / "client.toml"
        path.write_text(BASE + APPROVED, encoding="utf-8")
        assert len(load_config(path).knowledge.sources) == 3


class TestTheMinimumRetrievalScore:
    """``knowledge.min_score``: how well a passage must match before an answer may use it."""

    @pytest.mark.parametrize(("written", "read"), [("5", 5.0), ("2.5", 2.5), ("0", 0.0)])
    def test_it_is_read_as_a_number(self, written: str, read: float) -> None:
        knowledge = parse(f"[knowledge]\nmin_score = {written}").knowledge
        assert knowledge.min_score == read
        assert isinstance(knowledge.min_score, float)

    def test_it_needs_no_sources(self) -> None:
        knowledge = parse("[knowledge]\nmin_score = 5").knowledge
        assert not knowledge.enabled

    @pytest.mark.parametrize("written", ["-1", "'5'", "true", "nan", "inf"])
    def test_anything_but_a_finite_non_negative_number_is_refused(self, written: str) -> None:
        assert "knowledge.min_score must be a number of at least 0" in problems(
            f"[knowledge]\nmin_score = {written}"
        )

    def test_it_is_refused_in_python_too(self) -> None:
        with pytest.raises(ConfigError, match=r"knowledge\.min_score"):
            KnowledgePolicy(min_score=-0.5)


class TestValidation:
    @pytest.mark.parametrize(
        ("extra", "expected"),
        [
            ("[knowledge]\nsources = 'x'", "knowledge.sources must be a list of tables"),
            ("[knowledge]\nnope = 1", "knowledge: unknown key 'nope'"),
            (
                "[[knowledge.sources]]\nid = 'Site!'\ntype = 'website'\nurl = 'https://example.org'",
                "knowledge source id 'Site!' must start with a lower-case letter",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'rss'",
                "knowledge source 'x': unknown type 'rss'; expected one of website, "
                "google_drive, markdown",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'website'",
                "knowledge source 'x': url must be an absolute https URL",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'website'\nurl = 'http://example.org'",
                "knowledge source 'x': url must be an absolute https URL",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'google_drive'\nfolder = 'nope'",
                "knowledge source 'x': folder must be a Google Drive folder link or id",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'markdown'",
                "knowledge source 'x': path must name a file relative to the configuration",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'markdown'\npath = '/etc/answers.md'",
                "knowledge source 'x': path must name a file relative to the configuration",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'markdown'\npath = '../answers.md'",
                "knowledge source 'x': path must name a file relative to the configuration",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'markdown'\npath = 'a.md'\n"
                "url = 'https://example.org'",
                "knowledge.sources[0] (markdown): unknown key 'url'",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'website'\nurl = 'https://example.org'\n"
                "exclude_sections = ['(']",
                "knowledge source 'x': exclude_sections pattern 1 is not a valid regular",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'website'\nurl = 'https://example.org'\n"
                "exclude = [1]",
                "knowledge.sources[0].exclude must be a list of strings",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'website'\nurl = 'https://example.org'\n"
                "max_pages = 10",
                "knowledge.sources[0] (website): unknown key 'max_pages'",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'website'\nurl = 'https://example.org'\n"
                "link_to_source = 'yes'",
                "knowledge source 'x': link_to_source must be true or false",
            ),
            (
                "[[knowledge.sources]]\nid = 'x'\ntype = 'markdown'\npath = 'a.md'\n"
                "[[knowledge.sources]]\nid = 'x'\ntype = 'markdown'\npath = 'b.md'",
                "duplicate knowledge source id 'x'",
            ),
            ("[knowledge]\nphone_regions = ['vn']", "knowledge.phone_regions"),
            ("[knowledge]\ndeny = ['[']", "knowledge.deny pattern 1 is not a valid regular"),
            ("[knowledge]\nallow = ['']", "knowledge.allow entries must be non-empty strings"),
        ],
    )
    def test_it_reports_the_problem(self, extra: str, expected: str) -> None:
        assert expected in problems(extra)

    def test_every_problem_is_reported_at_once(self) -> None:
        found = problems(
            "[[knowledge.sources]]\nid = 'a'\ntype = 'website'\n"
            "[[knowledge.sources]]\nid = 'b'\ntype = 'google_drive'\n"
        )
        assert "'a': url" in found
        assert "'b': folder" in found

    def test_a_problem_never_quotes_a_deny_pattern(self) -> None:
        # A deny pattern may be the very value a client is trying to keep out.
        assert "do-not-print-me" not in problems("[knowledge]\ndeny = ['do-not-print-me(']")

    def test_options_of_another_type_are_refused_in_python(self) -> None:
        with pytest.raises(ConfigError, match="folder does not apply to a website source"):
            KnowledgeSource(
                id="x", type="website", url="https://example.org", folder="1AbCdEfGhIjKlMn"
            )


def make(**values: Any) -> KnowledgeSource:
    return KnowledgeSource(**values)


def test_the_type_decides_the_defaults() -> None:
    website = make(id="w", type="website", url="https://example.org", link_to_source=False)
    assert website.links_to_source is False
    drive = make(id="d", type="google_drive", folder="1AbCdEfGhIjKlMn")
    assert drive.links_to_source is False


INSTAGRAM = """
[[knowledge.sources]]
id = "posts"
type = "instagram"
account_id = "17841400000000001"
"""


class TestInstagram:
    def test_it_loads_with_safe_defaults(self) -> None:
        (source,) = parse(INSTAGRAM).knowledge.sources
        assert source == KnowledgeSource(
            id="posts", type="instagram", account_id="17841400000000001"
        )
        assert (source.max_posts, source.model, source.general_posts) == (50, "", "skip")
        assert (source.past_events, source.date_order, source.keep_words) == ("keep", "dmy", ())
        assert source.links_to_source is False

    def test_every_option_is_read(self) -> None:
        (source,) = parse(
            INSTAGRAM + "max_posts = 20\nmodel = 'openrouter/google/gemini-3.5-flash-lite'\n"
            "general_posts = 'keep'\npast_events = 'skip'\ndate_order = 'mdy'\n"
            "keep_words = ['Riverside Hall', 'Da Nang']\ninclude = ['/p/*']\n"
            "exclude = ['/p/Old/']\nlink_to_source = true\n"
        ).knowledge.sources
        assert source.max_posts == 20
        assert source.model == "openrouter/google/gemini-3.5-flash-lite"
        assert (source.general_posts, source.past_events, source.date_order) == (
            "keep",
            "skip",
            "mdy",
        )
        assert source.keep_words == ("Riverside Hall", "Da Nang")
        assert (source.include, source.exclude) == (("/p/*",), ("/p/Old/",))
        assert source.links_to_source is True

    @pytest.mark.parametrize(
        ("extra", "expected"),
        [
            ("", "account_id must be the Instagram account's numeric id"),
            ("account_id = 'vietnam.hearts'", "account_id must be the Instagram account's numeric"),
            (
                "account_id = 17841400000000001",
                "account_id must be the Instagram account's numeric",
            ),
            ("account_id = '1784140000'\nmax_posts = 0", "max_posts must be a whole number from 1"),
            (
                "account_id = '1784140000'\nmax_posts = 101",
                "max_posts must be a whole number from 1",
            ),
            ("account_id = '1784140000'\nmax_posts = true", "max_posts must be a whole number"),
            ("account_id = '1784140000'\nmodel = ' gpt '", "model must be a LiteLLM model name"),
            ("account_id = '1784140000'\nmodel = 3", "model must be a LiteLLM model name"),
            ("account_id = '1784140000'\ngeneral_posts = 'all'", "general_posts must be one of"),
            ("account_id = '1784140000'\npast_events = 'drop'", "past_events must be one of"),
            ("account_id = '1784140000'\ndate_order = 'ymd'", "date_order must be one of dmy, mdy"),
            (
                "account_id = '1784140000'\nkeep_words = ['']",
                "keep_words must be a list of non-empty",
            ),
            ("account_id = '1784140000'\nkeep_words = [1]", "keep_words must be a list of strings"),
            ("account_id = '1784140000'\nurl = 'https://x.org'", "(instagram): unknown key 'url'"),
            (
                "account_id = '1784140000'\nexclude_sections = ['x']",
                "(instagram): unknown key 'exclude_sections'",
            ),
        ],
    )
    def test_it_reports_the_problem(self, extra: str, expected: str) -> None:
        body = "[[knowledge.sources]]\nid = 'posts'\ntype = 'instagram'\n" + extra
        assert expected in problems(body)

    def test_its_options_do_not_apply_to_other_types(self) -> None:
        with pytest.raises(ConfigError, match="account_id does not apply to a website source"):
            KnowledgeSource(id="x", type="website", url="https://example.org", account_id="12345")
        with pytest.raises(ConfigError, match="keep_words does not apply to a markdown source"):
            KnowledgeSource(id="x", type="markdown", path="a.md", keep_words=("x",))
