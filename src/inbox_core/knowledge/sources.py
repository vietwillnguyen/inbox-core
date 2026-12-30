"""The source adapters: a website, a link-shared Google Drive folder, a hand-written file.

The fourth, an Instagram account's own posts, is in :mod:`inbox_core.knowledge.instagram`.

Each adapter implements :class:`inbox_core.knowledge.sync.Source`. The two
that fetch need the ``knowledge-sync`` extra (``httpx``, ``markitdown``,
``beautifulsoup4``) and take an :class:`httpx.Client`, so tests run them on
recorded responses with no network.

- :class:`WebsiteSource` reads the pages a site's sitemap lists (found through
  ``robots.txt``, else at ``/sitemap.xml``), keeps those under the configured
  URL that ``robots.txt`` allows, takes each page's ``<main>`` element, turns
  FAQ ``<summary>`` questions into headings and converts it with MarkItDown.
- :class:`GoogleDriveSource` lists a link-shared folder and exports each
  Google Doc as Markdown, which Google converts itself. With an API key it
  uses the Drive API v3 (the key goes in a header, never a URL); without
  one it reads the folder's public embedded view and the Docs' public export
  links. Documents ``exclude`` names are never downloaded.
- :class:`MarkdownSource` reads a hand-written ``## <id> <title>`` file.

Requests time out, are retried with backoff on a dropped connection, 429 or
5xx, and fail the sync after the last attempt with a :class:`SourceError`
naming the source and the status, never the content.
"""

from __future__ import annotations

import fnmatch
import io
import re
import time
import warnings
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from bs4 import BeautifulSoup, Tag, XMLParsedAsHTMLWarning
from markitdown import MarkItDown, StreamInfo
from protego import Protego

from inbox_core import __version__
from inbox_core.config import KnowledgeSource
from inbox_core.knowledge import load_markdown_knowledge
from inbox_core.knowledge.sync import (
    Document,
    Skipped,
    SourceError,
    SourceRead,
    document_entries,
)

if TYPE_CHECKING:
    from inbox_core.knowledge.instagram import InstagramSource

__all__ = [
    "DRIVE_API_KEY_VARIABLE",
    "MAX_DOCUMENTS",
    "MAX_RESPONSE_BYTES",
    "USER_AGENT",
    "Fetcher",
    "GoogleDriveSource",
    "MarkdownSource",
    "WebsiteSource",
    "make_client",
    "make_sources",
    "page_markdown",
]

USER_AGENT = (
    f"inbox-core-knowledge-sync/{__version__} (+https://github.com/vietwillnguyen/inbox-core)"
)
"""How the sync introduces itself to the sites it reads."""

DRIVE_API_KEY_VARIABLE = "GOOGLE_DRIVE_API_KEY"
"""The environment variable the command line reads a Drive API key from."""

MAX_DOCUMENTS = 50
"""The most pages or documents one source reads; more fails the sync rather than truncating it."""

MAX_RESPONSE_BYTES = 25 * 1024 * 1024
"""The largest page or export read; a Google Doc with images exports at several MB."""

_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
_DOC_MIME = "application/vnd.google-apps.document"
_DRIVE_API = "https://www.googleapis.com/drive/v3/files"


def make_client(timeout: float = 20.0) -> httpx.Client:
    """An HTTP client with the sync's user agent, timeout and redirect handling."""
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )


@dataclass
class Fetcher:
    """GETs with retries and backoff, raising :class:`SourceError` on failure."""

    client: httpx.Client
    source_id: str
    attempts: int = 3
    backoff: float = 1.0
    sleep: Callable[[float], None] = time.sleep
    explain: Callable[[httpx.Response], str | None] | None = None
    """Why a refused request was refused, from its response, safe to report."""
    follow_redirects: bool | None = None
    """False to hand back a redirect as it is; None keeps the client's own setting."""

    def get(self, url: str, what: str, *, headers: dict[str, str] | None = None) -> httpx.Response:
        """The response for ``url``. ``what`` names it in an error instead of the URL."""
        response = self._get(url, what, headers=headers, gone_ok=False)
        if response is None:  # pragma: no cover - only with gone_ok
            raise SourceError(f"source {self.source_id!r}: {what} is gone")
        return response

    def get_if_present(self, url: str, what: str) -> httpx.Response | None:
        """Like :meth:`get`, but None for a page that answers 404 or 410."""
        return self._get(url, what, headers=None, gone_ok=True)

    def _get(
        self, url: str, what: str, *, headers: dict[str, str] | None, gone_ok: bool
    ) -> httpx.Response | None:
        for attempt in range(1, self.attempts + 1):
            last = attempt == self.attempts
            try:
                response = self.client.get(
                    url,
                    headers=headers,
                    follow_redirects=(
                        httpx.USE_CLIENT_DEFAULT
                        if self.follow_redirects is None
                        else self.follow_redirects
                    ),
                )
            except httpx.TransportError as exc:
                if last:
                    raise SourceError(
                        f"source {self.source_id!r}: {what} could not be fetched "
                        f"({type(exc).__name__})"
                    ) from None
            else:
                if response.status_code in _RETRY_STATUS and not last:
                    pass
                elif gone_ok and response.status_code in (404, 410):
                    return None
                elif response.status_code >= 400:
                    reason = self.explain(response) if self.explain else None
                    raise SourceError(
                        f"source {self.source_id!r}: {what} answered HTTP {response.status_code}"
                        + (f": {reason}" if reason else "")
                    )
                elif len(response.content) > MAX_RESPONSE_BYTES:
                    raise SourceError(
                        f"source {self.source_id!r}: {what} is larger than "
                        f"{MAX_RESPONSE_BYTES // (1024 * 1024)} MB"
                    )
                else:
                    return response
            self.sleep(self.backoff * 2 ** (attempt - 1))
        raise AssertionError("unreachable")  # pragma: no cover


def _matches(value: str, patterns: Sequence[str], *, ignore_case: bool = False) -> bool:
    if ignore_case:
        return any(fnmatch.fnmatchcase(value.casefold(), p.casefold()) for p in patterns)
    return any(fnmatch.fnmatchcase(value, pattern) for pattern in patterns)


def _filter_reason(value: str, source: KnowledgeSource, *, ignore_case: bool = False) -> str | None:
    if source.include and not _matches(value, source.include, ignore_case=ignore_case):
        return "not included"
    if _matches(value, source.exclude, ignore_case=ignore_case):
        return "excluded"
    return None


def _soup(markup: str | bytes) -> BeautifulSoup:
    return BeautifulSoup(markup, "html.parser")


def _sitemap_soup(markup: bytes) -> BeautifulSoup:
    # A sitemap is XML. The standard library's HTML parser reads its few tags
    # well, never expands entities, and needs no XML parser dependency.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        return _soup(markup)


_HEADING_TAG = re.compile(r"^h[1-6]$")
_DROPPED_TAGS = ("script", "style", "noscript", "template", "nav", "header", "footer", "form")


def page_markdown(html: str | bytes, converter: MarkItDown | None = None) -> tuple[str, str]:
    """A page's title and the Markdown of its main content.

    The main content is ``<main>``, else ``<body>``, without navigation,
    headers, footers, forms or scripts. Each FAQ ``<summary>`` becomes a
    heading one level below the heading before it, so a question and its
    answer become one entry.
    """
    soup = _soup(html)
    title_tag = soup.find("title")
    title = " ".join(title_tag.get_text().split()) if title_tag else ""
    found = soup.find("main") or soup.find("body")
    main: Tag = found if isinstance(found, Tag) else soup
    for tag in main.find_all(_DROPPED_TAGS):
        tag.decompose()
    # Levels come from the page's own headings, all worked out before any
    # summary is renamed, so a question never nests under the one before it.
    levels: list[tuple[Tag, int]] = []
    for summary in main.find_all("summary"):
        previous = summary.find_previous(_HEADING_TAG)
        level = int(previous.name[1]) + 1 if isinstance(previous, Tag) else 3
        levels.append((summary, level))
    for summary, level in levels:
        summary.name = f"h{min(level, 6)}"
    for heading in main.find_all(_HEADING_TAG):
        # A heading's words may sit in separate elements with no space
        # between them in the markup; a title is plain text anyway.
        heading.string = " ".join(heading.get_text(" ").split())
    converter = converter or MarkItDown(enable_plugins=False)
    result = converter.convert_stream(
        io.BytesIO(str(main).encode("utf-8")),
        stream_info=StreamInfo(extension=".html", mimetype="text/html", charset="utf-8"),
    )
    if not title:
        first = main.find("h1")
        title = " ".join(first.get_text().split()) if first else ""
    return title, result.text_content


def _canonical(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", parts.query, ""))


class WebsiteSource:
    """The pages of one website, from its sitemap. See the module docstring."""

    def __init__(
        self,
        config: KnowledgeSource,
        client: httpx.Client,
        *,
        converter: MarkItDown | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._fetch = Fetcher(client, config.id, sleep=sleep)
        self._converter = converter or MarkItDown(enable_plugins=False)
        root = urlsplit(config.url)
        self._root = urlunsplit((root.scheme, root.netloc, "/", "", ""))
        self._host = root.netloc.lower()
        self._prefix = root.path if root.path.endswith("/") else (root.path or "") + "/"

    @property
    def config(self) -> KnowledgeSource:
        """The source's configuration."""
        return self._config

    def _robots(self) -> Protego:
        url = urljoin(self._root, "/robots.txt")
        try:
            response = self._fetch.get(url, "robots.txt")
        except SourceError:
            # No robots.txt (or one that errors) means no restrictions; a
            # site that is down fails on its sitemap next.
            return Protego.parse("")
        return Protego.parse(response.text)

    def _sitemap_urls(self, robots: Protego) -> list[str]:
        pending = list(robots.sitemaps) or [urljoin(self._root, "/sitemap.xml")]
        seen_maps: set[str] = set()
        pages: list[str] = []
        while pending:
            sitemap = pending.pop(0)
            if sitemap in seen_maps or len(seen_maps) >= 10:
                continue
            seen_maps.add(sitemap)
            soup = _sitemap_soup(self._fetch.get(sitemap, "the sitemap").content)
            locs = [" ".join(loc.get_text().split()) for loc in soup.find_all("loc")]
            if soup.find("sitemapindex"):
                pending.extend(loc for loc in locs if urlsplit(loc).netloc.lower() == self._host)
            else:
                pages.extend(locs)
        if not seen_maps:  # pragma: no cover - the list always starts non-empty
            raise SourceError(f"source {self._config.id!r}: no sitemap")
        return list(dict.fromkeys(_canonical(page) for page in pages if page))

    def read(self) -> SourceRead:
        """Every allowed page's entries. Raises :class:`SourceError`."""
        robots = self._robots()
        skipped: list[Skipped] = []
        pages: list[str] = []
        for url in self._sitemap_urls(robots):
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc.lower() != self._host:
                continue
            path = parts.path or "/"
            if not (path + "/").startswith(self._prefix) and path != self._prefix:
                continue
            reason = _filter_reason(path, self._config)
            if reason is None and not robots.can_fetch(url, USER_AGENT):
                reason = "disallowed by robots.txt"
            if reason:
                skipped.append(Skipped(self._config.id, path, reason))
            else:
                pages.append(url)
        if len(pages) > MAX_DOCUMENTS:
            raise SourceError(
                f"source {self._config.id!r}: the sitemap lists {len(pages)} pages, more than "
                f"the {MAX_DOCUMENTS} a source may read; narrow include or exclude"
            )
        entries = []
        for url in pages:
            path = urlsplit(url).path
            response = self._fetch.get_if_present(url, f"page {path}")
            if response is None:
                # Listed but gone: its entries go, like any deleted page's.
                skipped.append(Skipped(self._config.id, path, "page not found"))
                continue
            title, markdown = page_markdown(response.content, self._converter)
            link = url if self._config.links_to_source else None
            document = Document(url, title or urlsplit(url).path, markdown, link)
            found, left_out = document_entries(self._config, document)
            entries.extend(found)
            skipped.extend(left_out)
        gone = sum(1 for item in skipped if item.reason == "page not found")
        return SourceRead(tuple(entries), tuple(skipped), len(pages) - gone)


@dataclass(frozen=True)
class _DriveFile:
    id: str
    name: str
    mime_type: str


class GoogleDriveSource:
    """The Google Docs in one link-shared Drive folder. See the module docstring."""

    def __init__(
        self,
        config: KnowledgeSource,
        client: httpx.Client,
        *,
        api_key: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._config = config
        self._fetch = Fetcher(client, config.id, sleep=sleep)
        self._api_key = api_key or None

    @property
    def config(self) -> KnowledgeSource:
        """The source's configuration."""
        return self._config

    @property
    def _headers(self) -> dict[str, str] | None:
        return {"X-Goog-Api-Key": self._api_key} if self._api_key else None

    def _list_with_key(self) -> Iterator[_DriveFile]:
        token = ""
        query = f"'{self._config.folder_id}' in parents and trashed = false"
        for _ in range(20):
            params = httpx.QueryParams(
                q=query,
                fields="nextPageToken,files(id,name,mimeType)",
                pageSize="100",
                orderBy="name",
                supportsAllDrives="true",
                includeItemsFromAllDrives="true",
                **({"pageToken": token} if token else {}),
            )
            response = self._fetch.get(
                f"{_DRIVE_API}?{params}", "the folder listing", headers=self._headers
            )
            body = response.json()
            for item in body.get("files", []):
                name = " ".join(str(item["name"]).split())
                yield _DriveFile(str(item["id"]), name, str(item["mimeType"]))
            token = str(body.get("nextPageToken") or "")
            if not token:
                return

    def _list_public(self) -> Iterator[_DriveFile]:
        url = f"https://drive.google.com/embeddedfolderview?id={self._config.folder_id}"
        soup = _soup(self._fetch.get(url, "the folder listing").content)
        for entry in soup.select("div.flip-entry"):
            file_id = str(entry.get("id", "")).removeprefix("entry-")
            name_tag = entry.select_one(".flip-entry-title")
            icon = entry.select_one(".flip-entry-list-icon img")
            mime = str(icon.get("src", "")).rsplit("/type/", 1)[-1] if icon else ""
            if file_id and name_tag:
                yield _DriveFile(file_id, " ".join(name_tag.get_text().split()), mime)

    def _export(self, file: _DriveFile) -> str:
        what = f"document {file.name!r}"
        if self._api_key:
            url = f"{_DRIVE_API}/{file.id}/export?mimeType=text/markdown"
            response = self._fetch.get(url, what, headers=self._headers)
        else:
            url = f"https://docs.google.com/document/d/{file.id}/export?format=md"
            response = self._fetch.get(url, what)
        return response.content.decode("utf-8", errors="replace")

    def read(self) -> SourceRead:
        """Every allowed Google Doc's entries. Raises :class:`SourceError`."""
        files = list(self._list_with_key() if self._api_key else self._list_public())
        skipped: list[Skipped] = []
        chosen: list[_DriveFile] = []
        for file in files:
            reason = _filter_reason(file.name, self._config, ignore_case=True)
            if reason is None and file.mime_type != _DOC_MIME:
                reason = "not a Google Doc"
            if reason:
                skipped.append(Skipped(self._config.id, file.name, reason))
            else:
                chosen.append(file)
        if len(chosen) > MAX_DOCUMENTS:
            raise SourceError(
                f"source {self._config.id!r}: the folder holds {len(chosen)} documents, more "
                f"than the {MAX_DOCUMENTS} a source may read; narrow include or exclude"
            )
        entries = []
        for file in chosen:
            link = (
                f"https://docs.google.com/document/d/{file.id}/edit"
                if self._config.links_to_source
                else None
            )
            document = Document(file.id, file.name, self._export(file), link)
            found, left_out = document_entries(self._config, document)
            entries.extend(found)
            skipped.extend(left_out)
        return SourceRead(tuple(entries), tuple(skipped), len(chosen))


class MarkdownSource:
    """A hand-written knowledge file, relative to the configuration's folder."""

    def __init__(self, config: KnowledgeSource, base: Path) -> None:
        self._config = config
        self._path = base / config.path

    @property
    def config(self) -> KnowledgeSource:
        """The source's configuration."""
        return self._config

    def read(self) -> SourceRead:
        """The file's entries. Raises :class:`SourceError`."""
        if not self._path.is_file():
            raise SourceError(f"source {self._config.id!r}: no file at {self._config.path}")
        try:
            entries = load_markdown_knowledge(self._path)
        except ValueError as exc:
            raise SourceError(f"source {self._config.id!r}: {exc}") from None
        return SourceRead(entries, (), 1)


def make_sources(
    configs: Sequence[KnowledgeSource],
    *,
    base: Path,
    client: httpx.Client,
    drive_api_key: str | None = None,
    instagram_token: str | None = None,
    organisation: str = "",
    zone: tzinfo = UTC,
    today: date | None = None,
    phone_regions: Sequence[str] = (),
    completion: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[WebsiteSource | GoogleDriveSource | MarkdownSource | InstagramSource]:
    """One adapter per configured source, in order.

    An ``instagram`` source reads with ``instagram_token``, keeps
    ``organisation``'s name in its captions, finds the numbers of
    ``phone_regions`` to remove them, and judges which events are over on
    ``today`` (by default, today in ``zone``). ``completion`` replaces
    ``litellm.completion`` for its ``model``, in tests.
    """
    from inbox_core.knowledge.instagram import InstagramSource

    converter = MarkItDown(enable_plugins=False)
    made: list[WebsiteSource | GoogleDriveSource | MarkdownSource | InstagramSource] = []
    for config in configs:
        if config.type == "website":
            made.append(WebsiteSource(config, client, converter=converter, sleep=sleep))
        elif config.type == "google_drive":
            made.append(GoogleDriveSource(config, client, api_key=drive_api_key, sleep=sleep))
        elif config.type == "instagram":
            made.append(
                InstagramSource(
                    config,
                    client,
                    token=instagram_token,
                    organisation=organisation,
                    zone=zone,
                    today=today,
                    phone_regions=phone_regions,
                    completion=completion,
                    sleep=sleep,
                )
            )
        else:
            made.append(MarkdownSource(config, base))
    return made
