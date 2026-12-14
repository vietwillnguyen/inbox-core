"""Switching the model: ``demo.sh reload-models`` restarts the gateway alone.

The routes behind "assistant" and their order come from DEMO_MODELS; applying
a change recreates the LiteLLM gateway's container from the same image, while
inbox-core and everything else keep running, and visitors are answered through
the gateway again. That the new order is the one used, and that a failing first
route falls back to the next, is deploy/tests/model_routes_test.sh's.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable

from tests.demo_e2e.bundle import Visitor, compose, demo, until


def container(service: str) -> dict[str, str]:
    (ident,) = compose("ps", "-q", service).split()
    out = subprocess.run(  # noqa: S603 - the bundle's own container
        [  # noqa: S607
            "docker",
            "inspect",
            "-f",
            "{{.Id}} {{.Image}} {{.State.StartedAt}}",
            ident,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return {"id": out[0], "image": out[1], "started": out[2]}


def test_reloading_the_models_restarts_the_gateway_alone(
    visitor: Callable[[], Visitor],
) -> None:
    gateway, service = container("litellm"), container("inbox-core")

    out = demo("reload-models")

    assert "assistant: stand-in" in out
    assert "order 10   stand-in" in out
    after = container("litellm")
    assert after["id"] != gateway["id"]
    assert after["image"] == gateway["image"]
    assert container("inbox-core") == service

    person = visitor()
    person.say("What are your opening hours?")
    (reply,) = until(person.replies)
    assert "Tuesday to Friday from 8am to 6pm" in reply


def test_models_names_the_routes_and_what_the_gateway_serves() -> None:
    out = demo("models")

    assert out.startswith("assistant: stand-in, at most ")
    assert "the gateway serves, first route first:" in out
    assert "order 10   stand-in     standin/quillmoor" in out
