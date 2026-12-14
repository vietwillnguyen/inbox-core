"""The gateway's daily spend cap, counted across every route of "assistant".

config.yaml loads this file as a callback. Before each call it reads what the
gateway has spent in the current window from Redis, and refuses the call once
that reaches DEMO_DAILY_BUDGET_USD; after each call that worked it adds the
call's cost. The window starts with the first spend and lasts a day (a Redis
key that expires), so a restart does not reset it, and a call that fell back
from one route to another is counted once, at the route that answered.

LiteLLM's own deployment budgets count each route apart, so with two routes the
gateway could spend twice the cap; this one total is why the cap is here.

Once the cap is reached the gateway refuses the call, inbox-core's classifier
is then unavailable, and the core fails closed: the visitor gets the shop's
fixed holding message and the conversation goes to a person. No model is
called again until the window rolls over. If Redis cannot be read, the call is
refused too: the cap never lets spend through unseen.
"""

from __future__ import annotations

import os
from typing import Any

import litellm
from litellm.integrations.custom_logger import CustomLogger
from redis.asyncio import Redis

KEY = "inbox-core:spend:1d"
WINDOW_SECONDS = 24 * 60 * 60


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
    def _cap() -> float:
        return float(os.environ["DEMO_DAILY_BUDGET_USD"])

    async def async_pre_call_hook(
        self, user_api_key_dict: Any, cache: Any, data: dict, call_type: Any
    ) -> dict:
        """Refuse the call once the window's spend has reached the cap."""
        cap = self._cap()
        spent = float(await self._client().get(KEY) or 0)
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
        cost = float(logged.get("response_cost") or kwargs.get("response_cost") or 0)
        if cost <= 0:
            return
        # The window starts at the first spend: set its end only once, in the
        # same transaction as the spend, so the key never outlives its window.
        async with self._client().pipeline(transaction=True) as pipe:
            pipe.incrbyfloat(KEY, cost)
            pipe.expire(KEY, WINDOW_SECONDS, nx=True)
            await pipe.execute()


cap = DailySpendCap()
