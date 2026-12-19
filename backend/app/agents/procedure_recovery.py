"""Reuse independently grounded actions from an earlier private extraction."""

from hashlib import sha256

from app.processing.orchestration import ProcessingOutcome

from .contracts import ClaimDraft, ExtractionOutcome, ModelDraft
from .grounding import collect_evidence, ground_claims


def supplement_actions(
    outcome: ProcessingOutcome, base: ExtractionOutcome, donor: ExtractionOutcome,
) -> ExtractionOutcome:
    """Enrich a grounded, actionless draft without promoting an incomplete draft.

    Both saved results must belong to the same evidence job. Rebuild every claim
    from original references and preserve the dependency closure of donor actions.
    Publication still requires the normal graph and verification checks.
    """
    refs, records = collect_evidence(outcome)
    for saved in (base, donor):
        if (saved.job_id != outcome.job.id or saved.source_video_id != outcome.job.source_video_id
                or saved.model_provider != base.model_provider or saved.model_id != base.model_id
                or {ref.id: ref for ref in saved.evidence} != refs
                or saved.aligned_events != outcome.alignment.aligned_events
                or saved.unresolved_candidates != outcome.unresolved
                or saved.processing_failures != outcome.failures):
            raise ValueError("Saved extraction does not match the original processing evidence")
    if (base.status != "draft" or not base.claims or outcome.failures
            or outcome.job.status != "completed" or any(c.kind == "action" for c in base.claims)
            or donor.status not in {"draft", "partial"}):
        raise ValueError("Expected a grounded actionless draft and a prior usable extraction")

    def rehydrate(saved):
        return ground_claims(ModelDraft(claims=[
            ClaimDraft.model_validate(c.model_dump(include=set(ClaimDraft.model_fields)))
            for c in saved.claims
        ]), refs, records)

    original = rehydrate(base)
    previous = {claim.id: claim for claim in rehydrate(donor)}
    selected = {key for key, claim in previous.items()
                if claim.kind == "action" and claim.basis in {"stated", "observed"}}
    if not selected:
        raise ValueError("No grounded prior cooking actions available")
    pending = list(selected)
    while pending:
        for key in previous[pending.pop()].related_claim_ids:
            if key not in selected:
                selected.add(key)
                pending.append(key)

    # Exact same evidence and literal leaf claims may be shared. No fuzzy
    # ingredient merging and no guessing which new ID a donor link meant.
    def identity(claim):
        return (
            claim.kind, claim.basis, claim.source_text, claim.gap_kind,
            frozenset((ref.source_kind, ref.source_id, ref.start_seconds, ref.end_seconds, ref.excerpt, ref.uri)
                      for ref in claim.evidence),
        )

    occupied = {c.id for c in original}
    remap = {}
    reused = set()
    for key in sorted(selected):
        old = previous[key]
        candidates = [
            c.id for c in original
            if not old.related_claim_ids and not c.related_claim_ids and identity(c) == identity(old)
        ]
        if len(candidates) == 1:
            remap[key] = candidates[0]
            reused.add(key)
        else:
            name = "prior-" + sha256(key.encode()).hexdigest()[:32]
            while name in occupied:
                name = "prior-" + sha256(name.encode()).hexdigest()[:32]
            remap[key] = name
            occupied.add(name)

    drafts = [ClaimDraft.model_validate(c.model_dump(include=set(ClaimDraft.model_fields))) for c in original]
    for key in sorted(selected - reused):
        claim = previous[key]
        fields = claim.model_dump(include=set(ClaimDraft.model_fields))
        fields.update(id=remap[key], related_claim_ids=[remap[k] for k in claim.related_claim_ids])
        drafts.append(ClaimDraft.model_validate(fields))
    claims = ground_claims(ModelDraft(claims=drafts), refs, records)
    return base.model_copy(update={
        "claims": claims, "cache_hit": False,
        "issue": "Review required. Added prior grounded cooking actions and their linked claims. "
                 "No previously excluded claims were restored.",
    }, deep=True)
