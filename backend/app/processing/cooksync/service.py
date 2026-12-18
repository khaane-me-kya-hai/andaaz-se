"""Session update and presentation using the pinned published graph."""

from datetime import datetime, timezone
from uuid import UUID

from app.processing.translation import Translation

from .contracts import Lifecycle, ManualCorrection, ManualObservation, SessionEvent, SessionRecord, SessionView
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


def session_view(tracker: Tracker, record: SessionRecord, title: str, translation: Translation) -> SessionView:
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
    )
