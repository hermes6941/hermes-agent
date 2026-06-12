"""``hermes verify`` subcommand parser.

Wraps agent.verify_patch for CLI discovery.
No LLM calls. Verifies patch safety only.
"""
from __future__ import annotations

from typing import Callable


def build_verify_parser(subparsers, *, cmd_verify: Callable) -> None:
    """Attach the ``verify`` subcommand to ``subparsers``."""
    verify_parser = subparsers.add_parser(
        "verify",
        help="Verify a proposed patch (no LLM calls)",
        description=(
            "Verify a proposed patch without LLM repair.\n"
            "Checks: diff integrity, syntax, target test suite.\n"
            "Does NOT claim the bug existed or semantic correctness beyond tests.\n\n"
            "Local pre-push workflow: hermes verify --commit HEAD --test 'pytest ...'\n"
            "No CI integration required. No LLM calls. Developer-local tool only."
        ),
    )
    verify_parser.add_argument(
        "--commit",
        default="",
        help="Git commit hash to extract diff from",
    )
    verify_parser.add_argument(
        "--patch",
        default="",
        help="Path to patch file (.diff)",
    )
    verify_parser.add_argument(
        "--test",
        required=True,
        help="Test command to run (e.g. 'python3 -m pytest tests/...')",
    )
    verify_parser.add_argument(
        "--parent",
        default="HEAD",
        help="Parent commit for checkout (default: HEAD)",
    )
    verify_parser.set_defaults(func=cmd_verify)
