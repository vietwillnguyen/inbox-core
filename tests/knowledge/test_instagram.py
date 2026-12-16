"""The ``instagram`` source, on recorded Graph API answers. Every caption here is made up."""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from inbox_core.config import KnowledgeSource
from inbox_core.knowledge import KnowledgeEntry
from inbox_core.knowledge.captions import NAME
from inbox_core.knowledge.instagram import (
    GRAPH_API_VERSION,
    DatesOnly,
    InstagramSource,
    ModelEventReader,
    Post,
    Profile,
    Reading,
    caption_entry,
    graph_error_reason,
    profile_entry,
)
from inbox_core.knowledge.sources import make_sources
from inbox_core.knowledge.sync import SourceError

ACCOUNT = "17841400000000001"
TOKEN = "made-up-instagram-token-for-tests"
ORG = "Made-up Hearts"
TODAY = date(2025, 12, 10)
VIETNAM = timezone(timedelta(hours=7))


def media(
    post_id: str,
    caption: str | None,
    posted: str = "2025-12-01T03:00:00+0000",
    *,
    link: str | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": post_id,
        "media_type": "IMAGE",
        "timestamp": posted,
        "permalink": link or f"https://www.instagram.com/p/{post_id}/",
    }
    if caption is not None:
        item["caption"] = caption
    return item


UPCOMING = media(
    "Up1",
    "Join us this Saturday 13 December for our Christmas Party at Riverside! "
    "Thanks to Anna and Tom for the decorations. Sign up: https://forms.example/x",
)
PAST = media(
    "Past1", "Thank you to everyone at our Open Day on 2 November!", "2025-11-03T02:00:00+0000"
)
GENERAL = media("Gen1", "Our volunteers are the best. Love from Made-up Hearts.")


@dataclass
class Graph:
    """A recorded Graph API: pages of media by ``after`` cursor, the account's profile,
    and every request seen. The profile has no bio unless a test gives it one.
    """

    pages: list[list[dict[str, Any]]] = field(default_factory=lambda: [[UPCOMING, PAST, GENERAL]])
    status: list[tuple[int, Any]] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)
    profile: Any = field(default_factory=lambda: {"id": ACCOUNT, "username": "madeuphearts"})
    profile_status: int = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status:
            code, recorded = self.status.pop(0)
            return httpx.Response(code, content=json.dumps(recorded).encode())
        if request.url.path.endswith(f"/{ACCOUNT}"):
            return httpx.Response(self.profile_status, content=json.dumps(self.profile).encode())
        index = int(request.url.params.get("after", "0") or 0)
        body: dict[str, Any] = {"data": self.pages[index]}
        if index + 1 < len(self.pages):
            body["paging"] = {
                "cursors": {"before": "x", "after": str(index + 1)},
                "next": f"https://graph.facebook.com/next?access_token=leak&after={index + 1}",
            }
        return httpx.Response(200, content=json.dumps(body).encode())

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def config(**options: Any) -> KnowledgeSource:
    return KnowledgeSource(id="ig", type="instagram", account_id=ACCOUNT, **options)


def source(graph: Graph, *, token: str | None = TOKEN, **kwargs: Any) -> InstagramSource:
    made = kwargs.pop("config", None) or config()
    return InstagramSource(
        made,
        graph.client(),
        token=token,
        organisation=ORG,
        zone=VIETNAM,
        today=kwargs.pop("today", TODAY),
        phone_regions=("VN",),
        sleep=lambda _: None,
        **kwargs,
    )


class TestFetching:
    def test_it_lists_the_accounts_media_with_the_token_in_a_header_only(self) -> None:
        graph = Graph()
        source(graph).read()
        request, _ = graph.requests
        assert str(request.url).startswith(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ACCOUNT}/media?"
        )
        assert request.url.params["fields"] == "id,caption,media_type,permalink,timestamp"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in str(request.url)

    def test_it_reads_the_accounts_bio_and_username_with_the_token_in_a_header_only(
        self,
    ) -> None:
        graph = Graph()
        source(graph).read()
        _, request = graph.requests
        assert str(request.url).startswith(
            f"https://graph.facebook.com/{GRAPH_API_VERSION}/{ACCOUNT}?"
        )
        assert request.url.params["fields"] == "biography,username"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert TOKEN not in str(request.url)

    @pytest.mark.parametrize("code", [104, 2500])
    def test_if_meta_sees_no_token_in_the_header_it_goes_in_the_query(self, code: int) -> None:
        graph = Graph(pages=[[UPCOMING], [PAST]], status=[(400, {"error": {"code": code}})])
        read = source(graph).read()
        assert read.read == 2
        first, second, third, profile = graph.requests
        assert first.headers["Authorization"] == f"Bearer {TOKEN}"
        assert "access_token" not in first.url.params
        for later in (second, third, profile):
            assert later.url.params["access_token"] == TOKEN
            assert "Authorization" not in later.headers
        assert third.url.params["after"] == "1"

    def test_a_query_token_meta_refuses_fails_with_no_url_or_token(self) -> None:
        refused = {"error": {"code": 190}}
        graph = Graph(status=[(400, {"error": {"code": 2500}}), (400, refused)])
        with pytest.raises(SourceError) as caught:
            source(graph).read()
        assert "Meta refused the access token" in str(caught.value)
        assert TOKEN not in str(caught.value)
        assert "graph.facebook.com" not in str(caught.value)

    def test_it_follows_the_after_cursor_never_the_next_link(self) -> None:
        graph = Graph(pages=[[UPCOMING], [PAST], [GENERAL]])
        read = source(graph).read()
        assert read.read == 3
        assert [r.url.params.get("after") for r in graph.requests[:-1]] == [None, "1", "2"]
        assert all("access_token" not in str(r.url) for r in graph.requests)

    def test_it_reads_no_more_than_max_posts(self) -> None:
        graph = Graph(pages=[[UPCOMING, PAST], [GENERAL]])
        read = source(graph, config=config(max_posts=2)).read()
        assert read.read == 2
        assert len(graph.requests) == 2  # one page of posts, then the profile
        assert graph.requests[0].url.params["limit"] == "2"

    def test_without_a_token_nothing_is_fetched(self) -> None:
        graph = Graph()
        with pytest.raises(SourceError, match="INSTAGRAM_ACCESS_TOKEN is not set"):
            source(graph, token="  ").read()
        assert graph.requests == []

    def test_a_refused_token_is_explained_without_meta_s_message(self) -> None:
        error = {"error": {"message": f"Bad token {TOKEN}", "code": 190, "error_subcode": 463}}
        graph = Graph(status=[(400, error)])
        with pytest.raises(SourceError) as caught:
            source(graph).read()
        message = str(caught.value)
        assert "HTTP 400: Meta refused the access token" in message
        assert TOKEN not in message
        assert "Bad token" not in message

    def test_a_server_error_is_retried_then_fails_the_source(self) -> None:
        graph = Graph(status=[(500, {}), (502, {}), (503, {})])
        with pytest.raises(SourceError, match=r"'ig': the list of posts answered HTTP 503"):
            source(graph).read()
        assert len(graph.requests) == 3

    def test_a_server_error_that_clears_is_retried(self) -> None:
        graph = Graph(status=[(503, {})])
        assert source(graph).read().read == 3

    def test_an_answer_in_another_shape_fails_the_source(self) -> None:
        graph = Graph(status=[(200, {"items": []})])
        with pytest.raises(SourceError, match="not in the expected shape"):
            source(graph).read()

    def test_items_without_an_id_or_a_timestamp_are_ignored(self) -> None:
        graph = Graph(pages=[[{"caption": "x"}, media("NoTime", "Party on 13/12", "yesterday")]])
        assert source(graph).read().read == 0

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            ({"error": {"code": 190}}, "Meta refused the access token"),
            ({"error": {"code": 4}}, "rate limit"),
            ({"error": {"code": 80002}}, "rate limit"),
            ({"error": {"code": 10}}, "lacks a permission"),
            ({"error": {"code": 200}}, "lacks a permission"),
            ({"error": {"code": 100}}, "check account_id"),
            ({"error": {"code": 2500}}, "saw no access token"),
            ({"error": {"code": 1}}, "Graph API error code 1"),
            ({"error": {"code": "190"}}, None),
            ({"error": "x"}, None),
            ([], None),
        ],
    )
    def test_graph_error_reasons(self, body: Any, reason: str | None) -> None:
        found = graph_error_reason(httpx.Response(400, content=json.dumps(body).encode()))
        assert (found is None) if reason is None else (reason in (found or ""))

    def test_a_body_that_is_not_json_has_no_reason(self) -> None:
        assert graph_error_reason(httpx.Response(400, content=b"<html>")) is None


def entries_by_id(read_entries: tuple[KnowledgeEntry, ...]) -> dict[str, KnowledgeEntry]:
    return {entry.title.split(":", 1)[0]: entry for entry in read_entries}


class TestEntries:
    def test_an_upcoming_event_expires_after_its_day_and_names_no_one(self) -> None:
        read = source(Graph()).read()
        upcoming = entries_by_id(read.entries)["Upcoming event"]
        assert upcoming.expires == date(2025, 12, 13)
        assert upcoming.title == (
            "Upcoming event: Join us this Saturday 13 December for our Christmas Party! "
            "(13 December 2025)"
        )
        assert upcoming.text.startswith(
            "Upcoming event on Saturday 13 December 2025. From an Instagram post by "
            "Made-up Hearts on Monday 1 December 2025.\n\n"
        )
        for gone in ("Anna", "Tom", "Riverside", "forms.example"):
            assert gone not in upcoming.text
            assert gone not in upcoming.title
        assert "upcoming" in upcoming.keywords
        assert "December" in upcoming.keywords
        assert upcoming.url is None

    def test_a_past_event_is_worded_as_past_and_never_expires(self) -> None:
        past = entries_by_id(source(Graph()).read().entries)["Past event"]
        assert past.expires is None
        assert past.text.startswith(
            "Past event: it took place on Sunday 2 November 2025 and is over, so it can no "
            "longer be joined."
        )
        assert past.title.endswith("(2 November 2025)")

    def test_other_posts_are_left_out_by_default(self) -> None:
        read = source(Graph()).read()
        assert len(read.entries) == 3  # the upcoming event, the past one, and the list of past ones
        assert [(s.what, s.reason) for s in read.skipped] == [("/p/Gen1/", "not an event")]

    def test_other_posts_may_be_kept_as_background(self) -> None:
        read = source(Graph(), config=config(general_posts="keep")).read()
        general = entries_by_id(read.entries)["Instagram post"]
        assert general.expires is None
        assert "Background only: it does not announce an upcoming event." in general.text

    def test_past_events_may_be_left_out(self) -> None:
        read = source(Graph(), config=config(past_events="skip")).read()
        assert ("/p/Past1/", "past event") in [(s.what, s.reason) for s in read.skipped]
        assert [e.title.split(":")[0] for e in read.entries] == ["Upcoming event"]

    def test_the_same_post_keeps_the_same_id_and_the_link_is_optional(self) -> None:
        first = source(Graph(), config=config(link_to_source=True)).read().entries
        again = source(Graph(), config=config(link_to_source=True)).read().entries
        assert [e.id for e in first] == [e.id for e in again]
        assert all(e.id.startswith("ig-") for e in first)
        assert entries_by_id(first)["Upcoming event"].url == "https://www.instagram.com/p/Up1/"

    def test_a_link_off_instagram_is_never_kept(self) -> None:
        odd = media("Odd", "Party on 13/12", link="https://evil.example/p/Odd/")
        read = source(Graph(pages=[[odd]]), config=config(link_to_source=True)).read()
        assert read.entries[0].url is None
        assert read.skipped == ()

    def test_include_and_exclude_match_the_post_path(self) -> None:
        read = source(Graph(), config=config(exclude=["/p/Past1/"])).read()
        assert ("/p/Past1/", "excluded") in [(s.what, s.reason) for s in read.skipped]
        read = source(Graph(), config=config(include=["/p/Up*"])).read()
        assert [s.reason for s in read.skipped] == ["not included", "not included"]

    def test_a_caption_with_nothing_left_is_left_out(self) -> None:
        graph = Graph(pages=[[media("Tags", "#tbt #love"), media("None", None)]])
        read = source(graph).read()
        assert read.entries == ()
        assert [s.reason for s in read.skipped] == ["no caption text", "no caption text"]

    def test_an_event_that_has_started_is_still_current(self) -> None:
        camp = media("Camp", "Winter camp 9-11 December, come along!")
        (entry,) = source(Graph(pages=[[camp]])).read().entries
        assert entry.expires == date(2025, 12, 11)
        assert entry.text.startswith(
            "Event running from Tuesday 9 December 2025 to Thursday 11 December 2025: it has "
            "started and ends on Thursday 11 December 2025."
        )

    def test_the_day_of_a_post_is_the_organisations(self) -> None:
        # 20:00 UTC on 12 December is already the 13th in Vietnam, so "tomorrow" is the 14th.
        late = media("Late", "Party tomorrow!", "2025-12-12T20:00:00+0000")
        (entry,) = source(Graph(pages=[[late]])).read().entries
        assert entry.expires == date(2025, 12, 14)

    @pytest.mark.parametrize(
        "caption",
        [
            "Register today for our summer camp in July!",
            "Đăng ký hôm nay cho trại hè!",
            "Donate tonight and help a child learn.",
        ],
    )
    def test_without_a_model_today_is_not_an_event_day(self, caption: str) -> None:
        # Posted 1 December, synced 3 December: reading "today" as the event day
        # would call the camp over and no longer open to join.
        post = media("Today", caption)
        read = source(Graph(pages=[[post]]), today=date(2025, 12, 3)).read()
        assert read.entries == ()
        assert [s.reason for s in read.skipped] == ["not an event"]
        kept = source(
            Graph(pages=[[post]]), today=date(2025, 12, 3), config=config(general_posts="keep")
        ).read()
        (entry,) = kept.entries
        assert entry.title.startswith("Instagram post:")
        assert "no longer be joined" not in entry.text

    def test_with_a_model_today_is_a_candidate_day(self) -> None:
        post = media("Tonight", "Party tonight!")
        model = FakeModel([{"is_event": True, "event_dates": ["2025-12-01"], "title": "Party"}])
        entry = entries_by_id(with_model(Graph(pages=[[post]]), model).read().entries)["Past event"]
        sent = json.loads(model.calls[0]["messages"][1]["content"])
        assert sent["candidate_dates"] == ["2025-12-01"]
        assert entry.title == "Past event: Party (1 December 2025)"

    def test_a_past_day_beside_a_later_one_is_not_announced(self) -> None:
        # Posted 1 December; synced 2 December, the picnic on 30 November is over.
        post = media(
            "Mix",
            "Thank you everyone who joined our picnic on 30 November! "
            "Our next class is on 13 December.",
        )
        (entry,) = source(Graph(pages=[[post]]), today=date(2025, 12, 2)).read().entries
        assert entry.title.endswith("(13 December 2025)")
        assert entry.text.startswith(
            "Upcoming event on Saturday 13 December 2025. From an Instagram post"
        )
        assert "30 November 2025" not in entry.text.split("\n\n")[0]
        assert "started" not in entry.text
        assert entry.expires == date(2025, 12, 13)

    def test_days_with_a_gap_are_not_one_running_event(self) -> None:
        # Synced 8 December: the sign-up day has passed and the camp is still ahead.
        post = media("Camp", "Sign-ups close 5 December. Camp runs 20 December.")
        (entry,) = source(Graph(pages=[[post]]), today=date(2025, 12, 8)).read().entries
        assert entry.title.endswith("(20 December 2025)")
        assert entry.text.startswith("Upcoming event on Saturday 20 December 2025.")
        assert "5 December 2025" not in entry.text.split("\n\n")[0]
        assert "started" not in entry.text

    def test_an_event_on_the_sync_day_is_upcoming(self) -> None:
        today = media("Today", "Party on 10 December")
        (entry,) = source(Graph(pages=[[today]])).read().entries
        assert entry.title.startswith("Upcoming event")


BIO = (
    "Free English classes for children in Ho Chi Minh City, every Saturday. "
    "Founded by Anna Smith. Message @madeuphearts or call 0905 123 456. https://made-up.example"
)


class TestRecentPastEvents:
    """Every past event, listed together in one entry, so "what events have you done?" has one."""

    def test_past_events_are_listed_together_newest_first(self) -> None:
        later = media(
            "Past2", "Football morning on 22 November, thank you all!", "2025-11-23T02:00:00+0000"
        )
        read = source(Graph(pages=[[UPCOMING, PAST, later, GENERAL]])).read()
        ids = {entry.title.split(" on ", 1)[0]: entry.id for entry in read.entries}
        recent = next(entry for entry in read.entries if entry.id == "ig-past-events")
        assert recent.title == "Recent past events"
        assert recent.text == (
            "Every recent event Made-up Hearts has held, newest first, from its Instagram "
            "posts, whatever kind it was: a social, a party or get-together, a fundraiser, "
            "or an activity with the children. Each is over; its own entry has the details. "
            "Events still to come are not "
            'listed here: each has an "Upcoming event" entry of its own.\n\n'
            "- Football morning on 22 November, thank you all!, on Saturday 22 November 2025 "
            f"[{ids['Past event: Football morning']}]\n"
            "- Thank you to everyone at our Open Day on 2 November!, on Sunday 2 November 2025 "
            f"[{ids['Past event: Thank you to everyone at our Open Day']}]"
        )
        assert {"event", "past", "recent"} <= set(recent.keywords)
        assert recent.expires is None
        assert recent.url is None

    def test_the_list_comes_first_before_the_bio_and_the_posts(self) -> None:
        read = source(Graph(pages=[[UPCOMING, PAST]], profile=profile())).read()
        assert [entry.id for entry in read.entries][:2] == ["ig-past-events", "ig-profile"]
        assert read.read == 2  # posts read; the list is not a post

    def test_an_event_over_several_days_is_listed_with_its_days(self) -> None:
        fair = media("Fair", "Our fair ran 1-2 November, thank you!", "2025-11-03T02:00:00+0000")
        read = source(Graph(pages=[[fair]])).read()
        recent = next(entry for entry in read.entries if entry.id == "ig-past-events")
        assert "from Saturday 1 November 2025 to Sunday 2 November 2025 [ig-" in recent.text

    def test_without_past_events_there_is_no_list(self) -> None:
        read = source(Graph(pages=[[UPCOMING]])).read()
        assert all(entry.id != "ig-past-events" for entry in read.entries)
        read = source(Graph(), config=config(past_events="skip")).read()
        assert all(entry.id != "ig-past-events" for entry in read.entries)

    def test_a_left_out_past_event_is_not_listed(self) -> None:
        read = source(Graph(), config=config(exclude=["/p/Past1/"])).read()
        assert all(entry.id != "ig-past-events" for entry in read.entries)

    def test_without_an_organisation_name_the_list_is_still_attributed(self) -> None:
        made = InstagramSource(
            config(),
            Graph(pages=[[PAST]]).client(),
            token=TOKEN,
            today=TODAY,
            sleep=lambda _: None,
        )
        recent = next(entry for entry in made.read().entries if entry.id == "ig-past-events")
        assert recent.text.startswith("Every recent event the organisation has held, newest first")


def profile(biography: str | None = BIO, username: str | None = "madeuphearts") -> dict[str, Any]:
    made: dict[str, Any] = {"id": ACCOUNT}
    if biography is not None:
        made["biography"] = biography
    if username is not None:
        made["username"] = username
    return made


class TestProfile:
    def test_the_bio_is_an_entry_about_the_organisation_and_names_no_one(self) -> None:
        read = source(Graph(pages=[[GENERAL]], profile=profile())).read()
        (entry,) = read.entries
        assert entry.id == "ig-profile"
        assert entry.title == "About Made-up Hearts (Instagram profile)"
        assert entry.text.startswith(
            "About Made-up Hearts, in its own words, from the bio on its Instagram profile.\n\n"
            "Free English classes for children in"
        )
        for gone in ("Anna", "Smith", "@madeuphearts", "0905", "made-up.example"):
            assert gone not in entry.text
        assert {"Instagram", "profile", "about"} <= set(entry.keywords)
        assert entry.expires is None
        assert entry.url is None
        assert read.read == 1  # posts read; the profile is not a post

    def test_keep_words_survive_in_the_bio(self) -> None:
        made = config(keep_words=["Ho Chi Minh City"])
        (entry,) = source(Graph(pages=[[GENERAL]], profile=profile()), config=made).read().entries
        assert "children in Ho Chi Minh City, every Saturday" in entry.text

    def test_the_link_is_the_profile_page_when_sources_are_linked(self) -> None:
        graph = Graph(pages=[[GENERAL]], profile=profile())
        (entry,) = source(graph, config=config(link_to_source=True)).read().entries
        assert entry.url == "https://www.instagram.com/madeuphearts/"

    @pytest.mark.parametrize("username", [None, "../evil", "a" * 31, "bad name"])
    def test_an_unusable_username_gives_no_link(self, username: str | None) -> None:
        graph = Graph(pages=[[GENERAL]], profile=profile(username=username))
        read = source(graph, config=config(link_to_source=True)).read()
        (entry,) = read.entries
        assert entry.url is None
        graph = Graph(pages=[[GENERAL]], profile=profile(username=username))
        read = source(graph, config=config(exclude=["profile"])).read()
        assert read.entries == ()
        assert ("profile", "excluded") in [(s.what, s.reason) for s in read.skipped]

    def test_include_and_exclude_match_the_profile_path(self) -> None:
        graph = Graph(pages=[[GENERAL]], profile=profile())
        read = source(graph, config=config(exclude=["/madeuphearts/"])).read()
        assert read.entries == ()
        assert ("/madeuphearts/", "excluded") in [(s.what, s.reason) for s in read.skipped]
        graph = Graph(pages=[[UPCOMING]], profile=profile())
        read = source(graph, config=config(include=["/p/*"])).read()
        assert [e.title.split(":")[0] for e in read.entries] == ["Upcoming event"]
        assert ("/madeuphearts/", "not included") in [(s.what, s.reason) for s in read.skipped]

    @pytest.mark.parametrize("biography", [None, "", "   "])
    def test_an_account_without_a_bio_gives_nothing_and_skips_nothing(
        self, biography: str | None
    ) -> None:
        read = source(Graph(pages=[[GENERAL]], profile=profile(biography))).read()
        assert read.entries == ()
        assert [s.what for s in read.skipped] == ["/p/Gen1/"]

    def test_a_bio_with_nothing_left_is_left_out(self) -> None:
        graph = Graph(pages=[[GENERAL]], profile=profile("#love #tbt https://made-up.example"))
        read = source(graph).read()
        assert read.entries == ()
        assert ("/madeuphearts/", "no bio text") in [(s.what, s.reason) for s in read.skipped]

    def test_the_bio_never_reaches_a_model(self) -> None:
        bio = profile("Our next open day is on 13 December. Join us!")
        model = FakeModel([{"is_event": True, "event_dates": ["2025-12-13"], "title": "x"}])
        read = with_model(Graph(pages=[[GENERAL]], profile=bio), model).read()
        assert model.calls == []
        (entry,) = read.entries
        assert entry.expires is None
        assert entry.id == "ig-profile"

    def test_without_an_organisation_name_the_bio_is_still_attributed(self) -> None:
        entry = profile_entry(config(), Profile("Free classes."), "Free classes.", organisation="")
        assert isinstance(entry, KnowledgeEntry)
        assert entry.title == "About the organisation (Instagram profile)"
        assert entry.text.startswith(
            "About the organisation, in its own words, from the bio on the organisation's "
            "Instagram profile."
        )

    @pytest.mark.parametrize("answer", [[1, 2], "x", {"id": ACCOUNT, "biography": 7}])
    def test_a_profile_in_another_shape_fails_the_source(self, answer: Any) -> None:
        with pytest.raises(SourceError, match="'ig': the profile was not in the expected shape"):
            source(Graph(profile=answer)).read()

    def test_a_refused_profile_request_fails_the_source_with_no_url_or_token(self) -> None:
        graph = Graph(profile={"error": {"code": 10}}, profile_status=400)
        with pytest.raises(SourceError) as caught:
            source(graph).read()
        message = str(caught.value)
        assert "'ig': the profile answered HTTP 400: the token lacks a permission" in message
        assert TOKEN not in message
        assert "graph.facebook.com" not in message


def caption_post(caption: str) -> Post:
    return Post("p1", caption, datetime(2025, 12, 1, tzinfo=UTC), None)


class TestPostEntry:
    def test_an_event_without_a_day_is_left_out_or_kept_as_background(self) -> None:
        reading = Reading(True, ())
        kwargs: dict[str, Any] = {"posted": date(2025, 12, 1), "today": TODAY, "organisation": ORG}
        assert caption_entry(config(), caption_post("x"), "A fair soon", reading, **kwargs) == (
            "no usable date"
        )
        kept = caption_entry(
            config(general_posts="keep"), caption_post("x"), "A fair soon", reading, **kwargs
        )
        assert isinstance(kept, KnowledgeEntry)
        assert kept.title == "Instagram post: A fair soon (1 December 2025)"

    def test_without_an_organisation_name_the_post_is_still_attributed(self) -> None:
        entry = caption_entry(
            config(),
            caption_post("x"),
            "Fair on Saturday",
            Reading(True, (date(2025, 12, 13),)),
            posted=date(2025, 12, 1),
            today=TODAY,
            organisation="",
        )
        assert isinstance(entry, KnowledgeEntry)
        assert "From an Instagram post on Monday 1 December 2025." in entry.text

    def test_a_long_first_line_makes_a_short_title(self) -> None:
        caption = "Big news " * 30
        entry = caption_entry(
            config(),
            caption_post("x"),
            caption,
            Reading(True, (date(2025, 12, 13),)),
            posted=date(2025, 12, 1),
            today=TODAY,
            organisation=ORG,
        )
        assert isinstance(entry, KnowledgeEntry)
        assert entry.title.startswith("Upcoming event: Big news Big news")
        assert "..." in entry.title
        assert len(entry.title) < 120


@dataclass
class FakeModel:
    """A LiteLLM ``completion`` stand-in: answers in turn, records every call."""

    answers: list[Any] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        content = answer if isinstance(answer, str) else json.dumps(answer)
        return {"choices": [{"message": {"content": content}}]}


def with_model(graph: Graph, model: FakeModel, **options: Any) -> InstagramSource:
    return source(
        graph, config=config(model="openrouter/made-up/model", **options), completion=model
    )


class TestWithAModel:
    def test_the_model_sees_only_the_deidentified_caption_and_candidate_days(self) -> None:
        model = FakeModel([{"is_event": True, "event_dates": ["2025-12-13"], "title": "Party"}])
        with_model(Graph(pages=[[UPCOMING]]), model).read()
        (call,) = model.calls
        sent = json.loads(call["messages"][1]["content"])
        assert sent["posted_on"] == "2025-12-01"
        assert sent["candidate_dates"] == ["2025-12-13"]
        for gone in ("Anna", "Tom", "forms.example"):
            assert gone not in json.dumps(call, ensure_ascii=False)
        assert NAME in sent["caption"]
        schema = call["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["event_dates"]["items"]["enum"] == ["2025-12-13"]
        assert call["timeout"] == 30.0

    def test_a_post_that_names_no_day_never_reaches_the_model(self) -> None:
        model = FakeModel([{"is_event": True, "event_dates": [], "title": "x"}])
        read = with_model(Graph(pages=[[GENERAL]]), model).read()
        assert model.calls == []
        assert read.skipped[0].reason == "not an event"

    def test_the_model_decides_what_is_an_event_and_on_which_named_days(self) -> None:
        deadline = media("Dl", "Sign up by 5 December for the Christmas fair on 13 December")
        model = FakeModel(
            [{"is_event": True, "event_dates": ["2025-12-13"], "title": "Christmas fair"}]
        )
        (entry,) = with_model(Graph(pages=[[deadline]]), model).read().entries
        assert entry.expires == date(2025, 12, 13)
        assert entry.title == "Upcoming event: Christmas fair (13 December 2025)"

    def test_a_day_the_caption_does_not_name_is_dropped(self) -> None:
        model = FakeModel(
            [{"is_event": True, "event_dates": ["2025-12-25", "soon", 7], "title": "Party"}]
        )
        read = with_model(Graph(pages=[[UPCOMING]]), model).read()
        assert read.entries == ()
        assert read.skipped[0].reason == "no usable date"

    def test_a_post_the_model_calls_no_event_follows_general_posts(self) -> None:
        model = FakeModel([{"is_event": False, "event_dates": [], "title": "Thanks"}])
        read = with_model(Graph(pages=[[PAST]]), model).read()
        assert read.skipped[0].reason == "not an event"

    def test_a_title_with_a_capitalised_word_the_caption_lacks_is_not_used(self) -> None:
        model = FakeModel(
            [{"is_event": True, "event_dates": ["2025-12-13"], "title": "Party with Anna"}]
        )
        (entry,) = with_model(Graph(pages=[[UPCOMING]]), model).read().entries
        assert "Anna" not in entry.title
        assert entry.title.startswith("Upcoming event: Join us this Saturday")

    def test_a_failing_model_is_retried(self) -> None:
        model = FakeModel(
            [
                RuntimeError("provider down"),
                "not json",
                {"is_event": True, "event_dates": ["2025-12-13"], "title": "Party"},
            ]
        )
        pauses: list[float] = []
        reader = ModelEventReader(
            "m", source_id="ig", completion=model, sleep=pauses.append, supports_temperature=bool
        )
        reading = reader.read("Party on 13/12", date(2025, 12, 1), (date(2025, 12, 13),))
        assert reading == Reading(True, (date(2025, 12, 13),), "Party")
        assert pauses == [2.0, 4.0]
        assert model.calls[0]["temperature"] == 0

    def test_a_model_that_keeps_failing_fails_the_sync_without_the_caption(self) -> None:
        secret_caption = "Party on 13/12 at the made-up hall"
        model = FakeModel([RuntimeError(f"echo: {secret_caption}")])
        reader = ModelEventReader("m", source_id="ig", completion=model, sleep=lambda _: None)
        with pytest.raises(SourceError) as caught:
            reader.read(secret_caption, date(2025, 12, 1), (date(2025, 12, 13),))
        assert "'ig': the model could not read a post's caption" in str(caught.value)
        assert "made-up hall" not in str(caught.value)
        assert len(model.calls) == 3

    @pytest.mark.parametrize("answer", ["[1, 2]", '{"is_event": "yes"}'])
    def test_an_answer_in_another_shape_is_unusable(self, answer: str) -> None:
        reader = ModelEventReader(
            "m", source_id="ig", completion=FakeModel([answer]), sleep=lambda _: None
        )
        with pytest.raises(SourceError, match="not in the expected shape"):
            reader.read("Party 13/12", date(2025, 12, 1), (date(2025, 12, 13),))

    def test_no_candidates_means_no_event_and_no_call(self) -> None:
        model = FakeModel([{}])
        reader = ModelEventReader("m", source_id="ig", completion=model)
        assert reader.read("Hello", date(2025, 12, 1), ()) == Reading(False)
        assert model.calls == []


def test_dates_only_reads_every_named_day_as_the_event() -> None:
    days = (date(2025, 12, 13), date(2025, 12, 14))
    assert DatesOnly().read("x", date(2025, 12, 1), days) == Reading(True, days)
    assert DatesOnly().read("x", date(2025, 12, 1), ()) == Reading(False)


def test_make_sources_builds_an_instagram_source(tmp_path: Any) -> None:
    graph = Graph()
    (made,) = make_sources(
        [config()],
        base=tmp_path,
        client=graph.client(),
        instagram_token=TOKEN,
        organisation=ORG,
        today=TODAY,
    )
    assert isinstance(made, InstagramSource)
    assert made.config == config()
    assert len(made.read().entries) == 3  # two posts and the list of past events


def test_a_post_is_named_by_its_path_or_its_id() -> None:
    post = Post("p1", "x", datetime(2025, 12, 1, tzinfo=UTC), "https://www.instagram.com/p/AbC/")
    assert post.path == "/p/AbC/"
    assert replace(post, permalink=None).path == "post p1"
