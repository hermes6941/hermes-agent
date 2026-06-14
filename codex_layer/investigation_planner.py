"""INVESTIGATION_PLANNER_V1 — Decision-time investigation governance.

Moves from report-time validation to decision-time planning.
Before Hermes may declare blocked/impossible/terminal/complete,
it must build discovery registries AND execute the highest-gain experiment.

Integrates with:
- investigation_governor.py (report-time gate)
- advisor (strategic analysis mode)
- repair investigations
- benchmark analysis
- root cause analysis
"""
import json, os, re, sys, time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple, Dict

# ── Constants ────────────────────────────────────────────────────────

MAX_PREMATURE_CLOSURE_SCORE = 20
MIN_BYPASS_PATHS = 10
MIN_EXPERIMENTS_BEFORE_CLOSURE = 5
CHEAP_EXPERIMENT_THRESHOLD_HOURS = 2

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
    experiment_cost_hours: float = 0.0

@dataclass
class Experiment:
    name: str
    description: str
    effort_hours: float
    risk: str  # LOW / MEDIUM / HIGH
    expected_information_gain: str  # LOW / MEDIUM / HIGH / VERY_HIGH
    probability_of_success: float  # 0.0-1.0
    what_it_would_reveal: str = ""
    depends_on: List[str] = field(default_factory=list)
    executed: bool = False
    result: str = ""
    information_gained: str = ""

    def information_gain_score(self) -> float:
        """Compute a numeric information gain score (0-100)."""
        gain_map = {"LOW": 10, "MEDIUM": 30, "HIGH": 60, "VERY_HIGH": 90}
        gain = gain_map.get(self.expected_information_gain, 20)
        risk_penalty = {"LOW": 0, "MEDIUM": -10, "HIGH": -25}.get(self.risk, 0)
        prob_bonus = self.probability_of_success * 20
        return max(0, gain + risk_penalty + prob_bonus)

    def roi(self) -> float:
        """Return on investment: information_gain_score / effort_hours."""
        if self.effort_hours == 0:
            return 100
        return self.information_gain_score() / self.effort_hours

@dataclass
class ExperimentQueue:
    experiments: List[Experiment] = field(default_factory=list)
    executed_count: int = 0

    def add(self, exp: Experiment):
        self.experiments.append(exp)

    def sorted_by_roi(self) -> List[Experiment]:
        not_executed = [e for e in self.experiments if not e.executed]
        return sorted(not_executed, key=lambda e: -e.roi())

    def cheapest_with_gain(self, max_hours: float = 2.0) -> Optional[Experiment]:
        candidates = [e for e in self.experiments if not e.executed and e.effort_hours <= max_hours and e.information_gain_score() >= 10]
        if not candidates:
            candidates = [e for e in self.experiments if not e.executed and e.effort_hours <= max_hours]
        return max(candidates, key=lambda e: e.roi()) if candidates else None


@dataclass
class InvestigationState:
    """Full state of an investigation."""
    title: str = ""
    unknowns: List[Unknown] = field(default_factory=list)
    assumptions: List[Assumption] = field(default_factory=list)
    bypass_paths: List[str] = field(default_factory=list)
    alternative_architectures: List[str] = field(default_factory=list)
    experiment_queue: ExperimentQueue = field(default_factory=ExperimentQueue)
    notes: List[str] = field(default_factory=list)


# ── Scoring ──────────────────────────────────────────────────────────

def calculate_closure_score(state: InvestigationState) -> int:
    """Calculate PREMATURE_CLOSURE_SCORE (0-100).

    0 = completely explored, 100 = completely premature.
    Score > MAX_PREMATURE_CLOSURE_SCORE blocks premature conclusions.
    """
    unknowns = state.unknowns
    assumptions = state.assumptions
    queue = state.experiment_queue

    total_unknowns = max(1, len(unknowns))
    remaining_unknowns = len(unknowns)  # All are "remaining" since we track confidence
    unknown_score = (remaining_unknowns / total_unknowns) * 25

    total_assumptions = max(1, len(assumptions))
    untested = sum(1 for a in assumptions if not a.experiment_to_falsify)
    assumption_score = (untested / total_assumptions) * 25

    unexplored = len(state.alternative_architectures)
    arch_score = min(20, unexplored * 4)

    experiments = queue.experiments
    executed = sum(1 for e in experiments if e.executed)
    total = max(1, len(experiments))
    cheap_remaining = sum(1 for e in experiments if not e.executed and e.effort_hours <= CHEAP_EXPERIMENT_THRESHOLD_HOURS)
    cheap_score = (cheap_remaining / max(1, len([e for e in experiments if e.effort_hours <= CHEAP_EXPERIMENT_THRESHOLD_HOURS]))) * 20

    execution_score = max(0, 10 - executed) * 1

    return min(100, max(0, int(unknown_score + assumption_score + arch_score + cheap_score + execution_score)))


# ── Gate check ───────────────────────────────────────────────────────

GATE_RESULT_TEMPLATE = """
## PREMATURE_CLOSURE_GATE

Status: {status}
Score: {score}/{MAX_PREMATURE_CLOSURE_SCORE}
Reason: {reason}

### UNKNOWN_REGISTRY
{unknowns}

### ASSUMPTION_REGISTRY
{assumptions}

### BYPASS_REGISTRY
{bypasses}

### EXPERIMENT_QUEUE
{experiments}

### RECOMMENDATION
{recommendation}
"""


def check_closure_gate(state: InvestigationState) -> Tuple[bool, int, str, str]:
    """Check if investigation can be closed.

    Returns:
        (can_close: bool, score: int, reason: str, report: str)
    """
    score = calculate_closure_score(state)
    queue = state.experiment_queue
    executed = sum(1 for e in queue.experiments if e.executed)

    # Build report sections
    unknowns_str = "\n".join(
        f"- {u.question} (confidence: {u.confidence:.0%})"
        for u in state.unknowns
    ) or "- None documented"

    assumptions_str = "\n".join(
        f"- {a.belief} [test: {a.experiment_to_falsify or 'not designed'}]"
        for a in state.assumptions
    ) or "- None documented"

    bypasses_str = "\n".join(
        f"- {b}" for b in (state.bypass_paths or ["None documented"])
    )

    experiments_str = "\n".join(
        f"- {e.name}: {e.effort_hours}h, gain={e.expected_information_gain}, "
        f"roi={e.roi():.1f} {'[EXECUTED]' if e.executed else '[PENDING]'}"
        for e in sorted(queue.experiments, key=lambda x: -x.roi())
    ) or "- None queued"

    # Determine recommendation
    cheapest = queue.cheapest_with_gain()
    best_roi = queue.sorted_by_roi()
    executed_count = sum(1 for e in queue.experiments if e.executed)

    if score <= MAX_PREMATURE_CLOSURE_SCORE and executed_count >= MIN_EXPERIMENTS_BEFORE_CLOSURE:
        can_close = True
        recommendation = "Closure permitted. Sufficient evidence gathered."
    elif any(not e.executed for e in queue.experiments):
        can_close = False
        pending = [e for e in queue.experiments if not e.executed]
        if cheapest:
            recommendation = (
                f"Experiment pending: {cheapest.name} ({cheapest.effort_hours}h, "
                f"gain={cheapest.expected_information_gain}, roi={cheapest.roi():.1f}). "
                f"Execute before closure."
            )
        else:
            recommendation = (
                f"{len(pending)} experiment(s) pending. "
                f"Execute or remove before closure."
            )
    elif score > MAX_PREMATURE_CLOSURE_SCORE:
        can_close = False
        recommendation = (
            f"Execute {MIN_EXPERIMENTS_BEFORE_CLOSURE - executed_count} more experiments "
            f"before closure. Cheapest: {cheapest.name} ({cheapest.effort_hours}h, "
            f"gain={cheapest.expected_information_gain})."
        )
    elif cheapest:
        can_close = False
        recommendation = (
            f"Highest-ROI experiment: {best_roi[0].name} ({best_roi[0].effort_hours}h, "
            f"roi={best_roi[0].roi():.1f}). Execute before closure."
        )
    else:
        can_close = True
        recommendation = "No pending experiments. Closure permitted."

    status = "CLOSURE_BLOCKED" if not can_close else "CLOSURE_PERMITTED"
    reason = f"Score {score}{' exceeds' if score > MAX_PREMATURE_CLOSURE_SCORE else ' within'} threshold"

    report = GATE_RESULT_TEMPLATE.format(
        status=status,
        score=score,
        MAX_PREMATURE_CLOSURE_SCORE=MAX_PREMATURE_CLOSURE_SCORE,
        reason=reason,
        unknowns=unknowns_str,
        assumptions=assumptions_str,
        bypasses=bypasses_str,
        experiments=experiments_str,
        recommendation=recommendation,
    )

    return can_close, score, reason, report
