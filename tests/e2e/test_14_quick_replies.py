"""Quick replies on Chatwoot v4.20.3: a website tap end to end, and what Meta is sent.

Intent (approved plan): a visitor taps a button in the widget and is answered from one
knowledge entry with no model; Messenger and WhatsApp draw the same buttons from Chatwoot's
own ``input_select`` message and send a tap back as the button's words.

The tap test runs against the real widget, Chatwoot and service: the service posts an
``input_select`` message, the widget's own API submits a value, and Chatwoot sends the signed
``message_updated`` the service answers. The Meta test runs Chatwoot's own sending code in a
``rails runner`` with the HTTP call to Meta replaced by a recorder, so nothing reaches Meta.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.e2e.stack import Visitor, audit_for, quiet_for, rails, stack, until

pytestmark = pytest.mark.usefixtures("mode")
MODE = "auto"


@pytest.fixture(scope="module", autouse=True)
def quick_replies() -> Iterator[None]:
    stack("quick", "on")
    yield
    stack("quick", "off")


def first_menu(person: Visitor) -> dict[str, Any]:
    return until(lambda: next(iter(person.menus()), None), timeout=30)


def test_a_greeting_gets_the_menu_and_a_tap_is_answered_from_the_entry(
    visitor: Callable[[], Visitor],
) -> None:
    person = visitor()
    person.say("hello")
    menu = first_menu(person)
    assert menu["content"] == "Welcome to the Brambleford Tool Library."
    items = menu["content_attributes"]["items"]
    assert [i["title"] for i in items] == [
        "Opening hours",
        "Where are you",
        "How to join",
        "Talk to a person",
    ]
    hours = items[0]
    person.submit(int(menu["id"]), hours["title"], hours["value"])
    answers = until(lambda: person.replies()[1:] or None, timeout=30)
    assert (
        answers[0] == "We are open on Wednesdays from 5pm to 8pm and on Saturdays from 10am to 2pm."
    )
    follow_up = until(lambda: next(iter(person.menus()[1:]), None), timeout=10)
    assert [i["title"] for i in follow_up["content_attributes"]["items"]] == [
        "Where are you",
        "Talk to a person",
    ]
    conversation_id = person.conversation_id or 0
    records = until(
        lambda: [r for r in audit_for(conversation_id) if "quick_reply:hours" in r["tags"]],
        timeout=10,
    )
    assert [(r["handler"], r["delivery"], r["sources"]) for r in records] == [
        ("quick_reply", "sent", ["TL-01"])
    ]
    assert "hours" not in json.dumps({k: v for k, v in records[0].items() if k != "tags"})


def test_a_second_submission_of_the_same_menu_is_not_answered_twice(
    visitor: Callable[[], Visitor],
) -> None:
    person = visitor()
    person.say("hello")
    menu = first_menu(person)
    item = menu["content_attributes"]["items"][1]
    person.submit(int(menu["id"]), item["title"], item["value"])
    until(lambda: person.replies()[1:] or None, timeout=30)
    answered = len(person.replies())
    other = menu["content_attributes"]["items"][0]
    person.submit(int(menu["id"]), item["title"], item["value"])
    person.submit(int(menu["id"]), other["title"], other["value"])
    quiet_for(lambda: len(person.replies()) == answered, 3)


def test_a_button_with_no_reply_is_answered_from_its_entry_by_the_assistant(
    visitor: Callable[[], Visitor],
) -> None:
    person = visitor()
    person.say("hello")
    menu = first_menu(person)
    join = menu["content_attributes"]["items"][2]
    person.submit(int(menu["id"]), join["title"], join["value"])
    answers = until(lambda: person.replies()[1:] or None, timeout=30)
    assert "photo ID" in answers[0]


def ruby_json(script: str) -> Any:
    return json.loads(rails(script).strip().splitlines()[-1])


RECORDER = """
module Recorded
  CALLS = []
end
HTTParty.singleton_class.class_eval do
  def post(url, options = {})
    Recorded::CALLS << { 'url' => url.to_s, 'body' => JSON.parse(options[:body].to_s) }
    OpenStruct.new(success?: true, parsed_response: { 'messages' => [{ 'id' => 'wamid.example' }] },
                   body: '{}', code: 200)
  end
end
"""


def test_chatwoot_sends_the_menu_to_messenger_and_whatsapp_as_each_draws_buttons() -> None:
    script = (
        RECORDER
        + """
items = [{ title: 'Opening hours', value: 'v1:hours' },
         { title: 'Where are you', value: 'v1:where' },
         { title: 'Talk to a person', value: 'v1:person' }]
message = Message.new(content: 'Choose one:', content_type: 'input_select',
                      content_attributes: { items: items }, message_type: :outgoing)
fb = Facebook::SendOnFacebookService.allocate
fb.define_singleton_method(:message) { message }
fb.define_singleton_method(:contact) { OpenStruct.new(get_source_id: ->(_id) { 'psid-example' }) }
fb.define_singleton_method(:inbox) { OpenStruct.new(id: 1) }
fb.define_singleton_method(:merge_human_agent_tag) { |p| p.merge(messaging_type: 'RESPONSE') }
messenger = fb.send(:fb_text_message_params)
wa = Whatsapp::Providers::WhatsappCloudService.new(
  whatsapp_channel: OpenStruct.new(provider_config: { 'api_key' => 'x', 'phone_number_id' => '1' })
)
wa.send_message('+15555550100', message)
puts({ messenger: messenger, whatsapp: Recorded::CALLS.last }.to_json)
"""
    )
    found = ruby_json(script)
    quick = found["messenger"]["message"]["quick_replies"]
    # Messenger sends back the button's title as its payload: a tap is the words.
    assert [q["title"] for q in quick] == ["Opening hours", "Where are you", "Talk to a person"]
    assert [q["payload"] for q in quick] == [q["title"] for q in quick]
    interactive = found["whatsapp"]["body"]["interactive"]
    assert interactive["type"] == "button"
    buttons = interactive["action"]["buttons"]
    assert [b["reply"]["title"] for b in buttons] == [
        "Opening hours",
        "Where are you",
        "Talk to a person",
    ]
