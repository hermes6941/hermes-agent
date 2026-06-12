# Verify Patch — Patch Verification Without LLM

**Status:** PRODUCTION_READY
**Tag:** `VERIFY_PATCH_PRODUCTION_V1`

## What It Does

`verify_patch` verifies that a proposed patch is:
- Syntactically valid (diff integrity gate)
- Applies cleanly (git apply / patch -p1)
- Syntactically correct after apply (py_compile)
- Does not regress targeted tests (pytest)

**No LLM calls.** Zero token cost.

## Local Pre-Push Workflow (Recommended)

Use `hermes verify` BEFORE pushing to catch regressions on your local machine.

```bash
# After making changes, verify the unpushed commit:
hermes verify --commit HEAD --test "python3 -m pytest tests/... -x"

# Verify a specific commit against its parent:
hermes verify --commit <hash> --test "python3 -m pytest tests/..."
```

### When to Use

- Before `git push` — catch test regressions early
- Before `git commit --amend` — verify the amended diff still passes
- Before merging a PR — verify the merge diff doesn't break tests
- Any time you modify code and want to confirm no regressions

### What It Verifies

- ✅ Patch applies cleanly to the parent commit
- ✅ Modified files have valid Python syntax
- ✅ Targeted test suite passes (no regressions)
- ✅ All within an isolated git worktree (no risk to working directory)

### What It Does NOT Verify

- ❌ The bug actually existed (preventive fixes have no failing test)
- ❌ Semantic correctness beyond the test suite
- ❌ Full production safety
- ❌ Edge cases not covered by tests

### How to Choose Targeted Tests

Good candidates for `--test`:
- The specific test file for the module you changed
- Related integration tests
- The full test directory for the affected subsystem

Examples:
```bash
# Module-specific tests
hermes verify --commit HEAD --test "python3 -m pytest tests/gateway/ -x"

# Related integration tests
hermes verify --commit HEAD --test "python3 -m pytest tests/agent/test_coordinator.py -x"

# Full subsystem
hermes verify --commit HEAD --test "python3 -m pytest tests/agent/ -x"
```

### Interpreting Results

| Verdict | Meaning | Next step |
|---------|---------|-----------|
| **VERIFIED_SAFE** | Patch applies, syntax OK, tests pass | ✅ Safe to push |
| SYNTAX_REJECTED | Patch introduces syntax errors | Fix syntax before push |
| TEST_FAILED | Patch breaks existing tests | Fix regressions before push |
| PATCH_APPLY_FAILED | Patch cannot apply cleanly | Rebase on latest parent |

### Why CI Integration Is Deferred

The existing CI pipeline already catches test failures on every PR and push.
Adding verify_patch to CI would duplicate this effort — catching the same
failures at a different stage — without adding net new coverage.

The correct use is LOCAL verification: catch regressions before they ever
reach CI, saving the round-trip of push → CI failure → fix → re-push.

verify_patch is NOT wired into CI. It is a developer-local tool.

## Commands

```bash
# Verify a commit
hermes verify --commit <hash> --test "<pytest command>"
python3 -m agent.verify_patch --commit 8b982a96a --test "pytest tests/..."

# Verify a patch file
hermes verify --patch path/to/patch.diff --test "<pytest command>"
python3 -m agent.verify_patch --patch fix.diff --test "pytest tests/..."
```

## Input Modes

| Mode | Flag | Source |
|------|------|--------|
| Commit | `--commit <hash>` | `git diff {hash}^..{hash}` |
| Patch file | `--patch <path>` | Read from `.diff` file |

Optional: `--parent <commit>` — parent commit to checkout before applying (default: HEAD).

## Verdict Meanings

| Verdict | Meaning |
|---------|---------|
| **VERIFIED_SAFE** | Patch applies, syntax OK, all tests pass |
| SYNTAX_REJECTED | Patch introduces Python syntax errors |
| TEST_FAILED | Patch applies but tests fail |
| PATCH_APPLY_FAILED | Cannot apply cleanly (git apply + patch -p1 both fail) |
| INVALID_DIFF | Malformed diff format (no headers, no hunks) |
| INCONCLUSIVE | Setup/environment error |

## What VERIFIED_SAFE Means

- ✅ Patch has valid git diff format
- ✅ Patch applies cleanly to the specified parent
- ✅ Modified files pass Python syntax check
- ✅ Targeted test suite passes (exit=0, 0 failures)

## What VERIFIED_SAFE Does NOT Prove

- ❌ The documented bug actually existed
- ❌ The patch is semantically correct
- ❌ Full production safety
- ❌ Edge cases beyond test coverage
- ❌ Integration with other components

## Real Validation (Jun 12 2026)

| Field | Value |
|-------|-------|
| Commit | `8b982a96a` |
| Changed file | `gateway/authz_mixin.py` (+4/-1) |
| Fix pattern | `if attr:` → `if attr is True:` |
| Parent | `80b7572a8` |
| Test command | `pytest tests/gateway/test_allowlist_startup_check.py tests/gateway/test_kanban_watchers_mixin.py` |
| Verdict | **VERIFIED_SAFE** |
| Tests | 7 passed, 0 failed |
| Runtime | 6.5s |
| LLM calls | **0** |
| Report | `benchmark/verify_patch_output/report.json` |

## Self-Challenge

### Safe Claims

- ✅ Verifies patch is syntactically valid
- ✅ Verifies patch applies cleanly
- ✅ Verifies targeted tests still pass
- ✅ Zero LLM cost

### Forbidden Claims

- ❌ "Proves the bug existed" — preventive fixes have no failing test
- ❌ "Proves semantic correctness" — only checks syntax and tests
- ❌ "Full production safety" — only targeted test suite
- ❌ "Codex-like repair" — no fix generation, only verification

### Future Expansion Criteria

Reopen patch generation (repair_bridge) only if:
1. A reproducible single-file bug appears with a failing test
2. The bug matches a proven repair pattern (condition_tightening, dict→loop, return→guard)
3. Verification-first confirms the generated patch is safe

## Tags

| Tag | Hash | Content |
|-----|------|---------|
| `VERIFY_PATCH_PRODUCTION_V1` | current | verify_patch production release |

## Test Suite

```bash
python3 -m pytest tests/agent/test_verify_patch.py -v --tb=short
python3 -m pytest tests/agent/test_repair_bridge.py -v --tb=short
```
