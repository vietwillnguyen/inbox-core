# Instagram direct messages

This is how to put inbox-core on an Instagram professional account's direct messages, written for the Vietnam Hearts account.
Chatwoot (v4.19.1, the version the stack pins) does the talking to Meta through its Instagram inbox ("Instagram Business Login"): it receives the account's direct messages, sends the replies, and hands each message to the inbox-core bot exactly as it does for the website chat and Messenger.
inbox-core needs no Meta credentials of its own.

It uses the same Meta app as [Messenger](messenger.md), with Instagram's use case added, so the two can be set up and live-tested together.
Where a step is the same as Messenger's, this guide says so and points there.

The steps are in order, and each says what to check before going on:

1. [Before you start](#before-you-start)
2. [Add Instagram to the Meta app](#1-add-instagram-to-the-meta-app)
3. [Give Chatwoot the Instagram app's settings](#2-give-chatwoot-the-instagram-apps-settings)
4. [Point Instagram's webhook at Chatwoot](#3-point-instagrams-webhook-at-chatwoot)
5. [Publish the app without Advanced Access](#4-publish-the-app-without-advanced-access)
6. [Connect the account in Chatwoot](#5-connect-the-account-in-chatwoot)
7. [The one-hour live test](#6-the-one-hour-live-test)
8. [Hand-offs and adding people](#hand-offs-and-adding-people)

Meta changes its dashboard often.
Where a label below does not match what you see, look for the nearest equivalent; the settings themselves (Instagram app ID, secret, webhook URL, verify token, redirect URL, permissions) do not change.

## Before you start

- **Messenger's prerequisites**, which Instagram shares: the right Chatwoot (Vietnam Hearts' own configuration, not the public demo), a public HTTPS address for Chatwoot with a real certificate, a published privacy policy with a deletion section, and a 1024 x 1024 app icon.
  See [messenger.md, Before you start](messenger.md#before-you-start).
  The privacy policy must cover Instagram too: [privacy-policy-draft.md](privacy-policy-draft.md) does.
- **Chatwoot's own address set to that public address.**
  Chatwoot builds the address Instagram sends the owner back to after signing in (`https://<chat host>/instagram/callback`) from its `FRONTEND_URL`.
  The demo bundle sets it from its chat origin and `stack.sh` from `CHATWOOT_PORT`; on any other setup, check it, or Instagram refuses the sign-in with an invalid `redirect_uri`.
- **A professional Instagram account** (Business or Creator) for Vietnam Hearts.
  In the Instagram app: **Settings > Account type and tools > Switch to professional account**.
  A personal account cannot be connected.
  Instagram Business Login does not need the account linked to a Facebook Page.
- **The account's message settings.**
  In the Instagram app: **Settings > Messages and story replies > Message controls** (or **Connected tools**, depending on the app version): turn on **Allow access to messages** if it is offered.
  Meta's Instagram messaging documentation does not mention it, but on accounts that show it, third-party tools receive no messages while it is off.
- **Instagram's own automated replies turned off**: in the Instagram app (**Settings > Business tools and controls**, or **Creator tools and controls**) and in Meta Business Suite (**Inbox > Automations**), turn off instant replies, away messages, frequently asked questions and saved-reply automations for Instagram.
  As on Messenger, Meta reports what the account sends as an "echo", and inbox-core treats an echo it did not send as a person replying, which silences the bot in that conversation (see [What inbox-core does on Instagram](#what-inbox-core-does-on-instagram)).
  An automated reply would therefore silence the bot in every new conversation.
- **The Instagram account's login**, for step 5: Chatwoot connects the account by signing in to Instagram itself, not through Facebook.

## 1. Add Instagram to the Meta app

Use the Meta app made for Messenger ([messenger.md, step 1](messenger.md#1-create-the-meta-app)); its App settings > Basic (privacy policy, data deletion address, icon, category, app domains) serve Instagram too.
If there is no app yet, do that step first.

1. In the app dashboard, **Use cases > Add use case**, and choose **"Manage messaging and content on Instagram"**.
2. Open it (**Customize**) and choose **API setup with Instagram login** in its left menu.
   Do not use "API setup with Facebook login": that is Chatwoot's older way in, which it is phasing out; its Instagram inbox signs in with Instagram login.
   (The knowledge sync's Instagram token, in [knowledge-sync.md](knowledge-sync.md#making-the-instagram-token), uses Facebook Login on purpose, for reading posts; it is separate from this and stays as it is.)
3. **Permissions:** add `instagram_business_basic` and `instagram_business_manage_messages`.
   These are the two Chatwoot asks for; leave them at Standard Access (step 4).
4. **Add the Instagram account as a tester** while the app is in Development mode: **App roles > Roles > Add People**, choose the role **Instagram Tester**, and enter the Vietnam Hearts Instagram username.
   Then accept the invitation from the Instagram account: on the web, **instagram.com > Settings > Apps and websites > Tester invites**.
   Chatwoot's connection fails with "Failed to exchange token" when this is missing.
5. Under **Set up Instagram business login > Business login settings**, note two values for step 2, and keep the secret out of chats, email and files in a repository:
   - the **Instagram app ID** and the **Instagram app secret**.
     These are **not** the Meta App ID and App Secret at the top of the dashboard that Messenger uses: Instagram Business Login has its own pair.
6. In the same **Business login settings**, add the **OAuth redirect URI** `https://<chat host>/instagram/callback`, and save.
7. Make up a second **verify token** for Instagram's webhook, as for Messenger: for example `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.

The Graph API version needs no choice here: Chatwoot calls Instagram with v22.0 unless `INSTAGRAM_API_VERSION` says otherwise.

## 2. Give Chatwoot the Instagram app's settings

Chatwoot v4.19.1 reads Instagram's settings from its installation config, like Messenger's, so the seed (`deploy/chatwoot/seed.rb`) writes them there, on every run, from these variables:

| Variable | Value |
|---|---|
| `INSTAGRAM_APP_ID` | the Instagram app ID (digits only) |
| `INSTAGRAM_APP_SECRET` | the Instagram app secret |
| `INSTAGRAM_VERIFY_TOKEN` | the Instagram verify token you made up |
| `INSTAGRAM_API_VERSION` | optional: the Graph API version, such as `v24.0`; Chatwoot uses `v22.0` without it |

The seed checks them and stops with a message if one is missing or malformed.
It also keeps Chatwoot's Instagram Human Agent setting off (see [The 24-hour rule](#the-24-hour-rule)), attaches the bot to every Instagram inbox, and prints their ids as `CHATWOOT_INSTAGRAM_INBOX_IDS`.
With `INSTAGRAM_APP_ID` unset the seed leaves whatever Instagram settings Chatwoot already has.

They are secrets: they go where Messenger's go, never into a file in the repository.

**On the AWS deployment** ([aws.md](aws.md)), through Parameter Store.
Create one SecureString parameter per value, typing each at a prompt (add `instagram-api-version` to the list only if you set one):

```sh
for name in instagram-app-id instagram-app-secret instagram-verify-token; do
  read -rsp "${name}: " value && echo
  aws ssm put-parameter --region ap-southeast-2 --name "/inbox-core/demo/${name}" \
    --type SecureString --value "$value" --overwrite
done
unset value
```

Then name them in `terraform.tfvars`, beside Messenger's, and run `terraform apply`:

```hcl
secret_parameters = {
  OPENROUTER_API_KEY     = "openrouter-api-key"
  DEMO_TUNNEL_TOKEN      = "cloudflare-tunnel-token"
  FB_APP_ID              = "fb-app-id"
  FB_APP_SECRET          = "fb-app-secret"
  FB_VERIFY_TOKEN        = "fb-verify-token"
  FACEBOOK_API_VERSION   = "facebook-api-version"
  INSTAGRAM_APP_ID       = "instagram-app-id"
  INSTAGRAM_APP_SECRET   = "instagram-app-secret"
  INSTAGRAM_VERIFY_TOKEN = "instagram-verify-token"
}
```

Changing `secret_parameters` replaces the instance, which loses its Chatwoot data ([aws.md](aws.md#settings-and-secrets)).
So add Instagram's and Messenger's parameters in the same `terraform apply`, before connecting either inbox, or the Page and the account will have to be connected again.
Later changes to a value need only the parameter and `sudo inbox-core-deploy redeploy` on the instance.

**With `demo.sh` on a server of your own**, add the lines to the settings file (`deploy/demo/.env`, which is gitignored, or the file `DEMO_ENV_FILE` names; [.env.example](../deploy/demo/.env.example) lists them) and run `./deploy/demo/demo.sh up` (or `./deploy/demo/demo.sh seed` if it is already up).

**With `stack.sh`**, export the variables in the shell and run `./deploy/chatwoot/stack.sh seed`.

**Check:** in Chatwoot's Super Admin console (`https://<chat host>/super_admin`, Settings > Instagram), the App ID shows the new value.
The demo bundle refuses `/super_admin` from the internet; there, this check is step 3's webhook verification instead.

## 3. Point Instagram's webhook at Chatwoot

In the app dashboard: **Use cases > "Manage messaging and content on Instagram" > Customize > API setup with Instagram login > Configure webhooks**.

1. **Callback URL:** `https://<chat host>/webhooks/instagram` (not `/bot`, which is Messenger's).
2. **Verify token:** the Instagram verify token from step 1.
   Click **Verify and save**.
   Meta calls the URL at once; Chatwoot answers with Meta's challenge only when the token matches, and the dashboard accepts it.
3. **Webhook fields:** subscribe to `messages`, `messaging_seen` and `message_reactions`.
   `messages` carries both visitors' messages and the echoes of what the account sends, which is how staff replies from the Instagram app reach Chatwoot.

**Check:** the dashboard accepted the callback URL.
Unlike Messenger's, Chatwoot v4.19.1 checks Instagram's verify token, so a wrong one fails here.
Meta's signature on every event, checked with the Instagram app secret, is what Chatwoot uses to accept or refuse each message.

## 4. Publish the app without Advanced Access

Meta's Instagram webhook documentation says an app must be **Live** to receive notifications, and Chatwoot's guide says the same, so publish before connecting the account rather than after.
If the app is already Live for Messenger, there is nothing to do.

1. In the app dashboard, switch **App Mode** from Development to **Live** (the toggle at the top, or **Publish**).
   Meta checks that the privacy policy URL, the data deletion URL, the icon and the category are filled in.
2. Do **not** request Advanced Access for any permission, and do not start App Review.
   Leave `instagram_business_basic` and `instagram_business_manage_messages` at Standard Access.

### What Standard and Advanced Access mean here

Meta grants each permission at one of two levels:

- **Standard Access** is the default.
  Meta's Instagram platform overview says it "is intended for apps that will only be used by people who have roles on them", and also that "if your app only serves your Instagram professional account or an account you manage, Standard Access is all your app needs".
  Its App Review page lists an app for the owner's own business, with Instagram Login, as Standard Access with App Review "Not required".
- **Advanced Access** is for apps that serve Instagram professional accounts the developer does not own or manage; Meta's overview says it "requires App Review and Business Verification".

The "people with roles" here are the app's users: the account owners who connect their account (Vietnam Hearts, an Instagram Tester), not the visitors who write to the account.
This setup is one organisation's own app serving its own account, so on most of Meta's pages Standard Access is enough.
But Meta's newest Instagram webhook setup page lists Instagram Login with "Advanced Access" and Business Verification "Required for production access", without saying whether that applies to an app serving only its own account.
Only a real message from someone with no role settles it, which is step 6.

### Business Verification

If the live test shows Advanced Access is needed, the route goes through Business Verification of Vietnam Hearts in Meta Business Suite, which needs registration documents in the organisation's legal name (a certificate of incorporation or registration, a business licence, a government tax document or a business bank statement).
An initiative that is not registered anywhere cannot complete it, as far as Meta's documents say, and so cannot get Advanced Access; Instagram would then stay answered by hand in the Instagram app.
See [messenger.md, step 6](messenger.md#6-the-one-hour-live-test) for the rest of that route; it is the same for both channels.

## 5. Connect the account in Chatwoot

1. Sign in to Chatwoot as an administrator.
2. **Settings > Inboxes > Add Inbox > Instagram > Continue with Instagram.**
   Instagram asks you to sign in: sign in as the **Vietnam Hearts** Instagram account and allow both permissions it asks for (`instagram_business_basic`, `instagram_business_manage_messages`).
   Chatwoot exchanges the sign-in for a long-lived token, subscribes the account to the app's webhooks, and creates the inbox.
   If Instagram reports an invalid `redirect_uri`, check the OAuth redirect URI in step 1 and Chatwoot's `FRONTEND_URL` ([Before you start](#before-you-start)).
   "Failed to exchange token" means the account is not an accepted Instagram Tester on the app (step 1).
3. Name the inbox (for example "Vietnam Hearts Instagram") and add yourself as the inbox's agent.
4. Attach the bot: run the seed again (`./deploy/demo/demo.sh seed`, `./deploy/chatwoot/stack.sh seed`, or on AWS `sudo inbox-core-deploy redeploy`).
   It attaches the bot to every Instagram inbox and prints their ids as `CHATWOOT_INSTAGRAM_INBOX_IDS`.
   With `HANDOFF_ASSIGNEE_EMAIL` set, it also makes that person a member of every Instagram inbox, since Chatwoot's hand-off rule only assigns a member of the conversation's inbox.
   By hand instead: the inbox's settings > **Bot Configuration** > choose the bot.

If Chatwoot later shows that the inbox needs to be connected again (for example after the account's password changes or its access to the app is removed in Instagram), do it from the inbox's settings.

**Check:** from your own Instagram account, if it has a role on the app (an Instagram Tester), send the Vietnam Hearts account a direct message with a question the knowledge base answers.
The question appears in Chatwoot's Instagram inbox under your Instagram name and the bot's answer reaches you in Instagram within a minute (in draft mode, a draft waits in the inbox-core tab instead).
This tells you the setup works; it does not yet tell you whether the public can reach the bot.

## 6. The one-hour live test

You need an Instagram account with **no role on the app** (not an admin, developer or Instagram Tester) and **no role on the Vietnam Hearts account**: a friend's, or a family member's.
It can be the same person who does Messenger's live test, in the same hour.

Before the test, set the deployment's delivery mode to `auto` if it is in `draft`, so answers go out at once; put it back afterwards if you want drafts.

One Instagram thread is one Chatwoot conversation until someone resolves it; the next message after that starts a new one.
From that account, in Instagram's direct messages to the Vietnam Hearts account:

1. **A question the knowledge base answers.**
   Expected: the answer arrives within a minute, and the conversation shows in Chatwoot's Instagram inbox with the visitor's Instagram name.
   A first message from someone the account does not follow may land in the account's **Message requests**; that does not stop it reaching Chatwoot.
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

- **It works** (step 1's message reaches Chatwoot and the answer reaches the visitor): real visitors can use Instagram direct messages now, under Standard Access.
  Replies must still go out within 24 hours of the visitor's last message (below).
  Keep the app Live; nothing else from Meta is needed.
- **It fails** (messages from your own tester account still arrive, but the no-role account's messages never appear in Chatwoot, while the webhook is still accepted in step 3): Meta delivers only messages for app users with a role, so the public needs **Advanced Access**, which needs App Review and [Business Verification](#business-verification).
- **Nothing arrives, not even from your own account:** the setup is wrong, not the access level.
  Check the account's **Allow access to messages** setting ([Before you start](#before-you-start)), step 3's webhook, that the app is Live (step 4), and Chatwoot's logs.

What only this test can show, and the end-to-end suite cannot: that Meta delivers messages from people with no role on the app; that Meta's real webhook bodies match the recorded ones the suite uses; the real sign-in and token exchange; and that Meta accepts the replies.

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

Each is tested over a stand-in Chatwoot in `tests/chatwoot/test_instagram.py` and `tests/chatwoot/test_meta.py`, and against a real Chatwoot v4.19.1 in `tests/e2e/test_7_instagram.py`.
The end-to-end test sends Chatwoot's own `/webhooks/instagram` endpoint signed webhook bodies in Meta's format, recorded in `tests/e2e/fixtures/instagram`, and replaces only Meta's side: every call Chatwoot makes to Meta gets a recorded answer, and no call leaves the machine.
It covers the seed's settings, the webhook's verify token and signature check, the "Continue with Instagram" sign-in address, a question answered in parts after approval, a reply typed in the Instagram app, a photo, a story mention, and a draft refused after 24 hours.
What it cannot cover is in [the live test](#6-the-one-hour-live-test).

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
- **Chatwoot's Instagram handling** (echoes, story mentions, the settings it reads) is what this relies on; re-check it, and re-run `tests/e2e/test_7_instagram.py`, when the pinned Chatwoot version changes.
