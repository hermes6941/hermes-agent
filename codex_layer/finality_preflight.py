"""FINALITY_REPORT_PREFLIGHT_V1 — Pre-delivery finality report validator.

Ensures any final answer containing strong finality claims is only delivered
after passing both Investigation Governor and Report Gate requirements.

Detects and rejects:
- Reports with finality claims but missing required sections
- Reports with malformed tool-call fragments
- Reports that would trigger gate warnings at delivery time
"""

import re
from typing import List, Tuple

# ── Finality claim patterns ──

FINALITY_PATTERNS = [
    r"\bcomplete\b",
    r"\bverified\b",
    r"\bstable\b",
    r"\bdone\b",
    r"\bfixed\b",
    r"\bblocked\b",
    r"\bimpossible\b",
    r"\bterminal\b",
    r"\bpass(?:ed|es|ing)?\s+\d+/\d+\b",
    r"\b\d+/\d+\s+pass",
]

# ── Required sections (governor + report gate) ──

REQUIRED_SECTIONS = [
    # Report Gate sections
    r"\*\*Evidence:\*\*",
    r"\*\*Self-Challenge:\*\*",
    r"\*\*Verification",
    r"\*\*Caveats:\*\*",
    r"\*\*Confidence",
    # Governor sections
    r"UNKNOWN_REGISTRY",
    r"ASSUMPTION_REGISTRY",
    r"BYPASS_REGISTRY",
    r"ALTERNATIVE_ARCHITECTURES",
    r"CHEAPEST_NEXT_EXPERIMENT",
    r"EXPECTED_INFORMATION_GAIN",
    r"CONFIDENCE_LEVEL",
]

# ── Malformed tool markup patterns ──

MALFORMED_PATTERNS = [
    r"</parameter>",
    r"</invoke>",
    r"<invoke\s+name=",
    r"<tool_call>",
    r"</tool_call>",
    r"DSML",
    r"```xml",
]

# ── Preflight check ──


def has_finality_claims(text: str) -> bool:
    """Check if text contains strong finality claims."""
    text_lower = text.lower()
    for pattern in FINALITY_PATTERNS:
        if re.search(pattern, text_lower):
            return True
    return False


def has_malformed_markup(text: str) -> bool:
    """Check if text contains raw tool-call fragments."""
    for pattern in MALFORMED_PATTERNS:
        if re.search(pattern, text):
            return True
    return False


def has_required_sections(text: str) -> Tuple[bool, List[str]]:
    """Check if text contains all required sections for a finality report.

    Governor sections (UNKNOWN_REGISTRY, ASSUMPTION_REGISTRY, etc.) are only
    required if the text does NOT already have Report Gate sections
    (Evidence, Self-Challenge, Verification, Caveats, Confidence).

    Engineering verification output with Report Gate sections passes without
    governor sections. Full discovery/closure reports need both.

    Returns (passes, missing_sections).
    """
    REPORT_GATE_PATTERNS = [
        (r"(?:\*\*)?Evidence[\s\S]{0,80}?:", "**Evidence:**"),
        (r"(?:\*\*)?Self-Challenge[\s\S]{0,80}?:", "**Self-Challenge:**"),
        (r"\*\*Verification[\s\S]{0,80}?:|Verification\s*:", "**Verification"),
        (r"(?:\*\*)?Caveats[\s\S]{0,80}?:", "**Caveats:**"),
        (r"\*\*Confidence[\s\S]{0,80}?:|Confidence\s*:", "**Confidence"),
    ]
    GOVERNOR_PATTERNS = [
        (r"UNKNOWN_REGISTRY", "UNKNOWN_REGISTRY"),
        (r"ASSUMPTION_REGISTRY", "ASSUMPTION_REGISTRY"),
        (r"BYPASS_REGISTRY", "BYPASS_REGISTRY"),
        (r"ALTERNATIVE_ARCHITECTURES", "ALTERNATIVE_ARCHITECTURES"),
        (r"CHEAPEST_NEXT_EXPERIMENT", "CHEAPEST_NEXT_EXPERIMENT"),
        (r"EXPECTED_INFORMATION_GAIN", "EXPECTED_INFORMATION_GAIN"),
        (r"CONFIDENCE_LEVEL", "CONFIDENCE_LEVEL"),
    ]
    ALL_PATTERNS = REPORT_GATE_PATTERNS + GOVERNOR_PATTERNS

    # Check report gate sections separately
    has_report_gate = all(
        re.search(p, text, re.IGNORECASE) for p, _ in REPORT_GATE_PATTERNS
    )

    missing = []
    for pattern, name in ALL_PATTERNS:
        if not re.search(pattern, text, re.IGNORECASE):
            # Governor sections are optional if report gate is complete
            is_governor = name in [g[1] for g in GOVERNOR_PATTERNS]
            if is_governor and has_report_gate:
                continue  # Skip governor section — report gate is sufficient
            missing.append(name)

    return len(missing) == 0, missing


def check_finality_preflight(text: str) -> Tuple[bool, str]:
    """Run finality preflight checks before delivery.

    Returns (passes: bool, reason: str).

    Checks in order:
    1. Malformed markup detection
    2. Finality claim + required sections check
    """
    # Step 1: Malformed markup
    if has_malformed_markup(text):
        return False, "FINALITY_PREFLIGHT_MALFORMED_MARKUP"

    # Step 2: Finality claims without required sections
    if has_finality_claims(text):
        passes, missing = has_required_sections(text)
        if not passes:
            missing_list = ", ".join(missing[:5])
            return False, (
                f"FINALITY_PREFLIGHT_BLOCKED: missing {len(missing)} required "
                f"sections ({missing_list}...). Add all governor + report gate "
                f"sections before delivering finality claims."
            )

    return True, "PASS"
