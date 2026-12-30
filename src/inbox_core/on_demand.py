"""A reply a person asked for: the answering steps run once, the result held as a draft.

A held draft normally exists only because the pipeline wrote one by itself. Here a person
in the conversation presses a button, and :func:`draft_reply` runs the same knowledge, the
same handler (an answer must cite a passage the knowledge holds) and the same price and
payment checks on the visitor's latest message. The result is stored as an ordinary held
draft, so a person edits, sends or discards it with the controls a held draft has, and the
send is :meth:`inbox_core.review.DraftReview.send`, the one path to the public.

What differs from an answer the pipeline gives on its own, and why:

- One model call, the answer, spent under its own purpose (``draft``). The topic and language
  are those the message was given when it arrived, not a second classification, so a person
  who presses never doubles the cost. A follow-up in a conversation a person already has is
  never classified, so it takes the language of the conversation's latest classified message,
  and the client's default when there is none.
- It works on every topic. A topic a client sends to people, or any mention of money, only
  decides what the assistant does alone. The price and payment checks still refuse a figure
  the cited knowledge does not state (with the bare-number rule of a price question always
  on, since the question was not read for one), and a refusal stores nothing.
- It stores no draft when the knowledge holds no answer, and says why instead.
- It sends nothing, notifies nobody and does not count as one of the conversation's bot
  replies: a person asked for it and a person decides what is sent.
- A draft for the same message replaces whichever draft is waiting for it, one the service
  held by itself included, closed as ``expired`` by
  ``replaced`` so that it is not a person's discard in the acceptance figures.

Nothing here logs or audits a message's text: only identifiers, outcomes and codes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from inbox_core.checks import check_reply
from inbox_core.config import ClientConfig
from inbox_core.handlers import HandlerRegistry, HandlerRequest, Source
from inbox_core.messages import IncomingMessage
from inbox_core.store import ConversationStore
from inbox_core.triage import TriageDecision

__all__ = [
    "REPLACED_BY",
    "REQUESTED_DRAFT",
    "DraftRefusedError",
    "OnDemandResult",
    "draft_reply",
]

logger = logging.getLogger("inbox_core.on_demand")

REQUESTED_DRAFT = "a person asked for this draft"
"""``held_because`` of a draft made on request, which is also how a later press finds it."""

REPLACED_BY = "replaced"
"""The reviewer recorded on a draft that a newer press replaced."""

SPEND_PURPOSE = "draft"

_NO_ANSWER = {
    "low_score": "No entry in your knowledge is close enough to what the visitor asked.",
    "context_insufficient": "The entries found do not answer what the visitor asked.",
    "nothing_cited": "The model's draft cited no entry of your knowledge, so it was not kept.",
    "unlisted_contact": (
        "The draft gave an email address or phone number your knowledge does not list, "
        "so it was not kept."
    ),
    "states_acceptance": (
        "The draft said someone is accepted or has a place, which only a person may say, "
        "so it was not kept."
    ),
    "retrieval_failed": "Your knowledge could not be searched just now. Nothing was kept.",
}
UNSTATED_PRICE = (
    "The draft gave a price or number that the entries it cites do not state, so it was not kept."
)
NO_TEXT = "The visitor's latest message has no text to answer, such as a photo or a voice note."
UNSTATED_PAYMENT = (
    "The draft gave payment details that the entries it cites do not state, so it was not kept."
)
UNSUPPORTED_LANGUAGE = (
    "The visitor wrote in a language the assistant does not support, so no draft was written."
)


class DraftRefusedError(RuntimeError):
    """The press cannot run at all (nothing to answer, delivery off, the reply being made)."""


@dataclass(frozen=True)
class OnDemandResult:
    """What a press did: a draft stored, or the reason none was.

    ``code`` is the handler's hand-off code, or one of ``unstated_price``,
    ``unstated_payment``, ``language`` and ``no_text``, so a caller can count outcomes without
    reading a sentence. ``replaced`` is how many earlier drafts of this message it replaced.
    """

    outcome: Literal["drafted", "no_answer"]
    reason: str = ""
    code: str = ""
    draft_id: int | None = None
    replaced: int = 0


def _no_answer(code: str, reason: str) -> OnDemandResult:
    return OnDemandResult("no_answer", reason=reason, code=code)


def _why_generator_failed(handler_reason: str) -> str:
    if "daily model budget" in handler_reason:
        return "The day's model spend cap is used up, so no draft was written. It renews daily."
    if "out of credit" in handler_reason:
        return "The model provider is out of credit, so no draft was written."
    return "The model could not be reached just now, so no draft was written."


def draft_reply(
    *,
    store: ConversationStore,
    config: ClientConfig,
    handlers: HandlerRegistry,
    conversation_id: int,
    with_history: Callable[[IncomingMessage], IncomingMessage],
    public_links: Callable[[str, Sequence[Source], str], str],
    channel_kind: str = "",
    inbox: str = "",
) -> OnDemandResult:
    """Write a held draft for the visitor's latest message in a conversation, or say why not.

    The caller has checked who may press and the inbox's mode, and holds the conversation's
    lease. ``with_history`` reads the conversation so far for a client that has history on,
    and raises :class:`DraftRefusedError` when it cannot, so the model never answers blind.
    Raises :class:`DraftRefusedError` when there is nothing to answer.
    """
    conversation = store.get_conversation(conversation_id)
    if conversation is None:
        raise DraftRefusedError("inbox-core has no record of this conversation yet")
    row = next(
        (m for m in reversed(store.messages_in(conversation.id)) if m.direction == "inbound"),
        None,
    )
    if row is None:
        raise DraftRefusedError("the visitor has not written anything inbox-core has seen")
    if row.handled_at is None:
        raise DraftRefusedError("the assistant is still working on the visitor's message")
    content = store.read_content(row.id)
    if content is None:
        raise DraftRefusedError("the visitor's message is no longer kept, so it cannot be answered")
    if not content.get("text", "").strip():
        return _no_answer("no_text", NO_TEXT)

    policy = config.triage
    triaged = next(
        (
            m
            for m in reversed(store.messages_in(conversation.id))
            if m.direction == "inbound" and m.language
        ),
        None,
    )
    language = row.language or (triaged.language if triaged else None) or policy.default_language
    if language not in policy.languages:
        return _no_answer("language", UNSUPPORTED_LANGUAGE)
    handler = handlers.grounded(row.category or "")
    if handler is None:
        raise DraftRefusedError("this service has no knowledge to answer from")

    message = with_history(
        IncomingMessage(
            channel=conversation.channel,
            thread_key=conversation.thread_key,
            provider_message_id=row.provider_message_id or "",
            sender_key=conversation.sender_key,
            sender_address=content.get("sender_address", ""),
            text=content["text"],
            subject=content.get("subject", ""),
            channel_kind=channel_kind,
            inbox=inbox,
        )
    )
    decision = TriageDecision(
        category=row.category or "",
        language=language,
        confidence=row.confidence or 0.0,
        asks_for_human=False,
        mentions_money_or_commitment=False,
        classifier=row.classifier or "on_request",
        tier="auto_answer",
    )
    try:
        result = handler.handle(HandlerRequest(message, decision, config, purpose=SPEND_PURPOSE))
    except Exception as exc:
        logger.warning(
            "conversation %s: draft on request failed (%s)", conversation.id, type(exc).__name__
        )
        return _no_answer("generator_failed", _why_generator_failed(""))
    if result.outcome == "hand_off":
        code = result.code or "generator_failed"
        reason = (
            _why_generator_failed(result.reason)
            if code == "generator_failed"
            else _NO_ANSWER.get(
                code, "The knowledge holds no answer to this, so no draft was kept."
            )
        )
        logger.info("conversation %s: draft on request found no answer (%s)", conversation.id, code)
        return _no_answer(code, reason)

    text = result.signed_text
    checks = check_reply(text, result.sources, decision, config, strict=True)
    if checks.payments.unstated:
        logger.info("conversation %s: draft on request refused (payment details)", conversation.id)
        return _no_answer("unstated_payment", UNSTATED_PAYMENT)
    if checks.prices.unstated:
        logger.info("conversation %s: draft on request refused (price)", conversation.id)
        return _no_answer("unstated_price", UNSTATED_PRICE)
    if config.delivery.show_sources:
        text = public_links(text, result.sources, config.links_label(language))

    outbound = store.begin_outbound(
        conversation.id,
        reply_to_id=row.id,
        kind=result.kind,
        language=language,
        text=text,
        sources=tuple(source.id for source in result.sources),
    )
    store.finish_outbound(
        outbound.id,
        action="held",
        provider_ref=None,
        held_because=REQUESTED_DRAFT,
        counts_as_reply=False,
    )
    replaced = 0
    for earlier in store.held_for_review(conversation.id):
        if (
            earlier.id != outbound.id
            and earlier.reply_to_id == row.id
            and store.claim_held(earlier.id)
        ):
            store.resolve_review(earlier.id, outcome="expired", reviewer=REPLACED_BY)
            replaced += 1
    logger.info("conversation %s: draft %s made on request", conversation.id, outbound.id)
    return OnDemandResult("drafted", draft_id=outbound.id, replaced=replaced)
