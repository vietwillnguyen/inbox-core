# Keeping the knowledge base in sync with a website, a Drive folder or Instagram posts

`python -m inbox_core.knowledge sync` builds a client's knowledge file from the public places its knowledge already lives: a website, a link-shared Google Drive folder, the captions of its own Instagram posts and the bio on its Instagram profile, and a file of hand-written answers.
A scheduled GitHub Actions workflow runs it every night and opens a pull request with the change, so a person reviews every addition, edit and removal before it goes live.
Nothing in the synced knowledge changes until that pull request is merged.
Approved answers are the exception: an administrator approves each one in the console and it skips this pull request, living in the service's database instead ([Approved answers](chatwoot.md#approved-answers)).

It needs the `knowledge-sync` extra (`httpx`, MarkItDown, `beautifulsoup4`, Protego), which the service itself never loads; `phonenumbers`, which the gate uses, is a core dependency, because every grounded answer is checked with it too:

```sh
uv add "inbox-core[knowledge-sync] @ git+https://github.com/vietwillnguyen/inbox-core@<commit>"
```

The only library release, `v0.1.0`, came before this extra, so until a release includes it, name a full commit id on `main` for `<commit>` ([README](../README.md#install)).

An Instagram source that reads its captions with a `model` also needs the `litellm` extra (`inbox-core[knowledge-sync,litellm]`).

## What it does

```text
[knowledge] sources ─► fetch ─────────────► Markdown ──────► sections ───────► merge ──────────► gate ─────────► knowledge.md ─► pull request ─► merge ─► deploy
                      website: robots.txt,   website: <main>   one entry per     hand-written     secrets, phone   only if the      for review       (existing
                      sitemap, each page     via MarkItDown    heading, stable   answers first    numbers, email:  gate passes                       release path)
                      Drive: folder list,    Drive: Google's   ids, keywords     and they win     fail closed
                      Docs export            own export        from headings
```

Each run rebuilds the file from scratch, so a page removed from the site, or a document removed from the folder, disappears from the knowledge base in the next pull request.
A run that cannot read a source, or whose gate finds anything, writes nothing and fails the job, so the last merged knowledge stays live.

## Configuring the sources

The sources a client's console shows and edits are the ones the nightly sync reads.
The client file is their starting value: the service imports it as the first settings version. A console publish makes the next version. A later change to the client file, once the service restarts on it, becomes a new version that replaces the sources the console had saved ([chatwoot.md](chatwoot.md#settings-you-can-change-while-it-runs)); so with the address set, a source committed only to the file reaches the sync after the service imports that file, and the console's edits are not lost only while the file stays as it was.
How the sync gets the running version's list is [below](#how-the-sync-gets-the-list); a sync given no address for it reads the file's own list.

Sources live in the client configuration, beside the category table, in a `[knowledge]` section:

```toml
[knowledge]
phone_regions = ["US"]          # the formats phone numbers are looked for in (two-letter regions)
allow = ["hello@example.org"]   # values public on purpose, such as the published contact address
min_score = 5                   # optional: the retrieval score a passage needs before an answer uses it
answering = "retrieval"         # optional: "whole" answers from every entry (a small knowledge base)
whole_max_tokens = 20000        # optional: the largest knowledge "whole" accepts, in estimated tokens

[[knowledge.sources]]
id = "site"
type = "website"
url = "https://www.example.org"
include = ["/*"]                 # page paths, shell-style patterns
exclude = ["/careers/*"]
exclude_sections = ["(?i)^donat", "(?i)our team"]

[[knowledge.sources]]
id = "public-docs"
type = "google_drive"
folder = "https://drive.google.com/drive/folders/<folder id>"
exclude = ["Internal FAQ and Onboarding"]   # document names, ignoring case
link_to_source = false

[[knowledge.sources]]
id = "posts"
type = "instagram"
account_id = "17841400000000000" # the Instagram professional account's id (see "Making the Instagram token")
max_posts = 50                   # the most recent posts read, 1 to 100
model = "openrouter/google/gemini-3.5-flash-lite"   # optional: reads which posts are events
keep_words = ["Da Nang", "English Club"]            # never names: places, programmes
general_posts = "skip"           # or "keep": posts that are no dated event, as background
past_events = "keep"             # or "skip": events that are over, worded as past

[[knowledge.sources]]
id = "answers"
type = "markdown"
path = "knowledge/answers.md"    # relative to the configuration file
```

| Option | Applies to | Meaning |
|---|---|---|
| `id` | all | Lower-case letters, digits and hyphens. Prefixes every entry id the source makes. |
| `type` | all | `website`, `google_drive`, `instagram` or `markdown`. |
| `url` | website | The site, an absolute `https` URL. Only pages under it, on the same host, are read. |
| `folder` | google_drive | A link-shared folder's link or id. |
| `path` | markdown | A `## <id> <title>` knowledge file, relative to the configuration. |
| `include`, `exclude` | website, google_drive, instagram | Shell-style patterns, against each page's path, each document's name, or each post's link path (such as `/p/AbC123/`) and the profile link's path for the bio (such as `/madeuphearts/`). A document `exclude` names is never downloaded. |
| `exclude_sections` | website, google_drive | Regular expressions, against every heading above a section and its own. Excluding a heading excludes everything under it. A page's title, the one heading that every headed section sits under, is matched only for the text directly beneath it, not for the sections below it, so a pattern such as `donat` never drops a whole page; exclude a page with `exclude`. |
| `link_to_source` | website, google_drive, instagram | Whether entries carry the page's, document's or post's link, which a reply may show with `delivery.show_sources`. On for a website, off for Drive and Instagram. |
| `account_id` | instagram | The Instagram professional account's numeric id, as a string. |
| `max_posts` | instagram | How many of the most recent posts are read, 1 to 100; 50 unless set. |
| `model` | instagram | A LiteLLM model name. When set, the model decides which posts are events and on which of their dates; unset, every post that names a date is an event on every date it names. |
| `keep_words` | instagram | Words and phrases that are never names: place names, the organisation's programmes and partners. Matched ignoring case and accents. |
| `general_posts` | instagram | `skip` (the default) or `keep`: whether a post that is no event, or has no usable date, becomes a background entry. |
| `past_events` | instagram | `keep` (the default) or `skip`: whether an event that is over stays, worded as past and listed in the source's "Recent past events" entry. |
| `date_order` | instagram | `dmy` (the default) or `mdy`: how a date such as 3/4 is read. |

The configuration is validated when it is loaded, with every problem reported at once, and a problem never quotes a deny pattern or an allowed value.

Four `[knowledge]` settings are read when answering, not only when syncing:

- `allow` lists values public on purpose; with it set, the answer rules, which otherwise forbid any email address or phone number, let a reply give the organisation's own contact details when the context states them.
  Every grounded reply is also checked against it: a reply with an email address or phone number the list does not hold goes to a person, which covers knowledge written by hand that never passed the gate.
- `min_score` (optional, a number of at least 0) is how well a passage must match a question, in the retriever's BM25 units, before an answer may use it; below it the message goes to a person.
  With hybrid search ([below](#hybrid-search)) it only decides which keyword passages vote: the embedding list's passages are used whatever their keyword score, and the model refuses when they do not answer the question.
  A phrase match, a question that is exactly an entry's title or one of its keywords, is used whatever its score ([`design.md`](design.md)).
  The service's `default_handlers` and `python -m inbox_core.evals groundedness` read it; unset, they keep 2.0 and 1.0 as before, and an explicit `min_score` argument or `--min-score` flag wins over it.
  The `calibrate` command's answer sweep shows what each value would have let through.
- `answering` (optional) is what a grounded answer is written from: `"retrieval"`, the default, gives the generator the few passages that match the question; `"whole"` gives it every entry, whatever the question.
  Whole-knowledge answering answers short, casual questions that share no word with the entry that answers them ("when do you guys teach?" for an entry titled "Class schedule"), which retrieval hands to a person; `min_score` then does not apply.
  The reply ends with a line naming, by id, the entries it used; the handler takes that line out of the text, so the sender never sees it, and keeps only those entries as the reply's sources.
  A reply that cites none is handed to a person, and the price and payment checks hold the reply to the entries it cites, not to the whole knowledge base.
  A model can cite fewer entries than it took facts from (Gemini Flash-Lite sometimes cites only the main one); that errs on the safe side, since a price from an uncited entry goes to a person, but staff then see fewer sources and the groundedness eval, which judges a reply against the entries it cites, counts such a reply as ungrounded.
  The cost is that every message carries the whole knowledge: for Vietnam Hearts' 88 entries (about 8,400 tokens) an answer costs about $0.005 against about $0.0005 from retrieved passages, at Gemini Flash-Lite's prices.
- `whole_max_tokens` (optional, a whole number, 20,000 by default) is the largest knowledge, in estimated tokens (one per four bytes of UTF-8, see `knowledge.estimate_tokens`), that `answering = "whole"` accepts.
  Over it, the sync fails and writes nothing, and the service and `python -m inbox_core.evals groundedness` refuse to start, each with the knowledge's estimated size and the limit.
  It refuses rather than falling back to retrieval on purpose: a silent fallback would change which questions get answered, and how, without anyone deciding it.
  The sync catches a knowledge base that has outgrown the limit before it is published, so only a hand-edited file or the approved answers an administrator adds afterwards (which count toward the limit and are refused at save when they would pass it, but are counted again at start) can stop the service; the trade-off is that such a file stops the service rather than degrading it.

### Websites

The site's `robots.txt` is read first (with Protego, which follows RFC 9309), for its `Sitemap:` lines and its rules; without it, `/sitemap.xml` is used, and a sitemap index is followed on the same host.
Every listed page under `url` that the rules allow and `include`/`exclude` keep is fetched; a listed page that answers 404 or 410 is left out like a deleted one.
Each page's `<main>` element (or `<body>`) is converted to Markdown with MarkItDown, after navigation, headers, footers, forms and scripts are removed.
An FAQ written as `<details><summary>` becomes a heading, so each question and its answer make one entry.
Images and link targets are dropped; link text stays.

Pages are fetched as they are served, without running JavaScript, so text a page fills in with a script is not seen.

### Google Drive folders

Only Google Docs are read, and Google converts them to Markdown itself; other files in the folder are listed as left out.
A line that is only bold text, or bold text followed by an italic note, is a heading, since many Docs are written that way; the note becomes the first line of its section.
Subfolders are not read.

A source reads at most 50 pages or documents; a sitemap or folder with more fails the sync rather than truncating it, so narrow it with `include` or `exclude`.

With the `GOOGLE_DRIVE_API_KEY` environment variable set, the folder is listed and the Docs are exported through the Drive API v3, with the key sent in a header, never in a URL.
The key needs only the Drive API enabled on a Google Cloud project, works only for files shared with "Anyone with the link", and involves no Google sign-in.
Without a key, the folder's public embedded view and each Doc's public export link are used: this needs no credentials but depends on pages Google does not document, so set a key for anything that matters.

### Instagram posts

An `instagram` source reads the captions of the organisation's own Instagram professional account, through Meta's official Graph API with a read-only token the organisation makes itself (see [Making the Instagram token](#making-the-instagram-token)).
It never scrapes Instagram, never signs in, and never reads images, videos or comments: only each post's caption, time, link and id, and the profile's bio and username.
It uses "Instagram API with Facebook Login", the account linked to a Facebook Page, which is the setup Meta documents as returning captions:

```text
GET https://graph.facebook.com/v27.0/{account_id}/media?fields=id,caption,media_type,permalink,timestamp&limit=50
GET https://graph.facebook.com/v27.0/{account_id}?fields=biography,username
Authorization: Bearer <INSTAGRAM_ACCESS_TOKEN>
```

The second request reads the bio on the account's profile with the same token and permissions.

The endpoint, the fields and the version (v27.0, the latest) were checked against Meta's documentation on 2026-12-07; Meta retires a Graph API version about two years after it ships, and `GRAPH_API_VERSION` in `src/inbox_core/knowledge/instagram.py` names the one called.
The token is read from the `INSTAGRAM_ACCESS_TOKEN` environment variable, sent only in the `Authorization` header, and never printed, logged or written.
Pages are followed by their `after` cursor, never by Meta's `next` link, which can carry a token.

Each post goes through these steps, in order:

1. **De-identified first.**
   Web links, email addresses, phone numbers (in the formats of `phone_regions` and international ones), `@handles` and `#hashtags` are removed, and every personal name becomes `[name]`.
   Nothing reads a caption before this, except the deterministic date search below, which runs on this machine.
   A name cannot be recognised for certain without a model, and a caption must lose its names before any model sees it, so the rule errs towards removing too much: a capitalised word stays only if it is a word of the organisation's name or of `keep_words`, a calendar, holiday or common event word ("Saturday", "Christmas", "Workshop"), a language, or a common word at the start of a sentence ("Join", "Thanks", "Hôm").
   A word after a title or kinship word ("Mr", "Teacher", "cô", "thầy", "anh") and a run of capitals that starts with a common Vietnamese family name are always names.
   A name written in lower case is not caught, and a common word used as a name at the start of a sentence is kept; the secret gate still runs over the result, and the pull request review is the check for the rest.
   List the organisation's place names and programmes in `keep_words`, or they read as `[name]`.
2. **Dated.**
   The days the caption names are found without a model: written dates ("13 December", "Dec 13th", "13/12", "13.12.2025", "ngày 13 tháng 12"), day ranges ("13-15 December"), and, only when it writes no date, "yesterday", "tomorrow", "hôm qua", "ngày mai" and weekdays that say which week they mean ("this Saturday" and "thứ Bảy này" are the coming one, "thứ Bảy tuần sau" and "thứ Bảy tuần tới" the one in the following week, "last Saturday" and "thứ Bảy tuần trước" the one before the post).
   A weekday on its own ("the beach trip on Sunday") may look back or ahead, so it is not a date.
   "Today", "tonight" and "hôm nay" are candidate days only with `model` set: "Register today for our summer camp in July" names the day of the post, not of the camp, so without a model such a post names no day.
   A date without a year takes the year that puts it nearest the post, a weekday written beside a date must agree with it or the date is dropped, and recurring days ("every Saturday", "mỗi thứ Bảy") and Vietnamese ordinals after a common noun ("lần thứ hai", "năm thứ ba") are not dates.
   Numeric dates are read day first unless `date_order = "mdy"`.
3. **Read as an event, or not.**
   With `model` set, the model gets the de-identified caption, the day of the post and the candidate days, and answers whether the post announces or reports one event and on which of those days it happens, with a short title.
   It can only choose among the candidate days (the schema lists them, and any other answer is dropped), and its title is used only if every capitalised word in it is in the caption.
   A post that names no day never reaches the model.
   The call times out after 30 seconds and is tried three times with backoff; the provider's key comes from its usual variable, such as `OPENROUTER_API_KEY`.
   Without `model`, a post that names a day is an event on every day it names, which also counts a sign-up deadline as an event day, so set a model for an account whose posts give deadlines.
4. **Worded for the day of the sync**, in the organisation's `delivery.timezone`:
   - an event whose last day is today or later becomes "Upcoming event on Saturday 13 December 2025. From an Instagram post by ... on ...", naming only its days from today on unless they are one run of days that has begun, and its entry expires after that last day;
   - an event that is over becomes "Past event: it took place on ... and is over, so it can no longer be joined.", with no expiry, or nothing with `past_events = "skip"`;
   - any other post is left out, or with `general_posts = "keep"` becomes a background entry that says it announces no upcoming event.

The past events kept are also listed together in one more entry, "Recent past events" (id `<source id>-past-events`), the source's first.
Its lead sentence reads "The recent events <organisation> has held, newest first, from its Instagram posts: events of any kind, such as socials, parties, fundraisers or activities with children, as listed below."
Those kinds are only examples of what the list may hold: the lead never claims the organisation held any of them, and it names no specific event.
It lists each event newest first, by its title and days, with the id of its own "Past event" entry, which holds the details, and says that events still to come are not listed there but each have an "Upcoming event" entry of their own.
It never expires, and there is none with `past_events = "skip"` or when no kept post is a past event.
A visitor asking "What recent events have you done?" has no single post that answers it: measured on a real account's synced knowledge, answered from the whole knowledge (`knowledge.answering = "whole"`), the reply named a real past event in none of four runs with the past events only in their own entries, and in four of four with the list.
Without a lead naming kinds of event, a reply to "have you had any socials or parties lately?" named a real past event in none of four runs; with it, in four of four.
Without the sentence about events still to come, a reply to "any upcoming events?" pointed to Instagram instead of naming the upcoming events.

The profile's bio becomes one more entry, "About <organisation> (Instagram profile)", in the organisation's own words.
It is de-identified like a caption (step 1), but never dated, never read by a model and never expires: it is background about the organisation, not an event.
Its link, with `link_to_source`, is the profile page; `include` and `exclude` match it by that link's path (such as `/madeuphearts/`), so `exclude = ["/madeuphearts/"]` leaves it out.
An account with no bio gives no entry.

An expired entry is never used for an answer from the day after it expires, in the organisation's timezone, whether or not a later sync has run or its pull request has been merged ([The entries](#the-entries)).
The next sync rewrites the same post, with the same id, as a past event.

A request that still fails after its retries, a token Meta refuses (expired, revoked, or missing a permission), or a model that keeps failing fails the whole sync with a message naming the source and the reason, and nothing is written, so the last good knowledge stays in place:

```text
knowledge sync failed: source 'posts': the list of posts answered HTTP 400: Meta refused the access token (expired, revoked or mistyped); make a new one as docs/knowledge-sync.md describes
nothing was written
```

Meta's own error message is never repeated, only what its error code means.
"Meta refused the request; check account_id" (Meta's code 100) also comes from a token that lacks `instagram_basic`: Meta then answers that the object "does not exist, cannot be loaded due to missing permissions" (subcode 33, seen on 2026-12-15) even for the right id, so check the token's permissions ([step 5](#making-the-instagram-token)) before the id.

### Making the Instagram token

These steps follow Meta's developer documentation as checked on 2026-12-07 and again on 2026-12-15; Meta renames dashboard items from time to time, so match them by meaning if a label differs.
What is marked "seen on 2026-12-15" is what Meta's tools did on a real setup that day, where Meta's documentation does not say.
The token only reads: it lists the account's own posts and their captions, and nothing in this sync can post, reply or change anything.

Before you start, you need:

- the organisation's Instagram account switched to a professional account (Business or Creator) and linked to its Facebook Page;
- a Facebook account with full control of that Page;
- that Facebook account registered as a Meta developer at [developers.facebook.com](https://developers.facebook.com/).

Three things look relevant but are not what this needs:

- **The "Add people to your app" screen**, with roles such as "Instagram Tester", belongs to Instagram Login, a different login method.
  The app's admin, who makes the token, already has every permission this sync needs in Development mode (step 3), so nobody needs to be added.
- **Chatwoot's Instagram configuration ID** (Unified Login, [instagram.md](instagram.md)) is not a token and cannot read posts.
  The sync needs its own read token, made below.
- **Looking up the account id**, when the account is already connected to Chatwoot: Chatwoot stored the id with its Instagram inbox (step 5).
  The Graph API Explorer is still where the token is made and checked.

1. **Create the app.**
   At [developers.facebook.com/apps](https://developers.facebook.com/apps), choose **Create app** and give it a name such as "Example Hearts knowledge sync".
   For the use case, choose **Manage messaging and content on Instagram**.
   When asked for a business portfolio, **I don't want to connect a business portfolio yet** is fine: Meta asks for one only for apps that read data you do not own or manage.
   ([Meta: Instagram use case](https://developers.facebook.com/documentation/development/create-an-app/instagram-use-case.md))
2. **Pick the Facebook Login setup.**
   In the app's dashboard, open **Use cases**, then **Customize** on "Manage messaging and content on Instagram", and select **API setup with Facebook Login** in the left menu.
   Its permission list may also offer publishing permissions; this sync needs only `instagram_basic`, `pages_show_list` and `pages_read_engagement`, plus `business_management` if the Page belongs to a business portfolio.
3. **Leave the app in Development mode.**
   No App Review or Business Verification is needed: an app gets Standard Access to every permission, which people with a role on the app (you, its admin) can grant for their own Page and account.
   ([Meta: access levels](https://developers.facebook.com/docs/graph-api/overview/access-levels), [app modes](https://developers.facebook.com/docs/development/build-and-test/app-modes))
4. **Make a short-lived user token.**
   Open the [Graph API Explorer](https://developers.facebook.com/tools/explorer/).
   Set **Meta App** to the app and **User or Page** to **User Token**.
   Under **Permissions**, add `instagram_basic`, `pages_show_list` and `pages_read_engagement` (and `business_management` if the Page belongs to a business portfolio) from **Add a Permission**.
   Choose **Generate Access Token**, and in Facebook's dialog choose the organisation's Page and Instagram account and allow access.
   If you have granted this app access before, the dialog offers to continue with the earlier grant: choose **Edit previous settings** instead, and tick both the Page and the Instagram account.
   Continuing reuses the earlier grant, and its token can lack `instagram_basic`, or `business_management` and with it every Page (seen on 2026-12-15).
   This token lasts about an hour.
5. **Check the token, and find the account id.**
   In the Explorer, with that token, run `GET me/accounts?fields=name,instagram_business_account`.
   The organisation's Page must show an `instagram_business_account` with an `id`: that number is `account_id` in `client.toml`.
   It is an id, not a secret.
   Check this before step 6, because extending a token does not add permissions:
   - the Page shows no `instagram_business_account`: the token lacks `instagram_basic` (or the Instagram account is not linked to the Page); reading posts then fails with code 100, subcode 33, "Object with ID ... does not exist, cannot be loaded due to missing permissions" (seen on 2026-12-15);
   - no Page at all: the token lacks `pages_show_list`, or `business_management` for a Page in a business portfolio.

   Either way, go back to step 4 and choose **Edit previous settings**.
   When the account is already connected to Chatwoot, its id is also the `instagram_id` of the Instagram inbox in Chatwoot's inbox list (`GET /api/v1/accounts/<account id>/inboxes`, as an administrator), but this check of the token still matters.
6. **Make it long-lived**, in one of two ways:
   - In the [Access Token Debugger](https://developers.facebook.com/tools/debug/accesstoken/), paste the token, choose **Debug**, then **Extend Access Token** at the bottom of the **Access Token Info** table.
     The long-lived token appears below that button, not in the box at the top, which still holds the short-lived one: copy it from there, and **Debug** it to see its **Expires** and **Data access expires** (below).
   - Or exchange it yourself with the app's id and secret (App settings > Basic), Meta's documented `oauth/access_token?grant_type=fb_exchange_token` request ([Meta: long-lived tokens](https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived)), from a file only you can read, so no token or secret is printed or put on a command line:

     ```sh
     install -m 600 /dev/null ~/.config/inbox-core/meta-app.env   # then add META_APP_ID=, META_APP_SECRET= and SHORT_LIVED_TOKEN= with an editor
     (set -a && . ~/.config/inbox-core/meta-app.env && set +a && python3 - <<'PY'
     import json, os, pathlib, urllib.parse, urllib.request
     def get(path, **query):
         url = f"https://graph.facebook.com/v27.0/{path}?{urllib.parse.urlencode(query)}"
         with urllib.request.urlopen(url, timeout=20) as reply:
             return json.load(reply)
     app_id, secret = os.environ["META_APP_ID"], os.environ["META_APP_SECRET"]
     token = get("oauth/access_token", grant_type="fb_exchange_token", client_id=app_id,
                 client_secret=secret, fb_exchange_token=os.environ["SHORT_LIVED_TOKEN"])["access_token"]
     info = get("debug_token", input_token=token, access_token=f"{app_id}|{secret}")["data"]
     env = pathlib.Path.home() / ".config/inbox-core/instagram.env"
     env.touch(mode=0o600)
     kept = [l for l in env.read_text().splitlines() if not l.startswith("INSTAGRAM_ACCESS_TOKEN=")]
     env.write_text("\n".join(kept + [f"INSTAGRAM_ACCESS_TOKEN={token}"]) + "\n")
     print("saved; expires_at", info.get("expires_at"), "data_access_expires_at",
           info.get("data_access_expires_at"), "scopes", info.get("scopes"))
     PY
     )
     ```

     It prints only the new token's expiry times (Unix seconds) and permissions; then delete the `SHORT_LIVED_TOKEN` line.

   The long-lived token has two dates, and the earlier one is when the sync stops working:
   - **Expires** (`expires_at`): when the token itself ends.
     Meta documents "about 60 days"; the token from `fb_exchange_token` on 2026-12-15 showed **Never** instead (`expires_at` 0, which Meta's [debug_token reference](https://developers.facebook.com/docs/graph-api/reference/debug_token) does not explain).
   - **Data access expires** (`data_access_expires_at`): when the token stops reading the person's data, though it is still valid.
     Meta sets it 90 days from when the person was last active in the app, and only that person's renewed consent (step 4 again) moves it ([Meta: data access expiration](https://developers.facebook.com/docs/facebook-login/auth-vs-data)); seen on 2026-12-15, 90 days from the token's making.

   Its **Scopes** must list the permissions from step 4.
7. **Store it, and nowhere else.**
   Put it in `~/.config/inbox-core/instagram.env` as `INSTAGRAM_ACCESS_TOKEN=...` (made with `install -m 600`, as in [Running it](#running-it); the exchange above does this), and, for the scheduled workflow, in the repository secret `INSTAGRAM_ACCESS_TOKEN`, from that file rather than by pasting it:

   ```sh
   (. ~/.config/inbox-core/instagram.env && printf %s "$INSTAGRAM_ACCESS_TOKEN" | gh secret set INSTAGRAM_ACCESS_TOKEN --repo <owner>/<repository>)
   ```

   Never put it in `client.toml`, a commit, an issue, a chat message or a screenshot.
   Store the extended token, not the one from step 4: a short-lived one saved by mistake works for an hour, then fails the next night's sync.
8. **Check it.**
   Run the sync: its first line reports how many posts the Instagram source read.
   The first run also settles how the token is sent: in an `Authorization` header, or, if Meta answers that it saw none, in the request's query instead (Meta documents the header for other Graph API calls but not this one); either way it is never printed.

**Renewing.**
Renew before the earlier of the token's two dates (step 6): with **Expires** at Never, that is **Data access expires**, about 90 days on; with an **Expires** date, about 60 days on.
Set a reminder about ten days before it, then repeat steps 4 to 7 and replace both stored values.
Once a token has expired it cannot be extended: "You can not use an expired token to request a long-lived token" ([Meta](https://developers.facebook.com/docs/facebook-login/guides/access-tokens/get-long-lived)).
Meta also warns that token lifetimes "may change without warning or expire early" ([Meta: access tokens](https://developers.facebook.com/docs/facebook-login/guides/access-tokens)); changing the Facebook account's password, removing the app from it, or a security event at Meta ends the token early.
A sync with an ended token fails with "Meta refused the access token" and writes nothing: the knowledge base stops changing until the token is replaced, upcoming events in it still expire on their own days, and nothing is ever announced late.

**A token that does not expire.**
Meta also offers system user tokens in a business portfolio (Business Settings, **System users**), which can be set never to expire.
They need the app and the Page in the same business portfolio, Meta recommends the expiring kind, and this sync has not been tried with one; the long-lived user token above is the documented path for reading one account's own posts.
A Page access token from `me/accounts` does not expire either, but Meta documents a user token for this call, so do not rely on a Page token.
([Meta: system users](https://developers.facebook.com/docs/marketing-api/system-users/install-apps-and-generate-tokens))

**Stopping.**
To end the sync's access at once, delete the app in the App Dashboard (or remove it from the Facebook account's connected apps and business integrations), and remove the stored token.

### Hand-written answers

A `markdown` source is a knowledge file written by a person, in the usual format.
Its entries come first in the file and win: a synced entry with the same id, or the same title ignoring case and accents, is dropped and listed in the report as replaced.
Use it for the questions visitors actually ask, titled as the question, with keywords; raw page sections are often too broad for a short reply.

An administrator can also edit or remove one of these answers in the console (Knowledge, "From your organisation's file").
The service writes nothing to the repository and holds no credential for it, so the change is kept in the approved answers instead, as the console's version of that entry, and used in the entry's place at once; a removal hides the entry the same way.
The file keeps its own text and the sync reads and writes it exactly as before: with no console version an answer behaves as described above, and the sync neither sees nor merges the console's versions.
The console's version stays in use when the file's text for the entry changes later (the row says the file has a newer one), and "Use the file's version" drops it.
If the file drops the entry, the console's version stays as an ordinary approved answer.
The export of the approved answers carries each console version under the file entry's id, so whoever keeps the repository can copy it back; entries removed in the console are named in the export's header.
After copying one back, drop the console's version, so the file is the one place the text lives again.

## How the sync gets the list

The sync job runs in GitHub Actions, away from the service that keeps the settings versions, so it asks the service for the list.

```text
nightly job ── GET /tab/sync/knowledge-sources, Authorization: Bearer <read key> ──► service
            ◄── { "version": 7, "sources": [ ... the running version's knowledge.sources ... ] } ──
```

- **Setup.** The host sets `INBOX_CORE_SYNC_READ_KEY` on the service (at least 32 random characters), and the repository gets the variable `KNOWLEDGE_SYNC_SOURCES_URL` (the service's public address with `/tab/sync/knowledge-sources`) and the secret `KNOWLEDGE_SYNC_READ_KEY` (the same value).
  The demo bundle and the multi-client host make the key themselves, one per stack or client, beside the tab secret, and keep it from then on: `demo.sh urls` prints the variable to set and the file that holds the key ([demo.md](demo.md#everything-you-can-open)), and so does `inbox-core-host status NAME` ([hosted.md](hosted.md#the-knowledge-sync-of-a-client)).
  Until the repository has both, the console says a source is read at the next nightly sync while the sync still reads the file, so set them as soon as the service has its key.
  The address sits under `/tab/` because the shipped proxies send only that prefix to the service; a deployment with a different proxy must route it too. Without the key the address answers 404 and the console says the sync reads only the organisation's file.
- **What goes over it.** Only the running version's `knowledge.sources`: ids, addresses, patterns and the Instagram account's numeric id and model name. A settings version never holds a secret (a version with text shaped like a key is refused when it is saved), so the list holds none, and everything else in the version stays in the service. The response is capped at 256 KiB.
- **What stays in the job.** The Instagram token, the Drive key and the key of the model that reads posts are still the job's own secrets and never go to the service, a settings version or the console. The read key only reads this one list; it cannot change a version or read anything else.
- **Why this is safe.** The key is sent only to an `https` address (a loopback address is allowed for a local stack) and never to a redirect's target. A wrong or missing key gets 401 without a hint, and the service compares keys in constant time. A change reaches answers only the way it did before: through the sync's pull request, the secret gate and the review of a person; the list only decides what the sync fetches, and the pull request body says which settings version it read.
- **When it cannot get the list.** After three tries like every source fetch, an unreachable service, a refused key, a 404 or 503, an answer in the wrong shape, a list the configuration rules refuse, or a list with no sources fails the run with that reason (never the key or the response), writes nothing and opens no pull request. It does not fall back to the file, because that would quietly bring back sources an administrator removed.
- **The rest of `[knowledge]`.** Only the sources come from the service. `phone_regions`, `allow` and the other settings still come from the file, as the gate has always read them.
- **A host that runs the sync by hand** sets `KNOWLEDGE_SYNC_SOURCES_URL` and `KNOWLEDGE_SYNC_READ_KEY` in its shell, or passes `--sources-url`, to read the console's list. With neither, `python -m inbox_core.knowledge sync --config client.toml --out knowledge.md` reads the file's own list, as it always has; the console then cannot change what that host fetches.

## The entries

Each heading with text under it becomes one entry:

- **id**: the source id and a hash of the page or document and the headings above the section, such as `site-3f9a1c0b2e`.
  The same section keeps the same id from one run to the next, so the pull request shows real changes; a moved page or a renamed heading shows as one entry removed and one added.
- **title**: the section's own heading.
  Text before the first heading is titled with the page or document.
- **keywords**: the headings above it and the page or document title.
- **url**: the page's or document's link, when `link_to_source` is on.
- **expires**: for an upcoming event from Instagram, its last day, written as an `Expires: YYYY-MM-DD` line after any `Keywords:` and `URL:` lines, and before any `Reply:` lines (see [`quick-replies.md`](quick-replies.md)).
  An answer never uses an entry after that day in the organisation's `delivery.timezone`, whichever retriever found it.
  The line is optional, and a reader older than it reads it as the first line of the entry's text, so a file with it still loads; upgrade the service before syncing an Instagram source, because an older one would keep showing an event after its day.

A section with under 20 characters of text is dropped, and a section whose text an earlier synced section already has (a block repeated on several pages) is kept once.
The file is checked by reading it back with `load_markdown_knowledge` before it is written.

## The secret gate

Every entry, hand-written ones included, is checked before anything is written, and one finding anywhere stops the whole sync.
It looks for:

- passwords, and lock, door, gate, PIN or Wi-Fi codes, written next to their value (in English and Vietnamese, with or without accents);
- access keys and tokens in well-known formats, and private key blocks;
- email addresses;
- phone numbers, found with `phonenumbers` in the formats of `phone_regions` (`["US"]` unless set) and in international format from anywhere;
- the client's own `deny` regular expressions, reported as `deny pattern 1`, `deny pattern 2` and so on;
- the same things in an entry's `Reply:` lines, and a reply that states a number, link or email address that its entry does not (`reply states a fact the entry does not`).

A finding names the source, the entry id and the rule, never the value or the entry's title, which may hold it:

```text
gate failed; nothing was written:
  source 'public-docs', entry public-docs-f53a457b00: lock or access code
```

The same goes for the rest of the report: a section `exclude_sections` left out is named by its page or document and its position, and a synced entry a hand-written answer replaced by its id.

Fix it at the source, exclude the section or document, or, for a value that is public on purpose (the organisation's own address or phone number), list it in `allow`.
The gate is deliberately strict: an ordinary sentence that trips it is cheaper to exclude than a door code is to recall.
It is a net, not a guarantee; the pull request review is the second check.

## Running it

```sh
python -m inbox_core.knowledge sync --config client.toml --out knowledge.md --summary summary.md
```

It prints, per source, what it read and left out, then the gate result and how many entries were added, changed and removed against the file already at `--out`.
`--summary` writes the same as Markdown, with every added, changed, removed, replaced and left-out item listed, for a pull request body.
It exits 0 when the file was written or already current, 1 when the gate refused, and 2 when the configuration or a source failed.
`--status status.json` writes the result as JSON for the tab's Knowledge view (ids, counts and the time only, never fetched text): per source what was read, kept, left out and refused by the gate, and whether the sync succeeded, was refused by the gate or failed.
A failed run keeps the last good per-source counts and records the failure beside them.
Set `INSTAGRAM_TOKEN_EXPIRES` (`YYYY-MM-DD`) to record when the Instagram token stops working; use the earlier of the token's two dates from Meta's Debug page (**Expires** can read Never, then use **Data access expires**).
The service reads the file named by `INBOX_CORE_KNOWLEDGE_STATUS`; the sync must run where the service can read it. Without that file the console still shows each source's loaded entries and, when the host sets `INBOX_CORE_KNOWLEDGE_CHANGED`, when the knowledge last changed; it cannot show failures or refusals.
Requests time out after 20 seconds and are retried twice with backoff on a dropped connection, a 429 or a 5xx.

An Instagram source reads its token from `INSTAGRAM_ACCESS_TOKEN`, and a `model` its provider key from the provider's own variable, such as `OPENROUTER_API_KEY`.
Keep them in a file only you can read under `~/.config/inbox-core/`, and load it for the one command:

```sh
install -m 600 /dev/null ~/.config/inbox-core/instagram.env   # then add INSTAGRAM_ACCESS_TOKEN=... with an editor
(set -a && . ~/.config/inbox-core/instagram.env && set +a && \
  python -m inbox_core.knowledge sync --config client.toml --out knowledge.md --summary summary.md)
```

Never put the token in `client.toml`, a command line, or a repository.

## The scheduled pull request

`.github/workflows/knowledge-sync.yml` runs the sync daily at 02:23 UTC and on demand, and is off until configured.
To turn it on for a repository that holds a client's configuration:

1. Set the repository variables `KNOWLEDGE_SYNC_CONFIG` (the configuration, such as `clients/acme/client.toml`) and `KNOWLEDGE_SYNC_OUT` (the knowledge file the service loads, such as `clients/acme/knowledge.md`).
2. Allow GitHub Actions to create pull requests: Settings > Actions > General > Workflow permissions, tick **Allow GitHub Actions to create and approve pull requests**, and save.
   It is off by default, and an organisation's own setting can hold it off.
   Without it every sync still runs and passes its gate, but its last step fails with "GitHub Actions is not permitted to create or approve pull requests", so no pull request ever opens; a run that is green up to that step and red on it is this.
   With `KNOWLEDGE_SYNC_TOKEN` (step 4) the pull request is opened with that token instead, and this setting does not matter.
3. To read the console's list of sources, set the repository variable `KNOWLEDGE_SYNC_SOURCES_URL` and the secret `KNOWLEDGE_SYNC_READ_KEY` ([How the sync gets the list](#how-the-sync-gets-the-list)); without them the sync reads the client file's list.
   Optionally, add the secret `GOOGLE_DRIVE_API_KEY`; for an Instagram source, the secret `INSTAGRAM_ACCESS_TOKEN`, and with a `model`, `OPENROUTER_API_KEY`.
4. Optionally, add the secret `KNOWLEDGE_SYNC_TOKEN`, a fine-grained token with contents and pull-request write access on the repository: pull requests opened with the workflow's own token do not start other workflows, so CI does not run on them without it.
   Without it, the pull request shows no checks at all, not failed ones; start each check the repository runs on a pull request by hand on the `knowledge-sync` branch before merging, such as an eval workflow with `gh workflow run <workflow file> --ref knowledge-sync`, and read its result on the branch's runs (`gh run list --branch knowledge-sync`).

Each run updates one pull request on the `knowledge-sync` branch, and opens none when nothing changed.
A failed run opens nothing.
Its job log names the source that failed; when the gate refused, its job summary also lists each source and entry that tripped it.
Merging the pull request deploys the new knowledge the same way as any other change to that repository.
For the demo's own shop, in this repository, that is a release tag that the server's GitOps agent pulls and smoke-tests ([`docs/aws.md`](aws.md#cut-a-release-that-deploys)).
For a client kept in its own repository, the server takes the merged commit on its next run when it follows the client's branch, or when someone names that commit with `set-client` ([aws.md](aws.md#follow-the-clients-branch), [hosted.md](hosted.md)).

A pull request puts the knowledge diff in git.
That is right for public website content; for a client whose configuration repository is public, keep the client's files in a private repository.
Instagram captions are de-identified before they reach the file, but they are still about the organisation's activities, often with children: keep a client with an Instagram source in a private repository.

## Hybrid search

With `knowledge.answering = "retrieval"` (the default) and an embedding model set, an answer is written from hybrid search rather than keyword search alone.
Two lists are fused by reciprocal rank, each adding `1 / (60 + place)` to an entry: the keyword (BM25) top 10, limited to passages over `knowledge.min_score` or a phrase match, and the top 10 entries by cosine similarity of their embeddings.
The best 3 go to the model, which still refuses when they do not answer the question, and the code checks still hold the reply.
There is no cosine cut-off: the scores of right matches and of unanswerable questions overlap for every model measured, so a threshold would drop right answers or keep wrong ones.
With no embedding model set, retrieval is keyword search alone, as before.

- **On the multi-client host.** `inbox-core-host` sets it for a client with the `gemini` route, to that client's own group `litellm_proxy/embedding-<name>` ([hosted.md](hosted.md#the-model-gateway)); a client without one keeps keyword search.
- **Setting.** `INBOX_CORE_EMBEDDING_MODEL` names the embedding model as a LiteLLM model, in the demo bundle the gateway route `litellm_proxy/embedding` (Gemini Embedding 2 by default, `DEMO_GEMINI_EMBEDDING_MODEL`), on the billed Gemini key.
  The setting is read when the service starts; the gateway decides which model serves the route, so the model changes with a gateway reload and no build or restart: the service notices the model the gateway names in its `x-litellm-model-name` response header (the response's own `model` field only repeats the group name), or a different vector size, answers from keyword passages meanwhile, and embeds every entry again within about a minute.
  `INBOX_CORE_EMBEDDING_TIMEOUT` (seconds, default 3) limits the call that embeds one question.
- **Vectors** live in memory only. They are made when the service starts, made again for every entry when the model changes, and one is added when an approved answer is saved.
  An entry that could not be embedded (a gateway still starting, an outage) is tried again about once a minute and is found by keywords meanwhile; with no vector at all, questions are not sent to the gateway.
- **When the call fails** or times out, the question is answered from keyword passages alone, as without hybrid search, and the service logs a warning, `embedding the question failed; answering from keyword passages` (the JSON log keeps the message text and not the exception type); nothing the visitor wrote is in the log. The groundedness eval counts these fallbacks and exits 1 when it had any.
- **Privacy.** Embedding sends each question's text, and each entry's text, to the embedding model's provider. Publish wording that names it before a client goes live ([privacy-policy-draft.md](privacy-policy-draft.md)).
- **Measuring.** `python -m inbox_core.evals groundedness --embedding-model litellm_proxy/embedding ...` runs the groundedness eval in hybrid mode, without the flag in keyword mode.
  Label a golden case with `entries = ["ENTRY-ID", ...]`, the entries that answer it; the run prints the top-3 hit rate, the share of labelled cases with one of them among the 3 passages given.
  `--max-answer-rate 0` turns a set of questions the knowledge cannot answer into a hand-off gate: it fails when any is answered.
  A run that fell back to keyword search for any question exits 1, because it did not measure hybrid.

## Not built

- A hosted index such as Amazon Bedrock Knowledge Bases behind the `Retriever` protocol.
  Embeddings are built: see [Hybrid search](#hybrid-search).
  The BM25 retriever matches words typed without accents; hand-written answers with keywords come before any of these.
- Other source types (Notion, Confluence, PDFs and Office files in a folder, a folder's subfolders, JavaScript-rendered pages) and connector platforms such as Airbyte.
- Drive resource keys, for files shared by link before 2021 that still need one.
