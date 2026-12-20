"""Typed HTTP requests and private response projections."""

from datetime import datetime
from typing import Annotated, Literal, TypeVar

from pydantic import BaseModel, Field, StrictBool, StringConstraints, computed_field

from app.agents.contracts import ExtractedClaim
from app.agents.quantity_suggestions import StepIngredient, SuggestionState, step_ingredients
from app.processing.clarification import DraftRevision, ExpertAnswer
from app.processing.clarification.contracts import Wording
from app.processing.graph.contracts import ActionPrerequisites, ClaimNode, ProceduralEdge, StateTransition
from app.processing.evidence import ClarificationCandidate
from app.processing.orchestration import ProcessingFailure
from app.schemas import ContractId, ContractModel, EvidenceReference, ProcessingJobStatus, ProcessingStage
from app.schemas.calibration import SourceSelection
from app.storage.drafts import RecipeDraftMetadata
from app.storage.jobs import StoredProcessingJob
from app.storage.publication import PublicationApproval, PublishedRecipeMetadata

ApiId = Annotated[str, StringConstraints(min_length=1, max_length=180, strip_whitespace=True)]


class UploadRequest(ContractModel):
    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    file_size_bytes: int = Field(gt=0, strict=True)
    sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")


class UploadResponse(ContractModel):
    source_video_id: ContractId
    object_key: str
    url: str
    fields: dict[str, str]
    expires_in_seconds: int


class ConfirmUploadRequest(ContractModel):
    """The path's source ID identifies the server-owned upload intent."""


class OriginalMediaRequest(ContractModel):
    source_video_id: ApiId


class RecipeVideoMediaRequest(ContractModel):
    recipe_id: ApiId
    revision_id: ApiId | None = None


class EvidenceMediaRequest(RecipeVideoMediaRequest):
    evidence_id: ApiId


class PlaybackResponse(ContractModel):
    url: str
    expires_in_seconds: int


class StartRequest(ContractModel):
    retry: StrictBool = False
    external_ai_consent: StrictBool = False


class JobSummary(ContractModel):
    id: ContractId
    source_video_id: ContractId
    status: ProcessingJobStatus
    stage: ProcessingStage
    progress_percent: int
    attempt: int
    retryable: bool
    error_code: str | None
    error_message: str | None
    updated_at: datetime
    draft_available: bool

    @classmethod
    def from_stored(cls, stored: StoredProcessingJob, *, draft_available: bool):
        return cls.model_validate({
            **stored.job.model_dump(include=set(JobSummary.model_fields)), "draft_available": draft_available,
        })


class JobDetail(JobSummary):
    version: int
    stages: list[ProcessingStage]
    created_at: datetime
    extraction_available: bool

    @classmethod
    def from_stored(cls, stored: StoredProcessingJob, *, draft_available: bool):
        return cls(
            **JobSummary.from_stored(stored, draft_available=draft_available).model_dump(),
            version=stored.version, stages=stored.stages, created_at=stored.job.created_at,
            extraction_available=stored.extraction_artifact is not None,
        )


class AnswerRequest(ContractModel):
    answer: ExpertAnswer
    reason: Wording


class ReviewRequest(ContractModel):
    approved: StrictBool
    reason: Wording


class ApplyRequest(ContractModel):
    case_ids: list[ApiId] = Field(min_length=1, max_length=100)


class ApprovePublicationRequest(ContractModel):
    title: Wording
    source_utensils: list[SourceSelection] = Field(default_factory=list, max_length=50)


class PublishRequest(ContractModel):
    approval_id: ApiId


class ApprovalReceipt(ContractModel):
    id: ContractId
    draft_id: ContractId
    revision_id: ContractId
    approved_at: datetime

    @classmethod
    def from_record(cls, record: PublicationApproval) -> "ApprovalReceipt":
        return cls.model_validate(record, from_attributes=True)


class PublishedSummary(ContractModel):
    id: ContractId
    recipe_id: ContractId
    revision_id: ContractId
    source_video_id: ContractId
    title: str
    visibility: Literal["private"]
    published_at: datetime

    @classmethod
    def from_record(cls, record: PublishedRecipeMetadata) -> "PublishedSummary":
        return cls(recipe_id=record.draft_id, **record.model_dump(include=set(cls.model_fields) - {"recipe_id"}))


class RecipeSummary(ContractModel):
    recipe_id: ContractId
    source_video_id: ContractId
    current_revision_id: ContractId
    can_manage: bool
    published: PublishedSummary | None

    @classmethod
    def from_record(cls, meta: RecipeDraftMetadata, actor: str, published: PublishedRecipeMetadata | None):
        return cls(
            recipe_id=meta.draft_id, source_video_id=meta.source_video_id, current_revision_id=meta.current_revision_id,
            can_manage=meta.owner_id == actor, published=PublishedSummary.from_record(published) if published else None,
        )


class DraftRevisionResponse(DraftRevision):
    @computed_field
    @property
    def step_ingredients(self) -> list[StepIngredient]:
        return step_ingredients(self.extraction.claims)

    @computed_field
    @property
    def ready_for_publication_review(self) -> bool:
        return super().ready_for_publication_review


class CookingAction(ContractModel):
    claim: ExtractedClaim
    prerequisites: ActionPrerequisites
    checkpoint_ids: list[ContractId]
    parallel_action_ids: list[ContractId]
    transitions: list[StateTransition]


class SuggestionRequest(ContractModel):
    revision_id: ApiId
    provider: Literal["bedrock", "gemini"]
    model_id: str
    consent: StrictBool


class RecipeReader(ContractModel):
    suggestions: SuggestionState | None = None
    recipe: PublishedSummary
    nodes: list[ClaimNode]
    edges: list[ProceduralEdge]
    unresolved_candidates: list[ClarificationCandidate]


class CookingInstructions(ContractModel):
    reader: RecipeReader | None = None
    revision_id: ContractId
    entry_action_ids: list[ContractId]
    actions: list[CookingAction]
    step_ingredients: list[StepIngredient] = Field(default_factory=list)


class EvidenceItem(ContractModel):
    reference: EvidenceReference
    has_media: bool


T = TypeVar("T")


def private_response(value: T) -> T:
    """Project nested domain records without leaking S3 paths or raw provider failures."""
    if isinstance(value, EvidenceReference):
        return value.model_copy(update={"uri": None})
    if isinstance(value, ProcessingFailure):
        message = ("ValidationException: Operation not allowed" if value.error_type == "VisionAccessBlockedError"
                   else "The processing stage did not return usable evidence.")
        return value.model_copy(update={"message": message})
    if isinstance(value, BaseModel):
        return value.model_copy(update={
            name: private_response(getattr(value, name)) for name in type(value).model_fields
        })
    if isinstance(value, list):
        return [private_response(item) for item in value]
    if isinstance(value, dict):
        return {key: private_response(item) for key, item in value.items()}
    return value


def draft_response(revision: DraftRevision) -> DraftRevisionResponse:
    return private_response(DraftRevisionResponse.model_validate(revision, from_attributes=True))
