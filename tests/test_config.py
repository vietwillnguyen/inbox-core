"""The per-client configuration: typed, validated, loadable from TOML or YAML."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

from inbox_core.config import (
    CategoryRule,
    ClientConfig,
    ConfigError,
    Organisation,
    SmokeCheck,
    TriagePolicy,
    load_config,
    migrate_retired_settings,
)

FIXTURES = Path(__file__).parent / "fixtures"
ORIGIN = FIXTURES / "origin_table.toml"


def minimal_policy(**overrides: Any) -> TriagePolicy:
    values: dict[str, Any] = {
        "categories": (
            CategoryRule("faq", "a general question", auto_answer=True),
            CategoryRule("refund", "asks for money back", escalates_to="needs_executive"),
            CategoryRule("other", "anything else"),
            CategoryRule("automated", "not written by a person", escalates_to="skip"),
        ),
        "languages": {"en": "English"},
        "confidence_threshold": 0.6,
        "fallback_category": "other",
    }
    values.update(overrides)
    return TriagePolicy(**values)


def problems_of(build: Any) -> str:
    with pytest.raises(ConfigError) as caught:
        build()
    return str(caught.value)


class TestConstructingInPython:
    def test_a_valid_policy_builds(self) -> None:
        policy = minimal_policy()
        assert policy.category("faq") == CategoryRule("faq", "a general question", True)
        assert policy.category("nope") is None
        assert policy.default_language == "en"
        assert policy.executive_categories == frozenset({"refund"})
        assert policy.skip_categories == frozenset({"automated"})
        assert policy.auto_answer_categories == frozenset({"faq"})

    def test_category_defaults_are_the_safe_ones(self) -> None:
        rule = CategoryRule("other", "anything")
        assert rule.auto_answer is False
        assert rule.escalates_to == "needs_admin"

    def test_languages_are_read_only(self) -> None:
        policy = minimal_policy()
        with pytest.raises(TypeError):
            policy.languages["fr"] = "French"  # type: ignore[index]

    def test_with_threshold_revalidates(self) -> None:
        assert minimal_policy().with_threshold(0.8).confidence_threshold == 0.8
        assert "confidence_threshold" in problems_of(lambda: minimal_policy().with_threshold(0))

    def test_seriousness_order_puts_executive_first_then_admin_then_auto(self) -> None:
        order = minimal_policy().seriousness_order()
        assert order == ("refund", "other", "faq")


class TestValidationRejects:
    def test_auto_answer_without_a_confidence_threshold(self) -> None:
        message = problems_of(lambda: minimal_policy(confidence_threshold=None))
        assert "confidence_threshold" in message
        assert "faq" in message

    def test_a_policy_with_no_auto_answer_may_omit_the_threshold(self) -> None:
        policy = minimal_policy(
            categories=(CategoryRule("other", "anything"),), confidence_threshold=None
        )
        assert policy.confidence_threshold is None

    @pytest.mark.parametrize("threshold", [0.0, -0.1, 1.5, float("nan"), float("inf")])
    def test_a_threshold_outside_zero_to_one(self, threshold: float) -> None:
        assert "confidence_threshold" in problems_of(
            lambda: minimal_policy(confidence_threshold=threshold)
        )

    def test_a_boolean_threshold(self) -> None:
        assert "confidence_threshold" in problems_of(
            lambda: minimal_policy(confidence_threshold=True)
        )

    def test_an_unknown_tier(self) -> None:
        message = problems_of(
            lambda: minimal_policy(
                categories=(
                    CategoryRule("faq", "q", auto_answer=True),
                    CategoryRule("other", "x", escalates_to="needs_ceo"),  # type: ignore[arg-type]
                )
            )
        )
        assert "unknown tier" in message
        assert "needs_ceo" in message

    def test_escalating_to_auto_answer(self) -> None:
        message = problems_of(
            lambda: minimal_policy(
                categories=(
                    CategoryRule("faq", "q", escalates_to="auto_answer"),  # type: ignore[arg-type]
                    CategoryRule("other", "x"),
                )
            )
        )
        assert "auto_answer = true" in message

    @pytest.mark.parametrize("tier", ["needs_executive", "skip"])
    def test_an_auto_answer_category_that_escalates_elsewhere(self, tier: str) -> None:
        message = problems_of(
            lambda: minimal_policy(
                categories=(
                    CategoryRule("faq", "q", auto_answer=True, escalates_to=tier),  # type: ignore[arg-type]
                    CategoryRule("other", "x"),
                )
            )
        )
        assert "faq" in message
        assert tier in message

    def test_duplicate_categories(self) -> None:
        message = problems_of(
            lambda: minimal_policy(
                categories=(
                    CategoryRule("faq", "q", auto_answer=True),
                    CategoryRule("faq", "again"),
                    CategoryRule("other", "x"),
                )
            )
        )
        assert "duplicate category 'faq'" in message

    def test_no_categories(self) -> None:
        assert "at least one category" in problems_of(lambda: minimal_policy(categories=()))

    @pytest.mark.parametrize("name", ["", "Faq", "has space", "9lives", "x" * 65])
    def test_a_bad_category_name(self, name: str) -> None:
        assert "category name" in problems_of(
            lambda: minimal_policy(categories=(CategoryRule(name, "d"), CategoryRule("other", "x")))
        )

    def test_an_empty_description(self) -> None:
        assert "description" in problems_of(
            lambda: minimal_policy(categories=(CategoryRule("other", " "),))
        )

    def test_no_languages(self) -> None:
        assert "language" in problems_of(lambda: minimal_policy(languages={}))

    @pytest.mark.parametrize("code", ["other", "EN", "english", "e"])
    def test_a_bad_or_reserved_language_code(self, code: str) -> None:
        assert code in problems_of(lambda: minimal_policy(languages={code: "Name"}))

    def test_a_fallback_category_that_does_not_exist(self) -> None:
        assert "fallback_category" in problems_of(
            lambda: minimal_policy(fallback_category="missing")
        )

    def test_a_skipped_fallback_category_is_refused(self) -> None:
        assert "fallback_category" in problems_of(
            lambda: minimal_policy(fallback_category="automated")
        )

    def test_the_catch_all_may_be_a_topic_the_assistant_answers(self) -> None:
        # The classifier-outage hand-off sets its tier itself; see the pipeline tests.
        assert minimal_policy(fallback_category="faq").fallback_category == "faq"

    def test_a_person_language_must_be_listed(self) -> None:
        assert "person_languages names unconfigured language 'fr'" in problems_of(
            lambda: minimal_policy(person_languages=("fr",))
        )

    def test_every_problem_is_reported_at_once(self) -> None:
        message = problems_of(
            lambda: minimal_policy(
                categories=(
                    CategoryRule("faq", "q", auto_answer=True),
                    CategoryRule("faq", "q"),
                    CategoryRule("x", "d", escalates_to="nope"),  # type: ignore[arg-type]
                ),
                confidence_threshold=None,
                fallback_category="missing",
            )
        )
        for fragment in ("duplicate", "unknown tier", "confidence_threshold", "fallback"):
            assert fragment in message


class TestLoadingFromFiles:
    def test_toml_loads_into_the_typed_object(self) -> None:
        config = load_config(ORIGIN)
        assert isinstance(config, ClientConfig)
        assert config.organisation == Organisation(
            name="Origin Equivalent",
            summary=(
                "a volunteer-run organisation used to prove the configurable "
                "policy matches the original"
            ),
        )
        assert [rule.name for rule in config.triage.categories][:2] == ["signup", "faq"]
        assert dict(config.triage.languages) == {"en": "English", "vi": "Vietnamese"}

    def test_yaml_loads_to_the_same_object_as_toml(self, tmp_path: Path) -> None:
        import yaml

        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        path = tmp_path / "client.yaml"
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        assert load_config(path) == load_config(ORIGIN)

    def test_from_mapping_equals_load(self) -> None:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        assert ClientConfig.from_mapping(data) == load_config(ORIGIN)

    def test_a_file_that_names_no_person_language_answers_every_language(self) -> None:
        config = load_config(ORIGIN)
        assert config.triage.person_languages == ()
        assert all(config.triage.answers_language(code) for code in config.triage.languages)

    def test_an_unknown_key_is_an_error_not_ignored(self) -> None:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["triage"]["categories"][0]["auto_anwser"] = True
        assert "auto_anwser" in problems_of(lambda: ClientConfig.from_mapping(data))

    def test_a_string_where_a_boolean_belongs_is_an_error(self) -> None:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["triage"]["categories"][0]["auto_answer"] = "yes"
        assert "auto_answer" in problems_of(lambda: ClientConfig.from_mapping(data))

    def test_a_missing_section_is_an_error(self) -> None:
        assert "organisation" in problems_of(lambda: ClientConfig.from_mapping({"triage": {}}))

    def test_wrong_shapes_are_errors(self) -> None:
        assert "triage" in problems_of(
            lambda: ClientConfig.from_mapping({"organisation": {"name": "a", "summary": "b"}})
        )
        assert "categories" in problems_of(
            lambda: ClientConfig.from_mapping(
                {
                    "organisation": {"name": "a", "summary": "b"},
                    "triage": {"categories": "faq", "languages": {"en": "English"}},
                }
            )
        )

    def test_an_unsupported_suffix(self, tmp_path: Path) -> None:
        path = tmp_path / "client.ini"
        path.write_text("[x]", encoding="utf-8")
        assert ".ini" in problems_of(lambda: load_config(path))

    def test_a_missing_file(self, tmp_path: Path) -> None:
        assert "no configuration file" in problems_of(lambda: load_config(tmp_path / "none.toml"))

    def test_malformed_toml_names_the_file(self, tmp_path: Path) -> None:
        path = tmp_path / "broken.toml"
        path.write_text("[triage\n", encoding="utf-8")
        assert "broken.toml" in problems_of(lambda: load_config(path))

    def test_yaml_without_pyyaml_explains_the_extra(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import builtins

        real_import = builtins.__import__

        def no_yaml(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "yaml":
                raise ImportError("no yaml")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", no_yaml)
        path = tmp_path / "client.yml"
        path.write_text("organisation: {}", encoding="utf-8")
        assert "inbox-core[yaml]" in problems_of(lambda: load_config(path))

    def test_organisation_fields_are_required(self) -> None:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["organisation"]["name"] = ""
        assert "organisation.name" in problems_of(lambda: ClientConfig.from_mapping(data))


class TestRemainingShapes:
    def test_a_language_without_a_name(self) -> None:
        assert "needs a name" in problems_of(lambda: minimal_policy(languages={"en": ""}))

    def test_a_non_boolean_auto_answer_from_python(self) -> None:
        assert "auto_answer must be true or false" in problems_of(
            lambda: minimal_policy(
                categories=(CategoryRule("other", "x", auto_answer="yes"),)  # type: ignore[arg-type]
            )
        )

    def test_malformed_yaml_names_the_file(self, tmp_path: Path) -> None:
        path = tmp_path / "broken.yaml"
        path.write_text("organisation: [unclosed\n", encoding="utf-8")
        assert "not valid YAML" in problems_of(lambda: load_config(path))

    def test_yaml_that_is_not_a_mapping(self, tmp_path: Path) -> None:
        path = tmp_path / "list.yaml"
        path.write_text("- a\n- b\n", encoding="utf-8")
        assert "mapping at the top level" in problems_of(lambda: load_config(path))

    def test_a_non_table_root(self) -> None:
        assert "must be a table" in problems_of(
            lambda: ClientConfig.from_mapping(["not", "a", "table"])  # type: ignore[arg-type]
        )

    def test_languages_that_are_not_a_table(self) -> None:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["triage"]["languages"] = ["en"]
        assert "triage.languages" in problems_of(lambda: ClientConfig.from_mapping(data))

    def test_a_category_that_is_not_a_table(self) -> None:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["triage"]["categories"].append("faq")
        assert "triage.categories[11] must be a table" in problems_of(
            lambda: ClientConfig.from_mapping(data)
        )


class TestTemplates:
    def with_templates(self, templates: Any) -> dict[str, Any]:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["templates"] = templates
        return data

    def test_templates_load_and_are_read_only(self) -> None:
        config = ClientConfig.from_mapping(
            self.with_templates({"join": {"en": "Join here.", "vi": "Tham gia."}})
        )
        assert config.templates["join"]["vi"] == "Tham gia."
        with pytest.raises(TypeError):
            config.templates["join"]["en"] = "x"  # type: ignore[index]

    @pytest.mark.parametrize(
        ("templates", "problem"),
        [
            ({"join": {"fr": "Bonjour"}}, "unconfigured language 'fr'"),
            ({"join": {"en": " "}}, "empty text"),
            ({"join": {}}, "at least one"),
            ({"Join Now": {"en": "x"}}, "lower-case identifier"),
            ("join", "templates must be a table"),
        ],
    )
    def test_bad_templates_are_refused(self, templates: Any, problem: str) -> None:
        assert problem in problems_of(
            lambda: ClientConfig.from_mapping(self.with_templates(templates))
        )


class TestShowSources:
    def with_delivery(self, delivery: Any) -> dict[str, Any]:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["delivery"] = delivery
        return data

    def test_sources_are_kept_out_of_replies_unless_a_client_opts_in(self) -> None:
        assert load_config(ORIGIN).delivery.show_sources is False
        assert ClientConfig.from_mapping(self.with_delivery({})).delivery.show_sources is False
        opted_in = ClientConfig.from_mapping(self.with_delivery({"show_sources": True}))
        assert opted_in.delivery.show_sources is True

    def test_a_non_boolean_is_refused(self) -> None:
        assert "delivery.show_sources must be true or false" in problems_of(
            lambda: ClientConfig.from_mapping(self.with_delivery({"show_sources": "yes"}))
        )

    def test_the_links_line_label_defaults_to_more_and_may_be_set_by_language(self) -> None:
        plain = ClientConfig.from_mapping(self.with_delivery({"show_sources": True}))
        assert plain.links_label("en") == "More:"
        assert plain.links_label("xx") == "More:"
        labelled = ClientConfig.from_mapping(
            self.with_delivery({"show_sources": True, "links_label": {"vi": "Xem thêm:"}})
        )
        assert labelled.links_label("vi") == "Xem thêm:"
        assert labelled.links_label("en") == "More:"
        default_set = ClientConfig.from_mapping(
            self.with_delivery({"links_label": {"en": "Read more:"}})
        )
        assert default_set.links_label("vi") == "Read more:"

    @pytest.mark.parametrize(
        ("labels", "problem"),
        [
            ({"en": ""}, "delivery.links_label has an empty label for 'en'"),
            ({"en": "More:\nhttps://x.example"}, "delivery.links_label for 'en' must be one line"),
            ({"en": "x" * 41}, "delivery.links_label for 'en' must be at most 40 characters"),
            ({"fr": "Plus :"}, "delivery.links_label has a label for unconfigured language 'fr'"),
            ("More:", "delivery.links_label must be a table of language = label"),
        ],
    )
    def test_a_bad_label_is_refused(self, labels: Any, problem: str) -> None:
        assert problem in problems_of(
            lambda: ClientConfig.from_mapping(self.with_delivery({"links_label": labels}))
        )


class TestSmokeQuestion:
    """The [smoke] table: the known question the demo's smoke test asks on every channel."""

    def data(self, smoke: object) -> dict[str, Any]:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["smoke"] = smoke
        return data

    def test_it_is_optional(self) -> None:
        assert load_config(ORIGIN).smoke is None

    def test_it_loads_the_question_and_the_phrases(self) -> None:
        config = ClientConfig.from_mapping(
            self.data({"question": "When do you open?", "answer_contains": ["Monday", "9"]})
        )
        assert config.smoke == SmokeCheck("When do you open?", ("Monday", "9"))

    @pytest.mark.parametrize(
        ("smoke", "problem"),
        [
            ({"answer_contains": ["x"]}, "smoke.question must be a non-empty string"),
            ({"question": " ", "answer_contains": ["x"]}, "smoke.question must be a non-empty"),
            ({"question": "q" * 501, "answer_contains": ["x"]}, "at most 500 characters"),
            ({"question": "q"}, "smoke.answer_contains must be a list of at least one"),
            ({"question": "q", "answer_contains": []}, "smoke.answer_contains must be a list"),
            ({"question": "q", "answer_contains": [""]}, "smoke.answer_contains must be a list"),
            ({"question": "q", "answer_contains": "x"}, "smoke.answer_contains must be a list"),
            ({"question": "q", "answer_contains": ["x"], "expect": 1}, "unknown key 'expect'"),
            ("q", "smoke must be a table"),
        ],
    )
    def test_a_wrong_table_is_refused(self, smoke: object, problem: str) -> None:
        assert problem in problems_of(lambda: ClientConfig.from_mapping(self.data(smoke)))

    def test_the_bundled_shop_has_one(self) -> None:
        demo = Path(__file__).parents[1] / "deploy" / "demo" / "client" / "client.toml"
        smoke = load_config(demo).smoke
        assert smoke is not None
        assert smoke.question == "What are your opening hours?"

    def test_the_one_question_form_is_also_the_only_check(self) -> None:
        config = ClientConfig.from_mapping(
            self.data({"question": "When do you open?", "answer_contains": ["Monday"]})
        )
        assert config.smoke_checks == (SmokeCheck("When do you open?", ("Monday",)),)
        assert load_config(ORIGIN).smoke_checks == ()

    def test_more_questions_follow_the_first_in_order(self) -> None:
        config = ClientConfig.from_mapping(
            self.data(
                {
                    "question": "When do you open?",
                    "answer_contains": ["Monday"],
                    "questions": [
                        {"question": "What events are coming up?", "answer_contains": ["Tet"]},
                        {"question": "Where are you?", "answer_contains": ["Hanoi", "Street"]},
                    ],
                }
            )
        )
        assert config.smoke_checks == (
            SmokeCheck("When do you open?", ("Monday",)),
            SmokeCheck("What events are coming up?", ("Tet",)),
            SmokeCheck("Where are you?", ("Hanoi", "Street")),
        )
        assert config.smoke == config.smoke_checks[0]

    def test_the_questions_may_stand_alone(self) -> None:
        config = ClientConfig.from_mapping(
            self.data({"questions": [{"question": "Events?", "answer_contains": ["Tet"]}]})
        )
        assert config.smoke_checks == (SmokeCheck("Events?", ("Tet",)),)
        assert config.smoke == SmokeCheck("Events?", ("Tet",))

    def test_a_config_built_with_only_smoke_keeps_it_as_its_one_check(self) -> None:
        check = SmokeCheck("When?", ("noon",))
        config = load_config(ORIGIN)
        rebuilt = ClientConfig(organisation=config.organisation, triage=config.triage, smoke=check)
        assert rebuilt.smoke_checks == (check,)

    @pytest.mark.parametrize(
        ("smoke", "problem"),
        [
            ({"questions": []}, "smoke.questions must be a list of at least one table"),
            ({"questions": "q"}, "smoke.questions must be a list of at least one table"),
            ({"questions": ["q"]}, "smoke.questions[1] must be a table"),
            (
                {"questions": [{"question": "a", "answer_contains": ["x"]}, {"question": "b"}]},
                "smoke.questions[2].answer_contains must be a list of at least one",
            ),
            (
                {"questions": [{"question": " ", "answer_contains": ["x"]}]},
                "smoke.questions[1].question must be a non-empty string",
            ),
            (
                {"questions": [{"question": "a", "answer_contains": ["x"], "name": "n"}]},
                "smoke.questions[1]: unknown key 'name'",
            ),
            (
                {
                    "answer_contains": ["x"],
                    "questions": [{"question": "a", "answer_contains": ["x"]}],
                },
                "smoke.question must be a non-empty string",
            ),
            (
                {
                    "question": "When do you OPEN?",
                    "answer_contains": ["x"],
                    "questions": [{"question": "when do  you open?", "answer_contains": ["y"]}],
                },
                "smoke names the question 'when do  you open?' twice",
            ),
            (
                {"questions": [{"question": f"q{n}", "answer_contains": ["x"]} for n in range(4)]},
                "smoke names 4 questions; at most 3",
            ),
        ],
    )
    def test_wrong_questions_are_refused(self, smoke: object, problem: str) -> None:
        assert problem in problems_of(lambda: ClientConfig.from_mapping(self.data(smoke)))


class TestRetiredSettingsLoadAsAPerson:
    """A file written before answer by default never sends more after it (the plan's rule)."""

    def legacy(self) -> dict[str, Any]:
        data = tomllib.loads(ORIGIN.read_text(encoding="utf-8"))
        data["triage"]["prices"] = "draft_for_approval"
        data["delivery"] = {
            "mode": "auto",
            "auto_languages": ["en"],
            "approval_categories": ["faq"],
        }
        return data

    def test_a_topic_held_for_approval_becomes_a_person(self) -> None:
        config = ClientConfig.from_mapping(self.legacy())
        assert config.triage.category("faq") is not None
        assert not config.triage.category("faq").auto_answer  # type: ignore[union-attr]
        assert config.triage.category("signup").auto_answer  # type: ignore[union-attr]

    def test_a_price_held_for_approval_becomes_a_person(self) -> None:
        assert ClientConfig.from_mapping(self.legacy()).triage.prices == "always_hand_off"

    def test_a_language_that_drafted_goes_to_a_person(self) -> None:
        config = ClientConfig.from_mapping(self.legacy())
        assert config.triage.person_languages == ("vi",)
        assert config.triage.answers_language("en")
        assert not config.triage.answers_language("vi")

    def test_the_migrated_mapping_has_no_retired_key_and_migrates_to_itself(self) -> None:
        once = migrate_retired_settings(self.legacy())
        assert "approval_categories" not in once["delivery"]
        assert "auto_languages" not in once["delivery"]
        assert once["triage"]["prices"] == "always_hand_off"
        assert once["triage"]["person_languages"] == ["vi"]
        assert migrate_retired_settings(once) == once
        assert ClientConfig.from_mapping(once) == ClientConfig.from_mapping(self.legacy())

    def test_the_migration_leaves_the_files_own_mapping_alone(self) -> None:
        data = self.legacy()
        migrate_retired_settings(data)
        assert data["delivery"]["approval_categories"] == ["faq"]

    def test_a_malformed_retired_value_is_still_reported(self) -> None:
        data = self.legacy()
        data["delivery"]["approval_categories"] = "faq"
        assert "approval_categories" in problems_of(lambda: ClientConfig.from_mapping(data))

    def test_an_explicit_person_language_is_kept_beside_the_migrated_ones(
        self,
    ) -> None:
        data = self.legacy()
        data["triage"]["person_languages"] = ["en"]
        config = ClientConfig.from_mapping(data)
        assert set(config.triage.person_languages) == {"en", "vi"}
