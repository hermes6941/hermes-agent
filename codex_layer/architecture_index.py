"""Architecture Index — static known-path map for Mini-Codex control-plane work.

When a task mentions a known control-plane file or subsystem, the index
returns the exact file path(s) so broad discovery (find/grep/ls) is not needed.

If index hits, broad search is forbidden.
If index misses, limited search is allowed (logged in report).
"""

from __future__ import annotations

import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)


# ── Index entries ─────────────────────────────────────────────────────────
# Format: (keyword_pattern, [file_paths], [key_functions])

IndexEntry = tuple[str, list[str], list[str]]

ARCHITECTURE_INDEX: list[IndexEntry] = [
    # Report validator
    ("report_validator", ["codex_layer/report_validator.py"],
     ["validate_report", "format_response_for_delivery", "enforce_response_format"]),
    ("report_gate", ["codex_layer/report_validator.py"],
     ["validate_report", "format_response_for_delivery", "enforce_response_format"]),
    ("format_response_for_delivery", ["codex_layer/report_validator.py"],
     ["format_response_for_delivery"]),

    # Stale state verifier
    ("stale_state_verifier", ["codex_layer/stale_state_verifier.py"],
     ["check_stale_state", "downgrade_stale_claims"]),
    ("stale_state", ["codex_layer/stale_state_verifier.py"],
     ["check_stale_state"]),

    # Codex reviewer
    ("codex_reviewer", ["codex_layer/codex_reviewer.py"],
     ["run_codex_review", "_run_review_via_preshim", "_run_review_via_direct"]),
    ("preshim", ["codex_layer/codex_reviewer.py"],
     ["_run_review_via_preshim", "detect_preshim"]),

    # Codex default planner gate
    ("codex_default_planner_gate", ["codex_layer/codex_default_planner_gate.py"],
     ["run_default_planner_gate", "is_high_risk_file", "build_flash_obedience_contract"]),
    ("default_planner", ["codex_layer/codex_default_planner_gate.py"],
     ["run_default_planner_gate"]),
    ("planner_gate", ["codex_layer/codex_default_planner_gate.py"],
     ["run_default_planner_gate"]),

    # Execution economy governor
    ("execution_economy", ["codex_layer/execution_economy_governor.py"],
     ["check_investigation_budget", "check_thrash_detection", "format_economy_section"]),
    ("economy_governor", ["codex_layer/execution_economy_governor.py"],
     ["check_investigation_budget"]),

    # Architecture index
    ("architecture_index", ["codex_layer/architecture_index.py"],
     ["resolve_task_paths", "log_index_lookup"]),

    # Conversation loop
    ("conversation_loop", ["agent/conversation_loop.py"],
     ["run_conversation", "reset_codex_gate_state"]),
    ("reset_codex_gate_state", ["codex_layer/codex_default_planner_gate.py"],
     ["reset_codex_gate_state"]),

    # Model tools
    ("model_tools", ["model_tools.py"],
     ["handle_function_call"]),
    ("handle_function_call", ["model_tools.py"],
     ["handle_function_call"]),

    # Gateway
    ("gateway_main", ["gateway/run.py"],
     ["main", "background_task", "stream_callback"]),
    ("gateway/run", ["gateway/run.py"],
     ["main"]),

    # Stream consumer
    ("stream_consumer", ["gateway/stream_consumer.py"],
     ["_send_or_edit", "_try_fresh_final", "GatewayStreamConsumer", "finish"]),
    ("stream_consumer.py", ["gateway/stream_consumer.py"],
     ["_send_or_edit"]),

    # Cron scheduler
    ("cron_scheduler", ["cron/scheduler.py"],
     ["run_job", "tick", "_deliver_result", "_process_job"]),
    ("cron/scheduler", ["cron/scheduler.py"],
     ["run_job", "tick"]),
    ("cron", ["cron/scheduler.py"],
     ["run_job", "tick", "_deliver_result"]),
    ("scheduler.py", ["cron/scheduler.py"],
     ["_deliver_result"]),

    # Batch runner
    ("batch_runner", ["batch_runner.py"],
     ["_process_single_prompt"]),

    # Runtime contract
    ("runtime_contract", ["codex_layer/runtime_contract.py"],
     ["authorize_asset", "_check_scope_mode"]),

    # Write guard
    ("write_guard", ["codex_layer/write_guard.py"],
     ["classify_destination"]),

    # Patch readiness gate
    ("patch_readiness_gate", ["codex_layer/patch_readiness_gate.py"],
     ["verify_patch_readiness"]),

    # Finality preflight
    ("finality_preflight", ["codex_layer/finality_preflight.py"],
     ["check_finality"]),

    # CLI
    ("cli.py", ["cli.py"],
     ["main"]),
]


# ── Resolve ────────────────────────────────────────────────────────────────


def resolve_task_paths(task_description: str) -> list[str]:
    """Resolve a task description to known file paths.
    
    Returns list of absolute file paths.
    Empty list means index miss — limited search is allowed.
    """
    resolved: list[str] = []
    task_lower = task_description.lower()

    for keyword, file_paths, _ in ARCHITECTURE_INDEX:
        # Normalize: keyword may have underscores but task may have spaces
        _kw = keyword.lower()
        _task_normalized = task_lower.replace(" ", "_")
        if _kw in task_lower or _kw in _task_normalized:
            for fp in file_paths:
                abs_path = f"/home/hermes/.hermes/hermes-agent/{fp}"
                if abs_path not in resolved:
                    resolved.append(abs_path)

    return resolved


def resolve_task_functions(task_description: str) -> list[str]:
    """Resolve a task description to known function names."""
    functions: list[str] = []
    task_lower = task_description.lower()

    for keyword, _, funcs in ARCHITECTURE_INDEX:
        _kw = keyword.lower()
        _task_normalized = task_lower.replace(" ", "_")
        if _kw in task_lower or _kw in _task_normalized:
            for fn in funcs:
                if fn not in functions:
                    functions.append(fn)

    return functions


def index_hits(task_description: str) -> list[tuple[str, list[str]]]:
    """Get index hits as (keyword, [files]) tuples for reporting."""
    hits: list[tuple[str, list[str]]] = []
    task_lower = task_description.lower()

    for keyword, file_paths, _ in ARCHITECTURE_INDEX:
        # Normalize: keyword may have underscores but task may have spaces
        _kw = keyword.lower()
        _task_normalized = task_lower.replace(" ", "_")
        if _kw in task_lower or _kw in _task_normalized:
            hits.append((keyword, file_paths))

    return hits


def log_index_lookup(task_description: str) -> dict:
    """Perform an index lookup and return structured result.
    
    Returns dict with:
        - hit: bool
        - files: list of paths
        - functions: list of function names
        - matches: list of (keyword, [files]) tuples
    """
    files = resolve_task_paths(task_description)
    functions = resolve_task_functions(task_description)
    matches = index_hits(task_description)

    result = {
        "hit": len(files) > 0,
        "files": files,
        "functions": functions,
        "keyword_matches": [k for k, _ in matches],
    }

    if result["hit"]:
        logger.info(
            "Architecture index HIT for '%s': %d files, %d functions, %d keyword matches",
            task_description[:80], len(files), len(functions), len(matches),
        )
    else:
        logger.info(
            "Architecture index MISS for '%s': limited search allowed",
            task_description[:80],
        )

    return result
