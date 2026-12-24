# Erase one person's data

Use this when a person asks to delete what you hold about them ([privacy-policy-draft.md](privacy-policy-draft.md#how-to-ask-us-to-delete-your-data)).
Their data is in three places you control, and one you do not.

| Where | What it holds | Who erases it |
|---|---|---|
| Chatwoot | Conversations, messages, attachments, the contact's name, picture and channel ID | You, below (step 2) |
| inbox-core's store | An encrypted copy of message text and a decision record with no text and no name | You, below (step 3); the rows stay, the content goes |
| Backups | Both of the above | Nobody; they expire by themselves within about 38 days ([aws.md](aws.md#backups)) |
| Meta, and the model provider | Meta keeps its own copy; the provider's retention is in its terms | The person, with Meta; the provider's own terms ([privacy-policy-draft.md](privacy-policy-draft.md#which-wording-fits-your-model-key)) |

Do each step for the right client only: a client has its own Chatwoot account and its own store.

## 1. Find the person

1. In Chatwoot, open Contacts and search the name or username they gave.
   Confirm it is them by the conversation, not by the name alone.
2. Note the contact's id (the number at the end of the contact's page address) and the account id (the number after `/accounts/` in any Chatwoot address).
3. Note each of their conversation ids.
   A person who wrote on both Messenger and Instagram has more than one contact; erase each.

## 2. Delete them in Chatwoot

As an administrator, delete each of the contact's conversations, then the contact.
Chatwoot deletes in the background; wait until the contact page shows no conversation before deleting the contact, as the retention job does ([chatwoot.md](chatwoot.md#retention)).

## 3. Erase the content in inbox-core's store

The store derives a sender's key from the account and contact ids, so no name is needed.
Run this in the service's container, with `ACCOUNT` and `CONTACT` set to the ids from step 1 (the account id first).
It prints how many messages lost their content; 0 means there was nothing left or the ids are wrong, so check them before trusting it.

```sh
# the local stack, run in deploy/chatwoot; the demo bundle's invocation is below:
docker compose -p inboxcore -f compose.yaml exec -T -e ACCOUNT=1 -e CONTACT=42 inbox-core /app/.venv/bin/python -c '
import os
from sqlalchemy import create_engine
from inbox_core.messages import make_sender_key
from inbox_core.store.sqlalchemy import SqlAlchemyConversationStore

key = make_sender_key(f"chatwoot-contact:{os.environ["ACCOUNT"]}:{os.environ["CONTACT"]}")
engine = create_engine(os.environ["INBOX_CORE_DATABASE_URL"])
print(SqlAlchemyConversationStore(engine).erase_sender(key))
engine.dispose()
'
```

The service is `inbox-core` in both stacks; only the Compose invocation differs.
For the demo bundle, replace `docker compose -p inboxcore -f compose.yaml` with `docker compose -p inboxcore-demo -f compose.yaml --env-file .local/bundle.env`, in `deploy/demo`.
On the AWS instance, run it there as root.
Repeat for each contact.
Erasing a person also deletes the suggested answers written from their conversations that no one has decided, empties a rejected one of its text and of its link to them, and removes the link between an approved one and them: an approved answer was checked free of names and is the organisation's own knowledge.
What remains of a rejected or approved suggestion is its conversation number, like the decision record, and, for a rejected one, a keyed hash that keeps the question skipped for 90 days.
An approved answer holds only the checked entry, never the message it came from, so erasing a person does not touch it; an administrator removes one by hand ([Approved answers](chatwoot.md#approved-answers)), and the older versions keep it until they are restored over or the database is replaced.
The decision record stays; it holds only a conversation number and a one-way code, never a message or a name.

## 4. Tell them, and record that you did

Reply by the channel they asked on, or by email, within the period the published policy promises.
Say that backups expire within about 38 days and that Meta's copy is theirs to delete.
Keep a note of the date, the account id and the contact ids, with no message content and no name beyond what you need to reach them, until the last backup from before the erasure has expired (about 38 days).
After any restore in that window ([aws.md](aws.md#replace-the-instance-keeping-its-data)), a restore brings the person back: repeat steps 2 and 3 for every noted id.
