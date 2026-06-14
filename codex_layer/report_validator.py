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


def validate_report(text: str) -> str:
    """Validate a response text for report gate compliance.

    If strong claims are found without evidence/self-challenge,
    prepend a downgrade warning.

    Returns the (possibly modified) text.
    """
    if not text:
        return text

    strong_claims = _find_strong_claims(text)
    if not strong_claims:
        # No strong claims — gate passes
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
        return text

    # Generate downgrade warning
    warning = _generate_downgrade_warning(text, missing, strong_claims)
    return warning + text
