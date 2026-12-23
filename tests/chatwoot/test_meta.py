"""Units of :mod:`inbox_core.chatwoot.meta` and the sink's parts, with no service around them."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from inbox_core.chatwoot.api import ChatwootError, ConversationFacts, MessageFacts
from inbox_core.chatwoot.meta import (
    INSTAGRAM_BYTES,
    REPLY_LIMITS,
    fits_every_channel,
    read_message,
    split_reply,
)
from inbox_core.chatwoot.sink import PART_POLLS, ChatwootReplySink
from inbox_core.messages import OutboundReply

INSTAGRAM = REPLY_LIMITS["Channel::Instagram"]
MESSENGER = REPLY_LIMITS["Channel::FacebookPage"]


class TestReadMessage:
    def test_the_visitors_own_words_are_kept(self) -> None:
        assert read_message("Hello", {}, 0) == ("Hello", 0)
        assert read_message("Hello", {"image_type": "ig_story_reply"}, 1) == ("Hello", 1)

    @pytest.mark.parametrize("image_type", ["story_mention", "ig_story", "ig_post"])
    def test_text_chatwoot_wrote_is_not_the_visitors(self, image_type: str) -> None:
        assert read_message("Shared post", {"image_type": image_type}, 1) == ("", 1)
        assert read_message("Shared post", {"image_type": image_type}, 0) == ("", 1)

    def test_an_unsupported_message_is_something_to_look_at(self) -> None:
        assert read_message(None, {"is_unsupported": True}, 0) == ("", 1)
        assert read_message("", {"is_unsupported": "yes"}, 0) == ("", 0), "only a real true"

    @pytest.mark.parametrize("kind", ["image", "file", "sticker", "voice", "unsupported"])
    def test_a_zalo_relays_media_marker_is_something_to_look_at_not_a_question(
        self, kind: str
    ) -> None:
        # The relay writes a placeholder such as "[Image]" and marks the message.
        assert read_message("[Image] Ảnh", {"zalo_media": kind}, 0) == ("", 1)
        assert read_message("[Image] Ảnh", {"zalo_media": kind}, 2) == ("", 2)
        assert read_message("[Image] Ảnh", {}, 0) == ("[Image] Ảnh", 0)

    @pytest.mark.parametrize(
        ("text", "attributes"),
        [
            ("This message is unavailable.", {"is_unsupported": True}),
            ("Submitted a flow response", {"whatsapp_flow_response": {"name": "intake"}}),
        ],
    )
    def test_whatsapps_placeholders_are_not_the_customers_words(
        self, text: str, attributes: dict[str, object]
    ) -> None:
        # Chatwoot v4.20.3: Whatsapp::IncomingMessageBaseService writes the text itself.
        assert read_message(text, attributes, 0, "Channel::Whatsapp") == ("", 1)

    def test_a_whatsapp_flow_reply_is_not_text_whatever_language_chatwoot_writes_it_in(
        self,
    ) -> None:
        reply = {"whatsapp_flow_response": {"body": "x"}}
        assert read_message("Đã gửi phản hồi Flow", reply, 0, "Channel::Whatsapp") == ("", 1)

    def test_a_whatsapp_customers_own_text_is_kept(self) -> None:
        assert read_message("Hello", {}, 0, "Channel::Whatsapp") == ("Hello", 0)

    def test_the_flow_mark_means_nothing_on_another_channel(self) -> None:
        assert read_message("Hello", {"whatsapp_flow_response": {}}, 0) == ("Hello", 0)

    def test_content_that_is_not_text_is_no_text(self) -> None:
        assert read_message(None, {}, 0) == ("", 0)
        assert read_message(42, {}, 2) == ("", 2)


class TestSplitReply:
    def test_a_reply_that_fits_is_left_alone(self) -> None:
        assert split_reply("  Hello  ", INSTAGRAM) == ["  Hello  "]

    def test_instagram_counts_bytes_not_characters(self) -> None:
        text = "ệ" * 400  # three bytes each in UTF-8: 1,200 bytes in 400 characters
        assert len(text) < INSTAGRAM_BYTES
        assert not INSTAGRAM(text)
        parts = split_reply(text, INSTAGRAM)
        assert [len(p.encode()) for p in parts] == [999, 201]
        assert "".join(parts) == text

    def test_parts_end_at_a_paragraph_when_one_is_near_enough(self) -> None:
        paragraph = "Mở cửa từ thứ Ba đến thứ Bảy. " * 8
        text = "\n\n".join([paragraph.strip()] * 4)
        parts = split_reply(text, INSTAGRAM)
        assert all(INSTAGRAM(p) for p in parts)
        assert "\n\n".join(parts) == text

    def test_then_at_a_sentence_then_at_a_word(self) -> None:
        sentences = " ".join(f"Sentence number {n} is here." for n in range(100))
        parts = split_reply(sentences, MESSENGER)
        assert all(MESSENGER(p) and p.endswith(".") for p in parts)
        assert " ".join(parts) == sentences
        words = " ".join(["word"] * 600)
        parts = split_reply(words, MESSENGER)
        assert all(MESSENGER(p) and not p.endswith(" ") for p in parts)
        assert " ".join(parts) == words

    def test_a_far_boundary_is_not_taken_when_it_wastes_most_of_a_part(self) -> None:
        text = "Short.\n\n" + "x" * 3000
        parts = split_reply(text, MESSENGER)
        assert [len(p) for p in parts] == [2000, 1008]

    def test_an_accent_written_after_its_letter_stays_with_it(self) -> None:
        text = "ê" * 1500  # "ê" as a letter and a combining circumflex
        parts = split_reply(text, MESSENGER)
        assert all(not p.startswith("̂") for p in parts)
        assert "".join(parts) == text

    def test_every_part_fits_whatever_the_text(self) -> None:
        text = ("Xin chào! " * 50 + "\n") * 20
        for fits in (INSTAGRAM, MESSENGER):
            parts = split_reply(text, fits)
            assert all(fits(p) and p.strip() == p for p in parts)
            assert "".join(parts).replace(" ", "").replace("\n", "") == text.replace(
                " ", ""
            ).replace("\n", "")

    def test_fits_every_channel(self) -> None:
        assert fits_every_channel("x" * INSTAGRAM_BYTES)
        assert not fits_every_channel("ệ" * 400)


@dataclass
class FakeApi:
    """Just the calls the sink makes. Meta takes each part after ``reads`` reads."""

    channel: str = "Channel::Instagram"
    reads: int = 0
    refuse_post: int | None = None
    meta_fails: bool = False
    posted: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    polls: int = 0

    def send_message(self, conversation_id: int, text: str) -> str | None:
        if self.refuse_post == len(self.posted) + 1:
            raise ChatwootError("send message", 422)
        self.posted.append(text)
        self.polls = 0
        return str(len(self.posted))

    def add_private_note(self, conversation_id: int, text: str) -> str | None:
        self.notes.append(text)
        return None

    def get_conversation(self, conversation_id: int) -> ConversationFacts:
        self.polls += 1
        taken = self.polls > self.reads
        latest = MessageFacts(
            id=len(self.posted),
            message_type="outgoing",
            private=False,
            sender_type="AgentBot",
            content=self.posted[-1] if self.posted else "",
            status="failed" if self.meta_fails else "sent",
            source_id=f"mid-{len(self.posted)}" if taken and not self.meta_fails else "",
        )
        return ConversationFacts(
            id=conversation_id,
            account_id=1,
            inbox_id=1,
            status="open",
            labels=(),
            contact_id=50,
            latest=latest,
            channel=self.channel,
        )


def reply(text: str) -> OutboundReply:
    return OutboundReply(
        thread_key="7", in_reply_to="1", to_address="x", text=text, language="vi", kind="answer"
    )


LONG = "\n\n".join(["Chào bạn, thư viện mở cửa từ thứ Ba đến thứ Bảy." * 6] * 4)


class TestAWhatsAppReply:
    """Chatwoot sends a bot's text to WhatsApp unsplit and Meta refuses past 4,096 characters."""

    def test_up_to_4096_characters_is_one_message(self) -> None:
        api = FakeApi(channel="Channel::Whatsapp")
        sink = ChatwootReplySink(api)  # type: ignore[arg-type]
        text = "x" * 4096
        sink.send_to_public(reply(text))
        assert api.posted == [text]

    def test_longer_goes_in_parts_of_at_most_4096_characters_with_nothing_lost(self) -> None:
        api = FakeApi(channel="Channel::Whatsapp", reads=0)
        sink = ChatwootReplySink(api, sleep=lambda _: None)  # type: ignore[arg-type]
        text = " ".join(["Opening hours are Tuesday to Saturday."] * 120)
        assert len(text) > 4096
        sink.send_to_public(reply(text))
        assert len(api.posted) == 2
        assert all(len(part) <= 4096 for part in api.posted)
        assert " ".join(api.posted) == text

    def test_the_limit_is_in_characters_not_bytes(self) -> None:
        text = "ệ" * 4096
        assert REPLY_LIMITS["Channel::Whatsapp"](text)
        assert not REPLY_LIMITS["Channel::Whatsapp"](text + "ệ")


class TestSendingInParts:
    def test_each_part_waits_until_meta_took_the_one_before(self) -> None:
        api = FakeApi(reads=3)
        slept: list[float] = []
        sink = ChatwootReplySink(api, sleep=slept.append)  # type: ignore[arg-type]
        assert sink.send_to_public(reply(LONG)) == str(len(api.posted))
        assert len(api.posted) >= 2
        assert len(slept) == 3 * (len(api.posted) - 1), "three reads before Meta took each part"

    def test_a_short_reply_reads_nothing_first(self) -> None:
        api = FakeApi()
        sink = ChatwootReplySink(api)  # type: ignore[arg-type]
        sink.send_to_public(reply("Hello"))
        assert (api.posted, api.polls) == (["Hello"], 0)

    def test_meta_refusing_a_part_stops_the_rest_with_a_note(self) -> None:
        api = FakeApi(meta_fails=True)
        sink = ChatwootReplySink(api)  # type: ignore[arg-type]
        assert sink.send_to_public(reply(LONG)) == "1"
        assert len(api.posted) == 1
        (note,) = api.notes
        assert "Meta refused part 1" in note

    def test_chatwoot_refusing_a_later_part_stops_with_a_note_and_no_retry(self) -> None:
        api = FakeApi(refuse_post=2)
        sink = ChatwootReplySink(api)  # type: ignore[arg-type]
        assert sink.send_to_public(reply(LONG)) == "1"
        (note,) = api.notes
        assert "sent only 1 of the" in note
        assert "HTTP 422" in note

    def test_chatwoot_refusing_the_first_part_raises_so_the_core_retries(self) -> None:
        api = FakeApi(refuse_post=1)
        sink = ChatwootReplySink(api)  # type: ignore[arg-type]
        with pytest.raises(ChatwootError):
            sink.send_to_public(reply(LONG))
        assert api.notes == []

    def test_when_chatwoot_cannot_tell_the_next_part_goes_anyway(self) -> None:
        api = FakeApi(reads=10**6)
        slept: list[float] = []
        sink = ChatwootReplySink(api, sleep=slept.append)  # type: ignore[arg-type]
        sink.send_to_public(reply(LONG))
        assert len(api.posted) >= 2
        assert len(slept) == (PART_POLLS - 1) * (len(api.posted) - 1)
