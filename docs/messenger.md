# Facebook Messenger

This is how to put inbox-core on a Facebook Page's Messenger, written for the Vietnam Hearts Page.
Chatwoot (v4.20.3, the version the stack pins) does the talking to Meta: it receives the Page's messages, sends the replies, and hands each message to the inbox-core bot exactly as it does for the website chat.
inbox-core needs no Meta credentials of its own.
Instagram direct messages use the same Meta app and are set up and live-tested alongside Messenger: see [instagram.md](instagram.md).

The steps are in order, and each says what to check before going on:

1. [Before you start](#before-you-start)
2. [Create the Meta app](#1-create-the-meta-app)
3. [Give Chatwoot the app's settings](#2-give-chatwoot-the-apps-settings)
4. [Point Meta's webhook at Chatwoot](#3-point-metas-webhook-at-chatwoot)
5. [Connect the Page in Chatwoot](#4-connect-the-page-in-chatwoot)
6. [Business Verification, App Review, then publish](#5-business-verification-app-review-then-publish)
7. [The one-hour live test](#6-the-one-hour-live-test)
8. [Hand-offs and adding people](#hand-offs-and-adding-people)

Meta changes its dashboard often.
Where a label below does not match what you see, look for the nearest equivalent; the settings themselves (app ID, secret, webhook URL, verify token, permissions) do not change.

## Before you start

- **The right Chatwoot.**
  Connect the Page to the Chatwoot whose inbox-core runs Vietnam Hearts' own client configuration and knowledge.
  The public demo bundle answers as a made-up bike shop and deletes conversations after a day, so a real Page connected there would get the bike shop's answers.
- **A public HTTPS address for Chatwoot** (the chat host, such as `chat.example.org`), with a certificate from a real authority.
  Meta refuses self-signed certificates.
  The demo bundle's Cloudflare Tunnel or Let's Encrypt setup both qualify.
  If the zone has Cloudflare's Bot Fight Mode or a WAF rule that challenges POSTs, Meta's webhook calls may be blocked; the webhook "Test" in step 3 shows it.
- **A published privacy policy** for Vietnam Hearts, with a section on how to ask for deletion.
  Meta will not publish the app without one.
  [privacy-policy-draft.md](privacy-policy-draft.md) is a draft grounded in what this setup stores; review it, fill in the blanks and publish it at any public HTTPS address that will stay up.
- **A 1024 x 1024 app icon** (Vietnam Hearts' logo is fine).
- **Every other automation on the Page turned off**: Meta Business Suite's automated replies (instant reply, away message, frequently asked questions) and any other tool connected to the Page, such as ManyChat.
  Meta delivers each message to every app connected to the Page, so with another tool still on, visitors get two replies to every message.
  Meta also reports what the Page sends as an "echo", and inbox-core treats an echo it did not send as a person replying, which silences the bot in that conversation (see [What inbox-core does on Messenger](#what-inbox-core-does-on-messenger)).
  An automated reply would therefore silence the bot in every new conversation.
  Disconnect another tool from the Page in that tool itself, and check Business Suite's **Inbox > Automations**.

## 1. Create the Meta app

1. Sign in to [developers.facebook.com](https://developers.facebook.com/) with the Facebook account that administers the Vietnam Hearts Page, and register as a developer if asked.
2. **My Apps > Create App.**
   Give it a name visitors will not see, such as "Vietnam Hearts inbox", and a contact email you read.
3. **Use case:** choose **"Engage with customers on Messenger from Meta"**.
4. **Business portfolio:** connect the app to Vietnam Hearts' business portfolio, making one in Meta Business Suite if there is none (it needs no documents).
   Instagram's setup for new apps ("API setup with Unified login", [instagram.md](instagram.md)) only appears for an app a business portfolio owns.
   Business Verification is a different thing, which App Review needs before the app can be published (step 5).
5. Finish creating the app.
   Its mode starts as **Development**.
6. In **App settings > Basic**, fill in:
   - **App domains:** the chat host, such as `chat.example.org`.
   - **Privacy Policy URL:** the published privacy policy.
   - **User data deletion:** choose "Data deletion instructions URL" and give the address of the policy's deletion section (for example the policy URL ending in `#how-to-ask-us-to-delete-your-data`).
   - **App icon:** the 1024 x 1024 icon.
   - **Category:** the nearest one, such as "Business and pages".
   - **App purpose:** **"Yourself or your own business"**.
   Save.
7. Note three values for step 2, and keep the secret out of chats, email and files in a repository:
   - the **App ID** and the **App Secret** (App settings > Basic; "Show" reveals the secret);
   - the **Graph API version** the app uses (shown at the top of the Graph API Explorer, or under App settings > Advanced, "Upgrade API version").
     A new app starts at the newest version, such as `v27.0`; use that one.
8. Make up a **verify token**: any long random string, for example from `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
   You give it to both Meta and Chatwoot.

Keep your own copy of every Meta value in one private file outside every repository, `~/.config/inbox-core/meta.env`, readable only by you:

```sh
install -d -m 700 ~/.config/inbox-core
touch ~/.config/inbox-core/meta.env && chmod 600 ~/.config/inbox-core/meta.env
"${EDITOR:-vi}" ~/.config/inbox-core/meta.env
```

```sh
FB_APP_ID=<the App ID>
FB_APP_SECRET=<the App Secret>
FB_VERIFY_TOKEN=<the verify token>
FACEBOOK_API_VERSION=v27.0
INSTAGRAM_CONFIGURATION_ID=<from instagram.md, step 1>
```

Those five are all Messenger and Instagram's Unified Login need: no `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET` or `INSTAGRAM_VERIFY_TOKEN` ([instagram.md](instagram.md#2-give-chatwoot-the-settings)).
The file is your copy, for putting the values where they go; on AWS the server reads them from Parameter Store, which is the source of truth, so a value changed there should be changed here too.

## 2. Give Chatwoot the app's settings

Chatwoot v4.20.3 ignores the `FB_*` environment variables once its database exists: it reads its own installation config, which `db:chatwoot_prepare` fills with empty values.
So the seed (`deploy/chatwoot/seed_installation.rb`) writes them there, on every run, from four variables:

| Variable | Value |
|---|---|
| `FB_APP_ID` | the App ID (digits only) |
| `FB_APP_SECRET` | the App Secret |
| `FB_VERIFY_TOKEN` | the verify token you made up |
| `FACEBOOK_API_VERSION` | the Graph API version, such as `v27.0` |

The seed checks them and stops with a message if one is missing or malformed.
`FACEBOOK_API_VERSION` is the version Chatwoot's dashboard loads Meta's JavaScript SDK with for **Continue with Facebook** (step 4); use the app's own version (step 1).
An older stored value, such as `v24.0`, works while Meta still supports it; to change it, change the value (on AWS, the parameter, then `sudo inbox-core-deploy redeploy`), which replaces nothing.
It also keeps Chatwoot's Human Agent setting off (see [The 24-hour rule](#the-24-hour-rule)), and attaches the bot to every Messenger inbox, which matters after step 4.
With `FB_APP_ID` unset the seed leaves whatever Facebook settings Chatwoot already has.

Where the values come from depends on how the stack runs.
They are secrets: they go where the other secrets already go, never into a file in the repository.

**On the AWS deployment** ([aws.md](aws.md)), through Parameter Store.
Create one SecureString parameter per value from `meta.env`, with `put_secret` ([aws.md, step 6](aws.md#6-the-model-keys-in-parameter-store)), which keeps each value off the command line; `aws ssm put-parameter --value "$value"` would put it in the process's arguments:

```sh
set -a; . ~/.config/inbox-core/meta.env; set +a
printf '%s' "$FB_APP_ID"            | put_secret /inbox-core/demo/fb-app-id
printf '%s' "$FB_APP_SECRET"        | put_secret /inbox-core/demo/fb-app-secret
printf '%s' "$FB_VERIFY_TOKEN"      | put_secret /inbox-core/demo/fb-verify-token
printf '%s' "$FACEBOOK_API_VERSION" | put_secret /inbox-core/demo/facebook-api-version
unset FB_APP_ID FB_APP_SECRET FB_VERIFY_TOKEN FACEBOOK_API_VERSION INSTAGRAM_CONFIGURATION_ID
```

`printf` is built into the shell, so the values reach `put_secret` through a pipe, never as arguments of a process.
Without `meta.env`, run `put_secret /inbox-core/demo/fb-app-id` and so on, and type each value at its prompt.

Then name them in `terraform.tfvars`, beside the ones already there, and run `terraform apply`:

```hcl
secret_parameters = {
  OPENROUTER_API_KEY   = "openrouter-api-key"
  DEMO_TUNNEL_TOKEN    = "cloudflare-tunnel-token"
  FB_APP_ID            = "fb-app-id"
  FB_APP_SECRET        = "fb-app-secret"
  FB_VERIFY_TOKEN      = "fb-verify-token"
  FACEBOOK_API_VERSION = "facebook-api-version"
}
```

Changing `secret_parameters` replaces the instance, which loses its Chatwoot data and every setting made on the instance alone ([aws.md, Before a replacement](aws.md#before-a-replacement)).
So, in the same `terraform.tfvars`, put the delivery mode (`DEMO_MODE` in `demo_extra_settings`) and the client's commit (`demo_client`) you use, set `initial_tag` to the current tag, and add `INSTAGRAM_CONFIGURATION_ID` if Instagram is next ([instagram.md](instagram.md#2-give-chatwoot-the-settings)).
Do it before step 4, not after, or the Page will have to be connected again.
Later changes to a value need only the parameter and `sudo inbox-core-deploy redeploy` on the instance.

Then wait for the new instance's first deploy: `sudo inbox-core-deploy status` says `deployed` after 15 to 20 minutes, and until then the chat host answers Cloudflare's error 1033 ([aws.md, Watch the first boot](aws.md#3-watch-the-first-boot)).
Step 3 needs Chatwoot up and holding `FB_VERIFY_TOKEN`, so do not start it before.

**With `demo.sh` on a server of your own**, add the four lines to the settings file (`deploy/demo/.env`, which is gitignored, or the file `DEMO_ENV_FILE` names) and run `./deploy/demo/demo.sh up` (or `./deploy/demo/demo.sh seed` if it is already up).

**With `stack.sh`**, export the four variables in the shell and run `./deploy/chatwoot/stack.sh seed`.

**Check:** in Chatwoot's Super Admin console (`https://<chat host>/super_admin`, Settings > Facebook), the App ID and API version show the new values.
The demo bundle refuses `/super_admin` from the internet; there, this check is step 3's webhook verification instead.

## 3. Point Meta's webhook at Chatwoot

In the app dashboard: **Use cases > "Engage with customers on Messenger from Meta" > Customize > Messenger API Settings**.

1. **Configure webhooks:**
   - **Callback URL:** `https://<chat host>/bot`
   - **Verify token:** the verify token from step 1.
   Click **Verify and save**.
   Meta calls the URL at once; Chatwoot answers, and the dashboard accepts it.
   It fails while the server does not yet hold `FB_VERIFY_TOKEN`: do this only after step 2's settings are in and, on AWS, the deploy says `deployed`.
2. **Webhook fields:** subscribe to `messages`, `message_echoes`, `messaging_postbacks`, `message_deliveries` and `message_reads`.
   `message_echoes` is the one that lets staff replies from Meta Business Suite reach Chatwoot.
   Leave the others unsubscribed.
   If you subscribe to all of them, "Couldn't get sample test data for marketing_message_deliveries" (or `marketing_message_reads`) is harmless: those fields are for marketing messages, which this setup does not send.
3. Leave **"Generate access tokens"** alone: Chatwoot gets the Page's token itself in step 4.

**Check:** the "Test" button beside the `messages` field returns success; that is the real check, whatever other fields report.
If it fails, a firewall rule (Cloudflare, see [Before you start](#before-you-start)) is the usual cause.

Chatwoot v4.20.3 answers Meta's check only when the token is exactly `FB_VERIFY_TOKEN`, so a wrong one fails here.
Meta checks the token only when the callback URL is saved: changing it later does not stop a webhook that was already accepted.
Meta's signature on every message, checked with the App Secret, is what protects the webhook; Chatwoot refuses every event while no App Secret is set.

## 4. Connect the Page in Chatwoot

Chatwoot's **Continue with Facebook** asks for five permissions and runs Meta's JavaScript SDK on the chat host, so prepare the app first:

- **Permissions:** in **Use cases > "Engage with customers on Messenger from Meta" > Customize > Permissions**, add any of `pages_messaging`, `pages_manage_metadata`, `pages_show_list`, `pages_read_engagement` and `business_management` that is missing.
  A new app may lack `pages_read_engagement`, and the dialog then stops with "Invalid Scopes: pages_read_engagement".
  Each stays at Standard Access until App Review approves it (step 5).
- **Facebook Login settings** (**Facebook Login > Settings**): turn **Login with the JavaScript SDK** on, and put `https://<chat host>` in both **Allowed Domains for the JavaScript SDK** and **Valid OAuth Redirect URIs**, then save.
  Without them, Facebook reports that the domain or the URL is not allowed.

Then:

1. Sign in to Chatwoot as an administrator.
2. **Settings > Inboxes > Add Inbox > Messenger > Continue with Facebook.**
   Facebook asks you to sign in and to grant the app access to your Pages: choose the **Vietnam Hearts** Page and allow every permission it asks for.
3. Pick the Page, name the inbox (for example "Vietnam Hearts Messenger") and add yourself as the inbox's agent.
4. **Attach the bot, or it never answers:** a new inbox has no bot until the seed runs again.
   Run `./deploy/demo/demo.sh seed`, `./deploy/chatwoot/stack.sh seed`, or on AWS `sudo inbox-core-deploy redeploy` in a shell on the instance.
   It attaches the bot to every Messenger inbox and prints their ids as `CHATWOOT_MESSENGER_INBOX_IDS`.
   With `HANDOFF_ASSIGNEE_EMAIL` set, it also makes that person a member of every Messenger inbox, since Chatwoot's hand-off rule only assigns a member of the conversation's inbox.
   By hand instead: the inbox's settings > **Bot Configuration** > choose the bot.

**Check:** from your own Facebook account (which has a role on the app), message the Page a question the knowledge base answers.
The question appears in Chatwoot's Messenger inbox and the bot's answer reaches you in Messenger within a minute.
Your account has a role, so this works in Development mode; it does not yet tell you whether the public can reach the bot.

## 5. Business Verification, App Review, then publish

As of 2026-12-14, Meta's App Dashboard enforces this order for the app, Messenger and Instagram together:

1. **Business Verification** of the business portfolio that owns the app.
2. **App Review** of the permissions Chatwoot uses, with screencasts.
3. **Publish**: switch **App Mode** from Development to **Live**.

The dashboard's assistant says App Review is required before the app can be published, and that Business Verification is a mandatory prerequisite for App Review.
Until the app is Live, only people with a role on it reach the bot.

### Business Verification

Business Verification is done in Meta Business Suite (**Settings > Business info > Business verification**).
It needs registration documents in the organisation's legal name (a certificate of incorporation or registration, a business licence, a government-issued tax document, or a business bank statement) and a working HTTPS website; Meta takes up to 14 business days.

An unregistered volunteer initiative such as Vietnam Hearts cannot pass it as itself.
The routes are:

- **Verify under a registered entity that owns the business portfolio**, for example the operator's own registered business, with the app, the Page and the Instagram account in that portfolio.
- **Use a provider whose Meta app is already reviewed**, and connect the Page and the Instagram account to it instead of to this app.
- **Answer Meta channels by hand**, in Meta Business Suite and the Instagram app, while the website chat keeps the bot.

### App Review

The submission wizard has five sections: **Verification**, **App settings**, **Allowed usage**, **Data handling** and **Reviewer instructions**.
**Submit for review** stays disabled until every one is complete.

The submission covers both channels' permissions:

| Permission | Used by | Needs |
|---|---|---|
| `public_profile` | Facebook Login | |
| `business_management` | Chatwoot's Facebook login | |
| `pages_show_list` | Messenger | `business_management` (business portfolio) |
| `pages_read_engagement` | Messenger | `pages_show_list` |
| `pages_manage_metadata` | Messenger | `pages_show_list` |
| `pages_messaging` | Messenger | `business_management` (business portfolio) |
| `instagram_basic` | Instagram | |
| `instagram_manage_messages` | Instagram | `instagram_basic`, `business_management` (business portfolio) |

`business_management` cannot be dropped from the submission.
Chatwoot's **Continue with Facebook** requests it (it is in Chatwoot's `FACEBOOK_PAGE_SCOPES` list), and Meta lists it as a dependency of `pages_messaging`, `pages_show_list` and `instagram_manage_messages` when the Page and the Instagram account belong to a business portfolio.

A permission rejected in an earlier request shows as rejected in the dashboard; it is still part of this submission.
Meta answers within about a week per round, and a first rejection is common, so plan for 2 to 6 weeks from the start of Business Verification.

**The screencasts:**

- One video for Messenger and one for Instagram; every permission in the submission needs a recording of it in use.
- Each starts signed out and shows the whole login, from **Continue with Facebook** (Messenger, step 4) or **Continue** (Instagram, [instagram.md, step 5](instagram.md#5-connect-the-account-in-chatwoot)).
- The app's interface in English.
- 1080p, with no audio; captions explain each step.
- Never show an access token or the App Secret.

### The WhatsApp use case

A use case cannot be removed once it is added to an app ([Meta](https://developers.facebook.com/docs/development/create-an-app/)), so a WhatsApp use case added by mistake stays.
It does not need setting up.
The dashboard's "Review use cases and App Review approvals before publishing" is a reminder, not a blocker.

### Publish

Once App Review approves the permissions, switch **App Mode** from Development to **Live** in the app dashboard (the toggle at the top, or **Publish**).
Meta checks that the privacy policy URL, the data deletion URL, the icon and the category are filled in.

**Superseded on 2026-12-14:** this step used to say to publish without App Review and leave every permission at Standard Access, because Meta's own pages disagreed.
Its Messenger Platform overview says App Review is "not required if you only send and receive messages for your own Facebook Page"; its webhooks page says messages from people with no role on the app need Advanced Access, which needs App Review and Business Verification.
What the dashboard now enforces settles it: no publishing without App Review.

## 6. The one-hour live test

Run it once the app is Live (step 5).
You need a Facebook account with **no role on the app** (not an admin, developer or tester) and **no role on the Page**: a friend's, or a family member's.

Before the test, set the deployment's delivery mode to `auto` if it is in `draft`, so answers go out at once; put it back afterwards if you want drafts.
On the AWS demo that is `sudo inbox-core-deploy set-mode auto` on the instance, and `set-mode draft` afterwards, each a redeploy on the same instance ([aws.md](aws.md#switch-draft-and-auto-or-update-the-knowledge-in-place)).

One Messenger thread is one Chatwoot conversation until someone resolves it; the next message after that starts a new one.
From that account, in Messenger:

1. **A question the knowledge base answers.**
   Expected: the answer arrives within a minute, and the conversation shows in Chatwoot's Messenger inbox with the visitor's name.
2. **A photo with no text.**
   Expected: the client configuration's holding message, and in Chatwoot the conversation is open, labelled `handoff`, and assigned to whoever hand-offs go to (you).
3. **You reply from Chatwoot** to that conversation, then **resolve** it.
   Expected: the visitor gets your reply in Messenger.
4. **The visitor asks another question.**
   Expected: a new conversation in Chatwoot, answered by the bot.
5. **You reply in Meta Business Suite** (or the Facebook app's Page inbox) in that thread, then the visitor asks one more question.
   Expected: your reply shows in Chatwoot's conversation as sent from outside Chatwoot, and the bot does not answer the last question: it is left for you.
   Resolve the conversation when you are done.

Write down for each step what happened and when.

**What the outcome means:**

- **It works** (step 1's message reaches Chatwoot and the answer reaches the visitor): real visitors can use Messenger now.
  Replies must still go out within 24 hours of the visitor's last message (below).
  Keep the app Live.
- **It fails** (messages from your own account still arrive, as in the check after "Connect the Page", but the no-role account's messages never appear in Chatwoot, and Meta's webhook "Test" still succeeds): Meta delivers only messages from people with a role on the app, which is what happens without **Advanced Access**.
  Check that the app is Live and that App Review approved every Messenger permission in step 5; a permission still at Standard Access needs another round of App Review.
- **Nothing arrives, not even from your own account:** the setup is wrong, not the access level.
  Check step 3's webhook test, that the app is subscribed to the Page (Chatwoot does this when the inbox is created in step 4), and Chatwoot's logs.
- **Messages arrive in Chatwoot but the bot never answers:** the bot is not attached to the inbox; run the redeploy or seed of step 4.
- **The visitor gets two replies to each message:** another tool or a Business Suite automation still answers the Page ([Before you start](#before-you-start)).

After that, the demo's smoke test checks the Page on every deploy and every day, without Meta: it posts Chatwoot's `/bot` a message signed with the App Secret as Meta would, from a sender id no Facebook account can have, and checks that the bot answers it in the Page's inbox ([docs/aws.md](aws.md#check-every-channel-on-demand-and-every-day)).
Chatwoot asks Meta nothing about that sender and sends it no reply.
It cannot show that Meta still delivers real messages and accepts the replies: send one by hand after changing the app or the Page.

## The 24-hour rule

Meta accepts a Page's reply only within 24 hours of the person's last message.
After that, the reply fails.
Meta's "Human Agent" feature stretches this to 7 days for replies a person writes, but it needs App Review and Business Verification, so this setup keeps it off.

What that means here:

- The bot's answers and holding messages go out seconds after the visitor writes, well inside the window.
- A reply typed in Chatwoot works within 24 hours; after that, Chatwoot turns its reply box off for the conversation.
- **A held draft approved in the inbox-core tab after 24 hours is refused before anything is sent**, with the message: "Messenger only accepts a reply within 24 hours of the visitor's last message, and that time has passed. Nothing was sent. If the visitor writes again, reply in Chatwoot."
  The draft stays in the tab, so it can be discarded.
  The tab asks Chatwoot, which knows when the visitor's last message arrived, whether a reply may still go out; the website chat has no window and is unchanged.
- So in draft mode, review Messenger drafts the same day, and hand-offs within a day.
- The holding message promises that a person will reply; on Messenger that promise holds for 24 hours, so word it with that in mind (or give another way to reach Vietnam Hearts).

If Human Agent is ever approved and switched on in Chatwoot, the tab's check would let through drafts that Meta then refuses, because drafts are sent with the bot's token, which Chatwoot never tags for Human Agent; that would need a change to inbox-core first.
The seed switches it off again on every run with Messenger settings.

## Hand-offs and adding people

Hand-offs work as on the website chat ([chatwoot.md](chatwoot.md#telling-a-person)): the conversation is opened, labelled and assigned, and Chatwoot notifies the assignee in the dashboard (and by email or push where those are set up).
For now that assignee is you.

To let someone else answer hand-offs, give them their own Chatwoot login; nothing in inbox-core changes:

1. **Settings > Agents > Add Agent**, with their name and email, role **Agent**.
   Chatwoot emails them an invitation to set a password (or, without email set up, set it in Super Admin).
2. **Settings > Inboxes > the Messenger inbox > Collaborators:** add them.
3. They answer in Chatwoot's reply box, which sends as the Page.
   They can also approve drafts in the inbox-core tab, signed in there by their Chatwoot sign-in, or with their own Chatwoot access token (avatar > Profile settings > Access token) where the tab asks for it.
4. To have hand-offs assigned to someone other than you, change the deployment's `HANDOFF_ASSIGNEE_EMAIL` (or `INBOX_CORE_ASSIGNEE_ID`) to them; see [chatwoot.md](chatwoot.md#telling-a-person).

When someone leaves, remove them from the account in **Settings > Agents**.

## What inbox-core does on Messenger

Everything the website chat does, plus three things that only come up on Meta channels, each tested over a stand-in Chatwoot in `tests/chatwoot/test_messenger.py` and against a real Chatwoot v4.20.3 in `tests/e2e/test_5_messenger.py` (with no call to Meta):

- **Staff replies from outside Chatwoot.**
  A reply typed in Meta Business Suite or the Facebook app reaches Chatwoot as an outgoing message with no sender, marked as an echo; Chatwoot skips echoes of what it sent itself.
  inbox-core treats it like a reply typed in Chatwoot: the bot stays silent in that conversation until someone resumes it.
  An echo with no sender and no text is counted under `webhooks_ignored` on `/metrics`, not treated as a person replying (no audit record is written), so a photo-only reply from outside Chatwoot does not silence the bot.
- **Photos, voice notes and stickers with no text** go to a person with the holding message, instead of being dropped as empty.
  A photo that comes with text is answered from the text.
- **The 24-hour window** for approved drafts, above.

Quick replies work as on the website chat; on Messenger, Chatwoot draws a menu as quick-reply buttons and Messenger sends a tap back as the button's words, so a tap is a message that is only a button's words ([quick-replies.md](quick-replies.md)).
A quick reply's menu and its fixed answer go out in `draft` mode too.
Turn Business Suite's automatic answers off for the Page and write them as buttons, or one message is answered twice.

The bot reads which kind of inbox a conversation is in from Chatwoot, so the same code serves any Page, and Instagram ([instagram.md](instagram.md)), which Chatwoot also gives a reply window, gets the same refusal with its own name.

## Limits to know

- **Meta keeps its own copy.**
  Deleting a conversation in Chatwoot, by hand or by the retention job, does not delete it from Messenger; the visitor and the Page still see it there.
- **Downtime.**
  If Chatwoot does not answer Meta's webhook for about an hour, Meta may unsubscribe the app, and messages stop until the webhook is saved again (step 3).
- **Long answers.**
  Messenger takes at most 2,000 characters per message.
  inbox-core sends a longer answer in parts, cut at a paragraph, line, sentence or word, each after Chatwoot reports that Meta took the one before, so they arrive in order; if Meta refuses a part, the rest are not sent and a staff note says the answer was cut short ([instagram.md](instagram.md#what-inbox-core-does-on-instagram)).
  Short knowledge entries still read better than an answer in several messages.
- **Saying it is a bot.**
  On Messenger the bot's answers appear as the Page itself.
  Meta asks for automated chat to say so where the law requires it, and recommends it everywhere; put it in the client configuration's wording if it applies.
- **Chatwoot's echo handling** and settings loading are what this relies on; re-check both when the pinned Chatwoot version changes.
