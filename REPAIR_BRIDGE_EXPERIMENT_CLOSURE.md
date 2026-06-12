# Repair Bridge — Experiment Closure

**Status:** EXPERIMENT_CLOSED
**Date:** 2026-06-12
**Final tag:** `REPAIR_BRIDGE_PRODUCTION_SCOPE_V1` (7964b51bc)

## What Was Built

The repair bridge is a single-file structural repair pipeline using DeepSeek Chat
with diff-aware templates and 2-layer evidence verification.

## Measured Successes

| Pattern | Bug | Fix rate | Runs |
|---------|-----|----------|------|
| dict-comprehension → filtered for-loop | BUG-07 | **5/5** | 15 across 3 measurements |
| return → re-entrancy guard | BUG-03 | **3/5** | 5 across 1 measurement |

## Measured Failures

| Pattern | Bug | Fix rate | Attempts |
|---------|-----|----------|----------|
| Data-heavy keyword expansion (72 items) | BUG-01 | 0/5 | 3 template variations |
| ThreadPoolExecutor shutdown optimization | BUG-02 | Stale (not reproducible) | — |
| Token governor compression workflow | BUG-06 | Missing dependency | — |

## Real-Bug Search Result

**Zero candidates found.** Searched 50+ recent fix commits. Every real Hermes bug
was either multi-file, data-heavy, or a pattern not supported by the bridge.

The bridge's two supported patterns (dict→loop, return→guard) were derived from
synthetic benchmark cases. They do not occur in recent production Hermes code.

## Decision: Pause Template Expansion

| Reason | Evidence |
|--------|----------|
| No real bugs match supported patterns | 0/50+ commits examined |
| Benchmark success doesn't transfer | 2/5 corpus cases work, 0 real bugs |
| Template zoo risk | Each template is hand-crafted for a specific test name |
| LLM stochasticity limits reliability | BUG-03 only 3/5 even with template |

## Reusable Infrastructure

These components are preserved and tested (93 tests):

| Component | File | Tests | Description |
|-----------|------|-------|-------------|
| **3-tier test file fallback** | `repair_bridge.py` | `test_test_file_source_in_dataclass` | HEAD → parent → fix_commit |
| **Path normalization** | `repair_bridge.py` | `test_bug07_dict_loop_allowed` | Basename → full path when unique |
| **Crash-guarded manual apply** | `repair_bridge.py` | `test_all_new_fields_present` | try/except on FileNotFoundError |
| **Diff integrity gate** | `repair_bridge.py` | (existing) | Header/hunk/target validation |
| **Syntax safety gate** | `repair_bridge.py` | (existing) | py_compile + revert |
| **Production gate concept** | `repair_bridge.py` | `TestProductionGate` (6 tests) | Block unsupported before LLM |
| **Per-run verifier** | `repair_bridge.py` | `TestVerifyBridgeResult` (5 tests) | 5 evidence claims |
| **Measurement verifier** | `measure_repair_bridge.py` | `TestMeasurementVerifier` (8 tests) | 8 checks across runs |
| **Self-challenge reporting** | `repair_bridge.py` | (CLI output) | Evidence audit in output |
| **0-collected test guard** | `repair_bridge.py` | (implicit) | Block LLM when 0 tests collected |
| **Correct file path prompt** | `repair_bridge.py` | (implicit) | `{primary_source}` in format string |
| **Diff-aware template format** | `repair_bridge.py` | (implicit) | BEFORE/AFTER + removal rules |

## Future Reopen Criteria

The bridge experiment should reopen only if:

1. A real Hermes bug appears that is:
   - reproducible (parent checkout + failing test)
   - single-file (one source file changed)
   - has tests
   - matches an existing supported pattern (dict→loop or return→guard)

   OR

2. A high-frequency real bug pattern is measured across ≥3 separate commits,
   and that pattern is structurally simple enough for a diff-aware template.

## Developer Docs Note

The bridge is marked as experimental in `docs/repair_bridge.md` and CLI `--help`.
It should not be used for general production repair. Manual use only when the
production gate allows.

## Tags

| Tag | Hash | Content |
|-----|------|---------|
| `REPAIR_BRIDGE_BASELINE_V1` | `d148d47ee` | Initial bridge + verifier |
| `REPAIR_BRIDGE_DIFF_AWARE_V2` | `a7f4b3851` | Diff-aware templates, path fix, crash guard |
| `REPAIR_BRIDGE_PRODUCTION_SCOPE_V1` | `7964b51bc` | Production gate, docs, corpus rebuild (current) |
