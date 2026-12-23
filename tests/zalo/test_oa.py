"""The Official Account adapter: webhook signature, event reading, PKCE and token pairs."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from inbox_core.zalo import oa
from inbox_core.zalo.model import ZaloError
from tests.zalo.fakes import APP_ID, APP_SECRET, OA_ID, OA_SECRET, FakeOpenApi, oa_signature, s256

BODY = json.dumps(
    {
        "app_id": APP_ID,
        "event_name": "user_send_text",
        "timestamp": "1750316131602",
        "sender": {"id": "u-1"},
        "recipient": {"id": OA_ID},
        "message": {"msg_id": "m-1", "text": "Xin chào"},
    }
).encode()


# Computed once, outside the code, from Zalo's rule (sha256 over app id, raw body, timestamp and the
# OA secret key) for the made-up values above; the code and the fake are both held to it.
KNOWN_SIGNATURE = "e55c3b96ef5fea9bcd2788f27d7b4a332483624b129526286cb7d4bfb9fc5c4a"


def sign(raw: bytes, stamp: str = "1750316131602") -> str:
    return oa_signature(raw.decode(), stamp)


class TestTheWebhookSignature:
    def check(self, header: str | None, raw: bytes = BODY, stamp: str = "1750316131602") -> bool:
        return oa.signature_matches(
            header, app_id=APP_ID, raw_body=raw, timestamp=stamp, oa_secret=OA_SECRET
        )

    def test_a_fixed_vector_is_the_digest_both_the_code_and_the_fake_use(self) -> None:
        assert oa.signature_for(APP_ID, BODY, "1750316131602", OA_SECRET) == KNOWN_SIGNATURE
        assert sign(BODY) == KNOWN_SIGNATURE

    def test_the_documented_digest_passes_with_or_without_a_mac_prefix(self) -> None:
        assert self.check(sign(BODY))
        assert self.check("mac=" + sign(BODY))

    def test_a_changed_body_timestamp_or_secret_fails(self) -> None:
        assert not self.check(sign(BODY), raw=BODY + b" ")
        assert not self.check(sign(BODY), stamp="1750316131603")
        assert not oa.signature_matches(
            sign(BODY), app_id=APP_ID, raw_body=BODY, timestamp="1750316131602", oa_secret="other"
        )

    def test_a_missing_header_fails(self) -> None:
        assert not self.check(None)
        assert not self.check("")


class TestReadingAnEvent:
    def test_a_customers_text_names_the_customer_and_the_account(self) -> None:
        event = oa.parse_event(json.loads(BODY))
        assert event is not None
        assert (event.kind, event.text, event.user_id, event.oa_id, event.echo) == (
            "text",
            "Xin chào",
            "u-1",
            OA_ID,
            False,
        )

    def test_an_echo_of_what_the_account_sent_names_the_customer_it_went_to(self) -> None:
        event = oa.parse_event(
            {
                "event_name": "oa_send_text",
                "timestamp": "1750316131602",
                "sender": {"id": OA_ID},
                "recipient": {"id": "u-1"},
                "message": {"msg_id": "m-2", "text": "Đã nhận"},
            }
        )
        assert event is not None
        assert (event.echo, event.user_id, event.oa_id) == (True, "u-1", OA_ID)

    def test_an_image_carries_its_address(self) -> None:
        event = oa.parse_event(
            {
                "event_name": "user_send_image",
                "timestamp": "1750316131602",
                "sender": {"id": "u-1"},
                "recipient": {"id": OA_ID},
                "message": {
                    "msg_id": "m-3",
                    "attachments": [
                        {"type": "image", "payload": {"url": "https://f.zdn.vn/a.jpg"}}
                    ],
                },
            }
        )
        assert event is not None
        assert (event.kind, event.media_urls) == ("image", ("https://f.zdn.vn/a.jpg",))

    @pytest.mark.parametrize(
        "body",
        [
            {"event_name": "follow", "sender": {"id": "u"}, "recipient": {"id": "o"}},
            {"event_name": "user_send_text", "message": {"msg_id": "m"}},
            {"event_name": "user_send_text", "sender": {"id": "u"}, "message": {}},
        ],
    )
    def test_events_that_are_not_messages_are_not_relayed(self, body: dict[str, object]) -> None:
        assert oa.parse_event(body) is None


class TestSignInWithPkce:
    def test_the_challenge_matches_the_rfc_7636_example_in_the_code_and_the_fake(self) -> None:
        verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
        challenge = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
        assert oa.challenge_for(verifier) == challenge
        assert s256(verifier) == challenge

    def test_a_new_pair_is_a_valid_length_verifier_with_its_challenge(self) -> None:
        verifier, challenge = oa.new_pkce()
        assert 43 <= len(verifier) <= 128
        assert challenge == oa.challenge_for(verifier)

    def test_the_approval_page_names_the_app_the_return_address_and_the_challenge(self) -> None:
        url = oa.authorize_url(APP_ID, "https://relay.example.com/zalo/oa/callback", "chal", "st")
        parts = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        assert (parts.netloc, parts.path) == ("oauth.zaloapp.com", "/v4/oa/permission")
        assert query == {
            "app_id": APP_ID,
            "redirect_uri": "https://relay.example.com/zalo/oa/callback",
            "code_challenge": "chal",
            "code_challenge_method": "S256",
            "state": "st",
        }


class TestTokenPairs:
    def client(self, fake: FakeOpenApi) -> oa.OAuthClient:
        return oa.OAuthClient(
            APP_ID, APP_SECRET, httpx.Client(transport=httpx.MockTransport(fake.handle))
        )

    def test_a_code_with_its_verifier_gives_a_pair_and_a_refresh_gives_the_next(self) -> None:
        fake = FakeOpenApi()
        verifier, challenge = oa.new_pkce()
        fake.challenges["x"] = challenge
        first = self.client(fake).exchange("good-code", verifier)
        assert (first.access_token, first.refresh_token, first.expires_in) == (
            "access-1",
            "refresh-1",
            90000,
        )
        second = self.client(fake).refresh(first.refresh_token)
        assert second.refresh_token == "refresh-2"

    def test_a_refresh_token_works_once(self) -> None:
        fake = FakeOpenApi()
        fake.refresh = "refresh-0"
        self.client(fake).refresh("refresh-0")
        with pytest.raises(ZaloError):
            self.client(fake).refresh("refresh-0")

    def test_the_wrong_verifier_gets_nothing(self) -> None:
        fake = FakeOpenApi()
        fake.challenges["x"] = oa.new_pkce()[1]
        with pytest.raises(ZaloError):
            self.client(fake).exchange("good-code", "not-the-verifier-" + "v" * 30)

    def test_the_tokens_never_show_in_repr_or_in_an_error(self) -> None:
        fake = FakeOpenApi()
        pair = self.client(fake).refresh("refresh-0")
        assert pair.access_token not in repr(pair)
        assert pair.refresh_token not in repr(pair)
        with pytest.raises(ZaloError) as raised:
            self.client(fake).refresh("refresh-0")
        assert "refresh-0" not in str(raised.value)
