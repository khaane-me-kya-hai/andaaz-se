"""Private cookbook, Recipe Studio, and reviewed publication endpoints."""

from fastapi import APIRouter, HTTPException

from app.agents.quantity_suggestions import SuggestionState, missing_ingredients, suggest_batch, suggestion_failure
from app.api.auth import Authenticated
from app.api.relay import router as relay_router
from app.api.contracts import (
    AnswerRequest, ApiId, ApplyRequest, ApprovalReceipt, ApprovePublicationRequest, CookingAction,
    CookingInstructions, DraftRevisionResponse, EvidenceItem, PublishedSummary, PublishRequest,
    RecipeReader, RecipeSummary, ReviewRequest, SuggestionRequest, draft_response, private_response, step_ingredients,
)
from app.api.errors import PRIVATE_ERRORS, PrivateRoute
from app.api.recipes import RecipeAccess, recipe_access
from app.api.workflow import Pipeline
from app.processing.clarification import ClarificationCase
from app.processing.graph import CookGraphDocument, ProceduralCookGraph
from app.processing.graph.contracts import ClaimNode, EvidenceNode
from app.processing.verification import TacitVerifyResult
from app.storage.drafts import DynamoClarificationRepository
from app.storage.cooking_sessions import CookingSessions
from app.storage.calibrations import CalibrationRepository
from app.processing.cooksync.context import published_context
from app.processing.translation import translate_recipe
from app.schemas.calibration import CalibrationBasis
from app.processing.model_providers import provider_identity
from app.storage.quantity_suggestions import SuggestionCache
from app.storage.dynamodb import PersistenceConflict, PersistenceError
from app.processing.graphrag import RecipeQuestion, RecipeAnswer, answer_question, interpret, requested_quantity_scale

router = APIRouter(prefix="/recipes", tags=["recipes"], route_class=PrivateRoute, responses=PRIVATE_ERRORS)


@router.get("", response_model=list[RecipeSummary])
def list_recipes(actor: Authenticated, pipeline: Pipeline):
    drafts = DynamoClarificationRepository(pipeline.owner(actor.id))
    accessible = {meta.draft_id: RecipeAccess(drafts, actor, meta) for meta in drafts.list_recipes()}
    for recipe_id, owner_id in actor.reviewer_grants.items():
        if recipe_id not in accessible:
            granted = DynamoClarificationRepository(pipeline.owner(owner_id))
            meta = granted.get_metadata(recipe_id)
            if meta is not None:
                accessible[recipe_id] = RecipeAccess(granted, actor, meta)
    return [
        RecipeSummary.from_record(
            access.meta, actor.id, access.publication().get_published(access.meta.draft_id, actor_id=actor.id),
        )
        for access in sorted(accessible.values(), key=lambda item: item.meta.draft_id)
    ]


@router.get("/{recipe_id}/draft", response_model=DraftRevisionResponse)
def get_draft(recipe_id: ApiId, actor: Authenticated, pipeline: Pipeline, revision_id: ApiId | None = None):
    access = recipe_access(pipeline, actor, recipe_id)
    revision = access.drafts.get_revision(recipe_id, revision_id or access.meta.current_revision_id)
    if revision is None:
        raise KeyError("Draft revision not found")
    return draft_response(revision)


@router.get("/{recipe_id}/validation", response_model=TacitVerifyResult)
def get_validation(recipe_id: ApiId, actor: Authenticated, pipeline: Pipeline, revision_id: ApiId | None = None):
    access = recipe_access(pipeline, actor, recipe_id)
    result = access.drafts.get_validation(recipe_id, revision_id or access.meta.current_revision_id)
    if result is None:
        raise KeyError("Validation report not found")
    return private_response(result)


@router.get("/{recipe_id}/clarifications", response_model=list[ClarificationCase])
def list_clarifications(recipe_id: ApiId, actor: Authenticated, pipeline: Pipeline, pending_only: bool = True):
    access = recipe_access(pipeline, actor, recipe_id)
    cases = access.drafts.pending_requests(recipe_id) if pending_only else access.drafts.list_cases(recipe_id)
    return private_response(cases)


@router.post("/{recipe_id}/revisions/{revision_id}/clarifications/{case_id}/answer", response_model=ClarificationCase)
def submit_answer(
    recipe_id: ApiId, revision_id: ApiId, case_id: ApiId, request: AnswerRequest, actor: Authenticated, pipeline: Pipeline,
):
    service = recipe_access(pipeline, actor, recipe_id).clarification()
    return private_response(service.submit_answer(
        recipe_id, revision_id, case_id, actor_id=actor.id, answer=request.answer, reason=request.reason,
    ))


@router.post("/{recipe_id}/revisions/{revision_id}/clarifications/{case_id}/review", response_model=ClarificationCase)
def review_answer(
    recipe_id: ApiId, revision_id: ApiId, case_id: ApiId, request: ReviewRequest, actor: Authenticated, pipeline: Pipeline,
):
    service = recipe_access(pipeline, actor, recipe_id).clarification()
    return private_response(service.review_answer(
        recipe_id, revision_id, case_id, actor_id=actor.id, approved=request.approved, reason=request.reason,
    ))


@router.post("/{recipe_id}/revisions/{revision_id}/corrections", response_model=DraftRevisionResponse)
def apply_corrections(
    recipe_id: ApiId, revision_id: ApiId, request: ApplyRequest, actor: Authenticated, pipeline: Pipeline,
):
    service = recipe_access(pipeline, actor, recipe_id).clarification()
    return draft_response(service.apply_approved(recipe_id, revision_id, request.case_ids, actor_id=actor.id))


@router.get("/{recipe_id}/published", response_model=PublishedSummary)
def get_published(recipe_id: ApiId, actor: Authenticated, pipeline: Pipeline):
    return PublishedSummary.from_record(recipe_access(pipeline, actor, recipe_id).published())


def _graph(access: RecipeAccess, revision_id: str | None) -> tuple[str, CookGraphDocument]:
    revision_id = revision_id or access.published().revision_id
    graph = access.drafts.get_graph(access.meta.draft_id, revision_id)
    if graph is None:
        raise KeyError("CookGraph revision not found")
    return revision_id, graph


@router.get("/{recipe_id}/graph", response_model=CookGraphDocument)
def get_graph(recipe_id: ApiId, actor: Authenticated, pipeline: Pipeline, revision_id: ApiId | None = None):
    return private_response(_graph(recipe_access(pipeline, actor, recipe_id), revision_id)[1])


@router.get("/{recipe_id}/evidence", response_model=list[EvidenceItem])
def get_evidence(recipe_id: ApiId, actor: Authenticated, pipeline: Pipeline, revision_id: ApiId | None = None):
    _, document = _graph(recipe_access(pipeline, actor, recipe_id), revision_id)
    return [
        EvidenceItem(reference=private_response(node.reference), has_media=node.reference.uri is not None)
        for node in document.nodes if isinstance(node, EvidenceNode)
    ]


def _suggestions(access, publication, config, graph, nodes, request: SuggestionRequest | None = None):
    cache = SuggestionCache(access.drafts.owner, publication.draft_id, publication.revision_id)
    cached, version = cache.read()
    if cached and cached.status in {"ready", "pending"}:
        return cached
    if not access.is_owner:
        return None
    claims = [node.claim for node in nodes]
    missing = missing_ingredients(claims, graph)
    if not missing:
        return None
    provider, model_id = provider_identity(config)
    # A configured Gemini key permits a separate owner-selected retry only after failure.
    # The normal provider and the processing pipeline are never changed.
    retry_model = (config.gemini_model if provider == "bedrock" and config.gemini_api_key
                 and config.gemini_api_key.get_secret_value().strip() else None)
    alternate = retry_model if cached else None
    if request and request.provider == "gemini" and alternate:
        config = config.model_copy(update={"ai_provider": "gemini"})
        provider, model_id = provider_identity(config)
    state = SuggestionState(status="failed" if cached else "available", provider=provider,
                            model_id=model_id, missing=missing, gemini_retry_model=alternate,
                            failure=cached.failure if cached else None)
    if request is None:
        return state
    if not request.consent or (request.provider, request.model_id) != (provider, model_id):
        raise HTTPException(409, "Confirm the current processing provider before requesting estimates.")
    state.status = "pending"
    state.failure = None
    state.gemini_retry_model = None
    try:
        lease = cache.save(state, version)
    except PersistenceConflict:
        return cache.read()[0]
    try:
        state.batch = suggest_batch(config, publication.title, claims, missing)
        state.status = "ready"
    except Exception as error:
        state.status = "failed"
        state.failure = suggestion_failure(error, provider)
        if provider == "bedrock":
            state.gemini_retry_model = retry_model
    cache.save(state, lease)
    return state


@router.post("/{recipe_id}/quantity-suggestions", response_model=SuggestionState | None)
def generate_suggestions(recipe_id: ApiId, request: SuggestionRequest, actor: Authenticated, pipeline: Pipeline):
    access = recipe_access(pipeline, actor, recipe_id)
    if not access.is_owner:
        raise PermissionError
    publication = access.published()
    if request.revision_id != publication.revision_id:
        raise HTTPException(409, "The published recipe changed. Reload before requesting estimates.")
    _, document = _graph(access, publication.revision_id)
    return _suggestions(access, publication, pipeline.config, ProceduralCookGraph(document),
                        [node for node in document.nodes if isinstance(node, ClaimNode)], request)


@router.get("/{recipe_id}/instructions", response_model=CookingInstructions)
def get_instructions(recipe_id: ApiId, actor: Authenticated, pipeline: Pipeline, include_reader: bool = False):
    access = recipe_access(pipeline, actor, recipe_id)
    publication = access.published()
    revision_id, document = _graph(access, publication.revision_id)
    graph = ProceduralCookGraph(document)
    nodes = [node for node in document.nodes if isinstance(node, ClaimNode)]
    claims = [node.claim for node in nodes if node.claim.kind == "action"]
    claims.sort(key=lambda claim: (claim.start_seconds is None, claim.start_seconds or 0, claim.id))
    suggestions = None
    if include_reader:
        try:
            suggestions = _suggestions(access, publication, pipeline.config, graph, nodes)
        except PersistenceError:
            # The optional cache must not prevent reading a published recipe.
            suggestions = SuggestionState(status="unavailable", provider="", model_id="", missing=[])
    return private_response(CookingInstructions(
        reader=RecipeReader(
            recipe=PublishedSummary.from_record(publication), nodes=nodes, suggestions=suggestions,
            edges=[edge for edge in document.edges if edge.relation == "has_quantity"],
            unresolved_candidates=document.unresolved_candidates,
        ) if include_reader else None,
        step_ingredients=step_ingredients([node.claim for node in nodes]),
        revision_id=revision_id, entry_action_ids=[claim.id for claim in graph.entry_actions()],
        actions=[
            CookingAction(
                claim=claim, prerequisites=graph.prerequisites(claim.id),
                checkpoint_ids=[item.id for item in graph.checkpoints(claim.id)],
                parallel_action_ids=[item.id for item in graph.parallel_actions(claim.id)],
                transitions=graph.permitted_transitions(claim.id),
            )
            for claim in claims
        ],
    ))


@router.post("/{recipe_id}/revisions/{revision_id}/publication-approval", response_model=ApprovalReceipt)
def approve_publication(
    recipe_id: ApiId, revision_id: ApiId, request: ApprovePublicationRequest, actor: Authenticated, pipeline: Pipeline,
):
    service = recipe_access(pipeline, actor, recipe_id).publication()
    return ApprovalReceipt.from_record(service.approve(
        recipe_id, revision_id, actor_id=actor.id, title=request.title, source_utensils=tuple(request.source_utensils),
    ))


@router.post("/{recipe_id}/revisions/{revision_id}/publish", response_model=PublishedSummary)
def publish_recipe(
    recipe_id: ApiId, revision_id: ApiId, request: PublishRequest, actor: Authenticated, pipeline: Pipeline,
):
    service = recipe_access(pipeline, actor, recipe_id).publication()
    return PublishedSummary.from_record(service.publish(recipe_id, revision_id, request.approval_id, actor_id=actor.id))

@router.post("/{recipe_id}/ask", response_model=RecipeAnswer)
def ask_recipe(recipe_id: ApiId, request: RecipeQuestion, actor: Authenticated, pipeline: Pipeline):
    """Answer against a validated published revision and optional owner session."""
    session = None
    if request.session_id is not None:
        try:
            session = CookingSessions(pipeline.owner(actor.id)).get(request.session_id)
        except KeyError:
            raise HTTPException(404, "Cooking session not found.") from None
        if session.recipe_id != recipe_id:
            raise HTTPException(404, "Cooking session not found.")
    requested_revision = request.revision_id or (session.revision_id if session else None)
    access = recipe_access(pipeline, actor, recipe_id)
    publication = access.published(requested_revision)
    revision_id = publication.revision_id
    if session is not None and (
        session.recipe_id != recipe_id or session.revision_id != revision_id
        or session.publication_id != publication.id or session.graph_id != publication.graph_id
    ):
        raise HTTPException(409, "The cooking session is pinned to a different published recipe.")
    try:
        graph, _, tracker = published_context(access, publication)
    except PersistenceError:
        raise HTTPException(409, "The published recipe evidence is unavailable.") from None
    target = session.target if session else None
    if target is None and request.target_utensil is not None:
        try:
            calibration = CalibrationRepository(pipeline.owner(actor.id)).current(
                request.target_utensil.utensil_id, request.target_utensil.version,
            )
        except KeyError:
            raise HTTPException(404, "Utensil calibration not found.") from None
        try:
            target = CalibrationBasis.from_confirmed(calibration, actor.id)
        except ValueError:
            raise HTTPException(409, "The utensil calibration is not confirmed.") from None
    translation = None
    if interpret(request.question) == "quantity":
        scale = requested_quantity_scale(request.question) or request.quantity_scale
        translation = translate_recipe(
            revision_id, graph, publication.source_utensils, target, quantity_scale=scale,
        )
    return private_response(answer_question(
        request.question, recipe_id, revision_id, graph, session=session, tracker=tracker if session else None,
        language=request.language, translation=translation, related_claim_id=request.related_claim_id,
    ))


router.include_router(relay_router)
