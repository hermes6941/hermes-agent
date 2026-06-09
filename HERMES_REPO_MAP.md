# HERMES REPO MAP — Local Fork

Generated: 2026-06-09
Purpose: Permanent nav map for future sessions. No search waste.

---

## Entry Points

| File | Role |
|------|------|
| `run_agent.py` | AIAgent class — core conversation loop (~12K LOC) |
| `cli.py` | HermesCLI — interactive CLI (~619K) |
| `batch_runner.py` | Parallel batch processing |
| `model_tools.py` | Tool orchestration, `discover_builtin_tools()`, `handle_function_call()` |
| `hermes_state.py` | SessionDB — SQLite session store (FTS5 search) |

## Agent Loop Files

| File | Lines | Role |
|------|-------|------|
| `agent/conversation_loop.py` | 234K | Primary agent loop (sync) |
| `agent/context_compressor.py` | 101K | Context window management |
| `agent/background_review.py` | 31K | Async review forking |
| `agent/context_references.py` | 17K | Context file loading |
| `agent/conversation_compression.py` | 38K | Token budget enforcement |

## Tool Files

| File | Role |
|------|------|
| `tools/registry.py` | Auto-discovers tools via `registry.register()` |
| `tools/delegate_tool.py` | Subagent spawning |
| `tools/patch_parser.py` | Patch parsing utilities |
| `tools/cronjob_tools.py` | Cron job management |
| `tools/approval.py` | Approval gate |
| `tools/checkpoint_manager.py` | Session checkpoints |

## Patch / Repair Files (ALL EXIST)

| File | Lines | Status |
|------|-------|--------|
| `agent/hypothesis_engine.py` | 636 | **Uncommitted** — Phase 101A. Root cause hypothesis engine |
| `agent/patch_synthesis.py` | 608 | **Uncommitted** — Phase 101B. Patch candidate translation |
| `tools/patch_parser.py` | committed | Patch syntax parsing |
| `tests/run_agent/test_streaming_tool_call_repair.py` | committed | Tool call repair tests |
| `tests/run_agent/test_repair_tool_call_name.py` | committed | |
| `tests/run_agent/test_repair_tool_call_arguments.py` | committed | |
| `tests/run_agent/test_message_sequence_repair.py` | committed | |

## Files Confirmed PHANTOM (codegraph stale — do NOT trust)

These files do NOT exist on disk or in git HEAD. Codegraph index is stale:

- `agent/repair_loop.py` — does not exist
- `agent/repair_memory.py` — does not exist
- `agent/coordinator*.py` — no coordinator module exists
- `agent/cross_file_reasoner.py` — does not exist
- `agent/oracle_gate*.py` — no oracle gate module exists
- `agent/patch_applier*.py` — no patch applier committed

**Rule:** Always verify file existence with `ls -la <path>` before trusting codegraph output.

## Benchmark / Artifact Paths (ALL .gitignored as of Jun 9 2026)

| Path | Type |
|------|------|
| `benchmark/` | Directory — trial outputs |
| `phase*/` | Phase output directories |
| `benchmark_*` | Root-level benchmark report files |
| `corpus_*` | Corpus stats |
| `artifacts/` `audit/` `design/` `eval_reports/` `reports/` | Dev scratch dirs |
| `sandbox/` `sandbox_canary/` `tinker-atropos/` | Scratch dirs |
| `BUG-02/` `repair_trial_fixture_69_2/` | Bug analysis dirs |
| `environments/benchmarks/evals/` | Pre-existing gitignore entry |

## Status Docs (NOT commited, NOT gitignored)

- `PROJECT_STATUS.md`
- `FINAL_102D_FREEZE.md`
- `FINAL_AUDIT.md` (may not exist yet)
- `MINI_CODEX_STATUS.md` (may not exist yet)
- `CANARY_RESULT.md`
- `GO_NO_GO.md`
- `TASK_LOG.md`

## Hard Rules

- **Local fork only** — do not merge/rebase upstream
- **Do not touch Cortex** — separate subsystem
- **Do not touch Rootlyze** — separate subsystem
- **Verify file existence** with terminal before acting on codegraph output — phantom entries are common
- **Active provider:** deepseek via LiteLLM (provider_registry.yaml)
