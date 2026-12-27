# HBT2 — handball statistics code

Code-only snapshot. No production data, private results, quotes, names, credentials, reports or trained parameter files are included. Files under `fixtures/` are explicitly invented inputs for offline testing. The included parameter fixture is for tests only.

## Offline checks

    python3 -m unittest -q
    python3 -m hbt evaluate
    python3 -m hbt dry-run

Production functions use private data; the model is unchanged and configured from private, pinned inputs. No secrets or network are needed for the offline checks.

## Runtime (inactive until reviewed cutover)

Configure `DATA_REPO` with the original private data repository and `SPORT_DATA_TOKEN` with a fine-grained token limited to that private data repository (Contents read/write). No token in PR jobs. Configure production provider secrets and set existing switches according to approved policy. The production enable variable `SPORT_SPLIT_ENABLED` defaults to inactive; only set it to `on` after the old production workflows and external dispatchers have been safely stopped or retargeted, and the receiving BlinQ service has approved the new workflow identity.

State remains on `hbt-state`; missing state is an error, never a new ledger or budget. A fallback feed, if needed, remains on `hbt-feed`. The private source revision holds static team/league aliases, national history and calibrated parameter definitions. The helper extracts only allowed literal parameters from that revision and never executes archived private Python. Private inputs, reports and state remain in ephemeral ignored directories; no workflow uploads artifacts. Logs contain status, counts or time only.

The daily job remains dispatch-only, with clock schedules in separate files. The existing external scheduler should be the independent watchdog: dispatch at established slot times and check that the most recent run succeeded. GitHub may disable scheduled workflows after 60 days of public repository inactivity; verify schedule enablement and re-enable deliberately when necessary. Do not produce dummy commits. External scheduling remains a fallback even if GitHub clocks stop.

Before cutover record the state commit, manifest checksums and row counts. Confirm exact code commit approval, run one authorized manual cycle, verify state write/readback and unchanged board semantics, then enable schedules. If rollback is needed, disable all new production workflows and dispatchers first, wait for in-flight runs to finish, restore the previous BlinQ publisher identity and previous scheduling, and restart original code only against the same state and budget. Never reset or copy back an older state. No live cutover or API calls are part of offline validation.

## Optional results-only settlement (manual, inactive until separately approved)

`settle.yml` is dispatch-only and requires `SPORT_SPLIT_ENABLED=on` and a separate `HBT_SETTLE_ENABLED=on` gate. It shares the daily `hbt-state` concurrency group. This path refreshes the existing official public result pages and uses already cached feed finals. It does not fetch provider odds or feed data, reserve API calls, create offers, or auto-void missing results. Existing frozen predictions/quotes remain unchanged. The state writer stages only scores, ledger and a private settlement report; partial official-source failure is flagged. The current daily workflow and its schedules/rules are unchanged. Only dispatch after the cutover/approval owner verifies no competing writers. The existing display workflow identity and path are unchanged.

### Optional handball API.SH research pilot

The manual `ash-research.yml` workflow is off unless the independent
`HBT_ASH_RESEARCH=on` switch and the existing split switch are both enabled.
It has no cron, board publishing, model updates, paid balance purchase, public
data, or artifacts. Use `mode=proof` first: only the free [account endpoint](https://api.sh/docs)
runs, and only numeric quota/headroom and fixed status/time are logged when
the response proves the expected free-only account and limits.

Before an owner-approved `harvest` dispatch, the owner must check the billing
account is free-only, its auto top-up is **OFF**, hard daily and monthly
account limits are set and other account traffic is clear. The documented
account response does not itself prove auto top-up is off; the dispatch
attestation is mandatory. The program requires the documented free bucket
only (no plan/pay-as-you-go), actual current positive remaining balance and
both hard account caps (at most 1,000), and rechecks them before every data
request. The pilot allows at most three consecutive past UTC dates, one
credit per date. Specify a verified public tournament or category id
(optionally); otherwise the [SofaScore matches endpoint](https://api.sh/docs/sofascore-matches)
returns its top 20 handball tournaments, not necessarily every competition.

Research query claims are committed privately before calls, under the same
state writer lock. Every request is sequential; first error, unknown charge,
wrong date/scope, missing raw usable period evidence or unexpected balance
change stops the pilot. Partial success is retained privately; a previously
claimed date/scope is never bought again by this workflow. In particular,
an interrupted run requires manual review of the claim and provider receipt,
not an automatic retry. [Free re-fetch](https://api.sh/docs) of a prior
request may be possible for 30 days using its exact known request id; it is
not implemented here and no account call logs are scanned. The raw archive
and receipt are private research evidence, not canonical HDB data. Identity
and score/period arithmetic must be verified before an offline HDB import.
Only new claim/response/receipt paths under `research/api-sh-handball/` may
be added to the existing private state branch. No old rows are replaced.
