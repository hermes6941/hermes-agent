# Frozen_v2 Corpus Rebuild Report (Jun 12 2026)

## Summary

- Total original candidates: 5
- **Kept: 3** (BUG-01, BUG-03, BUG-07)
- **Rejected: 2** (BUG-02, BUG-06)
- **Benchmark-ready (SINGLE_FILE): 2** (BUG-03, BUG-07)
- **Benchmark-ready (MULTI_FILE): 1** (BUG-01)
- Evidence: `benchmark/frozen_v2_rebuild/{BUG_ID}_stdout.txt`

## Kept Cases

| Case | Classification | Pre exit | Pre P/F | Failing test | Test source | 
|------|---------------|----------|---------|-------------|-------------|
| BUG-01 | **MULTI_FILE** | 1 | 60p/1f | test_implement_triggers_planner | parent |
| BUG-03 | SINGLE_FILE | 1 | 6p/1f | test_planner_failure_does_not_reenter_coordinator | fix |
| BUG-07 | SINGLE_FILE | 1 | 6p/1f | test_empty_secret_rejected | HEAD |

**BUG-01 note:** Failing test `test_implement_triggers_planner` mocks the heuristic classifier and tests conversation_loop integration (TypeError at conversation_loop.py:461). The fix commit (308cdc4b6) changes only complexity_classifier.py. The conversation_loop.py regression is a pre-existing issue from commit 4f9525b39. Classified MULTI_FILE because the bridge cannot fix the failing test with single-file changes.

## Rejected Cases

| Case | Classification | Reason |
|------|---------------|--------|
| BUG-02 | STALE_NOT_REPRODUCIBLE | All 8 tests pass on parent commit b61a71b73. ThreadPoolExecutor shutdown optimization has no test asserting it. |
| BUG-06 | MISSING_DEPENDENCY | 0 tests collected. Test file imports `agent.token_governor` which exists at parent but the bridge doesn't check it out. Even with dependency checkout in audit, tests still fail to collect. |

**BUG-02 detail:** Test `test_planner_timeout_triggers_fallback` uses `fast_coord` fixture (0.1s timeout, `_SlowChatter(1.0)`). The `with ThreadPoolExecutor()` block handles timeout correctly — the fix is a thread-cleanup optimization (shutdown(wait=False)), not a bug fix. No test asserts thread cleanup behavior.

**BUG-06 detail:** Import error at `tests/test_streaming_compression.py:20`: `from agent.token_governor import ...`. `agent/token_governor.py` exists at parent (00783202d) and was checked out in the audit, but the test still fails to collect (additional missing deps beyond token_governor).

## Evidence Paths

- `benchmark/frozen_v2_rebuild/BUG-01_stdout.txt`
- `benchmark/frozen_v2_rebuild/BUG-02_stdout.txt`
- `benchmark/frozen_v2_rebuild/BUG-03_stdout.txt`
- `benchmark/frozen_v2_rebuild/BUG-06_stdout.txt`
- `benchmark/frozen_v2_rebuild/BUG-07_stdout.txt`

## Self-Challenge

**Which cases were removed and why?**
BUG-02: stale — all 8 tests pass. BUG-06: missing dependency — token_governor.py checked out but test still fails.

**Which cases are still risky?**
BUG-01: MULTI_FILE — the failing test is a conversation_loop integration issue, not a classifier issue. The bridge CANNOT fix it in single-file mode.

**What could invalidate this rebuild?**
If conversation_loop.py is reverted or the 13-line fallback block is removed, BUG-01's failing test would pass and the case would need reclassification. If agent/token_governor.py is added to HEAD, BUG-06 might become collectable.
