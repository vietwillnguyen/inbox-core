"""A delivery mode per channel and per inbox in the Chatwoot service, over a fake Chatwoot."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from inbox_core.chatwoot.__main__ import main
from inbox_core.chatwoot.app import mode_overrides
from inbox_core.chatwoot.meta import RELAY_ATTRIBUTE, ZALO_CHANNEL, channel_of
from inbox_core.chatwoot.service import CHANNEL_KINDS_BY_TYPE, channel_kind
from inbox_core.chatwoot.settings import SettingsError
from inbox_core.delivery import CHANNEL_KINDS, DeliveryMode, ModeSettings
from inbox_core.examples.demo import EXAMPLE_DIR
from tests.chatwoot.conftest import Stack, build_stack, message_payload
from tests.chatwoot.fake import ADMIN_TOKEN
from tests.chatwoot.test_tab import bearer, drafts, first_draft, send, session_of

QUESTION = "What are your opening hours?"
EMAIL = "Channel::Email"
WEB = 10
MAIL = 30
MAIL_INBOX = 2


def ask(
    stack: Stack,
    conversation_id: int,
    message_id: int,
    *,
    channel: str,
    inbox: int,
    attributes: dict[str, Any] | None = None,
) -> Any:
    stack.chatwoot.conversation(
        conversation_id, channel=channel, inbox=inbox, attributes=attributes
    )
    stack.visitor_says(conversation_id, message_id, QUESTION)
    return stack.audit.records[-1]


def client_file(tmp_path: Path, extra: str) -> str:
    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    path = tmp_path / "client-with-modes.toml"
    path.write_text(f"{text}\n{extra}", encoding="utf-8")
    return str(path)


class TestOneDeployment:
    def test_the_website_chat_answers_while_an_email_inbox_holds_a_draft(
        self, tmp_path: Path
    ) -> None:
        stack = build_stack(tmp_path, mode="auto", env={"INBOX_CORE_MODE_CHANNELS": "email=draft"})
        try:
            web = ask(stack, WEB, 100, channel="Channel::WebWidget", inbox=1)
            mail = ask(stack, MAIL, 300, channel=EMAIL, inbox=MAIL_INBOX)
            assert (web.decision, web.mode, web.mode_from) == (
                "answered",
                "auto",
                "override global",
            )
            assert (mail.decision, mail.mode, mail.mode_from) == (
                "answer_held",
                "draft",
                "override channel email",
            )
            (answer,) = stack.chatwoot.public_messages(WEB)
            assert "Saturdays" in answer
            assert stack.chatwoot.public_messages(MAIL) == []
            (note,) = stack.chatwoot.notes(MAIL)
            assert note.startswith("inbox-core drafted a reply and is holding it for review")
            assert note.endswith("Delivery mode: draft, the runtime setting for email.")
            assert stack.chatwoot.notes(WEB)[-1].endswith(
                "Delivery mode: auto, the runtime setting for every channel."
            )
        finally:
            stack.parts.store.close()

    def test_a_zalo_mode_reaches_only_conversations_the_relay_opened(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="auto", env={"INBOX_CORE_MODE_CHANNELS": "zalo=draft"})
        try:
            relayed = ask(
                stack,
                50,
                500,
                channel="Channel::Api",
                inbox=5,
                attributes={RELAY_ATTRIBUTE: "zalo"},
            )
            other = ask(stack, 51, 510, channel="Channel::Api", inbox=6)
            assert (relayed.decision, relayed.mode, relayed.mode_from) == (
                "answer_held",
                "draft",
                "override channel zalo",
            )
            assert (other.decision, other.mode, other.mode_from) == (
                "answered",
                "auto",
                "override global",
            )
            assert stack.chatwoot.public_messages(50) == []
            assert len(stack.chatwoot.public_messages(51)) == 1
        finally:
            stack.parts.store.close()

    def test_an_inbox_setting_beats_its_channels(self, tmp_path: Path) -> None:
        stack = build_stack(
            tmp_path,
            mode="draft",
            env={
                "INBOX_CORE_MODE_CHANNELS": "web_widget=auto",
                "INBOX_CORE_MODE_INBOXES": "4=draft",
            },
        )
        try:
            first = ask(stack, 11, 110, channel="Channel::WebWidget", inbox=1)
            second = ask(stack, 12, 120, channel="Channel::WebWidget", inbox=4)
            assert (first.decision, first.mode_from) == ("answered", "override channel web_widget")
            assert (second.decision, second.mode_from) == ("answer_held", "override inbox 4")
        finally:
            stack.parts.store.close()

    def test_the_clients_file_sets_modes_by_channel_without_a_runtime_mode(
        self, tmp_path: Path
    ) -> None:
        config = client_file(
            tmp_path, '[delivery.channels]\nemail = "draft"\nweb_widget = "auto"\n'
        )
        stack = build_stack(tmp_path, mode="", env={"INBOX_CORE_CONFIG": config})
        try:
            web = ask(stack, WEB, 100, channel="Channel::WebWidget", inbox=1)
            mail = ask(stack, MAIL, 300, channel=EMAIL, inbox=MAIL_INBOX)
            assert (web.decision, web.mode_from) == ("answered", "client channel web_widget")
            assert (mail.decision, mail.mode_from) == ("answer_held", "client channel email")
        finally:
            stack.parts.store.close()

    def test_a_whatsapp_inbox_takes_the_mode_set_for_the_whatsapp_channel(
        self, tmp_path: Path
    ) -> None:
        config = client_file(tmp_path, '[delivery.channels]\nwhatsapp = "draft"\n')
        stack = build_stack(tmp_path, mode="", env={"INBOX_CORE_CONFIG": config})
        try:
            record = ask(stack, 13, 130, channel="Channel::Whatsapp", inbox=6)
            assert (record.decision, record.mode_from) == ("answer_held", "client channel whatsapp")
        finally:
            stack.parts.store.close()

    def test_a_persons_reply_is_recorded_under_its_inboxs_mode(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="auto", env={"INBOX_CORE_MODE_INBOXES": "2=draft"})
        try:
            stack.chatwoot.conversation(MAIL, channel=EMAIL, inbox=MAIL_INBOX)
            stack.chatwoot.message(301, MAIL, "We open at 9.", message_type=1, sender_type="User")
            stack.webhook(
                message_payload(
                    MAIL,
                    301,
                    "We open at 9.",
                    message_type="outgoing",
                    sender_type="user",
                    inbox=MAIL_INBOX,
                    channel=EMAIL,
                )
            )
            record = stack.audit.records[-1]
            assert (record.decision, record.mode, record.mode_from) == (
                "person_replied",
                "draft",
                "override inbox 2",
            )
        finally:
            stack.parts.store.close()


class TestTheDraftTab:
    def test_shows_the_conversations_mode_and_where_it_was_set(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="auto", env={"INBOX_CORE_MODE_CHANNELS": "email=draft"})
        try:
            ask(stack, MAIL, 300, channel=EMAIL, inbox=MAIL_INBOX)
            session = session_of(stack, ADMIN_TOKEN)
            listed = drafts(stack, session, MAIL).json()
            assert (listed["mode"], listed["mode_from"]) == (
                "draft",
                "the runtime setting for email",
            )
            assert listed["drafts"][0]["held_because"] == "draft mode"
            stack.chatwoot.conversation(WEB, inbox=1)
            web = drafts(stack, session, WEB).json()
            assert (web["mode"], web["mode_from"]) == (
                "auto",
                "the runtime setting for every channel",
            )
            draft = first_draft(stack, session, MAIL)
            sent = send(stack, session, draft, conversation_id=MAIL)
            assert sent.status_code == 200, sent.text
            assert len(stack.chatwoot.public_messages(MAIL)) == 1
        finally:
            stack.parts.store.close()

    def test_a_send_is_refused_when_its_own_inbox_is_off(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="draft")
        try:
            ask(stack, MAIL, 300, channel=EMAIL, inbox=MAIL_INBOX)
            pipeline = stack.parts.pipeline
            # A restart with the email channel switched off; the website chat is not.
            pipeline._live = dataclasses.replace(
                pipeline._live,
                modes=type(pipeline.modes)(
                    pipeline.modes.client,
                    ModeSettings(mode=DeliveryMode.AUTO, channels={"email": DeliveryMode.OFF}),
                ),
            )
            session = session_of(stack, ADMIN_TOKEN)
            draft = first_draft(stack, session, MAIL)
            refused = send(stack, session, draft, conversation_id=MAIL)
            assert (refused.status_code, refused.json()) == (409, {"error": "delivery is off"})
            assert stack.chatwoot.public_messages(MAIL) == []
            response = stack.client.get(
                f"/tab/conversations/{MAIL}/drafts", headers=bearer(session)
            )
            assert response.json()["mode"] == "off"
        finally:
            stack.parts.store.close()


def store_down(stack: Stack) -> None:
    def down(*args: object, **kwargs: object) -> object:
        raise ConnectionError("database unavailable")

    stack.parts.store.is_handled = down  # type: ignore[method-assign,assignment]


class TestTheServiceDownFallback:
    def test_sends_nothing_in_an_inbox_that_is_off_and_holds_on_elsewhere(
        self, tmp_path: Path
    ) -> None:
        stack = build_stack(tmp_path, mode="auto", env={"INBOX_CORE_MODE_CHANNELS": "email=off"})
        try:
            store_down(stack)
            stack.chatwoot.conversation(MAIL, channel=EMAIL, inbox=MAIL_INBOX)
            stack.visitor_says(MAIL, 300, QUESTION)
            stack.chatwoot.conversation(WEB, inbox=1)
            stack.visitor_says(WEB, 100, QUESTION)
            assert stack.chatwoot.public_messages(MAIL) == []
            (holding,) = stack.chatwoot.public_messages(WEB)
            assert "A volunteer will read your message" in holding
            assert stack.chatwoot.conversations[MAIL]["status"] == "open"
        finally:
            stack.parts.store.close()

    def test_holds_back_when_the_webhook_does_not_say_where_it_came_from(
        self, tmp_path: Path
    ) -> None:
        stack = build_stack(tmp_path, mode="auto", env={"INBOX_CORE_MODE_INBOXES": "8=off"})
        try:
            store_down(stack)
            stack.chatwoot.conversation(WEB, inbox=1)
            stack.chatwoot.message(100, WEB, QUESTION)
            payload = message_payload(WEB, 100, QUESTION)
            del payload["conversation"]["channel"]
            stack.webhook(payload)
            # Some inbox is off, and this one may be it: the fallback sends nothing.
            assert stack.chatwoot.public_messages(WEB) == []
            assert stack.chatwoot.conversations[WEB]["status"] == "open"
        finally:
            stack.parts.store.close()


class TestRuntimeSettings:
    def test_are_empty_by_default(self) -> None:
        assert mode_overrides({}).empty
        assert mode_overrides({"INBOX_CORE_MODE": "draft"}) == ModeSettings(mode=DeliveryMode.DRAFT)

    def test_an_unknown_global_mode_still_reads_as_off(self) -> None:
        assert mode_overrides({"INBOX_CORE_MODE": "sometimes"}).mode is DeliveryMode.OFF

    @pytest.mark.parametrize(
        ("env", "says"),
        [
            ({"INBOX_CORE_MODE_CHANNELS": "webchat=auto"}, "INBOX_CORE_MODE_CHANNELS: channels"),
            ({"INBOX_CORE_MODE_CHANNELS": "email"}, "INBOX_CORE_MODE_CHANNELS: 'email'"),
            ({"INBOX_CORE_MODE_INBOXES": "support=auto"}, "INBOX_CORE_MODE_INBOXES: inboxes"),
            ({"INBOX_CORE_MODE_INBOXES": "3=maybe"}, "INBOX_CORE_MODE_INBOXES: the mode"),
        ],
    )
    def test_a_list_that_cannot_be_used_stops_the_service(
        self, tmp_path: Path, env: dict[str, str], says: str
    ) -> None:
        with pytest.raises(SettingsError, match=f"^{says}"):
            mode_overrides(env)
        with pytest.raises(SettingsError, match=f"^{says}"):
            build_stack(tmp_path, env=env)

    def test_every_chatwoot_type_maps_to_a_kind_a_mode_can_name(self) -> None:
        assert set(CHANNEL_KINDS_BY_TYPE.values()) == set(CHANNEL_KINDS)
        assert channel_kind(ZALO_CHANNEL) == "zalo"  # a conversation the Zalo relay opened
        assert channel_kind("Channel::Api") == ""  # any other API inbox has no kind
        assert channel_kind("Channel::Sms") == ""

    def test_only_a_conversation_with_the_relays_mark_is_read_as_zalos(self) -> None:
        assert channel_of("Channel::Api", {RELAY_ATTRIBUTE: "zalo"}) == ZALO_CHANNEL
        assert channel_of("Channel::Api", {RELAY_ATTRIBUTE: "other"}) == "Channel::Api"
        assert channel_of("Channel::Api", {}) == "Channel::Api"
        assert channel_of("Channel::Email", {RELAY_ATTRIBUTE: "zalo"}) == "Channel::Email"


class TestTheModesCommand:
    def test_prints_every_channel_and_each_inbox_asked(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.delenv("INBOX_CORE_CONFIG", raising=False)
        monkeypatch.setenv("INBOX_CORE_MODE", "draft")
        monkeypatch.setenv("INBOX_CORE_MODE_CHANNELS", "web_widget=auto")
        monkeypatch.setenv("INBOX_CORE_MODE_INBOXES", "7=off")
        assert (
            main(["modes", "--inbox", "3:Channel::WebWidget", "--inbox", "7:Channel::Email"]) == 0
        )
        report = json.loads(capsys.readouterr().out)
        assert report["every_channel"] == {
            "mode": "draft",
            "from": "override global",
            "said": "the runtime setting for every channel",
        }
        assert report["channels"]["web_widget"]["from"] == "override channel web_widget"
        assert report["channels"]["email"]["mode"] == "draft"
        assert [(i["id"], i["channel"], i["mode"], i["from"]) for i in report["inboxes"]] == [
            (3, "web_widget", "auto", "override channel web_widget"),
            (7, "email", "off", "override inbox 7"),
        ]

    def test_reports_the_modes_of_the_newest_saved_version_not_the_mounted_file(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        import copy

        from sqlalchemy import create_engine

        from inbox_core.config import read_config_mapping
        from inbox_core.settings_versions import SqlAlchemySettingsVersions
        from inbox_core.store.sqlalchemy import create_schema

        for name in ("INBOX_CORE_MODE", "INBOX_CORE_MODE_CHANNELS", "INBOX_CORE_MODE_INBOXES"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv("INBOX_CORE_CONFIG", raising=False)
        url = f"sqlite:///{tmp_path / 'modes.db'}"
        monkeypatch.setenv("INBOX_CORE_DATABASE_URL", url)
        changed = copy.deepcopy(dict(read_config_mapping(EXAMPLE_DIR / "client.toml")))
        changed["delivery"]["channels"] = {"email": "off"}
        engine = create_engine(url)
        create_schema(engine)
        SqlAlchemySettingsVersions(engine).save(
            changed, base=0, author="Dana", note="", source="console"
        )
        engine.dispose()
        assert main(["modes"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["channels"]["email"]["mode"] == "off"
        assert report["channels"]["web_widget"]["mode"] == "draft"

    def test_refuses_settings_it_cannot_use(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setenv("INBOX_CORE_MODE_CHANNELS", "sms=auto")
        with pytest.raises(SystemExit) as exited:
            main(["modes"])
        assert exited.value.code == 2
        assert "INBOX_CORE_MODE_CHANNELS" in capsys.readouterr().err

    def test_refuses_an_inbox_without_its_id(self) -> None:
        with pytest.raises(SystemExit):
            main(["modes", "--inbox", "web:Channel::WebWidget"])


class TestTheQuestionsCommand:
    """The deploy gate asks the questions the running service holds, not the file's."""

    def test_prints_the_questions_of_the_newest_saved_version_not_the_mounted_file(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        import copy

        from sqlalchemy import create_engine

        from inbox_core.config import read_config_mapping
        from inbox_core.settings_versions import SqlAlchemySettingsVersions
        from inbox_core.store.sqlalchemy import create_schema

        monkeypatch.delenv("INBOX_CORE_CONFIG", raising=False)
        url = f"sqlite:///{tmp_path / 'questions.db'}"
        monkeypatch.setenv("INBOX_CORE_DATABASE_URL", url)
        assert main(["questions"]) == 0
        assert json.loads(capsys.readouterr().out) == []
        changed = copy.deepcopy(dict(read_config_mapping(EXAMPLE_DIR / "client.toml")))
        changed["smoke"] = {"question": "Where is the library?", "answer_contains": ["Maple"]}
        engine = create_engine(url)
        create_schema(engine)
        SqlAlchemySettingsVersions(engine).save(
            changed, base=0, author="Dana", note="", source="console"
        )
        engine.dispose()
        assert main(["questions"]) == 0
        assert json.loads(capsys.readouterr().out) == [
            {"question": "Where is the library?", "answer_contains": ["Maple"]}
        ]
