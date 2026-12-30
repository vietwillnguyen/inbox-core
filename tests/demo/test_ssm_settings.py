"""deploy/aws/files/ssm-settings.py: the host's side of the console's model changes.

Intent (INC-18, the captain's pick: the service writes the secret store through an IAM
permission limited to three parameters): the console service holds no cloud credentials
and never receives a provider key. The host broker reads and writes only the route order
and the two keys in Parameter Store, keeps the tiers, the request, its result and the
values from before a change in root-only files, answers a read with each key's last four
characters, applies a type by name, and puts the old values back when a change fails its
check. A stand-in AWS CLI keeps parameters in a file and records every command line; it
reads --cli-input-json as the real one does, so a request it could not read fails here too.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from inbox_core.chatwoot.model_console import BrokerParameterStore, SettingsBrokerError

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/inbox-core/example"
OLD_KEY = "AIzaSyOldKey000000000000000000000abcd"
NEW_KEY = "AIzaSyNewKey000000000000000000000wxyz"
OR_KEY = "sk-or-v1-example000000000000000000000k3m9"
THREE = {f"{PREFIX}/{n}" for n in ("models", "gemini-api-key", "openrouter-api-key")}

FAKE_AWS = """#!/usr/bin/env python3
import json, os, stat, sys
state = os.environ["FAKE_AWS_STATE"]
args = sys.argv[1:]
with open(state + ".calls", "a") as calls:
    calls.write(json.dumps(args) + "\\n")
try:
    store = json.load(open(state))
except OSError:
    store = {}
if args[:2] == ["ssm", "get-parameters"]:
    names = args[args.index("--names") + 1:]
    print(json.dumps({"Parameters": [
        {"Name": n, "Value": store[n]["Value"]} for n in names if n in store
    ]}))
elif args[:2] == ["ssm", "put-parameter"]:
    # The real AWS CLI v2 reads file://PATH from PATH and refuses a pipe there:
    # file:///dev/stdin fed from a pipe is "Invalid JSON received", exit 252.
    source = args[args.index("--cli-input-json") + 1]
    if not source.startswith("file://"):
        body = json.loads(source)
    else:
        path = source[len("file://"):]
        if not stat.S_ISREG(os.stat(path).st_mode):
            sys.stderr.write("Error parsing parameter 'cli-input-json': Invalid JSON received.")
            sys.exit(252)
        with open(state + ".modes", "a") as modes:
            modes.write(oct(stat.S_IMODE(os.stat(path).st_mode)) + "\\n")
        body = json.load(open(path))
    with open(state + ".puts", "a") as puts:
        puts.write(body["Name"] + "\\n")
    store[body["Name"]] = {"Value": body["Value"], "Type": body["Type"]}
    json.dump(store, open(state, "w"))
else:
    sys.exit(2)
"""


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "ssm_settings", ROOT / "deploy/aws/files/ssm-settings.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ssm = load()


class Host:
    """A fake AWS CLI, the parameters it holds and the broker's state directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.state = directory / "store.json"
        self.cli = directory / "aws"
        self.cli.write_text(FAKE_AWS, encoding="utf-8")
        self.cli.chmod(self.cli.stat().st_mode | stat.S_IXUSR)
        os.environ["FAKE_AWS_STATE"] = str(self.state)
        self.files = directory / "state"
        self.conf = {
            "AWS_REGION": "ap-southeast-2",
            "PARAMETER_PREFIX": PREFIX,
            "STATE_DIR": str(self.files),
        }
        self.store = ssm.Store(self.conf, str(self.cli))

    def seed(self, **values: str) -> None:
        data = {
            f"{PREFIX}/{name}": {"Value": value, "Type": "String"} for name, value in values.items()
        }
        self.state.write_text(json.dumps(data), encoding="utf-8")

    def value(self, name: str) -> str | None:
        if not self.state.exists():
            return None
        found = json.loads(self.state.read_text(encoding="utf-8")).get(f"{PREFIX}/{name}")
        return found["Value"] if found else None

    def type_of(self, name: str) -> str:
        return str(json.loads(self.state.read_text(encoding="utf-8"))[f"{PREFIX}/{name}"]["Type"])

    def command_lines(self) -> str:
        return Path(str(self.state) + ".calls").read_text(encoding="utf-8")

    def written_names(self) -> set[str]:
        puts = Path(str(self.state) + ".puts")
        return set(puts.read_text(encoding="utf-8").split()) if puts.exists() else set()

    def ask(self, **request: Any) -> dict[str, Any]:
        reply: dict[str, Any] = ssm.answer(self.store, request)
        return reply

    def put(self, name: str, value: str) -> dict[str, Any]:
        return self.ask(op="put", name=name, value=value)

    def request(self, **fields: object) -> None:
        body = json.dumps({"id": "0123456789abcdef", "kind": "order", "route": "", **fields})
        assert self.put("model-change", body)["ok"]

    def command(self, monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
        conf = self.directory / "conf"
        conf.write_text("".join(f"{k}={v}\n" for k, v in self.conf.items()), encoding="utf-8")
        monkeypatch.setenv("INBOX_CORE_SSM_SETTINGS_CONF", str(conf))
        monkeypatch.setenv("AWS_COMMAND", str(self.cli))
        return int(ssm.main(list(argv)))


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Iterator[Host]:
    monkeypatch.setattr(
        ssm, "credit_of", lambda key: {"free_tier": False, "remaining": "4.10 US dollars left"}
    )
    with tempfile.TemporaryDirectory(prefix="ss") as directory:
        yield Host(Path(directory))


class TestBrokerRules:
    def test_the_view_has_each_keys_last_four_and_never_a_key(self, host: Host) -> None:
        host.seed(
            models="gemini,openrouter",
            **{"gemini-api-key": NEW_KEY, "openrouter-api-key": OR_KEY},
        )
        reply = host.ask(op="view")
        assert reply["ok"] is True
        value = reply["value"]
        assert value["models"] == "gemini,openrouter"
        assert value["keys"]["gemini"] == {"present": True, "last_four": "wxyz"}
        assert value["keys"]["openrouter"]["last_four"] == "k3m9"
        assert value["keys"]["openrouter"]["remaining"] == "4.10 US dollars left"
        text = json.dumps(reply)
        for key in (NEW_KEY, OR_KEY):
            assert key not in text
            assert key[:-4] not in text

    def test_an_unset_key_is_reported_as_not_present(self, host: Host) -> None:
        host.seed(models="gemini", **{"gemini-api-key": "REPLACE_ME"})
        keys = host.ask(op="view")["value"]["keys"]
        assert keys["gemini"] == {"present": False, "last_four": ""}
        assert keys["openrouter"] == {"present": False, "last_four": ""}

    def test_a_view_is_one_secret_store_call_for_exactly_the_three_parameters(
        self, host: Host
    ) -> None:
        host.seed(models="gemini")
        host.ask(op="view")
        calls = [json.loads(line) for line in host.command_lines().splitlines()]
        assert [c[1] for c in calls] == ["get-parameters"]
        assert set(calls[0][calls[0].index("--names") + 1 :]) == THREE

    def test_no_read_of_a_name_returns_a_value(self, host: Host) -> None:
        host.seed(models="gemini", **{"gemini-api-key": NEW_KEY})
        for name in ("gemini-api-key", "models", "model-change", "cloudflare-tunnel-token"):
            assert host.ask(op="get", name=name)["ok"] is False

    def test_the_console_cannot_write_the_hosts_result(self, host: Host) -> None:
        assert host.put("model-change-result", '{"outcome":"applied"}')["ok"] is False
        assert not (host.files / "model-change-result").exists()

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("models", "gemini,gemini"),
            ("models", "gemini,claude"),
            ("models", ""),
            ("gemini-api-key", "short"),
            ("gemini-api-key", NEW_KEY + "\nX=1"),
            ("openrouter-api-key", "has space in it 12345"),
            ("model-keys", '{"../models": {}}'),
            ("model-change", '{"id": "$(touch pwned)"}'),
            ("cloudflare-tunnel-token", '{"id": "0123456789abcdef"}'),
        ],
    )
    def test_a_write_of_the_wrong_shape_or_name_is_refused_and_writes_nothing(
        self, host: Host, name: str, value: str
    ) -> None:
        host.seed(models="gemini")
        assert host.put(name, value)["ok"] is False
        assert host.written_names() == set()
        assert not host.files.exists() or not list(host.files.iterdir())

    def test_only_the_three_parameters_are_ever_written_to_the_secret_store(
        self, host: Host
    ) -> None:
        host.seed(models="gemini")
        for name, value in (
            ("models", "openrouter,gemini"),
            ("gemini-api-key", NEW_KEY),
            ("openrouter-api-key", OR_KEY),
            ("model-keys", '{"gemini": {"tier": "free"}}'),
        ):
            assert host.put(name, value)["ok"]
        host.request()
        host.ask(op="abandon")
        assert host.written_names() <= THREE
        assert host.written_names() == THREE

    def test_the_type_follows_the_name_and_files_are_root_only(self, host: Host) -> None:
        for name, value in (
            ("gemini-api-key", NEW_KEY),
            ("models", "gemini"),
            ("model-keys", '{"gemini": {"tier": "free"}}'),
        ):
            assert host.put(name, value)["ok"]
        host.request()
        assert host.type_of("gemini-api-key") == "SecureString"
        assert host.type_of("models") == "String"
        assert stat.S_IMODE(host.files.stat().st_mode) == 0o700
        for name in ("model-keys", "model-change"):
            assert stat.S_IMODE((host.files / name).stat().st_mode) == 0o600

    def test_a_value_never_reaches_a_command_line(self, host: Host) -> None:
        host.put("gemini-api-key", NEW_KEY)
        assert NEW_KEY not in host.command_lines()

    def test_a_failing_store_is_an_error_that_names_no_value(self, host: Host) -> None:
        host.cli.write_text("#!/bin/sh\necho boom >&2\nexit 1\n", encoding="utf-8")
        assert host.put("gemini-api-key", NEW_KEY) == {
            "ok": False,
            "error": "the secret store failed",
        }

    def test_a_write_reaches_the_cli_in_a_root_only_file_that_is_then_removed(
        self, host: Host
    ) -> None:
        host.seed(models="gemini")
        assert host.put("models", "openrouter")["ok"]
        assert host.put("openrouter-api-key", OR_KEY)["ok"]
        assert host.value("models") == "openrouter"
        assert host.value("openrouter-api-key") == OR_KEY
        modes = Path(str(host.state) + ".modes").read_text(encoding="utf-8").split()
        assert modes == ["0o600", "0o600"]
        assert stat.S_IMODE(host.files.stat().st_mode) == 0o700
        assert not list(host.files.glob(".put-*"))

    def test_the_request_file_is_removed_when_the_store_fails(self, host: Host) -> None:
        host.cli.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        assert not host.put("gemini-api-key", NEW_KEY)["ok"]
        assert not list(host.files.glob(".put-*"))

    def test_the_request_the_console_reads_back_holds_no_previous_value(self, host: Host) -> None:
        host.seed(models="gemini", **{"gemini-api-key": OLD_KEY})
        host.put("gemini-api-key", NEW_KEY)
        host.request(kind="key", route="gemini")
        shown = host.ask(op="view")["value"]["request"]
        assert json.loads(shown)["id"] == "0123456789abcdef"
        assert OLD_KEY not in shown
        assert "previous" in (host.files / "model-change").read_text(encoding="utf-8")
        assert "previous" not in shown


class TestRestoreAndResult:
    def test_a_reorder_puts_the_old_order_back(self, host: Host) -> None:
        host.seed(models="gemini,openrouter")
        host.put("models", "openrouter,gemini")
        host.request()
        assert host.value("models") == "openrouter,gemini"
        ssm.restore(host.store)
        assert host.value("models") == "gemini,openrouter"

    def test_a_key_change_puts_the_old_key_and_tiers_back(self, host: Host) -> None:
        host.seed(**{"gemini-api-key": OLD_KEY})
        host.store.write_file("model-keys", '{"gemini": {"tier": "billed"}}')
        host.put("gemini-api-key", NEW_KEY)
        host.put("model-keys", '{"gemini": {"tier": "free"}}')
        host.request(kind="key", route="gemini")
        ssm.restore(host.store)
        assert host.value("gemini-api-key") == OLD_KEY
        assert host.store.read_file("model-keys") == '{"gemini": {"tier": "billed"}}'

    def test_a_key_that_was_not_set_before_is_unset_again_not_left_in_the_store(
        self, host: Host
    ) -> None:
        host.seed(models="gemini", **{"gemini-api-key": "REPLACE_ME"})
        host.put("gemini-api-key", NEW_KEY)
        host.put("model-keys", '{"gemini": {"tier": "free"}}')
        host.request(kind="key", route="gemini")
        ssm.restore(host.store)
        assert host.value("gemini-api-key") == "REPLACE_ME"
        assert host.store.read_file("model-keys") is None

    def test_a_key_whose_parameter_did_not_exist_is_unset_again(self, host: Host) -> None:
        host.seed(models="gemini")
        host.put("openrouter-api-key", OR_KEY)
        host.request(kind="key", route="openrouter")
        ssm.restore(host.store)
        assert host.value("openrouter-api-key") == "REPLACE_ME"

    def test_an_old_order_that_is_not_a_valid_order_is_not_written_and_fails_loudly(
        self, host: Host
    ) -> None:
        host.seed(models="claude,gemini")
        host.put("models", "gemini")
        host.request()
        with pytest.raises(RuntimeError):
            ssm.restore(host.store)
        assert host.value("models") == "gemini"

    def test_abandon_puts_back_what_a_half_written_change_replaced_and_forgets_it(
        self, host: Host
    ) -> None:
        host.seed(models="gemini,openrouter", **{"gemini-api-key": OLD_KEY})
        host.put("gemini-api-key", NEW_KEY)
        host.put("models", "openrouter,gemini")
        assert host.ask(op="abandon") == {"ok": True}
        assert host.value("gemini-api-key") == OLD_KEY
        assert host.value("models") == "gemini,openrouter"
        host.put("models", "gemini")  # the next change records its own before value
        assert host.ask(op="abandon") == {"ok": True}
        assert host.value("models") == "gemini,openrouter"

    def test_the_request_id_is_a_sixteen_digit_hex_or_nothing(
        self, host: Host, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host.seed()
        assert host.command(monkeypatch, "request-id") == 0
        assert capsys.readouterr().out == "\n"
        host.request()
        assert host.command(monkeypatch, "request-id") == 0
        assert capsys.readouterr().out == "0123456789abcdef\n"

    def test_the_result_is_written_for_the_console_and_forgets_the_old_values(
        self, host: Host, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        host.seed(models="gemini,openrouter")
        host.put("models", "openrouter,gemini")
        host.request()
        assert host.command(monkeypatch, "result", "0123456789abcdef", "reverted") == 0
        result = json.loads(host.ask(op="view")["value"]["result"])
        assert (result["id"], result["outcome"]) == ("0123456789abcdef", "reverted")
        assert "previous" not in (host.files / "model-change").read_text(encoding="utf-8")
        assert host.command(monkeypatch, "result", "0123456789abcdef", "maybe") == 2


class TestSocket:
    """The console's real client against the real server, over a real Unix socket."""

    def test_the_service_reads_and_writes_through_the_broker_and_not_beyond_it(
        self, host: Host
    ) -> None:
        host.seed(models="gemini", **{"gemini-api-key": OLD_KEY})
        path = host.directory / "b.sock"
        conf = {"SOCKET": str(path), "SOCKET_UID": str(os.getuid())}
        server = ssm.make_server(conf, host.store)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            client = BrokerParameterStore(str(path))
            view = client.read()
            assert view["models"] == "gemini"
            assert view["keys"]["gemini"] == {"present": True, "last_four": "abcd"}
            client.put("models", "openrouter,gemini")
            assert host.value("models") == "openrouter,gemini"
            client.put("gemini-api-key", NEW_KEY)
            assert host.type_of("gemini-api-key") == "SecureString"
            with pytest.raises(SettingsBrokerError):
                client.put("model-change-result", "{}")
            with pytest.raises(SettingsBrokerError):
                client.put("cloudflare-tunnel-token", "x")
            client.abandon()
            assert host.value("gemini-api-key") == OLD_KEY
        finally:
            server.shutdown()
            server.server_close()


class TestCredit:
    """OpenRouter's key endpoint is the one place a provider reports credit and tier."""

    def answer(self, monkeypatch: pytest.MonkeyPatch, payload: object) -> list[str]:
        asked: list[str] = []

        class Response:
            def __enter__(self) -> Response:
                return self

            def __exit__(self, *exc: object) -> None:
                return None

            def read(self) -> bytes:
                return json.dumps(payload).encode()

        def fake(request: Any, timeout: float) -> Response:
            asked.append(f"{request.full_url} {request.get_header('Authorization')}")
            return Response()

        monkeypatch.setattr(ssm.urllib.request, "urlopen", fake)
        return asked

    def test_remaining_credit_and_the_free_tier_flag_are_read(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked = self.answer(monkeypatch, {"data": {"limit_remaining": 4.1, "is_free_tier": False}})
        assert ssm.credit_of(OR_KEY) == {"free_tier": False, "remaining": "4.10 US dollars left"}
        assert asked == [f"https://openrouter.ai/api/v1/key Bearer {OR_KEY}"]

    def test_an_unlimited_key_says_so(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.answer(monkeypatch, {"data": {"limit_remaining": None, "is_free_tier": True}})
        assert ssm.credit_of(OR_KEY) == {"free_tier": True, "remaining": "no limit set"}

    def test_a_strange_answer_is_no_credit_not_an_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.answer(monkeypatch, {"unexpected": 1})
        assert ssm.credit_of(OR_KEY) == {}
