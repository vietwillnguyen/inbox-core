# The public demo on AWS

This runbook puts the demo bundle ([demo.md](demo.md)) on one AWS instance, reachable only through a Cloudflare Tunnel, and deploys each new version when you push a release tag.
It is written for the owner: the steps only you can do come first, then the order in which to run everything.

## What it builds

| Part | Where | What |
|---|---|---|
| State bucket | `deploy/aws/state-bucket/` | An S3 bucket for Terraform's state: versioned, encrypted, never public, TLS only, with S3's own state locking |
| Network | `deploy/aws/network.tf` | A small VPC of its own with one public subnet; the instance's security group has no inbound rule at all, and outbound only to ports 80, 443, 7844 (the tunnel), and 993 and 587 (IMAP and mail submission, for the email inbox) |
| Instance | `deploy/aws/main.tf` | One `t4g.medium` (2 Graviton vCPU, 4 GB) running Ubuntu 24.04, IMDSv2 required, an encrypted 30 GB gp3 root volume, no SSH key |
| Role | `deploy/aws/iam.tf` | Session Manager (`AmazonSSMManagedInstanceCore`) and read access to the demo's named parameters (the optional alert webhook's included); every other parameter is explicitly denied; write access to three of them only: the route order and the Gemini and OpenRouter keys |
| Budget | `deploy/aws/budget.tf` | A 50 USD monthly budget that mails you at 80% and 100% of actual spend and at 100% forecast |
| Tunnel and DNS | `deploy/aws/cloudflare.tf` | With `manage_cloudflare = true` (the path this runbook follows): the tunnel, its three public hostnames, the DNS records, and the tunnel's token in Parameter Store |
| First boot | `deploy/aws/templates/cloud-init.yaml.tftpl` | Writes the settings and the parameter names, installs the AWS CLI, clones the repository at `initial_tag` and runs the bootstrap |
| Host setup | `deploy/gitops/bootstrap.sh` | Docker, automatic security updates, bounded logs, a swap file, and the deploy agent with its timer |
| Deploy agent | `deploy/gitops/inbox-core-deploy` | Every five minutes: a new release tag is checked out, brought up and smoke-tested on every channel, or rolled back; every day, the same smoke test on what is running ([Check every channel](#check-every-channel-on-demand-and-every-day)) |
| Backups | `deploy/aws/backup.tf`, `deploy/gitops/enable-backups.sh` | Every six hours the agent backs up Chatwoot's database and files, the service's data and the generated secrets to a private, encrypted S3 bucket, kept 30 days ([Backups](#backups)) |

The region (`ap-southeast-2`, Sydney), the instance type and the architecture are variables.
Keep the region: the account allows regional resources only there ([The AWS account](#1-the-aws-account)).
The budget is not regional: AWS Budgets is a global service whose API endpoint is in `us-east-1`, which the provider reaches by itself.
Nothing in `deploy/gitops/` knows about AWS: the AWS-specific steps on the host are `deploy/aws/files/fetch-ssm-secrets.sh`, which reads the secrets from Parameter Store; `deploy/aws/files/backup-s3.sh`, which keeps the backups in the backup bucket (the first boot installs it with `backups_from_first_boot`, [Set it up on the running instance](#set-it-up-on-the-running-instance) otherwise); and, only if you turn on [changing the model from the console](#change-the-model-from-the-console), `deploy/aws/files/ssm-settings.py`, which writes the route order and the two model keys.
The same agent runs a staging machine at home ([Staging on another machine](#staging-on-another-machine)).

How a request reaches the demo, how a release reaches the server, and what Terraform manages:

```mermaid
flowchart TB
    visitor(["Visitor's browser"])
    owner(["Owner"])
    terraform["Terraform on the owner's machine<br/>aws login, Cloudflare API token"]
    state[("State bucket, S3<br/>versioned, encrypted, never public")]

    subgraph github["GitHub"]
        repo["inbox-core repository<br/>demo-v* tags: admins only"]
    end

    subgraph cloudflare["Cloudflare, zone vnlabs.dev"]
        dns["DNS: inbox-core, inbox-core-chat, inbox-core-bot<br/>proxied CNAMEs to the tunnel"]
        tunnel["Tunnel inbox-core-demo<br/>https with Cloudflare's certificate"]
    end

    subgraph aws["AWS project vnlabs, ap-southeast-2"]
        ssm[("Parameter Store<br/>model keys and routes, tunnel token")]
        backups[("Backup bucket, S3<br/>encrypted, never public, 30 days")]
        budget["Budget<br/>50 USD a month"]
        subgraph vpc["VPC, one public subnet"]
            sg["Security group<br/>no inbound rule<br/>outbound only to 80, 443, 7844, 993, 587"]
            subgraph instance["Instance t4g.medium, Ubuntu 24.04"]
                hardening["No SSH key: Session Manager only<br/>IMDSv2 hop limit 1, encrypted disk<br/>role reads only the demo's parameters"]
                agent["Deploy agent<br/>systemd timer, every 5 minutes"]
                subgraph bundle["Demo bundle, docker compose"]
                    cloudflared["cloudflared"]
                    traefik["Traefik<br/>rate limits, loopback only"]
                    apps["Chatwoot, the page,<br/>inbox-core service"]
                    litellm["LiteLLM gateway<br/>routes in order, daily spend cap"]
                end
            end
        end
    end

    google["Gemini API, Google<br/>Gemini 3.5 Flash-Lite,<br/>paid from the key's billing"]
    openrouter["OpenRouter<br/>Gemini 3.5 Flash-Lite,<br/>paid from the account's credit"]

    visitor -- https --> dns --> tunnel
    cloudflared -- "connects out, port 7844" --> tunnel
    cloudflared --> traefik --> apps --> litellm -- "https, 1st route" --> google
    litellm -. "https, when the 1st fails" .-> openrouter

    owner -- "git push a demo-v* tag" --> repo
    agent -- "fetch tags" --> repo
    agent -- "read secrets before each deploy" --> ssm
    agent -- "back up every six hours" --> backups
    agent -- "demo.sh up, then smoke;<br/>roll back on failure" --> bundle

    owner --> terraform
    terraform -- "state and lock" --> state
    terraform -- "creates" --> aws
    terraform -- "creates, and writes<br/>the tunnel token" --> cloudflare
```

A visitor's request goes to Cloudflare, down the tunnel that `cloudflared` opened from the instance, and through Traefik to Chatwoot, the page or the draft tab; only the inbox-core service calls the model, through the gateway.
Nothing connects in to the instance, and GitHub holds no cloud credential.

## What it costs

An estimate for `ap-southeast-2` at on-demand prices, from the AWS Price List on 2026-12-02; check it with the [AWS Pricing Calculator](https://calculator.aws/) before you rely on it.

| Item | Monthly |
|---|---|
| `t4g.medium`, 730 hours at 0.0424 USD an hour | about 30.95 USD |
| 30 GB gp3 root volume at 0.096 USD per GB-month | about 2.90 USD |
| One public IPv4 address at 0.005 USD an hour (needed for outbound traffic) | about 3.65 USD |
| Data out to the internet | free up to 100 GB a month across the account |
| Session Manager, standard Parameter Store parameters, two budgets | free |
| The state bucket | a few cents |
| The backup bucket: four backups a day of a few MB, kept 30 days (about 0.025 USD per GB-month) | a few cents |
| **Total** | **about 37.50 USD** |

The budget is 50 USD (`budget_limit_usd`), so the 80% alert (40 USD) means something beyond the demo's normal month.

- The instance runs in the `standard` CPU credit mode (the default): when its credits run out it is throttled to the baseline (20% of each vCPU), and it is never billed extra.
  An idle demo stays far below the baseline; the first boot's image build is slower for it.
  `cpu_credits = "unlimited"` removes the throttle, and bills a load held above the baseline.
- A one-year Savings Plan or a smaller instance lowers the instance line; `t4g.small` (2 GB) is too small for the bundle.
- The model spend is not on the AWS bill: it is on the Gemini key's Google billing account and, when the demo falls back to it, the OpenRouter account's credit, and capped by `DEMO_DAILY_BUDGET_USD` across both (1 USD a day by default, so at most about 30 USD a month).
- The budget alerts; it stops nothing.
  If a mail arrives you did not expect, stop the instance ([Teardown](#teardown)).
- The budget covers the whole AWS account, not only these resources.
  That is right while the account holds only this demo; if anything else moves in, give it its own budget or add a cost filter on the `project` tag.

## One-time steps only you can do

### 1. The AWS account

The demo goes into the existing `vnlabs` account, an AWS "new experience" project that allows regional resources only in `ap-southeast-2`.
There is no IAM Identity Center; you sign in to the CLI with the same identity you use in the console.

1. Keep MFA on the root user, and no access keys for it; use the root user only for billing and account settings.
2. Install [Terraform](https://developer.hashicorp.com/terraform/install) 1.11 or later, the [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) (recent enough to have `aws login`) and the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html).

### 2. Sign in with `aws login`

```sh
aws login --profile vnlabs                 # opens the browser; add --remote from WSL or a machine without one
aws configure set region ap-southeast-2 --profile vnlabs
export AWS_PROFILE=vnlabs
aws sts get-caller-identity                # shows the account and your role
```

With `--remote`, the CLI prints a URL to open in a browser anywhere and asks you to paste the authorization code that page shows.
The CLI refreshes the temporary credentials by itself while the login's refresh token is valid; when commands fail with *Your session has expired*, run `aws login --profile vnlabs` again.
Every command below assumes `AWS_PROFILE=vnlabs` is set and the session is fresh; Terraform's AWS provider reads the same profile.
The credentials stay on your machine; GitHub and the instance never get them.

### 3. The budget address

Pick the address the budget alerts go to.
It goes into `deploy/aws/terraform.tfvars`, which is gitignored; never into a committed file.
Budget mail needs no confirmation.

### 4. The Cloudflare tunnel

The domain's DNS must be on Cloudflare (a free plan is enough).
This runbook has Terraform make the tunnel (`manage_cloudflare = true`), so the tunnel, its hostnames and the DNS records are reviewed in a plan and recorded in the state.
The dashboard is the alternative.

**With Terraform** (`manage_cloudflare = true`, the path this runbook follows):

1. Create an API token: *My Profile, API Tokens, Create Token, Create Custom Token*, with two permissions, *Account, Cloudflare Tunnel, Edit* and *Zone, DNS, Edit*, and under *Zone Resources* only *Specific zone*, `vnlabs.dev`.
   Every `plan`, `apply` and `destroy` of `deploy/aws` needs it.
2. Copy the account ID and the zone ID from the zone's overview page into `cloudflare_account_id` and `cloudflare_zone_id` in `terraform.tfvars` (they are not secret).
3. Keep the token in one file outside every repository, `~/.config/inbox-core/infra.env`, readable only by you.
   Never put it in `terraform.tfvars` or anywhere in a repository.

```sh
install -d -m 700 ~/.config/inbox-core
touch ~/.config/inbox-core/infra.env && chmod 600 ~/.config/inbox-core/infra.env
"${EDITOR:-vi}" ~/.config/inbox-core/infra.env             # add the line CLOUDFLARE_API_TOKEN=<the token>
```

   Load it only in the shell you run Terraform from, just before `plan` or `apply`:

```sh
set -a; . ~/.config/inbox-core/infra.env; set +a
```

   Alternatively, keep no file and type the token at a prompt in that shell instead:

```sh
read -rs CLOUDFLARE_API_TOKEN && export CLOUDFLARE_API_TOKEN    # paste, then Enter; nothing is echoed
```

Terraform then creates the tunnel, the three hostnames and the records, reads the tunnel's token and writes it to Parameter Store itself.
The trade-off: the tunnel token is then in Terraform's state, which is in the encrypted, private, versioned state bucket.
In return, the only secrets you put into Parameter Store by hand are the model keys and the optional ones in [step 6](#6-the-model-keys-in-parameter-store).
`unset CLOUDFLARE_API_TOKEN` when you are done.

**In the dashboard** (`manage_cloudflare = false`; nothing Cloudflare-side in Terraform, and no Cloudflare secret in the state):

1. In Cloudflare Zero Trust, open *Networks, Tunnels*, choose *Create a tunnel*, *Cloudflared*, and name it `inbox-core-demo`.
2. On the install page, copy the token (the long string after `--token` in any of the commands); you do not install anything.
3. Under *Public hostnames*, add three, each with type `HTTP` and URL `proxy:80`:

| Hostname | Service |
|---|---|
| `inbox-core.vnlabs.dev` | `HTTP` `proxy:80` |
| `inbox-core-chat.vnlabs.dev` | `HTTP` `proxy:80` |
| `inbox-core-bot.vnlabs.dev` | `HTTP` `proxy:80` |

Cloudflare adds the DNS records itself.
The chat and bot names are one level below the zone on purpose: Cloudflare's free certificate covers `*.vnlabs.dev` but not `*.inbox-core.vnlabs.dev`.
Terraform makes the same three hostnames, for the same reason.

### 5. The model keys

The assistant always asks the gateway for one model name, and the gateway tries the routes in the `models` parameter in order, each next one taking over on the same message when the one before fails ([demo.md](demo.md#switching-the-model)).
By default that is Gemini 3.5 Flash-Lite straight from Google first, then the same model through OpenRouter (`gemini,openrouter`), so the demo needs two keys:

- `gemini`: a key from [Google AI Studio](https://aistudio.google.com/).
  A billed key (a project with billing turned on and a budget alert on its billing account) is the one for paying clients: Google then logs prompts for a limited time only, to catch misuse.
  The free tier stays for the demo and for trials, where visitors are told before they write not to send personal information: it allows `gemini-3.5-flash-lite` 15 requests a minute and `gemini-3.5-flash` (the evaluation judge) 20 a day, Google uses its prompts and responses to improve its products, human reviewers may read them, and its terms ask for no sensitive, confidential or personal information.
  Only paid services may serve users in the EEA, Switzerland or the UK.
  Whichever you use, the published privacy wording must match it ([privacy-policy-draft.md](privacy-policy-draft.md#which-wording-fits-your-model-key)).
- `openrouter`: an API key from [OpenRouter](https://openrouter.ai/) on an account with credit, with a credit limit on the key as a second line behind `DEMO_DAILY_BUDGET_USD`.
  Visitors' messages go to OpenRouter when it answers, so in its [privacy settings](https://openrouter.ai/settings/privacy) turn off logging of prompts and the endpoints that may train on them; the gateway also sends, on every call, OpenRouter's provider preferences `data_collection: deny`, which skips providers that store user data non-transiently and may train on it, and `zdr: true`, which keeps to endpoints with a zero data retention policy.
  For Gemini that is not zero retention: Google may keep prompts its safety classifiers flag for up to 90 days, for abuse monitoring, never for training, and `zdr: true` reaches those endpoints only when the account allows Safety Retention (the default for self-serve accounts); with the account set to "ZDR only", OpenRouter refuses the Gemini call ([demo.md](demo.md#with-gemini-through-openrouter)).
  OpenRouter's free models are not used, are for fake data only, and may find no endpoint under those preferences: they allow about 50 requests a day without credit, and the free model tried missed a must-go-to-a-person case ([demo.md](demo.md#with-a-free-openrouter-model)).

Both keys are optional parameters: a route whose key is missing is skipped with a warning in the deploy's log, and the deploy fails only when no route in the `models` parameter has its key.
Give the live demo keys of its own, never the ones in `~/.config/inbox-core/dev.env` that your own machine uses for evaluations and local runs of the bundle ([demo.md](demo.md#with-gemini-through-openrouter)).
Put a separate spend limit on each key, so local runs and evaluations cannot use up the live assistant's limit and leave visitors with only the holding message.
The live keys are kept only in Parameter Store ([step 6](#6-the-model-keys-in-parameter-store)), never in a local file.

Before you go public with a model, score it on the shop's golden set ([demo.md](demo.md#before-you-start-prove-the-real-model)).

### 6. The model keys in Parameter Store

The instance reads, before every deploy:

| Parameter | Type | Who writes it |
|---|---|---|
| `/inbox-core/demo/cloudflare-tunnel-token` | SecureString, required | Terraform with `manage_cloudflare = true` (the `parameters_to_create` output lists it otherwise) |
| `/inbox-core/demo/models` | String, required | Terraform, once, from `demo_models` (`gemini,openrouter`); after that only you ([Switch or reorder the model](#switch-or-reorder-the-model)) |
| `/inbox-core/demo/gemini-api-key`, `/inbox-core/demo/openrouter-api-key` | SecureString, optional | You (the `optional_parameters` output) |
| `/inbox-core/demo/alert-url` | SecureString, optional | You ([step 8](#8-alerts-to-discord-optional-any-time)) |
| `/inbox-core/demo/google-oauth-client-id`, `/inbox-core/demo/google-oauth-client-secret` | SecureString, optional | You, for the Gmail inbox ([chatwoot.md, "Email"](chatwoot.md#email)) |
| `/inbox-core/demo/resend-api-key` | SecureString, optional | You, for Chatwoot's email ([Settings and secrets](#settings-and-secrets)) |

Create the model keys before `terraform apply`; if no route has its key when the instance boots, the first deploy fails and is tried again every five minutes.

Keep every secret off the command line: `aws ssm put-parameter --value "$value"` puts the value in the process's arguments, which any process on your machine can read while it runs (`ps`, `/proc`).
The AWS CLI (2.43.3, at least) refuses `--cli-input-json file:///dev/stdin`, so the way round it is a request file only you can read.
Define this function once in the shell you put parameters from; it asks for the value without echoing it (or reads it from a pipe), writes the request to a mode-600 temporary file, sends it and deletes the file:

```sh
put_secret() {  # put_secret <parameter name>: type the value at the prompt, or pipe it in
  local tmp status
  tmp=$(umask 077 && mktemp) || return
  python3 -c 'import getpass, json, sys
value = getpass.getpass(sys.argv[1] + ": ") if sys.stdin.isatty() else sys.stdin.read().rstrip("\n")
json.dump({"Name": sys.argv[1], "Type": "SecureString", "Overwrite": True, "Value": value}, sys.stdout)' "$1" > "$tmp" &&
    aws ssm put-parameter --region ap-southeast-2 --cli-input-json "file://$tmp" --query Version --output text
  status=$?
  rm -f "$tmp"
  return "$status"
}
```

Then:

```sh
put_secret /inbox-core/demo/gemini-api-key        # prints the parameter's new version number
put_secret /inbox-core/demo/openrouter-api-key
```

With the dashboard tunnel (`manage_cloudflare = false`), put its token at `/inbox-core/demo/cloudflare-tunnel-token` the same way.

Why the model keys are not in Terraform: a parameter whose value Terraform manages is read back into the state on every refresh, even with `ignore_changes`.
Here Terraform only knows each key's parameter name, to scope the instance role; the value goes from your prompt to Parameter Store, and from there to the instance.
The `models` parameter is the other way round on purpose: it holds no secret, so Terraform writes its first value and then ignores it, and the value you set later is in the state, harmlessly.
It is never in git, in the user data or in the state.
The tunnel token is the one exception: Terraform reads it from Cloudflare, so it is in the state, and writes it to Parameter Store as a write-only value.

Facebook Messenger's four settings go the same way, as parameters named in `secret_parameters`; [messenger.md](messenger.md#2-give-chatwoot-the-apps-settings) has the commands, and the private `meta.env` file that keeps your own copy of every Meta value.
Instagram through Meta's Unified Login reuses them and adds only a configuration ID, which is not a secret ([Settings and secrets](#settings-and-secrets)); Instagram Login's three parameters, for a Meta app that still offers it, go the same way as Messenger's ([instagram.md](instagram.md#2-give-chatwoot-the-settings)).
Add every channel's parameters in one `terraform apply`, since each change to `secret_parameters` replaces the instance.

### 7. The first release tag

The instance starts at `initial_tag`, which must exist, contain `deploy/gitops/` and pass the smoke test.
Name the newest `demo-v*` tag (`git tag -l 'demo-v*' --sort=-v:refname | head -1`), or, with an instance already running, the `current` tag its `sudo inbox-core-deploy status` shows, never one in its `failed` list.
Tags before `demo-v0.1.2` (`demo-v0.1.0` and `demo-v0.1.1`) fail the smoke test behind Cloudflare ([Watch the first boot](#3-watch-the-first-boot)), and `terraform.tfvars.example` still names `demo-v0.1.0`.
A new instance whose `initial_tag` fails deploys nothing at all: the timer tries no other tag until you deploy one by hand ([What happens when one fails](#what-happens-when-one-fails)).
If there is no `demo-v*` tag yet, cut one from `main` ([Cut a release that deploys](#cut-a-release-that-deploys)):

```sh
git checkout main && git pull
deploy/release.sh 0.1.0
```

Pushing a `demo-v*` tag deploys it, and the agent runs that tag's code as root on the instance, so who may push such a tag is who may deploy.
The repository has a tag ruleset for this, *Release tags: owner only* (id `28135642`): it blocks creating, updating and deleting `refs/tags/demo-v*` for everyone except the repository's admins.
Check that it is still active, and what it covers:

```sh
gh api repos/vietwillnguyen/inbox-core/rulesets/28135642 \
  --jq '{name, enforcement, include: .conditions.ref_name.include, rules: [.rules[].type], bypass: .bypass_actors}'
```

It should show `enforcement: "active"`, `include: ["refs/tags/demo-v*"]`, the rules `creation`, `update` and `deletion`, and only the admin role (`RepositoryRole` 5) allowed to bypass.
When an admin pushes a `demo-v*` tag, GitHub answers with *Bypassed rule violations for refs/tags/demo-v...*: that is expected, and it means the ruleset is working.
A staging pattern such as `staging-v*` needs a ruleset of its own.
The agent does not check tag signatures today; requiring signed tags and verifying them on the host (`git verify-tag` against a pinned key) is a possible later hardening.

### 8. Alerts to Discord (optional, any time)

Alerts go to a Discord channel through a webhook: in Discord, the channel's settings, Integrations, Webhooks, New Webhook, Copy Webhook URL.
The URL is a secret (anyone with it can post to the channel), so it goes into Parameter Store at the optional parameter `/inbox-core/demo/alert-url` (the `optional_parameters` output), with `put_secret` from [step 6](#6-the-model-keys-in-parameter-store):

```sh
put_secret /inbox-core/demo/alert-url
```

On an instance made from a tag that has `set-mode` ([older instances](#an-instance-made-before-set-mode)), it needs no `terraform apply`: the instance already reads the parameter, and the agent reads it at every deploy, so run `sudo inbox-core-deploy redeploy` to start using it now.
Until it exists, deploys go ahead without alerts.
The deploy agent posts only to a `https://discord.com/api/webhooks/...` URL (or its `discordapp.com`, `ptb.` and `canary.` hosts).
A value that is not one URL, or that Apprise refuses, turns alerts off with a warning in the log; the service and the deploy go ahead.
The same webhook gets the gateway's 50% and 80% budget alerts and its daily spend summary ([Model spend](#model-spend)).
[Alerts and uptime](#alerts-and-uptime) says what is sent.

The uptime check runs from GitHub, not AWS, and needs a repository variable and secret: in the repository's Settings, Secrets and variables, Actions, add the variable `UPTIME_URLS` with the three addresses and the secret `UPTIME_DISCORD_WEBHOOK_URL` with a Discord webhook URL (the same one, or another channel's):

```sh
gh variable set UPTIME_URLS --body 'https://inbox-core.vnlabs.dev/ https://inbox-core-chat.vnlabs.dev/api https://inbox-core-bot.vnlabs.dev/tab'
gh secret set UPTIME_DISCORD_WEBHOOK_URL   # paste the URL at the prompt
```

Set it once the first deploy is up: before that the addresses answer Cloudflare's error 1033, and the check would report them down.

### 9. Bug reports to Sentry (optional, any time)

A bug, an unexpected exception that the service catches (a message it cannot handle, or a reply it cannot deliver, a record it cannot store or a person it cannot notify), is sent to Sentry's free plan with its stack trace, and the Discord channel of step 8 gets an `internal_error` alert once a UTC day for each exception type.
Sentry's free plan alerts by email only, which is why the Discord alert is the service's own.
Create a Sentry project for Python, copy its DSN (the address errors are sent to), and put it in Parameter Store at `/inbox-core/demo/sentry-dsn` with `put_secret` from step 6, which keeps it off the command line.
The service reads it from `INBOX_CORE_SENTRY_DSN` when it starts (a hosted client sets the same name as a client parameter); without it nothing is sent.

What leaves the service is fixed by `inbox_core.observability`, and the privacy sweep (`tests/test_observability.py`) fails if any visitor text is in it.
The SDK's four defaults that would carry visitor words are off: request bodies, stack-frame local variables, AI prompts and replies, and exception message text (an event keeps the exception's type and stack trace only).
Each service also writes its log as one JSON object a line with the fixed fields `time` (UTC), `level`, `service`, `client`, `logger`, `event`, `conversation_id`, `message_id` and `decision`, and the `inbox_core` loggers send the same fields to Sentry Logs.
Chatwoot's own logs stay on the server at warn, and Chatwoot's own `SENTRY_DSN` stays unset, because Chatwoot writes visitor text at info level and sends request data.
The host's alerts (deploys, spend, uptime) stay on Discord.

## Bring it up

### 1. The state bucket (once)

```sh
cd deploy/aws/state-bucket
terraform init
terraform apply                      # one bucket and its settings
terraform output -raw backend_hcl > ../backend.hcl
```

This configuration keeps its own state in a local `terraform.tfstate`; keep that file (it is gitignored), or import the bucket again if you lose it.
The bucket has `prevent_destroy` set, so a stray `destroy` cannot remove it.

### 2. The demo

```sh
cd deploy/aws
cp terraform.tfvars.example terraform.tfvars    # set initial_tag, budget_email and the two Cloudflare IDs; review the rest
export AWS_PROFILE=vnlabs
set -a; . ~/.config/inbox-core/infra.env; set +a    # the Cloudflare token (or the prompt in step 4)
terraform init -backend-config=backend.hcl
terraform plan
terraform apply
unset CLOUDFLARE_API_TOKEN
```

`plan` should show twenty-nine resources, all new: twenty-three in AWS (the backup bucket and its settings among them), plus the tunnel, its configuration, three DNS records and the tunnel-token parameter (twenty-three with `manage_cloudflare = false`).
Terraform writes the tunnel token to Parameter Store before it creates the instance, so the first deploy finds both secrets.
The outputs include the instance ID, the tunnel ID, the exact `shell` command, the Parameter Store names of the secrets (`secret_parameters`, never their values) and `addresses`, everything to open once the first deploy is done.
`terraform output addresses` prints them again at any time.

### 3. Watch the first boot

The first boot takes ten to twenty minutes: packages, Docker, the images, building the inbox-core image, Chatwoot's database.

```sh
aws ssm start-session --profile vnlabs --region ap-southeast-2 --target <instance id>    # the shell output
sudo tail -f /var/log/cloud-init-output.log                               # packages and the bootstrap
sudo journalctl -u inbox-core-deploy -f                                   # the first deploy
sudo inbox-core-deploy status                                             # outcome=deployed when done
```

Session Manager needs a minute or two after boot before the instance shows up.
`start-session` needs the Session Manager plugin on your machine ([Shell access](#shell-access)); without it, it drops straight back to your own shell.
Until the first deploy is done (15 to 20 minutes on a new or replaced instance), the three addresses answer Cloudflare's **error 1033**: the tunnel has no connector yet, because `cloudflared` starts with the bundle.
That is expected; it is not a DNS or tunnel fault unless it lasts after the status says `deployed`.
Anything that needs the server to answer, such as Meta's webhook "Verify and save" ([messenger.md](messenger.md#3-point-metas-webhook-at-chatwoot)), waits until then.
When the status says `deployed`, open `https://inbox-core.vnlabs.dev`.
The smoke test goes out through Cloudflare and back through the tunnel, so it checks what a visitor gets.
It sends its own User-Agent, because Cloudflare's *Browser Integrity Check* (on for every zone by default) refuses Python's default one, `Python-urllib`, with 403 and error 1010.
A failed check says why, such as `FAIL the visitor's page loads (HTTP 403 from cloudflare, error 1010)`.
If it keeps failing with 403 from Cloudflare, that error code names what refused it: 1010 is the Browser Integrity Check refusing a User-Agent, and 1020 is a WAF rule.
A 403 with no error code is most likely a challenge from *Bot Fight Mode* (*Security, Bots*); turn it off for the zone.

Your dashboard sign-in is on the instance, in `/opt/inbox-core/deploy/demo/.local/people.env`, and every new instance generates a new password.
To copy it to a private file on your machine without it appearing on your screen, run `cat` through Run Command ([Shell access](#shell-access)) and write its output straight to the file:

```sh
id=$(aws ssm send-command --region ap-southeast-2 --instance-ids <instance id> \
  --document-name AWS-RunShellScript \
  --parameters 'commands=["cat /opt/inbox-core/deploy/demo/.local/people.env"]' \
  --query Command.CommandId --output text)
sleep 5
(umask 077 && aws ssm get-command-invocation --region ap-southeast-2 \
  --command-id "$id" --instance-id <instance id> \
  --query StandardOutputContent --output text > ~/.config/inbox-core/people.env)
```

Run Command keeps a command's output in its history in the AWS console for a while, so after signing in at `https://inbox-core-chat.vnlabs.dev`, change the password (avatar, **Profile settings**) and keep the new one in your password manager, which makes that copy stale.
A password changed there is in Chatwoot's database: it survives every redeploy, `set-mode`, `set-client` and new tag, but not a replacement of the instance, which starts with a new `people.env`.
`sudo cat` in a shell on the instance shows the file too, on your screen.

### Everything you can open

| What | Where |
|---|---|
| The visitor page | `https://inbox-core.vnlabs.dev` |
| The changelog, one entry per deploy | `https://inbox-core.vnlabs.dev/changelog/` ([The changelog](#the-changelog)) |
| The owner dashboard (Chatwoot) | `https://inbox-core-chat.vnlabs.dev` |
| Its reports: conversations, response times, what the bot resolved or handed off | `https://inbox-core-chat.vnlabs.dev/app/accounts/1/reports/overview` and `.../reports/bot`, signed in |
| The draft tab, opened from a conversation in the dashboard | `https://inbox-core-bot.vnlabs.dev/tab` |
| The conversations the assistant answered, on every channel | The folder **With the assistant** in the dashboard's sidebar: the conversation list opens on open conversations, and Chatwoot keeps these pending ([docs/demo.md](demo.md#how-it-behaves)) |
| The dashboard sign-in | `/opt/inbox-core/deploy/demo/.local/people.env` on the instance, read through the `shell` command; never in Terraform or Parameter Store |
| The model routes in use, first route first | `sudo inbox-core-deploy models` in a shell on the instance (and `models=` in `status`); the setting itself is the `models` parameter in Parameter Store ([Switch or reorder the model](#switch-or-reorder-the-model)) |
| The model spend: the window against the daily budget, and calls and cost by route, channel and purpose, today and over 7 days | `sudo inbox-core-deploy spend` in a shell on the instance ([Model spend](#model-spend)) |
| The LiteLLM dashboard | Off unless turned on, and then only through Session Manager port forwarding from your machine, never a public address ([The LiteLLM dashboard, privately](#the-litellm-dashboard-privately)) |
| The model keys, the tunnel token, the Gmail inbox's Google client and the Resend key | Parameter Store, under the names in `terraform output optional_parameters` and `secret_parameters` |
| Your AWS sign-in | The `vnlabs` profile in `~/.aws/config`, signed in with `aws login --profile vnlabs`; the instance keeps no AWS key, it uses its instance role |
| The Cloudflare API token, for `terraform apply` only | `~/.config/inbox-core/infra.env` on your machine ([step 4](#4-the-cloudflare-tunnel)) |

`terraform output addresses` lists the visitor page, the dashboard, its two report links and the draft tab with the host names you chose, and the commands for the sign-in, every address and the deploy log; it does not list the changelog.
The account number in the report links is 1, the first and only account the seed makes on a new instance.

On the instance, each deploy's log (`sudo journalctl -u inbox-core-deploy`) ends with the list `demo.sh up` prints, and the bundle prints it again on demand, with the commands for the counters and the audit records:

```sh
cd /opt/inbox-core && sudo DEMO_ENV_FILE=/etc/inbox-core/demo.env ./deploy/demo/demo.sh urls
```

The LiteLLM dashboard is never served through the tunnel or the proxy: the bundle refuses `DEMO_LITELLM_UI=on` with the tunnel, and `private` publishes it on the instance's loopback only ([The LiteLLM dashboard, privately](#the-litellm-dashboard-privately)).
To read the audit records as a trace page, export them on the instance with the `Audit records` command `urls` prints, and run the viewer in a checkout on your own machine ([Audit records](#audit-records)).

## Releases

### Cut a release that deploys

Releases are manual tags; pushing to `main` deploys nothing.
On an up-to-date `main` with a clean tree:

```sh
deploy/release.sh          # tags main with the next patch version, such as demo-v0.1.5, and pushes it
deploy/release.sh 0.2.0    # an explicit version
```

It fetches the tags, refuses unless it is on `main`, the tree is clean and `main` matches `origin/main`, shows the tag and commit, and asks before it creates the annotated tag and pushes it (`-y` skips the question).
By hand, the same is:

```sh
git tag -a demo-v0.2.0 -m "demo v0.2.0" <commit>
git push origin demo-v0.2.0
```

Within about five minutes the agent fetches the tag, checks it out, runs `demo.sh up`, then `demo.sh smoke` (up to three attempts) as the gate.
Tags are compared in version order (`demo-v0.10.0` comes after `demo-v0.9.0`); only tags newer than the current one are deployed.
The smoke test asks each of the client's known questions on every channel: the website chat and each Messenger, Instagram and WhatsApp inbox connected in Chatwoot ([Check every channel](#check-every-channel-on-demand-and-every-day)).

### What happens when one fails

If `up` or the smoke test fails, the agent records the tag as failed, checks out the previous tag and brings it back up, and the status says `rolled-back`.
A failed tag is never retried by the timer; fix the problem and push a newer tag.
If the previous tag fails its smoke test too, the status says `rollback-failed`: open a shell and look.
If the first deploy fails, there is no previous tag: the status says `failed`, the stack is left as it is, and the timer tries no other tag (its log says so).
Push a fixed tag, then deploy it once by hand with `sudo inbox-core-deploy deploy <tag>`; the timer takes over from there.

```sh
sudo inbox-core-deploy status                    # outcome, tag, previous, current, failed tags
sudo cat /var/lib/inbox-core-deploy/history.log  # one line per deploy
sudo journalctl -u inbox-core-deploy --since today
systemctl list-timers inbox-core-deploy.timer
```

### Roll back on purpose

Either push a new, higher tag on the good commit (the agent deploys it as usual), or hold the agent and deploy an older tag by hand:

```sh
sudo inbox-core-deploy pause
sudo inbox-core-deploy deploy demo-v0.1.0
# later, to follow new tags again:
sudo inbox-core-deploy resume
```

Without `pause`, the next timer run would move forward to the newest tag again.

### Check every channel, on demand and every day

The smoke test, on every deploy and whenever asked, asks each of the client's known questions on each channel and checks every answer end to end:

- **The website chat**: as a new visitor, through the widget's own API on the public chat host, Cloudflare and the tunnel included.
- **Messenger and Instagram**: for each inbox connected in Chatwoot, a message posted to Chatwoot's own webhook (`/bot`, `/webhooks/instagram`) on the public chat host, in Meta's format and signed with the Meta app secret from Parameter Store, as Meta sends one.
  So it checks that Chatwoot has the right app secret and routes the page or account to its inbox, and that the bot answers there.
- **WhatsApp**: for each WhatsApp Cloud inbox, a message posted to Chatwoot's webhook (`/webhooks/whatsapp/<number>`) in WhatsApp's format, signed with the inbox's own app secret, read from Chatwoot (no setting), from a number in the range reserved for fiction.

On each channel it waits for the service's audit record, checks the answer (it must contain each phrase the client expects, name no knowledge source, and keep its sources in the record; in `draft` mode, be held for a person), and checks through Chatwoot's API that the conversation is in the right inbox with the question and the reply.
Then it deletes the conversation and its contact, so no check is left in the owner's dashboard; a deletion that fails fails the check.
A failure on any channel stops a deploy like any other smoke failure: the tag is rolled back.
A Messenger, Instagram or WhatsApp inbox that Chatwoot needs reconnected to Meta, or whose app secret is missing (from the settings, or for WhatsApp from the inbox), is not the deployed code's doing.
In a deploy's gate (a deploy, a rollback, `set-mode`, `set-client` or a restore) it is a warning, and the deploy goes on; the warning reaches Discord ([Alerts and uptime](#alerts-and-uptime)) once while it lasts.
The daily check and `inbox-core-deploy check` (which runs `demo.sh smoke --strict --models`) fail on it, and say so.
For Instagram, the secret is the one the seed gives Chatwoot: `INSTAGRAM_UNIFIED_APP_SECRET`, or else `FB_APP_SECRET`, with `INSTAGRAM_CONFIGURATION_ID` set; `INSTAGRAM_APP_SECRET` without it.

The questions and what each answer must say are the client's own, in the `[smoke]` table of its `client.toml` (the shop's asks its opening hours and expects both days it names):

```toml
[smoke]
question = "What are your opening hours?"
answer_contains = ["Tuesday", "Saturday"]
```

The smoke test reads these questions from the running service, not from the file the deploy brought (`python -m inbox_core.chatwoot questions` in its container), so a question an administrator changed in the console is the one asked.
It reads the newest version that validates, as `modes` does, without building it: in the rare case that the service skipped that version because it could not build it on this host, the gate asks that version's questions while the service runs an earlier one.
If the service cannot say, the check `the service says its known questions` fails and the file's questions are asked instead.

Pick phrases any correct wording keeps, such as the days rather than how the hours are written; case, accents and spacing are ignored.
A client can name up to three questions, so the check also covers knowledge that changes, such as upcoming events: each more question is a `[[smoke.questions]]` entry with the same two keys, asked after the table's own.

```toml
[smoke]
question = "What are your opening hours?"
answer_contains = ["Tuesday", "Saturday"]

[[smoke.questions]]
question = "What events are coming up?"
answer_contains = ["Tet"]
```

The table may also hold only `[[smoke.questions]]` entries; a table with one `question` works as before.
Every question is asked on every channel, each as its own conversation from its own new visitor or sender, with the same checks, clean-up, warnings and alerts; with more than one, each check's line names the question's number, such as `website, question 2`.
Each more question costs one more conversation per channel: one model call, and usually a few seconds while it is answered.
When a channel is broken, each of its conversations waits at most the smoke test's timeout (60 seconds) for each step: about a minute on the website chat and up to three on a Messenger, Instagram or WhatsApp inbox, for each of the deploy's three attempts.
The limit of three keeps a deploy's gate, or a check, within the 90 minutes its service is given.
A client without the table is asked "What does your organisation do?", and each channel need only get a reply exactly when the audit record says one was sent.
That passes a hand-off made because no model route answered, which is what a deploy's gate should do: a model out of credit is no reason to roll a release back.
The daily check and `inbox-core-deploy check` run with `--models` as well, so they fail, and alert, when no model route classified a message; they still roll nothing back.
A model change's gate is stricter ([Switch or reorder the model](#switch-or-reorder-the-model)).
A tag from before this change refuses the table as an unknown key, so add it to the client only once a tag with this change is deployed; a client commit with it on an older tag is reverted like any commit that fails the smoke test.
Likewise, a tag from before more questions refuses `[[smoke.questions]]` as an unknown key, so add a question only once a tag that takes it is deployed.

The Messenger, Instagram and WhatsApp messages never reach Meta and no person: a Messenger or Instagram one comes from a sender id that starts with `inbox-core-check-`, which no Meta account can have (Meta's ids are digits), a WhatsApp one from a fiction-reserved number, and `deploy/chatwoot/check_traffic.rb`, which the bundle loads into Chatwoot, has Chatwoot ask Meta nothing about such a sender: no profile lookup, and the bot's replies are kept in the conversation unsent.
Chatwoot fails to start rather than run without it if an upgrade renames what it changes.
The website check's visitor is named with the same prefix.
For a contact named that way, the service sends no Apprise alert about a hand-off or held draft and assigns it to no one.
The same patch keeps Chatwoot from assigning such a conversation: not by an automation rule (the seed's hand-off rule), and not by the inbox's auto-assignment to an agent online, in either of Chatwoot's assignment versions.
So Chatwoot sends no assignment notification about a check.
Chatwoot's other notifications still follow each agent's own settings, such as one for every new conversation in an inbox, if an agent turned it on.
The decision, the audit record and the reply in Chatwoot are as for anyone else, so the check still proves the real path.
A check's replies are not counted against the client's daily and per-sender send caps, nor held by them, so the daily check never uses up the day's sends that people's messages need.
That holds only for a name the running service made for the check (`python -m inbox_core.chatwoot check-name` in its container, which the smoke test asks for each one), valid for an hour.
The trade-off: a website visitor who gives themselves a name starting `inbox-core-check-` quiets the alerts about their own conversation, which still waits, unassigned, in the dashboard, and is capped like anyone else.
What the check cannot cover is Meta delivering a real person's message to Chatwoot and Chatwoot's reply to Meta: Meta has no API to send as a user, so check that by hand, from an account with a role on the Meta app, after changing anything about the app or the page.

On demand, on the host:

```sh
sudo inbox-core-deploy check     # the smoke test on what is running now; changes nothing
sudo inbox-core-deploy status    # check_outcome, check_time and check_detail: the last check
sudo journalctl -u inbox-core-check --since today
```

`check` runs on the tag and client running now, with the deploy's three attempts, and waits for a deploy in progress (up to an hour) rather than test a stack being restarted.
Its outcome, `check-passed` or `check-failed`, goes to `/var/lib/inbox-core-deploy/check-status` and the history, and never changes the deploy's status, its tag or its failed tags.
A timer, `inbox-core-check.timer`, runs it every day at 07:00 UTC (within half an hour), and a failure reaches Discord ([Alerts and uptime](#alerts-and-uptime)), once while it repeats, and so does the next check that passes.
To stop the daily check: `sudo systemctl disable --now inbox-core-check.timer`.

The deploy gate comes with each tag, but the agent and its timers are installed at first boot only, and later tags never refresh them ([below](#an-instance-made-before-set-mode)).
On an instance made before this change (`grep -q 'check)' /usr/local/sbin/inbox-core-deploy` fails), once a tag with it is deployed, install that tag's agent and the check's timer in place, which keeps the instance and its state:

```sh
grep -q 'check)' /opt/inbox-core/deploy/gitops/inbox-core-deploy  # the deployed tag has it
sudo install -m 0755 /opt/inbox-core/deploy/gitops/inbox-core-deploy /usr/local/sbin/inbox-core-deploy
sudo install -m 0644 /opt/inbox-core/deploy/gitops/systemd/inbox-core-check.service \
  /opt/inbox-core/deploy/gitops/systemd/inbox-core-check.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now inbox-core-check.timer
sudo inbox-core-deploy check
```

### Switch draft and auto, or update the knowledge, in place

The delivery mode and the client's commit are host settings the agent keeps in `/var/lib/inbox-core-deploy/`, so changing them redeploys the current tag on the same instance: conversations, drafts, the dashboard password and the audit records stay.
The user data (`demo_client`, and a `DEMO_MODE` in `demo_extra_settings`) is only what a new instance starts with.
In a shell on the instance ([Shell access](#shell-access)):

```sh
sudo inbox-core-deploy set-mode auto       # or draft, or off; default: the user data's DEMO_MODE, else the client's own [delivery] mode
sudo inbox-core-deploy set-client <full commit id>  # the client's files at that commit, its knowledge file included
sudo inbox-core-deploy set-client default  # back to the user data's commit, or straight to its branch's newest commit if it follows one
sudo inbox-core-deploy status              # set_mode and set_client say what is set
```

The mode may also differ by kind of channel or by inbox, so the website chat can answer on its own while email waits in the draft tab:

```sh
sudo inbox-core-deploy set-mode auto --channel web_widget  # or messenger, instagram, whatsapp, email, zalo
sudo inbox-core-deploy set-mode draft --inbox 12           # a Chatwoot inbox, by the number in its settings page's address
sudo inbox-core-deploy set-mode draft --channel email      # before connecting a Gmail inbox, while the rest runs auto
sudo inbox-core-deploy set-mode default --channel web_widget  # drop that setting: back to the user data's, else the rest of the order
sudo inbox-core-deploy status              # set_mode_channels, set_mode_inboxes, and modes_* for every channel and inbox
```

`set-mode off` stops every channel and inbox, whatever any host or client setting for a channel or inbox says; those settings are kept, and apply again after the next `set-mode` for every channel.
Otherwise the mode for each message comes from the first that names it, the most specific first within each:

1. The host: `set-mode --inbox`, then `set-mode --channel`, then `set-mode` (each over the user data's `DEMO_MODE_INBOXES`, `DEMO_MODE_CHANNELS` and `DEMO_MODE`, entry by entry).
2. The client's `client.toml`: `[delivery.inboxes]`, then `[delivery.channels]`, then `[delivery] mode`.

So any `set-mode` for every channel replaces the client file's channel and inbox settings, and `set-mode default` hands every channel the host does not name back to the client's own settings ([design.md](design.md#a-mode-per-channel-and-per-inbox) has the trade-off).
`status` ends with the mode each channel and inbox is delivered under now, as the running service says, each with where it was set (`modes_inbox_12=draft (the runtime setting for inbox 12); Support email, email`); `./deploy/demo/demo.sh modes` prints the same.
The smoke test that gates each change expects every inbox it checks to be handled in that inbox's own mode.

`set-mode` and the user data's `DEMO_MODE`, `DEMO_MODE_CHANNELS` and `DEMO_MODE_INBOXES` are the host's override: they apply over the settings an administrator changes in the console, so a delivery mode changed there takes effect for the channels and inboxes the host does not name.
The service returns the override as `overrides` in `GET /tab/assistant/settings`; the console's Channels page shows it as a sentence on each inbox row it covers ([the console](chatwoot.md#the-console)).
`set-mode default` drops only what `set-mode` set: a mode the user data names (`DEMO_MODE`, `DEMO_MODE_CHANNELS`, `DEMO_MODE_INBOXES`) still applies over the live version until it is removed from the user data.

### Settings an administrator changed in the console

The service keeps each client's settings as numbered versions in its own database, on the service's data volume ([docs/chatwoot.md](chatwoot.md#settings-you-can-change-while-it-runs)).
What a deploy, a restart or a restore does to them:

- **A deploy never replaces the live version.** `demo.sh up` recreates the containers and keeps the data volume, so the newest version, whoever saved it, is the one the new service starts on.
- **A new commit to the client's file is a new version.** After `set-client`, a followed branch or `redeploy` takes `client.toml` from its commit, the service imports it at start as the next version, from `file`, when its settings differ from the file it imported last; History shows it as from file, and a comment or layout change adds nothing.
  The console's own changes since the last file stay in the version before it, to be restored from History, and the golden cases saved in the console carry into the file's new version.
- **A version that does not build.** A newest version the service cannot build changes nothing for visitors: the service runs the newest earlier one that builds and tells the operator once.
  The smoke test's question list and `status`'s modes read the newest version that validates without building it, so for that one version they can differ from what the service runs, until it is restored or replaced.
- **A backup carries them.** The versions are rows of the service's SQLite database, which every backup copies through SQLite's backup API, so each backup holds the whole history, who saved each version, when and from where.
  A restore brings that history back with the rest of the volume; the mounted file is then imported on the next start as a new version only if it differs from the last file the restored history imported.
  A restore never drops a version a backup held.

A knowledge update is a new commit in the client's repository, reviewed and merged there, then `set-client` with that commit's id: the agent fetches exactly that commit, as for `demo_client` ([Another client](#another-client-instead-of-the-shop)).
A synced change reaches visitors only if the host reads the synced knowledge file; to switch a running host from another file to it, see [Which knowledge file the host reads](#which-knowledge-file-the-host-reads).
To take every merged commit without naming it, follow the branch instead ([below](#follow-the-clients-branch)).
`off` is the kill switch: nothing is sent or drafted, and every message waits for a person.

Each command takes the deploy lock, brings the current tag up again with the smoke test as the gate (about two minutes), and records the outcome:

- `reconfigured`: up and passed; the setting holds for every later redeploy and tag, and across reboots.
- `failed`: the new commit could not be fetched or lacks its files, or the secrets could not be fetched; nothing was started, and the setting is not kept.
- `reverted`: it did not pass the smoke test; the setting before it is put back and brought up again, and the tag is not marked failed.
- `revert-failed`: the setting before it did not pass either; open a shell and look.

Before the first deploy, the command only keeps the setting for it.
`set-client` needs a client in the user data (`demo_client`); it cannot turn the shop into a client.
The settings live on the instance only: replacing the instance (any `terraform apply` that says `must be replaced`) starts again from the user data, so put the mode and the commit you settled on (and the branch, if the instance follows one) into `terraform.tfvars` before the next replacement ([Before a replacement](#before-a-replacement)).

The Messenger live test asks for `auto` for an hour ([messenger.md](messenger.md)): `set-mode auto`, then `set-mode draft` (or `default`) afterwards.

### Switch or reorder the model

The model routes and their order are the `models` parameter, such as `gemini,openrouter`: Gemini straight from Google first, and OpenRouter when Gemini fails, on the same message ([demo.md](demo.md#switching-the-model)).
The parameter is not in the user data, so changing it never replaces the instance, and nothing is rebuilt or redeployed: only the gateway restarts, in seconds to a minute.

1. Set the parameter, from your own machine (signed in as in [step 2](#2-sign-in-with-aws-login)), or in the console under *Systems Manager, Parameter Store*:

   ```sh
   aws ssm put-parameter --region ap-southeast-2 --name /inbox-core/demo/models --type String --overwrite --value openrouter,gemini
   ```

   The routes are `gemini`, `openrouter` and `stand-in`, each at most once, comma separated with no spaces; each needs its key in Parameter Store, except the stand-in.
2. In a shell on the instance ([Shell access](#shell-access)):

   ```sh
   sudo inbox-core-deploy reload-models    # reads the parameters again, restarts the gateway alone, then the smoke test
   sudo inbox-core-deploy models           # what the gateway serves now, first route first
   ```

`reload-models` takes the deploy lock, writes the bundle's settings again from Parameter Store (the routes, and any new or changed model key), restarts the LiteLLM gateway's container and runs the smoke test as the gate.
As the gate of a model change, the smoke test also needs each channel's message to have been classified by a model route (`demo.sh smoke --models`), whatever the client's `[smoke]` table says.
A key that is wrong, or an order whose every route fails, then fails the gate even for a client without the table, instead of handing every message to a person from then on.
A route passed over for the next one still passes, since the next one answered.
Its outcome is `reconfigured`; or `reverted`, when the smoke test fails: the settings before it are put back and the gateway restarted with them, and the tag is not marked failed; or `revert-failed`, when the settings before it fail the same test, as when the old key is out of credit too, or the daily cap is spent, which no route gets past; or `failed`, when Parameter Store cannot be read, and nothing changes.
The agent passes `--models` to the tag's `demo.sh`, so a tag from before it fails every model change's gate; rolled back on purpose to such a tag, change the model by redeploying instead (`sudo inbox-core-deploy redeploy` reads the parameter too).
Without `reload-models`, the next deploy (a new tag, or `redeploy`) picks the parameter up anyway.
A new model key is applied the same way: put it into Parameter Store, then `reload-models`.

`sudo inbox-core-deploy models` prints what the gateway serves, for example:

```text
assistant: gemini, then openrouter, at most 1.00 US dollars a day across them
the gateway serves, first route first:
  order 10   gemini       gemini/gemini-3.5-flash-lite
  order 20   openrouter   openrouter/google/gemini-3.5-flash-lite
```

How many calls each route answered, and how many fell back to the next one, is in `sudo inbox-core-deploy spend` ([Model spend](#model-spend)); a route passed over is logged in the gateway's log with its error, such as OpenRouter's `402` when the account is out of credit (`sudo DEMO_ENV_FILE=/etc/inbox-core/demo.env /opt/inbox-core/deploy/demo/demo.sh logs | grep litellm`).
The parameter is in Parameter Store, not on the instance, so a replacement keeps it.
LiteLLM's own dashboard, where a route can also be reordered live, is reached only through a private tunnel ([The LiteLLM dashboard, privately](#the-litellm-dashboard-privately)).

### Change the model from the console

An administrator can reorder the model routes and replace a model key from the inbox-core tab's **Models** page ([chatwoot.md](chatwoot.md)), at run time: nothing rebuilds an image or replaces the server.
The trade-off, which you chose: the service that serves the tab does not hold the permission to write Parameter Store.
A small broker on the host (`deploy/aws/files/ssm-settings.py`, a systemd service) holds it, through the instance role, which may put exactly three parameters (`models`, `gemini-api-key`, `openrouter-api-key`, under `parameter_prefix`) and no other.
The service reaches the broker over a Unix socket and never receives a key: the broker answers a read with whether each key is set, its last four characters and what OpenRouter says about its credit.
A key is entered once in a masked field and is written, encrypted, to its parameter; it is never shown again.
The tiers (free or billed), the change request, its result and the values from before the change are small files in `/var/lib/inbox-core/settings`, readable by root only.
Then `inbox-core-deploy apply-settings`, run every minute by a timer, finds the request, runs `reload-models` (the gateway restarts alone, every channel is checked, and a model route must have classified each check's message) and, when a check fails, puts the old order or key back, as `reload-models` does; the console shows the outcome.
A change takes about a minute to apply.

To turn it on, on a running instance (no replacement; the user data stays the same):

1. `terraform apply`: it adds one role policy, `write-model-settings`, and changes nothing else.
2. Deploy a release tag that has `deploy/gitops/enable-settings.sh`.
3. In a shell on the instance ([Shell access](#shell-access)), `sudo -i`, then run what `terraform output -raw settings_setup` prints.
   It installs the broker and its configuration (the parameter names come from Terraform's variables), the broker's service, the apply timer and `SETTINGS_COMMAND`, then redeploys so the service gets its socket.
4. Open **Models**: it shows the order, each key's last four characters and a form for each change.

The install copies the broker and the deploy agent from the deployed release once, and later releases do not replace them.
After a release that changes `deploy/aws/files/ssm-settings.py` or `deploy/gitops/inbox-core-deploy`, run what `terraform output -raw settings_setup` prints again: it replaces what it wrote and restarts the broker.

Without the broker the view still shows the spend and says it has no secret store to change; the commands under [Switch or reorder the model](#switch-or-reorder-the-model) work as before.

### Model spend

The gateway records every model call, metadata only, in its own database in the demo's Postgres, for 90 days, with inbox-core's tags: the client, the kind of channel, the Chatwoot inbox and the purpose ([demo.md, "Spend and usage"](demo.md#spend-and-usage)).
In a shell on the instance ([Shell access](#shell-access)):

```sh
sudo inbox-core-deploy spend
```

prints the current window's spend against `demo_daily_budget_usd`, then calls, failed calls and cost by route, by channel and by purpose, for today and for the last 7 days (UTC), and how many calls fell back from Gemini (a quota or `429`) to OpenRouter.
It reads only, so it never waits for a deploy.
`cd /opt/inbox-core && sudo DEMO_ENV_FILE=/etc/inbox-core/demo.env ./deploy/demo/demo.sh spend` prints the same, and works with any deploy agent.

With the alert webhook ([step 8](#8-alerts-to-discord-optional-any-time)), the `spend-watch` container posts to Discord at 50% and at 80% of the daily budget, once per window each, and once a UTC day a summary of the day before; the 100% alert is the service's, as before ([Alerts and uptime](#alerts-and-uptime)).

The records are on the instance's disk, in the Postgres volume: they outlive every deploy, `reload-models` and restart, and are deliberately left out of backups (monitoring data; the spend cap's count is in Redis), so a replacement starts them afresh.

On an instance made before this, nothing needs replacing:

1. Deploy a release tag that has it ([Cut a release](#cut-a-release-that-deploys)), or `sudo inbox-core-deploy redeploy` once the instance runs one: `up` creates the gateway's database and role, turns the records on, keeps them free of text, and starts the spend watch.
   `demo.sh spend` works from then on.
2. The deploy agent itself is installed at first boot, so an older one has no `spend` command (it prints its usage).
   To install the clone's newer agent, run what `terraform output -raw backup_setup` prints again, as `sudo -i` ([Set it up on the running instance](#set-it-up-on-the-running-instance)); it replaces only what it wrote, and runs a backup.

The gateway takes about 100 MiB more with its database, and the spend watch about 40 MiB; the instance's 4 GB has room ([demo.md, "Sizing"](demo.md#sizing)).

### The LiteLLM dashboard, privately

LiteLLM's dashboard shows the gateway's records call by call, and can add or reorder a route live ([demo.md](demo.md#the-litellm-dashboard)).
On the instance it is off unless you turn it on, and then it is published on the instance's loopback address alone (`127.0.0.1:4000`), never through the proxy, the Cloudflare tunnel or the security group, which has no inbound rule.
You reach it from your own machine through Session Manager's port forwarding, which needs the same sign-in and plugin as [Shell access](#shell-access).

1. Turn it on: in a shell on the instance, add the host setting and redeploy, which keeps every conversation and needs no replacement:

   ```sh
   echo 'DEMO_LITELLM_UI=private' | sudo tee -a /etc/inbox-core/demo.settings
   sudo inbox-core-deploy redeploy
   ```

   `DEMO_LITELLM_UI_PORT=<port>` beside it picks another loopback port than 4000.
2. From your own machine, forward a local port to it, and leave the command running:

   ```sh
   aws ssm start-session --profile vnlabs --region ap-southeast-2 --target <instance id> \
     --document-name AWS-StartPortForwardingSession \
     --parameters 'portNumber=["4000"],localPortNumber=["4000"]'
   ```

3. Open http://localhost:4000/ui and sign in with user `admin` and the password `LITELLM_MASTER_KEY`, which a shell on the instance shows with `sudo grep '^LITELLM_MASTER_KEY=' /opt/inbox-core/deploy/demo/.local/secrets.env`.
   The master key is the gateway's administrator key: anyone with it can call the models and spend the day's budget, so copy it into the sign-in form only, never into chats, tickets or screenshots.
4. Close the port forwarding (Ctrl-C) when you are done.

To turn it off, delete the line from `/etc/inbox-core/demo.settings` and redeploy.
Like other host settings, the line lives on this instance only ([Before a replacement](#before-a-replacement)); `demo_extra_settings` accepts `DEMO_LITELLM_UI = "private"` (and refuses `on`) for a new instance.
A model added on the dashboard stays in the gateway's database on this instance, and a replacement does not keep it; the routes in the `models` parameter are what every instance serves.

### The client's test file

A client keeps its full set of tests in its own repository, as a golden set such as `golden.toml` ([docs/chatwoot.md](chatwoot.md#settings-you-can-change-while-it-runs)).
When the pinned commit has a file by that fixed name in the client's directory, beside `client.toml` and `page.toml`, the agent takes it into `/var/lib/inbox-core-deploy/client/golden.toml` and `demo.sh` passes it to the service as `INBOX_CORE_GOLDEN`, mounted read-only at `/config/golden.toml`.
This is a read when the service starts on the commit, not a server rebuild: pointing the host at a new client commit (`set-client`, or a followed branch) restarts the service on it, and a file that differs from the last one imported becomes a new settings version from file, as the service's own import already does.
The console's Test page says which tests came from the file and when, and that when the file changes its tests replace the console's, with the earlier ones kept in History to restore.

A file that is over 1 MiB, is a link or cannot be read is left out, with the reason in the journal, and the deploy goes on.
A file that cannot be read or does not fit the settings is reported to the operator by the kind of problem, never its text, and changes nothing; the service still starts.
A client that never had the file starts with the Test page's empty state, as before; a commit that drops a file imported earlier is not an import, so the tests the console holds, and the note naming the earlier import, stay.
Nothing here changes a client's repository.

### Follow the client's branch

Following a branch, the instance takes each new commit on the client's branch (Vietnam Hearts' `main`) by itself, so a merged knowledge change reaches the demo without anyone naming its commit: the merge is the review.
In a shell on the instance:

```sh
sudo inbox-core-deploy follow-client main     # turn it on: takes main's newest commit now, then on every run
sudo inbox-core-deploy follow-client off      # turn it off: the client stays at the commit it runs now
sudo inbox-core-deploy follow-client default  # back to the user data's branch (demo_client.branch), or none
sudo inbox-core-deploy status                 # follow_client names the branch, or off; failed_client_commits the refused ones
```

It needs no new unit and nothing inbound: the timer that checks for new tags every five minutes also reads the branch's newest commit (`git ls-remote`, no download) on each run, after any new tag.
When that commit is not the one running, the agent applies it exactly as `set-client` would: fetched by its id, brought up on the current tag with the smoke test as the gate, and recorded as `reconfigured`.
What can go wrong never leaves the demo on a bad commit:

- A commit that fails the smoke test is reverted: the commit before it is brought back up (`reverted`, with a Discord alert), and the next runs try the commit again, since the failure may have been the model API or the tunnel rather than the commit.
  After its third revert the commit is recorded in `/var/lib/inbox-core-deploy/client-failed` and never tried again (`failed`, with an alert); `client-attempts` holds the count, and a newer commit on the branch starts it again.
- A revert that fails too (`revert-failed`, with an alert) points at the host, not the commit, so nothing is recorded against it and the next run tries it again.
- A commit that lacks `client.toml` or the knowledge file changes nothing (`failed`, with an alert) and is recorded in `client-failed` at once.
- A branch or commit that cannot be read (GitHub unreachable, a timeout) changes nothing and is only logged; the next run tries again, so the last good client keeps answering.
- The secrets that cannot be fetched change nothing (`failed`); the next run tries again.

The bad commit does run for the minute or two the smoke test takes, as any `set-client` does; a reply sent in that window comes from it.
`pause` holds new commits as it holds new tags.
`set-client <commit>` pins the client, so it turns following off (its log says how to turn it on again).
`set-client default` goes back to the user data's branch, straight to its newest commit in one smoke-tested redeploy; when that commit cannot be read or used, or fails the smoke test and is reverted, it goes back to the user data's commit, and the next run follows the branch (and tries a reverted commit again under the same count).
A failed tag leaves the client alone for that run; the next run follows the branch again.

The trade-off: a commit reaches the demo up to about five minutes after the merge, and the host asks GitHub for the branch's head every five minutes.
A push from the client's repository (a GitHub Action calling AWS Systems Manager, or a webhook) would be immediate, but it needs AWS credentials in the client's repository or an inbound endpoint on the instance, which has none; polling keeps the instance outbound-only and the client's repository free of any access to it.

For a new instance, `branch` in `demo_client` follows from the first boot: the first deploy runs the named commit, and the same run moves to the branch's newest one.

```hcl
demo_client = {
  repository = "https://github.com/vietwillnguyen/vietnam-hearts.git"
  commit     = "<the full 40-character commit id>"
  directory  = "inbox"
  knowledge  = "knowledge.md"
  branch     = "main"
}
```

Adding `branch` changes the user data, so it **replaces the instance** like any change to `demo_client`; without it the user data is unchanged.
The `initial_tag` must have this option (`deploy/gitops/bootstrap.sh --help` lists `--client-branch`).

The agent on an instance is the one its first boot installed, and later tags never refresh it ([below](#an-instance-made-before-set-mode)), so an instance made before this change has no `follow-client` (`grep -q follow-client /usr/local/sbin/inbox-core-deploy` fails).
Once a tag that has it is deployed, install that tag's agent in place, which keeps the instance and reads the same state files and `deploy.conf`, then turn following on:

```sh
grep -q follow-client /opt/inbox-core/deploy/gitops/inbox-core-deploy  # the deployed tag has it
sudo install -m 0755 /opt/inbox-core/deploy/gitops/inbox-core-deploy /usr/local/sbin/inbox-core-deploy
sudo inbox-core-deploy follow-client main
```

### The changelog

Every deploy that ships something adds an entry to a changelog page on the visitor's host, `https://<demo_domain>/changelog/`, in the client's look.
Nobody writes it: after a new tag, or a new client commit (`set-client`, or a followed branch), passes the smoke test, the agent runs `deploy/demo/changelog.py` from the tag now checked out.
Each entry is named by the date it went live in the client's time zone (`[delivery] timezone` in its `client.toml`), CalVer style, such as `2026.12.14`, with `.2`, `.3` and so on for a later deploy the same day.
It lists the changes a visitor or the client would notice, from the commit subjects: for inbox-core, those since the tag the entry before it ran; for the client, those in its directory since the commit before, so a change elsewhere in its repository (its website, say) is not listed.
Features, fixes and speed-ups are listed, worded as plain sentences (`feat(delivery): say the assistant is automated (#50)` becomes "Say the assistant is automated."); documentation, tests, chores and CI are left out.

A change of mode, a redeploy, a rolled-back tag and a restore ship nothing new, so they add no entry.
The entries are kept in `/var/lib/inbox-core-deploy/changelog.jsonl`, the changelog's source of truth, in the order they were recorded; the page is rebuilt from it after each entry.
Each entry counts from the one before it, so an entry the agent could not write (it says so in the journal and the deploy stands) is covered by the next.
A tag from before the changelog writes none, and neither does an instance whose agent predates it (`grep -q changelog /usr/local/sbin/inbox-core-deploy` fails on one).
Once a tag that has it is deployed, install that tag's agent in place, as for [following a branch](#follow-the-clients-branch); the next deploy that ships something writes the first entry:

```sh
sudo install -m 0755 /opt/inbox-core/deploy/gitops/inbox-core-deploy /usr/local/sbin/inbox-core-deploy
```

The file is on the instance only, so a replaced instance starts a new changelog; backups do not keep it.

The page takes its colours, fonts and website link from the client's `page.toml`, and shows the logo it names beside the client's name, in the font `fonts.wordmark` names ([docs/demo.md](demo.md#the-pages-look)).
The agent takes that logo from anywhere in the client's repository at the same commit (a PNG, JPEG or WebP image of at most 1 MiB); without one, or with one it cannot take, the page shows the name alone.
It also names the logo to `demo.sh` as `DEMO_LOGO`, which serves it beside the visitor's page and shows it in the widget's header beside the client's name; the owner's dashboard carries the product's name and logo instead ([docs/demo.md](demo.md#the-dashboards-brand)).
Without a `page.toml`, as for the shop, the page keeps the demo's own look.

### An instance made before set-mode

The agent, its secrets fetcher and the parameter names are written to the instance at first boot only, and later tags never refresh them.
So an instance made from a tag without `set-mode` has no `set-mode` or `set-client`, sends no deploy alerts, cannot read `/inbox-core/demo/alert-url`, and keeps its audit records in the service's container log only.
On such an instance `grep -q set-mode /usr/local/sbin/inbox-core-deploy` fails.

It takes one replacement to move on, after which every change above is in place:

1. Export what you want to keep, in a shell on the old instance: the audit records, which are in its container log (`sudo docker logs $(sudo docker ps -q --filter label=com.docker.compose.service=inbox-core) > /tmp/old-service.log 2>&1`, then copy the file off), and anything else from its conversations.
2. Set `initial_tag` in `terraform.tfvars` to a release tag that has the change (`git show <tag>:deploy/gitops/inbox-core-deploy | grep -q set-mode` succeeds).
3. `terraform plan`, which says `must be replaced` for the instance (the user data now names the optional parameters); then `terraform apply`.
4. Read the new dashboard password from the new instance's `people.env` ([Watch the first boot](#3-watch-the-first-boot)).

The conversations, the generated secrets and the dashboard password of the old instance are lost, once, unless backups are set up on it first ([Set it up on the running instance](#set-it-up-on-the-running-instance), which also installs the newer agent): then step 1 is a backup, and a restore on the new instance brings them back ([Replace the instance, keeping its data](#replace-the-instance-keeping-its-data)).

### An instance made before the knowledge time

The deploy agent that writes `DEMO_KNOWLEDGE_CHANGED`, the time the console's Knowledge view shows as when the knowledge last changed, comes with each tag, but the agent itself is installed at first boot only.
Until it is replaced, the view shows each source's loaded entries and no time.
On such an instance `grep -q DEMO_KNOWLEDGE_CHANGED /usr/local/sbin/inbox-core-deploy` fails.
Once a tag with the change is deployed, install that tag's agent in place, which keeps the instance and its state, and redeploy:

```sh
grep -q DEMO_KNOWLEDGE_CHANGED /opt/inbox-core/deploy/gitops/inbox-core-deploy  # the deployed tag has it
sudo install -m 0755 /opt/inbox-core/deploy/gitops/inbox-core-deploy /usr/local/sbin/inbox-core-deploy
sudo inbox-core-deploy redeploy
```

### An instance made before the models parameter

On an instance made before the `models` parameter, the model is fixed in the user data (`DEMO_MODEL`), and the instance may read only the one key it was made with.
It keeps working as it is after every later tag: one route, no fallback, and changing the model or adding the second key means replacing it.
`sudo grep -c DEMO_MODELS /etc/inbox-core/ssm-secrets.conf` prints `0` on such an instance.

It takes one replacement, with its data kept, to move on; after it the model is switched as [above](#switch-or-reorder-the-model), with no replacement:

1. Put both model keys into Parameter Store ([step 6](#6-the-model-keys-in-parameter-store)); the existing `openrouter-api-key` stays as it is.
2. In `terraform.tfvars`, take out `demo_model`, and take `OPENROUTER_API_KEY` or `GEMINI_API_KEY` out of `secret_parameters` if you set it there (a key named there stays required, so its route can never be skipped); set `demo_models` if the order should not be `gemini,openrouter`.
   Carry the instance's own settings over as for any replacement ([Before a replacement](#before-a-replacement)).
3. Follow [Replace the instance, keeping its data](#replace-the-instance-keeping-its-data): `pause` and `backup` on the old instance, then `initial_tag` (a release tag that has this change), `backups_from_first_boot = true` and `terraform apply`, whose `plan` creates the `models` parameter, changes the role to read it and both keys, and says `must be replaced` for the instance; then `restore` the backup on the new instance.
4. On the new instance, `sudo inbox-core-deploy models` shows both routes, Gemini first.

That rollout is a decision of its own: until it is made, the old instance runs on as before.

### An instance made before the Gmail inbox

The email inbox needs two things an older instance does not have: the role's permission to read the Google client's two parameters, and the security group's outbound rules for IMAP (993) and mail submission (587).
`sudo grep -c GOOGLE_OAUTH /etc/inbox-core/ssm-secrets.conf` prints `0` on such an instance.
It keeps working as it is after every later tag, with no email inbox: the seed and the containers see no Google client, and the dashboard offers no Gmail inbox.

The change is in `terraform apply` for this tag: the security group gains its two rules in place, the role gains the two parameters in place, and the instance **must be replaced**, because the parameter names are in its user data.
So it takes one replacement, with its data kept, which is the same one [the models parameter](#an-instance-made-before-the-models-parameter) needs: an instance that has neither does both in one apply.

1. Create the two Google parameters first ([chatwoot.md, "Email"](chatwoot.md#email), steps 1 and 2), or later: a deploy goes on without them.
2. Carry the instance's own settings over ([Before a replacement](#before-a-replacement)), and follow [Replace the instance, keeping its data](#replace-the-instance-keeping-its-data): `pause` and `backup` on the old instance, then `initial_tag` (a release tag that has this change), `backups_from_first_boot = true` and `terraform apply`, whose `plan` updates the security group and the role in place and says `must be replaced` for the instance; then `restore` the backup on the new instance.
3. Connect the Messenger, Instagram and Gmail inboxes again where the restore did not bring them back ([Before a replacement](#before-a-replacement)), then `sudo inbox-core-deploy redeploy`, which attaches the bot to them.

That rollout is a decision of its own, like the models parameter's: until it is made, the old instance runs on without email.

### An instance made before Chatwoot's email

Chatwoot's email needs two things an older instance does not have: the role's permission to read `/inbox-core/demo/resend-api-key`, and the parameter's name in the secrets fetcher's list, `/etc/inbox-core/ssm-secrets.conf`, which first boot wrote from the user data and later tags never refresh.
`sudo grep -c resend-api-key /etc/inbox-core/ssm-secrets.conf` prints `0` on such an instance.
It keeps working as it is after every later tag, sending no email.
The security group already lets it out on 587 (since the Gmail inbox); an instance made before that needs [that replacement](#an-instance-made-before-the-gmail-inbox) instead, which brings this as well.

A plain `terraform apply` would replace the instance, because the parameter's name is in its user data.
Refresh it in place instead, keeping the instance and its data, once a tag with this change is deployed on it:

1. Create the parameter ([Settings and secrets](#settings-and-secrets)).
2. Give the role the parameter, and nothing else: `terraform plan -target=aws_iam_role_policy.read_secrets` shows the role policy updated in place and nothing replaced; then `terraform apply -target=aws_iam_role_policy.read_secrets`.
3. Add the parameter to the fetcher's list on the instance, and deploy:

   ```sh
   sudo sed -i 's|^OPTIONAL_PARAMETERS="|&DEMO_SMTP_PASSWORD=/inbox-core/demo/resend-api-key |' /etc/inbox-core/ssm-secrets.conf
   sudo /usr/local/libexec/inbox-core/fetch-secrets 2>/dev/null | grep -c '^DEMO_SMTP_PASSWORD='   # 1, without printing it
   sudo inbox-core-deploy redeploy
   ```

The deploy agent itself needs no new version: it hands every secret the fetcher prints to `demo.sh`, which gives the SMTP settings to Chatwoot.
After this, an untargeted `terraform plan` still says `must be replaced` for the instance, because its user data is older than the code's: the replacement adds nothing the instance lacks, so make it when it suits ([Replace the instance, keeping its data](#replace-the-instance-keeping-its-data)), and until then apply other changes with `-target`, or check that a plan replaces nothing else.

### Settings and secrets

- A new model key, another model or another order: put the key or the routes into Parameter Store, then `sudo inbox-core-deploy reload-models` on the instance, which restarts the gateway alone ([Switch or reorder the model](#switch-or-reorder-the-model)).
  An instance made before the `models` parameter needs one replacement first ([above](#an-instance-made-before-the-models-parameter)).
- A new tunnel token: with `manage_cloudflare = true`, `terraform apply -replace='cloudflare_zero_trust_tunnel_cloudflared.demo[0]'` makes a new tunnel, points the records at it and writes its token to Parameter Store (the parameter is replaced with the tunnel); then `sudo inbox-core-deploy redeploy`.
  With the dashboard tunnel, put the new token into Parameter Store as above, then redeploy.
- The delivery mode and the client's commit are changed on the instance, without a new one ([above](#switch-draft-and-auto-or-update-the-knowledge-in-place)).
  So are the model routes, in Parameter Store ([above](#switch-or-reorder-the-model)).
- An alert webhook: create or change `/inbox-core/demo/alert-url` ([step 8](#8-alerts-to-discord-optional-any-time)), then `sudo inbox-core-deploy redeploy`.
- The Gmail inbox's Google client: create or change `/inbox-core/demo/google-oauth-client-id` and `/inbox-core/demo/google-oauth-client-secret` with `put_secret` ([step 6](#6-the-model-keys-in-parameter-store)), then `sudo inbox-core-deploy redeploy`, which gives them to Chatwoot.
  Then `sudo inbox-core-deploy set-mode draft --channel email` before connecting the mailbox, so a mode for every channel such as `set-mode auto` does not reach email and every email answer waits in the draft tab; `set-mode` redeploys and runs the seed, which attaches the bot to every email inbox, so it comes first.
  Then connect the mailbox in the dashboard ([chatwoot.md, "Email"](chatwoot.md#email)).
  The seed's `inbox-core unavailable` rule only sends its holding message in the website chat, never by email ([chatwoot.md](chatwoot.md#when-the-service-is-down)).
  An instance made before the Gmail inbox cannot read them yet ([below](#an-instance-made-before-the-gmail-inbox)).
- Chatwoot's email (password resets, invitations and the owner's notifications): create or change `/inbox-core/demo/resend-api-key` with `put_secret` ([step 6](#6-the-model-keys-in-parameter-store)), a Resend API key with sending access in an account where the sender's domain is verified (`vnlabs.dev` was verified on 2026-12-17), then `sudo inbox-core-deploy redeploy`, which gives Chatwoot Resend's SMTP server and sends as `inbox-core <no-reply@vnlabs.dev>` ([demo.md](demo.md#email-from-chatwoot)).
  The sender is a host setting (`DEMO_MAIL_SENDER`), in `demo_extra_settings` for a new instance.
  A send that fails, for example from a domain that is not verified, shows only in Chatwoot's `sidekiq` logs, while `redeploy` still reports email as on.
  Delete the parameter and redeploy to stop sending email.
  An instance made before this change cannot read it yet ([below](#an-instance-made-before-chatwoots-email)).
- Instagram's Unified Login configuration ID ([instagram.md](instagram.md#2-give-chatwoot-the-settings)) is not a secret, so it is a host setting rather than a parameter.
  On a running instance, add it to `/etc/inbox-core/demo.settings`, which the agent reads before every deploy, and redeploy, in a shell on the instance ([Shell access](#shell-access)):

  ```sh
  echo 'INSTAGRAM_CONFIGURATION_ID=<the configuration ID>' | sudo tee -a /etc/inbox-core/demo.settings
  sudo inbox-core-deploy redeploy
  ```

  Like the delivery mode, the line lives on this instance only: add `INSTAGRAM_CONFIGURATION_ID` to `demo_extra_settings` at the next replacement, not before, since changing that map replaces the instance.
  The Meta app ID, secret and verify token it uses are Messenger's `FB_*` parameters, so an instance that already has those needs no new parameter.
  The Chatwoot encryption keys that Unified Login and the Gmail inboxes' sign-in tokens ([Connecting a Gmail mailbox](chatwoot.md#connecting-a-gmail-mailbox-one-time-by-the-owner)) need are generated on the instance with the other generated secrets, on the first `up` of a tag that has them, and kept across later tags; they are in every backup and come back with the rest of Chatwoot's data in a restore ([Backups](#backups)).
- The LiteLLM dashboard, through a private tunnel only: the host setting `DEMO_LITELLM_UI=private`, then `sudo inbox-core-deploy redeploy` ([The LiteLLM dashboard, privately](#the-litellm-dashboard-privately)); no replacement.
- Any other bundle setting (`demo_daily_budget_usd`, `demo_extra_settings`, `demo_client`, `optional_secret_parameters`, the host names, the region, the instance type) is changed in `terraform.tfvars`, followed by `terraform apply`.
  **This replaces the instance**: the settings are in the user data, so `apply` destroys the old instance and creates a new one, which boots fresh at `initial_tag` (set that to the current tag first, and see [Before a replacement](#before-a-replacement)).
  The old instance's conversations, generated secrets and dashboard password are lost, unless you back it up first and restore the backup onto the new one ([Replace the instance, keeping its data](#replace-the-instance-keeping-its-data)).
  `terraform plan` says `must be replaced` before it happens.
- How long conversations are kept is `DEMO_RESET_DAYS` in `demo_extra_settings`: a whole number of days (1 unless set) or `"off"`, which deletes no conversation and keeps them until deleted on request.
  The visitor's page and the widget's tagline state the period the setting gives ([demo.md](demo.md#keeping-conversations)).
  How long the audit records are kept is `DEMO_AUDIT_DAYS` beside it, whatever `DEMO_RESET_DAYS` says: 400 days unless set, from 62 to 3650; older ones are deleted each hour, with `"off"` too.

  ```hcl
  demo_extra_settings = { DEMO_RESET_DAYS = "off", DEMO_AUDIT_DAYS = "730" }
  ```
- A newer Ubuntu image does not replace the instance (`ami` is ignored); the instance updates itself. To move to a new image on purpose, `terraform apply -replace=aws_instance.demo`.

### Before a replacement

What `set-mode`, `set-client`, a line added to `/etc/inbox-core/demo.settings` and an edited `CLIENT_KNOWLEDGE` changed lives on the instance only, and a replacement drops it without a word.
Before any `terraform apply` whose `plan` says `must be replaced`, carry it into `terraform.tfvars` in the same apply:

1. The delivery mode: `DEMO_MODE` in `demo_extra_settings` (`set_mode` in `sudo inbox-core-deploy status`), and `DEMO_MODE_CHANNELS` and `DEMO_MODE_INBOXES` for the modes by channel and inbox (`set_mode_channels` and `set_mode_inboxes`, as `web_widget=auto,email=draft`).
2. The client's commit: `commit` in `demo_client` (`set_client` in the status), the branch it follows: `branch` in `demo_client` (`follow_client` in the status), and its knowledge file: `knowledge` in `demo_client` (`grep '^CLIENT_KNOWLEDGE=' /etc/inbox-core/deploy.conf`).
3. Host settings added by hand, such as `INSTAGRAM_CONFIGURATION_ID` and `DEMO_LITELLM_UI`: into `demo_extra_settings` (`sudo cat /etc/inbox-core/demo.settings` shows them, and holds no secret).
4. `initial_tag`: the `current` tag in the status, so the new instance starts at a tag that passes the smoke test ([step 7](#7-the-first-release-tag)).
5. Export the audit records ([Audit records](#audit-records)) and any conversation you need.
6. The settings versions saved in the console: they live only on the service's data volume, so a replacement without a restore loses every one and starts again from the client's file.
   The approved-answers versions live in the same database and are backed up and restored with it; a replacement without a restore loses them too.
   Back up first and restore ([Replace the instance, keeping its data](#replace-the-instance-keeping-its-data)), or export each version you need from History as TOML (`GET /tab/assistant/settings/versions/N/export`) into the client's repository and name that commit in `demo_client`.
   Approved answers export as Markdown (`GET /tab/assistant/answers/versions/N/export`), the answers-file format.
   The export holds the settings only: the golden cases saved with a version come back only through a backup and restore.

The model routes need nothing: they are in the `models` parameter, which a replacement keeps.

```hcl
initial_tag         = "demo-v<the current tag's version>"
demo_extra_settings = { DEMO_MODE = "draft", INSTAGRAM_CONFIGURATION_ID = "<the configuration ID>" }
```

After the apply, the new instance takes 15 to 20 minutes to boot and deploy, and answers Cloudflare's error 1033 until then ([Watch the first boot](#3-watch-the-first-boot)).
Then copy its new dashboard password ([Watch the first boot](#3-watch-the-first-boot)).
Chatwoot's data goes with the old instance, its Messenger and Instagram inboxes included: connect them again ([messenger.md, step 4](messenger.md#4-connect-the-page-in-chatwoot), [instagram.md, step 5](instagram.md#5-connect-the-account-in-chatwoot)), then run `sudo inbox-core-deploy redeploy`, which attaches the bot to them.

### Another client instead of the shop

The bundle runs the made-up shop unless `demo_client` names another client, as `DEMO_CLIENT_DIR` does on your own machine ([demo.md](demo.md#with-another-clients-configuration)).
It names a public git repository, the full id of the commit to take the client from, the client's directory in it (holding `client.toml`), and the knowledge file relative to that directory (`knowledge.md` unless named).
For Vietnam Hearts, in `terraform.tfvars`:

```hcl
demo_client = {
  repository = "https://github.com/vietwillnguyen/vietnam-hearts.git"
  commit     = "<the full 40-character commit id>"
  directory  = "inbox"
  knowledge  = "knowledge.md"
}
```

`git ls-remote https://github.com/vietwillnguyen/vietnam-hearts.git refs/heads/main` prints the newest commit on `main`; check that it holds the client you mean before naming it.
`knowledge` must name the file the bot is meant to answer from.
For a client whose knowledge is synced ([knowledge-sync.md](knowledge-sync.md)), that is the sync's output file (`KNOWLEDGE_SYNC_OUT`, relative to the client's directory, such as `knowledge.md`), which already holds the hand-written answers first.
Naming the hand-written file instead (such as `answers.md`) runs the demo, but nothing synced from the website, Drive or Instagram ever reaches visitors, however many sync pull requests are merged.

Before every deploy, the agent fetches exactly that commit by its id, never a branch, so a push to the client's repository changes nothing until you name a newer commit, unless the instance follows the branch ([Follow the client's branch](#follow-the-clients-branch)); git checks every object it receives against its id.
It takes `client.toml` and the knowledge file (regular files only, never a symlink) into `/var/lib/inbox-core-deploy/client/`, with the client's `page.toml` when the commit has one, the client's test file `golden.toml` ([The client's test file](#the-clients-test-file)) when the commit has one, and the logo it names for the widget and the changelog ([The changelog](#the-changelog)), and keeps the fetched commit, so a redeploy needs no network.
If the commit cannot be fetched or lacks either file, the deploy stops before anything changes: the running release keeps running with its settings, the status says `failed` (the journal has the reason), and the tag is tried again on the next run.
`sudo inbox-core-deploy status` names the client the host deploys.

The client's own configuration applies, its delivery mode included, unless `set-mode` chose another: Vietnam Hearts is in `draft` mode, so every answer waits in the draft tab for you to send.
The service checks the rest of the configuration as it starts, against the inbox-core version of the tag being deployed; a configuration it refuses fails the deploy like a failing release.
Give it real models (`gemini`, `openrouter` or both in the `models` parameter): the stand-in's keyword rules are the shop's, so it would hand every message to a person.

Setting or changing `demo_client` **replaces the instance**, as for every bundle setting above; to move a running instance to a newer commit of the same client, use `sudo inbox-core-deploy set-client` instead ([in place](#switch-draft-and-auto-or-update-the-knowledge-in-place)), and to read another knowledge file, see below.
The new instance boots at `initial_tag`, so that tag must have this option: its `deploy/gitops/bootstrap.sh --help` lists `--client-repository`.
An older tag's bootstrap stops on the unknown option and deploys nothing.
Without `demo_client`, the user data is the same as before this option existed, so adding it to the code changes nothing on an instance that runs the shop.

### A client that reads the conversation so far

A client whose configuration sets `[history]`, or `[suggestions]` with `enabled = true`, needs a token that may list a conversation's messages, which the deploy makes itself: the seed makes a dedicated agent, the history reader, and gives the service its token ([demo.md](demo.md#reading-the-conversation-so-far)), with nothing to put in Parameter Store.
Only a tag whose bundle has the reader can run such a client.
A tag from before history refuses the `[history]` table, and one from before the reader stops at start-up without `CHATWOOT_HISTORY_TOKEN`; either way the smoke test fails and the client's commit is reverted ([Follow the client's branch](#follow-the-clients-branch)).
So turn it on in this order:

1. Make the client's published privacy wording say that earlier messages of a conversation, the team's replies included, go to the model provider.
2. Deploy a tag that has the reader: on the instance, `grep -qs HISTORY_READER /opt/inbox-core/deploy/chatwoot/seed.rb /opt/inbox-core/deploy/chatwoot/seed_account.rb` succeeds for the `current` tag in `sudo inbox-core-deploy status`.
3. Merge the client's change that sets `[history]`, with `delivery.max_bot_replies_per_conversation` at most 10, or name its commit with `set-client`.

The owner's dashboard then lists the reader under Settings > Agents, as "History reader (inbox-core, not a person)".
Removing `[history]` and `[suggestions]` from the client's configuration deletes the reader and its token at the next deploy.
Turning on suggested answers has the same order: privacy wording first (it says replies from the team reach the model provider), then a tag that has the reader, then the switch: an administrator's tick and publish in the console's Knowledge page, or the client's change setting `[suggestions] enabled = true`. A client turned on from the console whose file sets neither setting has no reader made for it, so the administrator types the reader key once in the same card.

### Which knowledge file the host reads

`demo_client.knowledge` is only what a new instance starts with: the first boot writes it to `/etc/inbox-core/deploy.conf` as `CLIENT_KNOWLEDGE`, and the agent reads that file before every run.
No `inbox-core-deploy` command changes it, and changing `knowledge` in `terraform.tfvars` replaces the instance like any change to `demo_client`.
To switch a running host, such as from `answers.md` to the synced `knowledge.md`, keeping the instance, in a shell on the instance ([Shell access](#shell-access)):

1. Check that the file is in the client's directory at the commit the host runs (`client` in `sudo inbox-core-deploy status`), and, when it follows a branch, on that branch.
   A deploy whose commit lacks it stops before anything changes (`failed`), and a followed branch's new commit without it is refused for good ([Follow the client's branch](#follow-the-clients-branch)).
2. Edit the line, a path relative to the client's directory:

   ```sh
   sudo sed -i 's/^CLIENT_KNOWLEDGE=.*/CLIENT_KNOWLEDGE=knowledge.md/' /etc/inbox-core/deploy.conf
   grep '^CLIENT_KNOWLEDGE=' /etc/inbox-core/deploy.conf
   ```

3. Apply it: `sudo inbox-core-deploy redeploy` brings the current tag up again with the new file, with the smoke test as the gate.
   Without it, the next deploy picks it up: a new tag, or, on a host that follows a branch, the next new commit on it; a run that finds nothing new changes nothing.
4. Check `sudo inbox-core-deploy status` for the outcome, and ask the demo a question only a synced source answers.

Like `set-client`'s choice, the line lives on this instance only: leave `terraform.tfvars` as it is until the next replacement, since changing `knowledge` there alone would replace the instance, and carry it over then ([Before a replacement](#before-a-replacement)).

### The knowledge sync reads the console's sources

A client's nightly knowledge sync reads the sources saved in the console from the instance, with a read key ([knowledge-sync.md](knowledge-sync.md#how-the-sync-gets-the-list)).
The first `up` of a tag that has it makes the key on the instance, beside the tab secret, keeps it in `/opt/inbox-core/deploy/demo/.local/secrets.env` as `INBOX_CORE_SYNC_READ_KEY`, and gives it to the service; it is never replaced, and every backup holds it.
From then on the console's Knowledge page says a source is read at the next nightly sync, so give the client's repository its two settings the same day:

1. The variable `KNOWLEDGE_SYNC_SOURCES_URL`: the address the deploy's log and `urls` print on the `Knowledge sync` line ([Everything you can open](#everything-you-can-open)), `https://<bot host>/tab/sync/knowledge-sources`.
2. The secret `KNOWLEDGE_SYNC_READ_KEY`: the value a shell on the instance shows with `sudo sed -n 's/^INBOX_CORE_SYNC_READ_KEY=//p' /opt/inbox-core/deploy/demo/.local/secrets.env`.
   It reads only the client's list of sources, but copy it into the repository's secret only, never into chats, tickets or screenshots.

The sync of a repository with the workflow in this repository reads them as they are; a repository with a sync script of its own reads them only once its script does.
A replacement makes a new key unless a backup is restored onto it ([Replace the instance, keeping its data](#replace-the-instance-keeping-its-data)); then set the secret again, or the sync fails with "the service refused the read key" and changes nothing.

## Running it

### Shell access

```sh
aws ssm start-session --profile vnlabs --region ap-southeast-2 --target <instance id>
```

There is no SSH key and no port 22.
`start-session` needs the [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) for the AWS CLI; without it the command returns to your own shell without a session.
On Ubuntu or Debian (WSL included), on x86_64:

```sh
curl -fsSLo /tmp/session-manager-plugin.deb \
  https://s3.amazonaws.com/session-manager-downloads/plugin/latest/ubuntu_64bit/session-manager-plugin.deb
sudo dpkg -i /tmp/session-manager-plugin.deb
session-manager-plugin --version
```

Use `ubuntu_arm64` in the path on Arm; the AWS page above covers macOS, Windows and other Linux.

To check the deploy without a shell, run the command through Run Command and read its output:

```sh
id=$(aws ssm send-command --profile vnlabs --region ap-southeast-2 \
  --instance-ids <instance id> --document-name AWS-RunShellScript \
  --parameters 'commands=["inbox-core-deploy status"]' \
  --query Command.CommandId --output text)
sleep 5
aws ssm get-command-invocation --profile vnlabs --region ap-southeast-2 \
  --command-id "$id" --instance-id <instance id> \
  --query '[Status, StandardOutputContent, StandardErrorContent]' --output text
```

Run Command runs as root, so no `sudo` is needed.
`sudo -i` gives root; `cd /opt/inbox-core && sudo DEMO_ENV_FILE=/etc/inbox-core/demo.env ./deploy/demo/demo.sh status` (or `memory`, `logs`, `reset`) runs the bundle's own commands.

### What runs on the host

- Security updates are installed every day (`unattended-upgrades`), and the instance reboots at 04:30 UTC when one needs it; every container comes back with Docker.
- Logs are bounded: the journal at 500 MB, every container's log at three files of 10 MB, the deploy history rotated monthly.
- A 2 GB swap file gives the image build room.
- Containers cannot reach the instance's credentials: the metadata service answers one network hop only (IMDSv2 with a hop limit of 1).
- The proxy listens on the instance's loopback only; cloudflared reaches it on the compose network.

### Alerts and uptime

With the webhook in Parameter Store ([step 8](#8-alerts-to-discord-optional-any-time)), these reach the Discord channel:

| Alert | From | When |
|---|---|---|
| A conversation was handed to a person; a drafted reply is waiting for approval | The service (Apprise), with a link to the conversation in the dashboard | Every hand-off and every held draft, except the smoke test's own |
| The service hit a bug (an unexpected exception): the exception type only | The service | The first time of the UTC day for each exception type |
| The daily model budget is used up, or no model route can be reached | The service | The first message of the UTC day that the gateway refuses (the cap) or that every route fails; until a route answers again every visitor gets the holding message. One route failing while the next answers sends nothing: the visitor is answered |
| 50% or 80% of the daily model budget is spent | The spend watch, beside the gateway ([Model spend](#model-spend)) | Once per window of the spend cap for each, with the window's spend and when it renews |
| The model spend of the day before: calls, failures, fallbacks and cost by route, channel and purpose | The spend watch | Once a UTC day |
| A deploy `failed`, was `rolled-back`, `rollback-failed`, `reverted` or `revert-failed` | The deploy agent, on the host | Once for each outcome, also while the timer repeats it; and once more when a deploy succeeds again |
| A check of every channel failed (`check-failed`), or passes again | The deploy agent, on the host ([Check every channel](#check-every-channel-on-demand-and-every-day)) | Once while the daily check, or `inbox-core-deploy check`, keeps failing; once more when one passes |
| A deploy's smoke test passed with a warning (`smoke-warned`): a Messenger, Instagram or WhatsApp inbox to reconnect, or with no app secret | The deploy agent, on the host ([Check every channel](#check-every-channel-on-demand-and-every-day)) | Once while the same warning lasts |
| An address is down, or back up | The uptime workflow on GitHub | When the state changes between two checks |

The service's alerts carry fixed phrases, category and tier names and the link; never what a visitor wrote, their name or their address.
The agent's carry the outcome, the tag, the client's commit and the mode.
The spend watch's carry fixed phrases and numbers, route names and the tags' fixed words.
An alert that cannot be sent is logged and changes nothing else; the webhook URL is never logged.
A URL that cannot be used at all turns alerts off with a warning, never the service or a deploy ([step 8](#8-alerts-to-discord-optional-any-time)).
Chatwoot's own notifications (the bell, browser push) still work beside them.
Chatwoot also emails its notifications once `/inbox-core/demo/resend-api-key` is set, through Resend's SMTP server ([Settings and secrets](#settings-and-secrets)); without it Chatwoot sends no email, since the bundle sets up no mail server of its own.

The uptime check (`.github/workflows/uptime.yml`, `deploy/uptime/check.sh`) asks the three addresses in `UPTIME_URLS` every ten minutes from GitHub's runners, so it sees what a visitor sees, Cloudflare and the tunnel included; an address is up when it answers 2xx or 3xx within 20 seconds, after two retries.
A run fails while anything is down, so the Actions page shows it too.
It was chosen because it needs no new account, costs nothing for a public repository, and is tested here; the trade-offs:

- GitHub starts scheduled runs on a best-effort basis: a run can start some minutes late or, under heavy load, be dropped, so an outage can take 10 to 30 minutes to be reported.
- In a public repository GitHub turns the schedule off after 60 days without a commit, and mails the owner first; any commit, or enabling the workflow again, restarts it.
- Cloudflare's Bot Fight Mode may challenge GitHub's runners with a 403; turn it off for the zone if it does.
  The Browser Integrity Check lets the check through: it sends curl's User-Agent, not Python's default.
- A run learns the last state only from how the last run ended, so the "down" message is posted once, when the outage starts, and tried three times; if all three posts fail, that outage is never announced, and only its "back up" message reaches Discord.

A dedicated monitor such as UptimeRobot's free plan checks every five minutes from several places and has its own Discord integration, if a faster report is ever needed; it takes an account, made once by the owner.

### Audit records

The service writes one audit record per message to `/data/audit/audit.jsonl` on its data volume (`inboxcore-demo_service_data`, on the instance's disk), so the records outlive every redeploy, `set-mode`, `set-client`, new tag and container restart.
The hourly reset job deletes conversations, never the records; nothing trims the file, which grows by about a kilobyte per message.
A replacement starts with an empty volume; the records are in every backup and come back with a restore ([Backups](#backups)).

A record holds ids and decisions only: the conversation's and message's numbers in Chatwoot, the category, tier, confidence, decision and its reason (fixed phrases, category names and numbers), the delivery mode and outcome, knowledge entry ids with their scores, guard and post-check names, and which notifications were sent.
It has no field for what a visitor wrote, their name, email address or phone number; that has not changed by keeping them in a file.

```sh
cd /opt/inbox-core && sudo DEMO_ENV_FILE=/etc/inbox-core/demo.env ./deploy/demo/demo.sh audit > /tmp/audit.jsonl
```

To read them as a trace page, copy the file to your machine and run the viewer in a checkout ([docs/demo.md](demo.md#tracing-live-answers)).

### Files on the instance

| Path | What |
|---|---|
| `/etc/inbox-core/demo.settings` | The bundle's settings, without secrets (from the user data) |
| `/etc/inbox-core/ssm-secrets.conf` | The region and the parameter names |
| `/etc/inbox-core/demo.env` | Settings plus secrets, mode 600, rewritten before every deploy |
| `/etc/inbox-core/deploy.conf` | The agent's configuration (`deploy/gitops/deploy.conf.example`) |
| `/opt/inbox-core` | The clone the agent checks tags out in; `deploy/demo/.local/` holds the generated secrets, and `deploy/demo/.local/page/changelog/` the changelog page |
| `/var/lib/inbox-core-deploy/` | `current`, `failed`, `status`, `history.log`; `mode`, `mode-channels`, `mode-inboxes`, `client-commit` and `client-branch` when `set-mode`, `set-client`, `follow-client` or a followed branch set them; `client-failed`, the commits of a followed branch that were refused; `client-attempts`, the commit being tried again and its count; `alerted`, the last alert sent; `changelog.jsonl`, the changelog's entries; with `demo_client`, `client/` (the files the bundle reads, with `page.toml`, `golden.toml` and `logo` when the client has them) and `client.git` (the fetched commits) |
| `inboxcore-demo_service_data` (Docker volume) | The service's database and `audit/audit.jsonl`, the audit records |
| `inboxcore-demo_postgres_data` (Docker volume) | Chatwoot's database, and the gateway's own `litellm` database with its spend records (90 days, not backed up) |
| `/etc/inbox-core/backup-s3.conf`, `/usr/local/libexec/inbox-core/backup-s3` | The backup bucket, prefix and region, and the command that uploads to it ([Backups](#backups)) |
| `/var/lib/inbox-core-deploy/backup-status` | The last backup or restore: when, the outcome, the backup's name |

## Backups

Every six hours the deploy agent backs the demo up to a private S3 bucket in the project's region, so the conversations survive a lost or replaced instance.
Each backup is one archive (`demo.sh backup`) of everything a restore onto a fresh instance needs:

- Chatwoot's database: every conversation, message, contact, inbox and setting, the Messenger and Instagram connections among them.
- The files Chatwoot stored: attachments and pictures.
- The service's data volume: its database (held drafts, what it knows about each conversation, and every version of the client's settings with its history) and the audit records.
- The secrets the bundle generated (`.local/secrets.env`): the database password, Chatwoot's `SECRET_KEY_BASE`, and its Active Record encryption keys, without which the encrypted columns (Messenger's page tokens, Instagram's tokens, Gmail and Outlook inboxes' sign-in tokens, the agent bot's secret) cannot be read again.
- The dashboard sign-in (`.local/people.env`).

The database is dumped in one transaction and the service's SQLite database copied through SQLite's backup API, so the demo keeps running while it is backed up.
A backup does not hold what Parameter Store holds (the model keys and routes, the tunnel token, the Meta settings, the alert webhook, the Resend key), nor the host settings in the user data, nor `set-mode` and `set-client`'s choices ([in place](#switch-draft-and-auto-or-update-the-knowledge-in-place)): a new instance gets those as before.
Nor does it hold the gateway's spend records, on purpose: they are monitoring data kept 90 days, a restore keeps the instance's own, and a new instance starts them afresh ([Model spend](#model-spend)).

| What | Choice, and why |
|---|---|
| Where | `inbox-core-demo-backups-<account id>`, under the prefix `demo/`, in `ap-southeast-2` like everything else |
| How often | Every six hours (`*-*-* 00/6:00:00` UTC, give or take 15 minutes), so a lost instance loses at most six hours; run one by hand before anything risky |
| How long | 30 days (`backup_retention_days`), then the expired version is removed 7 days later (`backup_noncurrent_days`): a month to notice a mistake and restore from before it, and no backup older than about 38 days, which is the longest a conversation deleted from the demo lingers in a backup: S3 rounds each expiry up to the next midnight UTC and removes expired objects asynchronously, so 30 + 7 days can run a day over. A shorter period is a one-line change |
| Encryption | SSE-S3 (AES-256) on every object, and TLS only: the bucket policy refuses plain HTTP. A customer-managed KMS key would add a dollar a month and a key policy to keep, for little more here |
| Access | Every kind of public access blocked; no object ACLs. The instance role may put, get and list under `demo/` only, and may not delete: the lifecycle rule is the only thing that deletes a backup. Versioning keeps a backup the instance writes again for 7 days, so an instance gone wrong cannot wipe the backups by overwriting them |
| Cost | A few cents a month: four backups a day of a few MB, kept about 38 days at most |

A backup holds visitors' and volunteers' conversations and every secret the bundle generated, so treat it as you treat the instance: nothing prints what is in one, the archive is written mode 600 and deleted from the instance once uploaded.
Downloading one to your own machine puts that data there; prefer restoring on an instance.

### Set it up on the running instance

The bucket and the role's permission come with a plain `terraform apply`, which does not replace the instance: the user data is the same as before, unless you turn on `backups_from_first_boot` (below).
`terraform plan` shows eight new resources (the bucket, its six settings and the role policy) and nothing to change or replace.

1. `terraform apply` ([The demo](#2-the-demo)).
2. Deploy a release tag that has this change ([Cut a release](#cut-a-release-that-deploys)); the instance then has `deploy/gitops/enable-backups.sh` in its clone.
3. In a shell on the instance ([Shell access](#shell-access)), `sudo -i`, then run what `terraform output -raw backup_setup` prints.
   It installs the S3 command, writes the bucket's name into `/etc/inbox-core/backup-s3.conf`, installs the newer deploy agent with the backup service and timer, and runs the first backup.
4. `sudo inbox-core-deploy status` ends with `backup_outcome=backed-up` and the backup's name.

`enable-backups.sh` may run again at any time; it replaces only what it wrote.
An instance made with `backups_from_first_boot = true` does all of this at its first boot, and backs up from then on.
Changing that variable replaces the instance, so turn it on together with the next replacement ([below](#replace-the-instance-keeping-its-data)); its `initial_tag` must have `deploy/gitops/enable-backups.sh`.

### Check, back up now, list

```sh
sudo inbox-core-deploy status           # backup_time, backup_outcome, backup_backup (the name)
sudo inbox-core-deploy backup           # one now, as the timer would (about a minute)
sudo inbox-core-deploy backups          # the backups kept, newest first
systemctl list-timers inbox-core-backup.timer
sudo journalctl -u inbox-core-backup --since today
```

A backup's name is when it was taken (UTC) and which host took it, such as `20261211T060000Z-1a2b3c4d5e6f.tar`, so a new instance's backups are told from its predecessor's.
From your own machine, `aws s3 ls s3://$(terraform output -raw backup_bucket)/demo/` lists the same.

A backup that fails leaves nothing half-written, records `backup-failed` with the reason (`status`, `history.log`, the journal), leaves the `inbox-core-backup` unit failed (`systemctl --failed`), and alerts the Discord webhook ([step 8](#8-alerts-to-discord-optional-any-time)) once while it keeps failing, and once more when a backup works again.
Each step (the dump, the upload) has 30 minutes (`BACKUP_TIMEOUT` in `/etc/inbox-core/deploy.conf`); a backup waits up to an hour for a deploy in progress (`BACKUP_LOCK_WAIT`) rather than dump a stack being restarted, and the upload retries with backoff.
A run missed while the instance was stopped happens when it starts again.

### Replace the instance, keeping its data

A restore brings back anyone erased since that backup was taken; after it, run `demo.sh erase` again for each request still inside the backups' lifetime ([erase-one-person.md](erase-one-person.md#3-tell-them-and-record-that-you-did)).

Any change that replaces the instance ([Settings and secrets](#settings-and-secrets)) keeps the conversations this way:

1. On the old instance: `sudo inbox-core-deploy pause`, then `sudo inbox-core-deploy backup`, and note the name `status` shows.
   Messages that arrive after it are not in it; Messenger and Instagram keep their own copy.
2. In `terraform.tfvars`, set `initial_tag` to the current tag and `backups_from_first_boot = true`, with whatever else the replacement is for; `terraform apply`.
3. Wait for the first deploy on the new instance ([Watch the first boot](#3-watch-the-first-boot)): `sudo inbox-core-deploy status` says `deployed`.
4. `sudo inbox-core-deploy backups` lists the old instance's backups (its host part differs from the new one's); restore the one from step 1:

```sh
sudo inbox-core-deploy restore 20261211T060000Z-1a2b3c4d5e6f.tar    # asks first; --yes skips the question
```

It downloads the backup, backs up what the instance holds now (an ordinary backup, in the bucket like the others), puts the downloaded backup's database, files, service data, secrets and sign-in in place of the new instance's, and brings the current tag up again with the smoke test as the gate (a few minutes).
If that first backup fails, nothing is restored and nothing changes; if the database is not running, there is nothing to keep, and the restore says so and goes on.
The status records `restored`, or `restore-failed` with the reason, and names the backup taken just before; a failure is alerted like a failed backup.
Afterwards the dashboard takes the old instance's password (`people.env` is the old one again), and Messenger and Instagram go on through the same host names and the restored connections.
A backup is restored only onto the same client (`demo_client`, or the shop), and only by a release whose Chatwoot is at least as new as the one that made it; anything else is refused before anything changes, and a newer release migrates an older backup when it comes up.

The same command restores an earlier backup on the same instance, to undo a mistake.
The way back from a restore is the backup it took just before, which the restore's output and `status` name:

```sh
sudo inbox-core-deploy restore 20261211T093000Z-1a2b3c4d5e6f.tar    # the backup taken just before the restore
```

A restore that fails, or does not pass the smoke test, keeps no local copy of what the demo held: `demo.sh restore`'s `/opt/inbox-core/deploy/demo/.local/before-restore.tar` is deleted whatever the outcome, and that backup is the way back.

## Staging on another machine

The same agent runs a staging copy on any Ubuntu or Debian machine, such as a mini PC at home, with no AWS at all.

1. Make a second tunnel (for example `inbox-core-staging.vnlabs.dev`, `inbox-core-staging-chat.vnlabs.dev`, `inbox-core-staging-bot.vnlabs.dev`) in the dashboard, as in [step 4](#4-the-cloudflare-tunnel) (the Terraform here makes only the demo's tunnel).
2. As root, clone the repository to `/opt/inbox-core`, and write the settings and the secrets:

```sh
sudo git clone https://github.com/vietwillnguyen/inbox-core.git /opt/inbox-core
sudo install -d -m 700 /etc/inbox-core
sudo tee /etc/inbox-core/demo.settings >/dev/null <<'EOF'
DEMO_DOMAIN=inbox-core-staging.vnlabs.dev
DEMO_CHAT_HOST=inbox-core-staging-chat.vnlabs.dev
DEMO_BOT_HOST=inbox-core-staging-bot.vnlabs.dev
DEMO_TUNNEL=on
DEMO_MODELS=gemini,openrouter
DEMO_DAILY_BUDGET_USD=0.50
EOF
sudo install -m 600 /dev/null /etc/inbox-core/secrets.env
sudoedit /etc/inbox-core/secrets.env     # GEMINI_API_KEY=..., OPENROUTER_API_KEY=... and DEMO_TUNNEL_TOKEN=...
sudo /opt/inbox-core/deploy/gitops/bootstrap.sh --checkout /opt/inbox-core \
  --settings /etc/inbox-core/demo.settings --secrets-file /etc/inbox-core/secrets.env \
  --tag-pattern 'staging-v*' --swap-size 0 --auto-reboot off
```

With its own pattern, staging deploys `staging-v*` tags and production `demo-v*` tags: tag a commit `staging-v0.2.0` first, and `demo-v0.2.0` once it has run well.
`bootstrap.sh --help` lists every option; it keeps an existing `/etc/docker/daemon.json`.

## Teardown

To pause the cost of the instance without losing anything: `aws ec2 stop-instances --region ap-southeast-2 --instance-ids <id>` (the volume still costs about 2.90 USD a month, the public address is released while stopped; `start-instances` brings it back with a new address, and the demo with it).

To remove everything (signed in as in [step 2](#2-sign-in-with-aws-login)):

```sh
cd deploy/aws
set -a; . ~/.config/inbox-core/infra.env; set +a
terraform destroy          # the instance, network, role, budget, the tunnel, its records, the tunnel-token and models parameters
unset CLOUDFLARE_API_TOKEN
aws ssm delete-parameters --region ap-southeast-2 --names /inbox-core/demo/gemini-api-key /inbox-core/demo/openrouter-api-key
```

With the dashboard tunnel, also delete `/inbox-core/demo/cloudflare-tunnel-token` the same way and the tunnel in the Cloudflare dashboard.
Delete `/inbox-core/demo/alert-url`, `/inbox-core/demo/google-oauth-client-id`, `/inbox-core/demo/google-oauth-client-secret` and `/inbox-core/demo/resend-api-key` the same way if you made them; then delete the webhook in Discord, the OAuth client in Google Cloud and the API key in Resend.
Turn the uptime check off by deleting the `UPTIME_URLS` repository variable.
Revoke the model keys if they were made for the demo, and the Cloudflare API token once nothing else needs it.
`terraform destroy` stops at the backup bucket while it holds backups, with `BucketNotEmpty`, after removing everything else: backups are never deleted with the rest.
To delete them too, delete every object version in the bucket (the console's *Empty* does it), then run `terraform destroy` again; otherwise they expire by themselves within about 38 days and the empty bucket can be destroyed then.
The state bucket stays (`prevent_destroy`); to remove it too, delete every object version in it, take `prevent_destroy` out of `deploy/aws/state-bucket/main.tf` and run `terraform destroy` there.

## Checks

None of this is tested against a real AWS or Cloudflare account; CI checks it without one:

- `terraform fmt`, `validate`, `tflint` (with the AWS rules) and `terraform test` with mock providers, for both configurations.
  The tests assert that the security group has no inbound rule, IMDSv2 is required, the root volume is encrypted, the role reads only the named parameters, the budget exists, the user data carries no secret, and the region and instance type follow their variables.
  With `manage_cloudflare`, they assert that the token Terraform writes is the parameter the role may read and the instance fetches, under any prefix and name, and that no required parameter is then left to create by hand.
  They also assert that the model routes are the `models` parameter and never the user data, that a later `demo_models` never overwrites the parameter, that both model keys are read as optional parameters (and as required ones when `secret_parameters` names them), and that `plan` refuses an unknown or repeated route and a model setting in `demo_extra_settings`.
  With `demo_client`, they assert that the host is told the client's repository, commit, directory and knowledge file, and the branch to follow only when one is named, and that `plan` refuses a branch for the commit, a non-https repository, a path outside the repository and a branch name git would not take.
  For backups, they assert that the bucket blocks public access, encrypts, refuses plain HTTP, keeps versions and expires backups after 30 days; that the instance role may put, get and list under the prefix and never delete; that the user data does not change unless `backups_from_first_boot` is on, and then sets the backups up.
- `checkov` over `deploy/aws`; each skipped check carries its reason next to the resource.
- `shellcheck` on every script.
- `deploy/tests/agent_test.sh`: the agent against a local git remote, in an Ubuntu container: a new tag is deployed, a failing one rolled back, nothing happens without a new tag, and the secrets step fails closed, `apply-settings` applies a console change once and puts the old values back when a check fails, and `enable-settings.sh` sets a host up for it.
  A pinned client is taken from exactly its commit, also once its branch has moved on and with its remote gone, and a client that cannot be fetched, lacks a file or has a symlink for one stops the deploy with nothing changed.
  `set-mode` and `set-client` redeploy in place and hold for later tags and redeploys, a change that cannot be fetched changes nothing, one that fails the smoke test is reverted without blaming the tag, and alerts reach a stand-in Discord webhook once per outcome without its token reaching any log.
  A followed branch's new commit is applied on the next run, after any new tag; one that fails the smoke test is reverted and tried again on the next runs, and given up on with an alert after three reverts (a newer commit starts the count again), a revert that fails records nothing against the commit, one without its files changes nothing, a branch that cannot be read keeps the last good client, `pause`, `set-client` and `follow-client off` hold the client where it is, `CLIENT_BRANCH` in `deploy.conf` follows from the first run, and `set-client default` goes to its newest commit in one redeploy, or to the commit when the branch cannot be read or its newest commit fails the smoke test.
  An optional parameter is used when it exists and skipped when it does not.
  `reload-models` applies the routes read again with the gateway alone and the smoke test as the gate, puts the settings before it back when that fails, and changes nothing without its secrets or beside a deploy.
  A console change whose routes no model answers on fails that gate and is reverted, with the secret store's values put back.
  `check` runs the smoke test alone on the tag running, waits for a deploy, alerts once while it fails and once when it passes again, and never changes the deploy's status, tag or failed tags.
  A gate's smoke test that warns about an inbox to reconnect deploys and alerts once while the warning lasts, and `check` fails on it.
- `tests/demo/test_ssm_settings.py`: the settings broker against a stand-in AWS command: only the three parameters are ever written, a read returns each key's last four characters and never a key, a value never reaches a command line, and a failed change puts the old order, key and tiers back.
- `deploy/tests/backup_agent_test.sh`: the agent's `backup`, `backups` and `restore` against stand-ins: a backup's archive reaches the backup command under a dated name and nothing is left on the host; a failed or hung backup, or a failed upload, is reported and alerted once, and the recovery once; a backup waits for a deploy and never runs beside one; a restore needs `--yes` without a terminal, fetches the backup, backs the demo up as it is before changing anything (and refuses if that fails), is gated on the smoke test, and deletes `before-restore.tar` whatever the outcome.
  Also the S3 command's calls with a stand-in AWS CLI, and `enable-backups.sh` and the bootstrap's `--backup-command` on a scratch root.
- `deploy/tests/backup_e2e.sh`: the agent backs the real bundle up with the real AWS CLI to a local S3 (moto), the host is deleted, and a fresh host restores it: Chatwoot's conversations, messages, users, stored file and the bot secret its encryption keys protect, the service's data and audit records, and the dashboard sign-in all come back, past the smoke test.
- `tests/demo/test_backup_archive.py`: the archive's format, its checks (a damaged or unknown archive is refused before anything changes), a consistent copy of a live SQLite database, and that nothing is extracted outside its directory.
- `deploy/tests/model_routes_test.sh`: the gateway from the bundle's image against a stand-in for Google's and OpenRouter's APIs: a call goes to the first route, an out-of-credit OpenRouter (`402`) falls back to Gemini on the same call, a new order takes effect with a restart of the gateway's container alone (same image), a call fails when every route fails, and the daily cap is one total across the routes that a restart does not reset.
- `deploy/tests/uptime_test.sh`: the uptime check against local servers: which answers are up, and that it posts only when the state changes.
- `deploy/tests/release_test.sh`: the release script against a local remote: the next version in version order, and refusals off `main`, on a dirty tree, ahead of the remote, or on an existing or older tag.
- `deploy/tests/bootstrap_test.sh`: the bootstrap on a fresh Ubuntu 24.04 container, packages included, and the daily check's timer.
- `tests/demo_e2e/test_13_channel_checks.py`: the smoke test's Messenger, Instagram and WhatsApp checks on the real bundle, with a made-up page, account and WhatsApp inbox in Chatwoot: each answered and deleted, a wrongly signed webhook refused, a missing app secret named, and each reply kept in Chatwoot from a contact whose profile was never looked up, with no word to Meta.
- `deploy/tests/proxy_tunnel_test.sh`: the bundle's proxy in tunnel mode, and which uploads it lets reach Chatwoot: the dashboard's, and no visitor's.
- `deploy/tests/tunnel_e2e.sh`: the agent deploys the real bundle in tunnel mode behind a local TLS edge that stands in for Cloudflare, the smoke test passes over https through it, and a release whose smoke test fails is rolled back.

The configuration also works with OpenTofu 1.11 or later, except that OpenTofu's support for the write-only value used with `manage_cloudflare` should be checked first.
