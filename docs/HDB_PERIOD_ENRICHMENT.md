# HDB evidence-bound period overlay

The data owner may separately approve a private, source-proven halftime delta.
No delta ships with the public repository. All values in this example are synthetic.

Create a private `feed/period-enrichments.json` only after review, exact readback
of the target raw rows and separate data approval:

```json
{
  "99": {
    "file": "nl-eredivisie-2026.csv",
    "start_utc": "2026-10-25T18:00:00Z",
    "home_id": "1",
    "away_id": "2",
    "score": "31-30",
    "old_first": "",
    "old_second": "16-14",
    "first": "15-16",
    "second": "16-14",
    "evidence_blob": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }
}
```

The dictionary key is the source-native fixture ID, and the proof is a pinned
private Git evidence blob. Before materializing a batch, independently
reproduce the evidence, validate its blob and reject ambiguous cross-provider
links. The manifest is an approved evidence record, not verification of the
actual score source by itself.

The reader checks the exact file, fixture ID, ordered native team IDs,
UTC start spelling, past regular-time Finished state and unchanged final
score. The two candidate halves must sum to the same final. An existing
known half must be exactly unchanged; a blank may be filled, never overridden.
It leaves any disagreement, future match, extra-time/penalty result and
ID with a separate final-score correction untouched. Duplicate manifest
keys or a malformed manifest fail closed (fixed warning, no enrichment).
Missing manifest means disabled.

This is a read-only view over the raw CSVs. Normal weekly provider refreshes
do not modify the proof file and the raw feed is not rewritten; if a later
provider value disagrees, it is retained. The model/settlement still sees
only its existing regulation goals and no flags/cron/provider usage are
changed. The overlay helper may also be used for a separate offline period
coverage audit. This does not claim that period stats are model features.

Deterministic aggregate-only dry run (also valid after the separate private
manifest has been installed; raw CSVs remain unchanged):

```sh
python3 -m hbt_period_enrichment --feed state/feed \
  --manifest /path/to/approved-manifest.json --as-of 2026-12-31T00:00:00Z
```

The report includes the exact manifest SHA-256/byte size, requested/changed/
held/already-identical rows, written-in-view half cells and goal components,
regular-time final totals, period completeness before/after, and replay delta.
Duplicate source-native IDs in the same CSV are withheld. It prints no rows,
IDs, player/team names, paths, or raw provider values. No files are modified.

Tests: `python3 -m unittest -v test_hbt_period_enrichment test_hbt_feed`.
A live/private archive write, corrections to full-time scores or a feature
change are outside this PR.
