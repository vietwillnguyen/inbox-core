# WhatsApp

This is how to put inbox-core on a WhatsApp Business number, written for an organisation that runs its own Chatwoot.
Chatwoot (v4.20.3, the version the stack pins) does the talking to Meta through its **WhatsApp Cloud** inbox (`Channel::Whatsapp`): it receives the number's messages, sends the replies, and hands each message to the inbox-core bot exactly as it does for the website chat, Messenger and Instagram.
inbox-core needs no Meta credentials of its own.

WhatsApp differs from Messenger and Instagram in four ways that matter to an owner:

- **No App Review and no Business Verification** for an organisation using its own number.
  The organisation makes a WhatsApp-only Meta app in its own business portfolio, and Meta lets an app message its own business's numbers without either.
- **It costs money per message**, from the first message above a free allowance ([Fees](#fees)).
- **The number is the account.**
  A number that already runs WhatsApp needs special handling ([Number rules](#number-rules)).
- **A reply is possible for 24 hours after the customer's last message**, and the assistant never sends a template message ([After 24 hours](#after-24-hours)).

The steps are in order, and each says what to check before going on:

1. [Before you start](#before-you-start)
2. [Make the Meta app and a system-user token](#1-make-the-meta-app-and-a-system-user-token)
3. [Connect the number in Chatwoot](#2-connect-the-number-in-chatwoot)
4. [Point WhatsApp's webhook at Chatwoot](#3-point-whatsapps-webhook-at-chatwoot)
5. [Attach the assistant and check it](#4-attach-the-assistant-and-check-it)
6. [Publish the app](#5-publish-the-app)
7. [The live test](#6-the-live-test)

Meta changes its dashboard often.
Where a label below does not match what you see, look for the nearest equivalent; the settings themselves (phone number ID, account ID, token, app secret, webhook URL, verify token) do not change.

## Before you start

- **The organisation's own Chatwoot**, not the public demo, with a public HTTPS address and a real certificate, as for [Messenger](messenger.md#before-you-start).
- **A Meta business portfolio** the organisation owns, made in Meta Business Suite.
  It needs no documents, and it is not Business Verification.
- **A published privacy policy with a way to ask for deletion.**
  Meta will not take a WhatsApp app out of Development mode without a privacy policy URL and a user data deletion URL.
  [privacy-policy-draft.md](privacy-policy-draft.md) covers WhatsApp too.
- **A number for the assistant**, chosen with [Number rules](#number-rules) below.
- **A way to pay Meta** ([Fees](#fees)).
  A card on the WhatsApp Business account is needed before the free allowance is used up, and before the first message Meta charges for.
- **Someone to answer the customers the assistant hands over.**
  Meta's rule for automated chat is that a customer can always reach a person.
  inbox-core hands over anything it is unsure of, anything sensitive, and anything that is not text (see [What inbox-core does on WhatsApp](#what-inbox-core-does-on-whatsapp)); someone must be watching Chatwoot, and the holding message must not promise more than that someone can do.
  The shipped holding text says a person will reply; keep a way to a person in whatever text the client sets.

## Number rules

- **The number cannot already be on WhatsApp.**
  A number registered in the personal WhatsApp app or the WhatsApp Business app cannot be registered with the API as well, unless it uses coexistence ([below](#number-rules)).
  A landline, or a mobile number with its own SIM, that has never been on WhatsApp works; Meta checks it by sending a code by text message or call, so the number must be able to receive one.
  A new number is the simplest choice.
- **Coexistence keeps an existing number in the WhatsApp Business app** while the API uses it.
  It is not part of the manual steps below: Meta offers it only through Embedded Signup run by a Tech Provider, which is Quick setup, a separate piece of work that waits on the organisation's Tech Provider status.
  Until then, an existing number cannot be used here; a new number is.
  Once it can be, it only works for a number that runs the WhatsApp **Business** app, not personal WhatsApp, and it changes things for that number:
  - Every new one-to-one chat on the number reaches Chatwoot and the assistant, personal ones included.
  - Chatwoot imports no old chats.
  - Broadcast lists become read-only.
  - **Group chats are not supported**, and are not synchronised: a group keeps working in the WhatsApp app and never reaches Chatwoot or the assistant.
    The same holds for a new number: Meta's Groups API covers only groups made through the API (invite-only, at most eight people), and Chatwoot's sender is written for one-to-one chats (`recipient_type: 'individual'`).
- **An unverified business account is limited**: two numbers, and 250 conversations a day that the business starts.
  Customers writing first are not business-started conversations.
  Business Verification lifts the limits and is not needed to start.
- **The display name** is reviewed by Meta; use the organisation's own name.

## Fees

Meta charges for conversations in WhatsApp's pricing, and from 1 October 2026 for each message of the kinds it prices.
Re-read [Meta's pricing page](https://developers.facebook.com/docs/whatsapp/pricing/) before relying on the numbers below.

- **Service messages** (replies inside the 24-hour window) are free for the first 1,000 a month for each number.
- **After that**, each is charged at the market's utility rate.
  For a customer in Vietnam or in Australia that rate is 0.0113 US dollars a message from 1 October 2026.
- **Template messages** the assistant never sends, but a person might, are charged by their category.
- **A payment method** must be on file on the WhatsApp Business account in Meta Business Suite.
  Without one, Meta may refuse to send once the allowance is used.

The assistant's own cost is the AI model's, and is separate ([chatwoot.md](chatwoot.md)).
Watch the first month's spend in Meta Business Suite.

## 1. Make the Meta app and a system-user token

1. In [Meta for Developers](https://developers.facebook.com/apps/), choose **Create app**.
   Choose the **Business** type and, in use cases, only **Connect with customers through WhatsApp**.
   Attach the organisation's business portfolio.
   Do not add Messenger's or Instagram's use cases to this app: a WhatsApp-only app keeps what Meta may review down to what is needed.
   (An app that already has Messenger can add the WhatsApp use case, which cannot be removed again; see [messenger.md](messenger.md#the-whatsapp-use-case).)
2. In the app's **WhatsApp > API setup** (or **Quickstart**), add the phone number.
   Meta sends a code to confirm it; enter it, and choose a display name.
   Write down the **phone number ID** and the **WhatsApp Business Account ID** it shows.
   They are numbers, and not secrets.
3. Make a system-user token that does not expire, instead of the 24-hour test token:
   1. In Meta Business Settings, **Users > System users**, add a system user with the **Admin** role.
   2. **Add assets**: the app (full control) and the WhatsApp account (full control).
   3. **Generate token** for the app, with these permissions, and no others:
      `whatsapp_business_messaging`, `whatsapp_business_management` and `business_management`.
   4. Copy the token once.
      It is shown only at generation.
      Keep it where you keep other keys, never in a message, a file in the repository or a chat.
4. From **App settings > Basic**, copy the **App secret**.
   Chatwoot checks the signature on every webhook with it.

Check: the phone number shows **Connected** in **WhatsApp > API setup**, and the token's expiry reads **Never**.

## 2. Connect the number in Chatwoot

In Chatwoot, **Settings > Inboxes > Add inbox > WhatsApp**, choose **WhatsApp Cloud** and its manual setup.
Give it:

| Chatwoot's field | Value |
|---|---|
| Inbox name | A name the team recognises, such as "WhatsApp" |
| Phone number | The number in international format with no spaces, such as `+61255500123` |
| Phone number ID | From step 1 |
| WhatsApp Business Account ID | From step 1 |
| API key | The system-user token |
| App secret | The app secret |

Chatwoot checks the token against Meta when it saves, so a wrong value is refused at once.
When it saves, it shows the **callback URL** and the **verify token** for the next step.
Do not choose a provider other than WhatsApp Cloud (360dialog or Twilio): the assistant's checks are written for the Cloud API.

## 3. Point WhatsApp's webhook at Chatwoot

In the Meta app, **WhatsApp > Configuration**:

1. Under **Webhook**, choose **Edit** and give the callback URL and the verify token Chatwoot showed.
   Meta calls the callback URL once to confirm it; it answers only when Chatwoot is reachable at its public address.
2. Subscribe to the **messages** field.

Check: send a message to the number from a phone that is not the assistant's.
It appears in Chatwoot's inbox within seconds.

## 4. Attach the assistant and check it

Run the seed again:

```sh
./deploy/chatwoot/stack.sh seed          # the local stack
./deploy/demo/demo.sh seed               # the demo bundle
```

On the multi-client host or the AWS demo, the host's own seed step does the same (the host's documentation has it).
The seed attaches the bot to every WhatsApp inbox (Chatwoot's `Channel::Whatsapp`, whichever provider it uses), makes the seeded administrator a member of it, and prints their ids as `CHATWOOT_WHATSAPP_INBOX_IDS`.
It never touches the number or the token.

Then run the smoke check ([demo.md](demo.md)):

```sh
./deploy/demo/demo.sh smoke
```

It posts a WhatsApp message to Chatwoot, signed the way Meta signs it with the inbox's own app secret (read from the inbox in Chatwoot, so there is nothing to set), from a number in the range reserved for fiction (+1 202 555 0100 to 0199).
Chatwoot sends nothing to Meta for it, and no customer is involved.
It waits for the bot's decision, checks the conversation and reply in Chatwoot, and deletes both.
If the inbox has no app secret in Chatwoot the check warns and passes, and fails with `--strict`.

## 5. Publish the app

Meta delivers real customers' messages only while the app is in **Live** mode, so a customer cannot write to the number until it is.
In the app dashboard, add the privacy policy URL and the user data deletion URL (**App settings > Basic**), choose a category, and switch **App Mode** to **Live**.
Meta asks for neither App Review nor Business Verification for an app that only messages the numbers of its own business portfolio.

Check: the toggle reads **Live**, and the number is still **Connected**.

## 6. The live test

1. Set the number's mode to `draft` first: `set-mode draft --channel whatsapp` on the host, or `[delivery.channels] whatsapp = "draft"` in the client's file.
   The mode per channel is [documented with the others](design.md); `whatsapp` is a kind beside `web_widget`, `messenger`, `instagram` and `email`.
2. From a phone, ask a question the knowledge answers.
   Check that a draft is held in Chatwoot, and send it from the draft tab.
   The customer receives it.
3. Send each of these and check that it reaches a person with the holding message, and that the assistant does not try to answer: a photo with no text, a voice note, a shared location, a shared contact card.
4. Type a reply in Chatwoot, then write again as the customer: the assistant stays silent.
5. If the number uses coexistence (Quick setup), type a reply in the WhatsApp Business app, then write again: the assistant stays silent there too.
6. Move the mode to `auto` for an hour, repeat step 2, and set it back to `draft` or the mode the client wants.

## What inbox-core does on WhatsApp

- **Text questions** are answered or held under the number's mode, like any channel.
- **Quick replies** go out as up to three reply buttons, else a list, and a tap comes back as the button's words ([quick-replies.md](quick-replies.md#what-each-channel-draws)).
  A quick reply's menu and its fixed answer go out in `draft` mode too.
- **A message Meta could not render** reaches Chatwoot with its own words ("This message is unavailable.") and is marked unsupported.
  A **Flow reply** reaches it as "Submitted a flow response".
  Neither is the customer's question: both go to a person with the holding message.
  A **shared location** and a **shared contact card** go to a person too, even though Chatwoot gives a contact card the shared name as its text.
- **A reply typed in the WhatsApp Business app** arrives as an echo (`external_echo`) and counts as a person's reply, silencing the assistant in that conversation, as a reply typed in Chatwoot does.
- **A long reply** is sent in parts of at most 4,096 characters, which is what Meta takes.
  Chatwoot sends a bot's text in one message and marks it failed if Meta refuses it.

### After 24 hours

Meta lets a business send free-form messages only within 24 hours of the customer's last message.
Chatwoot says when that window has closed, and the draft tab then refuses to send a held draft: "WhatsApp only accepts a reply within 24 hours of the visitor's last message, and that time has passed. Nothing was sent. A person can still send an approved template message from Chatwoot, or reply there if the visitor writes again."

**The assistant never sends a template message.**
Anything after 24 hours stays a person's decision, made in Chatwoot, with a template Meta has approved and a charge Meta prices by category.

### Meta's rule on automation

Meta's terms for the WhatsApp Business Platform require a clear path to a person when a business uses automation.
inbox-core's hand-off is that path: the customer is told a person will reply, and the conversation opens for the team.
The assistant answers only from what the organisation has written.

## Reconnecting and removing

- A token that stops working shows in Chatwoot as an inbox needing reconnection.
  Make a new system-user token (step 1.3) and put it in the inbox's settings in Chatwoot.
- To stop the assistant on WhatsApp without touching anything else, set `whatsapp = "off"` in the mode for the channel.
- To stop for good, remove the bot from the inbox (**Settings > Inboxes > the inbox > Collaborators and Bot configuration**) and delete the webhook in the Meta app.

Erasing one customer's data on request is [erase-one-person.md](erase-one-person.md); Meta keeps its own copy, as the privacy policy says.
