"""Retrying a provider's rate limit in the eval runners, then reporting it as an error.

A free-tier key allows a handful of requests a minute (or a day), and an eval
makes dozens. Without this a 429 on the judge read as an ungrounded answer and
a 429 on the generator as a refusal, so a quota showed up as a low score.
:class:`RateLimitRetry` wraps ``litellm.completion`` for the eval command:
it waits and retries a 429 with exponential backoff (or the provider's own
``retryDelay``), up to a bound, then raises :class:`RateLimited`, which the
runners count as an error rather than as a wrong answer.

The production pipeline does not use it: there a busy provider means the
message goes to a person, through :class:`inbox_core.triage.RetryingClassifier`.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from inbox_core.adapters.litellm import describe_provider_error, provider_error_body

__all__ = ["RateLimitRetry", "RateLimited", "is_rate_limit", "retry_delay"]

_SECONDS = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*s?\s*$")


class RateLimited(RuntimeError):  # noqa: N818 - reads as the condition, like TriageUnavailable
    """A provider kept refusing for rate or quota reasons; the message is safe to show.

    ``str()`` starts with ``"rate limited"`` and carries the provider's
    redacted reason, never message text or keys.
    """

    status_code = 429


def is_rate_limit(exc: BaseException) -> bool:
    """A 429, by status code, LiteLLM's class name, or the provider's error body."""
    if getattr(exc, "status_code", None) == 429 or type(exc).__name__ == "RateLimitError":
        return True
    body = provider_error_body(str(exc)) or {}
    return body.get("code") == 429 or body.get("status") == "RESOURCE_EXHAUSTED"


def retry_delay(exc: BaseException) -> float | None:
    """How long the provider asked the caller to wait, in seconds, if it said.

    Gemini puts it in a ``RetryInfo`` detail (``"retryDelay": "37s"``); other
    providers send a ``Retry-After`` header, which LiteLLM keeps on ``response``.
    """
    body = provider_error_body(str(exc)) or {}
    details = body.get("details")
    for detail in details if isinstance(details, list) else ():
        if isinstance(detail, dict) and isinstance(detail.get("retryDelay"), str):
            found = _SECONDS.match(detail["retryDelay"])
            if found:
                return float(found.group(1))
    headers = getattr(getattr(exc, "response", None), "headers", None)
    try:
        value = headers.get("retry-after") if headers is not None else None
        return float(value) if value is not None else None
    except (AttributeError, TypeError, ValueError):
        return None


def _prompt_texts(kwargs: dict[str, Any]) -> Iterator[str]:
    """Every string sent with the call that must never appear in a reason."""
    for message in kwargs.get("messages") or ():
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, str):
            yield content
    for key in ("api_key",):
        if isinstance(kwargs.get(key), str):
            yield kwargs[key]


@dataclass
class RateLimitRetry:
    """A ``completion`` that retries rate limits, then raises :class:`RateLimited`.

    The n-th retry waits ``base_delay * 2**(n-1)`` seconds, or the provider's
    ``retryDelay`` when it gives one, capped at ``max_delay``. A provider that
    asks for a longer wait than ``max_delay`` (a daily quota, say) is not
    retried at all. Any other exception passes through untouched.
    """

    completion: Callable[..., Any]
    attempts: int = 5
    base_delay: float = 5.0
    max_delay: float = 60.0
    sleep: Callable[[float], object] = time.sleep

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError("attempts must be at least 1")

    def __call__(self, **kwargs: Any) -> Any:
        """``completion(**kwargs)``, retried while the provider is rate limiting."""
        attempt = 0
        while True:
            attempt += 1
            try:
                return self.completion(**kwargs)
            except Exception as exc:
                if not is_rate_limit(exc):
                    raise
                asked = retry_delay(exc)
                wait = asked if asked is not None else self.base_delay * 2 ** (attempt - 1)
                if attempt >= self.attempts or (asked is not None and asked > self.max_delay):
                    reason = describe_provider_error(exc, redact=list(_prompt_texts(kwargs)))
                    plural = "" if attempt == 1 else "s"
                    raise RateLimited(
                        f"rate limited, gave up after {attempt} attempt{plural}: {reason}"
                    ) from None
            self.sleep(min(wait, self.max_delay))
