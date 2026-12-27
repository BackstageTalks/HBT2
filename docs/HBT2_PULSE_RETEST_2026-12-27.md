# HBT2: one controlled Pulse credential retest (offline candidate)

- Base: `92d07fcd2d6d9bfc1cf481fa71f9b2d6bec077df`.
- Problem: a failed first-page request retains its private receipt. The previous whole-day block made it impossible to separately test a legitimately replaced HBT-only credential on that day.
- Candidate: explicit manual `retest_book` + `retest_key_replaced=true` + `pages_per_book=1` + existing included-plan proof. Exact original first-page receipt, no persisted page, different workflow run and existing shared ordinary reserve required. New immutable retest claim counts toward the unchanged daily cap. A failure still retains its claim; a second retest is refused.
- No changes to daily or settlement workflows, model, feeds, publication, ordinary usage ledger, sport routing or credentials. Existing workflow remains manual and main-only, and shares the existing state lock. No provider calls, private data or credentials in testing.
- Public diagnostic output contains only a controlled stage, numeric HTTP status (when known), counts and time. A 429 alone does not distinguish a rate limit from a plan quota.
- Focused tests: 45 synthetic tests, including private-state compare-and-swap behavior simulated using only local temporary Git repositories, original-claim immutability, one retest, failure charging, saved empty pages, budget and no raw error leakage.
- This is a draft for review. No merge, dispatch or production activation is implied.
