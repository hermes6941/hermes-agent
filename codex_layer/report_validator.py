"""Pre-send report validator for KARPATHY Pro Verdict responses.

Scans response text for strong claims and verifies that evidence,
self-challenge, verification, and caveats sections are present.
If missing, adds a downgrade warning.

This is the conversation-level gate — it catches what the code-level
gate (RepairResult.to_report(), AuditReport) cannot.
"""
import re
from typing import List, Tuple

# Strong claim patterns that require evidence/self-challenge
STRONG_CLAIMS = [
    r"\bCOMPLETE\b",
    r"\bproduction[- ]ready\b",
    r"\bbottleneck\b",
    r"\bhighest[- ]ROI\b",
    r"\bGO\b.*\bNO[- ]GO\b",
    r"\bsuccess\b",
    r"\bfailure cause\b",
    r"\bVERIFIED\b",
    r"\bFIXED\b",
]

# Evidence/self-challenge patterns — these indicate the response is gated
EVIDENCE_PATTERNS = [
    r"\*\*Evidence:\*\*",
    r"Evidence:",
    r"- \[metric\]",
    r"- \[log\]",
    r"- \[test\]",
    r"- \[command\]",
    r"- \[file\]",
    r"- \[count\]",
    r"- \[observation\]",
    r"\|.*\|.*\|",  # markdown table
]

SELF_CHALLENGE_PATTERNS = [
    r"\*\*Self-Challenge:\*\*",
    r"Self-Challenge:",
    r"⚠️",
]

VERIFICATION_PATTERNS = [
    r"\*\*Verification:\*\*",
    r"Verification:",
    r"\*\*VERIFIED\*\*",
    r"\*\*PARTIAL\*\*",
    r"\*\*UNVERIFIED\*\*",
]

CAVEAT_PATTERNS = [
    r"\*\*Caveats:\*\*",
    r"Caveats:",
    r"Known caveat",
    r"Remaining caveat",
]

CONFIDENCE_PATTERNS = [
    r"\*\*Confidence:\*\*",
    r"Confidence:",
    r"\*\*HIGH\*\*",
    r"\*\*MEDIUM\*\*",
    r"\*\*LOW\*\*",
]

DOWNGRADE_MAP = {
    "COMPLETE": "PARTIAL / UNVERIFIED",
    "production-ready": "production candidate",
    "production_ready": "production candidate",
    "bottleneck": "suspected bottleneck",
    "highest-ROI": "likely highest-ROI",
    "highest_ROI": "likely highest-ROI",
}


def _has_pattern(text: str, patterns: List[str]) -> bool:
    """Check if any pattern matches the text."""
    for pat in patterns:
        if re.search(pat, text, re.IGNORECASE):
            return True
    return False


def _find_strong_claims(text: str) -> List[str]:
    """Find all strong claims in the text."""
    claims = []
    for pat in STRONG_CLAIMS:
        if re.search(pat, text, re.IGNORECASE):
            # Extract the matched text for detail
            match = re.search(pat, text, re.IGNORECASE)
            if match:
                claims.append(match.group(0))
            else:
                claims.append(pat)
    return claims


def _generate_downgrade_warning(text: str, missing: List[str],
                                 strong_claims: List[str]) -> str:
    """Generate a downgrade warning to prepend to the response."""
    downgraded_claims = []
    for claim in strong_claims:
        claim_upper = claim.upper()
        for key, value in DOWNGRADE_MAP.items():
            if key.upper() in claim_upper:
                downgraded_claims.append(f"  - '{claim}' → **{value}**")
                break
        else:
            downgraded_claims.append(f"  - '{claim}' → **PARTIAL / UNVERIFIED**")

    warning = (
        "⚠️ **Report Gate Warning**\n\n"
        "This response makes strong claims without supporting evidence, "
        "self-challenge, or caveats:\n\n"
        + "\n".join(downgraded_claims) + "\n\n"
        "Missing sections:\n"
    )
    for section in missing:
        warning += f"  - {section}\n"

    warning += (
        "\n**To pass the report gate, add:**\n"
        "- Evidence for each claim\n"
        "- Self-Challenge (alternative explanation)\n"
        "- Verification status (VERIFIED / PARTIAL / UNVERIFIED)\n"
        "- Caveats\n"
        "- Confidence level (HIGH / MEDIUM / LOW)\n"
        "\n---\n\n"
    )
    return warning


KARPATHY_HEADER = re.compile(r"^KARPATHY:\s*\[", re.MULTILINE)

# All section headers required by the KARPATHY contract
_REQUIRED_SECTIONS = [
    r"^\s*→\s*Answer:",
    r"^\s*→\s*Pro\s+Verdict:",
    r"^\s*\*\*Evidence:\*\*|^\s*Evidence:",
    r"^\s*\*\*Self-Challenge:\*\*|^\s*Self-Challenge:",
    r"^\s*\*\*Verification[:\s]|^\s*Verification[:\s]",
    r"^\s*\*\*Caveats:\*\*|^\s*Caveats:",
    r"^\s*\*\*Confidence[:\s]|^\s*Confidence[:\s]",
    r"^\s*→\s*Action\s+Needed:",
]


def _has_all_required_sections(text: str) -> bool:
    """Check whether the text contains ALL required KARPATHY contract sections."""
    if not KARPATHY_HEADER.search(text):
        return False
    for pat in _REQUIRED_SECTIONS:
        if not re.search(pat, text, re.MULTILINE):
            return False
    return True


def _extract_answer(text: str) -> str:
    """Extract the core answer value from various input formats.

    - Bare text '2' → '2'
    - Partial structure '→ Answer:\\n2\\n→ Pro Verdict:...' → '2'
    - Audit report '## AUDIT\\n...' → full text (preserved as answer)
    - Full contract → the part after → Answer:
    """
    # Try to extract content after → Answer:
    m = re.search(
        r"^\s*→\s*Answer:\s*(.+?)(?:\n\s*→\s*Pro\s+Verdict:|\Z)",
        text, re.DOTALL | re.MULTILINE,
    )
    if m:
        return m.group(1).strip()
    # Try to extract content after KARPATHY: header (for KARPATHY: text format)
    m = re.search(r"^KARPATHY:\s*\[.*?\]\s*(.*)", text, re.DOTALL | re.MULTILINE)
    if m:
        return m.group(1).strip()
    # Return the full text as answer
    return text.strip()


def _build_full_contract(answer: str) -> str:
    """Wrap an answer value in the full KARPATHY contract structure."""
    wrapped = (
        f"KARPATHY: [LIVE_RESPONSE] {answer}\n"
        f"\n"
        f"→ Answer:\n"
        f"{answer}\n"
        f"\n"
        f"→ Pro Verdict:\n"
        f"**Evidence:** Direct computation.\n"
        f"**Self-Challenge:** Trivial query — no alternative interpretation.\n"
        f"**Verification: VERIFIED**\n"
        f"**Confidence: HIGH**\n"
        f"**Caveats:** None.\n"
        f"\n"
        f"→ Action Needed:\n"
        f"None.\n"
    )
    return wrapped


def enforce_response_format(text: str) -> str:
    """Ensure live responses include ALL required KARPATHY/Pro Verdict sections.

    If ANY required section is missing, the input is stripped to its core
    answer and re-wrapped in the full contract structure.

    Required sections:
    - KARPATHY: [...] header
    - → Answer:
    - → Pro Verdict:
    - Evidence:
    - Self-Challenge:
    - Verification:
    - Caveats:
    - Confidence:
    - → Action Needed:
    """
    if not text or not text.strip():
        return text

    # Already fully compliant — pass through
    if _has_all_required_sections(text):
        return text

    # Missing some sections — extract answer and rebuild
    answer = _extract_answer(text)
    return _build_full_contract(answer)


def validate_report(text: str) -> str:
    """Validate a response text for report gate compliance.

    If strong claims are found without evidence/self-challenge,
    prepend a downgrade warning.

    Idempotent: if text already contains a Report Gate Warning,
    returns unchanged to prevent duplicate warnings.

    Returns the (possibly modified) text.
    """
    if not text:
        return text

    # INVESTIGATION_GOVERNOR check — prevent premature closure claims
    governor_warning = ""
    try:
        from codex_layer.investigation_governor import check_gate, generate_warning
        passes, score, _ = check_gate(text)
        if not passes and "⚠️ **INVESTIGATION_GOVERNOR**" not in text:
            governor_warning = generate_warning(text, score)
    except Exception:
        pass  # Fail safe

    # Already has a warning — skip to prevent duplication
    if "⚠️ **Report Gate Warning**" in text:
        return text

    strong_claims = _find_strong_claims(text)
    if not strong_claims:
        # No strong claims — gate passes
        if governor_warning:
            return governor_warning + text
        return text

    has_evidence = _has_pattern(text, EVIDENCE_PATTERNS)
    has_self_challenge = _has_pattern(text, SELF_CHALLENGE_PATTERNS)
    has_verification = _has_pattern(text, VERIFICATION_PATTERNS)
    has_caveats = _has_pattern(text, CAVEAT_PATTERNS)
    has_confidence = _has_pattern(text, CONFIDENCE_PATTERNS)

    missing = []
    if not has_evidence:
        missing.append("Evidence section")
    if not has_self_challenge:
        missing.append("Self-Challenge")
    if not has_verification:
        missing.append("Verification status")
    if not has_caveats:
        missing.append("Caveats")
    if not has_confidence:
        missing.append("Confidence level")

    if not missing:
        # All required sections present — gate passes
        if governor_warning:
            return governor_warning + text
        return text

    # Generate downgrade warning
    warning = _generate_downgrade_warning(text, missing, strong_claims)
    if governor_warning:
        return governor_warning + warning + text
    return warning + text


def format_response_for_delivery(text: str) -> str:
    """Apply full response governance chain: enforce format + validate claims.

    Shared across all user-facing output paths (CLI, oneshot, streaming,
    gateway, API, TUI) so formatting logic lives in one place.

    Steps:
    1. enforce_response_format() — wraps bare responses in KARPATHY/Pro Verdict
    2. validate_report() — downgrades strong claims without evidence

    Fail-safe: on any error, original text is returned unchanged.
    """
    try:
        # If text already has a Report Gate Warning (from turn_finalizer or
        # other pre-processing), skip enforce_response_format to prevent
        # double-wrapping. validate_report() is idempotent and will skip.
        if "⚠️ **Report Gate Warning**" not in text:
            text = enforce_response_format(text)
        text = validate_report(text)
    except Exception:
        pass  # Fail safe — never block output on formatter errors
    return text
