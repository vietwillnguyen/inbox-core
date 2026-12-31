"""Prices, hand-off alerts and out-of-hours replies, in the real Chatwoot of the demo bundle.

The shop answers the prices its knowledge base lists (``triage.prices``), and
the seed configures Chatwoot to tell a person (``deploy/chatwoot/seed_account.rb``):
an automation rule assigns every hand-off and held draft to the owner once it
is open, which makes Chatwoot notify them, a folder lists the conversations
the assistant answered, which the dashboard's open conversations never show,
and the inbox's business hours send an out-of-office message to a visitor who
writes while the shop is closed.

No setting holds an answer by its topic, so a held draft here is an answer in
draft mode, the trial before auto (``website_in_draft_mode``).
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.demo_e2e.bundle import (
    Owner,
    Visitor,
    audit_for,
    quiet_for,
    rails,
    save_settings_table,
    settings_table,
    until,
)

HOLDING = "This one needs a person"
AWAY = "The Quillmoor Cycle Works team is away right now"
ANSWERED = "Where is the shop exactly?"
"""A question the assistant answers on its own, from the knowledge base."""


def only_record(person: Visitor) -> dict[str, Any]:
    (record,) = until(lambda: audit_for(person.conversation_id or 0))
    return record


def notifications(owner: Owner) -> list[dict[str, Any]]:
    response = owner.call("GET", "/notifications")
    response.raise_for_status()
    found: list[dict[str, Any]] = response.json()["data"]["payload"]
    return found


def assignment_notified(owner: Owner, conversation_id: int) -> bool:
    return any(
        n["primary_actor_id"] == conversation_id
        and n["notification_type"] == "conversation_assignment"
        for n in notifications(owner)
    )


def assigned_to(owner: Owner, conversation_id: int) -> int | None:
    """The person a conversation is assigned to; a pending one shows the bot, which is no one."""
    meta = owner.conversation(conversation_id)["meta"]
    if meta.get("assignee_type") != "User":
        return None
    return int(meta["assignee"]["id"])


def listed(owner: Owner, method: str, path: str, body: Any = None) -> set[int]:
    """The conversations one of the dashboard's lists shows, asked for as it asks."""
    response = owner.call(method, path, body)
    response.raise_for_status()
    found = response.json()
    return {int(c["id"]) for c in found.get("data", found)["payload"]}


@pytest.fixture
def website_in_draft_mode(bundle: dict[str, str]) -> Iterator[None]:
    """The website inbox in draft mode, so the assistant's answer there is held for a person."""
    delivery = settings_table("delivery")
    inboxes = {**delivery.get("inboxes", {}), bundle["CHATWOOT_INBOX_ID"]: "draft"}
    save_settings_table("delivery", {**delivery, "inboxes": inboxes}, "website in draft mode")
    yield
    save_settings_table("delivery", delivery, "website back in its own mode")


class TestPrices:
    def test_a_listed_price_is_answered_with_its_page(
        self, visitor: Callable[[], Visitor], owner: Owner
    ) -> None:
        person = visitor()
        person.say("How much does a basic service cost?")
        (reply,) = until(person.replies)
        assert "A basic service costs £45" in reply
        assert reply.endswith("\n\nMore: https://quillmoor-cycles.example/prices")
        record = only_record(person)
        assert (record["category"], record["tier"], record["decision"]) == (
            "faq",
            "auto_answer",
            "answered",
        )
        assert record["sources"][0] == "QCW-31"
        assert "price:stated" in record["tags"]
        assert "handoff" not in owner.conversation(person.conversation_id or 0)["labels"]

    @pytest.mark.parametrize(
        "question",
        [
            "Is there a discount on a full service if I bring two bikes?",
            "Would you do a basic service for £30 instead?",
        ],
    )
    def test_anything_else_about_money_goes_to_a_person(
        self, visitor: Callable[[], Visitor], question: str
    ) -> None:
        person = visitor()
        person.say(question)
        (reply,) = until(person.replies)
        assert HOLDING in reply
        assert "£" not in reply
        record = only_record(person)
        assert (record["tier"], record["decision"]) == ("needs_executive", "handed_off")
        assert record["reason"] == "mentions money or a commitment"


class TestTellingAPerson:
    def test_a_hand_off_is_assigned_to_the_owner_who_is_notified(
        self, visitor: Callable[[], Visitor], owner: Owner, bundle: dict[str, str]
    ) -> None:
        admin = int(bundle["CHATWOOT_ADMIN_USER_ID"])
        person = visitor()
        person.say("Can I book my bike in for a service next Thursday morning?")
        (reply,) = until(person.replies)
        assert HOLDING in reply
        conversation_id = person.conversation_id or 0
        assert until(lambda: assigned_to(owner, conversation_id) == admin, timeout=60)
        found = until(
            lambda: [
                n
                for n in notifications(owner)
                if n["primary_actor_id"] == conversation_id
                and n["notification_type"] == "conversation_assignment"
            ],
            timeout=60,
        )
        assert len(found) == 1
        conversation = owner.conversation(conversation_id)
        assert conversation["status"] == "open"
        assert "handoff" in conversation["labels"]
        # The service did not assign it (no INBOX_CORE_ASSIGNEE_ID): Chatwoot's rule did.
        assert only_record(person)["handoff_failures"] == []

    @pytest.mark.usefixtures("website_in_draft_mode")
    def test_a_held_draft_is_assigned_and_notified_too(
        self, visitor: Callable[[], Visitor], owner: Owner, bundle: dict[str, str]
    ) -> None:
        admin = int(bundle["CHATWOOT_ADMIN_USER_ID"])
        person = visitor()
        person.say(ANSWERED)
        conversation_id = until(lambda: person.conversation_id)
        assert only_record(person)["decision"] == "answer_held"
        until(lambda: "draft-pending" in owner.conversation(conversation_id)["labels"])
        assert until(lambda: assigned_to(owner, conversation_id) == admin, timeout=60)
        assert until(
            lambda: [
                n
                for n in notifications(owner)
                if n["primary_actor_id"] == conversation_id
                and n["notification_type"] == "conversation_assignment"
            ],
            timeout=60,
        )
        assert person.replies() == []

    def test_an_answered_question_is_not_assigned(
        self, visitor: Callable[[], Visitor], owner: Owner
    ) -> None:
        person = visitor()
        person.say("Where is the shop exactly?")
        until(person.replies)
        conversation_id = person.conversation_id or 0
        assert assigned_to(owner, conversation_id) is None
        assert not [n for n in notifications(owner) if n["primary_actor_id"] == conversation_id]


class TestWhereTheOwnerFindsIt:
    """An answered conversation stays pending, the bot's queue, and assigned to nobody.

    The dashboard opens its conversation list on open conversations (the status
    it keeps in the owner's settings, open until they pick another), and no tab
    of those lists a pending one; the seed gives the owner a folder that does.
    """

    def test_an_answered_question_is_in_the_owners_folder_for_the_assistant(
        self, visitor: Callable[[], Visitor], owner: Owner
    ) -> None:
        person = visitor()
        person.say("Where is the shop exactly?")
        until(person.replies)
        conversation_id = person.conversation_id or 0
        assert owner.conversation(conversation_id)["status"] == "pending"
        for tab in ("me", "unassigned", "all"):
            opened = listed(owner, "GET", f"/conversations?assignee_type={tab}&status=open")
            assert conversation_id not in opened
        folders = owner.call("GET", "/custom_filters?filter_type=conversation")
        folders.raise_for_status()
        (folder,) = [f for f in folders.json() if f["name"] == "With the assistant"]
        # What the dashboard asks when the owner opens the folder in the sidebar.
        shown = listed(owner, "POST", "/conversations/filter?page=1", folder["query"])
        assert conversation_id in shown


CHECK_PREFIX = "inbox-core-check-"
"""How the smoke test names its visitors (deploy/demo/smoke.py, check_traffic.rb)."""
HAND_OFF = "Can I book my bike in for a service next Thursday morning?"


@pytest.fixture
def owner_online(bundle: dict[str, str]) -> Iterator[None]:
    """The owner online, so the inbox's auto-assignment gives them the next conversation.

    Chatwoot's auto-assignment (assignment V2, on by default) gives the website
    inbox's open, unassigned conversations to an agent online oldest first, and
    without an assignment policy at most five to one agent in five minutes
    (``AutoAssignment::RateLimiter``). The ones earlier tests left open and
    unassigned are resolved first and the owner's count is emptied, so the next
    conversation does not wait behind them.
    """
    account, admin = int(bundle["CHATWOOT_ACCOUNT_ID"]), int(bundle["CHATWOOT_ADMIN_USER_ID"])
    inbox = int(bundle["CHATWOOT_INBOX_ID"])
    # update_all runs no callbacks on purpose: resolving through the model
    # enqueues an assignment job, and while one is queued or running Chatwoot
    # enqueues no other for the inbox (AssignmentJob.enqueue_for_inbox), so the
    # next conversation could open after that job's scan and never be assigned.
    # Chatwoot counts an agent online while their presence's time is recent:
    # one far ahead holds for the test, as the dashboard's heartbeat would.
    rails(
        f"inbox = Inbox.find({inbox})\n"
        "inbox.conversations.unassigned.open"
        ".update_all(status: Conversation.statuses[:resolved], updated_at: Time.current)\n"
        "::Redis::Alfred.delete("
        f"format(Redis::RedisKeys::ASSIGNMENT_KEY, inbox_id: inbox.id, agent_id: {admin}))\n"
        f"::Redis::Alfred.zadd(OnlineStatusTracker.presence_key({account}, 'User'),"
        f" Time.now.to_i + 900, {admin})\n"
        f"OnlineStatusTracker.set_status({account}, {admin}, 'online')"
    )
    yield
    rails(
        f"::Redis::Alfred.zadd(OnlineStatusTracker.presence_key({account}, 'User'), 0, {admin})\n"
        f"OnlineStatusTracker.set_status({account}, {admin}, 'offline')"
    )


@pytest.fixture
def without_the_hand_off_rule() -> Iterator[None]:
    """The seed's hand-off rule off, so only the inbox's auto-assignment can assign."""
    rails("AutomationRule.find_by!(name: 'inbox-core hand-off').update!(active: false)")
    yield
    rails("AutomationRule.find_by!(name: 'inbox-core hand-off').update!(active: true)")


class TestAChannelCheckTellsNobody:
    """The smoke test's own conversations are assigned to no one, so no one is notified.

    Its visitor is named ``inbox-core-check-...``; anyone else, in the same
    hand-off or held draft, is assigned and notified (``TestTellingAPerson``).
    """

    def check_visitor(self, bundle: dict[str, str]) -> Visitor:
        return Visitor(
            bundle["CHAT_ORIGIN"],
            bundle["CHATWOOT_WEBSITE_TOKEN"],
            name=CHECK_PREFIX + secrets.token_hex(8),
        )

    def assert_told_nobody(self, owner: Owner, conversation_id: int) -> None:
        quiet_for(
            lambda: (
                assigned_to(owner, conversation_id) is not None
                or assignment_notified(owner, conversation_id)
            ),
            20,
        )

    def assert_rule_assigns_no_check(
        self, bundle: dict[str, str], owner: Owner, question: str, decision: str
    ) -> None:
        person = self.check_visitor(bundle)
        person.say(question)
        conversation_id = until(lambda: person.conversation_id)
        record = only_record(person)
        assert record["decision"] == decision
        assert record["notifications"] == []
        conversation = owner.conversation(conversation_id)
        assert conversation["meta"]["sender"]["name"].startswith(CHECK_PREFIX)
        assert until(lambda: owner.conversation(conversation_id)["status"] == "open")
        self.assert_told_nobody(owner, conversation_id)

    def test_the_hand_off_rule_assigns_no_check_handed_off(
        self, bundle: dict[str, str], owner: Owner
    ) -> None:
        self.assert_rule_assigns_no_check(bundle, owner, HAND_OFF, "handed_off")

    @pytest.mark.usefixtures("website_in_draft_mode")
    def test_the_hand_off_rule_assigns_no_check_held_draft(
        self, bundle: dict[str, str], owner: Owner
    ) -> None:
        self.assert_rule_assigns_no_check(bundle, owner, ANSWERED, "answer_held")

    @pytest.mark.usefixtures("owner_online", "without_the_hand_off_rule")
    def test_auto_assignment_gives_a_check_to_no_one_online(
        self, bundle: dict[str, str], visitor: Callable[[], Visitor], owner: Owner
    ) -> None:
        admin = int(bundle["CHATWOOT_ADMIN_USER_ID"])
        anyone = visitor()
        anyone.say(HAND_OFF)
        assert only_record(anyone)["decision"] == "handed_off"
        assert until(
            lambda: assigned_to(owner, anyone.conversation_id or 0) == admin, timeout=60
        ), "the inbox's auto-assignment gave an ordinary hand-off to no one online"
        person = self.check_visitor(bundle)
        person.say(HAND_OFF)
        conversation_id = until(lambda: person.conversation_id)
        assert only_record(person)["decision"] == "handed_off"
        assert until(lambda: owner.conversation(conversation_id)["status"] == "open")
        self.assert_told_nobody(owner, conversation_id)


HOURS = """
inbox = Inbox.find({inbox})
puts inbox.working_hours.order(:day_of_week).map {{ |h|
  h.slice('day_of_week', 'closed_all_day', 'open_all_day', 'open_hour', 'open_minutes',
          'close_hour', 'close_minutes')
}}.to_json
"""

SET_TODAY = """
inbox = Inbox.find({inbox})
today = Time.zone.now.in_time_zone(inbox.timezone).to_date.wday
inbox.working_hours.find_by(day_of_week: today).update!({change})
"""

RESTORE = """
inbox = Inbox.find({inbox})
JSON.parse({rows!r}).each {{ |row|
  inbox.working_hours.find_by(day_of_week: row['day_of_week']).update!(row)
}}
"""


@pytest.fixture
def saved_hours(bundle: dict[str, str]) -> Iterator[str]:
    inbox = bundle["CHATWOOT_INBOX_ID"]
    rows = rails(HOURS.format(inbox=inbox)).strip().splitlines()[-1]
    yield inbox
    rails(RESTORE.format(inbox=inbox, rows=rows))


def set_today(inbox: str, change: str) -> None:
    rails(SET_TODAY.format(inbox=inbox, change=change))


class TestOutOfHours:
    def test_the_inbox_has_the_shops_hours(self, saved_hours: str) -> None:
        rows = json.loads(rails(HOURS.format(inbox=saved_hours)).strip().splitlines()[-1])
        by_day = {row["day_of_week"]: row for row in rows}
        assert by_day[0]["closed_all_day"]
        assert by_day[1]["closed_all_day"]
        assert (by_day[2]["open_hour"], by_day[2]["close_hour"]) == (8, 18)
        assert (by_day[6]["open_hour"], by_day[6]["close_hour"]) == (9, 16)
        settings = rails(
            f"i = Inbox.find({saved_hours}); "
            "puts [i.working_hours_enabled, i.timezone, i.out_of_office_message].to_json"
        )
        enabled, zone, text = json.loads(settings.strip().splitlines()[-1])
        assert (enabled, zone) == (True, "Europe/London")
        assert text.startswith(AWAY)

    def test_a_visitor_who_writes_while_the_shop_is_closed_is_told_and_still_answered(
        self, visitor: Callable[[], Visitor], saved_hours: str
    ) -> None:
        set_today(saved_hours, "closed_all_day: true, open_all_day: false")
        person = visitor()
        person.say("What are your opening hours?")
        until(lambda: any(text.startswith(AWAY) for text in person.everything()))
        (reply,) = until(person.replies)
        assert "Tuesday to Friday from 8am to 6pm" in reply
        # Once a day per conversation, not on every message.
        person.say("And where is the shop?")
        until(lambda: len(person.replies()) == 2)
        assert sum(text.startswith(AWAY) for text in person.everything()) == 1

    def test_a_visitor_who_writes_while_the_shop_is_open_is_not(
        self, visitor: Callable[[], Visitor], saved_hours: str
    ) -> None:
        set_today(saved_hours, "open_all_day: true, closed_all_day: false")
        person = visitor()
        person.say("What are your opening hours?")
        until(person.replies)
        assert not any(text.startswith(AWAY) for text in person.everything())
