"""Manual CookSync sessions on immutable published recipe revisions."""

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import Field

from app.api.auth import Actor, Authenticated
from app.api.contracts import ApiId, private_response
from app.api.errors import PRIVATE_ERRORS, PrivateRoute
from app.api.recipes import RecipeAccess, recipe_access
from app.api.workflow import Pipeline, Workflow
from app.processing.cooksync.contracts import ManualCorrection, ManualObservation, SessionRecord, SessionView, Version
from app.processing.cooksync.service import append_observation, session_view
from app.processing.cooksync.tracker import Tracker
from app.processing.graph import CookGraphDocument
from app.processing.translation import translate_recipe
from app.schemas import ContractModel
from app.schemas.calibration import CalibrationBasis, CalibrationRef
from app.storage.calibrations import CalibrationRepository
from app.storage.cooking_sessions import CookingSessions
from app.storage.dynamodb import PersistenceConflict, PersistenceError
from app.storage.publication import PublishedRecipeMetadata

router = APIRouter(prefix="/cooking-sessions", tags=["cooksync"], route_class=PrivateRoute, responses=PRIVATE_ERRORS)


class StartSession(ContractModel):
    session_id: UUID
    recipe_id: ApiId
    revision_id: ApiId
    target: CalibrationRef | None = None


class RecordObservation(ContractModel):
    event_id: UUID
    version: Version
    observation: Annotated[ManualObservation | ManualCorrection, Field(discriminator="source")]


def _context(access: RecipeAccess, publication: PublishedRecipeMetadata) -> tuple[Tracker, CookGraphDocument]:
    graph = access.drafts.get_graph(publication.draft_id, publication.revision_id)
    validation = access.drafts.get_validation(publication.draft_id, publication.revision_id)
    if (graph is None or graph.id != publication.graph_id or validation is None
            or validation.status != "passed" or validation.graph_id != graph.id):
        raise PersistenceError("The pinned published procedure is unavailable")
    checkpoints = {item.claim_id for item in validation.checkpoints
                   if item.classification in {"visually_observable", "user_confirmation"}}
    return Tracker(graph, checkpoints), graph


def _pinned(actor: Actor, pipeline: Workflow, record: SessionRecord) -> tuple[PublishedRecipeMetadata, Tracker, CookGraphDocument]:
    access = recipe_access(pipeline, actor, record.recipe_id)
    publication = access.published(record.revision_id)
    if publication.id != record.publication_id or publication.graph_id != record.graph_id:
        raise PersistenceError("The pinned publication no longer matches the cooking session")
    return publication, *_context(access, publication)


def _view(record: SessionRecord, publication: PublishedRecipeMetadata, tracker: Tracker, graph: CookGraphDocument) -> SessionView:
    return private_response(session_view(
        tracker, record, publication.title,
        translate_recipe(record.revision_id, graph, publication.source_utensils, record.target),
    ))


@router.post("", response_model=SessionView, status_code=201)
def start(command: StartSession, actor: Authenticated, pipeline: Pipeline):
    access = recipe_access(pipeline, actor, command.recipe_id)
    repository = CookingSessions(pipeline.owner(actor.id))

    def existing_view(existing: SessionRecord) -> SessionView:
        target = CalibrationRef(utensil_id=existing.target.utensil_id, version=existing.target.version) if existing.target else None
        if (existing.recipe_id, existing.revision_id, target) != (command.recipe_id, command.revision_id, command.target):
            raise HTTPException(409, "This session ID is already in use.")
        return _view(existing, *_pinned(actor, pipeline, existing))

    try:
        existing = repository.get(command.session_id)
    except KeyError:
        pass
    else:
        return existing_view(existing)

    publication = access.published()
    if publication.revision_id != command.revision_id:
        raise HTTPException(409, "The published recipe changed. Open the latest recipe to start cooking.")
    tracker, graph = _context(access, publication)
    target = None
    if command.target:
        calibration = CalibrationRepository(pipeline.owner(actor.id)).current(command.target.utensil_id, command.target.version)
        if not calibration.confirmed:
            raise HTTPException(422, "Confirm the personal utensil calibration first.")
        target = CalibrationBasis.from_confirmed(calibration, actor.id)
    record = SessionRecord(
        id=command.session_id, cook_id=actor.id, recipe_id=command.recipe_id, revision_id=publication.revision_id,
        publication_id=publication.id, graph_id=publication.graph_id, target=target, created_at=datetime.now(timezone.utc),
    )
    try:
        repository.save(record)
    except PersistenceConflict:
        return existing_view(repository.get(command.session_id))
    return _view(record, publication, tracker, graph)


@router.get("/{session_id}", response_model=SessionView)
def get_session(session_id: UUID, actor: Authenticated, pipeline: Pipeline):
    record = CookingSessions(pipeline.owner(actor.id)).get(session_id)
    return _view(record, *_pinned(actor, pipeline, record))


@router.post("/{session_id}/observations", response_model=SessionView)
def observe(session_id: UUID, command: RecordObservation, actor: Authenticated, pipeline: Pipeline):
    repository = CookingSessions(pipeline.owner(actor.id))
    record = repository.get(session_id)
    publication, tracker, graph = _pinned(actor, pipeline, record)
    updated = append_observation(tracker, record, command.event_id, command.version, command.observation)
    if updated is not record:
        try:
            repository.save(updated, previous=record.version)
        except PersistenceConflict:
            latest = repository.get(session_id)
            # A concurrent request might have committed this exact observation.
            updated = append_observation(tracker, latest, command.event_id, command.version, command.observation)
            if updated is not latest:
                raise
    return _view(updated, publication, tracker, graph)
