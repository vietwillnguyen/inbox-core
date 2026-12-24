"""A stand-in Zalo for hosted_zalo_e2e.sh: the relay's unit-test fakes, served over TLS.

On the test's network the three Zalo hosts the relay calls (the Bot Platform, the
Official Account API and its OAuth) are names of this container, and its certificate
is signed by a test authority that only the image under test trusts. Each request
goes to the same fake the unit tests use (``tests/zalo/fakes.py``, mounted beside
this file), so the stand-in answers as those tests say Zalo does.

A control port on 127.0.0.1, reached only with ``docker exec``, plays Zalo's side
for the test: what Zalo was sent, the approval page an Official Account's
administrator would press, and the signed events Zalo would post.
"""

from __future__ import annotations

import json
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

sys.path.insert(0, "/standin")
import fakes  # mounted beside this file at run time

world = fakes.FakeWorld()
lock = threading.Lock()
# Framing headers, which httpx sets again from the body the fake reads.
DROPPED = {"host", "content-length", "connection", "accept-encoding"}


class Zalo(BaseHTTPRequestHandler):
    """Zalo's API hosts: each request is answered by the fake for its host."""

    def _answer(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        host = (self.headers.get("Host") or "").split(":")[0]
        headers = {k: v for k, v in self.headers.items() if k.lower() not in DROPPED}
        request = httpx.Request(
            self.command, f"https://{host}{self.path}", headers=headers, content=body
        )
        with lock:
            response = world.handle(request)
        self.send_response(response.status_code)
        self.send_header("Content-Type", response.headers.get("content-type", "application/json"))
        self.send_header("Content-Length", str(len(response.content)))
        self.end_headers()
        self.wfile.write(response.content)

    def do_GET(self) -> None:
        """An API call that reads, such as the Official Account's own id."""
        self._answer()

    def do_POST(self) -> None:
        """An API call that sends or sets something."""
        self._answer()

    def log_message(self, *args: Any) -> None:
        """No log: the requests hold made-up message text and tokens."""


def approve(url: str) -> dict[str, str]:
    """Zalo's approval page, pressed: the address it sends the administrator's browser to."""
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    with lock:
        world.openapi.challenges[query["state"]] = query["code_challenge"]
    back = urlencode({"code": "good-code", "state": query["state"]})
    callback = f"{query['redirect_uri']}?{back}"
    return {"callback": callback, "app_id": query["app_id"]}


def oa_event(user: str, mid: str, text: str) -> dict[str, str]:
    """A customer's text to the Official Account, as Zalo posts it: the body and its signature."""
    stamp = str(int(time.time() * 1000))
    raw = json.dumps(
        {
            "app_id": fakes.APP_ID,
            "event_name": "user_send_text",
            "timestamp": stamp,
            "sender": {"id": user},
            "recipient": {"id": fakes.OA_ID},
            "message": {"msg_id": mid, "text": text},
        }
    )
    return {"body": raw, "signature": fakes.oa_signature(raw, stamp)}


def state() -> dict[str, Any]:
    """What Zalo was sent, and the fakes' made-up app and bot credentials."""
    with lock:
        return {
            "webhook": world.bot.webhook,
            "bot_sent": world.bot.sent,
            "oa_sent": world.openapi.sent,
            "bot_token": fakes.BOT_TOKEN,
            "app_id": fakes.APP_ID,
            "app_secret": fakes.APP_SECRET,
            "oa_secret": fakes.OA_SECRET,
        }


class Control(BaseHTTPRequestHandler):
    """The test's side: GET / reads the state; POST /approve and /oa-event play Zalo's part."""

    def _reply(self, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        """The state."""
        self._reply(state())

    def do_POST(self) -> None:
        """The approval page pressed, or a signed Official Account event made."""
        asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        if self.path == "/approve":
            self._reply(approve(asked["url"]))
        elif self.path == "/oa-event":
            self._reply(oa_event(asked["user"], asked["mid"], asked["text"]))
        else:
            self.send_error(404)

    def log_message(self, *args: Any) -> None:
        """No log."""


def main() -> None:
    """Serve Zalo on 443 with the test's certificate, and the control on 127.0.0.1:8080."""
    certs = sys.argv[1]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(f"{certs}/zalo.pem", f"{certs}/zalo.key")
    zalo = ThreadingHTTPServer(("", 443), Zalo)
    zalo.socket = context.wrap_socket(zalo.socket, server_side=True)
    threading.Thread(target=zalo.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", 8080), Control).serve_forever()


if __name__ == "__main__":
    main()
