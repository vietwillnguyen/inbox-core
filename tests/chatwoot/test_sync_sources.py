"""The service gives the nightly sync the running version's knowledge sources.

Intent: a source saved in the console is the one the nightly sync reads, so the
service answers the sync's read key with the running settings version's source
list and nothing else, and says on the Knowledge and Models pages what the sync
will do and which model it uses for Instagram posts.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from inbox_core.config import read_config_mapping
from inbox_core.knowledge import load_markdown_knowledge
from inbox_core.knowledge.cli import run_sync
from inbox_core.knowledge.remote import SourcesUnavailableError
from tests.chatwoot.conftest import PUBLIC_ORIGIN, Stack
from tests.chatwoot.test_console import admin, console_stack, get
from tests.chatwoot.test_live_settings import publish

KEY = "sync-read-key-" + "r" * 30
PATH = "/sync/knowledge-sources"
HEADERS = {"Authorization": f"Bearer {KEY}"}


def keyed(tmp_path: Path) -> Stack:
    return console_stack(tmp_path, sync_read_key=KEY)


def test_a_service_with_no_read_key_offers_no_list(tmp_path: Path) -> None:
    stack = console_stack(tmp_path)
    assert stack.client.get(PATH, headers=HEADERS).status_code == 404
    view = get(stack, "/tab/assistant/knowledge", admin(stack)).json()
    assert view["sync_reads_console"] is False


def test_only_the_read_key_opens_the_list(tmp_path: Path) -> None:
    stack = keyed(tmp_path)
    assert stack.client.get(PATH).status_code == 401
    assert stack.client.get(PATH, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert stack.client.get(PATH, headers={"Authorization": f"Basic {KEY}"}).status_code == 401
    # An administrator's tab session is not the sync's key.
    session = {"Authorization": f"Bearer {admin(stack)}"}
    assert stack.client.get(PATH, headers=session).status_code == 401
    assert get(stack, "/tab/assistant/knowledge", admin(stack)).json()["sync_reads_console"] is True


def test_the_list_is_the_running_versions_sources_and_nothing_else(tmp_path: Path) -> None:
    stack = keyed(tmp_path)
    body = stack.client.get(PATH, headers=HEADERS).json()
    assert body["version"] == 1
    assert [(s["id"], s["type"]) for s in body["sources"]] == [
        ("site", "website"),
        ("drive-guides", "google_drive"),
        ("posts", "instagram"),
    ]
    assert set(body) == {"version", "sources"}


def test_a_source_published_in_the_console_is_in_the_list_the_sync_reads(tmp_path: Path) -> None:
    stack = keyed(tmp_path)
    mapping: dict[str, Any] = copy.deepcopy(dict(read_config_mapping(tmp_path / "client.toml")))
    mapping["knowledge"]["sources"] = [
        {"id": "handbook", "type": "markdown", "path": "knowledge/handbook.md"},
        {"id": "posts", "type": "instagram", "account_id": "17841400000000000", "model": "m/one"},
    ]
    saved = publish(stack, mapping, 1, "a handbook")
    assert saved.status_code == 200, saved.text
    body = stack.client.get(PATH, headers=HEADERS).json()
    assert body["version"] == 2
    assert [s["id"] for s in body["sources"]] == ["handbook", "posts"]
    assert body["sources"][1]["model"] == "m/one"


def test_the_nightly_sync_fetches_a_source_that_only_the_console_has(tmp_path: Path) -> None:
    """The console's list and the file disagree; the sync follows the console."""
    stack = keyed(tmp_path)
    (tmp_path / "knowledge").mkdir()
    (tmp_path / "knowledge" / "handbook.md").write_text(
        "## HB-01 Opening hours\nThe library opens at nine.\n", encoding="utf-8"
    )
    mapping: dict[str, Any] = copy.deepcopy(dict(read_config_mapping(tmp_path / "client.toml")))
    mapping["knowledge"]["sources"] = [
        {"id": "handbook", "type": "markdown", "path": "knowledge/handbook.md"}
    ]
    assert publish(stack, mapping, 1).status_code == 200
    out = tmp_path / "knowledge.md"
    # The service itself stands in for the network: the sync's client is the test client.
    outcome = run_sync(
        tmp_path / "client.toml",
        out,
        client=stack.client,  # type: ignore[arg-type]  # the service stands in for the network
        sources_url=PUBLIC_ORIGIN + PATH,
        sources_key=KEY,
    )
    assert outcome.sources_version == 2
    assert [entry.id for entry in load_markdown_knowledge(out)] == ["HB-01"]


def test_the_sync_fails_against_a_service_that_refuses_its_key(tmp_path: Path) -> None:
    stack = keyed(tmp_path)
    with pytest.raises(SourcesUnavailableError, match="refused the read key"):
        run_sync(
            tmp_path / "client.toml",
            tmp_path / "knowledge.md",
            client=stack.client,  # type: ignore[arg-type]  # the service stands in for the network
            sources_url=PUBLIC_ORIGIN + PATH,
            sources_key="wrong",
        )
    assert not (tmp_path / "knowledge.md").exists()


def test_models_lists_the_model_that_reads_instagram_posts(tmp_path: Path) -> None:
    stack = keyed(tmp_path)
    mapping: dict[str, Any] = copy.deepcopy(dict(read_config_mapping(tmp_path / "client.toml")))
    mapping["knowledge"]["sources"] = [
        {"id": "posts", "type": "instagram", "account_id": "17841400000000000", "model": "m/one"},
        {"id": "site", "type": "website", "url": "https://www.example.org"},
    ]
    assert publish(stack, mapping, 1).status_code == 200
    jobs = get(stack, "/tab/assistant/models", admin(stack)).json()["jobs"]
    assert [(j["source"], j["model"]) for j in jobs] == [("posts", "m/one")]
    assert "sync's own key" in jobs[0]["where"]
