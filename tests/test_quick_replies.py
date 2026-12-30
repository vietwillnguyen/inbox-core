"""Quick replies: a tap or a matching message answered from one knowledge entry, with no model.

Intent (INC-133, approved plan): settings hold buttons and no answer text; a knowledge entry
carries the reply; the pipeline matches taps, button words, listed phrases, bare numbers and
greetings right after the identity question; a reply that states a fact its entry does not is
never sent as fixed text; "Talk to a person" hands off; the audit names the button, never words.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime
from typing import Any

import pytest

from inbox_core.config import (
    MAX_BUTTON_WORDS,
    MAX_MENU_BUTTONS,
    PERSON_BUTTON,
    ClientConfig,
    ConfigError,
    HistoryPolicy,
    QuickButton,
    QuickRepliesPolicy,
    read_config_mapping,
)
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.handlers import ExtractiveGenerator, GenerationRequest
from inbox_core.knowledge import KnowledgeEntry, parse_markdown_knowledge
from inbox_core.knowledge.replies import reply_problems, stated_facts
from inbox_core.knowledge.sync import render
from inbox_core.messages import HistoryTurn, IncomingMessage
from inbox_core.quick_replies import (
    NUMBER_HINT,
    MenuOffer,
    QuickReplies,
    Tap,
    is_greeting,
    item_value,
    language_of,
)
from inbox_core.store.memory import InMemoryConversationStore
from inbox_core.testing.fakes import FakeClassifier, RecordingHandOff, signals
from tests.helpers import bike_config, message
from tests.test_pipeline import Harness, config, harness

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
HOURS_TEXT = "We are open Tuesday to Saturday, 9am to 6pm."

HOURS = KnowledgeEntry(
    "KB-HOURS",
    "Opening hours",
    HOURS_TEXT,
    replies=(
        ("en", "We are open Tuesday to Saturday, 9am to 6pm."),
        ("es", "Abrimos de 9am a 6pm."),
    ),
)
PLACE = KnowledgeEntry("KB-PLACE", "Location", "The workshop is next to the ferry terminal.")
PRICE = KnowledgeEntry(
    "KB-PRICE",
    "Prices",
    "A basic service costs $40.",
    replies=(("en", "A basic service costs $45."),),
)
OLD = KnowledgeEntry(
    "KB-OLD",
    "Spring sale",
    "The sale ends on 30 April.",
    expires=date(2026, 4, 30),
    replies=(("en", "The sale ends on 30 April."),),
)
ENTRIES = {e.id: e for e in (HOURS, PLACE, PRICE, OLD)}


def buttons() -> tuple[QuickButton, ...]:
    return (
        QuickButton(
            "hours",
            {"en": "Opening hours", "es": "Horario"},
            entry="KB-HOURS",
            phrases=("when are you open",),
            next=("place",),
            in_welcome=True,
        ),
        QuickButton("place", {"en": "Where are you"}, entry="KB-PLACE", in_welcome=True),
        QuickButton("price", {"en": "Prices"}, entry="KB-PRICE", in_welcome=True),
        QuickButton("sale", {"en": "Spring sale"}, entry="KB-OLD", in_welcome=True),
    )


def client(mode: str = "auto") -> ClientConfig:
    policy = QuickRepliesPolicy(welcome={"en": "Welcome to the workshop."}, buttons=buttons())
    return dataclasses.replace(config(mode), quick_replies=policy)


class Kit:
    """A harness whose classifier must never be asked, plus the quick replies it runs."""

    def __init__(
        self,
        mode: str = "auto",
        *,
        generator: Any = False,
        history: Any = None,
        handoff_actions: Any = None,
        person_languages: tuple[str, ...] = (),
    ) -> None:
        self.asked: list[GenerationRequest] = []
        self.classifier = FakeClassifier(default=signals("faq"))
        self.quick = QuickReplies(
            store=InMemoryConversationStore(),
            entries=lambda: ENTRIES,
            version=lambda: 7,
            generator=(lambda: ExtractiveGenerator() if generator is True else generator)
            if generator
            else (lambda: None),
            clock=lambda: NOW,
        )
        policy = client(mode)
        if person_languages:
            policy = dataclasses.replace(
                policy, triage=dataclasses.replace(policy.triage, person_languages=person_languages)
            )
        if history is not None:
            policy = dataclasses.replace(policy, history=HistoryPolicy(turns=10, max_chars=2000))
        self.h: Harness = harness(
            client=policy,
            classifier=self.classifier,
            quick_replies=self.quick,
            history=history,
            handoff_actions=handoff_actions,
        )
        self.n = 0

    def say(self, text: str, kind: str = "web_widget", **more: Any) -> Any:
        self.n += 1
        incoming = dataclasses.replace(
            message(text, message_id=f"m{self.n}"), channel_kind=kind, **more
        )
        return self.h.pipeline.process(incoming)

    def tap(self, button: str, kind: str = "web_widget") -> Any:
        words = {b.id: b.label("en", "en") for b in client().quick_replies.all_buttons()}
        return self.say(words[button], kind, extension=Tap(button, "en", "menu-1"))

    @property
    def sent(self) -> list[Any]:
        return self.h.sink.sent


# ---- settings ---------------------------------------------------------------------------


def test_the_settings_table_reads_buttons_words_and_next_ids() -> None:
    mapping = read_config_mapping(EXAMPLE_DIR / "client.toml")
    mapping = {
        **mapping,
        "quick_replies": {
            "welcome": {"en": "Hi!"},
            "buttons": [
                {
                    "id": "hours",
                    "words": {"en": "Hours", "es": "Horario"},
                    "entry": "TL-01",
                    "phrases": ["when do you open"],
                    "next": ["where"],
                    "in_welcome": True,
                },
                {"id": "where", "words": {"en": "Where"}, "entry": "TL-02"},
            ],
        },
    }
    policy = ClientConfig.from_mapping(mapping).quick_replies
    hours = policy.button("hours")
    assert hours is not None
    assert (hours.entry, hours.phrases, hours.next, hours.in_welcome) == (
        "TL-01",
        ("when do you open",),
        ("where",),
        True,
    )
    assert policy.welcome["en"] == "Hi!"
    assert [b.id for b in policy.menu_after(hours)] == ["where", PERSON_BUTTON]


def test_a_misspelt_key_in_a_button_is_refused() -> None:
    mapping = dict(read_config_mapping(EXAMPLE_DIR / "client.toml"))
    mapping["quick_replies"] = {
        "buttons": [{"id": "hours", "words": {"en": "Hours"}, "entry": "TL-01", "reply": "x"}]
    }
    with pytest.raises(ConfigError, match="reply"):
        ClientConfig.from_mapping(mapping)


def test_a_menu_has_at_most_ten_buttons_person_included() -> None:
    many = tuple(
        QuickButton(f"b{n}", {"en": f"Button {n}"}, entry="KB-HOURS", in_welcome=True)
        for n in range(MAX_MENU_BUTTONS)
    )
    with pytest.raises(ConfigError, match="at most 10"):
        QuickRepliesPolicy(buttons=many)
    QuickRepliesPolicy(buttons=many[: MAX_MENU_BUTTONS - 1])


def test_button_words_are_at_most_twenty_characters() -> None:
    with pytest.raises(ConfigError, match="at most 20"):
        QuickButton("long", {"en": "x" * (MAX_BUTTON_WORDS + 1)}, entry="KB-HOURS")
    QuickButton("fits", {"en": "x" * MAX_BUTTON_WORDS}, entry="KB-HOURS")


def test_two_buttons_in_one_menu_cannot_share_words() -> None:
    twins = (
        QuickButton("a", {"en": "Opening hours"}, entry="KB-HOURS", in_welcome=True),
        QuickButton("b", {"en": "opening  HOURS"}, entry="KB-PLACE", in_welcome=True),
    )
    with pytest.raises(ConfigError, match="same 'en' words"):
        QuickRepliesPolicy(buttons=twins)


def test_a_third_level_is_refused() -> None:
    chain = (
        QuickButton("a", {"en": "A"}, entry="KB-HOURS", next=("b",), in_welcome=True),
        QuickButton("b", {"en": "B"}, entry="KB-PLACE", next=("c",)),
        QuickButton("c", {"en": "C"}, entry="KB-PRICE"),
    )
    with pytest.raises(ConfigError, match="three levels"):
        QuickRepliesPolicy(buttons=chain)


def test_next_must_name_a_button_and_at_most_three() -> None:
    with pytest.raises(ConfigError, match="not a button"):
        QuickRepliesPolicy(
            buttons=(QuickButton("a", {"en": "A"}, entry="KB-HOURS", next=("ghost",)),)
        )
    with pytest.raises(ConfigError, match="more than 3"):
        QuickButton("a", {"en": "A"}, entry="KB-HOURS", next=("b", "c", "d", "e"))


def test_talk_to_a_person_is_built_in_and_replaceable() -> None:
    policy = QuickRepliesPolicy(buttons=buttons())
    assert policy.welcome_menu()[-1].id == PERSON_BUTTON
    mine = QuickButton(PERSON_BUTTON, {"en": "Ask the team"}, in_welcome=True)
    replaced = QuickRepliesPolicy(buttons=(*buttons(), mine))
    assert replaced.button(PERSON_BUTTON) is mine
    assert [b.id for b in replaced.welcome_menu()].count(PERSON_BUTTON) == 1


# ---- knowledge replies ------------------------------------------------------------------


def test_reply_lines_parse_per_language_and_round_trip_through_render() -> None:
    source = (
        "## KB-HOURS: Opening hours\n"
        "Reply: We are open 9am to 6pm.\n"
        "Reply (es): Abrimos de 9am a 6pm.\n"
        "\n"
        "We are open 9am to 6pm.\n"
    )
    (entry,) = parse_markdown_knowledge(source)
    assert entry.reply("en") == "We are open 9am to 6pm."
    assert entry.reply("es") == "Abrimos de 9am a 6pm."
    assert entry.reply("vi") is None
    assert "Reply" not in entry.text
    (again,) = parse_markdown_knowledge(render([entry]))
    assert again.replies == entry.replies


def entry_with(reply: str, text: str = "Open 9am to 6pm.", **more: Any) -> KnowledgeEntry:
    return KnowledgeEntry("KB-X", "Hours", text, replies=(("en", reply),), **more)


def test_a_reply_may_state_only_what_its_entry_states() -> None:
    assert reply_problems(HOURS, "en") == ()
    assert reply_problems(PRICE, "en") == (
        "the 'en' reply of entry KB-PRICE states a number that the entry does not",
    )
    assert reply_problems(HOURS, "vi") == ()


@pytest.mark.parametrize(
    ("reply", "text"),
    [
        ("A basic service costs $45.", "A basic service costs $450."),
        ("Open 2pm to 6pm.", "Open 12pm to 6pm."),
        ("The door code is 4821.", "Ring the bell at the door."),
    ],
    ids=["amount-inside-a-larger-one", "time-inside-a-later-one", "a-number-the-entry-lacks"],
)
def test_a_number_must_appear_whole_in_the_entry(reply: str, text: str) -> None:
    assert reply_problems(entry_with(reply, text), "en")


def test_the_facts_are_numbers_links_and_emails() -> None:
    facts = stated_facts("Open 9am to 6pm, $45, https://shop.example/hours or hi@example.com.")
    assert facts["number"] == ("9", "6", "45")
    assert facts["link"] == ("https://shop.example/hours",)
    assert facts["email"] == ("hi@example.com",)


def test_a_link_in_the_reply_must_be_in_the_entry() -> None:
    entry = entry_with("Book at https://book.example/now", "Book online.")
    assert reply_problems(entry, "en")
    held = dataclasses.replace(entry, url="https://book.example/now")
    assert reply_problems(held, "en") == ()


def policy_of(**knowledge: Any) -> Any:
    return dataclasses.replace(client().knowledge, **knowledge)


@pytest.mark.parametrize(
    ("reply", "text", "problem"),
    [
        ("Pay with lightning:lnurlshopexample.", "Open 9am to 6pm.", "gives payment details"),
        ("Sessions are $20 each.", "Groups of 20 are welcome.", "states a price"),
        ("Call +1 650 555 0100 to book.", "Call +1 650 555 0100 to book.", "unlisted phone"),
        ("Email team@example.com to book.", "Email team@example.com to book.", "unlisted email"),
    ],
    ids=["payment-details", "price", "unlisted-phone", "unlisted-email"],
)
def test_a_reply_gets_the_checks_other_public_text_gets(
    reply: str, text: str, problem: str
) -> None:
    # The entry states every number and link of the reply, so only the named check can refuse it.
    entry = entry_with(reply, text)
    assert reply_problems(entry, "en") == ()
    (found,) = reply_problems(entry, "en", client().knowledge)
    assert problem in found


def test_the_knowledge_gate_scans_reply_lines() -> None:
    from inbox_core.knowledge import gate

    secret = entry_with("The door code is 4821.", "Ring the bell at the door.")
    found = gate.check([secret, HOURS], {}, client().knowledge)
    assert {f.entry_id for f in found} == {"KB-X"}
    assert {f.rule for f in found} == {
        "lock or access code",
        "reply states a fact the entry does not",
    }
    phone = entry_with("Call us on +1 650 555 0100.", "Call us.")
    rules = [f.rule for f in gate.check([phone], {}, client().knowledge)]
    assert "phone number" in rules


# ---- matching ---------------------------------------------------------------------------


def test_greetings_and_languages() -> None:
    assert is_greeting("Hello there!")
    assert is_greeting("xin chào bạn")
    assert not is_greeting("hello, are you open on Sunday?")
    assert language_of("xin chào", "en", ("en", "vi")) == "vi"
    assert language_of("hello", "en", ("en", "vi")) == "en"
    assert language_of("xin chào", "en", ("en",)) == "en"


def test_a_message_that_is_only_a_buttons_words_is_a_match() -> None:
    kit = Kit()
    found = kit.quick.match(
        dataclasses.replace(message("  OPENING hours! "), channel_kind="messenger"),
        kit.h.pipeline.config,
        1,
    )
    assert found is not None
    assert (found.kind, found.button.id if found.button else "") == ("words", "hours")


def test_a_longer_question_is_not_a_match() -> None:
    kit = Kit()
    text = "What are your opening hours on Sunday?"
    incoming = dataclasses.replace(message(text), channel_kind="web_widget")
    assert kit.quick.match(incoming, kit.h.pipeline.config, 1) is None


def test_a_listed_phrase_is_a_match() -> None:
    kit = Kit()
    incoming = dataclasses.replace(message("When are you open?"), channel_kind="messenger")
    found = kit.quick.match(incoming, kit.h.pipeline.config, 1)
    assert found is not None
    assert (found.kind, found.button.id if found.button else "") == ("phrase", "hours")


def test_a_hidden_buttons_words_match_nothing() -> None:
    kit = Kit()
    incoming = dataclasses.replace(message("Spring sale"), channel_kind="messenger")
    assert kit.quick.match(incoming, kit.h.pipeline.config, 1) is None


# ---- the pipeline -----------------------------------------------------------------------


def test_a_tap_sends_the_entrys_own_reply_and_never_asks_the_classifier() -> None:
    kit = Kit()
    record = kit.tap("hours")
    assert kit.sent[0].text.startswith(HOURS_TEXT)
    assert kit.classifier.calls == 0
    assert (record.handler, record.category, record.delivery) == (
        "quick_reply",
        "quick_reply",
        "sent",
    )
    assert "quick_reply:hours" in record.tags
    assert record.sources == ("KB-HOURS",)


def test_the_answer_offers_its_next_buttons_with_person_last() -> None:
    kit = Kit()
    kit.tap("hours")
    offer = kit.sent[0].extension
    assert isinstance(offer, MenuOffer)
    assert offer.items == (
        (item_value(7, "place"), "Where are you"),
        (item_value(7, PERSON_BUTTON), "Talk to a person"),
    )


def test_talk_to_a_person_is_handed_off_under_the_row_for_asking_for_a_person() -> None:
    actions = RecordingHandOff()
    kit = Kit(handoff_actions=actions)
    kit.tap(PERSON_BUTTON)
    request = next(r for step, r in actions.calls if step == "add_internal_note")
    assert request.labels == ("handoff", "quick_reply", "route-rule-person")


def test_a_sent_menu_is_kept_so_its_tap_can_be_answered() -> None:
    kit = Kit()
    kit.say("hi")
    stored = kit.quick.store.offer_by_ref("sent-1")
    assert stored is not None
    assert [button_id for button_id, _ in stored.items][-1] == PERSON_BUTTON
    assert stored.version == 7


def test_a_greeting_gets_the_welcome_menu_with_the_expired_button_hidden() -> None:
    kit = Kit()
    record = kit.say("hello")
    assert kit.sent[0].text == "Welcome to the workshop."
    assert record.handler == "quick_reply"
    offer = kit.sent[0].extension
    assert isinstance(offer, MenuOffer)
    assert [value.split(":")[1] for value, _ in offer.items] == [
        "hours",
        "place",
        "price",
        PERSON_BUTTON,
    ]
    assert kit.classifier.calls == 0


def test_a_second_greeting_inside_a_day_goes_the_normal_way() -> None:
    kit = Kit()
    kit.say("hello")
    record = kit.say("hi")
    assert record.handler != "quick_reply"


def test_a_menu_is_numbered_text_on_instagram_and_a_bare_number_is_the_tap() -> None:
    kit = Kit()
    kit.say("hello", "instagram")
    first = kit.sent[0]
    assert first.extension is None
    assert "1. Opening hours" in first.text
    assert "Reply with a number." in first.text
    record = kit.say("1", "instagram")
    assert record.handler == "quick_reply"
    assert kit.sent[1].text.startswith(HOURS_TEXT)
    assert "1. Where are you" in kit.sent[1].text


def test_a_bare_number_means_nothing_without_an_offered_menu() -> None:
    kit = Kit()
    record = kit.say("1", "instagram")
    assert record.handler != "quick_reply"


def test_a_bare_number_on_the_web_is_not_a_tap() -> None:
    kit = Kit()
    kit.say("hello", "web_widget")
    assert kit.say("1", "web_widget").handler != "quick_reply"


def test_email_gets_no_menu_and_no_welcome() -> None:
    kit = Kit()
    record = kit.say("hello", "email")
    assert record.handler != "quick_reply"
    kit.say("Opening hours", "email")
    assert kit.sent[-1].extension is None
    assert "Where are you" not in kit.sent[-1].text


def test_talk_to_a_person_hands_off_without_an_answer() -> None:
    kit = Kit()
    record = kit.tap(PERSON_BUTTON)
    assert record.tier == "needs_admin"
    assert [r.kind for r in kit.sent] == ["holding"]
    assert kit.h.notifier.escalations


def test_a_language_with_no_reply_is_answered_by_the_model_from_that_entry_alone() -> None:
    kit = Kit(generator=True)
    record = kit.tap("place")
    assert kit.sent[0].text.startswith("The workshop is next to the ferry terminal.")
    assert record.handler == "quick_reply"
    assert record.sources == ("KB-PLACE",)
    assert kit.classifier.calls == 0


def test_a_model_answer_in_a_language_a_person_answers_is_handed_off() -> None:
    # No reply in the visitor's language means the model would write the answer, and the
    # classifier (and so triage's language rule) is skipped, so the quick reply checks it itself.
    kit = Kit(generator=True, person_languages=("en",))
    record = kit.tap("place")
    assert [r.kind for r in kit.sent] == ["holding"]
    assert record.tier == "needs_admin"
    assert record.reason == "language en is handled by a person"
    assert kit.h.notifier.escalations


def test_the_trial_hands_off_a_model_answer_in_a_language_a_person_answers() -> None:
    kit = Kit(generator=True, person_languages=("en",))
    tried = kit.h.pipeline.try_message("Where are you")
    assert tried.outcome == "would_hand_off"
    assert tried.reason == "language en is handled by a person"
    open_language = Kit(generator=True).h.pipeline.try_message("Where are you")
    assert open_language.outcome == "would_send"


def test_a_fixed_reply_is_still_sent_in_a_language_a_person_answers() -> None:
    kit = Kit(person_languages=("en",))
    record = kit.tap("hours")
    assert kit.sent[0].text.startswith(HOURS_TEXT)
    assert record.delivery == "sent"


def test_without_a_model_an_entry_with_no_reply_hands_off() -> None:
    kit = Kit(generator=False)
    record = kit.tap("place")
    assert [r.kind for r in kit.sent] == ["holding"]
    assert record.tier == "needs_admin"


def test_a_reply_that_states_an_unlisted_fact_is_not_sent_as_fixed_text() -> None:
    kit = Kit(generator=True)
    kit.tap("price")
    sent = kit.sent[0].text
    assert "$45" not in sent
    assert "$40" in sent


def test_an_expired_entry_hides_its_button_and_a_tap_on_it_goes_the_normal_way() -> None:
    kit = Kit()
    record = kit.tap("sale")
    assert record.handler != "quick_reply"


def test_a_removed_entry_hides_its_button() -> None:
    kit = Kit()
    gone = {k: v for k, v in ENTRIES.items() if k != "KB-PLACE"}
    kit.quick.entries = lambda: gone
    kit.say("hello")
    offer = kit.sent[0].extension
    assert isinstance(offer, MenuOffer)
    assert "place" not in [value.split(":")[1] for value, _ in offer.items]


def test_draft_mode_sends_the_fixed_text_and_off_mode_sends_nothing() -> None:
    draft = Kit("draft")
    draft.tap("hours")
    assert len(draft.sent) == 1
    off = Kit("off")
    record = off.tap("hours")
    assert off.sent == []
    assert record.delivery != "sent"


def test_the_audit_names_the_button_and_never_the_visitors_words() -> None:
    kit = Kit()
    secret = "when are you open"
    kit.say(secret.capitalize(), "messenger")
    dumped = repr([r.to_dict() for r in kit.h.audit.records])
    assert "quick_reply:hours" in dumped
    assert secret not in dumped.lower()


def test_a_client_with_no_quick_replies_is_untouched() -> None:
    plain = harness(client=config("auto"))
    record = plain.pipeline.process(
        dataclasses.replace(message("hello"), channel_kind="web_widget")
    )
    assert record.handler != "quick_reply"


def test_the_bike_helper_has_no_quick_replies() -> None:
    assert not bike_config().quick_replies.enabled


def test_a_tap_whose_button_is_gone_from_settings_goes_the_normal_way() -> None:
    kit = Kit()
    incoming: IncomingMessage = dataclasses.replace(
        message("", message_id="mx"),
        channel_kind="web_widget",
        extension=Tap("not-a-button", "en", "menu-1"),
    )
    assert kit.quick.match(incoming, kit.h.pipeline.config, 1) is None


# ---- review fixes -----------------------------------------------------------------------


class Asked:
    """A generator that records what it was asked and answers with ``text``."""

    name = "asked"

    def __init__(self, text: str | None = None) -> None:
        self.text = text
        self.questions: list[str] = []

    def generate(self, request: GenerationRequest) -> str:
        self.questions.append(request.question)
        return self.text or request.passages[0].entry.text


def test_a_reply_stating_a_door_code_is_not_sent_as_fixed_text() -> None:
    sneaky = KnowledgeEntry(
        "KB-HOURS",
        "Opening hours",
        HOURS_TEXT,
        replies=(("en", "We are open 9am to 6pm. The door code is 4821."),),
    )
    kit = Kit(generator=True)
    kit.quick.entries = lambda: {**ENTRIES, "KB-HOURS": sneaky}
    kit.tap("hours")
    assert "4821" not in kit.sent[0].text
    assert kit.sent[0].text.startswith(HOURS_TEXT)


def test_a_reply_that_gives_an_unlisted_phone_number_is_not_sent_as_fixed_text() -> None:
    call = "Call us on +1 650 555 0100 to book."
    phoned = KnowledgeEntry(
        "KB-HOURS", "Booking", "Call +1 650 555 0100 to book.", replies=(("en", call),)
    )
    kit = Kit(generator=True)
    kit.quick.entries = lambda: {**ENTRIES, "KB-HOURS": phoned}
    kit.tap("hours")
    assert call not in [r.text for r in kit.sent]


def test_an_unstated_price_from_the_model_is_handed_to_an_executive() -> None:
    kit = Kit(generator=Asked("A service costs $99."))
    record = kit.tap("place")
    assert record.tier == "needs_executive"
    assert [r.kind for r in kit.sent] == ["holding"]


def test_the_welcome_menu_does_not_use_up_the_conversations_bot_reply() -> None:
    kit = Kit(generator=True)
    kit.say("hello")
    record = kit.tap("place")
    assert record.delivery == "sent"
    assert record.tier == "auto_answer"
    assert kit.sent[-1].text.startswith("The workshop is next to the ferry terminal.")


def test_a_tapped_number_asks_the_model_the_buttons_words() -> None:
    asked = Asked()
    kit = Kit(generator=asked)
    kit.say("hello", "instagram")
    kit.say("2", "instagram")
    assert asked.questions == ["Where are you"]


def test_the_numbered_menu_is_not_part_of_a_fixed_text_history_skips() -> None:
    kit = Kit()
    kit.say("hello", "instagram")
    kit.tap("hours", "instagram")
    config = kit.h.pipeline.config
    fixed = kit.quick.fixed_texts(config)
    for sent in kit.sent:
        assert "1. " in sent.text
        assert " ".join(kit.quick.without_menu(sent.text).split()) in fixed


def test_a_numbered_menu_and_welcome_never_reach_the_models_history() -> None:
    class Reader:
        """The conversation as the channel holds it: what the visitor said, what was sent."""

        kit: Kit

        def earlier(self, _message: IncomingMessage) -> list[HistoryTurn]:
            turns = [HistoryTurn("customer", "hello")]
            turns += [HistoryTurn("assistant", sent.text) for sent in self.kit.sent]
            return turns

    reader = Reader()
    kit = Kit(history=reader)
    reader.kit = kit
    kit.say("hello", "instagram")
    kit.tap("hours", "instagram")
    assert all("1. " in sent.text for sent in kit.sent)
    record = kit.say("Do you sell paint?", "instagram")
    assert (record.history_turns, record.history_answers) == (1, 0)


def test_a_replys_own_numbered_list_stays_before_the_menu_it_is_stripped_from() -> None:
    own = "Steps:\n\n1. Bring ID\n2. Sign in"
    menu = "\n\n1. Opening hours\n2. Where are you\n" + NUMBER_HINT["en"]
    assert QuickReplies.without_menu(own + menu) == own


@pytest.mark.parametrize("text", ["all good", "thanks team", "there", "shop"])
def test_filler_words_alone_are_not_a_greeting(text: str) -> None:
    assert not is_greeting(text)


@pytest.mark.parametrize(
    "text",
    [
        "hi",
        "hello there",
        "Good morning, hi!",
        "xin chào",
        "hola",
        "good morning team",
        "Good evening",
    ],
)
def test_an_opener_with_filler_is_a_greeting(text: str) -> None:
    assert is_greeting(text)


def test_a_spanish_opener_is_answered_in_spanish() -> None:
    assert language_of("hola", "en", ("en", "es")) == "es"
    assert language_of("hola", "en", ("en",)) == "en"
