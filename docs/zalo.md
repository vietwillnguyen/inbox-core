# Zalo

This is how inbox-core reaches customers on Zalo, and what it costs, needs and risks.
Chatwoot has no Zalo inbox, so inbox-core adds a small program, the relay, beside Chatwoot.
The relay passes each Zalo message into a Chatwoot inbox and sends the replies written there back to Zalo.
It writes no answers of its own: staff and the assistant work in that inbox as in any other, and the service reads its channel kind as `zalo`.

One relay runs for every client.
A client joins while it runs, by giving the relay its Zalo bot token or when its Official Account administrator approves the app.
Nothing rebuilds an image or replaces a server.

The relay never uses `zca-js` or any library that signs in as a person.
Zalo's terms of use (clause 4.7) forbid signing in with software Zalo has not approved, and such a library holds a person's whole account.
Only Zalo's two official APIs are used.

## The two routes

| | Zalo Bot Platform | Official Account (OA) API v3 |
| --- | --- | --- |
| Who creates it | Anyone adult or any lawfully established organisation, in the Zalo app | A Vietnamese registered organisation with a verified Official Account |
| Cost | Basic plan is free: 3 bots, 50 people per bot, 3,000 messages a month. Pro is listed at 129,000 VND a month, "coming soon" | The OA's Growth package, 2,500,000 VND a year |
| Join at run time by | The client's bot token | The OA administrator approving the app |
| Webhook check | `X-Bot-Api-Secret-Token` equals the secret the relay set | `X-ZEvent-Signature`: SHA-256 of app id, raw body, timestamp and the app's OA secret key |
| Send | `sendMessage`, up to 2,000 characters | `POST /v3.0/oa/message/cs`, up to 2,000 characters |
| Limits | A used-up monthly quota is error 429 | A reply is refused 7 days after the customer's last message |
| Customer's first contact | The customer starts a chat with the bot | The customer follows or messages the OA |

The bot's monthly quota and the OA's package are Zalo's, and Zalo's prices apply.
An OA reply sent more than 48 hours after the customer's last message costs 55 VND each beyond the first 500 a month, while the relay sends replies up to 168 hours after it, so a slow reply can cost money.
Prices are as Zalo's pages showed them in December 2026; check them before quoting a client.

The bot route is built to be tested live first, on a free bot.
The Official Account route is then added for a client that has a verified account.

## Vietnam data rules

Zalo's platform policy (clause 4.2) requires processing and storage on servers in Vietnam, and the Zalo Platforms data agreement says personal data must be received within Vietnam.
inbox-core's hosted server runs in Sydney.
The relay keeps customers' messages only until they are in Chatwoot, encrypted, and keeps no text afterwards, but Chatwoot and the assistant are in Sydney.
Whether that satisfies Zalo is not settled by this code.
Settle it with Zalo before a client's customers write on Zalo, and add Zalo's operator and the model provider as recipients in the client's privacy notice and transfer assessment.
The bot route also requires telling people before they start talking to the bot that it is automated.
The assistant's disclosure line comes only before its first automatic reply, which is after the customer has written, so it does not meet that rule alone.
Telling people beforehand, for example in the bot's description, is a step of the Zalo Bot go-live that this code does not do.

## What the relay does

- **Inbound:** the webhook handler checks the request, writes the event, encrypted, to a queue and answers at once. Zalo's OA webhook needs an answer within 2 seconds. A worker then writes the message into the client's Chatwoot inbox, creating the contact and conversation on a customer's first message. A failed attempt is retried after 10 seconds, 30 seconds and so on, six times; `/healthz` answers 503 while any event has given up or any client waits for a webhook or an approval.
A message that gave up stays in the queue, encrypted, until `POST /admin/retry` gives every one a fresh start or someone deals with it.
- **Message kinds:** text and links arrive as text. Images, files, stickers, voice and anything else Zalo does not pass on arrive as a placeholder such as `[Image]`, marked so the assistant never reads it as a question and a person sees it. Images and files are downloaded only from Zalo's own hosts over HTTPS (`ZALO_MEDIA_HOSTS`) and attached.
- **Outbound:** Chatwoot's inbox webhook reaches the relay for every outgoing public message from a person or the assistant. Replies longer than 2,000 characters are cut at a paragraph, line, sentence or word and sent in order. Files written in Chatwoot are not sent to Zalo; a private note says so. Group chats are not relayed.
- **A person's reply typed in Zalo:** the OA's `oa_send_*` events, from a reply typed in the Zalo app, are written into Chatwoot as an outgoing message marked `external_echo`, which the service counts as a person's reply and pauses the assistant. The echo of a reply the relay itself sent is recognised and not written twice.
- **A used-up bot quota (error 429):** the conversation gets the `handoff` label, is opened for staff and gets a private note saying why.
- **The 7-day window:** the relay refuses a reply more than 168 hours after the customer's last message, with a private note, and the OA inbox is made with an `agent_reply_time_window` of 168 hours so Chatwoot's own window matches.
- **Tokens:** an OA's access and refresh tokens are stored encrypted. The refresh token is single use, so each new pair is stored, committed, before the new access token is used.
- **Logs:** message text and tokens never reach a log. The relay logs client names, kinds, ids, Zalo error codes and counts, to standard error at INFO and above. The HTTP library's own request log is turned down because a Bot Platform address contains the bot's token.

## Settings

| Variable | Holds |
| --- | --- |
| `CHATWOOT_URL` | The Chatwoot API address the relay calls |
| `INBOX_CORE_ZALO_PUBLIC_ORIGIN` | The relay's public `https` origin, where Zalo reaches it, and Chatwoot too unless the next one is set |
| `INBOX_CORE_ZALO_CHATWOOT_HOOK_ORIGIN` | Optional: the origin Chatwoot's inbox webhook calls instead, such as `http://zalo-relay:8091` when Chatwoot reaches the relay on a private network; plain `http` is allowed there |
| `INBOX_CORE_ZALO_DATABASE_URL` | The relay's database (its own tables) |
| `INBOX_CORE_ZALO_ENCRYPTION_KEYS` | Keys for stored tokens and queued text, as `python -m inbox_core.crypto generate-key` makes them |
| `INBOX_CORE_ZALO_ADMIN_TOKEN` | At least 32 characters; the bearer token for adding and pausing clients |
| `ZALO_APP_ID`, `ZALO_APP_SECRET`, `ZALO_OA_SECRET` | The one Zalo app every Official Account client approves; all three or none |
| `ZALO_MEDIA_HOSTS` | Optional comma-separated host suffixes customers' files may be fetched from (default: Zalo's) |

Run it with `python -m inbox_core.zalo` from the same image as the service.
Zalo needs a public address for three routes: `/zalo/bot/<client>`, `/zalo/oa/webhook` and `/zalo/oa/callback`.
Chatwoot needs to reach `/zalo/chatwoot/<client>/<token>`, at the public origin or at `INBOX_CORE_ZALO_CHATWOOT_HOOK_ORIGIN`.
Keep `/admin/...` and `/healthz` private if you can.
The multi-client host runs the relay for every client, with only Zalo's three routes public: see [the Zalo relay](hosted.md#the-zalo-relay).

## Adding a client at run time

Each client's Chatwoot account needs an administrator's API token, and optionally the id of its assistant's agent bot (`agent_bot_id`), which the relay attaches to the new inbox.

**A bot.** The client creates a bot in the Zalo app and gives you its token.

```sh
curl -X POST "$RELAY/admin/clients/bot" -H "Authorization: Bearer $ADMIN" \
  -H 'Content-Type: application/json' \
  -d '{"name": "alpine", "account_id": 1, "chatwoot_token": "...", "bot_token": "...", "agent_bot_id": 3}'
```

The relay checks the token with `getMe`, makes an inbox named Zalo, and points the bot's webhook at itself with a fresh secret.

**An Official Account.** Set the app's webhook address to `$RELAY/zalo/oa/webhook` and its callback address to `$RELAY/zalo/oa/callback` in Zalo's developer console, and give the app's OA secret key to the relay.

```sh
curl -X POST "$RELAY/admin/clients/oa" -H "Authorization: Bearer $ADMIN" \
  -H 'Content-Type: application/json' \
  -d '{"name": "river", "account_id": 2, "chatwoot_token": "...", "agent_bot_id": 3}'
```

The answer holds `approval_url`. The OA's administrator opens it and approves the app; Zalo sends them back to the callback and the client is active. An approval link is good for 30 minutes and one use; `POST /admin/clients/<name>/approval` makes another.
`POST /admin/clients/<name>/pause` and `/resume` stop and restart a client (a resumed bot sets its webhook again); `GET /admin/clients` lists them.

## Delivery mode

A conversation the relay opened is read as channel kind `zalo`, so a client sets its mode like any channel: `[delivery.channels] zalo = "draft"`, or by the inbox's id.
The relay marks each conversation it opens with the attribute `inbox_core_channel` set to `zalo`, and only a marked conversation has that kind.
Any other API inbox in the account has no kind and takes its own inbox's mode, else the mode for every channel.
The draft tab's "try a message" box reads an inbox's kind from the inbox alone, so it does not apply the Zalo mode; real conversations do.
The assistant replies only as its mode allows; the relay carries whatever reaches the inbox.
A quick reply's menu and its fixed answer go out in `draft` mode too; Zalo draws no buttons, so the menu is numbered lines and a bare number is a tap ([quick-replies.md](quick-replies.md#what-each-channel-draws)).

## Tests

`uv run pytest tests/zalo` runs the relay over a fake of each Zalo API and a fake Chatwoot API inbox, with no network.
`uv run pytest -m e2e tests/e2e/test_13_zalo.py` runs it against the real local Chatwoot stack (`deploy/chatwoot/stack.sh up`), with only Zalo faked.
`deploy/tests/hosted_zalo_e2e.sh` runs it on the multi-client host in Docker, through the proxy, with the same fakes served over TLS as Zalo's hosts.

## What only a live test shows

The fakes follow Zalo's published documentation, which can differ from what Zalo sends.
Before a client goes live, send real messages from a test bot and then a test Official Account and confirm: the webhook bodies parse (the bot samples are from the documentation; the OA field names should be checked against a real event), Zalo accepts the replies, an OA token refreshes, `agent_reply_time_window` takes effect in this Chatwoot version, Chatwoot can reach the relay's address, and Zalo's media addresses are on the allowed hosts.
