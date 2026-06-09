# CONFIG ALIGNMENT REPORT — 2026-06-09

## Root Cause
`~/.hermes/config.yaml:480-488` had `coordinator.enabled: true` but `agent/coordinator.py` never existed on disk or in git HEAD. Zero production code read the coordinator config. Classic config-to-code wiring gap.

## Action Taken
**Disabled** the phantom coordinator feature. Changed `enabled: true` → `enabled: false` with inline comment explaining why.

No code changes. No module created. Config only.

## Files Changed
- `~/.hermes/config.yaml` — coordinator disabled + comment
- `SYSTEM_WIRING_AUDIT.md` — coordinator entry marked ✅ FIXED
- `wiring_inventory.json` — coordinator status changed BROKEN→DISABLED

## Startup Result
- config.yaml parses: ✅
- coordinator.enabled: false: ✅
- conversation_loop.py parses clean: ✅

## Remaining Wiring Gaps

| Feature | Status | Priority |
|---------|--------|----------|
| hypothesis_engine.py | UNUSED — 636L, no call sites | MEDIUM |
| patch_synthesis.py | UNUSED — 608L, no call sites | MEDIUM |
| Manus CLI symlink | BROKEN — points to missing manus.sh | LOW |
| Oracle Gate | PHANTOM — no code exists | FUTURE |
| Patch Materialization | PHANTOM — no code exists | FUTURE |
| Repair Pipeline | PHANTOM — codegraph stale | FUTURE |
| Deep Web Search | PHANTOM — no code exists | FUTURE |
