"""deploy/hosted/litellm/gateway.py: one client's routes and key, changed while the gateway runs.

The admin API is a small fake that keeps stored models and keys the way LiteLLM
does (a deployment's order and id, a key's alias, models and metadata);
deploy/tests/hosted_gateway_test.sh runs the same module against the real gateway.
Intent: INC-19 part 2 asks for a client's route or key change to be applied at run
time with no restart, the client's channels checked and its old order put back on
failure, and for keys that are never shown.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "hosted" / "litellm" / "gateway.py"
ROUTES_DIR = ROOT / "deploy" / "demo" / "litellm"
GEMINI_KEY = "AIza-gemini-key-for-tests-0000000000"
OPENROUTER_KEY = "sk-or-openrouter-key-for-tests-0000000000"
CLIENT_KEY = "sk-alpha-gateway-key-0000000000000000"
NEXT_KEY = "sk-alpha-gateway-key-1111111111111111"


def _load() -> ModuleType:
    sys.path.insert(0, str(ROUTES_DIR))
    spec = importlib.util.spec_from_file_location("gateway_under_test", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gateway = _load()


class FakeGateway:
    """LiteLLM's stored-model and key endpoints, over dicts."""

    def __init__(self) -> None:
        self.models: dict[str, dict[str, Any]] = {}
        self.keys: dict[str, dict[str, Any]] = {}
        self.refuse: set[str] = set()
        self.refuse_new_after: int | None = None
        self.calls: list[tuple[str, str]] = []
        self.pings: list[str] = []
        self.page_size = 1000

    def __call__(self, method: str, path: str, body: dict[str, Any] | None) -> Any:
        route = path.split("?")[0]
        self.calls.append((method, route))
        if route == "/v1/model/info":
            return {"data": list(self.models.values())}
        if route == "/model/new":
            assert body is not None
            if self.refuse_new_after is not None and len(self.models) >= self.refuse_new_after:
                raise gateway.GatewayError("POST /model/new answered 500")
            self.models[body["model_info"]["id"]] = body
            return {}
        if route == "/model/delete":
            assert body is not None
            del self.models[body["id"]]
            return {}
        if route == "/key/list":
            page = int(path.split("page=")[1].split("&")[0]) if "page=" in path else 1
            rows = [
                {"token": f"hashed-{alias}", "key_alias": alias, **row}
                for alias, row in self.keys.items()
            ]
            start = (page - 1) * self.page_size
            return {
                "keys": rows[start : start + self.page_size],
                "total_pages": max(1, -(-len(rows) // self.page_size)),
            }
        if route == "/key/generate":
            assert body is not None
            self.keys[body["key_alias"]] = {"models": body["models"], "metadata": body["metadata"]}
            return {}
        if route == "/key/update":
            assert body is not None
            alias = body["key"].removeprefix("hashed-")
            self.keys[alias]["metadata"] = body["metadata"]
            self.keys[alias]["models"] = body.get("models", self.keys[alias]["models"])
            return {}
        if route == "/key/delete":
            assert body is not None
            for alias in body["key_aliases"]:
                del self.keys[alias]
            return {}
        if route == "/v1/embeddings":
            assert body is not None
            self.pings.append(body["model"])
            if body["model"] in self.refuse:
                raise gateway.GatewayError("POST /v1/embeddings answered 500")
            return {}
        if route == "/v1/chat/completions":
            assert body is not None
            self.pings.append(body["model"])
            if body["model"] in self.refuse:
                raise gateway.GatewayError("POST /v1/chat/completions answered 500")
            return {}
        raise AssertionError(f"unexpected call {method} {path}")

    def served(self, client: str = "alpha") -> list[str]:
        """Route names in the order the router tries them."""
        rows = sorted(
            (row["litellm_params"]["order"], ident)
            for ident, row in self.models.items()
            if row["model_name"] == f"assistant-{client}"
        )
        return [ident.split("-", 5)[-1] for _, ident in rows]


def spec(
    routes: list[str], *, cap: float = 1.0, key: str = CLIENT_KEY, **more: Any
) -> dict[str, Any]:
    return {
        "client": "alpha",
        "routes": routes,
        "provider_keys": {"gemini": GEMINI_KEY, "openrouter": OPENROUTER_KEY},
        "client_key": key,
        "cap_usd": cap,
        **more,
    }


@pytest.fixture
def api() -> FakeGateway:
    return FakeGateway()


def test_a_new_client_gets_its_routes_in_order_and_a_key_limited_to_its_group(
    api: FakeGateway,
) -> None:
    result = gateway.Gateway(api).apply(spec(["gemini", "openrouter"], cap=0.5))

    assert api.served() == ["gemini", "openrouter"]
    assert {row["model_name"] for row in api.models.values()} == {
        "assistant-alpha",
        "embedding-alpha",
    }
    (alias, key) = next(iter(api.keys.items()))
    assert key["models"] == ["assistant-alpha", "embedding-alpha"]
    assert key["metadata"] == {"client": "alpha", "daily_cap_usd": 0.5}
    assert alias == gateway.key_alias("alpha", CLIENT_KEY)
    assert result["routes_changed"]
    assert result["key_changed"]
    assert not result["cap_changed"]
    assert result["created_key"] == alias


def test_applying_the_same_state_again_changes_nothing(api: FakeGateway) -> None:
    gateway.Gateway(api).apply(spec(["gemini", "openrouter"]))
    before = (dict(api.models), dict(api.keys))

    result = gateway.Gateway(api).apply(spec(["gemini", "openrouter"]))

    assert (api.models, api.keys) == before
    assert result == {
        "routes_changed": False,
        "key_changed": False,
        "cap_changed": False,
        "models_changed": False,
        "added": [],
        "created_key": "",
    }


def test_a_changed_order_is_added_ahead_of_the_old_one_and_the_old_one_stays_behind_it(
    api: FakeGateway,
) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini", "openrouter"]))

    result = gw.apply(spec(["openrouter", "gemini"]))

    assert api.served() == ["openrouter", "gemini", "gemini", "openrouter"]
    assert len(result["added"]) == 3


def test_settling_drops_the_earlier_generation_and_leaves_the_new_order(api: FakeGateway) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini", "openrouter"]))
    gw.apply(spec(["openrouter", "gemini"]))

    gw.settle("alpha", CLIENT_KEY)

    assert api.served() == ["openrouter", "gemini"]


def test_aborting_a_change_puts_the_old_order_back_with_nothing_to_restore(
    api: FakeGateway,
) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini", "openrouter"]))
    changed = gw.apply(spec(["openrouter", "gemini"], key=NEXT_KEY))

    gw.abort("alpha", changed["added"], changed["created_key"])

    assert api.served() == ["gemini", "openrouter"]
    assert list(api.keys) == [gateway.key_alias("alpha", CLIENT_KEY)]


def test_a_route_that_fails_to_be_stored_leaves_the_old_order_and_key_as_they_were(
    api: FakeGateway,
) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini", "openrouter"]))
    api.refuse_new_after = 3

    with pytest.raises(gateway.GatewayError):
        gw.apply(spec(["openrouter", "gemini"], key=NEXT_KEY))

    assert api.served() == ["gemini", "openrouter"]
    assert list(api.keys) == [gateway.key_alias("alpha", CLIENT_KEY)]


def test_a_rotated_key_is_a_second_key_until_the_change_is_settled(api: FakeGateway) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini"]))

    result = gw.apply(spec(["gemini"], key=NEXT_KEY))

    assert result["key_changed"]
    assert not result["routes_changed"]
    assert len(api.keys) == 2
    gw.settle("alpha", NEXT_KEY)
    assert list(api.keys) == [gateway.key_alias("alpha", NEXT_KEY)]


def test_a_key_past_the_first_page_of_the_key_list_is_still_found_and_settled(
    api: FakeGateway,
) -> None:
    api.page_size = 2
    for number in range(5):
        api.keys[f"other-{number}"] = {
            "models": ["assistant-other"],
            "metadata": {"client": "other"},
        }
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini"]))
    gw.apply(spec(["gemini"], key=NEXT_KEY))

    assert len(gw.keys("alpha")) == 2
    gw.settle("alpha", NEXT_KEY)
    assert [row["alias"] for row in gw.keys("alpha")] == [gateway.key_alias("alpha", NEXT_KEY)]
    assert len(gw.keys("other")) == 5


def test_a_new_cap_updates_the_key_in_place(api: FakeGateway) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini"], cap=1.0))

    result = gw.apply(spec(["gemini"], cap=2.5))

    assert result["cap_changed"]
    assert not result["key_changed"]
    assert next(iter(api.keys.values()))["metadata"]["daily_cap_usd"] == 2.5


def test_the_check_calls_each_new_route_by_its_id_so_an_old_route_cannot_answer_for_it(
    api: FakeGateway,
) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini", "openrouter"]))
    changed = gw.apply(spec(["openrouter", "gemini"]))
    broken = next(ident for ident in changed["added"] if ident.endswith("-gemini"))
    api.refuse.add(broken)

    failed = gw.check("alpha", changed["added"])

    assert failed == ["gemini"]
    assert api.pings == changed["added"]


def test_the_check_names_a_key_that_cannot_reach_the_group(
    api: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini"]))
    added = list(api.models)

    def refused(
        self: Any, method: str, path: str, body: dict[str, Any] | None, key: str = ""
    ) -> Any:
        raise gateway.GatewayError("POST /v1/chat/completions answered 401")

    monkeypatch.setattr(
        gateway.Gateway,
        "_keyed",
        lambda self, key, method, path, body: refused(self, method, path, body, key),
    )

    assert gw.check("alpha", added, CLIENT_KEY) == ["the client's key"]


def test_the_check_refuses_a_deployment_that_is_not_the_clients(api: FakeGateway) -> None:
    with pytest.raises(gateway.GatewayError):
        gateway.Gateway(api).check("alpha", ["assistant-bravo--g0001-0123456789ab-gemini"])


def test_removing_a_client_drops_its_routes_and_keys_and_no_one_elses(api: FakeGateway) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini"]))
    other = dict(spec(["gemini"]), client="bravo", client_key="sk-bravo-gateway-key-222222222222")
    gw.apply(other)

    gw.remove("alpha")

    assert api.served("alpha") == []
    assert api.served("bravo") == ["gemini"]
    assert list(api.keys) == [gateway.key_alias("bravo", other["client_key"])]


def test_the_listing_is_reload_models_words_first_route_first(api: FakeGateway) -> None:
    gw = gateway.Gateway(api)
    assert gw.listing("alpha") == "  none: the gateway serves no route for this client\n"

    gw.apply(spec(["openrouter", "gemini"]))

    lines = gw.listing("alpha").splitlines()
    assert [line.split()[:3] for line in lines] == [
        ["order", "10", "openrouter"],
        ["order", "20", "gemini"],
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"routes": ["stand-in"]},
        {"routes": ["gemini", "gemini"]},
        {"routes": []},
        {"models": {"openrouter": "openrouter/some-model:free"}, "routes": ["openrouter"]},
        {"client": "Alpha"},
        {"client_key": "short"},
        {"cap_usd": 0},
        {"cap_usd": True},
    ],
)
def test_a_state_a_live_client_may_not_have_is_refused_before_anything_is_added(
    api: FakeGateway, change: dict[str, Any]
) -> None:
    with pytest.raises(gateway.GatewayError):
        gateway.Gateway(api).apply({**spec(["gemini"]), **change})

    assert api.models == {}
    assert api.keys == {}


def test_the_stand_in_route_is_allowed_only_when_the_state_says_so(api: FakeGateway) -> None:
    gateway.Gateway(api).apply(spec(["stand-in"], allow_stand_in=True))

    assert api.served() == ["stand-in"]


def test_a_refusal_names_the_step_and_never_the_key_it_was_given(api: FakeGateway) -> None:
    rejected = "sk-too-short-key"

    with pytest.raises(gateway.GatewayError) as error:
        gateway.Gateway(api).apply({**spec(["gemini"]), "client_key": rejected})

    assert "sk-..." in str(error.value)
    assert rejected not in str(error.value)


def test_the_command_line_reports_a_refused_step_without_a_traceback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"client": "alpha"})))

    code = gateway.main(["apply"])

    assert code == 1
    assert "routes must be a list" in capsys.readouterr().err


def test_a_client_with_the_gemini_route_gets_an_embedding_group_on_the_gemini_key(
    api: FakeGateway,
) -> None:
    gateway.Gateway(api).apply(spec(["gemini", "openrouter"], embedding_model="gemini/other-1"))

    (row,) = (r for r in api.models.values() if r["model_name"] == "embedding-alpha")
    assert row["litellm_params"]["model"] == "gemini/other-1"
    assert row["litellm_params"]["api_key"] == GEMINI_KEY
    assert row["litellm_params"]["input_cost_per_token"] > 0


def test_the_embedding_model_defaults_to_the_one_the_demo_measured_best(api: FakeGateway) -> None:
    gateway.Gateway(api).apply(spec(["gemini"]))

    (row,) = (r for r in api.models.values() if r["model_name"] == "embedding-alpha")
    assert row["litellm_params"]["model"] == "gemini/gemini-embedding-2"


def test_a_client_without_the_gemini_route_gets_no_embedding_group_and_its_key_is_chat_only(
    api: FakeGateway,
) -> None:
    gateway.Gateway(api).apply(spec(["openrouter"]))

    assert {row["model_name"] for row in api.models.values()} == {"assistant-alpha"}
    assert next(iter(api.keys.values()))["models"] == ["assistant-alpha"]


def test_a_new_embedding_model_is_a_new_generation_and_the_old_one_is_settled_away(
    api: FakeGateway,
) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini"]))
    changed = gw.apply(spec(["gemini"], embedding_model="gemini/other-1"))
    gw.settle("alpha", CLIENT_KEY)

    assert changed["routes_changed"]
    (row,) = (r for r in api.models.values() if r["model_name"] == "embedding-alpha")
    assert row["litellm_params"]["model"] == "gemini/other-1"


def test_a_client_that_gains_the_gemini_route_has_its_existing_key_widened(
    api: FakeGateway,
) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["openrouter"]))
    result = gw.apply(spec(["gemini", "openrouter"]))

    assert result["models_changed"]
    assert next(iter(api.keys.values()))["models"] == ["assistant-alpha", "embedding-alpha"]


def test_the_check_embeds_once_by_id_and_again_through_the_clients_key(
    api: FakeGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    gw = gateway.Gateway(api)
    applied = gw.apply(spec(["gemini"]))
    monkeypatch.setattr(
        gateway.Gateway, "_keyed", lambda self, key, method, path, body: api(method, path, body)
    )

    assert gw.check("alpha", applied["added"], CLIENT_KEY) == []
    assert api.pings == [*applied["added"], "assistant-alpha", "embedding-alpha"]


def test_a_failing_embedding_deployment_is_named_by_the_check(api: FakeGateway) -> None:
    gw = gateway.Gateway(api)
    applied = gw.apply(spec(["gemini"]))
    api.refuse.add(next(i for i in applied["added"] if i.startswith("embedding-alpha")))

    assert gw.check("alpha", applied["added"]) == ["embedding"]


def test_a_non_gemini_embedding_model_is_refused_before_anything_is_added(
    api: FakeGateway,
) -> None:
    with pytest.raises(gateway.GatewayError, match="gemini/"):
        gateway.Gateway(api).apply(spec(["gemini"], embedding_model="openrouter/x"))
    assert api.models == {}


def test_the_listing_shows_chat_routes_only(api: FakeGateway) -> None:
    gw = gateway.Gateway(api)
    gw.apply(spec(["gemini", "openrouter"]))

    assert "embedding" not in gw.listing("alpha")
