# Isolated HB SportsAPI Pro V2 gap-detail pilot

Scope: code-only, manual-only, default disabled. No production reads through
the provider, fixture replacement, predictions, odds, model, canonical data
or publishing changes. The single assigned HBT2 secret is `SAP_HBTBT`; there
is no fallback to another key or other sport.

Official documentation: [Handball V2 schedule](https://sportsapipro.com/docs/api-reference/handball-v2/global),
[match details, statistics, lineups](https://sportsapipro.com/docs/api-reference/handball-v2/match),
[rate limits](https://sportsapipro.com/docs/rate-limits). The docs list saves,
turnovers, penalties and suspensions, but do not establish data availability
for our specific leagues. A previous 3-date bulk pilot yielded 86 HB events,
84 finished, 68 coherent period pairs; it did not test these detail fields.

After independent review, a separately approved operator can verify the
actual HBT account has its own Free 100/day quota, no paid balance or auto
top-up, no concurrent spending, assigned key present, and turn on only
`HBT_SAP_PILOT_ENABLED`. The real workflow requires explicit main dispatch,
first attempt, existing split gate, exact phrase `SAP HB PILOT 14 CALLS`
and a separately approved full 40-character main commit SHA. The dispatch
job requires that SHA to equal the GitHub event SHA; the script also checks
the actual clean checkout HEAD matches both, before opening private state
or contacting the provider. The SAP job has its own concurrency group
instead of the production HBT state group's shared pending queue.
The flag is off absent configuration; leave it off unless specifically
approved. The pilot refuses reuse (one immutable scope marker across days)
and never retries or switches providers. Turn the flag off again afterwards.

Cap: **14 physical attempts** (status 1, three historical UTC day schedules
2026-12-05, 2026-12-19, 2026-12-20, up to 4 detail + 4 statistics,
2 lineups). Both status and data attempts count. A private, exact-readback
Git claim for the UTC day and the fixed pilot scope is committed before the
first metered status call. The branch must be provisioned separately as an
empty private `sap-hb-pilot-state` branch (optional README.md only); this
workflow never creates a branch and never writes to `hbt-state`. It records
the pinned original live `hbt-state` SHA for provenance, without using or
copying its contents. This pilot uses source-native provider schedules only.
Immediately before status and every subsequent
metered call the private branch/ref, clean local snapshot and exact committed
scope/day claim are revalidated. Concurrent pilot-branch advancement, dirty state,
existing claim or uncertain persistence stop without another provider
request; no rebase, retry or force update. A separate local cap
and verified Free 100/day provider balance/header/reset gates enforce the
daily limit, no extra paid attempts, no 429/401/403 retry. Header proof must
be consistent on each metered response, even 404; the pilot does not start
near the quota reset.

Selection requires regular-time finalized events with exact native event,
tournament, ordered team IDs, UTC and score. Duplicate event IDs are held.
One sample per available fixed league label, first Netherlands and Spain
second tier, then Germany, Denmark, France, Spain first tier, Sweden.
A partial schedule is reported, not chased. Each match detail must repeat
all identity facts before its individual statistics request. Explicit
stat/lineup identity contradictions are held. No cross-provider ID
equivalence, name-only bridge or absolute league coverage is assumed.
The report gives only recognized paired numeric stat shape counts
(shots/efficiency, saves, 7m, turnovers, suspensions, goals), missing or
inconsistent responses and native lineup availability. A missing stat is
not zero; an available stat is not proof of predictive benefit. No raw
response, name, IDs or key appear in public output or private receipts.

Private Git writes, only if later separately run on the dedicated branch: aggregate claim/receipt
files under `research/sap-handball/`, no normal state path. No data persisted
from provider responses except aggregate reports. Before any production
integration, separately approve the source-to-HDB strict identity bridge,
quality and coverage sample, NULL-only evidence delta and private source
retention. A normal operating quota allocation can then use 10 bulk,
50 detail, 35 historical and 5 control/repair calls, up to 100/day, adaptively
unused when no useful gaps remain. No automatic job is added here.

Offline tests include a real synthetic temporary local Git proof/receipt
CAS, one-shot, concurrent pilot advance rejection and ordinary live branch independence, bounded fake-provider
transport, explicit key gates and data contradictions.
