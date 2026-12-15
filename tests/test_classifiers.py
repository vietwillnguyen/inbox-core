"""Classifier adapters, the shared validator, retries and shadow mode. Fakes only, no network."""

from __future__ import annotations

import dataclasses
import json
import logging
import sys
import types
from dataclasses import dataclass, field
from typing import Any

import pytest

from inbox_core.adapters.jev import JevClassifier, build_questions
from inbox_core.adapters.litellm import (
    DEFAULT_MODEL,
    LiteLLMClassifier,
    client_id,
    gateway_tags,
    model_supports_temperature,
)
from inbox_core.messages import IncomingMessage
from inbox_core.shadow import ShadowingClassifier, agreement
from inbox_core.testing.logs import attached_caplog
from inbox_core.triage import (
    RetryingClassifier,
    TriageClassifier,
    TriageSignals,
    TriageUnavailable,
    signals_from_payload,
)
from tests.helpers import bike_config, message

CONFIG = bike_config()
SECRET_TEXT = "my bike was stolen outside the cafe on Elm Road"


def good_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "category": "faq",
        "language": "en",
        "confidence": 0.82,
        "asks_for_human": False,
        "mentions_money_or_commitment": False,
    }
    payload.update(overrides)
    return payload


class TestSignalsFromPayload:
    def read(self, payload: object) -> TriageSignals:
        return signals_from_payload(payload, CONFIG.triage, classifier="fake", message_id="m-1")

    def test_a_good_payload_becomes_signals(self) -> None:
        assert self.read(good_payload()) == TriageSignals("faq", "en", 0.82, False, False, "fake")

    def test_other_is_an_accepted_language(self) -> None:
        assert self.read(good_payload(language="other")).language == "other"

    @pytest.mark.parametrize(("value", "clamped"), [(1.7, 1.0), (-0.2, 0.0), (1, 1.0)])
    def test_confidence_is_clamped(self, value: float, clamped: float) -> None:
        assert self.read(good_payload(confidence=value)).confidence == clamped

    def test_a_numeric_string_confidence_is_read(self) -> None:
        assert self.read(good_payload(confidence="0.5")).confidence == 0.5

    @pytest.mark.parametrize(
        "payload",
        [
            [],
            "faq",
            good_payload(category="refund_please"),
            good_payload(category=None),
            good_payload(language="fr"),
            good_payload(confidence="very high"),
            good_payload(confidence=None),
            good_payload(confidence=True),
            good_payload(confidence=float("nan")),
            good_payload(confidence=float("inf")),
            good_payload(asks_for_human="no"),
            good_payload(mentions_money_or_commitment=1),
            {k: v for k, v in good_payload().items() if k != "confidence"},
        ],
    )
    def test_anything_malformed_is_unavailable(self, payload: object) -> None:
        with pytest.raises(TriageUnavailable) as caught:
            self.read(payload)
        assert "m-1" in str(caught.value)

    def test_an_unknown_category_value_is_not_echoed(self) -> None:
        with pytest.raises(TriageUnavailable) as caught:
            self.read(good_payload(category=SECRET_TEXT))
        assert "stolen" not in str(caught.value)


@dataclass
class FlakyClassifier:
    failures: list[BaseException]
    name: str = "flaky"
    calls: int = 0

    def classify(self, message: IncomingMessage) -> TriageSignals:
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return TriageSignals("faq", "en", 0.9, False, False, self.name)


class TestRetryingClassifier:
    def test_succeeds_after_transient_failures_with_backoff(self) -> None:
        slept: list[float] = []
        inner = FlakyClassifier([TriageUnavailable("a"), TriageUnavailable("b")])
        retrying = RetryingClassifier(inner, attempts=3, backoff=(0.5, 2.0), sleep=slept.append)
        assert retrying.classify(message()).category == "faq"
        assert inner.calls == 3
        assert slept == [0.5, 2.0]
        assert retrying.name == "flaky"
        assert isinstance(retrying, TriageClassifier)

    def test_gives_up_after_the_bound(self) -> None:
        inner = FlakyClassifier([TriageUnavailable("x")] * 5)
        retrying = RetryingClassifier(inner, attempts=2, backoff=(0.1,), sleep=lambda _: None)
        with pytest.raises(TriageUnavailable, match="after 2 attempts"):
            retrying.classify(message())
        assert inner.calls == 2

    def test_reuses_the_last_backoff_step(self) -> None:
        slept: list[float] = []
        inner = FlakyClassifier([TriageUnavailable("x")] * 3)
        RetryingClassifier(inner, attempts=4, backoff=(1.0,), sleep=slept.append).classify(
            message()
        )
        assert slept == [1.0, 1.0, 1.0]

    def test_an_unexpected_exception_fails_closed_without_its_message(self) -> None:
        inner = FlakyClassifier([ValueError(SECRET_TEXT)] * 3)
        retrying = RetryingClassifier(inner, attempts=3, backoff=(), sleep=lambda _: None)
        with pytest.raises(TriageUnavailable) as caught:
            retrying.classify(message(message_id="m-9"))
        assert "stolen" not in str(caught.value)
        assert "ValueError" in str(caught.value)
        assert "m-9" in str(caught.value)

    def test_the_last_unavailable_reason_is_kept(self) -> None:
        inner = FlakyClassifier([TriageUnavailable("HTTP 403: API_KEY_SERVICE_BLOCKED")] * 2)
        retrying = RetryingClassifier(inner, attempts=2, backoff=(), sleep=lambda _: None)
        with pytest.raises(TriageUnavailable) as caught:
            retrying.classify(message())
        assert "API_KEY_SERVICE_BLOCKED" in str(caught.value)
        assert "after 2 attempts" in str(caught.value)

    def test_a_keyboard_interrupt_is_not_swallowed(self) -> None:
        inner = FlakyClassifier([KeyboardInterrupt()])
        with pytest.raises(KeyboardInterrupt):
            RetryingClassifier(inner, attempts=3, sleep=lambda _: None).classify(message())

    def test_at_least_one_attempt(self) -> None:
        with pytest.raises(ValueError, match="attempts"):
            RetryingClassifier(FlakyClassifier([]), attempts=0)


class ProviderError(Exception):
    """Shaped like a LiteLLM exception: the provider's body in the text, a status code."""

    def __init__(self, text: str, status_code: int | None = None) -> None:
        super().__init__(text)
        self.status_code = status_code


@dataclass
class FakeCompletion:
    content: Any = field(default_factory=lambda: json.dumps(good_payload()))
    as_object: bool = False
    error: BaseException | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        if self.as_object:
            msg = types.SimpleNamespace(content=self.content)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])
        return {"choices": [{"message": {"content": self.content}}]}


class TestLiteLLMClassifier:
    def test_default_model_is_flash_lite_and_named(self) -> None:
        classifier = LiteLLMClassifier(CONFIG, completion=FakeCompletion())
        assert "flash-lite" in DEFAULT_MODEL
        assert classifier.name == f"litellm:{DEFAULT_MODEL}"

    def test_the_call_is_built_from_the_config(self) -> None:
        fake = FakeCompletion()
        classifier = LiteLLMClassifier(
            CONFIG,
            model="gateway/flash-lite",
            completion=fake,
            api_key="test-key",
            api_base="http://gateway.example",
            timeout=5.0,
        )
        signals = classifier.classify(message("Hi", subject="Hours"))
        assert signals.classifier == "litellm:gateway/flash-lite"

        call = fake.calls[0]
        assert call["model"] == "gateway/flash-lite"
        assert call["temperature"] == 0
        assert call["api_key"] == "test-key"
        assert call["api_base"] == "http://gateway.example"
        assert call["timeout"] == 5.0
        schema = call["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["category"]["enum"] == [
            "faq",
            "booking",
            "refund",
            "other",
            "automated",
        ]
        assert schema["properties"]["language"]["enum"] == ["en", "es", "other"]
        system, user = call["messages"]
        assert "Example Bike Workshop" in system["content"]
        assert json.loads(user["content"]) == {"subject": "Hours", "body": "Hi"}

    def test_temperature_is_left_out_for_a_model_that_rejects_it(self) -> None:
        fake = FakeCompletion()
        asked: list[str] = []

        def supports(model: str) -> bool:
            asked.append(model)
            return False

        classifier = LiteLLMClassifier(
            CONFIG, model="gemini/no-temp", completion=fake, supports_temperature=supports
        )
        classifier.classify(message())
        classifier.classify(message())
        assert "temperature" not in fake.calls[0]
        assert asked == ["gemini/no-temp"]

    def test_key_and_base_are_omitted_when_unset(self) -> None:
        fake = FakeCompletion()
        LiteLLMClassifier(CONFIG, completion=fake).classify(message())
        assert "api_key" not in fake.calls[0]
        assert "api_base" not in fake.calls[0]

    def test_a_gateway_call_is_tagged_with_its_client_channel_inbox_and_purpose(self) -> None:
        fake = FakeCompletion()
        incoming = dataclasses.replace(
            message(SECRET_TEXT, subject="Stolen"), channel_kind="messenger", inbox="12"
        )
        LiteLLMClassifier(CONFIG, model="litellm_proxy/assistant", completion=fake).classify(
            incoming
        )
        tags = fake.calls[0]["extra_body"]["metadata"]["tags"]
        assert tags == [
            "client:example-bike-workshop",
            "channel:messenger",
            "inbox:12",
            "purpose:triage",
        ]
        # Ids and fixed words only: nothing the visitor wrote.
        assert "Stolen" not in json.dumps(fake.calls[0]["extra_body"])
        assert "bike was stolen" not in json.dumps(fake.calls[0]["extra_body"])

    def test_a_message_with_no_channel_or_inbox_is_tagged_with_what_is_known(self) -> None:
        fake = FakeCompletion()
        LiteLLMClassifier(CONFIG, model="litellm_proxy/assistant", completion=fake).classify(
            message()
        )
        assert fake.calls[0]["extra_body"]["metadata"]["tags"] == [
            "client:example-bike-workshop",
            "purpose:triage",
        ]

    def test_a_call_straight_to_a_provider_carries_no_tags(self) -> None:
        fake = FakeCompletion()
        incoming = dataclasses.replace(message(), channel_kind="web_widget", inbox="3")
        LiteLLMClassifier(CONFIG, model="gemini/flash-lite", completion=fake).classify(incoming)
        # Tags are for the gateway's spend records; a provider is sent nothing extra.
        assert "extra_body" not in fake.calls[0]
        assert "metadata" not in fake.calls[0]

    def test_object_shaped_responses_are_read(self) -> None:
        fake = FakeCompletion(as_object=True)
        assert LiteLLMClassifier(CONFIG, completion=fake).classify(message()).category == "faq"

    @pytest.mark.parametrize(
        "fake",
        [
            FakeCompletion(content="not json"),
            FakeCompletion(content=None),
            FakeCompletion(content=json.dumps([1, 2])),
            FakeCompletion(content=json.dumps(good_payload(category="cake"))),
            FakeCompletion(
                content='{"category": "faq", "language": "en", "confidence": NaN, '
                '"asks_for_human": false, "mentions_money_or_commitment": false}'
            ),
        ],
    )
    def test_malformed_answers_are_unavailable(self, fake: FakeCompletion) -> None:
        with pytest.raises(TriageUnavailable):
            LiteLLMClassifier(CONFIG, completion=fake).classify(message())

    @pytest.mark.parametrize("response", [{"choices": []}, types.SimpleNamespace(choices=[])])
    def test_no_choices_is_unavailable(self, response: Any) -> None:
        with pytest.raises(TriageUnavailable, match="no choices"):
            LiteLLMClassifier(CONFIG, completion=lambda **_: response).classify(message())

    def test_a_transport_error_carries_its_type_and_never_the_prompt(self) -> None:
        fake = FakeCompletion(error=ConnectionError(f"echo of prompt: {SECRET_TEXT}"))
        with pytest.raises(TriageUnavailable) as caught:
            LiteLLMClassifier(CONFIG, completion=fake).classify(message(SECRET_TEXT))
        assert "ConnectionError" in str(caught.value)
        assert "stolen" not in str(caught.value)
        assert caught.value.__cause__ is None
        assert caught.value.__suppress_context__

    def test_a_provider_rejection_carries_its_reason_but_no_key_or_prompt(self) -> None:
        body = json.dumps(
            {
                "error": {
                    "code": 403,
                    "message": "Requests are blocked. key=AIzaSyFAKEFAKEFAKEFAKE " + SECRET_TEXT,
                    "status": "PERMISSION_DENIED",
                    "details": [{"reason": "API_KEY_SERVICE_BLOCKED"}],
                }
            }
        )
        fake = FakeCompletion(error=ProviderError(f"litellm.PermissionDeniedError: {body}", 403))
        with pytest.raises(TriageUnavailable) as caught:
            LiteLLMClassifier(CONFIG, completion=fake, api_key="fake-key").classify(
                message(SECRET_TEXT, message_id="m-7")
            )
        text = str(caught.value)
        assert "ProviderError" in text
        assert "403" in text
        assert "Requests are blocked." in text
        assert "PERMISSION_DENIED" in text
        assert "API_KEY_SERVICE_BLOCKED" in text
        assert "m-7" in text
        assert "AIzaSy" not in text
        assert "stolen" not in text
        assert caught.value.__cause__ is None

    def test_an_explicit_key_is_never_repeated(self) -> None:
        fake = FakeCompletion(
            error=ProviderError('{"error": {"message": "bad fake-explicit-key"}}')
        )
        with pytest.raises(TriageUnavailable) as caught:
            LiteLLMClassifier(CONFIG, completion=fake, api_key="fake-explicit-key").classify(
                message()
            )
        assert "fake-explicit-key" not in str(caught.value)
        assert "bad" in str(caught.value)

    def test_a_local_litellm_error_carries_its_text(self) -> None:
        error = ProviderError(
            "litellm.ProviderError: gemini does not support parameters: ['temperature'], "
            "for model=gemini-3.5-flash-lite.",
            400,
        )
        with pytest.raises(TriageUnavailable) as caught:
            LiteLLMClassifier(CONFIG, completion=FakeCompletion(error=error)).classify(message())
        assert str(caught.value).endswith(
            "ProviderError (HTTP 400): gemini does not support parameters: ['temperature'], "
            "for model=gemini-3.5-flash-lite."
        )

    def test_a_partial_echo_of_the_prompt_drops_the_text(self) -> None:
        error = ProviderError(f"invalid input near '{SECRET_TEXT[:30]}...'", 400)
        with pytest.raises(TriageUnavailable) as caught:
            LiteLLMClassifier(CONFIG, completion=FakeCompletion(error=error)).classify(
                message(SECRET_TEXT)
            )
        assert "stolen" not in str(caught.value)
        assert "invalid input" not in str(caught.value)
        assert str(caught.value).endswith("ProviderError (HTTP 400)")

    def test_without_litellm_installed_construction_explains_the_extra(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "litellm", None)
        with pytest.raises(ImportError, match=r"inbox-core\[litellm\]"):
            LiteLLMClassifier(CONFIG)

    def test_with_litellm_installed_its_completion_is_used(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = FakeCompletion()
        module = types.ModuleType("litellm")
        module.completion = fake  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "litellm", module)
        LiteLLMClassifier(CONFIG).classify(message())
        assert fake.calls
        assert module.suppress_debug_info is True


@dataclass
class FakeJevClient:
    response: Any = None
    error: BaseException | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    closed: bool = False

    def system_one(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.response

    def close(self) -> None:
        self.closed = True


def jev_response(
    category: str = "faq",
    confidence: Any = 0.91,
    language: str = "es",
    human: float = 0.2,
    money: float = 0.7,
) -> Any:
    ns = types.SimpleNamespace
    return ns(
        choices={
            "category": ns(choice=category, confidence=confidence),
            "language": ns(choice=language, confidence=0.99),
        },
        nouls={"asks_for_human": ns(noul=human), "mentions_money_or_commitment": ns(noul=money)},
    )


class TestJevClassifier:
    def test_questions_are_built_from_the_config(self) -> None:
        questions = build_questions(CONFIG)
        assert list(questions["category"]["criteria"]) == [
            "faq",
            "booking",
            "refund",
            "other",
            "automated",
        ]
        assert list(questions["language"]["criteria"]) == ["en", "es", "other"]
        assert "Example Bike Workshop" in questions["category"]["instructions"]
        assert questions["asks_for_human"]["type"] == "noul"

    def test_answers_become_signals(self) -> None:
        client = FakeJevClient(response=jev_response())
        signals = JevClassifier(CONFIG, client, model="jev-test").classify(message("Hola"))
        assert signals == TriageSignals("faq", "es", 0.91, False, True, "jev:jev-test")
        assert client.calls[0]["state"] == {"subject": "", "body": "Hola"}
        assert client.calls[0]["model"] == "jev-test"

    @pytest.mark.parametrize(
        "response",
        [
            jev_response(category="cake"),
            jev_response(language="fr"),
            jev_response(confidence="high"),
            jev_response(confidence=float("nan")),
            types.SimpleNamespace(choices={}, nouls={}),
            None,
        ],
    )
    def test_malformed_answers_are_unavailable(self, response: Any) -> None:
        with pytest.raises(TriageUnavailable):
            JevClassifier(CONFIG, FakeJevClient(response=response)).classify(message())

    def test_a_transport_error_carries_its_type_only(self) -> None:
        client = FakeJevClient(error=RuntimeError(SECRET_TEXT))
        with pytest.raises(TriageUnavailable) as caught:
            JevClassifier(CONFIG, client).classify(message(SECRET_TEXT))
        assert "RuntimeError" in str(caught.value)
        assert "stolen" not in str(caught.value)

    def test_close_is_passed_on(self) -> None:
        client = FakeJevClient()
        JevClassifier(CONFIG, client).close()
        assert client.closed
        JevClassifier(CONFIG, object()).close()  # a client without close is fine

    def test_from_api_key_without_the_sdk_explains_the_extra(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(sys.modules, "typesafe_sdk", None)
        with pytest.raises(ImportError, match=r"inbox-core\[jev\]"):
            JevClassifier.from_api_key(CONFIG, "key")

    def test_from_api_key_with_the_sdk_builds_its_client(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        built: dict[str, Any] = {}

        class TypeSafeClient:
            def __init__(self, *, api_key: str, model: str) -> None:
                built.update(api_key=api_key, model=model)

        module = types.ModuleType("typesafe_sdk")
        module.TypeSafeClient = TypeSafeClient  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "typesafe_sdk", module)
        classifier = JevClassifier.from_api_key(CONFIG, "key", model="jev-x")
        assert built == {"api_key": "key", "model": "jev-x"}
        assert classifier.name == "jev:jev-x"


def test_optional_sdks_are_not_imported_by_the_adapters_or_the_package() -> None:
    # In a fresh interpreter: inside the test process another test may already
    # have imported one of these, which made this check pass or fail by order.
    import subprocess

    optional = (
        "litellm",
        "typesafe_sdk",
        "sqlalchemy",
        "fastapi",
        "starlette",
        "uvicorn",
        "httpx",
        "apprise",
    )
    probe = (
        "import sys, inbox_core, inbox_core.adapters.litellm, inbox_core.adapters.jev,"
        " inbox_core.adapters.apprise, inbox_core.notify, inbox_core.pipeline;"
        f"print(','.join(n for n in {optional!r} if n in sys.modules))"
    )
    found = subprocess.run(  # noqa: S603 - a fixed probe in this interpreter
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert found == ""


@dataclass
class FixedClassifier:
    signals: TriageSignals | None
    name: str = "fixed"

    def classify(self, message: IncomingMessage) -> TriageSignals:
        if self.signals is None:
            raise TriageUnavailable("down")
        return self.signals


class TestShadow:
    decided = TriageSignals("faq", "en", 0.9, False, False, "decider")
    other = TriageSignals("booking", "en", 0.4, False, True, "shadow")

    def test_the_decider_answers_and_the_shadow_is_out_of_band(self) -> None:
        shadowing = ShadowingClassifier(FixedClassifier(self.decided), FixedClassifier(self.other))
        assert shadowing.classify(message()) == self.decided
        assert shadowing.last_shadow == self.other
        assert shadowing.name == "fixed"

    def test_a_shadow_failure_is_logged_by_type_and_swallowed(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        shadowing = ShadowingClassifier(FixedClassifier(self.decided), FixedClassifier(None))
        with attached_caplog(caplog, "inbox_core.shadow"):
            assert shadowing.classify(message(message_id="m-5")) == self.decided
        assert shadowing.last_shadow is None
        assert "m-5" in caplog.text
        assert "TriageUnavailable" in caplog.text
        assert caplog.records[0].levelno == logging.WARNING

    def test_a_decider_failure_propagates(self) -> None:
        shadowing = ShadowingClassifier(FixedClassifier(None), FixedClassifier(self.other))
        with pytest.raises(TriageUnavailable):
            shadowing.classify(message())

    def test_no_shadow(self) -> None:
        shadowing = ShadowingClassifier(FixedClassifier(self.decided))
        shadowing.classify(message())
        assert shadowing.last_shadow is None

    def test_agreement_is_per_field(self) -> None:
        assert agreement(self.decided, None) == {}
        assert agreement(self.decided, self.other) == {
            "category": False,
            "language": True,
            "asks_for_human": True,
            "mentions_money_or_commitment": False,
        }


class TestModelSupportsTemperature:
    def litellm(self, monkeypatch: pytest.MonkeyPatch, answer: Any) -> list[str]:
        asked: list[str] = []

        def get_supported_openai_params(*, model: str) -> Any:
            asked.append(model)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        module = types.ModuleType("litellm")
        module.get_supported_openai_params = get_supported_openai_params  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "litellm", module)
        return asked

    def test_a_model_litellm_says_rejects_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        asked = self.litellm(monkeypatch, ["max_tokens", "response_format"])
        assert model_supports_temperature("gemini/gemini-3.5-flash-lite") is False
        assert asked == ["gemini/gemini-3.5-flash-lite"]

    def test_a_model_litellm_says_accepts_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.litellm(monkeypatch, ["temperature", "max_tokens"])
        assert model_supports_temperature("gemini/gemini-2.5-flash-lite") is True

    @pytest.mark.parametrize("answer", [None, ValueError("unknown provider")])
    def test_a_model_litellm_cannot_place_keeps_it(
        self, monkeypatch: pytest.MonkeyPatch, answer: Any
    ) -> None:
        self.litellm(monkeypatch, answer)
        assert model_supports_temperature("gateway/flash-lite") is True

    def test_without_litellm_it_is_kept(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "litellm", None)
        assert model_supports_temperature("gemini/gemini-3.5-flash-lite") is True


class TestGatewayTags:
    def test_the_client_id_is_the_organisations_name_as_a_slug(self) -> None:
        assert client_id(CONFIG) == "example-bike-workshop"
        org = dataclasses.replace(CONFIG.organisation, name="  Việt Nam Hearts & Co.  ")
        assert client_id(dataclasses.replace(CONFIG, organisation=org)) == "viet-nam-hearts-co"

    def test_a_name_with_no_letters_or_digits_still_has_an_id(self) -> None:
        org = dataclasses.replace(CONFIG.organisation, name="日本")
        assert client_id(dataclasses.replace(CONFIG, organisation=org)) == "client"

    def test_only_known_channels_and_numeric_inbox_ids_are_tagged(self) -> None:
        assert gateway_tags(client="c", purpose="answer", channel_kind="sms", inbox="3 OR 1") == [
            "client:c",
            "purpose:answer",
        ]

    def test_an_unknown_purpose_is_refused(self) -> None:
        with pytest.raises(ValueError, match="purpose"):
            gateway_tags(client="c", purpose="chat")
