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


class TestStoredDeployment:
    """The gateway's stored-model body for a live client (INC-19 part 2: paid routes only)."""

    def body(self, route: str = "gemini", **more: Any) -> dict[str, Any]:
        args: dict[str, Any] = {
            "group": "assistant-alpha",
            "deployment_id": "assistant-alpha--g0001-0123456789ab-" + route,
            "order": 999_990,
            "api_key": "literal-key-for-tests",
        }
        return routes.stored_deployment(route, **{**args, **more})  # type: ignore[no-any-return]

    def test_the_body_is_the_groups_deployment_with_literal_values_and_its_order(self) -> None:
        body = self.body("gemini")

        assert body["model_name"] == "assistant-alpha"
        assert body["model_info"] == {"id": "assistant-alpha--g0001-0123456789ab-gemini"}
        assert body["litellm_params"]["model"] == "gemini/gemini-3.5-flash-lite"
        assert body["litellm_params"]["api_key"] == "literal-key-for-tests"
        assert body["litellm_params"]["order"] == 999_990

    def test_a_chosen_model_replaces_the_default(self) -> None:
        body = self.body("openrouter", model="openrouter/vendor/paid-model")

        assert body["litellm_params"]["model"] == "openrouter/vendor/paid-model"

    @pytest.mark.parametrize("model", ["openrouter/vendor/some-model:free", "vendor/paid-model"])
    def test_a_free_or_unprefixed_openrouter_model_is_refused(self, model: str) -> None:
        with pytest.raises(ValueError, match=r"free model|openrouter/<slug>"):
            self.body("openrouter", model=model)

    def test_the_stand_in_is_for_tests_only(self) -> None:
        with pytest.raises(ValueError, match="not a route for live bots"):
            self.body("stand-in")
        assert "api_key" not in self.body("stand-in", allow_stand_in=True)["litellm_params"]

    def test_a_route_without_its_key_is_refused(self) -> None:
        with pytest.raises(ValueError, match="needs its key"):
            self.body("gemini", api_key="")

    def test_only_billed_routes_are_live_routes(self) -> None:
        assert routes.routes_for_live(["gemini", "openrouter"]) == ["gemini", "openrouter"]
        with pytest.raises(ValueError, match="not a route for live bots"):
            routes.routes_for_live(["gemini", "stand-in"])


def test_the_embedding_group_is_the_billed_gemini_key_and_only_with_the_gemini_route() -> None:
    (embedding,) = routes.embedding_deployments(["stand-in", "gemini", "openrouter"])

    params = embedding["litellm_params"]
    assert embedding["model_name"] == "embedding"
    assert params["api_key"] == "os.environ/GEMINI_API_KEY"
    assert params["model"] == "os.environ/DEMO_GEMINI_EMBEDDING_MODEL"
    assert params["input_cost_per_token"] >= 0.0000002  # Gemini Embedding 2: 0.20 USD per million
    assert routes.embedding_deployments(["openrouter", "stand-in"]) == []


def test_the_command_line_prints_the_embedding_file() -> None:
    done = subprocess.run(  # noqa: S603 - our own script
        [sys.executable, "-I", str(SCRIPT), "embedding", "gemini"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert [d["model_info"]["id"] for d in _body(done.stdout)["model_list"]] == ["embedding-gemini"]
