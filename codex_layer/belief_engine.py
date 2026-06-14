"""BELIEF_REVISION_ENGINE_V1 — Track hypotheses, evidence, and belief revision.

Every investigation starts with a hypothesis. As evidence accumulates,
confidence should update. If evidence contradicts the current hypothesis,
belief must be explicitly revised.

Integrates with:
- investigation_governor.py (detects premature closure)
- investigation_planner.py (plans experiments to test hypotheses)
- report_validator.py (flags belief stagnation in output)
"""
import json, os, sys
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from datetime import datetime

# ── Data types ───────────────────────────────────────────────────────

@dataclass
class Evidence:
    description: str
    source: str = ""  # experiment name, observation, etc.
    supports_hypothesis: Optional[bool] = None  # True/False/None=neutral
    timestamp: str = ""

    def __post_init__(self):
        if not self.timestamp:
            self.timestamp = datetime.now().isoformat(timespec="minutes")


@dataclass
class Hypothesis:
    statement: str
    confidence: float = 0.5  # 0.0-1.0
    evidence_for: List[Evidence] = field(default_factory=list)
    evidence_against: List[Evidence] = field(default_factory=list)
    assumptions: List[str] = field(default_factory=list)
    created_at: str = ""
    last_updated: str = ""

    def __post_init__(self):
        if not self.created_at:
            self.created_at = datetime.now().isoformat(timespec="minutes")
        self.last_updated = self.created_at

    def add_evidence(self, evidence: Evidence):
        if evidence.supports_hypothesis is True:
            self.evidence_for.append(evidence)
            self.confidence = min(1.0, self.confidence + 0.1)
        elif evidence.supports_hypothesis is False:
            self.evidence_against.append(evidence)
            self.confidence = max(0.0, self.confidence - 0.15)
        else:
            # Neutral evidence — slight confidence boost for having any evidence
            self.confidence = min(1.0, self.confidence + 0.02)
        self.last_updated = datetime.now().isoformat(timespec="minutes")

    def revision_needed(self) -> Tuple[bool, str]:
        """Check if belief revision is needed.

        Returns:
            (needs_revision: bool, reason: str)
        """
        if len(self.evidence_against) >= 2 and self.confidence > 0.3:
            return True, (
                f"{len(self.evidence_against)} pieces of contradictory evidence "
                f"but confidence still {self.confidence:.0%}"
            )
        if len(self.evidence_against) >= 3:
            return True, (
                f"3+ pieces of contradictory evidence accumulated"
            )
        if self.confidence < 0.2:
            return True, (
                f"Confidence dropped to {self.confidence:.0%}"
            )
        return False, ""


@dataclass
class BeliefRevision:
    old_hypothesis: str
    new_hypothesis: str
    old_confidence: float
    new_confidence: float
    trigger_evidence: str
    timestamp: str = ""

    def __post_init__(self):
        if not self.timestamp:
            self.timestamp = datetime.now().isoformat(timespec="minutes")


# ── Main engine ──────────────────────────────────────────────────────

class BeliefRevisionEngine:
    """Tracks hypotheses, evidence, and forces belief revision when needed."""

    def __init__(self, title: str = ""):
        self.title = title
        self.hypotheses: List[Hypothesis] = []
        self.revisions: List[BeliefRevision] = []
        self.stagnation_warnings: List[str] = []

    def start_with(self, hypothesis: Hypothesis):
        """Set the initial hypothesis for this investigation."""
        self.hypotheses.append(hypothesis)

    @property
    def current(self) -> Optional[Hypothesis]:
        return self.hypotheses[-1] if self.hypotheses else None

    def record_evidence(self, description: str, source: str = "",
                        supports_hypothesis: Optional[bool] = None):
        """Record evidence and update the current hypothesis.

        If the evidence contradicts the current hypothesis enough,
        forces belief revision.
        """
        evidence = Evidence(
            description=description,
            source=source,
            supports_hypothesis=supports_hypothesis,
        )

        if self.current is None:
            return

        self.current.add_evidence(evidence)
        needs_revision, reason = self.current.revision_needed()

        if needs_revision:
            self._flag_stagnation(reason)

    def _flag_stagnation(self, reason: str):
        """Flag that current belief needs revision."""
        warning = (
            f"BELIEF_STAGNATION at {datetime.now().isoformat(timespec='minutes')}: "
            f"{reason}"
        )
        self.stagnation_warnings.append(warning)

    def revise(self, new_statement: str, trigger_evidence: str = ""):
        """Explicitly revise belief to a new hypothesis.

        Records the revision and creates a new hypothesis.
        """
        if self.current is None:
            self.start_with(Hypothesis(statement=new_statement))
            return

        old = self.current
        revision = BeliefRevision(
            old_hypothesis=old.statement,
            new_hypothesis=new_statement,
            old_confidence=old.confidence,
            new_confidence=0.5,  # Reset confidence for new hypothesis
            trigger_evidence=trigger_evidence,
        )
        self.revisions.append(revision)

        new_h = Hypothesis(
            statement=new_statement,
            confidence=0.5,
            assumptions=old.assumptions.copy(),  # Carry forward assumptions
        )
        # Carry forward evidence that supports the new hypothesis
        for ev in old.evidence_for:
            if trigger_evidence in ev.description or trigger_evidence in ev.source:
                new_h.add_evidence(ev)
        self.hypotheses.append(new_h)

    def report(self) -> str:
        """Generate a belief revision report."""
        lines = []
        lines.append(f"# BELIEF_REVISION_REPORT: {self.title}")
        lines.append("")

        if self.revisions:
            lines.append("## Revisions")
            for r in self.revisions:
                lines.append(f"- {r.timestamp}")
                lines.append(f"  Old: '{r.old_hypothesis}' (confidence: {r.old_confidence:.0%})")
                lines.append(f"  New: '{r.new_hypothesis}' (confidence: {r.new_confidence:.0%})")
                lines.append(f"  Trigger: {r.trigger_evidence}")
            lines.append("")

        if self.hypotheses:
            h = self.hypotheses[-1]
            lines.append(f"## Current hypothesis")
            lines.append(f"  {h.statement}")
            lines.append(f"  Confidence: {h.confidence:.0%}")
            lines.append(f"  Evidence for: {len(h.evidence_for)} items")
            lines.append(f"  Evidence against: {len(h.evidence_against)} items")
            lines.append("")

        if self.stagnation_warnings:
            lines.append("## Stagnation warnings")
            for w in self.stagnation_warnings:
                lines.append(f"- {w}")
            lines.append("")

        return "\n".join(lines)


# ── Stagnation detector ──────────────────────────────────────────────

class BeliefStagnationDetector:
    """Detects when Hermes stays stuck on a belief despite contradictory evidence."""

    def __init__(self):
        self.checks: List[dict] = []

    def check(self, engine: BeliefRevisionEngine) -> List[str]:
        """Run stagnation checks against the engine state."""
        warnings = []

        if engine.current is None:
            return warnings

        h = engine.current

        # Check 1: Contradictory evidence without revision
        if len(h.evidence_against) >= 2 and len(engine.revisions) == 0:
            warnings.append(
                f"STAGNATION: {len(h.evidence_against)} contradictory evidence items "
                f"but zero revisions"
            )

        # Check 2: Confidence doesn't match evidence ratio
        total = len(h.evidence_for) + len(h.evidence_against)
        if total >= 3:
            ratio = len(h.evidence_for) / total
            expected_confidence = 0.3 + ratio * 0.5  # Map ratio to 0.3-0.8
            if abs(h.confidence - expected_confidence) > 0.3:
                warnings.append(
                    f"STAGNATION: Confidence {h.confidence:.0%} doesn't match "
                    f"evidence ratio {ratio:.0%} (expected {expected_confidence:.0%})"
                )

        # Check 3: Hypothesis unchanged despite new evidence types
        if len(h.evidence_for) + len(h.evidence_against) >= 5 and len(engine.revisions) == 0:
            warnings.append(
                f"STAGNATION: {len(h.evidence_for) + len(h.evidence_against)} "
                f"evidence items collected, zero hypothesis revisions"
            )

        self.checks.append({
            "timestamp": datetime.now().isoformat(timespec="minutes"),
            "warnings": warnings.copy(),
        })
        return warnings
