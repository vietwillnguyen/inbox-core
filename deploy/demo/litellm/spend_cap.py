"""The gateway's daily spend cap, counted across every route of a model group.

config.yaml loads this file as a callback. Before each call it reads what the
gateway has spent in the current window from Redis, and refuses the call once
that reaches DEMO_DAILY_BUDGET_USD; after each call that worked it adds the
call's cost. The window starts with the first spend and lasts a day (a Redis
key that expires), so a restart does not reset it, and a call that fell back
from one route to another is counted once, at the route that answered.

LiteLLM's own deployment budgets count each route apart, so with two routes the
gateway could spend twice the cap; this one total is why the cap is here.

On the multi-client host (deploy/hosted) every client has its own gateway key
whose metadata names the client and its cap in US dollars (``client`` and
``daily_cap_usd``). The count and the window are then the client's own: another
client's spend never reaches it. The same hook replaces any ``client:`` tag the
caller sent with the key's own client, so the records the spend reports read
cannot be forged by a caller. A call with a client key whose metadata names no
cap is refused, as is any call when Redis cannot be read.

Once the cap is reached the gateway refuses the call, inbox-core's classifier
is then unavailable, and the core fails closed: the visitor gets the shop's
fixed holding message and the conversation goes to a person. No model is
called again until the window rolls over. If Redis cannot be read, the call is
refused too: the cap never lets spend through unseen.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import traceback
from typing import Any

import litellm
from litellm.integrations.custom_logger import CustomLogger
from redis.asyncio import Redis

KEY = "inbox-core:spend:1d"
WINDOW_SECONDS = 24 * 60 * 60
CLIENT = re.compile(r"[a-z][a-z0-9-]{1,30}")


# LiteLLM logs a failed provider call with the provider's error text, and some
# providers echo the request in it: a visitor's message in the gateway's log.
# Everything after "<Provider>Exception <Class>Error - " is withheld.
_PROVIDER_TEXT = re.compile(r"([\w.]+(?:Error|Exception)(?: [\w.]*Error)*) - .*", re.DOTALL)


# A traceback line of LiteLLM's own provider exception: "litellm.<module>.<Class>: <text>".
_PROVIDER_LINE = re.compile(r"(litellm\.[\w.]*(?:Error|Exception)): .*")


def withhold_provider_text(text: str) -> str:
    """``text`` without what a provider's error said after its class name."""
    text = _PROVIDER_LINE.sub(r"\1: (text withheld)", text)
    return _PROVIDER_TEXT.sub(r"\1 - (text withheld)", text)


class _Withholding:
    """Standard output or error that withholds provider text, a line at a time.

    LiteLLM prints some tracebacks itself, past the logging module.
    """

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._pending = ""

    def __getattr__(self, name: str) -> Any:
        # fileno, isatty, encoding: what a subprocess or a logging handler asks of a stream.
        return getattr(self._stream, name)

    def write(self, text: str) -> int:
        *lines, self._pending = (self._pending + text).split("\n")
        for line in lines:
            self._stream.write(withhold_provider_text(line) + "\n")
        return len(text)

    def flush(self) -> None:
        if self._pending:
            self._stream.write(withhold_provider_text(self._pending))
            self._pending = ""
        self._stream.flush()


def install_log_filter() -> None:
    """Keep provider error text out of every log record the gateway makes."""
    make = logging.getLogRecordFactory()
    if getattr(make, "withholds_provider_text", False):
        return

    def factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = make(*args, **kwargs)
        # Leave msg and args alone unless text was withheld: uvicorn's access formatter
        # unpacks args, and a record whose formatting fails must reach the handler as it was.
        try:
            message = record.getMessage()
        except Exception:
            message = ""
        clean = withhold_provider_text(message)
        if clean != message:
            record.msg = clean
            record.args = None
        if record.exc_info and record.exc_info[0] is not None:
            record.exc_text = withhold_provider_text(
                "".join(traceback.format_exception(*record.exc_info))
            )
        return record

    factory.withholds_provider_text = True  # type: ignore[attr-defined]
    logging.setLogRecordFactory(factory)
    sys.stdout = _Withholding(sys.stdout)
    sys.stderr = _Withholding(sys.stderr)


install_log_filter()


CLIENT_CALL_TYPES = frozenset({"completion", "acompletion", "embedding", "aembedding"})


def key_for(client: str) -> str:
    """The Redis key of a client's window; the gateway's own (no client) keeps ``KEY``."""
    return f"{KEY}:{client}" if client else KEY


def client_of(user_api_key_dict: Any) -> str:
    """The client a gateway key belongs to, from its metadata; empty for a key with none.

    Raises ValueError for a name that is not a client name, so a malformed key
    is refused rather than counted under a made-up Redis key.
    """
    metadata = getattr(user_api_key_dict, "metadata", None) or {}
    client = str(metadata.get("client") or "")
    if client and not CLIENT.fullmatch(client):
        raise ValueError("the key's client is not a client name")
    return client


class DailySpendCap(CustomLogger):
    """Refuses calls once the window's spend reaches the cap; counts each call's cost."""

    def __init__(self) -> None:
        super().__init__()
        self._redis: Redis | None = None

    def _client(self) -> Redis:
        if self._redis is None:
            self._redis = Redis(
                host=os.environ.get("SPEND_CAP_REDIS_HOST", "redis"),
                port=int(os.environ.get("SPEND_CAP_REDIS_PORT", "6379")),
                password=os.environ.get("REDIS_PASSWORD") or None,
                socket_timeout=3,
                socket_connect_timeout=3,
            )
        return self._redis

    @staticmethod
    def _cap(user_api_key_dict: Any, client: str) -> float:
        """The key's own cap for a client key, else the gateway's DEMO_DAILY_BUDGET_USD."""
        if client:
            metadata = getattr(user_api_key_dict, "metadata", None) or {}
            return float(metadata["daily_cap_usd"])
        return float(os.environ["DEMO_DAILY_BUDGET_USD"])

    async def async_pre_call_hook(
        self, user_api_key_dict: Any, cache: Any, data: dict, call_type: Any
    ) -> dict:
        """Refuse the call once the window's spend has reached the cap."""
        client = client_of(user_api_key_dict)
        # Tagged first, so a call refused below is still recorded for its client.
        if client:
            # Other call types keep LiteLLM's metadata elsewhere (litellm_metadata), where the
            # cap and the client tag would not see them; a client key is for chat and embeddings.
            if str(getattr(call_type, "value", call_type)) not in CLIENT_CALL_TYPES:
                raise litellm.BadRequestError(
                    message="a client key may only make chat completion and embedding calls",
                    model=str(data.get("model") or ""),
                    llm_provider="litellm_proxy",
                )
            _tag_client(data, client)
        cap = self._cap(user_api_key_dict, client)
        spent = float(await self._client().get(key_for(client)) or 0)
        if spent >= cap:
            raise litellm.BudgetExceededError(
                current_cost=spent,
                max_budget=cap,
                message=f"the daily model budget is spent: {spent:.4f} of {cap:.2f} US dollars",
            )
        return data

    async def async_log_success_event(
        self, kwargs: dict, response_obj: Any, start_time: Any, end_time: Any
    ) -> None:
        """Add the cost of a call that worked, at the route that answered."""
        logged = kwargs.get("standard_logging_object") or {}
        client = _client_from_call(kwargs)
        cost = float(logged.get("response_cost") or kwargs.get("response_cost") or 0)
        if cost <= 0:
            return
        # The window starts at the first spend: set its end only once, in the
        # same transaction as the spend, so the key never outlives its window.
        async with self._client().pipeline(transaction=True) as pipe:
            pipe.incrbyfloat(key_for(client), cost)
            pipe.expire(key_for(client), WINDOW_SECONDS, nx=True)
            await pipe.execute()


def _tag_client(data: dict, client: str) -> None:
    """Make ``client:<client>`` the only client tag the call carries."""
    metadata = data.setdefault("metadata", {})
    kept = [
        tag
        for tag in metadata.get("tags") or []
        if not (isinstance(tag, str) and tag.startswith("client:"))
    ]
    metadata["tags"] = [*kept, f"client:{client}"]
    data.pop("tags", None)


def _client_from_call(kwargs: dict) -> str:
    """The client whose key made the call, from the metadata LiteLLM keeps for the call."""
    params = kwargs.get("litellm_params") or {}
    # An embedding call keeps the key's metadata in litellm_metadata, as other non-chat calls do.
    metadata = params.get("metadata") or params.get("litellm_metadata") or {}
    key_metadata = metadata.get("user_api_key_metadata") or {}
    client = str(key_metadata.get("client") or "")
    return client if CLIENT.fullmatch(client) else ""


cap = DailySpendCap()
