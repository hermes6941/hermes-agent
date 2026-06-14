"""codex_layer — portable Codex-layer assets.

Standalone, Hermes-independent modules for context-aware code repair.

Extracted from agent/full_context_repair.py using the proven
verify_patch_standalone pattern.

Usage:
    from codex_layer import BugCase, RepairContext, RepairResult
    from codex_layer.context import build_context
    from codex_layer.prompt import build_prompt
    from codex_layer.diff_parser import parse_diff
    from codex_layer.repair import repair
"""
from codex_layer.context import BugCase, RepairContext, build_context, derive_targeted_test
from codex_layer.prompt import build_prompt
from codex_layer.diff_parser import parse_diff
from codex_layer.repair import repair, RepairResult
from codex_layer.architecture import extract_architecture, format_architecture
from codex_layer.workspace_discovery import discover_files

__all__ = [
    "BugCase",
    "RepairContext",
    "RepairResult",
    "build_context",
    "build_prompt",
    "parse_diff",
    "validate_diff_syntax",
    "repair",
    "extract_architecture",
    "format_architecture",
    "discover_files",
]
