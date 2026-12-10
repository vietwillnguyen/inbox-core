# Instagram webhook fixtures

What Meta sends to Chatwoot's `/webhooks/instagram` for a direct message to an Instagram professional account connected with Instagram Business Login, and what the Graph API returns for a visitor's profile.
They follow the shapes in Meta's Instagram Platform webhook and messaging API documentation, limited to the fields Chatwoot v4.19.1 reads (`Webhooks::InstagramEventsJob`, `Instagram::MessageText`, `Messages::Instagram::MessageBuilder`).
They are not captured from a live account: no Meta account is used by the test suite.
The live test in [docs/instagram.md](../../../../docs/instagram.md#6-the-one-hour-live-test) is what checks them against real traffic.

The tests replace the placeholders in angle brackets with fresh values on every run: `<IG_ACCOUNT_ID>` (the connected account), `<VISITOR_ID>` (the visitor's Instagram-scoped id), `<MID>` (Meta's message id) and `<TEXT>`.

| File | What it is |
|---|---|
| `question.json` | A visitor's text message. |
| `photo.json` | A photo with no text. |
| `story_mention.json` | The visitor mentioned the account in their story. |
| `echo.json` | Meta's echo of a message the account sent: from Chatwoot, or typed in the Instagram app or Meta Business Suite. |
| `profile.json` | The Graph API's answer for the visitor's profile, which Chatwoot asks for on a visitor's first message. |
