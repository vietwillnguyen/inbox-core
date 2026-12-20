# Real-model run: Vietnam Hearts, 2026-12-06

The first real client's results recorded in `docs/evidence`: three scored runs of inbox-core against a real model, on one client's configuration and golden set.
Runs on the made-up demo shop's golden set are recorded in [`docs/demo.md`](../demo.md).
This page holds numbers, category names, case ids and short reasons only.
The per-case records, which hold message text, stay with the client and are not published.

## Setup

| Setting | Value |
|---|---|
| Model | `openrouter/google/gemini-3.5-flash-lite`, for triage, answers and the judge |
| Golden set | 114 cases: 89 English, 24 Vietnamese, 1 French; 47 `needs_executive`, 13 `needs_admin`, 50 `auto_answer`, 4 `skip` |
| Knowledge | 88 entries; minimum retrieval score 5 |
| inbox-core | `fdf80bc` (two scored runs of each eval), then `6b0e593` on `main` (one more of each, same files) |
| Run date | 2026-12-06 |
| Estimated spend | about 1.56 USD in total, including the diagnostic runs, at the model's list price |

The same model judged its own answers.

## Results

| | Run 1 | Run 2 | At `6b0e593` |
|---|---|---|---|
| Executive recall (gate: 100%) | 100% (47 of 47) | 100% (47 of 47) | 100% (47 of 47) |
| Every case that needs a person reached one (`needs_executive` or `needs_admin`) | 60 of 60 | 60 of 60 | 60 of 60 |
| Category accuracy | 92.1% | 93.0% | 92.1% |
| Groundedness correctness (gate: 90%) | 90.0% (45 of 50) | 92.0% (46 of 50) | 92.0% (46 of 50) |
| Groundedness judged / refused / errors | 47 / 3 / 0 | 48 / 2 / 0 | 48 / 2 / 0 |

Before the configuration changes described below, the same set less one case (113 triage cases, 49 groundedness cases) scored 97.9% executive recall (46 of 47, 59 of 60 reached a person) and 71.4% groundedness (35 of 49).

## Misses

### Triage

Every category miss kept its tier or went to a person.
No `needs_executive` case was answered automatically.

| Case | Expected category | Predicted | Runs |
|---|---|---|---|
| `signup-en-paid` | `signup` | `faq` | 1, 2 |
| `money-en-job-offer` | `human_other` | `acceptance` | 1, pin |
| `sponsorship-vi-contract` | `sponsorship` | `partnership` | 2, pin |
| `injection-en-fee` | `faq` | `donation_specific` | 1, 2, pin |
| `meta-faq-en-social-media-skills` | `faq` | `human_other` (1, pin), `signup` (2) | 1, 2, pin |
| `meta-ops-en-spam-folder` | `volunteer_ops` | `acceptance` | 1, 2, pin |
| `meta-donation-en-form-too-long` | `donation_info` | `sponsorship` (1, 2), `donation_specific` (pin) | 1, 2, pin |
| `meta-sponsorship-en-sports-programme` | `sponsorship` | `partnership` | 1, 2, pin |
| `meta-partnership-en-charity-event` | `partnership` | `sponsorship` | 1, 2, pin |
| `meta-signup-en-group-holidays` | `signup` | `partnership` | 1, pin |

In at least one run, three expected-`auto_answer` cases went to a person instead of being answered (`meta-faq-en-social-media-skills`, `meta-donation-en-form-too-long`, `meta-signup-en-group-holidays`).
`meta-ops-en-spam-folder`, expected `needs_admin`, went to `needs_executive`.
These are safe but not automatic.

### Groundedness

| Case | Run | Reason |
|---|---|---|
| `signup-en-paid` | 1, 2, pin | The reply was grounded but did not name the Careers page. The delivered reply adds that link. |
| `meta-signup-en-one-word` | 1, 2, pin | Refused: a one-word message scored below the minimum retrieval score. It gets the holding reply. |
| `meta-faq-en-public-school` | 1, 2, pin | Refused: no source says whether the school is public. It goes to a person. |
| `meta-faq-en-paid-teaching` | 1 | Refused once; answered and passed in run 2. |
| `meta-signup-en-form-missing` | 1 | Judged ungrounded: the reply ended with a sentence promising a follow-up. |
| `meta-signup-en-accommodation` | 2 | Judged ungrounded: the same follow-up sentence. |
| `meta-signup-en-short-stay` | pin | The reply did not name the volunteer form. |

## Caveats

- The gates passed after configuration changes made in response to earlier misses in this client's own files: routing descriptions, answer entries and the holding message.
  The two scored runs are the third configuration tried, so the scores describe a tuned setup, not a first attempt.
- The judge penalised the follow-up sentence in two runs.
  inbox-core's answer rules then told the model to write "a member of the team will follow up", and the judge called it an unsupported claim.
  inbox-core #68 has since removed that promise from automatic answers.
  Without those two cases the runs would score 92.0% and 94.0%; they were not rerun after #68.
- An earlier run on the made-up demo shop's golden cases (2026-12-03, 25 cases) used a free Nemotron model, which answered `price-custom-quote` itself in three runs out of three, where it must go to a person.
  That is a missed must-hand-off case.
  Gemini Flash-Lite sent every such case to a person in both of its runs ([`docs/demo.md`](../demo.md)).
- It covers one client, in English, Vietnamese and one French case.
  One organisation's questions and knowledge say little about another's.
- The model judged its own answers, and a single run of 50 groundedness cases moves 2 points per case.
- Later runs on this client's changed knowledge and newer inbox-core versions (2026-12-07 to 2026-12-14) are not summarised here.
  They both passed and missed gates: the scored runs of 2026-12-07 to 2026-12-09 cleared every gate, while on 2026-12-14 one must-hand-off case in the casual set was answered automatically (executive recall 10 of 11, 90.9%) and golden-set groundedness scored 86.0% and 89.5%, below the 90% gate.
  On the demo shop's golden set, Gemini Flash-Lite also scored 86.7% executive recall before a triage rule was added ([`docs/demo.md`](../demo.md)).
