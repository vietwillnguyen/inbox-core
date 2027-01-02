"""The gateway's routes for the one model name inbox-core asks for, "assistant".

demo.sh runs this file with the routes in the order DEMO_MODELS names them and
writes what it prints to .local/litellm/assistant.yaml, which config.yaml
includes. Each route becomes one deployment of the "assistant" model group,
with an ``order`` (10, 20, 30, ...): LiteLLM sends every call to the lowest
order and, when that route fails (out of credit, an outage, a rate limit),
tries the next order on the same call, so the visitor never notices.

  python3 -I routes.py gemini openrouter > .local/litellm/assistant.yaml

No key is written: each route names its key as os.environ/..., which the
gateway reads from its environment. The output is JSON, which LiteLLM reads as
YAML, so this needs nothing beyond Python's standard library.

The prices are set explicitly rather than read from LiteLLM's model map, so
the daily cap (spend_cap.py) counts even a model the bundled map does not know,
and they are deliberately pessimistic: check them against Google's and
OpenRouter's current price lists (Gemini 3.5 Flash-Lite on OpenRouter is 0.30
and 2.50 US dollars per million input and output tokens) and lower them only
on purpose. A paid model added to demo.sh's list needs prices here at or above
its own. The stand-in is given the same prices, so the cap is tested the way it
runs.
"""

from __future__ import annotations

import json
import sys
from typing import Any

MODEL_NAME = "assistant"

# How long one route may take before the gateway passes the call to the next.
# Gemini Flash-Lite answers in a few seconds; the service's own wait
# (INBOX_CORE_MODEL_TIMEOUT in demo.sh) must outlast every route's together,
# or a hanging first route hands the visitor to a person before the next one
# answers.
ROUTE_TIMEOUT = 10

# At or above Gemini Flash-Lite's price, on every route.
_PRICES: dict[str, Any] = {
    "input_cost_per_token": 0.0000005,
    "output_cost_per_token": 0.000004,
}

ROUTES: dict[str, dict[str, Any]] = {
    # A deterministic stand-in served by standin_provider.py: no key, no
    # network, not a model. The default for a local run.
    "stand-in": {
        "model": "standin/quillmoor",
        **_PRICES,
    },
    # Gemini Flash-Lite straight from Google, paid from the key's Google billing.
    "gemini": {
        "model": "os.environ/DEMO_GEMINI_MODEL",
        "api_key": "os.environ/GEMINI_API_KEY",
        # Without it Gemini Flash-Lite can spend tokens on a thought summary.
        "reasoning_effort": "none",
        "timeout": ROUTE_TIMEOUT,
        # Gemini's own requests-per-minute bound for this deployment.
        "rpm": 30,
        **_PRICES,
    },
    # Gemini Flash-Lite through OpenRouter (DEMO_OPENROUTER_MODEL), paid from
    # the OpenRouter account's credit. demo.sh accepts any free (:free) slug
    # and, of the paid ones, only those it lists. Free models are for fake data
    # only.
    "openrouter": {
        "model": "os.environ/DEMO_OPENROUTER_MODEL",
        "api_key": "os.environ/OPENROUTER_API_KEY",
        "timeout": ROUTE_TIMEOUT,
        # OpenRouter's provider routing: data_collection deny skips providers
        # that store user data non-transiently and may train on it; zdr keeps to
        # endpoints with a zero data retention policy. A free model may then
        # find no endpoint.
        "extra_body": {"provider": {"data_collection": "deny", "zdr": True}},
        # OpenRouter's limit for free models is 20 requests a minute; the same
        # bound keeps a paid model's burst small.
        "rpm": 20,
        **_PRICES,
    },
}

# The gap between two routes' orders, so a deployment added in the LiteLLM
# dashboard can go before the first (order 5) or between two (order 15).
ORDER_STEP = 10


def model_list(order: list[str]) -> list[dict[str, Any]]:
    """One "assistant" deployment per route, first route first."""
    unknown = [name for name in order if name not in ROUTES]
    if unknown:
        raise ValueError(f"unknown route {unknown[0]!r}: routes are {', '.join(ROUTES)}")
    if len(set(order)) != len(order):
        raise ValueError("a route is named twice")
    if not order:
        raise ValueError("no route")
    return [
        {
            "model_name": MODEL_NAME,
            "litellm_params": {**ROUTES[name], "order": ORDER_STEP * (index + 1)},
            # A stable id, so `demo.sh models` can name the route the gateway serves.
            "model_info": {"id": f"{MODEL_NAME}-{name}"},
        }
        for index, name in enumerate(order)
    ]


# What a live bot may use: billed Gemini and paid OpenRouter. The stand-in is
# not a model and a free OpenRouter slug is for evals on test cases, never for
# a client's or the demo's visitors; routes_for_live() refuses both.
LIVE_ROUTES = ("gemini", "openrouter")
DEFAULT_MODELS = {
    "gemini": "gemini/gemini-3.5-flash-lite",
    "openrouter": "openrouter/google/gemini-3.5-flash-lite",
}


def routes_for_live(order: list[str]) -> list[str]:
    """``order`` if every route is one a live bot may use, else a ValueError saying which."""
    for name in order:
        if name not in LIVE_ROUTES:
            raise ValueError(
                f"{name!r} is not a route for live bots: use {' or '.join(LIVE_ROUTES)} (billed)"
            )
    return order


def stored_deployment(
    route: str,
    *,
    group: str,
    deployment_id: str,
    order: int,
    api_key: str,
    model: str | None = None,
    allow_stand_in: bool = False,
) -> dict[str, Any]:
    """One deployment as the gateway's /model/new takes it: literal values.

    A stored model is kept in the gateway's database, so its key and model name
    are written out here (the gateway encrypts them at rest) instead of named as
    os.environ/..., which is how the file-based routes above keep keys out of
    the file. ``model`` overrides the route's default model; a free OpenRouter
    slug is refused. ``allow_stand_in`` is for tests only.
    """
    if route == "stand-in":
        if not allow_stand_in:
            raise ValueError("'stand-in' is not a route for live bots")
    else:
        routes_for_live([route])
        if not api_key:
            raise ValueError(f"the {route} route needs its key")
    chosen = model or DEFAULT_MODELS.get(route, "")
    if route == "openrouter" and not chosen.startswith("openrouter/"):
        raise ValueError("the openrouter route takes an openrouter/<slug> model")
    if chosen.endswith(":free"):
        raise ValueError("a free model is for evals on test cases, not a live route")
    params = {
        name: value for name, value in ROUTES[route].items() if name not in ("model", "api_key")
    }
    params["model"] = chosen or ROUTES[route]["model"]
    if route != "stand-in":
        params["api_key"] = api_key
    params["order"] = order
    return {
        "model_name": group,
        "litellm_params": params,
        "model_info": {"id": deployment_id},
    }


EMBEDDING_GROUP = "embedding"
"""The model name inbox-core asks for to embed a question or a knowledge entry."""

EMBEDDING_PRICE: dict[str, Any] = {"input_cost_per_token": 0.0000004}
"""Priced at or above Gemini Embedding 2's 0.20 US dollars per million tokens, so the daily
cap counts embeddings; an embedding has no output."""


DEFAULT_EMBEDDING_MODEL = "gemini/gemini-embedding-2"
"""The model an embedding group serves when nothing names another (measured best in INC-277)."""


def stored_embedding(
    *, group: str, deployment_id: str, order: int, api_key: str, model: str | None = None
) -> dict[str, Any]:
    """One embedding deployment as /model/new takes it, on the billed Gemini key.

    Priced like the demo's group so a client's daily cap counts embeddings. Only a Gemini
    model is taken: a visitor's question must not reach another provider.
    """
    chosen = model or DEFAULT_EMBEDDING_MODEL
    if not chosen.startswith("gemini/"):
        raise ValueError("the embedding model must be a gemini/<model>")
    if not api_key:
        raise ValueError("the embedding group needs the gemini key")
    return {
        "model_name": group,
        "litellm_params": {
            "model": chosen,
            "api_key": api_key,
            "timeout": ROUTE_TIMEOUT,
            "order": order,
            **EMBEDDING_PRICE,
        },
        "model_info": {"id": deployment_id},
    }


def embedding_deployments(order: list[str]) -> list[dict[str, Any]]:
    """The embedding group's deployment: Gemini on the billed key, if ``order`` has ``gemini``.

    The model is DEMO_GEMINI_EMBEDDING_MODEL in the gateway's environment, so the embedding
    model changes with a gateway reload and no inbox-core build: inbox-core always asks for
    ``embedding``, and a running service notices the new model from the gateway's
    ``x-litellm-model-name`` response header and embeds its knowledge again. Only the billed
    Gemini key is used: a visitor's question must not reach a free tier or OpenRouter.
    """
    if "gemini" not in order:
        return []
    return [
        {
            "model_name": EMBEDDING_GROUP,
            "litellm_params": {
                "model": "os.environ/DEMO_GEMINI_EMBEDDING_MODEL",
                "api_key": "os.environ/GEMINI_API_KEY",
                "timeout": ROUTE_TIMEOUT,
                "rpm": 60,
                **EMBEDDING_PRICE,
            },
            "model_info": {"id": f"{EMBEDDING_GROUP}-gemini"},
        }
    ]


def render_embedding(order: list[str]) -> str:
    """The file config.yaml includes for the embedding group, empty of models without Gemini."""
    header = "# Written by demo.sh (litellm/routes.py embedding); not edited by hand.\n"
    return header + json.dumps({"model_list": embedding_deployments(order)}, indent=2) + "\n"


def render(order: list[str]) -> str:
    """The file config.yaml includes, for these routes in this order."""
    header = (
        "# Written by demo.sh from DEMO_MODELS (litellm/routes.py); not edited by hand.\n"
        f"# Routes in order: {', '.join(order)}\n"
    )
    return header + json.dumps({"model_list": model_list(order)}, indent=2) + "\n"


def main(argv: list[str]) -> int:
    """Print the file for the routes named, or say why not (exit status 2)."""
    try:
        if argv[:1] == ["embedding"]:
            sys.stdout.write(render_embedding(argv[1:]))
        else:
            sys.stdout.write(render(argv))
    except ValueError as error:
        print(f"routes.py: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
