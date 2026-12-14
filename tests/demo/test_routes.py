"""deploy/demo/litellm/routes.py: the gateway's "assistant" routes, in DEMO_MODELS' order."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "demo" / "litellm" / "routes.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("routes", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


routes = _load()


def _body(text: str) -> dict[str, Any]:
    """The rendered file without its comment lines: JSON, which YAML reads too."""
    lines = [line for line in text.splitlines() if not line.startswith("#")]
    loaded: dict[str, Any] = json.loads("\n".join(lines))
    return loaded


def test_every_route_is_one_deployment_of_assistant_first_route_lowest_order() -> None:
    deployments = routes.model_list(["openrouter", "gemini", "stand-in"])

    assert [d["model_name"] for d in deployments] == ["assistant"] * 3
    assert [d["litellm_params"]["order"] for d in deployments] == [10, 20, 30]
    assert [d["model_info"]["id"] for d in deployments] == [
        "assistant-openrouter",
        "assistant-gemini",
        "assistant-stand-in",
    ]


def test_a_new_order_changes_only_the_orders() -> None:
    first = {d["model_info"]["id"]: d for d in routes.model_list(["gemini", "openrouter"])}
    second = {d["model_info"]["id"]: d for d in routes.model_list(["openrouter", "gemini"])}

    assert first["assistant-gemini"]["litellm_params"]["order"] == 10
    assert second["assistant-gemini"]["litellm_params"]["order"] == 20
    for ident in first:
        a = dict(first[ident]["litellm_params"], order=None)
        b = dict(second[ident]["litellm_params"], order=None)
        assert a == b


def test_keys_are_named_never_written() -> None:
    gemini, openrouter = routes.model_list(["gemini", "openrouter"])

    assert gemini["litellm_params"]["api_key"] == "os.environ/GEMINI_API_KEY"
    assert openrouter["litellm_params"]["api_key"] == "os.environ/OPENROUTER_API_KEY"


def test_openrouter_keeps_its_privacy_preferences() -> None:
    (openrouter,) = routes.model_list(["openrouter"])

    assert openrouter["litellm_params"]["extra_body"] == {
        "provider": {"data_collection": "deny", "zdr": True}
    }


def test_every_route_is_priced_so_the_daily_cap_counts_it() -> None:
    for deployment in routes.model_list(list(routes.ROUTES)):
        params = deployment["litellm_params"]
        assert params["input_cost_per_token"] >= 0.0000003
        assert params["output_cost_per_token"] >= 0.0000025
        # The cap is spend_cap.py's one total, not a budget per route.
        assert "max_budget" not in params


@pytest.mark.parametrize(
    ("order", "message"),
    [
        (["gpt"], "unknown route 'gpt'"),
        (["gemini", "gemini"], "named twice"),
        ([], "no route"),
    ],
)
def test_an_unusable_order_is_refused(order: list[str], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        routes.model_list(order)


def test_the_file_names_the_order_and_reads_as_a_model_list() -> None:
    text = routes.render(["gemini", "openrouter"])

    assert "# Routes in order: gemini, openrouter" in text
    body = _body(text)
    assert [d["model_info"]["id"] for d in body["model_list"]] == [
        "assistant-gemini",
        "assistant-openrouter",
    ]


def test_the_command_line_prints_the_file_or_refuses() -> None:
    done = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, "-I", str(SCRIPT), "stand-in"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert _body(done.stdout)["model_list"][0]["litellm_params"]["model"] == "standin/quillmoor"

    refused = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, "-I", str(SCRIPT), "gpt"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode == 2
    assert refused.stdout == ""
    assert "routes.py: unknown route 'gpt'" in refused.stderr


def test_the_service_waits_long_enough_for_every_route_to_time_out() -> None:
    """A route that hangs is passed over only after its timeout.

    The service gives up on a model call after INBOX_CORE_MODEL_TIMEOUT, so if
    that were shorter than every route's timeout together, a hanging first
    route would hand the visitor to a person before the next route answered.
    """
    demo = (ROOT / "deploy" / "demo" / "demo.sh").read_text()
    settings = [
        line.split("=", 1)[1]
        for line in demo.splitlines()
        if line.startswith("INBOX_CORE_MODEL_TIMEOUT=")
    ]
    assert len(settings) == 1
    waits = [route["timeout"] for route in routes.ROUTES.values() if "timeout" in route]
    assert waits, "every provider route has its own timeout"
    assert sum(waits) < float(settings[0])
