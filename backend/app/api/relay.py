"""Private, publication-specific invitations to suggest edits after cooking."""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field, StrictBool

from app.api.auth import Authenticated
from app.api.contracts import ApiId
from app.api.errors import PRIVATE_ERRORS, PrivateRoute
from app.api.recipes import recipe_access
from app.api.workflow import Pipeline
from app.processing.clarification.contracts import (
    AnswerSubmission, ClarificationCase, ClarificationLifecycle, QuantityAnswer, WordingAnswer, Wording,
)
from app.processing.clarification.corrections import plan_correction
from app.processing.cooksync.context import published_context
from app.processing.graph import ProceduralCookGraph
from app.processing.graph.contracts import ClaimNode, stable_id
from app.processing.verification import ExpertClarificationRequest
from app.schemas import ContractModel
from app.storage.artifacts import token
from app.storage.cooking_sessions import CookingSessions
from app.storage.dynamodb import ABSENT

router = APIRouter(route_class=PrivateRoute, responses=PRIVATE_ERRORS)


class Invitation(ContractModel):
    publication_id: ApiId
    version: int = Field(ge=0, strict=True)
    enabled: StrictBool


class Proposal(ContractModel):
    publication_id: ApiId
    session_id: UUID
    claim_id: ApiId
    text: Wording
    reason: Wording
    consent: StrictBool


def _scope(actor, pipeline, recipe_id):
    access = recipe_access(pipeline, actor, recipe_id)
    publication = access.published()
    owner = access.drafts.owner
    key = "RELAY#" + token(publication.id)
    row = owner.table.get(owner.pk, key)
    return access, publication, owner, key, row


@router.get("/{recipe_id}/relay")
def relay(recipe_id: ApiId, actor: Authenticated, pipeline: Pipeline):
    access, pub, _, _, row = _scope(actor, pipeline, recipe_id)
    graph, _, _ = published_context(access, pub)
    choices = [{"id": n.claim.id, "kind": n.claim.kind, "text": n.claim.source_text}
               for n in graph.nodes if isinstance(n, ClaimNode)
               and n.claim.kind in {"quantity", "action", "ingredient", "checkpoint"} and n.claim.evidence_ids]
    return dict(publication_id=pub.id, revision_id=pub.revision_id, owner=access.is_owner,
                enabled=bool(row and row["relay_enabled"]), version=row["write_version"] if row else 0,
                current=access.meta.current_revision_id == pub.revision_id, choices=choices)


@router.post("/{recipe_id}/relay/invitation")
def invite(recipe_id: ApiId, request: Invitation, actor: Authenticated, pipeline: Pipeline):
    access, pub, owner, key, row = _scope(actor, pipeline, recipe_id)
    if not access.is_owner:
        raise PermissionError()
    if pub.id != request.publication_id or request.version != (row["write_version"] if row else 0):
        raise HTTPException(409, "Reload the current invitation.")
    if row and row["relay_enabled"] == request.enabled:
        return {"version": request.version}
    owner.table.commit(owner.table.put(
        {"PK": owner.pk, "SK": key, "relay_enabled": request.enabled, "write_version": request.version + 1},
        "write_version = :v" if row else ABSENT, {":v": request.version} if row else None))
    return {"version": request.version + 1}


@router.post("/{recipe_id}/relay/proposals")
def propose(recipe_id: ApiId, request: Proposal, actor: Authenticated, pipeline: Pipeline):
    access, pub, owner, key, row = _scope(actor, pipeline, recipe_id)
    if not request.consent or not row or not row["relay_enabled"]:
        raise PermissionError()
    session = CookingSessions(pipeline.owner(actor.id)).get(request.session_id)
    if (pub.id != request.publication_id or session.recipe_id != recipe_id or session.publication_id != pub.id
            or session.graph_id != pub.graph_id or session.revision_id != pub.revision_id
            or access.meta.current_revision_id != pub.revision_id):
        raise HTTPException(409, "The session must match the current publication and draft.")
    document, _, tracker = published_context(access, pub)
    progress = tracker.replay(session.events)
    if progress.status not in {"completed", "abandoned"}:
        raise HTTPException(409, "Finish or end the session before sharing.")
    draft = access.clarification().get_draft(recipe_id, actor_id=actor.id)
    if draft.current_revision_id != pub.revision_id:
        raise HTTPException(409, "The draft changed.")
    claim = next((c for c in draft.current_revision.extraction.claims if c.id == request.claim_id), None)
    if not claim or claim.kind not in {"quantity", "action", "ingredient", "checkpoint"}:
        raise HTTPException(422, "Select an editable recipe detail.")
    refs = [e for e in ProceduralCookGraph(document).evidence_for(claim.id)
            if e.id in claim.evidence_ids and e.source_id == document.source_video_id]
    if not refs or claim.source_text.strip() == request.text:
        raise HTTPException(422, "Choose a sourced detail and provide a change.")
    kind = "observable_cue" if claim.kind == "checkpoint" else claim.kind
    answer = QuantityAnswer(kind=kind, text=request.text) if kind == "quantity" else WordingAnswer(kind=kind, text=request.text)
    proposal_id = stable_id("relay", [pub.id, str(session.id), actor.id, claim.id, request.text, request.reason])
    existing = next((c for c in draft.cases if c.request.id == proposal_id), None)
    if existing:
        return {"id": existing.id, "status": existing.status}
    if any(c.revision_id == pub.revision_id and c.request.claim_id == claim.id and c.status in {"answered", "approved"}
           for c in draft.cases):
        raise HTTPException(409, "This detail already has a proposal under review.")
    question = ExpertClarificationRequest(
        id=proposal_id, question="Recipe Relay · Review this suggested change", claim_id=claim.id,
        source_text=claim.source_text, evidence=refs[:3],
        context=f"Cook reported a change after a {progress.status} session. Original references are for comparison.",
        expected_answer_type=kind if kind in {"quantity", "observable_cue"} else "procedure")
    submission = AnswerSubmission(id=stable_id("relay-answer", proposal_id), expert_id=actor.id,
                                  submitted_at=datetime.now(timezone.utc), reason=request.reason, answer=answer)
    case = ClarificationCase(id=stable_id("relay-case", proposal_id), revision_id=pub.revision_id,
                             request=question, submission=submission, status=ClarificationLifecycle.ANSWERED)
    plan_correction(draft.current_revision.extraction, case, submission)
    access.drafts.append_relay(draft, case, pub, row["write_version"])
    return {"id": case.id, "status": case.status}
