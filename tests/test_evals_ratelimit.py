"""Rate limits in the eval runners: retried with backoff, then reported as errors, not misses."""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import pytest

from inbox_core.evals.golden import load_golden_set
from inbox_core.evals.judge import Verdict
from inbox_core.evals.ratelimit import (
    OutOfCredits,
    RateLimited,
    RateLimitRetry,
    is_rate_limit,
    retry_delay,
)
from inbox_core.evals.runners import evaluate_groundedness
from inbox_core.handlers import ExtractiveGenerator, GenerationRequest, GroundedAnswer
from inbox_core.knowledge import InMemoryRetriever
from tests.test_evals import CONFIG, ENTRIES, write

PROMPT = "my bike was stolen outside the cafe on Elm Road"


class RateLimitError(Exception):
    """Shaped like LiteLLM's: a 429 status and Gemini's body in the text."""

    status_code = 429

    def __init__(self, retry_delay: str | None = None) -> None:
        details: list[dict[str, Any]] = [{"reason": "RATE_LIMIT_EXCEEDED"}]
        if retry_delay is not None:
            details.append(
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay}
            )
        body = {
            "error": {
                "code": 429,
                "message": f"You exceeded your current quota. {PROMPT}",
                "status": "RESOURCE_EXHAUSTED",
                "details": details,
            }
        }
        super().__init__(f"litellm.RateLimitError: GeminiException - {json.dumps(body)}")


class Scripted:
    """A completion that raises each queued error in turn, then answers."""

    def __init__(self, *errors: BaseException) -> None:
        self.errors = list(errors)
        self.calls = 0

    def __call__(self, **kwargs: Any) -> Any:
        self.calls += 1
        if self.errors:
            raise self.errors.pop(0)
        return {"choices": [{"message": {"content": "ok"}}]}


def kwargs() -> dict[str, Any]:
    return {"model": "m", "messages": [{"role": "user", "content": PROMPT}], "api_key": "fake-key"}


class TestRateLimitRetry:
    def test_backs_off_exponentially_then_succeeds(self) -> None:
        slept: list[float] = []
        inner = Scripted(RateLimitError(), RateLimitError())
        call = RateLimitRetry(inner, attempts=4, base_delay=2.0, sleep=slept.append)
        assert call(**kwargs()) == {"choices": [{"message": {"content": "ok"}}]}
        assert slept == [2.0, 4.0]
        assert inner.calls == 3

    def test_the_providers_retry_delay_is_honoured(self) -> None:
        slept: list[float] = []
        call = RateLimitRetry(Scripted(RateLimitError("7.5s")), sleep=slept.append)
        call(**kwargs())
        assert slept == [7.5]

    def test_the_backoff_is_capped(self) -> None:
        slept: list[float] = []
        inner = Scripted(*[RateLimitError() for _ in range(3)])
        RateLimitRetry(inner, attempts=4, base_delay=10.0, max_delay=15.0, sleep=slept.append)(
            **kwargs()
        )
        assert slept == [10.0, 15.0, 15.0]

    def test_gives_up_after_the_bound_with_a_safe_reason(self) -> None:
        slept: list[float] = []
        inner = Scripted(*[RateLimitError() for _ in range(5)])
        call = RateLimitRetry(inner, attempts=3, base_delay=1.0, sleep=slept.append)
        with pytest.raises(RateLimited) as caught:
            call(**kwargs())
        assert inner.calls == 3
        assert slept == [1.0, 2.0]
        text = str(caught.value)
        assert text.startswith("rate limited, gave up after 3 attempts")
        assert "429" in text
        assert "You exceeded your current quota." in text
        assert "RESOURCE_EXHAUSTED" in text
        assert "stolen" not in text
        assert "fake-key" not in text
        assert caught.value.__cause__ is None

    def test_a_wait_longer_than_the_cap_gives_up_at_once(self) -> None:
        slept: list[float] = []
        inner = Scripted(RateLimitError("86400s"))
        with pytest.raises(RateLimited, match="gave up after 1 attempt"):
            RateLimitRetry(inner, max_delay=60.0, sleep=slept.append)(**kwargs())
        assert slept == []

    def test_other_errors_pass_through_untouched(self) -> None:
        slept: list[float] = []
        error = ValueError("not a rate limit")
        with pytest.raises(ValueError, match="not a rate limit") as caught:
            RateLimitRetry(Scripted(error), sleep=slept.append)(**kwargs())
        assert caught.value is error
        assert slept == []

    def test_at_least_one_attempt(self) -> None:
        with pytest.raises(ValueError, match="attempts"):
            RateLimitRetry(Scripted(), attempts=0)


class RateLimitedJudge:
    def __call__(self, **_: Any) -> Verdict:
        raise RateLimited("rate limited, gave up after 5 attempts: RateLimitError (HTTP 429)")


class RateLimitedGenerator:
    name = "limited"

    def generate(self, request: GenerationRequest) -> str:
        raise RateLimited("rate limited, gave up after 5 attempts")


class TestGroundednessUnderRateLimits:
    def test_a_rate_limited_judge_is_an_error_not_a_miss(self, tmp_path: Path) -> None:
        cases = load_golden_set(write(tmp_path), CONFIG)
        handler = GroundedAnswer(InMemoryRetriever(ENTRIES), ExtractiveGenerator(), min_score=0.1)
        metrics = evaluate_groundedness(
            handler, RateLimitedJudge(), cases, CONFIG, {e.id: e for e in ENTRIES}
        )
        assert metrics.ungrounded == []
        assert metrics.judged == 0
        assert metrics.errors == [
            "faq-en: judge rate limited, gave up after 5 attempts: RateLimitError (HTTP 429)",
            "faq-es: judge rate limited, gave up after 5 attempts: RateLimitError (HTTP 429)",
        ]
        assert metrics.correctness is None
        assert not metrics.passes_gate()

    def test_a_rate_limited_generator_is_an_error_not_a_refusal(self, tmp_path: Path) -> None:
        cases = load_golden_set(write(tmp_path), CONFIG)
        handler = GroundedAnswer(InMemoryRetriever(ENTRIES), RateLimitedGenerator(), min_score=0.1)
        metrics = evaluate_groundedness(
            handler, RateLimitedJudge(), cases, CONFIG, {e.id: e for e in ENTRIES}
        )
        assert metrics.refused == 0
        assert len(metrics.errors) == 2
        assert all("generator rate limited" in line for line in metrics.errors)

    def test_an_error_fails_the_gate_even_when_the_rest_pass(self) -> None:
        from inbox_core.evals.metrics import GroundednessMetrics

        metrics = GroundednessMetrics()
        metrics.record("a", True)
        metrics.record_error("b", "judge rate limited")
        assert metrics.correctness == 1.0
        assert not metrics.passes_gate()


class TestDetection:
    def test_a_retry_after_header_is_read(self) -> None:
        class WithHeaderError(Exception):
            status_code = 429
            response = types.SimpleNamespace(headers={"retry-after": "3"})

        assert retry_delay(WithHeaderError()) == 3.0
        assert is_rate_limit(WithHeaderError())

    def test_a_resource_exhausted_body_is_a_rate_limit(self) -> None:
        error = Exception(json.dumps({"error": {"status": "RESOURCE_EXHAUSTED"}}))
        assert is_rate_limit(error)
        assert retry_delay(error) is None

    def test_an_unreadable_retry_after_is_ignored(self) -> None:
        class OddHeaderError(Exception):
            response = types.SimpleNamespace(headers={"retry-after": "soon"})

        assert retry_delay(OddHeaderError()) is None
        assert not is_rate_limit(OddHeaderError())


class GeminiCreditsError(Exception):
    """The reported case: HTTP 402 with Gemini's RESOURCE_EXHAUSTED body."""

    status_code = 402

    def __init__(self) -> None:
        body = {
            "error": {
                "code": 402,
                "message": "Your prepayment credits are depleted. Please go to AI Studio.",
                "status": "RESOURCE_EXHAUSTED",
            }
        }
        super().__init__(f"litellm.APIError: GeminiException - {json.dumps(body)}")


class OpenRouterCreditsError(Exception):
    """OpenRouter's 402, as LiteLLM may wrap it with no status code of its own."""

    def __init__(self) -> None:
        body = {"error": {"code": 402, "message": "Insufficient credits. Add more using ..."}}
        super().__init__(f"litellm.APIError: OpenrouterException - {json.dumps(body)}")


class TestBillingErrors:
    @pytest.mark.parametrize("error", [GeminiCreditsError(), OpenRouterCreditsError()])
    def test_a_billing_error_is_not_a_rate_limit(self, error: Exception) -> None:
        assert not is_rate_limit(error)

    def test_a_free_tier_quota_429_is_still_a_rate_limit(self) -> None:
        error = RateLimitError()
        error.args = (error.args[0].replace("quota.", "quota, check your plan and billing."),)
        assert is_rate_limit(error)

    @pytest.mark.parametrize("error", [GeminiCreditsError(), OpenRouterCreditsError()])
    def test_fails_on_the_first_attempt_without_waiting(self, error: Exception) -> None:
        slept: list[float] = []
        inner = Scripted(error, error)
        with pytest.raises(OutOfCredits, match=r"^out of credits, not retried") as caught:
            RateLimitRetry(inner, sleep=slept.append)(**kwargs())
        assert inner.calls == 1
        assert slept == []
        assert "fake-key" not in str(caught.value)

    def test_gemini_402_names_the_reason(self) -> None:
        with pytest.raises(OutOfCredits) as caught:
            RateLimitRetry(Scripted(GeminiCreditsError()), sleep=lambda _: None)(**kwargs())
        assert "prepayment credits are depleted" in str(caught.value)
        assert "402" in str(caught.value)

    def test_stops_a_groundedness_run_through_the_per_case_handlers(self, tmp_path: Path) -> None:
        class OutOfCreditsJudge:
            calls = 0

            def __call__(self, **_: Any) -> Verdict:
                OutOfCreditsJudge.calls += 1
                RateLimitRetry(Scripted(GeminiCreditsError()), sleep=lambda _: None)(**kwargs())
                raise AssertionError("unreachable")

        cases = load_golden_set(write(tmp_path), CONFIG)
        handler = GroundedAnswer(InMemoryRetriever(ENTRIES), ExtractiveGenerator(), min_score=0.1)
        with pytest.raises(OutOfCredits):
            evaluate_groundedness(
                handler, OutOfCreditsJudge(), cases, CONFIG, {e.id: e for e in ENTRIES}
            )
        assert OutOfCreditsJudge.calls == 1

    def test_an_echoed_email_about_money_on_a_400_is_not_a_billing_error(self) -> None:
        class EchoError(Exception):
            status_code = 400

        echoed = "My card showed insufficient funds, can I pay the prepayment in cash?"
        error = EchoError(f"litellm.BadRequestError: could not parse request: {echoed}")
        inner = Scripted(error)
        with pytest.raises(EchoError):
            RateLimitRetry(inner, sleep=lambda _: None)(**kwargs())
        assert inner.calls == 1
