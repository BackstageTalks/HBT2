# NHF historical model overlay (default off)

Scope: Norway women 2025/26 regular season, historical model inputs only. The
provider's existing 170 regular-season fixtures remain unchanged. A reviewed
private manifest of 12 source-verified missing fixtures can supplement that
model cohort to 182/182. This is not a claim of 100% raw-provider coverage,
playoffs, or coverage of every league/year/optional field.

Independent standings check: all 14 teams' played and W/D/L reconcile.
The raw GF/GA check reconciles 12/14; the remaining two reconcile only after a
separate, previously reviewed score correction, which is **not** applied here.
The correction must remain a separately authorized, exact compare-and-swap
operation against the current private state.

## Deployment gate (not performed by this PR)

1. Review the draft code, exact latest commit, CI, and private manifest.
2. Read the *current* private state and compare the raw source file Git blob
   against the manifest's source blob. Never wholesale merge the staging
   branch or edit provider CSV rows. If exact current evidence agrees, copy
   only the approved private manifest to
   `state/research/nhf-no-women-2025-candidates.json` (state checkout path)
   via separately authorized CAS. Confirm readback and unchanged raw feed.
3. Pin the SHA-256 of the exact private manifest bytes through the repository
   secret `HBT_NHF_MANIFEST_SHA256`, then separately authorize
   `HBT_NHF_HISTORY=on` in repository variables. Unset or off makes zero
   manifest reads. Never include manifest/private crosswalk in the public
   repository, CI artifacts, or logs.
4. Verify the next normal daily result reports 12 historical model additions,
   unchanged provider archive, existing history/issued picks and live
   fixture/settlement identity, and zero new rows on an in-memory replay.

The manifest file and raw archive are never changed by the overlay. Only
`hbt_daily.run` supplies the appended, namespaced events to `hbt_offer.offer`;
the fixture, odds and settlement path is unaffected. Provider IDs remain
`hh:`, official supplemental events are `nhf:`. Existing IDs are never
rewritten; this is not a replay of issued forecasts.

If the pinned raw source changes or the manifest is absent, malformed, or
conflicting, the whole overlay is withheld and the existing model can still
publish. An enabled-withheld condition is a daily health problem (normal
notes/exit 2). Hold the flag and review the changed source/overlap before
refreshing the pin or candidates; do not disable the validation gate or
silently keep stale rows. This workflow sends no new API request for the
overlay.
