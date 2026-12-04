"""The source adapters, on recorded responses: no network."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from inbox_core.config import KnowledgeSource
from inbox_core.knowledge.sources import (
    USER_AGENT,
    Fetcher,
    GoogleDriveSource,
    MarkdownSource,
    WebsiteSource,
    make_client,
    make_sources,
    page_markdown,
)
from inbox_core.knowledge.sync import SourceError, split_sections
from tests.knowledge.recorded import (
    FAQ_ID,
    FIXTURES,
    FOLDER_ID,
    GUIDE_ID,
    SITE,
    Recorded,
    drive_public_routes,
    fixture,
    merged,
    site_routes,
)


def no_sleep(_: float) -> None:
    return None


def website(**options: object) -> KnowledgeSource:
    return KnowledgeSource(id="site", type="website", url=SITE, **options)  # type: ignore[arg-type]


def drive(**options: object) -> KnowledgeSource:
    return KnowledgeSource(id="docs", type="google_drive", folder=FOLDER_ID, **options)  # type: ignore[arg-type]


class TestWebsite:
    def read(self, recorded: Recorded, source: KnowledgeSource | None = None) -> object:
        return WebsiteSource(source or website(), recorded.client(), sleep=no_sleep).read()

    def test_it_reads_the_sitemap_pages_robots_allows_on_the_site(self) -> None:
        recorded = Recorded(site_routes())
        read = WebsiteSource(website(), recorded.client(), sleep=no_sleep).read()
        assert read.read == 3
        assert [s.what for s in read.skipped] == ["/private/notes/"]
        assert read.skipped[0].reason == "disallowed by robots.txt"
        assert f"{SITE}/private/notes/" not in recorded.urls
        assert not any("elsewhere.example" in url for url in recorded.urls)
        # The fragment URL is the same page and is fetched once.
        assert recorded.urls.count(f"{SITE}/about-us/") == 1

    def test_entries_come_from_main_only_with_faq_questions_as_headings(self) -> None:
        read = WebsiteSource(website(), Recorded(site_routes()).client(), sleep=no_sleep).read()
        titles = [e.title for e in read.entries]
        assert "Do parents need to stay during class?" in titles
        assert "Học tiếng Anh" in titles
        text = "\n".join(e.text for e in read.entries)
        assert "Footer text" not in text
        assert "window.track" not in text
        assert "https://library.example.org/" not in text
        question = next(e for e in read.entries if e.title == "Is there a cost?")
        assert question.text == "No. Every class and every book loan is free of charge."
        assert question.url == f"{SITE}/about-us/"
        assert "Common questions" in question.keywords
        intro = read.entries[0]
        assert intro.title == "Harbourlight Learning Circle"
        assert intro.url == f"{SITE}/"

    def test_include_exclude_and_section_rules_apply(self) -> None:
        source = website(
            include=("/", "/about-us/*", "/careers/"),
            exclude=("/careers/*",),
            exclude_sections=("(?i)donation",),
            link_to_source=False,
        )
        recorded = Recorded(site_routes())
        read = WebsiteSource(source, recorded.client(), sleep=no_sleep).read()
        reasons = {s.what: s.reason for s in read.skipped}
        assert reasons["/careers/"] == "excluded"
        assert reasons["/private/notes/"] == "not included"
        assert f"{SITE}/careers/" not in recorded.urls
        excluded = [s.what for s in read.skipped if s.reason == "excluded section"]
        assert excluded
        assert all(what.startswith(f"{SITE}/about-us/ section ") for what in excluded)
        assert all(e.url is None for e in read.entries)
        assert all("bank" not in e.text.lower() for e in read.entries)

    def test_a_site_under_a_path_keeps_to_that_path(self) -> None:
        source = KnowledgeSource(id="site", type="website", url=f"{SITE}/about-us")
        recorded = Recorded(site_routes())
        read = WebsiteSource(source, recorded.client(), sleep=no_sleep).read()
        assert read.read == 1
        assert f"{SITE}/" not in recorded.urls

    def test_too_many_pages_stops_the_sync(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("inbox_core.knowledge.sources.MAX_DOCUMENTS", 2)
        with pytest.raises(SourceError, match="more than the 2 a source may read"):
            WebsiteSource(website(), Recorded(site_routes()).client(), sleep=no_sleep).read()

    def test_without_robots_txt_it_falls_back_to_the_default_sitemap(self) -> None:
        routes = site_routes()
        del routes[f"{SITE}/robots.txt"]
        read = WebsiteSource(website(), Recorded(routes).client(), sleep=no_sleep).read()
        # Nothing is disallowed without robots.txt; a listed page that is
        # gone is left out, so its entries disappear.
        assert read.read == 3
        assert {(s.what, s.reason) for s in read.skipped} == {("/private/notes/", "page not found")}

    def test_a_sitemap_index_is_followed(self) -> None:
        routes = site_routes()
        routes[f"{SITE}/robots.txt"] = (
            200,
            b"User-agent: *\nSitemap: " + SITE.encode() + b"/index.xml",
        )
        routes[f"{SITE}/index.xml"] = (
            200,
            b'<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/'
            b'sitemap/0.9"><sitemap><loc>' + SITE.encode() + b"/sitemap.xml</loc></sitemap>"
            b"<sitemap><loc>https://elsewhere.example/sitemap.xml</loc></sitemap></sitemapindex>",
        )
        recorded = Recorded(routes)
        read = WebsiteSource(website(), recorded.client(), sleep=no_sleep).read()
        assert read.read == 3
        assert f"{SITE}/sitemap.xml" in recorded.urls
        assert not any("elsewhere.example" in url for url in recorded.urls)

    def test_a_missing_sitemap_fails_the_sync(self) -> None:
        routes = site_routes()
        del routes[f"{SITE}/sitemap.xml"]
        with pytest.raises(SourceError, match="'site': the sitemap answered HTTP 404"):
            WebsiteSource(website(), Recorded(routes).client(), sleep=no_sleep).read()

    def test_words_in_separate_elements_of_a_heading_stay_apart(self) -> None:
        _, markdown = page_markdown(
            b"<main><h2>Ch\xe1\xbb\x8dn y\xc3\xaau<span>Choose love</span></h2><p>Body text.</p>"
            b"<details><summary><b>Is it</b><i>free?</i></summary><p>Yes.</p></details></main>"
        )
        assert "## Chọn yêu Choose love" in markdown
        assert "### Is it free?" in markdown

    def test_faq_questions_are_siblings_not_nested_under_each_other(self) -> None:
        # Each question sits under the section heading, so excluding one
        # question must not drop the questions after it.
        _, markdown = page_markdown(
            b"<main><h2>Common questions</h2>"
            b"<details><summary>What is it?</summary><p>A reading club.</p></details>"
            b"<details><summary>Where is it?</summary><p>At the library.</p></details>"
            b"<details><summary>Who runs it?</summary><p>Volunteers.</p></details></main>"
        )
        sections = split_sections(markdown)
        assert [s.path for s in sections] == [
            ("Common questions", "What is it?"),
            ("Common questions", "Where is it?"),
            ("Common questions", "Who runs it?"),
        ]

    def test_a_page_title_falls_back_to_the_first_heading(self) -> None:
        title, markdown = page_markdown(
            b"<body><h1>Only a heading</h1><p>Some body text.</p></body>"
        )
        assert title == "Only a heading"
        assert "Some body text." in markdown


class TestFetcher:
    def test_it_retries_a_server_error_with_backoff_then_succeeds(self) -> None:
        recorded = Recorded({"https://a.example/": [(503, b""), (429, b""), (200, b"ok")]})
        waits: list[float] = []
        fetch = Fetcher(recorded.client(), "site", sleep=waits.append)
        assert fetch.get("https://a.example/", "the page").text == "ok"
        assert waits == [1.0, 2.0]

    def test_it_gives_up_after_the_last_attempt(self) -> None:
        recorded = Recorded({"https://a.example/": (503, b"")})
        fetch = Fetcher(recorded.client(), "site", sleep=no_sleep)
        with pytest.raises(SourceError, match="'site': the page answered HTTP 503"):
            fetch.get("https://a.example/", "the page")
        assert len(recorded.requests) == 3

    def test_a_dropped_connection_is_retried_then_reported_without_the_url(self) -> None:
        def refuse(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        client = httpx.Client(transport=httpx.MockTransport(refuse))
        fetch = Fetcher(client, "docs", sleep=no_sleep)
        with pytest.raises(SourceError) as caught:
            fetch.get("https://a.example/secret-path", "the folder listing")
        assert "ConnectError" in str(caught.value)
        assert "secret-path" not in str(caught.value)

    def test_a_response_that_is_too_large_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("inbox_core.knowledge.sources.MAX_RESPONSE_BYTES", 4)
        recorded = Recorded({"https://a.example/": (200, b"12345")})
        with pytest.raises(SourceError, match="larger than"):
            Fetcher(recorded.client(), "site", sleep=no_sleep).get("https://a.example/", "x")

    def test_the_client_introduces_itself(self) -> None:
        with make_client() as client:
            assert client.headers["User-Agent"] == USER_AGENT
            assert client.follow_redirects


class TestGoogleDrivePublic:
    def test_it_lists_the_folder_and_exports_only_allowed_google_docs(self) -> None:
        recorded = Recorded(drive_public_routes())
        source = drive(exclude=("internal faq and onboarding",))
        read = GoogleDriveSource(source, recorded.client(), sleep=no_sleep).read()
        assert read.read == 1
        assert {(s.what, s.reason) for s in read.skipped} == {
            ("Internal FAQ and Onboarding", "excluded"),
            ("Term calendar.pdf", "not a Google Doc"),
        }
        # The excluded document is never downloaded.
        assert not any(FAQ_ID in url for url in recorded.urls)
        titles = [e.title for e in read.entries]
        assert titles == ["🏫 About the Programme", "📆 Signing Up", "Before class", "After class"]
        signing_up = read.entries[1]
        assert "docs.google.com/forms" not in signing_up.text
        assert signing_up.url is None
        assert all("base64" not in e.text for e in read.entries)
        after = read.entries[3]
        assert after.keywords == ("CLASSROOM BASICS - Your #1 Job", "Volunteer Guide & Resources")

    def test_a_link_to_the_document_when_asked(self) -> None:
        source = drive(exclude=("Internal*",), link_to_source=True)
        read = GoogleDriveSource(source, Recorded(drive_public_routes()).client()).read()
        assert {e.url for e in read.entries} == {
            f"https://docs.google.com/document/d/{GUIDE_ID}/edit"
        }

    def test_include_limits_the_documents(self) -> None:
        read = GoogleDriveSource(
            drive(include=("Volunteer Guide*",)), Recorded(drive_public_routes()).client()
        ).read()
        assert {s.reason for s in read.skipped} == {"not included"}

    def test_too_many_documents_stops_the_sync(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("inbox_core.knowledge.sources.MAX_DOCUMENTS", 1)
        with pytest.raises(SourceError, match="more than the 1 a source may read"):
            GoogleDriveSource(drive(), Recorded(drive_public_routes()).client()).read()

    def test_a_document_that_cannot_be_exported_fails_the_sync(self) -> None:
        routes = drive_public_routes()
        routes[f"https://docs.google.com/document/d/{GUIDE_ID}/export?format=md"] = (403, b"")
        with pytest.raises(SourceError, match="document 'Volunteer Guide & Resources' answered"):
            GoogleDriveSource(
                drive(exclude=("Internal*",)), Recorded(routes).client(), sleep=no_sleep
            ).read()


class TestGoogleDriveWithKey:
    KEY = "fake-key-for-tests"

    def routes(self) -> dict[str, object]:
        listing = (
            "https://www.googleapis.com/drive/v3/files?q=%27"
            + FOLDER_ID
            + "%27+in+parents+and+trashed+%3D+false&fields=nextPageToken%2Cfiles%28id%2Cname"
            "%2CmimeType%29&pageSize=100&orderBy=name&supportsAllDrives=true"
            "&includeItemsFromAllDrives=true"
        )
        return {
            listing: (200, fixture("drive/api-list-page1.json")),
            listing + "&pageToken=page-2": (200, fixture("drive/api-list-page2.json")),
            f"https://www.googleapis.com/drive/v3/files/{GUIDE_ID}/export?mimeType=text/markdown": (
                200,
                fixture("drive/guide.md"),
            ),
        }

    def test_it_pages_through_the_api_and_sends_the_key_only_in_a_header(self) -> None:
        recorded = Recorded(self.routes())  # type: ignore[arg-type]
        source = drive(exclude=("Internal FAQ and Onboarding",))
        read = GoogleDriveSource(source, recorded.client(), api_key=self.KEY).read()
        assert read.read == 1
        assert len(read.entries) == 4
        assert all(self.KEY not in url for url in recorded.urls)
        assert all(r.headers["X-Goog-Api-Key"] == self.KEY for r in recorded.requests)
        assert not any(FAQ_ID in url for url in recorded.urls)

    def test_an_excluded_name_matches_despite_case_and_spacing(self) -> None:
        routes = self.routes()
        page2 = next(k for k in routes if k.endswith("&pageToken=page-2"))
        routes[page2] = (
            200,
            fixture("drive/api-list-page2.json").replace(
                b'"Internal FAQ and Onboarding"', b'" internal  FAQ and\\tonboarding "'
            ),
        )
        recorded = Recorded(routes)  # type: ignore[arg-type]
        source = drive(exclude=("Internal FAQ and Onboarding",))
        read = GoogleDriveSource(source, recorded.client(), api_key=self.KEY).read()
        assert ("internal FAQ and onboarding", "excluded") in {
            (s.what, s.reason) for s in read.skipped
        }
        assert not any(FAQ_ID in url for url in recorded.urls)

    def test_an_api_error_names_no_key(self) -> None:
        recorded = Recorded({})
        with pytest.raises(SourceError) as caught:
            GoogleDriveSource(drive(), recorded.client(), api_key=self.KEY, sleep=no_sleep).read()
        assert "the folder listing answered HTTP 404" in str(caught.value)
        assert self.KEY not in str(caught.value)


class TestMarkdown:
    def test_it_reads_the_hand_written_file(self) -> None:
        source = KnowledgeSource(id="answers", type="markdown", path="answers.md")
        read = MarkdownSource(source, FIXTURES).read()
        assert [e.id for e in read.entries] == ["HLC-01", "HLC-02"]

    def test_a_missing_or_broken_file_fails_the_sync(self, tmp_path: Path) -> None:
        source = KnowledgeSource(id="answers", type="markdown", path="answers.md")
        with pytest.raises(SourceError, match=r"no file at answers\.md"):
            MarkdownSource(source, tmp_path).read()
        (tmp_path / "answers.md").write_text("no entries here", encoding="utf-8")
        with pytest.raises(SourceError, match="no entries"):
            MarkdownSource(source, tmp_path).read()


def test_make_sources_builds_one_adapter_per_source_in_order() -> None:
    configs = [
        website(),
        drive(),
        KnowledgeSource(id="answers", type="markdown", path="answers.md"),
    ]
    with make_client() as client:
        made = make_sources(configs, base=FIXTURES, client=client)
    assert [type(source).__name__ for source in made] == [
        "WebsiteSource",
        "GoogleDriveSource",
        "MarkdownSource",
    ]
    assert [source.config.id for source in made] == ["site", "docs", "answers"]


def test_merged_tables_combine() -> None:
    assert set(merged(site_routes(), drive_public_routes())) >= set(site_routes())
