"""Ingredient, action, graph, and validated recipe contracts."""

from decimal import Decimal
from enum import StrEnum

from pydantic import Field, field_validator, model_validator

from .base import Confidence, ContractId, ContractModel, MediaSeconds
from .evidence import EvidenceReference


class QuantityQualifier(StrEnum):
    EXACT = "exact"
    APPROXIMATE = "approximate"
    UNKNOWN = "unknown"


class Quantity(ContractModel):
    amount: Decimal | None = Field(default=None, ge=0)
    unit: str | None = None
    qualifier: QuantityQualifier = QuantityQualifier.UNKNOWN
    source_text: str | None = None

    @field_validator("amount")
    @classmethod
    def amount_must_be_finite(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("amount must be finite")
        return value

    @model_validator(mode="after")
    def quantity_must_match_qualifier(self) -> "Quantity":
        if self.qualifier == QuantityQualifier.UNKNOWN and (self.amount is not None or self.unit):
            raise ValueError("unknown quantities cannot contain a numeric amount or unit")
        if self.qualifier == QuantityQualifier.EXACT and self.amount is None:
            raise ValueError("exact quantities require an amount")
        if (
            self.qualifier == QuantityQualifier.APPROXIMATE
            and self.amount is None
            and not self.source_text
        ):
            raise ValueError("qualitative approximate quantities require source_text")
        return self


class ConfirmedUtensilCapacity(ContractModel):
    """Human-confirmed utensil capacity retained with its answer provenance."""

    id: ContractId
    utensil_name: str
    capacity: Quantity
    answer_id: ContractId
    question_id: ContractId
    approval_id: ContractId
    revision_id: ContractId
    target_id: ContractId
    evidence: list[EvidenceReference]


class IngredientState(ContractModel):
    id: ContractId
    ingredient_id: ContractId
    label: str
    description: str | None = None
    observed_at_seconds: MediaSeconds | None = None
    evidence: list[EvidenceReference] = Field(default_factory=list)


class Ingredient(ContractModel):
    id: ContractId
    name: str
    quantity: Quantity = Field(default_factory=Quantity)
    states: list[IngredientState] = Field(default_factory=list)
    initial_state_id: ContractId | None = None
    current_state_id: ContractId | None = None
    evidence: list[EvidenceReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def state_references_must_belong_to_ingredient(self) -> "Ingredient":
        state_ids = {state.id for state in self.states}
        if len(state_ids) != len(self.states):
            raise ValueError("ingredient state IDs must be unique")
        if any(state.ingredient_id != self.id for state in self.states):
            raise ValueError("each state must reference this ingredient ID")
        for state_id in (self.initial_state_id, self.current_state_id):
            if state_id is not None and state_id not in state_ids:
                raise ValueError("ingredient state references must exist in states")
        return self


class CookingAction(ContractModel):
    id: ContractId
    instruction: str
    start_seconds: MediaSeconds | None = None
    end_seconds: MediaSeconds | None = None
    ingredient_ids: list[ContractId] = Field(default_factory=list)
    input_state_ids: list[ContractId] = Field(default_factory=list)
    output_state_ids: list[ContractId] = Field(default_factory=list)
    depends_on_action_ids: list[ContractId] = Field(default_factory=list)
    condition: str | None = None
    parallel_group_id: ContractId | None = None
    duration_seconds: MediaSeconds | None = None
    temperature_value: Decimal | None = Field(default=None, ge=0)
    temperature_unit: str | None = None
    confidence: Confidence
    evidence: list[EvidenceReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def action_interval_must_be_valid(self) -> "CookingAction":
        if (
            self.start_seconds is not None
            and self.end_seconds is not None
            and self.end_seconds < self.start_seconds
        ):
            raise ValueError("end_seconds must be greater than or equal to start_seconds")
        return self


class CookGraphNodeKind(StrEnum):
    INGREDIENT = "ingredient"
    INGREDIENT_STATE = "ingredient_state"
    ACTION = "action"
    CONDITION = "condition"
    CHECKPOINT = "checkpoint"


class CookGraphRelation(StrEnum):
    USES = "uses"
    TRANSFORMS = "transforms"
    DEPENDS_ON = "depends_on"
    CONDITIONAL = "conditional"
    PARALLEL_WITH = "parallel_with"
    HAS_PRECONDITION = "has_precondition"
    COMPLETES_AT = "completes_at"
    PERMITS_NEXT = "permits_next"
    EXPECTS_STATE = "expects_state"


class CookGraphNode(ContractModel):
    id: ContractId
    kind: CookGraphNodeKind
    label: str
    entity_id: ContractId | None = None
    start_seconds: MediaSeconds | None = None
    end_seconds: MediaSeconds | None = None
    confidence: Confidence | None = None
    evidence: list[EvidenceReference] = Field(default_factory=list)
    provenance: str | None = None
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def node_interval_must_be_valid(self) -> "CookGraphNode":
        if (
            self.start_seconds is not None
            and self.end_seconds is not None
            and self.end_seconds < self.start_seconds
        ):
            raise ValueError("end_seconds must be greater than or equal to start_seconds")
        return self


class CookGraphEdge(ContractModel):
    id: ContractId
    source_node_id: ContractId
    target_node_id: ContractId
    relation: CookGraphRelation
    condition: str | None = None
    parallel_group_id: ContractId | None = None
    confidence: Confidence | None = None
    evidence: list[EvidenceReference] = Field(default_factory=list)
    provenance: str | None = None
    uncertain: bool = False
    metadata: dict[str, object] = Field(default_factory=dict)

    @model_validator(mode="after")
    def relation_metadata_must_be_present(self) -> "CookGraphEdge":
        if self.relation == CookGraphRelation.CONDITIONAL and not self.condition:
            raise ValueError("conditional edges require a condition")
        if self.relation == CookGraphRelation.PARALLEL_WITH and not self.parallel_group_id:
            raise ValueError("parallel edges require a parallel_group_id")
        return self


class CookGraph(ContractModel):
    id: ContractId
    nodes: list[CookGraphNode] = Field(default_factory=list)
    edges: list[CookGraphEdge] = Field(default_factory=list)
    draft_recipe_id: ContractId | None = None
    source_video_id: ContractId | None = None
    schema_version: int = Field(default=1, ge=1)

    @model_validator(mode="after")
    def edges_must_reference_graph_nodes(self) -> "CookGraph":
        node_ids = {node.id for node in self.nodes}
        if len(node_ids) != len(self.nodes):
            raise ValueError("CookGraph node IDs must be unique")
        edge_ids = [edge.id for edge in self.edges]
        if len(edge_ids) != len(set(edge_ids)):
            raise ValueError("CookGraph edge IDs must be unique")
        for edge in self.edges:
            if edge.source_node_id not in node_ids or edge.target_node_id not in node_ids:
                raise ValueError("CookGraph edges must reference existing node IDs")
        return self


class RecipeValidationStatus(StrEnum):
    VALIDATED = "validated"
    NEEDS_CLARIFICATION = "needs_clarification"
    REJECTED = "rejected"


class ValidatedRecipe(ContractModel):
    id: ContractId
    name: str
    description: str | None = None
    source_video_id: ContractId
    ingredients: list[Ingredient] = Field(default_factory=list)
    actions: list[CookingAction] = Field(default_factory=list)
    graph: CookGraph
    evidence: list[EvidenceReference] = Field(default_factory=list)
    validation_issue_ids: list[ContractId] = Field(default_factory=list)
    status: RecipeValidationStatus

    @model_validator(mode="after")
    def action_references_must_resolve(self) -> "ValidatedRecipe":
        ingredient_ids = [ingredient.id for ingredient in self.ingredients]
        action_ids = [action.id for action in self.actions]
        if len(ingredient_ids) != len(set(ingredient_ids)):
            raise ValueError("recipe ingredient IDs must be unique")
        if len(action_ids) != len(set(action_ids)):
            raise ValueError("recipe action IDs must be unique")
        known_actions = set(action_ids)
        if any(
            dependency_id not in known_actions
            for action in self.actions
            for dependency_id in action.depends_on_action_ids
        ):
            raise ValueError("action dependencies must reference actions in this recipe")
        known_ingredients = set(ingredient_ids)
        if any(
            ingredient_id not in known_ingredients
            for action in self.actions
            for ingredient_id in action.ingredient_ids
        ):
            raise ValueError("action ingredient references must resolve within this recipe")
        return self
