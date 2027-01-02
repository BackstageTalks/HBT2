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

The daily job remains dispatch-only, with clock schedules in separate files. The daily job and its reusable clock both require explicit `HBT_DAILY=on` in addition to `SPORT_SPLIT_ENABLED=on`; an absent, `off`, or any other value leaves them inactive. Set this only after separate owner-authorized live daily cutover. The independent results-only settlement and display gates are unchanged. The existing external scheduler should be the independent watchdog: dispatch at established slot times and check that the most recent run succeeded. GitHub may disable scheduled workflows after 60 days of public repository inactivity; verify schedule enablement and re-enable deliberately when necessary. Do not produce dummy commits. External scheduling remains a fallback even if GitHub clocks stop.

Before cutover record the state commit, manifest checksums and row counts. Confirm exact code commit approval, run one authorized manual cycle, verify state write/readback and unchanged board semantics, then enable schedules. If rollback is needed, disable all new production workflows and dispatchers first, wait for in-flight runs to finish, restore the previous BlinQ publisher identity and previous scheduling, and restart original code only against the same state and budget. Never reset or copy back an older state. No live cutover or API calls are part of offline validation.

## Optional results-only settlement (manual, inactive until separately approved)

`settle.yml` is dispatch-only and requires `SPORT_SPLIT_ENABLED=on` and a separate `HBT_SETTLE_ENABLED=on` gate. It shares the daily `hbt-state` concurrency group. This path refreshes the existing official public result pages and uses already cached feed finals. It does not fetch provider odds or feed data, reserve API calls, create offers, or auto-void missing results. Existing frozen predictions/quotes remain unchanged. The state writer stages only scores, ledger and a private settlement report; partial official-source failure is flagged. The current daily workflow and its schedules/rules are unchanged. Only dispatch after the cutover/approval owner verifies no competing writers. The existing display workflow identity and path are unchanged.

`results.yml` (HBT evening results) is started every half hour in the evening by cron-job.org and needs `HBT_DAILY=on`. It reads
nothing until an issued pick started at least 80 minutes ago; then only the source of that pick: the league's own page or one day
of the results feed (at most four of its 100 requests a day). It never reads prices and never makes or voids a pick.

### Optional handball API.SH research pilot

The manual `ash-research.yml` workflow is off unless the independent
`HBT_ASH_RESEARCH=on` switch and the existing split switch are both enabled.
It has no cron, board publishing, model updates, paid balance purchase, public
data, or artifacts. Explicitly select exactly one of the separately configured
HBT-only GitHub Secrets with `key_slot=ASH_T` or `key_slot=ASH_M`; the
default `select` is refused. The chosen value alone is passed to the proof
and harvest provider steps, never to state-writing steps. A missing chosen
value stops before network access; no `ASH_K` fallback, automatic key
switching, combining or cross-sport credential reuse. Use `mode=proof`
first: only the free [account endpoint](https://api.sh/docs) runs, and only
numeric quota/headroom and fixed status/time are logged when the response
proves the expected free-only account and limits.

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
claimed date/scope is never bought again by this workflow, even when another
HBT key is selected. In particular,
an interrupted run requires manual review of the claim and provider receipt,
not an automatic retry. [Free re-fetch](https://api.sh/docs) of a prior
request may be possible for 30 days using its exact known request id; it is
not implemented here and no account call logs are scanned. The raw archive
and receipt are private research evidence, not canonical HDB data. Identity
and score/period arithmetic must be verified before an offline HDB import.
Only new claim/response/receipt paths under `research/api-sh-handball/` may
be added to the existing private state branch. No old rows are replaced.

## Pulse prices

Handball reads Niké, Tipsport and Fortuna with its own key `PULSE_HBTBT`: 500 requests a UTC month, counted in
`usage.json` with every reservation and retry. A run reads at most four pages per bookmaker and starts only while
the month is not ahead of its pace, so busy days cannot empty it early. `PULSE_PRO` belongs to tennis.

## Optional Pulse historical result research (manual, inactive)

Since 30 December 2026 the workflow gets no key: its pages do not fit into the 500 requests a month. It stops with
`missing-key` before any request.

`pulse-results-research.yml` is a private research collector, not a new daily
board or settlement path. It requires `SPORT_SPLIT_ENABLED=on`, a separate
`HBT_PULSE_RESEARCH=on` gate, the exact private HBT data repository, the HBT-only
`PULSE_HBTBT` secret and explicit confirmation of that account's included plan.
The first pilot is one page each from three documented result endpoints
(Tipsport, DOXXbet SK and Winamax FR); an explicitly selected bound of up to
three pages each permits at most nine requests in a Bratislava calendar day.
No automatic retries, key switching, new crons or production changes. It shares
the existing `hbt-state` concurrency group; it does not change the ordinary
`usage.json` counter and leaves headroom for one ordinary reservation.
Ordinary price collection counts the same-day durable research receipts before
its existing reservation, so ordinary calls plus research attempts never exceed
the same local 160/day HBT cap. Corrupt receipts stop price requests; even a
crash after a receipt retains its reservation.
Research never consumes another sport's key or local budget.

A successful rate header identifies a per-second pacing window, not a monthly
quota or plan proof; the owner confirms the active included HBT account before
running. Missing/inconsistent headers, HTTP errors including 429, unknown page
shape, repeated IDs, state conflicts or a failed private receipt push stop the
collector. A normal research session is never replayed on the same Bratislava
day. One exception is a separately approved credential retest: after replacing
or revoking/reissuing only the HBT `PULSE_HBTBT` key, confirm its included plan,
select the same failed first-page bookmaker in `retest_book`, set
`retest_key_replaced=true`, and keep `pages_per_book=1`. Exactly one prior
first-page claim and no persisted page anywhere for that day are required.
The new workflow run appends a distinct `<book>-1-retest.json` receipt; the
original receipt is immutable and both count toward the same cap/reserve.
A prior saved page (even an empty valid page), a different book, an insufficient
ordinary-run reserve, or a previous retest prevents any request. A failed
retest also consumes its receipt; no third attempt and no fallback key.
Each physical attempt has an immutable private receipt before the network
request, and each successful verified page stores a compact private gzip
record under `research/pulse-handball/`. Public workflow logs report only
status, controlled failure category, numeric HTTP status if known, counts and
time; never raw response, credentials, or provider names. The category
distinguishes missing key, HTTP, transport, header, response shape, state
preflight, receipt reservation and receipt-save failure. No CI artifacts are
uploaded. Receipt and page pushes are checked against the exact private branch
head, with no force push.

The result archive is typically only the previous 30 days, and differs by
bookmaker. Provider result status, score, kickoff and two-half arithmetic are
validated conservatively; ambiguous halves are held, not guessed. All entries
remain unlinked research evidence, never automatic canonical HDB results or
issued predictions. Review exact match identity, official final/period scores
and license/provenance before a later separately validated NULL-only HDB import.
Endpoint references: https://api.pulsescore.net/api/tipsport/doc,
https://api.pulsescore.net/api/doxxbet-sk/doc,
https://api.pulsescore.net/api/winamax/doc and
https://pulsescore.net/blog/getting-started-with-pulsescore-api.

Proved corrections of the results feed live in the private `feed/corrections.json` (`{id: {league, start_utc, was, score, proof}}`).
They are applied while reading, only as long as the provider sends the same wrong score. The feed files themselves are never edited,
because every season is read again after a week.
