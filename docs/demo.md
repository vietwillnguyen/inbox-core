# The public demo

`deploy/demo/` is a deployable bundle that runs inbox-core in public for a made-up business, Quillmoor Cycle Works.
A visitor chats in Chatwoot's website widget on a small page; the core answers from the shop's knowledge base and passes everything else, repair advice included, to a person, who can have it draft a reply.
It is meant to run on one small server with one command.

Going live needs only:

1. a server with Ubuntu 24.04, amd64 or arm64, and 4 GB of memory plus a 2 GB swap file (or 6 GB without swap, see [Sizing](#sizing));
2. a domain name you can add DNS records to;
3. a Gemini API key from Google (billed for paying clients; the free tier for the demo and trials, see [aws.md](aws.md#5-the-model-keys)) and an OpenRouter API key on an account with credit, for Gemini Flash-Lite from either, the second taking over when the first fails (either one alone works too; see [aws.md](aws.md#5-the-model-keys)), with a daily spend you are comfortable with.

Everything else, including every secret, is generated on the server by the bring-up command.

To run it on AWS with no inbound port at all, behind a Cloudflare Tunnel, and deploy new versions by pushing a release tag, follow [aws.md](aws.md) instead of the server steps below.

## What is in the bundle

| Container | Image | What it does |
|---|---|---|
| `tunnel` | `cloudflare/cloudflared:2026.10.7` | Only with `DEMO_TUNNEL=on`: connects out to a Cloudflare Tunnel, so nothing is published (see [Behind a Cloudflare Tunnel instead](#behind-a-cloudflare-tunnel-instead)) |
| `proxy` | `traefik:v3.6.2` | The only published ports (80, 443). Certificates from Let's Encrypt, per-address rate limits, and routing; everything not listed below answers 404 |
| `rails`, `sidekiq` | `chatwoot/chatwoot:v4.20.3-ce` | Chatwoot Community Edition: the widget's API and the owner's dashboard |
| `postgres`, `redis` | `pgvector/pgvector:pg16`, `redis:7-alpine` | Chatwoot's database and queue, and the gateway's own database for its records; Redis also keeps the model spend counter |
| `inbox-core` | built from this repository | The Chatwoot connection ([chatwoot.md](chatwoot.md)) with the shop's configuration, reaching the model through the gateway |
| `litellm` | `ghcr.io/berriai/litellm:v1.108.33` | The model gateway: the one model name inbox-core asks for, `assistant`, mapped to the routes in `DEMO_MODELS` with fallback, and the daily spend cap; it records every call, metadata only ([Spend and usage](#spend-and-usage)). Never published, except its dashboard in a local run or on the host's loopback ([The LiteLLM dashboard](#the-litellm-dashboard)) |
| `spend-watch` | the gateway's image | Every minute: keeps the gateway's records free of text, and sends the 50% and 80% budget alerts and the daily spend summary ([Spend and usage](#spend-and-usage)) |
| `page` | `busybox:1.37` | The visitor's page with the widget, and the 404 for everything else |
| `reset` | the inbox-core image | Deletes conversations and contacts older than a day (`DEMO_RESET_DAYS`), and audit records older than 400 days (`DEMO_AUDIT_DAYS`), every hour; with `DEMO_RESET_DAYS=off`, only the audit records |

Every image is published for `linux/arm64` as well as `linux/amd64`.

Three host names point at the server:

| Host | Serves |
|---|---|
| `DEMO_DOMAIN` (for example `demo.example.com`) | The visitor's page |
| `chat.DEMO_DOMAIN` (or `DEMO_CHAT_HOST`) | Chatwoot: the widget's API and the owner's dashboard |
| `bot.DEMO_DOMAIN` (or `DEMO_BOT_HOST`) | inbox-core's tab and console page only (`/tab`), which the dashboard frames |

inbox-core's webhook, `/healthz` and `/metrics`, and the gateway are reachable only inside the compose network.

The shop's configuration, knowledge base (thirty-three entries, two of them made-up price lists, one the shop's made-up email address, which `knowledge.allow` lets an answer give), golden set and stand-in rules are in `deploy/demo/client/`.
Everything about the shop is invented; nothing describes a real business, place or person.
To run another client's configuration and knowledge in the bundle instead, on your own machine, see [With another client's configuration](#with-another-clients-configuration).

## How it behaves

- A question the knowledge base covers is answered.
  The visitor never sees a knowledge entry id or title; the owner sees the entries it was based on in a private note on the conversation (which the widget never shows), in the draft tab for held replies, and in the audit record.
  The demo turns `delivery.show_sources` on to show the feature: when an entry the answer used names a public page in a `URL:` line, the answer ends with a link to it, such as `More: https://quillmoor-cycles.example/visit`, which the widget shows as a link.
  Seven entries name one (opening hours and where the shop is share a page, rentals, the free class, gear advice, and the two price lists, which share a page); the pages are on the reserved `.example` domain and do not exist, so the links lead nowhere.
  An answer from an entry without a page has no line; see "Sources" in [design.md](design.md).
- Repair advice (`repair_advice`) goes to a person: the topic is not answered by the assistant, so the visitor gets the holding message and the owner presses Draft a reply on the conversation in the `inbox-core settings` tab in the dashboard to get a draft to send, edit or discard.
  A draft ends with its link line, so the owner reviews exactly what the visitor will get.
- A question about a listed price is answered: the shop sets `triage.prices = "published_prices_only"`, and its knowledge base lists made-up prices (a basic service £45, a full service £120, a puncture repair £12, a fitting £60, and day and week rental rates).
  "How much does a basic service cost?" gets the price list entry and a link to its page (`More: https://quillmoor-cycles.example/prices`).
  The core checks in code that every price in the answer is written in the entry it cites; an answer with any other price (a model that rounds, works one out or invents one) goes to a person instead, as `needs_executive`.
  See "Prices" in [design.md](design.md) for exactly how the check works.
- Discounts, haggling ("would you do it for £30?"), refunds, deposits, disputes and custom quotes are not price questions: they get the holding message and go to a person, as before.
- Bookings, questions about an order, complaints, safety, press, anything unsure and anything off-topic get the shop's holding message, which says this is a demo, and the conversation is opened for a person with a staff note saying why.
- Chatwoot tells the owner: every hand-off and held draft that nobody has is assigned to the owner once it is open, and Chatwoot notifies them of the assignment (in the dashboard's notifications, and by email or push where those are set up).
  This is Chatwoot's own automation rule and assignment notifications, set up by the seed; the bundle does not set `INBOX_CORE_ASSIGNEE_ID`, the other way to do it; see "Telling a person" in [chatwoot.md](chatwoot.md).
- A conversation the assistant answered stays with it: Chatwoot keeps it pending (the bot's queue), assigned to nobody, and notifies nobody.
  The dashboard's conversation list opens on open conversations, which shows none of these, so the seed gives the owner a folder in the sidebar, **With the assistant**, that lists them; picking Pending or All in the list's status menu shows them too.
  The smoke test's questions (`demo.sh smoke`, which the AWS demo's deploy agent runs after every deploy) are not: it deletes each conversation and contact it made once its checks are done.
  See "Where a person finds a conversation", under "Telling a person" in [chatwoot.md](chatwoot.md).
- The inbox has the shop's business hours (Tuesday to Friday 8am to 6pm, Saturday 9am to 4pm, UK time).
  A visitor who writes while the shop is closed gets Chatwoot's out-of-office message once a day, saying when a person will be back, and the assistant still answers what it can.
- The tier is decided in code from the shop's category table, so a message telling the assistant to ignore its instructions has nothing to change.

## Sizing

Measured on the local bundle (amd64) after its end-to-end suite had run:

| Container | Memory |
|---|---|
| `sidekiq` | 571 MiB |
| `rails` | 516 MiB |
| `litellm` | 654 MiB (606 MiB on LiteLLM v1.103.2, 508 MiB before it kept its records in a database) |
| `inbox-core` | 225 MiB |
| `postgres` | 132 MiB |
| `proxy`, `redis`, `reset`, `page` | 40 MiB together |
| `spend-watch` | 39 MiB |
| **Total** | **about 2.1 GiB** |

The `litellm` and `spend-watch` figures were measured after `up` and the smoke test, with the gateway keeping its records.
Run `./deploy/demo/demo.sh memory` on the server for its own numbers.
On one machine, `up` keeps to two demo stacks at a time by default; see "How many stacks run at once".
Each container has a memory limit in `compose.yaml` (4.8 GiB in total), so one runaway process cannot take the server down.

- **2 vCPU and 4 GB** is enough: the public demo runs on an AWS `t4g.medium` (2 Graviton vCPU, 4 GB) with a 2 GB swap file for the image build ([aws.md](aws.md)).
  More memory leaves more room for the image builds and Postgres's cache.
- Machines with 1 or 2 GB are too small: Chatwoot alone needs more than 1 GB, and the whole bundle about 2 GB.
- Disk: about 6 GB of images plus the data, so a 30 GB disk is plenty.

The bundle was also brought up with every container on `linux/arm64` (under emulation on an amd64 machine): it seeded, served, and passed `demo.sh smoke`.
The first start under emulation took about twenty minutes; an arm64 server, such as the AWS demo's Graviton instance, runs these images natively.

## Before you start: prove the real model

The bundle's end-to-end suite runs on the stand-in, which is not a model.
Before switching the demo to Gemini, score Gemini on the shop's golden set from a development machine (it makes about fifty model calls).
Through OpenRouter, name the same model the demo calls, and a judge OpenRouter serves:

```sh
uv pip install 'inbox-core[litellm]'
export OPENROUTER_API_KEY=...    # in your shell only, never in a file in the repository
uv run python -m inbox_core.evals triage --config deploy/demo/client/client.toml \
    --golden deploy/demo/client/golden.toml --model openrouter/google/gemini-3.5-flash-lite --out triage.json
uv run python -m inbox_core.evals groundedness --config deploy/demo/client/client.toml \
    --golden deploy/demo/client/golden.toml --knowledge deploy/demo/client/knowledge.md \
    --model openrouter/google/gemini-3.5-flash-lite --judge-model openrouter/google/gemini-3.5-flash \
    --out grounded.json --answers-out answers.json
```

These direct calls send no provider preferences unless you add them, so OpenRouter may serve them from a different endpoint than the demo uses.
Add `--extra-body` to either command to send the demo's provider preferences (`data_collection: deny` and `zdr: true`, see [With Gemini through OpenRouter](#with-gemini-through-openrouter)) with every call, the judge's included:

```sh
    --extra-body '{"provider": {"data_collection": "deny", "zdr": true}}'
```

The default judge, `gemini-3.5-flash`, is a second paid model from the family that writes the answers.
For an independent judge that also meets zero data retention, name `openrouter/openai/gpt-4.1-mini` with `--judge-model`: on 2026-12-18 OpenRouter's public list of zero-data-retention endpoints (`GET https://openrouter.ai/api/v1/endpoints/zdr`) held two for it, and it accepts structured output.
It is a different model family, so it does not grade its own answers, but its agreement with the default judge on this golden set has not been measured: compare one run with each before relying on its scores.
To score the route the demo runs through a gateway instead, send the triage through a gateway started from the bundle's LiteLLM image with `deploy/demo/litellm/config.yaml`, the routes file for OpenRouter alone (`python3 -I deploy/demo/litellm/routes.py openrouter`, written to `routes/assistant.yaml` beside the config) and its empty embedding routes file (`python3 -I deploy/demo/litellm/routes.py embedding openrouter`, written to `routes/embedding.yaml`, which the config also includes) and the same `OPENROUTER_API_KEY`, using the model name `assistant` and its address:

```sh
export LITELLM_PROXY_API_KEY=...    # the gateway's master key
uv run python -m inbox_core.evals triage --config deploy/demo/client/client.toml \
    --golden deploy/demo/client/golden.toml --model litellm_proxy/assistant \
    --api-base <gateway URL> --out triage.json
```

With a Google key instead (`GEMINI_API_KEY`), leave out `--model` and `--judge-model`: the defaults are Gemini's own.

The triage runner exits 1 if any `needs_executive` case is missed; do not go public until it passes.

## Bring it up on a server

The public demo is hosted on AWS by following [aws.md](aws.md); the steps below are for a server of your own.

### 1. The server

Any server with Ubuntu 24.04, amd64 or arm64, and at least 4 GB of memory plus a 2 GB swap file, or 6 GB without swap, will do (see [Sizing](#sizing)).
On a 4 GB server, add the swap file before the first bring-up, because the image build runs next to the containers:

```sh
sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile
sudo mkswap /swapfile && sudo swapon /swapfile
echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
```

Allow inbound TCP 80 and 443 from anywhere: in the hosting provider's firewall or security group, and in a firewall on the server itself if it has one.

Install Docker Engine with the compose plugin, git and Python 3.11 or later (Docker's own apt repository has arm64 packages), and add your user to the `docker` group.
If Redis exits with a warning about `ARM64-COW-BUG`, the kernel is too old for it to save safely: update the kernel rather than silencing the warning (Ubuntu 24.04's is fine).

### 2. DNS

Add two records at your DNS provider, both pointing at the server's public IP address:

| Type | Name | Value |
|---|---|---|
| `A` | `demo.example.com` | the server's IP |
| `A` | `*.demo.example.com` | the server's IP |

The wildcard covers `chat.` and `bot.`; two plain `A` records for those names work as well.
If the DNS provider can proxy traffic (Cloudflare's orange cloud), leave it off: certificates are issued by HTTP challenge on the server, and the rate limits count the client's own address.

### 3. Settings

```sh
git clone https://github.com/vietwillnguyen/inbox-core && cd inbox-core
cp deploy/demo/.env.example deploy/demo/.env
chmod 600 deploy/demo/.env
```

Fill in `deploy/demo/.env`:

| Setting | What to put |
|---|---|
| `DEMO_DOMAIN` | the page's host name, such as `demo.example.com` |
| `DEMO_ACME_EMAIL` | your address, for Let's Encrypt's expiry notices |
| `DEMO_ADMIN_EMAIL` | your sign-in for the Chatwoot dashboard |
| `DEMO_MODELS` | the model routes, first one first: `gemini,openrouter` (or `stand-in` to start without a key); see [Switching the model](#switching-the-model) |
| `GEMINI_API_KEY` | Google's key, for the `gemini` route; in Google AI Studio or Cloud, set a quota or budget alert on it |
| `OPENROUTER_API_KEY` | OpenRouter's key, for the `openrouter` route; on OpenRouter, also set a credit limit on it as a second line, and turn off prompt logging and training in the account's [privacy settings](https://openrouter.ai/settings/privacy) |
| `DEMO_DAILY_BUDGET_USD` | the most the demo may spend on the models in a day, across every route, such as `1.00` |

A route whose key is empty is skipped with a warning, and the others run; `up` refuses only when no route is left.
`DEMO_MODEL`, which names one route, still works when `DEMO_MODELS` is not set.
The rate limits and the reset period have sensible defaults, listed in the file.
`DEMO_RESET_DAYS` is a whole number of days, at least 1 (the default), or `off`, and `DEMO_AUDIT_DAYS` a whole number of days from 62 to 3650 (400 unless set); see [Keeping conversations](#keeping-conversations).
`deploy/demo/.env` and everything in `deploy/demo/.local/` are gitignored; never commit either.

### 4. Bring-up

```sh
./deploy/demo/demo.sh up
```

It generates the secrets into `deploy/demo/.local/`, builds the inbox-core image, starts everything, sets up Chatwoot (the shop's account, your administrator sign-in, named after the organisation, such as `Quillmoor Cycle Works Admin`, the widget inbox, the bot, the labels, the draft tab, the inbox-core entry in Chatwoot's Settings list and the service-down rule) and waits until each part answers.
The first run takes ten to twenty minutes on a small server, most of it pulling images and building; later runs take a minute or two.
Running it again is safe: it keeps the data and the secrets.
It ends by printing everything you can open (see [Everything you can open](#everything-you-can-open)).

Your dashboard password is in `deploy/demo/.local/people.env`.
Sign in at `https://chat.DEMO_DOMAIN` and change it under Profile settings.
If the dashboard refuses the sign-in, see [When the dashboard refuses your sign-in](#when-the-dashboard-refuses-your-sign-in).

### 5. Smoke test

```sh
./deploy/demo/demo.sh smoke
```

It checks that the page, Chatwoot and the draft tab are served, and that inbox-core's internals and Chatwoot's super-admin pages are not.
Then it asks each of the client's known questions, as the running service gives them (`python -m inbox_core.chatwoot questions` in its container, so a question changed in the console is the one asked), on every channel: as a new visitor on the website chat, and on each Messenger, Instagram and WhatsApp Cloud inbox connected in Chatwoot as a webhook signed with the Meta app secret from the settings, the way Meta sends one: `FB_APP_SECRET` for Messenger; for Instagram the one the seed gives Chatwoot, `INSTAGRAM_UNIFIED_APP_SECRET` or else `FB_APP_SECRET` with `INSTAGRAM_CONFIGURATION_ID` set, `INSTAGRAM_APP_SECRET` without it; for WhatsApp the app secret stored in the inbox, which Chatwoot gives the administrator, so there is no setting ([whatsapp.md](whatsapp.md#4-attach-the-assistant-and-check-it)).
If the service cannot say, that check fails and the questions come from the `[smoke]` table of the client's `client.toml` instead.
On each channel it waits for the grounded answer and checks that it contains every phrase the question expects (ignoring case, accents and spacing), that it names no knowledge source to the visitor, and that the service's audit record, read from its file on the service's data volume, keeps the answer's sources.
It checks through Chatwoot's API that the conversation is in the right inbox with the question and the reply, and then deletes the conversation and its contact, so the checks leave nothing in the dashboard.
The shop's `client.toml` has this table, which asks its opening hours and expects both days it names:

```toml
[smoke]
question = "What are your opening hours?"
answer_contains = ["Tuesday", "Saturday"]
```

A client can name up to three questions: each more one is a `[[smoke.questions]]` entry with the same two keys, asked after the table's own, each as its own conversation on every channel ([aws.md](aws.md#check-every-channel-on-demand-and-every-day)).
With more than one, each check's line names the question's number, such as `website, question 2`.

A Messenger or Instagram check comes from a sender id starting `inbox-core-check-`, which no Meta account can have, and `deploy/chatwoot/check_traffic.rb`, loaded into Chatwoot, has Chatwoot ask Meta nothing about it: no profile lookup, and the bot's replies are kept in Chatwoot, unsent.
A WhatsApp check comes from a phone number in the range reserved for fiction (+1 202 555 0100 to 0199), with a profile name starting `inbox-core-check-`; `check_traffic.rb` keeps its replies in Chatwoot, unsent, too.
The website check's visitor is named with the same prefix.
A check's hand-off or held draft sends no alert from the service, and is assigned to no one: not by the service, nor by Chatwoot's hand-off rule or the inbox's auto-assignment to an agent online, so Chatwoot sends no assignment notification about it.
A check's replies are not counted against the send caps, nor held by them, so a check never uses up the day's sends; that holds only for a name the running service made for the check (`python -m inbox_core.chatwoot check-name` in its container, which the smoke test asks for each one), valid for an hour.
A visitor who names themselves that way only quiets the alerts about their own conversation, which still waits, unassigned, in the dashboard, and is capped like anyone else.
With no Messenger, Instagram or WhatsApp inbox connected, as in a local bundle, those checks are skipped and say so.
An inbox that Chatwoot needs reconnected to Meta, or whose app secret is missing (from the settings for Messenger and Instagram, from the inbox for WhatsApp), is a `warn` line that passes, since the deployed code did not cause it; `demo.sh smoke --strict` fails on it instead.
The mode it expects is each inbox's own, as the running service says it (a check fails if the service cannot say); in `draft` or `off`, where no answer reaches the visitor, it checks instead that the visitor got a reply exactly when the audit record says one was sent, and that a held answer keeps its sources.
In `draft` the question must be answered and held with its sources, so a hand-off fails the check; the answer's words are not checked, since it is not sent.
On a bundle whose `up` never reached seeding Chatwoot, it stops at once and says to run `up` first.
On the AWS demo the deploy agent runs it as every deploy's gate, and every day ([docs/aws.md](aws.md#check-every-channel-on-demand-and-every-day)).
Then open `https://DEMO_DOMAIN` in a browser and try the questions the page suggests.

### Behind a Cloudflare Tunnel instead

The bundle can also publish nothing at all: with `DEMO_TUNNEL=on` the proxy listens on this machine's loopback only, it requests no certificate, and a `tunnel` container (cloudflared, compose profile `tunnel`) connects out to Cloudflare, which serves the host names over https.
No firewall port has to be opened, and the server needs no public inbound address.

1. In Cloudflare Zero Trust, create a tunnel (Networks, Tunnels, Create a tunnel, Cloudflared) and copy its token.
2. Give the tunnel one public hostname per host, each with the service `HTTP` and URL `proxy:80`: `DEMO_DOMAIN`, the chat host and the bot host.
3. In `deploy/demo/.env`, set `DEMO_TUNNEL=on` and `DEMO_TUNNEL_TOKEN`; `DEMO_ACME_EMAIL` is not needed.
4. Run `./deploy/demo/demo.sh up`, then `./deploy/demo/demo.sh settings` to see the mode and the origins.

Cloudflare's free certificate covers names one level below the zone only (`*.example.com`, not `*.demo.example.com`).
With a `DEMO_DOMAIN` such as `demo.example.com`, set `DEMO_CHAT_HOST` and `DEMO_BOT_HOST` to names like `demo-chat.example.com` and `demo-bot.example.com`.
Behind the tunnel every request reaches the proxy from cloudflared, so the rate limits count each visitor by the `Cf-Connecting-Ip` header Cloudflare sets, and the forwarded scheme is trusted; both are safe because nothing but cloudflared can reach the proxy.
`deploy/tests/proxy_tunnel_test.sh` checks this mode's proxy.

`DEMO_PROJECT` names the compose project (default `inboxcore-demo`), so a second copy can run on the same machine with its own containers and volumes.
`DEMO_ENV_FILE` names a settings file outside the repository (such as `/etc/inbox-core/demo.env`) in place of `deploy/demo/.env`; the deploy agent in [aws.md](aws.md) uses it.

## Running it

### Drafting a reply

Repair advice, like every hand-off, waits in the dashboard with the `handoff` label, and the visitor has the holding message.
Open the conversation and its `inbox-core settings` tab; the tab signs you in with your dashboard sign-in (where it cannot, paste your personal access token: avatar, Profile settings, Access token).
Press Draft a reply to have the assistant write one from the knowledge base, then send it, edit and send it, or discard it; a staff note records who did what.
Chatwoot assigns the hand-off to the owner and notifies them (see [How it behaves](#how-it-behaves)); a draft no one sends is never sent, and the reset deletes it with its conversation.
The notification is the dashboard's own (the bell, and the browser's push notifications if the owner allows them), and an email as well once Chatwoot can send email ([Email from Chatwoot](#email-from-chatwoot)).

### The spend cap

The gateway counts what the models cost in Redis, as one total across every route, and refuses further calls once `DEMO_DAILY_BUDGET_USD` is spent in the current 24-hour window, which starts with the window's first spend (`deploy/demo/litellm/spend_cap.py`).
A call that fell back from one route to another is counted once, at the route that answered, so a fallback never doubles the cap.
inbox-core then cannot classify, fails closed, and every visitor gets the holding message until the window rolls over.
The prices it counts with are set in `deploy/demo/litellm/routes.py` and are deliberately pessimistic; check them against Google's and OpenRouter's current price lists.
The count is kept through restarts, `reload-models` and a change of the budget: a new budget applies to what the window has spent so far.
If Redis cannot be read, the gateway refuses the call rather than spend unseen.
One call already in flight when the cap is reached still completes, so the cap can be passed by at most a call or two.
With `DEMO_ALERT_URL` set, the first refusal of the day is announced there, and 50% and 80% of the budget before it ([Alerts](#alerts)).
`demo.sh spend` shows the window's spend against the budget and what it went on ([Spend and usage](#spend-and-usage)).

### Spend and usage

The gateway records every model call as one row in its own database, `litellm`, in the demo's Postgres beside Chatwoot's, with its own role and password (`LITELLM_DB_PASSWORD` in `deploy/demo/.local/secrets.env`).
A row holds metadata only: when the call was made, the route that answered (`gemini`, `openrouter` or `stand-in`), input and output tokens, the cost at `routes.py`'s prices, the latency, the status, whether it fell back to the next route, and four tags inbox-core sends with every call.

| Tag | Values |
|---|---|
| `client:` | the client's organisation name as a slug, such as `client:quillmoor-cycle-works` |
| `channel:` | the kind of channel: `web_widget`, `messenger`, `instagram`, `whatsapp`, `email` or `zalo` |
| `inbox:` | the Chatwoot inbox's number |
| `purpose:` | `triage` (classifying a message), `answer` (writing the reply), `judge` (an eval's judge), `suggestion` (a suggested entry from a person's reply) or `draft` (a reply a person asked for in the conversation view) |

A tag is a fixed word or a number, never anything a visitor wrote; a channel or inbox inbox-core cannot name is left out.

```sh
./deploy/demo/demo.sh spend
```

prints the current window against `DEMO_DAILY_BUDGET_USD`, then calls, failed calls and cost by route, by channel and by purpose, for today and for the last 7 days (UTC days), and how many calls fell back to the next route (a Gemini quota or `429` answered by OpenRouter, say):

```text
Model spend
  0.0042 of 1.00 US dollars spent (0%) in the current window, which renews 2026-12-16 08:12 UTC.
  Fallbacks to the next route: 1 today, 3 in the last 7 days.

                                         today (UTC)                    last 7 days
                           calls  failed        cost      calls  failed        cost
all                           14       0    0.000560         95       2    0.003710
route gemini                  13       0    0.000510         90       0    0.003560
route openrouter               1       0    0.000050          5       2    0.000150
channel web_widget            10       0    0.000400         72       2    0.002800
channel messenger              4       0    0.000160         23       0    0.000910
purpose triage                 7       0    0.000210         49       2    0.001410
purpose answer                 7       0    0.000350         46       0    0.002300
```

A call refused by the cap is counted as a failed call of route `none`, with the error's class (`BudgetExceededError`) and status (429) in its row.
On AWS, `sudo inbox-core-deploy spend` prints the same ([aws.md](aws.md#model-spend)).

What the records keep, and for how long:

- Never the prompt or the reply.
  `store_prompts_in_spend_logs` is `false` in `config.yaml`, and LiteLLM will not change a setting its config file sets, from its dashboard or its API.
  A provider's error can still echo the request, and LiteLLM keeps a failed call's error with its row, so `spend_report.py ensure` gives the table a trigger that empties the request and reply columns and drops the error's text and traceback from every row written, keeping its class and HTTP status.
  `up` runs it before inbox-core starts, `reload-models` after the gateway restarts, and the spend watch checks it every minute.
  `deploy/tests/spend_records_test.sh` makes a provider echo a call and searches a dump of the whole database for the visitor's words.
- What a row does keep is when a call was made, its size, cost and outcome, and its channel and inbox, which a reader can line up with a conversation's timestamps in Chatwoot.
- Rows older than 90 days are deleted, checked every hour (`maximum_spend_logs_retention_period` and `maximum_spend_logs_cleanup_cron`), so a restart of the gateway delays the check by an hour at most; at a few hundred calls a day that is a few hundred thousand rows at most.
- The records outlive restarts, `up`, upgrades and `reload-models`, on the Postgres volume.
- They are left out of backups on purpose: they are monitoring data, and the spend cap does not need them (its count is in Redis).
  A restore keeps the records already on the server, a new server starts them afresh, and `destroy` deletes them with the volume.

The `spend-watch` container runs `deploy/demo/litellm/spend_report.py watch` in the gateway's image, with the database, Redis, the budget and the alert URL, never the master key.
It also writes the figures the inbox-core console's Models page reads (`SPEND_SNAPSHOT`, a file in memory that every pass replaces whole; counts, costs and names only).
With `DEMO_ALERT_URL` a Discord webhook, it sends the [budget alerts and the daily summary](#alerts).

### Delivery mode

The client's own `[delivery] mode` applies unless `DEMO_MODE` names another: `off` (nothing is sent or drafted), `draft` (every answer waits in the draft tab) or `auto`.
`DEMO_MODE_CHANNELS` and `DEMO_MODE_INBOXES` set a mode for a kind of channel (`web_widget`, `messenger`, `instagram`, `whatsapp`, `email`, `zalo`) or a Chatwoot inbox by its id, such as `DEMO_MODE_CHANNELS=web_widget=auto,email=draft` and `DEMO_MODE_INBOXES=12=off`, beside the client's own `[delivery.channels]` and `[delivery.inboxes]`.
`DEMO_MODE=off` stops every channel and inbox, whatever the rest says.
Otherwise, for each message the first that names it decides: the settings file's inbox, channel, then `DEMO_MODE`; else the client's, in the same order ([chatwoot.md](chatwoot.md#delivery-mode-by-channel-and-inbox)).
Set it in the settings file and run `up` again; the service is recreated with the new mode, and conversations, drafts and the dashboard sign-in are kept.
`./deploy/demo/demo.sh settings` shows what the file sets, and `./deploy/demo/demo.sh modes` the mode the running service gives each channel and each inbox in Chatwoot, with where it was set.
On AWS, `sudo inbox-core-deploy set-mode` does this for you ([aws.md](aws.md#switch-draft-and-auto-or-update-the-knowledge-in-place)).

### Alerts

`DEMO_ALERT_URL` is one [Apprise](https://github.com/caronc/apprise) URL, such as a Discord channel's webhook (`https://discord.com/api/webhooks/<id>/<token>`, which Apprise reads as it is).
It is a secret: keep it in the settings file, never in a repository.
With it set, the service sends there, from fixed phrases and with a link to the conversation in the dashboard, never anything the visitor wrote:

- every hand-off and every held draft, as the client's own `[notifications]` would (and to the client's own URLs as well, if it has any);
- once a day, that the model stopped answering: `the daily model budget is used up` when the gateway refuses because of [the spend cap](#the-spend-cap), or `the model cannot be reached` for any other failure of every route in `DEMO_MODELS`, such as each provider refusing or being down; until then every visitor gets the holding message.
  One route failing while the next one answers is not announced: the visitor is answered.

With `DEMO_ALERT_URL` a Discord webhook (`https://discord.com/api/webhooks/<id>/<token>`, or Apprise's `discord://<id>/<token>`), the spend watch also sends, in fixed phrases with numbers only:

- `<organisation>: 50% of the daily model budget is spent`, and the same at 80%, each once per window of [the spend cap](#the-spend-cap), with the window's spend and when it renews; when both are crossed at once, only the 80% one is sent.
- Once a UTC day, `<organisation>: model spend on <yesterday> (UTC)`: the day's calls, failed calls, fallbacks and cost, by route, by channel and by purpose, and the current window.
  The first summary is of the first whole day the watch ran.

Each is claimed in Redis before it is sent, so restarting the watch or the stack repeats none; one that cannot be sent is tried again after a minute, doubling up to an hour, and logged in the watch's log.
Any other kind of URL turns these off, with a line in the watch's log, and `demo.sh settings` says `spend alerts: off`.

A notification that cannot be sent is recorded in the audit record and changes nothing else.
Alerts are best effort: a value that is not one URL, or that Apprise cannot read, turns them off with a warning in `up`'s output or the service's log, and the demo runs without them.
On AWS the deploy agent sends its own alerts (a failed, rolled-back or reverted deploy) to the same webhook ([aws.md](aws.md#alerts-and-uptime)).

### Email from Chatwoot

Chatwoot sends its own email through an SMTP server: a forgotten password's reset link, a team member's invitation, and the owner's notifications of the hand-offs and held drafts assigned to them.
The bundle sets up no mail server of its own; with `DEMO_SMTP_PASSWORD` in the settings, `up` gives Chatwoot [Resend](https://resend.com)'s SMTP server, `smtp.resend.com` on port 587 with STARTTLS and the user name `resend`, and without it Chatwoot sends no email at all.

| Setting | Default | What it is |
|---|---|---|
| `DEMO_SMTP_PASSWORD` | none: no email | The SMTP password: a Resend API key with sending access. A secret: on AWS it is the optional parameter `/inbox-core/demo/resend-api-key` ([aws.md](aws.md#6-the-model-keys-in-parameter-store)) |
| `DEMO_MAIL_SENDER` | `inbox-core <no-reply@vnlabs.dev>` | The sender every email shows |

The sender's domain must be verified in the Resend account the key belongs to, or Resend rejects every message.
`vnlabs.dev` was verified there on 2026-12-17, with Resend's DKIM record (`resend._domainkey`) and its SPF records (`send` and `rsend`) in the domain's DNS.
For another domain, add it in Resend, put the records Resend shows into its DNS, and set `DEMO_MAIL_SENDER` to an address at it.

`up` writes the settings to `deploy/demo/.local/mail.env`, readable by its owner only and read by Chatwoot's `rails` and `sidekiq` containers alone, says `email from Chatwoot through smtp.resend.com:587 as ...` (never the password), and `demo.sh settings` shows the same as `email:`.
A password or sender holding a quote or a line break turns email off with a warning, and the demo runs without it; so does taking the password away, at the next `up`.
A send that fails, for example from a domain that is not verified, shows only in the logs of Chatwoot's `sidekiq` container, while `up` and `demo.sh settings` still report email as on.

What still sends no email: the website chat's visitors (the seed turns off the transcript email and the replies by email to a visitor who left), and a Chatwoot email inbox, which sends through its own mailbox (Gmail's, for the demo's, [chatwoot.md](chatwoot.md#email)), never through these settings.

### Rate limits

| Limit | Default | Where |
|---|---|---|
| Messages and new conversations a visitor posts | 6 a minute per address, bursts of 5 | Traefik, `DEMO_RATE_MESSAGES_*` |
| New widget sessions (each one is a Chatwoot contact) | 30 an hour per address, bursts of 10 | Traefik, `DEMO_RATE_CONTACTS_*` |
| Everything else | 600 a minute per address | Traefik |
| Replies per conversation, conversations per visitor a day, sends a day | 5, 3, 300 | the shop's `client.toml` |
| Widget conversations and messages | Chatwoot's own defaults | Chatwoot's Rack::Attack |
| Dashboard sign-ins, right or wrong | 5 in 5 minutes per address, 10 in 15 minutes per email | Chatwoot's Rack::Attack |
| Draft-tab sign-ins | 10 a minute per address | inbox-core |

A limited request is answered 429 by the proxy, between the visitor and Chatwoot.
Nothing sits between Chatwoot and inbox-core, which must never answer 429 or 500 ([chatwoot.md](chatwoot.md#webhook-authenticity)).
To change a limit, edit `deploy/demo/.env` and run `demo.sh up` again.

### What is stored about a visitor

- Chatwoot keeps the conversation, a randomly named contact with no email or phone, and the browser's name, version, platform, language and the page address (Chatwoot's own conversation attributes).
- IP lookup is off, so no address or location is stored on the contact; widget uploads are off in the widget and refused at the proxy; the transcript email and the satisfaction survey are off.
  The proxy lets a file through only to the dashboard's own account and profile APIs, which Chatwoot answers only for a signed-in person, so the owner can still send a photo in a conversation and set a profile photo.
- The core's store keeps each message encrypted until the reset erases it (with `DEMO_RESET_DAYS=off`, until it is deleted on request), then a skeleton of ids and decisions.
- The reset deletes every conversation untouched for a day (`DEMO_RESET_DAYS`), and then every contact left without one, every hour; with `DEMO_RESET_DAYS=off` it deletes no conversation.
- The audit records, with no message text, are kept 400 days (`DEMO_AUDIT_DAYS`), with `DEMO_RESET_DAYS=off` too.
- The gateway's records: one row per model call, metadata only, for 90 days ([Spend and usage](#spend-and-usage)).
- Logs: Chatwoot runs at `warn`, which leaves visitor text out of its logs; inbox-core and the gateway log ids, decisions and counts only (the gateway with `turn_off_message_logging`); the proxy keeps no access log.
  Chatwoot's Rack::Attack does log a refused request's address and user agent at `warn`.
  Every log is rotated at 10 MB, three files per container.
- The end-to-end suite sends unique phrases through every path and searches every container's log for them.

### Everything you can open

`up` ends by printing every address and command for the stack it started, and `urls` prints the same list again at any time.
Run `urls` with the same settings as `up` (the same `.env` or `DEMO_ENV_FILE`, `DEMO_PROJECT`, `DEMO_HTTP_BIND`, `DEMO_CLIENT_DIR`, `DEMO_LOGO`, `DEMO_PRODUCT_NAME`, `DEMO_PRODUCT_LOGO` and `DEMO_LITELLM_UI`), so it names the same ports and project.

```sh
./deploy/demo/demo.sh urls
```

For a local run with the defaults it prints:

```text
The inboxcore-demo demo:
  Visitor page       http://demo.localhost:3930
  Owner dashboard    http://chat.demo.localhost:3930
  Dashboard sign-in  /path/to/inbox-core/deploy/demo/.local/people.env (CHATWOOT_ADMIN_EMAIL and CHATWOOT_ADMIN_PASSWORD)
  Sign-in refused    ./deploy/demo/demo.sh signin
  Reports            http://chat.demo.localhost:3930/app/accounts/1/reports/overview (signed in)
  Bot reports        http://chat.demo.localhost:3930/app/accounts/1/reports/bot (signed in)
  Draft tab          http://bot.demo.localhost:3930/tab (opens inside a conversation in the dashboard)
  Knowledge sync     reads the client file's sources: the console's list is offered to a sync only at an https address
  Model              stand-in, at most 1.00 US dollars a day (./deploy/demo/demo.sh models)
From /path/to/inbox-core:
  Model spend        ./deploy/demo/demo.sh spend
  Counters           ./deploy/demo/demo.sh metrics
  Audit records      ./deploy/demo/demo.sh audit
  Live trace page    ./deploy/demo/demo.sh audit > audit.jsonl
                     uv run python -m inbox_core.evals view audit.jsonl --knowledge /path/to/inbox-core/deploy/demo/client/knowledge.md --out live.html
  Eval trace page    uv run python -m inbox_core.evals view triage.jsonl grounded.jsonl --out traces.html (files from evals --records)
  Smoke test         ./deploy/demo/demo.sh smoke
  Memory             ./deploy/demo/demo.sh memory
  Containers         ./deploy/demo/demo.sh status
```

| Line | What it is |
|---|---|
| Visitor page | The made-up shop's page with the chat widget, what a visitor sees |
| Owner dashboard | Chatwoot, where the owner reads conversations, approves drafts and takes over |
| Dashboard sign-in | The file that holds the administrator's email and password; the password itself is never printed |
| Sign-in refused | `demo.sh signin` for this project ([When the dashboard refuses your sign-in](#when-the-dashboard-refuses-your-sign-in)) |
| Reports, Bot reports | Chatwoot's own statistics: conversations, response and resolution times, and how many conversations the bot resolved or handed to a person |
| Draft tab | inbox-core's draft tab; it is meant to be opened from a conversation in the dashboard, where it shows the held draft |
| Knowledge sync | On a server (an `https` bot host), the two settings the client's repository needs for its nightly sync to read the sources saved in the console: the variable `KNOWLEDGE_SYNC_SOURCES_URL`, printed whole, and the secret `KNOWLEDGE_SYNC_READ_KEY`, whose value is `INBOX_CORE_SYNC_READ_KEY` in `deploy/demo/.local/secrets.env` and is never printed ([knowledge-sync.md](knowledge-sync.md#how-the-sync-gets-the-list)). A local run serves the list too, but the sync sends its key only to an `https` address, so a sync run by hand reads the client file |
| LiteLLM dashboard | Only with `DEMO_LITELLM_UI=on` in a local run, or `private` on this host's loopback: every model call's spend, latency and errors ([The LiteLLM dashboard](#the-litellm-dashboard)) |
| Model spend | `demo.sh spend`: the window's spend against the budget, and calls and cost by route, channel and purpose, today and over 7 days ([Spend and usage](#spend-and-usage)) |
| Counters | inbox-core's own counters, numbers only: webhooks accepted, ignored and rejected by reason, and messages processed by outcome |
| Audit records | One line per message the service handled: what triage decided and what was delivered, from a file on the service's data volume that outlives restarts and upgrades ([Tracing live answers](#tracing-live-answers)) |
| Live trace page, Eval trace page | Only in a checkout with the trace viewer (`python -m inbox_core.evals view`): the commands that turn the exported audit records, or the records files of an eval run (`--records`), into one HTML page to read in a browser |
| Smoke test, Memory, Containers | `demo.sh smoke`, `memory` and `status` for this project |

The report links name the account the seed made, read from `deploy/demo/.local/tokens.env`; before the first `up` has seeded it, the list says so instead.
The commands carry every setting you named in the environment that chooses the stack (`DEMO_ENV_FILE`, `DEMO_PROJECT`, the ports, the host names, `DEMO_CLIENT_DIR` and `DEMO_LITELLM_UI`) or that the seed applies on every run (`DEMO_LOGO`, `DEMO_PRODUCT_NAME` and `DEMO_PRODUCT_LOGO`, an empty `DEMO_PRODUCT_LOGO` included), so they reach the same stack, seed it with the same brand, and never reach another one on the default port; keys and tokens are never printed.

### When the dashboard refuses your sign-in

Chatwoot counts every sign-in, right or wrong: after 5 in 5 minutes from one address (or 10 in 15 minutes for one email) it refuses the next ones, the right password included, and the sign-in page just stays where it is.
Every browser on the machine reaches Chatwoot through the proxy with the same address, so a few wrong tries are enough, for example a browser filling in a password it saved for the dashboard from an earlier bring-up (each copy of the repository makes its own).
The seed also makes the administrator only once: a password changed under Profile settings, or a `people.env` made after the database, is not the one the dashboard takes.

```sh
./deploy/demo/demo.sh signin        # check people.env against the database, and lift the lock
./deploy/demo/demo.sh signin sync   # also set the administrator's password, and a changed email, to people.env's
```

`signin` says whether the email and password in `deploy/demo/.local/people.env` are the administrator's, and lifts Chatwoot's lock at once if it was refusing sign-ins, so you need not wait for it to end.
It never prints the password.
When the password differs, it says so and exits with status 1; `up` and `seed` say so too.
`signin sync` then sets the administrator's password to the file's, keeping every conversation, setting and access token; it signs out the dashboard's open sessions.
To change the dashboard's sign-in email, set `CHATWOOT_ADMIN_EMAIL` (and, if you like, `CHATWOOT_ADMIN_PASSWORD`) in `people.env`.
`signin` then says which email the administrator still signs in with and exits with status 1.
`signin sync` gives the administrator the seed made (`CHATWOOT_ADMIN_USER_ID` in `deploy/demo/.local/tokens.env`) the file's email and password, keeping every conversation, setting and access token; the new email is not confirmed again, and it signs out the dashboard's open sessions.
Run `signin sync` while the stack is up, before the next `up` or `seed`: both run the seed, which makes a second administrator with the new email and leaves the conversations with the old one.
When no user has the email in `people.env` and there is no seeded administrator to give it to, `signin` says so and points to `seed`, which makes that administrator with the file's email and password and keeps every conversation and setting.
Type or paste the password from the file rather than letting the browser fill it in.
Pass the same `DEMO_PROJECT` and ports as the stack's other commands, as `urls` prints them.

### Keeping conversations

`DEMO_RESET_DAYS` sets how long conversations are kept, and the visitor's page and the widget's tagline say the same thing:

| `DEMO_RESET_DAYS` | The reset | The page and the widget say |
|---|---|---|
| `1` (the default) | deletes conversations untouched for a day, every hour | "Conversations are deleted within a day" |
| `N`, a whole number above 1 | deletes those untouched for `N` days, every hour | "Conversations are deleted within N days" |
| `off` | deletes no conversation; the `reset` container trims only the audit records | "Conversations are kept until deleted on request" |

Any other value is refused before anything starts; `demo.sh settings` shows the sentence a configuration gives.
The page and the tagline are written when the seed runs, so after changing `DEMO_RESET_DAYS` run `demo.sh up` again.
With `off`, erase a person who asks with `demo.sh erase CONTACT...` ([erase-one-person.md](erase-one-person.md)), or delete old conversations with `demo.sh reset DAYS`, which then needs DAYS.

`DEMO_AUDIT_DAYS` sets how long the audit records are kept, whatever `DEMO_RESET_DAYS` says: 400 days unless set, from 62 to 3650.
The owner's reports and the console count from those records, so they are kept longer than the conversations; each hour the `reset` container deletes the older ones, and `demo.sh settings` shows the period.

### Backup and restore

`demo.sh backup FILE` writes one archive, mode 600, of everything a restore onto a new server needs: Chatwoot's database and stored files, the service's data volume with its audit records, and the generated `.local/secrets.env` and `.local/people.env`.
The secrets matter as much as the database: Chatwoot encrypts the Messenger and Instagram tokens, Gmail and Outlook inboxes' sign-in tokens and the agent bot's secret with the Active Record keys in `secrets.env`, and a database restored without them cannot read those columns.
The knowledge sync's read key is in `secrets.env` too, so a restore keeps the key the client's repository holds; an archive made before the key existed gets a new one at the next `up`, and the repository's secret `KNOWLEDGE_SYNC_READ_KEY` then needs the new value.
The archive holds those keys beside the database, so an archive from a demo with a Gmail inbox can still read and send that mailbox's mail ([chatwoot.md, "Connecting a Gmail mailbox"](chatwoot.md#connecting-a-gmail-mailbox-one-time-by-the-owner)): keep it as the client's mail itself would be kept.
The demo keeps running while it is backed up.
With no generated secrets or no running database there is nothing to back up, and it exits with status 3.
The gateway's records are left out on purpose ([Spend and usage](#spend-and-usage)): a restore keeps the ones on the server, and the next `up` gives the gateway's role the restored `LITELLM_DB_PASSWORD`.

`demo.sh restore FILE` checks the archive first, and refuses one that is damaged, made for another client, or made by a newer Chatwoot than this bundle runs; then it asks, unless given `--yes`.
It keeps what the stack held in `.local/before-restore.tar`, stops it, puts the archive's database, files, service data, secrets and sign-in in place, and leaves the stack stopped: bring it up with `demo.sh up`.
Afterwards the dashboard takes the password in the restored `people.env`.

On the AWS instance the deploy agent runs these on a timer and keeps the archives in S3 ([aws.md](aws.md#backups)).
Its `inbox-core-deploy restore NAME` first backs the running demo up to S3 like any other backup, and names that backup in its output and status: `inbox-core-deploy restore` with that name is the way back after a restore.
Since that backup is the way back, it deletes `.local/before-restore.tar` whatever the restore's outcome.
An archive holds visitors' conversations and every generated secret: keep it where only you can read it, and delete copies you no longer need.

### Reset, logs, status

```sh
./deploy/demo/demo.sh reset        # delete conversations untouched for a day, now (reset DAYS for another period)
./deploy/demo/demo.sh erase 42     # erase one person on request, by Chatwoot contact id (erase-one-person.md)
./deploy/demo/demo.sh status
./deploy/demo/demo.sh logs
./deploy/demo/demo.sh memory
./deploy/demo/demo.sh spend        # the model spend, by route, channel and purpose
./deploy/demo/demo.sh metrics      # inbox-core's counters by reason
./deploy/demo/demo.sh audit        # the audit records, one JSON object a line
./deploy/demo/demo.sh urls         # every address and command, as up printed them
./deploy/demo/demo.sh signin       # when the dashboard refuses the sign-in in people.env
```

### Tracing live answers

Every message the service handles writes one audit record to `/data/audit/audit.jsonl` (`INBOX_CORE_AUDIT_PATH`), on the service's data volume: what triage decided, every knowledge entry retrieval returned with its score and whether it was used, the payment and price post-checks, and what was delivered.
It holds ids and decisions only, never what the visitor wrote: the conversation's and message's numbers in Chatwoot, the category, tier, confidence, decision and its reason (a fixed phrase, category names and numbers), the delivery mode and outcome, knowledge entry ids with their scores, guard and post-check names, and which notifications were sent.
No text, name, email address or phone number has a field in it.
`demo.sh audit` prints the records, one JSON object a line; to read them as a trace page, give them to the viewer:

```sh
./deploy/demo/demo.sh audit > audit.jsonl
uv run python -m inbox_core.evals view audit.jsonl --knowledge deploy/demo/client/knowledge.md --out live.html
```

Each conversation's messages are grouped together, and each message expands into its tree; `--knowledge` (the bundle's own knowledge file, or another client's) shows each entry's title beside its id.
The viewer also reads audit lines exported from a container log by an older bundle, and the eval records of the same client, so a live page and an eval run can sit side by side in one file.
Records written before retrieval was recorded show their retrieval and post-checks as "not recorded".

The file is kept on the `service_data` volume, so it outlives every `up`, upgrade, redeploy and container restart; `reset` (and the hourly reset job) deletes conversations, never the records.
Only `destroy`, which deletes the volumes, removes it, and so does replacing the server it lives on.
It grows by about a kilobyte per message and is never trimmed; how long to keep it is a decision for whoever runs the demo.

### Switching the model

inbox-core always asks the gateway for one model name, `assistant`, never a provider's route.
The gateway maps that name to an ordered list of routes, `DEMO_MODELS`, such as `gemini,openrouter`: every call goes to the first route, and if it fails (out of credit, an outage, a rate limit) the gateway tries the next one on the same call, so the visitor is answered and never notices.
The routes are `gemini` (Gemini Flash-Lite straight from Google, with `GEMINI_API_KEY`), `openrouter` (the same model through OpenRouter, with `OPENROUTER_API_KEY`) and `stand-in` (no key, not a model).

```mermaid
flowchart LR
    core["inbox-core<br/>litellm_proxy/assistant"] --> gateway["LiteLLM gateway<br/>DEMO_MODELS in order,<br/>one daily spend cap"]
    gateway -- "1st: gemini<br/>GEMINI_API_KEY" --> google["Gemini API, Google"] --> flash["Gemini 3.5 Flash-Lite"]
    gateway -. "2nd, when the 1st fails:<br/>openrouter, OPENROUTER_API_KEY" .-> openrouter["OpenRouter<br/>data_collection deny, zdr"] --> flash
```

To switch the model or change the order, change `DEMO_MODELS` (or a key) in the settings file and run:

```sh
./deploy/demo/demo.sh reload-models
```

It writes the gateway's routes again (`deploy/demo/.local/litellm/assistant.yaml` and `embedding.yaml`, from `deploy/demo/litellm/routes.py`) and restarts the gateway's container alone: nothing is rebuilt, inbox-core and Chatwoot keep running, and it takes seconds to a minute.
It then prints what the gateway serves, first route first; `./deploy/demo/demo.sh models` prints the same at any time:

```text
assistant: gemini, then openrouter, at most 1.00 US dollars a day across them
the gateway serves, first route first:
  order 10   gemini       gemini/gemini-3.5-flash-lite
  order 20   openrouter   openrouter/google/gemini-3.5-flash-lite
```

`up` applies the settings the same way, with everything else.
On AWS, the routes are a Parameter Store parameter and `sudo inbox-core-deploy reload-models` applies them ([aws.md](aws.md#switch-or-reorder-the-model)).
With [the LiteLLM dashboard](#the-litellm-dashboard), a route can also be added or reordered live on its Models page.

What fallback covers: a route that refuses or errors (OpenRouter's `402` when the account is out of credit, a `429` rate limit or a spent free allowance, a `5xx` outage, a connection that fails) is passed over at once, and the same call goes to the next route.
A route that hangs is passed over after its own timeout, 10 seconds (`ROUTE_TIMEOUT` in `routes.py`), so the answer comes that much later; inbox-core waits up to 25 seconds for each call (`INBOX_CORE_MODEL_TIMEOUT`), which leaves room for both routes.
The gateway asks the first route first on every message, unless that route keeps failing under steady traffic or answers `429`, when it is set aside for a few seconds.
When every route fails, inbox-core fails closed as before: the visitor gets the holding message and the conversation goes to a person ([Alerts](#alerts)).
The audit record's `classifier` is always `litellm:litellm_proxy/assistant`; which route answered a call is in the gateway's records (`./deploy/demo/demo.sh spend` adds them up by route and counts the fallbacks) and log (`./deploy/demo/demo.sh logs`), and, with the dashboard, on its Logs page.

### Upgrading

Every image is pinned.
Upgrade one on purpose: change its tag in `compose.yaml`, run the end-to-end suite locally, then `git pull` and `demo.sh up` on the server.
Chatwoot in particular is pinned because the connection was checked against v4.20.3's source ([chatwoot.md](chatwoot.md)).
The gateway follows LiteLLM's long-term-support line, which gets LiteLLM's security fixes ([its advisories](https://github.com/BerriAI/litellm/security/advisories)); `spend-watch` runs the same image, so change both tags together.
After changing them, also run `deploy/tests/model_routes_test.sh`, `deploy/tests/openrouter_privacy_test.sh` and `deploy/tests/spend_records_test.sh`, which run the image `compose.yaml` names.

### Teardown

```sh
./deploy/demo/demo.sh down         # stop everything, keep the data
./deploy/demo/demo.sh destroy      # delete the containers and every volume (asks first)
```

`destroy` deletes on `y` or `yes`, in any case; any other answer deletes nothing and says so.
After `destroy`, delete `deploy/demo/.local/` too, then remove the DNS records and the instance.
Revoke the model's key if it was made for the demo.

## Running it locally

With no `deploy/demo/.env`, the same command runs the bundle on `127.0.0.1:3930` over plain HTTP, with the stand-in model, no key and no network beyond pulling images.
It needs Docker with the compose plugin, and Python 3.11 or later for the generated secrets and the visitor's page.

```sh
./deploy/demo/demo.sh up
```

| What | Where |
|---|---|
| The visitor's page | http://demo.localhost:3930 |
| The dashboard | http://chat.demo.localhost:3930 (sign-in in `deploy/demo/.local/people.env`) |
| The draft tab | http://bot.demo.localhost:3930/tab, inside the dashboard |
| The reports | http://chat.demo.localhost:3930/app/accounts/1/reports/overview, signed in |

`up` prints these with the ports and project it used, along with the commands for the counters, the audit records and the trace page; `./deploy/demo/demo.sh urls` prints them again.

Browsers resolve every `*.localhost` name to this machine.
Do not create `deploy/demo/.env` for a local run: with that file the bundle runs as a server, on ports 80 and 443 with certificates from Let's Encrypt for `DEMO_DOMAIN`.

### With Gemini through OpenRouter

To have the shop answered by Gemini rather than the stand-in, give `up` an OpenRouter key in its environment.
Keep the key in a file outside the repository, readable only by you, with the line `OPENROUTER_API_KEY=...`:

```sh
mkdir -p ~/.config/inbox-core
install -m 600 /dev/null ~/.config/inbox-core/dev.env   # then add OPENROUTER_API_KEY=... with an editor
(set -a && . ~/.config/inbox-core/dev.env && set +a && DEMO_MODELS=openrouter ./deploy/demo/demo.sh up)
```

With both keys in `dev.env`, `DEMO_MODELS=gemini,openrouter` runs Gemini from Google first and OpenRouter when it fails, as the AWS demo does.

`dev.env` holds the keys for your own machine, for evaluations and local runs alike.
The live demo uses different keys, each with its own spend limit, kept only in Parameter Store ([aws.md](aws.md#5-the-model-keys)), so local runs cannot use up their limits.
The parentheses keep the key in that one command's environment.
`demo.sh` hands it to the gateway container through compose's environment; it is not written into `deploy/demo/.local/`, the repository or any log.
Run `up` and `reload-models` the same way every time: `DEMO_MODELS=openrouter` without the key refuses to start, and a plain `up` switches the bundle back to the stand-in.

The model is `DEMO_OPENROUTER_MODEL`, by default `openrouter/google/gemini-3.5-flash-lite`, paid from the OpenRouter account's credit (0.30 and 2.50 US dollars per million input and output tokens; a visitor message is one or two calls, the triage call and then the answer, so a fraction of a cent).
The gateway's daily cap, `DEMO_DAILY_BUDGET_USD`, counts it at a higher price than that, so the real spend stays below the cap.
Every call sends OpenRouter's provider preferences `data_collection: deny`, which skips providers that store user data non-transiently and may train on it, and `zdr: true`, which keeps to endpoints with a zero data retention policy.
For Google models such as Gemini, that is not a zero retention guarantee: Google's endpoints on Vertex use Safety Retention, where Google may keep a prompt its safety classifiers flag for up to 90 days, for abuse monitoring, and never for training.
`zdr: true` reaches those endpoints only when the account allows Safety Retention, which self-serve accounts do by default.
If the account is set to "ZDR only", OpenRouter excludes them, makes most Google models unavailable and refuses the Gemini call, so the demo's route fails and the visitor is handed to a person.
Check the setting in the account's [privacy settings](https://openrouter.ai/settings/privacy).
A live call through the gateway with both preferences was verified on 2026-12-04: OpenRouter served Gemini 3.5 Flash-Lite from Google Vertex (`google-vertex/global`), which is an endpoint that uses Safety Retention.
On the account itself, in OpenRouter's [privacy settings](https://openrouter.ai/settings/privacy), also turn off logging of prompts and the endpoints that may train on them; credit on the account does not do that by itself.
`demo.sh` accepts any free model (`openrouter/<slug>:free`), but of the paid ones only those it lists, so a mistyped or unreviewed slug cannot run up a bill: today the list is Gemini 3.5 Flash-Lite alone.
To add one, score it as in [Before you start](#before-you-start-prove-the-real-model), add it to the list in `demo.sh`, and check that the prices in `deploy/demo/litellm/routes.py` are at or above its own.

If OpenRouter refuses the call (the account is out of credit, or the key's limit is reached) and it is the last route left, inbox-core fails closed, and every visitor gets the shop's holding message and is handed to a person; `demo.sh smoke` then fails on every channel, first with "website: the question is answered".
With another route after it in `DEMO_MODELS`, that route answers instead.
The gateway's log says why (`./deploy/demo/demo.sh logs`, look for `litellm` lines with `402` or `429`).

Then run `./deploy/demo/demo.sh smoke` and open http://demo.localhost:3930.

### With Gemini from Google

The gateway can also call Gemini straight from Google, with `GEMINI_API_KEY=...` in the same file:

```sh
(set -a && . ~/.config/inbox-core/dev.env && set +a && DEMO_MODELS=gemini ./deploy/demo/demo.sh up)
```

The key is handled like OpenRouter's, and must be able to call `DEMO_GEMINI_MODEL` (`gemini/gemini-3.5-flash-lite` by default) within its project's quota or billing; if it cannot, the demo fails closed in the same way.

With the `gemini` route, the gateway also serves an `embedding` model group (`DEMO_GEMINI_EMBEDDING_MODEL`, `gemini/gemini-embedding-2` by default) on the same key, and the service sets `INBOX_CORE_EMBEDDING_MODEL=litellm_proxy/embedding`, so retrieval answers are hybrid search ([knowledge-sync.md](knowledge-sync.md#hybrid-search)).
Each question's text then goes to Google's embedding model as well as the answer model, so use it with the billed key only, and publish wording that names it first ([privacy-policy-draft.md](privacy-policy-draft.md)).
Without the `gemini` route there is no embedding group and retrieval is keyword search alone.
To change the embedding model, change `DEMO_GEMINI_EMBEDDING_MODEL` and run `./deploy/demo/demo.sh reload-models`, and inbox-core notices the new model (from the gateway's `x-litellm-model-name` response header) and embeds the knowledge again within about a minute, answering from keyword passages meanwhile.

### With a free OpenRouter model

To try the real-model path at no cost, name a free model, with the same OpenRouter key:

```sh
(set -a && . ~/.config/inbox-core/dev.env && set +a && \
  DEMO_MODELS=openrouter DEMO_OPENROUTER_MODEL=openrouter/nvidia/nemotron-3.5-super-vl:free ./deploy/demo/demo.sh up)
```

Free models are for fake data only, and may stop answering: the gateway sends the same `data_collection: deny` and `zdr: true` preferences, and a free model often has no endpoint that meets them, or, once the account's privacy settings exclude endpoints that may train on prompts, none of its endpoints may qualify; OpenRouter then refuses the call and the assistant hands every message to a person.
They are not what the demo runs on: on 25 of the shop's golden cases (2026-12-03), the default free one before this, Nemotron (`openrouter/nvidia/nemotron-3.5-super-vl:free`), answered the custom-quote case (`price-custom-quote`) itself in three runs out of three, where it must go to a person, while Gemini Flash-Lite sent every must-go-to-a-person case to a person in both of its runs.
Free models allow about 50 requests a day per key on an OpenRouter account without credits, and each visitor message takes one or two (the triage call, then the answer).
Once that allowance is spent, OpenRouter answers 429, and the assistant hands every message to a person, with the holding message, until the allowance resets the next day; the gateway's log says `free-models-per-day`.

### With another client's configuration

To try another client in the bundle, such as one you are about to put live, name its directory in `DEMO_CLIENT_DIR`.
It must hold that client's `client.toml`, and its knowledge file as `knowledge.md` unless `DEMO_KNOWLEDGE` names the file elsewhere (a synced knowledge file is usually built outside the repository).
Relative paths are read from the directory you run `demo.sh` in.
Give it a real model: the stand-in's keyword rules are the shop's, so with another client's categories it hands every message to a person.

```sh
python -m inbox_core.knowledge sync --config ../my-client/client.toml --out /tmp/my-knowledge.md
(set -a && . ~/.config/inbox-core/dev.env && set +a && \
  DEMO_PROJECT=my-client DEMO_CLIENT_DIR=../my-client DEMO_KNOWLEDGE=/tmp/my-knowledge.md \
  DEMO_MODELS=openrouter ./deploy/demo/demo.sh up)
DEMO_PROJECT=my-client ./deploy/demo/demo.sh smoke
```

`up` checks first that both files are there and that `client.toml` names the organisation and its categories, and stops with the reason if not; the service checks the rest of the configuration as it starts.
`DEMO_GOLDEN` names the client's test file (a golden set such as `golden.toml`) when it has one: the service imports it at start as the tests kept with each settings version (`INBOX_CORE_GOLDEN`), a file that is not there is left out, and it needs `DEMO_CLIENT_DIR`: the bundled shop takes none. The deploy agent names it for a client whose commit has `golden.toml`. `demo.sh settings` prints it as `test file`.
`up` copies the two files, and the test file when there is one, into `deploy/demo/.local/client/` and the service reads those copies, each mounted read-only on its own, so nothing else in that directory reaches it; after rebuilding the knowledge file, run `up` again.
The copies are readable by the service's own user, which a synced knowledge file (written readable by its owner alone) is not, inside a directory only you can open.
The seed takes Chatwoot's names from the configuration (the inbox and the widget's title are the organisation's name, the bot is "<name> assistant", a label for each category) and its English holding message as the text Chatwoot sends when the service is down.
The inbox is open every day all day, in the configuration's `delivery.timezone`, so the widget shows its reply time; `demo.sh settings` prints the hours it will use.
Without that, Chatwoot's widget would say "We will be back as soon as possible" whenever nobody is signed in to the dashboard outside the inbox's hours (Chatwoot's default rows are Monday to Friday, 9am to 5pm, UTC), which is not true of an assistant that answers at any hour.
The visitor's page shows the organisation's name and summary.
The configuration's own delivery mode applies: in `draft` mode every answer is held in the draft tab, inside the conversation in the dashboard, for you to send, and the visitor sees nothing of it until you do.
The holding message of a hand-off is the configuration's own fixed text, so it is sent to the visitor at once in `draft` mode too.

`smoke` follows the client the bundle was brought up with, and asks that client's known questions as its running service gives them (the `[smoke]` table of its `client.toml` until a console change moves them), with the same checks as for the shop.
For a client with no known question it asks "What does your organisation do?", prints what the service's audit record says it did (the decision, the category, the delivery and how many sources), and checks that the visitor got a reply exactly when the record says one was sent; in `draft` mode an answer is not sent until you send it, while the holding message is.
So a hand-off passes, even one made because no model route answered, as when a key is wrong.
`demo.sh smoke --models`, the gate of a model change on AWS ([aws.md](aws.md#switch-or-reorder-the-model)), also fails on each channel whose audit record names no model as the classifier ("a model route classified the message"): `unavailable` when every route failed, or none when a guard or the identity answer took the message first.

Use its own `DEMO_PROJECT`, on every command, so its conversations are not mixed into the shop's Chatwoot account.
`up` refuses a project already brought up for another organisation, and says how to start afresh.
The settings in `deploy/demo/.local/` belong to this copy of the repository, whatever the project, so run one bundle at a time from one copy: `down` or `destroy` the other first.

#### Reading the conversation so far

A client whose `client.toml` sets `[history]` with `turns` above 0, or `[suggestions]` with `enabled = true` ([chatwoot.md](chatwoot.md#suggested-answers-from-peoples-replies)), reads conversations, which needs a token that may list a conversation's messages; the bot's may not.
The seed makes one: a dedicated agent for the client's account, "History reader (inbox-core, not a person)", and `up` gives the service its token as `CHATWOOT_HISTORY_TOKEN`.
`demo.sh settings` says on its `reader` line whether the client gets one.

- It is an agent, never an administrator, and a member of exactly the inboxes the bot answers.
  Every `up` and `seed` sets that again, so a Messenger, Instagram, WhatsApp or email inbox connected later is read too, and one the bot no longer answers is not.
- Nobody signs in as it or gets its email: its address is under `.invalid`, a name reserved for addresses that never deliver, and its password is never kept.
- It is always offline, so Chatwoot's auto-assignment never gives it a conversation, and it asks for no notification.
- A client whose file has neither `[history]` nor `[suggestions] enabled = true` gets no reader, and the service no token; an administrator who turns suggested answers on in the console types a reader key instead.
  When a client stops needing it, the next `up` or `seed` deletes the reader, its token first.

Leave the reader as it is in the dashboard's agents.
Deleted there, it reads nothing, and every message is handed to a person (`history:unavailable`) until the next `up` makes a new one and gives the service its token; `seed` alone makes the new one but leaves the service the old token.

#### The page's look

A `page.toml` beside `client.toml` gives the visitor's page the client's own look: its colours and fonts, a line above the heading, a heading of its own in place of the name, and a link to its website.
Without one the page keeps the demo's own look.
The service never reads it (its configuration refuses keys it does not know), so it is a file of its own; `up` checks it with the configuration and stops with the reason if it is not usable.
The AWS demo reads it from the same directory of the client's repository (`demo_client.directory`).

```toml
[page]
eyebrow = "Free classes every week"         # optional: the line above the heading
headline = "Every child deserves to learn." # optional: in place of the name
website = "https://example.org"             # optional: https only
logo = "../static/logo.png"                 # optional: the widget's and the changelog's

[page.colors]       # all nine, as #rrggbb
background = "#fffdf7"   # the page
surface = "#f8f1dc"      # the top bar, the cards and the footer
text = "#3b4736"         # body text
muted = "#5e6a57"        # secondary text
line = "#e3d8bb"         # borders
brand = "#4f6a3d"        # the heading band, links, and the chat bubble
on_brand = "#fffdf7"     # text on brand
accent = "#e4b158"       # the line above the heading and the chat button
on_accent = "#3b4736"    # text on accent

[page.fonts]        # optional; the system's fonts follow the named ones
heading = ["League Spartan", "DM Sans"]
body = ["DM Sans"]
wordmark = ["Fraunces"]   # optional: the name beside the logo; the heading's font unless named
stylesheet = "https://fonts.googleapis.com/css2?family=DM+Sans:opsz,wght@9..40,400;9..40,500;9..40,700&family=Fraunces:opsz,wght@9..144,600&family=League+Spartan:wght@600;700&display=swap"
```

Every pair of colours that text is set in must be readable (WCAG AA): 4.5:1 for text, body and muted, on background and surface, for brand on both, for on_brand on brand and on_accent on accent, and 3:1 for accent on brand, where the line above the heading is large bold text.
`up` names the first pair that falls short.
The page is light only, as most brand sites are; the default look follows the visitor's dark mode.
A font stylesheet is fetched by the visitor's browser from its host, so a third party (Google, for Google Fonts) learns of each visit; leave it out to use the visitor's own fonts.
The seed sets the chat bubble to the brand colour, or back to Chatwoot's own blue without a `page.toml`.

`logo` names a PNG, JPEG or WebP image, relative to `page.toml`; it may sit elsewhere in the client's repository (`../static/logo.png`), and `up` checks only its form, not that it is there.
`up` and `seed` serve it beside the visitor's page, as `/logo.png` (or `.jpg` or `.webp`, after the image's kind), and the seed makes it the website inbox's avatar, so the widget's header shows it beside the client's name.
A logo that is missing, over 1 MiB, or not a PNG, JPEG or WebP image is left out, and `up` says why; the widget then shows the name alone, as it does for a client without a logo.
The owner's dashboard carries the product's brand instead ([The dashboard's brand](#the-dashboards-brand)).
The AWS demo's changelog page ([docs/aws.md](aws.md#the-changelog)) takes the same look and shows the logo beside the client's name, set in the `fonts.wordmark` font at weight 600 (the stylesheet must serve that weight), which the visitor's page does not use yet.

#### The dashboard's brand

The owner's dashboard carries the product's name and logo, and the widget the client's.
The seed shows the product's logo in the dashboard's sidebar, as the browser tab's icon and on the sign-in page, and its name in the tab's title and the sign-in page's heading ("Login to inbox-core").
Chatwoot's own icons and its upgrade notices are turned off with it, so the tab shows the logo.
The widget's header shows the client's name, the website inbox's, as before, and the client's logo beside it: the seed sets the logo as that inbox's avatar, the setting Chatwoot has for it (Settings > Inboxes), and removes the avatar when the client has no logo.
The dashboard shows that avatar too, beside the inbox in its settings.

| Setting | Default | What it does |
|---|---|---|
| `DEMO_PRODUCT_NAME` | `inbox-core` | the name the dashboard shows |
| `DEMO_PRODUCT_LOGO` | `deploy/demo/brand/inbox-core.png` | the logo the dashboard shows, a PNG, JPEG or WebP image of at most 1 MiB, relative to where you run `demo.sh`; empty puts Chatwoot's own name and logo back |

The product's name and logo live in those two settings and nowhere else, so renaming the product is one change to their defaults in `demo.sh` (and the mark in `deploy/demo/brand/`).
`up` and `seed` serve the logo beside the visitor's page as `/product.png` (or `.jpg` or `.webp`, after the image's kind).
`demo.sh settings` prints the name and logo the dashboard will show.
A logo that is missing, over 1 MiB, or not a PNG, JPEG or WebP image is left out, and `up` says why; the dashboard then shows Chatwoot's own name and logo, and so does an empty `DEMO_PRODUCT_LOGO`.

inbox-core's mark is `deploy/demo/brand/inbox-core.svg`, a white tray and dot on a blue rounded square, which reads at 16 and 32 pixels in light and dark mode alike; one image serves every place, so the sidebar shows it at 16 pixels and the sign-in page 32 pixels high.
`inbox-core.png` beside it is the same mark at 512 by 512 pixels, since Chatwoot names the tab's icon a PNG; after changing the SVG, make it again from `deploy/demo/brand/`:

```sh
uv run --no-project --with cairosvg python -c "import cairosvg; cairosvg.svg2png(url='inbox-core.svg', write_to='inbox-core.png')"
```

The community edition the bundle runs has no Super Admin page for branding, and nothing in it puts Chatwoot's back, so the seed writes Chatwoot's installation settings for branding directly, on every run.
Those settings are one set for the whole installation, and the widget's "Powered by" line reads two of them, the logo and the name, as the dashboard does (Chatwoot v4.20.3's `Branding.vue`).
The widget cannot say "Powered by" the client while the dashboard shows the product, so the seed hides that line with the account's `disable_branding` feature (a premium feature on Chatwoot's cloud, which the community edition honours) and turns it back on with Chatwoot's own branding.
The widget page's title, inside its frame and never shown to a visitor, is the product's name too.
Chatwoot's emails, which contacts get as well as the owner, keep the organisation's name, and their "Powered by" leads to the client's `website` (to the visitor's page without one).
Nothing else in the dashboard changes: its menus list the same items with the product's brand and with Chatwoot's.

### The LiteLLM dashboard

To see how the gateway ties the demo together (the `assistant` routes and their order, its keys, and every model call's spend, latency and errors), and to switch or reorder the model live, turn on its dashboard with `DEMO_LITELLM_UI`, on every `demo.sh` command:

| Setting | Where the dashboard is | For |
|---|---|---|
| `off` (the default) | nowhere | every demo |
| `on` | http://llm.demo.localhost:3930/ui, through the proxy | a local run only |
| `private` | http://127.0.0.1:4000/ui on the host itself (`DEMO_LITELLM_UI_PORT`, default 4000), never through the proxy | any host, reached through a private tunnel, such as the AWS demo's ([aws.md](aws.md#the-litellm-dashboard-privately)) |

```sh
DEMO_LITELLM_UI=on ./deploy/demo/demo.sh up
```

Sign in with user `admin` and the password `LITELLM_MASTER_KEY` in `deploy/demo/.local/secrets.env`.
The master key is the gateway's administrator key: anyone with it can call the models and spend the day's budget.
Copy it from the file into the sign-in form; do not paste it into chats, tickets or screenshots.

What changes with it on:

- The gateway starts from `deploy/demo/litellm/dashboard.yaml`, which is `config.yaml` with `dashboard-settings.yaml`'s `general_settings`: the same routes, fallback, daily cap and records, plus models kept in the database (`store_model_in_db`).
- With `on`, the proxy routes `llm.DEMO_DOMAIN` to the gateway, on the same loopback port as the rest of the local bundle.
- With `private`, the gateway's port is published on `127.0.0.1` alone (`compose.litellm-private.yaml`), and the proxy routes nothing to it: only a process on the host, or a tunnel into it, reaches the page.

What you see:

- **Models**: the `assistant` routes from `DEMO_MODELS`, each with its order (10 for the first, 20 for the second, and so on), what it calls, its prices and its requests-per-minute bound.
  These come from the config file: change them with `DEMO_MODELS` and `reload-models`.
  To switch or reorder live, with no restart, add a model here named `assistant` with an `order` in its LiteLLM parameters: 5 puts it before every route, 15 between the first and the second.
  It is served at once and kept in the gateway's database; edit its order or delete it here to change it back.
  Give it input and output prices at or above the model's own, or the daily cap counts it as free, and add OpenRouter's provider preferences yourself for an OpenRouter model: neither is added for you.
- **Logs**: the gateway's records ([Spend and usage](#spend-and-usage)), one row per model call, with the route that answered, input and output tokens, the cost at `routes.py`'s prices, the latency, the status and inbox-core's tags; a failed call shows its error's class and status.
- **Usage**: spend by day, model, key and tag.
- **Virtual keys**: none; inbox-core calls the gateway with the master key, so its calls are counted under it.

The rows are metadata only, with or without the dashboard ([Spend and usage](#spend-and-usage)); the dashboard's request and response panes are empty.
A request's detail pane says "Request/Response Data Not Available" and points to **Admin Settings → Logging Settings**, but turning prompt storage on there is refused: the config file sets `store_prompts_in_spend_logs`, and LiteLLM will not change a setting its config file sets, from the dashboard or its API.
Only editing that file turns it on.
The red "Environment-credential login is enabled" banner is expected: the dashboard's only sign-in is the master key, and it is reachable on the host's loopback only.

`on` is for a local run only:
`demo.sh` refuses it with `DEMO_TUNNEL=on` (which the AWS demo always runs with), with `DEMO_TLS=on`, with a port published beyond `127.0.0.1`, or with a `DEMO_DOMAIN` outside `localhost`, and `deploy/aws` refuses it in `demo_extra_settings`.
The proxy routes the dashboard's host on plain HTTP only.
`private` is accepted anywhere, since it publishes nothing beyond the host's loopback; it is off unless set.
`up` without the setting takes the dashboard down again; models added on it stay in the gateway's database, unused, until it is turned on again or `destroy`.

### Starting again

The containers and volumes belong to the compose project `inboxcore-demo` on this machine's Docker, shared by every copy of the repository, while the secrets are in this copy's `deploy/demo/.local/`.
A copy whose `.local/` is new (another checkout, or `.local/` deleted) cannot open a database an earlier bring-up made, and `up` stops at once with a message saying so.
Either delete that data and start afresh, or keep it and run this copy as a second project:

```sh
./deploy/demo/demo.sh destroy                            # delete the inboxcore-demo containers and volumes (asks first)
DEMO_PROJECT=inboxcore-demo2 ./deploy/demo/demo.sh up    # or: a separate copy; pass DEMO_PROJECT to every demo.sh command
```

A second copy running at the same time also needs its own port: set `DEMO_HTTP_BIND` and `DEMO_HTTPS_BIND` (defaults `127.0.0.1:3930` and `127.0.0.1:3931`).

### How many stacks run at once

Each demo stack takes about 2.5 to 3 GB of memory, so a few at once can fill a machine's memory and stop Docker.
Before `up` writes any settings or starts anything, it counts the other demo stacks running on this machine's Docker: the compose projects whose running containers were started from a `deploy/demo/compose.yaml`, in any copy of the repository.
Every other container is left out, and so is the project being brought up, so `up` can always restart its own.
While `DEMO_MAX_STACKS` (default 2) or more are running, `up` waits for one to stop, saying every 30 seconds which ones are running and how long it will still wait.
After `DEMO_STACK_WAIT` seconds (default 1800) it gives up and exits non-zero, naming the running projects and how to stop one:

```sh
docker compose -p <project> stop                        # from anywhere
DEMO_PROJECT=<project> ./deploy/demo/demo.sh down        # or from the copy that started it
```

Your own demo counts like any other: with the default limit, a machine already running your demo and one more stack holds a third `up` until one of them stops.
`DEMO_MAX_STACKS=0` turns the limit off, and `DEMO_STACK_WAIT=0` gives up at once instead of waiting.
Both can be set in the settings file or in the command's environment.
Only `up` is held: `down`, `destroy`, `status`, `logs`, `smoke` and the others run at once.
When you are done, `./deploy/demo/demo.sh destroy` and delete `deploy/demo/.local/`.

### The end-to-end suite

```sh
DEMO_RATE_MESSAGES_PER_MINUTE=60 DEMO_RATE_MESSAGES_BURST=20 \
DEMO_RATE_CONTACTS_PER_HOUR=600 DEMO_RATE_CONTACTS_BURST=60 ./deploy/demo/demo.sh up
./deploy/demo/demo.sh smoke
uv run pytest -m demo_e2e tests/demo_e2e
```

A bundle brought up under another `DEMO_PROJECT` is found by the suite from `.local/bundle.env`; export the same `DEMO_PROJECT` and binds when running it, because the reset and smoke tests call `demo.sh` again.
It is marked `demo_e2e`, which the default run deselects, and skips itself if the bundle is not up; CI runs it on every push to `main` or a `tmp/` branch, and on any other push or fork pull request whose change reaches the bundle (`scripts/ci_plan.sh`).
Run it on the stand-in: its spend-cap test restarts the gateway with `docker compose` alone, which does not carry the model's key, and its reload test applies the settings' `DEMO_MODELS` again.
It posts more than one visitor would from one address, so it runs with raised rate limits and checks that the raised limit holds.
Everything a visitor or the owner does goes through the proxy.
It covers: a listed price answered with its page, and a discount and a haggle passed to a person; a hand-off, and a held draft with the website inbox in draft mode, assigned to the owner by Chatwoot's rule, each with an assignment notification, and an answered question assigned to nobody, in none of the dashboard's open conversations and listed in the owner's folder for the assistant; the smoke test's own hand-off and, in draft mode, its held draft assigned to no one and notified to no one, by the rule or, with the owner online, by the inbox's auto-assignment; the inbox's business hours, the out-of-office message once a day while closed (with the assistant still answering) and none while open; a grounded answer reached through the gateway, ending with its public link and with no source id or title shown to the visitor, and its sources in a private note and the audit record; the smoke test itself, and its Messenger and Instagram checks against a made-up page and account in Chatwoot, with no word to Meta; off-topic questions, a booking and a prompt-injection refund demand passed to a person with the holding message; a visitor who ends the chat in the widget and writes again, later or at once, answered by the bot again; a message left for a person opening the conversation, so the widget shows the visitor no typing indicator; repair advice handed to a person with the holding message, then a reply drafted on request with its link line and sent edited from the tab, and another discarded; what is stored on a contact; the owner's name, which the seed takes from the organisation and never takes from an owner who changed it; the product's name and logo served beside the page and shown on the dashboard and its sign-in page, the widget's "Powered by" line hidden and the client's name and logo in its header, no logo there for a client without one, and Chatwoot's own back without a product logo; the owner's profile photo and a photo in a conversation uploaded through the proxy, and a visitor's uploads refused; which routes are public; the widget's embedding policy; sign-up closed; the reset deleting old conversations and contacts and keeping recent ones; the spend cap failing closed once spent; `reload-models` restarting the gateway alone, from the same image, with inbox-core left running; no visitor text in any container's log; and the rate limit.
`deploy/tests/model_routes_test.sh` runs the gateway alone against a stand-in for Google's and OpenRouter's APIs: the first route answers, an out-of-credit OpenRouter (`402`) falls back to Gemini on the same call, a new order takes effect with a restart of the gateway's container alone, a call fails when every route fails, and the daily cap is one total across the routes that a restart does not reset.

### The stand-in model

`inbox_core.testing.standin_model` answers the two calls the core's LiteLLM adapters make: the triage call from keyword rules (`deploy/demo/client/standin.toml`), and the answer call with the first retrieved passage, verbatim.
The gateway serves it as a custom provider (`deploy/demo/litellm/standin_provider.py`) and prices its calls like the real model, so the spend cap runs the same way.
It is not accurate; it classifies the shop's golden set correctly, which the unit tests check, and nothing else is claimed.

## Open questions

- **Prices on the real model.** Measured on 2026-12-04 with Gemini 3.5 Flash Lite via OpenRouter on the demo golden set.
  Before the custom-quote triage rule, executive recall was 86.7%, missing `price-custom-build` and `price-custom-ebike-conversion`.
  After it, two runs had 100% executive recall, and listed-price questions were still answered (auto_answer recall 100%).
  Those runs called OpenRouter directly, without the demo's provider preferences.
  Through the gateway, with `data_collection: deny` and `zdr: true` (served by Vertex), all 47 cases scored 100% category accuracy, 100% language accuracy and 100% executive recall, with no errors, for a few US cents.
- **The "what it decided" panel and a bot check** from the plan's phase 3 are not built. The panel needs a way to tie the widget's conversation to its audit records without exposing other visitors' decisions; a bot check (such as Turnstile) needs a site key and cannot stop a script calling the widget's API directly.
- **Notifications outside Chatwoot** are off unless `DEMO_ALERT_URL` names somewhere to send them ([Alerts](#alerts)); Chatwoot's own notifications cover the owner either way.
