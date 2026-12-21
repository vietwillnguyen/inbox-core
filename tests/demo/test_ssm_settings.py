"""deploy/aws/files/ssm-settings.py: the host's side of the console's model changes.

Intent (INC-18): the console service holds no cloud credentials; the host
broker lets it read six parameters and write five, applies a type by name, and
puts the old values back when a change fails its check. A stand-in AWS CLI
keeps parameters in a file and records every command line it was given.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from inbox_core.chatwoot.model_console import BrokerParameterStore, SettingsBrokerError

ROOT = Path(__file__).resolve().parents[2]
PREFIX = "/inbox-core/example"
OLD_KEY = "AIzaSyOldKey000000000000000000000abcd"
NEW_KEY = "AIzaSyNewKey000000000000000000000wxyz"

FAKE_AWS = """#!/usr/bin/env python3
import json, os, sys
state = os.environ["FAKE_AWS_STATE"]
with open(state + ".calls", "a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
try:
    store = json.load(open(state))
except OSError:
    store = {}
args = sys.argv[1:]
if args[:2] == ["ssm", "get-parameter"]:
    name = args[args.index("--name") + 1]
    if name not in store:
        sys.stderr.write("An error occurred (ParameterNotFound) when calling GetParameter\\n")
        sys.exit(254)
    print(store[name]["Value"])
elif args[:2] == ["ssm", "put-parameter"]:
    body = json.load(sys.stdin)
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
    """A fake AWS CLI and the parameters it holds."""

    def __init__(self, directory: Path) -> None:
        self.state = directory / "store.json"
        self.cli = directory / "aws"
        self.cli.write_text(FAKE_AWS, encoding="utf-8")
        self.cli.chmod(self.cli.stat().st_mode | stat.S_IXUSR)
        os.environ["FAKE_AWS_STATE"] = str(self.state)
        self.store = ssm.Store(PREFIX, "ap-southeast-2", str(self.cli))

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


@pytest.fixture
def host() -> Iterator[Host]:
    with tempfile.TemporaryDirectory(prefix="ss") as directory:
        yield Host(Path(directory))


class TestBrokerRules:
    def test_a_read_of_any_of_the_six_and_none_other(self, host: Host) -> None:
        host.seed(models="gemini", **{"model-change-result": "{}", "unrelated": "x"})
        assert ssm.answer(host.store, {"op": "get", "name": "models"}) == {
            "ok": True,
            "value": "gemini",
        }
        assert ssm.answer(host.store, {"op": "get", "name": "model-change-result"})["ok"] is True
        assert ssm.answer(host.store, {"op": "get", "name": "openrouter-api-key"}) == {
            "ok": True,
            "value": None,
        }
        for name in ("unrelated", "../models", "cloudflare-tunnel-token"):
            assert ssm.answer(host.store, {"op": "get", "name": name})["ok"] is False

    def test_the_console_cannot_write_the_hosts_result(self, host: Host) -> None:
        reply = ssm.answer(
            host.store,
            {
                "op": "put",
                "name": "model-change-result",
                "value": '{"outcome":"applied"}',
                "secret": False,
            },
        )
        assert reply["ok"] is False
        assert host.value("model-change-result") is None

    @pytest.mark.parametrize(
        ("name", "value"),
        [
            ("models", "gemini,gemini"),
            ("models", "gemini,claude"),
            ("models", ""),
            ("gemini-api-key", "short"),
            ("gemini-api-key", NEW_KEY + "\nX=1"),
            ("openrouter-api-key", "has space in it 12345"),
            ("unrelated", "x"),
        ],
    )
    def test_a_write_of_the_wrong_shape_or_name_is_refused_and_writes_nothing(
        self, host: Host, name: str, value: str
    ) -> None:
        host.seed(models="gemini")
        assert ssm.answer(host.store, {"op": "put", "name": name, "value": value})["ok"] is False
        assert host.value("models") == "gemini"
        assert host.value(name) in (None, "gemini")

    def test_the_type_follows_the_name_not_the_callers_flag(self, host: Host) -> None:
        for name, value in (
            ("gemini-api-key", NEW_KEY),
            ("model-change", "{}"),
            ("models", "gemini"),
            ("model-keys", "{}"),
        ):
            assert ssm.answer(
                host.store, {"op": "put", "name": name, "value": value, "secret": name == "models"}
            )["ok"]
        assert host.type_of("gemini-api-key") == "SecureString"
        assert host.type_of("model-change") == "SecureString"
        assert host.type_of("models") == "String"
        assert host.type_of("model-keys") == "String"

    def test_a_value_never_reaches_a_command_line(self, host: Host) -> None:
        ssm.answer(host.store, {"op": "put", "name": "gemini-api-key", "value": NEW_KEY})
        assert NEW_KEY not in host.command_lines()

    def test_a_failing_store_is_an_error_that_names_no_value(self, host: Host) -> None:
        host.cli.write_text("#!/bin/sh\necho boom >&2\nexit 1\n", encoding="utf-8")
        reply = ssm.answer(host.store, {"op": "put", "name": "gemini-api-key", "value": NEW_KEY})
        assert reply == {"ok": False, "error": "the secret store failed"}


class TestRestoreAndResult:
    def request(self, host: Host, **fields: object) -> None:
        host.store.put("model-change", json.dumps({"id": "0123456789abcdef", **fields}))

    def test_a_reorder_puts_the_old_order_back(self, host: Host) -> None:
        host.seed(models="openrouter,gemini")
        self.request(host, kind="order", route="", previous={"models": "gemini,openrouter"})
        ssm.restore(host.store)
        assert host.value("models") == "gemini,openrouter"

    def test_a_key_change_puts_the_old_key_and_tiers_back(self, host: Host) -> None:
        host.seed(**{"gemini-api-key": NEW_KEY, "model-keys": '{"gemini": {"tier": "free"}}'})
        self.request(
            host,
            kind="key",
            route="gemini",
            previous={"key": OLD_KEY, "tiers": '{"gemini": {"tier": "billed"}}'},
        )
        ssm.restore(host.store)
        assert host.value("gemini-api-key") == OLD_KEY
        assert host.value("model-keys") == '{"gemini": {"tier": "billed"}}'

    def test_a_request_that_names_no_old_value_changes_nothing(self, host: Host) -> None:
        host.seed(**{"gemini-api-key": NEW_KEY})
        self.request(host, kind="key", route="gemini", previous={"key": None, "tiers": None})
        ssm.restore(host.store)
        assert host.value("gemini-api-key") == NEW_KEY

    def test_a_forged_route_cannot_aim_the_restore_at_another_parameter(self, host: Host) -> None:
        host.seed(**{"gemini-api-key": NEW_KEY})
        self.request(host, kind="key", route="../models", previous={"key": OLD_KEY})
        ssm.restore(host.store)
        assert host.value("gemini-api-key") == NEW_KEY
        assert host.value("models") is None

    def test_the_request_id_is_a_sixteen_digit_hex_or_nothing(
        self, host: Host, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        conf = host.state.parent / "conf"
        conf.write_text(f"AWS_REGION=ap-southeast-2\nPARAMETER_PREFIX={PREFIX}\n", encoding="utf-8")
        monkeypatch.setenv("INBOX_CORE_SSM_SETTINGS_CONF", str(conf))
        monkeypatch.setenv("AWS_COMMAND", str(host.cli))
        host.seed()
        assert ssm.main(["request-id"]) == 0
        assert capsys.readouterr().out == "\n"
        self.request(host, kind="order", previous={"models": "gemini"})
        assert ssm.main(["request-id"]) == 0
        assert capsys.readouterr().out == "0123456789abcdef\n"
        host.store.put("model-change", json.dumps({"id": "$(touch pwned)"}))
        assert ssm.main(["request-id"]) == 0
        assert capsys.readouterr().out == "\n"

    def test_the_result_is_written_for_the_console_to_read(
        self, host: Host, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        conf = host.state.parent / "conf"
        conf.write_text(f"AWS_REGION=ap-southeast-2\nPARAMETER_PREFIX={PREFIX}\n", encoding="utf-8")
        monkeypatch.setenv("INBOX_CORE_SSM_SETTINGS_CONF", str(conf))
        monkeypatch.setenv("AWS_COMMAND", str(host.cli))
        host.seed()
        assert ssm.main(["result", "0123456789abcdef", "reverted"]) == 0
        result = json.loads(host.value("model-change-result") or "")
        assert (result["id"], result["outcome"]) == ("0123456789abcdef", "reverted")
        assert ssm.main(["result", "0123456789abcdef", "maybe"]) == 2


class TestSocket:
    """The console's real client against the real server, over a real Unix socket."""

    def test_the_service_reads_and_writes_through_the_broker_and_not_beyond_it(
        self, host: Host
    ) -> None:
        host.seed(models="gemini", **{"model-change-result": '{"id": "x"}'})
        path = host.state.parent / "b.sock"
        conf = {"SOCKET": str(path), "SOCKET_UID": str(os.getuid())}
        threading.Thread(target=ssm.serve, args=(conf, host.store), daemon=True).start()
        for _ in range(100):
            if path.exists():
                break
            time.sleep(0.02)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        client = BrokerParameterStore(str(path))
        assert client.get("models") == "gemini"
        client.put("models", "openrouter,gemini", secret=False)
        assert host.value("models") == "openrouter,gemini"
        client.put(
            "gemini-api-key", NEW_KEY, secret=False
        )  # the flag is ignored: a key is a SecureString
        assert host.type_of("gemini-api-key") == "SecureString"
        with pytest.raises(SettingsBrokerError):
            client.put("model-change-result", "{}", secret=False)
        with pytest.raises(SettingsBrokerError):
            client.get("cloudflare-tunnel-token")
        assert host.value("model-change-result") == '{"id": "x"}'
