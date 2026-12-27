# HBT2: Sportradar (SRAD) internal technical evaluation

This draft adds a standalone Handball v2 source adapter and synthetic tests.
It changes no model, prediction, daily, settlement, display or canonical data.
The account owner identified Sportradar as an HDB provider. The secret value is
never read from GitHub by this development task or printed.

## Verified provider interface (27 Dec 2026)

- [Handball v2 Daily Summaries](https://developer.sportradar.com/handball/reference/handball-daily-summaries):
  one GET to a fixed trial path for an explicit prior UTC date, one page of at
  most 200 sport events. No pagination or retry in this initial pilot. A
  200-row response is not proof of complete coverage.
- [Authentication](https://developer.sportradar.com/getting-started/docs/authentication):
  key in the x-api-key header; never a query parameter or command-line argument.
- [Account quota](https://developer.sportradar.com/getting-started/docs/your-account):
  typical new trials are 30 days, 1,000 calls over a rolling 30-day window,
  1 QPS. Actual limits, trial status and per-product entitlements must be
  checked in the account; these defaults do not prove this account's balance.
  No undocumented billing endpoint is called.
- [Non-betting service terms](https://developer.sportradar.com/sportradar-updates/page/master-terms-and-conditions-for-non-betting-services):
  a free trial is limited to internal, noncommercial evaluation; the media
  materials are not licensed for betting purposes. This pilot is technical
  schema/coverage evaluation only; no licensed provider rows, names, IDs,
  scores or body are persisted. Production, retention, prediction and HDB
  ingestion require a separately verified applicable license/approval.

## Disabled-by-default owner-approved manual pilot

Before dispatch verify SRAD is the HBT-only secret for the active Handball
trial; verify available included quota in Sportradar's Handball dashboard,
no metered/additional charge and no competing provider calls, and verify
internal evaluation is authorized. Do not copy/mix credentials across sports.
The workflow is off until both existing split enable and independent
HBT_SRAD_RESEARCH=on are set. Only exact main and a new workflow_dispatch
attempt are accepted. Set target_date to a known completed day in the preceding
30 days, and affirm all three explicit checkboxes only if true. Never rerun a
failed attempt, enable a schedule, or move to the production API.

A temporary checkout verifies the exact private repository BackstageTalks/hbt
and current hbt-state branch. The pre-request claim is appended and confirmed
by remote readback before the single network call. The fixed paths are
research/sportradar-handball/pilot.claim.json and pilot.receipt.json. They allow
one initial pilot total across dates; an interruption or failure retains its
claim. The receipt contains only the internal aggregate schema-evaluation
result, not the actual provider data, and no secret. No receipt is overwritten,
the writer never forces/rebases, and the same hbt-state concurrency group is
used. No public artifacts or provider-derived counts are emitted. Never delete
the claim to replay; further evaluation requires a new reviewed pilot and
verified license/account allowance.

The request rejects redirects, oversized/non-JSON/ambiguous responses, duplicate
source event IDs, unauthorized status/rate limit errors, and transport errors,
without retries. Native IDs and UTC times stay in memory; no cross-provider
identity mapping. Only a genuinely closed, regular-time handball result with
confirmed start, distinct home/away native IDs and integer scores qualifies as
an unlinked final candidate. Two half scores count only with explicit period
numbers/types and exact arithmetic reconciliation. Unconfirmed finals, extra
time, administrative decisions, missing/contradictory period evidence and
unsupported rows are conservatively held. A successful response may contain
no usable finals. No provider data is evidence of canonical correctness.

Offline test entry point: python3 -m unittest -v test_hbt_srad.
The public CI uses synthetic fixtures only. No live call, archive, secret
verification, merge, or deployment is implied by passing these tests.
