"""Shared evidence and result collection for the deterministic rules."""

import re
from collections import defaultdict
from collections.abc import Iterable

from app.agents.contracts import ExtractedClaim
from app.agents.grounding import SourceRecord
from app.processing.graph import ProceduralCookGraph
from app.processing.graph.contracts import ClaimNode, EvidenceNode, stable_id
from app.schemas import EvidenceReference, ValidationIssueKind, ValidationSeverity

from .contracts import (
    AnswerType, CheckpointAssessment, ExpertClarificationRequest, TacitVerifyIssue, ValidationCategory,
)

STATEMENTS = {"speech", "human"}
UNCERTAIN = {"unresolved", "unobservable"}


def normalized(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold(), re.UNICODE))


class ValidationContext:
    def __init__(self, graph: ProceduralCookGraph) -> None:
        self.graph = graph
        self.doc = graph.document
        self.claims = {node.claim.id: node.claim for node in self.doc.nodes if isinstance(node, ClaimNode)}
        self.refs = {node.reference.id: node.reference for node in self.doc.nodes if isinstance(node, EvidenceNode)}
        self.actions = {key: self.claims[key] for key in sorted(self.claims) if self.claims[key].kind == "action"}
        self.prerequisites = {key: graph.prerequisites(key) for key in self.actions}
        self.citations = {key: graph.evidence_for(key) for key in self.claims}
        self.issues: dict[str, TacitVerifyIssue] = {}
        self.requests: dict[str, ExpertClarificationRequest] = {}
        self.checkpoints: list[CheckpointAssessment] = []
        self.invalid_citations: set[str] = set()
        self.blocked_actions: set[str] = {key for issue in self.doc.issues for key in issue.action_ids}
        self._statement_groups = self._group_statements()

    def _group_statements(self) -> list[list[EvidenceReference]]:
        # A clip can carry duplicated word and segment IDs. Preserve source boundaries,
        # and collapse equivalent copies only when checking a quote.
        by_source: dict[tuple, list[EvidenceReference]] = defaultdict(list)
        for ref in self.refs.values():
            if ref.source_kind in STATEMENTS and ref.excerpt and ref.uri and ref.start_seconds is not None:
                by_source[(ref.source_kind, ref.uri)].append(ref)
        return [
            sorted(group, key=lambda ref: (ref.start_seconds, ref.end_seconds or ref.start_seconds, ref.id))
            for group in by_source.values()
        ]

    def spoken_quote(
        self, text: str, refs: Iterable[EvidenceReference], *, positive_literal: bool = False,
    ) -> bool:
        """Check a literal against cited, contiguous excerpts of a single recording."""
        selected = [ref for ref in refs if ref.source_kind in STATEMENTS and ref.excerpt]
        if not selected:
            return False
        negative = r"(?<!not )(?<!never )(?<!instead of )(?<!rather than )" if positive_literal else ""
        quote = re.compile(rf"(?<!\w)(?<!\d[./]){negative}{re.escape(text)}(?!\w|[./]\d)", re.IGNORECASE)
        if any(quote.search(ref.excerpt or "") for ref in selected):
            return True
        selected_ids = {ref.id for ref in selected}
        for group in self._statement_groups:
            if not any(ref.id in selected_ids for ref in group):
                continue
            words: dict[tuple, EvidenceReference] = {}
            for ref in group:
                key = (ref.start_seconds, ref.end_seconds, ref.excerpt)
                if key not in words or ref.id in selected_ids:
                    words[key] = ref
            runs: list[list[EvidenceReference]] = [[]]
            for ref in words.values():
                previous = runs[-1][-1] if runs[-1] else None
                if previous is not None and (
                    previous.end_seconds is None or ref.start_seconds - previous.end_seconds > 1
                ):
                    runs.append([])
                runs[-1].append(ref)
            for run in runs:
                statement = SourceRecord("citation", "speech", " ".join(ref.excerpt or "" for ref in run), run)
                if statement.supports(quote, selected_ids):
                    return True
        return False

    def evidence(self, ids: Iterable[str], extra: Iterable[str] = ()) -> list[EvidenceReference]:
        refs = {ref.id: ref for claim_id in ids for ref in self.citations.get(claim_id, [])}
        refs.update({key: self.refs[key] for key in extra if key in self.refs})
        return sorted(refs.values(), key=lambda ref: (ref.start_seconds is None, ref.start_seconds or 0, ref.id))

    def issue(
        self, rule_id: str, category: ValidationCategory, kind: ValidationIssueKind, severity: ValidationSeverity,
        message: str, ids: Iterable[str] = (), *, evidence_ids: Iterable[str] = (), question: str | None = None,
    ) -> str:
        related = sorted(set(ids))
        evidence = self.evidence(related, evidence_ids)
        key = stable_id("tacit-issue-v1", [self.doc.source_video_id, rule_id, related, [ref.id for ref in evidence], message])
        self.issues[key] = TacitVerifyIssue(
            id=key, rule_id=rule_id, category=category, kind=kind, severity=severity, message=message,
            related_entity_ids=related, evidence=evidence, requires_human_clarification=question is not None,
            suggested_question=question,
        )
        return key

    def ask(
        self, claim: ExtractedClaim, answer: AnswerType, question: str, reason: str, *,
        subject: str | None = None, category: ValidationCategory = "checkpoint",
        rule_id: str | None = None, kind: ValidationIssueKind = ValidationIssueKind.UNCLEAR_INSTRUCTION,
        related_ids: Iterable[str] = (), identity_text: str | None = None,
    ) -> None:
        related_ids = tuple(related_ids)
        ids = sorted({claim.id, *claim.related_claim_ids, *related_ids})
        # Equivalent gaps in the same subject and with the same cue need only one answer.
        key = stable_id("tacit-question-v1", [
            self.doc.source_video_id, answer, subject or claim.id, normalized(identity_text if identity_text is not None else claim.source_text),
        ])
        evidence = self.evidence([claim.id, *related_ids])
        if not evidence:
            return
        existing = self.requests.get(key)
        if existing is not None:
            existing.related_entity_ids = sorted(set(existing.related_entity_ids) | set(ids))
            existing.evidence = self.evidence((), [ref.id for ref in existing.evidence + evidence])
            return
        issue_id = self.issue(
            rule_id or f"clarification.{answer}", category, kind,
            ValidationSeverity.WARNING, reason, ids, question=question,
        )
        self.requests[key] = ExpertClarificationRequest(
            id=key, claim_id=claim.id, source_text=claim.source_text, question=question,
            expected_answer_type=answer, context=reason, related_entity_ids=ids, evidence=evidence,
            issue_ids=[issue_id],
        )
