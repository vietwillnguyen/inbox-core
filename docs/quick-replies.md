# Quick replies

A quick reply answers a tap, or a message that is only a button's words, from one knowledge entry, in code, before the classifier and the model are asked.
It is the same idea as the buttons a Facebook Page shows when a visitor opens Messenger, kept in the knowledge instead of in each channel's own tool.

## How it works

1. The client lists buttons in a `[quick_replies]` table of its settings.
   A button has words per language, the id of the knowledge entry it answers from, and optionally typed phrases, up to three buttons to offer next, and whether it is in the welcome menu.
   Settings hold no answer text: a fact is written once, in the knowledge.
2. A knowledge entry may carry a short reply per language, on `Reply:` lines.
   Only a tap sends it, as it is, with no model.
3. Right after the "are you a bot?" answer, the pipeline asks whether the message is a quick reply:
   - a tap on a website menu;
   - a message that is only a visible button's words (any visible button, not only the ones just offered), or only one of its listed phrases, such as a tap on Messenger or WhatsApp, which send the button's words back;
   - on Instagram and Zalo, which draw no buttons, a bare number answering the numbered menu;
   - a message that is only a greeting, which gets the welcome menu when no menu was offered in that conversation in the last 24 hours.
   A reply whose numbers, links or email addresses the entry does not state, or that the knowledge checks for prices, payment details or contacts would stop, is not sent as fixed text: the model answers from that one entry, and a hand-off follows if it cannot.
   Anything else takes the normal path, so a question that merely mentions "hours" is still answered by the model.
4. The answer goes out as fixed text, with the next buttons.
   In draft mode it is sent too, within the same caps, and in off mode nothing is sent.
   Each menu and answer counts toward the per-sender daily send cap.
   The welcome menu does not count toward the per-conversation reply cap, so a greeting does not use up the one bot reply.
   A greeting needs an opener word (hi, hello, hola, alo and the like) and picks its language from that word.
   The delivery disclosure line still goes first when the client sets one.

## Settings

```toml
[quick_replies.welcome]
en = "Welcome! What can I help you with?"

[[quick_replies.buttons]]
id = "hours"
entry = "KB-01"
phrases = ["when are you open"]
next = ["where"]
in_welcome = true
[quick_replies.buttons.words]
en = "Opening hours"
es = "Horario"
```

- A menu has at most 10 buttons, "Talk to a person" included, and two levels: a welcome button may offer `next` buttons, and those offer none.
- Words are at most 20 characters, Messenger's limit, and are unique within a menu.
- "Talk to a person" is built in and hands the conversation to a person.
  List a button with the id `person` to replace its words.
- A button whose entry is removed, or whose `Expires:` day has passed, is hidden and its words match nothing.

The settings console's publish checks fail a draft whose button has no entry or whose entry has expired.
They warn, without blocking, about a language with no words, a reply that states a fact its entry does not, and an entry with no reply in a language, which the model then answers from that one entry.

## Knowledge replies

```
## KB-01 Opening hours
Reply: We are open Wednesdays from 5pm to 8pm and Saturdays from 10am to 2pm.
Reply (es): Abrimos los miércoles de 5pm a 8pm y los sábados de 10am a 2pm.
We are open Wednesdays from 5pm to 8pm and Saturdays from 10am to 2pm.
```

A `Reply:` line is English; `Reply (xx):` is another language.
Reply lines are not shown to the model as knowledge.
Every number (a time, an amount, a date), link and email address in a reply must appear as a whole in the entry's own title, text or public link, ignoring case, accents and spacing, so `$45` is not found in `$450`;
the reply also passes the same payment-detail, price and unlisted-contact checks as any generated answer;
and the sync's secret gate scans reply lines like the rest of the entry and refuses an entry whose reply states a fact it does not.
The check also runs every time the reply is sent.
A reply that fails is not sent as fixed text: the model answers from that one entry instead.
A visitor whose language has no reply gets the same: an answer from that one entry alone, with the classifier skipped.
Because the classifier is skipped, that model-written answer is handed to a person when the visitor's language is one `triage.person_languages` names, and a trial says so; an entry's own reply is fixed text and is still sent.

## What each channel draws

| Channel | Menu | A tap arrives as |
|---|---|---|
| Website chat | Chatwoot's `input_select` buttons | a signed `message_updated` with the submitted value |
| Messenger | quick-reply buttons from the same message | the button's words |
| WhatsApp | up to three reply buttons, else a list | the button's words |
| Instagram, Zalo | numbered lines | a bare number |
| Email | none | not applicable |

The service stores every menu it posts, by the id of the message that carried it.
Chatwoot sends `message_updated` when a visitor only reads the message, accepts any value, and accepts a second value for the same message, so only the first value the stored menu offered is a tap, and it is answered once.
A value from another settings version still names its button, and a button the settings no longer have goes the normal way.
WhatsApp takes at most 1,024 characters with buttons, so a longer answer is sent first and a short prompt carries the buttons.

## What is kept

A quick reply is audited like any answer: the handler is `quick_reply`, the tag is `quick_reply:<button id>`, and no message content is kept.
A person's conversation stays theirs: a quick reply never takes a conversation a person has replied in.
The console's Home page adds "by a quick reply" to the week's answers and a "Most tapped" list.

A publish that turns on quick replies or adds a button, phrase or welcome text is not held for the golden-set test, since that test never reaches the quick-reply step; its checks are the publish checks above and the knowledge gate on each reply.

## The editor

An administrator edits quick replies on the console's Assistant page, under "Quick replies", as a draft that is checked and published like any other setting.

- The welcome text is the greeting, written on the Greeting and sign-off card for each language with a chat preview beside it.
  Each button's words are written per language, with a count to 20 characters for the words; a language with no words is marked.
- A button's listed phrases are one list, one per line.
- A button picks a knowledge entry.
  The entry's reply in each language is shown read-only, with a link to the Knowledge view; a language with no reply is marked, and the model then answers from that entry alone.
- A button offers up to three next buttons, and may be in the welcome menu.
  "Talk to a person" is built in and is on every menu.
- A phone preview draws the menu as each channel does: website chat and Messenger buttons, WhatsApp reply buttons or, past three, a list behind "Choose an item", and Instagram's numbered lines.
  Tapping a button in the preview shows its reply and its next buttons.
- "Try a message" shows the welcome menu for a greeting, and the answer and next buttons for a button's words, with no model call and nothing sent.
  A button with no reply in the language is shown as answered by the model from its entry, without calling it.
- Only administrators see the view, as with the rest of Settings.

## If you used Business Suite's automatic answers

Turn Meta Business Suite's own automatic answers off for the Page and write them here as buttons.
Both on would answer one message twice.
