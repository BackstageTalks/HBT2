# EHF EURO 2022 — archive-only period overlay

Read-only staging module for **17** individually reviewed candidate rows in the
held Bet-Done evening-60 source archive. This is separate from the live feed
period correction/enrichment layer. No scheduled workflow, API, model, database,
web, source CSV or canonical identity changes. The default call is disabled.

## Exact inputs

- Private held source `hbt-state/research/betdone-hdb/2026-12-30-evening-60/HDB-BetDone-evening-60-verified.zip`
  SHA256 `298899b6a6343153cfa1f088a1881bc78682d603bf51b31e18ad256230cc0e50`.
- Its `accepted_source_rows.csv` SHA256
  `c4175194ad85982cc9877ef2e5aba6e0f9bd7bfb4f2e690e643538ffba322d4e`.
- Exact candidate manifest [private coordination #52](https://github.com/BackstageTalks/TTBT/issues/52#issuecomment-8279609808),
  9,995 bytes, compact sorted UTF-8 JSON + LF,
  SHA256 `cb82cf8dea138df6ffdfab94b1c2f79b33620270cbab76961c58dc324a37e0ac`.
  It remains private; no candidate names, rows, or source archive bytes
  are stored in this code repository.

The source is archive-only, not a native match identity crosswalk. Verify the
candidate provenance and retention independently, then obtain precise owner
approval before persisting anything. No network request is performed by this
module. The private operator calls `stage_overlay(zip_bytes, manifest_bytes)`
for a disabled result, or explicitly `enabled=True` after exact authorization.
It returns prospective private overlay bytes in memory, never writes a file or
prints data. Do not log the overlay. A caller may stage that exact object in a
separate **private archive overlay** path only after approval and independent
review; leave original ZIP/CSV immutable. Pass existing overlay bytes on replay;
conflicting or partial existing data is rejected. No automatic canonical import.

## Verified read-only rehearsal

Exact held bytes and manifest: 17 matches, 68 null period goal fields, archive
source batch coverage 4,390/4,457 → 4,407/4,457 in the prospective view.
The deterministic overlay is 12,536 bytes, SHA256
`1aa4a5f934e8551d76988e79d2d2e77549e791bfac23e466a546af8dd5db9c71`.
Replaying the exact overlay gives 0 new matches / 0 new fields and identical
bytes. Originals have unchanged digests. Nothing was persisted.

Across the four **held research archives only** for calendar years 2020–25,
16,621/16,801 coherent regulation halves would become 16,638/16,801 (99.0298%)
if this overlay is reviewed and applied. It is not evidence that the operational
HDB, entire competition universe or historical model coverage reaches 99%.

## Optional independent review

`python -m unittest -q test_hbt_ehf_archive_overlay` exercises synthetic data
without consuming provider quota or altering files. The exact manifest hash,
ZIP/CSV SHA256, raw source membership, unique archive/source-row/official IDs,
oriented UTC and FT, four blank cells, nonnegative regulation arithmetic, and
existing-overlay equality are checked. All candidate mutations are atomic
in-memory: a late validation failure produces no overlay.
