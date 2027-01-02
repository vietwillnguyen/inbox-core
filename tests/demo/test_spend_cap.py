"""deploy/demo/litellm/spend_cap.py: the daily cap, counted per client on the multi-client host.

The hook is run against a fake Redis; deploy/tests/hosted_gateway_test.sh runs it in the
real gateway with a real Redis. Intent: INC-19 part 2 asks for the demo's cap "counted
per client and still failing closed when Redis cannot be read", and for spend records
tagged by client that a caller cannot forge.
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import logging
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "demo" / "litellm" / "spend_cap.py"
MODULES = (
    "litellm",
    "litellm.integrations",
    "litellm.integrations.custom_logger",
    "redis",
    "redis.asyncio",
)


class BudgetExceededError(Exception):
    """LiteLLM's error for a spent budget."""

    def __init__(self, current_cost: float, max_budget: float, message: str) -> None:
        super().__init__(message)
        self.current_cost = current_cost
        self.max_budget = max_budget


class FakeRedis:
    """The few calls the cap makes, over a dict; ``down`` makes every one raise."""

    def __init__(self) -> None:
        self.values: dict[str, float] = {}
        self.expiries: dict[str, int] = {}
        self.down = False

    async def get(self, key: str) -> str | None:
        if self.down:
            raise ConnectionError("redis is down")
        return None if key not in self.values else str(self.values[key])

    def pipeline(self, transaction: bool = True) -> FakePipeline:
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, redis: FakeRedis) -> None:
        self.redis = redis
        self.steps: list[tuple[str, str, float | int]] = []

    async def __aenter__(self) -> FakePipeline:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    def incrbyfloat(self, key: str, amount: float) -> None:
        self.steps.append(("incr", key, amount))

    def expire(self, key: str, seconds: int, nx: bool = False) -> None:
        assert nx, "a window must start once, at its first spend"
        self.steps.append(("expire", key, seconds))

    async def execute(self) -> None:
        for kind, key, amount in self.steps:
            if kind == "incr":
                self.redis.values[key] = self.redis.values.get(key, 0.0) + float(amount)
            else:
                self.redis.expiries.setdefault(key, int(amount))


class BadRequestError(Exception):
    """LiteLLM's error for a call it will not make."""

    def __init__(self, message: str, model: str, llm_provider: str) -> None:
        super().__init__(message)


@pytest.fixture
def cap_module(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    litellm = ModuleType("litellm")
    litellm.BudgetExceededError = BudgetExceededError  # type: ignore[attr-defined]
    litellm.BadRequestError = BadRequestError  # type: ignore[attr-defined]
    custom_logger = ModuleType("litellm.integrations.custom_logger")
    custom_logger.CustomLogger = type("CustomLogger", (), {})  # type: ignore[attr-defined]
    redis_asyncio = ModuleType("redis.asyncio")
    redis_asyncio.Redis = FakeRedis  # type: ignore[attr-defined]
    stubs = {
        "litellm": litellm,
        "litellm.integrations": ModuleType("litellm.integrations"),
        "litellm.integrations.custom_logger": custom_logger,
        "redis": ModuleType("redis"),
        "redis.asyncio": redis_asyncio,
    }
    for name in MODULES:
        monkeypatch.setitem(sys.modules, name, stubs[name])
    # Importing the file installs the gateway's log filter; the test run keeps its own.
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    monkeypatch.setattr(logging, "_logRecordFactory", logging.getLogRecordFactory())
    spec = importlib.util.spec_from_file_location("spend_cap_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("DEMO_DAILY_BUDGET_USD", "5")
    return module


def hook(module: ModuleType, redis: FakeRedis) -> Any:
    capped = module.DailySpendCap()
    capped._redis = redis
    return capped


def key(**metadata: Any) -> SimpleNamespace:
    return SimpleNamespace(metadata=metadata)


def pre_call(capped: Any, api_key: Any, data: dict[str, Any] | None = None) -> dict[str, Any]:
    return asyncio.run(capped.async_pre_call_hook(api_key, None, data or {}, "completion"))


def success(capped: Any, cost: float, client: str = "") -> None:
    metadata = {"user_api_key_metadata": {"client": client}} if client else {}
    asyncio.run(
        capped.async_log_success_event(
            {
                "standard_logging_object": {"response_cost": cost},
                "litellm_params": {"metadata": metadata},
            },
            None,
            None,
            None,
        )
    )


def test_a_clients_spend_is_counted_apart_from_every_other_clients(cap_module: ModuleType) -> None:
    redis = FakeRedis()
    capped = hook(cap_module, redis)
    success(capped, 0.003, "alpha")
    success(capped, 0.001, "bravo")
    assert redis.values == {
        "inbox-core:spend:1d:alpha": pytest.approx(0.003),
        "inbox-core:spend:1d:bravo": pytest.approx(0.001),
    }
    with pytest.raises(BudgetExceededError):
        pre_call(capped, key(client="alpha", daily_cap_usd=0.003))
    pre_call(capped, key(client="bravo", daily_cap_usd=0.003))


def test_the_cap_is_the_keys_own_not_the_gateways(cap_module: ModuleType) -> None:
    redis = FakeRedis()
    redis.values["inbox-core:spend:1d:alpha"] = 1.0
    capped = hook(cap_module, redis)
    with pytest.raises(BudgetExceededError):
        pre_call(capped, key(client="alpha", daily_cap_usd=1))
    pre_call(capped, key(client="alpha", daily_cap_usd=1.5))


def test_the_gateways_own_calls_keep_the_demos_one_window(cap_module: ModuleType) -> None:
    redis = FakeRedis()
    capped = hook(cap_module, redis)
    success(capped, 6.0)
    assert redis.values == {"inbox-core:spend:1d": pytest.approx(6.0)}
    with pytest.raises(BudgetExceededError):
        pre_call(capped, key())


def test_a_window_starts_at_the_first_spend_and_is_a_day_long(cap_module: ModuleType) -> None:
    redis = FakeRedis()
    capped = hook(cap_module, redis)
    success(capped, 0.1, "alpha")
    success(capped, 0.1, "alpha")
    assert redis.expiries == {"inbox-core:spend:1d:alpha": 86400}


def test_with_redis_unreadable_the_call_is_refused(cap_module: ModuleType) -> None:
    redis = FakeRedis()
    redis.down = True
    capped = hook(cap_module, redis)
    with pytest.raises(ConnectionError):
        pre_call(capped, key(client="alpha", daily_cap_usd=5))
    with pytest.raises(ConnectionError):
        pre_call(capped, key())


def test_a_client_key_with_no_cap_is_refused_rather_than_uncapped(cap_module: ModuleType) -> None:
    capped = hook(cap_module, FakeRedis())
    with pytest.raises(KeyError):
        pre_call(capped, key(client="alpha"))


@pytest.mark.parametrize("name", ["Alpha", "a", "alpha:1d", "../x", "alpha bravo"])
def test_a_key_whose_client_is_not_a_client_name_is_refused(
    cap_module: ModuleType, name: str
) -> None:
    capped = hook(cap_module, FakeRedis())
    with pytest.raises(ValueError, match="not a client name"):
        pre_call(capped, key(client=name, daily_cap_usd=5))


def test_the_clients_own_tag_replaces_any_the_caller_sent(cap_module: ModuleType) -> None:
    capped = hook(cap_module, FakeRedis())
    data = {
        "metadata": {"tags": ["client:bravo", "purpose:triage", "channel:email"]},
        "tags": ["client:bravo"],
    }
    out = pre_call(capped, key(client="alpha", daily_cap_usd=5), data)
    assert out["metadata"]["tags"] == ["purpose:triage", "channel:email", "client:alpha"]
    assert "tags" not in out


@pytest.mark.parametrize("call_type", ["embedding", "aembedding"])
def test_a_client_key_may_embed_and_the_call_is_tagged_and_capped(
    cap_module: ModuleType, call_type: str
) -> None:
    capped = hook(cap_module, FakeRedis())
    out = asyncio.run(
        capped.async_pre_call_hook(key(client="alpha", daily_cap_usd=5), None, {}, call_type)
    )
    assert out["metadata"]["tags"] == ["client:alpha"]


def test_an_embedding_is_refused_once_the_client_has_spent_its_cap(cap_module: ModuleType) -> None:
    redis = FakeRedis()
    capped = hook(cap_module, redis)
    success(capped, 5.0, client="alpha")
    with pytest.raises(BudgetExceededError):
        asyncio.run(
            capped.async_pre_call_hook(key(client="alpha", daily_cap_usd=5), None, {}, "embedding")
        )


def test_an_embeddings_cost_is_counted_for_the_client_in_litellm_metadata(
    cap_module: ModuleType,
) -> None:
    redis = FakeRedis()
    capped = hook(cap_module, redis)
    asyncio.run(
        capped.async_log_success_event(
            {
                "standard_logging_object": {"response_cost": 0.25},
                "litellm_params": {
                    "litellm_metadata": {"user_api_key_metadata": {"client": "alpha"}}
                },
            },
            None,
            None,
            None,
        )
    )
    assert float(redis.values[cap_module.key_for("alpha")]) == 0.25


@pytest.mark.parametrize("call_type", ["responses", "anthropic_messages"])
def test_a_client_key_may_only_make_chat_and_embedding_calls_so_none_escapes_its_cap(
    cap_module: ModuleType, call_type: str
) -> None:
    capped = hook(cap_module, FakeRedis())
    with pytest.raises(BadRequestError, match="chat completion and embedding"):
        asyncio.run(
            capped.async_pre_call_hook(key(client="alpha", daily_cap_usd=5), None, {}, call_type)
        )


def test_the_gateways_own_key_may_make_any_call_type(cap_module: ModuleType) -> None:
    capped = hook(cap_module, FakeRedis())
    out = asyncio.run(capped.async_pre_call_hook(key(), None, {"x": 1}, "responses"))
    assert out == {"x": 1}


def test_a_call_with_no_tags_gets_its_clients(cap_module: ModuleType) -> None:
    capped = hook(cap_module, FakeRedis())
    out = pre_call(capped, key(client="alpha", daily_cap_usd=5))
    assert out["metadata"]["tags"] == ["client:alpha"]


class TestProviderTextInLogs:
    """Message content never reaches the gateway's logs, even when a provider's error echoes it."""

    ECHO = (
        "litellm.BadRequestError: GeminiException BadRequestError - "
        '{"error": {"message": "bad request: {\\"text\\": \\"my order number is 4417\\"}"}}'
    )

    def test_what_a_provider_said_after_its_error_class_is_withheld(
        self, cap_module: ModuleType
    ) -> None:
        text = cap_module.withhold_provider_text("call 7 failed: " + self.ECHO)

        assert text == "call 7 failed: litellm.BadRequestError: (text withheld)"

    def test_a_provider_error_in_a_log_message_loses_its_text_but_keeps_its_class(
        self, cap_module: ModuleType
    ) -> None:
        message = "failed: GeminiException BadRequestError - my order number is 4417"

        assert (
            cap_module.withhold_provider_text(message)
            == "failed: GeminiException BadRequestError - (text withheld)"
        )

    def test_a_traceback_line_of_a_provider_exception_is_withheld(
        self, cap_module: ModuleType
    ) -> None:
        line = "litellm.llms.openrouter.common_utils.OpenRouterException: my order number is 4417"

        assert (
            cap_module.withhold_provider_text(line)
            == "litellm.llms.openrouter.common_utils.OpenRouterException: (text withheld)"
        )

    def test_a_line_that_says_nothing_of_a_provider_is_kept_whole(
        self, cap_module: ModuleType
    ) -> None:
        line = "the daily model budget is spent: 1.0000 of 1.00 US dollars - try again tomorrow"

        assert cap_module.withhold_provider_text(line) == line

    def test_a_log_record_made_after_the_filter_is_installed_carries_no_provider_text(
        self, cap_module: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original = logging.getLogRecordFactory()
        monkeypatch.setattr(logging, "_logRecordFactory", original)
        cap_module.install_log_filter()
        try:
            try:
                raise RuntimeError(self.ECHO)
            except RuntimeError:
                record = logging.getLogger("t").makeRecord(
                    "t", logging.ERROR, __file__, 1, "failed: %s", (self.ECHO,), sys.exc_info()
                )
        finally:
            logging.setLogRecordFactory(original)

        formatted = logging.Formatter().format(record)
        assert "4417" not in formatted
        assert "(text withheld)" in formatted

    def test_an_access_log_record_keeps_its_arguments_for_uvicorns_formatter(
        self, cap_module: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original = logging.getLogRecordFactory()
        monkeypatch.setattr(logging, "_logRecordFactory", original)
        cap_module.install_log_filter()
        try:
            args = ("10.0.0.1:5000", "POST", "/v1/chat/completions", "1.1", 200)
            record = logging.getLogger("t").makeRecord(
                "t", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None
            )
        finally:
            logging.setLogRecordFactory(original)

        assert record.args == args
        assert record.getMessage() == '10.0.0.1:5000 - "POST /v1/chat/completions HTTP/1.1" 200'

    def test_a_log_call_that_cannot_be_formatted_still_reaches_its_handler(
        self, cap_module: ModuleType, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        original = logging.getLogRecordFactory()
        monkeypatch.setattr(logging, "_logRecordFactory", original)
        cap_module.install_log_filter()
        try:
            record = logging.getLogger("t").makeRecord(
                "t", logging.INFO, __file__, 1, "%s and %s", ("one",), None
            )
        finally:
            logging.setLogRecordFactory(original)

        assert record.msg == "%s and %s"

    def test_the_output_streams_withhold_text_a_line_at_a_time_and_keep_what_a_subprocess_asks(
        self, cap_module: ModuleType
    ) -> None:
        sink = io.StringIO()
        stream = cap_module._Withholding(sink)

        stream.write("first line\n" + self.ECHO[:40])
        stream.write(self.ECHO[40:] + "\n")

        assert sink.getvalue().splitlines()[0] == "first line"
        assert "4417" not in sink.getvalue()
        assert stream.getvalue() == sink.getvalue()
