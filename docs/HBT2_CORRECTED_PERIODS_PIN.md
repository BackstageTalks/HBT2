# Exact correction-specific candidate — private research only

The live HBT feed and settlement/model consumers remain unchanged. Previously
approved FT corrections intentionally clear old halves, and the general period
manifest still blocks ALL corrected IDs. Live regulation FT calculation does
not consume half fields for ordinary Finished status, so installing an unused
runtime flag would not improve stable coverage. This PR therefore removes all
runtime/workflow wiring and offers only a separately reviewed research overlay.

Exactly one private manifest, SHA256
`cf2c9db2e4249d66b889d0ddca69762f88071be59209b3c9cd6431ecb19607c6`
(711 bytes), is acceptable. The record is NOT in the public repo. Private
coordination and exact candidate: TTBT #52 comment 8279499289. All other
corrected/disputed records remain held. No generic relaxation.

`stage_research_overlay(raw_csv, correction_json, candidate_manifest,
source_state_sha, now)` is disabled by default; it performs no I/O. Only
explicit `enabled=True` validates exact approved manifest bytes, reviewed
source snapshot, raw CSV and correction Git blob SHA, unique row, native ID,
UTC, ordered team IDs, existing approved correction proof, old FT and both
blank old fields, legal two-half arithmetic and exact corrected FT. It returns
a prospective private research view and the exact candidate manifest bytes
for persistence only after separate owner and independent source review.
Result repr excludes private content. A subsequent read with the same exact
existing overlay yields the same view and zero added matches/periods; any
different/partial overlay is rejected. No source or canonical data is modified.

Intended private research destination after exact approval:
`research/hdb-corrected-periods/v1/manifest.json`, not live feed or canonical
HDB. Future archive audit can explicitly materialize the read-only view from
the pinned raw source; no coverage claim until persistence and readback are
verified. One candidate, two half-score values (four goal components), no
FT mutation, no provider calls, workflows, merge, or activation.
