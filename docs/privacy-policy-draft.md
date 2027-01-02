# DRAFT: Vietnam Hearts privacy policy (Messenger, Instagram and WhatsApp)

**This is a draft for Vietnam Hearts to review. It is not published, and it is not legal advice.**

Meta requires a privacy policy, with a way to ask for deletion, before a Messenger, Instagram or WhatsApp app can go Live ([messenger.md](messenger.md#before-you-start), [instagram.md](instagram.md#before-you-start), [whatsapp.md](whatsapp.md#before-you-start)).
One policy covers all three, whether they share one Meta app or not.
Delete the WhatsApp wording, marked by `[WHATSAPP]`, if the organisation does not use WhatsApp.
Below the line is a template written from what this setup actually stores: Chatwoot, the inbox-core assistant, the AI model provider, and, where Google Translate is on, Google Cloud Translation.
Before publishing it:

- Fill in every `[BRACKETED]` value.
- Check each statement against how Vietnam Hearts actually runs it, especially the retention period: it is only true if the retention job runs on that schedule (`python -m inbox_core.chatwoot retention --days N`, which the demo bundle runs every hour; see [chatwoot.md](chatwoot.md#retention)), and the record of decisions is kept as long as its `--audit-days` (400 unless set).
  Without it, Chatwoot keeps conversations until someone deletes them.
- Check the backup period against how backups are actually kept: on the AWS deployment a backup is kept 30 days and then 7 more as an old version, and S3 removes expired backups asynchronously, so about 38 days ([aws.md](aws.md#backups)).
- Name every AI provider the deployment really sends text to (with the default `gemini,openrouter` route, both; the embedding call for hybrid search goes to Google only), check each one's own terms, and keep only the paragraphs that match the key's tier.
  A policy that says the provider does not keep or train on messages is false for Google's free tier.
- Delete every bracketed editor note, such as the variant labels, once you have chosen.
- Have someone who knows the law where Vietnam Hearts operates read it.
- Publish it at a public HTTPS address that will stay up (any host; it does not need to be on Vietnam Hearts' own domain), and give Meta that address and the address of the deletion section.
  Remove this note and the heading above.

## Which wording fits your model key

Google's Gemini API Additional Terms (effective 2026-03-23) differ by quota:

| | Unpaid (free tier) | Paid (billed Cloud project) |
|---|---|---|
| Use of messages and answers | Used to improve Google's products | Not used to improve them |
| Who may read them | Human reviewers may | Logged for a limited time only, to catch misuse |
| What the terms ask of you | No sensitive, confidential or personal information | Nothing of the kind |
| Users in the EEA, Switzerland or the UK | Not allowed to be served | Allowed |

Use variant A for a paying client.
Use variant B only for the demo or a trial, whose visitors are told before they write not to send personal information, and never where someone in the EEA, Switzerland or the UK can message you.
Re-read [Google's Gemini API Additional Terms](https://ai.google.dev/gemini-api/terms) before publishing; they change.
If the key's tier changes, change the wording in the same step.
To erase one person's data when they ask, follow [erase-one-person.md](erase-one-person.md).

---

# Privacy policy

Last updated: [DATE]

This policy explains what happens to your information when you send a message to the **Vietnam Hearts** Facebook Page on Messenger, or a direct message to the **Vietnam Hearts** Instagram account, or a WhatsApp message to the **Vietnam Hearts** number.
Vietnam Hearts ("we", "us") is [ONE-LINE DESCRIPTION, e.g. "a volunteer organisation in ..."], and you can reach us at [CONTACT EMAIL] or by messaging our Page, Instagram account or WhatsApp number.

## What we collect

When you message us on Messenger, Instagram or WhatsApp, Meta passes us:

- **Your messages**, and any photos, voice notes, stickers or files you send.
- **Your public Facebook name and profile picture**, or on Instagram **your name, username and profile picture**.
- **An ID that Meta creates for you for our Page or our Instagram account only** (a "Page-scoped" or "Instagram-scoped" ID), which lets us reply to you.
  It is not your Facebook or Instagram profile ID.
- **On Instagram, a link to your story or a shared post** if you mention us in your story or share a post or story with us.
- **[WHATSAPP] On WhatsApp, your phone number and your WhatsApp profile name**, which Meta passes to us with every message, and a location or a contact card if you share one.

We do not ask for, and do not collect, your email address, your location (unless you share it on WhatsApp) or anything else from your Facebook, Instagram or WhatsApp account.
On Messenger and Instagram we do not collect your phone number either.

## How we use it

We use your messages only to answer your questions about Vietnam Hearts and its activities.

- **An automated assistant answers common questions.**
  Our assistant (built with the open-source inbox-core software) reads your message, decides whether it is a common question it can answer from information we have written, and if so replies with that information.
  Anything it is not sure about, anything sensitive, and any photo, file, shared location or contact card without text goes to a person on our team instead, and you get a message saying a person will reply.
- **To read your message, the assistant sends its text to an AI model provider**, [PROVIDER, e.g. "Google's Gemini model, reached through OpenRouter"].
  [EDITOR NOTE: keep the Google variant that matches the key the deployment really uses and delete the other; if the deployment also uses OpenRouter, keep that paragraph too and name both recipients above. Delete this note. See "Which wording fits your model key" in the checklist section.]
  Photos and files are never sent to the AI provider.
  [EMBEDDING PARAGRAPH, keep it when the deployment has an embedding model set, as the demo bundle does with its Gemini route:]
  To find the information that answers your message, the assistant also sends your message's text, and the text of our written answers, to Google's Gemini embedding model, which turns each into a list of numbers so that the closest answers can be found by meaning.
  This is a separate call from the one that writes the reply, and it is made on the same paid Google key, so the paid terms in the next paragraph apply to it too.
  Google returns only the numbers; the assistant keeps the numbers for our written answers in its memory while it runs and does not store the numbers for your message.
  If this call fails, the assistant searches by words alone and still replies or passes you to a person.
  [EDITOR NOTE: keep the paragraph above only for the billed Google key (variant A). Use it with variant B only for a demo or trial. Never route embeddings through the free tier or OpenRouter for a live client. Delete this note.]
  [VARIANT A, A BILLED GOOGLE KEY (a Cloud project with billing turned on):]
  Google processes the text to produce the answer.
  Under its paid terms it does not use your messages or the answers to improve its products, and it logs them for a limited time only, to detect misuse: [LINK TO GOOGLE'S PAID-SERVICES TERMS].
  [VARIANT B, GOOGLE'S FREE TIER, with the condition in the checklist section:]
  Google may use your message and the answer to improve its products, and its human reviewers may read them: [LINK TO GOOGLE'S ADDITIONAL TERMS].
  Please do not put sensitive or personal information in a message to our assistant; ask for a person instead, and a person will answer.
  [OPENROUTER PARAGRAPH, if the deployment sends text through OpenRouter:]
  OpenRouter processes the text to produce the answer and, under the settings we use, does not keep it after processing or use it to train its models, except for content its child-safety screening flags, which may be kept for human review and reporting where the law requires: [LINK TO OPENROUTER'S PRIVACY OR DATA RETENTION TERMS].
  [EDITOR NOTE: keep the next sentence only if the OpenRouter account allows Safety Retention for Google models, its default for self-serve accounts; set to "ZDR only", OpenRouter refuses Gemini, so no Google model answers through it. Delete this note.]
  When the answer comes from a Google model, Google may keep a prompt its safety classifiers flag for up to 90 days, for abuse monitoring, and does not use it for training: [LINK TO GOOGLE'S SAFETY RETENTION TERMS].
- **Google Cloud Translation, for our team.**
  When a visitor starts a conversation, the first 1,500 characters of their first message are sent to Google Cloud Translation to work out which language it is written in, so that our team knows how to answer it.
  When a person on our team asks for a message to be translated, that message's text is sent to Google Cloud Translation for the translation, and the translation is shown to our team only.
  Nothing is translated back to you, and no reply is sent through Google.
  Google does not use this text for anything except providing the translation service, and does not use it to train or improve its translation models: [LINK TO GOOGLE'S CLOUD TRANSLATION DATA USAGE PAGE, https://docs.cloud.google.com/translate/data-usage].
  [EDITOR NOTE: keep this bullet only while Google Translate is on for this client's Chatwoot account (Settings, Integrations, Google Translate); delete it, and the Google Cloud Translation line under Where it is stored, if it is off. Delete this note.]
- **Replies from our team can help the assistant learn.**
  After a person on our team answers something the assistant could not answer, or edits or corrects an answer the assistant wrote, the assistant sends your question, that reply and, when there was one, the answer or draft it replaced to the same AI model provider, so that it can suggest a short question-and-answer entry for our team to review.
  Your name and our team members' names are taken out of what is kept, an entry may state only the amounts, dates and links that our team member wrote, one-off cases are dropped, and nothing is added to what the assistant knows until a person on our team approves it.
  [EDITOR NOTE: keep this bullet only while suggested answers are on for this client, and publish it before an administrator turns them on in the console's Knowledge page: turning them on asks the administrator to confirm that the published wording says this, and the settings version records who confirmed and when. Delete this bullet if they are off. Delete this note.]
- **People on our team** read conversations the assistant hands to them, and may check the assistant's answers.
- We do not sell your information, use it for advertising, or share it with anyone other than the services named in this policy.

## Where it is stored

- **Our message system.**
  Your messages, attachments, name, username, phone number (on WhatsApp), profile picture and Meta ID are stored in our own installation of Chatwoot, open-source customer messaging software, on a server we run at [HOSTING PROVIDER AND REGION, e.g. "Amazon Web Services in Sydney, Australia"].
- **The assistant's records.**
  The assistant keeps an encrypted copy of your message text while it may be needed for our team to review a reply, and a record of what it decided (for example "answered" or "passed to a person") and when.
  That record holds no message text and no name: it identifies the conversation only by a number and a one-way code.
  The assistant also keeps, encrypted, any question-and-answer entry it suggested from a reply of our team, until our team approves or rejects it.
- **Google Cloud Translation.**
  Google holds the text in memory only while it produces the translation, and does not keep it for any other purpose: [LINK TO GOOGLE'S CLOUD TRANSLATION DATA USAGE PAGE].
  The service runs at global endpoints, so the text is processed in no region we choose.
  [EDITOR NOTE: keep only while Google Translate is on for this client's Chatwoot account, as above. Delete this note.]
- **Meta.**
  Messenger, Instagram and WhatsApp keep their own copy of the conversation, under [Meta's Privacy Policy](https://www.facebook.com/privacy/policy/).
  [WHATSAPP] For WhatsApp, Meta's own [WhatsApp Business terms and privacy notice](https://www.whatsapp.com/legal/business-terms/) apply too, and Meta handles the message as it passes between your phone and ours.
  Deleting our copy does not delete Meta's.
- **Logs.**
  Our system logs record when messages arrive and what was done with them, not what they say.

## How long we keep it

- Conversations, with their messages, attachments and your name and picture, are deleted from our message system **[N] days** after the last message in them.
  Your contact details are deleted with your last conversation.
- The assistant's encrypted copy of your messages is deleted after **[N] days**.
  Its record of decisions, which holds no message text and no name, is kept **[400] days** to count how well the assistant works, and then deleted.
- A reply the assistant drafted for our team to check is discarded if nobody has sent it within [N] days.
- We keep encrypted backups of the system, so that a failed server does not lose conversations.
  Something deleted from the system stays in the backups until they are deleted, at most about **[38] days** later.

## How to ask us to delete your data

You can ask us at any time to delete everything we hold about you.

1. Send a message to the Vietnam Hearts Page, Instagram account or WhatsApp number saying **"Please delete my data"**, or email **[CONTACT EMAIL]** with the name on your Facebook account, your Instagram username or your WhatsApp phone number.
2. Within **[NUMBER] days** we delete your conversations, attachments, name, username, phone number, picture and Meta ID from our message system, and tell you when it is done (where you asked: on Messenger, on Instagram, on WhatsApp, or by email).
3. The assistant's encrypted copy of your messages is deleted automatically within [N] days of your last message.
4. Copies in our encrypted backups are deleted automatically within about **[38] days**.
   If we restore a backup after a failure in that time, we delete your data from it again.

We cannot delete the copy Meta keeps in Messenger, Instagram or WhatsApp.
You can delete the conversation from your own Messenger, Instagram or WhatsApp, and manage what Meta holds about you in your Facebook, Instagram or WhatsApp settings.

You can also ask us what we hold about you, or to correct it, the same way.

## Changes

If we change this policy we will update the date at the top.

## Contact

Vietnam Hearts, [POSTAL ADDRESS OR COUNTRY], [CONTACT EMAIL].
