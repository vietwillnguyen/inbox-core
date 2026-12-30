"""Settings versions: numbered, never edited, never holding a secret.

Intent: the captain asked that every client.toml setting change while the
service runs, kept as numbered versions of the mapping ClientConfig.from_mapping
reads, each recording who, when, a note, its source and the changed key names;
the mounted file is version 1 and a newer file is a new version; a publish names
its base and a stale one is refused with what changed; secrets never enter one.
The captain then chose that each version keep its golden test cases with its
settings, so a category and its cases change together in one version.
"""

from __future__ import annotations

import copy
import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from sqlalchemy import create_engine, insert

from inbox_core.config import ClientConfig, read_config_mapping
from inbox_core.evals.golden import read_golden_cases
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.settings_versions import (
    SettingsConflict,
    SettingsRejected,
    SqlAlchemySettingsVersions,
    changed_keys,
    normalise_mapping,
    secret_problems,
    to_toml,
)
from inbox_core.store import as_naive_utc
from inbox_core.store.sqlalchemy import create_schema, settings_versions

CLIENT = EXAMPLE_DIR / "client.toml"


def example() -> dict[str, Any]:
    return copy.deepcopy(dict(read_config_mapping(CLIENT)))


def golden() -> list[dict[str, Any]]:
    return cast(
        "list[dict[str, Any]]", copy.deepcopy(list(read_golden_cases(EXAMPLE_DIR / "golden.toml")))
    )


def moved() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """``reservation`` answered by the assistant, with its golden cases changed to match."""
    mapping = example()
    for category in mapping["triage"]["categories"]:
        if category["name"] == "reservation":
            category["auto_answer"] = True
    cases = golden()
    for case in cases:
        if case["expected_category"] == "reservation":
            case["expected_tier"] = "auto_answer"
            case["must_mention"] = ["another seven days"]
    return mapping, cases


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2030, 1, 5, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(minutes=1)
        return self.now


@pytest.fixture
def versions() -> Iterator[SqlAlchemySettingsVersions]:
    engine = create_engine("sqlite://")
    create_schema(engine)
    yield SqlAlchemySettingsVersions(engine, clock=Clock())
    engine.dispose()


class TestChangedKeys:
    def test_a_category_is_named_down_to_the_setting(self) -> None:
        old, new = example(), example()
        new["triage"]["categories"][0]["auto_answer"] = False
        assert changed_keys(old, new) == ("triage.categories[faq].auto_answer",)

    def test_added_and_removed_settings_are_named(self) -> None:
        old, new = example(), example()
        del new["delivery"]["timezone"]
        new["delivery"]["daily_send_cap"] = 12
        new["agent"] = {"name": "Bram"}
        assert changed_keys(old, new) == (
            "agent.name",
            "delivery.daily_send_cap",
            "delivery.timezone",
        )

    def test_no_change_names_nothing_and_no_value_is_named(self) -> None:
        assert changed_keys(example(), example()) == ()
        new = example()
        new["organisation"]["name"] = "Zebra Library"
        assert "Zebra" not in " ".join(changed_keys(example(), new))


class TestFileImport:
    def test_the_file_is_version_one(self, versions: SqlAlchemySettingsVersions) -> None:
        saved = versions.import_file(example(), "d1")
        assert saved is not None
        assert (saved.number, saved.source, saved.changed) == (1, "file", ())
        assert versions.latest_number() == 1

    def test_the_same_file_again_adds_nothing(self, versions: SqlAlchemySettingsVersions) -> None:
        versions.import_file(example(), "d1")
        assert versions.import_file(example(), "d1") is None
        assert versions.latest_number() == 1

    def test_a_console_change_survives_a_restart_that_finds_the_file_as_it_was(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1")
        edited = example()
        edited["delivery"]["daily_send_cap"] = 12
        versions.save(edited, base=1, author="Dana", note="lower the cap", source="console")
        assert versions.import_file(example(), "d1") is None
        current = versions.current()
        assert current is not None
        assert current.number == 2

    def test_a_newer_file_is_a_new_version_with_its_changed_names(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1")
        newer = example()
        newer["delivery"]["timezone"] = "UTC"
        saved = versions.import_file(newer, "d2")
        assert saved is not None
        assert (saved.number, saved.source, saved.changed) == (2, "file", ("delivery.timezone",))


class TestGoldenCasesKeptWithAVersion:
    def test_a_category_and_its_cases_are_saved_together_and_named_as_one_change(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        mapping, cases = moved()
        saved = versions.save(
            mapping,
            base=1,
            author="Dana",
            note="reservations answered",
            golden=cases,
            source="console",
        )
        assert saved.changed == (
            "golden.cases[reservation-en-cancel]",
            "golden.cases[reservation-en-reserve]",
            "golden.cases[reservation-es-change]",
            "golden.cases[reservation-es-reserve]",
            "triage.categories[reservation].auto_answer",
        )
        stored = versions.get(2)
        assert stored is not None
        assert [dict(case) for case in stored.golden] == cases
        before = versions.get(1)
        assert before is not None
        assert [dict(case) for case in before.golden] == golden()

    def test_a_save_that_names_no_cases_keeps_the_base_versions(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        edited = example()
        edited["delivery"]["daily_send_cap"] = 12
        saved = versions.save(edited, base=1, author="Dana", note="", source="console")
        assert saved.changed == ("delivery.daily_send_cap",)
        assert [dict(case) for case in saved.golden] == golden()

    def test_an_empty_list_keeps_no_cases(self, versions: SqlAlchemySettingsVersions) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        saved = versions.save(
            example(), base=1, author="Dana", note="", golden=[], source="console"
        )
        assert saved.golden == ()
        assert len(saved.changed) == 43

    def test_cases_holding_a_secret_or_not_tables_save_nothing(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1")
        cases = golden()
        cases[2]["text"] = "the gate code is ghp_" + "c3" * 20
        with pytest.raises(SettingsRejected) as refused:
            versions.save(example(), base=1, author="Dana", note="", golden=cases, source="console")
        assert refused.value.problems[0].startswith("golden[2].text holds what looks like")
        assert "c3c3" not in str(refused.value)
        not_tables: Any = [1, 2]
        with pytest.raises(SettingsRejected):
            versions.save(
                example(), base=1, author="Dana", note="", golden=not_tables, source="console"
            )
        assert versions.latest_number() == 1

    def test_a_stale_publish_names_the_cases_changed_since_its_base(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        _, cases = moved()
        versions.save(example(), base=1, author="Dana", note="", golden=cases, source="console")
        edited = example()
        edited["delivery"]["daily_send_cap"] = 12
        with pytest.raises(SettingsConflict) as refused:
            versions.save(edited, base=1, author="Eli", note="", source="console")
        assert refused.value.changed == (
            "golden.cases[reservation-en-cancel]",
            "golden.cases[reservation-en-reserve]",
            "golden.cases[reservation-es-change]",
            "golden.cases[reservation-es-reserve]",
        )

    def test_a_version_saved_before_cases_were_kept_reads_as_having_none(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        # A version row written by a release that had no golden table: it has no case row.
        with versions._engine.begin() as connection:
            connection.execute(
                insert(settings_versions).values(
                    version=1,
                    mapping=example(),
                    author="client.toml",
                    created_at=as_naive_utc(datetime(2030, 1, 1, tzinfo=UTC)),
                    note="the mounted client file",
                    source="file",
                    changed=[],
                    file_digest="d1",
                )
            )
        old = versions.get(1)
        assert old is not None
        assert old.golden == ()
        saved = versions.save(
            example(), base=1, author="Dana", note="", golden=golden(), source="console"
        )
        assert saved.number == 2
        assert len(saved.golden) == 43


class TestGoldenFileImport:
    def test_the_golden_file_comes_in_with_the_client_file_as_version_one(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        saved = versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        assert saved is not None
        assert (saved.number, saved.source, len(saved.golden)) == (1, "file", 43)

    def test_both_files_unchanged_add_nothing_and_keep_the_consoles_cases(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        mapping, cases = moved()
        versions.save(mapping, base=1, author="Dana", note="", golden=cases, source="console")
        assert versions.import_file(example(), "d1", golden=golden(), golden_digest="g1") is None
        current = versions.current()
        assert current is not None
        assert current.number == 2
        assert [dict(case) for case in current.golden] == cases

    def test_a_newer_golden_file_alone_keeps_the_consoles_settings(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        edited = example()
        edited["delivery"]["daily_send_cap"] = 12
        versions.save(edited, base=1, author="Dana", note="", source="console")
        newer = golden()[:-1]
        saved = versions.import_file(example(), "d1", golden=newer, golden_digest="g2")
        assert saved is not None
        assert (saved.number, saved.source, saved.note) == (3, "file", "a newer golden set file")
        assert dict(saved.mapping) == edited
        assert [dict(case) for case in saved.golden] == newer
        assert saved.changed == (f"golden.cases[{golden()[-1]['id']}]",)

    def test_a_newer_client_file_alone_keeps_the_consoles_cases(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        _, cases = moved()
        versions.save(example(), base=1, author="Dana", note="", golden=cases, source="console")
        newer = example()
        newer["delivery"]["timezone"] = "UTC"
        saved = versions.import_file(newer, "d2", golden=golden(), golden_digest="g1")
        assert saved is not None
        assert saved.changed == ("delivery.timezone",)
        assert [dict(case) for case in saved.golden] == cases

    def test_without_a_golden_file_the_cases_stay_and_naming_it_again_adds_nothing(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        newer = example()
        newer["delivery"]["timezone"] = "UTC"
        saved = versions.import_file(newer, "d2")
        assert saved is not None
        assert len(saved.golden) == 43
        assert versions.import_file(newer, "d2", golden=golden(), golden_digest="g1") is None


class TestGoldenFileProvenance:
    """INC-195, part tests-from-file: the Test page says which tests came from the file and when."""

    def test_no_file_import_names_nothing(self, versions: SqlAlchemySettingsVersions) -> None:
        versions.import_file(example(), "d1")
        assert versions.golden_file_import() is None

    def test_the_first_import_is_the_files_version(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        found = versions.golden_file_import()
        assert found is not None
        assert found.number == 1

    def test_a_client_file_change_alone_is_not_a_new_test_import(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        _, cases = moved()
        versions.save(example(), base=1, author="Dana", note="", golden=cases, source="console")
        newer = example()
        newer["delivery"]["timezone"] = "UTC"
        versions.import_file(newer, "d2", golden=golden(), golden_digest="g1")
        found = versions.golden_file_import()
        assert found is not None
        assert found.number == 1

    def test_a_changed_test_file_is_the_newest_import(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1", golden=golden(), golden_digest="g1")
        versions.import_file(example(), "d1", golden=golden()[:-1], golden_digest="g2")
        found = versions.golden_file_import()
        assert found is not None
        assert found.number == 2


class TestPublish:
    def test_a_version_records_who_when_why_and_what_changed(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1")
        edited = example()
        edited["organisation"]["summary"] = "a made-up library"
        saved = versions.save(
            edited, base=1, author="Dana", note="shorter summary", source="console"
        )
        assert saved.number == 2
        assert (saved.author, saved.note, saved.source) == ("Dana", "shorter summary", "console")
        assert saved.changed == ("organisation.summary",)
        stored = versions.get(2)
        assert stored is not None
        assert stored.created_at == saved.created_at
        assert dict(stored.mapping) == edited
        assert [v.number for v in versions.history()] == [2, 1]

    def test_a_stale_publish_is_refused_with_what_changed(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1")
        first = example()
        first["delivery"]["daily_send_cap"] = 12
        versions.save(first, base=1, author="Dana", note="", source="console")
        second = example()
        second["agent"] = {"name": "Bram"}
        with pytest.raises(SettingsConflict) as refused:
            versions.save(second, base=1, author="Eli", note="", source="console")
        assert refused.value.current == 2
        assert refused.value.changed == ("delivery.daily_send_cap",)
        assert versions.latest_number() == 2

    def test_publishing_from_a_version_that_does_not_exist_is_refused(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        with pytest.raises(SettingsRejected):
            versions.save(example(), base=5, author="Dana", note="", source="console")


class TestWhatAVersionMayHold:
    def test_a_secret_is_named_by_place_and_never_by_value(self) -> None:
        mapping = example()
        mapping["notifications"] = {"api_key": "plain-text-key-1234"}
        mapping["organisation"]["summary"] = "see sk-" + "a1" * 20
        found = secret_problems(mapping)
        assert len(found) == 2
        assert all("plain-text-key" not in line and "a1a1" not in line for line in found)
        assert any(line.startswith("notifications.api_key") for line in found)

    def test_ordinary_slugs_that_end_in_a_key_prefix_are_not_secrets(self) -> None:
        mapping = example()
        mapping["organisation"]["summary"] = (
            "https://example.org/help-desk-frequently-asked-questions "
            "kiosk-registration-questions ask-a-question-about-volunteering"
        )
        assert secret_problems(mapping) == []
        mapping["organisation"]["summary"] = "https://example.org/sk-" + "a1" * 20
        assert secret_problems(mapping)

    def test_a_placeholder_is_not_a_secret(self) -> None:
        mapping = example()
        mapping["notifications"] = {"api_key": "${NOTIFY_KEY}", "urls": ["${ALERT_URL}"]}
        assert secret_problems(mapping) == []

    def test_a_setting_that_only_contains_the_word_tokens_is_not_a_secret(self) -> None:
        mapping = example()
        mapping["knowledge"] = {"whole_max_tokens": 9000}
        assert secret_problems(mapping) == []

    def test_a_url_with_a_password_is_refused(self) -> None:
        mapping = example()
        mapping["organisation"]["summary"] = "https://user:hunter2@example.com/x"
        assert secret_problems(mapping)

    def test_a_publish_with_a_secret_saves_nothing(
        self, versions: SqlAlchemySettingsVersions
    ) -> None:
        versions.import_file(example(), "d1")
        bad = example()
        bad["notifications"] = {"token": "plain-text"}
        with pytest.raises(SettingsRejected):
            versions.save(bad, base=1, author="Dana", note="", source="console")
        assert versions.latest_number() == 1

    def test_a_retired_setting_is_saved_as_the_person_it_means(self) -> None:
        # The console edits the saved mapping, so a version that kept a retired key would
        # bring it back over an administrator's edit.
        retired = example()
        retired["delivery"]["approval_categories"] = ["faq"]
        retired["delivery"]["auto_languages"] = ["en"]
        saved = normalise_mapping(retired)
        assert "approval_categories" not in saved["delivery"]
        assert "auto_languages" not in saved["delivery"]
        faq = next(c for c in saved["triage"]["categories"] if c["name"] == "faq")
        assert not faq.get("auto_answer", False)
        assert saved["triage"]["person_languages"] == ["es"]

    def test_values_that_would_change_on_the_next_read_are_refused(self) -> None:
        with pytest.raises(SettingsRejected):
            normalise_mapping({"when": datetime(2030, 1, 1, tzinfo=UTC)})
        with pytest.raises(SettingsRejected):
            normalise_mapping({"n": float("nan")})
        with pytest.raises(SettingsRejected):
            normalise_mapping(["not", "a", "table"])


class TestToml:
    def test_the_example_file_survives_a_round_trip(self) -> None:
        mapping = example()
        again = tomllib.loads(to_toml(mapping))
        assert again == mapping
        assert ClientConfig.from_mapping(again) == ClientConfig.from_mapping(mapping)

    def test_text_that_needs_quoting_survives(self) -> None:
        mapping = {
            "a": {"quote": 'say "hi"\nthen\tgo', "list": [1, 2.5, True], "empty": {}},
            "b": [{"name": "x y", "tags": ["é"]}, {"name": "z"}],
            "odd key": {"inner.dot": 1},
        }
        assert tomllib.loads(to_toml(mapping)) == mapping
