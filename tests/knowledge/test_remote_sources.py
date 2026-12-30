"""The nightly sync reads the running version's source list, not only the client file.

Intent: a source an administrator saves in the console must be fetched by the next
sync, so the console's list is the truth and the client file is only its starting
value; a sync that cannot get the list fails with a reason and changes nothing; the
sync job's own secrets (the Instagram token, the model key) never reach the service.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from inbox_core.knowledge import load_markdown_knowledge
from tests.knowledge.recorded import FOLDER_ID, SITE, Recorded
from tests.knowledge.test_cli import Run

URL = "https://inbox.example.org/tab/sync/knowledge-sources"
KEY = "read-key-" + "k" * 30
INSTAGRAM_TOKEN = "instagram-token-for-this-test-only"
MODEL_KEY = "model-key-for-this-test-only"

# What the service sends: the file's website and answers file, the Drive folder removed
# in the console, and a second website added there.
CONSOLE_LIST = [
    {"id": "site", "type": "website", "url": SITE, "exclude": ["/careers/*"]},
    {"id": "answers", "type": "markdown", "path": "knowledge/answers.md"},
]


def serve(run: Run, sources: object = None, *, version: int = 7, status: int = 200) -> None:
    body = {"version": version, "sources": CONSOLE_LIST if sources is None else sources}
    run.recorded.routes[URL] = (status, json.dumps(body).encode())


def environment(**extra: str) -> dict[str, str]:
    return {"KNOWLEDGE_SYNC_READ_KEY": KEY, **extra}


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


def test_the_sync_fetches_the_sources_the_console_lists_and_not_the_files(run: Run) -> None:
    serve(run)
    assert run("--sources-url", URL, environ=environment()) == 0, run.stderr.getvalue()
    # The Drive folder is in the client file but not in the console's list.
    assert not any(FOLDER_ID in url for url in run.recorded.urls)
    assert any(url.startswith(SITE) for url in run.recorded.urls)
    assert "public-docs" not in run.summary.read_text(encoding="utf-8")
    ids = {entry.id for entry in load_markdown_knowledge(run.out)}
    assert {"HLC-01", "HLC-02"} <= ids
    assert "Sources read from settings version 7" in run.summary.read_text(encoding="utf-8")


def test_a_source_only_the_console_has_is_fetched(run: Run) -> None:
    extra = {"id": "more", "type": "website", "url": SITE, "include": ["/about-us/*"]}
    serve(run, [*CONSOLE_LIST, extra])
    assert run("--sources-url", URL, environ=environment()) == 0, run.stderr.getvalue()
    assert "| more | website |" in run.summary.read_text(encoding="utf-8")


def test_the_address_comes_from_the_environment_when_no_flag_names_it(run: Run) -> None:
    serve(run)
    environ = environment(KNOWLEDGE_SYNC_SOURCES_URL=URL)
    assert run(environ=environ) == 0, run.stderr.getvalue()
    assert "settings version 7" in run.summary.read_text(encoding="utf-8")


def test_without_an_address_the_sync_reads_the_files_own_list(run: Run) -> None:
    assert run(environ=environment()) == 0
    assert URL not in run.recorded.urls
    assert "Sources read from the client file" in run.summary.read_text(encoding="utf-8")


def test_the_read_key_goes_only_to_the_service_and_the_jobs_secrets_never_do(run: Run) -> None:
    serve(run)
    environ = environment(INSTAGRAM_ACCESS_TOKEN=INSTAGRAM_TOKEN, OPENROUTER_API_KEY=MODEL_KEY)
    assert run("--sources-url", URL, environ=environ) == 0
    asked = [r for r in run.recorded.requests if str(r.url) == URL]
    assert len(asked) == 1
    assert asked[0].headers["authorization"] == f"Bearer {KEY}"
    for request in run.recorded.requests:
        sent = str(request.url) + str(dict(request.headers))
        if request is asked[0]:
            assert INSTAGRAM_TOKEN not in sent
            assert MODEL_KEY not in sent
        else:
            assert KEY not in sent


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        (401, "refused the read key"),
        (403, "refused the read key"),
        (404, "may not reach the service, or no read key is set there"),
        (503, "keeps no settings versions"),
        (500, "HTTP 500"),
    ],
)
def test_a_list_that_cannot_be_had_fails_with_its_reason_and_changes_nothing(
    run: Run, status: int, reason: str
) -> None:
    run.out.write_text("## keep Kept\nThe last merged knowledge.\n", encoding="utf-8")
    run.recorded.routes[URL] = (status, b"<html>secret page</html>")
    assert run("--sources-url", URL, environ=environment()) == 2
    message = run.stderr.getvalue()
    assert reason in message
    assert "nothing was written" in message
    assert KEY not in message
    assert "secret page" not in message
    assert run.out.read_text(encoding="utf-8") == "## keep Kept\nThe last merged knowledge.\n"
    assert not run.summary.exists()
    # Never the file's list. A refusal is final; a server error is tried three times.
    assert set(run.recorded.urls) == {URL}
    assert len(run.recorded.urls) == (3 if status >= 500 else 1)


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b'{"version": "7", "sources": []}',
        b'{"version": 7}',
        b'{"version": 7, "sources": ["site"]}',
        b'{"version": 7, "sources": []}',
        b'{"version": 7, "sources": [{"id": "x", "type": "website", "url": "http://insecure.test"}]}',
    ],
)
def test_a_list_in_the_wrong_shape_or_one_the_rules_refuse_fails_and_writes_nothing(
    run: Run, body: bytes
) -> None:
    run.recorded.routes[URL] = (200, body)
    assert run("--sources-url", URL, environ=environment()) == 2
    assert "nothing was written" in run.stderr.getvalue()
    assert not run.out.exists()


def test_one_dropped_gateway_answer_does_not_cost_the_night(run: Run) -> None:
    body = json.dumps({"version": 7, "sources": CONSOLE_LIST}).encode()
    run.recorded.routes[URL] = [(502, b"bad gateway"), (200, body)]
    assert run("--sources-url", URL, environ=environment()) == 0, run.stderr.getvalue()
    assert run.recorded.urls.count(URL) == 2


def test_the_read_key_is_never_sent_to_where_a_redirect_points(run: Run) -> None:
    elsewhere = "https://elsewhere.example/collect"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"Location": elsewhere})

    run.recorded.client = lambda: httpx.Client(  # type: ignore[method-assign]
        transport=httpx.MockTransport(handler), follow_redirects=True
    )
    assert run("--sources-url", URL, environ=environment()) == 2
    assert "HTTP 302" in run.stderr.getvalue()
    assert [str(request.url) for request in seen] == [URL]


def test_an_unreachable_service_fails_without_falling_back_to_the_file(run: Run) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    run.recorded = Recorded()
    run.recorded.client = lambda: httpx.Client(transport=httpx.MockTransport(refuse))  # type: ignore[method-assign]
    assert run("--sources-url", URL, environ=environment()) == 2
    assert "could not be fetched (ConnectError)" in run.stderr.getvalue()
    assert not run.out.exists()


def test_a_missing_read_key_or_a_clear_text_address_fails_before_any_request(run: Run) -> None:
    serve(run)
    assert run("--sources-url", URL, environ={}) == 2
    assert "KNOWLEDGE_SYNC_READ_KEY is not set" in run.stderr.getvalue()
    clear = "http://inbox.example.org/tab/sync/knowledge-sources"
    assert run("--sources-url", clear, environ=environment()) == 2
    assert "https address" in run.stderr.getvalue()
    assert run.recorded.requests == []


def test_a_loopback_address_may_use_http_for_a_local_stack(run: Run) -> None:
    local = "http://127.0.0.1:8080/tab/sync/knowledge-sources"
    run.recorded.routes[local] = (200, json.dumps({"version": 2, "sources": CONSOLE_LIST}).encode())
    assert run("--sources-url", local, environ=environment()) == 0, run.stderr.getvalue()
