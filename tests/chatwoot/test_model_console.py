"""The console's Model and cost view and its two run-time changes.

Intent (the captain's goal for the console, INC-18): show the route order, which
route answered, today's spend against the daily cap, the last seven days by
route, channel and purpose, and each key's tier and credit; let an
administrator reorder the routes and replace a key at run time; a key is
entered once, written to the secret store and never shown again, only its last
four characters appear.
"""

from __future__ import annotations

import json
import logging
import socket
import tempfile
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, ClassVar

import pytest

from inbox_core.chatwoot.model_console import (
    BrokerParameterStore,
    ModelChangeError,
    ModelConsole,
    SettingsBrokerError,
)
from tests.chatwoot.conftest import PUBLIC_ORIGIN, Stack, build_stack
from tests.chatwoot.fake import ADMIN_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_tab import bearer, session_of

GEMINI_KEY = "AIzaSyExample0000000000000000000wxyz"
NEW_KEY = "AIzaSyReplacement0000000000000000q7r8"
OPENROUTER_KEY = "sk-or-v1-example000000000000000000000k3m9"


class MemoryStore:
    """A stand-in for the host's settings broker: keys go in and only their last four come out.

    ``abandon`` puts back the value each name had before its first write, as the broker does.
    """

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = dict(values or {})
        self.seed = dict(self.values)
        self.writes: list[tuple[str, str]] = []
        self.before: dict[str, str | None] = {}
        self.fail_on: str | None = None
        self.abandoned = 0
        self.free_tier: bool | None = False

    def read(self) -> dict[str, Any]:
        keys: dict[str, Any] = {}
        for route, name in (("gemini", "gemini-api-key"), ("openrouter", "openrouter-api-key")):
            key = self.values.get(name, "")
            present = bool(key) and not key.startswith("REPLACE_ME")
            keys[route] = {"present": present, "last_four": key[-4:] if present else ""}
        keys["openrouter"].update(
            {"free_tier": self.free_tier, "remaining": "4.10 US dollars left"}
        )
        return {
            "models": self.values.get("models"),
            "keys": keys,
            "tiers": self.values.get("model-keys"),
            "request": self.values.get("model-change"),
            "result": self.values.get("model-change-result"),
        }

    def put(self, name: str, value: str) -> None:
        if name == self.fail_on:
            raise RuntimeError("AccessDenied " + value)
        self.before.setdefault(name, self.values.get(name))
        self.values[name] = value
        self.writes.append((name, value))

    def abandon(self) -> None:
        self.abandoned += 1
        for name, old in self.before.items():
            if old is None:
                self.values.pop(name, None)
            else:
                self.values[name] = old
        self.before = {}


def seeded() -> MemoryStore:
    return MemoryStore(
        {
            "models": "gemini,openrouter",
            "gemini-api-key": GEMINI_KEY,
            "openrouter-api-key": OPENROUTER_KEY,
            "model-keys": json.dumps({"gemini": {"tier": "billed", "expires": ""}}),
        }
    )


def snapshot(path: Path, now: datetime, **changes: Any) -> Path:
    data = {
        "at": now.astimezone(UTC).isoformat(),
        "budget": 1.0,
        "spent": 0.25,
        "renews": (now + timedelta(hours=9)).astimezone(UTC).isoformat(),
        "answering": "openrouter",
        "today": {"calls": 12, "cost": 0.25},
        "fallbacks_week": 3,
        "week": {
            "route": {
                "gemini": {"calls": 40, "failed": 3, "fallbacks": 0, "cost": 0.5},
                "openrouter": {"calls": 9, "failed": 0, "fallbacks": 3, "cost": 0.2},
            },
            "channel": {"messenger": {"calls": 30, "failed": 1, "fallbacks": 2, "cost": 0.4}},
            "purpose": {"answer": {"calls": 25, "failed": 0, "fallbacks": 1, "cost": 0.3}},
        },
        **changes,
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.fixture
def short_tmp() -> Iterator[Path]:
    """A short directory: a Unix socket's path is limited to about 100 bytes."""
    with tempfile.TemporaryDirectory(prefix="ic") as directory:
        yield Path(directory)


NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


class TestView:
    def test_route_order_answering_route_spend_and_keys(self, tmp_path: Path) -> None:
        console = ModelConsole(seeded(), snapshot(tmp_path / "s.json", NOW))
        view = console.view(NOW)
        assert [route["route"] for route in view["routes"]] == ["gemini", "openrouter"]
        assert [route["order"] for route in view["routes"]] == [10, 20]
        assert [route["answered"] for route in view["routes"]] == [False, True]
        gemini, openrouter = view["routes"]
        assert (gemini["last_four"], gemini["tier"], gemini["credit"]) == ("wxyz", "billed", "")
        assert (openrouter["last_four"], openrouter["tier"]) == ("k3m9", "billed")
        assert openrouter["credit"] == "4.10 US dollars left"
        spend = view["spend"]
        assert (spend["spent"], spend["budget"], spend["fresh"]) == (0.25, 1.0, True)
        assert [row["name"] for row in spend["by"]["route"]] == ["gemini", "openrouter"]
        assert spend["by"]["route"][0] == {
            "name": "gemini",
            "calls": 40,
            "failed": 3,
            "fallbacks": 0,
            "cost": 0.5,
        }
        assert spend["by"]["channel"][0]["name"] == "messenger"
        assert spend["by"]["purpose"][0]["name"] == "answer"

    def test_no_key_value_is_in_the_view(self, tmp_path: Path) -> None:
        console = ModelConsole(seeded(), snapshot(tmp_path / "s.json", NOW))
        text = json.dumps(console.view(NOW))
        for key in (GEMINI_KEY, OPENROUTER_KEY):
            assert key not in text
            assert key[:-4] not in text

    def test_a_key_the_provider_reports_free_is_marked_free_when_none_was_recorded(
        self, tmp_path: Path
    ) -> None:
        store = seeded()
        store.values["model-keys"] = "{}"
        store.free_tier = True
        routes = {r["route"]: r for r in ModelConsole(store).view(NOW)["routes"]}
        assert routes["openrouter"]["tier"] == "free"
        assert routes["gemini"]["tier"] == ""  # Google reports no tier: only a recorded one shows
        store.values["model-keys"] = json.dumps({"openrouter": {"tier": "billed", "expires": ""}})
        routes = {r["route"]: r for r in ModelConsole(store).view(NOW)["routes"]}
        assert routes["openrouter"]["tier"] == "billed"  # what an administrator recorded wins

    def test_a_stale_or_missing_or_corrupt_snapshot_says_so(self, tmp_path: Path) -> None:
        old = snapshot(tmp_path / "old.json", NOW - timedelta(hours=1))
        assert ModelConsole(seeded(), old).view(NOW)["spend"]["fresh"] is False
        assert ModelConsole(seeded(), tmp_path / "none.json").view(NOW)["spend"]["kept"] is False
        broken = tmp_path / "broken.json"
        broken.write_text("{not json", encoding="utf-8")
        assert ModelConsole(seeded(), broken).view(NOW)["spend"]["kept"] is False

    def test_a_snapshot_with_wrong_types_is_read_field_by_field(self, tmp_path: Path) -> None:
        path = snapshot(tmp_path / "s.json", NOW, spent="lots", today=[], week={"route": "x"})
        spend = ModelConsole(seeded(), path).view(NOW)["spend"]
        assert (spend["spent"], spend["today"], spend["by"]["route"]) == (
            0.0,
            {"calls": 0, "cost": 0.0},
            [],
        )

    def test_an_unreadable_store_is_a_view_that_says_so(self) -> None:
        class Broken(MemoryStore):
            def read(self) -> dict[str, Any]:
                raise RuntimeError("no credentials")

        view = ModelConsole(Broken(), None).view(NOW)
        assert view["store_error"] is True
        assert view["routes"] == []

    def test_without_a_store_it_reads_but_cannot_change(self, tmp_path: Path) -> None:
        console = ModelConsole(None, snapshot(tmp_path / "s.json", NOW))
        assert console.view(NOW)["can_change"] is False
        with pytest.raises(ModelChangeError) as refused:
            console.reorder(["gemini"], by="u", now=NOW)
        assert refused.value.status == 503


class TestReorder:
    def test_the_order_and_a_request_are_written_once_and_the_view_shows_pending(self) -> None:
        store = seeded()
        console = ModelConsole(store)
        changed = console.reorder(["openrouter", "gemini"], by="chatwoot-user:7", now=NOW)
        assert changed["state"] == "pending"
        names = [name for name, _ in store.writes]
        assert names == ["models", "model-change"]  # the request last: the host acts on it
        assert store.values["models"] == "openrouter,gemini"
        request = json.loads(store.values["model-change"])
        assert request["id"] == changed["id"]
        assert "previous" not in request  # the host keeps what was replaced, not the service
        assert console.view(NOW)["change"]["state"] == "pending"

    def test_the_hosts_result_ends_pending(self) -> None:
        store = seeded()
        console = ModelConsole(store)
        done = console.reorder(["openrouter", "gemini"], by="u", now=NOW)["id"]
        for outcome in ("applied", "reverted", "revert-failed", "failed"):
            store.values["model-change-result"] = json.dumps({"id": done, "outcome": outcome})
            assert console.view(NOW)["change"]["state"] == outcome

    @pytest.mark.parametrize(
        "order",
        [[], ["gemini", "gemini"], ["gemini", "claude"], ["gemini", "openrouter"]],
    )
    def test_an_order_the_gateway_cannot_serve_or_that_changes_nothing_is_refused(
        self, order: list[str]
    ) -> None:
        store = seeded()
        with pytest.raises(ModelChangeError) as refused:
            ModelConsole(store).reorder(order, by="u", now=NOW)
        assert refused.value.status == 422
        assert store.writes == []

    def test_a_route_without_a_key_cannot_be_put_in_the_order(self) -> None:
        store = seeded()
        store.values["openrouter-api-key"] = "REPLACE_ME"
        with pytest.raises(ModelChangeError, match="openrouter route has no key"):
            ModelConsole(store).reorder(["openrouter", "gemini"], by="u", now=NOW)
        assert store.writes == []

    def test_a_change_is_refused_while_the_last_is_pending_but_not_when_it_was_lost(self) -> None:
        store = seeded()
        console = ModelConsole(store)
        console.reorder(["openrouter", "gemini"], by="u", now=NOW)
        with pytest.raises(ModelChangeError) as busy:
            console.reorder(["gemini", "openrouter"], by="u", now=NOW + timedelta(minutes=1))
        assert busy.value.status == 409
        later = NOW + timedelta(minutes=20)
        assert console.view(later)["change"]["state"] == "lost"
        console.reorder(["gemini", "openrouter"], by="u", now=later)

    def test_a_store_that_refuses_is_a_502_and_nothing_half_applied_is_left(self) -> None:
        store = seeded()
        store.fail_on = "model-change"
        with pytest.raises(ModelChangeError) as refused:
            ModelConsole(store).reorder(["openrouter", "gemini"], by="u", now=NOW)
        assert refused.value.status == 502
        assert store.values == store.seed
        assert store.abandoned == 1


class TestKey:
    def replace(self, store: MemoryStore, **changes: str) -> dict[str, Any]:
        arguments = {"route": "gemini", "key": NEW_KEY, "tier": "billed", "expires": ""} | changes
        return ModelConsole(store).replace_key(
            arguments["route"],
            arguments["key"],
            tier=arguments["tier"],
            expires=arguments["expires"],
            by="chatwoot-user:7",
            now=NOW,
        )

    def test_the_key_is_written_once_encrypted_and_only_its_last_four_come_back(self) -> None:
        store = seeded()
        answer = self.replace(store)
        assert answer["last_four"] == "q7r8"
        assert NEW_KEY not in json.dumps(answer)
        key_writes = [w for w in store.writes if w[1] == NEW_KEY]
        assert key_writes == [("gemini-api-key", NEW_KEY)]
        # nothing else holds it: the metadata and the request carry no new key
        for name, value in store.writes:
            if name != "gemini-api-key":
                assert NEW_KEY not in value
        assert [name for name, _ in store.writes][-1] == "model-change"

    def test_the_service_never_reads_the_old_key_and_the_tier_is_recorded(self) -> None:
        store = seeded()
        self.replace(store, tier="free", expires="2027-03-15")
        assert "previous" not in json.loads(store.values["model-change"])
        assert json.loads(store.values["model-keys"])["gemini"] == {
            "tier": "free",
            "expires": "2027-03-15",
        }

    def test_a_write_that_fails_after_the_key_leaves_the_old_key_and_tiers(self) -> None:
        store = seeded()
        store.fail_on = "model-keys"
        with pytest.raises(ModelChangeError) as refused:
            self.replace(store)
        assert refused.value.status == 502
        assert store.values == store.seed
        assert store.abandoned == 1

    def test_the_view_afterwards_shows_the_new_last_four_only(self) -> None:
        store = seeded()
        self.replace(store)
        view = ModelConsole(store).view(NOW)
        assert view["routes"][0]["last_four"] == "q7r8"
        assert NEW_KEY not in json.dumps(view)

    @pytest.mark.parametrize(
        ("changes", "status"),
        [
            ({"key": ""}, 422),
            ({"key": "short"}, 422),
            ({"key": NEW_KEY + "\nINJECTED=1"}, 422),
            ({"key": NEW_KEY + " "}, 422),
            ({"route": "stand-in"}, 422),
            ({"route": "gpt"}, 422),
            ({"tier": "gold"}, 422),
            ({"expires": "next week"}, 422),
        ],
    )
    def test_what_is_not_a_key_route_or_tier_is_refused_without_a_write(
        self, changes: dict[str, str], status: int
    ) -> None:
        store = seeded()
        with pytest.raises(ModelChangeError) as refused:
            self.replace(store, **changes)
        assert refused.value.status == status
        assert store.writes == []
        assert NEW_KEY not in refused.value.error

    def test_a_refusing_store_never_puts_the_key_in_the_error_or_a_log(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        store = seeded()
        store.fail_on = "gemini-api-key"
        with caplog.at_level(logging.DEBUG), pytest.raises(ModelChangeError) as refused:
            self.replace(store)
        assert refused.value.status == 502
        assert NEW_KEY not in refused.value.error
        assert NEW_KEY not in caplog.text
        assert "AccessDenied" not in caplog.text  # a provider's text may echo the value

    def test_a_success_logs_who_and_which_route_never_the_key(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG):
            self.replace(seeded())
        assert "gemini key replaced by chatwoot-user:7" in caplog.text
        assert NEW_KEY not in caplog.text
        assert "q7r8" not in caplog.text


class TestBrokerStore:
    """The socket protocol: one JSON line each way, against a real Unix socket."""

    def serve(
        self, path: Path, answers: list[dict[str, Any]]
    ) -> tuple[list[Any], threading.Thread]:
        seen: list[Any] = []
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        server.listen(4)

        def run() -> None:
            for answer in answers:
                connection, _ = server.accept()
                with connection:
                    raw = b""
                    while not raw.endswith(b"\n"):
                        raw += connection.recv(65536)
                    seen.append(json.loads(raw))
                    connection.sendall(json.dumps(answer).encode() + b"\n")
            server.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return seen, thread

    def test_a_read_a_write_and_an_abandon_are_one_json_line_each(self, short_tmp: Path) -> None:
        path = short_tmp / "s.sock"
        view: dict[str, Any] = {
            "models": "gemini",
            "keys": {},
            "tiers": None,
            "request": None,
            "result": None,
        }
        seen, thread = self.serve(path, [{"ok": True, "value": view}, {"ok": True}, {"ok": True}])
        store = BrokerParameterStore(str(path))
        assert store.read() == view
        store.put("gemini-api-key", "k")
        store.abandon()
        thread.join(5)
        assert seen == [
            {"op": "view"},
            {"op": "put", "name": "gemini-api-key", "value": "k"},
            {"op": "abandon"},
        ]

    def test_a_refusal_or_a_missing_broker_is_an_error_that_names_no_value(
        self, short_tmp: Path
    ) -> None:
        path = short_tmp / "r.sock"
        _, thread = self.serve(path, [{"ok": False, "error": "no"}])
        with pytest.raises(SettingsBrokerError) as refused:
            BrokerParameterStore(str(path)).put("models", "SECRET-VALUE")
        thread.join(5)
        assert "SECRET-VALUE" not in str(refused.value)
        with pytest.raises(SettingsBrokerError, match="not reachable"):
            BrokerParameterStore(str(short_tmp / "none.sock")).read()

    def test_an_answer_that_is_not_a_view_is_an_error(self, short_tmp: Path) -> None:
        path = short_tmp / "w.sock"
        _, thread = self.serve(path, [{"ok": True, "value": "text"}])
        with pytest.raises(SettingsBrokerError, match="something else"):
            BrokerParameterStore(str(path)).read()
        thread.join(5)


def model_stack(tmp_path: Path, store: MemoryStore | None = None) -> tuple[Stack, MemoryStore]:
    store = store or seeded()
    stack = build_stack(
        tmp_path,
        env={
            "INBOX_CORE_SPEND_SNAPSHOT": str(snapshot(tmp_path / "spend.json", datetime.now(UTC)))
        },
        parameter_store=store,
    )
    return stack, store


def post(
    stack: Stack, path: str, session: str, body: dict[str, Any], origin: str = PUBLIC_ORIGIN
) -> Any:
    return stack.client.post(
        path, json=body, headers={"Authorization": f"Bearer {session}", "Origin": origin}
    )


class TestHttp:
    def test_an_administrator_reads_the_view_and_others_are_refused(self, tmp_path: Path) -> None:
        stack, _ = model_stack(tmp_path)
        view = stack.client.get(
            "/tab/assistant/models", headers=bearer(session_of(stack, ADMIN_TOKEN))
        )
        assert view.status_code == 200, view.text
        assert [r["route"] for r in view.json()["routes"]] == ["gemini", "openrouter"]
        other = session_of(stack, OTHER_AGENT_TOKEN)
        assert stack.client.get("/tab/assistant/models", headers=bearer(other)).status_code == 403
        assert stack.client.get("/tab/assistant/models").status_code == 401

    def test_a_non_administrator_changes_nothing(self, tmp_path: Path) -> None:
        stack, store = model_stack(tmp_path)
        other = session_of(stack, OTHER_AGENT_TOKEN)
        assert (
            post(
                stack, "/tab/assistant/models/order", other, {"routes": ["openrouter"]}
            ).status_code
            == 403
        )
        key = {"route": "gemini", "key": NEW_KEY, "tier": "billed"}
        assert post(stack, "/tab/assistant/models/key", other, key).status_code == 403
        assert store.writes == []

    def test_a_request_from_another_origin_changes_nothing(self, tmp_path: Path) -> None:
        stack, store = model_stack(tmp_path)
        session = session_of(stack, ADMIN_TOKEN)
        response = post(
            stack,
            "/tab/assistant/models/order",
            session,
            {"routes": ["openrouter", "gemini"]},
            origin="https://other.example",
        )
        assert response.status_code == 403
        assert store.writes == []

    def test_reordering_over_http_writes_the_order(self, tmp_path: Path) -> None:
        stack, store = model_stack(tmp_path)
        session = session_of(stack, ADMIN_TOKEN)
        response = post(
            stack, "/tab/assistant/models/order", session, {"routes": ["openrouter", "gemini"]}
        )
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "pending"
        assert store.values["models"] == "openrouter,gemini"
        again = post(
            stack, "/tab/assistant/models/order", session, {"routes": ["gemini", "openrouter"]}
        )
        assert again.status_code == 409

    def test_replacing_a_key_over_http_returns_only_its_last_four(self, tmp_path: Path) -> None:
        stack, store = model_stack(tmp_path)
        session = session_of(stack, ADMIN_TOKEN)
        response = post(
            stack,
            "/tab/assistant/models/key",
            session,
            {"route": "gemini", "key": NEW_KEY, "tier": "billed"},
        )
        assert response.status_code == 200, response.text
        assert response.json() == {
            "id": response.json()["id"],
            "state": "pending",
            "last_four": "q7r8",
        }
        assert NEW_KEY not in response.text
        assert store.values["gemini-api-key"] == NEW_KEY

    def test_a_malformed_key_request_does_not_echo_the_key(self, tmp_path: Path) -> None:
        stack, store = model_stack(tmp_path)
        session = session_of(stack, ADMIN_TOKEN)
        response = post(
            stack, "/tab/assistant/models/key", session, {"route": "gemini", "key": NEW_KEY}
        )
        assert response.status_code == 422
        assert NEW_KEY not in response.text
        assert store.writes == []

    def test_a_service_with_no_store_answers_a_change_with_503(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path)
        session = session_of(stack, ADMIN_TOKEN)
        view = stack.client.get("/tab/assistant/models", headers=bearer(session)).json()
        assert view["can_change"] is False
        response = post(stack, "/tab/assistant/models/order", session, {"routes": ["gemini"]})
        assert response.status_code == 503


class TestPage:
    """Every view is its own block, so a shown view is never hidden by another one."""

    def test_each_view_and_the_status_line_sit_directly_in_the_page(self) -> None:
        import inbox_core.chatwoot as package

        page = (Path(package.__file__).parent / "static" / "tab.html").read_text(encoding="utf-8")
        ancestors: dict[str, list[str]] = {}

        class Parse(HTMLParser):
            void: ClassVar[set[str]] = {"input", "meta", "link", "br", "img"}

            def __init__(self) -> None:
                super().__init__()
                self.open: list[str] = []

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                ident = dict(attrs).get("id")
                if ident:
                    ancestors[ident] = [name for name in self.open if name]
                if tag not in self.void:
                    self.open.append(ident or "")

            def handle_endtag(self, tag: str) -> None:
                if tag not in self.void and self.open:
                    self.open.pop()

        parser = Parse()
        parser.feed(page)
        assert parser.open == []  # every element is closed
        for ident in (
            "view-conversation",
            "view-home",
            "view-models",
            "view-assistant",
            "view-who",
            "view-channels",
            "view-test",
            "status",
        ):
            if ident in ancestors:
                assert ancestors[ident] == [], f"{ident} sits inside {ancestors[ident]}"
        assert "view-models" in ancestors
        assert "view-test" in ancestors
