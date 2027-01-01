# Shared quota v2 — HBT first adapter (default OFF)
Supersedes rather than runs beside the conditional #24/#26 research jobs.
Stacked on exact #26 `046deda852ab0d805bd012bdad5e25cb041c3c6c`; do not
enable either older flag. Uses their existing dedicated private
`recodex-hb-pilot-state` branch / append-only claims and receipts, same
workflow concurrency group, no secondary quota ledger. Handball Highlights
production remains primary unchanged. No model/offer/HDB writes.
 
One default-OFF switch `HBT_RECODEX_QUOTA_V2_ENABLED=on`, exact approved main
SHA and private entitlement-plan digest, independently approved route mode,
manual dispatch only; no schedule added. Later unattended scheduling needs
a separately reviewed activation step. Old flags must both remain off.
 
Before first use, private plan must prove independent provider/account/key,
key fingerprint, no other consumers, current free hard cap <=50/day,
remaining calls, current monthly billable usage, **verified** UTC daily
and calendar-month resets, and a **provider-enforced maximum billable bytes
per attempt** that includes all charged overhead. These facts must come from
verified entitlement/contract, not owner approval alone or assumed HTTP
local body cap. No such complete evidence has been established here.
Until present the runtime is HOLD. The 8,000,000,000-byte/month internal
cap is below 10,240 MB provider allowance, but a local response limit alone
cannot prevent provider-billed bandwidth overage. No charging or request
is authorized by this PR.
 
For a stable independently verified account, append a CAS-backed immutable
claim before each physical call; charge one call and maximum billable bytes
even after timeout/crash, no refunds. Claim contains run id, target hash,
account/key scope, fixed UTC boundary. Receipt records exact verified
subscription limit/remaining/reset; lower limit persists; mixed/missing
headers, timeout, auth or 429 quarantine that account through verified next
reset. First call each reset is reserved and must prove expected decrement;
no daily manual dashboard reset required for proven contract. Monthly usage
is conservative worst-case reservation and resets only under independently
proved month reset cadence. Legacy claims require fresh independently
reviewed post-window entitlement and are never repeat targets. A run's
partition is allocated once; a failed account's targets are not reassigned.
No key cycling on 429. Verified 5xx decrement may continue next distinct
target under same allowance; otherwise quarantine. Three consecutive
transport/validation failures stop whole run. Healthy independent partitions
can make progress; no retry or fallback. CAS failure or uncertain append
stops runner before further provider access.
 
No provider requests for this change. Synthetic tests include source
account/key scope, lower/missing/mixed headers, daily/monthly reset,
monthly bytes, crash reservation, repeat target, concurrency/CAS,
timeout/5xx/auth/429 and fixed-partition behavior. Public outputs aggregate
only; fingerprint and normalized facts private. Exact initial proof and
Claude review are prerequisites. For other sports reuse the quota decision
module against their authorized independent CAS scope; do not copy provider
keys, assume shared entitlement or activate other workflows.
