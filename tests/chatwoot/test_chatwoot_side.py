"""Settings that live in Chatwoot and the secret store, changed from the console.

Intent: the captain asked that every client setting be changeable at run time and
this part applies the ones that live outside a settings version. Renaming the
assistant or changing its icon updates the existing Chatwoot agent bot in place,
never a second bot (the defect INC-45 named). Turning the assistant on or off
for an inbox attaches or detaches the bot through a host step. A notification's
secret is typed once, shown masked and saved to the secret store, never into a
settings version. History reading refuses to save without its token and says
why. Each step runs before the version publishes; if one fails, the version
stays unpublished and the console says why.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from inbox_core.chatwoot.host_steps import BrokerHostSteps
from inbox_core.config import read_config_mapping
from inbox_core.crypto import generate_key_entry
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.settings_checks import CheckResult
from tests.chatwoot.conftest import Stack, build_stack
from tests.chatwoot.fake import OTHER_AGENT_TOKEN
from tests.chatwoot.test_live_settings import (
    SETTINGS,
    get,
    lower_threshold,
    post,
    publish,
    runs_recorded,
    when_golden_runs_end,
)
from tests.test_notify import RECEIVED  # registers the inboxcoretest scheme

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "chatwoot" / "step_broker.py"
BOT_URL = "http://ic-brambleford:8000/chatwoot/webhook/example-path-token"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("step_broker", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


step_broker = _load()


class Account:
    """An account's agent bots and inboxes as Chatwoot's administrator API shows them."""

    def __init__(self) -> None:
        self.bots: list[dict[str, Any]] = [
            {"id": 7, "name": "Library assistant", "outgoing_url": BOT_URL},
            {"id": 8, "name": "Another client's bot", "outgoing_url": "http://elsewhere/hook"},
        ]
        self.inboxes: list[dict[str, Any]] = [
            {"id": 1, "name": "Website", "channel_type": "Channel::WebWidget"},
            {"id": 2, "name": "Messenger", "channel_type": "Channel::FacebookPage"},
        ]
        self.attached: dict[int, int] = {1: 7, 2: 7}
        self.teams: list[dict[str, Any]] = [
            {"id": 3, "name": "Front desk"},
            {"id": 4, "name": "Repairs"},
        ]
        self.agents: list[dict[str, Any]] = [
            {"id": 21, "name": "Ada Okafor", "role": "agent"},
            {"id": 22, "name": "Repairs", "role": "agent"},
            {"id": 23, "name": "Sam Outside", "role": "agent"},
            {"id": 24, "name": "Boss Admin", "role": "administrator"},
        ]
        # Chatwoot's assign_agent assigns only an administrator or a member of the inbox.
        self.members: dict[int, list[int]] = {1: [21, 22], 2: [21, 22]}
        self.labels: list[dict[str, Any]] = []
        self.rules: list[dict[str, Any]] = [
            {
                "id": 1,
                "name": "inbox-core hand-off",
                "event_name": "conversation_opened",
                "active": True,
                "conditions": [
                    {
                        "attribute_key": "labels",
                        "filter_operator": "equal_to",
                        "values": ["handoff", "draft-pending"],
                        "query_operator": "AND",
                    }
                ],
                "actions": [{"action_name": "assign_agent", "action_params": [21]}],
            }
        ]
        self.avatars: list[tuple[int, str]] = []
        self.avatars_deleted: list[int] = []
        self.calls: list[tuple[str, str]] = []
        self.refuse: str | None = None
        self.on_patch: Callable[[], None] | None = None

    def http(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        avatar: tuple[str, bytes] | None = None,
    ) -> Any:
        self.calls.append((method, path))
        if method == "PATCH" and self.on_patch:
            self.on_patch()
        if self.refuse and method != "GET":
            raise step_broker.StepError(self.refuse)
        tail = path.split("/accounts/1/", 1)[1]
        if tail == "agent_bots" and method == "GET":
            return copy.deepcopy(self.bots)
        if tail.startswith("agent_bots/") and method == "PATCH":
            bot = next(b for b in self.bots if b["id"] == int(tail.split("/")[1]))
            if body and "name" in body:
                bot["name"] = body["name"]
            if avatar:
                self.avatars.append((bot["id"], avatar[0]))
            return bot
        if tail == "inboxes":
            return {"payload": copy.deepcopy(self.inboxes)}
        if tail.endswith("/agent_bot") and method == "GET":
            attached = self.attached.get(int(tail.split("/")[1]))
            # Chatwoot's own shape (v4.20.3 agent_bot.json.jbuilder), null when none.
            shown: dict[str, Any] | None = next((b for b in self.bots if b["id"] == attached), None)
            return {"agent_bot": copy.deepcopy(shown)}
        if tail == "teams" and method == "GET":
            return copy.deepcopy(self.teams)
        if tail == "agents" and method == "GET":
            return copy.deepcopy(self.agents)
        if tail.startswith("inbox_members/") and method == "GET":
            wanted = self.members.get(int(tail.split("/")[1]), [])
            return {"payload": [a for a in copy.deepcopy(self.agents) if a["id"] in wanted]}
        if tail == "labels" and method == "GET":
            return {"payload": copy.deepcopy(self.labels)}
        if tail == "labels" and method == "POST":
            self.labels.append({"id": len(self.labels) + 1, **dict(body or {})})
            return None
        if tail.startswith("automation_rules") and method == "GET":
            # Chatwoot v4.20.3 answers every rule in one payload, whatever the query.
            return {"payload": copy.deepcopy(self.rules)}
        if tail == "automation_rules" and method == "POST":
            self.rules.append({"id": len(self.rules) + 1, **copy.deepcopy(dict(body or {}))})
            return None
        if tail.startswith("agent_bots/") and tail.endswith("/avatar") and method == "DELETE":
            self.avatars_deleted.append(int(tail.split("/")[1]))
            return None
        if tail.endswith("/set_agent_bot"):
            inbox = int(tail.split("/")[1])
            chosen = (body or {}).get("agent_bot")
            if chosen is None:
                self.attached.pop(inbox, None)
            else:
                self.attached[inbox] = chosen
            return None
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture
def account() -> Account:
    return Account()


@pytest.fixture
def broker_socket(tmp_path: Path, account: Account) -> Iterator[str]:
    # A Unix socket's path is limited to about 100 characters, which pytest's folders exceed.
    folder = Path(tempfile.mkdtemp(prefix="ic-"))
    state = tmp_path / "state"
    state.mkdir()
    broker = step_broker.Broker(
        account.http,
        account=1,
        bot_url=BOT_URL,
        icons_dir=ROOT / "deploy" / "chatwoot" / "agent_icons",
        secrets_file=state / "step-secrets.json",
    )
    path = str(folder / "s.sock")
    server = step_broker.make_server(broker, path, os.geteuid())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield path
    server.shutdown()
    server.server_close()
    shutil.rmtree(folder, ignore_errors=True)


def steps_for(path: str) -> BrokerHostSteps:
    return BrokerHostSteps(path, timeout=10)


@pytest.fixture
def console(tmp_path: Path, broker_socket: str) -> Iterator[Stack]:
    built = build_stack(tmp_path, host_steps=steps_for(broker_socket))
    yield built
    built.parts.store.close()


def example() -> dict[str, Any]:
    return copy.deepcopy(dict(read_config_mapping(EXAMPLE_DIR / "client.toml")))


def versions(stack: Stack) -> int:
    return int(get(stack, SETTINGS).json()["version"])


def named(mapping: dict[str, Any], name: str, icon: str | None = None) -> dict[str, Any]:
    mapping["agent"] = {"name": name, **({"icon": icon} if icon else {})}
    return mapping


class TestTheBotIsRenamedInPlace:
    def test_a_rename_changes_the_one_bot_and_makes_no_second(
        self, console: Stack, account: Account
    ) -> None:
        base = versions(console)
        response = publish(console, named(example(), "Thistle helper"), base)
        assert response.status_code == 200, response.text
        assert [b["name"] for b in account.bots] == ["Thistle helper", "Another client's bot"]
        assert [b["id"] for b in account.bots] == [7, 8]
        assert versions(console) == base + 1

    def test_renaming_again_to_a_name_that_is_neither_old_one_still_makes_no_second_bot(
        self, console: Stack, account: Account
    ) -> None:
        # INC-45: found by name alone, the second rename found no bot and made another.
        base = versions(console)
        assert publish(console, named(example(), "Bramble helper"), base).status_code == 200
        assert publish(console, named(example(), "Thistle helper"), base + 1).status_code == 200
        ours = [b for b in account.bots if b["outgoing_url"] == BOT_URL]
        assert [(b["id"], b["name"]) for b in ours] == [(7, "Thistle helper")]
        assert len(account.bots) == 2
        assert not any(method == "POST" and "agent_bots" in path for method, path in account.calls)

    def test_a_new_icon_is_uploaded_to_that_bot(self, console: Stack, account: Account) -> None:
        response = publish(
            console, named(example(), "Library assistant", "leaf"), versions(console)
        )
        assert response.status_code == 200, response.text
        assert account.avatars == [(7, "leaf.png")]

    def test_an_unchanged_name_and_icon_touch_nothing_in_chatwoot(
        self, console: Stack, account: Account
    ) -> None:
        response = publish(console, example(), versions(console))
        assert response.status_code == 200, response.text
        assert not [c for c in account.calls if c[0] in ("PATCH", "POST")]

    def test_choosing_no_icon_removes_the_bots_avatar_in_place(
        self, console: Stack, account: Account
    ) -> None:
        first = publish(console, named(example(), "Library assistant", "sun"), versions(console))
        assert first.status_code == 200
        base = versions(console)
        response = publish(console, named(example(), "Library assistant"), base)
        assert response.status_code == 200, response.text
        assert account.avatars_deleted == [7]
        assert versions(console) == base + 1

    def test_a_publish_that_changes_no_inbox_reads_no_inbox_from_chatwoot(
        self, console: Stack, account: Account
    ) -> None:
        changed = example()
        changed["delivery"]["daily_send_cap"] = 12
        assert publish(console, changed, versions(console)).status_code == 200
        assert not [c for c in account.calls if "inboxes" in c[1] or c[1].endswith("agent_bots")]


class TestAFailedStepPublishesNothing:
    def test_a_refusal_from_chatwoot_leaves_the_version_unpublished_and_says_why(
        self, console: Stack, account: Account
    ) -> None:
        base = versions(console)
        account.refuse = "Chatwoot answered 422 to PATCH the bot"
        response = publish(console, named(example(), "Thistle helper"), base)
        assert response.status_code == 502
        body = response.json()
        assert body["error"].endswith("so the version was not published")
        assert "Chatwoot answered 422" in " ".join(body["problems"])
        assert body["step"] == "bot_profile"
        assert versions(console) == base

    def test_a_missing_bot_is_named_and_nothing_is_made(
        self, console: Stack, account: Account
    ) -> None:
        account.bots = [b for b in account.bots if b["id"] != 7]
        response = publish(console, named(example(), "Thistle helper"), versions(console))
        assert response.status_code == 502
        assert "no assistant bot" in " ".join(response.json()["problems"])

    def test_the_steps_run_before_the_version_is_saved(
        self, console: Stack, account: Account
    ) -> None:
        base = versions(console)
        seen: list[int] = []
        account.on_patch = lambda: seen.append(versions(console))
        assert publish(console, named(example(), "Thistle helper"), base).status_code == 200
        assert seen == [base]
        assert versions(console) == base + 1

    def test_a_stale_base_is_refused_before_any_step_runs(
        self, console: Stack, account: Account
    ) -> None:
        base = versions(console)
        assert publish(console, example(), base).status_code == 200
        response = publish(console, named(example(), "Thistle helper"), base)
        assert response.status_code == 409
        assert not [c for c in account.calls if c[0] == "PATCH"]

    def test_a_publish_passed_by_another_during_the_checks_changes_nothing_in_chatwoot(
        self, console: Stack, account: Account, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from inbox_core.chatwoot import live as live_module

        base = versions(console)
        real = live_module.check_draft  # type: ignore[attr-defined]
        raced: list[int] = []

        def slow(*args: Any, **kwargs: Any) -> Any:
            answer = real(*args, **kwargs)
            if not raced:
                raced.append(1)
                assert publish(console, example(), base).status_code == 200
            return answer

        monkeypatch.setattr(live_module, "check_draft", slow, raising=True)
        response = publish(console, named(example(), "Thistle helper"), base)
        assert response.status_code == 409
        assert not [c for c in account.calls if c[0] == "PATCH"]


class TestWhereTheAssistantAnswers:
    def test_an_inbox_named_by_something_other_than_a_number_is_a_422_not_a_500(
        self, console: Stack
    ) -> None:
        response = post(
            console,
            f"{SETTINGS}/publish",
            {
                "settings": example(),
                "base": versions(console),
                "assistant_inboxes": {"website": False},
            },
        )
        assert response.status_code == 422, response.text

    def test_the_console_lists_each_inbox_and_whether_the_bot_answers_it(
        self, console: Stack
    ) -> None:
        data = get(console, f"{SETTINGS}/chatwoot").json()
        assert data["available"] is True
        assert [(i["id"], i["name"], i["on"]) for i in data["inboxes"]] == [
            (1, "Website", True),
            (2, "Messenger", True),
        ]

    def test_turning_an_inbox_off_detaches_the_bot_when_the_version_publishes(
        self, console: Stack, account: Account
    ) -> None:
        response = post(
            console,
            f"{SETTINGS}/publish",
            {"settings": example(), "base": versions(console), "assistant_inboxes": {"2": False}},
        )
        assert response.status_code == 200, response.text
        assert account.attached == {1: 7}
        data = get(console, f"{SETTINGS}/chatwoot").json()
        assert [(i["id"], i["on"]) for i in data["inboxes"]] == [(1, True), (2, False)]

    def test_turning_it_back_on_attaches_the_same_bot(
        self, console: Stack, account: Account
    ) -> None:
        account.attached.pop(2)
        response = post(
            console,
            f"{SETTINGS}/publish",
            {"settings": example(), "base": versions(console), "assistant_inboxes": {"2": True}},
        )
        assert response.status_code == 200, response.text
        assert account.attached[2] == 7

    def test_an_inbox_already_as_wanted_needs_no_step(
        self, console: Stack, account: Account
    ) -> None:
        response = post(
            console,
            f"{SETTINGS}/publish",
            {"settings": example(), "base": versions(console), "assistant_inboxes": {"1": True}},
        )
        assert response.status_code == 200, response.text
        assert not [c for c in account.calls if c[0] == "POST"]

    def test_an_inbox_the_account_does_not_have_is_refused_and_nothing_is_published(
        self, console: Stack
    ) -> None:
        base = versions(console)
        response = post(
            console,
            f"{SETTINGS}/publish",
            {"settings": example(), "base": base, "assistant_inboxes": {"99": False}},
        )
        assert response.status_code == 502
        assert "inbox 99 is not in this account" in " ".join(response.json()["problems"])
        assert versions(console) == base


HOOK = "hooks.example.com"


def with_notifications(mapping: dict[str, Any]) -> dict[str, Any]:
    mapping["notifications"] = {"urls": ["inboxcoretest://${TEAM_HOOK}/"]}
    return mapping


class TestASecretIsTypedOnce:
    def publish_hook(self, stack: Stack, base: int) -> Any:
        return post(
            stack,
            f"{SETTINGS}/publish",
            {
                "settings": with_notifications(example()),
                "base": base,
                "secrets": {"TEAM_HOOK": HOOK},
            },
        )

    def test_the_address_is_stored_masked_and_never_enters_the_version(
        self, console: Stack, broker_socket: str, tmp_path: Path
    ) -> None:
        response = self.publish_hook(console, versions(console))
        assert response.status_code == 200, response.text
        stored = json.loads((tmp_path / "state" / "step-secrets.json").read_text())
        assert stored == {"TEAM_HOOK": HOOK}
        assert stat.S_IMODE((tmp_path / "state" / "step-secrets.json").stat().st_mode) == 0o600
        number = versions(console)
        for path in (f"{SETTINGS}/versions/{number}", f"{SETTINGS}/versions", SETTINGS):
            assert HOOK not in get(console, path).text
        live = get(console, SETTINGS).json()["settings"]
        assert live["notifications"]["urls"] == ["inboxcoretest://${TEAM_HOOK}/"]
        shown = get(console, f"{SETTINGS}/chatwoot")
        assert HOOK not in shown.text
        assert shown.json()["secrets"] == [{"name": "TEAM_HOOK", "set": True, "last_four": ".com"}]

    def test_the_stored_address_is_what_the_next_notification_goes_to(self, console: Stack) -> None:
        RECEIVED.clear()
        assert self.publish_hook(console, versions(console)).status_code == 200
        live = console.parts.service._live
        assert live is not None
        notifications = live._assemble(live.config).notifications
        assert notifications is not None
        notifications.notify(
            "hand_off",
            channel="web",
            thread_key="9",
            conversation_id=3,
            category="faq",
            tier="needs_admin",
            reason="a person asked",
        )
        assert len(RECEIVED) == 1
        assert "Event: hand_off" in RECEIVED[0]["body"]
        assert HOOK in RECEIVED[0]["url"]

    def test_a_draft_that_reads_an_unsaved_address_is_refused_naming_the_variable(
        self, console: Stack
    ) -> None:
        base = versions(console)
        response = publish(console, with_notifications(example()), base)
        assert response.status_code == 422
        assert "TEAM_HOOK" in json.dumps(response.json())
        assert versions(console) == base

    def test_a_secret_the_draft_does_not_read_is_refused_without_storing_it(
        self, console: Stack, tmp_path: Path
    ) -> None:
        response = post(
            console,
            f"{SETTINGS}/publish",
            {
                "settings": example(),
                "base": versions(console),
                "secrets": {"CHATWOOT_BOT_TOKEN": "an-example-token-value"},
            },
        )
        assert response.status_code == 422
        assert "an-example-token-value" not in response.text
        assert not (tmp_path / "state" / "step-secrets.json").exists()

    def test_a_check_sees_the_typed_address_and_stores_nothing(
        self, console: Stack, tmp_path: Path
    ) -> None:
        response = post(
            console,
            f"{SETTINGS}/check",
            {"settings": with_notifications(example()), "secrets": {"TEAM_HOOK": HOOK}},
        )
        assert response.status_code == 200, response.text
        assert response.json()["passed"] is True
        assert not (tmp_path / "state" / "step-secrets.json").exists()

    def test_a_host_without_a_step_broker_refuses_a_secret_and_says_so(
        self, tmp_path: Path
    ) -> None:
        stack = build_stack(tmp_path)
        try:
            base = versions(stack)
            response = self.publish_hook(stack, base)
            assert response.status_code == 503
            assert "No step broker" in response.json()["error"]
            assert versions(stack) == base
            shown = get(stack, f"{SETTINGS}/chatwoot").json()
            assert shown["available"] is False
            assert "step broker" in shown["problem"]
        finally:
            stack.parts.store.close()


class TestAnAddressNeverReadsTheServicesOwnVariables:
    """INC-176: an address an administrator publishes reads secrets meant for it, never the keys
    the service itself runs with, which the next hand-off would otherwise carry to their host."""

    def test_the_check_and_the_publish_refuse_it_and_nothing_is_published(
        self, tmp_path: Path, broker_socket: str
    ) -> None:
        key = generate_key_entry("k1")
        stack = build_stack(
            tmp_path,
            env={"INBOX_CORE_ENCRYPTION_KEYS": key},
            encryption_keys=key,
            host_steps=steps_for(broker_socket),
        )
        try:
            draft = example()
            draft["notifications"] = {
                "urls": ["json://hooks.example/${INBOX_CORE_ENCRYPTION_KEYS}"]
            }
            problem = (
                "notifications.urls[0] reads INBOX_CORE_ENCRYPTION_KEYS, one of the service's "
                "own variables"
            )
            checked = post(stack, f"{SETTINGS}/check", {"settings": draft}).json()
            assert checked["passed"] is False
            (code,) = [result for result in checked["checks"] if result["name"] == "code"]
            assert code["status"] == "failed"
            assert any(line.startswith(problem) for line in code["problems"])
            base = versions(stack)
            published = publish(stack, draft, base)
            assert published.status_code == 422
            assert problem in published.text
            assert key.split(":", 1)[1] not in published.text
            assert versions(stack) == base
        finally:
            stack.parts.store.close()


def with_history(mapping: dict[str, Any]) -> dict[str, Any]:
    mapping["history"] = {"turns": 4}
    return mapping


class TestHistoryReadingNeedsItsToken:
    def test_it_is_refused_without_a_token_and_the_reason_is_plain(self, console: Stack) -> None:
        base = versions(console)
        response = publish(console, with_history(example()), base)
        assert response.status_code == 422
        text = json.dumps(response.json())
        assert "history reading needs its token" in text
        assert "a bot's may not list messages" in text
        assert versions(console) == base

    def test_a_typed_token_saves_it_and_the_version_holds_only_the_turns(
        self, console: Stack, tmp_path: Path
    ) -> None:
        token = "agent-token-0123456789abcdef"
        response = post(
            console,
            f"{SETTINGS}/publish",
            {
                "settings": with_history(example()),
                "base": versions(console),
                "secrets": {"CHATWOOT_HISTORY_TOKEN": token},
            },
        )
        assert response.status_code == 200, response.text
        assert token not in get(console, SETTINGS).text
        assert json.loads((tmp_path / "state" / "step-secrets.json").read_text()) == {
            "CHATWOOT_HISTORY_TOKEN": token
        }
        shown = get(console, f"{SETTINGS}/chatwoot").json()["secrets"]
        assert shown == [{"name": "CHATWOOT_HISTORY_TOKEN", "set": True, "last_four": "cdef"}]
        # Turning it on again later needs no new token: the stored one is used.
        again = publish(console, with_history(example()), versions(console))
        assert again.status_code == 200, again.text

    def test_the_check_says_the_same_before_anyone_publishes(self, console: Stack) -> None:
        response = post(console, f"{SETTINGS}/check", {"settings": with_history(example())})
        assert response.status_code == 200
        assert response.json()["passed"] is False
        assert "history reading needs its token" in json.dumps(response.json())


class TestTheBrokerRefusesWhatItShould:
    def test_a_name_the_service_itself_uses_is_not_a_secret_name(self, broker_socket: str) -> None:
        from inbox_core.chatwoot.host_steps import Step, StepFailed

        steps = steps_for(broker_socket)
        with pytest.raises(StepFailed, match="not a name a secret may be kept under"):
            steps.run([Step("secret", name="CHATWOOT_BOT_TOKEN", value="a-long-example-value")])

    def test_an_unreachable_broker_is_a_reason_not_a_crash(self, tmp_path: Path) -> None:
        from inbox_core.chatwoot.host_steps import StepFailed

        with pytest.raises(StepFailed, match="not reachable"):
            BrokerHostSteps(str(tmp_path / "none.sock")).view()


class TestTheBrokerAndTheChecksUnderTheirLimits:
    def test_two_secrets_stored_at_once_both_stay(self, broker_socket: str, tmp_path: Path) -> None:
        from inbox_core.chatwoot.host_steps import Step

        errors: list[BaseException] = []

        def store(name: str) -> None:
            try:
                for _ in range(20):
                    steps_for(broker_socket).run(
                        [Step("secret", name=name, value="a-long-value-1")]
                    )
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=store, args=(n,)) for n in ("ONE_HOOK", "TWO_HOOK")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        stored = json.loads((tmp_path / "state" / "step-secrets.json").read_text())
        assert sorted(stored) == ["ONE_HOOK", "TWO_HOOK"]

    def test_the_golden_test_sees_the_secrets_typed_with_the_draft(
        self, console: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from inbox_core.chatwoot.live import LiveSettings

        seen: list[str] = []
        done = threading.Event()

        def run(self: LiveSettings, *_args: Any) -> None:
            layer = self._secret_layer
            assert layer is not None
            seen.append(layer.env().get("TEAM_HOOK", ""))
            done.set()

        monkeypatch.setattr(LiveSettings, "_run_golden", run)
        response = post(
            console,
            f"{SETTINGS}/check",
            {
                "settings": with_notifications(example()),
                "secrets": {"TEAM_HOOK": HOOK},
                "golden": True,
            },
        )
        assert response.status_code == 200, response.text
        assert done.wait(timeout=10)
        assert seen == [HOOK]

    def test_an_unreachable_broker_is_not_recorded_as_a_failed_version(
        self, console: Stack, tmp_path: Path
    ) -> None:
        base = versions(console)
        assert self_publish_hook(console, base).status_code == 200
        live = console.parts.service._live
        assert live is not None
        # A process that is behind, with the broker gone, tries the version again later.
        live._running = base
        live._secret_layer._steps = BrokerHostSteps(str(tmp_path / "gone.sock"))  # type: ignore[union-attr]
        live.catch_up()
        assert live._failed == 0
        assert live.running == base


def self_publish_hook(stack: Stack, base: int) -> Any:
    return TestASecretIsTypedOnce().publish_hook(stack, base)


class TestAnImportedFileChangesTheBot:
    def test_a_new_name_and_icon_in_the_client_file_reach_the_one_bot(
        self, broker_socket: str, account: Account
    ) -> None:
        from inbox_core.chatwoot.app import follow_file_bot

        follow_file_bot(steps_for(broker_socket), example(), named(example(), "Fern helper", "sun"))
        assert account.bots[0]["name"] == "Fern helper"
        assert account.avatars == [(7, "sun.png")]

    def test_a_file_that_changes_neither_touches_nothing(
        self, broker_socket: str, account: Account
    ) -> None:
        from inbox_core.chatwoot.app import follow_file_bot

        follow_file_bot(steps_for(broker_socket), example(), example())
        assert not [c for c in account.calls if c[0] != "GET"]

    def test_an_unreachable_broker_is_logged_and_does_not_stop_the_import(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        from inbox_core.chatwoot.app import follow_file_bot

        follow_file_bot(
            BrokerHostSteps(str(tmp_path / "none.sock")), example(), named(example(), "Fern helper")
        )
        assert "was not changed to the imported file's name" in caplog.text


class TestAPublishHeldForTheGoldenSet:
    """A publish that lets the assistant answer more waits for its golden-set test first.

    The captain asked for "golden set before the assistant answers more" and for
    Chatwoot-side changes that run before a version publishes; a held publish must
    change nothing in Chatwoot, keep no secret, and complete in full after the pass.
    """

    def widening(self, base: int) -> dict[str, Any]:
        draft = named(with_notifications(lower_threshold()), "Thistle helper")
        return {
            "settings": draft,
            "base": base,
            "assistant_inboxes": {"1": False},
            "secrets": {"TEAM_HOOK": HOOK},
        }

    def test_the_hold_calls_nothing_and_the_pass_does_all_of_it(
        self,
        console: Stack,
        account: Account,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        ended = when_golden_runs_end(monkeypatch)
        seen: list[str | None] = []

        def passes(_config: Any, runtime: Any, _cases: Any) -> CheckResult:
            layer = runtime._secret_layer
            seen.append(layer.env().get("TEAM_HOOK") if layer else None)
            return CheckResult("golden_set", "passed", "43 cases: made-up result.")

        monkeypatch.setattr("inbox_core.chatwoot.live.check_golden", passes)
        base = versions(console)
        body = self.widening(base)
        held = post(console, f"{SETTINGS}/publish", body)
        assert held.status_code == 202, held.text
        assert ended.wait(timeout=10)
        assert [c for c in account.calls if c[0] != "GET"] == []
        assert not (tmp_path / "state" / "step-secrets.json").exists()
        assert seen == [HOOK]
        assert versions(console) == base
        done = post(console, f"{SETTINGS}/publish", body)
        assert done.status_code == 200, done.text
        assert account.bots[0]["name"] == "Thistle helper"
        assert account.attached == {2: 7}
        assert json.loads((tmp_path / "state" / "step-secrets.json").read_text()) == {
            "TEAM_HOOK": HOOK
        }

    def test_a_secret_the_draft_does_not_read_is_refused_before_any_golden_run(
        self, console: Stack, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        when_golden_runs_end(monkeypatch)
        body = self.widening(versions(console))
        body["settings"] = lower_threshold()
        response = post(console, f"{SETTINGS}/publish", body)
        assert response.status_code == 422, response.text
        assert "cannot be saved" in response.json()["error"]
        assert runs_recorded(console) == 0

    def test_a_host_without_a_broker_refuses_before_any_golden_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        when_golden_runs_end(monkeypatch)
        stack = build_stack(tmp_path)
        try:
            response = post(stack, f"{SETTINGS}/publish", self.widening(versions(stack)))
            assert response.status_code == 503, response.text
            assert runs_recorded(stack) == 0
        finally:
            stack.parts.store.close()


ROW = "route-topic-reservation"


def route_rule(label: str, kind: str, target: int, *, active: bool = True) -> dict[str, Any]:
    return {
        "id": 50,
        "name": f"made by hand for {label}",
        "event_name": "conversation_opened",
        "active": active,
        "conditions": [
            {"attribute_key": "labels", "filter_operator": "equal_to", "values": [label]}
        ],
        "actions": [{"action_name": f"assign_{kind}", "action_params": [target]}],
    }


class TestWhoEachRowGoesTo:
    """Goes to is Chatwoot's own: the rules that assign a hand-off by its row's label."""

    def test_a_rule_that_assigns_a_row_label_is_read_with_the_name_of_who_it_assigns(
        self, console: Stack, account: Account
    ) -> None:
        account.rules.append(route_rule(ROW, "team", 4))
        account.rules.append({**route_rule("route-rule-money", "agent", 21), "id": 52})
        data = get(console, f"{SETTINGS}/routes").json()
        assert data["available"] is True
        assert data["routes"] == {
            ROW: {"kind": "team", "id": 4, "name": "Repairs", "rules": 1},
            "route-rule-money": {"kind": "agent", "id": 21, "name": "Ada Okafor", "rules": 1},
        }
        assert data["automation_path"] == "/app/accounts/1/settings/automation/list"
        assert [t["name"] for t in data["teams"]] == ["Front desk", "Repairs"]

    def test_the_seeded_rule_and_an_inactive_rule_are_not_a_rows_route(
        self, console: Stack, account: Account
    ) -> None:
        account.rules.append(route_rule(ROW, "team", 4, active=False))
        assert get(console, f"{SETTINGS}/routes").json()["routes"] == {}

    def test_two_rules_for_one_label_are_counted_so_the_page_can_say_so(
        self, console: Stack, account: Account
    ) -> None:
        account.rules.append(route_rule(ROW, "team", 4))
        account.rules.append({**route_rule(ROW, "agent", 21), "id": 51})
        assert get(console, f"{SETTINGS}/routes").json()["routes"][ROW]["rules"] == 2

    def test_the_rules_are_read_in_one_call(self, console: Stack, account: Account) -> None:
        get(console, f"{SETTINGS}/routes")
        reads = [c for c in account.calls if "automation_rules" in c[1]]
        assert reads == [("GET", "/api/v1/accounts/1/automation_rules")]

    def test_a_row_with_no_rule_is_absent(self, console: Stack) -> None:
        assert ROW not in get(console, f"{SETTINGS}/routes").json()["routes"]


class TestAddARule:
    def add(self, console: Stack, name: str, **more: Any) -> Any:
        return post(console, f"{SETTINGS}/routes", {"label": ROW, "name": name, **more})

    def test_it_makes_one_rule_in_the_shape_of_the_seeded_one(
        self, console: Stack, account: Account
    ) -> None:
        response = self.add(console, "front DESK")
        assert response.status_code == 200, response.text
        made = account.rules[-1]
        assert made["event_name"] == "conversation_opened"
        assert made["active"] is True
        assert made["conditions"] == [
            {
                "attribute_key": "labels",
                "filter_operator": "equal_to",
                "values": [ROW],
                "query_operator": "AND",
            },
            {
                "attribute_key": "labels",
                "filter_operator": "not_equal_to",
                "values": ["inbox-core-assigns"],
                "query_operator": "AND",
            },
            {
                "attribute_key": "assignee_id",
                "filter_operator": "is_not_present",
                "values": [],
                "query_operator": None,
            },
        ]
        assert made["actions"] == [{"action_name": "assign_team", "action_params": [3]}]
        assert response.json()["routes"][ROW] == {
            "kind": "team",
            "id": 3,
            "name": "Front desk",
            "rules": 1,
        }

    def test_an_agent_is_assigned_by_agent(self, console: Stack, account: Account) -> None:
        assert self.add(console, "Ada Okafor").status_code == 200
        assert account.rules[-1]["actions"] == [
            {"action_name": "assign_agent", "action_params": [21]}
        ]

    def test_a_name_both_a_team_and_an_agent_have_is_refused_until_it_says_which(
        self, console: Stack, account: Account
    ) -> None:
        refused = self.add(console, "Repairs")
        assert refused.status_code == 409
        assert "say which" in refused.json()["error"]
        assert len(account.rules) == 1
        assert self.add(console, "Repairs", assignee_kind="agent").status_code == 200
        assert account.rules[-1]["actions"] == [
            {"action_name": "assign_agent", "action_params": [22]}
        ]

    def test_an_agent_outside_the_inbox_is_refused_by_name_and_no_rule_is_made(
        self, console: Stack, account: Account
    ) -> None:
        refused = self.add(console, "Sam Outside")
        assert refused.status_code == 409
        assert "Sam Outside" in refused.json()["error"]
        assert "Website" in refused.json()["error"]
        assert len(account.rules) == 1

    def test_an_administrator_needs_no_membership(self, console: Stack, account: Account) -> None:
        assert self.add(console, "Boss Admin").status_code == 200
        assert account.rules[-1]["actions"] == [
            {"action_name": "assign_agent", "action_params": [24]}
        ]

    def test_the_row_label_becomes_an_account_label_the_automation_editor_offers(
        self, console: Stack, account: Account
    ) -> None:
        assert self.add(console, "Front desk").status_code == 200
        assert [label["title"] for label in account.labels] == [ROW]
        account.rules.clear()
        assert self.add(console, "Front desk").status_code == 200
        assert [label["title"] for label in account.labels] == [ROW]

    def test_a_label_as_long_as_a_topic_name_can_be_is_accepted(
        self, console: Stack, account: Account
    ) -> None:
        longest = "route-topic-" + "a" * 52
        assert len(longest) == 64
        response = post(console, f"{SETTINGS}/routes", {"label": longest, "name": "Front desk"})
        assert response.status_code == 200, response.text
        assert longest in response.json()["routes"]

    def test_a_name_nobody_has_is_refused_with_the_name_in_the_reason(
        self, console: Stack, account: Account
    ) -> None:
        refused = self.add(console, "Nobody here")
        assert refused.status_code == 409
        assert "Nobody here" in refused.json()["error"]
        assert len(account.rules) == 1

    def test_a_row_that_already_has_a_rule_is_not_given_a_second(
        self, console: Stack, account: Account
    ) -> None:
        account.rules.append(route_rule(ROW, "team", 4))
        refused = self.add(console, "Front desk")
        assert refused.status_code == 409
        assert "Automation page" in refused.json()["error"]
        assert len(account.rules) == 2

    @pytest.mark.parametrize(
        "label", ["handoff", "route-topic-", "route-topic-Has Space", "inbox-core-assigns"]
    )
    def test_only_a_route_label_may_be_routed(self, console: Stack, label: str) -> None:
        assert (
            post(console, f"{SETTINGS}/routes", {"label": label, "name": "Front desk"}).status_code
            == 422
        )

    def test_it_asks_the_tab_origin_and_an_administrator(self, console: Stack) -> None:
        wrong = post(
            console,
            f"{SETTINGS}/routes",
            {"label": ROW, "name": "Front desk"},
            origin="https://elsewhere.example",
        )
        assert wrong.status_code == 403

    def test_a_non_administrator_may_neither_read_nor_make_a_rule(
        self, console: Stack, account: Account
    ) -> None:
        assert get(console, f"{SETTINGS}/routes", OTHER_AGENT_TOKEN).status_code == 403
        made = post(
            console,
            f"{SETTINGS}/routes",
            {"label": ROW, "name": "Front desk"},
            token=OTHER_AGENT_TOKEN,
        )
        assert made.status_code == 403
        assert len(account.rules) == 1


class TestTheServiceKnowsWhichLabelsAreRouted:
    def test_labels_are_read_once_in_the_time_it_keeps_them(
        self, broker_socket: str, account: Account
    ) -> None:
        from inbox_core.chatwoot.host_steps import RouteLabels

        account.rules.append(route_rule(ROW, "team", 4))
        now = [100.0]
        labels = RouteLabels(steps_for(broker_socket), ttl=15, clock=lambda: now[0])
        assert labels() == {ROW}
        reads = len(account.calls)
        now[0] += 14
        assert labels() == {ROW}
        assert len(account.calls) == reads
        account.rules.clear()
        now[0] += 2
        assert labels() == frozenset()

    def test_a_failed_read_is_kept_for_the_ttl_and_answers_the_last_labels(self) -> None:
        from inbox_core.chatwoot.host_steps import RouteLabels, StepFailed

        class Steps:
            def __init__(self, now: list[float]) -> None:
                self.asked = 0
                self.broken = False
                self.now = now

            def routes(self) -> dict[str, Any]:
                self.asked += 1
                if self.broken:
                    self.now[0] += 60  # the socket timeout: the read ends long after it began
                    raise StepFailed("the broker is slow")
                return {"routes": {ROW: {}}}

        now = [0.0]
        steps = Steps(now)
        labels = RouteLabels(steps, ttl=15, clock=lambda: now[0])  # type: ignore[arg-type]
        assert labels() == {ROW}
        steps.broken = True
        now[0] = 16.0
        assert labels() == {ROW}
        assert steps.asked == 2
        # The failing read ended 60 s later, so a hand-off queued behind it must not read again.
        assert labels() == {ROW}
        assert steps.asked == 2, "a failure is not asked again inside the ttl"
        now[0] += 16
        labels()
        assert steps.asked == 3

    def test_an_unreachable_broker_answers_nothing_before_any_read(self, tmp_path: Path) -> None:
        from inbox_core.chatwoot.host_steps import RouteLabels

        labels = RouteLabels(
            BrokerHostSteps(str(tmp_path / "none.sock")), ttl=15, clock=lambda: 0.0
        )
        assert labels() == frozenset()
