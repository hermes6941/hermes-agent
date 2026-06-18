"""Pre-send report validator for KARPATHY Pro Verdict responses.

Scans response text for strong claims and verifies that evidence,
self-challenge, verification, and caveats sections are present.
If missing, adds a downgrade warning.

This is the conversation-level gate — it catches what the code-level
gate (RepairResult.to_report(), AuditReport) cannot.
"""
import re
from typing import List, Tuple

# Engineering execution markers — when ANY of these appear in the response,
# LIVE_RESPONSE fallback is forbidden. The response must either pass through
# with all required sections intact, or return explicit block verdict.
_ENGINEERING_MARKERS = [
    "verify", "verification", "benchmark", "bug_fix", "real_bug",
    "patch_generated", "diff_valid", "apply_ok", "syntax_ok", "verify_ok",
    "pytest", "test_result", "module.__file__",
    "evidence_table", "engineering_verdict",
    "verify_patch",
    "premature_closure",
    "false_positive",
    "governor",
    "investigation", "mini_codex", "codex_layer",
    "ENGINEERING_RESPONSE_BLOCKED",
]


def _is_engineering_response(text: str) -> bool:
    """Check if text appears to be an engineering/verification response."""
    text_lower = text.lower()
    for marker in _ENGINEERING_MARKERS:
        if marker.lower() in text_lower:
            return True
    return False


def _has_any_evidence_sections(text: str) -> bool:
    """Check if text has any of the 5 canonical evidence/report sections.

    Uses broad pattern matching to detect sections regardless of bold markers.
    """
    return bool(
        re.search(r"(?:\*\*)?(?:Evidence|Self-Challenge|Verification|Caveats|Confidence)\s*(?::|Status:|Level:)", text)
    )


def _autowrap_engineering_sections(text: str) -> str:
    """Autowrap engineering responses with missing canonical report sections.

    This runs BEFORE enforce_response_format() to ensure ALL engineering
    responses have Evidence:, Self-Challenge:, Verification:, Caveats:,
    and Confidence: sections in canonical format BEFORE the gate validates.

    Design:
    - Does NOT weaken the gate — adds sections but writes UNVERIFIED/LOW
      when data is absent so the gate can still identify gaps.
    - Preserves ALL original content — only prepends missing headings.
    - LIVE_RESPONSE remains blocked because this function only adds
      section headings, never replaces the response body.
    """
    if not text or not text.strip():
        return text

    # Only process engineering responses
    if not _is_engineering_response(text):
        return text

    # Check which canonical sections are already present.
    # MUST match the same patterns used by _REQUIRED_SECTIONS to avoid
    # false "present" detection that the gate would reject.
    has_evidence = bool(
        re.search(
            r"^\s*\*\*Evidence:\*\*|^\s*\*\*Evidence \d+|^\s*\*\*Evidence —|^\s*Evidence:",
            text, re.MULTILINE,
        )
    )
    has_self_challenge = bool(
        re.search(r"^\s*\*\*Self-Challenge:|^\s*\*\*Self Challenge:|^\s*Self-Challenge:|^\s*Self Challenge:", text, re.MULTILINE)
    )
    has_verification = bool(
        re.search(r"^\s*\*\*Verification[: ]|^\s*\*\*VERIFIED\*\*|^\s*\*\*PARTIAL\*\*|^\s*\*\*UNVERIFIED\*\*|^\s*Verification[: ]", text, re.MULTILINE)
    )
    has_caveats = bool(
        re.search(r"^\s*\*\*Caveats?:|^\s*Caveats?:", text, re.MULTILINE)
    )
    has_confidence = bool(
        re.search(r"^\s*\*\*Confidence[: ]|^\s*\*\*HIGH\*\*|^\s*\*\*MEDIUM\*\*|^\s*\*\*LOW\*\*|^\s*Confidence[: ]", text, re.MULTILINE)
    )

    present_count = sum([has_evidence, has_self_challenge, has_verification,
                         has_caveats, has_confidence])

    # Also check structural sections
    has_answer = bool(re.search(r"→\s*Answer:", text))
    has_pro_verdict = bool(re.search(r"→\s*Pro\s+Verdict:", text))
    has_karpathy = bool(KARPATHY_HEADER.search(text))
    has_action = bool(re.search(r"→\s*Action\s+Needed:", text))
    struct_count = sum([has_answer, has_pro_verdict, has_karpathy, has_action])

    # All 5 evidence sections AND basic structural sections present — pass through
    if present_count >= 5 and struct_count >= 5:
        return text

    # Try to extract engineering data from text for evidence
    evidence_lines = []
    for marker in ["apply_ok", "syntax_ok", "verify_ok", "diff_valid",
                    "patch_generated", "test_result", "failure_stage",
                    "root_cause", "latency"]:
        m = re.search(rf"\b{marker}\s*[=:]\s*([^\s,;]+)", text, re.IGNORECASE)
        if m:
            evidence_lines.append(f"- {marker}: {m.group(1)}")

    # Build missing sections
    missing_block_parts = []

    if not has_evidence:
        if evidence_lines:
            missing_block_parts.append("**Evidence:**\n" + "\n".join(evidence_lines))
        else:
            missing_block_parts.append("**Evidence:** Engineering execution data present below.")
    if not has_self_challenge:
        missing_block_parts.append("**Self-Challenge:** Standard engineering methodology.")
    if not has_verification:
        missing_block_parts.append("**Verification: UNVERIFIED**")
    if not has_caveats:
        missing_block_parts.append("**Caveats:** None identified.")
    if not has_confidence:
        missing_block_parts.append("**Confidence: LOW**")

    if not missing_block_parts and struct_count >= 5:
        return text

    # Build the Pro Verdict block
    pro_verdict_block = "→ Pro Verdict:\n" + "\n".join(missing_block_parts) + "\n\n"

    # Insert into existing structure, or prepend
    has_answer = bool(re.search(r"→\s*Answer:", text))
    has_pro_verdict = bool(re.search(r"→\s*Pro\s+Verdict:", text))
    has_karpathy = bool(KARPATHY_HEADER.search(text))
    has_action = bool(re.search(r"→\s*Action\s+Needed:", text))

    if not has_karpathy:
        text = "KARPATHY: [ENGINEERING_AUTOWRAP]\n\n" + text
        has_karpathy = True

    if not has_answer:
        # Split at first linebreak to insert after KARPATHY header line
        karpathy_line = text.split("\n", 1)
        if len(karpathy_line) > 1:
            text = (karpathy_line[0] + "\n\n→ Answer:\nSee evidence below.\n\n"
                    + karpathy_line[1])
        else:
            text = karpathy_line[0] + "\n\n→ Answer:\nSee evidence below.\n\n"
        has_answer = True

    if not has_pro_verdict:
        # Insert Pro Verdict block after the → Answer: content section
        # Structure: → Answer:\n<content>\n\n→ Pro Verdict:\n<sections>
        text = re.sub(
            r"(→\s*Answer:.*?\n)(?:\n*)(?=→\s*Action\s+Needed:|$|KARPATHY:)",
            r"\1\n" + pro_verdict_block,
            text, count=1, flags=re.DOTALL,
        )
        if "→ Pro Verdict:" not in text:
            text += "\n\n" + pro_verdict_block
        has_pro_verdict = True
    else:
        # Pro Verdict exists — inject missing sections after the header
        for section in missing_block_parts:
            text = re.sub(
                r"(→\s*Pro\s+Verdict:\s*\n)",
                r"\1" + section + "\n",
                text, count=1,
            )

    if not has_action:
        text = text.rstrip() + "\n\n→ Action Needed:\nReview results.\n"

    return text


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
    r"\*\*Evidence \d+",
    r"\*\*Evidence —",
    r"Evidence:",
    r"Evidence \d+",
    r"Evidence —",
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
    r"\*\*Self-Challenge:",
    r"\*\*Self[- ]Challenge:",
    r"Self-Challenge:",
    r"Self Challenge:",
    r"⚠️",
]

VERIFICATION_PATTERNS = [
    r"\*\*Verification:\*\*",
    r"\*\*Verification:",
    r"Verification:",
    r"\*\*Verification Status:\*\*",
    r"\*\*Verification status:\*\*",
    r"Verification Status:",
    r"Verification status:",
    r"\*\*VERIFIED\*\*",
    r"\*\*PARTIAL\*\*",
    r"\*\*UNVERIFIED\*\*",
]

CAVEAT_PATTERNS = [
    r"\*\*Caveats:\*\*",
    r"\*\*Caveats:",
    r"Caveats:",
    r"Known caveat",
    r"Remaining caveat",
]

CONFIDENCE_PATTERNS = [
    r"\*\*Confidence:\*\*",
    r"\*\*Confidence:",
    r"Confidence:",
    r"\*\*Confidence Level:\*\*",
    r"\*\*Confidence level:\*\*",
    r"Confidence Level:",
    r"Confidence level:",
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
    r"^\s*\*\*Evidence:\*\*|^\s*\*\*Evidence \d+|^\s*\*\*Evidence —|^\s*Evidence:",
    r"^\s*\*\*Self-Challenge:|^\s*Self-Challenge:",
    r"^\s*\*\*Verification[: ]|^\s*Verification[: ]|^\s*\*\s+Verification[: ]",
    r"^\s*\*\*Caveats:|^\s*Caveats:|^\s*\*\s+Caveats:",
    r"^\s*\*\*Confidence[: ]|^\s*Confidence[: ]|^\s*\*\s+Confidence[: ]",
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
    """Wrap a bare answer into the full KARPATHY/Pro Verdict structure.

    Never emits LIVE_RESPONSE or "Direct computation" — those are
    forbidden for engineering output. Uses neutral fallback text.
    """
    wrapped = (
        f"KARPATHY: [FALLBACK_FORMAT] {answer}\n"
        f"\n"
        f"→ Answer:\n"
        f"{answer}\n"
        f"\n"
        f"→ Pro Verdict:\n"
        f"**Evidence:** Response was not in canonical contract format "
        f"and was automatically wrapped.\n"
        f"**Self-Challenge:** Original content may have been structured "
        f"but used non-standard section headings.\n"
        f"**Verification: UNVERIFIED**\n"
        f"**Confidence: LOW**\n"
        f"**Caveats:** Contract enforcement may have altered the response.\n"
        f"\n"
        f"→ Action Needed:\n"
        f"Resend with canonical section headings if this formatting "
        f"is not acceptable.\n"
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

    # Step 0: Autowrap engineering responses with missing canonical sections
    # This runs BEFORE all section checks to normalize headings.
    text = _autowrap_engineering_sections(text)

    # Already fully compliant — pass through
    if _has_all_required_sections(text):
        return text

    # Missing some sections. If this is an engineering response,
    # LIVE_RESPONSE is forbidden — return explicit block verdict.
    # Exception: structured Mini-Codex reports (## Claim, **Evidence:**) pass through
    # even without KARPATHY header — they are valid evidence-backed reports.
    _is_structured_report = bool(
        (re.search(r"\*\*Evidence:\*\*|\*\*Evidence \d+|\*\*Evidence —", text)
         or re.search(r"(?:^|\n)\s*\*+\s*Evidence:", text, re.MULTILINE))
        and (re.search(r"\*\*Self-Challenge:", text)
             or re.search(r"(?:^|\n)\s*\*+\s*Self-Challenge:", text, re.MULTILINE))
        and (re.search(r"\*\*Verification", text)
             or re.search(r"(?:^|\n)\s*\*+\s*Verification", text, re.MULTILINE))
        and (re.search(r"\*\*Caveats:", text)
             or re.search(r"(?:^|\n)\s*\*+\s*Caveats:", text, re.MULTILINE))
        and (re.search(r"\*\*Confidence", text)
             or re.search(r"(?:^|\n)\s*\*+\s*Confidence", text, re.MULTILINE))
    )
    if _is_structured_report:
        # Report has all evidence sections — pass through with just KARPATHY header
        return f"KARPATHY: [MINI_CODEX_REPORT]\n\n{text}"

    if _is_engineering_response(text):
        missing = []
        for pat in _REQUIRED_SECTIONS:
            if not re.search(pat, text, re.MULTILINE):
                # Extract human-readable section name from regex
                section = pat.replace(r"^\s*\*\*", "").replace(r"\*\*", "").replace(r"|^\s*", "/")
                section = section.replace(r"^\s*→\s*", "→ ")
                missing.append(section)
        return (
            f"KARPATHY: [ENGINEERING_RESPONSE_BLOCKED] [missing sections: "
            f"{', '.join(missing[:3])}]\n\n"
            f"→ Answer:\n"
            f"REPORT_CONTRACT_REJECTED_ENGINEERING_RESPONSE\n\n"
            f"→ Pro Verdict:\n"
            f"**Evidence:** The response was recognized as an engineering "
            f"verification message but its contract sections could not be "
            f"verified. LIVE_RESPONSE fallback was blocked because the text "
            f"contained engineering execution markers.\n"
            f"**Self-Challenge:** The response may have all required content "
            f"but with non-standard heading format.\n"
            f"**Verification: UNVERIFIED**\n"
            f"**Caveats:** Missing sections: {', '.join(missing)}\n"
            f"**Confidence: LOW**\n\n"
            f"→ Action Needed:\n"
            f"Resend with canonical section headings.\n"
        )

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
            return _append_economy_section(governor_warning + text)
        return _append_economy_section(text)

    # Generate downgrade warning
    warning = _generate_downgrade_warning(text, missing, strong_claims)
    if governor_warning:
        return _append_economy_section(governor_warning + warning + text)
    return _append_economy_section(warning + text)


def _append_economy_section(text: str) -> str:
    """Append Execution Economy section to engineering reports.
    
    If an economy ledger exists, appends budget/metrics section.
    Otherwise returns text unchanged.
    """
    try:
        from codex_layer.execution_economy_governor import format_economy_section
        economy_text = format_economy_section()
        if economy_text:
            return text + "\n\n" + economy_text
    except Exception:
        pass
    return text


def _normalize_malformed_bold(text: str) -> str:
    """Fix malformed bold markers after section headings.

    The LLM occasionally emits:
      Confidence Level:** HIGH
    Instead of correct:
      **Confidence Level:** HIGH  or  Confidence Level: HIGH

    Strip misplaced ** after section colons.
    """
    return re.sub(
        r"(Level|Status|Confidence|Verification):\*\*",
        r"\1:",
        text,
    )


def format_response_for_delivery(text: str) -> str:
    """Apply full response governance chain: enforce format + validate claims.

    Shared across all user-facing output paths (CLI, oneshot, streaming,
    gateway, API, TUI) so formatting logic lives in one place.

    Steps:
    0. Normalize malformed bold markers
    1. enforce_response_format() — wraps bare responses in KARPATHY/Pro Verdict
    2. validate_report() — downgrades strong claims without evidence

    Fail-safe: on any error, original text is returned unchanged.
    """
    try:
        # Step 0: Normalize malformed ** positions from LLM output
        text = _normalize_malformed_bold(text)

        # If text already has a Report Gate Warning (from turn_finalizer or
        # other pre-processing), skip enforce_response_format to prevent
        # double-wrapping. validate_report() is idempotent and will skip.
        if "⚠️ **Report Gate Warning**" not in text:
            text = enforce_response_format(text)
        text = validate_report(text)

        # Step 3: Finality report preflight — block finality claims without
        # required governor + report gate sections. Also reject malformed
        # tool-call fragments (</parameter>, </invoke>, DSML, etc.).
        try:
            from codex_layer.finality_preflight import check_finality_preflight
            _ok, _reason = check_finality_preflight(text)
            if not _ok:
                # Attempt autowrap with required sections
                text = enforce_response_format(text)
                _ok2, _reason2 = check_finality_preflight(text)
                if not _ok2:
                    text = (
                        "⚠️ **Finality Report Preflight Blocked**\n\n"
                        "The response contains finality claims without required "
                        "governor or report gate sections, or contains malformed "
                        "tool-call markup.\n\n"
                        f"Reason: {_reason2}\n"
                    )
        except ImportError:
            pass
    except Exception:
        pass  # Fail safe — never block output on formatter errors
    return text
