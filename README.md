# inbox-core

Fail-closed triage and delivery core for inbox assistants.

> **Status: pre-release (0.x).**
> The interface may change between minor versions until 1.0.
> It is installed from tagged GitHub releases and is not published to PyPI.
> **Real-model results are recorded for one client:** the test suite uses fakes only, but one client's 114-case golden set was scored against Gemini 3.5 Flash-Lite on 2026-12-06 and passed both gates, after configuration changes, for that one client ([summary](docs/evidence/vietnam-hearts-2026-12-06.md)); runs on the demo shop's golden set are in [`docs/demo.md`](docs/demo.md).
> The evaluation runner is described under [Evaluating](#evaluating).

## What it is

The reusable "brain" of an inbox assistant.
A message comes in from any channel and takes the same steps:

1. **Guard**: cheap checks before any model sees it (empty, oversize, a sender flooding).
2. **Triage**: a classifier reports what the message is about, its language, whether the sender asked for a person and whether money or a commitment is mentioned (and, for a client that answers prices, whether that is only a question about a usual price; for a client that names published money topics, whether it is only a general question about one of them). The **tier is then decided in code** from the client's category table, never by the model.
3. **Handle**: a pluggable handler answers from the client's knowledge, returns a fixed template, or hands off.
4. **Deliver**: under an `off`, `draft` or `auto` mode, with per-language gates and send caps.
5. **Hand off**: anything sensitive, unsure or failed goes to a person, with a holding message and a notification.
6. **Notify** (optional): hand-offs and held drafts are announced through Apprise to wherever the client's people are, with reminders for anything left waiting.

```mermaid
flowchart LR
    channel["Channel adapter<br/>Chatwoot, email, a web widget"]
    config["Client configuration<br/>category table, delivery, knowledge"]
    model["A model through LiteLLM<br/>optional extra"]

    subgraph core["inbox-core"]
        direction LR
        guard["Guard"] --> triage["Triage<br/>tier decided in code"] --> handle["Handle"] --> deliver["Deliver"]
        triage --> handoff["Hand off"]
        handle --> handoff
        deliver --> handoff
    end

    channel -- IncomingMessage --> guard
    config -.-> triage
    model -. "classifier, generator" .-> core
    deliver -- ReplySink --> sender(["The sender"])
    handoff -- "holding message, HandOffActions,<br/>Notifier, notifications" --> person(["A person"])
    core --> record[("Store and audit record<br/>encrypted content, ids and decisions")]
```

[`docs/design.md`](docs/design.md#how-the-parts-fit) has the full picture, with every protocol and the extras that implement them, and [the path of one message](docs/design.md#the-pipeline) to its decision.
Every message produces one audit record with ids and decisions and no content.

It is a library, not a service.
The core has no channel code: a Gmail adapter, a Chatwoot connection or a web widget plugs in through two small protocols.
One connection ships with it as an optional extra: [the Chatwoot connection](docs/chatwoot.md), which runs the core as a Chatwoot agent bot with a draft-review tab.

## What it guarantees, and what it does not

It guarantees, and its tests check:

- **Prices come from the knowledge base, checked in code.** Every price in every reply must appear, written the same way, in a knowledge entry the reply cites, or the message goes to a person (`needs_executive`). This holds for every client and every setting; it is new in this version and changes behaviour for existing clients: an answer, or a template, that states a price the cited knowledge does not was sent before and is now handed off. By default any message that mentions money still goes to a person; a client that sets `triage.prices = "published_prices_only"` gets plain price questions answered, and the retired `draft_for_approval` now reads as `always_hand_off`. A person presses Draft a reply to get a draft of any reply. Refunds, discounts, disputes, negotiation and custom quotes always go to a person.
- **Payment details come from the knowledge base too.** An account number, payment handle, payment link or payment code (such as a QR payload) in any reply must be written in a knowledge entry the reply cites, or the message goes to a person (`needs_executive`); this also holds for every client, and is new in this version. A client that publishes how to give money can name those topics in `triage.published_money_topics`, so a general question such as "how can I donate from abroad?" is answered from its knowledge, with every amount checked like a price; receipts, confirmations, refunds, pledges and account details asked for one person still go to a person. See [docs/design.md](docs/design.md#published-money-topics-answering-how-to-give-decided-in-code).
- **The tier is decided in code.** A model's output can choose a category from the client's table; it cannot choose a tier, a recipient or a delivery mode. A category marked as never auto-answered is never auto-answered, whatever the confidence.
- **It fails closed.** An unavailable or malformed classifier, a handler that fails, a failed delivery, a reached reply cap and a conversation that cannot be read when history is on all hand the message to a person. If no person could be told, the message is left unhandled so it is retried.
- **`off` delivers nothing and `draft` never sends what a model wrote.** In `draft` mode only fixed text goes out (the holding message, the answer to "are you a bot?", the still-waiting note, and a quick reply's menu and the reply its knowledge entry writes for it, see [docs/quick-replies.md](docs/quick-replies.md)), so a visitor handed to a person is told so. There is exactly one code path that can send to the public, and a test walks the package source to keep it that way.
- **No message content in the core's logs, exceptions, notifications or audit records.** A reusable privacy sweep checks this, and you can run it against your own corpus and wiring.
- **Stored text is encrypted** (AES-256-GCM with key rotation), and content can be deleted while the record of what happened is kept.
- **Replies never name their sources, and the sources are always kept for staff.** A grounded answer's knowledge entries are recorded in the audit record and the held draft, and a channel with a shared inbox posts them as a staff-only note after an answer is sent; the text the public sees never has a source id or title. A client that opts in with `delivery.show_sources = true` gets one line linking to the public pages of the entries that name one (`More: https://...`), and nothing else.
- **A message is skipped only once it was handled**, not merely seen, so a crash does not silently drop it; and a delivery that may have happened is never repeated.

It does not guarantee:

- **That an answer is correct.** A grounded answer uses only knowledge entries (retrieved ones, or every entry with `answering = "whole"`) and refuses when nothing relevant is found, but a model can still misread an entry. Measure it with the groundedness runner before turning on `auto`, and use `draft` mode first.
- **That the classifier is accurate.** The tier rules make low confidence and sensitive categories safe, but a classifier that confidently mislabels a sensitive message as an FAQ will be answered. That is what the triage evaluation and its 100 percent executive-recall gate are for.
- **Anything about your code.** Your channel adapter, your own logging and your hosting are yours; run the privacy sweep over them.
- **Retention, unless you schedule it.** The store deletes content when asked, and `inbox_core.retention` is the job that asks (content older than N days, keeping the skeleton), with `trim_audit` for the audit file (records older than their own period, 400 days unless set); running them on a schedule is yours.
- **Exactly-once sending under every crash.** If a process dies after a reply leaves but before it is recorded, the next attempt hands off to a person rather than risk a second send.
- **One worker per conversation across machines with unsynchronised clocks.** Processing of a conversation is serialised by a lease in the store, across threads with any store and across processes with the SQL store; the lease's expiry is read from each worker's clock (see [`docs/design.md`](docs/design.md)).
- **Shared limits across processes for the in-memory parts.** The flood guard and `InMemorySendCaps` are per process; use `StoreSendCaps` for caps that hold across processes and restarts.

## Install

```sh
uv add "inbox-core @ git+https://github.com/vietwillnguyen/inbox-core@v0.1.0"
# with extras
uv add "inbox-core[litellm,sqlalchemy,yaml] @ git+https://github.com/vietwillnguyen/inbox-core@v0.1.0"
```

`v0.1.0` is the only library release so far, and it has only the `litellm`, `jev`, `sqlalchemy` and `yaml` extras.
The `chatwoot`, `notify` and `knowledge-sync` extras came later: until a release includes them, install from a full commit id on `main`, such as `uv add "inbox-core[chatwoot,notify] @ git+https://github.com/vietwillnguyen/inbox-core@<commit>"`.

The core needs only `cryptography` and `phonenumbers` (which finds phone numbers in an answer that the client has not listed as public).
Extras: `litellm` (the LiteLLM classifier and generator), `jev` (the Jev classifier), `sqlalchemy` (the SQL store), `yaml` (YAML configuration files), `chatwoot` (the Chatwoot connection and the Zalo relay, the only extra with a web framework), `notify` (Apprise, for notifications), `knowledge-sync` (building the knowledge file from a website, a Drive folder or an Instagram account's posts).

## A configuration

```toml
[organisation]
name = "Example Tool Library"
summary = "a made-up volunteer-run lending library for tools"

[triage]
confidence_threshold = 0.6
fallback_category = "other"

[triage.languages]
en = "English"
es = "Spanish"

[[triage.categories]]
name = "faq"
auto_answer = true
description = "a general question about the library"

[[triage.categories]]
name = "damage_report"
escalates_to = "needs_executive"
description = "a borrowed tool was damaged, lost or hurt someone"

[[triage.categories]]
name = "other"
description = "a person writing about anything else"

[delivery]
mode = "draft"

[delivery.holding]
en = "Thanks for writing. A person from the library will reply here."
es = "Gracias por escribir. Una persona de la biblioteca responderá aquí."
```

**Upgrading.**
`delivery.approval_categories`, `delivery.auto_languages` and the price level `draft_for_approval` are retired; a file that still has them loads as what it meant. A held topic or price question stays with a person, and so does each language a file did not sign off. Two cases send more than before and need a check before deploy: a file with no `delivery.auto_languages` key answers every language, where before it signed off none (write `triage.person_languages` for each language a person should answer), and a former `draft_for_approval` file sends a reply that states a price its cited passage states, where before it held such a reply.
Golden cases written for them change: a case that expected `auto_answer` for a topic that was held, or in a language that was not signed off, now expects `needs_admin`, and one for a price question under `draft_for_approval` expects `needs_executive`.
See "Upgrading a client" in [docs/design.md](docs/design.md).

Optional settings, all off by default so nothing changes for a client that does not set them:

```toml
[triage]
prices = "published_prices_only"   # or "always_hand_off" (the default)
# At every level, a reply stating a price no cited entry states goes to a person.
published_money_topics = ["how to give money, from inside or outside the country"]
# General money questions on these topics may be answered from the knowledge base.

[agent]                            # the assistant's name and icon, on Chatwoot's agent bot and in the disclosure line
name = "Mai"                       # at most 40 characters, on one line, no braces
icon = "heart"                     # one of: heart, star, leaf, sun

[delivery]
disclosure_after_hours = 24        # a stretch this quiet ends; the next automatic reply says it again (0: only start and hand-back)

[delivery.disclosure]              # put before the first automatic reply of each stretch, by language
en = "Hi, I'm {agent}, the Example Tool Library assistant, an AI."   # {agent} becomes [agent] name
es = "Está hablando con el bot de Example Tool Library."

[notifications]                    # needs the notify extra
urls = ["${TEAM_CHAT_URL}"]        # Apprise URLs; every secret in a ${VARIABLE} from the environment, never an INBOX_CORE_* or CHATWOOT_* one
events = ["hand_off", "draft_held", "reminder"]
remind_after_minutes = 60
quiet_hours = { start = "22:00", end = "07:00" }

[knowledge]
min_score = 5                      # the BM25 score a passage needs before an answer uses it (with hybrid search, before it votes)
# answering = "whole"              # every entry is the context, for a small knowledge base; min_score then does not apply
allow = ["hello@example.org"]      # public on purpose: the sync lets it through, an answer may give it

[voice]                            # how replies read, never what they say
tone = "Cheerful and down to earth, like a neighbour who volunteers here. Short sentences."
formality = "casual"               # or "neutral", "formal"
warmth = "very_warm"               # or "reserved", "warm"
emoji = "few"                      # or "none", "many"
sign_off = "- The tool library volunteers"   # added in code to the end of every grounded reply

[voice.languages.es]               # a language's own settings win over the ones above
formality = "formal"
sign_off = "- Los voluntarios de la biblioteca"

[smoke]                            # the demo bundle's smoke test asks this on every channel
question = "When are you open?"
answer_contains = ["Saturday"]     # each must be in the answer (case, accents and spacing ignored)

[[smoke.questions]]                # up to three questions in all, each asked on every channel
question = "What events are coming up?"
answer_contains = ["workshop"]
```

The core never reads `[smoke]`: the demo bundle's smoke test, which gates every deploy of the AWS demo, asks its questions on the website chat and every Messenger, Instagram and WhatsApp inbox, and checks each answer against it ([`docs/demo.md`](docs/demo.md#5-smoke-test)).

A voice shapes only how a grounded reply reads.
Its style is written below every answer rule, as style those rules always win over, so it cannot add a fact, a promise, a price or a place on the team, or stop a refusal; the classifier never sees it, so no tier or hand-off changes; and every check in code runs on the reply, sign-off included, as it does without one.
The tone is at most 400 characters, and the sign-off is one line of at most 60 with no digit, address, link, currency, payment detail or acceptance in it.
Templates and holding messages are sent as written.
Measure a voice before using it with `groundedness --voice` (see [Evaluating](#evaluating)).

The disclosure is one line per language, at most 200 characters, and the default language must have one.
It goes before the assistant's first automatic reply in a conversation (an answer, the holding message or the still-waiting note) and again when a new stretch of automatic replies starts: after a hand-off or a person's reply, after a person sent a held draft, and after `disclosure_after_hours` without an automatic reply.
The answer to "are you a bot?" says it already and is sent as written, and a held draft never gets the line, because a person who sends a draft sends it as their own.
The line is part of the text sent, so it counts toward Instagram's 1,000-byte and Messenger's 2,000-character limits, and a reply it takes over the limit goes out in parts.
See "Saying the assistant is automated" in [`docs/design.md`](docs/design.md#saying-the-assistant-is-automated).

A notification carries the event, the category, tier and reason, and a link to the conversation; never what the sender wrote, their name, email address or phone number.
A failed notification is recorded in the audit record and changes nothing else.

Validation refuses anything that could auto-answer without a confidence threshold, an unknown tier, duplicate categories, and unknown keys.
See [`docs/design.md`](docs/design.md) for every rule.

## Wiring it up

```python
from inbox_core import GroundedAnswer, HandlerRegistry, Pipeline, load_config
from inbox_core.adapters.litellm import LiteLLMClassifier, LiteLLMGenerator
from inbox_core.knowledge import InMemoryRetriever, load_markdown_knowledge
from inbox_core.notify import build_notifications
from inbox_core.pipeline import JsonlAuditSink
from inbox_core.store.memory import InMemoryConversationStore

config = load_config("client.toml")
retriever = InMemoryRetriever(load_markdown_knowledge("knowledge.md"))
pipeline = Pipeline(
    config=config,
    classifier=LiteLLMClassifier(config),  # Gemini Flash-Lite by default
    handlers=HandlerRegistry({"faq": GroundedAnswer(retriever, LiteLLMGenerator(), min_score=1.0)}),
    sink=my_channel_sink,  # implements ReplySink
    store=InMemoryConversationStore(),
    notifier=my_notifier,  # implements Notifier
    audit=JsonlAuditSink("audit.jsonl"),
    notifications=build_notifications(config),  # None without [notifications]
)
record = pipeline.process(incoming_message)
```

A channel provides two things: a parser into `IncomingMessage`, and a `ReplySink` with `send_to_public` and `hold_for_review`.
A channel with a shared inbox can also pass `handoff_actions` (a note, labels, an assignee and opening the conversation), call `pipeline.person_replied(...)` when a person answers, and review held drafts through `pipeline.drafts`.

## Syncing knowledge from a website, a Drive folder or Instagram posts

```sh
python -m inbox_core.knowledge sync --config client.toml --out knowledge.md --summary summary.md
```

A client lists its public sources (a website, a link-shared Google Drive folder, its own Instagram account's post captions, a file of hand-written answers) in a `[knowledge]` section of its configuration.
Instagram captions lose personal names, handles and contact details before anything reads them, and an upcoming event's entry expires after its day, so an answer never announces an event that has passed.
The sync rebuilds the knowledge file from them, one entry per heading with a stable id, puts the hand-written answers first, and refuses to write anything if an entry looks like it holds a password, a lock code, a key, an email address or a phone number.
A scheduled workflow opens a pull request with the change, so nothing reaches the knowledge base until a person merges it.
[`docs/knowledge-sync.md`](docs/knowledge-sync.md) has the options, the gate and the workflow.

## The Chatwoot connection

```sh
./deploy/chatwoot/stack.sh up       # Chatwoot CE v4.20.3, the service, a widget page; all on 127.0.0.1
uv run pytest -m e2e tests/e2e      # the end-to-end suite against it
```

Webhooks are checked against Chatwoot's signature, held drafts are reviewed in a tab inside the conversation whose agent is verified with Chatwoot, Chatwoot is set to log without visitor text (proved by the suite), a retention job deletes old transcripts, and hand-offs reach a person through Chatwoot's own assignment notifications and business hours.
[`docs/chatwoot.md`](docs/chatwoot.md) has the details and the residual risks.
[`docs/messenger.md`](docs/messenger.md) puts it on a Facebook Page's Messenger through Chatwoot.
[`docs/instagram.md`](docs/instagram.md) puts it on an Instagram professional account's direct messages the same way.
[`docs/whatsapp.md`](docs/whatsapp.md) puts it on a WhatsApp Business number through Chatwoot's WhatsApp Cloud inbox.
[`docs/zalo.md`](docs/zalo.md) puts it on Zalo through a relay into a Chatwoot API inbox, since Chatwoot has no Zalo inbox.

## The public demo

```sh
./deploy/demo/demo.sh up      # Chatwoot, the service, a LiteLLM gateway, a TLS proxy; a made-up bike shop
```

A deployable bundle for one small server (4 GB of memory plus a 2 GB swap file, or 6 GB without swap, amd64 or arm64): a made-up shop's knowledge base and configuration (it answers its listed prices), per-address rate limits, a daily model spend cap with a metadata-only record of every model call and budget alerts, an hourly reset of conversations, and a stand-in model so it runs and is tested end to end with no key.
Switching to the real model, Gemini Flash-Lite straight from Google with OpenRouter as the fallback, is one setting.
With no `deploy/demo/.env` it runs on your own machine at http://demo.localhost:3930, over plain HTTP; to have Gemini answer there, pass `DEMO_MODELS=openrouter` and `OPENROUTER_API_KEY` in the command's environment, never in a file in the repository (or `DEMO_MODELS=gemini` and `GEMINI_API_KEY` to call Google directly, or `DEMO_MODELS=gemini,openrouter` with both keys for Google first and OpenRouter when it fails; [Running it locally](docs/demo.md#running-it-locally)).
[`docs/demo.md`](docs/demo.md) is the runbook: sizing, DNS, settings, bring-up, smoke test, reset and teardown.
[`docs/hosted.md`](docs/hosted.md) runs many clients beside one shared Chatwoot, added and removed at run time.
[`docs/aws.md`](docs/aws.md) runs it on AWS with Terraform, behind a Cloudflare Tunnel with no inbound port, deployed by pushing a release tag that the server pulls and smoke-tests.
[`docs/user-guide.md`](docs/user-guide.md) is for the person looking after the hosted demo day to day: every page to look at, what it shows, and what to do when something looks wrong.

## A worked example

[`examples/`](examples/README.md) describes the Brambleford Tool Library, a made-up organisation with a configuration, thirty knowledge entries and a forty-three message golden set in English and Spanish.

```sh
uv run python -m inbox_core.examples.demo --mode auto "What are your opening hours?"
```

It prints what would be sent or held, any escalation, and the audit record.

## Evaluating

Three runners answer three questions, and none of them runs in CI, because they spend real model calls:

```sh
uv pip install 'inbox-core[litellm]'      # LiteLLM reads GEMINI_API_KEY (or a gateway) from the environment

# May this classifier decide? Exits 1 below 100 percent recall on needs_executive.
python -m inbox_core.evals triage --config client.toml --golden golden.toml --out triage.json

# Are the answers grounded? Exits 1 below 90 percent. The minimum retrieval score is
# --min-score, else the client's knowledge.min_score, else 1.0. It also reports the
# answer rate, answered over answerable cases, a hand-off counting as a miss;
# --min-answer-rate 0.9 exits 1 below it, and --answerable-only reads a set of
# auto_answer cases alone, such as the short, casual questions visitors type.
python -m inbox_core.evals groundedness --config client.toml --golden golden.toml \
    --knowledge knowledge.md --out grounded.json --answers-out answers.json

# Does a voice change what replies say? Answer the same set in it, from a file holding only
# a [voice] table, and compare with the run without it (the records header names the voice).
python -m inbox_core.evals groundedness --config client.toml --golden golden.toml \
    --knowledge knowledge.md --voice voice.toml --records voiced.jsonl

# Where should the two thresholds sit? One pass of calls, re-scored at every threshold.
python -m inbox_core.evals calibrate --config client.toml --golden golden.toml --answers answers.json
```

One real client's results are recorded in [`docs/evidence/`](docs/evidence/README.md), with its caveats; that page also says how to record another.
What does run in CI is what can be wrong for free: golden-set validation, including that every case's `expected_tier` is what `derive_tier` actually returns for it under the client's table, and the metric arithmetic.
Summaries written to disk hold numbers, category names, case ids and the redacted reason each failed case gave, never message text or keys.

To read the answers one by one, `triage` and `groundedness` also take `--records cases.jsonl`.
It writes a `"type": "run"` header line (command, model, judge model, minimum score, way of answering, the file the voice came from (null for none), golden set, inbox-core version and commit, start time), then one `"type": "case"` line per golden case.
A triage line holds the case's id, text, language and expected labels, the predicted category, tier, language, confidence and money flag, which of them were right, whether it was a missed `needs_executive` case, the error if it could not be classified, its latency in milliseconds, and its calls and tokens.
A groundedness line holds the case, its `outcome` (`passed`, `failed`, `refused` or `error`) and why, the answer text, the ids of the entries it cites, every retrieved entry with its score (none with `answering = "whole"`), whether it was a phrase match and whether it was used (it is one of the answer's sources, so nothing is used in a refused case), the `checks` the pipeline runs on every reply (`payments:none`, `prices:stated`, `prices:unstated` and so on, so an answer the judge passes but the pipeline would hand off shows as such), the judge's verdict with its one-sentence `reasoning`, and the same latency and token counts.
Unlike the summaries, records hold the golden set's message text and the model's answers, so keep them where you keep the golden set.
The file is written when the run ends, so a run stopped by a billing error leaves none.

```sh
python -m inbox_core.evals groundedness --config client.toml --golden golden.toml \
    --knowledge knowledge.md --records grounded.jsonl

# Every case that did not pass, with its answer and the judge's reason.
jq -c 'select(.type == "case" and .outcome != "passed")
       | {id, outcome, reason, answer, why: .judge.reasoning, top: .retrieved[0]}' grounded.jsonl

# Every triage case whose category or tier was wrong, or that could not be classified.
jq -c 'select(.type == "case" and (.correct == null or .correct.category == false or .correct.tier == false))
       | {id, text, expected: .expected.tier, got: .predicted.tier, category: .predicted.category, error}' triage.jsonl
```
To read them in a browser, `view` writes one self-contained HTML page (no server, nothing fetched) from any number of records files, and from live audit records too:

```sh
python -m inbox_core.evals view triage.jsonl grounded.jsonl --out traces.html
```

Each file is a run with its own page, and each case expands into a tree: the message, its triage category and tier, the retrieved entries with their scores, the answer or why it was handed off, the payment and price post-checks, and the judge's verdict.
Cases can be filtered by outcome (passed, failed, handed off), category and language, and two runs can be compared side by side, listing the cases whose outcome changed.
A groundedness run is joined to the triage run of the same golden set, commit and model that started closest to it, case by case, so a case the judge passes but triage would hand to a person is flagged.
Records of any `records_version` are read, with a warning for one the viewer does not know, and lines it cannot parse are skipped and counted.
The page holds whatever its inputs hold, so keep it where you keep the records.
For live audit records, see [docs/demo.md](docs/demo.md#tracing-live-answers).

A rate with nothing to measure, such as accuracy when every call failed, prints as `n/a` and is `null` in the JSON, never 100 percent.
A provider rate limit (HTTP 429) is retried with exponential backoff, or after the provider's own `retryDelay`, for up to five attempts; a case still refused after that is reported as `rate limited` among the errors, not counted as a wrong answer.
A billing error is not retried: an HTTP 402 or a provider saying its credits ran out (Gemini's "prepayment credits are depleted", OpenRouter's "Insufficient credits") stops the whole run on the first call, exits 2 and writes no summary.

## Development

```sh
uv sync
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest --cov
```

The suite is deterministic, makes no network calls, and keeps coverage at 90 percent or more.
The end-to-end suite against a local Chatwoot is opt-in (`-m e2e`); see [`docs/chatwoot.md`](docs/chatwoot.md).
Generated code is regenerated with `uv run python scripts/generate.py`, and CI checks it is current.
See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the rules, which matter because this repository is public.

## Licence and origin

MIT.
Much of the core started as the inbound answer engine of the Vietnam Hearts volunteer platform, which is also MIT-licensed; that project's copyright notice is kept alongside this one, and [`NOTICE`](NOTICE) lists which modules came from it.
