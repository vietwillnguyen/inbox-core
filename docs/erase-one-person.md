# Erase one person's data

Use this when a person asks to delete what you hold about them ([privacy-policy-draft.md](privacy-policy-draft.md#how-to-ask-us-to-delete-your-data)).
Their data is in three places you control, and one you do not.

| Where | What it holds | Who erases it |
|---|---|---|
| Chatwoot | Conversations, messages, attachments, the contact's name, picture and channel ID | You, with one command (step 2) |
| inbox-core's store | An encrypted copy of message text and a decision record with no text and no name | The same command; the rows stay, the content goes |
| Backups | Both of the above | Nobody; they expire by themselves within about 38 days ([aws.md](aws.md#backups)) |
| Meta, and the model provider | Meta keeps its own copy; the provider's retention is in its terms | The person, with Meta; the provider's own terms ([privacy-policy-draft.md](privacy-policy-draft.md#which-wording-fits-your-model-key)) |

Do each step for the right client only: a client has its own Chatwoot account and its own store, and the command erases in its own deployment's account alone.

## 1. Find the person

1. In Chatwoot, open Contacts and search the name or username they gave.
   Confirm it is them by the conversation, not by the name alone.
2. Note the contact's id (the number at the end of the contact's page address).
   A person who wrote on both Messenger and Instagram has more than one contact; note each.

## 2. Erase them with one command

One command deletes every conversation of each contact in Chatwoot, waits for Chatwoot's background deletion to land, deletes the contact, and erases the content of their messages in inbox-core's store.
The store derives a sender's key from the account and contact ids, so no name is needed.
Name every contact id of the person at once:

```sh
./deploy/chatwoot/stack.sh erase 42 57                    # the local stack
./deploy/demo/demo.sh erase 42 57                         # the demo bundle; on the AWS instance, as root with DEMO_ENV_FILE set
inbox-core-host erase acme 42 57                          # one client of the hosted service, even while it is paused
```

Elsewhere, run `python -m inbox_core.chatwoot erase --contact 42 --contact 57` in the service's container with `CHATWOOT_ADMIN_TOKEN` set for that run only: deleting is for Chatwoot administrators, and the service never holds that token.

It prints a JSON report of ids and counts, one entry per contact:

```json
{"account": 1, "contacts": [{"contact": 42, "contact_deleted": true, "conversations_deleted": 3, "failures": 0, "found_in_chatwoot": true, "messages_erased": 11}]}
```

- Exit 0: done.
- Exit 1: something in Chatwoot was refused or did not land within a minute; the store was erased anyway, and the contact is kept until its conversations are gone.
  Run the same command again; it finishes what the first run began.
- Exit 3: a contact was found neither in Chatwoot nor in the store.
  It was erased already, or the id is wrong, or it belongs to another client's account: check the id before telling the person it is done.

Erasing a person also deletes the suggested answers written from their conversations that no one has decided, empties a rejected one of its text and of its link to them, and removes the link between an approved one and them: an approved answer was checked free of names and is the organisation's own knowledge.
What remains of a rejected or approved suggestion is its conversation number, like the decision record, and, for a rejected one, a keyed hash that keeps the question skipped for 90 days.
An approved answer holds only the checked entry, never the message it came from, so erasing a person does not touch it; an administrator removes one by hand ([Approved answers](chatwoot.md#approved-answers)), and the older versions keep it until they are restored over or the database is replaced.
The decision record stays in the store and in the audit file; it holds only a conversation number and a one-way code, never a message or a name, and retention trims the audit file ([chatwoot.md](chatwoot.md#retention)).

## 3. Tell them, and record that you did

Reply by the channel they asked on, or by email, within the period the published policy promises.
Say that backups expire within about 38 days and that Meta's copy is theirs to delete.
Keep a note of the date, the client and the contact ids, with no message content and no name beyond what you need to reach them, until the last backup from before the erasure has expired (about 38 days).
After any restore in that window ([aws.md](aws.md#replace-the-instance-keeping-its-data)), a restore brings the person back: run step 2 again for every noted id.
