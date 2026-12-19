"""Shared loading and validation for immutable published CookSync context."""
from app.processing.cooksync.tracker import Tracker
from app.storage.dynamodb import PersistenceError


def published_context(access, publication):
    """Return graph, validation and tracker only when publication metadata pins them."""
    graph = access.drafts.get_graph(publication.draft_id, publication.revision_id)
    validation = access.drafts.get_validation(publication.draft_id, publication.revision_id)
    if (graph is None or graph.id != publication.graph_id or validation is None
            or validation.status != "passed" or validation.graph_id != graph.id):
        raise PersistenceError("The pinned published procedure is unavailable")
    checkpoints = {item.claim_id for item in validation.checkpoints
                   if item.classification in {"visually_observable", "user_confirmation"}}
    visual = {item.claim_id for item in validation.checkpoints if item.classification == "visually_observable"}
    return graph, validation, Tracker(graph, checkpoints, camera_observable_checkpoints=visual)
