# Instagram direct messages

This is how to put inbox-core on an Instagram professional account's direct messages, written for the Vietnam Hearts account.
Chatwoot (v4.20.3, the version the stack pins) does the talking to Meta through its Instagram inbox: it receives the account's direct messages, sends the replies, and hands each message to the inbox-core bot exactly as it does for the website chat and Messenger.
inbox-core needs no Meta credentials of its own.

It uses the same Meta app as [Messenger](messenger.md), with Instagram's use case added, so the two can be set up and live-tested together.
Where a step is the same as Messenger's, this guide says so and points there.

Meta offers two ways for an app to connect an Instagram account, and Chatwoot supports both:

- **Unified Login** ("Instagram API with Unified Login", built on Facebook Login for Business): the only way for a Meta app made since Meta closed Instagram Login to new apps.
  Its tab is **API setup with Unified login**, and its configurations are labelled like "Instagram API (Unified Login) - Instagram Login Compatible".
  It uses the Meta app's own ID and secret, the same ones Messenger uses.
  A new app shows no Instagram app ID or Instagram app secret anywhere; you do not need them.
  This guide follows it: Vietnam Hearts' app is one of these.
- **Instagram Login** ("Instagram API with Instagram Login", or Instagram Business Login): an older app may still show **API setup with Instagram login**, with its own Instagram app ID and Instagram app secret.
  Meta says existing integrations keep working, with no end date yet.
  If that is the tab you see, follow [Instagram Login, for an app that still has it](#instagram-login-for-an-app-that-still-has-it) for steps 1 to 5, and the rest of this guide as written.

The steps are in order, and each says what to check before going on:

1. [Before you start](#before-you-start)
2. [Set up Unified Login in the Meta app](#1-set-up-unified-login-in-the-meta-app)
3. [Give Chatwoot the settings](#2-give-chatwoot-the-settings)
4. [Point Instagram's webhook at Chatwoot](#3-point-instagrams-webhook-at-chatwoot)
5. [Publish the app after App Review](#4-publish-the-app-after-app-review)
6. [Connect the account in Chatwoot](#5-connect-the-account-in-chatwoot)
7. [The one-hour live test](#6-the-one-hour-live-test)
8. [Hand-offs and adding people](#hand-offs-and-adding-people)

Meta changes its dashboard often.
Where a label below does not match what you see, look for the nearest equivalent; the settings themselves (Meta app ID, secret, configuration ID, webhook URL, verify token, redirect URL, permissions) do not change.

## Before you start

- **Messenger's prerequisites**, which Instagram shares: the right Chatwoot (Vietnam Hearts' own configuration, not the public demo), a public HTTPS address for Chatwoot with a real certificate, a published privacy policy with a deletion section, and a 1024 x 1024 app icon.
  See [messenger.md, Before you start](messenger.md#before-you-start).
  The privacy policy must cover Instagram too: [privacy-policy-draft.md](privacy-policy-draft.md) does.
- **Chatwoot's own address set to that public address.**
  Chatwoot builds the address Meta sends the owner back to after signing in (`https://<chat host>/instagram/callback`) from its `FRONTEND_URL`.
  The demo bundle sets it from its chat origin and `stack.sh` from `CHATWOOT_PORT`; on any other setup, check it, or Meta refuses the sign-in with an invalid `redirect_uri`.
- **A Chatwoot with encryption keys.**
  Chatwoot keeps the sign-in it is finishing encrypted, and refuses to start one without its Active Record encryption keys.
  `demo.sh up` and `stack.sh up` generate them once, keep them with the other generated secrets (`.local/secrets.env` and `.local/chatwoot.env`), and never replace them: once Chatwoot has encrypted a token with them, other keys cannot read it.
  On AWS they are made on the instance the same way.
  The seed refuses to turn on Unified Login without them.
- **A business portfolio that owns the Meta app**, with the Vietnam Hearts Instagram account in it.
  Meta shows the **API setup with Unified login** tab only for an app a business portfolio owns, so if you see the tab, the app has one.
  When you connect the account (step 5), you choose that portfolio and the Instagram account in it.
  A business portfolio is made in Meta Business Suite and needs no documents; it is not Business Verification.
- **A professional Instagram account of the Business type** for Vietnam Hearts.
  In the Instagram app: **Settings > Account type and tools > Switch to professional account**, and choose **Business**.
  A personal account cannot be connected, and Unified Login cannot switch it during sign-in; Vietnam Hearts' setup was done with a Business account, not a Creator one.
  The account does not need to be linked to a Facebook Page.
- **The account's message settings.**
  In the Instagram app: **Settings > Messages and story replies > Message controls** (or **Connected tools**, depending on the app version): turn on **Allow access to messages** if it is offered.
  Meta's Instagram messaging documentation does not mention it, but on accounts that show it, third-party tools receive no messages while it is off.
- **Every other automation on the account turned off**: in the Instagram app (**Settings > Business tools and controls**, or **Creator tools and controls**) and in Meta Business Suite (**Inbox > Automations**), turn off instant replies, away messages, frequently asked questions and saved-reply automations for Instagram, and disconnect any other tool, such as ManyChat, from the account.
  Meta delivers each message to every connected tool, so with another one still on, visitors get two replies to every message.
  As on Messenger, Meta reports what the account sends as an "echo", and inbox-core treats an echo it did not send as a person replying, which silences the bot in that conversation (see [What inbox-core does on Instagram](#what-inbox-core-does-on-instagram)).
  An automated reply would therefore silence the bot in every new conversation.
- **The Instagram account's password**, for step 5: Meta's sign-in can go through Facebook or Instagram, and signing in with Instagram happens in the browser, not the Instagram app.

## 1. Set up Unified Login in the Meta app

Use the Meta app made for Messenger ([messenger.md, step 1](messenger.md#1-create-the-meta-app)); its App settings > Basic (privacy policy, data deletion address, icon, category, app domains) serve Instagram too.
If there is no app yet, do that step first.

1. In the app dashboard, **Use cases > Add use case**, and choose **"Manage messaging & content on Instagram"** (skip this if it is already there).
2. Open it (**Customize**) and choose **API setup with Unified login** in its left menu.
   Do not use "API setup with Facebook login": that is Chatwoot's older Instagram-through-a-Page way in, which this setup does not use.
   (The knowledge sync's Instagram token, in [knowledge-sync.md](knowledge-sync.md#making-the-instagram-token), uses Facebook Login on purpose, for reading posts; it is separate from this and stays as it is.)
3. **Configure your app.**
   An existing configuration labelled **Instagram Login Compatible** can be used, such as "Instagram API (Unified Login)"; otherwise choose **Create new configuration**.
   - Open the configuration's preview and choose **Edit permissions**: keep `instagram_basic` and `instagram_manage_messages`, the two Chatwoot needs, and remove the others Meta adds by default (`instagram_manage_comments`, `instagram_content_publish`, `ads_management`, `ads_read`).
     Meta's configuration also asks for an ad account, which can be skipped at sign-in.
   - The preview shows the access token's type and expiry.
     Choose a token that does not expire if it is offered: Chatwoot does not renew a Unified Login token, and asks for the account to be connected again when it expires.
   - Choose **Use this configuration**.
   - Note the **Configuration ID** it shows (digits only), for step 2.
     It identifies the configuration and is not a secret.
4. Under **Redirect URL**, enter `https://<chat host>/instagram/callback`, and **Save**.
   Leave the **Login URL** Meta shows alone: Chatwoot builds its own from the configuration ID.
5. **Generate access tokens > Add account**: invite the Vietnam Hearts Instagram account as an **Instagram Tester**.
   Then accept the invitation from that account, on the web: **instagram.com > Settings > Website permissions > Apps and websites > Tester Invites**.
   Do not generate a token here; Chatwoot gets its own in step 5.
   If the invitation fails with "Unable to add a user with a role on the app's owning business. ... go to Business Manager and assign assets and access", the account already belongs to the business portfolio that owns the app: skip the tester invitation.
   Instead, in Meta Business Suite's **Settings** (Business settings), open **Accounts > Instagram accounts**, choose the Vietnam Hearts account, and under its connected assets add the Meta app; check also that you are assigned to the account with full control.
6. Note the Meta app's **App ID** and **App secret** (**App settings > Basic**).
   These are the ones Messenger uses (`FB_APP_ID`, `FB_APP_SECRET`); Unified Login uses them too, not an Instagram app ID and secret.
   Keep the secret out of chats, email and files in a repository.
7. The webhook's verify token: Messenger's (`FB_VERIFY_TOKEN`) serves unless you make up another for Instagram, for example with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
   Messenger's is simpler: on AWS a separate one needs its own parameter and a replacement (step 2).
8. Add `INSTAGRAM_CONFIGURATION_ID` to your private `meta.env` ([messenger.md, step 1](messenger.md#1-create-the-meta-app)); under Unified Login it holds no `INSTAGRAM_APP_ID`, `INSTAGRAM_APP_SECRET` or `INSTAGRAM_VERIFY_TOKEN`.

The Graph API version needs no choice here: Chatwoot calls Meta with v22.0 unless `INSTAGRAM_API_VERSION` says otherwise.

**Check:** the configuration preview lists only `instagram_basic` and `instagram_manage_messages`, and the Redirect URL is saved.

## 2. Give Chatwoot the settings

Chatwoot v4.20.3 reads Instagram's settings from its installation config, like Messenger's, so the seed (`deploy/chatwoot/seed_installation.rb`) writes them there, on every run, from these variables:

| Variable | Value |
|---|---|
| `INSTAGRAM_CONFIGURATION_ID` | the Configuration ID from step 1 (digits only); setting it turns Unified Login on |
| `FB_APP_ID`, `FB_APP_SECRET` | the Meta app's ID and secret, as for Messenger ([messenger.md, step 2](messenger.md#2-give-chatwoot-the-apps-settings)) |
| `INSTAGRAM_VERIFY_TOKEN` | optional: the verify token for Instagram's webhook; Messenger's `FB_VERIFY_TOKEN` without it |
| `INSTAGRAM_UNIFIED_APP_ID`, `INSTAGRAM_UNIFIED_APP_SECRET` | optional: another Meta app's ID and secret, only if Instagram is on a different app from Messenger |
| `INSTAGRAM_API_VERSION` | optional: the Graph API version, such as `v24.0`; Chatwoot uses `v22.0` without it |

The seed sets Chatwoot's Instagram login method to Unified Login, checks the values, and stops with a message, before changing anything, if one is missing or malformed or if Chatwoot has no encryption keys.
It also keeps Chatwoot's Instagram Human Agent setting off (see [The 24-hour rule](#the-24-hour-rule)), attaches the bot to every Instagram inbox, and prints their ids as `CHATWOOT_INSTAGRAM_INBOX_IDS`.
With `INSTAGRAM_CONFIGURATION_ID` set, any `INSTAGRAM_APP_ID` is left unused.
With neither set, the seed leaves whatever Instagram settings Chatwoot already has.

**On the AWS deployment** ([aws.md](aws.md)), with Messenger's parameters already there, nothing new goes into Parameter Store: the Meta app's ID, secret and verify token are Messenger's.
The configuration ID is a host setting; on a running instance it goes into `/etc/inbox-core/demo.settings` followed by `sudo inbox-core-deploy redeploy`, which replaces nothing ([aws.md, Settings and secrets](aws.md#settings-and-secrets)).
The release must be a tag with Chatwoot v4.20.3 or later: an earlier one ignores the configuration ID.
Like `set-mode`, that line lives on this instance only: carry it into `demo_extra_settings` at the next replacement ([aws.md, Before a replacement](aws.md#before-a-replacement)), or the new instance has no Instagram.
If Messenger's parameters are not there yet, add them as [messenger.md, step 2](messenger.md#2-give-chatwoot-the-apps-settings) says, and put `INSTAGRAM_CONFIGURATION_ID` into `demo_extra_settings` in the same `terraform apply`, since that apply replaces the instance anyway.
A separate Instagram verify token needs its own parameter, named `INSTAGRAM_VERIFY_TOKEN` in `secret_parameters`, which also replaces the instance; Messenger's token avoids that.

**With `demo.sh` on a server of your own**, add the lines to the settings file (`deploy/demo/.env`, which is gitignored, or the file `DEMO_ENV_FILE` names; [.env.example](../deploy/demo/.env.example) lists them) and run `./deploy/demo/demo.sh up` (or `./deploy/demo/demo.sh seed` if it is already up).

**With `stack.sh`**, export the variables in the shell and run `./deploy/chatwoot/stack.sh seed`.

**Check:** in Chatwoot's Super Admin console (`https://<chat host>/super_admin`, Settings > Instagram), the login method is Unified Login and the configuration ID shows.
The demo bundle refuses `/super_admin` from the internet; there, this check is step 3's webhook verification and step 5's sign-in instead.

## 3. Point Instagram's webhook at Chatwoot

In the app dashboard: **Use cases > "Manage messaging & content on Instagram" > Customize > API setup with Unified login > Configure webhooks**.

1. **Callback URL:** `https://<chat host>/webhooks/instagram` (not `/bot`, which is Messenger's).
2. **Verify token:** the one the seed gave Chatwoot: `INSTAGRAM_VERIFY_TOKEN` if you set it, else Messenger's `FB_VERIFY_TOKEN`.
   On AWS, an instance without an `INSTAGRAM_VERIFY_TOKEN` parameter in `secret_parameters` uses `FB_VERIFY_TOKEN`, the value in `meta.env`.
   Click **Verify and save**.
   Meta calls the URL at once; Chatwoot answers with Meta's challenge only when the token matches, and the dashboard accepts it.
   It fails until step 2's redeploy is done and Chatwoot holds the configuration ID.
3. **Webhook fields:** subscribe to `messages`, `messaging_seen` and `message_reactions`.
   `messages` carries both visitors' messages and the echoes of what the account sends, which is how staff replies from the Instagram app reach Chatwoot.

Chatwoot subscribes the account itself to these fields when it is connected in step 5.

**Check:** the dashboard accepted the callback URL.
Chatwoot v4.20.3 checks the verify token, so a wrong one fails here.
Meta's signature on every event, checked with the Meta app secret, is what Chatwoot uses to accept or refuse each message.

## 4. Publish the app after App Review

Instagram is published with Messenger, through the same route: Business Verification, then App Review with screencasts, then publish ([messenger.md, step 5](messenger.md#5-business-verification-app-review-then-publish)).
As of 2026-12-14, Meta's App Dashboard will not publish the app until App Review approves it, and will not start App Review until Business Verification is done.
If the app is already Live for Messenger with the Instagram permissions approved, there is nothing to do.

The submission includes `instagram_basic` and `instagram_manage_messages` (the second needs the first), with `business_management`, which Meta lists as a dependency of `instagram_manage_messages` when the Instagram account belongs to a business portfolio.
The Instagram screencast records step 5's login from signed out, so connect the account in Chatwoot while the app is still in Development, and record it then.
Meta's Instagram webhook documentation says an app must be **Live** to receive notifications, and Chatwoot's guide says the same, so the check at the end of step 5 may only pass once the app is published.

### What Standard and Advanced Access mean here

Meta grants each permission at one of two levels:

- **Standard Access** is the default.
  Meta's Unified Login permissions page says it "lets you test with people who have a role on your app", and its Instagram platform overview that "if your app only serves your Instagram professional account or an account you manage, Standard Access is all your app needs".
- **Advanced Access** is for connecting "clients who don't have a role on your app", in Meta's words: Instagram professional accounts the developer does not own or manage; it requires App Review and Business Verification.

The "people with roles" here are the app's users: the account owners who connect their account (Vietnam Hearts, an Instagram Tester), not the visitors who write to the account.

**Superseded on 2026-12-14:** this step used to say to publish without App Review and leave both permissions at Standard Access, because Meta's pages disagreed.
Most say Standard Access is enough for one organisation's own app serving its own account, but Meta's Instagram webhook setup page lists Business Verification as "Required for production access" for every setup.
What the dashboard now enforces settles it: no publishing without App Review, and no App Review without Business Verification.

### Business Verification

Business Verification needs registration documents in the organisation's legal name (a certificate of incorporation or registration, a business licence, a government tax document or a business bank statement).
An unregistered volunteer initiative such as Vietnam Hearts cannot pass it as itself.
The routes are to verify under a registered entity that owns the business portfolio (such as the operator's own registered business), to use a provider whose Meta app is already reviewed, or to answer Instagram by hand in the Instagram app.
See [messenger.md, step 5](messenger.md#business-verification) for the details; they are the same for both channels.

## 5. Connect the account in Chatwoot

1. Sign in to Chatwoot as an administrator.
2. **Settings > Inboxes > Add Inbox > Instagram > Continue.**
   Chatwoot opens Meta's Facebook Login for Business dialog for the configuration.
   - If you are signed in to Facebook in that browser, Meta may carry on as that Facebook account; that works if it can reach the Vietnam Hearts business portfolio.
     To sign in as the Instagram account instead, choose **Add another account** (or log out of Facebook first) and sign in with Instagram's username and password.
   - Choose the **business portfolio** and the **Vietnam Hearts** Instagram account, skip the ad account, and approve the permissions it asks for (`instagram_basic`, `instagram_manage_messages`).
   Meta sends you back to Chatwoot, which shows the Instagram accounts you shared: choose **Vietnam Hearts**.
   Chatwoot subscribes the account to the app's webhooks and creates the inbox.
   - "Configure the Active Record encryption keys before enabling Instagram Unified Login" means Chatwoot has no encryption keys: run `up` again with a tag that has them ([Before you start](#before-you-start)).
   - An invalid `redirect_uri`: check the Redirect URL in step 1 and Chatwoot's `FRONTEND_URL`.
   - No account to choose: the account is not in the business portfolio you chose, or is not a professional account, or it is neither an accepted Instagram Tester nor assigned to the app in Business settings (step 1).
   - Chatwoot keeps the accounts to choose from for ten minutes; after that, start again from **Continue**.
3. Name the inbox (for example "Vietnam Hearts Instagram") and add yourself as the inbox's agent.
4. **Attach the bot, or it never answers:** a new inbox has no bot until the seed runs again.
   Run `./deploy/demo/demo.sh seed`, `./deploy/chatwoot/stack.sh seed`, or on AWS `sudo inbox-core-deploy redeploy` in a shell on the instance.
   It attaches the bot to every Instagram inbox and prints their ids as `CHATWOOT_INSTAGRAM_INBOX_IDS`.
   With `HANDOFF_ASSIGNEE_EMAIL` set, it also makes that person a member of every Instagram inbox, since Chatwoot's hand-off rule only assigns a member of the conversation's inbox.
   By hand instead: the inbox's settings > **Bot Configuration** > choose the bot.

If Chatwoot later shows that the inbox needs to be connected again (for example when its token expires, or the account's access to the app is removed), do it from the inbox's settings.

**Check:** from your own Instagram account, if it has a role on the app (an Instagram Tester), send the Vietnam Hearts account a direct message with a question the knowledge base answers, and when the answer arrives, a second question.
Both appear in Chatwoot's Instagram inbox under your Instagram name and both answers reach you in Instagram within a minute (in draft mode, drafts wait in the inbox-core tab instead).
This tells you the setup works; it does not yet tell you whether the public can reach the bot.

## 6. The one-hour live test

Run it once the app is Live (step 4).
You need an Instagram account with **no role on the app** (not an admin, developer or Instagram Tester) and **no role on the Vietnam Hearts account**: a friend's, or a family member's.
It can be the same person who does Messenger's live test, in the same hour.

Before the test, set the deployment's delivery mode to `auto` if it is in `draft`, so answers go out at once; put it back afterwards if you want drafts.

One Instagram thread is one Chatwoot conversation until someone resolves it; the next message after that starts a new one.
From that account, in Instagram's direct messages to the Vietnam Hearts account:

1. **A question the knowledge base answers, then, once the answer is there, a second one.**
   Expected: both answers arrive within a minute each, and the conversation shows in Chatwoot's Instagram inbox with the visitor's Instagram name.
   A first message from someone the account does not follow may land in the account's **Message requests**; that does not stop it reaching Chatwoot.
   If the first is answered and the second is not, with the conversation showing the bot's own answer as sent from outside Chatwoot, Chatwoot did not recognise Meta's echo of the answer (see [What inbox-core does on Instagram](#what-inbox-core-does-on-instagram)): stop the test and report it.
2. **A long question in Vietnamese** whose answer is long (a knowledge entry of a few paragraphs).
   Expected: the answer arrives in two or more messages, in order, with no words missing (see [What inbox-core does on Instagram](#what-inbox-core-does-on-instagram)).
3. **A photo with no text.**
   Expected: the client configuration's holding message, and in Chatwoot the conversation is open, labelled `handoff`, and assigned to whoever hand-offs go to (you).
4. **You reply from Chatwoot** to that conversation, then **resolve** it.
   Expected: the visitor gets your reply in Instagram.
5. **The visitor mentions the Vietnam Hearts account in a story.**
   Expected: the story mention appears in Chatwoot and gets the holding message, not an answer: it is not a question.
6. **You reply in the Instagram app** (or Meta Business Suite's inbox) in that thread, then the visitor asks one more question.
   Expected: your reply shows in Chatwoot's conversation as sent from outside Chatwoot, and the bot does not answer the last question: it is left for you.
   Resolve the conversation when you are done.

Write down for each step what happened and when.

**What the outcome means:**

- **It works** (step 1's message reaches Chatwoot and the answer reaches the visitor): real visitors can use Instagram direct messages now.
  Replies must still go out within 24 hours of the visitor's last message (below).
  Keep the app Live.
- **It fails** (messages from your own tester account still arrive, but the no-role account's messages never appear in Chatwoot, while the webhook is still accepted in step 3): Meta delivers only messages for app users with a role, which is what happens without **Advanced Access**.
  Check that the app is Live and that App Review approved `instagram_basic` and `instagram_manage_messages` (step 4).
- **Nothing arrives, not even from your own account:** the setup is wrong, not the access level.
  Check the account's **Allow access to messages** setting ([Before you start](#before-you-start)), step 3's webhook, that the app is Live (step 4), and Chatwoot's logs.
- **Messages arrive in Chatwoot but the bot never answers:** the bot is not attached to the inbox; run the redeploy or seed of step 5.
- **The visitor gets two replies to each message:** another tool or an Instagram automation still answers the account ([Before you start](#before-you-start)).

What only this test can show, and the end-to-end suite cannot: that Meta delivers messages from people with no role on the app; that Meta's real webhook bodies match the recorded ones the suite uses; the real sign-in and token exchange; and that Meta accepts the replies.

After that, the demo's smoke test checks the account on every deploy and every day, without Meta: it posts Chatwoot's `/webhooks/instagram` a message signed with the app secret as Meta would, from a sender id no Instagram account can have, and checks that the bot answers it in the account's inbox ([docs/aws.md](aws.md#check-every-channel-on-demand-and-every-day)).
Chatwoot asks Meta nothing about that sender and sends it no reply, so it shows nothing about Meta's side either.

## The 24-hour rule

Instagram, like Messenger, accepts a reply only within 24 hours of the person's last message.
Meta's Human Agent feature stretches this to 7 days for replies a person writes, but it needs Advanced Access, so this setup keeps Chatwoot's Instagram Human Agent setting off; the seed switches it off again on every run with Instagram settings.

Everything in [messenger.md, The 24-hour rule](messenger.md#the-24-hour-rule) holds for Instagram too.
In particular, a held draft approved in the inbox-core tab after 24 hours is refused before anything is sent, with the message: "Instagram only accepts a reply within 24 hours of the visitor's last message, and that time has passed. Nothing was sent. If the visitor writes again, reply in Chatwoot."
So in draft mode, review Instagram drafts the same day, and hand-offs within a day.

## Hand-offs and adding people

Hand-offs work as on Messenger and the website chat ([chatwoot.md](chatwoot.md#telling-a-person)): the conversation is opened, labelled `handoff` and assigned, and Chatwoot notifies the assignee.
Adding people works as in [messenger.md](messenger.md#hand-offs-and-adding-people), with the Instagram inbox in place of the Messenger inbox: add them as an agent, then as a collaborator on the Instagram inbox.
Their replies in Chatwoot go out as the Vietnam Hearts Instagram account.

## What inbox-core does on Instagram

Everything it does on Messenger ([messenger.md](messenger.md#what-inbox-core-does-on-messenger)), and four things that matter most on Instagram:

- **Staff replies from outside Chatwoot.**
  A reply typed in the Instagram app or Meta Business Suite reaches Chatwoot as Meta's echo, recorded as an outgoing message with no sender; Chatwoot recognises the echoes of what it sent itself by Meta's message id.
  inbox-core treats the reply like one typed in Chatwoot: the bot stays silent in that conversation until someone resumes it.
  An echo with no sender and no text (a story reply, a shared reel or a photo sent from outside Chatwoot) is counted under `webhooks_ignored` on `/metrics` instead (no audit record is written), and the bot keeps answering.
  So a photo-only reply sent from the Instagram app does not silence the bot; a reply with words does.
  Under Unified Login, Meta's send API names a message `new_ig_dm_item:...` and its echo of the same message `ig_dm_item:...`; Chatwoot treats the two as one message from v4.20.0, which is why the stack needs that version and not only for the sign-in.
  That match rests on the format Meta was seen to use, not on a documented conversion, so if Meta changes it, the bot's own answers start reading as a person replying and the bot goes quiet after its first answer in each conversation; the second question in step 1 of [the live test](#6-the-one-hour-live-test) shows it.
- **Story mentions and shared posts are not questions.**
  When a visitor mentions the account in their story, or shares a post or a story in a message, Chatwoot stores text it wrote itself ("<name> mentioned you in the story", "Shared post"), not the visitor's words.
  inbox-core reads that as an attachment with no text: it goes to a person with the holding message, as a photo does.
  A reply to one of the account's stories keeps the visitor's own words and is answered.
- **Messages Meta does not pass on.**
  A message of a kind Meta does not deliver to apps arrives with no text and no attachment; inbox-core sends it to a person instead of dropping it as empty, so they can look at it in the Instagram app.
- **Long answers.**
  Instagram takes at most 1,000 bytes of text per message, which is about 1,000 characters of English but often 600 to 700 of Vietnamese, since accented letters take two or three bytes each.
  A longer answer goes out in parts, cut at a paragraph, line, sentence or word, each sent only after Chatwoot reports that Meta took the one before, so they arrive in order.
  If Meta refuses a part, the rest are not sent, and a staff note in the conversation says the answer was cut short.

Each is tested over a stand-in Chatwoot in `tests/chatwoot/test_instagram.py` and `tests/chatwoot/test_meta.py`, and against a real Chatwoot v4.20.3 in `tests/e2e/test_7_instagram.py` (Instagram Login) and `tests/e2e/test_8_instagram_unified.py` (Unified Login).
The end-to-end tests send Chatwoot's own `/webhooks/instagram` endpoint signed webhook bodies in Meta's format, recorded in `tests/e2e/fixtures/instagram`, and replace only Meta's side: every call Chatwoot makes to Meta gets a recorded answer, and no call leaves the machine.
They cover the seed's settings, defaults and refusals, the webhook's verify token and signature check, the "Continue" sign-in address, Unified Login's return to Chatwoot, account choice and webhook subscription, answers through `graph.facebook.com` with the echo of each recognised, a question answered in parts after approval, a reply typed in the Instagram app, a photo, a story mention, and a draft refused after 24 hours.
What it cannot cover is in [the live test](#6-the-one-hour-live-test).

Quick replies differ from Messenger's: Instagram draws no buttons, so a menu goes out as numbered lines, and a message that is only one of those numbers is a tap on that button ([quick-replies.md](quick-replies.md#what-each-channel-draws)).
A quick reply's menu and its fixed answer go out in `draft` mode too.

## Limits to know

- **Meta keeps its own copy.**
  Deleting a conversation in Chatwoot, by hand or by the retention job, does not delete it from Instagram; the visitor and the account still see it there.
- **Downtime.**
  If Chatwoot does not answer Meta's webhook for a long time, Meta may stop sending events, and messages stop until the webhook is saved again (step 3).
- **Comments are not covered.**
  Only direct messages reach the bot; comments on posts are not answered.
- **Saying it is a bot.**
  The bot's answers appear as the Vietnam Hearts account itself.
  Meta asks for automated chat to say so where the law requires it, and recommends it everywhere; put it in the client configuration's wording if it applies.
- **Chatwoot's Instagram handling** (echoes, story mentions, the settings it reads) is what this relies on; re-check it, and re-run `tests/e2e/test_7_instagram.py` and `tests/e2e/test_8_instagram_unified.py`, when the pinned Chatwoot version changes.

## Instagram Login, for an app that still has it

A Meta app made before Meta closed Instagram Login to new apps may still show **API setup with Instagram login** in its Instagram use case.
Chatwoot supports it as before; only steps 1, 2, 3, 4 and 5 differ.

**Step 1.**
In the Instagram use case, choose **API setup with Instagram login**.

1. **Permissions:** add `instagram_business_basic` and `instagram_business_manage_messages`, the two Chatwoot asks for.
2. **Add the Instagram account as a tester** while the app is in Development mode: **App roles > Roles > Add People**, choose the role **Instagram Tester**, and enter the Vietnam Hearts Instagram username.
   Then accept the invitation from the Instagram account: on the web, **instagram.com > Settings > Apps and websites > Tester invites**.
   Chatwoot's connection fails with "Failed to exchange token" when this is missing.
3. Under **Set up Instagram business login > Business login settings**, note the **Instagram app ID** and the **Instagram app secret**.
   These are **not** the Meta App ID and App Secret at the top of the dashboard: Instagram Login has its own pair.
4. In the same **Business login settings**, add the **OAuth redirect URI** `https://<chat host>/instagram/callback`, and save.
5. Make up a verify token for Instagram's webhook, as for Messenger.

**Step 2.**
Leave `INSTAGRAM_CONFIGURATION_ID` unset, which would choose Unified Login, and set instead:

| Variable | Value |
|---|---|
| `INSTAGRAM_APP_ID` | the Instagram app ID (digits only) |
| `INSTAGRAM_APP_SECRET` | the Instagram app secret |
| `INSTAGRAM_VERIFY_TOKEN` | the Instagram verify token you made up |
| `INSTAGRAM_API_VERSION` | optional, as above |

They are secrets: on AWS, create one SecureString parameter per value with `put_secret` ([aws.md, step 6](aws.md#6-the-model-keys-in-parameter-store)), typing each at its prompt, and name them in `terraform.tfvars` beside Messenger's, in the same `terraform apply` (changing `secret_parameters` replaces the instance, [aws.md](aws.md#settings-and-secrets)):

```sh
for name in instagram-app-id instagram-app-secret instagram-verify-token; do
  put_secret "/inbox-core/demo/${name}"
done
```

```hcl
secret_parameters = {
  # ... Messenger's four, then:
  INSTAGRAM_APP_ID       = "instagram-app-id"
  INSTAGRAM_APP_SECRET   = "instagram-app-secret"
  INSTAGRAM_VERIFY_TOKEN = "instagram-verify-token"
}
```

**Step 3.**
The webhook is set up under **API setup with Instagram login > Configure webhooks**, with the same callback URL, fields and check; Meta signs events with the Instagram app secret.

**Step 4.**
The App Review submission includes `instagram_business_basic` and `instagram_business_manage_messages` in place of `instagram_basic` and `instagram_manage_messages`.

**Step 5.**
**Add Inbox > Instagram > Continue with Instagram** asks you to sign in to Instagram itself: sign in as the Vietnam Hearts account and allow both permissions.
If Instagram reports an invalid `redirect_uri`, check the OAuth redirect URI and Chatwoot's `FRONTEND_URL`; "Failed to exchange token" means the account is not an accepted Instagram Tester.
