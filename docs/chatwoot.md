# The Chatwoot connection

`inbox-core[chatwoot]` runs the core as a Chatwoot agent bot.
A visitor writes in Chatwoot's website widget (or any inbox the bot is connected to), Chatwoot sends the bot a webhook, and the service takes the message through the core: guard, triage, handle, deliver, hand off.
Held drafts are reviewed in a tab inside the Chatwoot conversation.

It is pinned to Chatwoot Community Edition **v4.20.3** (`chatwoot/chatwoot:v4.20.3-ce`).
Everything below about Chatwoot's behaviour was read from that release's source and checked against a running instance; upgrade on purpose and re-run the end-to-end suite when you do.

## Run it locally

```sh
./deploy/chatwoot/stack.sh up
```

That one command writes throwaway secrets to `deploy/chatwoot/.local/` (gitignored), starts Postgres, Redis, Chatwoot's rails and sidekiq processes, seeds a made-up organisation (an account, an administrator, a volunteer agent, a website inbox, the agent bot, labels, the draft tab and the service-down rule), builds and starts the inbox-core service and a page with the widget on it, and waits until each answers.
The seed is three files run as one for a single client: `seed_common.rb` (helpers), `seed_installation.rb` (the installation: super admin, Meta, Instagram, Google, mail, brand, sign-up off) and `seed_account.rb` (one client: account, its own administrator, bot, tab, labels, rules).
[The multi-client host](hosted.md) runs the installation seed once and the account seed once per client.
On a machine that already has the images it takes under two minutes.

| What | Where |
|---|---|
| Agent dashboard | http://127.0.0.1:3910 (sign-ins in `deploy/chatwoot/.local/people.env`) |
| A visitor's page with the widget | http://localhost:3911 |
| The inbox-core service | http://127.0.0.1:3912 (`/healthz`, `/metrics`, `/tab`) |

The compose project is `inboxcore` and every port is published on 127.0.0.1 only.
For a second copy on one machine, set `STACK_PROJECT` and the three ports (`CHATWOOT_PORT`, `DEMO_PORT`, `SERVICE_PORT`) for every `stack.sh` command; the end-to-end suite reads them back from `.local/stack.env`.
The project's volumes are shared by every copy of the repository on the machine, while the secrets are in this copy's `.local/`: a copy whose `.local/` is new (another checkout, or `.local/` deleted) cannot open a database an earlier bring-up made, and `up` stops at once saying so.
Run `stack.sh destroy` to delete that data and start afresh, or use another `STACK_PROJECT`.
The visitor page uses `localhost` and the dashboard `127.0.0.1` on purpose: browsers share cookies across the ports of one host name, so clearing a visitor's cookies would otherwise sign the agent out.

The local stack's seed sets the hand-off rule (to the administrator) as well as `INBOX_CORE_ASSIGNEE_ID` (the volunteer), to check that the two do not both notify, and no business hours; the demo bundle sets the rule and business hours, and no `INBOX_CORE_ASSIGNEE_ID`.

Other commands: `stack.sh mode off|draft|auto` restarts the service in that delivery mode, and `stack.sh mode auto email=draft inbox:12=off` in that mode with a mode for a kind of channel and for an inbox by its id beside it ([Delivery mode by channel and inbox](#delivery-mode-by-channel-and-inbox)), `stack.sh seed` runs the seed again (after connecting a Messenger, Instagram, WhatsApp or email inbox), `stack.sh stop-service` and `start-service` take the service away to see Chatwoot's fallback, `stack.sh retention DAYS` runs the retention job, `stack.sh logs`, `stack.sh status`, `stack.sh down` (stop, keep the data) and `stack.sh destroy` (delete this project's volumes, after asking).

The local stack uses the worked example's deterministic keyword stand-in (`INBOX_CORE_CLASSIFIER=example-keywords`), which is not a model, and the example's configuration with its daily cap of 40 automatic sends raised to 1000, so the end-to-end suite can run many times in a day.
When a cap is reached the core holds the reply, and in Chatwoot that shows as a `draft-pending` conversation for a person, not as silence.
For a real deployment set `INBOX_CORE_CLASSIFIER=litellm` (the default), install the `litellm` extra and provide the provider key, and point `INBOX_CORE_CONFIG` and `INBOX_CORE_KNOWLEDGE` at the client's own files.

## Settings

| Variable | Meaning |
|---|---|
| `CHATWOOT_URL` | Chatwoot's API base as the service reaches it (`http://rails:3000` in compose) |
| `CHATWOOT_ORIGIN` | The origin agents' browsers load Chatwoot from; the only page allowed to frame the draft tab |
| `INBOX_CORE_PUBLIC_ORIGIN` | The origin browsers load this service from; state-changing tab requests must come from it |
| `CHATWOOT_ACCOUNT_ID`, `CHATWOOT_BOT_TOKEN`, `CHATWOOT_BOT_SECRET` | The account, and the agent bot's access token and webhook secret |
| `INBOX_CORE_WEBHOOK_PATH_TOKEN` | At least 24 characters; the bot's webhook URL is `/chatwoot/webhook/<token>` |
| `INBOX_CORE_TAB_SECRET` | At least 32 characters; signs draft-tab sessions |
| `INBOX_CORE_TAB_SESSION_SECONDS` | How long a tab sign-in lasts; default 1800, between 60 and 28800 |
| `INBOX_CORE_DATABASE_URL`, `INBOX_CORE_ENCRYPTION_KEYS` | The core's SQL store and its key setting (required: the store is the draft queue) |
| `CHATWOOT_HISTORY_TOKEN` | Optional: the access token of a dedicated agent who belongs only to the client's inboxes (never an administrator's: the service never holds one), needed when the client config sets `[history]` or `[suggestions] enabled = true`, or a console publish turns either on (a bot's token may not list messages). The deployment creates it for a client whose file sets either setting. The service will not start a version with either on and no key held: it tries the next older saved version, then the client file, and alerts the operator that a version was skipped; a console publish that turns history or suggested answers on takes it typed into the secret store (see [Reading the conversation so far](#reading-the-conversation-so-far) and [Suggested answers](#suggested-answers-from-peoples-replies)) |
| `INBOX_CORE_ASSIGNEE_ID` | Optional agent id that hand-offs and held drafts are assigned to. The service assigns right after it opens the conversation, so Chatwoot notifies that agent of the assignment, and it adds the label `inbox-core-assigns`, so the seed's hand-off rule stands down. A hand-off whose Who answers row has its own Chatwoot rule is that rule's instead, and the service does not assign it (see [Telling a person](#telling-a-person)) |
| `INBOX_CORE_MODE` | Optional runtime override of the delivery mode for every channel; anything unknown reads as `off` |
| `INBOX_CORE_MODE_CHANNELS`, `INBOX_CORE_MODE_INBOXES` | Optional runtime overrides for a kind of channel and for an inbox, as `web_widget=auto,email=draft` and `12=off` (see [Delivery mode by channel and inbox](#delivery-mode-by-channel-and-inbox)); an entry that is not a channel kind or inbox id with `off`, `draft` or `auto` stops the service at start-up |
| `INBOX_CORE_CLASSIFIER`, `INBOX_CORE_CONFIG`, `INBOX_CORE_KNOWLEDGE`, `INBOX_CORE_AUDIT_PATH` | See above |
| `INBOX_CORE_GOLDEN` | Optional: the client's golden set, a file path (a deploy names the client's `golden.toml` here when the client's commit has one: [docs/aws.md](aws.md#the-clients-test-file), [docs/hosted.md](hosted.md#the-client-list)), imported at start-up as the golden cases kept with each settings version, which a draft is tested against before publishing; a draft that lets the assistant answer more is published only once that test passes (see [Settings you can change while it runs](#settings-you-can-change-while-it-runs)). The judge is the service's own model with its key and gateway; `INBOX_CORE_JUDGE_MODEL` names another |
| `INBOX_CORE_SYNC_READ_KEY` | Optional, at least 32 characters: turns on `GET /tab/sync/knowledge-sources`, which answers the nightly knowledge sync, to a request that sends this key as a bearer token, with the running settings version's `knowledge.sources` and its version number, nothing else. Unset, the address answers 404 and the sync reads the organisation's file ([knowledge-sync.md](knowledge-sync.md#how-the-sync-gets-the-list)). The demo bundle and the multi-client host make and set it for each stack or client |
| `INBOX_CORE_KNOWLEDGE_CHANGED` | Optional: when the knowledge last changed, as a UTC time such as `2026-12-23T23:45:00Z`. The Knowledge view shows it when no status file is kept. The deploy agents set it from the pinned client commit's time |
| `INBOX_CORE_KNOWLEDGE_STATUS`, `INBOX_CORE_SOURCE_REQUESTS`, `INBOX_CORE_IDENTITY_REQUESTS` | Optional files for the tab's console (see [The console](#the-console)): the JSON that `python -m inbox_core.knowledge sync --status` writes, and the lines of JSON where links an administrator adds, and name or icon changes they ask for, are kept until a person acts on them |
| `INBOX_CORE_MODEL` | With `litellm`, the model both the classifier and the grounded answer call; default Gemini Flash-Lite (`gemini/gemini-3.5-flash-lite`) |
| `INBOX_CORE_HOST_STEP_SOCKET` | Optional: the Unix socket of the host's step broker (`deploy/chatwoot/step_broker.py`), through which the console renames the bot, attaches or detaches it for an inbox and saves a secret. Without it the console changes none of those and says so ([Chatwoot and the secret store](#chatwoot-and-the-secret-store)) |
| Whatever `[notifications]` names | With a `[notifications]` section in the client config, the service announces hand-offs and held drafts through Apprise; each `${VARIABLE}` in its URLs is read from the environment and the console's secret store, and never names one of the service's own `INBOX_CORE_*` or `CHATWOOT_*` variables (see [Telling a person](#telling-a-person)) |
| `INBOX_CORE_ALERT_URL` | Optional: the operator's Apprise URL, such as a Discord webhook. Hand-offs and held drafts are announced there too (beside the client's own URLs, or with `hand_off` and `draft_held` when the client has none), and so is a classifier that cannot be reached, once a UTC day: the model gateway's spent-budget refusal as `model_budget`, anything else as `model_unavailable` (`inbox_core.alerts`). A URL Apprise refuses is logged as a warning and operator alerts are off; the service still starts |
| `INBOX_CORE_MODEL_API_BASE`, `INBOX_CORE_MODEL_API_KEY` | Optional: a LiteLLM gateway and its key, with `INBOX_CORE_MODEL` set to `litellm_proxy/<model group>`; without them LiteLLM calls the provider with the key in its own variable |
| `INBOX_CORE_EMBEDDING_MODEL`, `INBOX_CORE_EMBEDDING_TIMEOUT` | Optional: a LiteLLM embedding model, such as the gateway route `litellm_proxy/embedding`, which turns retrieval answers into hybrid search (keyword and embedding lists fused, see [knowledge-sync.md](knowledge-sync.md#hybrid-search)); it uses `INBOX_CORE_MODEL_API_BASE` and `INBOX_CORE_MODEL_API_KEY`. Unset, retrieval is keyword search alone. The timeout is the seconds one question's embedding may take, default 3; past it the answer uses keyword passages. Each question and each knowledge entry's text is sent to the embedding model's provider, so the client's published privacy wording must say so first |
| `INBOX_CORE_MODEL_TIMEOUT` | Optional: how many seconds each model call may take, above 0 and at most 300; unset, 10 for the classifier, 15 for the answer and 30 for the golden-set judge. Behind a gateway that falls back from one route to the next, set it above every route's own timeout together, as the demo does, or a route that hangs hands the message to a person before the next route answers |

### Delivery mode by channel and inbox

The delivery mode (`off`, `draft` or `auto`) may differ by kind of channel and by inbox, so the website chat can answer on its own while an email inbox holds every answer in the draft tab.
The client sets it in its `client.toml`, under `[delivery.channels]` (`web_widget`, `messenger`, `instagram`, `whatsapp`, `email`, `zalo`) and `[delivery.inboxes]` (a Chatwoot inbox by its id, the number in its settings page's address), beside `[delivery] mode` for every other channel.
The three runtime settings above override it in the same shape.

`INBOX_CORE_MODE=off` stops every message, whatever any channel or inbox setting says, in the runtime settings or the client's.
Otherwise the order, for each message:

1. The runtime settings, if any of them names the message's inbox, its kind of channel, or every channel: the inbox's, else the channel's, else `INBOX_CORE_MODE`.
2. Otherwise the client's `[delivery]`, in the same order: `inboxes`, then `channels`, then `mode`.

So `INBOX_CORE_MODE` alone overrides the client's per-channel table too, and `INBOX_CORE_MODE=off` is a kill switch with no exceptions.
The client's own `mode = "off"` is not: its `channels` and `inboxes` still win over it.
The trade-off is in [design.md](design.md#a-mode-per-channel-and-per-inbox).

Each audit record says the mode that applied and where it came from (`mode_from`, such as `override channel email`), and the staff note on an answered, held or handed-off conversation says it in words.
The draft tab shows the mode of the conversation's inbox above its drafts, and refuses to send a draft from an inbox whose mode is `off`.
`python -m inbox_core.chatwoot modes --inbox 12:Channel::Email`, run with the service's own settings (the newest saved version in the database `INBOX_CORE_DATABASE_URL` names, else the mounted file), prints the mode for every channel, each kind of channel and each inbox named, as JSON.

Chatwoot itself needs `SAFE_FETCH_ALLOW_PRIVATE_NETWORK=true` when the service is on a private network (SafeFetch blocks private addresses otherwise), and the stack sets `DISABLE_TELEMETRY=true` and `ENABLE_ACCOUNT_SIGNUP=false`.

## Webhook authenticity

Chatwoot v4.20.3 signs every agent-bot webhook (`lib/webhooks/trigger.rb`): `X-Chatwoot-Signature: sha256=` HMAC-SHA256 of `"{X-Chatwoot-Timestamp}.{raw body}"` under the bot's secret, plus a random `X-Chatwoot-Delivery` id per job.
The webhook guide documents the scheme for account webhooks; that agent bots use it is from the source and was confirmed live.
A unit test checks the service's computation against a value computed inside the pinned image with Chatwoot's own Ruby expression.

The service checks, before reading the body: the unguessable path token (constant time), the signature over the exact raw bytes (constant time), a timestamp within five minutes either way, and that the delivery id has not been seen in this process.
Anything that fails is answered 401 with a fixed phrase and counted by reason at `/metrics`; a body that is not valid JSON counts as `malformed`.

It then re-reads the conversation with the bot's token.
A bot token may not list a conversation's messages (`BOT_ACCESSIBLE_ENDPOINTS` in `app/controllers/concerns/access_token_auth_helper.rb` allows only conversation `show`, status, typing, priority, custom attributes, message `create`, assignments and labels), so the check uses what `show` returns: the conversation must be in this account, the message id must not be newer than Chatwoot's latest message, and when the message is the latest (the usual case) Chatwoot's copy must agree that it is incoming from a contact (or, for a staff reply, outgoing from a user) and not private, and Chatwoot's text is the one the core reads.

Residual risk, plainly:

- With the bot secret and the path token, someone can forge a webhook for a message that is not the conversation's latest; the core would act on that text in that conversation (an answer or a hand-off to the real visitor). Keep both secrets as secret as the bot token, which already lets its holder post as the bot.
- The delivery-id replay check is per process. A replay inside the five-minute window to another process is caught by the core's dedupe on Chatwoot's message id, so it does nothing.
- Chatwoot writes the webhook URL, path token included, to its log at `warn` when delivery fails (the end-to-end suite pins this). The signature check does not depend on the path token.

The service answers every verified webhook 200 and works in the background, and never answers 429 or 500: Chatwoot retries those and logs the whole payload, visitor text included, at `warn` (`app/jobs/agent_bots/webhook_job.rb`).
Do not put a proxy in front of it that can answer 500 or 429 on its behalf.

## What the bot does with an event

- An incoming, non-private message from a contact goes through `Pipeline.process`.
  One with attachments and no text (a photo, voice note or sticker) is handed to a person with the holding message rather than dropped as empty; the core reads only how many attachments there were, never a file.
- An outgoing, non-private message from a user (a person in the dashboard) is "a person replied": `Pipeline.person_replied`, after which the bot stays silent in that conversation until resumed.
  A reply in a `pending` conversation opens it first, since a person now owns it.
  So is a reply staff typed outside Chatwoot, in Meta Business Suite or the Facebook or Instagram app, which Chatwoot records from Meta's echo as an outgoing message with no sender and `content_attributes.external_echo` ([messenger.md](messenger.md#what-inbox-core-does-on-messenger)).
  The exception is an echo with no text on Messenger or Instagram, which is counted as ignored and does not pause the bot; a WhatsApp Business app echo with no caption still does.
- A resolved conversation (`conversation_resolved`: an agent, an automation, or the visitor pressing "End conversation" in the widget) is finished: the bot takes the visitor's next message there again, as Chatwoot itself expects when it puts that message in the bot's queue (`pending`).
  Chatwoot sends the resolution and the next message as separate webhooks, and either may be handled first, so the service resumes the conversation from whichever comes first: the resolution, while Chatwoot still says `resolved` or `pending`, or a visitor message in a paused conversation that Chatwoot has put back in `pending`.
  A person marking a paused conversation pending gives it back to the bot the same way.
- A visitor message in a conversation that was handed off and that nobody has answered for `delivery.reengage_after_hours` (12 by default) is the bot's for that message: it answers what it can, leaving the conversation handed off so the person is still reminded, or sends a short note that the visitor has not been forgotten and hands the conversation off again, which notifies the assignee again and starts a new quiet period (see "Stepping back in after an unanswered hand-off" in [design.md](design.md)).
  "Nobody has answered" is the service's record of Chatwoot's own events: a reply in the dashboard, or one typed in Meta's apps and echoed, pauses the conversation for that person, and a conversation a person replied in is never stepped back into.
- "Are you a bot?" and its usual English and Vietnamese forms get a fixed, honest answer (an automated assistant for the organisation; a person can take over), with no model call and no hand-off.
- A client that sets `[delivery.disclosure]` has its line before the bot's first automatic reply in a conversation, and again after a person had the conversation or after `delivery.disclosure_after_hours` (24 by default) without one, on Messenger, Instagram and the website chat alike (see "Saying the assistant is automated" in [design.md](design.md)).
- A client with `[quick_replies]` has taps and matching messages answered from one knowledge entry before the classifier ([quick-replies.md](quick-replies.md)).
  A website tap arrives as Chatwoot's signed `message_updated` for an `input_select` message the service posted, with `submitted_values`; the service reads it only for a menu it stored and a value that menu offered.
- Everything else is ignored and counted: the bot's own messages, private notes, activity and template messages, other outgoing messages with no sender (automations), a `message_updated` that is not a tap, other status changes and `webwidget_triggered`.

The widget shows the visitor "Agent is typing" while a conversation is `pending` and the visitor wrote last.
So a message left for a person (who replied or was handed it) in a `pending` conversation opens the conversation in agents' queues.
A person's reply opens it before the pause is recorded; if Chatwoot will not open it, the reply is retried and the pause is not recorded.
An automated or dropped message, which needs no reply, changes no status, so the indicator stays until the visitor writes again.
Snoozing would put the conversation in agents' queues when the visitor writes again (`Message#reopen_conversation` opens a snoozed conversation), and resolving would show the visitor a finished conversation and, in an inbox with a satisfaction survey, send one.
That holds for the website chat, Messenger, Instagram and WhatsApp; an email inbox has no typing indicator and nobody watching, so machine mail there is labelled `automated` and resolved instead ([Machine mail](#machine-mail-is-closed)).

Every conversation the service processes gets the label `inbox-core`.
An answer the bot sends is the answer alone: the visitor never sees a source id or title.
With `delivery.show_sources = true` it ends with one line linking to the public pages of its sources that have one, such as `More: https://brambleford-tools.example/visit`, which the widget shows as a link (`19`); see "Sources" in [design.md](design.md).
`./deploy/chatwoot/stack.sh sources on|off` restarts the local service with the option on or off (off by default).
Right after it, the bot adds a private note (Chatwoot's `private: true` message, which the widget never shows) naming the knowledge entries the answer was based on, for example `Sources: TL-01 Opening hours.`, so a person reading the conversation later sees what it was based on.
A failed note is logged, recorded as `source_note` in the audit record's `handoff_failures`, and does not undo the answer.

A hand-off adds a staff-only note (fixed phrases, category, tier and reason, never the visitor's text), the labels `handoff`, the category and the row of the Who answers table that decided it (`route-topic-<topic>` or `route-rule-<row>`, see [Routing a hand-off by its row](#routing-a-hand-off-by-its-row)), and `inbox-core-assigns` when `INBOX_CORE_ASSIGNEE_ID` is set and no rule of the row assigns it, opens the conversation, and then assigns it to `INBOX_CORE_ASSIGNEE_ID` unless a rule of the row does.
A held draft adds a note naming its sources, `draft-pending` and the category, opens the conversation and assigns it the same way; the bot keeps it, so with one bot reply per conversation the next message is handed off.

Processing of one conversation is serialised by a lease in the core store, so two webhooks for one conversation cannot produce two replies, across processes too with a shared SQL database.

### Auto-resolve: a resolved conversation is the bot's again

Chatwoot can resolve conversations itself: Settings, Account settings, "Automatically resolve conversations" after a number of days or minutes of no activity (`auto_resolve_after`, in minutes; the live demo uses 7 days).
Its `Conversations::ResolutionJob` resolves each open conversation with no activity for that long, which sends the bot `conversation_resolved`, so the service gives the conversation back to the bot.
When the visitor writes again, Chatwoot reopens the conversation in the bot's queue (`pending`, `Message#reopen_resolved_conversation`), and the bot answers the message like any other.
`tests/e2e/test_10_followups.py` checks this against the local stack with Chatwoot's own job: a handed-off conversation, resolved by `Conversations::ResolutionJob` after its last activity was moved back, is `pending` again after the visitor's next message, and the bot answers it.

## Email

An email inbox works like the other channels: Chatwoot reads the mailbox, records each email as a message in a conversation, and sends the bot the same webhook; the bot's reply goes back as an email in the thread.
The demo's inbox is a Gmail mailbox, `vietnam.hearts.volunteering@gmail.com` for Vietnam Hearts, connected through Chatwoot's Google sign-in: Chatwoot polls it over IMAP every minute and sends as it through Gmail's SMTP, so replies come from the address the visitor wrote to and no sending domain is needed.
Staff read and answer email in the dashboard beside the website chat, Messenger and Instagram.

### What the connection does with an email

Chatwoot v4.20.3 records an email differently from a chat message, and the connection reads it accordingly (`inbox_core.chatwoot.email`):

- **The visitor's own words.** Chatwoot's `content` is the whole email, the quoted thread under the reply included.
  The connection reads the reply with the quoted part trimmed off, which Chatwoot keeps in `content_attributes.email.text_content.quoted` (or the HTML part's, for an email with no text part), the same text Chatwoot puts in `processed_message_content`.
  Read whole, the quoted thread would show the classifier the assistant's own earlier answers, prices included, and a long thread would trip the oversize guard.
  An email with nothing new above the quote reads as empty and is dropped.
- **The subject.** The subject (`content_attributes.email.subject`) goes to the core with the text, so a question written only in the subject is answered rather than dropped as empty.
- **Automatic replies.** Chatwoot flags an email with `Auto-Submitted` other than `no`, or `X-Autoreply: yes`, as `auto_reply` but still passes it to the bot.
  The connection drops it (`AutoSubmittedGuard`, reason `auto-submitted message`) before any other guard: an out-of-office message needs neither an answer nor a person, and answering one could start a loop between two machines.
- **No-reply senders and bulk mail.** Mail from an address that takes no replies (`no-reply@`, `noreply@`, `do-not-reply@`, `notifications-noreply@`, `mailer-daemon@` and the like) is dropped too (`AutomatedSenderGuard`, reason `no-reply sender`), with no model call.
  Either guard hands a security notice to a person instead of dropping it ([below](#machine-mail-is-closed)).
  The address is the one Chatwoot keeps in `content_attributes.email.from`: `Reply-To` if the mail has one, else `From`, so mail from a no-reply address whose replies go to a person is not dropped.
  The same guard drops mail carrying `List-Unsubscribe`, or `Precedence: bulk`, `list` or `junk`, but Chatwoot v4.20.3 keeps neither header: of the mail's headers it records only `X-Original-From`, `X-Original-Sender` and `X-Forwarded-For` (`MailPresenter#headers_data`).
  The connection reads the two from `content_attributes.email.headers` should a later Chatwoot keep them; until then a newsletter from an ordinary address goes to triage, whose `automated` category skips it.
- **Threading.** The email's `Message-ID` and `References` are kept with the message (`EmailDetails`); Chatwoot threads the reply itself (`In-Reply-To`, `References`, `Re:` subject).
- **Liquid.** Chatwoot renders Liquid (`{{ ... }}`, `{% ... %}`) in every message it creates, on every channel, with the contact, conversation and account as variables, and once more in an email's body.
  So every reply and note the connection posts is escaped first: Chatwoot renders the escaped text back to exactly what was written, and `{{ contact.name }}` in an answer is sent as those characters, not replaced.
  Text in backticks is left as it is, since Chatwoot never renders inside it.

### Machine mail is closed

Notifications, newsletters, receipts and out-of-office replies would otherwise wait in the bot's queue, unanswered, until someone resolved them by hand.
In an email inbox only, a message dropped as machine mail by its headers (above), or skipped by triage as the `automated` category, gets the label `automated` and its conversation is resolved.
A message in any other category the client marked `skip` gets no reply and its status is left unchanged, as in the website chat.
The label goes on first, so the conversation can be found under it even if resolving fails; a failure is logged and counted (`machine mail close failed` in the service's counters) and the message is not processed again.
If the sender writes in the same thread again, Chatwoot puts the conversation back in the bot's queue (`pending`), and the new message is handled like any other.
Once a message in that conversation is handled as anything but machine mail, the label `automated` comes off, so it marks only conversations closed as machine mail; a failure to take it off is logged and counted (`machine mail label removal failed`) and changes nothing else.

Security notices are the exception.
Machine mail whose subject is about security, a vulnerability, a sign-in or access to an account (`inbox_core.channels.email.is_security_notice`: words such as security, vulnerability, CVE, breach, sign-in, login, password, two-factor, verification code, API key or credentials) may be the one email someone must act on, such as a provider warning that a database table can be read by anyone.
So it is handed to a person instead of closed: the guard that recognised it hands it off with no model call, its reason `security or account notice;` followed by the guard's own, such as `security or account notice; no-reply sender`, and mail that triage skips gets reason `security or account notice; triaged automated`.
The hand-off is the usual one, under the client's fallback category: a private note, the `handoff` label, the conversation opened and assigned (to `INBOX_CORE_ASSIGNEE_ID`, or by the seed's hand-off rule), and the hand-off notification.
It is quiet: no holding message goes to the machine that sent it, which reads no reply, and answering an automatic sender could start a loop.
Only the subject is read, because the body of nearly every notification and newsletter mentions signing in or security somewhere; the words are English, so a notice whose subject says none of them is still closed.

A conversation a person has had is never closed this way, whatever arrives in it:

- Chatwoot must still have it in the bot's queue (`pending`): a hand-off, a held draft or a person opening it takes it out;
- no person has replied in it: Chatwoot's `first_reply_created_at`, set at a user's first public reply and never cleared;
- it carries none of `handoff`, `draft-pending`, `classifier-unavailable` or `inbox-core-unavailable`;
- the service's store has never seen it paused, handed off or left for a person, and no person sent a held draft in it (a draft goes out with the bot's token, so only the store knows a person chose it).

Each skip is counted as `machine mail kept: a person had it`.
An out-of-office reply to a person's answer therefore stays where it is, for that person to see.

Resolving sends nothing to the sender: Chatwoot sends a satisfaction survey only in an inbox with `csat_survey_enabled` (`CsatSurveyListener`), which an inbox starts with off, and the seed keeps it off on every email inbox on each run, since a survey there would be emailed to whatever sent the machine mail.
Chatwoot's `conversation_resolved` webhook then reaches the service, which finds nothing to resume.

The website chat, Messenger, Instagram and WhatsApp keep their rule: a skipped or dropped message changes no status there.

Email has no reply window and no length limit: a reply goes out as one message whenever it is sent.
Private notes (sources, hand-off notes) are never emailed.

### Connecting a Gmail mailbox (one time, by the owner)

These steps need someone who can sign in to the mailbox's Google account.
Nothing here puts the mailbox's password anywhere.
Chatwoot keeps the access Google grants (a refresh token for the whole mailbox) in its database.
v4.20.3 encrypts only mailbox passwords, so every inbox-core stack loads `deploy/chatwoot/email_tokens.rb` into Chatwoot, which encrypts these tokens too (`Channel::Email`, `provider_config`) with Chatwoot's own Active Record encryption keys; the seed encrypts tokens stored before it and stops if those keys are missing.
The keys are kept with the generated secrets and are in every backup beside the database, so a backup still reads and sends the mailbox's mail: it is kept as the client's mail itself would be.

1. **A Google Cloud OAuth client.** In the Google Cloud console (https://console.cloud.google.com), in a project for the demo:
   - **APIs & Services, OAuth consent screen**: user type **External**; app name the organisation's; add the scope `https://mail.google.com/` (with `email` and `profile`).
     That scope is the one Chatwoot asks for (`app/controllers/concerns/google_concern.rb`), and Google calls it restricted.
   - **Publish the app** so its status is **In production**.
     An app left in **Testing** gets a refresh token that dies 7 days after consent, so the inbox would need signing in again every week.
     Publishing without Google's verification is allowed for this use: the app is limited to 100 users over its life, and the mailbox's owner sees Google's "Google hasn't verified this app" screen once, when signing in.
   - **Credentials, Create credentials, OAuth client ID**: type **Web application**, with the authorized redirect URI `https://<chat host>/google/callback`, such as `https://inbox-core-chat.vnlabs.dev/google/callback` (Chatwoot's `FRONTEND_URL` followed by `/google/callback`).
     Locally it is `http://127.0.0.1:3910/google/callback`.
   - Keep the client ID and the client secret; the secret is shown once.
2. **Give Chatwoot the client.** Its ID (ending in `.apps.googleusercontent.com`) and secret are `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`:
   - on AWS, as the optional parameters `/inbox-core/demo/google-oauth-client-id` and `/inbox-core/demo/google-oauth-client-secret` (the `optional_parameters` output), created with `put_secret` ([aws.md, step 6](aws.md#6-the-model-keys-in-parameter-store)), then `sudo inbox-core-deploy redeploy` on the instance;
   - with the demo bundle elsewhere, in `deploy/demo/.env`, then `demo.sh up`;
   - locally, in the environment of `stack.sh up`.

   The seed writes both into Chatwoot's installation config, where Chatwoot reads them, and turns off Chatwoot's "Sign in with Google" for the dashboard, which the same client would otherwise offer: people sign in with a password.
   The Chatwoot containers get the client ID in their environment too, which is what makes the dashboard offer a Gmail inbox.
   A demo without the two values deploys as before, with no email.
3. **Hold email in draft first.** Before connecting the mailbox, set the email channel to `draft`, so every answer waits in the draft tab while the website chat keeps its own mode:
   on AWS, `sudo inbox-core-deploy set-mode draft --channel email` ([aws.md](aws.md#switch-draft-and-auto-or-update-the-knowledge-in-place)); with the demo bundle elsewhere, `DEMO_MODE_CHANNELS=email=draft` in `deploy/demo/.env`; locally, `stack.sh mode auto email=draft`.
   A host mode for every channel (such as the demo's `set-mode auto`) would otherwise apply to the new inbox too.
   On AWS, `set-mode` redeploys, which runs the seed, so setting it after the mailbox is connected would attach the bot first.
   `draft` still sends the client's fixed texts by itself, such as the hand-off's holding message ([design.md](design.md#delivery)); only `off` (`set-mode off --inbox <id>`) sends nothing.

   In an email inbox a hand-off sends no holding message for an email that carries `In-Reply-To` or `References`, or that is in a thread a person already answered (Chatwoot says so, or a person sent a held draft there): the sender is already writing with the team, and a reply typed in Gmail is invisible to Chatwoot. The note, labels and notification still happen.
4. **Connect the mailbox.** In the dashboard, **Settings, Inboxes, Add Inbox, Email, Google**, and sign in to Google as the mailbox.
   On "Google hasn't verified this app", choose **Advanced**, then **Go to ... (unsafe)**: the app is the organisation's own client from step 1.
   Allow access to Gmail; Chatwoot creates the inbox, named after the account.
5. **Attach the assistant.** Run the seed again (`sudo inbox-core-deploy redeploy` on AWS, `stack.sh seed` locally): it attaches the bot to every email inbox, and makes the person on call a member, as for Messenger and Instagram.
   Until then the inbox is Chatwoot's alone, which is a good moment to look at it.
6. **Try it in draft mode first.** Send the mailbox a question the knowledge answers from your own address, and check that the draft (or, in `auto`, the reply) arrives in the conversation and, once sent, in your own mail, in the thread.

The email path is outbound only from the host: IMAP over TLS (993) and mail submission (587) to Google, which the AWS security group allows (`deploy/aws/network.tf`).

### When Google takes the access back

Google revokes the access when the mailbox's password is changed, when the access is removed in the Google account's security settings, after six months unused, or after 7 days if the app is still in Testing.
Chatwoot then marks the inbox as needing reauthorization and stops polling it (`Inboxes::FetchImapEmailInboxesJob`), and the inbox's settings in the dashboard ask for it to be reauthorized.
Mail keeps arriving in Gmail, unseen by Chatwoot, and replies cannot be sent.

To fix it, in the dashboard open **Settings, Inboxes**, the email inbox, and reauthorize it, signing in to Google as the mailbox again.
Chatwoot keeps the same inbox, so the bot stays attached and no redeploy is needed.
It then fetches only mail from the day before onwards (each fetch searches the mailbox `SINCE` yesterday, `Imap::BaseFetchEmailService#since`): mail that waited longer is not brought into Chatwoot, so answer it in Gmail.

### What is not checked automatically

The local end-to-end suite checks the email path against the real Chatwoot without a mailbox ([below](#the-end-to-end-suite)).
The demo's channel checks (`demo.sh smoke`) do not cover email yet: a check through the Gmail inbox would make Chatwoot send a real email through Gmail to the check's address.
After connecting or reauthorizing the mailbox, check it by hand as in step 6.

## Telling a person

Chatwoot has its own ways of telling agents that a conversation needs them, so a Chatwoot client uses those for hand-offs, and the core adds nothing there but labels and the opening.
They are configuration, set up by `deploy/chatwoot/seed_account.rb` from environment variables (each off unless set), so a client changes them in the seed or in Chatwoot's settings, not in code.
The demo bundle sets all of them.

**Hand-off alerts: assignment notifications.**
Chatwoot notifies an agent when a conversation is assigned to them, with the notification type `conversation_assignment`: in the dashboard's notifications, by email when Chatwoot has SMTP settings, and by push when the agent allowed it in their browser.
Chatwoot turns those on for every new member (`app/models/account_user.rb`).
It does not notify an assignment made while a conversation is still pending (`app/listeners/notification_listener.rb`, `assignee_changed`), so the order matters; there are two ways to get it right, and a client uses one:

1. **The service assigns** (`INBOX_CORE_ASSIGNEE_ID`). The service opens the conversation first and assigns it right after, so the conversation is open and Chatwoot notifies the assignee. (Until this version the service assigned before opening, and Chatwoot told nobody.)
2. **An automation rule assigns** (the seed's `HANDOFF_ASSIGNEE_EMAIL`). The seed adds the rule `inbox-core hand-off`: on `conversation_opened`, if the conversation has the label `handoff` or `draft-pending`, does not have `inbox-core-assigns`, and nobody is assigned, assign it to that person. The seed also makes sure that person's assignment notifications are on.

When both are configured, **the service's assignee wins**: the service labels a conversation it is about to assign `inbox-core-assigns` before it opens it, the rule skips a conversation with that label, and so exactly one person is notified, once.
The label is the deciding fact rather than "nobody is assigned yet", because the rule runs as a background job after the opening and could otherwise run before or after the service's assignment.
The local stack configures both, to different people, and its end-to-end suite checks that only the service's assignee is notified.

Inbox auto-assignment is the one thing that can still notify two people: Chatwoot gives a conversation to an online agent with capacity as it opens, and the service then reassigns it to `INBOX_CORE_ASSIGNEE_ID`, so the online agent and the assignee are each notified once.
A client using `INBOX_CORE_ASSIGNEE_ID` with agents online should turn the inbox's auto-assignment off (Settings, Inboxes, the inbox, Collaborators); with the rule instead, an auto-assigned conversation is left with the agent who got it, and only they are notified.

What this covers and what it does not:

- A hand-off and a held draft are both announced: the service labels a held draft `draft-pending`, opens it for review and assigns it too.
- The rule fires when a pending conversation is opened. A conversation that is already open (a person reopened it, or resumed the bot and it later handed off again) is not reassigned; whoever has it keeps it.
- If someone unassigns a labelled conversation, nothing reassigns it until it is next opened.
- Assigning a team (`assign_team`) does not notify the team: Chatwoot tells a person only when it hands the conversation to an online member of that team, and tells nobody when none is online. To email every member, add `send_email_to_team` to the rule; the seed does not set that up.

### Routing a hand-off by its row

Who a hand-off goes to is decided in Chatwoot, by the same automation rules as above, so inbox-core keeps no routing table of its own.
The service only says which row of the console's Who answers table decided the hand-off, with one more label:

| The row that decided it | Label |
|---|---|
| A topic a person answers | `route-topic-<topic>`, for example `route-topic-reservation` |
| Refunds, discounts, disputes and any other money matter (also an invented price or payment detail in an answer) | `route-rule-money` |
| The visitor asks for a person, or says the answer did not help | `route-rule-person` |
| The knowledge has no answer, or the assistant is unsure (below the confidence threshold) | `route-rule-unsure` |

The row is the first reason the service gives for the hand-off, in the order it checks them: a topic ticked "Must not be missed", then money, then asking for a person or saying the answer did not help, then confidence.
A hand-off for a reason with no row of its own, such as a language a person answers or the visitor asking again, is filed under the message's topic.
A topic is a different label from a rule row, so a topic named `money` cannot take the money row's label.

On the Who answers page each row that a person answers has a **Goes to** cell.
It shows the team or agent that an active Chatwoot automation rule assigns a conversation to when the conversation opens with that row's label, read through the host's step broker (the service holds no administrator credential), and links to Chatwoot's Automation page.
A row with no rule shows **Add a rule**: type a team or an agent by name (a name both have takes "(team)" or "(agent)") and the broker creates one rule, in the shape of the seeded one: when a conversation opens with the row's label, does not have `inbox-core-assigns` and nobody is assigned, assign it.
The rule is Chatwoot's from then on: change or remove it on the Automation page.
inbox-core stores no team, "Add a rule" is refused when a rule already assigns the label or names an agent who is neither an administrator nor in the inbox (Chatwoot's assign action would assign nobody, and the seeded rule would still stand down), and a row with two rules says so, because each could notify someone.
The seed creates the row labels as account labels, and Add a rule creates the label when it is missing, so Chatwoot's Automation editor offers them.
A later hand-off in the same conversation replaces the earlier one's row label and `inbox-core-routed` or `inbox-core-assigns`, so only the last row's rule matches.
A row with no rule behaves as before: the seeded rule or `INBOX_CORE_ASSIGNEE_ID` assigns it.
A host with no step broker shows no teams and says rules are made on the Automation page, which still works with the labels.

**Who is told, and in what order.**
Exactly one assignment happens for a hand-off, and so at most one assignment notification: an agent is told when assigned, and a team's rule tells a member only when one is online to be given the conversation.
Chatwoot gives a conversation to an online agent as it opens (inbox auto-assignment), and then these apply in this order:

1. **A rule of the hand-off's row.** The service finds the row's label among the rules (it reads them through the broker at most every 15 seconds), adds `inbox-core-routed`, and does not assign; the seeded rule skips a conversation with that label; the row's rule assigns. This wins over `INBOX_CORE_ASSIGNEE_ID`, because the row is the more specific choice.
2. **`INBOX_CORE_ASSIGNEE_ID`.** With no rule for the row, the service labels `inbox-core-assigns`, opens and assigns, and every rule stands down, as before.
3. **The seeded rule.** With neither, the seeded `inbox-core hand-off` rule assigns the person on call.
4. **Inbox auto-assignment** comes before all three. Every rule assigns only a conversation nobody has, so an agent Chatwoot picked as the conversation opened keeps it and is the only one told. Turn the inbox's auto-assignment off (Settings, Inboxes, the inbox, Collaborators) when the rules should decide. The exception stays the one above: with `INBOX_CORE_ASSIGNEE_ID` and no rule, the service reassigns and both people are told.

In the console this is the first line under Channels, Who is told: Chatwoot tells the agent a hand-off is assigned to, and tells a team's member only when one is online to take it.
inbox-core's own notices there go to places outside Chatwoot and are a second, separate announcement.
When the broker cannot be reached the service keeps the labels it last read for another 15 seconds (none before any read), so one slow read never holds up every hand-off, and it falls back to rule 2 or 3 without them, and a rule deleted a moment ago leaves a hand-off unassigned for at most those 15 seconds.
After upgrading, run the seed once more: it adds `inbox-core-routed` to the seeded rule's exclusions and the route labels to the account's labels. Until then the seeded rule, which has the lower id, still assigns first and every row's rule is shadowed.
A rule that assigns a team puts the conversation in the team's queue and tells nobody when no member is online; add `send_email_to_team` to the rule on the Automation page when the team's members must be emailed, at the cost of one email per member for every hand-off.

**Out of hours: per-inbox business hours and the out-of-office message.**
With `BUSINESS_HOURS` (for example `tue-fri 08:00-18:00, sat 09:00-16:00`; days not named are closed), `BUSINESS_TIMEZONE` (an IANA name) and `OUT_OF_OFFICE_TEXT`, the seed turns on the inbox's working hours with that message.
A day's hours may be `all-day` (`sun-sat all-day` is always open).
Chatwoot's widget shows that reply time in hours; out of them, with no agent online, it says when a person will be back, or "We will be back as soon as possible" when it cannot tell (`app/javascript/widget/components/Availability/AvailabilityText.vue`).
Outside them, a visitor's first message of the day in a conversation gets the message, from Chatwoot, as a template message (`app/services/message_templates/hook_execution_service.rb`).
The service ignores template messages, so the assistant still answers what it can, and a hand-off still gets the holding message.
Chatwoot sends it at most once a day per conversation, and not when the conversation had a public reply in the last five minutes, so a visitor already talking to the assistant does not get it in the middle.
While the service is down, the out-of-office message is one more message Chatwoot fails to deliver to the bot, so the service-down rule below may send its holding message once more for that conversation.

**Held drafts and other channels: the core's notifier.**
A client that wants a held draft (or a hand-off) announced somewhere other than Chatwoot, such as a chat app or a phone, adds a `[notifications]` section to its config (see "Notifications" in [design.md](design.md)).
The service builds it at start-up when the section is there, linking each notification to the conversation in the dashboard (`<CHATWOOT_ORIGIN>/app/accounts/<id>/conversations/<id>`, where the draft tab is), unless the section sets its own `link`.
The image includes the `notify` extra.
With the `reminder` event, `python -m inbox_core.chatwoot remind` sends one reminder for each hand-off and held draft still waiting after `remind_after_minutes`, and prints a JSON report of counts; run it every few minutes from cron or a scheduler.

**Where a person finds a conversation: the folder for the assistant.**
A hand-off or a held draft is opened and assigned, so it is in the assignee's open conversations ("Mine").
A conversation the bot answered is not: Chatwoot keeps it pending, the bot's queue, assigned to nobody, on every channel alike.
The dashboard opens its conversation list on the "Mine" tab with the status it keeps in the person's settings, which is "Open" until they pick another (`ChatList.vue`, `conversations_filter_by`), and no tab of open conversations lists a pending one.
So without more, everything the assistant answered is out of sight, and an owner trying the website chat, Messenger or Instagram sees nothing arrive.
The seed gives every person it sets up, and the person on call (`HANDOFF_ASSIGNEE_EMAIL`), a folder in the sidebar named **With the assistant**: Chatwoot's saved filter (`custom_filters`) for status pending, written as the dashboard writes one.
Opening it lists every conversation the bot has; the list's status menu (Pending, or All) shows them too, and Chatwoot keeps the choice.
The folder is the seed's: each run sets its filter again, and makes it again if it was deleted or renamed, so a person who wants another view saves a folder of their own.
The other way, the service opening every conversation it answered, is not taken: open means a person has something to do, so inbox auto-assignment would give each answered question to an agent online and notify them, and the open queues would mix what needs a person with what does not.

**What was verified, against Chatwoot v4.20.3.**
In the local stack's end-to-end suite (`tests/e2e/test_6_assignment_alerts.py` and `test_2_draft.py`), with both ways configured to different people:

- a hand-off and a held draft are each assigned to the service's assignee (the volunteer), who has exactly one `conversation_assignment` notification for it, and the administrator the rule would have chosen has none;
- an answered conversation stays pending, assigned to nobody, with no notification and no `inbox-core-assigns` label.

In the demo bundle's end-to-end suite (`tests/demo_e2e/test_7_prices_and_alerts.py`), with the rule only:

- a hand-off is assigned to the owner by the rule (the assignee is a user, not the bot), and the owner has exactly one `conversation_assignment` notification for it, read back through Chatwoot's notifications API;
- with the website inbox in draft mode, a held draft is assigned and notified the same way, and nothing reaches the visitor;
- an answered question is assigned to nobody and notifies nobody;
- an answered question is pending, in none of the "Mine", "Unassigned" and "All" tabs of open conversations, and in the owner's **With the assistant** folder, read back as the dashboard reads it (the owner's saved filters, then Chatwoot's filter API with the folder's query);
- the inbox has the configured hours, timezone and message;
- with today set to closed, a visitor gets the out-of-office message once, and the assistant's answer as well; with today set to open, no out-of-office message.

Not verified: delivery by email (the checks' stack has no SMTP server; the demo bundle has one only with `DEMO_SMTP_PASSWORD`, [demo.md](demo.md#email-from-chatwoot)) or push (it has no VAPID keys), which are Chatwoot's own delivery of the same notification records.

## Reading the conversation so far

A client that sets `[history]` in its config has the assistant read the conversation so far, so a follow-up is understood and an earlier answer is not repeated (see "The conversation so far" in [design.md](design.md)).

A bot's token may not list a conversation's messages (see "Webhook authenticity"), so the service reads them with a second token, `CHATWOOT_HISTORY_TOKEN`: a dedicated agent's, who belongs only to the client's inboxes and can see their conversations.
It is never an administrator's token: the long-running service holds this token, and "Retention" keeps an administrator's out of it.
The demo bundle, and so the AWS demo, and the multi-client host make this agent and give the service its token themselves ([demo.md](demo.md#reading-the-conversation-so-far), [hosted.md](hosted.md)); elsewhere, invite an agent, add them to the client's inboxes only, and copy their access token from their profile settings.
The service lists the messages before the one it is handling (`before=<message id>`), and Chatwoot sends the latest 20 of them.
A conversation with many notes or activity messages may therefore show fewer turns than `history.turns`.

Each message becomes one turn, by who wrote it:

| In Chatwoot | Turn |
|---|---|
| Incoming message from the contact | `customer` |
| Outgoing message posted by the agent bot | `assistant` |
| Outgoing message from a person, or typed in Meta's apps (`external_echo`) | `staff` |
| Private notes, activity messages, templates, anything else | left out |

Turning `[history]` on sends up to `history.turns` earlier messages of the conversation to the model provider, the team's own replies included.
Suggested answers send the person's replies after a hand-off to the model provider too, with or without `[history]`, only for a client whose settings turn suggested answers on; see [Suggested answers from people's replies](#suggested-answers-from-peoples-replies).
The client's published privacy wording must say so before it is turned on.

The turns are read live for each message and kept in memory only for that message.
They are never stored, logged or written to the audit record, which keeps only how many turns and earlier answers there were and which signals fired.
When history is on and the conversation cannot be read (the token is refused, Chatwoot is down), the message goes to a person with the holding message and the tag `history:unavailable`; it is never answered without the context.

## Suggested answers from people's replies

When a person answers something the assistant could not, the service can write one suggested question-and-answer entry from that person's own words, check it in code and keep it, encrypted, for an administrator to review.
It never changes what the assistant says: a suggestion is only a proposal until an administrator approves it, and approving moves it into the approved answers ([Approved answers](#approved-answers)).

### Turning it on

Suggested answers are off until an administrator turns them on in the console's **Knowledge** page, in the card **Writing suggested answers**.
It is a setting in a settings version, like History reading: it goes into the draft, is checked with it and runs from the publish that saves it, in seconds, with no restart or deploy.

**Turn on** first says what is sent: the visitor's question the assistant could not answer, the reply the team wrote to it and, when a person edited a held draft before sending, the draft that reply replaced.
They go to the AI model provider, once for each suggestion, to write that one suggestion.
It then shows the privacy wording to add to the published privacy policy, and its button stays off until the administrator ticks that the published wording says so.
The publish is refused without the tick, with the reason.
The service records who ticked and when, from the signed-in session and its own clock, in the version's `[suggestions]` table as `confirmed_by` and `confirmed_at`, so History names the change and Export shows the record; a confirmation written into a draft by a client is replaced.
Only the step from off to on asks: a version that keeps it on keeps the record, and **Restore** never turns it on, because the confirmation is about the wording published today.

The reader key follows History reading's pattern.
It is the same `CHATWOOT_HISTORY_TOKEN`, an agent's token because a bot's may not list messages.
Where the server already holds one (the deployment made a reader for the client, or an earlier publish typed one), turning on needs nothing typed.
Where it holds none, the card shows a **Reader key** field (it is hidden where the server holds one), typed once; the publish saves it into the secret store before the version and is refused, saving nothing, without one.
The check says the same before anyone publishes.

**Turn off** stops new suggestions from the publish that saves it: no reply is counted, read or sent to the model provider after it.
Suggestions still waiting stay in the list and approved answers keep answering visitors.
A reply counted while it was on and not yet written is written if it is turned on again.

A client file that already sets the switch is the starting value:

```toml
[suggestions]
enabled = true
```

The file's value is imported as version 1, or as a new version when the file changes, like every other setting, and carries no confirmation because the person who deployed it chose it.
The deployment keeps its rule: the seed creates the dedicated reader agent, and the service gets its token as `CHATWOOT_HISTORY_TOKEN`, only for a client whose file sets `[history]` or `[suggestions] enabled = true`, and removes it at the next deploy otherwise ([demo.md](demo.md#reading-the-conversation-so-far)); a client that has both shares one.
A client with only a reader writes no suggestion: the switch, not the key, decides whether a team member's reply goes to the model provider.
At start-up a saved version with the switch on and no key held does not build, so the service tries the next older saved version and alerts the operator; an older version with the switch on is passed over when a newer saved version turned it off, so a failed newer version never brings suggested answers back.
Writing suggestions uses the billed model route, as visitors' answers do; the free key only runs tests.

### Which replies count

Four kinds of reply count, in this order of the conversation's own record.
A conversation counts at most once.

| Kind (`trigger`) | What happened |
|---|---|
| `handoff_gap` | A person replied after the assistant handed a message off for missing knowledge. |
| `discarded_own` | A person discarded a held draft and wrote their own reply. |
| `edited_fact` | A person sent a held draft edited, and the edit added or corrected a fact (the model says which). |
| `after_auto` | A person wrote after an answer the assistant had sent alone, and added or corrected a fact. |

The first kind needs to tell a hand-off for missing knowledge from every other hand-off.
Each hand-off now carries a reason code (`HandlerResult.code`, kept on the audit record as `reason_code`): `low_score`, `context_insufficient` and `nothing_cited` are missing knowledge.
Every other code never counts: `retrieval_failed`, `generator_failed`, `unlisted_contact`, `states_acceptance`, `no_template`, `no_handler`, a category the table gives to people, an outage, a cap, a guard, and a person asking for a person.
Private notes, the bot's own posts and replies from a Gmail mailbox are not a person's reply to the service, so they never count either.

### When it is written

A counted reply is written when the conversation is resolved, or 24 hours after the person's last reply, whichever comes first.
After a webhook's own work is done, the service sweeps for due suggestions on a worker of its own (at most every five minutes), and again when a conversation is resolved, so a visitor never waits for it.
`python -m inbox_core.chatwoot suggest` does the same sweep from cron and prints a JSON count by outcome; it needs the switch on in the running version and the reader key.
A model that is down is tried again on the next sweep, up to three times.

The sweep makes one model call per suggestion, with spend purpose `suggestion`.
It reads the handed-off message from the encrypted store and the person's messages through the history token (`CHATWOOT_HISTORY_TOKEN`), because a bot's token may not list messages.
Chatwoot lists only the latest 20 messages of a conversation, so a very long conversation is read from its end.
A person's reply over a draft that is still held counts for nothing: only a discarded or sent draft does.
Without the switch, the key or a model, or with the example keyword classifier, no suggestion is counted or written and the list stays empty.
The model returns a title, keywords and an answer, or `one-off` for a case that is not a question the next person asks; for an edited draft or a correction it also says whether a fact was added or corrected.

### What is checked in code

The model writes and the code decides.
A failure keeps nothing and logs only the rule that stopped it:

| Rule | What it requires |
|---|---|
| `length` | Title, keywords and answer are within the limits (title 160, up to 8 keywords of 80, answer 12 to 900 characters). |
| `language` | The language is one the client lists. |
| `names` | Names are removed as the knowledge captions remove them, together with the visitor's and the agents' names; a title or keyword that held one fails. |
| `secret` | The knowledge gate: no password, code, key, email address or phone number the client does not allow. |
| `amount`, `date`, `link` | Every amount, date and link in the entry is also in the person's own reply. |

### Repeats, rejections and expiry

- A new suggestion whose keywords overlap a waiting one by at least half joins it and raises its asked count instead of adding a row.
- A close match to an existing knowledge entry is flagged with that entry's id.
- A rejected question is skipped for 90 days, found by a keyed hash of its title, and by its keywords while the rejected text is still kept; after erasure only the hash is left.
- A date in the answer sets when the suggestion stops being true.

### Where it is kept

Suggestions live in their own table, `inbox_suggestions`, beside `inbox_handoff_codes`; `create_schema` creates both.
The title, keywords, answer and the draft an edit replaced are encrypted with the service's keys; ids, codes, counts and times are plain.
Retention (`python -m inbox_core.chatwoot retention`) deletes undecided suggestions older than the cutoff and a rejected question's hash after 90 days.
Erasing one person ([erase-one-person.md](erase-one-person.md)) deletes their undecided suggestions, empties a rejected one's text and link to the person, and removes the link between an approved one and the person; each keeps its conversation number, like the decision record.
Logs, exceptions and audit records hold only ids, reason codes and counts; `run_suggestion_sweep` in `inbox_core.testing.privacy` proves it.

### The administrator endpoints

All of them are for Chatwoot administrators only; the changing ones also check the page's origin, like the rest of the console.

| Endpoint | What it does |
|---|---|
| `GET /tab/assistant/suggestions?status=` | Lists suggestions (`waiting`, `approved` or `rejected`) with their text, waiting ones most asked first. It also says whether approving is possible (`can_approve`) and whether this client writes suggestions (`written`). |
| `POST /tab/assistant/suggestions/{id}/edit` | Replaces the title, keywords and answer; the checks run again, except that an administrator may add facts. |
| `POST /tab/assistant/suggestions/{id}/try` | Runs Try a message on the suggestion's question over the knowledge plus its entry, sending and keeping nothing; it shares the console's trial limit. |
| `POST /tab/assistant/suggestions/{id}/approve` | Moves the entry into the approved answers (see [Approved answers](#approved-answers)); the checks run once more, and a refusal names the rule. |
| `POST /tab/assistant/suggestions/{id}/reject` | Rejects with a reason (`wrong`, `one_off` or `already_covered`). |

### The review list in the console

The console's **Knowledge** view shows the waiting suggestions below the knowledge sources, most asked first.
Each one has its question, answer and keywords as editable fields, the checks it passed, any similar knowledge entry, and these buttons:

- **Save changes** appears once a field is edited. The text passes the checks again; a refusal names the rule and keeps what was typed. **Approve** and **Try the question** wait until the edit is saved, so they always act on what is stored.
- **Try the question** shows the reply the assistant would give with the entry added. It makes the same model calls as Try a message, sends nothing and keeps nothing.
- **Approve** saves the answer as a new version of the approved answers and the suggestion leaves the list. It is disabled, with the reason beside it, while an edit is unsaved, or in a service with no store for approved answers (`can_approve` false); the service refuses it too.
- **Reject** needs a reason and ends the suggestion; the question is not suggested again for 90 days.

Below the review list, **Answers your team approved or wrote** lists the [approved answers](#approved-answers) newest first, with how many are live.
Each shows its question in bold and the answer's own text beneath it, then the day it was last saved, any last day, and how many sent replies cited it in the last 90 days.
An answer past its last day is marked expired and is not counted as live.
An answer approved in the review list appears here at once.
**Remove** asks first, saying the assistant stops using the answer at once; **Cancel** keeps it.
Confirmed, the answer leaves the list and the assistant stops using it on its next message.
The version before the removal still holds it, so it can be restored.
**Write an answer** opens a form for the question (the title), the answer, keywords and an optional last day; **Edit** beside each **Remove** opens the same form filled in.
A refused save shows the rule's own sentence beside the form and keeps what was typed.
**Earlier versions and export** lists every saved version with what changed (the answer named by its title), when, and how many answers it holds; **Restore** asks first and saves the old list again as a new version, and **Download file** saves that version as Markdown.
Writing, editing, removing and restoring save at once and are live in seconds; the card says so and they never count in the publish bar.

The **Home** page adds four figures for the last seven days: gaps found (suggestions written, and repeats that joined a waiting one), closed (approved), waiting (now), and used in replies.
Used in replies counts sent replies in those days that cited an approved answer; a reply that cited two answers counts once.
They are counts only; no view shows a visitor's message text.

Below the approved answers, **From your organisation's file** lists the answers of the hand-written answers file in the repository, each with its question and its text, tagged "From your organisation's file".
**Edit** and **Remove** work as for the answers above, but the service never writes the repository: the change is saved as the console's version of that entry (see [Console versions of file answers](#console-versions-of-file-answers)).
A row with a console version says "edited here" or "removed here" with the date and who, and offers **Use the file's version**, which drops the console's version.
If the file's text changed after the edit the row says so and shows the file's text; the console's version stays in use.

Not built: keeping a stale answer from the console, a view where the agent who replied confirms a suggestion first, and a view ranking every gap, including questions nobody answered.

## Approved answers

An approved suggestion becomes an approved answer, kept in the service's database and live seconds later, with no pull request, deploy or restart.
Synced sources keep the reviewed knowledge pull request ([knowledge-sync.md](knowledge-sync.md)); approved answers skip it, because an administrator approved each one and the checks below ran in code.

### Order and what is refused

The retriever lists the knowledge in this order: the hand-written answers file, then the approved answers, then the synced entries.
The order breaks ties between equal matches and is the order whole-knowledge answering reads.
A title equal to a hand-written one is refused, and so is a title another approved answer already has; the one exception is the title of the hand-written entry the answer is the console's version of, and no other answer may take it, even once the console has edited or removed that entry.
Before every save the service runs the knowledge gate (secrets and the other gate rules), the whole-knowledge size limit and the known questions; a known question that already failed before the change does not block it.
A removal skips these checks: it only narrows what the assistant says, so a rule that changed since, or a known question a model missed once, never keeps a wrong answer live.
Every worker reloads when the newest version number moves, once per message; a message already being answered keeps the knowledge it started with.

### Console versions of file answers

The hand-written answers are read from the repository when the service starts, and the service writes nothing there.
An administrator's edit of one is saved as an approved answer that names the file entry it replaces (`replaces`, with the file's text fingerprint at that time); a removal is saved the same way, flagged hidden.
The retriever puts the console's version at the file entry's position, so a tie breaks as before; a hidden entry is left out.
This changes the order above for those entries: the console's version wins until it is dropped, and its title may be the file entry's own.
Both pass the checks of any answer (the secret gate, title clash with the other file entries and approved answers, the whole-knowledge size limit and the known questions, which are asked with the file entry replaced or left out) and are versions of the approved answers with who and when.
The console's version keeps the file entry's id and URL, so a quick reply or a cited source that names the entry still finds it; it carries none of the entry's `Reply:` lines, so a quick-reply button on an edited entry is answered by the assistant from the new text, never by a fixed reply that could contradict the edit.
A title and keywords left as the file has them are not checked again for their shape, because they are live already; the text always is.
Dropping the console's version (`use-file`) is not checked: it only returns to what the file says.
If the file's text for the entry changes later, the console's version stays in use and the row says the file has a newer one; if the file drops the entry the console's version is an ordinary approved answer.
With no console version a file answer behaves exactly as before, in replies and in the nightly sync.

### Versions, restore and export

Each save is a numbered version in `inbox_approved_answer_versions`, like the settings versions, with who saved it, when, a note and the answers it changed.
Two administrators saving at once cannot overwrite each other: the second save is retried on the newer version, or refused as busy.
Restore saves an earlier version as a new one.
The Markdown export holds the answers only, one entry each, in the same format as the answers file.
A console version of a file answer is exported under the file entry's id, so its section replaces the file's when copied there; the header names the file entries removed in the console.

### Expiry and answers nobody uses

An answer may carry an expiry date; after it the assistant no longer uses it.
An answer that no sent reply has cited in 90 days is listed as stale, and an administrator keeps it (which restarts the count) or removes it.
Citations are recorded when a reply is sent, as the answer's id and a time, never its text.
They are kept for 400 days, also after the answer is removed, so a removal never lowers a count of replies already sent and a restored answer keeps its count.

### Endpoints

Administrators only; the changing ones also check the page's origin.

| Endpoint | What it does |
|---|---|
| `GET /tab/assistant/answers` | Lists the answers with their expiry, last citation and how many sent replies cited each in the last 90 days (`cited`), and the stale ones, and the file's answers (`file_answers`) with what the console did to each. |
| `POST /tab/assistant/answers` | Adds an answer by hand. |
| `POST /tab/assistant/answers/{id}/edit` | Replaces an answer's title, keywords, text or expiry. |
| `POST /tab/assistant/answers/{id}/remove` | Removes an answer. |
| `POST /tab/assistant/answers/file/{file_id}/edit` | Saves the console's version of a file answer. |
| `POST /tab/assistant/answers/file/{file_id}/remove` | Hides a file answer. |
| `POST /tab/assistant/answers/file/{file_id}/use-file` | Drops the console's version, edited or removed. |
| `POST /tab/assistant/answers/{id}/keep` | Keeps a stale answer for another 90 days. |
| `GET /tab/assistant/answers/versions` | Lists the versions. |
| `GET /tab/assistant/answers/versions/{version}` | Reads one version. |
| `GET /tab/assistant/answers/versions/{version}/export` | Downloads it as Markdown. |
| `POST /tab/assistant/answers/versions/{version}/restore` | Saves it again as the newest version. |

## Draft a reply on request

A draft exists without this only when the service wrote and held one by itself.
**Draft a reply** in the *This conversation* view lets a person ask for one.
The button shows only for an open conversation, which means a person is handling it, in an inbox whose delivery mode is not Off.
A conversation in the bot's queue (pending), resolved or snoozed has no button, and the route answers 409 for it.

One press runs the answering steps once on the visitor's latest message.
It uses the same knowledge, the same rule that an answer cites a passage, and the same price and payment checks, with a stricter rule for numbers.
It does not check dates in code: an entry past its expiry is not used, and the answer instructions and the person who reads the draft cover the rest.
Because it makes no second triage call, it reuses the topic and language stored when the message was first handled.
A follow-up in a conversation a person already has is never triaged, so it takes the language of the conversation's latest triaged message, and the default language when there is none.
A message in an unsupported language gets no draft, and neither does one with no text, such as a photo.
Every reply is held to the strict price rule: a number the cited passages do not state is refused.
The result is a held draft with its sources, and it is listed with the controls any held draft has: edit, send, discard.
Send goes through the same path as a held draft a person approves, at most once.
Nothing reaches the visitor until a person sends it, and nothing is written unless a person presses the button.

When the knowledge holds no answer, or a check refuses what the model wrote, the view says why in plain words and stores no draft.
It works on every topic, money included, because the person decides what is sent.

- Each press is one model call on the billed route, tagged with the spend purpose `draft` and inside the day's spend cap; when the cap is used up the view says so.
- A press replaces whichever draft waits for that message, one the service held by itself included: the earlier one is closed as `expired` by `replaced`, which the acceptance rate does not count as a discard.
- The draft is held because "a person asked for this draft", and it does not count toward `max_bot_replies_per_conversation`.
- It counts for [suggested answers](#suggested-answers-from-peoples-replies) like any held draft: discarded for the person's own reply, or sent edited.
- Only a signed-in agent who may see the conversation's inbox can press it.
  The route is `POST /tab/conversations/{conversation_id}/draft-reply`, with the tab's own `Origin`, and is limited to twenty presses a minute for the whole service (429).
  The list of drafts says whether the button applies in its `can_draft` field.
- A private note says that a draft was written on request and by whom, with no message text.
  The message text stays out of logs and audit records.

## The draft tab

The seed registers a Dashboard App called `inbox-core settings` (an app seeded as `inbox-core drafts` is renamed), which Chatwoot shows as a tab beside Messages in every conversation.
It lists the conversation's held drafts with their sources, category, tier, confidence and why they were held, lets the agent edit the text, and has Send and Discard.
The sources are shown beside the draft, not in its text, so what the agent sends never names them.
With `delivery.show_sources = true` the draft's text already ends with the public link line, so the agent sees, and may edit, exactly what will be sent.

Chatwoot posts the conversation and the "current agent" to the frame unsigned and to any origin (`app/javascript/dashboard/components/widgets/DashboardApp/Frame.vue`), so the tab never trusts that identity.
Instead:

1. The agent signs in once per session, with no paste in Chatwoot's own dashboard: the tab asks the dashboard script for the agent's own access token ([Signing in without a paste](#signing-in-without-a-paste)).
   Where that does not work, the agent pastes their personal Chatwoot access token instead (avatar, Profile settings, Access token).
   Either way the service asks Chatwoot, with that token, who it belongs to (`GET /api/v1/profile`) and which inboxes they may see in the account (`GET /api/v1/accounts/{id}/inboxes`, which Chatwoot scopes to the agent's own), then forgets the token.
   It mints a session token: the agent id, the account, those inbox ids, an expiry and a random id, signed with HMAC-SHA256 under `INBOX_CORE_TAB_SECRET`.
   Sign-in is limited to ten attempts a minute per client address.
2. Every request sends the session as `Authorization: Bearer`; there is no cookie for a cross-site request to ride on, and state-changing requests must carry the tab's own `Origin`.
   The page is served with `frame-ancestors` set to the Chatwoot origin only, `script-src 'self'` and no inline script, and the page writes only text into the document.
3. Listing drafts gives each one an action token bound to this session, this conversation and this draft, valid for ten minutes.
   Send and Discard need it, and the service re-reads the conversation from Chatwoot to check its inbox is one this agent may see.
   The draft moves from held to sent (or discarded) exactly once, by an atomic compare-and-set in the store.
4. The send goes through the core's `DraftReview.send`, which reaches the public only through the delivery module.
   The store records the outcome (`sent_as_written`, `sent_edited`, `discarded`, `expired`) and the reviewer as `chatwoot-user:<id>`, a staff note in the conversation says who sent or discarded it, and once no draft is left waiting the `draft-pending` label is taken off.

On a channel with a reply window (Messenger, Instagram and WhatsApp: 24 hours after the visitor's last message), Send first asks Chatwoot whether a reply may still go out (the conversation's `can_reply`, which Chatwoot works out from when the visitor's last message arrived).
When it may not, the tab refuses with 409 and says so, naming the channel, that nothing was sent, and to reply in Chatwoot if the visitor writes again (on WhatsApp, that a person can still send an approved template message from Chatwoot; the assistant never does); the draft stays pending so it can be discarded, and the refusal is counted as `outside the reply window`.
Without this, the send would be recorded as done while Meta refused the message later, out of sight.
The website widget has no window, so nothing changes there.
See [messenger.md](messenger.md#the-24-hour-rule) for why this relies on Chatwoot's Human Agent setting staying off.

What remains: anyone holding an agent's Chatwoot access token can sign in as that agent (as they can to Chatwoot's API); a session is valid until it expires even if the agent is removed from the inbox, or stops being an administrator, meanwhile (the inbox list and the administrator flag are fixed at sign-in, so keep the session short); and the reply is posted with the bot's token, so it shows in the widget as from the bot, with the note recording the agent.

## The console

The same tab grows into the client's console.
It is inbox-core's own page, shown by Chatwoot's Dashboard Apps feature and by an entry in Chatwoot's Settings list, so Chatwoot is unmodified and staff keep one sign-in and one dashboard.
Chatwoot shows a Dashboard App only inside a conversation, so every view opens from any conversation's inbox-core settings tab, and the administrator views also open from the [Settings entry](#the-settings-entry).
Everything below is read when the page asks, from files the service keeps: nothing rebuilds an image or replaces a server, and no view shows message text a person did not open.

- **This conversation** (every agent who may see it): the held draft, a **Draft a reply** button for an open conversation ([below](#draft-a-reply-on-request)), then *Why this reply* for the conversation's newest messages, from the audit record: the guard, the model's triage, the tier decided in code, the history read, the knowledge entries looked at and which were used, the checks run in code, the delivery mode and result, and the cost.
  History says how many earlier messages were read, or that the conversation could not be read; cost is not in the audit record yet and says so.
  Without `INBOX_CORE_AUDIT_PATH` the view says no audit record is kept.
- **Home** (administrators only) opens with a setup list of six steps led by Milo, the mascot: *Say who you are* (the assistant has a name), *Add what it should know* (a source is set up), *Choose how it speaks* (a tone, formality, warmth or emoji choice is published; a sign-off alone is not), *Say what needs a person* (the assistant answers at least one topic; the fact says how many topics go to a person), *Try it on real questions* (the last test run scored a test) and *Go live in one channel* (an inbox is on Auto and its assistant is not switched off on **Channels**). Each step ticks from the running version and the service's own readings, not from unpublished edits (a test run of a draft, or of a version since replaced, still ticks *Try it* and says it is not a run of the version running now), shows one short fact and opens the page that finishes it; the list folds away once all six are done. **Needs you** lists only what an administrator can act on, each opening its page: suggested answers waiting, a source that could not be read (listed only where the sync's results reach the service), a failing test in the last run, and a source token or model allowance ending within 30 days. Milo's four pictures (`milo-face`, `milo-wave`, `milo-clipboard`, `milo-thinking`) are decoration and carry empty alt text. Below these, for the last seven days, the messages handled, answered, held, handed off, how many hand-offs reached a person (no hand-off step failed), how many were answered by a quick reply, the buttons most tapped, and drafts sent as written or edited (from the review queue).
  A client with suggested answers on also gets four figures for the same days: gaps found, closed, waiting and used in replies ([the review list](#the-review-list-in-the-console)).
- **Knowledge** (administrators only; *About your organisation* first, then one list of sources, *Suggested answers*, the approved answers and *Advanced* for how answers are found): the list has a row per source, each one sentence built only from what the service knows, with no dash for a missing value; a value that does not apply is left out.
  With no status file kept, which is every hosted client today, a row says **Live** and how many entries, or **Not read yet**, and a note says when the knowledge last changed when the host sets `INBOX_CORE_KNOWLEDGE_CHANGED`.
  With a status file a row says **Synced** and the time, **Stopped by the secret check** (how many possible private details it found, that nothing from that sync was saved and that the assistant still answers from the knowledge saved before) or **Could not be read** (the same two reassurances); an access token's expiry shows only on a source that has one.
  Each row has **Edit**, which holds the source editor: a website asks for its address and **Every page on this site** or **Only some parts**, with plain address starts to read and to skip (saved as patterns ending in `*`); the include and exclude patterns stay under Advanced, and a pattern of any other shape is kept there untouched.
  The answers file's row says where the file is kept, by its path beside the organisation's settings file in its repository, and that it changes by a commit there.
  The Instagram source shows its model and links to Models, where the model is chosen under *What each job uses*.
  A source added or edited here is read by the next nightly sync once the version is published, when the host gives the sync the service's source list ([How the sync gets the list](knowledge-sync.md#how-the-sync-gets-the-list)): the card and each row added or changed in the open draft say **Read at the next nightly sync**.
  On a host that sets no `INBOX_CORE_SYNC_READ_KEY` the sync can read only the organisation's file, so the card says that, and each such row says the sync does not read it until the file has it too.
  The *Writing suggested answers* card holds the switch ([Turning it on](#turning-it-on)); the *Suggested answers* list below always says **On** or **Off** and, when off, where to turn it on.
  Reading earlier messages is on the Assistant page, under Limits.
  The sync writes the fields above with `--status`; `INSTAGRAM_TOKEN_EXPIRES` (`YYYY-MM-DD`) in its environment records the expiry.
  *Ask for a source* takes a link to a website, a shared Drive folder or a Google Sheet and only records it as a request, then tells the operator through `INBOX_CORE_ALERT_URL` (the request's id and type, never the link; best effort, the request is kept either way).
  The page says it is recorded for the team that runs inbox-core and is not in the knowledge yet.
  The operator adds it to the client's configuration by hand.
  Turning a request into a reviewed configuration change, and starting a sync from the console, are not built yet.
  Below the sources, administrators review suggested answers ([the review list](#the-review-list-in-the-console)).
  Nothing writes the sync status in the nightly GitHub Actions run either, so without a `--status` file written where the service can read it the Knowledge view shows only what is loaded (Live and how many entries, or Not read yet).

- **Who answers** is one short table, "What goes to a person", in the draft; its rows come first, before a topic's own choice. Each row shows when it applies, who answers it, its **Goes to** (the team or agent that Chatwoot's automation rules assign a conversation with the row's label, with Add a rule when there is none; see [Routing a hand-off by its row](#routing-a-hand-off-by-its-row)) and its count of test cases, linking to the Test page. The rows are: the knowledge has no answer or the assistant is unsure (`triage.confidence_threshold`, shown as a whole percentage); the visitor asks for a person or says the answer did not help; refunds, discounts and disputes (a person, fixed); what something costs (`triage.prices`: the assistant from published prices, or a person; `triage.published_money_topics` sits in the row); any topic the administrator adds (the assistant, a person or nobody, with a tick, Must not be missed, in its Edit form that sends it to a senior person); and last "Anything else", the catch-all topic (`triage.fallback_category`), which the assistant answers for a new client. A reply still goes out only when it cites a passage of the knowledge and clears the confidence check; anything else is handed off. There is no choice that holds a draft: a person presses Draft a reply. **Assistant** (tone and fixed replies, read-only beside their editors) shows what the running version does: the tone (`[voice]`), the fixed replies (the holding message, the answer to "are you a bot?", the still-waiting note, and the client's own `[templates]`, built-in texts marked as such) and the AI disclosure line, with `{agent}` filled in.
  Fixed replies for visitors stay in inbox-core's configuration, not in Chatwoot automation rules, which would also fire in conversations the assistant owns and skip inbox-core's checks.
  Each of these cards has its editor on the same page.
- **Channels** (administrators only): the table of inboxes described under "An inbox is turned on or off" below, then *Who is told*.
  *Who is told* says first, read only, that Chatwoot tells whoever its automation rules assign a hand-off or a held draft to (a row's own rule, else the agent `INBOX_CORE_ASSIGNEE_ID` names, else the seeded rule `inbox-core hand-off`), that an agent is told when assigned and a team only when Chatwoot gives the conversation to an online member, and links to Chatwoot's Automation page for the account.
  inbox-core's own notifications (`[notifications]`) are the fold *Also tell a place outside Chatwoot*, shown Off until a place is added; they announce the same hand-offs and held drafts, so a team that lives in Chatwoot needs only the rule, and the fold adds a place outside Chatwoot, reminders for what still waits and quiet hours.
- **One draft across pages** (administrators only): the editor for every setting in the running version, spread over the Knowledge, Assistant, Who answers, Channels and Test pages in place of the former Settings tab and its 14 sections: Organisation, Assistant, Categories, Languages, Money, Tone, Fixed replies, Delivery, Channels, Knowledge, History reading, Notifications, Known questions and Quick replies (the buttons, with a phone preview per channel; see [quick-replies.md](quick-replies.md)).
  It edits a draft copy of the running version; a dot marks each page that differs from it. One bar at the foot of every page holds *Check*, *Run the tests*, *Publish*, *Discard changes* and *History*, and counts only the draft; cards that say they take effect at once (suggested and approved answers, the model route order and keys, the identity request, the source request) are never counted, and *Try a message* changes nothing.
  The Test page holds every test in one table, in plain words (no file, no git, no "eval" or "golden"): a sorting test (a golden test case: a message, its language, the topic it should go to, who should answer, what the message does, and what the answer must mention or must not say) and an answer check (a known question, at most three, with phrases its answer must contain, asked at every check and publish). For an organisation with a test file in its repository (`golden_file` in the settings view), a note above the table says that the sorting tests came from that file and when, or, once the console's sorting tests differ, when the file was last imported and that they have changed since, and that when the file changes its tests replace the sorting tests kept here and the earlier ones stay in History to restore; answer checks come from the settings, not the file; this note is the one place the page names a file.
  *Add a test* opens one form in place, with *Ask it at every publish* to make an answer check; every row has *Edit* and *Remove*, and filters show *All*, *Failed* and *Asked at every publish*.
  *Run all N tests* says how many and that it calls the model; it starts the same background test as the bar's *Run the tests*, so the model key it uses and the rules it applies are unchanged.
  Each row shows what the last run got in words.
  The service keeps the last finished run (`GET /tab/assistant/settings/tests`: the run, with each sorting test's topic, tier and outcome and each answer check's outcome, never a message or a reply, and the digest of the running tests), so the last run's count and time survive a reload.
  Runs use the service's own model, key and judge, the same as replies; the page says so beside the run button.
  A key kept only for tests is not built.
  The page says the results are for earlier tests when the run's digest is not the digest of the draft last checked, or of the running version when the draft holds no change.
  An edited test keeps its old result until it is run again.
  A run scores the sorting tests together only when every topic has a test and each test the assistant answers says what the answer must mention (the rule the publish test already had); until then the page says what is missing and the answer checks are still scored.
  Test changes are part of the draft, and the review under the bar says how many tests the draft adds, changes and removes.
  *Check* runs the service's checks on the draft and shows each case's fit (the problems `golden_fit` names) and the categories with no case.
  A draft that lets the assistant answer more on its own is published only once the golden-set test passes on it: after *Check* its publish button reads *Run the tests and publish*, and a publish of it starts the test, waits while it runs and publishes when it passes, as long as the console stays open; a failed test, an edit or *Discard changes* publishes nothing.
  For any other draft *Run the tests* is an optional button that starts the background test and polls it.
  Turning on quick replies, or adding a button, phrase or welcome text, is published at once without that test: the golden set scores the classifier and the handlers, which a quick reply skips, and a reply's fixed text has its own publish check and the knowledge gate instead ([quick-replies.md](quick-replies.md)).
  *Publish* saves the draft and its cases as the next version, naming the version it was made from, so a stale draft is refused with the settings that changed; *History* lists the versions and restores one as a new version.
  The host's delivery-mode override (`overrides` in `GET /tab/assistant/settings`: `mode`, `channels` and `inboxes`) is shown on the Channels page as a sentence on each inbox row it covers, with that row's mode fixed, because it wins over every mode a version sets; the row's switch still attaches or detaches the bot, as it does under any override.
- **Try a message** (on the Test page): picks the inbox by name and answers in a sentence (what would happen), then the topic, who answers, the knowledge used and the mode; *Keep as a test* saves the typed message as a sorting test with the topic, language, who answers and signals it got (`topic`, `language`, `tier`, `unsorted`, `unsure`, `signals` and `knowledge` in the answer).
  A language the draft does not list is kept as `other`, and a result a person got only because the model was unsure (`unsure`) is kept with the answerer the topic's rules give, because a test assumes full confidence. It runs a typed message through the whole pipeline as a dry run and, folded under the result, shows each step: the guards, the model's triage, the tier decided in code, the knowledge looked at and used, the checks run in code, and what delivery would do under the chosen inbox's mode, with the reply it would give.
  It sends nothing, stores nothing (no conversation, no message row, no send-cap count), writes no audit record and tells nobody.
  It calls the model (a triage call, and an answer call when the message is answerable), so it costs what one message costs and is limited to ten a minute.
  A message that is a quick reply (a greeting, or only a button's words or listed phrase) is matched in code instead: it shows the welcome text or the entry's reply and the menu sent with it, and calls no model.
  It reads no earlier messages, since a typed message has none, and skips the per-sender flood guard, the one guard that remembers senders.
  The typed text and the drafted reply go back to the administrator who typed them and nowhere else.
- **Models** (administrators only): the route order with the route that answered last; then *What each job uses*, a draft card (saved with the version through the one publish bar) where the model each Instagram source uses to read posts is chosen, named by its account with the source's id small beside it, with a sentence that it runs in the nightly sync with the sync's own key, never in this service; then today's spend against the daily cap, the last seven days by route, channel and purpose, and each key's tier (free or billed), credit left and last four characters.
  An administrator can reorder the routes and replace a key: the service sends the change to the host's settings broker (`INBOX_CORE_MODEL_STORE_SOCKET`), which writes the secret store, and `inbox-core-deploy apply-settings` restarts the gateway alone, checks every channel and puts the old order or key back when a check fails ([aws.md](aws.md#change-the-model-from-the-console)).
  A key is entered once in a masked field and is never shown again; the service never holds a provider key.
  `INBOX_CORE_SPEND_SNAPSHOT` names the file the spend watch writes every minute.
  Without the socket the view reads and changes nothing.
- **The Assistant page** holds, in one draft: Profile (name and picture); Greeting and sign-off for the language picked, beside a chat preview that follows the typing (the greeting is `quick_replies.welcome`, the sign-off is `voice.languages.<code>.sign_off`, or the shared `voice.sign_off` where one was saved, the hand-off line is `delivery.holding`); More messages, folded, with the remaining fixed replies and the optional line that says it is an AI (`delivery.disclosure`, empty sends none); Languages, picked by name from one list with the code filled in, each answered by the assistant or by a person (`triage.person_languages`), the first being the default; Tone per language; Quick replies; and Limits, each labelled by what the code counts (replies in one conversation, replies a day, conversations a day with one person, the time zone from a list) with how many earlier messages the assistant reads (`history.turns`, whose messages reach the AI model provider).
  Language names are saved in English, and a language saved with another code or name is shown as saved.
- **Identity** (on the Assistant page, under Profile): the assistant's name and icon (`[agent] name` and `icon`; the icons are `heart`, `star`, `leaf` and `sun`) and the name the seed would give Chatwoot's bot from the running version.
  *Ask for a change* records a new name or icon in the file `INBOX_CORE_IDENTITY_REQUESTS` names and tells the operator through `INBOX_CORE_ALERT_URL` (the request's id only).
  A name changed in the draft (the `[agent]` section of a version) fills `{agent}` in the disclosure line from the next message. Publishing a new name or icon in the draft also changes Chatwoot's agent bot in place, through the host's step broker ([Chatwoot and the secret store](#chatwoot-and-the-secret-store)); a host with no broker leaves Chatwoot's bot as it is: the new name then changes only the `{agent}` disclosure, and the bot keeps the name and icon image the client's file gave the seed (`BOT_NAME` and `BOT_AVATAR_PATH`; `demo.sh` reads both from that file). The seed finds the bot by the address it delivers to, so a rename never makes a second bot.
  The disclosure line may use the name: with `agent.name = "Mai"`, `delivery.disclosure.en = "Hi, I'm {agent}, the Brambleford assistant, an AI."` is sent as "Hi, I'm Mai, the Brambleford assistant, an AI."
  A disclosure that uses `{agent}` without `agent.name` is a configuration error.

Chatwoot says whether an agent is an administrator when they sign in (`role` in their profile), and the session carries it, signed, with the administrator's inbox list (id, channel type, name) for Channels and for choosing which inbox's mode Try a message runs under.
The service refuses every administrator view, Try a message, and the requests to add a source or change the identity, to everyone else, whatever the page shows.

### The Settings entry

Chatwoot lists Settings in its sidebar, and a Dashboard App cannot add to that list.
The seed adds one entry there, **inbox-core**, directly after Agent bots, which Chatwoot's sidebar labels Bots (beside Automation and Macros), without changing Chatwoot's image.
A click shows the console in a frame over the dashboard's main area, to the right of the sidebar, and the address ends `#inbox-core`, so a reload comes back to it.
Any other sidebar item closes it.
The frame is the same page as the tab, opened with `?console=1`: it opens on the administrator pages (Home first), has no *This conversation* button, and tells an agent who is not an administrator that the console is for administrators.
*This conversation*, with the held drafts, stays in the conversation's tab.
Sign-in is the same as the conversation tab's: the dashboard's own sign-in gives the console the agent's access token ([Signing in without a paste](#signing-in-without-a-paste)), or the agent pastes it, and the session is kept in the browser tab's session storage, so the entry and the conversation tab share it.

How it works:

- Chatwoot's installation setting `DASHBOARD_SCRIPTS` holds HTML that Chatwoot adds to every dashboard page except password reset (`app/views/layouts/vueapp.html.erb`; read by Community Edition v4.20.3).
  Its Super Admin page does not list the setting, so the seed writes it with `rails runner` (`DashboardEntry` in `deploy/chatwoot/seed_common.rb`) and clears Chatwoot's settings cache, as `seed_common.rb` does for the other installation settings.
  Nothing in Chatwoot's content security policy blocks it.
- The script holds one console address for each account that has inbox-core, found by the account id in the page's address.
  An account without one gets no entry.
  Each account's seed adds its own address and leaves the others; removing a client takes its address out; none left, the setting is empty.
- Besides the entry, the script signs the agent in ([below](#signing-in-without-a-paste)); that is the only place it calls a Chatwoot API or reads a cookie.
  It catches its own errors, adds nothing when the Settings list is not on the page (the sign-in page, a page of another account) and adds the link again when Chatwoot redraws its sidebar.
  The frame's page keeps the tab's protection: it can be framed only by the Chatwoot origin, and its administrator check refuses everyone else whatever the frame shows.
- It finds the list by the Agent bots link (`aside a[href$="/settings/agent-bots"]`) and copies that row's markup, and it puts the frame in `<main>`.
  Chatwoot's sidebar changes often, so **after each Chatwoot upgrade** run the browser check: `tests/browser_entry.py` signs in with a real browser and asserts the entry after Agent bots, its frame and the way back.
  The demo's end-to-end suite (`tests/demo_e2e/test_17_settings_entry.py`) and `deploy/tests/hosted_e2e.sh` run it when Playwright and its Chromium are installed (`uv run --with playwright playwright install chromium`), and skip it otherwise.
  `deploy/tests/dashboard_entry_test.sh` checks the setting's text and the script in a DOM built from the v4.20.3 sidebar's markup, with no Chatwoot.
  If a change breaks the script, the entry disappears and the conversation tab keeps working; fix the script in `seed_common.rb` and run the seed again.
- The script is public: Chatwoot serves it on every page, the sign-in page included, so it lists each account's console address.
  With one client that is its own address; on the multi-client host it lists every client's, as [hosted.md](hosted.md#what-runs-where) says.
- A client whose service is paused keeps its entry, which then frames an error until it is resumed.

### Signing in without a paste

Chatwoot v4.20.3 tells a Dashboard App frame who the agent is only in the unsigned `appContext` message, which the tab must not trust, so the tab still needs a credential the service can check.
The agent's own access token is that credential, and the dashboard script, which runs in the signed-in agent's own dashboard page, can fetch it for them:

1. The tab (the conversation tab and the console frame alike) posts `{ type: "inbox-core:token-request" }` to its parent, Chatwoot, at the Chatwoot origin.
2. The script answers only a message whose origin is exactly the console address it holds for the account in the page's address (scheme, host and port), and whose sender is a frame of that page.
   A request from any other origin gets no answer at all, not even a refusal.
3. It reads the dashboard's own session from the cookie Chatwoot's frontend keeps (`cw_d_session_info`), asks `GET /api/v1/profile` with those headers, takes `access_token` from the answer and posts `{ type: "inbox-core:token", token }` to that frame, with the console's origin as the target origin.
   If anything is missing or refused (no cookie, a non-200 answer, no token in it), it posts `{ type: "inbox-core:token-unavailable" }` and the tab shows the paste form at once.
4. The tab exchanges the token at `POST /tab/session` exactly as a pasted one, keeps the session in the tab's session storage as before, and signs in again the same way when the session ends (once every ten seconds at most, so a refused session cannot loop).
   After the agent chooses Sign out the tab does not sign them in again until the page is opened anew.

Nothing else changes: the service checks the token with Chatwoot as before, mints the same signed session and action tokens, applies the same inbox limits and administrator check, and records the same reviewer.
The token is held in a variable of the dashboard script and of the tab only while it is exchanged; it is never logged, stored or put in an address, and the service does not log it.
If Chatwoot refuses the token, for instance because the account requires two-factor authentication the agent has not set up, the sign-in is refused exactly as for a pasted token: the tab shows the service's message above the paste form.

The paste form stays as the way in wherever the script is absent, refused or fails: another browser or the mobile app (neither runs the dashboard script), a Chatwoot upgrade that changes the profile answer or the session cookie, or a script that was removed.
When the script is absent nobody answers, so the tab shows the form after four seconds.
Run the browser check after each Chatwoot upgrade: it asserts sign-in with no paste, that frames at other origins hear nothing, and each fallback.

The script's only other job, adding the Settings entry, calls no Chatwoot API and reads no cookie or token; signing in is the one place it does.
The cost is that the script, which Chatwoot serves on every page, reads a session cookie and a profile that holds the agent's token; it gives that token only to the console's exact origin, and a person who can edit the installation's `DASHBOARD_SCRIPTS` setting could change that, as they already could by changing any script on every dashboard page.

## Settings you can change while it runs

Every `client.toml` setting (tone, triage categories, templates, delivery, notifications, knowledge sources) can be created, changed and removed by an administrator while the service runs, live in seconds and with no restart.
The service keeps the settings as numbered versions in its own database (`inbox_settings_versions`): the mapping `ClientConfig.from_mapping` reads, validated whole before it is saved, with who saved it, when, a short note, where it came from and the names of the settings it changed.
Where a version came from is `console` (an administrator's publish), `file` or `restore`.
Each version also keeps the client's golden cases (`inbox_settings_golden`), so a category and the cases that test it are changed together and restored together.

- **The files.** At start-up the mounted `client.toml` and the golden set (`INBOX_CORE_GOLDEN`) are imported as version 1. Each file is compared with the last one of its kind imported: a file whose content differs becomes a new version with source `file`, which takes only that file's part and keeps the other part from the newest version; a file with the same content (a comment or layout change) adds nothing, so a console change survives a restart. A golden set file that cannot be read or validated is logged by the kind of problem, never its text, and is not imported; the service still starts. The settings view names the newest import of a golden set file as `golden_file` (its version, its time, and whether the running tests are still exactly the file's), and the Test page says so, with this rule: when the file changes, its tests replace the console's, and the earlier ones stay in History to restore. A client with no file has no `golden_file` and the page keeps its empty state. If the newest version no longer validates, or validates but cannot be built on this host, the service starts on the newest earlier version that builds (the imported file is version 1), tells the operator once, for the newest version it skipped, that this restart now runs an earlier one, and leaves the failed one to be restored or replaced.
- **The commands.** `remind`, `modes` and `questions` (the known questions the deploy gate asks) read the newest version that validates from the same database, so they agree with the service unless that version cannot be built on this host, which they do not try. The knowledge sync (`python -m inbox_core.knowledge sync`) takes the sources to fetch from the running version when it is given the service's address and read key, and from the mounted file otherwise ([knowledge-sync.md](knowledge-sync.md#how-the-sync-gets-the-list)).
- **A publish names its base.** It is refused with `409` and the names of the settings and golden cases that changed since the base when a newer version exists. The version number is the table's primary key, so two publishes from one base cannot both succeed.
- **Swapped in place.** The classifier and its prompt, the handlers, the notifications, the operator alerts, the history reader and the fallback delivery are rebuilt and replaced together. The store, guards, conversation leases, send caps' counts and hand-off actions are the ones already running. A message being handled finishes under the version it began with, including its delivery modes, languages sent without review and send-cap limits.
- **Fast.** On the worked example over SQLite, the swap itself took about half a millisecond and a whole publish (checks, save and swap) about six; a second worker caught up in about two. A publish that widens nothing never runs the golden set. Testing a draft against it is the long step: it makes up to three model calls per case, one after another (classify, answer, judge). On the worked example's 43 cases through a billed Gemini key, the triage half alone took 183 seconds, past the 100 seconds a tunnel in front of the service keeps a request open, so the test runs in the background (below).
- **Every worker catches up.** Each message, and each console read, compares the database's newest version number with the one the process runs and rebuilds when it is behind.
- **A version that fails to build changes nothing.** The service keeps the version it runs, tells the operator once for that version through `INBOX_CORE_ALERT_URL`, and tries again only when a newer version exists. A restart does the same: it runs the newest earlier version that builds instead of stopping.
- **No secrets.** A version holds `${VARIABLE}` placeholders; a setting named like a secret, or text shaped like a key or a password in a URL, is refused, and the refusal names the place and never the value.
  A notification address whose `${VARIABLE}` names one of the service's own variables (`INBOX_CORE_*` or `CHATWOOT_*`, `CHATWOOT_HISTORY_TOKEN` included) is refused too, so an administrator cannot have the service's encryption keys, database address or Chatwoot tokens sent to a host of their choosing with the next hand-off.
  Give an address a name of its own, such as `${TEAM_CHAT_URL}`, and type its secret in the console or set it in the service's environment; the operator's `INBOX_CORE_ALERT_URL` is added by the service after the settings are read, so it needs no placeholder.
  The rule covers those two families of names only: an address can still name any other variable in the service's environment, so keep a key an administrator must not see, such as a model provider's key, out of it (behind a gateway, as the demo bundle and the multi-client host do).
  A client file that names one stops the service at start-up with the problem, as any invalid file does, and a stored version that names one no longer validates, so a restart runs the newest earlier version that builds and tells the operator, as **The files** above says.

Every publish and restore runs the code checks and the client's known questions (`smoke_checks`); a failure refuses it. The golden-set test runs in the background: `POST /tab/assistant/settings/check` with `golden: true` starts scoring the draft's own golden cases in the background and returns at once with `golden_run` (an id, `running`, the `digest` of the draft under test and its `started_at`; the report's own `digest` says which draft it checked, its settings and the golden cases it is tested with (the running version's when it names none), so a run with the same digest tests the draft on screen) and no `golden_set` entry in its checks; `GET /tab/assistant/settings/golden/{run}` gives `running`, then `done` with the golden-set result (executive recall 100% and groundedness 90% or more). One test runs at a time for the whole client: a second start answers 409 with the check report this request just ran and the running run, so a second tab or administrator sees what is under test. The run record is in the database (`inbox_golden_runs`, holding the result summary and each test's topic, tier and outcome, never a message or a reply), so any worker answers the poll, and a run that never ends is dropped after 30 minutes. The check's own `passed` covers the code checks and known questions only.

Checks grow with risk. The report's `golden_required` is true when the draft lets the assistant answer more on its own than the running version: a category it may answer, a lower confidence threshold, a looser price rule (`always_hand_off` to `published_prices_only`), a new published-money topic, a lower `knowledge.min_score`, whole-knowledge answering, a mode that sends more (a raised `mode`, or an inbox or channel override removed or added so that a higher mode applies), a language the assistant answers that it did not before (one added to `triage.languages`, or taken off `triage.person_languages`), a higher cap.
Such a publish or restore is saved only once a golden-set test of that exact draft (its settings and the golden cases it is saved with, by `digest`) has passed, in a run started within the last hour.
Until then it saves nothing and answers `202` with `held: true`, the `golden_run` it started (or joined, when a test of the same draft was already running) and the check `report`; the same publish sent again once that run is `done` and passed is saved.
A check with `golden: true` of the same draft counts, so a test already run is not run again.
While a test of another draft runs, the publish answers `409` with that `golden_run` and starts nothing.
A failed test publishes nothing, so a widening change cannot go live while its test fails, including when the draft has no golden cases or the service has no judge model; a service that keeps no golden runs refuses it with `422`.
A draft that widens nothing is saved at once, and the test stays optional for it.
The start-up import of the mounted files is not held, so a host that changes the mounted `client.toml` publishes it without the test.
A golden-set test calls the model as the service does, so it is a billed run.

A draft carries its golden cases in `golden_cases`, the same list of tables as the file's `[[cases]]`, beside `settings`: a check or publish that leaves it out uses the running version's cases (a check) or the base version's (a publish), and a publish that names it saves the cases in the same version, with each changed case named in the version's changes as `golden.cases[<id>]`.
So a draft that moves a category to `auto_answer` brings its cases, with `expected_tier` and what an answer must mention, in the same publish, and the golden-set test scores that draft against them.
Every report whose code checks pass carries `golden_fit`, worked out in code with no model call: for each case its id, category, the tier the draft gives it and each rule of the golden-set file it breaks under the draft (such as an `expected_tier` the draft no longer gives, or a category the draft no longer has), and the draft's categories no case tests; any other report or refusal carries `golden_fit` as null.
A misfit is reported, never a refusal, and the skipped golden-set check says how many cases do not fit.
Golden cases are held to the same rules as settings: plain data, at most 512 KiB, and no text shaped like a secret.
A restore brings back the version's golden cases with its settings, and takes the same checks as a publish: the code checks and known questions, and the golden-set test when the restored version lets the assistant answer more than the running one.

Endpoints, all behind the tab's administrator check (writes also from the tab's own origin): `GET /tab/assistant/settings` (the running version, with its `golden_cases`, the host's delivery-mode `overrides` read only, the knowledge entries a quick reply button may answer from with each entry's replies as `quick_reply_entries`, and the words the service adds around a menu as `quick_reply_texts`), `POST /tab/assistant/settings/check` (a draft's checks, saving nothing), `POST /tab/assistant/settings/try` (a typed message through a draft as a dry run), `POST /tab/assistant/settings/publish`, `GET /tab/assistant/settings/versions`, `GET /tab/assistant/settings/versions/{version}`, `POST /tab/assistant/settings/restore` and `GET /tab/assistant/settings/versions/{version}/export` (the version's settings as TOML, written by the service without a TOML package, so comments in a file are not kept; its golden cases are read from `GET /tab/assistant/settings/versions/{version}`).
Tier rules, reply checks and prompt wording stay in code; secrets stay in the secret store; the host's mode switch (`INBOX_CORE_MODE`) stays an operator override.

### Chatwoot and the secret store

Three settings live outside a version, so a publish changes them first and saves the version only when each step worked: the assistant's name and icon (Chatwoot's agent bot), which inboxes the assistant answers (the bot attached to each), and a secret (a notification address's `${VARIABLE}` or `CHATWOOT_HISTORY_TOKEN`).
The service holds no Chatwoot administrator credential and no secret-store permission, so it asks the host's step broker over the Unix socket `INBOX_CORE_HOST_STEP_SOCKET` names, one JSON line each way (`deploy/chatwoot/step_broker.py serve`, which holds the client's administrator token from the host's token file, never the service).

- **The bot is renamed in place.** The broker finds the account's one bot by the address it delivers to, which a rename never changes, and updates its name, uploads its icon, or deletes the icon (Chatwoot's `DELETE agent_bots/{id}/avatar`) when none is chosen. It never creates a bot, so a rename cannot leave a second one. The account seed finds the bot the same way. An account that the old name-based lookup already gave a second bot keeps it: the seed picks the lowest id, and gives every other bot at the same address a new access token, so only the chosen bot's token works. The extra bot is not deleted, because that would clear the sender of its messages.
- **An inbox is turned on or off** by attaching or detaching the same bot, when the version is published. The Channels page is one table of the account's inboxes, each by its Chatwoot name and kind of channel, with a choice for the assistant (the bot attached or not) and a mode (Draft or Auto) beside it; it replaces the separate mode, inbox and Overview lists. An inbox is picked from that list, never typed as a number. A mode saved for an inbox Chatwoot no longer lists shows as its own row with Remove. Where the host runs no step broker, the switch is not shown and the mode list offers Off instead. A mode for a kind of channel or for every channel that an earlier version holds still applies and is shown on the row as where the mode comes from; the page does not edit it.
- **A secret is typed once** in a masked field beside the setting that reads it (on the Channels page under Who is told, in the fold Also tell a place outside Chatwoot, for each `${VARIABLE}`, on the Assistant page under Limits for the history reader's token). It goes to the broker, which keeps it in a root-only file, and the console afterwards shows only that it is saved and its last four characters. A version holds the placeholder, never the value, and a check or a Try a message sees the typed value without storing it. The service reads the stored values when it builds a version, so a saved address is used from the next message with no restart.
- **History reading refuses to save without its token.** Turning `[history]` on needs the token, from the broker's store or the deployment; without one the check and the publish fail with "history reading needs its token" and why a bot's token cannot do it.
- **A failed step publishes nothing.** The publish answers 502 with the host's own reason and the step that failed; the version stays as it was. Earlier steps stay done and are safe to repeat, so publishing again is safe. Without a broker, a publish that changes an inbox or a secret answers 503; a name or icon alone is still saved, and changes only the `{agent}` disclosure, because the seed reads the client's file, never a version.
- **The seed and the console.** On a host that runs the broker (the local stack and the multi-client host both do, with the seed told by `BOT_STEP_BROKER=true`), the account seed sets the bot's name and icon only when it makes the bot, and attaches the bot to an inbox only the first time it sees that inbox (it keeps the ids on the account, as `inbox_core_bot_inboxes`), so a later seed run never puts back what an administrator changed in the console. After that, the bot takes the name and icon of each version imported from a changed client file, through the broker, so a client-file change after a console rename puts the file's name back on the bot, as it does on the version. A failure is only logged and the version still runs; publishing the same name in the draft makes no step, because it matches the running version, so change the name to something else and back to correct the bot. An unrelated seed run or restart leaves the bot as the console set it. On a host with no broker (the demo bundle, a single-client host) the seed still sets them from the client's file on every run.
- **Where the broker runs.** The local stack has a `step-broker` service in `deploy/chatwoot/compose.yaml`, and the multi-client host has a `steps` service per client in `deploy/hosted/compose.client.yaml` (container `ic-<name>-steps`). Each runs the release image as root with `step_broker.py` and the icons mounted from the checkout, reads its own `steps.env` (the client's administrator token and bot address, written beside `retention.env`), and answers on a socket in a volume that only that client's service mounts, so one client's service cannot reach another's broker. The stored secrets are in the broker's own volume, `steps_state`, which the backup does not include: type the secrets again after a restore.

`GET /tab/assistant/settings/chatwoot` gives the inboxes (with each one's channel kind) with whether the bot answers each, the bot's name, the account number (for the link to Chatwoot's Automation page) and which secrets are set (last four characters only); `POST .../publish` takes `assistant_inboxes` (inbox id to on or off) and `secrets` beside the draft, and `POST .../check` and `.../try` take `secrets` so a draft is checked with what it is about to save.

A service started with a configuration object rather than a file keeps no versions and answers these endpoints with `503`.

## When the service is down

If the service cannot finish a message (the store, a model or Chatwoot's API failing), it retries with back-off, then sends the client's holding text through the core's delivery rules, under the mode of the webhook's inbox and channel (the strictest mode configured anywhere when the webhook names neither), which send it in `draft` mode too (once per conversation per process, or again after the conversation is resolved) and opens the conversation with a note and the label `inbox-core-unavailable`.

If the whole service is down, Chatwoot opens the conversation itself ("marked open by system due to an error with the agent bot") and tells the visitor nothing.
The seed adds an automation rule for that, `inbox-core unavailable`: on `conversation_opened`, if the conversation is in a website widget inbox and has no labels, send a holding message and add `inbox-core-unavailable`.
The rule names the account's website inboxes by id, so a website inbox added later in the dashboard gets it on the next seed run.
Email, Messenger and Instagram inboxes never get it: there an unlabelled conversation is also opened for reasons that are not an outage, such as mail Chatwoot imported before the bot was attached, a resolved conversation reopened by new mail, or a person changing its status, and the rule would send the holding message to a real person, by email for an email inbox.
A seed run on an older stack updates the rule in place.
The widget shows that message as from "Bot", Chatwoot's name for an automation.
Because the service labels every conversation it processes and labels a hand-off before opening it, the rule does not fire for an agent taking over a conversation the bot handled, nor for a normal hand-off.

To make it work, and its limits:

- The seed turns off the widget's email-collect prompt. That prompt posts two template messages with each new conversation, the bot receives those too, and while the service is down each failed delivery opens the conversation at the same moment, so the rule fired three times. If you turn it back on, expect the holding message up to three times during an outage.
- A conversation the bot already handled gets no holding message if the service goes down mid-conversation: it is labelled, so the rule does not fire. Chatwoot still opens it for a person.
- A person opening an unlabelled conversation by hand from the status menu also triggers the rule.
- Conditions on the assignee do not help: inbox auto-assignment gives the conversation to an online agent as Chatwoot opens it.

## Logs

Chatwoot at its default `LOG_LEVEL=info` writes visitor text to its rails and sidekiq logs.
The stack sets `LOG_LEVEL=warn` (rails' `config.log_level` and sidekiq's logger both read it).

The end-to-end suite proves it: it sends unique phrases through every path (answered, handed off, a staff reply from the dashboard, and the service down), then searches the whole log of every container (rails, sidekiq, postgres, redis, the service and the widget page) for them, and for the phrases the rest of the suite used.
At `warn` none was found.
As a control, the same search at `info` found a phrase in 4 rails lines and 5 sidekiq lines, and none in the service's log.

What does reach Chatwoot's logs at `warn`, precisely:

- When delivery to the bot fails, sidekiq logs the webhook URL, path token included (`lib/webhooks/trigger.rb`, `handle_failure`).
- If the service ever answered 429 or 500, sidekiq would log the whole payload, visitor text included (`app/jobs/agent_bots/webhook_job.rb`); the service never does, and a proxy in front of it must not either.
- Errors are logged at `error` with their messages; none seen in these runs carried message text, but that is not a proof for every error Chatwoot can raise.

The service's own logs carry ids, decisions, counts and exception type names, plus httpx's request lines (method, URL path, status); its access log is off because the webhook URL holds the path token.

## Retention

Chatwoot Community Edition keeps every transcript; its scheduled jobs resolve conversations but never delete them.
`stack.sh retention DAYS` (or `python -m inbox_core.chatwoot retention --days N` with `CHATWOOT_ADMIN_TOKEN` set for that run only) deletes every conversation whose last activity is older than N days, waits for Chatwoot's background deletion to land, deletes the contacts left with no conversation, and then erases the core store's content older than N days, keeping its skeleton.
It also trims the audit file (`INBOX_CORE_AUDIT_PATH`) to the records of the last 400 days, or of `--audit-days M` (`stack.sh retention DAYS AUDIT_DAYS`), at least 62: the reports count from those records, so they outlive the transcripts.
`python -m inbox_core.chatwoot trim-audit --days M` trims the audit file alone and needs no token.
Deleting is for administrators only, so the run uses an administrator's token; the service never holds one.
Schedule it with cron or your platform's scheduler, and read its JSON report of counts.
To erase one person on request, not by age, `stack.sh erase CONTACT...` (or `python -m inbox_core.chatwoot erase --contact ID`, with the same token) deletes their conversations and contact and erases their content in the store ([erase-one-person.md](erase-one-person.md)).

## The end-to-end suite

```sh
./deploy/chatwoot/stack.sh up
uv run pytest -m e2e tests/e2e
```

It is marked `e2e`, which the default run deselects, and it skips itself if the stack is not up.
`stack.sh quick on|off` appends `deploy/chatwoot/quick_replies.toml` to the service's configuration, which `tests/e2e/test_14_quick_replies.py` uses for a website tap and for the payloads Chatwoot builds for Messenger and WhatsApp.
It switches the service's mode and `show_sources` as it goes and leaves them in `auto` and off; it takes about four minutes.
It covers: an answer in the widget with no source in it, and its sources in a private note the widget does not show; with `show_sources` on, an answer ending with its public link and no id or title, an answer from an entry without a page with no line, and an approved draft reaching the widget with the line the reviewer saw; a hand-off with its holding message, labels, note and assignment; a hand-off and a held draft each notifying only the service's assignee, once, with the seed's rule configured for someone else, and an answered conversation notifying nobody; a person replying silencing the bot; draft mode holding an answer and nothing of it reaching the visitor, and a hand-off's holding message sent at once; a draft sent as written, sent edited, and discarded from the tab; the hostile cases (no session, a session signed with another secret, the bot's token trying to sign in, a replayed send, another conversation's draft with this conversation's token, an expired session signed with the real secret, a draft already sent, cross-origin requests and the framing policy, and an agent removed from the inbox); the service-down fallback and that neither a hand-off nor an agent taking over triggers it; the retention job in Chatwoot and the core; the log proof above; and an email inbox, whose emails are handed to Chatwoot's own `Imap::ImapMailbox` as if fetched from the mailbox, with nothing sent or received: a reply answered from the visitor's words and not the quoted thread, an automatic reply dropped, labelled `automated` and resolved with no survey, mail from a no-reply address closed the same way with no model call, mail triage skips closed, an out-of-office reply in a thread a person answered left open, the seed turning an email inbox's satisfaction survey back off, a question only in the subject answered, the seed attaching the bot to the inbox, Liquid in a reply sent as written, and the service-down fallback rule sending nothing by email; and, in one running service with `stack.sh mode auto email=draft`, the website chat answered at once while the email inbox holds a draft, each audit record, note and the draft tab saying which mode applied and where it was set, the held draft sent from the tab, and an inbox's own mode coming before its channel's.

## Evidence

Screenshots from the running stack, in [`docs/evidence/chatwoot/`](evidence/chatwoot/):

| File | What it shows |
|---|---|
| `01`, `02` | An answer in the widget, with no source in it, at desktop and phone widths |
| `03`, `04` | A hand-off: the holding message in the widget; the note, labels, assignment and reopening in the dashboard |
| `05`, `06` | A volunteer takes over and replies; the bot then stays silent on a question it would have answered |
| `07` | Draft mode: nothing reaches the visitor |
| `08` to `12` | The tab: signing in, the draft with its sources and decision, edited, sent, and the edited reply in the widget |
| `13`, `14` | The tab at a phone width, and a discard |
| `15`, `16` | The tab refusing to be framed by another origin, and opened outside Chatwoot |
| `17` | The service stopped: Chatwoot's fallback rule tells the visitor, once |
| `18` | The same kind of answer in the agent dashboard, followed by the private note naming its source |
| `19` | With `show_sources` on: the answer in the widget ending with a link to its public page, and no id or title |

## Regenerating code

```sh
uv run python scripts/generate.py          # regenerate
uv run python scripts/generate.py --check  # what CI runs: fail if the committed code is stale
```

The service's routes and models come from `src/inbox_core/chatwoot/openapi.yaml` (fastapi-code-generator, with the template in `codegen/service`).
The Chatwoot client comes from Chatwoot's own spec at the pinned tag, checked against its SHA-256 and cut down to the operations in `codegen/chatwoot/operations.txt`, plus `codegen/chatwoot/overlay.json`: conversation delete (served by Chatwoot, missing from its spec) and the `snoozed` conversation status (in Chatwoot's model, missing from its spec), each citing the source.
Never edit `_chatwoot_api` or `_service_api` by hand.
