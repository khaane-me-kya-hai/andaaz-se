"""Validate a CookGraph without changing or publishing its draft."""

from app.processing.graph import ProceduralCookGraph
from app.schemas import ValidationSeverity

from .checkpoints import check_checkpoints
from .context import ValidationContext
from .contracts import TacitVerifyResult, TacitVerifyStatus
from .evidence import check_evidence
from .measurements import check_measurements
from .procedure import check_procedure, upstream_and_structure


def validate_cookgraph(graph: ProceduralCookGraph) -> TacitVerifyResult:
    """Run deterministic rules and return findings and pending expert requests."""
    ctx = ValidationContext(graph)
    upstream_and_structure(ctx)
    check_evidence(ctx)
    check_measurements(ctx)
    check_procedure(ctx)
    check_checkpoints(ctx)

    if any(issue.severity == ValidationSeverity.ERROR for issue in ctx.issues.values()):
        status = TacitVerifyStatus.FAILED
    elif ctx.requests:
        status = TacitVerifyStatus.REQUIRES_CLARIFICATION
    else:
        status = TacitVerifyStatus.PASSED
    return TacitVerifyResult(
        graph_id=ctx.doc.id, source_video_id=ctx.doc.source_video_id, status=status,
        issues=sorted(ctx.issues.values(), key=lambda issue: (issue.rule_id, issue.id)),
        checkpoints=sorted(ctx.checkpoints, key=lambda item: item.claim_id),
        clarification_requests=sorted(ctx.requests.values(), key=lambda item: item.id),
        unresolved_candidates=ctx.doc.unresolved_candidates, processing_failures=ctx.doc.processing_failures,
    )
