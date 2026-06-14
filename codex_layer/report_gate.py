"""Evidence-driven report formatter with self-challenge gate.

Every major claim in a Pro Verdict report must include:
1. Claim statement
2. Supporting evidence (exact metrics, logs, commands, files)
3. Self-challenge (plausible alternate explanation)
4. Verification result
5. Caveats (missing/inconclusive data)
6. Confidence level

This prevents overstated conclusions and forces honest reporting.
"""
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Evidence:
    """A single piece of evidence supporting a claim."""
    type: str  # "metric" | "log" | "test" | "command" | "file" | "count" | "observation"
    value: str  # The evidence content

    def format(self, indent: int = 4) -> str:
        return " " * indent + f"- [{self.type}] {self.value}"


@dataclass
class SelfChallenge:
    """A plausible alternative explanation for the claim."""
    explanation: str
    evidence: Optional[str] = None  # Evidence that would support this alternative

    def format(self, indent: int = 4) -> str:
        result = " " * indent + f"⚠️ Self-Challenge: {self.explanation}"
        if self.evidence:
            result += "\n" + " " * indent + f"   What would confirm this: {self.evidence}"
        return result


@dataclass
class Claim:
    """A single claim in the report."""
    statement: str
    evidence: List[Evidence] = field(default_factory=list)
    self_challenge: Optional[SelfChallenge] = None
    verification: str = "UNVERIFIED"  # VERIFIED | PARTIAL | UNVERIFIED | BLOCKED | INCONCLUSIVE
    caveats: List[str] = field(default_factory=list)
    confidence: str = "LOW"  # HIGH | MEDIUM | LOW
    confidence_reason: str = ""

    def is_supported(self) -> bool:
        return len(self.evidence) > 0 and self.self_challenge is not None

    def format(self, indent: int = 0) -> str:
        p = " " * indent
        lines = [
            f"{p}**Claim:** {self.statement}",
        ]
        if self.evidence:
            lines.append(f"{p}  Evidence:")
            for e in self.evidence:
                lines.append(e.format(indent + 4))
        else:
            lines.append(f"{p}  ⚠️ **No evidence provided — claim downgraded**")
            self.confidence = "LOW"
            self.verification = "UNVERIFIED"

        if self.self_challenge:
            lines.append(self.self_challenge.format(indent + 2))

        lines.append(f"{p}  Verification: **{self.verification}**")
        lines.append(f"{p}  Confidence: **{self.confidence}**",)
        if self.confidence_reason:
            lines.append(f"{p}    Reason: {self.confidence_reason}")
        if self.caveats:
            lines.append(f"{p}  Caveats:")
            for c in self.caveats:
                lines.append(f"{p}    - {c}")

        return "\n".join(lines)


@dataclass
class Report:
    """A structured evidence-driven report."""
    title: str
    claims: List[Claim] = field(default_factory=list)

    def add_claim(self, claim: Claim) -> "Report":
        self.claims.append(claim)
        return self

    def format(self) -> str:
        parts = [f"# {self.title}", ""]
        for i, claim in enumerate(self.claims, 1):
            parts.append(f"## Claim {i}: {claim.statement}")
            parts.append("")

            if claim.evidence:
                parts.append("**Evidence:**")
                for e in claim.evidence:
                    parts.append(f"- [{e.type}] {e.value}")
            else:
                parts.append("⚠️ **No evidence provided — claim downgraded**")
                claim.verification = "UNVERIFIED"
                claim.confidence = "LOW"

            if claim.self_challenge:
                parts.append("")
                parts.append(f"**Self-Challenge:** {claim.self_challenge.explanation}")

            parts.append("")
            parts.append(f"**Verification: {claim.verification}**")
            parts.append(f"**Confidence: {claim.confidence}**")
            if claim.confidence_reason:
                parts.append(f"Reason: {claim.confidence_reason}")
            if claim.caveats:
                parts.append("**Caveats:**")
                for c in claim.caveats:
                    parts.append(f"- {c}")
            parts.append("")

        return "\n".join(parts)


def downgrade_unsupported(report: Report) -> Report:
    """Downgrade any claim that lacks evidence or self-challenge."""
    for claim in report.claims:
        if not claim.evidence:
            claim.verification = "UNVERIFIED"
            claim.confidence = "LOW"
            claim.confidence_reason = "No evidence provided"
        if not claim.self_challenge:
            claim.confidence = "LOW"
            if "Self-Challenge missing" not in claim.confidence_reason:
                claim.confidence_reason += "; Self-Challenge missing"
    return report


def make_simple_claim(
    statement: str,
    evidence_items: List[str],
    counter_hypothesis: str = "",
    verification: str = "PARTIAL",
    confidence: str = "MEDIUM",
    confidence_reason: str = "",
    caveats: Optional[List[str]] = None,
) -> Claim:
    """Quick factory for creating a single claim with evidence."""
    evidence = [
        Evidence(type="observation", value=e) for e in evidence_items
    ]
    sc = SelfChallenge(explanation=counter_hypothesis) if counter_hypothesis else None
    return Claim(
        statement=statement,
        evidence=evidence,
        self_challenge=sc,
        verification=verification,
        confidence=confidence,
        confidence_reason=confidence_reason,
        caveats=caveats or [],
    )


# Verdict constants — used instead of raw strings
VERIFIED = "VERIFIED"
PARTIAL = "PARTIAL"
UNVERIFIED = "UNVERIFIED"
INCONCLUSIVE = "INCONCLUSIVE"
BLOCKED = "BLOCKED"
HIGH = "HIGH"
MEDIUM = "MEDIUM"
LOW = "LOW"

# Evidence type constants
EVIDENCE_METRIC = "metric"
EVIDENCE_LOG = "log"
EVIDENCE_TEST = "test"
EVIDENCE_COMMAND = "command"
EVIDENCE_FILE = "file"
EVIDENCE_COUNT = "count"
EVIDENCE_OBSERVATION = "observation"


@dataclass
class AuditReport:
    """Builder for structured audit/evaluation reports.

    Usage:
        report = AuditReport("Token Efficiency Deep Audit")
        report.add_claim(
            statement="Support files waste 8,802 tokens",
            evidence=[Evidence(EVIDENCE_METRIC, "8,802 tokens = 52% of total")],
            counter_hypothesis="Support files may help LLM understand imports",
            verification=VERIFIED,
            confidence=HIGH,
            caveats=["Measured on 1 bug (3a74b752)"],
        )
        report.add_recommendation(
            recommendation="Filter support files in build_prompt()",
            evidence=["8,802 tokens saved per repair"],
            counter_hypothesis="LLM may need imports from support files",
            confidence=HIGH,
        )
        print(report.format())
    """
    title: str
    claims: List[Claim] = field(default_factory=list)

    def add_claim(self, statement: str, evidence: List[Evidence],
                  counter_hypothesis: str = "",
                  verification: str = PARTIAL, confidence: str = MEDIUM,
                  confidence_reason: str = "",
                  caveats: Optional[List[str]] = None) -> "AuditReport":
        """Add a claim with required evidence and optional self-challenge."""
        sc = SelfChallenge(explanation=counter_hypothesis) if counter_hypothesis else None
        self.claims.append(Claim(
            statement=statement, evidence=evidence,
            self_challenge=sc, verification=verification,
            confidence=confidence, confidence_reason=confidence_reason,
            caveats=caveats or [],
        ))
        return self

    def add_recommendation(self, recommendation: str, evidence: List[str],
                           counter_hypothesis: str = "",
                           confidence: str = MEDIUM) -> "AuditReport":
        """Add a recommendation claim (for 'highest-ROI fix' style claims)."""
        evidence_list = [Evidence(EVIDENCE_OBSERVATION, e) for e in evidence]
        self.claims.append(Claim(
            statement=f"Recommended action: {recommendation}",
            evidence=evidence_list,
            self_challenge=SelfChallenge(explanation=counter_hypothesis) if counter_hypothesis else None,
            verification=UNVERIFIED,  # recommendations are not verifiable
            confidence=confidence,
            confidence_reason="Based on evidence above; not yet verified by implementation",
            caveats=["Recommendation is based on current data and may change with new information"],
        ))
        return self

    def format(self) -> str:
        """Generate the full report."""
        report = Report(title=self.title, claims=self.claims)
        text = downgrade_unsupported(report).format()
        from codex_layer.report_validator import validate_report
        return validate_report(text)
