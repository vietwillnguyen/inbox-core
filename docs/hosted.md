# The multi-client host

One server runs one shared Chatwoot and one inbox-core service per client.
A client is added, paused or removed while the server runs.
Nothing about a client is in Terraform, in an image or in the server's user data.
[`deploy/demo`](../deploy/demo) stays as the copyable single-client reference.

This is the third of four parts.
It adds the shared model gateway (each client has its own model key, routes and daily cap) and the backups, checks and alerts of each client.
The gateway's spend watch sends each client's spend alerts; the host's own spend alerts and the cost in its reports wait for a command (`SPEND_COMMAND`) that nothing sets yet ([Spend and cost](#spend-and-cost)).
It does not yet move the public demo and the Vietnam Hearts Portal onto the gateway.

## What runs where

| Piece | Where it lives | Changes by |
| --- | --- | --- |
| Server, role, DNS, tunnel | `deploy/hosted/aws` (Terraform) | `terraform apply`, rarely |
| Settings and secrets | Parameter Store under `/inbox-core/hosted` | `aws ssm put-parameter` |
| Clients | `clients/<name>/` in a private repository | a commit to that repository |
| Software | release tags of this repository | pushing a tag |

The server runs one Chatwoot Community Edition with an account per client.
Each client's inbox-core service is its own Docker Compose project (`ic-<name>`) on the shared network `inbox-core-hosted`, with its own data volume, keys, settings and Chatwoot account.
All of them use one image per release.
A proxy (Traefik) reads its routes from a watched folder, so a client's route appears and disappears without a restart.
Only the client's tab and console page are public; its webhook, `/healthz` and `/metrics` are not.
One LiteLLM gateway, shared by every client and never published outside the network, serves the models (see [the model gateway](#the-model-gateway)).
One Zalo relay, its own Compose project on the same network, carries Zalo for every client that joins it (see [the Zalo relay](#the-zalo-relay)).

Chatwoot's Settings list carries one **inbox-core** entry that opens the signed-in account's own console ([the Settings entry](chatwoot.md#the-settings-entry)).
There is one Chatwoot, so one dashboard script serves every account: each client's seed adds that account's console address (`https://<tab host>/tab?console=1`) to the installation setting `DASHBOARD_SCRIPTS`, keeping the others, and `remove` takes it out.
An account is matched by its id in the page's address, so a client sees the entry only in its own account, and it opens only its own service; the console's administrator check refuses everyone else.
A paused client keeps its entry until it is resumed or removed.
The same script signs each agent in to the tab and the console with no pasted token ([Signing in without a paste](chatwoot.md#signing-in-without-a-paste)): it answers only a frame at exactly the origin of the open account's console address, so a frame of one client is never given a token on another client's account, and the paste form is the fallback.
That is the one place the script calls a Chatwoot API or reads a cookie; adding the entry does neither.
After a Chatwoot upgrade, run the browser check (`tests/browser_entry.py`; `deploy/tests/hosted_e2e.sh` runs it when Playwright is installed).

**The list is public.** Chatwoot serves the dashboard script on every page, the public sign-in page included, so anyone who opens the shared Chatwoot can read each hosted client's console host beside its Chatwoot account id.
The hosts are one label per client under the wildcard domain, which neither DNS nor the wildcard certificate otherwise lists, so this reveals which clients the host serves.
The hosts carry no credential, and each console still needs that account's administrator sign-in.
Keeping the list private would need one console host routed by account id; that is not built.

## Terraform

`deploy/hosted/aws` is a root configuration for the project's one Region, `ap-southeast-2`.
Its user data names five things and never changes when a client does:
the Region, the Parameter Store prefix, the release tag pattern, the client repository and the parameter holding that repository's read-only deploy key.
The instance role may read `/inbox-core/hosted/*` and nothing else.
One wildcard DNS record and one tunnel rule (`*.<client_domain>`) give each client's tab its own host name, so adding a client changes no DNS.
`terraform test` proves the user data is the same whatever the host settings are, and that no resource is per client.

The wildcard record is proxied by Cloudflare.
Its free certificate covers one label under the zone, so set `client_domain` to the zone itself (`example.com`) and give each client a tab host such as `alpha.example.com`.
A deeper parent (`clients.example.com`) works only with Cloudflare's Advanced Certificate Manager.
`hosting.toml` requires the tab host to be exactly one label under `client_domain`.
The wildcard also sends any other name under the zone to the stack, which answers 404 to every host no client or Chatwoot route names.

## Parameters

| Parameter | Holds |
| --- | --- |
| `host/CHAT_HOST`, `host/DOMAIN` | the chat host name and the wildcard's parent (Terraform writes them) |
| `host/SUPER_ADMIN_EMAIL`, `host/PRODUCT_NAME`, `host/PRODUCT_LOGO_URL`, `host/BRAND_URL` | the installation's administrator and brand |
| `host/ALERT_URL` | VN Labs' Discord webhook, a secret Terraform writes ([Alerts and reports](#alerts-and-reports)) |
| `host/LIST_BRANCH`, `host/LIST_COMMIT` | which commit of the client list to read (default: newest of `main`) |
| `host/TUNNEL` | `off` to run without the tunnel |
| `host/GEMINI_API_KEY`, `host/OPENROUTER_API_KEY` | the billed provider keys the gateway uses for a client that has none of its own |
| `host/DEFAULT_ROUTES`, `host/DEFAULT_DAILY_CAP_USD` | the routes (default `gemini,openrouter`, first route first) and daily cap in US dollars (default 1) of a client whose `hosting.toml` sets none |
| `host/SPEND_ALERT_URL`, `host/GATEWAY_DAILY_BUDGET_USD` | the Discord webhook for spend alerts of a client with none of its own, and the gateway's own daily budget for calls made with its master key (default 5) |
| `host/STAND_IN_ROUTES` | `on` lets a client use the `stand-in` route, which is not a model: tests only |
| `installation/*` | Meta, Instagram, Google and mail settings for the installation seed and Chatwoot, plus the tunnel token |
| `clients/<name>/INBOX_CORE_*` | that client's service settings; `INBOX_CORE_MODEL_API_KEY` is required before it can be added: it is the client's gateway key and must look like `sk-...` (at least 16 characters). A notification address in the client's settings cannot read these: its secret is typed in the console ([docs/chatwoot.md](chatwoot.md#chatwoot-and-the-secret-store)) |
| `clients/<name>/GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `SPEND_ALERT_URL` | optional: this client's own provider keys (so its spend is billed to them) and the Discord webhook for its spend alerts |
| `clients/<name>/ZALO_BOT_TOKEN` | optional: the client's Zalo Bot token, read by `zalo add NAME bot` and never given to the client's service |
| `host/ZALO_HOST` | the Zalo relay's public name, one label under `DOMAIN`; unset, the relay does not run |
| `zalo/*` | the relay's settings ([docs/zalo.md](zalo.md#settings)): `ZALO_APP_ID`, `ZALO_APP_SECRET` and `ZALO_OA_SECRET` for the Official Account app, `ZALO_MEDIA_HOSTS`; they win over the host's defaults |
| `client-repo-deploy-key` | the read-only deploy key of the client repository |

A client whose model key is not set yet waits; nothing is made for it.

## The client list

```text
clients/<name>/client.toml      the organisation's configuration
clients/<name>/knowledge.md     its knowledge
clients/<name>/golden.toml      its tests, when it has them (optional)
clients/<name>/hosting.toml     how it is hosted
```

`hosting.toml` is always read from the list's current commit:

```toml
[chatwoot]
account_name = "Alpine Hiking Club"
admin_email = "admin@alpine.example.com"   # the account's own administrator
handoff_email = ""                          # who handoffs go to (default: the administrator)
site_origin = "https://club.example.org"    # restricts the widget to this site (default: the tab host)

[tab]
host = "alpine.example.com"

[source]                                    # omit to read the files from the list itself
repository = "git@example.com:org/alpine.git"
directory = ""
commit = "<40 hex digits>"                  # or branch = "main", not both
knowledge = "knowledge.md"

[modes]
default = "draft"                           # off, draft or auto
[modes.channels]
email = "auto"
[modes.inboxes]
7 = "off"

[retention]
days = 30
audit_days = 400                            # audit records, 62 to 3650 days (400 unless set)

[limits]
daily_cap_usd = 5                           # this client's own daily model cap, in US dollars
routes = ["gemini", "openrouter"]           # first route first; gemini and openrouter are billed
```

`[modes]` and `set-mode` are the host's override: they apply over the live version of the client's settings, whoever last changed it.
The service returns the override as `overrides` in its settings view; the console's Channels page shows it as a sentence on each inbox row it covers ([the console](chatwoot.md#the-console)).
`set-mode NAME default` drops only what `set-mode` set, and a mode that `hosting.toml` `[modes]` names still applies until it is removed from the list.

A client's files (`client.toml` and its knowledge) are read at a full commit id, fetched by that id so git checks every object, and checked with the same check as the demo's `client_info.py check` before the service is touched.
A branch is followed only when `source.branch` or `follow-client` says so.

A client's tests are a file, `golden.toml`, beside its `client.toml` in the same directory (the folder in the list, or `source.directory` of the client's own repository).
When the commit has one, the host takes it with the other files and names it to the service as `INBOX_CORE_GOLDEN`; a client that never had one starts with the Test page's empty state, as before, and a commit that drops a file imported earlier leaves the tests the console holds as they are.
It is read when the service starts on the commit, so a changed file needs no rebuild: the next start imports it as a new settings version from file.
A file over 1 MiB, a link or a file that cannot be read is left out with the reason in the host's log, and the deploy goes on; a file that cannot be read by the service or does not fit the settings is reported to the operator by its kind of problem, never its text, and changes nothing.

### Settings changed in the console

Each client's administrators change its settings in the console while its service runs ([chatwoot.md](chatwoot.md#settings-you-can-change-while-it-runs)).
The versions live in that client's own database, on its own data volume, so they are separate for every client and the host holds none.

- **A release or restart never replaces the live version.** The host recreates a client's container and keeps its volume, and the service starts on the newest version it can build.
- **A new commit of the client's settings is a new version.** A changed `client.toml` at the new commit is imported at the next start as the next version, shown in History as from file; a comment-only change adds nothing, and a console change made since is kept as the version before it; the golden cases saved in the console carry into the new version.
- **A changed test file replaces the console's tests.** A changed `golden.toml` at the new commit is imported at the next start as the next version, from file; its tests replace the ones kept in the console, and the earlier ones stay in History to restore. The Test page says which tests came from the file and when, and says this rule.
- **The channel check asks the service.** The known questions come from the running service's live settings, not from the file at the commit.
- **Backups carry the versions.** A client's archive holds its service data, whose database has every version and its history, so `restore client` brings them back with the conversations, and imports the mounted file afterwards only if it differs from the last file the restored history imported.

### The knowledge sync of a client

A client's nightly knowledge sync reads the sources saved in its console from the client's own service, with a read key of that client's ([knowledge-sync.md](knowledge-sync.md#how-the-sync-gets-the-list)).
The host makes the key with the client's other secrets when it adds the client, keeps it in the client's `secrets.env` as `INBOX_CORE_SYNC_READ_KEY`, and gives it to the service; a client added before the key existed gets one the next time its service is given its settings (a release, a commit of its files, a resume), and it is never replaced.
No other client's key reads its sources.
`inbox-core-host status NAME` prints what the repository that syncs the client's knowledge sets:

```text
  sync url: https://alpine.example.com/tab/sync/knowledge-sources (the variable KNOWLEDGE_SYNC_SOURCES_URL of the repository that syncs its knowledge)
  sync key: INBOX_CORE_SYNC_READ_KEY in /var/lib/inbox-core-host/clients/alpine/secrets.env (that repository's secret KNOWLEDGE_SYNC_READ_KEY)
```

`add` logs the same two lines.
The key itself is never printed: copy it from that file into the repository's secret, and nowhere else.
The client's console says a source is read at the next nightly sync once its service has the key, so set the two the same day.
A client's archive holds its `secrets.env`, so `restore client` keeps the key; an archive made before the key existed gets a new one, and the repository's secret then needs the new value.
The agent is the copy `bootstrap.sh` installed ([What `run` does not change](#what-run-does-not-change)), so a host made before this runs `bootstrap.sh` again from the checked-out release before its clients get keys.

## The model gateway

One LiteLLM gateway runs beside the shared Chatwoot.
Each client has one model group, `assistant-<name>`, whose routes are the client's `limits.routes`, and one gateway key limited to that group.
The key is the client's `INBOX_CORE_MODEL_API_KEY` from Parameter Store, so a client's service never holds a provider key, and a key can reach no other client's group.

- **Routes and keys change at run time.** Routes are LiteLLM's stored models, kept in the gateway's database, so adding a client or changing its routes, cap or key restarts nothing but, for a new key, that client's own service.
  A change is added before anything is taken away: the new routes are added ahead of the old ones, each new route is called once by itself, then the group is called once with the client's key.
  If a route does not answer, the new routes and key are removed and the old order serves as before; if it does, the old ones are removed.
  A partial update of a stored model drops its order, which is why a change is a new set of routes and not an edit.
- **A model change is checked on the client's channels.** Once the old routes are gone, a change to a client's routes or key, by `run` or by `reload-models`, is followed by the smoke test with `--models` for that client alone, which fails a message no model route classified.
  It runs after the old routes are gone because until then they answer behind the new ones, and a route can answer the gateway's call yet classify nothing.
  If the test fails, the model settings that last passed (routes and key) are put back the same way and checked again: the outcome is `reverted`, or `revert-failed` when they fail too or none are kept, and VN Labs hears it with the routes of the refused change and which of its keys were new.
  The cap stays as it is set now, so putting settings back never raises a cap.
  `run` then leaves the refused settings alone until they change; `reload-models` tries them again at once.
  A change to the cap alone is not checked, and a paused client's change waits until it is resumed.
- **A daily cap per client.** `spend_cap.py` counts the cost of every call under the client named in its key's metadata, in a Redis key of its own, and refuses calls once the client's cap is reached.
  The window starts at the client's first spend and lasts 24 hours.
  If Redis cannot be read, the call is refused: the cap never lets spend through unseen.
  A client key with no cap is refused too.
- **Spend is recorded by client.** The gateway sets the `client:<name>` tag from the key and replaces any `client:` tag a caller sends, so a client cannot move its cost onto another.
  The gateway's records hold no message text: a trigger empties the prompt and the reply, and provider error text is withheld from its logs.
  `spend-watch` sends each client's 50% and 80% alerts to its own `SPEND_ALERT_URL`, its daily summary, and, on the first day of a month, the month's cost.
- **Only billed routes for live bots.** A client may use `gemini` or `openrouter`; a free model is refused.
  Free models are for evals on test cases, never for a client's visitors.

`inbox-core-host reload-models NAME` applies one client's routes, cap and key now, checks its channels with the smoke test with `--models` even when nothing changed, ends non-zero when the change is put back, and prints, as the demo's `reload-models` does, `assistant-<name>: <routes in order>` then `the gateway serves, first route first:` and one `  order N  <route>  <model>` line per route.
`inbox-core-host spend NAME` prints a client's spend in the cap's window and the last 7 days, and `spend --monthly [YYYY-MM]` every client's cost in a month.
A call refused at the gateway's door (a key asking for another client's group) never reaches a route, so it is recorded under no client.

The public demo and the Vietnam Hearts Portal are not on this gateway yet: the demo keeps its own, and both become clients of this gateway when the demo moves onto the host.
The demo's routes still accept free OpenRouter slugs until then.

## The Zalo relay

One [Zalo relay](zalo.md) carries Zalo for every client that joins it.
It is a Compose project of its own ([`compose.zalo.yaml`](../deploy/hosted/compose.zalo.yaml)) on the shared network, runs the host's release image, and keeps its clients, their encrypted Zalo tokens and its queue in its own volume.
The host setting `ZALO_HOST` turns it on: one name under `DOMAIN`, such as `zalo.example.com`, that is neither the chat host nor a client's tab host.
The wildcard record and tunnel rule already send that name to the proxy, so it needs no DNS or Terraform change.

Only Zalo's three routes are public on that name: `POST /zalo/bot/<client>`, `POST /zalo/oa/webhook` and `GET /zalo/oa/callback`.
Chatwoot posts to the relay's inbox webhook inside the network, and the relay's `/admin/...` and `/healthz` are reached only from inside its container; every other path on the name gets the 404 page.
The host makes the relay's admin token and encryption keys once and keeps them in its state folder, as it does a client's.
The parameters under `zalo/` are the relay's settings.

`run`, `install` and `release` keep the relay as Parameter Store and the host's release say, and restart nothing else for it.
A changed setting, host name or release recreates the relay and checks it: it answers inside, Chatwoot reaches its webhook, Zalo's three routes reach it through the proxy, and nothing else of it is public.
A change that fails the check is put back at once and is not tried again until something changes; VN Labs hears either way.
With `ZALO_HOST` unset the relay is stopped and its routes are removed; its data stays for when it is set again.

A client joins while everything runs.
`inbox-core-host zalo add NAME bot` reads the client's Zalo Bot token from `clients/<name>/ZALO_BOT_TOKEN`; `zalo add NAME oa` prints the approval link for the Official Account's administrator, which works for 30 minutes and once.
The relay makes an inbox named Zalo in the client's own Chatwoot account and gives it the client's assistant; `set-mode NAME MODE --channel zalo` sets how the assistant answers there.
Before the first Official Account joins, set the app's webhook address to `https://<ZALO_HOST>/zalo/oa/webhook` and its callback address to `https://<ZALO_HOST>/zalo/oa/callback` in Zalo's developer console, and put the app's three settings under `zalo/`.
`zalo status` shows the relay's health and clients, and `watch` tells VN Labs when the relay stops answering, a client waits for its webhook or approval, or a message gave up, and when that clears.

Changing `ZALO_HOST` later does not move what Zalo already has: a bot's webhook moves to the new name with `zalo resume NAME`, and the Official Account app's addresses are changed in Zalo's console.
The relay's data is not backed up; if it is lost, each client joins again.
`restore chatwoot` holds the relay stopped, because the relay's record of each client's inbox and of each customer's conversation is newer than the restored Chatwoot, whose ids it could reuse for other conversations.
`zalo reset --yes` deletes the relay's data and starts it empty, keeping its admin token and keys; each client then joins again, and its earlier Zalo inbox stays in Chatwoot with its conversations.

## Commands

`inbox-core-host` runs as root on the server; a timer runs `run` every five minutes.

| Command | Does |
| --- | --- |
| `run` | installs what is missing, reads the list, adds listed clients that have a model key, applies their changes, rolls out a newer release; a client missing from the list is paused, never deleted |
| `add NAME`, `pause NAME`, `resume NAME` | one client |
| `seed NAME` | runs the client's Chatwoot account seed again, so a Messenger, Instagram, WhatsApp or email inbox connected since gets the bot; `run` also reseeds a client whenever its files or `hosting.toml` change |
| `remove NAME [--yes]` | deletes its service, volume, route and Chatwoot account; asks first |
| `erase NAME CONTACT...` | erases one person on request in that client alone, by Chatwoot contact id, even while it is paused ([erase-one-person.md](erase-one-person.md)) |
| `set-mode NAME off\|draft\|auto\|default [--channel KIND \| --inbox ID]` | delivery mode from now on |
| `set-client NAME COMMIT` | runs its files at another full commit; stops following a branch; refused while the client is paused (resume it first) |
| `follow-client NAME BRANCH\|off\|default` | runs the newest commit of a branch, checked on every run |
| `set-list COMMIT`, `follow-list BRANCH\|default` | which commit of the list to read |
| `release TAG [--client NAME]`, `rollback NAME` | releases client by client, or one client alone as a canary (the host's own release is left as it was); rolls one client back alone. A canary that fails holds its tag: `run` does not roll it out to the other clients, `status` shows the hold, and `release TAG` for every client or a newer tag lifts it |
| `reload-models NAME` | applies the client's routes, cap and key at once through the gateway's stored models; the routes, then the client's channels (the smoke test with `--models`), are checked, and the settings that last passed are put back on failure; refused for a paused client |
| `spend NAME`, `spend --monthly [YYYY-MM]` | the model spend of one client, or every client's cost in a month |
| `status [NAME]`, `sign-in NAME` | what runs and at which commit, mode, release and model routes, and what the repository that syncs a client's knowledge sets ([The knowledge sync of a client](#the-knowledge-sync-of-a-client)) |
| `zalo status`, `zalo add NAME bot\|oa`, `zalo approval NAME` | the Zalo relay's health and clients; a client joins it by its Zalo Bot or its Official Account, whose administrator's approval link is printed (`approval` prints a fresh one) |
| `zalo pause NAME`, `zalo resume NAME`, `zalo retry`, `zalo reset [--yes]` | one client in the relay; every message that gave up tried again; the relay's data deleted and the relay started empty (asks first) |

Every change to one client is gated on that client alone: its service is recreated, its health is checked inside, and its public routes are checked through the proxy.
If the gate fails, the files, settings and image are put back, the client is brought up as it was, and nothing is done to any other client.
A followed commit that fails three times is not tried again until a newer one.
Only a client's own `hosting.toml` and files count as a change to it, so a list commit about another client restarts nothing.

## What `run` does not change

`run` reads the client list and the release tags; it does not touch the shared stack.
A change under `installation/` or `host/CHAT_HOST`, or a release that changes `compose.shared.yaml` (a Chatwoot upgrade, which needs its database prepared), reaches the server only when you run `inbox-core-host install` on it.
The agent itself is the copy `bootstrap.sh` installed: a fixed `inbox-core-host` reaches the server by running `deploy/hosted/bootstrap.sh` again from the checked-out release (it changes nothing else).
The host's release, which a client added later starts on, moves to a tag only once a client runs it, so a tag that fails every client changes nothing for new ones.
A changed `account_name` renames the client's account in place, found by the id the first seed kept.
A changed `admin_email` makes the new person the account's administrator, also when they were already a member.
Once the change has passed its gate the earlier administrator leaves the account and, when they belong to no other, their sign-in is deleted; they stay as an agent while they are the `handoff_email`.
A refused change leaves the earlier administrator untouched.
A client's account name, administrator and tab host must differ from every other client's: `add` and every change refuse a `hosting.toml` that repeats one.

## Backups, checks and alerts

### Backups

Every six hours a timer runs `inbox-core-host backup`.
It writes two kinds of archive to the bucket that [`deploy/hosted/aws`](../deploy/hosted/aws) creates, under the `hosted/` prefix:

| Archive | Under | Holds |
| --- | --- | --- |
| Chatwoot, whole | `hosted/chatwoot/` | the shared database and the shared files, with their settings |
| One client | `hosted/clients/<name>/` | its service data (with every version of its settings and their history), its audit records, its generated secrets and people, its Chatwoot tokens, and its run-time settings (modes, commit, followed branch) |

The bucket keeps the rules of the demo's: the project's Region (`ap-southeast-2`), server-side encryption, TLS only, no delete by the server, and 30 days.
The host reads the bucket's name from the host setting `BACKUP_BUCKET`, which Terraform writes to Parameter Store.
A backup is checked as it is written (a manifest with a digest of every member), and an archive that is damaged, from another client or from another kind is refused when it is read.
`inbox-core-host backups [chatwoot|NAME]` lists what is kept.

### Restoring

`inbox-core-host restore client NAME FILE|KEY|latest [--yes]` puts one client back alone.
It stops that client, restores its data, secrets and settings, runs its gate, and rolls back to what it held before when the gate fails; the other clients are not restarted.
It refuses an archive made for another Chatwoot account.

`inbox-core-host restore chatwoot FILE|KEY|latest [--yes]` puts the shared Chatwoot back.
**This rolls back every client:** every client's conversations, contacts and inboxes return to the moment of the backup, and every service is stopped while it happens.
A client added after that moment has no account in the restored database.
The host pauses it, forgets its account id and tells VN Labs; remove it, then add it again (`remove NAME`, then `add NAME`).
The host also moves the account id counter past every id a client has or had, so a new client never takes an id a paused client held.
A client removed after that moment has its account brought back by the restore; the host deletes it again.
After the database is back the host runs Chatwoot's own migrations, so a backup from an older Chatwoot works.
Work that Chatwoot had queued is dropped, because it names records of the database being replaced.
A backup from a newer Chatwoot than the host's is refused before anything is stopped.
Each restore first keeps what was there in a file of its own, `before-restore-<time>.tar` (a client's folder) or `before-restore-chatwoot-<time>.tar` (the state folder), never over an earlier one.
When what is there cannot be kept (a damaged database is the usual reason to restore) the host asks again, and `--yes` answers it; a restore that then fails its gate cannot be undone.
A restore that fails after the clients were stopped leaves them stopped and tells VN Labs.
It also holds the Zalo relay stopped until `zalo reset` ([the Zalo relay](#the-zalo-relay)).

### Moving a demo onto the host

`inbox-core-host restore demo NAME FILE|KEY|latest [--yes]` makes a single-client demo ([demo.md](demo.md)) the client `NAME` of this host, from the archive `demo.sh backup` or the demo server's own backup wrote.
The client then has its demo's conversations, contacts, stored files, connected inboxes, settings versions, answers and audit records, on the same website chat code and the same generated keys.

A demo's conversations come only with its whole Chatwoot database, so this replaces the shared Chatwoot.
**It is refused while any other client is on the host,** one whose `add` did not finish included: move the demo first, or `remove` the others and `add` them again afterwards, which starts them empty.

1. Put the client in the list with the `client.toml` the demo ran (the organisation's name must be the same), and let the host add it.
   In its `hosting.toml`, set `retention.days` to at least as long as the demo's conversations must be kept: it applies as soon as the client starts on them, and 30 days are kept unless it is set, whatever the demo's `DEMO_RESET_DAYS` was.
   A number under `[modes.inboxes]` must be the inbox's number in the demo.
2. On the demo's server, run `inbox-core-deploy pause`, then `inbox-core-deploy backup` ([aws.md](aws.md#replace-the-instance-keeping-its-data)).
3. Stop the demo right after, since messages that arrive there later are not in the backup, and keep it stopped.
   Stop its instance ([aws.md](aws.md#teardown)), or run `demo.sh down` on another kind of server; both keep its data, so starting it again is the way back.
   `pause` only holds its deploys: a demo that still runs would fetch and answer the same Gmail inbox as the client.
4. Copy the archive to `hosted/demo/` in the host's backup bucket, or onto the server.
5. Run `inbox-core-host restore demo NAME latest`, or name the key or the file.
6. Run `inbox-core-host backup`: the earlier backups are of the Chatwoot it replaced.

These are refused before anything is stopped: an archive that is damaged, of another organisation, from a newer Chatwoot or with more than one account; a client that is not added or is paused; and a host where Chatwoot is still deleting what a removed client had.
What was there is first kept in the two `before-restore` files named above, and is put back when the client does not pass its gate on the demo's data; VN Labs hears either way.
Chatwoot's queued work is dropped and the Zalo relay is held, as by a Chatwoot restore.

- The demo's administrator stays an administrator of the account, with the demo's password, and may be the client's `admin_email`; the file `sign-in NAME` names then holds that password.
  They are no longer a super admin, who can reach every client, unless `host/SUPER_ADMIN_EMAIL` names them: that person is the only one.
  Anyone else the demo had keeps the password they had there, which no file on the host holds.
- The delivery mode is the host's: `hosting.toml` and `set-mode`, not the demo's `DEMO_MODE` settings.
  A mode `set-mode --inbox` set before the move is dropped, because the demo's inboxes have other numbers: set it again with the inbox's number in the demo.
- The demo's settings on its server (model keys, alert address, mail) are not in its archive: the client's are its parameters.
- A Messenger, Instagram, WhatsApp or email inbox comes with its tokens, but Meta and Google send to the chat host's name: when it is not the demo's, set their callback addresses to the new one ([chatwoot.md](chatwoot.md)).
- Anyone erased since the backup was taken comes back with it: erase them again ([erase-one-person.md](erase-one-person.md#3-tell-them-and-record-that-you-did)).

### Recovery onto a replacement server

Recovery onto a replacement server is not supported yet.
`restore client` and `restore chatwoot` put a backup back on the host that made it.
A new host creates new Chatwoot accounts and new secrets, so `restore client` refuses a backup whose account id is not the client's now, and the shared database and the clients' secrets would have to come back together.
Until that is built, a lost server means adding the clients again from the list, and every settings version and every approved-answers version saved in the console is lost with it, since each lives only on its client's data volume.
Before a planned move, export each version you need from History as TOML (`GET /tab/assistant/settings/versions/N/export`) into the client's repository and name that commit in the list.
Approved answers export as Markdown (`GET /tab/assistant/answers/versions/N/export`), which is the same file format as the hand-written answers file.
The export holds the settings only: the golden cases saved with a version come back only through a backup and restore.

### Checks

Each client has a check of its channels every day (07:00 UTC) and after each change to it (a new release, a changed mode, a changed commit or a restore).
The check is the demo's smoke test, run for that client alone against its own Chatwoot account, asking the known questions of the settings its service runs now ([Settings changed in the console](#settings-changed-in-the-console)).
A change to a client's model routes or key is checked by its own gate instead, with `--models` ([the model gateway](#the-model-gateway)), and its outcome is the change's, not a check's; a change to the cap alone is not checked.
VN Labs hears an outcome again only when its words change, so the same failure, or the same pass, is told once.
The other clients are still checked.

### Alerts and reports

| To | What |
| --- | --- |
| the client's own webhook, the parameter `clients/<name>/INBOX_CORE_ALERT_URL` | hand-offs and held drafts (sent by the service itself), a daily summary and a monthly report of messages (sent by the host), and spend at 50 and 80 percent of its daily cap, only once `SPEND_COMMAND` is set |
| the client's `clients/<name>/SPEND_ALERT_URL`, else `host/SPEND_ALERT_URL` | what the gateway's spend watch sends: 50 and 80 percent alerts, its own daily summary with the cost and, on the first day of a month, the month's cost |
| VN Labs' webhook, the secret parameter `host/ALERT_URL` | each client's deploy, backup, restore and check outcome, and the host's memory or disk above 80 percent, and when it recovers |

Terraform writes `host/ALERT_URL` and keeps the webhook in no file, plan or state: give it in the environment of one `terraform apply` with `alert_url_version = 1` in `terraform.tfvars`.

```bash
read -rs TF_VAR_alert_url && export TF_VAR_alert_url    # paste the webhook's address; it is not shown
terraform apply
unset TF_VAR_alert_url
```

A later apply needs no webhook and leaves the parameter as it is.
To replace it, raise `alert_url_version` by one and give the new address the same way.
Raising it with no address fails and leaves the old webhook in place, but Terraform counts that version as written: raise it once more when you give the address.
A secret parameter put there by hand earlier is taken over by the first apply.
Do not `terraform import` it: that stores the webhook in the state.

Both addresses must be Discord webhooks (the address or the `discord://` form); the host posts Discord's JSON to them.
A client's address of another kind is told to VN Labs once and nothing is sent to it.
The names `chatwoot` and `zalo` are reserved for the shared Chatwoot and the Zalo relay and cannot be a client's.
The daily summary and the monthly report count messages, answered, held, handed off and drafts sent as written, from the client's audit records and its own store, leaving the host's own check messages out, and give the cost as the spend reading gives it.
An alert carries a fixed phrase, a name and numbers; it never carries message text or a client's knowledge.

### Spend and cost

The host reads spend through `SPEND_COMMAND NAME today|YYYY-MM-DD|YYYY-MM`, which prints US dollars.
The shared gateway keeps the records, but until a command that reads them into this form is set, a client gets no spend alerts here and its reports say the cost is not available.
The cost is the spend as the command reads it, so it includes what the host's own checks cost; the message counts leave the checks out.
The gateway's spend watch already sends each client's 50 and 80 percent alerts, so the host's own spend alerts stay off until one reading of spend serves both and the two do not tell the client twice.

### Uptime

The address of a client's tab is checked by something outside this repository: the repository's Actions logs are public, and an address in one would be too.
`UPTIME_URLS` and its workflow belong to the demo only.
It runs in the private client repository, whose `clients/` folders already name every tab host, so a client added to the list is checked from the next run with no setting to change.
The repository's own workflow, a copy of [`deploy/uptime/hosted-uptime.yml`](../deploy/uptime/hosted-uptime.yml), runs [`deploy/uptime/hosted.sh`](../deploy/uptime/hosted.sh) from this repository twice an hour: it asks the shared chat host and each client's tab, and tells the Discord webhook when one goes down and when it is back, naming the address.
Set it up once in the client repository:

1. Copy the workflow to `.github/workflows/uptime.yml`.
2. In Settings, Secrets and variables, Actions, add the variable `UPTIME_CHAT_HOST` (the chat host's name), the variable `UPTIME_INBOX_CORE_REF` (the release tag of this repository whose check runs) and the secret `UPTIME_DISCORD_WEBHOOK_URL` (VN Labs' webhook).
3. Run it once by hand from the Actions tab.

`UPTIME_SKIP`, an optional variable, names clients to leave out, separated by spaces: one in the list that is not added yet, or is paused, does not answer.
Each address is told once when it goes down and once when it is back, and a message Discord did not take is sent again on the next run.
A run fails while an address is down, and when a `hosting.toml` cannot be read, after the other addresses are checked.
Two runs an hour use about 1,460 of the 2,000 free minutes a month a private repository has; the schedule is the one line to change.

## What removal leaves behind

`remove` deletes the client's Chatwoot account (conversations, contacts, inboxes), its administrator and its service data, and it stops being backed up.
Its earlier archives and the shared database's archives stay in the bucket until the 30 days are over, which the bucket's rule does and the server cannot shorten.
The shared Chatwoot database is backed up as a whole, so a removed client's conversations stay in the whole backups for their retention (about 38 days, counting the host's schedule) before they are gone.
Say so to anyone who asks.
In the Zalo relay a removed client is paused, not deleted: its encrypted Zalo tokens stay in the relay's data until `zalo reset`, and its name cannot join the relay again before then.

## Tests

- `terraform test` in `deploy/hosted/aws`: fixed user data, no per-client resource, region, role and the bucket's rules.
- `tests/hosted`: the `hosting.toml` checks, the gateway's admin module (`gateway.py`) against a fake of LiteLLM's stored-model and key API, the alert and report decisions, the archives, and that no workflow names a client address.
- `deploy/tests/hosted_gateway_test.sh`: the real LiteLLM gateway (v1.108.33), Postgres and Redis with a stand-in provider: each client's key limited to its group, a cap per client that fails closed with Redis down, a route and key change with no restart, a refused change that puts the old order back, records by client with a forged tag moving no cost, and no text or key in logs, records or output.
- `deploy/tests/hosted_backup_s3_test.sh`: the backup command against a fake `aws`.
- `deploy/tests/hosted_ops_e2e.sh`: real Docker; backups, a client restored alone, Chatwoot restored, checks, alerts, reports and removal.
- `deploy/tests/hosted_demo_restore_e2e.sh`: real Docker; a demo that was used is backed up with its own command, deleted, and restored for its client on a host that ran another one: its conversations, files, keys, chat code and audit records come along, a new question is answered, work queued before touches nothing, each refusal stops nothing, a restore that fails is put back, and a later backup, Chatwoot restore and client added again leave it as it is.
- `deploy/tests/uptime_test.sh`: the uptime checks against local servers, with the client repository's workflow step run as it is.
- `deploy/tests/hosted_bootstrap_test.sh`: the bootstrap's files.
- `deploy/tests/hosted_models_e2e.sh`: real Docker and a stand-in for OpenRouter; a model change that answers the gateway but classifies nothing is put back, held by `run` and tried again by `reload-models`, a new key put back, a change that classifies kept, and `revert-failed`.
- `deploy/tests/hosted_e2e.sh`: real Docker, a real Chatwoot and proxy, made-up clients added and one removed while another answers every probe; every Chatwoot token a client holds (its administrator's, its bot's, its history reader's and an agent's) refused on another client's account and answered on its own; each client's audit period, a person erased from one client's account only, and an email inbox's sign-in tokens stored encrypted; releases, rollbacks, followed and pinned files, a client dropped from the list; the dashboard script holding each client's own console address and, in a browser when Playwright is installed, the Settings entry and its frame.
- `deploy/tests/dashboard_entry_test.sh`: the dashboard script's text as the seed merges accounts into it (a stand-in for Chatwoot's settings table in a Ruby container), and the script in a DOM built from Chatwoot v4.20.3's sidebar markup.
- `deploy/tests/hosted_zalo_e2e.sh`: real Docker and a stand-in Zalo over TLS (the relay's unit-test fakes); the relay's public and private routes, a client joining by its bot and one by its Official Account with nothing restarted, messages both ways, a refused setting put back, `ZALO_HOST` off and on, a release, a removal and a Chatwoot restore holding the relay until `zalo reset`.
