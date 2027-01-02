# Operator's guide to the hosted demo

This guide is for the person who looks after the hosted Vietnam Hearts demo day to day.
It lists every place you can look, what each one shows, and what to do when something looks wrong.
It assumes no engineering knowledge for the everyday parts; the few steps that need a shell on the server say so, and link to the runbook that has the details.

How to run and deploy the stack is in [demo.md](demo.md) and [aws.md](aws.md); this guide does not repeat it.

## The places at a glance

| What | Where | Use it to |
|---|---|---|
| The visitor's page | https://inbox-core.vnlabs.dev | See what a visitor sees, and ask the assistant a question yourself |
| The owner dashboard (Chatwoot) | https://inbox-core-chat.vnlabs.dev | Read every conversation, on the website chat, Messenger, Instagram and email; take over; approve drafts |
| Reports | https://inbox-core-chat.vnlabs.dev/app/accounts/1/reports/overview | Count conversations, response and resolution times |
| Bot reports | https://inbox-core-chat.vnlabs.dev/app/accounts/1/reports/bot | See how many conversations the assistant resolved or handed to a person |
| The draft tab | The `inbox-core settings` tab inside a conversation in the dashboard (served from https://inbox-core-bot.vnlabs.dev/tab) | Send, edit or discard a reply the assistant is holding, or press **Draft a reply** to have the assistant write one for the visitor's latest message |
| The console | **inbox-core** in Chatwoot's Settings list, after Bots (administrators; the same views are in the conversation's inbox-core settings tab) | Open the Home, Knowledge (with suggested answers to review), Assistant, Who answers, Channels, Test and Models pages without opening a conversation |
| The changelog | https://inbox-core.vnlabs.dev/changelog/ | See what changed in each deploy, in plain sentences |
| The model in use | `sudo inbox-core-deploy models` in a shell on the server ([below](#the-model-which-one-answers-and-fallback)) | See which model answers first and which takes over when it fails |
| Google AI Studio keys | https://aistudio.google.com/apikey | See the Gemini key the demo calls first, and its project |
| Google Cloud billing | https://console.cloud.google.com/billing | Check the billing account that pays for Gemini, and its budget alert |
| OpenRouter credits | https://openrouter.ai/settings/credits | Check the credit balance that pays for the fallback model, and top it up |
| OpenRouter activity | https://openrouter.ai/activity | See model calls and spend by day |
| OpenRouter keys | https://openrouter.ai/settings/keys | See the demo key's own credit limit and usage |
| The Gmail mailbox | https://mail.google.com, signed in as `vietnam.hearts.volunteering@gmail.com` | See mail that reached the mailbox, including any Chatwoot has not fetched |
| Discord alerts | The Discord channel whose webhook is set up for the demo | Hear about hand-offs, held drafts, model outages and failed deploys without watching the dashboard |
| Audit records and the trace page | Exported from the server, then opened on your own computer | Check exactly what the assistant decided for a message, and why |

You need to sign in to the dashboard, the reports, Google and OpenRouter; the visitor's page and the changelog are public.

## Signing in

### The dashboard

Sign in at https://inbox-core-chat.vnlabs.dev with the administrator's email and password.

- The first password is generated on the server, in the file `/opt/inbox-core/deploy/demo/.local/people.env` (`CHATWOOT_ADMIN_EMAIL` and `CHATWOOT_ADMIN_PASSWORD`).
  [aws.md, "Watch the first boot"](aws.md#3-watch-the-first-boot) shows how to copy it to a private file on your computer without it appearing on screen.
- Once signed in, change the password (your avatar, **Profile settings**) and keep the new one in your password manager.
  A changed password survives every deploy and mode change, but not a replacement of the server, which starts with a new generated one.
- This guide never contains a password, and none should be pasted into chats, tickets or screenshots.

If the sign-in page just stays where it is, Chatwoot has locked sign-ins after too many tries (5 in 5 minutes from one address).
Usually a browser filled in an old saved password.
Type or paste the password instead of letting the browser fill it in, wait a few minutes, and if it still refuses, see [demo.md, "When the dashboard refuses your sign-in"](demo.md#when-the-dashboard-refuses-your-sign-in) (it needs a shell on the server).

### The draft tab

Inside Chatwoot's dashboard in a web browser, the draft tab and the inbox-core entry in Settings sign you in with the Chatwoot sign-in you already have: open the tab and your drafts are there, with your name at the top.
Each reply still records who sent it.
When the tab asks for a token instead, such as in the mobile app or after a Chatwoot upgrade, paste your personal Chatwoot access token, which is under your avatar, **Profile settings**, **Access token**.
Treat that token like a password.
A sign-in lasts a short while in that browser tab; when it ends the tab signs you in again, or asks for the token again.

### Google and OpenRouter

Sign in to https://aistudio.google.com with the Google account that owns the demo's Gemini key, and to https://openrouter.ai with the account that holds the demo's credit.
The demo's keys themselves are never shown anywhere in the dashboard or in this repository; on the server they are read from AWS Parameter Store.

## The dashboard, day to day

### Finding conversations: Open, Pending and the "With the assistant" folder

Chatwoot sorts conversations by status, and this matters, because the list opens on **Open** conversations only.

- **Open** means a person has something to do: the assistant handed the conversation off, or it is holding a draft for approval.
  These are assigned to you, and Chatwoot notifies you (the bell in the dashboard, and browser push notifications if you allowed them).
- **Pending** means the assistant has it: it answered, and nobody needs to act.
  These are assigned to nobody and notify nobody.
- **Resolved** means finished; if the visitor writes again, the conversation goes back to the assistant as Pending.

So a question the assistant answered never shows under Open.
To see them, open the folder **With the assistant** in the sidebar (it lists every Pending conversation, on every channel), or pick **Pending** or **All** in the conversation list's status menu.
If you try the website chat, Messenger or Instagram yourself and "nothing arrives", look there first.

The demo's own channel checks ([below](#checking-the-channels-end-to-end)) delete their conversations when they finish, so they leave nothing in the dashboard.

### What the labels mean

| Label | Meaning |
|---|---|
| `inbox-core` | The assistant processed this conversation |
| `handoff` | The assistant passed it to a person |
| `draft-pending` | A reply is waiting for you in the draft tab |
| `inbox-core-unavailable` | The assistant could not process a message (for example the model was unreachable), so the visitor got the holding message |
| `automated` | An email no person wrote (an automatic reply, a notification, a newsletter), closed for you ([email](#email)) |
| a category name | What the assistant decided the message was about, from Vietnam Hearts' own list of categories |

### Reading the private notes

The assistant leaves private notes in the conversation, which only staff see; the visitor never does.
They are built from fixed phrases, category names and numbers, never from what the visitor wrote.

- **An answer:** `inbox-core answered this message automatically.`, then the category and tier, then `Sources:` with the knowledge entries the answer was based on.
- **A held draft:** `inbox-core drafted a reply and is holding it for review in the draft tab.`, then the category and tier, `Held because:` and the sources.
- **A hand-off:** `inbox-core handed this conversation to a person.`, then the category and tier, then a **Reason** line.
- **The assistant could not process a message:** `inbox-core could not process the latest message, so it was not answered.`, then a Reason line with the failure.

The **tier** says how sensitive the message is: `auto_answer` may be answered, `needs_admin` goes to a person, and `needs_executive` goes to a person because it touches money, a commitment or something the organisation treats as senior.

The **Reason** line says why the assistant did not answer.
The common ones:

| Reason | What it means | What to do |
|---|---|---|
| `executive category ...` or `category ... is handled by a person` | The organisation's settings send this kind of message to a person | Reply yourself; this is working as intended |
| `mentions money or a commitment` | The visitor mentioned money, a payment or a promise | Reply yourself |
| `the sender asked for a person` | The visitor asked to talk to someone | Reply yourself |
| `the visitor chose to talk to a person` | The visitor tapped or typed the "Talk to a person" button | Reply yourself |
| `no model to answer a quick reply from its entry` | A button's entry has no reply in the visitor's language and no model could be reached | Reply yourself |
| `language xx is handled by a person` | The settings name this language as one a person answers (Assistant page, Languages) | Reply yourself, or press Draft a reply |
| `unsupported language ...` | The message is in a language the assistant is not set up for | Reply yourself |
| `confidence 0.xx below threshold 0.yy` | The assistant was not sure what the message was about | Reply yourself; if it happens often for a simple question, the knowledge may need an entry |
| `no knowledge entry scored at least ...` | Nothing in the knowledge base matched the question | Reply yourself, and consider adding an entry to the knowledge |
| `the generator found the context insufficient` or `the answer cited no knowledge entry` | The knowledge base had something close, but not enough to answer | Same as above |
| `the reply states a price that no knowledge entry it cites states`, `the reply gives payment details ...` | The drafted answer contained a price or payment detail the knowledge does not state, so it was never sent | Reply yourself; nothing wrong was sent |
| `classifier unavailable`, `generator ... failed (...)` | No model could be reached: every route failed, or the daily cap is spent (the Reason line then reads `the daily model budget is used up`); `generator ... failed: the model provider is out of credit (...)` means a provider refused the call for money, such as OpenRouter out of credit | See [Credits ran out](#credits-ran-out-or-the-model-stopped-answering) below |
| `attachment with no text` | The visitor sent a photo, voice note or sticker | Look at it and reply yourself |
| starts with `nobody replied within N hours of the hand-off` | A handed-off conversation sat unanswered and the visitor wrote again; the assistant stepped back in for that message | Reply, so the visitor is not left waiting |

If Google Translate is on for the account, **Translate** in a message's menu shows that one message in your dashboard language. It is for reading only: it does not translate a held draft in the draft tab, and it does not send your reply to the visitor in another language.

Once you reply in a conversation, the assistant stays silent there until the conversation is resolved or marked Pending, which gives it back to the assistant.

### Approving drafts

When the assistant holds a reply (label `draft-pending`), open the conversation and its **inbox-core settings** tab, beside Messages.
It shows the draft with its sources and why it was held; send it as it is, edit and send, or discard it.
A note in the conversation records who did what.
A draft nobody approves is never sent.

In a conversation you have opened, **Draft a reply** in the same tab asks the assistant to write a draft for the visitor's latest message from the knowledge, with its sources.
It is held like any other draft: nothing is sent until you send it, and a press replaces any draft already waiting for that message.
When the knowledge holds no answer, or the draft gave a price or number the knowledge does not state, the tab says why and keeps nothing.
Each press is one model call and counts against the day's spend cap.
The assistant does not check dates, so read any date in a draft before you send it.

On Messenger, Instagram and WhatsApp, a reply can only go out within 24 hours of the visitor's last message.
After that the tab refuses to send and says so; if the visitor writes again, reply in Chatwoot.

Whether the assistant answers on its own or holds every answer for you depends on the delivery mode.
Vietnam Hearts' own configuration is in `draft` mode, where every answer waits in the draft tab, unless the mode was changed on the server; [aws.md](aws.md#switch-draft-and-auto-or-update-the-knowledge-in-place) explains how to check and change it.
The mode can differ by channel and by inbox, so the website chat may answer on its own while email answers wait for you.
The draft tab says which mode applies to the conversation in front of you, and where it was set, on its "Delivery mode here" line; the private note on each conversation the assistant handled says the same.
When a channel or inbox is set to its own mode, that setting wins over the one for every channel, and a setting on the server wins over the configuration's.
The one exception is `off` for every channel set on the server: it stops every channel and inbox at once.

### Reports

Chatwoot's own statistics, signed in:

- **Overview** (https://inbox-core-chat.vnlabs.dev/app/accounts/1/reports/overview): conversations, first response and resolution times, over a period you choose.
- **Bot** (https://inbox-core-chat.vnlabs.dev/app/accounts/1/reports/bot): how many conversations the assistant resolved, and how many it handed to a person.

The reports count only conversations that are still kept: the demo deletes old conversations if its retention setting (`DEMO_RESET_DAYS`) says so, and the visitor's page states the period in force (today it says conversations are kept until deleted on request).

## Suggested answers

When a person on your team answers a question the assistant could not, inbox-core can write one suggested answer from that person's own words, once an administrator has turned the feature on.
Nothing reaches a visitor until an administrator approves it.
Only Chatwoot administrators see the list: open **inbox-core** in Chatwoot's Settings list, then **Knowledge**.

- **Home** shows four figures for the last seven days under "Gaps in the knowledge": gaps found, closed, waiting, and replies that used an approved answer.
- **Suggested answers** lists what waits, most asked first. Each has the question visitors ask, the answer and keywords, which you can edit, and the checks it passed.
  Press **Save changes** after an edit; if it fails a check, the page says which rule and keeps what you typed.
- **Try the question** shows what the assistant would reply with this answer added. It sends nothing and keeps nothing, but it does call the model, so it costs what one message costs.
- **Approve** makes the answer live. It is greyed out, with the reason beside it, while an edit is unsaved; save the edit first. You can always edit, try and reject.
- **Reject** needs a reason: wrong, one-off or already covered. That question is not suggested again for 90 days.
- **Answers your team approved or wrote**, below the list, shows each answer's question and its text, newest first, with how many replies used it in the last 90 days. These are what the assistant answers from now.
  An answer past its last day is marked expired and is no longer used.
- **Write an answer** adds one by hand: the question, the answer, at least one keyword and an optional last day. **Edit** beside each answer opens the same form. If a rule refuses it, the page says which and keeps what you typed.
  These changes save at once and are live in seconds; they are not part of your draft and do not count in the publish bar.
- **From your organisation's file** lists the answers kept in your organisation's own repository, each tagged that way. **Edit** and **Remove** work here too, but the file itself is not changed: your change is kept in the console and used instead of the file's answer at once. The row says "edited here" or "removed here" with the date. **Use the file's version** drops your change. If the file's own text changes later, your version stays in use and the row says the file has a newer one. To keep an edit in the repository, download the file from Earlier versions and copy its section into your answers file, then use the file's version.
- **Earlier versions and export** lists every saved version. **Restore** asks first and saves that version again as a new one; **Download file** saves it as a Markdown file.
- **Remove** takes an approved answer back. The page asks first; press **Remove** again to confirm, or **Cancel** to keep it. The assistant stops using it at once.

If the list says suggestions are off, an administrator turns them on in the **Writing suggested answers** card on **Knowledge**.
It is the fourth card, after About, Sources and Ask for a source, just above the Suggested answers list.
1. Press **Turn on…** and read what is sent to the AI model provider: the visitor's question, your team's reply and the assistant draft it replaced.
2. Add the wording shown to your published privacy wording, then tick that it says so.
3. If the server holds no reader key, the card shows a **Reader key** field; type the key once there.
4. Press **Turn on**, then **Publish**.

The version records who ticked and when.
**Turn off** and **Publish** stop new suggestions; approved answers keep working.

## Email

Email to `vietnam.hearts.volunteering@gmail.com` comes into the dashboard as conversations in the email inbox, beside the website chat, Messenger and Instagram, once the mailbox is connected ([chatwoot.md, "Email"](chatwoot.md#email) has the one-time steps).
The assistant treats an email like any other message: it answers what the knowledge covers, holds a draft in `draft` mode, and hands the rest to a person.
Its reply, and yours, goes out from the Gmail address itself, in the same email thread, so the person who wrote sees an ordinary reply.

What is different with email:

- The assistant reads only what the person wrote, not the earlier messages quoted under it, and it reads the subject too, so a question written only in the subject is answered.
- Mail no person wrote is closed for you: automatic replies such as an out-of-office message, notifications from a "no-reply" address, newsletters, receipts and the like get no answer and no hand-off, the label **automated**, and the conversation is resolved.
  Look under the **automated** label to see them; if the sender writes in the same thread again, the conversation comes back, and the label comes off once a real message arrives in it.
  A conversation you or a colleague replied in, or that was handed to you, is never closed this way.
- Mail no person wrote whose subject is about security, a vulnerability, a sign-in or access to an account (a provider's security alert, a new sign-in, a password reset, an exposed key) is not closed: it is handed to you like any hand-off, opened, labelled **handoff** and assigned, with a private note saying it is a security or account notice.
  The assistant sends the machine that wrote it nothing.
  Only the subject is read, in English, so a notice whose subject says none of this is still closed as **automated**.
- Reply in the dashboard, not in Gmail.
  A reply typed in Gmail goes out, but Chatwoot does not see it, so the assistant does not know a person answered.
- Mail stays in Gmail as well; deleting a conversation in the dashboard does not delete the email.

### Gmail needs signing in again

Google sometimes takes back Chatwoot's access to the mailbox: when its password is changed, when the access is removed in the Google account, or after six months unused.
Then new email stops appearing in the dashboard, and replies to email cannot be sent; the inbox's settings ask for it to be reauthorized.

1. In the dashboard, open **Settings**, **Inboxes**, the email inbox, and reauthorize it, signing in to Google as `vietnam.hearts.volunteering@gmail.com`.
   Google shows "Google hasn't verified this app": choose **Advanced**, then go on to the app; it is the organisation's own.
2. The assistant stays attached; nothing needs redeploying.
3. Chatwoot fetches mail from the day before onwards.
   Open Gmail and answer there any email older than that which arrived while access was off, since it will not come into the dashboard.

## The model: which one answers, and fallback

The assistant's model is Gemini Flash-Lite, reached two ways, in an order:

1. Straight from Google, paid from the Gemini key's Google Cloud billing account.
2. Through OpenRouter, paid from the OpenRouter account's credit.

Every message goes to the first.
If it fails (out of credit, an outage, a rate limit), the same message goes to the second at once, and the visitor is answered as usual, without noticing; nothing reaches Discord or the dashboard.
Only when both fail does the visitor get the holding message and the conversation go to a person ([Credits ran out](#credits-ran-out-or-the-model-stopped-answering)).
A provider that hangs rather than refusing is given 10 seconds before the other takes over, so answers come that much later while it lasts.

### See which model is in use

In a shell on the server ([aws.md, "Shell access"](aws.md#shell-access)):

```sh
sudo inbox-core-deploy models
```

```text
assistant: gemini, then openrouter, at most 1.00 US dollars a day across them
the gateway serves, first route first:
  order 10   gemini       gemini/gemini-3.5-flash-lite
  order 20   openrouter   openrouter/google/gemini-3.5-flash-lite
```

The first line is the setting, the lines below it are what the model gateway actually serves, first one first.
`sudo inbox-core-deploy status` also shows the setting, as `models=`.

### Switch or reorder

The order is one setting in AWS Parameter Store, `/inbox-core/demo/models`, such as `gemini,openrouter` or `openrouter,gemini`; `gemini` or `openrouter` alone turns fallback off.
Changing it needs no new server, no rebuild and no deploy: change the parameter, then, in a shell on the server, `sudo inbox-core-deploy reload-models`, which restarts only the model gateway and checks every channel, in about a minute.
If the check fails, the order before it is put back by itself.
An administrator can also do it from the inbox-core tab's **Models** page, where a key is entered once in a masked field and only its last four characters show afterwards ([aws.md, "Change the model from the console"](aws.md#change-the-model-from-the-console)).
[aws.md, "Switch or reorder the model"](aws.md#switch-or-reorder-the-model) has the commands.

Switch when one provider is down or out of money for longer than a day, or when you want to spend from the other account first.

### Spend limits

Three limits protect the money:

1. The demo's own daily cap, 1 US dollar a day unless changed (`DEMO_DAILY_BUDGET_USD`), counted across both routes together.
   Once it is spent, every visitor gets the holding message until the 24-hour window rolls over.
2. A budget alert on the Gemini key's Google Cloud billing account.
3. A credit limit on the OpenRouter key itself.

Where to look:

- **Google AI Studio** (https://aistudio.google.com/apikey): the demo's Gemini key and the Google Cloud project it bills to.
- **Google Cloud billing** (https://console.cloud.google.com/billing): what Gemini has cost, and the budget alert.
- **OpenRouter credits** (https://openrouter.ai/settings/credits): the balance left.
  When it reaches zero, OpenRouter refuses, which matters only while it is the first route or Gemini is also failing; top it up before then.
- **OpenRouter activity** (https://openrouter.ai/activity): every model call that went through OpenRouter, and its cost, by day.
  A visitor message is one or two calls, a fraction of a cent.
- **OpenRouter keys** (https://openrouter.ai/settings/keys): the demo key's credit limit and how much of it is used.
- **OpenRouter privacy** (https://openrouter.ai/settings/privacy): keep prompt logging and endpoints that may train on prompts turned off; its Safety Retention choice for Google models decides whether Gemini answers, and "ZDR only" makes OpenRouter refuse it ([demo.md](demo.md#with-gemini-through-openrouter)).
- **The demo's own records**: in a shell on the server, `sudo inbox-core-deploy spend` shows the current window's spend against the daily cap, and calls and cost by route, channel and purpose, for today and the last 7 days ([aws.md, "Model spend"](aws.md#model-spend)).

The gateway's dashboard (LiteLLM) is never on a public address; on the server it can be turned on and reached through a private tunnel only ([aws.md, "The LiteLLM dashboard, privately"](aws.md#the-litellm-dashboard-privately)).

## Alerts

With the Discord webhook set up ([aws.md, step 8](aws.md#8-alerts-to-discord-optional-any-time)), these reach the Discord channel:

| Alert | When |
|---|---|
| A conversation was handed to a person, or a drafted reply is waiting | Every hand-off and held draft, with a link to the conversation; never for the channel checks' own questions |
| The daily model budget is used up, or the model cannot be reached | Once a day, on the first message the model refuses; only when every route fails, never when one fails and the next answers |
| 50% or 80% of the daily model budget is spent | Once per budget window for each |
| Yesterday's model spend: calls, failures, fallbacks and cost | Once a UTC day |
| A deploy failed, was rolled back or reverted | Once per outcome, and once more when a deploy works again |
| A deploy passed with a warning (`smoke-warned`): a Messenger, Instagram or WhatsApp inbox needs reconnecting, or has no app secret | Once while the same warning lasts |
| The check of every channel failed (`check-failed`), or passes again | Once while the daily check, or an on-demand check, keeps failing; once more when one passes |
| A backup failed | Once while it keeps failing, and once when it works again |
| An address is down, or back up | From the uptime check on GitHub, when the state changes |

Alerts never contain what a visitor wrote, their name or their address.

The uptime check only runs once the `UPTIME_URLS` repository variable is set ([aws.md, step 8](aws.md#8-alerts-to-discord-optional-any-time)).
Until then its scheduled runs on GitHub show as skipped, and nothing tells you an address is down.

Chatwoot's own notifications (the bell, and browser push) work either way; the demo sends no notification email.

## The changelog

https://inbox-core.vnlabs.dev/changelog/ gets one entry each time a deploy ships something: a new version of inbox-core, or a new version of Vietnam Hearts' knowledge or settings.
Each entry is named by the date it went live, such as `2026.12.14`, and lists the changes a visitor or the organisation would notice, in plain sentences.
Nobody writes it by hand.
A change of mode, a redeploy or a rollback ships nothing new, so it adds no entry.

## Checking the channels end to end

The server checks every channel by itself, so you do not have to.
On every deploy, every day at about 07:00 UTC, and whenever someone runs it, the smoke test asks each known question on each channel:

- **The website chat**, as a new visitor, through the same public address and Cloudflare tunnel a real visitor uses.
- **Messenger, Instagram and WhatsApp**, for each inbox connected in the dashboard: a message sent to Chatwoot in Meta's own format and signed with the Meta app's secret, as Meta sends one.

On each channel it checks that each answer contains the words the organisation expects (the questions and those words are the `[smoke]` table in the client's `client.toml`; a client without that table is asked "What does your organisation do?"), names no knowledge source to the visitor, and lands in the right inbox in the dashboard; in `draft` mode, that the answer is held for a person instead.
There can be up to three questions, such as one about what the organisation does and one about upcoming events, so the check also notices when knowledge that changes, like the events, stops being answered.
Each is a `[[smoke.questions]]` entry under the table ([aws.md](aws.md#check-every-channel-on-demand-and-every-day)), and each costs one more short conversation on every channel at each check.

To give a client its own questions, add a `[smoke]` table to its `client.toml`, with `question` and `answer_contains` (a list of words the answer must contain), and commit the change to the client's file.
Add it only once a release that reads the table is deployed: an older release refuses it as an unknown key, and the commit is reverted.
The exact form is in [aws.md](aws.md#check-every-channel-on-demand-and-every-day).
Then it deletes its own conversation, so the checks leave nothing in the dashboard, and its questions raise no hand-off alert and are assigned to no one.

What happens when a check fails:

| When | What happens | Where you hear about it |
|---|---|---|
| A deploy's check fails on any channel | The new version is rolled back, and the previous one keeps running | A Discord alert: `rolled-back` |
| A deploy finds a Messenger, Instagram or WhatsApp inbox that needs reconnecting, or has no app secret | The deploy goes ahead, since the new version did not cause it | A Discord alert: `smoke-warned`, once while it lasts; see [Meta needs a reconnect](#meta-needs-a-reconnect) |
| The daily check fails, for any reason, a reconnect included | Nothing changes on the server | A Discord alert: `check-failed`, once while it keeps failing, and once more when it passes |

To run the check on demand, in a shell on the server: `sudo inbox-core-deploy check`, then `sudo inbox-core-deploy status`, whose `check_outcome` and `check_detail` say what the last check found ([aws.md](aws.md#check-every-channel-on-demand-and-every-day)).
The daily check and the on-demand command need a server whose deploy agent has them; aws.md says how to install them in place on an older one.

Email is not checked automatically yet: a check would have to send a real email through Gmail.
After connecting the mailbox, or signing Gmail in again, send it a question from your own email and look for the answer (or, in draft mode, the draft).

What the checks cannot see is Meta itself: the Messenger and Instagram messages never go through Meta, because Meta has no way to send a message as a test user.
So after changing anything about the Meta app, the Page or the Instagram account, send the Page or the account a question the knowledge base answers from your own account, and look for it in the **With the assistant** folder (or, in draft mode, as an open conversation with a draft waiting).

## Tracing a decision: audit records and the trace page

Every message the assistant handles writes one audit record on the server: what it decided, the category and tier, the knowledge entries it found with their scores, the checks it ran, what was delivered and which alerts were sent.
It holds ids and decisions only, never what the visitor wrote.

There is no live trace web page.
Tracing is two steps: export the records from the server, then turn them into a page on your own computer with the trace viewer.
Both need a terminal, so this is the most technical part of the guide.

1. Export the records, in a shell on the server ([aws.md, "Shell access"](aws.md#shell-access)):

   ```sh
   cd /opt/inbox-core && sudo DEMO_ENV_FILE=/etc/inbox-core/demo.env ./deploy/demo/demo.sh audit > /tmp/audit.jsonl
   ```

2. Copy `/tmp/audit.jsonl` to your computer, then, in a checkout of this repository, build the page and open it in a browser:

   ```sh
   uv run python -m inbox_core.evals view audit.jsonl --knowledge <the client's knowledge file> --out live.html
   ```

   Use the knowledge file the demo reads (`demo_client.knowledge`, [aws.md](aws.md#which-knowledge-file-the-host-reads)): for Vietnam Hearts, `inbox/knowledge.md` in its own repository, which the nightly sync builds and which holds the hand-written `inbox/answers.md` entries too; with it, the page shows each entry's title beside its id.

The page groups each conversation's messages, and each message opens into what was decided at each step.
To find a conversation, use its number from the dashboard's address bar (`.../conversations/<number>`).
The records are kept across deploys and restarts, and are in every backup, for 400 days; after that, each hour deletes the older ones (`DEMO_AUDIT_DAYS` in `demo_extra_settings` sets another period, [aws.md](aws.md#settings-and-secrets)).

## Something looks wrong

### A question was handed off

1. Open the conversation (it is in your Open conversations, assigned to you).
2. Read the private note's **Reason** line ([the table above](#reading-the-private-notes)).
3. Reply to the visitor yourself.
4. If the reason was `no knowledge entry scored at least ...` or the context was insufficient, and the question is one the organisation wants answered automatically, add or improve an entry in Vietnam Hearts' knowledge (`inbox/answers.md` in its repository).
   The demo reads the synced `inbox/knowledge.md`, so the change reaches it through the next nightly sync's pull request ([knowledge-sync.md](knowledge-sync.md#the-scheduled-pull-request)), or sooner by running the sync workflow by hand.
   Once that pull request is merged, it reaches the demo within a few minutes if the server follows the client's branch ([aws.md](aws.md#follow-the-clients-branch)), and appears in the changelog.

### A channel stopped answering

1. Check the visitor's page loads at https://inbox-core.vnlabs.dev.
   Cloudflare's **error 1033** means the server is not connected: it is normal for 15 to 20 minutes after a new server, and a problem after that.
2. Ask the website chat a simple question, then look in the **With the assistant** folder.
3. Look at the newest conversations: the label `inbox-core-unavailable` or a holding message on every conversation means the assistant itself cannot answer; go on to [Credits ran out](#credits-ran-out-or-the-model-stopped-answering).
4. If the website answers but Messenger or Instagram does not, the channel's connection is the likely cause; see [Meta needs a reconnect](#meta-needs-a-reconnect).
   If email stopped, see [Gmail needs signing in again](#gmail-needs-signing-in-again).
5. Check Discord for a failed or rolled-back deploy, or a `check-failed` alert, which names the channel the daily check found broken.
   If you see one, whoever maintains the server can read `sudo inbox-core-deploy status` ([aws.md](aws.md#what-happens-when-one-fails)).

### Credits ran out, or the model stopped answering

Signs: every visitor gets the holding message, conversations are handed off with `classifier unavailable` or a `generator ... failed` reason (`the daily model budget is used up` when the cap is spent), and Discord says `the daily model budget is used up` or `the model cannot be reached`.

With two routes this means both failed, or the daily cap is spent.
A provider that refuses for money (OpenRouter out of credit answers HTTP 402) shows in the hand-off note's Reason line as `generator <name> failed: the model provider is out of credit (APIConnectionError)`.
`classifier unavailable` does not say why, so read it as "check both accounts".

1. Run `sudo inbox-core-deploy models` to see which routes are in use.
2. For Gemini: check the Google Cloud billing account is active and the project has not reached a quota (https://console.cloud.google.com/billing, and the key's project in https://aistudio.google.com/apikey).
3. For OpenRouter: open https://openrouter.ai/settings/credits, and add credit if the balance is zero; open https://openrouter.ai/settings/keys and check the demo key has not reached its own credit limit.
   The assistant answers again on the next message after a fix, with no restart.
4. If one provider cannot be fixed quickly, put the working one first ([Switch or reorder](#switch-or-reorder)).
5. If both accounts are fine, the demo's own daily cap is probably spent: it clears by itself within 24 hours.
   Raising it is a server setting (`demo_daily_budget_usd` in [aws.md, "Settings and secrets"](aws.md#settings-and-secrets)), and it replaces the server, so it is not a quick fix.
6. Hand-offs made while the model was down are still in your Open conversations: answer them yourself.

One provider failing while the other answers sends no alert.
To notice it before both fail, check the Google billing account and the OpenRouter credit balance now and then.

### Meta needs a reconnect

Messenger and Instagram reach the demo through Chatwoot's connection to Meta.
If Chatwoot shows that an inbox needs to be connected again (its token expired, or the account's access to the app was removed), Discord has a `smoke-warned` or `check-failed` alert about Messenger or Instagram, or messages stop arriving from one channel only:

1. In the dashboard, open **Settings**, **Inboxes**, the Messenger or Instagram inbox, and reconnect it from its settings ([messenger.md, step 4](messenger.md#4-connect-the-page-in-chatwoot), [instagram.md, step 5](instagram.md#5-connect-the-account-in-chatwoot)).
2. A newly connected inbox has no assistant until the bot is attached again: on the server, `sudo inbox-core-deploy redeploy` does it, or by hand, the inbox's settings, **Bot Configuration**, choose the bot.
3. Send the Page or account a test question and check the answer arrives.

A replaced server always needs this: its Chatwoot starts empty, so both inboxes are connected again ([aws.md, "Before a replacement"](aws.md#before-a-replacement)).
