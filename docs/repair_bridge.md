# Repair Bridge

## Status: EXPERIMENT_CLOSED

The repair bridge experiment is closed. The bridge is **not production default**
for Hermes repairs. Manual use only. No further template development planned.

See `REPAIR_BRIDGE_EXPERIMENT_CLOSURE.md` for full details.

## Overview

The repair bridge (`agent/repair_bridge.py`) is a **bounded, single-file structural repair pipeline**.
It uses DeepSeek Chat with structural templates to generate and apply git diffs for deterministic
bug fixes.

**This is NOT a general-purpose code repair tool.** It only supports specific structural
replacement patterns. Unsupported patterns are blocked before any LLM call.

## Usage

```bash
# Run repair on a specific benchmark case
python3 -m agent.repair_bridge BUG-07

# Run with verbose logging
python3 -m agent.repair_bridge BUG-07 --verbose
```

## Production Gate

Before any LLM call, the production usage gate classifies the repair request:

| Classification | Behavior |
|---------------|----------|
| `SUPPORTED_PATTERN` | ✅ Allowed — LLM called, template applied |
| `UNSUPPORTED_MULTI_FILE` | ❌ Blocked — >1 source file, no multi-file support |
| `UNSUPPORTED_DATA_HEAVY` | ❌ Blocked — keyword/list expansion patterns unsupported |
| `STALE_OR_NOT_REPRODUCIBLE` | ❌ Blocked — bug doesn't reproduce |
| `UNSUPPORTED_UNKNOWN` | ❌ Blocked — no pattern match |

Blocked cases return immediately with no LLM call ($0 cost).

## Supported Patterns

| Pattern | Example | Measure |
|---------|---------|---------|
| **Dict comprehension → filtered for-loop** | Replace `{k:v for k,v in x if cond}` with accumulator + guard checks | 5/5 (BUG-07) |
| **Return → re-entrancy guard** | Wrap `agent.chat()` in `old=getattr()+try/finally+restore` | 3/5 (BUG-03) |

## Unsupported Patterns

| Pattern | Why | Evidence |
|---------|-----|----------|
| Data-heavy keyword expansion (60+ items) | LLM cannot reproduce 72 keywords in valid diff | 3 attempts, 0/5 |
| Multi-file repair | Bridge only patches `primary_source` | Not built |
| Integration test fixes | Requires `conversation_loop.py` changes | Outside scope |

## Pipeline Flow

```
load_case → clone worktree → checkout parent source → copy test files (HEAD→parent→fix)
  → pre-test (verify reproduction)
  → production usage gate (block if unsupported)
  → read source + extract failing test + co-test context
  → LLM call (DeepSeek Chat, temp=0.1)
  → parse diff + path normalization
  → diff integrity gate (header/hunk/target validation)
  → 3-method apply chain (git apply → patch -p1 → manual fuzzy)
  → syntax safety gate (py_compile + revert)
  → post-test
  → per-run verifier (5 evidence claims)
  → outcome: FIXED if all pass, FAILED otherwise
```

## Verifier Layers

| Layer | Status | What it checks |
|-------|--------|----------------|
| **Per-run bridge verifier** | **ENFORCED** | 5 evidence claims; FALSE → outcome downgraded |
| **Measurement verifier** | **ENFORCED** | 8 checks across runs + filesystem; blocks on mismatch |
| Evidence Exposure Gate | WARNING_ONLY | Auto-scan on verdict-only responses |

## Safe Claims

- ✅ Bridge fixes dict-comprehension → filtered-loop patterns (5/5)
- ✅ Bridge fixes return → re-entrancy guard patterns (3/5)
- ✅ Unsupported patterns are blocked before LLM call
- ✅ Every fix is verified by 2 evidence layers

## Forbidden Claims

- ❌ "Bridge fixes bugs" — only 2 corpus patterns work
- ❌ "Bridge generalizes" — all measurements from same corpus
- ❌ "Template system" — only 2 templates, hardcoded by test name
- ❌ "Bridge is production-ready for arbitrary single-file fixes" — only structural replacements

## Tags

| Tag | Hash | Content |
|-----|------|---------|
| `REPAIR_BRIDGE_BASELINE_V1` | `d148d47ee` | Initial bridge + verifier |
| `REPAIR_BRIDGE_DIFF_AWARE_V2` | `a7f4b3851` | Diff-aware templates, path fix, crash guards |
| `REPAIR_BRIDGE_PRODUCTION_SCOPE_V1` | `3b22d0331` | Production scope + usage gate (current) |

## Rollback

```bash
git checkout REPAIR_BRIDGE_PRODUCTION_SCOPE_V1
python3 -m pytest tests/agent/test_repair_bridge.py -q --tb=short
python3 -m agent.repair_bridge BUG-07
git checkout main
```

## Test Suite

```bash
python3 -m pytest tests/agent/test_repair_bridge.py -v --tb=short
# Expected: 93 passed
```
