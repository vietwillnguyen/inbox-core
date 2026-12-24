"""A delivery mode per channel and per inbox: the resolution order, and the settings' checks."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from inbox_core.config import ConfigError, load_config
from inbox_core.delivery import (
    CHANNEL_KINDS,
    DeliveryMode,
    DeliveryModes,
    ModeChoice,
    ModeSettings,
    ReleaseRefusedError,
    parse_mode_list,
)
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.messages import IncomingMessage
from inbox_core.testing.fakes import RecordingHandOff
from tests.helpers import message
from tests.test_pipeline import QUESTION, config, harness

OFF, DRAFT, AUTO = DeliveryMode.OFF, DeliveryMode.DRAFT, DeliveryMode.AUTO


def modes(client: ModeSettings, override: ModeSettings | None = None) -> DeliveryModes:
    return DeliveryModes(client, override or ModeSettings())


class TestResolutionOrder:
    CLIENT = ModeSettings(
        mode=DRAFT, channels={"web_widget": AUTO, "email": OFF}, inboxes={"12": AUTO}
    )

    def test_the_inbox_then_the_channel_then_the_mode_for_every_channel(self) -> None:
        resolve = modes(self.CLIENT).resolve
        assert resolve("email", "12") == ModeChoice(AUTO, "client", "inbox 12")
        assert resolve("email", "13") == ModeChoice(OFF, "client", "channel email")
        assert resolve("web_widget", "3") == ModeChoice(AUTO, "client", "channel web_widget")
        assert resolve("messenger", "4") == ModeChoice(DRAFT, "client", "global")

    def test_a_message_from_nowhere_known_takes_the_mode_for_every_channel(self) -> None:
        assert modes(self.CLIENT).resolve() == ModeChoice(DRAFT, "client", "global")
        assert modes(self.CLIENT).resolve("", "99").mode is DRAFT

    def test_a_runtime_mode_for_every_channel_replaces_everything_the_client_sets(self) -> None:
        # The operator's off stops every channel, whatever the client's file says.
        resolve = modes(self.CLIENT, ModeSettings(mode=OFF)).resolve
        for kind in CHANNEL_KINDS:
            assert resolve(kind, "12") == ModeChoice(OFF, "override", "global")

    def test_within_the_runtime_layer_the_most_specific_wins_too(self) -> None:
        override = ModeSettings(mode=DRAFT, channels={"web_widget": AUTO}, inboxes={"5": OFF})
        resolve = modes(self.CLIENT, override).resolve
        assert resolve("web_widget", "5") == ModeChoice(OFF, "override", "inbox 5")
        assert resolve("web_widget", "3") == ModeChoice(AUTO, "override", "channel web_widget")
        assert resolve("email", "12") == ModeChoice(DRAFT, "override", "global")

    def test_a_runtime_off_for_every_channel_beats_every_channel_and_inbox_setting(self) -> None:
        # The kill switch: set-mode off stops the website chat the host set to auto.
        override = ModeSettings(mode=OFF, channels={"web_widget": AUTO}, inboxes={"5": DRAFT})
        resolve = modes(self.CLIENT, override).resolve
        for kind, inbox in (("web_widget", "5"), ("web_widget", "3"), ("email", "12"), ("", "")):
            assert resolve(kind, inbox) == ModeChoice(OFF, "override", "global")

    def test_the_runtime_channel_and_inbox_settings_apply_again_after_off(self) -> None:
        override = ModeSettings(mode=DRAFT, channels={"web_widget": AUTO}, inboxes={"5": DRAFT})
        resolve = modes(self.CLIENT, override).resolve
        assert resolve("web_widget", "3") == ModeChoice(AUTO, "override", "channel web_widget")
        assert resolve("email", "5") == ModeChoice(DRAFT, "override", "inbox 5")

    def test_the_clients_own_off_is_not_a_kill_switch(self) -> None:
        client = ModeSettings(mode=OFF, channels={"web_widget": AUTO}, inboxes={"12": DRAFT})
        resolve = modes(client).resolve
        assert resolve("web_widget", "3") == ModeChoice(AUTO, "client", "channel web_widget")
        assert resolve("email", "12") == ModeChoice(DRAFT, "client", "inbox 12")
        assert resolve("email", "4") == ModeChoice(OFF, "client", "global")

    def test_a_runtime_layer_without_a_global_mode_leaves_the_rest_to_the_client(self) -> None:
        resolve = modes(self.CLIENT, ModeSettings(channels={"messenger": OFF})).resolve
        assert resolve("messenger", "4") == ModeChoice(OFF, "override", "channel messenger")
        assert resolve("email", "12") == ModeChoice(AUTO, "client", "inbox 12")
        assert resolve("instagram", "") == ModeChoice(DRAFT, "client", "global")

    def test_a_runtime_channel_mode_comes_before_the_clients_inbox_mode(self) -> None:
        resolve = modes(self.CLIENT, ModeSettings(channels={"email": DRAFT})).resolve
        assert resolve("email", "12") == ModeChoice(DRAFT, "override", "channel email")

    def test_one_mode_for_every_message_as_before(self) -> None:
        single = DeliveryModes.single(AUTO)
        for kind in ("", *CHANNEL_KINDS):
            assert single.resolve(kind, "7") == ModeChoice(AUTO, "client", "global")

    def test_the_client_layer_must_have_a_mode_for_every_channel(self) -> None:
        with pytest.raises(ValueError, match="every channel"):
            DeliveryModes(ModeSettings(channels={"email": AUTO}))

    def test_the_strictest_mode_counts_every_setting(self) -> None:
        assert modes(ModeSettings(mode=AUTO)).strictest() is AUTO
        assert modes(self.CLIENT).strictest() is OFF
        hidden = modes(ModeSettings(mode=AUTO, inboxes={"2": DRAFT}), ModeSettings(mode=AUTO))
        assert hidden.strictest() is DRAFT


class TestWhereItCameFrom:
    @pytest.mark.parametrize(
        ("choice", "source", "described"),
        [
            (
                ModeChoice(AUTO, "client", "global"),
                "client global",
                "auto, the client's setting for every channel",
            ),
            (
                ModeChoice(DRAFT, "client", "channel email"),
                "client channel email",
                "draft, the client's setting for email",
            ),
            (
                ModeChoice(AUTO, "override", "channel web_widget"),
                "override channel web_widget",
                "auto, the runtime setting for the website chat",
            ),
            (
                ModeChoice(OFF, "override", "inbox 12"),
                "override inbox 12",
                "off, the runtime setting for inbox 12",
            ),
        ],
    )
    def test_the_source_and_its_description(
        self, choice: ModeChoice, source: str, described: str
    ) -> None:
        assert choice.source == source
        assert choice.describe() == described
        assert choice.origin() == described.split(", ", 1)[1]


class TestSettingsChecks:
    def test_an_unknown_channel_is_an_error_not_ignored(self) -> None:
        with pytest.raises(ValueError, match="'webchat', which is not a channel"):
            ModeSettings(mode=AUTO, channels={"webchat": AUTO})

    @pytest.mark.parametrize("key", ["support", "0", "-1", "12a", ""])
    def test_an_inbox_must_be_named_by_its_id(self, key: str) -> None:
        with pytest.raises(ValueError, match="not an inbox id"):
            ModeSettings(mode=AUTO, inboxes={key: AUTO})

    def test_every_problem_is_listed(self) -> None:
        with pytest.raises(ValueError, match="not a channel") as raised:
            ModeSettings(channels={"sms": AUTO}, inboxes={"x": AUTO}, where="delivery")
        assert str(raised.value).count("delivery.") == 2

    def test_the_tables_cannot_be_changed_afterwards(self) -> None:
        settings = ModeSettings(mode=AUTO, channels={"email": DRAFT})
        with pytest.raises(TypeError):
            settings.channels["email"] = AUTO  # type: ignore[index]


class TestRuntimeLists:
    def test_entries_are_read_in_any_spacing(self) -> None:
        assert parse_mode_list(" web_widget=auto , email = draft,", setting="X") == {
            "web_widget": AUTO,
            "email": DRAFT,
        }
        assert parse_mode_list("", setting="X") == {}
        assert parse_mode_list(None, setting="X") == {}

    @pytest.mark.parametrize(
        ("value", "says"),
        [
            ("web_widget", "is not key=mode"),
            ("=auto", "is not key=mode"),
            ("email=sometimes", "must be one of off, draft, auto"),
            ("email=auto,email=draft", "named twice"),
        ],
    )
    def test_anything_unreadable_raises_naming_the_setting(self, value: str, says: str) -> None:
        with pytest.raises(ValueError, match=f"^MODES: .*{says}"):
            parse_mode_list(value, setting="MODES")


def client_file(tmp_path: Path, extra: str) -> Path:
    path = tmp_path / "client.toml"
    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    path.write_text(f"{text}\n{extra}", encoding="utf-8")
    return path


class TestTheClientsFile:
    def test_a_file_with_only_the_mode_delivers_every_channel_in_it(self, tmp_path: Path) -> None:
        delivery = load_config(client_file(tmp_path, "")).delivery
        assert dict(delivery.channels) == {}
        assert dict(delivery.inboxes) == {}
        resolved = DeliveryModes(delivery.modes)
        for kind in ("", *CHANNEL_KINDS):
            assert resolved.resolve(kind, "3") == ModeChoice(delivery.mode, "client", "global")

    def test_channels_and_inboxes_are_read(self, tmp_path: Path) -> None:
        extra = '[delivery.channels]\nweb_widget = "auto"\nemail = "draft"\n'
        extra += '[delivery.inboxes]\n12 = "off"\n'
        delivery = load_config(client_file(tmp_path, extra)).delivery
        assert dict(delivery.channels) == {"web_widget": AUTO, "email": DRAFT}
        assert dict(delivery.inboxes) == {"12": OFF}
        assert DeliveryModes(delivery.modes).resolve("email", "12").source == "client inbox 12"

    @pytest.mark.parametrize(
        ("extra", "problem"),
        [
            (
                '[delivery.channels]\nwebsite = "auto"\n',
                "delivery.channels names 'website', which is not a channel: "
                "use web_widget, messenger, instagram, whatsapp, email or zalo",
            ),
            (
                '[delivery.inboxes]\nsupport = "auto"\n',
                "delivery.inboxes names 'support', which is not an inbox id",
            ),
            (
                '[delivery.channels]\nemail = "sometimes"\n',
                "delivery.channels.email must be one of",
            ),
            ("[delivery.inboxes]\n4 = true\n", "delivery.inboxes.4 must be one of"),
            ("[delivery]\nchannels = 3\n", "delivery.channels must be a table of name = mode"),
        ],
    )
    def test_a_key_that_is_not_a_channel_or_inbox_is_a_clear_error(
        self, tmp_path: Path, extra: str, problem: str
    ) -> None:
        if extra.startswith("[delivery]\n"):
            text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
            path = tmp_path / "client.toml"
            path.write_text(text.replace("[delivery]\n", extra, 1), encoding="utf-8")
        else:
            path = client_file(tmp_path, extra)
        with pytest.raises(ConfigError) as raised:
            load_config(path)
        assert any(found.startswith(problem) for found in raised.value.problems), raised.value


def incoming(text: str, *, kind: str, inbox: str, number: int) -> IncomingMessage:
    return dataclasses.replace(
        message(text, message_id=f"m{number}", thread=f"t{number}"),
        channel_kind=kind,
        inbox=inbox,
    )


class TestThePipeline:
    def test_the_website_chat_answers_while_email_holds_a_draft(self) -> None:
        actions = RecordingHandOff()
        client = config("draft", channels={"web_widget": AUTO})
        h = harness(client=client, handoff_actions=actions)
        web = h.pipeline.process(incoming(QUESTION, kind="web_widget", inbox="3", number=1))
        mail = h.pipeline.process(incoming(QUESTION, kind="email", inbox="5", number=2))
        assert (web.decision, web.delivery, web.mode, web.mode_from) == (
            "answered",
            "sent",
            "auto",
            "client channel web_widget",
        )
        assert (mail.decision, mail.delivery, mail.mode, mail.mode_from) == (
            "answer_held",
            "held",
            "draft",
            "client global",
        )
        assert [reply.thread_key for reply in h.sink.sent] == ["t1"]
        assert [reply.thread_key for reply in h.sink.held] == ["t2"]
        (review,) = [
            r for name, r in actions.calls if r.purpose == "review" and name.endswith("note")
        ]
        assert review.thread_key == "t2"
        assert "Delivery mode: draft, the client's setting for every channel." in review.note

    def test_an_inbox_switched_off_hands_its_messages_to_a_person(self) -> None:
        actions = RecordingHandOff()
        h = harness(client=config("auto", inboxes={"9": OFF}), handoff_actions=actions)
        record = h.pipeline.process(incoming(QUESTION, kind="email", inbox="9", number=1))
        assert (record.decision, record.reason, record.mode_from) == (
            "handed_off",
            "delivery is off",
            "client inbox 9",
        )
        assert h.sink.sent == []
        assert h.sink.held == []
        notes = [r.note for name, r in actions.calls if name == "add_internal_note"]
        assert "Delivery mode: off, the client's setting for inbox 9." in notes[0]

    def test_the_runtime_layer_comes_first(self) -> None:
        override = ModeSettings(channels={"email": AUTO})
        h = harness(client=config("draft"), mode_override=override)
        record = h.pipeline.process(incoming(QUESTION, kind="email", inbox="5", number=1))
        assert (record.decision, record.mode_from) == ("answered", "override channel email")

    def test_a_single_runtime_mode_still_replaces_the_clients(self) -> None:
        h = harness(client=config("auto", channels={"web_widget": AUTO}), mode_override=DRAFT)
        record = h.pipeline.process(incoming(QUESTION, kind="web_widget", inbox="3", number=1))
        assert (record.decision, record.mode_from) == ("answer_held", "override global")

    def test_a_message_without_a_channel_kind_is_recorded_under_the_global_mode(self) -> None:
        h = harness(client=config("auto", channels={"email": DRAFT}))
        record = h.pipeline.process(message(QUESTION))
        assert (record.mode, record.mode_from) == ("auto", "client global")
        assert record.to_dict()["mode_from"] == "client global"

    def test_a_held_draft_is_released_under_its_own_inboxs_mode(self) -> None:
        h = harness(client=config("draft", inboxes={"9": OFF, "3": DRAFT}))
        h.pipeline.process(incoming(QUESTION, kind="web_widget", inbox="3", number=1))
        conversation = h.store.find_conversation("web", "t1")
        assert conversation is not None
        (draft,) = h.pipeline.drafts.pending(conversation.id)
        assert h.pipeline.drafts.mode_for("web_widget", "3").mode is DRAFT
        with pytest.raises(ReleaseRefusedError):
            h.pipeline.drafts.send(draft.id, reviewer="person:1", inbox="9")
        sent = h.pipeline.drafts.send(draft.id, reviewer="person:1", inbox="3")
        assert sent.outcome == "sent_as_written"


class TestTheMessage:
    def test_a_channel_kind_must_be_one_a_mode_can_name(self) -> None:
        with pytest.raises(ValueError, match="channel_kind"):
            dataclasses.replace(message(QUESTION), channel_kind="sms")
