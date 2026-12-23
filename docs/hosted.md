# The multi-client host

One server runs one shared Chatwoot and one inbox-core service per client.
A client is added, paused or removed while the server runs.
Nothing about a client is in Terraform, in an image or in the server's user data.
[`deploy/demo`](../deploy/demo) stays as the copyable single-client reference.

This is the second of four parts.
It adds the shared model gateway: each client has its own model key, routes and daily cap.
It does not yet add the per-client smoke and backup checks, or move the public demo and the Vietnam Hearts Portal onto the gateway.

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
Only the client's draft tab is public; its webhook, `/healthz` and `/metrics` are not.
One LiteLLM gateway, shared by every client and never published outside the network, serves the models (see [the model gateway](#the-model-gateway)).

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
| `host/LIST_BRANCH`, `host/LIST_COMMIT` | which commit of the client list to read (default: newest of `main`) |
| `host/TUNNEL` | `off` to run without the tunnel |
| `host/GEMINI_API_KEY`, `host/OPENROUTER_API_KEY` | the billed provider keys the gateway uses for a client that has none of its own |
| `host/DEFAULT_ROUTES`, `host/DEFAULT_DAILY_CAP_USD` | the routes (default `gemini,openrouter`, first route first) and daily cap in US dollars (default 1) of a client whose `hosting.toml` sets none |
| `host/SPEND_ALERT_URL`, `host/GATEWAY_DAILY_BUDGET_USD` | the Discord webhook for spend alerts of a client with none of its own, and the gateway's own daily budget for calls made with its master key (default 5) |
| `host/STAND_IN_ROUTES` | `on` lets a client use the `stand-in` route, which is not a model: tests only |
| `installation/*` | Meta, Instagram, Google and mail settings for the installation seed and Chatwoot, plus the tunnel token |
| `clients/<name>/INBOX_CORE_*` | that client's service settings; `INBOX_CORE_MODEL_API_KEY` is required before it can be added: it is the client's gateway key and must look like `sk-...` (at least 16 characters) |
| `clients/<name>/GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `SPEND_ALERT_URL` | optional: this client's own provider keys (so its spend is billed to them) and the Discord webhook for its spend alerts |
| `client-repo-deploy-key` | the read-only deploy key of the client repository |

A client whose model key is not set yet waits; nothing is made for it.

## The client list

```text
clients/<name>/client.toml      the organisation's configuration
clients/<name>/knowledge.md     its knowledge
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

[limits]
daily_cap_usd = 5                           # this client's own daily model cap, in US dollars
routes = ["gemini", "openrouter"]           # first route first; gemini and openrouter are billed
```

A client's files (`client.toml` and its knowledge) are read at a full commit id, fetched by that id so git checks every object, and checked with the same check as the demo's `client_info.py check` before the service is touched.
A branch is followed only when `source.branch` or `follow-client` says so.

## The model gateway

One LiteLLM gateway runs beside the shared Chatwoot.
Each client has one model group, `assistant-<name>`, whose routes are the client's `limits.routes`, and one gateway key limited to that group.
The key is the client's `INBOX_CORE_MODEL_API_KEY` from Parameter Store, so a client's service never holds a provider key, and a key can reach no other client's group.

- **Routes and keys change at run time.** Routes are LiteLLM's stored models, kept in the gateway's database, so adding a client or changing its routes, cap or key restarts nothing but, for a new key, that client's own service.
  A change is added before anything is taken away: the new routes are added ahead of the old ones, each new route is called once by itself, then the group is called once with the client's key.
  If a route does not answer, the new routes and key are removed and the old order serves as before; if it does, the old ones are removed.
  A partial update of a stored model drops its order, which is why a change is a new set of routes and not an edit.
- **A daily cap per client.** `spend_cap.py` counts the cost of every call under the client named in its key's metadata, in a Redis key of its own, and refuses calls once the client's cap is reached.
  The window starts at the client's first spend and lasts 24 hours.
  If Redis cannot be read, the call is refused: the cap never lets spend through unseen.
  A client key with no cap is refused too.
- **Spend is recorded by client.** The gateway sets the `client:<name>` tag from the key and replaces any `client:` tag a caller sends, so a client cannot move its cost onto another.
  The gateway's records hold no message text: a trigger empties the prompt and the reply, and provider error text is withheld from its logs.
  `spend-watch` sends each client's 50% and 80% alerts to its own `SPEND_ALERT_URL`, its daily summary, and, on the first day of a month, the month's cost.
- **Only billed routes for live bots.** A client may use `gemini` or `openrouter`; a free model is refused.
  Free models are for evals on test cases, never for a client's visitors.

`inbox-core-host reload-models NAME` applies one client's routes, cap and key now and prints, as the demo's `reload-models` does, `assistant-<name>: <routes in order>` then `the gateway serves, first route first:` and one `  order N  <route>  <model>` line per route.
`inbox-core-host spend [NAME]` prints a client's spend in the cap's window and the last 7 days, and `spend --monthly [YYYY-MM]` every client's cost in a month.
A call refused at the gateway's door (a key asking for another client's group) never reaches a route, so it is recorded under no client.

The public demo and the Vietnam Hearts Portal are not on this gateway yet: the demo keeps its own, and both become clients of this gateway when the demo moves onto the host.
The demo's routes still accept free OpenRouter slugs until then.

## Commands

`inbox-core-host` runs as root on the server; a timer runs `run` every five minutes.

| Command | Does |
| --- | --- |
| `run` | installs what is missing, reads the list, adds listed clients that have a model key, applies their changes, rolls out a newer release; a client missing from the list is paused, never deleted |
| `add NAME`, `pause NAME`, `resume NAME` | one client |
| `seed NAME` | runs the client's Chatwoot account seed again, so a Messenger, Instagram or email inbox connected since gets the bot; `run` also reseeds a client whenever its files or `hosting.toml` change |
| `remove NAME [--yes]` | deletes its service, volume, route and Chatwoot account; asks first |
| `set-mode NAME off\|draft\|auto\|default [--channel KIND \| --inbox ID]` | delivery mode from now on |
| `set-client NAME COMMIT` | runs its files at another full commit; stops following a branch; refused while the client is paused (resume it first) |
| `follow-client NAME BRANCH\|off\|default` | runs the newest commit of a branch, checked on every run |
| `set-list COMMIT`, `follow-list BRANCH\|default` | which commit of the list to read |
| `release TAG [--client NAME]`, `rollback NAME` | releases client by client, or one client alone as a canary (the host's own release is left as it was); rolls one client back alone. A canary that fails holds its tag: `run` does not roll it out to the other clients, `status` shows the hold, and `release TAG` for every client or a newer tag lifts it |
| `reload-models NAME` | applies the client's routes, cap and key at once through the gateway's stored models; the routes are checked and the old order is put back on failure |
| `spend [NAME]`, `spend --monthly [YYYY-MM]` | the model spend of one client, or every client's cost in a month |
| `status [NAME]`, `sign-in NAME` | what runs and at which commit, mode, release and model routes |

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

## What removal leaves behind

`remove` deletes the client's Chatwoot account (conversations, contacts, inboxes), its administrator and its service data.
The shared Chatwoot database is backed up as a whole, so its conversations stay in the backups for their retention (about 38 days) before they are gone.
This part does not add those backups; say so to anyone who asks.

## Tests

- `terraform test` in `deploy/hosted/aws`: fixed user data, no per-client resource, region and role.
- `tests/hosted`: the `hosting.toml` checks and the gateway's admin module (`gateway.py`) against a fake of LiteLLM's stored-model and key API.
- `deploy/tests/hosted_gateway_test.sh`: the real LiteLLM gateway (v1.108.33), Postgres and Redis with a stand-in provider: each client's key limited to its group, a cap per client that fails closed with Redis down, a route and key change with no restart, a refused change that puts the old order back, records by client with a forged tag moving no cost, and no text or key in logs, records or output.
- `deploy/tests/hosted_bootstrap_test.sh`: the bootstrap's files.
- `deploy/tests/hosted_e2e.sh`: real Docker, a real Chatwoot and proxy, made-up clients added and one removed while another answers every probe; releases, rollbacks, followed and pinned files, a client dropped from the list.
