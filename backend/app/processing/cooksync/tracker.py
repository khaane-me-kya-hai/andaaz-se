"""Replay explicit cooking observations against a pinned procedural CookGraph."""

from collections import defaultdict
from dataclasses import dataclass, field
import heapq
from uuid import UUID

from app.processing.graph import CookGraphDocument, ProceduralCookGraph
from app.processing.graph.contracts import ClaimNode, EvidenceNode, StateTransition
from app.schemas import EvidenceReference

from .contracts import (
    ActionComplete, ActionStart, ActionState, CameraAssessment, CameraPerception, CheckpointConfirmation, CheckpointCue, ConditionCue, ConditionObservation,
    ConditionValue, Cue, IngredientCue, IngredientObservation, Lifecycle, ReferenceClip, SessionEvent, SessionStatus,
)

_UNCERTAIN = {"unobservable", "unresolved"}


class InvalidProgress(ValueError):
    """The requested observation conflicts with the current procedural state."""


@dataclass
class Run:
    id: UUID
    checkpoints: set[str] = field(default_factory=set)


@dataclass
class Progress:
    status: SessionStatus = "cooking"
    runs: dict[str, Run] = field(default_factory=dict)
    completed: dict[str, int] = field(default_factory=dict)
    completed_checkpoints: dict[str, set[str]] = field(default_factory=dict)
    states: dict[str, str] = field(default_factory=dict)
    conditions: dict[str, ConditionValue] = field(default_factory=dict)
    invalidated: dict[UUID, str] = field(default_factory=dict)


def select_reference(evidence: list[EvidenceReference]) -> ReferenceClip | None:
    priority = {"video": 0, "speech": 1, "visual": 2}
    candidates: list[tuple[int, ReferenceClip]] = []
    speech: dict[tuple[str, str | None], list[EvidenceReference]] = defaultdict(list)
    for ref in evidence:
        if ref.start_seconds is None:
            continue
        if ref.source_kind == "speech":
            speech[ref.source_id, ref.uri].append(ref)
        elif ref.source_kind in priority:
            candidates.append((priority[ref.source_kind], ReferenceClip(
                start_seconds=ref.start_seconds, end_seconds=ref.end_seconds, evidence=[ref],
            )))
    for citations in speech.values():
        # Adjacent cited words in one track form a playable phrase. Keep their exact source intervals.
        current = None
        for ref in sorted(citations, key=lambda item: (item.start_seconds, item.id)):
            if current is None or ref.start_seconds > (current.end_seconds or current.start_seconds) + 0.75:
                current = ReferenceClip(start_seconds=ref.start_seconds, end_seconds=ref.end_seconds, evidence=[ref])
                candidates.append((priority["speech"], current))
            else:
                if ref.end_seconds is not None and (current.end_seconds is None or ref.end_seconds > current.end_seconds):
                    current.end_seconds = ref.end_seconds
                current.evidence.append(ref)
    chosen = min(candidates, key=lambda item: (
        0 if item[1].end_seconds is not None and item[1].end_seconds - item[1].start_seconds >= 1 else 1,
        item[0], -((item[1].end_seconds or item[1].start_seconds) - item[1].start_seconds),
        item[1].start_seconds, item[1].evidence[0].id,
    ), default=None)
    return chosen[1] if chosen is not None else None


class Tracker:
    def __init__(
        self, document: CookGraphDocument, manual_checkpoints: set[str],
        camera_observable_checkpoints: set[str] | None = None,
    ) -> None:
        graph = ProceduralCookGraph(document)
        self.claims = {node.claim.id: node.claim for node in document.nodes if isinstance(node, ClaimNode)}
        self.evidence_ids = {node.reference.id for node in document.nodes if isinstance(node, EvidenceNode)}
        self.actions = sorted(key for key, claim in self.claims.items() if claim.kind == "action")
        self.ingredients = sorted(key for key, claim in self.claims.items() if claim.kind == "ingredient")
        self.unsafe = {key for issue in document.issues for key in issue.action_ids}
        self.prerequisites = {key: graph.prerequisites(key) for key in self.actions}
        # Topological ordering is presentation only: eligibility still uses manual facts.
        def chronology(key):
            claim = self.claims[key]
            times = [ref.start_seconds for ref in graph.evidence_for(key) if ref.start_seconds is not None]
            if not times:
                times = [ref.start_seconds for cue in graph.checkpoints(key)
                         for ref in graph.evidence_for(cue.id) if ref.start_seconds is not None]
            return (claim.start_seconds if claim.start_seconds is not None else min(times, default=float("inf")), key)
        pending = {key: set(self.prerequisites[key].action_ids) & set(self.actions) for key in self.actions}
        ready = [chronology(key) for key, dependencies in pending.items() if not dependencies]
        heapq.heapify(ready)
        ordered = []
        while ready:
            _, key = heapq.heappop(ready)
            ordered.append(key)
            for other, dependencies in pending.items():
                if key in dependencies:
                    dependencies.remove(key)
                    if not dependencies:
                        heapq.heappush(ready, chronology(other))
        self.actions = ordered + sorted(set(self.actions) - set(ordered), key=chronology)
        self.checkpoints = {key: graph.checkpoints(key) for key in self.actions}
        self.manual_checkpoints = manual_checkpoints
        self.camera_observable_checkpoints = (
            set(manual_checkpoints) if camera_observable_checkpoints is None else set(camera_observable_checkpoints)
        )
        self.parallel = {key: [claim.id for claim in graph.parallel_actions(key)] for key in self.actions}
        self.transitions = {key: graph.permitted_transitions(key) for key in self.actions}
        self.ingredient_states = {key: graph.ingredient_states(key) for key in self.ingredients}
        self.state_owner = {state.id: key for key, states in self.ingredient_states.items() for state in states}
        self.action_ingredients = {key: set() for key in self.actions}
        for edge in document.edges:
            if edge.relation in {"uses_ingredient", "transforms_ingredient"}:
                self.action_ingredients[edge.source.removeprefix("claim:")].add(edge.target.removeprefix("claim:"))
        for key, prerequisites in self.prerequisites.items():
            self.action_ingredients[key].update(prerequisites.input_state_groups)
        self.condition_ids = sorted({key for req in self.prerequisites.values()
                                     for key in (*req.precondition_ids, *req.conditional_ids)})
        cue_ids = set(self.actions) | {cue.id for cues in self.checkpoints.values() for cue in cues}
        self.evidence = {key: graph.evidence_for(key) for key in cue_ids}
        self.references = {
            key: select_reference(self.evidence[key]) or select_reference([
                ref for cue in self.checkpoints[key] for ref in self.evidence[cue.id]
            ]) for key in self.actions
        }
        # Playback context is separate from immutable citations. Never borrow another
        # action's evidence to invent an interval. The player clamps to media duration.
        for key, clip in self.references.items():
            if clip is None or clip.end_seconds is None or clip.end_seconds <= clip.start_seconds:
                continue
            prior_ends = [other.end_seconds for other_key, other in self.references.items()
                          if other_key != key and other is not None and other.end_seconds is not None
                          and other.end_seconds <= clip.start_seconds]
            next_starts = [other.start_seconds for other_key, other in self.references.items()
                           if other_key != key and other is not None and other.start_seconds >= clip.end_seconds]
            clip.playback_start_seconds = max(0, clip.start_seconds - 0.5, max(prior_ends, default=0))
            clip.playback_end_seconds = min(clip.end_seconds + 2.0, min(next_starts, default=float("inf")))

    def gates(self, key: str, progress: Progress) -> list[str]:
        if key in self.unsafe or self.claims[key].basis in _UNCERTAIN:
            return ["This action has unresolved recipe guidance."]
        required = self.prerequisites[key]
        return [
            *[f"Complete {self.claims[item].source_text} first." for item in required.action_ids if item not in progress.completed],
            *[f"Condition is {progress.conditions.get(item, 'unknown').replace('_', ' ')}: {self.claims[item].source_text}"
              for item in sorted(set(required.precondition_ids + required.conditional_ids))
              if progress.conditions.get(item) != "met"],
            *self.input_blockers(key, progress),
        ]

    def input_blockers(self, key: str, progress: Progress) -> list[str]:
        return ["Confirm an input state: " + " or ".join(self.claims[item].source_text for item in alternatives)
                for owner, alternatives in self.prerequisites[key].input_state_groups.items()
                if progress.states.get(owner) not in alternatives]

    def transition_groups(self, key: str, progress: Progress) -> dict[str, list[StateTransition]]:
        applicable: dict[str, list[StateTransition]] = {}
        for transition in self.transitions[key]:
            owner = self.state_owner.get(transition.prior_state_id)
            if owner and progress.states.get(owner) == transition.prior_state_id:
                applicable.setdefault(owner, []).append(transition)
        return applicable

    def pending_required(self, progress: Progress) -> list[str]:
        # A branch is selected by a met condition. Its exclusive dependents stay optional until selected.
        required = set(progress.completed)
        for _ in self.actions:
            before = len(required)
            for key, req in self.prerequisites.items():
                if (key not in required and set(req.action_ids) <= required
                        and all(progress.conditions.get(condition) == "met" for condition in req.conditional_ids)):
                    required.add(key)
            if len(required) == before:
                break
        return sorted(required - progress.completed.keys())

    def replay(self, events: list[SessionEvent]) -> Progress:
        progress = Progress()
        retracted = {event.observation.value.event_id for event in events
                     if event.observation.source == "manual_correction"}
        for event in events:
            if event.id in retracted:
                progress.invalidated[event.id] = "Retracted by a correction."
            elif event.observation.source == "manual_confirmation":
                try:
                    self.apply(progress, event)
                except InvalidProgress as exc:
                    progress.invalidated[event.id] = str(exc)
        return progress

    def apply(self, progress: Progress, event: SessionEvent) -> None:
        if event.observation.source != "manual_confirmation":
            return
        value = event.observation.value
        if progress.status in {"completed", "abandoned"}:
            raise InvalidProgress("This cooking session is closed.")
        evidence = event.observation.evidence_id
        if evidence is not None and evidence not in self.evidence_ids:
            raise InvalidProgress("This evidence does not belong to the pinned recipe.")
        if isinstance(value, Lifecycle):
            self._lifecycle(progress, value)
            return
        if progress.status != "cooking":
            raise InvalidProgress("Resume cooking before recording progress.")
        if isinstance(value, ConditionObservation):
            if value.condition_id not in self.condition_ids:
                raise InvalidProgress("This condition is outside the recipe procedure.")
            progress.conditions[value.condition_id] = value.value
        elif isinstance(value, IngredientObservation):
            owner = self.state_owner.get(value.state_id)
            if owner is None or (owner in progress.states and progress.states[owner] != value.state_id):
                raise InvalidProgress("Confirm an initial state or record a permitted transition from the current state.")
            progress.states[owner] = value.state_id
        else:
            if value.action_id not in self.prerequisites:
                raise InvalidProgress("This action is outside the recipe procedure.")
            self._action(progress, event, value)

    def _lifecycle(self, progress: Progress, value: Lifecycle) -> None:
        if value.kind == "pause" and progress.status == "cooking":
            progress.status = "paused"
        elif value.kind == "resume" and progress.status == "paused":
            progress.status = "cooking"
        elif value.kind == "abandon":
            progress.status = "abandoned"
        elif value.kind == "complete" and progress.status == "cooking":
            if progress.runs or self.pending_required(progress):
                raise InvalidProgress("Finish active and required actions before completing the session.")
            progress.status = "completed"
        else:
            raise InvalidProgress("That command is unavailable in the current session status.")

    def _action(
        self, progress: Progress, event: SessionEvent, value: ActionStart | ActionComplete | CheckpointConfirmation,
    ) -> None:
        key = value.action_id
        run = progress.runs.get(key)
        if isinstance(value, ActionStart):
            if run is not None:
                raise InvalidProgress("This action is already active.")
            if blockers := self.gates(key, progress):
                raise InvalidProgress(" ".join(blockers))
            progress.runs[key] = Run(event.id)
            return
        if run is None or value.run_id != run.id:
            raise InvalidProgress("That occurrence of the action is no longer active.")
        checkpoints = {cue.id for cue in self.checkpoints[key]}
        if isinstance(value, CheckpointConfirmation):
            if value.checkpoint_id not in checkpoints & self.manual_checkpoints:
                raise InvalidProgress("This checkpoint cannot be manually confirmed for the action.")
            if value.checkpoint_id in run.checkpoints:
                raise InvalidProgress("This checkpoint is already confirmed for the action.")
            run.checkpoints.add(value.checkpoint_id)
            return
        if blockers := self.input_blockers(key, progress):
            raise InvalidProgress(" ".join(blockers))
        if (checkpoints & self.manual_checkpoints) - run.checkpoints:
            raise InvalidProgress("Confirm this run's required checkpoints before finishing.")
        groups = self.transition_groups(key, progress)
        selected = set(value.transition_ids)
        chosen = {owner: [item for item in options if item.claim_id in selected] for owner, options in groups.items()}
        if (len(selected) != len(value.transition_ids) or len(selected) != len(chosen)
                or any(len(items) != 1 for items in chosen.values())):
            raise InvalidProgress("Select one permitted outcome for each ingredient transition.")
        for owner, (transition,) in chosen.items():
            progress.states[owner] = transition.resulting_state_id
        progress.completed_checkpoints[key] = run.checkpoints.copy()
        del progress.runs[key]
        progress.completed[key] = progress.completed.get(key, 0) + 1

    def action_view(self, key: str, progress: Progress) -> ActionState:
        run = progress.runs.get(key)
        count = progress.completed.get(key, 0)
        blockers = self.input_blockers(key, progress) if run else self.gates(key, progress)
        phase = "active" if run else "completed" if count else "blocked" if blockers else "available"
        confirmed = run.checkpoints if run else progress.completed_checkpoints.get(key, set())
        return ActionState(
            id=key, text=self.claims[key].source_text, phase=phase, run_id=run.id if run else None,
            completed_count=count, can_repeat=bool(count and not run and not blockers), blockers=blockers,
            prerequisites=self.prerequisites[key], parallel_action_ids=self.parallel[key],
            ingredient_ids=sorted(self.action_ingredients[key]),
            checkpoints=[CheckpointCue(
                id=cue.id, text=cue.source_text, evidence=self.evidence[cue.id],
                required=cue.id in self.manual_checkpoints, confirmed=cue.id in confirmed,
            ) for cue in self.checkpoints[key]],
            transition_groups=self.transition_groups(key, progress), reference=self.references[key],
            evidence=self.evidence[key],
        )

    def condition_view(self, progress: Progress) -> list[ConditionCue]:
        return [ConditionCue(id=key, text=self.claims[key].source_text, value=progress.conditions.get(key, "unknown"))
                for key in self.condition_ids]

    def ingredient_view(self, progress: Progress) -> list[IngredientCue]:
        return [IngredientCue(id=key, text=self.claims[key].source_text, confirmed_state_id=progress.states.get(key),
                              states=[Cue(id=state.id, text=state.source_text) for state in self.ingredient_states[key]])
                for key in self.ingredients]

    def assess_camera_events(self, events: list[SessionEvent]) -> list[CameraAssessment]:
        """Derive conservative proposals from saved findings without mutating progress."""
        assessments: list[CameraAssessment] = []
        retracted = {event.observation.value.event_id for event in events
                     if event.observation.source == "manual_correction"}
        for index, event in enumerate(events):
            observation = event.observation
            if observation.source != "camera" or not isinstance(observation.value, CameraPerception):
                continue
            perception = observation.value
            # A later correction retracts the original progress event and its dependent replay,
            # including any camera proposal made while that progress was active.
            progress = self.replay([item for item in events[:index] if item.id not in retracted])
            for finding in perception.findings:
                comparison = finding.camera_comparison
                if comparison is not None:
                    # Provider proposes a multilingual comparison; graph ownership,
                    # evidence, observability and confidence remain deterministic gates.
                    linked = [(key, cp) for key in progress.runs for cp in self.checkpoints[key]
                              if cp.id == comparison.checkpoint_id]
                    if linked:
                        action_id, checkpoint = linked[0]
                        refs = self.evidence.get(checkpoint.id, [])
                        status = comparison.status
                        reason = comparison.reason
                        if checkpoint.id not in self.camera_observable_checkpoints or checkpoint.basis in _UNCERTAIN:
                            status, reason = "not_observable", "This recipe checkpoint needs a manual check."
                        elif not refs or comparison.confidence < 0.75:
                            status, reason = "uncertain", "There is insufficient visual or original evidence for a reliable comparison."
                        assessments.append(CameraAssessment(
                            status=status, source_event_id=event.id, frame_id=finding.frame_id,
                            action_id=action_id, checkpoint_id=checkpoint.id,
                            expected_state=checkpoint.source_text, observed_state=finding.description,
                            reason=reason, uncertainty=finding.uncertainty,
                            original_evidence=refs[:8], requires_user_confirmation=True,
                        ))
                        continue
                if finding.frame_id.startswith("camera-"):
                    # Production stills without a supported comparison are observations,
                    # never keyword-based checkpoint decisions.
                    current = next(iter(progress.runs), None)
                    refs = self.evidence.get(current, []) if current else []
                    no_checkpoint = current is not None and not self.checkpoints[current]
                    assessments.append(CameraAssessment(
                        status="not_observable" if no_checkpoint else "uncertain",
                        source_event_id=event.id, frame_id=finding.frame_id, action_id=current,
                        expected_state=self.claims[current].source_text if current else None,
                        observed_state=finding.description,
                        reason="No visual checkpoint is recorded for this instruction. Follow the original step and check manually."
                        if no_checkpoint else "Reposition the camera to show the pan contents clearly, or check manually.",
                        uncertainty=finding.uncertainty or "A single image cannot confirm cooking progress.",
                        original_evidence=refs[:8],
                    ))
                    continue
                observed_tokens = _meaningful_tokens(finding.description)
                if (finding.kind == "ingredient" and finding.certainty == "visible"
                        and finding.confidence >= 0.75 and "added" in observed_tokens):
                    ingredient_ids = [key for key in self.ingredients
                                      if _meaningful_tokens(self.claims[key].source_text).issubset(observed_tokens)]
                    blocked_uses = [(action_id, self.gates(action_id, progress)) for action_id in self.actions
                                    if action_id not in progress.runs and any(
                                        ingredient in self.action_ingredients[action_id] for ingredient in ingredient_ids
                                    ) and self.gates(action_id, progress)]
                    if blocked_uses:
                        related_actions = sorted({action_id for action_id, _ in blocked_uses})
                        action_id, blockers = blocked_uses[0] if len(related_actions) == 1 else (None, [])
                        expected = "; ".join(sorted({blocker for _, messages in blocked_uses for blocker in messages}))
                        assessments.append(CameraAssessment(
                            status="possible_deviation", source_event_id=event.id, frame_id=finding.frame_id,
                            action_id=action_id, related_action_ids=related_actions[:8],
                            expected_state=(expected or ". ".join(blockers))[:240],
                            observed_state=finding.description,
                            reason="An ingredient-addition cue may be out of sequence. Check the procedure and confirm what happened.",
                            uncertainty=finding.uncertainty or "A visible ingredient does not establish when or why it was added."
                            if len(related_actions) == 1 else
                            (finding.uncertainty or "Several gated actions use this ingredient, so the specific step is uncertain."),
                            original_evidence=[ref for key in related_actions for ref in
                                               (self.references.get(key).evidence if self.references.get(key) else [])][:8],
                        ))
                        continue
                if finding.kind == "action" and finding.certainty == "visible" and finding.confidence >= 0.75:
                    premature = []
                    for action_id in self.actions:
                        action_tokens = _meaningful_tokens(self.claims[action_id].source_text)
                        blockers = self.gates(action_id, progress)
                        if (action_id not in progress.runs and blockers and action_tokens
                                and action_tokens.issubset(observed_tokens)):
                            premature.append((action_id, blockers))
                    if len(premature) == 1:
                        action_id, blockers = premature[0]
                        assessments.append(CameraAssessment(
                            status="possible_deviation", source_event_id=event.id, frame_id=finding.frame_id,
                            action_id=action_id, expected_state="; ".join(blockers)[:240],
                            observed_state=finding.description,
                            reason="A visible action cue may precede a required procedural prerequisite. Recheck before changing progress.",
                            uncertainty=finding.uncertainty or "This is a possible sequence mismatch and needs the cook's review.",
                            original_evidence=self.references.get(action_id).evidence[:8]
                            if self.references.get(action_id) else [],
                        ))
                        continue
                matched = []
                for action_id in sorted(progress.runs):
                    for checkpoint in self.checkpoints[action_id]:
                        if checkpoint.id not in finding.candidate_checkpoint_ids:
                            continue
                        expected = _meaningful_tokens(checkpoint.source_text)
                        overlap = expected & _meaningful_tokens(finding.description)
                        if overlap and (len(expected) < 3 or len(overlap) >= 2):
                            matched.append((action_id, checkpoint))
                if not matched:
                    assessments.append(CameraAssessment(
                        status="irrelevant_observation", source_event_id=event.id, frame_id=finding.frame_id,
                        reason="No active, graph-owned checkpoint has enough wording in common with this finding.",
                        uncertainty=finding.uncertainty or "The observation could not be linked to a current checkpoint.",
                    ))
                    continue
                action_id, checkpoint = sorted(matched, key=lambda item: (item[0], item[1].id))[0]
                refs = self.evidence.get(checkpoint.id, [])
                if checkpoint.id not in self.camera_observable_checkpoints or checkpoint.basis in _UNCERTAIN:
                    status = "not_observable"
                    reason = "The pinned validation does not classify this checkpoint as visually observable."
                elif finding.certainty != "visible" or finding.confidence < 0.75:
                    status = "uncertain"
                    reason = "The frame does not provide a sufficiently certain visible cue for confirmation."
                elif "not yet" in finding.description.lower() or "still" in finding.description.lower():
                    status = "checkpoint_not_yet_met"
                    reason = "The finding describes the expected checkpoint as not yet reached. Recheck with the cook."
                else:
                    status = "checkpoint_met"
                    reason = "The visible finding matches checkpoint wording. CookSync still requires cook confirmation."
                assessments.append(CameraAssessment(
                    status=status, source_event_id=event.id, frame_id=finding.frame_id,
                    action_id=action_id, checkpoint_id=checkpoint.id, expected_state=checkpoint.source_text,
                    observed_state=finding.description, reason=reason, uncertainty=finding.uncertainty,
                    original_evidence=refs[:8], requires_user_confirmation=True,
                ))
        return assessments[-40:]


def _meaningful_tokens(value: str) -> set[str]:
    ignored = {"the", "and", "with", "from", "into", "until", "when", "then", "this", "that", "are", "is", "has", "have"}
    return {token for token in "".join(char.lower() if char.isalnum() else " " for char in value).split()
            if len(token) > 2 and token not in ignored}
