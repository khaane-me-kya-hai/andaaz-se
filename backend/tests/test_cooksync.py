"""CookSync procedure, immutable publication pinning and private session recovery."""

from datetime import datetime, timezone
from base64 import b64encode
from uuid import uuid4

import pytest

from app.processing.cooksync.contracts import CameraFinding, CameraObservation, CameraPerception, ManualCorrection, ManualObservation, SessionEvent, SessionRecord
from app.processing.cooksync.service import append_camera_observation, append_observation, reserve_camera_usage, settle_camera_usage
from app.processing.cooksync.tracker import InvalidProgress, Tracker, select_reference
from app.processing.graph import build_cookgraph
from app.storage.publication import PublishedRecipeMetadata, RecipePublicationService
from test_cookgraph import _append, _claim, draft  # noqa: F401
from test_pipeline_api import api, video_bytes  # noqa: F401
from test_translation import calibration


def manual(kind, **value):
    return ManualObservation.model_validate({"source": "manual_confirmation", "value": {"kind": kind, **value}})


@pytest.fixture
def procedure(draft):
    _append(draft, _claim("reverse", "state_transition", links=["soft", "raw", "stir-again"]))
    graph = build_cookgraph(draft).document
    assert not graph.issues
    return Tracker(graph, {"visible"})


class Cooking:
    def __init__(self, tracker):
        self.tracker = tracker
        self.record = SessionRecord(id=uuid4(), cook_id="cook", recipe_id="recipe", publication_id="publication",
                                    revision_id="revision", graph_id="graph", target=None,
                                    created_at=datetime.now(timezone.utc))

    @property
    def state(self):
        return self.tracker.replay(self.record.events)

    def add(self, kind, **value):
        event = uuid4()
        self.record = append_observation(self.tracker, self.record, event, self.record.version, manual(kind, **value))
        return event

    def start(self, action):
        return self.add("start_action", action_id=action)

    def finish(self, action, run, *transitions):
        return self.add("complete_action", action_id=action, run_id=run, transition_ids=list(transitions))


def test_parallel_actions_dependencies_and_timestamped_reference(procedure):
    cooking = Cooking(procedure)
    available = {key for key in procedure.actions if procedure.action_view(key, cooking.state).phase == "available"}
    assert available == {"prep", "toast"}
    with pytest.raises(InvalidProgress, match="Complete chop"):
        cooking.start("stir-first")
    cooking.finish("prep", cooking.start("prep"))
    with pytest.raises(InvalidProgress, match="Confirm an input state"):
        cooking.start("stir-first")
    cooking.add("ingredient_state", state_id="raw")
    stir = cooking.start("stir-first")
    toast = cooking.start("toast")
    assert set(cooking.state.runs) == {"stir-first", "toast"}
    assert procedure.action_view("stir-first", cooking.state).parallel_action_ids == ["toast"]
    reference = procedure.action_view("stir-first", cooking.state).reference
    ref, = reference.evidence
    assert (ref.id, reference.start_seconds, reference.end_seconds) == ("ref-stir-first", 3.25, 3.5)
    assert select_reference([ref.model_copy(update={"source_kind": "human"})]) is None
    assert select_reference([ref.model_copy(update={"start_seconds": None})]) is None
    adjacent = ref.model_copy(update={"id": "next-word", "start_seconds": 3.55, "end_seconds": 3.8})
    distant = ref.model_copy(update={"id": "distant", "start_seconds": 8.25, "end_seconds": 8.5})
    clip = select_reference([distant, adjacent, ref])
    assert (clip.start_seconds, clip.end_seconds, clip.evidence) == (3.25, 3.8, [ref, adjacent])
    with pytest.raises(InvalidProgress, match="required checkpoints"):
        cooking.finish("stir-first", stir, "soften")
    with pytest.raises(InvalidProgress, match="cannot be manually confirmed"):
        cooking.add("checkpoint", action_id="stir-first", run_id=stir, checkpoint_id="hidden")
    cooking.add("checkpoint", action_id="stir-first", run_id=stir, checkpoint_id="visible")
    with pytest.raises(InvalidProgress, match="permitted outcome"):
        cooking.finish("stir-first", stir)
    cooking.finish("toast", toast)
    cooking.finish("stir-first", stir, "soften")
    assert cooking.state.states == {"onion": "soft"}
    assert procedure.action_view("stir-first", cooking.state).checkpoints[1].confirmed
    assert not procedure.pending_required(cooking.state)
    assert all(cue.value == "unknown" for cue in procedure.condition_view(cooking.state))
    cooking.add("complete")
    assert cooking.state.status == "completed"


def test_camera_checkpoint_assessment_is_graph_grounded_and_never_advances(procedure):
    cooking = Cooking(procedure)
    cooking.finish("prep", cooking.start("prep"))
    cooking.add("ingredient_state", state_id="raw")
    run_id = cooking.start("stir-first")
    request_id = uuid4()
    finding = CameraFinding(
        kind="ingredient_state", description="edges are translucent", confidence=0.99,
        certainty="visible", frame_id="cam-frame", candidate_checkpoint_ids=["visible"],
    )
    perception = CameraPerception(
        request_id=request_id, session_id=cooking.record.id, recipe_revision_id=cooking.record.revision_id,
        frame_id="cam-frame", frame_sha256="a" * 64, findings=[finding], provider="mock", model_id="mock-vision",
        processed_at=datetime.now(timezone.utc), request_count=0,
    )
    camera = SessionEvent(id=request_id, session_id=cooking.record.id, observed_at=datetime.now(timezone.utc),
                          observation=CameraObservation(source="camera", value=perception))
    assessments = procedure.assess_camera_events([*cooking.record.events, camera])
    assert len(assessments) == 1
    assessment, = assessments
    assert assessment.status == "checkpoint_met"
    assert assessment.action_id == "stir-first" and assessment.checkpoint_id == "visible"
    assert assessment.original_evidence[0].start_seconds == 6.75
    assert assessment.requires_user_confirmation
    procedure.camera_observable_checkpoints.clear()
    non_visual, = procedure.assess_camera_events([*cooking.record.events, camera])
    assert non_visual.status == "not_observable"
    replayed = procedure.replay([*cooking.record.events, camera])
    assert replayed.runs["stir-first"].id == run_id
    assert not replayed.runs["stir-first"].checkpoints


def test_camera_assessment_rejects_unlinked_candidates_and_low_certainty(procedure):
    cooking = Cooking(procedure)
    cooking.finish("prep", cooking.start("prep"))
    cooking.add("ingredient_state", state_id="raw")
    cooking.start("stir-first")
    now = datetime.now(timezone.utc)

    def camera_finding(candidate, description, confidence=1.0, certainty="uncertain"):
        request_id = uuid4()
        perception = CameraPerception(
            request_id=request_id, session_id=cooking.record.id, recipe_revision_id=cooking.record.revision_id,
            frame_id="cam-frame", frame_sha256="b" * 64,
            findings=[CameraFinding(kind="other", description=description, confidence=confidence, certainty=certainty,
                                    frame_id="cam-frame", candidate_checkpoint_ids=[candidate])],
            provider="mock", model_id="mock-vision", processed_at=now, request_count=0,
        )
        return SessionEvent(id=request_id, session_id=cooking.record.id, observed_at=now,
                            observation=CameraObservation(source="camera", value=perception))

    unrelated = camera_finding("visible", "a pan is on the stove")
    uncertain = camera_finding("visible", "edges translucent", confidence=0.99)
    not_yet = camera_finding("visible", "edges are not yet translucent", certainty="visible")
    assessments = procedure.assess_camera_events([*cooking.record.events, unrelated, uncertain, not_yet])
    assert [item.status for item in assessments] == ["irrelevant_observation", "uncertain", "checkpoint_not_yet_met"]


def test_visible_ingredient_addition_can_raise_a_procedure_recheck(procedure):
    now = datetime.now(timezone.utc)
    request_id = uuid4()
    perception = CameraPerception(
        request_id=request_id, session_id=uuid4(), recipe_revision_id="revision", frame_id="cam-frame",
        frame_sha256="e" * 64,
        findings=[CameraFinding(kind="ingredient", description="onion added", confidence=0.95, certainty="visible",
                                frame_id="cam-frame")],
        provider="mock", model_id="mock-vision", processed_at=now, request_count=0,
    )
    event = SessionEvent(id=request_id, session_id=perception.session_id, observed_at=now,
                         observation=CameraObservation(source="camera", value=perception))
    assessment, = procedure.assess_camera_events([event])
    assert assessment.status == "possible_deviation" and assessment.action_id is None
    assert {"stir-first", "stir-again"}.issubset(assessment.related_action_ids)
    assert "raw onions" in assessment.expected_state
    assert "specific step is uncertain" in assessment.uncertainty


def test_camera_action_cue_can_only_raise_a_cautious_prerequisite_warning(procedure):
    cooking = Cooking(procedure)
    request_id = uuid4()
    now = datetime.now(timezone.utc)
    perception = CameraPerception(
        request_id=request_id, session_id=cooking.record.id, recipe_revision_id=cooking.record.revision_id,
        frame_id="cam-frame", frame_sha256="c" * 64,
        findings=[CameraFinding(kind="action", description="take off the heat", confidence=0.95, certainty="visible",
                                frame_id="cam-frame")],
        provider="mock", model_id="mock-vision", processed_at=now, request_count=0,
    )
    event = SessionEvent(id=request_id, session_id=cooking.record.id, observed_at=now,
                         observation=CameraObservation(source="camera", value=perception))
    assessment, = procedure.assess_camera_events([event])
    assert assessment.status == "possible_deviation"
    assert assessment.action_id == "finish"
    assert "Condition is unknown" in assessment.expected_state
    assert assessment.requires_user_confirmation
    assert not procedure.replay([event]).runs


def test_correction_replay_invalidates_camera_assessments_from_retracted_progress(procedure):
    cooking = Cooking(procedure)
    cooking.finish("prep", cooking.start("prep"))
    cooking.add("ingredient_state", state_id="raw")
    start_event = cooking.start("stir-first")
    request_id = uuid4()
    now = datetime.now(timezone.utc)
    perception = CameraPerception(
        request_id=request_id, session_id=cooking.record.id, recipe_revision_id=cooking.record.revision_id,
        frame_id="cam-frame", frame_sha256="d" * 64,
        findings=[CameraFinding(kind="ingredient_state", description="edges are translucent", confidence=0.99,
                                certainty="visible", frame_id="cam-frame", candidate_checkpoint_ids=["visible"])],
        provider="mock", model_id="mock-vision", processed_at=now, request_count=0,
    )
    camera_event = SessionEvent(id=request_id, session_id=cooking.record.id, observed_at=now,
                                observation=CameraObservation(source="camera", value=perception))
    cooking.record = cooking.record.model_copy(update={"events": [*cooking.record.events, camera_event]})
    correction = ManualCorrection.model_validate({
        "source": "manual_correction", "value": {"kind": "correct", "event_id": start_event, "reason": "Started the wrong step"},
    })
    cooking.record = append_observation(procedure, cooking.record, uuid4(), cooking.record.version, correction)
    assessment, = procedure.assess_camera_events(cooking.record.events)
    assert assessment.status == "irrelevant_observation"
    assert not procedure.replay(cooking.record.events).runs


def test_unknown_branches_reversible_transitions_and_repeated_runs(procedure):
    cooking = Cooking(procedure)
    cooking.finish("prep", cooking.start("prep"))
    cooking.add("ingredient_state", state_id="raw")
    run = cooking.start("stir-first")
    cooking.add("checkpoint", action_id="stir-first", run_id=run, checkpoint_id="visible")
    cooking.finish("stir-first", run, "soften")
    for value in ("unknown", "not_met"):
        cooking.add("condition", condition_id="simmer", value=value)
        with pytest.raises(InvalidProgress, match="Condition is"):
            cooking.start("stir-again")
    assert {item.id: item.value for item in procedure.condition_view(cooking.state)}["dry"] == "unknown"
    cooking.add("condition", condition_id="simmer", value="met")
    next_run = cooking.start("stir-again")
    assert not procedure.action_view("stir-first", cooking.state).can_repeat
    cooking.add("condition", condition_id="simmer", value="not_met")
    # A branch's entry condition need not remain true after that branch is already underway.
    cooking.finish("stir-again", next_run, "reverse")
    assert cooking.state.states == {"onion": "raw"}
    assert procedure.action_view("stir-first", cooking.state).can_repeat
    second = cooking.start("stir-first")
    assert second != run
    assert not any(cue.confirmed for cue in procedure.action_view("stir-first", cooking.state).checkpoints)
    with pytest.raises(InvalidProgress, match="no longer active"):
        cooking.add("checkpoint", action_id="stir-first", run_id=run, checkpoint_id="visible")
    cooking.add("checkpoint", action_id="stir-first", run_id=second, checkpoint_id="visible")
    cooking.finish("stir-first", second, "soften")
    assert cooking.state.completed["stir-first"] == 2


def test_correction_replays_affected_actions_and_retains_independent_progress(procedure):
    cooking = Cooking(procedure)
    chopped = cooking.finish("prep", cooking.start("prep"))
    cooking.finish("toast", cooking.start("toast"))
    cooking.add("ingredient_state", state_id="raw")
    stir = cooking.start("stir-first")
    cue = cooking.add("checkpoint", action_id="stir-first", run_id=stir, checkpoint_id="visible")
    finish = cooking.finish("stir-first", stir, "soften")
    correction = ManualCorrection.model_validate({
        "source": "manual_correction", "value": {"kind": "correct", "event_id": chopped, "reason": "Still chopping"},
    })
    cooking.record = append_observation(procedure, cooking.record, uuid4(), cooking.record.version, correction)
    assert cooking.state.completed == {"toast": 1}
    assert set(cooking.state.invalidated) == {chopped, stir, cue, finish}
    assert cooking.state.states == {"onion": "raw"}
    assert set(cooking.state.runs) == {"prep"}
    assert len(cooking.record.events) == 9


def _published_with_measure(api, video_bytes):
    source = api.upload(video_bytes)
    api.config.api_reviewer_grants = {"expert": {source: "owner"}}
    root = "/recipes/" + source
    assert api.request("POST", f"/jobs/{source}/start").status_code == 202
    job = api.job(source)
    assert job["status"] == "awaiting_clarification", job
    item, = api.request("GET", root + "/clarifications").json()
    initial = root + "/revisions/" + item["revision_id"]
    case = initial + "/clarifications/" + item["id"]
    assert api.request("POST", case + "/answer", json={
        "answer": {"kind": "quantity", "text": "360 ml"}, "reason": "Measured by the cook",
    }).status_code == 200
    assert api.request("POST", case + "/review", json={"approved": True, "reason": "Checked"}).status_code == 200
    revision = api.request("POST", initial + "/corrections", json={"case_ids": [item["id"]]}).json()
    current = root + "/revisions/" + revision["id"]
    approval = api.request("POST", current + "/publication-approval", json={"title": "Family onions"}).json()
    published = api.request("POST", current + "/publish", json={"approval_id": approval["id"]})
    assert published.status_code == 200, published.text
    return published.json()


def test_private_api_pins_revision_and_calibration_and_recovers_progress(api, video_bytes):
    published = _published_with_measure(api, video_bytes)
    recipe = published["recipe_id"]
    identity = api.request("POST", "/utensils", actor="expert", json=calibration("Family cup", "240")).json()
    command = {"session_id": str(uuid4()), "recipe_id": recipe, "revision_id": published["revision_id"],
               "target": {"utensil_id": identity["id"], "version": identity["version"]}}
    root = "/cooking-sessions"
    assert api.request("POST", root, actor="outsider", json=command).status_code == 404
    assert api.request("POST", root, actor=None, json=command).status_code == 401
    created = api.request("POST", root, actor="expert", json=command)
    assert created.status_code == 201 and created.headers["cache-control"] == "no-store", created.text
    initial = created.json()
    assert api.request("POST", root, actor="expert", json=command).json() == initial
    url = root + "/" + initial["id"]
    assert initial["publication_id"] == published["id"]
    assert initial["translation"]["measurements"][0]["adapted"]["low"] == "1.5"
    reference = initial["actions"][0]["reference"]
    assert reference["start_seconds"] == 0.1 and reference["end_seconds"] == 0.5
    assert all(ref["uri"] is None for ref in reference["evidence"])
    assert api.request("GET", url).status_code == 404  # Recipe owner is not the session owner.

    target = "/utensils/" + identity["id"]
    assert api.request("PUT", target, actor="expert", json={**calibration("Family cup", "300"), "version": 1}).status_code == 200
    assert api.request("DELETE", target + "?version=2", actor="expert").status_code == 204
    # Model a later publication by advancing only the latest pointer in the isolated fake.
    pk = api.pipeline.owner("owner").pk
    pointer = api.dynamo.rows[(pk, RecipePublicationService._published_key(recipe))]
    old = PublishedRecipeMetadata.model_validate_json(pointer["publication"])
    new = old.model_copy(update={"id": "new-published", "revision_id": "new-revision", "title": "New onions"})
    pointer["publication"] = new.model_dump_json()
    pointer["revision_id"] = new.revision_id
    assert api.request("GET", "/recipes/" + recipe + "/published", actor="expert").json()["title"] == "New onions"
    assert api.request("POST", root, actor="expert", json={**command, "session_id": str(uuid4())}).status_code == 409
    api.pipeline = api.new_workflow()
    recovered = api.request("GET", url, actor="expert").json()
    assert recovered == initial
    assert api.request("POST", root, actor="expert", json=command).json() == initial

    def send(version, kind, **value):
        return api.request("POST", url + "/observations", actor="expert", json={
            "version": version, "event_id": str(uuid4()),
            "observation": {"source": "manual_confirmation", "value": {"kind": kind, **value}},
        })

    assert send(1, "complete").status_code == 409
    assert send(1, "start_action", action_id="foreign").status_code == 409
    start = {"version": 1, "event_id": str(uuid4()), "observation": {
        "source": "manual_confirmation", "value": {"kind": "start_action", "action_id": "stir"},
    }}
    api.dynamo.failure = "after"
    assert api.request("POST", url + "/observations", actor="expert", json=start).status_code == 503
    active = api.request("POST", url + "/observations", actor="expert", json=start).json()
    assert active["version"] == 2 and len(active["events"]) == 1
    assert api.request("POST", url + "/observations", actor="expert", json=start).json() == active
    assert send(1, "pause").status_code == 409
    assert send(2, "pause").json()["status"] == "paused"
    assert send(3, "complete_action", action_id="stir", run_id=start["event_id"]).status_code == 409
    assert send(3, "resume").json()["status"] == "cooking"
    done = send(4, "complete_action", action_id="stir", run_id=start["event_id"]).json()
    assert done["can_complete"]
    assert send(5, "complete").json()["status"] == "completed"
    assert send(6, "resume").status_code == 409
    api.config.api_reviewer_grants = {}
    assert api.request("GET", url, actor="expert").status_code == 404


def test_camera_endpoint_requires_explicit_consents_and_feature_flag(api, video_bytes):
    api.pipeline_config.cooksync_camera_enabled = False
    api.pipeline = api.new_workflow()
    published = _published_with_measure(api, video_bytes)
    session = api.request("POST", "/cooking-sessions", actor="expert", json={
        "session_id": str(uuid4()), "recipe_id": published["recipe_id"], "revision_id": published["revision_id"],
    }).json()
    payload = {"request_id": str(uuid4()), "version": session["version"], "image_base64": b64encode(b"x" * 100).decode(),
               "content_type": "image/jpeg", "camera_processing_consent": True, "provider_consent": True}
    assert api.request("POST", f"/cooking-sessions/{session['id']}/camera-observations", actor="expert", json=payload).status_code == 503
    assert api.request("POST", f"/cooking-sessions/{session['id']}/camera-observations", actor="outsider", json=payload).status_code == 404


def test_camera_image_decoder_rejects_non_jpeg_bytes():
    from fastapi import HTTPException
    from app.api.routes.cooksync import _decode_camera_image
    from app.core.config import Settings

    with pytest.raises(HTTPException) as error:
        _decode_camera_image(b64encode(b"not a JPEG image" * 8).decode(), Settings())
    assert error.value.status_code == 422


def test_camera_endpoint_mocked_inference_is_unconfirmed_and_budgeted(api, video_bytes, monkeypatch):
    from app.api.routes import cooksync
    from app.processing.vision.models import VisionAnalysisResult

    published = _published_with_measure(api, video_bytes)
    api.pipeline_config = api.pipeline_config.model_copy(update={"cooksync_camera_enabled": True})
    api.pipeline = api.new_workflow()
    session = api.request("POST", "/cooking-sessions", actor="expert", json={
        "session_id": str(uuid4()), "recipe_id": published["recipe_id"], "revision_id": published["revision_id"],
    }).json()
    class FakeCameraVision:
        def __init__(self, **kwargs):
            assert kwargs["max_frames"] == 1 and kwargs["max_requests"] == 1 and kwargs["max_retries"] == 0
        def analyze_camera_image(self, raw, **kwargs):
            return VisionAnalysisResult(source_video_id=str(session["id"]), observations=[], visual_events=[],
                frames_analyzed=1, request_count=1, output_tokens=22, cache_key="synthetic")
    monkeypatch.setattr(cooksync, "VisionService", FakeCameraVision)
    import cv2
    import numpy as np
    ok, encoded = cv2.imencode(".jpg", np.zeros((180, 320, 3), dtype=np.uint8))
    assert ok
    payload = {"request_id": str(uuid4()), "version": session["version"], "image_base64": b64encode(encoded).decode(),
               "content_type": "image/jpeg", "camera_processing_consent": True, "provider_consent": True}
    stale = api.request("POST", f"/cooking-sessions/{session['id']}/camera-observations", actor="expert",
                        json={**payload, "version": session["version"] + 1})
    assert stale.status_code == 409
    result = api.request("POST", f"/cooking-sessions/{session['id']}/camera-observations", actor="expert", json=payload)
    assert result.status_code == 200, result.text
    view = result.json()
    assert view["version"] == 4  # reserve, settle, append
    assert view["camera_usage"]["frames_used"] == 1 and view["camera_usage"]["requests_used"] == 1
    assert view["status"] == "cooking" and view["events"][-1]["observation"]["source"] == "camera"
    assert view["confirmed_progress_version"] == 0 and view["camera_assessments"] == []
    assert view["events"][-1]["observation"]["uncertainty"] == "No supported observable finding was returned."
    assert all(action["phase"] != "active" for action in view["actions"])
    api.pipeline = api.new_workflow()
    recovered = api.request("GET", f"/cooking-sessions/{session['id']}", actor="expert")
    assert recovered.status_code == 200 and recovered.json() == view
    replay = api.request("POST", f"/cooking-sessions/{session['id']}/camera-observations", actor="expert", json=payload)
    assert replay.status_code == 200 and replay.json() == view


def test_abandonment_closes_session(procedure):
    cooking = Cooking(procedure)
    cooking.start("toast")
    cooking.add("pause")
    cooking.add("abandon")
    assert cooking.state.status == "abandoned"
    with pytest.raises(InvalidProgress, match="closed"):
        cooking.add("resume")


def test_future_camera_observations_do_not_count_as_confirmations(procedure):
    event = SessionEvent(
        id=uuid4(), session_id=uuid4(), observed_at=datetime.now(timezone.utc),
        observation=CameraObservation(
            source="camera", confidence=0.9, value={"kind": "condition", "condition_id": "simmer", "value": "met"},
        ),
    )
    assert procedure.replay([event]).conditions == {}


def test_camera_budgets_are_reserved_and_settled_without_tracker_advancement(procedure):
    cooking = Cooking(procedure)
    request_id = uuid4()
    digest = "a" * 64
    reserved = reserve_camera_usage(cooking.record, expected_version=1, request_id=request_id,
                                   frame_sha256=digest, max_frames=2, max_requests=1, max_tokens=256,
                                   tokens_per_request=128)
    with pytest.raises(InvalidProgress, match="already in progress"):
        reserve_camera_usage(reserved, expected_version=2, request_id=uuid4(), frame_sha256="b" * 64,
                             max_frames=2, max_requests=1, max_tokens=256, tokens_per_request=128)
    settled = settle_camera_usage(reserved, request_id=request_id, tokens_per_request=128,
                                 actual_output_tokens=23, actual_request_count=1)
    assert settled.camera_usage.frames_used == 1
    assert settled.camera_usage.requests_used == 1
    assert settled.camera_usage.output_tokens_reserved == 23
    perception = CameraPerception(request_id=request_id, session_id=cooking.record.id,
                                  recipe_revision_id="revision", frame_id="camera-test", frame_sha256=digest,
                                  findings=[], provider="gemini", model_id="model", processed_at=datetime.now(timezone.utc),
                                  request_count=1, output_tokens=23)
    observation = CameraObservation(source="camera", value=perception, request_fingerprint="c" * 64)
    recorded = append_camera_observation(settled, event_id=request_id, expected_version=settled.version,
                                         observation=observation)
    assert procedure.replay(recorded.events).runs == {}
    assert procedure.replay(recorded.events).conditions == {}
    with pytest.raises(InvalidProgress, match="inference request limit"):
        reserve_camera_usage(recorded, expected_version=recorded.version, request_id=uuid4(),
                             frame_sha256="d" * 64, max_frames=2, max_requests=1,
                             max_tokens=256, tokens_per_request=128)


def test_camera_budget_refunds_provider_quota_cache_hits(procedure):
    cooking = Cooking(procedure)
    reserved = reserve_camera_usage(cooking.record, expected_version=1, request_id=uuid4(), frame_sha256="e" * 64,
                                   max_frames=1, max_requests=1, max_tokens=128, tokens_per_request=128)
    settled = settle_camera_usage(reserved, request_id=reserved.camera_usage.in_flight_request_id,
                                 tokens_per_request=128, actual_output_tokens=None, actual_request_count=0)
    assert settled.camera_usage.frames_used == 1
    assert settled.camera_usage.requests_used == 0
    assert settled.camera_usage.output_tokens_reserved == 0


@pytest.mark.parametrize("empty", [False, True])
def test_real_camera_parser_endpoint_persists_and_recovers(api, video_bytes, monkeypatch, tmp_path, empty):
    import json
    import re
    import cv2
    import numpy as np
    from app.api.routes import cooksync
    from app.processing.vision import VisionService, VisionError

    published = _published_with_measure(api, video_bytes)
    api.pipeline_config.cooksync_camera_enabled = True
    api.pipeline = api.new_workflow()
    session = api.request("POST", "/cooking-sessions", actor="expert", json={
        "session_id": str(uuid4()), "recipe_id": published["recipe_id"], "revision_id": published["revision_id"],
    }).json()
    url = f"/cooking-sessions/{session['id']}"
    started = api.request("POST", url + "/observations", actor="expert", json={
        "event_id": str(uuid4()), "version": session["version"],
        "observation": {"source": "manual_confirmation", "value": {"kind": "start_action", "action_id": "stir"}},
    }).json()
    class Provider:
        fail = True
        def converse(self, **request):
            if self.fail:
                self.fail = False
                raise VisionError("synthetic private provider failure")
            text = " ".join(part.get("text", "") for part in request["messages"][0]["content"])
            frame_id = re.search(r"Selected camera frame ID: ([^.]+)", text).group(1)
            assert "Family onions" in text and "relevant_original_evidence" in text
            observation = {"kind": "colour_texture", "description": "Golden onion edges. " * 40,
                "certainty": "visible", "confidence": 0.95, "supporting_frame_ids": [frame_id]}
            return {"output": {"message": {"content": [{"text": json.dumps({"observations": [] if empty else [observation]})}]}},
                    "usage": {"inputTokens": 10, "outputTokens": 24}}
    provider = Provider()
    class LocalVision(VisionService):
        def __init__(self, **kwargs):
            super().__init__(**{**kwargs, "bedrock_client": provider, "cache_dir": tmp_path / "camera"})
    monkeypatch.setattr(cooksync, "VisionService", LocalVision)
    ok, encoded = cv2.imencode(".jpg", np.zeros((320, 180, 3), dtype=np.uint8))
    assert ok
    body = {"request_id": str(uuid4()), "version": started["version"], "image_base64": b64encode(encoded).decode(),
            "camera_processing_consent": True, "provider_consent": True}
    for consent in ("camera_processing_consent", "provider_consent"):
        assert api.request("POST", url + "/camera-observations", actor="expert", json={**body, consent: False}).status_code == 422
    failed = api.request("POST", url + "/camera-observations", actor="expert", json=body)
    assert failed.status_code == 503
    latest = api.request("GET", url, actor="expert").json()
    assert latest["version"] > started["version"] and latest["camera_usage"]["requests_used"] == 1
    assert api.request("POST", url + "/camera-observations", actor="expert", json={**body, "request_id": str(uuid4())}).status_code == 409
    result = api.request("POST", url + "/camera-observations", actor="expert", json={**body, "version": latest["version"], "request_id": str(uuid4())})
    assert result.status_code == 200, result.text
    view = result.json()
    assert view["confirmed_progress_version"] == started["confirmed_progress_version"]
    assert view["camera_usage"]["requests_used"] == 2
    findings = view["events"][-1]["observation"]["value"]["findings"]
    assert len(findings) == (0 if empty else 1)
    if not empty:
        assert len(findings[0]["description"]) > 500
        assert view["camera_assessments"][-1]["status"] == "not_observable"
        assert view["camera_assessments"][-1]["observed_state"] == findings[0]["description"]
    assert api.request("GET", url, actor="expert").json() == view
    # Manual completion still works after failed and successful camera requests.
    assert api.request("POST", url + "/observations", actor="expert", json={"version": view["version"],
        "event_id": str(uuid4()), "observation": {"source": "manual_confirmation", "value": {
            "kind": "complete_action", "action_id": "stir", "run_id": started["actions"][0]["run_id"], "transition_ids": []}}}).status_code == 200


@pytest.mark.parametrize("status", ["checkpoint_met", "checkpoint_not_yet_met", "possible_deviation", "uncertain", "not_observable", "irrelevant_observation"])
def test_camera_parser_comparisons_are_advisory_without_word_overlap(procedure, tmp_path, status):
    from test_vision import FakeBedrock, _response, _config
    from app.processing.vision import VisionService
    cooking = Cooking(procedure)
    cooking.finish("prep", cooking.start("prep"))
    cooking.add("ingredient_state", state_id="raw")
    cooking.start("stir-first")
    payload = {"kind": "colour_texture", "description": "प्याज के किनारे पारदर्शी दिख रहे हैं",
        "certainty": "visible", "confidence": 0.95, "supporting_frame_ids": ["camera-test"],
        "camera_comparison": {"checkpoint_id": "visible", "status": status, "confidence": 0.9, "reason": "Visible appearance compared with the original cue."}}
    result = VisionService(bedrock_client=FakeBedrock([_response([payload])]), config=_config(), cache_dir=tmp_path).analyze_camera_image(
        b"synthetic", session_id="session", frame_id="camera-test", context={}, checkpoint_ids=["visible"])
    item = result.observations[0]
    assert item.certainty == "uncertain" and item.confidence <= 0.49
    event_id = uuid4()
    perception = CameraPerception(request_id=event_id, session_id=cooking.record.id, recipe_revision_id="revision", frame_id="camera-test",
        frame_sha256="a" * 64, provider="bedrock", model_id="mock", processed_at=datetime.now(timezone.utc), request_count=1,
        findings=[CameraFinding(kind=item.kind, description=item.description, confidence=item.confidence, certainty=item.certainty,
            frame_id="camera-test", camera_comparison=item.camera_comparison, uncertainty=item.uncertainty)])
    event = SessionEvent(id=event_id, session_id=cooking.record.id, observed_at=datetime.now(timezone.utc), observation=CameraObservation(source="camera", value=perception))
    assessment, = procedure.assess_camera_events([*cooking.record.events, event])
    assert assessment.status == status and assessment.original_evidence
    assert procedure.replay([*cooking.record.events, event]) == cooking.state


@pytest.mark.parametrize("status", ["checkpoint_met", "checkpoint_not_yet_met", "possible_deviation", "uncertain", "not_observable", "irrelevant_observation"])
def test_authenticated_camera_endpoint_returns_graph_grounded_comparisons(api, video_bytes, monkeypatch, tmp_path, status):
    import json
    import re
    import cv2
    import numpy as np
    from app.agents.contracts import ExtractedClaim
    from app.api.routes import cooksync
    from app.processing.vision import VisionService
    original = api.pipeline.extractor.extract
    def extract(*args, **kwargs):
        result = original(*args, **kwargs)
        ref = next(ref for ref in result.evidence if ref.source_kind == "visual")
        checkpoint = ExtractedClaim(id="visible-onion", kind="checkpoint", basis="observed", source_text="onion",
            related_claim_ids=["stir"], evidence_ids=[ref.id], evidence=[ref],
            source_event_ids=[event_id for event in result.aligned_events if any(item.id == ref.id for item in event.evidence) for event_id in event.visual_event_ids],
            start_seconds=ref.start_seconds, end_seconds=ref.end_seconds)
        return result.model_copy(update={"claims": [*result.claims, checkpoint]})
    monkeypatch.setattr(api.pipeline.extractor, "extract", extract)
    published = _published_with_measure(api, video_bytes)
    api.pipeline_config.cooksync_camera_enabled = True
    api.pipeline = api.new_workflow()
    session = api.request("POST", "/cooking-sessions", actor="expert", json={"session_id": str(uuid4()),
        "recipe_id": published["recipe_id"], "revision_id": published["revision_id"]}).json()
    url = f"/cooking-sessions/{session['id']}"
    session = api.request("POST", url + "/observations", actor="expert", json={"version": session["version"],
        "event_id": str(uuid4()), "observation": {"source": "manual_confirmation", "value": {"kind": "start_action", "action_id": "stir"}}}).json()
    class Provider:
        def converse(self, **request):
            text = " ".join(part.get("text", "") for part in request["messages"][0]["content"])
            assert '"checkpoint_ids":["visible-onion"]' in text
            frame_id = re.search(r"Selected camera frame ID: ([^.]+)", text).group(1)
            observation = {"kind": "ingredient_state", "description": "प्याज दिखाई दे रहे हैं", "certainty": "visible", "confidence": 0.95,
                "supporting_frame_ids": [frame_id], "camera_comparison": {"checkpoint_id": "visible-onion", "status": status,
                "confidence": 0.9, "reason": "Visible appearance compared with the original cue."}}
            return {"output": {"message": {"content": [{"text": json.dumps({"observations": [observation]})}]}},
                    "usage": {"inputTokens": 10, "outputTokens": 35}}
    class LocalVision(VisionService):
        def __init__(self, **kwargs):
            super().__init__(**{**kwargs, "bedrock_client": Provider(), "cache_dir": tmp_path})
    monkeypatch.setattr(cooksync, "VisionService", LocalVision)
    _, encoded = cv2.imencode(".jpg", np.zeros((180, 320, 3), dtype=np.uint8))
    invalid_focus = api.request("POST", url + "/camera-observations", actor="expert", json={"request_id": str(uuid4()),
        "version": session["version"], "focus_action_id": "outside-pinned-graph", "image_base64": b64encode(encoded).decode(),
        "provider_consent": True, "camera_processing_consent": True})
    assert invalid_focus.status_code == 409
    assert api.request("GET", url, actor="expert").json() == session  # No inference reservation or progress change.
    response = api.request("POST", url + "/camera-observations", actor="expert", json={"request_id": str(uuid4()),
        "version": session["version"], "focus_action_id": "stir", "image_base64": b64encode(encoded).decode(), "provider_consent": True, "camera_processing_consent": True})
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["events"][-1]["observation"]["value"]["focus_action_id"] == "stir"
    assert view["events"][-1]["observation"]["value"]["focus_run_id"] == session["actions"][0]["run_id"]
    assert view["camera_assessments"][-1]["status"] == status
    assert view["camera_assessments"][-1]["original_evidence"]
    assert view["confirmed_progress_version"] == session["confirmed_progress_version"]
    assert view["actions"] == session["actions"]



def test_action_order_uses_dependencies_then_timestamps_and_stable_ids(draft):
    _append(draft, _claim("action-10", "action", time=10))
    _append(draft, _claim("action-2", "action", time=2))
    _append(draft, _claim("action-1", "action", time=1))
    _append(draft, _claim("order-ten-first", "action_dependency", links=["action-10", "action-1"]))
    tracker = Tracker(build_cookgraph(draft).document, {"visible"})
    selected = [key for key in tracker.actions if key.startswith("action-")]
    assert selected == ["action-2", "action-10", "action-1"]
    cooking = Cooking(tracker)
    assert tracker.action_view("action-1", cooking.state).phase == "blocked"
    assert tracker.action_view("action-2", cooking.state).phase == "available"


def test_missing_action_timestamp_falls_back_to_original_evidence(draft):
    early = _claim("z-earlier", "action", time=2).model_copy(update={"start_seconds": None})
    late = _claim("a-later", "action", time=9).model_copy(update={"start_seconds": None})
    _append(draft, late)
    _append(draft, early)
    tracker = Tracker(build_cookgraph(draft).document, {"visible"})
    assert tracker.actions.index("z-earlier") < tracker.actions.index("a-later")


def test_reference_context_is_bounded_and_never_modifies_citations(procedure):
    for key, clip in procedure.references.items():
        if clip is None or clip.end_seconds is None or clip.end_seconds <= clip.start_seconds:
            continue
        assert max(0, clip.start_seconds - 0.5) <= clip.playback_start_seconds <= clip.start_seconds
        assert clip.end_seconds <= clip.playback_end_seconds <= clip.end_seconds + 2
        next_starts = [other.start_seconds for other_key, other in procedure.references.items()
                       if other_key != key and other is not None and other.start_seconds >= clip.end_seconds]
        assert not next_starts or clip.playback_end_seconds <= min(next_starts)
        assert clip.start_seconds == min(ref.start_seconds for ref in clip.evidence)
        assert clip.end_seconds == max(ref.end_seconds for ref in clip.evidence)


def test_reference_selection_combines_only_contiguous_words_from_same_source(procedure):
    ref = procedure.evidence["stir-first"][0]
    first = ref.model_copy(update={"id": "first", "start_seconds": 1, "end_seconds": 1.2})
    adjacent = ref.model_copy(update={"id": "adjacent", "start_seconds": 1.7, "end_seconds": 2.1})
    distant = ref.model_copy(update={"id": "distant", "start_seconds": 20, "end_seconds": 20.2})
    other = ref.model_copy(update={"id": "other-source", "source_id": "another", "start_seconds": 1.3, "end_seconds": 1.6})
    clip = select_reference([distant, other, adjacent, first])
    assert [item.id for item in clip.evidence] == ["first", "adjacent"]
    assert (clip.start_seconds, clip.end_seconds) == (1, 2.1)
    start_only = select_reference([first.model_copy(update={"end_seconds": None})])
    assert start_only.end_seconds is None and start_only.playback_end_seconds is None



def test_meaningful_speech_phrase_is_preferred_over_zero_length_frame_reference(procedure):
    ref = procedure.evidence["stir-first"][0]
    phrase = ref.model_copy(update={"id": "phrase", "start_seconds": 1, "end_seconds": 4})
    still = ref.model_copy(update={"id": "still", "source_kind": "video", "start_seconds": 1, "end_seconds": 1})
    assert select_reference([still, phrase]).evidence == [phrase]



def test_missing_action_reference_can_use_its_own_checkpoint_but_not_dependency_evidence(draft):
    def untimed(key):
        claim = _claim(key, "action")
        ref = type(claim.evidence[0]).model_validate({**claim.evidence[0].model_dump(), "source_kind": "human", "start_seconds": None, "end_seconds": None})
        return claim.model_copy(update={"evidence": [ref], "start_seconds": None, "end_seconds": None})
    _append(draft, untimed("z-has-cue"))
    _append(draft, _claim("owned-cue", "checkpoint", "golden edges", ["z-has-cue"], basis="observed", time=12))
    _append(draft, untimed("a-no-cue"))
    _append(draft, _claim("dependency-only", "action_dependency", links=["prep", "a-no-cue"]))
    tracker = Tracker(build_cookgraph(draft).document, {"visible", "owned-cue"})
    clip = tracker.references["z-has-cue"]
    assert clip.start_seconds == 12 and [ref.id for ref in clip.evidence] == ["ref-owned-cue"]
    assert tracker.references["a-no-cue"] is None
    assert tracker.actions.index("z-has-cue") < tracker.actions.index("a-no-cue")
