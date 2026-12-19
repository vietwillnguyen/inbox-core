"""Sectioning, stable ids, the merge with hand-written answers, the file format and the diff."""

from __future__ import annotations

from pathlib import Path

import pytest

from inbox_core.config import KnowledgeSource
from inbox_core.knowledge import (
    InMemoryRetriever,
    KnowledgeEntry,
    load_markdown_knowledge,
)
from inbox_core.knowledge.sync import (
    Document,
    Section,
    SourceRead,
    build,
    clean_markdown,
    diff_entries,
    document_entries,
    render,
    split_sections,
)

WEB = KnowledgeSource(id="site", type="website", url="https://www.example.org")
DRIVE = KnowledgeSource(id="docs", type="google_drive", folder="1FolderIdDDDDDDDDDDDDDD")
ANSWERS = KnowledgeSource(id="answers", type="markdown", path="answers.md")

PAGE = """\
Intro text before any heading, long enough to keep.

# About us

## Our programmes

### Reading

Small groups read aloud with a volunteer every Saturday.

### Writing

Children write short stories and read them to the group.

## The team

Meet the volunteers who run the classes.

### A named volunteer

A volunteer biography that should never be published.

## Short

Too short.
"""


class TestSplitSections:
    def test_each_heading_with_text_is_a_section_with_its_path(self) -> None:
        sections = split_sections(PAGE)
        assert [s.path for s in sections] == [
            (),
            ("About us", "Our programmes", "Reading"),
            ("About us", "Our programmes", "Writing"),
            ("About us", "The team"),
            ("About us", "The team", "A named volunteer"),
            ("About us", "Short"),
        ]
        assert sections[1].text == "Small groups read aloud with a volunteer every Saturday."

    def test_bold_lines_are_headings_only_when_asked(self) -> None:
        text = "### Basics\n\n**Before class**\nArrive early.\n\n**After class**  \nTidy up.\n"
        assert [s.path for s in split_sections(text, bold_headings=True)] == [
            ("Basics", "Before class"),
            ("Basics", "After class"),
        ]
        assert split_sections(text) == [
            Section(("Basics",), "**Before class**\nArrive early.\n\n**After class**\nTidy up.")
        ]

    def test_a_bold_line_after_no_heading_is_a_top_level_heading(self) -> None:
        sections = split_sections("**One**\nfirst\n**Two**\nsecond", bold_headings=True)
        assert [s.path for s in sections] == [("One",), ("Two",)]

    def test_an_empty_heading_is_text(self) -> None:
        assert split_sections("## Title\n### \nbody") == [Section(("Title",), "###\nbody")]

    def test_titles_lose_markup_and_long_ones_are_cut(self) -> None:
        long = "word " * 40
        sections = split_sections(
            f"## **Your \\#1 [job](https://x.example)\\!**\nbody\n## {long}\nb"
        )
        assert sections[0].path == ("Your #1 job!",)
        assert sections[1].path[0].endswith("...")
        assert len(sections[1].path[0]) <= 123


def test_clean_markdown_drops_images_link_targets_and_inline_data() -> None:
    text = (
        "See ![logo](/logo.png) the [form](https://forms.example/private).\n"
        "![][image1]\n\n\n\n<!-- hidden -->Next\n"
        "[image1]: <data:image/png;base64,AAAA>\n"
    )
    assert clean_markdown(text) == "See  the form.\n\nNext"


class TestDocumentEntries:
    def document(
        self, markdown: str = PAGE, key: str = "https://www.example.org/about/"
    ) -> Document:
        return Document(key, "About us | Example", markdown, key)

    def test_entries_have_stable_ids_titles_keywords_and_links(self) -> None:
        entries, skipped = document_entries(WEB, self.document())
        again, _ = document_entries(WEB, self.document())
        assert [e.id for e in entries] == [e.id for e in again]
        assert all(e.id.startswith("site-") for e in entries)
        reading = next(e for e in entries if e.title == "Reading")
        assert reading.keywords == ("About us", "Our programmes", "About us | Example")
        assert reading.url == "https://www.example.org/about/"
        assert skipped == []
        # The text before the first heading is titled with the page.
        assert entries[0].title == "About us | Example"
        # Too short to be an entry.
        assert all(e.title != "Short" for e in entries)

    def test_an_id_changes_only_with_its_page_or_heading_path(self) -> None:
        entries, _ = document_entries(WEB, self.document())
        edited, _ = document_entries(WEB, self.document(PAGE.replace("every Saturday", "weekly")))
        assert [e.id for e in entries] == [e.id for e in edited]
        moved, _ = document_entries(WEB, self.document(key="https://www.example.org/who/"))
        assert {e.id for e in entries}.isdisjoint(e.id for e in moved)

    def test_excluding_a_heading_excludes_the_sections_under_it(self) -> None:
        source = KnowledgeSource(
            id="site", type="website", url="https://www.example.org", exclude_sections=("(?i)team",)
        )
        entries, skipped = document_entries(source, self.document())
        titles = [e.title for e in entries]
        assert "The team" not in titles
        assert "A named volunteer" not in titles
        assert [s.what for s in skipped] == [
            "https://www.example.org/about/ section 4",
            "https://www.example.org/about/ section 5",
        ]
        assert {s.reason for s in skipped} == {"excluded section"}

    def test_a_pattern_matching_only_the_page_title_excludes_no_section(self) -> None:
        # EVAL_RESULTS follow-up 8: "donat" in a page's title dropped the whole page.
        markdown = (
            "# Get involved and donate\n\n## Volunteer\n\nSign up to teach a weekly class here.\n\n"
            "## Donate money\n\nGifts go to the school fund each month.\n"
        )
        source = KnowledgeSource(
            id="site",
            type="website",
            url="https://www.example.org",
            exclude_sections=("(?i)donat",),
        )
        entries, skipped = document_entries(source, self.document(markdown))
        assert [e.title for e in entries] == ["Volunteer"]
        assert [s.what for s in skipped] == ["https://www.example.org/about/ section 2"]

    def test_the_title_is_still_matched_for_the_text_directly_beneath_it(self) -> None:
        markdown = (
            "# Donate\n\nGifts go to the school fund each month.\n\n"
            "## Volunteer\n\nSign up to teach a weekly class here."
        )
        source = KnowledgeSource(
            id="site",
            type="website",
            url="https://www.example.org",
            exclude_sections=("(?i)donat",),
        )
        entries, skipped = document_entries(source, self.document(markdown))
        assert [e.title for e in entries] == ["Volunteer"]
        assert len(skipped) == 1

    def test_a_bold_heading_with_an_italic_note_is_a_heading(self) -> None:
        markdown = (
            "**Before class**\nArrive ten minutes early to set up.\n"
            "**Lead Teacher Reimbursement (Optional)** *Ask the coordinator first.*\n"
            "Receipts are repaid within two weeks of the class.\n"
        )
        sections = split_sections(markdown, bold_headings=True)
        assert [s.path for s in sections] == [
            ("Before class",),
            ("Lead Teacher Reimbursement (Optional)",),
        ]
        assert sections[1].text == (
            "*Ask the coordinator first.*\nReceipts are repaid within two weeks of the class."
        )
        source = KnowledgeSource(
            id="docs",
            type="google_drive",
            folder="1FolderIdDDDDDDDDDDDDDDD",
            exclude_sections=("(?i)reimburse",),
        )
        entries, skipped = document_entries(source, Document("doc-1", "Guide", markdown))
        assert [e.title for e in entries] == ["Before class"]
        assert len(skipped) == 1

    def test_an_excluded_heading_is_never_reported(self) -> None:
        source = KnowledgeSource(
            id="docs",
            type="google_drive",
            folder="1FolderIdDDDDDDDDDDDDDDD",
            exclude_sections=("(?i)lock",),
        )
        markdown = "**Lock combination 4-1-7-2**\nTurn it twice before you pull the shackle."
        entries, skipped = document_entries(source, Document("doc-1", "Guide", markdown))
        assert entries == []
        assert [s.what for s in skipped] == ["doc-1 section 1"]

    def test_bold_lines_are_headings_in_drive_documents_only(self) -> None:
        markdown = (
            "**Before class**\nArrive ten minutes early.\n"
            "**After class**\nTidy the room up before leaving."
        )
        drive, _ = document_entries(DRIVE, Document("doc-1", "Guide", markdown))
        assert [e.title for e in drive] == ["Before class", "After class"]
        web, _ = document_entries(WEB, self.document(markdown))
        assert [e.title for e in web] == ["About us | Example"]

    def test_repeated_headings_get_distinct_ids(self) -> None:
        markdown = "## FAQ\n\nThe first answer is long enough.\n\n## FAQ\n\nThe second answer too."
        entries, _ = document_entries(WEB, self.document(markdown))
        assert len({e.id for e in entries}) == 2
        assert entries[1].id == entries[0].id + "-2"

    def test_a_source_without_links_gives_no_url(self) -> None:
        entries, _ = document_entries(DRIVE, Document("doc-1", "Guide", PAGE, None))
        assert all(e.url is None for e in entries)

    def test_commas_in_headings_do_not_split_keywords(self) -> None:
        markdown = "# Health, food and play\n\n## Rice\n\nWe hand out rice every month."
        entries, _ = document_entries(WEB, self.document(markdown))
        assert entries[0].keywords == ("Health food and play", "About us | Example")


def entry(entry_id: str, title: str, text: str = "Some text long enough.") -> KnowledgeEntry:
    return KnowledgeEntry(entry_id, title, text)


class TestBuild:
    def test_hand_written_answers_come_first_and_win(self) -> None:
        handwritten = SourceRead((entry("A-1", "Is there a cost?", "No, it is free."),))
        synced = SourceRead(
            (
                entry("site-1", "Is there a COST?", "Synced answer."),
                entry("A-1", "Other", "Synced with a clashing id."),
                entry("site-2", "Opening hours", "Saturdays from 9am."),
            )
        )
        built = build([(WEB, synced), (ANSWERS, handwritten)])
        assert [e.id for e in built.entries] == ["A-1", "site-2"]
        assert built.entries[0].text == "No, it is free."
        assert [e.id for _, e in built.overridden] == ["site-1", "A-1"]
        assert built.origin == {"A-1": "answers", "site-2": "site"}

    def test_title_matching_ignores_accents(self) -> None:
        handwritten = SourceRead((entry("A-1", "Học phí"),))
        synced = SourceRead((entry("site-1", "hoc phi"),))
        assert [e.id for e in build([(WEB, synced), (ANSWERS, handwritten)]).entries] == ["A-1"]

    def test_repeated_synced_text_is_kept_once(self) -> None:
        synced = SourceRead((entry("site-1", "One", "Same."), entry("site-2", "Two", "Same.")))
        built = build([(WEB, synced)])
        assert [e.id for e in built.entries] == ["site-1"]
        assert built.duplicates == 1

    def test_two_hand_written_files_may_not_share_an_id(self) -> None:
        other = KnowledgeSource(id="more", type="markdown", path="more.md")
        read = SourceRead((entry("A-1", "One"),))
        with pytest.raises(ValueError, match="repeats an id"):
            build([(ANSWERS, read), (other, read)])


class TestRender:
    def test_the_file_loads_with_the_existing_loader_and_answers(self, tmp_path: Path) -> None:
        entries, _ = document_entries(
            WEB, Document("https://www.example.org/", "Home", PAGE, "https://www.example.org/")
        )
        path = tmp_path / "knowledge.md"
        path.write_text(render(entries), encoding="utf-8")
        loaded = load_markdown_knowledge(path)
        assert loaded == tuple(entries)
        found = InMemoryRetriever(loaded).search("who writes short stories?", limit=1)
        assert found[0].entry.title == "Writing"

    def test_the_same_entries_render_the_same_bytes(self) -> None:
        entries = [entry("a", "One"), entry("b", "Two")]
        assert render(entries) == render(list(entries))

    def test_an_entry_that_would_change_meaning_is_refused(self) -> None:
        tricky = KnowledgeEntry("a", "Title", "URL: https://example.org/not-a-link\nmore text")
        with pytest.raises(ValueError, match="does not survive"):
            render([tricky])

    def test_no_entries_renders_only_the_header(self) -> None:
        assert render([]).startswith("# Knowledge base")


def test_diff_reports_added_changed_and_removed() -> None:
    old = [entry("a", "Kept"), entry("b", "Edited"), entry("c", "Gone")]
    new = [entry("a", "Kept"), entry("b", "Edited", "New text here."), entry("d", "New")]
    changes = diff_entries(old, new)
    assert changes.added == (("d", "New"),)
    assert changes.changed == (("b", "Edited"),)
    assert changes.removed == (("c", "Gone"),)
    assert not changes.empty
    assert diff_entries(new, new).empty
