"""The console in the inbox-core tab: why this reply, the administrators' views, adding a source.

Intent: "This conversation" shows why a reply was made, from the audit record;
Overview and Knowledge are for Chatwoot administrators only;
"Add a source by link" lands as a request for a reviewed change;
and no view shows message text a person did not open.
"""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import pytest

from inbox_core.chatwoot.console import jsonl_audit_reader, memory_audit_reader, why_view
from inbox_core.examples.demo import EXAMPLE_DIR
from inbox_core.notify import RecordingTransport
from inbox_core.pipeline import HISTORY_UNAVAILABLE, AuditRecord
from tests.chatwoot.conftest import PUBLIC_ORIGIN, Stack, build_stack
from tests.chatwoot.fake import ADMIN_TOKEN, AGENT_TOKEN, OTHER_AGENT_TOKEN
from tests.chatwoot.test_tab import (
    QUESTION,
    bearer,
    first_draft,
    held,
    send,
    session_of,
    sign_in,
)

SOURCES = """

[knowledge]

[[knowledge.sources]]
id = "site"
type = "website"
url = "https://www.example.org"

[[knowledge.sources]]
id = "drive-guides"
type = "google_drive"
folder = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz"

[[knowledge.sources]]
id = "posts"
type = "instagram"
account_id = "17841400000000000"
"""

STATUS = {
    "version": 1,
    "at": "2026-12-19T10:30:00+00:00",
    "result": "gate_refused",
    "detail": "",
    "sources": [
        {"id": "site", "type": "website", "read": 12, "entries": 9, "left_out": 2, "refused": 0},
        {
            "id": "drive-guides",
            "type": "google_drive",
            "read": 3,
            "entries": 5,
            "left_out": 0,
            "refused": 2,
        },
    ],
    "token_expires": {"posts": "2027-03-15"},
}


def guarded_record() -> AuditRecord:
    """An audit record for a message a guard dropped, with no history read."""
    return AuditRecord(
        at="2026-12-19T10:00:00",
        channel="chatwoot",
        thread_key="20",
        message_id="m1",
        conversation_id=1,
        category="",
        tier="",
        confidence=None,
        classifier="",
        decision="dropped",
        reason="automated sender",
        handler="",
        mode="auto",
        delivery="none",
        held_because="",
        sources=(),
        guard="auto_submitted",
        tags=(),
    )


def console_stack(tmp_path: Path, env_extra: dict[str, str] | None = None, **kwargs: Any) -> Stack:
    config = tmp_path / "client.toml"
    config.write_text((EXAMPLE_DIR / "client.toml").read_text(encoding="utf-8") + SOURCES)
    env = {
        "INBOX_CORE_CONFIG": str(config),
        "INBOX_CORE_KNOWLEDGE_STATUS": str(tmp_path / "status.json"),
        "INBOX_CORE_SOURCE_REQUESTS": str(tmp_path / "requests.jsonl"),
        **(env_extra or {}),
    }
    return build_stack(tmp_path, env=env, **kwargs)


def get(stack: Stack, path: str, session: str) -> Any:
    return stack.client.get(path, headers=bearer(session))


def admin(stack: Stack) -> str:
    return session_of(stack, ADMIN_TOKEN)


def request_source(stack: Stack, session: str, link: str, *, origin: str = PUBLIC_ORIGIN) -> Any:
    return stack.client.post(
        "/tab/assistant/knowledge/requests",
        json={"link": link},
        headers={"Authorization": f"Bearer {session}", "Origin": origin},
    )


class TestWhyThisReply:
    def test_a_held_draft_is_explained_step_by_step(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="draft")
        held(stack)
        response = get(stack, "/tab/conversations/20/why", session_of(stack))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["kept"] is True
        (message,) = body["messages"]
        steps = {step["key"]: step for step in message["steps"]}
        assert list(steps) == [
            "guard",
            "triage",
            "tier",
            "history",
            "knowledge",
            "checks",
            "delivery",
            "cost",
        ]
        assert steps["guard"]["result"] == "No guard stopped it."
        assert steps["triage"]["result"] == "The model reported faq at 75%."
        assert steps["triage"]["decided_by"] == "model"
        assert steps["tier"]["result"].startswith("auto answer, from the client's table.")
        assert steps["tier"]["decided_by"] == "code"
        items = steps["knowledge"]["items"]
        assert (items[0]["id"], items[0]["title"], items[0]["used"]) == (
            "TL-01",
            "Opening hours",
            True,
        )
        assert all(isinstance(item["score"], float) for item in items)
        assert [item["used"] for item in items[1:]] == [False] * (len(items) - 1)
        assert steps["delivery"]["result"] == (
            "Held for a person to review. "
            "Delivery mode: draft, the runtime setting for every channel."
        )
        assert {"label": "Held because", "value": "draft mode"} in steps["delivery"]["items"]
        assert steps["history"]["result"] == "No earlier messages were read for this message."
        assert steps["cost"]["result"] == "Not recorded for this message."

    def test_an_answer_sent_on_its_own_says_so(self, stack: Stack) -> None:
        stack.visitor_says(21, 410, QUESTION)
        steps = get(stack, "/tab/conversations/21/why", session_of(stack)).json()["messages"][0][
            "steps"
        ]
        assert steps[-2]["result"].startswith("Sent to the visitor. Delivery mode: auto")

    def test_no_message_text_is_in_the_response(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="draft")
        held(stack)
        session = session_of(stack)
        draft = first_draft(stack, session)
        text = get(stack, "/tab/conversations/20/why", session).text
        assert QUESTION not in text
        assert draft["text"] not in text

    def test_only_an_agent_who_can_see_the_conversation_is_answered(self, stack: Stack) -> None:
        stack.visitor_says(22, 420, QUESTION)
        other = session_of(stack, OTHER_AGENT_TOKEN)
        assert get(stack, "/tab/conversations/22/why", other).status_code == 403
        assert stack.client.get("/tab/conversations/22/why").status_code == 401

    def test_only_the_asked_conversations_messages_are_explained(self, stack: Stack) -> None:
        stack.visitor_says(30, 500, QUESTION)
        stack.visitor_says(31, 501, "I need to speak to a person about a damaged order")
        session = session_of(stack, ADMIN_TOKEN)
        for conversation, decision in ((30, "answered"), (31, "handed off")):
            messages = get(stack, f"/tab/conversations/{conversation}/why", session).json()[
                "messages"
            ]
            assert [m["decision"] for m in messages] == [decision]

    def test_a_service_that_keeps_no_audit_record_says_so(self) -> None:
        assert why_view(None, channel="chatwoot", thread_key="20", titles={}) == {
            "kept": False,
            "messages": [],
        }

    def test_a_message_a_guard_stopped_shows_the_guard_and_nothing_after_it(self) -> None:
        view = why_view(
            memory_audit_reader(lambda: [guarded_record()]),
            channel="chatwoot",
            thread_key="20",
            titles={},
        )
        steps = {s["key"]: s for s in view["messages"][0]["steps"]}
        assert steps["guard"]["result"] == "Stopped by the auto submitted guard."
        assert steps["triage"]["result"] == "Not triaged."
        assert steps["tier"]["result"] == "Not reached."
        assert steps["delivery"]["result"] == "Nothing was sent. Delivery mode: auto."

    @pytest.mark.parametrize(
        ("changes", "expected"),
        [
            (
                {"history_turns": 3, "history_answers": 1},
                "Read 3 earlier messages, including 1 answer from the assistant.",
            ),
            (
                {"history_turns": 1},
                "Read 1 earlier message, none of them an answer from the assistant.",
            ),
            (
                {"history_turns": 5, "history_answers": 2},
                "Read 5 earlier messages, including 2 answers from the assistant.",
            ),
            ({}, "No earlier messages were read for this message."),
            (
                {"tags": (HISTORY_UNAVAILABLE,)},
                "The conversation so far could not be read, so a person was asked.",
            ),
        ],
    )
    def test_the_history_step_says_what_the_pipeline_read(
        self, changes: dict[str, Any], expected: str
    ) -> None:
        record = replace(guarded_record(), **changes)
        view = why_view(
            memory_audit_reader(lambda: [record]), channel="chatwoot", thread_key="20", titles={}
        )
        steps = {s["key"]: s for s in view["messages"][0]["steps"]}
        assert steps["history"]["result"] == expected

    def test_a_record_written_before_history_existed_says_so(self, tmp_path: Path) -> None:
        path = tmp_path / "audit.jsonl"
        line = {"at": "2026-12-19T10:00:00", "channel": "chatwoot", "thread_key": "20"}
        path.write_text(json.dumps(line) + "\n")
        view = why_view(jsonl_audit_reader(path), channel="chatwoot", thread_key="20", titles={})
        steps = {s["key"]: s for s in view["messages"][0]["steps"]}
        assert steps["history"]["result"] == "Not recorded for this message."

    @pytest.mark.parametrize(
        ("changes", "triage", "tier"),
        [
            (
                {"classifier": "example-keywords", "category": "faq", "confidence": 0.75},
                "The model reported faq at 75%.",
                "auto answer, from the client's table. The model cannot choose it.",
            ),
            (
                {"classifier": "", "category": "other", "confidence": 0.0},
                "Not triaged.",
                "auto answer, fixed in code. No model decided it.",
            ),
            (
                {"classifier": "identity", "category": "identity", "confidence": 1.0},
                "Not triaged.",
                "auto answer, fixed in code. No model decided it.",
            ),
            (
                {"classifier": "unavailable", "category": "other", "confidence": 0.0},
                "The model could not be reached.",
                "auto answer, fixed in code. No model decided it.",
            ),
            (
                {
                    "classifier": "example-keywords",
                    "category": "other",
                    "confidence": 0.0,
                    "tags": (HISTORY_UNAVAILABLE,),
                },
                "Not triaged.",
                "auto answer, fixed in code. No model decided it.",
            ),
        ],
    )
    def test_triage_and_tier_name_a_model_only_when_one_decided(
        self, changes: dict[str, Any], triage: str, tier: str
    ) -> None:
        record = replace(guarded_record(), tier="auto_answer", **changes)
        view = why_view(
            memory_audit_reader(lambda: [record]), channel="chatwoot", thread_key="20", titles={}
        )
        steps = {s["key"]: s for s in view["messages"][0]["steps"]}
        assert steps["triage"]["result"] == triage
        assert steps["tier"]["result"] == tier


class TestReadingTheAuditFile:
    LINE: ClassVar[dict[str, Any]] = {
        "at": "2026-12-19T10:00:00",
        "channel": "chatwoot",
        "thread_key": "20",
        "decision": "answered",
        "category": "faq",
        "confidence": 0.9,
        "retrieved": [{"id": "KB-1", "score": 2.5, "used": True, "text": "leaked entry text"}],
        "message_text": "a visitor's own words",
    }

    def test_only_the_fields_it_reads_come_through(self, tmp_path: Path) -> None:
        path = tmp_path / "audit.jsonl"
        path.write_text(json.dumps(self.LINE) + "\nnot json\n[1]\n")
        (record,) = jsonl_audit_reader(path)() or []
        assert record["retrieved"] == [{"id": "KB-1", "score": 2.5, "used": True}]
        assert "message_text" not in record
        assert "leaked entry text" not in json.dumps(record)

    def test_a_missing_file_is_not_an_error(self, tmp_path: Path) -> None:
        assert jsonl_audit_reader(tmp_path / "none.jsonl")() is None

    def test_a_long_file_is_read_from_its_end_without_its_cut_first_line(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "audit.jsonl"
        old = {**self.LINE, "thread_key": "old"}
        path.write_text(json.dumps(old) + "\n" + json.dumps(self.LINE) + "\n")
        newest = len(json.dumps(self.LINE)) + 5
        found = jsonl_audit_reader(path, limit=newest)() or []
        assert [r["thread_key"] for r in found] == ["20"]


class TestTheAdministratorsViews:
    def test_overview_shows_channels_and_the_last_seven_days(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="draft")
        held(stack)
        held(stack, conversation_id=21, message_id=401)
        session = session_of(stack)
        draft = first_draft(stack, session)
        assert send(stack, session, draft).status_code == 200
        stack.visitor_says(22, 402, "I need to speak to a person about a damaged order")
        body = get(stack, "/tab/assistant/overview", admin(stack)).json()
        assert body["inboxes"] == [
            {
                "inbox_id": 1,
                "name": "Inbox 1",
                "channel": "Website chat",
                "mode": "draft",
                "origin": "the runtime setting for every channel",
            },
            {
                "inbox_id": 2,
                "name": "Inbox 2",
                "channel": "Website chat",
                "mode": "draft",
                "origin": "the runtime setting for every channel",
            },
        ]
        assert body["audit_kept"] is True
        week = body["week"]
        assert week["messages"] == 3
        assert week["held"] == 2
        assert week["handed_off"] == 1
        assert week["handed_off_reached"] == 1
        assert week["drafts_sent_as_written"] == 1
        assert week["drafts_sent_edited"] == 0
        assert week["answered"] == 0

    def test_an_inboxs_own_mode_shows_beside_its_channels(self, tmp_path: Path) -> None:
        stack = build_stack(
            tmp_path,
            env={"INBOX_CORE_MODE_CHANNELS": "email=off", "INBOX_CORE_MODE_INBOXES": "2=auto"},
            mode="draft",
        )
        stack.chatwoot.conversation(40, inbox=1, channel="Channel::Email")
        stack.chatwoot.conversation(41, inbox=2, channel="Channel::FacebookPage")
        body = get(stack, "/tab/assistant/overview", admin(stack)).json()
        rows = {r["inbox_id"]: r for r in body["inboxes"]}
        assert (rows[1]["channel"], rows[1]["mode"]) == ("Email", "off")
        assert rows[1]["origin"] == "the runtime setting for email"
        assert (rows[2]["channel"], rows[2]["mode"]) == ("Messenger", "auto")
        assert rows[2]["origin"] == "the runtime setting for inbox 2"

    def test_messages_older_than_seven_days_are_not_counted(self, tmp_path: Path) -> None:
        stack = build_stack(tmp_path, mode="auto")
        stack.visitor_says(23, 430, QUESTION)
        stack.clock.offset = 8 * 86400
        body = get(stack, "/tab/assistant/overview", session_of(stack, ADMIN_TOKEN)).json()
        assert body["week"]["messages"] == 0

    def test_knowledge_shows_each_source_with_its_last_sync(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path)
        (tmp_path / "status.json").write_text(json.dumps(STATUS))
        body = get(stack, "/tab/assistant/knowledge", admin(stack)).json()
        assert body["status_kept"] is True
        rows = {row["id"]: row for row in body["sources"]}
        assert rows["site"]["provides"] == "Pages listed in the sitemap of www.example.org"
        assert rows["site"]["last_sync"] == "2026-12-19T10:30:00+00:00"
        assert (rows["site"]["entries"], rows["site"]["refused"]) == (9, 0)
        assert rows["site"]["result"] == "held_back"
        assert rows["drive-guides"]["provides"] == "Google Docs in a link-shared Drive folder"
        assert rows["drive-guides"]["refused"] == 2
        assert rows["drive-guides"]["result"] == "gate_refused"
        assert rows["posts"]["result"] == "never_synced"
        assert rows["posts"]["entries"] is None
        assert rows["posts"]["token_expires"] == "2027-03-15"

    @pytest.mark.parametrize(
        ("expires", "state"), [("2020-01-01", "expired"), ("2099-01-01", "ok")]
    )
    def test_a_token_that_has_expired_is_marked(
        self, tmp_path: Path, expires: str, state: str
    ) -> None:
        stack = console_stack(tmp_path)
        status = {**STATUS, "token_expires": {"posts": expires}}
        (tmp_path / "status.json").write_text(json.dumps(status))
        rows = get(stack, "/tab/assistant/knowledge", admin(stack)).json()["sources"]
        assert {r["id"]: r["token_state"] for r in rows}["posts"] == state

    def test_a_token_expiring_within_a_month_is_marked_soon(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path)
        soon = (datetime.now(UTC) + timedelta(days=10)).date().isoformat()
        (tmp_path / "status.json").write_text(
            json.dumps({**STATUS, "token_expires": {"posts": soon}})
        )
        rows = get(stack, "/tab/assistant/knowledge", admin(stack)).json()["sources"]
        assert {r["id"]: r["token_state"] for r in rows}["posts"] == "soon"

    @pytest.mark.parametrize("content", [None, "not json", '{"version": 2}', "[]"])
    def test_a_missing_or_unreadable_status_says_no_sync_is_known(
        self, tmp_path: Path, content: str | None
    ) -> None:
        stack = console_stack(tmp_path)
        if content is not None:
            (tmp_path / "status.json").write_text(content)
        body = get(stack, "/tab/assistant/knowledge", admin(stack)).json()
        assert body["status_kept"] is False
        assert {row["result"] for row in body["sources"]} == {"never_synced"}

    def test_a_failed_sync_says_why_and_keeps_the_last_counts(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path)
        failed = {
            **STATUS,
            "result": "failed",
            "detail": "source 'site': the sitemap answered HTTP 404",
        }
        (tmp_path / "status.json").write_text(json.dumps(failed))
        body = get(stack, "/tab/assistant/knowledge", admin(stack)).json()
        assert body["detail"] == "source 'site': the sitemap answered HTTP 404"
        assert {r["id"]: r["entries"] for r in body["sources"]}["site"] == 9

    def test_an_ordinary_agent_is_refused_every_assistant_view(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path)
        agent = session_of(stack, AGENT_TOKEN)
        assert sign_in(stack, AGENT_TOKEN).json()["administrator"] is False
        for path in ("/tab/assistant/overview", "/tab/assistant/knowledge"):
            assert get(stack, path, agent).status_code == 403
        assert request_source(stack, agent, "https://www.example.com/help").status_code == 403
        assert not (tmp_path / "requests.jsonl").exists()

    def test_an_administrator_is_told_so_at_sign_in(self, stack: Stack) -> None:
        assert sign_in(stack, ADMIN_TOKEN).json()["administrator"] is True

    def test_a_session_cannot_be_made_an_administrators_by_editing_it(self, stack: Stack) -> None:
        session = session_of(stack, AGENT_TOKEN)
        head, body, mac = session.split(".")
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        claims["adm"] = True
        forged = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
        response = get(stack, "/tab/assistant/overview", f"{head}.{forged}.{mac}")
        assert response.status_code == 401

    def test_the_views_need_a_session(self, stack: Stack) -> None:
        assert stack.client.get("/tab/assistant/overview").status_code == 401
        assert stack.client.get("/tab/assistant/knowledge").status_code == 401


class TestAddingASource:
    def test_a_link_is_recorded_as_waiting_for_review_and_nothing_is_fetched(
        self, tmp_path: Path
    ) -> None:
        stack = console_stack(tmp_path)
        session = admin(stack)
        response = request_source(stack, session, " https://www.example.com/help#top ")
        assert response.status_code == 200, response.text
        assert response.json()["link"] == "https://www.example.com/help"
        assert response.json()["type"] == "website"
        (line,) = (tmp_path / "requests.jsonl").read_text().splitlines()
        saved = json.loads(line)
        assert (saved["state"], saved["by"]) == ("pending", "chatwoot-user:1")
        waiting = get(stack, "/tab/assistant/knowledge", session).json()["requests"]
        assert [r["link"] for r in waiting] == ["https://www.example.com/help"]
        assert stack.chatwoot.writes == []

    def test_a_drive_folder_and_a_sheet_are_told_apart(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path)
        session = admin(stack)
        folder = request_source(
            stack, session, "https://drive.google.com/drive/folders/1ZyXwVuTsRqPoNmLkJiHgFeDcBa"
        )
        sheet = request_source(
            stack, session, "https://docs.google.com/spreadsheets/d/1abcDEF/edit"
        )
        assert (folder.json()["type"], sheet.json()["type"]) == ("google_drive", "google_sheet")

    @pytest.mark.parametrize(
        "link",
        [
            "http://www.example.com/help",
            "javascript:alert(1)",
            "https://user:pass@www.example.com/",
            "https://127.0.0.1/admin",
            "https://[::1]/",
            "https://localhost/",
            "https://intranet/",
            "https://wiki.internal/",
            "not a link",
            "",
        ],
    )
    def test_a_link_that_is_not_a_public_page_is_refused(self, tmp_path: Path, link: str) -> None:
        stack = console_stack(tmp_path)
        response = request_source(stack, admin(stack), link or "x")
        assert response.status_code == 400
        assert not (tmp_path / "requests.jsonl").exists()

    def test_a_source_already_set_up_or_already_waiting_is_refused(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path)
        session = admin(stack)
        assert request_source(stack, session, "https://www.example.org").status_code == 409
        folder = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz?usp=sharing"
        assert request_source(stack, session, folder).status_code == 409
        assert request_source(stack, session, "https://www.example.com/a").status_code == 200
        assert request_source(stack, session, "https://www.example.com/a/").status_code == 409
        assert len((tmp_path / "requests.jsonl").read_text().splitlines()) == 1

    def test_only_the_tabs_own_origin_may_ask(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path)
        response = request_source(
            stack, admin(stack), "https://www.example.com/a", origin="https://evil.example"
        )
        assert response.status_code == 403
        assert not (tmp_path / "requests.jsonl").exists()

    def test_each_request_alerts_the_operator_without_the_link(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path, env_extra={"INBOX_CORE_ALERT_URL": "json://alerts.example"})
        sent: list[tuple[str, str]] = []
        service = stack.parts.service
        assert service._operator_alerts is not None
        service._operator_alerts._transport = RecordingTransport()
        session = admin(stack)
        assert (
            request_source(stack, session, "https://www.example.com/secret-ish?k=1").status_code
            == 200
        )
        transport = service._operator_alerts._transport
        assert isinstance(transport, RecordingTransport)
        sent = transport.sent
        assert len(sent) == 1
        assert "website source (request source-request-1)" in sent[0][1]
        assert "example.com" not in sent[0][0] + sent[0][1]

    def test_a_failing_alert_does_not_lose_the_request(self, tmp_path: Path) -> None:
        stack = console_stack(tmp_path, env_extra={"INBOX_CORE_ALERT_URL": "json://alerts.example"})
        service = stack.parts.service
        assert service._operator_alerts is not None

        class Down:
            def notify_staff(self, title: str, body: str) -> None:
                raise RuntimeError("down")

        service._operator_alerts._transport = Down()
        response = request_source(stack, admin(stack), "https://www.example.com/a")
        assert response.status_code == 200
        assert len((tmp_path / "requests.jsonl").read_text().splitlines()) == 1

    def test_the_knowledge_view_says_whether_the_operator_is_alerted(self, tmp_path: Path) -> None:
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        silent = console_stack(tmp_path / "a")
        alerted = console_stack(
            tmp_path / "b", env_extra={"INBOX_CORE_ALERT_URL": "json://alerts.example"}
        )
        path = "/tab/assistant/knowledge"
        assert get(silent, path, admin(silent)).json()["operator_alerted"] is False
        assert get(alerted, path, admin(alerted)).json()["operator_alerted"] is True

    def test_a_service_with_no_request_list_says_so(self, stack: Stack) -> None:
        response = request_source(stack, admin(stack), "https://www.example.com/a")
        assert response.status_code == 503
        body = get(stack, "/tab/assistant/knowledge", admin(stack)).json()
        assert body["can_request"] is False
