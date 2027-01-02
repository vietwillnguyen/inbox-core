# inbox-core strategy

inbox-core is the open-source core of an assistant that answers an inbox and hands off to a person when a message is unclear, sensitive, or needs a decision only the organisation can make.
This document says what it is, what it is for, what is built and what is planned.
Where a line says "built", the repository has the code and tests for it; everything else is planned.

## What inbox-core is

For each inbound message, inbox-core produces one outcome: an answer sent, a draft held for a person, or a hand-off, and one audit record of why.
It runs inside an organisation's own Chatwoot, so staff work in one inbox for every channel.
It serves any organisation or business that answers customers through Chatwoot.
No industry is chosen yet; the interviews in the validation section choose the first paying segment.
The first proof is a live organisation run by the project's owner, and each feature is shown there before it is offered to anyone else.

What it is not: a channel, an inbox or ticketing screen, a model provider, or an agent that commits an organisation to anything a person has not confirmed.
It does not promise that an answer is correct; it promises that an unsure, sensitive or failed message reaches a person.

The library and the hosted service are separate.
The library stays MIT-licensed and channel-neutral: channel code (the email guards, the Chatwoot connection, the Zalo relay) lives in its own modules beside the core.
The core imports one of them: the pipeline reads the email details a channel attaches (`EmailDetails`), so an email that replies to earlier mail gets no holding message when it is handed off.
A hosted service is built on the library by its operator, with one Chatwoot installation and one inbox-core service per client.

## Against free Chatwoot and Captain

Chatwoot is the open-source inbox.
Its community edition, under the MIT licence, already gives an organisation a shared inbox, canned responses, automation rules, a help center and editor AI for staff on the account's own OpenAI key.
Captain is Chatwoot's assistant for customer conversations.
It is licensed under Chatwoot's Enterprise License and charged per agent.
inbox-core does not copy Captain's code; this comparison describes Captain from Chatwoot's public documentation, as checked on 2026-12-18.

| Need | Free Chatwoot | Captain | inbox-core |
|---|---|---|---|
| One inbox for web, Messenger, Instagram, email and WhatsApp | Built | Built | Uses Chatwoot's inbox |
| Quick replies with no model | Canned responses, macros, automation rules | Not applicable | Buttons answered from one knowledge entry in code, before any model (built) |
| Bot name and avatar | Built (agent bot) | Built | Name and icon |
| Help center | Built | Built | Not needed |
| Editor AI for staff | Built, on the account's own OpenAI key | Copilot | Not planned |
| Learning from a website, Drive and Instagram | No | Crawl and PDFs, model-written question and answer pairs, live and unreviewed | Built: a nightly sync into reviewed pull requests |
| Finding a rule in a long document | No | Embeddings, top five, no score floor | Hybrid keyword and embedding search (built; on when an embedding model is set) |
| Deciding the hand-off | No | The model calls a hand-off tool | Decided in code from the client's table (built) |
| Never stating a price the reply cannot cite | No | Not checked in customer replies | Checked in code on every reply (built) |
| Holding drafts for a person | No | Copilot suggests on request | Held drafts with sources, send, edit and discard, and a Draft a reply button for a conversation a person has open (built) |
| Any model | No | OpenAI only | Any model through LiteLLM, switched at run time (built) |
| Remembering the customer | Notes by hand | Model-written contact notes | Planned, after the conversation history |
| Suggesting answers from gaps | No | From human replies, ranked, approved by an admin | Planned |
| Actions through MCP | No | Admin-approved tools pinned to a hash | Later |
| Licence | MIT | Chatwoot Enterprise License | MIT for the library |

The pitch, in one line: an assistant that never states a price it cannot cite, holds what it is unsure of for a person, and runs on any model inside the organisation's own Chatwoot.

## Principles

**Code decides, models report.**
A model reports a message's category, language, confidence and whether it mentions money or asks for a person.
Code decides the tier, the recipient and the delivery mode from the client's own table.
A model's output that the table does not list is refused, not coerced.

**Fail closed, to a person.**
Every failure ends with a person being told, never with a guessed answer or a silent drop.
Defaults are the safe settings: delivery is `off` or `draft`, prices are handed off, and every optional feature is off.

**Answer by default, with a short list that goes to a person.**
A new client sets up no topic: the starter settings hold the built-in rules and one catch-all topic the assistant answers.
The assistant still sends only an answer that cites a passage of the knowledge and clears the confidence check; anything else is handed off.
The Who answers page is that short list, whose rows come first: no answer or unsure, asks for a person, refunds and disputes, prices, and any topic the administrator adds, ending in "Anything else".
No setting holds a draft by rule any more: a person presses Draft a reply, and Draft stays a mode of each inbox as the trial before Auto.
A client set up before this keeps what it held as a person, with two exceptions checked before deploy: a file that never listed signed-off languages now answers every language, and a former `draft_for_approval` price setting no longer holds a reply that states a price it cited.

**One path to the public, with a person in front of it.**
Exactly one code path can send to the public.
`off` sends nothing, `draft` never sends, and `auto` sends only what every gate allows.

**Actions undo themselves or wait.**
An action runs alone only when it is on the client's allow list, runs under its own cap, undoes itself unless a person confirms it, and the reply says it is provisional.
Anything else is proposed and waits for a person.

**Content stays out of everything but the reply.**
Message text never reaches a log, a notification or an audit record; those carry identifiers, categories, tiers, decisions and counts.
Stored text is encrypted or not stored.

**Claims match evidence.**
A client's quality is measured against its own golden set before any category sends automatically.
An unproven claim is labelled as unproven.

**Verdicts on the draft's open questions, decided on 2026-12-03.**

- **H-7, dates and prices for every client (yes).**
  A reply may state a price, or promise a date, time or deadline, only when the knowledge it cites states it.
  Code checks this for every client, and a reply that fails goes to a person.
  The price check is built; the same check for dates, times and deadlines is planned.
- **H-3, the conversation so far (yes, with four points).**
  The assistant reads the conversation so far.
  It hands off after one answer that did not land: the customer says it did not help, rephrases the same question, or asks for a person.
  A backstop cap of about 5 to 10 replies only stops loops, alongside the daily caps.
  The conversation history is built: a client that reads it (`[history]`) may raise the cap to at most 10, and without it the cap stays at one.
- **H-5, the demo as a production profile (no).**
  The public demo bundle stays a documented reference that people can copy, not a supported production profile.
  The hosted service has its own stack, the multi-client host in this repository (`deploy/hosted`); each client's configuration is kept in a private repository, because it is real data.

## Hosting

The owner chose layout A on 2026-12-19: one shared Chatwoot, with an account and an inbox-core service per client.

- Each client has its own Chatwoot account, configuration, knowledge, model key and store.
- A **core** is one running inbox-core service. It reads one client's messages from Chatwoot and answers them with that client's own configuration, knowledge, model key and stored messages.
- Staff of every client sign in at the same Chatwoot address with their own logins, and each sees only their own client's account.
  The operator belongs to every account so it can set them up.
- The draft's H-4, one core for many clients, is not adopted. The core stays single-client.

| Layout | Isolation | Ship fast |
|---|---|---|
| **A. One shared Chatwoot, an account and one core per client (chosen)** | Each client has its own account, configuration, keys and store; a bug in the shared Chatwoot could reach every account | Medium: accounts and a service per client exist; adding a client must not rebuild the server |
| B. One full stack per client (the demo bundle) | Strongest | Fast: it exists |
| C. One multi-client core (the draft's H-4) | One bug in the core could cross organisations | Slow: a tenant layer in the core |

A shared Chatwoot uses one Meta app for the whole installation.
So before a second client's Facebook Pages connect, the operator's Meta app must be a Tech Provider.
A stack per client lets each client verify its own Meta app.

Product code (the console, knowledge sources, checks and channel glue) stays in this public repository, with made-up organisations only.
Hosted configuration and client data stay in a private repository.

## The console

The console is inbox-core's own web page.
Chatwoot shows it as the **inbox-core tab** through its built-in Dashboard Apps feature.
Chatwoot runs unmodified, from its stock community image, so nothing patches Chatwoot.
A small script in Chatwoot's own dashboard-scripts setting adds an **inbox-core** entry to its Settings list, so after each Chatwoot upgrade a browser check of that entry runs (docs/chatwoot.md).
Chatwoot shows a Dashboard App only inside a conversation, so the admin views open from that entry or from any conversation's inbox-core settings tab.

Inside a conversation, the tab shows the held draft (built), a Draft a reply button (built) and *why this reply*: the guard, triage, tier, knowledge used, checks and delivery, step by step, from the audit record (built).

Administrators see these views:

| View | Shows | Changes |
|---|---|---|
| Overview | Channels and their mode; the last 7 days' messages, answered, held and handed off; hand-offs that reached a person | None in phase 1 |
| Knowledge | Each source, its last sync time and result, entries, sections refused by the secret gate, token expiry; conflicts waiting for a choice | A source asked for by link, which the operator adds to the configuration; approved answers, live at once from the service's database; synced knowledge still changes only through a reviewed pull request |
| Responses | The triage map: every category grouped by who answers (the assistant, coordinators, a senior person, nobody); tone; fixed replies and the disclosure line; *try a message* | Read-only; its settings are edited in Settings |
| Settings | Every setting of the running version, with each category's golden test cases | Every setting, edited as a draft, checked and published as a new version; a draft that lets the assistant answer more is published only once the golden-set test passes |
| Model and cost | Route order, which model answers, spend against the daily cap, the last 7 days by route, channel and purpose, each key's tier and remaining credit | Route order and keys change at run time |
| Identity | The agent's name and icon, as staff and visitors see them | Name and icon, written to the configuration and set on Chatwoot's agent bot |

The console changes only run-time settings.
A route order or key change restarts the model gateway alone, in seconds to a minute, after every channel is checked; if the check fails, the old order returns (the reload is built).
Nothing the console does may rebuild an image or replace a server.

## Knowledge sources

- **Built:** a website's main content, its robots file and its sitemap; a link-shared Google Drive folder; the client's own Instagram post captions; hand-written answers.
  Each heading becomes one entry.
  A secret gate refuses passwords, codes, keys, email addresses and phone numbers.
  A nightly sync opens pull requests that a person merges.
- **Phase 1, planned:** published Google Sheet tabs, read as CSV, so a reply can cite a published progress chart or price list.
- **Phase 2, planned:** PDF and Office files, a folder's subfolders, a Facebook Page's posts, and pages that need JavaScript to render.
- **For non-technical users:** paste a link or pick a Drive folder in the console; the sync turns it into a configuration change and a pull request that the client approves in the console.
  **For technical users:** the same sources in a TOML configuration, in their own repository.
- **Last sync:** the time, the result, entries added, changed and removed, refused sections, and when a social token expires.
- **Conflicting knowledge:** hand-written answers come first today, except one an administrator edited or removed in the console: that version wins, in the file entry's place, until "Use the file's version" drops it.
  The file in the repository is never written by the service.
  The planned sync flags an entry whose own page no longer states its amounts, links, payment methods or named services, and two entries that state different values for the same thing.
  An entry in conflict on a money topic is left out of answers until a person chooses, so that topic goes to a person meanwhile.
- **Search, phase 2:** hybrid search (keyword plus embeddings behind the existing retriever protocol), sections sized so that a long document's rules stay apart, and citations to the page or section.
  Whole-knowledge answering stays for small knowledge bases.
- **Knowledge map, phase 2:** a graph of sources, entries and the categories whose questions cited them, built from audit records that hold identifiers only, so a client can see which entries nobody uses.

## Channels

| Channel | State | Notes |
|---|---|---|
| Website chat | Built | Answers at once in `auto` |
| Messenger and Instagram | Built; waiting on Meta | Going live needs the operator's business verification and App Review. Messaging is limited to a 24-hour reply window, so a draft approved later cannot be sent |
| Email through Chatwoot's email inbox (Gmail) | Built | Machine mail is labelled and closed; drafts by default |
| WhatsApp | Built in inbox-core, through Chatwoot's own WhatsApp Cloud inbox; going live needs a number and a Meta app | Chatwoot-native, as preferred. A client's own WhatsApp-only Meta app and business portfolio need no App Review or Business Verification for its own number; keeping a number already in the WhatsApp Business app needs a Tech Provider route (coexistence), which is not built yet. Meta does not allow general-purpose AI assistants on its Business API; inbox-core is business-specific. Replies work for 24 hours after the customer's last message; the assistant never sends a template, so a person writes anything later. Group chats do not reach Chatwoot. Since 2026-10-01 Meta charges for service messages after 1,000 free a month for each number, so each client's WhatsApp account needs a payment method on file ([whatsapp.md](docs/whatsapp.md)) |
| Zalo | Relay built; waiting on a live test | Chatwoot has no Zalo inbox, so one relay on the shared server carries Zalo into a Chatwoot API inbox (channel kind `zalo`) for every client: the free Zalo Bot Platform first, then a verified Official Account (Growth package, 2,500,000 VND a year). Zalo's rule that data stays on servers in Vietnam is unsettled for the Sydney server. See [docs/zalo.md](docs/zalo.md) |

Chatwoot-native channels are preferred over side bots, so every channel reaches the organisation through one Chatwoot dashboard.
WhatsApp is built in inbox-core and not live, and the Zalo relay is built and waits on its live test.
Each goes live when its own steps are done: for WhatsApp, a number with its Meta app (or Quick setup, to keep a number in the WhatsApp Business app) and a payment method on file; for Zalo, a bot, the hosting answer and a verified Official Account.

## Model, cost and keys

- Any model through LiteLLM (built).
  The gateway maps one name, `assistant`, to an ordered list of routes with fallback (built).
- A daily spend cap that fails closed, and spend records that hold metadata only (built).
- A key is written once, stored in the platform's secret store, and never shown again; only its last four characters appear.
- Live bots use a billed key: each paying client's, chosen on 2026-12-19, and the public demo's too, since its visitors are live users.
  Google's free tier is for evals on test cases only, never for a live bot or its visitors.
  Under its terms, Google may use prompts and responses on the free tier, and people at Google may read them, so any privacy wording that names a free-tier route must say so before anything goes public.
- Cost per 1,000 messages is to be measured over a real month; it is not estimated here.

## Name and icon

Each client's agent has a name and a small icon.
Chatwoot's agent bot already takes a name and an avatar.
The configuration holds the agent's name and icon, the seed sets them on the bot, and the disclosure line can use the name.
The Identity view in the console shows both and takes a change as a request.
Publishing a new name or icon in the Settings view applies it, and changes Chatwoot's agent bot in place where the host runs the step broker (the local Chatwoot stack and the multi-client host); elsewhere it changes only the name in the disclosure line.

## Validation

The first proof is the live organisation's eval results: its 114-case golden set, scored on 2026-12-06 and published on 2026-12-19, passed both gates after configuration changes ([docs/evidence](docs/evidence/README.md)).
Measured on that organisation first, and then per client:

- Executive recall of 100 percent on the golden set before a category sends automatically.
- Groundedness of 90 percent or more.
- Every hand-off reaches a senior person.
- Drafts sent as written at 80 percent or more for two weeks before a category goes `auto`.
- A first reply under a minute in `auto`.
- Cost per 1,000 messages, measured.

Before any hosted pilot, five interviews with organisations or businesses of any kind that answer customer messages.
The interview follows the Mom Test: it asks about past weeks and what happened, never about what the organisation would do.
Each takes about 20 minutes.
The first 15 minutes cover how messages are answered today and what a wrong answer has cost; inbox-core is not mentioned until then, unless the interviewee asks.
The last 5 minutes are a demo if the interviewee wants one, then the closing ask.
Write down exact numbers, dates and words.

The questions, in the order asked:

1. Their inbox now: how many messages came in yesterday, on which channels and who answered each one; what happened to the last message that came in at night or at the weekend; which questions came in more than once last week, and where the answer is written down today.
2. What it has cost: when someone last sent a customer a wrong price, date or promise, and what happened next; what that cost in money, lost customers or staff hours; what they tried to make it easier, such as saved replies, Meta's business AI or a chatbot, and why they kept or dropped it; what they spend on it each week.
3. Who decides: who would decide to change how messages are answered, and who would check the replies in the first weeks.
4. Demo, if wanted: two minutes showing one answered question, one held draft and one hand-off.
5. The closing ask, at the price stated: a two-week trial in draft mode, so nothing goes out without the organisation's team; the next step is a 30-minute setup call with the decider, links to where the answers live and 20 real questions from last month with names removed; ask whether to book that call now.
6. Who else answers many customer messages, and what should have been asked and was not?

A commitment is one of three steps that cost the interviewee something: a setup call booked with the decider, links and 20 real questions sent, or a deposit paid.
Compliments, promises about the future and generic words such as "usually" or "always" are not evidence; answer each with "When was the last time that happened?"

Decision rules:

- Go toward a hosted pilot when 3 or more of the 5 interviews end in a commitment.
- Rethink when most say what they use now is good enough and name no cost of a wrong answer in the last 3 months.
- Question 1 shows where each client's messages actually arrive; WhatsApp and the Zalo relay are built either way.
- The first segment is the kind of organisation with the most commitments.

## Roadmap

**Phase 1, proved on the first organisation and ready for a first client of any kind:**

1. The conversation so far, and the hand-off after a miss (H-3) (built).
2. The console in the inbox-core tab: Overview and Knowledge (built).
3. Published sheets as a knowledge source, and conflicting knowledge flagged.
4. The console's Responses view (triage map, tone, fixed replies, *try a message*) and Identity view (built).
5. The console's Model and cost view, with route and key changes at run time (built).
6. A plan for the multi-client hosting stack, which asks before it builds (built: the multi-client host, `deploy/hosted`).
7. Privacy wording, a processing agreement and the filings, drafted for a lawyer.

**Phase 2, after the interviews:** fixed replies before the model (built as quick replies); gap suggestions from people's answers; hybrid search, PDF and Office files; the knowledge map; staff notes on contacts; an operator view across clients.

**Phase 3, self-serve setup:** a simple console for setting up a client without help; the funnel from a conversation to a booking or a purchase link; comment-to-message; and actions through MCP, under the undo-or-wait rule.

## Open points

- **H-4, one hosted service for many clients:** answered on 2026-12-19 with layout A. The core stays single-client, with one core per client in a shared Chatwoot.
- **H-6, a Gmail connection beside Chatwoot:** met another way. Gmail arrives through Chatwoot's email inbox, which is built, so no separate Gmail connection is planned.
- **H-8, translating unsupported languages:** later. A reviewer usually cannot read the language, so a translated draft is hard to check.
- **H-9, an encrypted debug transcript of model calls:** later. *Try a message* covers most diagnosis without stored content.
- **H-10, release 1.0:** after the eval results are published. The first organisation's results were published on 2026-12-19, and the README says they cover that one client; no 1.0 release has been made.
- **H-11, team routing:** later. Chatwoot's teams and assignment cover small clients.
- **H-12, storage of plain text:** later. Until it is decided, stored text stays encrypted or not stored, as in the principles above.
