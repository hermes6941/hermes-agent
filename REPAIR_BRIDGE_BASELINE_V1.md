# Repair Bridge Baseline V1

Created: 2026-06-12
Commit: TBD (replace after commit)
Tag: REPAIR_BRIDGE_BASELINE_V1

## Files Introduced

| File | Lines | Purpose |
|------|-------|---------|
| `agent/repair_bridge.py` | 1,489 | Single-file repair bridge pipeline — CLI entry point |
| `tests/agent/test_repair_bridge.py` | 626 | Test suite — BridgeResult, load_case, diff parsing, apply, syntax gate |

## Major Capabilities

| Capability | Status | Detail |
|------------|--------|--------|
| Pre-test reproduction | ✅ | Checks out parent commit source, runs failing test, verifies failure |
| LLM diff generation | ✅ | Calls DeepSeek Chat (model=deepseek-chat, temp=0.1) with source + test context |
| Worked example prompt | ✅ | Embedded diff template for _reload_dynamic_routes fix (BUG-07) |
| Co-test sibling context | ✅ | Extracts sibling test function bodies from same class; adds invariant-preservation instruction |
| Diff integrity gate | ✅ | Validates diff headers, hunk format, target file existence; retry on malformed diff |
| 3-method apply chain | ✅ | git apply → patch -p1 → manual exact/fuzzy match (expanding search bounds) |
| Manual apply engine | ✅ | Per-hunk status reporting: EXACT, FUZZY, AMBIGUOUS, NO_MATCH, ALREADY_APPLIED |
| Syntax safety gate | ✅ | python3 -m py_compile on modified files; reverts patch on failure |
| Post-test verification | ✅ | Runs same test command after patch; FIXED only if exit=0 and 0 failures |
| Cost tracking | ✅ | Input/output token counts, estimated $ cost per run |
| Artifact persistence | ✅ | Saves pre-test output, post-test output, patch diff, report.json |

## Pipeline Flow

```
load_case → git worktree → checkout parent source → copy test files
    → pre-test (verify reproduction)
    → read source + extract failing test body
    → extract co-test sibling context (same class)
    → LLM call (DeepSeek Chat)
    → parse diff
    → diff integrity gate (retry on malformed)
    → apply chain (git → patch → manual)
    → syntax safety gate (revert on failure)
    → post-test
    → outcome: FIXED if all pass, FAILED otherwise
```

## Current Reliability Metrics (BUG-07, 5 runs, co-test + temperature 0.1)

| Metric | Rate |
|--------|------|
| Diff validity | 5/5 (100%) |
| Apply success (any method) | 4/5 (80%) |
| Syntax pass | 4/5 (80%) |
| Target-test (pre) reproduction | 5/5 (100%) |
| Full post-test success | 1/5 (20%) |
| Post-test with regression | 3/5 (60%) |
| Apply-only failure | 0/5 (0%) |
| Syntax-rejected after apply | 1/5 (20%) |

## Known Limitations

| Limitation | Detail | Impact |
|------------|--------|--------|
| Single-bug support | Only one bug case (BUG-07) has been measured | Reliability on other bugs unknown |
| Single-file repair only | Only patches primary source file | Cannot handle multi-file changes |
| Regression rate 60% | LLM fixes reported bug but breaks sibling test | Dominant failure mode |
| Apply failure 20% | LLM generates corrupt diffs (git apply + patch -p1 both fail) | Requires manual fallback |
| No semantic gate | No test-aware diff generation or impact analysis | Fix is assertion-targeted, not system-thinking |
| DeepSeek stochasticity | Temperature 0.1 + model inherent variance | Identical prompts produce different diffs each run |
| No multi-benchmark corpus | Only frozen_v2 BUG-07 in scope | Generalization unknown |
| Prompt has worked example | `test_empty_secret_rejected` has embedded diff template | Overfits to BUG-07; may not generalize |
| Co-test context = full function bodies | Currently includes ALL sibling test function text | High token cost (+1,300 per run vs baseline) |

## Rollback Instructions

```bash
# Switch to baseline
git checkout REPAIR_BRIDGE_BASELINE_V1

# Verify tests pass
python3 -m pytest tests/agent/test_repair_bridge.py -v --tb=short

# Run BUG-07 once
python3 -m agent.repair_bridge BUG-07

# Return to latest
git checkout main
```

## Next Action

See delivery report.
