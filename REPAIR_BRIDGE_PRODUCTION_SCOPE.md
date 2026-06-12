# Repair Bridge — Honest Production Scope

## Overview

The repair bridge is a single-file repair pipeline for deterministic bug fixes.
It uses DeepSeek Chat with structural templates to generate and apply git diffs.

## SUPPORTED

### Template Categories

| Category | Bug | Pattern | Fix rate | Template format |
|----------|-----|---------|----------|----------------|
| Dict-comprehension → filtered loop | BUG-07 | Replace `{k:v for k,v in x if cond}` with for-loop + accumulator + guard checks | **5/5 (100%)** | Diff-aware BEFORE/AFTER |
| Re-entrancy guard placement | BUG-03 | Wrap `executor.chat()` in `old=getattr()` + `try/finally` + restore | **3/5 (60%)** | Diff-aware BEFORE/AFTER |

### Bridge Infrastructure

| Feature | Status |
|---------|--------|
| Pre-test reproduction (parent checkout + pytest) | ✅ |
| 3-tier test file fallback (HEAD → parent → fix_commit) | ✅ |
| Correct file path in prompt (`{primary_source}`) | ✅ |
| Basename → full path normalization | ✅ |
| Crash-guarded manual apply (try/except on FileNotFoundError) | ✅ |
| 0-collected test guard (prevents LLM call) | ✅ |
| Diff validity gate (headers, hunks, target) | ✅ |
| 3-method apply chain (git → patch → manual fuzzy) | ✅ |
| Syntax safety gate (py_compile + revert) | ✅ |
| Post-test verification (exit=0 + 0 failures = FIXED) | ✅ |
| Per-run verifier (5 evidence claims, FALSE → downgrade) | ✅ ENFORCED |
| Measurement verifier (8 checks across runs + filesystem) | ✅ ENFORCED |
| Self-challenge section (per-run + aggregate) | ✅ |
| 87 tests passing | ✅ |

## NOT SUPPORTED

| Category | Reason | Current attempt results |
|----------|--------|----------------------|
| **Data-heavy keyword expansion** (60+ item insertions) | LLM cannot reproduce 72 specific keywords in valid diff at temperature 0.1. Output explodes, syntax fails. | 3 attempts: 0/5, 0/5, 0/5 |
| **Multi-file repair** | Bridge only patches `primary_source`. No corpus case requires it, but real-world bugs often span files. | N/A — not built |
| **Stale/non-reproducible cases** (BUG-02, BUG-06) | Corpus manifest not revalidated since Jun 9 2026. Test files missing at HEAD, dependencies missing. | BUG-02: 8p/0f (all pass). BUG-06: 0 collected. |
| **Integration test fixes** | Tests that mock the heuristic and check conversation loop routing require changes to `conversation_loop.py` — outside bridge scope. | BUG-01: `test_implement_triggers_planner` fails at conversation_loop.py:461. |
| **Template as code insertion** | Templates that require reproducing >50 lines of exact content degrade sharply. Limit ~40 lines. | BUG-01 overloaded template: 60+ lines, 5/5 syntax reject. |
| **Stochastic LLM guarantees** | Temperature 0.1 produces different output per call. 5-run measurement captures variance. | BUG-03: 3/5 (60%) — 2/5 stochastic failures. |

## Measured Fix Rates (Honest)

| Case | Fix rate | Confirmed by |
|------|----------|-------------|
| BUG-07 (dict→loop) | **5/5 (100%)** | 3 measurements across 15 runs |
| BUG-03 (re-entrancy guard) | **3/5 (60%)** | 1 measurement across 5 runs |
| BUG-01 (keyword expansion) | **0/5 (0%)** | 3 measurements across 15 runs |
| BUG-02 (ThreadPool) | **Not reproducible** | All 8 tests pass in parent commit |
| BUG-06 (token governor) | **Missing dependency** | `agent/token_governor.py` not in worktree |

## Verifier Status

| Layer | Status | Blocking? |
|-------|--------|-----------|
| Per-run bridge verifier (5 claims) | **ENFORCED** | ✅ FALSE claims → outcome downgraded |
| Measurement verifier (8 checks) | **ENFORCED** | ✅ Blocks on mismatch/missing artifacts |
| Evidence Exposure Gate | WARNING_ONLY | ⚠️ Warning only |
| Post-delivery cli.py gate | MISSING | ❌ Not in codebase |
| Procedural (pre-send checklist) | MANUAL_ONLY | 📋 Not auto-run |

## What Should Not Be Claimed

- "Bridge generalizes to new bugs" — only 2 corpus cases work
- "Bridge is production-ready for arbitrary single-file fixes" — only structural replacement/wrap patterns work
- "Template system exists" — only 2 templates, hardcoded by test name
- "Bridge fixes bugs deterministically" — temperature 0.1 produces varied output
- "Corpus is trustworthy" — 3/5 cases are stale or broken

## Honest Production Scope

The bridge is ready for:
- ✅ Single-file bugs where the fix is a structural replacement (replace block A with block B)
- ✅ Pattern: dict comprehension → filtered for-loop with accumulator
- ✅ Pattern: return statement → save/restore guard around call
- ✅ Verified by 2-layer evidence gate

The bridge is NOT ready for:
- ❌ Data-heavy keyword insertions (60+ items)
- ❌ Multi-file bugs
- ❌ Integration test fixes spanning conversation loop
- ❌ Stale/unreproducible benchmark cases

## Rollback / Tag

Current tag: REPAIR_BRIDGE_DIFF_AWARE_V2 (a7f4b3851)
Re-baseline recommended after BUG-01 template removal.

```bash
# Switch to diff-aware baseline
git checkout REPAIR_BRIDGE_DIFF_AWARE_V2

# Verify tests
python3 -m pytest tests/agent/test_repair_bridge.py -q --tb=short

# Run BUG-07 (5/5)
python3 -m agent.repair_bridge BUG-07

# Run BUG-03 (3/5)
python3 -m agent.repair_bridge BUG-03

# Return
git checkout main
```
