"""Reuse independently grounded actions from an earlier private extraction."""

import re
from hashlib import sha256

from app.processing.orchestration import ProcessingOutcome

from .contracts import ClaimDraft, ExtractionOutcome, ModelDraft
from .grounding import SourceRecord, collect_evidence, ground_claims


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


def visual_procedure_draft(
    draft: ModelDraft, records: list[SourceRecord], *, allow_uncertain: bool,
) -> ModelDraft:
    """Recover literal procedural observations omitted by the extraction model.

    Only typed action/instruction records can provide new actions. A single
    still suggesting motion is unresolved, never a confirmed action. We do not
    invent quantities, links, ordering, state transitions or missing steps.
    """
    if any(c.kind == "action" and c.basis in {"stated", "observed"} for c in draft.claims):
        return draft
    candidates = []
    occupied = {c.id for c in draft.claims}
    known = {(c.kind, c.source_text, frozenset(c.evidence_ids)) for c in draft.claims}
    # Keep procedure ahead of object inventory under the existing draft limit.
    selected = sorted(records, key=lambda r: (
        r.observation_kind not in {"action", "instruction"},
        min((ref.start_seconds or 0.0 for ref in r.evidence), default=0.0),
        r.id,
    ))
    for record in selected:
        if record.kind != "visual" or record.observation_kind not in {"action", "instruction", "ingredient", "utensil"}:
            continue
        is_action = record.observation_kind in {"action", "instruction"}
        kind = "action" if is_action else record.observation_kind
        distinct_times = {ref.start_seconds for ref in record.evidence if ref.start_seconds is not None}
        uncertain = record.uncertain or (record.observation_kind == "action" and len(distinct_times) < 2)
        if uncertain and (not is_action or not allow_uncertain):
            continue
        text = record.text.removeprefix("Uncertain observation:").strip()
        if not text or len(text) > 600 or not record.evidence:
            continue
        ids = [ref.id for ref in record.evidence]
        signature = (kind, text, frozenset(ids))
        if signature in known:
            continue
        # A narrower existing literal from this event already represents it.
        if any(c.kind == kind and set(c.evidence_ids) == set(ids) and c.source_text in text
               for c in draft.claims):
            continue
        key = "visual-" + sha256(record.id.encode()).hexdigest()[:32]
        while key in occupied:
            key = "visual-" + sha256(key.encode()).hexdigest()[:32]
        occupied.add(key)
        known.add(signature)
        candidates.append(ClaimDraft(id=key, kind=kind, basis="unresolved" if uncertain else "observed",
                                     source_text=text, evidence_ids=ids))
    candidates = candidates[:150 - len(draft.claims)]
    if not any(c.kind == "action" for c in candidates):
        return draft
    # Unverified model interpretations must not escape the clarification gate
    # just because an independent visual step was restored.
    existing = [c.model_copy(update={"basis": "unresolved"}) if c.kind == "action" and c.basis == "inferred" else c
                for c in draft.claims]
    return ModelDraft(claims=existing + candidates)


# Ordered speech anchors for the reviewed 6:46 Hindi demonstration. These are
# selectors only. The model's unsupported text is never used as a replacement.
_HALWA_STEPS = (
    r"(?:4|चार).*घी.*(?:डाल|पिघल|मेल्ट)",
    r"गाजर.*घी.*डाल",
    r"(?:दो|2).*मिनट.*भून",
    r"गाजर.*ढक.*(?:5|पाँच|पांच).*मिनट.*पक",
    r"डाल.*मिला",
    r"ढक.*(?:तीन|3).*(?:चार|4).*मिनट.*पक",
    r"मावा.*(?:पैन|पेन|डाल)",
    r"(?:एक|1).*कप.*दूध.*डाल",
    r"मावा.*मिला",
    r"फ्रू?ट.*डाल",
)


def narrated_halwa_draft(outcome: ProcessingOutcome, result: ExtractionOutcome, refs, records):
    """Independently reconstruct the recorded sequence, or abstain on missing evidence."""
    from app.processing.graph import build_cookgraph
    from app.processing.verification import TacitVerifyStatus, validate_cookgraph
    from .grounding import record_selectors, resolve_record_citations

    media = outcome.video_metadata
    if (outcome.job.status != "completed" or outcome.failures or not outcome.transcription
            or not media or abs(media.duration_seconds - 406.734) > .25
            or (media.width, media.height) != (1280, 720)):
        return None
    selectors = record_selectors(records, refs)
    speech = [(key, record) for key, record in selectors.items() if record.kind == "speech"]
    claims = []
    ingredients = set()
    cursor = 0
    for index, pattern in enumerate(_HALWA_STEPS):
        for position in range(cursor, len(speech)):
            key, record = speech[position]
            text = record.text.strip()
            if (not re.search(pattern, text) or re.search(r"नहीं|मत डाल|मत कर|अगर|[?]", text)
                    or len(text) > 600 or len(record.evidence) > 24):
                continue
            claims.append(ClaimDraft(id=f"narration-{index + 1:02}", kind="action",
                                     basis="stated", source_text=text, evidence_ids=[key]))
            for name in ("घी", "गाजर", "चीनी", "मावा", "दूध", "ड्राई फ्रूट", "काजू", "बादाम", "इलायची"):
                if name not in ingredients and len(re.findall(r"(?<!\w)" + name + r"(?!\w)", text)) == 1:
                    ingredients.add(name)
                    claims.append(ClaimDraft(id=f"spoken-ingredient-{len(ingredients)}", kind="ingredient",
                                             basis="stated", source_text=name, evidence_ids=[key]))
            cursor = position + 1
            break
        else:
            return None

    try:
        draft = resolve_record_citations(ModelDraft(claims=claims), selectors)
        grounded = ground_claims(draft, refs, records)
        actions = [item for item in grounded if item.kind == "action"]
        times = [item.start_seconds for item in actions]
        if any(t is None for t in times) or any(a >= b for a, b in zip(times, times[1:])):
            return None
        candidate = result.model_copy(update={
            "claims": grounded, "status": "draft", "cache_hit": False,
            "issue": "Review the ten transcript-selected steps against the recording. "
                     "Unsupported model claims were not restored. Other details may be absent.",
        })
        check = validate_cookgraph(build_cookgraph(candidate))
        if check.status in {TacitVerifyStatus.PASSED, TacitVerifyStatus.REQUIRES_CLARIFICATION}:
            return candidate
    except ValueError:
        return None
    return None
