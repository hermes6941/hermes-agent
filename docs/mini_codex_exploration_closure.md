# Mini-Codex Exploration — Closure Document

**Date:** 2026-06-12
**Status:** EXPLORATION_CLOSED — PATTERN_REPAIR_FROZEN

## Final Finding (Jun 12 2026)

Every attempt to cluster real Hermes bugs into reusable patterns was disproven
after manual audit:

| Pattern | Initial heuristic | After manual audit |
|---------|-----------------|-------------------|
| Condition_tightening | 62% (18/29) | **~3.4%** (1/29) — heuristic counted any diff with `is True` |
| Guard_addition | 90% (18/20) | **~0%** — 0 simple reproducible cases; all are complex multi-condition |
| Static detection | 86% (25/29) | **~7-10%** — heuristic counted any diff with `==` |
| Repair bridge templates | 2 patterns, 5/5 on benchmarks | **0/29** real bugs matched |

**No pattern library, template set, or strategy retrieval system is justified.**

## What Was Built

| Tool | Status | Lines | Key Finding |
|------|--------|-------|-------------|
| `verify_patch` / `hermes verify` | **PRODUCTION_READY** | 395 | Zero LLM cost, catches regressions pre-push |
| `repair_bridge` | **EXPERIMENT_CLOSED** | ~1800 | Templates work on benchmarks but 0/29 real bugs match patterns |
| `real_bug_corpus` | **READY** | 29 bugs | Mined from git history, full reasoning dataset |
| `real_bug_reasoning_dataset` | **READY** | 29 entries | Evidence→Localization→Root Cause→Patch→Verification |
| Bug pattern guide | **READY** | `docs/real_bug_patterns.md` | 4 patterns with checklists and test advice |

## What Was Measured

### Successful Measurements

| Metric | Value | Source |
|--------|-------|--------|
| BUG-07 fix rate (dict→loop template) | 5/5 | repair_bridge measurement |
| BUG-03 fix rate (re-entrancy guard template) | 3/5 | repair_bridge measurement |
| Commit 8b982a96a verify result | VERIFIED_SAFE, 7p/0f | verify_patch end-to-end |
| Localization: fix file in traceback | 96.6% | 29 bug audit |
| Localization: single-file fix | 69.0% | 29 bug audit |
| Corpus rebuild: kept cases | 3/5 (60%) | frozen_v2 audit |

### Rejected/Deferred Tooling

| Tool | ROI Verdict | Evidence |
|------|-------------|----------|
| **Repair bridge template expansion** | **REJECTED** | 0 real bugs match supported patterns |
| **Condition_tightening repair** | **REJECTED** | True rate 1/29 (inflated from 18/29 by heuristic) |
| **Static verification / linters** | **REJECTED** | True detection rate ~7-10%, below 20% threshold |
| **Preventive detectors** | **REJECTED** | No pattern ≥3 occurrences |
| **CI integration** | **DEFERRED** | Existing CI catches same failures |
| **Multi-file repair** | **DEFERRED** | Pilot blocked — preventive, no failing test |
| **Repository intelligence** | **REJECTED** | Ceiling ~3.4% improvement (localization already 96.6%) |

## Final Measured Bottlenecks

| Bottleneck | Size | Tool solution? | Why |
|------------|------|----------------|-----|
| Preventive fixes (no failing test) | **45%** | ❌ No | Cannot reproduce what doesn't fail |
| Localization | **3.4%** | ❌ Not worth | Already 96.6% solved by traceback |
| Static detection | **~7-10%** | ❌ Below threshold | Real bugs are semantic, not stylistic |
| True Boolean tightening | **3.4%** | ❌ Not enough data | Only 1 case, no failing test |
| Multi-file true rate | **27.6%** | ⏸️ Blocked | Pilot is preventive — no test to measure |

## Current Operating Mode

### Use

```bash
# Before every push — catches regressions
hermes verify --commit HEAD --test "python3 -m pytest tests/affected_module/ -x"

# During code review — recognizes common patterns
cat docs/real_bug_patterns.md

# For learning about real bug patterns
cat real_bug_corpus/real_bug_reasoning_dataset.json
```

### Do Not Use

- `repair_bridge` as general repair (closed experiment)
- Unsupported templates (no real bugs match)
- CI hooks (deferred — existing CI sufficient)
- Static detector expansions (rejected — below threshold)

## Future Reopen Criteria

Reopen any tool-building project ONLY if:

1. **Same pattern appears ≥3 times** in new real Hermes bugs (corpus already established)
2. **Reproducible failing test exists** for the pattern
3. **Expected detector/repair coverage ≥20%** of new bugs
4. **False-positive risk is LOW** (measurable before implementation)
5. **Measurable before implementation** (baseline established, expected improvement quantified)

**Until then: write defensive code, use `hermes verify`, and review for common patterns.**

## Capability Summary

```
Verify/safety:      ████████████████████░░  90%  (hermes verify + existing CI)
Localization:       ████████████████████░░  90%  (traceback covers 96.6%)
Repair generation:  ████████░░░░░░░░░░░░░░  40%  (templates work but don't generalize)
Preventive detect:  ░░░░░░░░░░░░░░░░░░░░░░   0%  (no tool can predict)
Multi-file repair:  ██████░░░░░░░░░░░░░░░░  30%  (infrastructure built, pilot blocked)
```

## What Remains Unsolved

1. **45% of bugs are preventive** — no failing test, no reproduction, no tool can detect them before they're fixed manually. The only solution is defensive coding.

2. **Repair generation doesn't generalize** — templates hit 5/5 on benchmarks but 0 matches in production. The LLM cannot generate correct fixes for real-world patterns without case-specific guidance.

3. **No tool replaces developer judgment** — the most effective "tool" is the developer guide (`docs/real_bug_patterns.md`) showing common patterns with before/after examples and review checklists.
