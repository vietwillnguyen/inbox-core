"""The relay's web service: Zalo's webhooks, Chatwoot's inbox webhook, and client admin.

Routes (the webhook routes never log a body, a token or a path token):

- ``POST /zalo/bot/{client}``: the Bot Platform's events, checked by the
  ``X-Bot-Api-Secret-Token`` header.
- ``POST /zalo/oa/webhook``: the Official Account app's events, checked by
  ``X-ZEvent-Signature``; the answer is immediate and the event is queued.
- ``GET /zalo/oa/callback``: where an Official Account administrator lands
  after approving the app.
- ``POST /zalo/chatwoot/{client}/{token}``: Chatwoot's inbox webhook.
- ``/admin/clients/...``: join (bot or Official Account), pause and resume a
  client at run time, and ``POST /admin/retry`` to retry events that gave up,
  all with the administrator's bearer token.
- ``GET /healthz``: 200 when every client works and nothing has given up, else 503.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from inbox_core.crypto import parse_keys
from inbox_core.zalo.relay import DEFAULT_MEDIA_HOSTS, OaApp, Relay, RelayError, valid_name
from inbox_core.zalo.store import ZaloStore

__all__ = ["ZaloSettings", "create_app", "run_worker"]

logger = logging.getLogger("inbox_core.zalo")
MAX_BODY = 1_000_000
SECURITY_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class SettingsError(ValueError):
    """A setting is missing or malformed. Names the variable, never its value."""


@dataclass(frozen=True)
class ZaloSettings:
    """The relay's settings, read from the environment. Every secret is hidden from ``repr``."""

    chatwoot_url: str
    public_origin: str
    database_url: str = field(repr=False)
    encryption_keys: str = field(repr=False)
    admin_token: str = field(repr=False)
    app_id: str = ""
    app_secret: str = field(default="", repr=False)
    oa_secret: str = field(default="", repr=False)
    media_hosts: tuple[str, ...] = DEFAULT_MEDIA_HOSTS
    hook_origin: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> ZaloSettings:
        """Read ``INBOX_CORE_ZALO_*`` variables and ``CHATWOOT_URL``."""
        source = os.environ if env is None else env

        def need(name: str) -> str:
            value = source.get(name, "").strip()
            if not value:
                raise SettingsError(f"{name} is not set")
            return value

        origin = urlsplit(need("INBOX_CORE_ZALO_PUBLIC_ORIGIN"))
        if origin.scheme != "https" and origin.hostname not in ("127.0.0.1", "localhost"):
            raise SettingsError("INBOX_CORE_ZALO_PUBLIC_ORIGIN must be an https origin")
        admin = need("INBOX_CORE_ZALO_ADMIN_TOKEN")
        if len(admin) < 32:
            raise SettingsError("INBOX_CORE_ZALO_ADMIN_TOKEN must be at least 32 characters")
        app = [source.get(f"ZALO_{n}", "").strip() for n in ("APP_ID", "APP_SECRET", "OA_SECRET")]
        if any(app) and not all(app):
            raise SettingsError("ZALO_APP_ID, ZALO_APP_SECRET and ZALO_OA_SECRET go together")
        hosts = tuple(
            h.strip().lower() for h in source.get("ZALO_MEDIA_HOSTS", "").split(",") if h.strip()
        )
        hook = source.get("INBOX_CORE_ZALO_CHATWOOT_HOOK_ORIGIN", "").strip()
        hook_origin = ""
        if hook:
            # Only Chatwoot calls it, so plain http on a private network is allowed. An origin
            # alone: the relay serves the hook at its root, and a path would miss that route.
            parts = urlsplit(hook)
            if parts.scheme not in ("http", "https") or not parts.netloc or parts.path.strip("/"):
                raise SettingsError(
                    "INBOX_CORE_ZALO_CHATWOOT_HOOK_ORIGIN must be an http or https origin"
                )
            hook_origin = f"{parts.scheme}://{parts.netloc}"
        return cls(
            chatwoot_url=need("CHATWOOT_URL").rstrip("/"),
            public_origin=f"{origin.scheme}://{origin.netloc}",
            database_url=need("INBOX_CORE_ZALO_DATABASE_URL"),
            encryption_keys=need("INBOX_CORE_ZALO_ENCRYPTION_KEYS"),
            admin_token=admin,
            app_id=app[0],
            app_secret=app[1],
            oa_secret=app[2],
            media_hosts=hosts or DEFAULT_MEDIA_HOSTS,
            hook_origin=hook_origin,
        )

    def build(self, http: httpx.Client) -> Relay:
        """The relay these settings describe, with its tables created."""
        from sqlalchemy import create_engine

        from inbox_core.zalo.store import create_schema

        engine = create_engine(self.database_url)
        create_schema(engine)
        store = ZaloStore(
            engine, parse_keys(self.encryption_keys, setting="INBOX_CORE_ZALO_ENCRYPTION_KEYS")
        )
        oa_app = OaApp(self.app_id, self.app_secret, self.oa_secret) if self.app_id else None
        return Relay(
            store,
            chatwoot_url=self.chatwoot_url,
            public_origin=self.public_origin,
            http=http,
            hook_origin=self.hook_origin or None,
            oa_app=oa_app,
            media_hosts=self.media_hosts,
        )


class BotClientBody(BaseModel):
    """Add a client by its Zalo Bot token."""

    name: str = Field(max_length=41)
    account_id: int
    chatwoot_token: str = Field(repr=False)
    bot_token: str = Field(repr=False)
    agent_bot_id: int | None = None


class OaClientBody(BaseModel):
    """Add a client whose Official Account administrator will approve the app."""

    name: str = Field(max_length=41)
    account_id: int
    chatwoot_token: str = Field(repr=False)
    agent_bot_id: int | None = None


def run_worker(
    relay: Relay, stop: threading.Event, *, idle: float = 0.5, refresh_every: float = 600.0
) -> None:
    """Relay queued events until ``stop`` is set, refreshing Official Account tokens as due."""
    waited = refresh_every  # refresh once at start
    while not stop.is_set():
        if waited >= refresh_every:
            waited = 0.0
            try:
                relay.refresh_due()
            except Exception:
                logger.exception("zalo token refresh error")
        try:
            busy = relay.work_once()
        except Exception:
            logger.exception("zalo worker error")
            busy = False
        if not busy:
            stop.wait(idle)
            waited += idle


def create_app(
    relay: Relay,
    admin_token: str,
    *,
    start_worker: bool = True,
    submit: Callable[[Callable[[], None]], None] | None = None,
) -> FastAPI:
    """The relay's FastAPI app. ``submit`` runs a reply's send off the request (tests inline it)."""
    stop = threading.Event()

    def background(work: Callable[[], None]) -> None:
        threading.Thread(target=work, daemon=True, name="zalo-send").start()

    run = submit or background

    async def lifespan(_app: FastAPI) -> Any:
        thread = None
        if start_worker:
            thread = threading.Thread(
                target=run_worker, args=(relay, stop), daemon=True, name="zalo-worker"
            )
            thread.start()
        yield
        stop.set()
        if thread is not None:
            thread.join(timeout=5)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers[key] = value
        return response

    async def body_of(request: Request) -> tuple[bytes, Mapping[str, Any]] | None:
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return (raw, data) if isinstance(data, dict) else None

    @app.get("/healthz")
    def healthz() -> Response:
        listed = relay.store.list_clients()
        stuck = sum(1 for c in listed if c.status in ("needs_webhook", "needs_oa"))
        given_up = relay.store.given_up()
        ok = stuck == 0 and given_up == 0
        return JSONResponse(
            {"ok": ok, "clients": len(listed), "needs_attention": stuck, "given_up": given_up},
            status_code=200 if ok else 503,
        )

    @app.post("/zalo/bot/{client}")
    async def bot_webhook(
        client: str,
        request: Request,
        x_bot_api_secret_token: str | None = Header(default=None),
    ) -> Response:
        parsed = await body_of(request)
        if parsed is None or not valid_name(client):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        if not relay.accept_bot(client, x_bot_api_secret_token, parsed[1]):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        return JSONResponse({"message": "Success"})

    @app.post("/zalo/oa/webhook")
    async def oa_webhook(
        request: Request, x_zevent_signature: str | None = Header(default=None)
    ) -> Response:
        parsed = await body_of(request)
        if parsed is None or not relay.accept_oa(parsed[0], x_zevent_signature, parsed[1]):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        return JSONResponse({"message": "Success"})

    @app.get("/zalo/oa/callback")
    def oa_callback(code: str = "", state: str = "") -> Response:
        try:
            relay.finish_oa(code, state)
        except RelayError:
            return PlainTextResponse("This approval link is not valid or has expired.", 400)
        except Exception:
            logger.exception("zalo oa callback failed")
            return PlainTextResponse("Zalo did not complete the approval. Try again.", 502)
        return PlainTextResponse("Approved. You can close this page.")

    @app.post("/zalo/chatwoot/{client}/{token}")
    async def chatwoot_webhook(client: str, token: str, request: Request) -> Response:
        parsed = await body_of(request)
        if parsed is None:
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        if not relay.store.hook_matches(client, token):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)

        def send() -> None:
            relay.send_reply(client, token, parsed[1])

        run(send)
        return JSONResponse({"message": "Accepted"})

    def allowed(authorization: str | None) -> bool:
        token = (authorization or "").removeprefix("Bearer ").strip()
        return bool(token) and hmac.compare_digest(token.encode(), admin_token.encode())

    def refused(error: RelayError) -> Response:
        return JSONResponse({"error": str(error)}, status_code=400)

    @app.post("/admin/clients/bot")
    def add_bot(body: BotClientBody, authorization: str | None = Header(default=None)) -> Response:
        if not allowed(authorization):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        try:
            relay.add_bot_client(
                body.name,
                account_id=body.account_id,
                chatwoot_token=body.chatwoot_token,
                bot_token=body.bot_token,
                agent_bot_id=body.agent_bot_id,
            )
        except RelayError as exc:
            return refused(exc)
        return JSONResponse({"client": body.name, "status": "active"})

    @app.post("/admin/clients/oa")
    def add_oa(body: OaClientBody, authorization: str | None = Header(default=None)) -> Response:
        if not allowed(authorization):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        try:
            url = relay.start_oa_client(
                body.name,
                account_id=body.account_id,
                chatwoot_token=body.chatwoot_token,
                agent_bot_id=body.agent_bot_id,
            )
        except RelayError as exc:
            return refused(exc)
        return JSONResponse({"client": body.name, "status": "needs_oa", "approval_url": url})

    @app.post("/admin/clients/{client}/approval")
    def approval(client: str, authorization: str | None = Header(default=None)) -> Response:
        if not allowed(authorization):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        try:
            return JSONResponse({"approval_url": relay.oa_authorize_url(client)})
        except RelayError as exc:
            return refused(exc)

    @app.get("/admin/clients")
    def list_clients(authorization: str | None = Header(default=None)) -> Response:
        if not allowed(authorization):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        listing = [
            {"name": c.name, "route": c.route, "status": c.status, "inbox_id": c.inbox_id}
            for c in relay.store.list_clients()
        ]
        return JSONResponse({"clients": listing})

    @app.post("/admin/clients/{client}/{action}")
    def change(
        client: str, action: str, authorization: str | None = Header(default=None)
    ) -> Response:
        if not allowed(authorization):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        if relay.store.get_client(client) is None or action not in ("pause", "resume"):
            return JSONResponse({"error": "no such client or action"}, status_code=404)
        if action == "pause":
            relay.store.set_status(client, "paused")
        else:
            try:
                relay.resume(client)
            except RelayError as exc:
                return refused(exc)
        found = relay.store.get_client(client)
        return JSONResponse({"client": client, "status": found.status if found else "paused"})

    @app.post("/admin/retry")
    def retry(authorization: str | None = Header(default=None)) -> Response:
        if not allowed(authorization):
            return JSONResponse({"message": "Unauthorized"}, status_code=403)
        return JSONResponse({"retried": relay.store.retry_given_up()})

    return app


def serve() -> None:  # pragma: no cover - process entry point
    """Run the relay with uvicorn; the access log is off because paths hold tokens."""
    import uvicorn

    # The package gives its logger only a NullHandler, which drops every record until the
    # application says where they go; here the relay is the application, and stderr is its log.
    from inbox_core.observability import configure_logging

    configure_logging(
        service="zalo", client=os.environ.get("INBOX_CORE_CLIENT", ""), env=os.environ
    )
    settings = ZaloSettings.from_env()
    relay = settings.build(httpx.Client())
    uvicorn.run(
        create_app(relay, settings.admin_token),
        host=os.environ.get("INBOX_CORE_ZALO_HOST", "0.0.0.0"),  # noqa: S104
        port=int(os.environ.get("INBOX_CORE_ZALO_PORT", "8091")),
        access_log=False,
    )
