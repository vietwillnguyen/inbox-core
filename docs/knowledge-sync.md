# Keeping the knowledge base in sync with a website or a Drive folder

`python -m inbox_core.knowledge sync` builds a client's knowledge file from the public places its knowledge already lives: a website, a link-shared Google Drive folder, and a file of hand-written answers.
A scheduled GitHub Actions workflow runs it every night and opens a pull request with the change, so a person reviews every addition, edit and removal before it goes live.
Nothing in the knowledge base changes until that pull request is merged.

It needs the `knowledge-sync` extra (`httpx`, MarkItDown, `beautifulsoup4`, Protego), which the service itself never loads; `phonenumbers`, which the gate uses, is a core dependency, because every grounded answer is checked with it too:

```sh
uv add "inbox-core[knowledge-sync] @ git+https://github.com/vietwillnguyen/inbox-core@v0.1.0"
```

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

Sources live in the client configuration, beside the category table, in a `[knowledge]` section:

```toml
[knowledge]
phone_regions = ["US"]          # the formats phone numbers are looked for in (two-letter regions)
allow = ["hello@example.org"]   # values public on purpose, such as the published contact address
min_score = 5                   # optional: the retrieval score a passage needs before an answer uses it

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
id = "answers"
type = "markdown"
path = "knowledge/answers.md"    # relative to the configuration file
```

| Option | Applies to | Meaning |
|---|---|---|
| `id` | all | Lower-case letters, digits and hyphens. Prefixes every entry id the source makes. |
| `type` | all | `website`, `google_drive` or `markdown`. |
| `url` | website | The site, an absolute `https` URL. Only pages under it, on the same host, are read. |
| `folder` | google_drive | A link-shared folder's link or id. |
| `path` | markdown | A `## <id> <title>` knowledge file, relative to the configuration. |
| `include`, `exclude` | website, google_drive | Shell-style patterns, against each page's path or each document's name. A document `exclude` names is never downloaded. |
| `exclude_sections` | website, google_drive | Regular expressions, against every heading above a section and its own. Excluding a heading excludes everything under it. |
| `link_to_source` | website, google_drive | Whether entries carry the page's or document's link, which a reply may show with `delivery.show_sources`. On for a website, off for Drive. |

The configuration is validated when it is loaded, with every problem reported at once, and a problem never quotes a deny pattern or an allowed value.

Two `[knowledge]` settings are read when answering, not only when syncing:

- `allow` lists values public on purpose; with it set, the answer rules, which otherwise forbid any email address or phone number, let a reply give the organisation's own contact details when the context states them.
  Every grounded reply is also checked against it: a reply with an email address or phone number the list does not hold goes to a person, which covers knowledge written by hand that never passed the gate.
- `min_score` (optional, a number of at least 0) is how well a passage must match a question, in the retriever's BM25 units, before an answer may use it; below it the message goes to a person.
  A phrase match, a question that is exactly an entry's title or one of its keywords, is used whatever its score ([`design.md`](design.md)).
  The service's `default_handlers` and `python -m inbox_core.evals groundedness` read it; unset, they keep 2.0 and 1.0 as before, and an explicit `min_score` argument or `--min-score` flag wins over it.
  The `calibrate` command's answer sweep shows what each value would have let through.

### Websites

The site's `robots.txt` is read first (with Protego, which follows RFC 9309), for its `Sitemap:` lines and its rules; without it, `/sitemap.xml` is used, and a sitemap index is followed on the same host.
Every listed page under `url` that the rules allow and `include`/`exclude` keep is fetched; a listed page that answers 404 or 410 is left out like a deleted one.
Each page's `<main>` element (or `<body>`) is converted to Markdown with MarkItDown, after navigation, headers, footers, forms and scripts are removed.
An FAQ written as `<details><summary>` becomes a heading, so each question and its answer make one entry.
Images and link targets are dropped; link text stays.

Pages are fetched as they are served, without running JavaScript, so text a page fills in with a script is not seen.

### Google Drive folders

Only Google Docs are read, and Google converts them to Markdown itself; other files in the folder are listed as left out.
A line that is only bold text is a heading, since many Docs are written that way.
Subfolders are not read.

A source reads at most 50 pages or documents; a sitemap or folder with more fails the sync rather than truncating it, so narrow it with `include` or `exclude`.

With the `GOOGLE_DRIVE_API_KEY` environment variable set, the folder is listed and the Docs are exported through the Drive API v3, with the key sent in a header, never in a URL.
The key needs only the Drive API enabled on a Google Cloud project, works only for files shared with "Anyone with the link", and involves no Google sign-in.
Without a key, the folder's public embedded view and each Doc's public export link are used: this needs no credentials but depends on pages Google does not document, so set a key for anything that matters.

### Hand-written answers

A `markdown` source is a knowledge file written by a person, in the usual format.
Its entries come first in the file and win: a synced entry with the same id, or the same title ignoring case and accents, is dropped and listed in the report as replaced.
Use it for the questions visitors actually ask, titled as the question, with keywords; raw page sections are often too broad for a short reply.

## The entries

Each heading with text under it becomes one entry:

- **id**: the source id and a hash of the page or document and the headings above the section, such as `site-3f9a1c0b2e`.
  The same section keeps the same id from one run to the next, so the pull request shows real changes; a moved page or a renamed heading shows as one entry removed and one added.
- **title**: the section's own heading.
  Text before the first heading is titled with the page or document.
- **keywords**: the headings above it and the page or document title.
- **url**: the page's or document's link, when `link_to_source` is on.

A section with under 20 characters of text is dropped, and a section whose text an earlier synced section already has (a block repeated on several pages) is kept once.
The file is checked by reading it back with `load_markdown_knowledge` before it is written.

## The secret gate

Every entry, hand-written ones included, is checked before anything is written, and one finding anywhere stops the whole sync.
It looks for:

- passwords, and lock, door, gate, PIN or Wi-Fi codes, written next to their value (in English and Vietnamese, with or without accents);
- access keys and tokens in well-known formats, and private key blocks;
- email addresses;
- phone numbers, found with `phonenumbers` in the formats of `phone_regions` (`["US"]` unless set) and in international format from anywhere;
- the client's own `deny` regular expressions, reported as `deny pattern 1`, `deny pattern 2` and so on.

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
Requests time out after 20 seconds and are retried twice with backoff on a dropped connection, a 429 or a 5xx.

## The scheduled pull request

`.github/workflows/knowledge-sync.yml` runs the sync daily at 02:23 UTC and on demand, and is off until configured.
To turn it on for a repository that holds a client's configuration:

1. Set the repository variables `KNOWLEDGE_SYNC_CONFIG` (the configuration, such as `clients/acme/client.toml`) and `KNOWLEDGE_SYNC_OUT` (the knowledge file the service loads, such as `clients/acme/knowledge.md`).
2. Allow GitHub Actions to create pull requests (Settings > Actions > General > Workflow permissions).
3. Optionally, add the secret `GOOGLE_DRIVE_API_KEY`.
4. Optionally, add the secret `KNOWLEDGE_SYNC_TOKEN`, a fine-grained token with contents and pull-request write access on the repository: pull requests opened with the workflow's own token do not start other workflows, so CI does not run on them without it.

Each run updates one pull request on the `knowledge-sync` branch, and opens none when nothing changed.
A failed run opens nothing.
Its job log names the source that failed; when the gate refused, its job summary also lists each source and entry that tripped it.
Merging the pull request deploys the new knowledge the same way as any other change: for the demo, a release tag that the server's GitOps agent pulls and smoke-tests ([`docs/aws.md`](aws.md)).

A pull request puts the knowledge diff in git.
That is right for public website content; for a client whose configuration repository is public, keep the client's files in a private repository.

## Not built

- Embeddings, or a hosted index such as Amazon Bedrock Knowledge Bases behind the `Retriever` protocol, for questions worded differently from the page.
  The BM25 retriever now matches words typed without accents; hand-written answers with keywords come before any of these.
- Other source types (Notion, Confluence, PDFs and Office files in a folder, a folder's subfolders, JavaScript-rendered pages) and connector platforms such as Airbyte.
- Drive resource keys, for files shared by link before 2021 that still need one.
