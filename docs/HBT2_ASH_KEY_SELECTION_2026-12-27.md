# HBT2: independently selected API.SH research credential

- Base `f3a4017810b1369754e8d00b664f9c927f11e306`.
- Manual `ash-research.yml` requires exactly one explicit HBT-only secret slot: `ASH_T` or `ASH_M`. The unselected default fails dry plan validation.
- Proof/harvest calls see only the selected value; a missing selected value fails before transport. No ASH_K fallback, automatic switching, combining, identity logging or cross-sport key reuse.
- Existing free-only proof, remote hard caps, owner auto-top-up-OFF attestation, fresh proof before metered calls, and at most three past UTC dates are untouched. State and claim paths/bodies are deliberately independent of selector, so a different secret cannot reacquire an already claimed date/scope. Existing private archive guards, lock and non-force CAS remain unchanged.
- Manual workflow only, no daily, settlement, model, board or product changes. Public source and synthetic local repository tests only. No provider, credential, or private-data access in this draft.
- Focused synthetic suite: 30/30 passed, including both selector values, missing-key and invalid-selection rejection, proof and harvest process isolation, same date/scope across keys, and all existing free-proof, cap, writer, and archive controls.
- No merge, dispatch or production activation implied.
