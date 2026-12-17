"""Check authored procedural relationships without simulating a cooking session."""

from collections import defaultdict

from app.processing.graph.contracts import StateTransition
from app.schemas import ValidationIssueKind as Kind, ValidationSeverity as Severity

from .context import UNCERTAIN, ValidationContext, normalized

_REFERENCE_CODES = {"missing_evidence", "conflicting_evidence", "foreign_evidence", "invalid_interval"}
_DEPENDENCY_CODES = {"dependency_cycle", "parallel_dependency_conflict"}


def upstream_and_structure(ctx: ValidationContext) -> None:
    if ctx.doc.extraction_status != "draft" or ctx.doc.processing_failures:
        ctx.issue("upstream.incomplete", "upstream", Kind.OTHER, Severity.ERROR,
                  f"The evidence pipeline or extraction was incomplete ({ctx.doc.extraction_status}).")
    if not ctx.actions:
        ctx.issue("procedure.no_actions", "procedure", Kind.UNCLEAR_INSTRUCTION, Severity.ERROR,
                  "The graph has no cooking actions.")

    for issue in ctx.doc.issues:
        reference = issue.code in _REFERENCE_CODES
        kind = Kind.MISSING_EVIDENCE if reference else Kind.UNCLEAR_INSTRUCTION
        if issue.code in _DEPENDENCY_CODES:
            kind = Kind.CONTRADICTION
        elif any(ctx.claims[key].kind == "state_transition" for key in issue.claim_ids if key in ctx.claims):
            kind = Kind.INVALID_STATE_TRANSITION
        ctx.issue(f"graph.{issue.code}", "reference" if reference else "procedure", kind, Severity.ERROR,
                  issue.message, [*issue.claim_ids, *issue.action_ids], evidence_ids=issue.evidence_ids)


def _predicate(text: str) -> tuple[str, bool]:
    words = normalized(text).split()
    negative = bool(words and words[0] == "unless") or "not" in words or "no" in words
    words = [word for word in words if word not in {"if", "unless", "not", "no"}]
    return " ".join(words), negative


def _opposites(ctx: ValidationContext, ids: list[str]) -> list[str]:
    predicates: dict[str, list[list[str]]] = defaultdict(lambda: [[], []])
    for key in ids:
        predicate, negative = _predicate(ctx.claims[key].source_text)
        if predicate:
            predicates[predicate][negative].append(key)
    return sorted({key for pos, neg in predicates.values() if pos and neg for key in pos + neg})


def check_procedure(ctx: ValidationContext) -> None:
    invalid = {key for item in ctx.doc.issues for key in item.claim_ids}
    endpoints = {
        "action_dependency": ("dependency", ("action", "action")),
        "precondition": ("precondition", ("condition", "action")),
        "conditional": ("conditional", ("condition", "action")),
        "checkpoint": ("has_checkpoint", ("action",)),
        "state_transition": ("state_transition", ("ingredient_state", "ingredient_state", "action")),
    }
    edges = {(edge.claim_id, edge.relation, edge.source, edge.target) for edge in ctx.doc.edges}
    for key, claim in sorted(ctx.claims.items()):
        if key in invalid or claim.kind not in endpoints:
            continue
        links = claim.related_claim_ids
        relation, expected = endpoints[claim.kind]
        actual = tuple(ctx.claims[ref].kind for ref in links if ref in ctx.claims)
        if len(actual) != len(links) or actual != expected:
            ctx.issue("procedure.invalid_reference", "procedure", Kind.UNCLEAR_INSTRUCTION, Severity.ERROR,
                      "A procedural claim references missing or incomplete endpoints.", [key, *links])
            ctx.blocked_actions.update(ref for ref in links if ref in ctx.actions)
            continue
        source, target = (links[0], key) if claim.kind == "checkpoint" else (links[0], links[1])
        if (key, relation, f"claim:{source}", f"claim:{target}") not in edges:
            ctx.issue("procedure.missing_relationship", "procedure", Kind.UNCLEAR_INSTRUCTION, Severity.ERROR,
                      "The graph lacks the procedural edge declared by the source claim.", [key, *links])
            ctx.blocked_actions.update(ref for ref in links if ref in ctx.actions)
        elif claim.kind == "state_transition" and not any(
            trans.claim_id == key and trans.prior_state_id == source and trans.resulting_state_id == target
            for trans in ctx.graph.permitted_transitions(links[2])
        ):
            ctx.issue("procedure.incomplete_transition", "procedure", Kind.INVALID_STATE_TRANSITION, Severity.ERROR,
                      "The action lacks the declared input or output for this state transition.", [key, *links])
            ctx.blocked_actions.add(links[2])

    transitions = {key: ctx.graph.permitted_transitions(key) for key in ctx.actions}
    for key, action in ctx.actions.items():
        prereqs = ctx.prerequisites[key]
        checkpoints = ctx.graph.checkpoints(key)
        if action.basis in UNCERTAIN and key not in ctx.invalid_citations and not prereqs.conditional_ids:
            ctx.ask(action, "procedure", "How should the cook carry out this step?",
                    "A required cooking action is unresolved.", category="procedure")
        for tag, opposite in (
            ("condition", _opposites(ctx, prereqs.conditional_ids + prereqs.precondition_ids)),
            ("checkpoint", _opposites(ctx, [item.id for item in checkpoints])),
        ):
            if opposite:
                ctx.issue(f"procedure.contradictory_{tag}", "procedure", Kind.CONTRADICTION, Severity.ERROR,
                          f"The action requires both a {tag} and its explicit negation.", [key, *opposite])
                ctx.blocked_actions.add(key)
        if transitions[key] and not checkpoints:
            ctx.issue("procedure.missing_checkpoint", "procedure", Kind.UNCLEAR_INSTRUCTION, Severity.WARNING,
                      "The action changes an ingredient state without a recorded checkpoint.", [key])

        by_prior = defaultdict(list)
        for transition in transitions[key]:
            by_prior[transition.prior_state_id].append(transition)
        for prior, choices in by_prior.items():
            labels = {normalized(ctx.claims[item.resulting_state_id].source_text) for item in choices}
            if len(labels) > 1:
                ctx.issue("procedure.competing_transitions", "procedure", Kind.INVALID_STATE_TRANSITION, Severity.ERROR,
                          "One action and prior state declare multiple different outcomes without transition-specific guards.",
                          [key, prior, *[item.claim_id for item in choices]])
                ctx.blocked_actions.add(key)
        for peer in ctx.graph.parallel_actions(action.id):
            if key >= peer.id:
                continue
            for left in transitions[key]:
                for right in transitions[peer.id]:
                    if left.prior_state_id == right.prior_state_id and (
                        normalized(ctx.claims[left.resulting_state_id].source_text)
                        != normalized(ctx.claims[right.resulting_state_id].source_text)
                    ):
                        ctx.issue("procedure.parallel_state_conflict", "procedure", Kind.CONTRADICTION, Severity.ERROR,
                                  "Parallel actions consume the same prior state and produce different successors.",
                                  [key, peer.id, left.claim_id, right.claim_id])
                        ctx.blocked_actions.update((key, peer.id))

    _check_reachability(ctx, transitions)


def _check_reachability(ctx: ValidationContext, transitions: dict[str, list[StateTransition]]) -> None:
    producers = defaultdict(set)
    for key, items in transitions.items():
        for item in items:
            producers[item.resulting_state_id].add(key)

    def possible_source(key: str) -> bool:
        # Unknown external setup is possible, not confirmed. An evidence-backed state
        # before its producers can seed a reversible cycle without inventing a state.
        if key not in producers:
            return True
        claim = ctx.claims[key]
        when = claim.start_seconds
        return (
            key not in ctx.invalid_citations and claim.basis in {"observed", "stated"} and when is not None
            and any(ctx.actions[action].start_seconds is None or when <= ctx.actions[action].start_seconds
                    for action in producers[key])
        )

    states = {key for key, claim in ctx.claims.items() if claim.kind == "ingredient_state" and possible_source(key)}
    reached: set[str] = set()
    # This is an optimistic static check. Unknown gates may have a future confirmation,
    # but nothing in the actual graph or caller's state is marked as satisfied.
    while True:
        ready = {
            key for key, action in ctx.actions.items()
            if key not in reached and key not in ctx.blocked_actions and key not in ctx.invalid_citations
            and action.basis not in UNCERTAIN and reached.issuperset(ctx.prerequisites[key].action_ids)
            and all(states.intersection(group) for group in ctx.prerequisites[key].input_state_groups.values())
        }
        if not ready:
            break
        reached.update(ready)
        states.update(item.resulting_state_id for key in ready for item in transitions[key])
    for key, action in ctx.actions.items():
        required = not ctx.prerequisites[key].conditional_ids and action.basis not in UNCERTAIN
        if required and key not in reached and key not in ctx.blocked_actions and key not in ctx.invalid_citations:
            unmet_actions = set(ctx.prerequisites[key].action_ids) - reached
            unmet_states = {
                state for choices in ctx.prerequisites[key].input_state_groups.values()
                if not states.intersection(choices) for state in choices
            }
            ctx.issue("procedure.unreachable_action", "procedure", Kind.UNCLEAR_INSTRUCTION, Severity.ERROR,
                      "A required action cannot be reached using the known prerequisite actions and ingredient states.",
                      [key, *unmet_actions, *unmet_states])
