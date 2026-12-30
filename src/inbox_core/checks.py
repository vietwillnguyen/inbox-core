"""The post-checks every reply passes before delivery: payment details, then prices.

The pipeline runs :func:`check_reply` on every reply a handler writes, for
every client: payment details a cited entry does not state hand the message to
``needs_executive``, and so do prices (see :mod:`inbox_core.payments` and
:mod:`inbox_core.prices`). The groundedness eval runs the same function on
each answer it records, so an eval run and a live message are traced the same
way.

:attr:`ReplyChecks.outcomes` is what reaches an audit record or an eval
record: ``payments:<outcome>`` and ``prices:<outcome>``, where the outcome is
``none`` (the reply gives none), ``stated`` (every one is in a cited entry)
or ``unstated``. Kinds and outcomes only, never the figures or values.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from inbox_core.config import ClientConfig
from inbox_core.handlers import Source
from inbox_core.knowledge.gate import listed_phone_spans
from inbox_core.payments import PaymentCheck, check_payment_details
from inbox_core.prices import PriceCheck, check_prices
from inbox_core.triage import TriageDecision, is_price_question, is_published_money_question

__all__ = ["ReplyChecks", "check_reply"]


@dataclass(frozen=True)
class ReplyChecks:
    """What the post-checks found in one reply.

    ``price_question`` is whether the message asked what something costs,
    which the pipeline's ``draft_for_approval`` price setting reads.
    """

    payments: PaymentCheck
    prices: PriceCheck
    price_question: bool

    @property
    def outcomes(self) -> tuple[str, ...]:
        """``payments:<outcome>`` and ``prices:<outcome>``, for an audit or eval record."""
        if self.payments.unstated:
            payments = "unstated"
        elif self.payments.gives_payment_details:
            payments = "stated"
        else:
            payments = "none"
        if self.prices.unstated:
            prices = "unstated"
        elif self.prices.states_prices:
            prices = "stated"
        else:
            prices = "none"
        return (f"payments:{payments}", f"prices:{prices}")


def check_reply(
    text: str,
    sources: Sequence[Source],
    decision: TriageDecision,
    config: ClientConfig,
    *,
    strict: bool = False,
) -> ReplyChecks:
    """Check ``text``'s payment details and prices against the passages ``sources`` cite.

    A reply to a published money question is held to its passages for every
    amount it gives, bare numbers included, like a price answer. ``strict`` holds every
    reply to that rule, for a draft written without the model's reading of the question.
    """
    policy = config.triage
    price_question = is_price_question(decision, policy)
    cited = [source.passage for source in sources]
    payments = check_payment_details(text, cited, exempt=listed_phone_spans(text, config.knowledge))
    prices = check_prices(
        text,
        cited,
        price_question=strict or price_question or is_published_money_question(decision, policy),
    )
    return ReplyChecks(payments, prices, price_question)
