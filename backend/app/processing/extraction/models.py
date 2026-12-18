"""Draft extraction contracts; these are not validated recipes."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.processing.evidence import ClarificationCandidate, EvidenceAttempt, EventLineage
from app.schemas import (
    Confidence, ContractId, ContractModel, CookingAction, ConfirmedUtensilCapacity,
    EvidenceReference, GestureKind, Ingredient, Quantity, SpeechEvent, VisualEvent,
)

ProvenanceKind = Literal["observed", "narrated", "inferred", "uncertain", "human_confirmed"]


class IngredientClaim(ContractModel):
    id: ContractId
    name: str
    quantity: Quantity = Field(default_factory=Quantity)
    evidence_ids: list[ContractId] = Field(min_length=1)
    source_quote: str = Field(min_length=1)
    provenance: ProvenanceKind


class StateClaim(ContractModel):
    id: ContractId
    ingredient_id: ContractId
    label: str
    description: str | None = None
    evidence_ids: list[ContractId] = Field(min_length=1)
    source_quote: str = Field(min_length=1)
    provenance: ProvenanceKind
    observable: bool


class ActionClaim(ContractModel):
    id: ContractId
    instruction: str
    technique: str | None = None
    gesture: GestureKind | None = None
    ingredient_ids: list[ContractId] = Field(default_factory=list)
    input_state_ids: list[ContractId] = Field(default_factory=list)
    output_state_ids: list[ContractId] = Field(default_factory=list)
    depends_on_action_ids: list[ContractId] = Field(default_factory=list)
    condition: str | None = None
    parallel_group_id: ContractId | None = None
    confidence: Confidence
    evidence_ids: list[ContractId] = Field(min_length=1)
    source_quote: str = Field(min_length=1)
    provenance: ProvenanceKind


class CheckpointClaim(ContractModel):
    action_id: ContractId
    description: str
    expected_start_state_id: ContractId | None = None
    expected_result_state_id: ContractId | None = None
    permitted_next_action_ids: list[ContractId] = Field(default_factory=list)
    observable: bool
    requires_user_confirmation: bool
    confidence: Confidence
    evidence_ids: list[ContractId] = Field(min_length=1)
    source_quote: str = Field(min_length=1)
    provenance: ProvenanceKind


class ExtractionPayload(ContractModel):
    name: str = Field(min_length=1)
    name_evidence_ids: list[ContractId] = Field(min_length=1)
    name_source_quote: str = Field(min_length=1)
    description: str | None = None
    ingredients: list[IngredientClaim] = Field(default_factory=list)
    states: list[StateClaim] = Field(default_factory=list)
    actions: list[ActionClaim] = Field(default_factory=list)
    checkpoints: list[CheckpointClaim] = Field(default_factory=list)
    unresolved_gaps: list[str] = Field(default_factory=list)


class CookSyncCheckpoint(ContractModel):
    action_id: ContractId
    description: str
    expected_start_state_id: ContractId | None = None
    expected_result_state_id: ContractId | None = None
    permitted_next_action_ids: list[ContractId] = Field(default_factory=list)
    observable: bool
    requires_user_confirmation: bool
    confidence: Confidence
    evidence: list[EvidenceReference]
    source_quote: str
    provenance: ProvenanceKind
    human_answer_id: ContractId | None = None
    human_question_id: ContractId | None = None
    human_approval_id: ContractId | None = None
    revision_id: ContractId | None = None


class ClaimAnnotation(ContractModel):
    entity_id: ContractId
    provenance: ProvenanceKind
    source_quote: str
    evidence: list[EvidenceReference]
    human_answer_id: ContractId | None = None
    human_question_id: ContractId | None = None
    human_approval_id: ContractId | None = None
    revision_id: ContractId | None = None


class ActionDetail(ContractModel):
    action_id: ContractId
    technique: str | None = None
    gesture: GestureKind | None = None
    evidence: list[EvidenceReference]
    source_quote: str
    provenance: ProvenanceKind


class DraftRecipe(ContractModel):
    id: ContractId
    source_video_id: ContractId
    name: str
    name_is_inferred: bool = False
    description: str | None = None
    ingredients: list[Ingredient]
    actions: list[CookingAction]
    action_details: list[ActionDetail]
    checkpoints: list[CookSyncCheckpoint]
    claim_annotations: list[ClaimAnnotation]
    unresolved_gaps: list[str]
    clarification_candidates: list[ClarificationCandidate]
    evidence: list[EvidenceReference]
    original_speech_events: list[SpeechEvent]
    original_word_events: list[SpeechEvent]
    visual_events: list[VisualEvent]
    retrieval_attempts: list[EvidenceAttempt]
    aligned_event_lineage: list[EventLineage]
    revision_id: ContractId | None = None
    source_draft_id: ContractId | None = None
    revision_number: int = Field(default=1, ge=1)
    resolved_clarification_ids: list[ContractId] = Field(default_factory=list)
    utensil_capacities: list[ConfirmedUtensilCapacity] = Field(default_factory=list)

    @model_validator(mode="after")
    def references_resolve(self) -> "DraftRecipe":
        ingredients = {item.id for item in self.ingredients}
        actions = {item.id for item in self.actions}
        state_list = [state.id for item in self.ingredients for state in item.states]
        states = set(state_list)
        if len(ingredients) != len(self.ingredients) or len(actions) != len(self.actions):
            raise ValueError("draft ingredient and action IDs must be unique")
        if len(states) != len(state_list):
            raise ValueError("draft ingredient state IDs must be unique")
        if any(detail.action_id not in actions for detail in self.action_details):
            raise ValueError("action detail references unknown action ID")
        for action in self.actions:
            if not set(action.ingredient_ids) <= ingredients or not set(action.depends_on_action_ids) <= actions:
                raise ValueError("draft action references unknown ingredient or action IDs")
            if not set(action.input_state_ids + action.output_state_ids) <= states:
                raise ValueError("draft action references unknown ingredient states")
        for checkpoint in self.checkpoints:
            if checkpoint.action_id not in actions or not set(checkpoint.permitted_next_action_ids) <= actions:
                raise ValueError("checkpoint references unknown action IDs")
            if any(state_id is not None and state_id not in states for state_id in
                   (checkpoint.expected_start_state_id, checkpoint.expected_result_state_id)):
                raise ValueError("checkpoint references unknown states")
            if not checkpoint.observable and not checkpoint.requires_user_confirmation:
                raise ValueError("unobservable checkpoints require user confirmation")
        return self


class ExtractionResult(ContractModel):
    draft: DraftRecipe
    cache_hit: bool
    cache_key: str
    model_id: str
    model_invocations: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
