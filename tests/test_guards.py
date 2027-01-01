"""Channel-neutral guards, and the extension point for channel-specific ones."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from inbox_core.channels.email import (
    AutomatedSenderGuard,
    AutoSubmittedGuard,
    EmailDetails,
    is_no_reply_address,
    is_security_notice,
)
from inbox_core.guards import (
    EmptyMessageGuard,
    Guard,
    GuardResult,
    GuardVerdict,
    OversizeGuard,
    SenderFloodGuard,
    default_guards,
    run_guards,
)
from inbox_core.messages import IncomingMessage
from tests.helpers import message

SECRET = "please call me back about the stolen frame"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 5, 1, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class TestEmptyMessage:
    @pytest.mark.parametrize("text", ["", "   ", "\n\t"])
    def test_drops_a_message_with_nothing_in_it(self, text: str) -> None:
        verdict = EmptyMessageGuard().check(message(text))
        assert verdict == GuardVerdict("drop", "empty message")

    def test_a_subject_alone_is_not_empty(self) -> None:
        assert EmptyMessageGuard().check(message("", subject="Hours?")) is None

    def test_passes_a_real_message(self) -> None:
        assert EmptyMessageGuard().check(message("hello")) is None

    @pytest.mark.parametrize("text", ["", "  "])
    def test_hands_an_attachment_with_no_text_to_a_person(self, text: str) -> None:
        # A photo, voice note or sticker on its own: someone sent something,
        # the model cannot read it, so a person must.
        verdict = EmptyMessageGuard().check(message(text, attachments=1))
        assert verdict == GuardVerdict("hand_off", "attachment with no text")

    def test_an_attachment_with_text_passes(self) -> None:
        assert EmptyMessageGuard().check(message("Is this tyre worn?", attachments=2)) is None


def test_an_attachment_count_cannot_be_negative() -> None:
    with pytest.raises(ValueError, match="attachments"):
        message("hello", attachments=-1)


class TestOversize:
    def test_hands_an_oversize_message_to_a_person_rather_than_dropping_it(self) -> None:
        verdict = OversizeGuard(max_chars=10).check(message("x" * 11))
        assert verdict == GuardVerdict("hand_off", "message longer than 10 characters")

    def test_counts_the_subject(self) -> None:
        assert OversizeGuard(max_chars=10).check(message("x" * 5, subject="y" * 6)) is not None

    def test_at_the_limit_passes(self) -> None:
        assert OversizeGuard(max_chars=10).check(message("x" * 10)) is None

    def test_limit_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="max_chars"):
            OversizeGuard(max_chars=0)


class TestSenderFlood:
    def test_drops_beyond_the_limit_within_the_window(self) -> None:
        clock = Clock()
        guard = SenderFloodGuard(max_messages=2, window=timedelta(minutes=10), clock=clock)
        assert guard.check(message(message_id="1")) is None
        assert guard.check(message(message_id="2")) is None
        verdict = guard.check(message(message_id="3"))
        assert verdict == GuardVerdict("drop", "more than 2 messages from one sender in 10 minutes")

    def test_counts_each_sender_separately(self) -> None:
        guard = SenderFloodGuard(max_messages=1, clock=Clock())
        assert guard.check(message(address="a@example.com")) is None
        assert guard.check(message(address="b@example.com")) is None
        assert guard.check(message(address="a@example.com")) is not None

    def test_the_window_slides(self) -> None:
        clock = Clock()
        guard = SenderFloodGuard(max_messages=1, window=timedelta(minutes=10), clock=clock)
        assert guard.check(message()) is None
        clock.now += timedelta(minutes=10, seconds=1)
        assert guard.check(message()) is None

    def test_old_senders_are_forgotten(self) -> None:
        clock = Clock()
        guard = SenderFloodGuard(max_messages=5, window=timedelta(minutes=1), clock=clock)
        for n in range(50):
            guard.check(message(address=f"s{n}@example.com"))
        clock.now += timedelta(minutes=2)
        guard.check(message(address="late@example.com"))
        assert guard.tracked_senders == 1

    @pytest.mark.parametrize(
        "kwargs", [{"max_messages": 0}, {"window": timedelta(0)}, {"window": timedelta(-1)}]
    )
    def test_bounds_must_be_positive(self, kwargs: dict[str, object]) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            SenderFloodGuard(**kwargs)  # type: ignore[arg-type]


class TestRunGuards:
    def test_first_verdict_wins_and_names_its_guard(self) -> None:
        result = run_guards(default_guards(), message(""))
        assert result == GuardResult(guard="empty_message", action="drop", reason="empty message")

    def test_none_when_every_guard_passes(self) -> None:
        assert run_guards(default_guards(), message("Is the shop open?")) is None

    def test_a_crashing_guard_fails_closed_to_a_person(self) -> None:
        class Broken:
            name = "broken"

            def check(self, message: IncomingMessage) -> GuardVerdict | None:
                raise RuntimeError(SECRET)

        result = run_guards((Broken(),), message(SECRET))
        assert result is not None
        assert result.action == "hand_off"
        assert result.reason == "guard broken failed (RuntimeError)"
        assert "stolen" not in repr(result)

    def test_a_verdict_reason_must_be_a_short_fixed_phrase(self) -> None:
        with pytest.raises(ValueError, match="reason"):
            GuardVerdict("drop", "x" * 121)
        with pytest.raises(ValueError, match="action"):
            GuardVerdict("explode", "nope")  # type: ignore[arg-type]

    def test_only_a_hand_off_can_be_quiet(self) -> None:
        with pytest.raises(ValueError, match="quiet"):
            GuardVerdict("drop", "nothing to tell", quiet=True)

    def test_the_result_says_whether_a_hand_off_is_quiet(self) -> None:
        class Quiet:
            name = "quiet"

            def check(self, message: IncomingMessage) -> GuardVerdict | None:
                return GuardVerdict("hand_off", "for a person only", quiet=True)

        result = run_guards((Quiet(),), message("hello"))
        assert result == GuardResult("quiet", "hand_off", "for a person only", quiet=True)
        assert run_guards(default_guards(), message("x" * 9000)) == GuardResult(
            "oversize", "hand_off", "message longer than 8000 characters"
        )

    def test_defaults_are_the_three_channel_neutral_guards(self) -> None:
        assert [guard.name for guard in default_guards()] == [
            "empty_message",
            "oversize",
            "sender_flood",
        ]


def test_a_channel_specific_guard_plugs_in_through_the_same_protocol() -> None:
    guard = AutoSubmittedGuard()
    assert isinstance(guard, Guard)
    auto = IncomingMessage(
        channel="email",
        thread_key="t",
        provider_message_id="m",
        sender_key="k",
        sender_address="noreply@example.com",
        text="I am away until Monday",
        extension=EmailDetails(
            rfc_message_id="<a@m.example>", headers={"auto-submitted": "auto-replied"}
        ),
    )
    result = run_guards((*default_guards(), guard), auto)
    assert result == GuardResult("email_auto_submitted", "drop", "auto-submitted message")
    assert run_guards((guard,), message("web chat has no headers")) is None


def email(headers: dict[str, str]) -> IncomingMessage:
    return IncomingMessage(
        channel="email",
        thread_key="t",
        provider_message_id="m",
        sender_key="k",
        sender_address="someone@example.com",
        text="I am away until Monday",
        extension=EmailDetails(rfc_message_id="<a@m.example>", headers=headers),
    )


@pytest.mark.parametrize(
    "headers",
    [{"auto-submitted": "auto-replied"}, {"auto-submitted": "auto-generated"}],
)
def test_the_email_guard_drops_an_automatic_reply(headers: dict[str, str]) -> None:
    verdict = AutoSubmittedGuard().check(email(headers))
    assert verdict == GuardVerdict("drop", "auto-submitted message")


@pytest.mark.parametrize("headers", [{}, {"auto-submitted": "no"}])
def test_the_email_guard_passes_an_email_a_person_wrote(headers: dict[str, str]) -> None:
    assert AutoSubmittedGuard().check(email(headers)) is None


class TestAutomatedSender:
    """Bulk and list mail, and mail from an address that takes no replies."""

    @pytest.mark.parametrize(
        ("headers", "reason"),
        [
            ({"list-unsubscribe": "<mailto:leave@lists.example.org>"}, "List-Unsubscribe"),
            ({"precedence": "bulk"}, "Precedence"),
            ({"precedence": "list"}, "Precedence"),
            ({"precedence": " Junk "}, "Precedence"),
            ({"from": "notifications-noreply@social.example"}, "no-reply"),
            ({"from": "no-reply@accounts.example.com"}, "no-reply"),
            ({"from": "MAILER-DAEMON@mail.example.net"}, "no-reply"),
            ({"from": "noreply@a.example, do-not-reply@b.example"}, "no-reply"),
        ],
    )
    def test_drops_machine_mail(self, headers: dict[str, str], reason: str) -> None:
        verdict = AutomatedSenderGuard().check(email(headers))
        assert verdict is not None
        assert verdict.action == "drop"
        assert reason in verdict.reason

    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {"from": "someone@example.com"},
            {"list-unsubscribe": "  "},
            {"precedence": "first-class"},
            # One address a person reads is enough to keep it.
            {"from": "noreply@a.example, someone@example.com"},
            {"from": ""},
        ],
    )
    def test_passes_an_email_a_person_may_have_written(self, headers: dict[str, str]) -> None:
        assert AutomatedSenderGuard().check(email(headers)) is None

    def test_passes_a_message_that_is_not_an_email(self) -> None:
        assert AutomatedSenderGuard().check(message("noreply@example.com")) is None


@pytest.mark.parametrize(
    "address",
    [
        "noreply@example.com",
        "no-reply@example.com",
        "no_reply@example.com",
        "no.reply@example.com",
        "donotreply@example.com",
        "do-not-reply@example.com",
        "do_not_reply@example.com",
        "notifications-noreply@example.com",
        "jobs-noreply@example.com",
        "noreply-support@example.com",
        "NoReply@Example.com",
        "<noreply@example.com>",
        "mailer-daemon@example.com",
    ],
)
def test_a_no_reply_address(address: str) -> None:
    assert is_no_reply_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "someone@example.com",
        "reply@example.com",
        "noreplyneeded@example.com",
        "knoreply@example.com",
        "notifications@example.com",
        "hello@noreply.example.com",
        "noreply",
        "",
    ],
)
def test_an_address_a_person_may_read(address: str) -> None:
    assert not is_no_reply_address(address)


@pytest.mark.parametrize(
    "subject",
    [
        "Security alert",
        "[Action required] Critical security issues in your project",
        "Vulnerabilities found in 2 of your dependencies",
        "Your site is vulnerable to CVE-2026-12345",
        "New sign-in to your account",
        "Someone signed in from a new device",
        "Was this you signing in?",
        "Unusual sign in activity",
        "Your login code is ready",
        "New login from an unrecognised browser",
        "Password reset request",
        "Two-factor authentication was turned off",
        "Your API key was exposed in a public repository",
        "Suspicious activity on your account",
        "Someone requested access to your account",
        "Account access changed",
        "RE: SECURITY NOTICE",
        # Mail software writes hyphens in more than one way.
        "New sign\u2011in to your account",
    ],
)
def test_a_subject_about_security_or_account_access(subject: str) -> None:
    assert is_security_notice(subject)


@pytest.mark.parametrize(
    "subject",
    [
        "",
        "Your receipt",
        "You have 3 new connection requests",
        "Automatic reply: Opening hours",
        "Our winter newsletter",
        "Designing a welcoming space",
        "Catalog in stock again",
        "Delivery status notification (failure)",
        "Your plan is at 90% of its contact limit",
    ],
)
def test_a_subject_about_something_else(subject: str) -> None:
    assert not is_security_notice(subject)


def notice(
    headers: dict[str, str], subject: str = "Security alert for your project"
) -> IncomingMessage:
    return IncomingMessage(
        channel="email",
        thread_key="t",
        provider_message_id="m",
        sender_key="k",
        sender_address="someone@example.com",
        text="A table in your project can be read by anyone.",
        subject=subject,
        extension=EmailDetails(rfc_message_id="<a@m.example>", headers=headers),
    )


class TestASecurityNoticeIsNotDroppedAsMachineMail:
    """Machine mail about security or account access goes to a person, who is sent no reply."""

    @pytest.mark.parametrize(
        ("guard", "headers", "why"),
        [
            (AutoSubmittedGuard(), {"auto-submitted": "auto-generated"}, "auto-submitted message"),
            (
                AutomatedSenderGuard(),
                {"from": "security-noreply@platform.example"},
                "no-reply sender",
            ),
            (
                AutomatedSenderGuard(),
                {"list-unsubscribe": "<mailto:leave@platform.example>"},
                "bulk mail (List-Unsubscribe)",
            ),
            (AutomatedSenderGuard(), {"precedence": "bulk"}, "bulk mail (Precedence)"),
        ],
    )
    def test_is_handed_off_quietly(self, guard: Guard, headers: dict[str, str], why: str) -> None:
        verdict = guard.check(notice(headers))
        assert verdict == GuardVerdict("hand_off", f"security or account notice; {why}", quiet=True)

    def test_other_machine_mail_is_still_dropped(self) -> None:
        verdict = AutomatedSenderGuard().check(
            notice({"from": "noreply@platform.example"}, subject="Your monthly invoice")
        )
        assert verdict == GuardVerdict("drop", "no-reply sender")

    def test_a_person_writing_about_a_sign_in_is_left_to_triage(self) -> None:
        mail = notice({"from": "someone@example.com"}, subject="I cannot sign in")
        assert AutoSubmittedGuard().check(mail) is None
        assert AutomatedSenderGuard().check(mail) is None
