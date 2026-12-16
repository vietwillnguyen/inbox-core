"""The ``instagram`` knowledge source: an organisation's own posts, as dated knowledge.

It reads the captions of an Instagram professional account's most recent
posts, and the bio on its profile, through Meta's Graph API, with "Instagram
API with Facebook Login" (the account linked to a Facebook Page), checked
against Meta's documentation on 2026-12-07:

    GET https://graph.facebook.com/v27.0/{account_id}/media
        ?fields=id,caption,media_type,permalink,timestamp&limit=...&after=...
    GET https://graph.facebook.com/v27.0/{account_id}?fields=biography,username

The token, from the :data:`ACCESS_TOKEN_VARIABLE` environment variable, is
sent in an ``Authorization: Bearer`` header, and pages are followed by their
``after`` cursor rather than Meta's ``next`` link, which can carry a token.
Meta documents the header for other Graph API calls but not for this one, so
if Meta answers that it saw no token (error 104 or 2500), the request is
made once more with the token in the ``access_token`` query parameter, as
Meta's own examples do; no message ever includes a URL. Images, videos and
comments are never read; only captions, and the profile's bio and username.

The bio is de-identified like a caption and becomes one entry about the
organisation, in its own words, that never expires
(:func:`profile_entry`); it names no event and never reaches a model. An
account with no bio gives no entry. ``include`` and ``exclude`` match it by
its profile link's path, such as ``/madeuphearts/`` (``profile`` without a
usable username).
``docs/knowledge-sync.md`` has the steps to make the token.

Each caption is de-identified (:func:`inbox_core.knowledge.captions.deidentify`)
before anything else reads it. The dates it names are found deterministically
(:func:`inbox_core.knowledge.captions.find_dates`); with ``model`` set, a model
reads the de-identified caption to decide whether the post announces or
reports an event and on which of those dates. It may only choose among them:
any other date it gives is dropped. Without ``model``, a post that names a
date is an event on every date it names, and "today", "tonight" and "hôm
nay" name no date ("Register today for our camp in July" is not an event
on the post day).

What a post becomes, judged on the day of the sync in the organisation's
timezone:

- an event whose last day is today or later: an "Upcoming event" entry,
  naming only its days from today on unless they are one run that has begun,
  that expires after that day (:attr:`inbox_core.knowledge.KnowledgeEntry.expires`),
  so an answer stops using it the next day even if no sync has run since;
- an event that is over: a "Past event" entry that says so, or nothing with
  ``past_events = "skip"``;
- any other post: nothing, or a background entry with
  ``general_posts = "keep"``.

The past events kept are also listed together, newest first, in one "Recent
past events" entry (:func:`past_events_entry`), the source's first, each by
its name and days and the id of its own entry. A visitor asking "what events
have you done?" has no single post that answers it, and a generator given the
whole knowledge declined or only pointed to Instagram until the list gave it
one. The list says that events still to come are not in it, or a generator
read it as "no upcoming events" and pointed to Instagram for those too.

A request that fails after its retries, a model that cannot answer, or a token
Meta refuses fails the sync with a :class:`SourceError` naming the source and
the reason, never the token or a caption, and nothing is written: the last
good knowledge stays in place.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

import httpx

from inbox_core.config import KnowledgeSource
from inbox_core.knowledge import KnowledgeEntry, fold, is_public_url
from inbox_core.knowledge.captions import NAME, DateOrder, deidentify, describe_days, find_dates
from inbox_core.knowledge.sync import Skipped, SourceError, SourceRead

__all__ = [
    "ACCESS_TOKEN_VARIABLE",
    "GRAPH_API_VERSION",
    "DatesOnly",
    "EventReader",
    "InstagramSource",
    "ModelEventReader",
    "PastEvent",
    "Post",
    "Profile",
    "Reading",
    "caption_entry",
    "graph_error_reason",
    "past_events_entry",
    "profile_entry",
]

ACCESS_TOKEN_VARIABLE = "INSTAGRAM_ACCESS_TOKEN"  # noqa: S105 - a variable name
"""The environment variable the command line reads the Graph API token from."""

GRAPH_API_VERSION = "v27.0"
"""The Graph API version called: the latest on 2026-12-07. Meta retires each about two years on."""

_GRAPH_API = "https://graph.facebook.com"
_FIELDS = "id,caption,media_type,permalink,timestamp"
_PROFILE_FIELDS = "biography,username"
_USERNAME = re.compile(r"[A-Za-z0-9._]{1,30}")
_PAGE_SIZE = 50
_MAX_PAGES = 10
_MAX_TITLE = 80
_PERMALINK_HOSTS = frozenset({"www.instagram.com", "instagram.com"})

_REFUSED = (
    "Meta refused the access token (expired, revoked or mistyped); make a new one as "
    "docs/knowledge-sync.md describes"
)
_RATE_LIMITED = "Meta's rate limit was reached; the next sync will try again"
_PERMISSION = (
    "the token lacks a permission it needs (instagram_basic, pages_show_list, "
    "pages_read_engagement)"
)
_GRAPH_REASONS: dict[int, str] = {
    190: _REFUSED,
    102: _REFUSED,
    4: _RATE_LIMITED,
    17: _RATE_LIMITED,
    32: _RATE_LIMITED,
    613: _RATE_LIMITED,
    80002: _RATE_LIMITED,
    10: _PERMISSION,
    100: "Meta refused the request; check account_id",
    104: "Meta saw no access token",
    2500: "Meta saw no access token",
}
_NO_TOKEN_SEEN = frozenset({104, 2500})


def _graph_error_code(response: httpx.Response) -> int | None:
    try:
        body = response.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def graph_error_reason(response: httpx.Response) -> str | None:
    """Why the Graph API refused a request, from its error code alone.

    Meta's own error message is never repeated: it is not ours to vouch for and
    could quote the request.
    """
    code = _graph_error_code(response)
    if code is None:
        return None
    if code in _GRAPH_REASONS:
        return _GRAPH_REASONS[code]
    if 200 <= code <= 299:
        return _PERMISSION
    return f"Graph API error code {code}"


@dataclass(frozen=True)
class Post:
    """One post the account made: its caption, when, and its public link."""

    id: str
    caption: str
    posted: datetime
    permalink: str | None = None

    @property
    def path(self) -> str:
        """The link's path, such as ``/p/AbC123/``, or ``post <id>`` without a link.

        It names the post in the report and is what ``include`` and ``exclude`` match.
        """
        if self.permalink:
            return urlsplit(self.permalink).path or "/"
        return f"post {self.id}"


@dataclass(frozen=True)
class Profile:
    """The account's profile: its bio, and its username when it is a usable one."""

    biography: str
    username: str | None = None

    @property
    def path(self) -> str:
        """The profile link's path, such as ``/madeuphearts/``, or ``profile`` without one.

        It names the profile in the report and is what ``include`` and ``exclude`` match.
        """
        return f"/{self.username}/" if self.username else "profile"

    @property
    def link(self) -> str | None:
        """The profile's public page, or None without a usable username."""
        return f"https://www.instagram.com/{self.username}/" if self.username else None


@dataclass(frozen=True)
class Reading:
    """What a post is about: an event on some days, or not; and a short title, if any."""

    event: bool
    days: tuple[date, ...] = ()
    title: str | None = None


@dataclass(frozen=True)
class PastEvent:
    """One past event's entry id, its name and its days, for :func:`past_events_entry`."""

    entry_id: str
    name: str
    days: tuple[date, ...]


class EventReader(Protocol):
    """Decides whether a de-identified caption is about an event, and on which days."""

    def read(self, caption: str, posted: date, candidates: Sequence[date]) -> Reading:
        """``candidates`` are the days the caption names; a reading may only use those."""
        ...


class DatesOnly:
    """Every post that names a day is an event on every day it names. Needs no model."""

    def read(self, caption: str, posted: date, candidates: Sequence[date]) -> Reading:
        """An event on ``candidates``, or no event when there are none."""
        return Reading(bool(candidates), tuple(candidates))


_SYSTEM = """\
You read one caption an organisation posted on Instagram. Decide whether it \
announces or reports one specific event: an activity that happens on particular \
days, such as a class day, a party, a fundraiser or a trip. A recurring schedule \
("every Saturday"), a deadline, a thank-you with no activity, or general news is \
not an event.

If it is an event, give the days the event itself happens, chosen only from \
candidate_dates (the days the caption names); a sign-up deadline or the day of \
posting is not an event day unless the event happens then. Give a short neutral \
title for the event, at most eight words, in the caption's language, with no \
dates and no names of people. Personal names were replaced with [name] before \
you saw the caption; never guess them.

Answer with JSON only."""


class ModelEventReader:
    """An :class:`EventReader` over one structured LiteLLM call per post that names a day.

    The call times out after ``timeout`` seconds and is tried ``attempts``
    times with backoff; after the last, :class:`SourceError` says why without
    the caption. ``completion`` defaults to ``litellm.completion`` (the
    ``litellm`` extra); the provider's key comes from its usual environment
    variable, such as ``OPENROUTER_API_KEY``.
    """

    def __init__(
        self,
        model: str,
        *,
        source_id: str,
        completion: Callable[..., Any] | None = None,
        timeout: float = 30.0,
        attempts: int = 3,
        backoff: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        supports_temperature: Callable[[str], bool] | None = None,
    ) -> None:
        from inbox_core.adapters.litellm import load_completion, model_supports_temperature

        self._model = model
        self._source_id = source_id
        self._completion = completion if completion is not None else load_completion()
        self._timeout = timeout
        self._attempts = attempts
        self._backoff = backoff
        self._sleep = sleep
        check = supports_temperature or model_supports_temperature
        self._temperature: dict[str, Any] = {"temperature": 0} if check(model) else {}

    def read(self, caption: str, posted: date, candidates: Sequence[date]) -> Reading:
        """The model's reading, kept to ``candidates``. Raises :class:`SourceError`."""
        if not candidates:
            return Reading(False)
        allowed = [day.isoformat() for day in candidates]
        content = json.dumps(
            {"posted_on": posted.isoformat(), "candidate_dates": allowed, "caption": caption},
            ensure_ascii=False,
        )
        schema = {
            "type": "object",
            "properties": {
                "is_event": {"type": "boolean"},
                "event_dates": {"type": "array", "items": {"type": "string", "enum": allowed}},
                "title": {"type": "string"},
            },
            "required": ["is_event", "event_dates", "title"],
            "additionalProperties": False,
        }
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": content},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "event", "schema": schema, "strict": True},
            },
            **self._temperature,
            "timeout": self._timeout,
        }
        reason = "no answer"
        for attempt in range(1, self._attempts + 1):
            try:
                payload = self._ask(kwargs)
            except _UnusableAnswerError as exc:
                reason = str(exc)
            except Exception as exc:
                from inbox_core.adapters.litellm import describe_provider_error

                reason = describe_provider_error(exc, redact=(caption, content))
            else:
                return _reading(payload, candidates)
            if attempt < self._attempts:
                self._sleep(self._backoff * 2 ** (attempt - 1))
        raise SourceError(
            f"source {self._source_id!r}: the model could not read a post's caption ({reason})"
        )

    def _ask(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        from inbox_core.adapters.litellm import first_content

        text = first_content(self._completion(**kwargs))
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            raise _UnusableAnswerError("the model did not answer with JSON") from None
        if not isinstance(payload, dict) or not isinstance(payload.get("is_event"), bool):
            raise _UnusableAnswerError("the model's answer was not in the expected shape")
        return payload


class _UnusableAnswerError(Exception):
    """A model answer that cannot be used; retried like a failed call."""


def _reading(payload: dict[str, Any], candidates: Sequence[date]) -> Reading:
    allowed = set(candidates)
    days: set[date] = set()
    raw = payload.get("event_dates")
    for value in raw if isinstance(raw, list) else ():
        try:
            day = date.fromisoformat(value) if isinstance(value, str) else None
        except ValueError:
            day = None
        if day in allowed:
            days.add(day)
    title = payload.get("title")
    return Reading(
        bool(payload["is_event"]), tuple(sorted(days)), title if isinstance(title, str) else None
    )


def _short_title(text: str) -> str:
    """One line of plain words for a title, without removed names."""
    line = next((line for line in text.splitlines() if line.strip()), "")
    line = line.replace(NAME, " ")
    line = re.split(r"(?<=[.!?])\s", line, maxsplit=1)[0]
    line = re.sub(r"[^\w\s'&,:()/+.!?-]", " ", line)
    line = " ".join(line.split())
    # A word that led into a removed name ("at [name]!") leads nowhere now.
    line = re.sub(r"\s+(?:at|to|with|by|and|for|from|of|và|với|cùng)\s*(?=[!?.,:;]|$)", "", line)
    line = re.sub(r"\s+([!?.,:;])", r"\1", line).strip(" ,:;-")
    if len(line) > _MAX_TITLE:
        line = line[:_MAX_TITLE].rsplit(" ", 1)[0].rstrip(" ,:;-") + "..."
    return line


def _model_title(title: str | None, caption: str) -> str:
    """The model's title, if every capitalised word in it is also in the caption.

    The model saw only the de-identified caption, so a capitalised word it adds
    can only be one it made up, possibly a name; then the caption's own first
    line is the title instead.
    """
    if not title:
        return ""
    words = set(re.findall(r"\w+", fold(caption)))
    for word in re.findall(r"[^\W\d_]+", title):
        if word[:1].isupper() and fold(word) not in words:
            return ""
    return _short_title(title)


def _short_date(day: date) -> str:
    return describe_days([day]).split(" ", 1)[1]


def _matches(value: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(value, pattern) for pattern in patterns)


def _post_title(reading: Reading, caption: str) -> str:
    return _model_title(reading.title, caption) or _short_title(caption) or "Instagram post"


def _post_entry_id(source: KnowledgeSource, post: Post) -> str:
    return f"{source.id}-{hashlib.sha256(post.id.encode()).hexdigest()[:10]}"


def _past_event(
    source: KnowledgeSource, post: Post, caption: str, reading: Reading, *, today: date
) -> PastEvent | None:
    """The event a post's entry reports as over, as :func:`caption_entry` words it, or None."""
    if not (reading.event and reading.days) or reading.days[-1] >= today:
        return None
    return PastEvent(_post_entry_id(source, post), _post_title(reading, caption), reading.days)


def caption_entry(
    source: KnowledgeSource,
    post: Post,
    caption: str,
    reading: Reading,
    *,
    posted: date,
    today: date,
    organisation: str,
) -> KnowledgeEntry | str:
    """The entry one post becomes, or why it becomes none.

    ``caption`` is the de-identified caption, ``posted`` the day of the post
    and ``today`` the day of the sync, both in the organisation's timezone.
    """
    if not caption.strip():
        return "no caption text"
    by = f"an Instagram post by {organisation}" if organisation else "an Instagram post"
    source_line = f"From {by} on {describe_days([posted])}."
    title = _post_title(reading, caption)
    entry_id = _post_entry_id(source, post)
    url = post.permalink if source.links_to_source and post.permalink else None
    if reading.event and reading.days:
        days = reading.days
        running = days[0] < today <= days[-1] and (days[-1] - days[0]).days == len(days) - 1
        if not running and days[-1] >= today:
            days = tuple(day for day in days if day >= today)
        when = describe_days(days)
        on_when = when if when.startswith("from ") else f"on {when}"
        months = tuple(dict.fromkeys(describe_days([day]).split()[2] for day in days))
        if days[-1] < today:
            if source.past_events == "skip":
                return "past event"
            lead = (
                f"Past event: it took place {on_when} and is over, so it can no longer be "
                f"joined. {source_line} The post below is worded as it was then."
            )
            return KnowledgeEntry(
                entry_id,
                f"Past event: {title} ({_short_date(days[0])})",
                f"{lead}\n\n{caption}",
                ("Instagram", "event", "past", *months),
                url,
            )
        if running:
            lead = (
                f"Event running {on_when}: it has started and ends on {describe_days(days[-1:])}."
            )
        else:
            lead = f"Upcoming event {on_when}."
        return KnowledgeEntry(
            entry_id,
            f"Upcoming event: {title} ({_short_date(days[0])})",
            f"{lead} {source_line}\n\n{caption}",
            ("Instagram", "event", "upcoming", *months),
            url,
            days[-1],
        )
    if source.general_posts != "keep":
        return "no usable date" if reading.event else "not an event"
    return KnowledgeEntry(
        entry_id,
        f"Instagram post: {title} ({_short_date(posted)})",
        f"{source_line} Background only: it does not announce an upcoming event.\n\n{caption}",
        ("Instagram",),
        url,
    )


def past_events_entry(
    source: KnowledgeSource, events: Sequence[PastEvent], *, organisation: str
) -> KnowledgeEntry | None:
    """One entry listing every past event, newest first; None when there is none.

    Each line names the event and its days, as its own "Past event" entry
    does, and that entry's id, which holds the details. The list never
    expires: an event that is over stays over.
    """
    if not events:
        return None
    who = organisation or "the organisation"
    newest_first = sorted(events, key=lambda event: event.days[-1], reverse=True)
    lines = []
    for event in newest_first:
        when = describe_days(event.days)
        on_when = when if when.startswith("from ") else f"on {when}"
        lines.append(f"- {event.name}, {on_when} [{event.entry_id}]")
    return KnowledgeEntry(
        f"{source.id}-past-events",
        "Recent past events",
        f"Every recent event {who} has held, newest first, from its Instagram posts, "
        "whatever kind it was: a social, a party or get-together, a fundraiser, or an "
        "activity with the children. "
        "Each is over; its own entry has the details. Events still to come are not "
        'listed here: each has an "Upcoming event" entry of its own.\n\n' + "\n".join(lines),
        ("Instagram", "event", "events", "past", "recent"),
        None,
    )


def profile_entry(
    source: KnowledgeSource, profile: Profile, bio: str, *, organisation: str
) -> KnowledgeEntry | str:
    """The entry the profile's bio becomes, or why it becomes none.

    ``bio`` is the de-identified bio. The entry is background about the
    organisation: it names no event and never expires.
    """
    if not bio.strip():
        return "no bio text"
    who = organisation or "the organisation"
    its = "its Instagram profile" if organisation else "the organisation's Instagram profile"
    url = profile.link if source.links_to_source else None
    return KnowledgeEntry(
        f"{source.id}-profile",
        f"About {who} (Instagram profile)",
        f"About {who}, in its own words, from the bio on {its}.\n\n{bio}",
        ("Instagram", "profile", "bio", "about"),
        url,
    )


class InstagramSource:
    """An Instagram professional account's recent captions; see the module docstring."""

    def __init__(
        self,
        config: KnowledgeSource,
        client: httpx.Client,
        *,
        token: str | None,
        organisation: str = "",
        zone: tzinfo = UTC,
        today: date | None = None,
        phone_regions: Sequence[str] = (),
        completion: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        from inbox_core.knowledge.sources import Fetcher

        self._config = config
        self._fetch = Fetcher(client, config.id, sleep=sleep, explain=self._explain)
        self._refused_code: int | None = None
        self._in_query = False
        self._token = (token or "").strip() or None
        self._organisation = organisation
        self._zone = zone
        self._today = today or datetime.now(zone).date()
        self._phone_regions = tuple(phone_regions)
        self._reader: EventReader = (
            ModelEventReader(config.model, source_id=config.id, completion=completion, sleep=sleep)
            if config.model
            else DatesOnly()
        )

    @property
    def config(self) -> KnowledgeSource:
        """The source's configuration."""
        return self._config

    def _explain(self, response: httpx.Response) -> str | None:
        self._refused_code = _graph_error_code(response)
        return graph_error_reason(response)

    def _saw_no_token(self) -> bool:
        return self._refused_code in _NO_TOKEN_SEEN

    def _get(self, edge: str, params: httpx.QueryParams, token: str, what: str) -> httpx.Response:
        base = f"{_GRAPH_API}/{GRAPH_API_VERSION}/{self._config.account_id}{edge}"
        if not self._in_query:
            self._refused_code = None
            headers = {"Authorization": f"Bearer {token}"}
            try:
                return self._fetch.get(f"{base}?{params}", what, headers=headers)
            except SourceError:
                if not self._saw_no_token():
                    raise
            self._in_query = True
        params = params.set("access_token", token)
        return self._fetch.get(f"{base}?{params}", what)

    def _profile(self, token: str) -> Profile:
        params = httpx.QueryParams(fields=_PROFILE_FIELDS)
        response = self._get("", params, token, "the profile")
        try:
            body = response.json()
        except ValueError:
            body = None
        bio = body.get("biography", "") if isinstance(body, dict) else None
        if not isinstance(bio, str):
            raise SourceError(
                f"source {self._config.id!r}: the profile was not in the expected shape"
            )
        name = cast("dict[str, Any]", body).get("username")
        usable = isinstance(name, str) and _USERNAME.fullmatch(name) is not None
        return Profile(bio, cast("str", name) if usable else None)

    def _profile_read(self, token: str) -> KnowledgeEntry | Skipped | None:
        """The bio's entry, why it was left out, or None for an account with no bio."""
        config = self._config
        profile = self._profile(token)
        if not profile.biography.strip():
            return None
        if config.include and not _matches(profile.path, config.include):
            return Skipped(config.id, profile.path, "not included")
        if _matches(profile.path, config.exclude):
            return Skipped(config.id, profile.path, "excluded")
        bio = deidentify(
            profile.biography,
            keep=(self._organisation, *config.keep_words),
            phone_regions=self._phone_regions,
        )
        made = profile_entry(config, profile, bio, organisation=self._organisation)
        return Skipped(config.id, profile.path, made) if isinstance(made, str) else made

    def _posts(self, token: str) -> list[Post]:
        wanted = self._config.max_posts
        posts: list[Post] = []
        after = ""
        for _ in range(_MAX_PAGES):
            params = httpx.QueryParams(
                fields=_FIELDS,
                limit=str(min(_PAGE_SIZE, wanted - len(posts))),
                **({"after": after} if after else {}),
            )
            response = self._get("/media", params, token, "the list of posts")
            try:
                body = response.json()
            except ValueError:
                body = None
            data = body.get("data") if isinstance(body, dict) else None
            if not isinstance(data, list):
                raise SourceError(
                    f"source {self._config.id!r}: the list of posts was not in the expected shape"
                )
            for item in data:
                post = self._post(item)
                if post is not None:
                    posts.append(post)
            paging = body.get("paging") if isinstance(body, dict) else None
            cursors = paging.get("cursors") if isinstance(paging, dict) else None
            after = str(cursors.get("after") or "") if isinstance(cursors, dict) else ""
            more = isinstance(paging, dict) and bool(paging.get("next"))
            if len(posts) >= wanted or not after or not more:
                break
        return posts[:wanted]

    def _post(self, item: object) -> Post | None:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return None
        stamp = item.get("timestamp")
        try:
            posted = datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            return None
        link = item.get("permalink")
        permalink = (
            link
            if isinstance(link, str)
            and is_public_url(link)
            and (urlsplit(link).hostname or "") in _PERMALINK_HOSTS
            else None
        )
        caption = item.get("caption")
        return Post(item["id"], caption if isinstance(caption, str) else "", posted, permalink)

    def read(self) -> SourceRead:
        """Every kept post's entry. Raises :class:`SourceError`."""
        if self._token is None:
            raise SourceError(f"source {self._config.id!r}: {ACCESS_TOKEN_VARIABLE} is not set")
        posts = self._posts(self._token)
        entries: list[KnowledgeEntry] = []
        skipped: list[Skipped] = []
        past: list[PastEvent] = []
        for post in posts:
            config = self._config
            if config.include and not _matches(post.path, config.include):
                skipped.append(Skipped(config.id, post.path, "not included"))
                continue
            if _matches(post.path, config.exclude):
                skipped.append(Skipped(config.id, post.path, "excluded"))
                continue
            posted = post.posted.astimezone(self._zone).date()
            caption = deidentify(
                post.caption,
                keep=(self._organisation, *config.keep_words),
                phone_regions=self._phone_regions,
            )
            if not caption:
                skipped.append(Skipped(config.id, post.path, "no caption text"))
                continue
            # Dates are read from the caption as posted, which never leaves this
            # machine; only the de-identified caption reaches a model.
            order = cast("DateOrder", config.date_order)
            found = find_dates(post.caption, posted, order=order, same_day=bool(config.model))
            reading = self._reader.read(caption, posted, found.days)
            made = caption_entry(
                config,
                post,
                caption,
                reading,
                posted=posted,
                today=self._today,
                organisation=self._organisation,
            )
            if isinstance(made, str):
                skipped.append(Skipped(config.id, post.path, made))
                continue
            entries.append(made)
            event = _past_event(config, post, caption, reading, today=self._today)
            if event is not None:
                past.append(event)
        about = self._profile_read(self._token)
        if isinstance(about, KnowledgeEntry):
            entries.insert(0, about)
        elif about is not None:
            skipped.append(about)
        # First of the source's entries: measured on a real account's knowledge,
        # a list after the bio was used less for "any socials lately?".
        listed = past_events_entry(self._config, past, organisation=self._organisation)
        if listed is not None:
            entries.insert(0, listed)
        return SourceRead(tuple(entries), tuple(skipped), len(posts))
