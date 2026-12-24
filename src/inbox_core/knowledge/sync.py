"""Building a knowledge file from a client's configured sources.

A sync reads every source in ``[knowledge]`` (:class:`inbox_core.config.KnowledgePolicy`),
splits each page or document into one entry per heading, puts the client's
hand-written answers first, checks the result with the secret gate
(:mod:`inbox_core.knowledge.gate`) and renders it as a ``## <id> <title>``
knowledge file. It rebuilds the file from scratch each time, so a page that
disappears from a source disappears from the knowledge base too.

Entry ids are stable: a synced entry's id is its source id and a hash of its
page or document and the headings above it, so the same section keeps the same
id from one sync to the next, and a reviewer sees a real diff.

This module needs no network and no optional extra; the adapters that fetch
are in :mod:`inbox_core.knowledge.sources`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from inbox_core.config import KnowledgeSource
from inbox_core.knowledge import (
    REPLY_LANGUAGE,
    KnowledgeEntry,
    fold,
    parse_markdown_knowledge,
)

__all__ = [
    "GENERATED_MARK",
    "MIN_SECTION_CHARS",
    "Built",
    "Document",
    "KnowledgeDiff",
    "Section",
    "Skipped",
    "Source",
    "SourceError",
    "SourceRead",
    "build",
    "clean_markdown",
    "diff_entries",
    "document_entries",
    "render",
    "split_sections",
]

MIN_SECTION_CHARS = 20
"""A section with less text than this (a button label, a lone number) is not an entry."""

_MAX_TITLE = 120


class SourceError(RuntimeError):
    """A source could not be read. The sync stops and writes nothing.

    The message names the source and what failed, never fetched content or a key.
    """


@dataclass(frozen=True)
class Document:
    """One page or file a source read, converted to Markdown.

    ``key`` identifies it across syncs (a page URL, a document id). ``title``
    is the page title or document name. ``url`` is the public link its entries
    carry, or None.
    """

    key: str
    title: str
    markdown: str = field(repr=False)
    url: str | None = None


@dataclass(frozen=True)
class Skipped:
    """Something a source left out on purpose, for the sync report."""

    source_id: str
    what: str
    reason: str


@dataclass(frozen=True)
class SourceRead:
    """What one source produced: its entries, and what it left out."""

    entries: tuple[KnowledgeEntry, ...]
    skipped: tuple[Skipped, ...] = ()
    read: int = 0
    """How many pages or documents were read."""


class Source(Protocol):
    """A place knowledge is synced from: a website, a Drive folder, a hand-written file."""

    @property
    def config(self) -> KnowledgeSource:
        """The source's configuration."""
        ...

    def read(self) -> SourceRead:
        """Every entry the source holds now. Raises :class:`SourceError`."""
        ...


@dataclass(frozen=True)
class Section:
    """The text under one heading, with every heading above it, outermost first."""

    path: tuple[str, ...]
    text: str


_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_BOLD_LINE = re.compile(
    r"^(?:\*\*|__)(?P<text>[^*_].*?)(?:\*\*|__)(?:\s+(?P<note>[*_][^*_].*[*_]))?\s*\\?$"
)
"""Bold text, optionally followed by an italic note: ``**Name (Optional)** *a note*``."""
_IMAGE = re.compile(r"!\[[^\]]*\](?:\([^)]*\)|\[[^\]]*\])")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_REFERENCE = re.compile(r"^\s*\[[^\]]+\]:\s*\S.*$")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")
_EMPHASIS = re.compile(r"(\*\*|__|\*)")
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_BLANK_RUN = re.compile(r"\n{3,}")
_DECORATION = re.compile(r"^\s*\d{1,3}\s*$")
"""A line that is only a short number, such as a "01" above a card heading."""


def clean_markdown(markdown: str) -> str:
    """Markdown without images, link targets, link definitions, comments or lone numbers.

    Link text is kept and its target dropped: a target may be a private form
    or a tracking link, and the entry's own public link is its ``url``.
    """
    text = _HTML_COMMENT.sub("", markdown)
    text = _IMAGE.sub("", text)
    text = _LINK.sub(r"\1", text)
    lines = [
        line.rstrip()
        for line in text.splitlines()
        if not _REFERENCE.match(line) and not _DECORATION.match(line)
    ]
    return _BLANK_RUN.sub("\n\n", "\n".join(lines)).strip()


def _clean_title(text: str) -> str:
    title = _ESCAPE.sub(r"\1", _EMPHASIS.sub("", _LINK.sub(r"\1", text)))
    title = " ".join(title.split())
    if len(title) > _MAX_TITLE:
        title = title[:_MAX_TITLE].rsplit(" ", 1)[0] + "..."
    return title


def split_sections(markdown: str, *, bold_headings: bool = False) -> list[Section]:
    """One :class:`Section` per heading that has text under it.

    Text before the first heading is a section with an empty path. With
    ``bold_headings``, a line that is only bold text, or bold text followed by
    an italic note, is a heading one level below the last real heading, for
    documents that use bold paragraphs as headings. The note is the first line
    of the section.
    """
    sections: list[Section] = []
    # (level, title, from a bold line). A bold-line heading sits under the
    # last real heading, beside other bold-line headings, and never above a
    # real one.
    path: list[tuple[int, str, bool]] = []
    body: list[str] = []
    last_real = 0
    note: str | None = None

    def flush() -> None:
        text = "\n".join(body).strip()
        if text:
            sections.append(Section(tuple(title for _, title, _ in path), text))

    for line in markdown.splitlines():
        if (match := _HEADING.match(line)) and (title := _clean_title(match.group(2))):
            level = len(match.group(1))
            last_real = level
            kept = [h for h in path if not h[2] and h[0] < level]
            heading = (level, title, False)
            note = None
        elif (
            bold_headings
            and (match := _BOLD_LINE.match(line.strip()))
            and (title := _clean_title(match.group("text")))
        ):
            kept = [h for h in path if not h[2]]
            heading = (min(last_real + 1, 6), title, True)
            note = match.group("note")
        else:
            body.append(line.rstrip())
            continue
        flush()
        path = [*kept, heading]
        # The italic note after a bold heading is the section's first line.
        body = [note] if note else []
    flush()
    return sections


def _excluded(path: Sequence[str], patterns: Iterable[str], has_title: bool) -> str | None:
    """The first pattern matching a heading of ``path``, leaving out its page title heading."""
    headings = path[1:] if has_title and len(path) > 1 else path
    for pattern in patterns:
        if any(re.search(pattern, heading) for heading in headings):
            return pattern
    return None


def _keyword(text: str) -> str:
    return " ".join(text.replace(",", " ").split())


def document_entries(
    source: KnowledgeSource, document: Document
) -> tuple[list[KnowledgeEntry], list[Skipped]]:
    """The entries in one document, and the sections ``exclude_sections`` left out.

    Each entry is titled with its own heading; the headings above it and the
    document's title become its keywords. Sections with less than
    :data:`MIN_SECTION_CHARS` of text are dropped. In a Google Drive document,
    a line that is only bold text, or bold text and an italic note, is a
    heading. A section left out is named by its document's key and its
    position, never its heading, which is not checked by the gate and may
    hold the very value it was excluded for.
    """
    entries: list[KnowledgeEntry] = []
    skipped: list[Skipped] = []
    seen: dict[str, int] = {}
    sections = split_sections(
        clean_markdown(document.markdown), bold_headings=source.type == "google_drive"
    )
    # One heading that every headed section sits under is the page's title.
    # Matching it for the sections below would let a pattern meant for one
    # section, such as "donat", exclude the whole page; it is still matched
    # for the text directly beneath it. Text before any heading is not headed.
    first = {section.path[0] for section in sections if section.path}
    has_title = len(first) == 1
    for position, section in enumerate(sections, start=1):
        path = section.path or (document.title,)
        title = path[-1] or document.title
        if _excluded(path, source.exclude_sections, has_title):
            skipped.append(
                Skipped(source.id, f"{document.key} section {position}", "excluded section")
            )
            continue
        if len(section.text) < MIN_SECTION_CHARS:
            continue
        digest = hashlib.sha256("\n".join((document.key, *path)).encode()).hexdigest()[:10]
        base = f"{source.id}-{digest}"
        seen[base] = seen.get(base, 0) + 1
        entry_id = base if seen[base] == 1 else f"{base}-{seen[base]}"
        keywords = tuple(
            dict.fromkeys(
                _keyword(word)
                for word in (*path[:-1], document.title)
                if _keyword(word) and fold(_keyword(word)) != fold(title)
            )
        )
        text = "\n".join(section.text.splitlines()).strip()
        entries.append(KnowledgeEntry(entry_id, title, text, keywords, document.url))
    return entries, skipped


@dataclass(frozen=True)
class Built:
    """The merged knowledge base, and what the merge dropped and why."""

    entries: tuple[KnowledgeEntry, ...]
    origin: dict[str, str]
    """The source id of every entry, by entry id."""
    overridden: tuple[tuple[str, KnowledgeEntry], ...] = ()
    """Synced entries a hand-written answer replaced, with their source id."""
    duplicates: int = 0
    """Synced entries dropped because an earlier one had the same text."""


def build(reads: Sequence[tuple[KnowledgeSource, SourceRead]]) -> Built:
    """Merge every source's entries, hand-written answers first.

    A ``markdown`` source's entries come first, in source order, and win: a
    synced entry with the same id, or the same title ignoring case and
    accents, is dropped. A synced entry whose text an earlier synced entry
    already has is dropped too, so a block repeated on several pages appears
    once. Raises ValueError if two hand-written entries share an id.
    """
    written = [(s, r) for s, r in reads if s.type == "markdown"]
    synced = [(s, r) for s, r in reads if s.type != "markdown"]
    entries: list[KnowledgeEntry] = []
    origin: dict[str, str] = {}
    for source, read in written:
        for entry in read.entries:
            if entry.id in origin:
                raise ValueError(
                    f"hand-written entry {entry.id!r} in {source.id!r} repeats an id "
                    f"from {origin[entry.id]!r}"
                )
            origin[entry.id] = source.id
            entries.append(entry)
    titles = {fold(entry.title).strip() for entry in entries}
    texts: set[str] = set()
    overridden: list[tuple[str, KnowledgeEntry]] = []
    duplicates = 0
    for source, read in synced:
        for entry in read.entries:
            if entry.id in origin or fold(entry.title).strip() in titles:
                overridden.append((source.id, entry))
                continue
            if entry.text in texts:
                duplicates += 1
                continue
            texts.add(entry.text)
            origin[entry.id] = source.id
            entries.append(entry)
    return Built(tuple(entries), origin, tuple(overridden), duplicates)


GENERATED_MARK = "Generated by `python -m inbox_core.knowledge sync`"
"""What a sync's knowledge file says about itself, which a hand-written file does not."""

_HEADER = f"""\
# Knowledge base

{GENERATED_MARK} from the sources in the client configuration.
Do not edit this file by hand: change a source or the hand-written answers, then sync again.
"""


def render(entries: Sequence[KnowledgeEntry], *, header: str = _HEADER) -> str:
    """The knowledge file for ``entries``, under ``header``.

    The text is checked by reading it back: if any entry would not load as it
    was built (a title over two lines, a body that starts like a ``URL:``
    line), ValueError names it, so a file that would change meaning is never
    written.
    """
    blocks = [header]
    for entry in entries:
        lines = [f"## {entry.id} {entry.title}"]
        if entry.keywords:
            lines.append("Keywords: " + ", ".join(entry.keywords))
        if entry.url:
            lines.append(f"URL: {entry.url}")
        if entry.expires:
            # Last of the three: a reader that predates it keeps the others.
            lines.append(f"Expires: {entry.expires.isoformat()}")
        for code, reply in entry.replies:
            lines.append(
                f"Reply: {reply}" if code == REPLY_LANGUAGE else f"Reply ({code}): {reply}"
            )
        lines.append(entry.text)
        blocks.append("\n".join(lines) + "\n")
    text = "\n".join(blocks)
    if entries:
        parsed = parse_markdown_knowledge(text, "the synced knowledge")
        for built, read in zip(entries, parsed, strict=False):
            if built != read:
                raise ValueError(f"entry {built.id!r} does not survive the knowledge file format")
        if len(parsed) != len(entries):
            raise ValueError("the synced knowledge does not read back as the entries built")
    return text


@dataclass(frozen=True)
class KnowledgeDiff:
    """What a sync changes, by entry: ``(id, title)`` pairs in file order."""

    added: tuple[tuple[str, str], ...]
    changed: tuple[tuple[str, str], ...]
    removed: tuple[tuple[str, str], ...]

    @property
    def empty(self) -> bool:
        """Whether nothing changed."""
        return not (self.added or self.changed or self.removed)


def diff_entries(old: Sequence[KnowledgeEntry], new: Sequence[KnowledgeEntry]) -> KnowledgeDiff:
    """Entries added, changed (any field) and removed between two knowledge bases."""
    before = {entry.id: entry for entry in old}
    after = {entry.id: entry for entry in new}
    return KnowledgeDiff(
        added=tuple((e.id, e.title) for e in new if e.id not in before),
        changed=tuple((e.id, e.title) for e in new if e.id in before and before[e.id] != e),
        removed=tuple((e.id, e.title) for e in old if e.id not in after),
    )
