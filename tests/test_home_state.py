"""What Home says: the six setup steps and Needs you, from the console's own views.

Intent (INC-211, part of INC-195's plan): a new client shows 0 of 6 done and Needs you is empty;
each step ticks only from real state; Needs you lists only what an administrator can act on, and a
source that could not be read only where sync results reach the service. The rules are the
console's own script, run under Node with views the real service and ``knowledge_view`` produce.
Milo's pictures are served as images with a transparent background.
"""

from __future__ import annotations

import json
import shutil
import struct
import subprocess
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from inbox_core.chatwoot.console import knowledge_view
from inbox_core.chatwoot.service import create_app
from inbox_core.config import KnowledgeSource
from inbox_core.examples.demo import EXAMPLE_DIR
from tests.chatwoot.conftest import build_stack
from tests.chatwoot.fake import ADMIN_TOKEN

STATIC = Path(__file__).parent.parent / "src" / "inbox_core" / "chatwoot" / "static"
NOW = datetime(2027, 1, 4, 12, 0, tzinfo=UTC)

NODE = shutil.which("node") or "node"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


def home(views: dict[str, Any]) -> dict[str, Any]:
    """The script's answer for these views, as the browser would compute it."""
    script = (
        "const s = require(process.argv[1]);"
        "let raw = '';"
        "process.stdin.on('data', (c) => { raw += c; });"
        "process.stdin.on('end', () => {"
        "  console.log(JSON.stringify(s.compute(JSON.parse(raw))));"
        "});"
    )
    out = subprocess.run(  # noqa: S603 - fixed arguments; the views go in on stdin
        [NODE, "-e", script, str(STATIC / "home-state.js")],
        input=json.dumps({"now": NOW.timestamp() * 1000, **views}),
        capture_output=True,
        text=True,
        check=True,
    )
    result: dict[str, Any] = json.loads(out.stdout)
    return result


def fresh_client_views(tmp_path: Path) -> dict[str, Any]:
    """Every view of a client told nothing: no assistant name, topic answered or inbox on."""
    config = tmp_path / "client.toml"
    text = (EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8")
    config.write_text(text.replace("auto_answer = true\n", ""), encoding="utf-8")
    stack = build_stack(
        tmp_path,
        mode="off",
        env={"INBOX_CORE_CONFIG": str(config)},
        chatwoot_origin="http://localhost:3910",
        public_origin="http://testserver",
    )
    client = TestClient(create_app(stack.parts.service))
    signed = client.post(
        "/tab/session",
        json={"chatwoot_token": ADMIN_TOKEN},
        headers={"Origin": "http://testserver"},
    )
    headers = {
        "Authorization": f"Bearer {signed.json()['session_token']}",
        "Origin": "http://testserver",
    }

    def read(path: str) -> Any:
        return client.get(f"/tab/assistant/{path}", headers=headers).json()

    settings = read("settings")
    views = {
        "settings": settings["settings"],
        "cases": settings["golden_cases"],
        "identity": read("identity"),
        "voice": read("responses")["voice"],
        "knowledge": read("knowledge"),
        "tests": read("settings/tests"),
        "suggestions": read("suggestions?status=waiting"),
        "overview": read("overview"),
        "models": read("models"),
    }
    stack.parts.store.close()
    return views


@needs_node
def test_a_new_client_shows_nothing_done_and_nothing_that_needs_an_administrator(
    tmp_path: Path,
) -> None:
    result = home(fresh_client_views(tmp_path))
    assert result["done"] == 0
    assert [s["done"] for s in result["steps"]] == [False] * 6
    assert [s["title"] for s in result["steps"]] == [
        "Say who you are",
        "Add what it should know",
        "Choose how it speaks",
        "Decide who answers what",
        "Try it on real questions",
        "Go live in one channel",
    ]
    assert [s["page"] for s in result["steps"]] == [
        "assistant",
        "knowledge",
        "assistant",
        "who",
        "test",
        "channels",
    ]
    assert result["needs"] == []
    assert [s["fact"] for s in result["steps"]] == [
        "Your assistant has no name yet",
        "No sources yet",
        "Plain default voice",
        "No topic is answered by the assistant",
        "No tests yet",
        "Every inbox is off",
    ]


@needs_node
def test_go_live_does_not_count_an_inbox_whose_assistant_is_switched_off(tmp_path: Path) -> None:
    """Channels' Assistant switch detaches the bot and leaves the saved mode (INC-251 review)."""
    views = fresh_client_views(tmp_path)
    inbox = views["overview"]["inboxes"][0]
    inbox["mode"] = "auto"
    on = {"available": True, "inboxes": [{"id": inbox["inbox_id"], "name": "x", "on": True}]}
    off = {"available": True, "inboxes": [{"id": inbox["inbox_id"], "name": "x", "on": False}]}
    assert home({**views, "chatwoot": on})["steps"][5]["done"] is True
    detached = home({**views, "chatwoot": off})["steps"][5]
    assert detached["done"] is False
    assert detached["fact"] == "Every inbox is off"
    # No step broker (the demo bundle or a single-client host) or a failed read: the mode alone decides.
    assert home({**views, "chatwoot": {"available": False, "inboxes": []}})["steps"][5]["done"]
    assert home(views)["steps"][5]["done"] is True


@needs_node
def test_each_step_ticks_from_its_own_state_and_no_other(tmp_path: Path) -> None:
    views = fresh_client_views(tmp_path)
    views["identity"] = {**views["identity"], "name": "Mabel"}
    assert [s["done"] for s in home(views)["steps"]] == [True] + [False] * 5

    views["knowledge"] = {**views["knowledge"], "sources": [{"id": "site", "provides": "a site"}]}
    assert [s["done"] for s in home(views)["steps"]] == [True, True] + [False] * 4

    views["voice"] = {"enabled": True, "styles": [{"language": "", "tone": "Plain and kind"}]}
    views["settings"]["triage"]["categories"][0]["auto_answer"] = True
    views["tests"] = {"last_run": {"check": {"cases": [{"ok": True}] * 3, "answer_checks": []}}}
    views["overview"]["inboxes"][0]["mode"] = "draft"
    steps = home(views)["steps"]
    assert [s["done"] for s in steps] == [True, True, True, True, True, False]
    assert steps[5]["fact"] == "Drafting only, nothing is answered yet"
    assert steps[3]["fact"] == "The assistant answers 1 of 9 topics"
    assert steps[4]["fact"] == "3 tests, all as expected"

    views["overview"]["inboxes"][0]["mode"] = "auto"
    result = home(views)
    assert result["done"] == 6
    assert result["steps"][5]["fact"].startswith("Answering in Inbox 1")


@needs_node
def test_a_view_that_could_not_be_read_ticks_nothing_and_lists_nothing(tmp_path: Path) -> None:
    views = fresh_client_views(tmp_path)
    for name in ("identity", "voice", "knowledge", "tests", "suggestions", "overview", "models"):
        views[name] = None
    views["settings"] = None
    result = home(views)
    assert result["done"] == 0
    assert result["needs"] == []
    assert {s["fact"] for s in result["steps"]} == {"Could not be read just now"}


def status_file(tmp_path: Path, result: str, token: str = "") -> Path:
    path = tmp_path / "status.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "at": "2027-01-03T09:00:00+00:00",
                "result": result,
                "detail": "",
                "sources": [{"id": "site", "left_out": 0, "entries": 4, "refused": 0}],
                "token_expires": {"site": token} if token else {},
            }
        ),
        encoding="utf-8",
    )
    return path


def knowledge_with(path: Path | None) -> dict[str, Any]:
    source = KnowledgeSource(id="site", type="website", url="https://www.example.org")
    return knowledge_view([source], path, None, now=NOW)


@needs_node
def test_a_source_that_could_not_be_read_is_listed_only_where_sync_results_reach_the_service(
    tmp_path: Path,
) -> None:
    views = fresh_client_views(tmp_path)
    views["knowledge"] = knowledge_with(status_file(tmp_path, "failed"))
    needs = home(views)["needs"]
    assert [(n["page"], n["text"]) for n in needs] == [("knowledge", "A source could not be read")]

    views["knowledge"] = knowledge_with(None)
    assert views["knowledge"]["status_kept"] is False
    assert home(views)["needs"] == []

    # Even a row that says it failed is left out when no sync result was kept for it.
    views["knowledge"] = {
        **views["knowledge"],
        "sources": knowledge_with(status_file(tmp_path, "failed"))["sources"],
    }
    assert views["knowledge"]["status_kept"] is False
    assert home(views)["needs"] == []

    views["knowledge"] = knowledge_with(status_file(tmp_path, "ok"))
    assert home(views)["needs"] == []


@needs_node
@pytest.mark.parametrize(
    ("token", "text"),
    [
        ("2027-01-20", "expires 20 Jan 2027"),
        ("2027-01-01", "expired 1 Jan 2027"),
    ],
)
def test_a_source_token_close_to_expiry_or_past_it_is_listed(
    tmp_path: Path, token: str, text: str
) -> None:
    views = fresh_client_views(tmp_path)
    views["knowledge"] = knowledge_with(status_file(tmp_path, "ok", token))
    (need,) = home(views)["needs"]
    assert need["page"] == "knowledge"
    assert need["text"].endswith(text)

    views["knowledge"] = knowledge_with(status_file(tmp_path, "ok", "2028-06-01"))
    assert home(views)["needs"] == []


@needs_node
def test_a_failing_test_and_a_waiting_suggestion_are_listed_each_opening_its_page(
    tmp_path: Path,
) -> None:
    views = fresh_client_views(tmp_path)
    views["tests"] = {
        "last_run": {
            "check": {
                "cases": [{"ok": True}, {"ok": False}, {"ok": False}],
                "answer_checks": [{"status": "failed"}, {"status": "skipped"}],
            }
        }
    }
    views["suggestions"] = {"suggestions": [{"id": 1}, {"id": 2}], "can_approve": True}
    assert [(n["page"], n["text"]) for n in home(views)["needs"]] == [
        ("knowledge", "2 suggested answers waiting for you"),
        ("test", "3 tests failed in the last run"),
    ]


@needs_node
def test_a_model_allowance_ending_within_thirty_days_is_listed(tmp_path: Path) -> None:
    views = fresh_client_views(tmp_path)
    route = {"route": "billed", "needs_key": True, "present": True}
    views["models"] = {
        "routes": [
            {**route, "expires": "2027-01-18"},
            {**route, "route": "later", "expires": "2027-06-01"},
            {**route, "route": "unsure", "expires": "someday"},
            {**route, "route": "none", "expires": ""},
        ]
    }
    assert [(n["page"], n["text"]) for n in home(views)["needs"]] == [
        ("models", "The allowance for the billed model ends 18 Jan 2027")
    ]


MILO = ("face", "wave", "clipboard", "thinking")


def png_pixels(data: bytes) -> tuple[int, int, int, list[bytes]]:
    """Width, height, colour type and the rows of an 8-bit RGBA PNG, unfiltered."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, width, height, colour = 8, b"", 0, 0, 0
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind = data[pos + 4 : pos + 8]
        body = data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
            assert depth == 8
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    assert colour == 6, "a transparent picture needs an alpha channel"
    raw = zlib.decompress(idat)
    stride, rows, previous = width * 4, [], bytes(width * 4)
    at = 0
    for _ in range(height):
        filt, line = raw[at], bytearray(raw[at + 1 : at + 1 + stride])
        at += 1 + stride
        for i in range(stride):
            a = line[i - 4] if i >= 4 else 0
            b, c = previous[i], (previous[i - 4] if i >= 4 else 0)
            if filt == 1:
                line[i] = (line[i] + a) & 255
            elif filt == 2:
                line[i] = (line[i] + b) & 255
            elif filt == 3:
                line[i] = (line[i] + ((a + b) >> 1)) & 255
            elif filt == 4:
                p = a + b - c
                best = min((abs(p - a), a), (abs(p - b), b), (abs(p - c), c))[1]
                line[i] = (line[i] + best) & 255
        previous = bytes(line)
        rows.append(previous)
    return width, height, colour, rows


def test_milo_ships_four_poses_as_images_with_a_transparent_background(tmp_path: Path) -> None:
    stack = build_stack(
        tmp_path, chatwoot_origin="http://localhost:3910", public_origin="http://testserver"
    )
    client = TestClient(create_app(stack.parts.service))
    for pose in MILO:
        reply = client.get(f"/tab/assets/milo-{pose}.png")
        assert reply.status_code == 200
        assert reply.headers["content-type"] == "image/png"
        width, height, _, rows = png_pixels(reply.content)
        assert 100 <= width <= 400
        assert 80 <= height <= 400
        corners = [rows[0][3], rows[0][-1], rows[-1][3], rows[-1][-1]]
        assert corners.count(0) >= 3, f"{pose}: the corners are not transparent"
        assert any(px != 0 for px in rows[height // 2][3::4]), f"{pose}: nothing is drawn"
    # Only the poses the page uses ship; another name, such as a channel logo, is not served.
    assert client.get("/tab/assets/milo-cheer.png").status_code == 422
    assert sorted(p.name for p in STATIC.glob("*.png")) == sorted(f"milo-{p}.png" for p in MILO)
    stack.parts.store.close()


@needs_node
def test_a_sign_off_alone_is_not_a_tone(tmp_path: Path) -> None:
    views = fresh_client_views(tmp_path)
    views["voice"] = {"enabled": True, "styles": [{"language": "", "sign_off": "Thanks, Mabel"}]}
    assert home(views)["steps"][2]["done"] is False
    views["voice"] = {"enabled": True, "styles": [{"language": "", "warmth": "warm"}]}
    assert home(views)["steps"][2]["done"] is True


@needs_node
def test_a_run_of_an_unpublished_draft_ticks_the_step_and_says_so(tmp_path: Path) -> None:
    views = fresh_client_views(tmp_path)
    run = {"check": {"cases": [{"ok": True}, {"ok": False}], "answer_checks": []}}
    views["tests"] = {"digest": "running", "last_run": {**run, "digest": "draft"}}
    result = home(views)
    assert result["steps"][4]["done"] is True
    assert result["steps"][4]["fact"] == "2 tests, 1 failed (not a run of the version running now)"
    assert [n["text"] for n in result["needs"]] == [
        "1 test failed in the last run, not of the version running now"
    ]

    views["tests"] = {"digest": "running", "last_run": {**run, "digest": "running"}}
    result = home(views)
    assert result["steps"][4]["fact"] == "2 tests, 1 failed"
    assert [n["text"] for n in result["needs"]] == ["1 test failed in the last run"]


@needs_node
def test_a_source_is_named_as_knowledge_names_it_and_dates_read_as_there(tmp_path: Path) -> None:
    views = fresh_client_views(tmp_path)
    views["settings"]["knowledge"] = {
        "sources": [
            {"id": "site", "type": "website", "url": "https://www.example.org"},
            {"id": "other", "type": "website", "url": "https://www.example.net"},
        ]
    }
    source = KnowledgeSource(id="site", type="website", url="https://www.example.org")
    views["knowledge"] = knowledge_view(
        [source], status_file(tmp_path, "failed", "2027-01-08"), None, now=NOW
    )
    assert [n["text"] for n in home(views)["needs"]] == [
        "Website · https://www.example.org could not be read",
        "The access token for Website · https://www.example.org expires 8 Jan 2027",
    ]
