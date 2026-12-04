"""Recorded responses for the source adapters: no test here touches the network."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx

FIXTURES = Path(__file__).parent / "fixtures"
SITE = "https://www.example.org"
GUIDE_ID = "1GuideDocIdAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
FAQ_ID = "1InternalFaqIdBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"
FOLDER_ID = "1FolderIdDDDDDDDDDDDDDDDDDDDDDDDDD"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


Reply = tuple[int, bytes] | list[tuple[int, bytes]]


@dataclass
class Recorded:
    """An httpx transport that answers from a table and records every request."""

    routes: dict[str, Reply] = field(default_factory=dict)
    requests: list[httpx.Request] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        key = str(request.url)
        reply = self.routes.get(key, (404, b"not recorded"))
        if isinstance(reply, list):
            status, body = reply.pop(0) if len(reply) > 1 else reply[0]
        else:
            status, body = reply
        return httpx.Response(status, content=body)

    @property
    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self), follow_redirects=True)


def site_routes() -> dict[str, Reply]:
    return {
        f"{SITE}/robots.txt": (200, fixture("site/robots.txt")),
        f"{SITE}/sitemap.xml": (200, fixture("site/sitemap.xml")),
        f"{SITE}/": (200, fixture("site/home.html")),
        f"{SITE}/about-us/": (200, fixture("site/about-us.html")),
        f"{SITE}/careers/": (200, fixture("site/careers.html")),
    }


def drive_public_routes(guide: str = "drive/guide.md") -> dict[str, Reply]:
    return {
        f"https://drive.google.com/embeddedfolderview?id={FOLDER_ID}": (
            200,
            fixture("drive/embeddedfolderview.html"),
        ),
        f"https://docs.google.com/document/d/{GUIDE_ID}/export?format=md": (200, fixture(guide)),
        f"https://docs.google.com/document/d/{FAQ_ID}/export?format=md": (
            200,
            b"**Internal**\nThe staff room code is 1234 and must never be published.\n",
        ),
    }


def merged(*tables: Mapping[str, Reply]) -> dict[str, Reply]:
    result: dict[str, Reply] = {}
    for table in tables:
        result.update(table)
    return result
