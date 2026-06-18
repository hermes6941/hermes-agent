"""Investigation Governor V1 — prevents investigation waste.

Three rules:
1. Diminishing Returns Gate: consecutive zero-gain reads → builder mode
2. Closest Layer Rule: prefer in-process over subprocess
3. File Relevance Gate: only read files on root-cause trace path
"""

import json, logging, os, re, time
from typing import Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)
_HERMES_HOME = os.environ.get("HERMES_HOME") or os.path.expanduser("~/.hermes")
_LOG_PATH = os.path.join(_HERMES_HOME, "logs", "investigation_governor.jsonl")

DISCOVERY_TOOLS = frozenset({"search_files", "read_file"})
BUILDER_TOOLS = frozenset({"patch", "write_file", "terminal", "delegate_task",
    "execute_code", "process", "browser_navigate"})
BYPASS_TOOLS = frozenset({"todo", "memory", "skill_view", "skill_manage", "skills_list",
    "session_search", "clarify", "send_message", "cronjob",
    "image_generate", "text_to_speech",
    "browser_click", "browser_type", "browser_snapshot",
    "browser_scroll", "browser_back", "browser_console",
    "browser_get_images", "browser_press",
    "mcp_codegraph_codegraph_search", "mcp_codegraph_codegraph_context",
    "mcp_codegraph_codegraph_explore", "mcp_codegraph_codegraph_files",
    "mcp_codegraph_codegraph_callees", "mcp_codegraph_codegraph_callers",
    "mcp_codegraph_codegraph_impact", "mcp_codegraph_codegraph_node",
    "mcp_codegraph_codegraph_status",
    "mcp_postgres_list_resources", "mcp_postgres_query",
    "mcp_postgres_read_resource",
})

_seen_files: Set[str] = set()
_seen_identifiers: Set[str] = set()
_consecutive_no_gain_reads: int = 0
_builder_mode: bool = False
_builder_mode_triggered: bool = False
_root_cause_identifiers: Set[str] = set()
_top_repeated_files: Dict[str, int] = {}

_metrics = {
    "tool_calls_before_patch": 0, "first_patch_made": False,
    "prevented_searches": 0, "prevented_reads": 0,
    "governor_activations": 0, "closest_layer_warnings": 0,
    "relevance_blocked": 0, "override_count": 0,
    "investigation_start": 0.0, "first_patch_time": None,
}

_IDENTIFIER_PATTERNS = [
    (re.compile(r"[\\w./\\\\-]+\.py(?::\\d+)?"), "path"),
    (re.compile(r"(?:def|class) (\\w+)"), "symbol"),
    (re.compile(r"line (\\d+)"), "line"),
    (re.compile(r"\\b(\\w+\.py)\\b"), "filename"),
]


def _extract_identifiers(text: str) -> Set[str]:
    ids = set()
    for pattern, kind in _IDENTIFIER_PATTERNS:
        for match in pattern.finditer(text):
            val = match.group(1) if match.lastindex else match.group(0)
            ids.add(f"{kind}:{val.lower()}")
    for word in re.findall(r"\\b([a-z_][a-z0-9_]{2,39})\\b", text.lower()):
        ids.add(f"name:{word}")
    return ids


def _log_event(event_type: str, details: dict):
    try:
        os.makedirs(os.path.dirname(_LOG_PATH), exist_ok=True)
        entry = {"timestamp": time.time(), "event": event_type,
                 "session_start": _metrics.get("investigation_start", 0), **details}
        with open(_LOG_PATH, "a") as f:
            f.write(json.dumps(entry, default=str) + "\\n")
    except Exception:
        logger.debug("Governor log write failed")


def reset():
    _seen_files.clear(); _seen_identifiers.clear()
    _root_cause_identifiers.clear(); _top_repeated_files.clear()
    global _consecutive_no_gain_reads, _builder_mode, _builder_mode_triggered
    _consecutive_no_gain_reads = 0; _builder_mode = False; _builder_mode_triggered = False
    _metrics.update({"tool_calls_before_patch": 0, "first_patch_made": False,
        "prevented_searches": 0, "prevented_reads": 0, "governor_activations": 0,
        "closest_layer_warnings": 0, "relevance_blocked": 0, "override_count": 0,
        "first_patch_time": None})
    _metrics["investigation_start"] = time.monotonic()
    _log_event("reset", {"reason": "new investigation"})


def register_root_cause(identifiers: List[str]):
    for id_ in identifiers:
        i = id_.strip().lower()
        if i:
            _root_cause_identifiers.add(i)
            _seen_identifiers.add(i)


def is_builder_mode() -> bool:
    return _builder_mode


def override_builder_mode():
    global _builder_mode, _consecutive_no_gain_reads
    _builder_mode = False; _consecutive_no_gain_reads = 0
    _metrics["override_count"] += 1
    _log_event("override", {"reason": "user requested continuation"})
    logger.info("Governor override \u2014 returning to investigation mode")


def record_discovery(tool_name: str, output: str = "", file_path: str = ""):
    global _consecutive_no_gain_reads
    if tool_name not in DISCOVERY_TOOLS:
        return
    had_new = False
    if file_path:
        norm = file_path.lower().replace("\\\\", "/")
        if norm not in _seen_files:
            _seen_files.add(norm); had_new = True
    if output:
        ids = _extract_identifiers(output)
        for i in ids:
            if i not in _seen_identifiers:
                _seen_identifiers.add(i); had_new = True
    if file_path:
        norm = file_path.lower().replace("\\\\", "/")
        _top_repeated_files[norm] = _top_repeated_files.get(norm, 0) + 1
    if had_new:
        _consecutive_no_gain_reads = 0
    else:
        _consecutive_no_gain_reads += 1
    if _consecutive_no_gain_reads >= 2 and not _builder_mode:
        _enter_builder_mode()


def _enter_builder_mode():
    global _builder_mode, _builder_mode_triggered
    _builder_mode = True; _builder_mode_triggered = True
    _metrics["governor_activations"] += 1
    _log_event("activation", {
        "reason": f"{_consecutive_no_gain_reads} consecutive zero-gain reads",
        "files_seen": len(_seen_files), "identifiers": len(_seen_identifiers),
        "tool_calls_before_patch": _metrics["tool_calls_before_patch"],
    })
    logger.info("Governor: builder mode activated after %d zero-gain reads",
                _consecutive_no_gain_reads)


def check_tool_allowed(tool_name: str, **kwargs) -> Tuple[bool, str]:
    # - Discovery Budget Governor V1: pre-search checks -
    if tool_name in ("search_files", "read_file", "terminal"):
        try:
            from codex_layer.discovery_budget_governor import record, check, is_invalid_pattern
            if tool_name == "search_files":
                _pat = kwargs.get("pattern", "")
                _inv, _msg = is_invalid_pattern(_pat)
                if _inv: return False, _msg
                _ok, _msg = record(_pat, kwargs.get("target","content"),
                    kwargs.get("path","."), kwargs.get("file_glob",None))
                if not _ok: return False, _msg
            elif tool_name == "read_file":
                _w, _r = check()
                if not _w: return False, _r
        except ImportError:
            pass

        # ── Architecture Index check (broad search prevention) ──
        if tool_name == "search_files":
            try:
                from codex_layer.architecture_index import log_index_lookup
                _pat = kwargs.get("pattern", "")
                _idx = log_index_lookup(str(_pat)[:80])
                if _idx.get("hit") and _idx.get("files"):
                    return False, (
                        f"BROAD_SEARCH_BLOCKED: Architecture index HIT for "
                        f"'{str(_pat)[:40]}' — use explicit paths "
                        f"{_idx['files'][:2]} instead of broad file search"
                    )
            except ImportError:
                pass

        # ── Execution Economy Governor check ──
        # Hard budget enforcement per task.  Stops discovery when
        # budget limits are exceeded (tool calls, wall time, repeats).
        try:
            from codex_layer.execution_economy_governor import (
                check_investigation_budget, check_thrash_detection
            )
            _eco_ok, _eco_msg = check_investigation_budget()
            if not _eco_ok:
                return False, _eco_msg
            _thrash_ok, _thrash_msg = check_thrash_detection()
            if not _thrash_ok:
                return False, _thrash_msg
        except ImportError:
            pass  # Economy governor not available

    # ── Economy governor recording ──
    if tool_name in ("search_files", "read_file", "terminal"):
        try:
            from codex_layer.execution_economy_governor import get_ledger
            _lg = get_ledger()
            if _lg:
                _lg.total_tool_calls += 1
                if tool_name == "search_files":
                    _lg.investigation_tool_calls += 1
                elif tool_name == "read_file":
                    _lg.record_read(kwargs.get("path", "unknown"))
                elif tool_name == "terminal":
                    _lg.investigation_tool_calls += 1
        except ImportError:
            pass

    if tool_name not in BYPASS_TOOLS and not _metrics["first_patch_made"]:
        _metrics["tool_calls_before_patch"] += 1
    if tool_name == "patch" and not _metrics["first_patch_made"]:
        _metrics["first_patch_made"] = True
        _metrics["first_patch_time"] = time.monotonic()
        _log_event("first_patch", {"tool_calls_before_patch": _metrics["tool_calls_before_patch"]})
    
    if tool_name == "terminal":
        cmd = kwargs.get("command", "")
        if ("python3 -c " in cmd or "python -c " in cmd) and (
            "process_registry" in cmd or "from tools." in cmd
            or "from agent." in cmd or "from codex_layer" in cmd
        ):
            _metrics["closest_layer_warnings"] += 1
            return (True, "[GOVERNOR] Closest Layer Rule: prefer execute_code() for in-process inspection.")
    
    if not _builder_mode:
        return (True, "")
    
    if tool_name in DISCOVERY_TOOLS:
        _metrics["prevented_searches" if tool_name == "search_files" else "prevented_reads"] += 1
        if tool_name == "read_file":
            path = kwargs.get("path", "")
            if not _is_on_root_cause_path(path):
                _metrics["relevance_blocked"] += 1
                _log_event("blocked", {"tool": tool_name, "reason": "file_relevance_gate", "path": path})
                from agent.builder_transition import build_transition_message
                return (False, build_transition_message(tool_name, len(_seen_files),
                    len(_seen_identifiers), sorted(list(_seen_identifiers))[:6],
                    _metrics["tool_calls_before_patch"], _metrics["prevented_searches"],
                    _metrics["prevented_reads"], 1,
                    time.monotonic() - _metrics["investigation_start"],
                    reason="file_relevance_gate"))
            _metrics["prevented_reads"] -= 1
            return (True, "[GOVERNOR] File allowed through relevance gate.")
        
        _log_event("blocked", {"tool": tool_name, "reason": "builder_mode_general"})
        from agent.builder_transition import build_transition_message
        return (False, build_transition_message(tool_name, len(_seen_files),
            len(_seen_identifiers), sorted(list(_seen_identifiers))[:6],
            _metrics["tool_calls_before_patch"], _metrics["prevented_searches"],
            _metrics["prevented_reads"], 1,
            time.monotonic() - _metrics["investigation_start"],
            reason="builder_mode_general"))
    
    return (True, "")


def _is_on_root_cause_path(file_path: str) -> bool:
    if not file_path:
        return True
    norm = file_path.lower().replace("\\\\", "/")
    for rc_id in _root_cause_identifiers:
        if rc_id in norm:
            return True
    return False


def generate_report() -> str:
    elapsed = time.monotonic() - _metrics.get("investigation_start", time.monotonic())
    lines = [
        "## Investigation Governor Report",
        f"Elapsed: {elapsed:.0f}s",
        f"Files seen: {len(_seen_files)}",
        f"Identifiers: {len(_seen_identifiers)}",
        f"Builder mode: {_builder_mode}",
        f"Tool calls before patch: {_metrics['tool_calls_before_patch']}",
        f"Prevented searches: {_metrics['prevented_searches']}",
        f"Prevented reads: {_metrics['prevented_reads']}",
        f"Relevance blocked: {_metrics['relevance_blocked']}",
        f"Overrides: {_metrics['override_count']}",
    ]
    return "\\n".join(lines)