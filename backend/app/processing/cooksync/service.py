"""Session update and presentation using the pinned published graph."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from app.processing.translation import Translation

from .contracts import (
    CameraObservation, CameraPerception, Lifecycle, ManualCorrection, ManualObservation, SessionEvent,
    SessionRecord, SessionView,
)
from .tracker import InvalidProgress, Tracker


def append_observation(
    tracker: Tracker, record: SessionRecord, event_id: UUID, expected_version: int,
    observation: ManualObservation | ManualCorrection,
) -> SessionRecord:
    for existing in record.events:
        if existing.id == event_id:
            if existing.observation != observation:
                raise InvalidProgress("This observation ID already records a different change.")
            return record
    if record.version != expected_version:
        raise InvalidProgress("Cooking progress changed. Refresh the session before retrying.")
    progress = tracker.replay(record.events)
    event = SessionEvent(id=event_id, session_id=record.id, observed_at=datetime.now(timezone.utc),
                         observation=observation)
    if isinstance(observation, ManualCorrection):
        if progress.status in {"completed", "abandoned"}:
            raise InvalidProgress("This cooking session is closed.")
        target = next((item for item in record.events if item.id == observation.value.event_id), None)
        if (target is None or target.observation.source != "manual_confirmation"
                or isinstance(target.observation.value, Lifecycle)):
            raise InvalidProgress("Choose an existing progress observation to correct.")
        if any(item.observation.source == "manual_correction" and item.observation.value.event_id == target.id
               for item in record.events):
            raise InvalidProgress("That observation has already been retracted.")
    else:
        tracker.apply(progress, event)
    return record.model_copy(update={"version": record.version + 1, "events": [*record.events, event]})


def reserve_camera_usage(
    record: SessionRecord, *, expected_version: int, request_id: UUID, frame_sha256: str,
    max_frames: int, max_requests: int, max_tokens: int, tokens_per_request: int,
    now: datetime | None = None,
) -> SessionRecord:
    """CAS-reserve one frame/request/token ceiling before invoking a provider."""
    now = now or datetime.now(timezone.utc)
    if record.version != expected_version:
        raise InvalidProgress("Cooking progress changed. Refresh the session before observing again.")
    usage = record.camera_usage
    if usage.in_flight_request_id == request_id:
        raise InvalidProgress("This camera request already ran or is still settling. Refresh before requesting another frame.")
    if usage.in_flight_request_id and usage.lease_expires_at and usage.lease_expires_at > now:
        raise InvalidProgress("A camera observation is already in progress for this session.")
    if usage.frames_used + 1 > max_frames:
        raise InvalidProgress("This session has reached its camera frame limit.")
    if usage.requests_used + 1 > max_requests:
        raise InvalidProgress("This session has reached its camera inference request limit.")
    if usage.output_tokens_reserved + tokens_per_request > max_tokens:
        raise InvalidProgress("This session has reached its camera output token limit.")
    updated_usage = usage.model_copy(update={
        "frames_used": usage.frames_used + 1,
        "requests_used": usage.requests_used + 1,
        "output_tokens_reserved": usage.output_tokens_reserved + tokens_per_request,
        "in_flight_request_id": request_id,
        "in_flight_frame_sha256": frame_sha256,
        # VisionService is bounded to a 300s timeout. Leave a buffer before another request may acquire the lease.
        "lease_expires_at": now + timedelta(seconds=360),
    })
    return record.model_copy(update={"version": record.version + 1, "camera_usage": updated_usage})


def settle_camera_usage(
    record: SessionRecord, *, request_id: UUID, tokens_per_request: int,
    actual_output_tokens: int | None, actual_request_count: int,
) -> SessionRecord:
    """Release the in-flight lease. Unknown failed usage keeps the conservative reservation."""
    usage = record.camera_usage
    if usage.in_flight_request_id != request_id:
        return record
    requests = max(0, usage.requests_used - (1 if actual_request_count == 0 else 0))
    tokens = usage.output_tokens_reserved
    if actual_request_count == 0:
        tokens = max(0, tokens - tokens_per_request)
    elif actual_output_tokens is not None:
        tokens = max(0, tokens - tokens_per_request + actual_output_tokens)
    updated_usage = usage.model_copy(update={
        "requests_used": requests,
        "output_tokens_reserved": tokens,
        "in_flight_request_id": None,
        "in_flight_frame_sha256": None,
        "lease_expires_at": None,
    })
    return record.model_copy(update={"version": record.version + 1, "camera_usage": updated_usage})


def append_camera_observation(
    record: SessionRecord, *, event_id: UUID, expected_version: int,
    observation: CameraObservation,
) -> SessionRecord:
    for existing in record.events:
        if existing.id == event_id:
            if existing.observation != observation:
                raise InvalidProgress("This request ID already records different camera evidence.")
            return record
    if record.version != expected_version:
        raise InvalidProgress("Cooking progress changed while the frame was analyzed. Recheck the current step.")
    if not isinstance(observation.value, CameraPerception):
        raise InvalidProgress("A camera result must contain server-generated perception output.")
    event = SessionEvent(id=event_id, session_id=record.id, observed_at=observation.value.processed_at,
                         observation=observation)
    return record.model_copy(update={"version": record.version + 1, "events": [*record.events, event]})


def session_view(
    tracker: Tracker, record: SessionRecord, title: str, translation: Translation, *, camera_enabled: bool = False,
    provider: str = "bedrock", model_id: str = "amazon.nova-lite-v1:0", max_frames: int = 8,
    max_requests: int = 4, max_tokens: int = 1024, max_image_bytes: int = 384_000,
    max_width: int = 1280, max_height: int = 720, interval_seconds: float = 5.0,
) -> SessionView:
    progress = tracker.replay(record.events)
    pending = tracker.pending_required(progress)
    return SessionView(
        id=record.id, recipe_id=record.recipe_id, publication_id=record.publication_id,
        revision_id=record.revision_id, title=title, created_at=record.created_at,
        version=record.version, status=progress.status,
        can_complete=progress.status == "cooking" and not progress.runs and not pending,
        pending_required_action_ids=pending,
        actions=[tracker.action_view(key, progress) for key in tracker.actions],
        conditions=tracker.condition_view(progress), ingredients=tracker.ingredient_view(progress),
        translation=translation, events=record.events, invalidated=progress.invalidated,
        camera_perception_enabled=camera_enabled, camera_provider=provider, camera_model_id=model_id,
        camera_usage=record.camera_usage, camera_max_frames=max_frames,
        camera_max_requests=max_requests, camera_max_tokens=max_tokens,
        camera_max_image_bytes=max_image_bytes, camera_max_width=max_width, camera_max_height=max_height,
        camera_interval_seconds=interval_seconds, camera_assessments=tracker.assess_camera_events(record.events),
        confirmed_progress_version=sum(event.observation.source != "camera" for event in record.events),
    )
