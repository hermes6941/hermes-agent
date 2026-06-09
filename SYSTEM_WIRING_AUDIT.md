# SYSTEM WIRING AUDIT — 2026-06-09

## Classification Key
- **WIRED**: imported, called, and active in production path
- **PARTIALLY_WIRED**: exists but only some call sites connected
- **UNUSED**: exists on disk or as skill but zero production call sites
- **PHANTOM**: referenced in codegraph or docs but file does NOT exist
- **BROKEN**: config-driven feature with no implementation (config-to-code gap)

---

## Feature Inventory

| Feature | Status | Files | Call Sites | Notes |
|---------|--------|-------|------------|-------|
| Manus AI | **UNUSED** | `/home/hermes/manus-bridge.py` (3K), skill at `autonomous-ai-agents/manus-ai/` | 0 in Hermes agent | CLI wrapper at `/usr/local/bin/manus` is a **broken symlink** → `/home/hermes/manus.sh` (missing). No tool registration, no subprocess calls, no config wiring. Standalone only. |
| Deep Web Search | **PHANTOM** | — | 0 | Zero references anywhere in codebase, config, or skills. Does not exist. |
| hypothesis_engine.py | **UNUSED** | `agent/hypothesis_engine.py` (636L, uncommitted) | 0 | Only stdlib imports. Zero production call sites. Hardcodes `agent/coordinator.py` as patch target (PHANTOM). |
| patch_synthesis.py | **UNUSED** | `agent/patch_synthesis.py` (608L, uncommitted) | 0 | Only stdlib imports. Zero production call sites. Hardcodes `agent/coordinator.py` as patch target (PHANTOM). |
| Oracle Gate | **PHANTOM** | — | 0 | Zero references in .py files, config, or docs. Only match: SSRF oracle comment in `tools/browser_tool.py:1003` (unrelated). |
| Patch Materialization | **PHANTOM** | — | 0 | Zero references anywhere in codebase. |
| Repair Pipeline (RepairLoop/RepairMemory) | **PHANTOM** | Codegraph reports `agent/repair_loop.py`, `agent/repair_memory.py` | 0 in production | Files do NOT exist on disk or in git HEAD. Only referenced in now-gitignored phase scripts (`run_phase89_canary.py`, `phase96g_verify.py`). |
| Coordinator | **BROKEN** | Config at `~/.hermes/config.yaml:480` | 0 | `coordinator.enabled: true` with `planner_model: deepseek-v4-pro` but **`agent/coordinator.py` does NOT exist** on disk or in HEAD. Classic config-to-code wiring gap. |
| hypothesis_engine targets coordinator.py | **BROKEN dependency** | `agent/hypothesis_engine.py` lines 59-158, 404-427 | — | 10+ references to `agent/coordinator.py` functions that don't exist. Also references `_coordinator_active` attribute on executor. |
| patch_synthesis targets coordinator.py | **BROKEN dependency** | `agent/patch_synthesis.py` lines 91-252 | — | 5 patch templates hardcode `agent/coordinator.py` as source file. |

## Detailed Findings

### 1. Manus AI — UNUSED

```
Skill:         autonomous-ai-agents/manus-ai/       ✅ exists
Bridge script: /home/hermes/manus-bridge.py (3.0K)  ✅ exists (May 21)
CLI wrapper:   /usr/local/bin/manus → manus.sh      ❌ BROKEN SYMLINK (target missing)
Tool registry: tools/manus*.py                       ❌ no such file
Config:        ~/.hermes/config.yaml                 ❌ no manus section
Imports:       grep -r 'manus' *.py                  ❌ zero matches
Subprocess:    grep -r 'manus' tools/ agent/         ❌ zero matches
```

The Manus integration is **manually usable** (bridge script at known path) but **completely disconnected from the Hermes agent runtime**. No tool, no automatic invocation, no config. The CLI wrapper is broken.

### 2. hypothesis_engine.py — UNUSED

- 636 lines, self-contained, stdlib only
- Implements Hypothesis dataclass, known fix patterns, scoring, patch generation
- **No entry point** — no `if __name__ == "__main__"`, no exported function called by production code
- All 10 hypothesis instances target `agent/coordinator.py` which does not exist
- References `_coordinator_active`, `executor.chat()`, `_execute_direct`, `_execute_with_plan` — all of which are functions that would exist in a coordinator module that doesn't exist

### 3. patch_synthesis.py — UNUSED

- 608 lines, self-contained, stdlib only
- Implements VariantPatch, 5 variant types (A-E), oracle validation, scoring
- **No entry point** — no `__main__`, no exported function called by production code
- All 5 patch variants diff against `agent/coordinator.py` which does not exist

### 4. Coordinator — BROKEN (Config-to-Code Gap)

```yaml
# ~/.hermes/config.yaml:480-488
coordinator:
  enabled: true                    # Feature is ON in config
  planner_model: deepseek-v4-pro
  planner_provider: deepseek
  max_per_session: 50
  min_interval_seconds: 30
  min_complexity: 3
  planner_timeout_seconds: 120
```

But:
- `agent/coordinator.py` — ❌ does not exist on disk
- `agent/coordinator.py` — ❌ does not exist in git HEAD
- `_coordinator_config` — ❌ zero references in production code (no code reads this config)
- `Coordinator` class — ❌ cannot import it

**Impact**: coordinator costs $0.0007/turn for Pro intelligence on every task... is configured to be enabled... but does nothing because `agent/coordinator.py` never existed.

### 5. Repair Pipeline — PHANTOM

Codegraph index claims `agent/repair_loop.py` and `agent/repair_memory.py` exist with RepairLoop class and RepairMemory class. They do NOT. The only references to "repair_loop" in the repo are now-gitignored phase scripts in the `benchmark/` and root artifact directories.

**Impact**: The HERMES_REPO_MAP.md correctly flags these as phantom. No action needed.

---

## Top 10 Wiring Gaps by ROI

| Rank | Gap | Impact | Fix Effort | ROI |
|------|-----|--------|------------|-----|
| 1 | **Coordinator** — configured, enabled, never built | $0.0007/turn Pro intelligence running zero | ✅ **FIXED** — disabled in config with comment | DONE |
| 2 | **hypothesis_engine.py** — 636 lines, no call site | 100% dead code | Wire into agent pipeline or delete | MEDIUM — depends on phase plan |
| 3 | **patch_synthesis.py** — 608 lines, no call site | 100% dead code | Wire into agent pipeline or delete | MEDIUM — depends on phase plan |
| 4 | **Manus CLI wrapper** — broken symlink | Manual Manus use broken | `ln -sf manus-bridge.py manus.sh` or rewrite | LOW — only affects manual CLI |
| 5 | **Manus tool integration** | No automated Manus access from agent | Add tool + config wiring | LOW — Manus is standalone |
| 6 | **Deep Web Search** — mentioned as feature, no code | Not a real feature | Remove from feature docs or build | LOW — doesn't exist yet |
| 7 | **Oracle Gate** — no code anywhere | Repair pipeline incomplete | Build when repair pipeline is built | FUTURE — blocked on phantom parent |
| 8 | **Patch Materialization** — no code anywhere | Repair pipeline incomplete | Build when repair pipeline is built | FUTURE — blocked on phantom parent |
| 9 | **Repair Pipeline** — phantom codegraph entries | Misleading index | Rebuild codegraph index | LOW — repo map already flags this |
| 10 | **Phase scripts in .gitignore** (already done) | Clean state | ✅ Already fixed | — |

---

## Summary

| Metric | Count |
|--------|-------|
| WIRED | 0 |
| PARTIALLY_WIRED | 0 |
| UNUSED | 3 |
| PHANTOM | 5 |
| BROKEN | 2 (hypothesis/patch_synthesis target phantom) | 1 fixed (coordinator config disabled) |

**Safest next action**: coordinator config-to-code gap is fixed. Next: wire hypothesis_engine.py and patch_synthesis.py into pipeline or decide to keep/delete.
