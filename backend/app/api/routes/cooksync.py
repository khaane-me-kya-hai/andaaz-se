"""Manual CookSync sessions on immutable published recipe revisions."""

import base64
import binascii
import hashlib
import json
from datetime import datetime, timezone
from typing import Annotated, Literal
from uuid import UUID

import cv2
import numpy as np
from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from app.api.auth import Actor, Authenticated
from app.api.contracts import ApiId, private_response
from app.api.errors import PRIVATE_ERRORS, PrivateRoute
from app.api.recipes import RecipeAccess, recipe_access
from app.api.workflow import Pipeline, Workflow
from app.core.config import Settings
from app.processing.cooksync.contracts import CameraFinding, CameraObservation, CameraPerception, ManualCorrection, ManualObservation, SessionRecord, SessionView, Version
from app.processing.cooksync.service import append_camera_observation, append_observation, reserve_camera_usage, session_view, settle_camera_usage
from app.processing.cooksync.tracker import InvalidProgress, Tracker
from app.processing.graph import CookGraphDocument
from app.processing.translation import translate_recipe
from app.processing.vision import VisionService
from app.processing.model_providers import provider_identity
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


class CameraFrameRequest(ContractModel):
    request_id: UUID
    version: Version
    image_base64: Annotated[str, Field(min_length=100, max_length=512_000)]
    content_type: Literal["image/jpeg"] = "image/jpeg"
    camera_processing_consent: Literal[True]
    provider_consent: Literal[True]


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise HTTPException(422, "The camera frame must be a valid JPEG image.")
    i = 2
    while i < len(data) - 4:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        i += 2
        if marker in {0xD8, 0xD9} or 0xD0 <= marker <= 0xD7:
            continue
        if i + 2 > len(data):
            break
        size = int.from_bytes(data[i:i + 2], "big")
        if size < 2 or i + size > len(data):
            break
        if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
            if size < 7:
                break
            return int.from_bytes(data[i + 5:i + 7], "big"), int.from_bytes(data[i + 3:i + 5], "big")
        i += size
    raise HTTPException(422, "The camera frame dimensions could not be read.")


def _decode_camera_image(encoded: str, config) -> tuple[bytes, np.ndarray]:
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "The camera frame encoding is invalid.") from None
    if len(raw) > config.cooksync_camera_max_image_bytes:
        raise HTTPException(413, "The camera frame exceeds the configured size limit.")
    width, height = _jpeg_dimensions(raw)
    if width < 160 or height < 90 or width > config.cooksync_camera_max_width or height > config.cooksync_camera_max_height:
        raise HTTPException(422, "The camera frame dimensions are outside the configured limits.")
    image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.shape[1] != width or image.shape[0] != height:
        raise HTTPException(422, "The camera frame could not be decoded.")
    return raw, image


def _context(access: RecipeAccess, publication: PublishedRecipeMetadata) -> tuple[Tracker, CookGraphDocument]:
    graph = access.drafts.get_graph(publication.draft_id, publication.revision_id)
    validation = access.drafts.get_validation(publication.draft_id, publication.revision_id)
    if (graph is None or graph.id != publication.graph_id or validation is None
            or validation.status != "passed" or validation.graph_id != graph.id):
        raise PersistenceError("The pinned published procedure is unavailable")
    checkpoints = {item.claim_id for item in validation.checkpoints
                   if item.classification in {"visually_observable", "user_confirmation"}}
    visual_checkpoints = {item.claim_id for item in validation.checkpoints
                          if item.classification == "visually_observable"}
    return Tracker(graph, checkpoints, camera_observable_checkpoints=visual_checkpoints), graph


def _pinned(actor: Actor, pipeline: Workflow, record: SessionRecord) -> tuple[PublishedRecipeMetadata, Tracker, CookGraphDocument]:
    access = recipe_access(pipeline, actor, record.recipe_id)
    publication = access.published(record.revision_id)
    if publication.id != record.publication_id or publication.graph_id != record.graph_id:
        raise PersistenceError("The pinned publication no longer matches the cooking session")
    return publication, *_context(access, publication)


def _view(record: SessionRecord, publication: PublishedRecipeMetadata, tracker: Tracker, graph: CookGraphDocument, config: Settings | None = None, quantity_scale: int = 1) -> SessionView:
    provider, model_id = provider_identity(config) if config is not None else ("bedrock", "amazon.nova-lite-v1:0")
    return private_response(session_view(
        tracker, record, publication.title,
        translate_recipe(record.revision_id, graph, publication.source_utensils, record.target, quantity_scale=quantity_scale),
        camera_enabled=bool(config and config.cooksync_camera_enabled), provider=provider, model_id=model_id,
        max_frames=config.cooksync_camera_max_frames_per_session if config else 8,
        max_requests=config.cooksync_camera_max_requests_per_session if config else 4,
        max_tokens=config.cooksync_camera_max_tokens_per_session if config else 1024,
        max_image_bytes=config.cooksync_camera_max_image_bytes if config else 384_000,
        max_width=config.cooksync_camera_max_width if config else 1280,
        max_height=config.cooksync_camera_max_height if config else 720,
        interval_seconds=config.cooksync_camera_interval_seconds if config else 5.0,
    ))


@router.post("", response_model=SessionView, status_code=201)
def start(command: StartSession, actor: Authenticated, pipeline: Pipeline):
    access = recipe_access(pipeline, actor, command.recipe_id)
    repository = CookingSessions(pipeline.owner(actor.id))

    def existing_view(existing: SessionRecord) -> SessionView:
        target = CalibrationRef(utensil_id=existing.target.utensil_id, version=existing.target.version) if existing.target else None
        if (existing.recipe_id, existing.revision_id, target) != (command.recipe_id, command.revision_id, command.target):
            raise HTTPException(409, "This session ID is already in use.")
        return _view(existing, *_pinned(actor, pipeline, existing), pipeline.config)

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
    return _view(record, publication, tracker, graph, pipeline.config)


@router.get("/{session_id}", response_model=SessionView)
def get_session(
    session_id: UUID, actor: Authenticated, pipeline: Pipeline,
    quantity_scale: int = Query(default=1, ge=1, le=4),
):
    record = CookingSessions(pipeline.owner(actor.id)).get(session_id)
    return _view(record, *_pinned(actor, pipeline, record), pipeline.config, quantity_scale)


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
    return _view(updated, publication, tracker, graph, pipeline.config)


@router.post("/{session_id}/camera-observations", response_model=SessionView)
def observe_camera(session_id: UUID, command: CameraFrameRequest, actor: Authenticated, pipeline: Pipeline):
    config = pipeline.config
    repository = CookingSessions(pipeline.owner(actor.id))
    record = repository.get(session_id)
    publication, tracker, graph = _pinned(actor, pipeline, record)
    if not config.cooksync_camera_enabled:
        raise HTTPException(503, "Camera perception is disabled for this deployment.")
    if not command.camera_processing_consent or not command.provider_consent:
        raise HTTPException(403, "Camera processing and external provider consent are required.")
    raw, _ = _decode_camera_image(command.image_base64, config)
    frame_hash = hashlib.sha256(raw).hexdigest()
    frame_id = "camera-" + frame_hash[:32]
    fingerprint = hashlib.sha256(json.dumps({
        "request": str(command.request_id), "frame": frame_hash, "version": command.version,
        "provider": provider_identity(config),
    }, sort_keys=True).encode()).hexdigest()
    prior = next((item for item in record.events if item.id == command.request_id), None)
    if prior:
        if prior.observation.source != "camera" or prior.observation.request_fingerprint != fingerprint:
            raise HTTPException(409, "This request ID is already in use.")
        return _view(record, publication, tracker, graph, config)
    progress = tracker.replay(record.events)
    if progress.status != "cooking":
        raise HTTPException(409, "Camera observations are available only during an active cooking session.")
    checkpoint_ids = sorted(tracker.manual_checkpoints)[:20]
    action_views = [tracker.action_view(action_id, progress) for action_id in tracker.actions]
    active_actions = [item for item in action_views if item.phase == "active"][:2]
    next_actions = [item for item in action_views if item.phase == "available"][:2]
    focus_actions = active_actions or next_actions
    evidence_refs = [ref for action in focus_actions for ref in tracker.evidence.get(action.id, [])][:8]
    context = {
        "recipe_title": publication.title,
        "current_actions": [{"id": item.id, "text": item.text} for item in focus_actions],
        "expected_checkpoints": [{"id": cp.id, "text": cp.text} for item in focus_actions
                                 for cp in item.checkpoints if cp.required][:12],
        "permitted_next_actions": [{"id": item.id, "text": item.text} for item in next_actions],
        "relevant_original_evidence": [{"kind": ref.source_kind, "start_seconds": ref.start_seconds,
                                        "excerpt": ref.excerpt} for ref in evidence_refs],
        "checkpoint_ids": checkpoint_ids,
        "instruction": "Report only directly visible candidate findings. Never claim a checkpoint is completed. Unknown or occluded details must remain uncertain.",
    }
    try:
        reserved = reserve_camera_usage(
            record, expected_version=command.version, request_id=command.request_id, frame_sha256=frame_hash,
            max_frames=config.cooksync_camera_max_frames_per_session,
            max_requests=config.cooksync_camera_max_requests_per_session,
            max_tokens=config.cooksync_camera_max_tokens_per_session,
            tokens_per_request=config.cooksync_camera_max_output_tokens,
        )
        repository.save(reserved, previous=record.version)
    except (InvalidProgress, PersistenceConflict) as exc:
        raise HTTPException(409, str(exc)) from None
    try:
        service = VisionService(
            config=config, cache_dir=".cache/cooksync-camera", max_frames=1, batch_size=1,
            max_requests=1, max_retries=0, max_output_tokens=config.cooksync_camera_max_output_tokens,
            external_ai_consent=command.provider_consent,
        )
        result = service.analyze_camera_image(
            raw, session_id=str(session_id), frame_id=frame_id, context=context,
            checkpoint_ids=checkpoint_ids, max_image_bytes=config.cooksync_camera_max_image_bytes,
        )
        findings = [CameraFinding(
            kind=item.kind, description=item.description, confidence=item.confidence,
            certainty="uncertain", frame_id=frame_id,
            candidate_checkpoint_ids=[cid for cid in item.candidate_checkpoint_ids if cid in checkpoint_ids],
            uncertainty=item.uncertainty,
        ) for item in result.observations]
        uncertainty = "No supported observable finding was returned." if not findings else None
        perception = CameraPerception(
            request_id=command.request_id, session_id=session_id, recipe_revision_id=record.revision_id,
            frame_id=frame_id, frame_sha256=frame_hash, findings=findings,
            provider=provider_identity(config)[0], model_id=provider_identity(config)[1],
            processed_at=datetime.now(timezone.utc), request_count=result.request_count,
            input_tokens=result.input_tokens, output_tokens=result.output_tokens,
            cache_hit=result.cache_hit, uncertainty=uncertainty,
        )
    except Exception:
        _settle_camera_reservation(repository, session_id, command.request_id, config, None, 1)
        raise HTTPException(503, "Camera perception is temporarily unavailable. The reserved usage remains counted.") from None
    settled = _settle_camera_reservation(repository, session_id, command.request_id, config,
                                         result.output_tokens, result.request_count)
    if settled.version != reserved.version + 1:
        raise HTTPException(409, "Cooking progress changed during camera analysis. The result was discarded.")
    observation = CameraObservation(source="camera", value=perception, request_fingerprint=fingerprint,
                                    uncertainty=uncertainty)
    try:
        updated = append_camera_observation(settled, event_id=command.request_id,
                                            expected_version=settled.version, observation=observation)
        repository.save(updated, previous=settled.version)
    except (InvalidProgress, PersistenceConflict):
        raise HTTPException(409, "Cooking progress changed before the camera result could be recorded.") from None
    return _view(updated, publication, tracker, graph, config)


def _settle_camera_reservation(repository, session_id, request_id, config, actual_output_tokens, actual_request_count):
    for _ in range(4):
        latest = repository.get(session_id)
        settled = settle_camera_usage(
            latest, request_id=request_id, tokens_per_request=config.cooksync_camera_max_output_tokens,
            actual_output_tokens=actual_output_tokens, actual_request_count=actual_request_count,
        )
        if settled is latest:
            return latest
        try:
            repository.save(settled, previous=latest.version)
            return settled
        except PersistenceConflict:
            continue
    raise HTTPException(409, "Camera usage could not be safely reconciled. Refresh the session.")
