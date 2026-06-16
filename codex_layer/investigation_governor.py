"""INVESTIGATION_GOVERNOR_V1 — Global premature-closure prevention system.

Prevents Hermes from outputting blocked/impossible/terminal/complete/close
without first producing a discovery report with:
- UNKNOWN_REGISTRY
- ASSUMPTION_REGISTRY
- BYPASS_REGISTRY (minimum 10 paths)
- ALTERNATIVE_ARCHITECTURES
- CHEAPEST_NEXT_EXPERIMENT
- EXPECTED_INFORMATION_GAIN
- CONFIDENCE_LEVEL

Integrates with codex_layer.report_validator.validate_report().
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# ── Constants ────────────────────────────────────────────────────────

PREMATURE_CLOSURE_THRESHOLD = 20

DISCOVERY_SECTIONS = [
    "UNKNOWN_REGISTRY",
    "ASSUMPTION_REGISTRY",
    "BYPASS_REGISTRY",
    "ALTERNATIVE_ARCHITECTURES",
    "CHEAPEST_NEXT_EXPERIMENT",
    "EXPECTED_INFORMATION_GAIN",
    "CONFIDENCE_LEVEL",
]

FINALITY_PATTERNS = [
    r"\bblocked\b",
    r"\bimpossible\b",
    r"\bterminally\s+blocked\b",
    r"\bno\s+further\s+value\b",
    r"\bclose\s+(investigation|discussion)\b",
    r"\bcannot\s+be\s+(observed|done|fixed|solved)\b",
    r"\bno\s+path\s+(forward|remaining)\b",
    r"\bcomplete\b(?:\s+investigation|\s+analysis|\s+research|\s+audit|\s+study)",
    r"\binvestigation\s+is\s+complete\b",
]

MIN_BYPASS_PATHS = 10
MIN_CHEAP_EXPERIMENTS = 1

# ── Data types ───────────────────────────────────────────────────────

@dataclass
class Unknown:
    question: str
    current_evidence: str = ""
    confidence: float = 0.5


@dataclass
class Assumption:
    belief: str
    supporting_evidence: str = ""
    experiment_to_falsify: str = ""
    experiment_cost: str = ""


@dataclass
class BypassPath:
    description: str
    effort: str = ""
    expected_information_gain: str = ""
    probability_of_success: float = 0.0


@dataclass
class DiscoveryReport:
    unknowns: List[Unknown] = field(default_factory=list)
    assumptions: List[Assumption] = field(default_factory=list)
    bypass_paths: List[BypassPath] = field(default_factory=list)
    alternative_architectures: List[str] = field(default_factory=list)
    cheapest_next_experiment: str = ""
    expected_information_gain: str = ""
    confidence_level: float = 0.5


# ── Score calculation ────────────────────────────────────────────────


def calculate_closure_score(
    unknowns_remaining: int,
    total_original_unknowns: int,
    untested_assumptions: int,
    total_assumptions: int,
    unexplored_architectures: int,
    remaining_cheap_experiments: int,
    cheap_experiments_attempted: int,
    executed_experiments: int,
) -> int:
    """Calculate PREMATURE_CLOSURE_SCORE (0-100).

    0 = completely explored, 100 = completely premature.
    Score > PREMATURE_CLOSURE_THRESHOLD blocks premature conclusions.
    """
    score = 0

    if total_original_unknowns > 0:
        score += (unknowns_remaining / total_original_unknowns) * 25

    if total_assumptions > 0:
        score += (untested_assumptions / total_assumptions) * 25

    max_arch = max(1, min(5, unexplored_architectures + 1))
    score += (unexplored_architectures / max_arch) * 20

    total_cheap = max(1, cheap_experiments_attempted + remaining_cheap_experiments)
    score += (remaining_cheap_experiments / total_cheap) * 20

    score += max(0, 10 - executed_experiments) * 1

    return min(100, max(0, int(score)))


BELIEF_STAGNATION_PATTERNS = [
    # Evidence of contradictions without revision
    (r"\b(?:contradictory|conflicting|contrary)\s+evidence\b", r"\brevis(i|ion|ed)\b"),
    (r"\bevidence\s+against\b", r"\brevis(i|ion|ed)\b"),
    (r"\b(?:confidence|confident)\s+(?:is|at|of)\s+\d+%", r"\brevis(i|ion|ed)\b"),
]


def _check_belief_stagnation(text: str) -> Tuple[bool, str]:
    """Check if text shows belief stagnation.

    A text shows stagnation when it mentions contradictory evidence
    but does NOT mention revising the hypothesis.

    Returns:
        (stagnation_detected: bool, reason: str)
    """
    text_lower = text.lower()
    for evidence_pat, revision_pat in BELIEF_STAGNATION_PATTERNS:
        has_evidence = bool(re.search(evidence_pat, text_lower))
        has_revision = bool(re.search(revision_pat, text_lower))
        if has_evidence and not has_revision:
            return True, (
                f"Belief stagnation detected: mentions evidence of contradictions "
                f"but no mention of hypothesis revision"
            )
    return False, ""


# ── Gate check ───────────────────────────────────────────────────────


def _has_discovery_sections(text: str) -> bool:
    """Check if text contains all required discovery sections.

    Normalizes spaces to underscores so 'CONFIDENCE LEVEL' matches
    CONFIDENCE_LEVEL.
    """
    normalized = text.replace(" ", "_")
    return all(section in normalized for section in DISCOVERY_SECTIONS)


def _estimate_score_from_text(text: str) -> int:
    """Estimate PREMATURE_CLOSURE_SCORE from response text when
    explicit discovery sections aren't available."""
    score = 50  # Default high score for finality without discovery
    # Reduce for each referenced experiment
    exp_count = len(re.findall(
        r"(?:experiment|test|trial|attempt)\s+\d+", text, re.IGNORECASE
    ))
    score -= min(30, exp_count * 5)
    return max(0, min(100, score))


def check_gate(text: str) -> Tuple[bool, int, str]:
    """Check if text passes the investigation governor gate.

    Returns:
        (passes: bool, score: int, reason: str)
    """
    # Step 1: Check for finality claims
    has_finality = any(
        re.search(pat, text, re.IGNORECASE)
        for pat in FINALITY_PATTERNS
    )

    if not has_finality:
        return True, 0, "No finality claim detected"

    # Step 1b: If text has canonical evidence sections (Evidence,
    # Self-Challenge, Verification, Caveats, Confidence), it's a
    # completed engineering report — not a premature closure.
    # Discovery sections are not required for structured reports.
    _has_report_sections = (
        re.search(r"\*\*Evidence:", text, re.IGNORECASE) and
        re.search(r"\*\*Self-Challenge:", text, re.IGNORECASE) and
        re.search(r"\*\*Verification", text, re.IGNORECASE) and
        re.search(r"\*\*Caveats:", text, re.IGNORECASE) and
        re.search(r"\*\*Confidence", text, re.IGNORECASE)
    )
    if _has_report_sections:
        return True, 5, "Structured report with evidence sections — not premature closure"

    # Step 2: Check for discovery report
    if _has_discovery_sections(text):
        # Governor discovery report present. Also require Report Gate
        # evidence sections (Evidence, Self-Challenge, Verification,
        # Caveats, Confidence) so the same text passes both gates.
        _has_evidence = (
            re.search(r"\*\*Evidence:", text, re.IGNORECASE)
            and re.search(r"\*\*Self-Challenge:", text, re.IGNORECASE)
            and re.search(r"\*\*Verification", text, re.IGNORECASE)
            and re.search(r"\*\*Caveats:", text, re.IGNORECASE)
            and re.search(r"\*\*Confidence", text, re.IGNORECASE)
        )
        if not _has_evidence:
            return False, 20, (
                "Discovery report present but missing Report Gate evidence sections "
                "(Evidence, Self-Challenge, Verification, Caveats, Confidence). "
                "Include both governor AND report gate sections."
            )
        return True, 15, "Unified discovery + report gate report provided"

    # Step 3: Check for belief stagnation
    stagnation, stagnation_reason = _check_belief_stagnation(text)
    if stagnation:
        return False, 35, stagnation_reason

    # Step 4: Calculate score
    score = _estimate_score_from_text(text)

    if score > PREMATURE_CLOSURE_THRESHOLD:
        return False, score, (
            f"PREMATURE_CLOSURE_SCORE {score} exceeds threshold "
            f"{PREMATURE_CLOSURE_THRESHOLD}. Generate discovery report first."
        )

    return True, score, f"Score {score} within threshold"


def generate_warning(text: str, score: int) -> str:
    """Generate the INVESTIGATION_GOVERNOR warning block.

    Returns the warning text to prepend to the response.
    """
    missing = [s for s in DISCOVERY_SECTIONS if s not in text]
    stagnation, stagnation_reason = _check_belief_stagnation(text)

    warning = (
        f"\n\n\u26a0\ufe0f **INVESTIGATION_GOVERNOR**\n"
        f"PREMATURE_CLOSURE_SCORE: {score}/100 (threshold: {PREMATURE_CLOSURE_THRESHOLD})\n\n"
    )

    if stagnation:
        warning += f"**Belief stagnation:** {stagnation_reason}\n\n"

    if missing:
        warning += "This response makes a finality claim without providing:\n"
        for s in missing:
            warning += f"- {s}\n"
        warning += "\n"

    warning += (
        f"**Action required:** Generate a discovery report before declaring "
        f"blocked/impossible/terminal/complete.\n"
    )
    if stagnation:
        warning += (
            f"**Also:** Revise your hypothesis based on contradictory evidence. "
            f"Explicitly state what changed and why.\n"
        )
    return warning
