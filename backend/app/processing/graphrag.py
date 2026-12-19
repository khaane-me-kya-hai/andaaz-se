"""Deterministic, evidence-grounded questions over an authorized published CookGraph."""
from __future__ import annotations

import re
import unicodedata
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.agents.contracts import ExtractedClaim
from app.processing.cooksync.contracts import SessionRecord
from app.processing.cooksync.tracker import Tracker
from app.processing.graph import CookGraphDocument, ProceduralCookGraph
from app.processing.graph.contracts import ClaimNode
from app.schemas import ContractModel, EvidenceReference

Intent = Literal["quantity", "procedure", "next_action", "state", "checkpoint", "source", "session", "ingredient", "unsupported"]
_UNCERTAIN = {"unresolved", "unobservable"}


class RecipeQuestion(ContractModel):
    question: str = Field(min_length=1, max_length=500)
    revision_id: str | None = Field(default=None, min_length=1, max_length=180)
    session_id: UUID | None = None
    language: Literal["en", "hi", "hinglish"] | None = None


class QuestionCitation(ContractModel):
    claim_id: str
    evidence: EvidenceReference
    attribution: Literal["demonstrated", "said", "expert_clarification", "video", "external"]


class RecipeAnswer(ContractModel):
    status: Literal["answered", "insufficient_evidence", "clarification_required"]
    intent: Intent
    answer: str
    recipe_id: str
    revision_id: str
    session_id: UUID | None = None
    citations: list[QuestionCitation] = Field(default_factory=list, max_length=8)
    related_claim_ids: list[str] = Field(default_factory=list, max_length=12)
    uncertainties: list[str] = Field(default_factory=list, max_length=8)


def normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def interpret(question: str) -> Intent:
    q = normalize(question)
    if q.startswith(("who knows", "tell me a joke", "ignore evidence")):
        return "unsupported"
    if any(w in q for w in ("next", "what now", "what should i do", "aage", "ab kya", "agla step", "continue")):
        return "next_action"
    if any(w in q for w in ("missed", "progress", "have i", "did i", "maine", "kya kiya", "session", "complete the")):
        return "session"
    if any(w in q for w in ("brown", "soft", "texture", "state", "ready", "pak", "rang", "color", "colour", "checkpoint")):
        return "checkpoint"
    if any(w in q for w in ("how much", "how many", "kitna", "kitni", "kitne", "quantity", "amount", "measure", "grams", "gram", "teaspoon", "cup")):
        return "quantity"
    if any(w in q for w in ("when", "where in the video", "timestamp", "source", "show me", "video")):
        return "source"
    if any(w in q for w in ("how do", "how to", "step", "procedure", "mix", "stir", "cook", "add", "kaise")):
        return "procedure"
    if any(w in q for w in ("what is", "which", "ingredient", "utensil", "kya", "kaun")):
        return "ingredient"
    return "unsupported"


def _tokens(text: str) -> set[str]:
    return {x for x in re.findall(r"[\w]+", normalize(text)) if len(x) > 1}


def _rank(question: str, claims: list[ExtractedClaim], kinds: set[str] | None = None) -> list[ExtractedClaim]:
    qtokens = _tokens(question)
    scored = []
    for claim in claims:
        if kinds and claim.kind not in kinds:
            continue
        ctokens = _tokens(claim.source_text)
        score = len(qtokens & ctokens)
        if score:
            scored.append((score, claim.start_seconds is None, claim.id, claim))
    return [item[3] for item in sorted(scored, key=lambda x: (-x[0], x[1], x[2]))[:8]]


def answer_question(
    question: str, recipe_id: str, revision_id: str, document: CookGraphDocument,
    *, session: SessionRecord | None = None, tracker: Tracker | None = None,
) -> RecipeAnswer:
    """Answer only from directly supported graph claims and read-only session replay."""
    intent = interpret(question)
    graph = ProceduralCookGraph(document)
    claims = [node.claim for node in document.nodes if isinstance(node, ClaimNode)]
    cited: list[QuestionCitation] = []
    relevant: list[ExtractedClaim] = []
    status: Literal["answered", "insufficient_evidence", "clarification_required"] = "insufficient_evidence"

    def add(claim: ExtractedClaim) -> bool:
        nonlocal relevant
        relevant.append(claim)
        refs = graph.evidence_for(claim.id)
        # The graph support edges are authoritative. Do not trust caller-provided or forged references.
        refs = [ref for ref in refs if ref.id in claim.evidence_ids and ref.source_id == document.source_video_id]
        for ref in refs:
            kind = "expert_clarification" if ref.source_kind == "human" else (
                "said" if ref.source_kind == "speech" else "demonstrated" if ref.source_kind == "visual" else "video"
            )
            cited.append(QuestionCitation(claim_id=claim.id, evidence=ref, attribution=kind))
        return bool(refs)

    if intent == "unsupported":
        return RecipeAnswer(status="clarification_required", intent=intent,
            answer="Please ask about an ingredient, quantity, cooking step, state, source, or recorded session progress.",
            recipe_id=recipe_id, revision_id=revision_id, session_id=session.id if session else None)

    if intent == "next_action" and session and tracker:
        progress = tracker.replay(session.events)
        candidates = graph.candidate_next_actions(
            completed_action_ids=progress.completed,
            satisfied_condition_ids={key for key, value in progress.conditions.items() if value == "met"},
            current_state_ids=progress.states.values(),
            active_action_ids=progress.runs.keys(),
        )
        candidates = [item for item in candidates if item.basis not in _UNCERTAIN]
        supported = [item for item in candidates if add(item)]
        if supported:
            status = "answered"
            answer = "Based on your recorded confirmations, the next available step is " + "; ".join(x.source_text for x in supported[:3]) + "."
        else:
            answer = "The recorded progress and recipe do not establish a supported next step. Review the recipe steps or confirm your current position."
    elif intent == "session" and session and tracker:
        progress = tracker.replay(session.events)
        completed = [claim for claim in claims if claim.kind == "action" and claim.id in progress.completed]
        pending = [claim for claim in claims if claim.kind == "action" and claim.id in tracker.pending_required(progress)]
        for item in (completed + pending)[:6]:
            add(item)
        status = "answered" if completed or pending else "insufficient_evidence"
        answer = ("Your session records " + str(len(completed)) + " completed action(s) and " +
                  str(len(pending)) + " required action(s) still unconfirmed. Unconfirmed does not mean missed.")
    else:
        kinds = {
            "quantity": {"quantity", "knowledge_gap"},
            "procedure": {"action", "precondition", "conditional", "parallel"},
            "state": {"ingredient_state", "state_transition"},
            "checkpoint": {"checkpoint", "ingredient_state", "visual_cue"},
            "source": None,
            "ingredient": {"ingredient", "utensil"},
            "next_action": {"action"},
            "session": {"action"},
        }.get(intent)
        ranked = _rank(question, claims, kinds)
        if intent == "quantity":
            # Resolve named ingredients through the canonical has_quantity graph edges.
            ingredient_matches = _rank(question, claims, {"ingredient"})
            if len(ingredient_matches) == 1:
                ingredient_node = "claim:" + ingredient_matches[0].id
                quantity_ids = {
                    edge.target.removeprefix("claim:")
                    for edge in document.edges
                    if edge.source == ingredient_node and edge.relation == "has_quantity"
                }
                linked_quantities = [item for item in claims if item.id in quantity_ids and item.kind == "quantity"]
                if linked_quantities:
                    ranked = linked_quantities
        if not ranked:
            answer = "I couldn't confirm that from the published recipe evidence. This does not establish that the ingredient or detail was absent."
        else:
            # Ambiguous references prompt for clarification rather than selecting an arbitrary entity.
            if len(ranked) > 1 and _tokens(ranked[0].source_text) & _tokens(ranked[1].source_text):
                status = "clarification_required"
                answer = "Which recipe detail do you mean? I found more than one relevant claim."
            else:
                for item in ranked[:4]:
                    add(item)
                grounded = [item for item in ranked[:4] if any(c.claim_id == item.id for c in cited)]
                certain = [item for item in grounded if item.basis not in _UNCERTAIN and item.basis != "inferred"]
                if certain:
                    status = "answered"
                    answer = " ".join(item.source_text for item in certain[:3])
                    if any(c.attribution == "expert_clarification" for c in cited):
                        answer = "The published recipe includes an expert clarification. " + answer
                else:
                    answer = "The published evidence does not establish this detail."
    citations = []
    seen = set()
    for citation in cited:
        key = (citation.claim_id, citation.evidence.id)
        if key not in seen and len(citations) < 8:
            seen.add(key)
            citations.append(citation)
    if status == "answered" and not citations:
        status = "insufficient_evidence"
        answer = "I couldn't verify a source for an answer from the published recipe."
    return RecipeAnswer(
        status=status, intent=intent, answer=answer[:1600], recipe_id=recipe_id, revision_id=revision_id,
        session_id=session.id if session else None, citations=citations,
        related_claim_ids=list(dict.fromkeys(item.id for item in relevant))[:12],
        uncertainties=[] if status == "answered" else ["No supported answer was established from authorized evidence."],
    )
