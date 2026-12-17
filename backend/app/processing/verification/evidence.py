"""Verify evidence provenance without equating citations with semantic proof."""

import math

from app.schemas import ValidationIssueKind as Kind, ValidationSeverity as Severity

from .context import STATEMENTS, ValidationContext

_REFERENCE_ISSUES = {"missing_evidence", "conflicting_evidence", "foreign_evidence", "invalid_interval"}


def check_evidence(ctx: ValidationContext) -> None:
    structural_invalid = {
        key for item in ctx.doc.issues if item.code in _REFERENCE_ISSUES for key in item.claim_ids
    }
    aligned_by_event: dict[str, set[str]] = {}
    for item in ctx.doc.aligned_events:
        for event_id in item.speech_event_ids + item.visual_event_ids:
            aligned_by_event.setdefault(event_id, set()).update(ref.id for ref in item.evidence)

    for key, claim in sorted(ctx.claims.items()):
        refs = ctx.citations[key]
        cited = {ref.id for ref in refs}
        if key in structural_invalid:
            ctx.invalid_citations.add(key)
        elif not refs or cited != set(claim.evidence_ids):
            ctx.invalid_citations.add(key)
            ctx.issue("evidence.missing_citation", "reference", Kind.MISSING_EVIDENCE, Severity.ERROR,
                      "The claim lacks one or more canonical evidence links.", [key])
        if not refs:
            continue

        if any(ref.source_id != ctx.doc.source_video_id for ref in claim.evidence):
            ctx.invalid_citations.add(key)
            ctx.issue("evidence.wrong_source", "reference", Kind.MISSING_EVIDENCE, Severity.ERROR,
                      "The claim contains evidence from another source.", [key])
        origins = [aligned_by_event[event_id] for event_id in claim.source_event_ids if event_id in aligned_by_event]
        if not claim.source_event_ids or (origins and not any(cited & ids for ids in origins)):
            ctx.invalid_citations.add(key)
            ctx.issue("evidence.source_relationship", "reference", Kind.MISSING_EVIDENCE, Severity.ERROR,
                      "The claim lacks a source event or its cited evidence does not match its known alignment.", [key])

        starts = [ref.start_seconds for ref in refs if ref.start_seconds is not None]
        ends = [ref.end_seconds for ref in refs if ref.end_seconds is not None]
        if (
            any((ref.start_seconds is None or ref.end_seconds is None) and ref.source_kind in {"speech", "visual"}
                for ref in refs)
            or bool(starts) and (claim.start_seconds is None or not math.isclose(claim.start_seconds, min(starts), abs_tol=1e-6, rel_tol=0))
            or bool(ends) and (claim.end_seconds is None or not math.isclose(claim.end_seconds, max(ends), abs_tol=1e-6, rel_tol=0))
        ):
            ctx.invalid_citations.add(key)
            ctx.issue("evidence.timestamp_mismatch", "reference", Kind.MISSING_EVIDENCE, Severity.ERROR,
                      "Reference timestamps are missing or the claim interval differs from its cited evidence.", [key])

        statements = [ref for ref in refs if ref.source_kind in STATEMENTS]
        visual = [ref for ref in refs if ref.source_kind == "visual"]
        needs_statement = claim.basis == "stated" or claim.kind == "verbal_cue"
        needs_visual = claim.basis == "observed" or claim.kind == "visual_cue"
        if (needs_statement and not statements) or (needs_visual and not visual):
            ctx.invalid_citations.add(key)
            ctx.issue("evidence.modality_mismatch", "support", Kind.MISSING_EVIDENCE, Severity.ERROR,
                      "The cited modalities do not support the recorded claim basis.", [key])
        elif needs_statement:
            if any(ref.excerpt for ref in statements) and not ctx.spoken_quote(claim.source_text, statements):
                ctx.invalid_citations.add(key)
                ctx.issue("evidence.statement_mismatch", "support", Kind.MISSING_EVIDENCE, Severity.ERROR,
                          "The stated phrase is absent from the cited spoken or expert excerpts.", [key])
            elif not any(ref.excerpt for ref in statements):
                ctx.issue("evidence.statement_unavailable", "support", Kind.MISSING_EVIDENCE, Severity.WARNING,
                          "The source is cited, but no statement excerpt is available for literal comparison.", [key])
