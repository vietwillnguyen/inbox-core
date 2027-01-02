"""deploy/hosted/hosting.py: what a client's hosting.toml must pass before anything is made."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "hosted" / "hosting.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hosting", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["hosting"] = module
    spec.loader.exec_module(module)
    return module


hosting = _load()


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603


# A made-up club; nothing here names a real organisation.
MINIMAL = """
[chatwoot]
account_name = "Alpine Hiking Club"
admin_email = "admin@alpine.example.com"

[tab]
host = "alpine.clients.example.com"
"""


def test_a_minimal_file_gets_the_defaults_and_its_own_site() -> None:
    values = hosting.parse(MINIMAL, "alpine", "clients.example.com")
    assert values["MODE"] == "draft"
    assert values["RETENTION_DAYS"] == "30"
    assert values["KNOWLEDGE"] == "knowledge.md"
    assert values["SITE_ORIGIN"] == "https://alpine.clients.example.com"
    assert values["SITE_RESTRICTED"] == "false"
    assert values["SRC_REPOSITORY"] == ""


def test_modes_per_channel_and_inbox_are_listed_for_the_service() -> None:
    modes = (
        '[modes]\ndefault = "off"\n[modes.channels]\nemail = "auto"\n[modes.inboxes]\n7 = "draft"\n'
    )
    text = MINIMAL + modes
    values = hosting.parse(text, "alpine")
    assert values["MODE"] == "off"
    assert values["MODE_CHANNELS"] == "email=auto"
    assert values["MODE_INBOXES"] == "7=draft"


def test_a_zalo_mode_is_accepted_for_the_shared_relay() -> None:
    text = MINIMAL + '[modes.channels]\nzalo = "draft"\n'
    assert hosting.parse(text, "alpine")["MODE_CHANNELS"] == "zalo=draft"


def test_a_whatsapp_channel_mode_is_listed_for_the_service() -> None:
    values = hosting.parse(MINIMAL + '[modes.channels]\nwhatsapp = "draft"\n', "alpine")
    assert values["MODE_CHANNELS"] == "whatsapp=draft"


def test_a_source_with_a_commit_and_a_site_is_kept() -> None:
    commit = "a" * 40
    text = MINIMAL.replace(
        "[tab]",
        '[source]\nrepository = "git@example.com:org/clients.git"\ncommit = "'
        + commit
        + '"\n[tab]',
    ).replace("[chatwoot]", '[chatwoot]\nsite_origin = "https://club.example.org"')
    values = hosting.parse(text, "alpine")
    assert values["SRC_COMMIT"] == commit
    assert values["SITE_ORIGIN"] == "https://club.example.org"
    assert values["SITE_RESTRICTED"] == "true"


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ('host = "alpine.clients.example.com"', 'host = "a.b.clients.example.com"'),
        ('host = "alpine.clients.example.com"', 'host = "alpine.other.example.com"'),
    ],
)
def test_a_tab_host_outside_the_wildcard_is_refused(change: str, expected: str) -> None:
    with pytest.raises(hosting.HostingError, match="wildcard"):
        hosting.parse(MINIMAL.replace(change, expected), "alpine", "clients.example.com")


def test_a_client_without_an_audit_period_keeps_the_packages_default() -> None:
    # hosting.py imports no package, so it repeats the default; this keeps the two equal.
    from inbox_core.retention import AUDIT_DAYS

    assert hosting.parse(MINIMAL, "alpine")["AUDIT_DAYS"] == str(AUDIT_DAYS)


def test_a_clients_own_audit_period_is_listed_for_its_retention_job() -> None:
    text = MINIMAL + "[retention]\ndays = 14\naudit_days = 90\n"
    values = hosting.parse(text, "alpine")
    assert (values["RETENTION_DAYS"], values["AUDIT_DAYS"]) == ("14", "90")


@pytest.mark.parametrize("days", ["61", "3651", "true", '"a year"'])
def test_an_audit_period_the_retention_job_would_refuse_is_refused_here(days: str) -> None:
    from inbox_core.retention import MIN_AUDIT_DAYS

    with pytest.raises(hosting.HostingError, match=f"audit_days must be .* {MIN_AUDIT_DAYS} to"):
        hosting.parse(MINIMAL + f"[retention]\naudit_days = {days}\n", "alpine")


@pytest.mark.parametrize(
    ("addition", "message"),
    [
        ('[source]\nrepository = "https://example.com/x.git"\ncommit = "main"', "full commit id"),
        (
            '[source]\nrepository = "https://example.com/x.git"\ncommit = "'
            + "b" * 40
            + '"\nbranch = "main"',
            "not both",
        ),
        ('[source]\nbranch = "main"', "need source.repository"),
        ('[source]\nrepository = "https://example.com/x.git"\ndirectory = "../x"', "plain names"),
        ('[source]\nrepository = "https://example.com/x.git"\nbranch = "off"', "plain branch"),
        ('[modes]\ndefault = "loud"', "off, draft or auto"),
        ("[retention]\ndays = 0", "whole number of days"),
        ("[limits]\ndaily_cap_usd = -1", "above 0"),
        ('[limits]\nroutes = ["assistant"]', "each route once"),
        ('[limits]\nroutes = ["gemini", "gemini"]', "each route once"),
        ("[surprise]\nx = 1", "unknown section"),
        ("[retention]\nweeks = 1", "unknown key"),
    ],
)
def test_unusable_settings_are_refused(addition: str, message: str) -> None:
    with pytest.raises(hosting.HostingError, match=message):
        hosting.parse(MINIMAL + "\n" + addition, "alpine")


def test_a_clients_routes_are_listed_first_route_first_for_the_gateway() -> None:
    text = MINIMAL + '[limits]\ndaily_cap_usd = 0.5\nroutes = ["openrouter", "gemini"]\n'
    values = hosting.parse(text, "alpine")
    assert values["ROUTES"] == "openrouter,gemini"
    assert values["DAILY_CAP_USD"] == "0.5"


def test_a_bad_client_name_and_missing_admin_are_refused() -> None:
    with pytest.raises(hosting.HostingError, match="client name"):
        hosting.parse(MINIMAL, "Alpine!")
    with pytest.raises(hosting.HostingError, match="admin_email"):
        hosting.parse(MINIMAL.replace("admin@alpine.example.com", "nobody"), "alpine")


def test_the_command_line_prints_quoted_variables_and_exits_1_on_a_bad_file(tmp_path: Path) -> None:
    good = tmp_path / "hosting.toml"
    good.write_text(MINIMAL.replace("Alpine Hiking Club", "Rosa's Club"), encoding="utf-8")
    run = _run([sys.executable, "-I", str(SCRIPT), "env", str(good), "alpine"])
    assert run.returncode == 0
    assert "ACCOUNT_NAME='Rosa'\"'\"'s Club'" in run.stdout.splitlines()
    bad = tmp_path / "bad.toml"
    bad.write_text("[tab\n", encoding="utf-8")
    run = _run([sys.executable, "-I", str(SCRIPT), "env", str(bad), "alpine"])
    assert run.returncode == 1
    assert "not valid TOML" in run.stderr
