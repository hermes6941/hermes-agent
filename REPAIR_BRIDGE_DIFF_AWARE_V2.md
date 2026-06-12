# Repair Bridge Baseline V2 — Diff-Aware Templates

Commit: TBD
Tag: REPAIR_BRIDGE_DIFF_AWARE_V2

## Capabilities

| Capability | Status | Detail |
|------------|--------|--------|
| Pre-test reproduction | ✅ | Parent commit checkout + pytest |
| 3-tier test file fallback | ✅ | HEAD → parent_commit → fix_commit |
| 0-collected test guard | ✅ | Blocks LLM call, reports PRE_TEST_COLLECTION_FAILED |
| Correct file path in prompt | ✅ | `diff --git a/{primary_source} b/{primary_source}` |
| Path normalization | ✅ | Basename → full path when uniquely identifiable |
| Crash-guarded manual apply | ✅ | FileNotFoundError → TARGET_MISSING, no crash |
| Diff-aware structural templates | ✅ | BEFORE/AFTER + removal rules (2 templates) |
| BUG-07 template (5/5) | ✅ | dict-comprehension → filtered for-loop |
| BUG-03 template (3/5) | ✅ | re-entrancy guard placement in execute methods |
| Diff integrity gate | ✅ | Format validation + retry |
| 3-method apply chain | ✅ | git apply → patch -p1 → manual fuzzy |
| Syntax safety gate | ✅ | py_compile + revert |
| Post-test verification | ✅ | FIXED only if exit=0 + 0 failures |
| Per-run verifier | ✅ | 5 evidence claims, FALSE → outcome downgrade |
| Measurement verifier | ✅ | 8 checks across all runs + filesystem |
| Self-challenge section | ✅ | Per-run and aggregate |

## Measured Fix Rates

| Bug | Category | Template | Fix rate | Verifier |
|-----|----------|----------|----------|----------|
| **BUG-07** | dict-comprehension→for-loop | Diff-aware BEFORE/AFTER | **5/5 (100%)** | ✅ HIGH |
| **BUG-03** | re-entrancy guard placement | Diff-aware BEFORE/AFTER | **3/5 (60%)** | ✅ HIGH |
| BUG-01 | keyword-list expansion | Code-block (insufficient) | 0/5 (0%) | ✅ MEDIUM |
| BUG-02 | ThreadPoolExecutor shutdown | — | Not reproducible (stale) | — |
| BUG-06 | token governor compression | — | Missing dependency | — |

## Known Invalid Corpus Cases

| Case | Issue | Evidence |
|------|-------|----------|
| BUG-02 | All 8 tests pass on parent commit. Fix is thread cleanup optimization, no test asserts it. | `benchmark/frozen_v2_audit/BUG-02_pre_stdout.txt` |
| BUG-06 | Missing `agent/token_governor.py` dependency — bridge only checks out source file. | `benchmark/frozen_v2_audit/BUG-06_pre_stdout.txt` |

## Verifier Status

| Layer | Status | Detail |
|-------|--------|--------|
| Per-run bridge verifier | **ENFORCED** | 5 claims per FIXED run; FALSE claims → outcome downgraded |
| Measurement report verifier | **ENFORCED** | 8 checks across runs + filesystem; blocks on mismatch |
| Evidence Exposure Gate | WARNING_ONLY | Auto-scan in _safe_print() |
| Post-delivery cli.py gate | MISSING | Documented but not in codebase |
| Procedural (pre-send) | MANUAL_ONLY | Caveman skill checklist |

## Limitations

| Limitation | Detail |
|------------|--------|
| Only 2 of 5 corpus cases work | BUG-02 stale, BUG-06 missing dep, BUG-01 multi-file |
| Template per bug | No template framework — each template hand-crafted |
| Single-file only | Cannot fix bugs spanning multiple source files |
| No prompt-only repair | LLM failures (empty output, malformed) not retried with different prompt |
| Stochastic LLM | Temperature 0.1 produces varied output |
| Corpus stale | frozen_v2 manifest not revalidated since Jun 9 2026 |
| BUG-03 only 60% | 3/5 fix rate — stochastic failure mode |

## Rollback Instructions

```bash
# Switch to baseline
git checkout REPAIR_BRIDGE_DIFF_AWARE_V2

# Verify tests pass
python3 -m pytest tests/agent/test_repair_bridge.py -q --tb=short

# Run BUG-07 (should show SELF-CHALLENGE + MEASUREMENT VERIFIER: PASSED)
python3 -m benchmark.measure_repair_bridge

# Run single BUG-03
python3 -m agent.repair_bridge BUG-03

# Return to latest
git checkout main
```

## Self-Challenge

**Which claims are proven?**
- BUG-07: 5/5 FIXED with diff-aware template (3 measurements across 15 runs)
- BUG-03: 3/5 FIXED with diff-aware template (1 measurement, 5 runs)
- Bridge doesn't crash on missing files (crash-guarded)
- File paths are correct in all generated diffs (prompt fix + normalization)
- Verifier layers check evidence before and after measurement
- 87/87 bridge tests pass

**Which claims are still limited by corpus quality?**
- Generalization claim: Only 2 of 5 cases work. The 60% corpus validity rate makes any "generalizes" claim weak.
- "Bridge fixes bugs" claim: Only BUG-07 and BUG-03 are fixable. BUG-01 requires multi-file, BUG-02/06 are stale.
- "Template system works" claim: Only 2 templates exist. Need 5+ templates across different categories to claim a system.

**What should not be claimed yet?**
- "Bridge generalizes to new bugs" — all working cases are in frozen_v2 (same corpus)
- "Bridge is production-ready" — no real-world bug has been measured
- "Template framework exists" — templates are hardcoded in the prompt, no registry/selection system

## Next Action

See delivery report.
