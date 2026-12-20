"""Check model claims against the orchestrator's authoritative evidence."""

import re
from dataclasses import dataclass
from decimal import Decimal
import unicodedata

from app.processing.orchestration import ProcessingOutcome
from app.processing.vision.models import observation_types
from app.schemas import EvidenceReference, Quantity

from .contracts import ClaimDraft, ExtractedClaim, ModelDraft


@dataclass
class SourceRecord:
    id: str
    kind: str
    text: str
    evidence: list[EvidenceReference]
    uncertain: bool = False
    gesture: str | None = None
    include_in_prompt: bool = True
    observation_kind: str | None = None

    def model_data(self) -> dict:
        return {
            "id": self.id, "kind": self.kind, "text": self.text, "uncertain": self.uncertain,
            "gesture": self.gesture,
            "evidence": [[ref.id, ref.start_seconds, ref.end_seconds, ref.excerpt] for ref in self.evidence],
        }

    def supports(self, quote: re.Pattern, ids: set[str]) -> bool:
        if not quote.search(self.text):
            return False
        if self.kind == "visual" or not any(ref.excerpt for ref in self.evidence):
            return all(ref.id in ids for ref in self.evidence)
        # A quote spanning several spoken words needs the contiguous cited words.
        excerpts: list[str] = []
        for ref in self.evidence:
            if ref.id in ids and ref.excerpt:
                excerpts.append(ref.excerpt)
                if quote.search(" ".join(excerpts)):
                    return True
            else:
                excerpts.clear()
        return False


def collect_evidence(outcome: ProcessingOutcome) -> tuple[dict[str, EvidenceReference], list[SourceRecord]]:
    source_id = outcome.job.source_video_id
    for result in (outcome.transcription, outcome.vision, outcome.alignment):
        if result is not None and result.source_video_id != source_id:
            raise ValueError("Processing results refer to different source videos")

    refs: dict[str, EvidenceReference] = {}
    records: list[SourceRecord] = []

    def register(evidence: list[EvidenceReference]) -> None:
        for ref in evidence:
            if ref.source_id != source_id or refs.setdefault(ref.id, ref) != ref:
                raise ValueError("Evidence has a different source video or conflicting IDs")

    if outcome.transcription is not None:
        segments = outcome.transcription.speech_events
        covered = {
            (ref.start_seconds, ref.end_seconds, ref.excerpt)
            for event in segments for ref in event.evidence
        }
        for word_level, events in ((False, segments), (True, outcome.transcription.word_events)):
            for event in events:
                register(event.evidence)
                if any(ref.source_kind != "speech" for ref in event.evidence):
                    raise ValueError("Speech events require speech evidence")
                if event.evidence and event.original_text.strip():
                    include = not word_level or any(
                        (ref.start_seconds, ref.end_seconds, ref.excerpt) not in covered for ref in event.evidence
                    )
                    records.append(SourceRecord(
                        event.id, "speech", event.original_text, event.evidence, include_in_prompt=include,
                    ))
    if outcome.vision is not None:
        typed = observation_types(outcome.vision.visual_events, outcome.vision.observations)
        for event in outcome.vision.visual_events:
            register(event.evidence)
            if any(ref.source_kind != "visual" for ref in event.evidence):
                raise ValueError("Visual events require visual evidence")
            if event.evidence and event.description.strip():
                observation_kind, uncertain = typed[event.id]
                records.append(SourceRecord(
                    event.id, "visual", event.description, event.evidence, uncertain, event.gesture,
                    observation_kind=observation_kind,
                ))
    if outcome.alignment is not None:
        for event in outcome.alignment.aligned_events:
            register(event.evidence)
    for candidate in outcome.unresolved:
        register(candidate.evidence)
    return refs, records


_LINKS = {
    "quantity": ("ingredient",),
    "ingredient_state": ("ingredient",),
    "state_transition": ("ingredient_state", "ingredient_state", "action"),
    "utensil_use": ("utensil", "action"),
    "checkpoint": ("action",),
    "action_dependency": ("action", "action"),
    "conditional": ("condition", "action"),
    "precondition": ("condition", "action"),
}
_WORD_AMOUNTS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7",
    "eight": "8", "nine": "9", "ten": "10", "half": "0.5", "quarter": "0.25",
    "ek": "1", "do": "2", "teen": "3", "char": "4", "aadha": "0.5",
    "एक": "1", "दो": "2", "तीन": "3", "चार": "4", "आधा": "0.5", "आधी": "0.5",
}
_APPROXIMATE = r"about|around|roughly|approximately|lagbhag|करीब|लगभग"
_UNITS = (
    r"grams?|g|kg|kilos?|millilit(?:er|re)s?|ml|lit(?:er|re)s?|l|cups?|tsp|tbsp|"
    r"teaspoons?|tablespoons?|bowls?|katoris?|chammach|chutki|pinch(?:es)?|"
    r"pieces?|cloves?|कटोरी|चम्मच|चुटकी|ग्राम|कप|टेबल स्पून|टी स्पून|टेबलस्पून"
)
_MEASUREMENT = re.compile(
    rf"(?:(?P<approx>{_APPROXIMATE})\s+)?"
    rf"(?P<number>\d+(?:\.\d+)?|1/2|1/4|3/4|½|¼|¾|{'|'.join(_WORD_AMOUNTS)})"
    rf"(?:(?:\s+a\s+|\s*)(?P<unit>{_UNITS}))?", re.IGNORECASE,
)
_FRACTIONS = {"1/2": "0.5", "1/4": "0.25", "3/4": "0.75", "½": "0.5", "¼": "0.25", "¾": "0.75"}


def parse_quantity_expression(text: str) -> Quantity | None:
    """Parse the same literal measurement syntax used by extraction, without inferring support."""
    parsed = _MEASUREMENT.fullmatch(text)
    if parsed is None:
        return None
    token = parsed["number"].casefold()
    amount = Decimal(_WORD_AMOUNTS.get(token, _FRACTIONS.get(token, token)))
    qualifier = "approximate" if parsed["approx"] else "exact"
    return Quantity(amount=amount, unit=parsed["unit"], qualifier=qualifier, source_text=text)


def _quantity(claim: ClaimDraft, ingredient: ClaimDraft, speech: list[SourceRecord]) -> Quantity:
    unknown = Quantity(source_text=claim.source_text)
    parsed = parse_quantity_expression(claim.source_text)
    if claim.basis != "stated" or parsed is None:
        return unknown

    # A literal amount must be spoken next to the ingredient it measures.
    phrase = re.escape(claim.source_text)
    name = re.escape(ingredient.source_text)
    binding = re.compile(rf"(?<![\w/])(?<!\d\.)(?:{phrase}\s*(?:of\s+)?{name}|{name}[,:]?\s+{phrase})(?!\w|[./]\d)")
    prefixes = re.compile(
        rf"(?:(?:\b(?:not|instead of|less than|more than|up to|at least|between|{_APPROXIMATE}))"
        r"|\d\s*(?:[-–—]|to|or|and))\s*$", re.IGNORECASE,
    )
    alternatives = re.compile(r"^\s*(?:[-–—]|to|or)\s*\d", re.IGNORECASE)
    if not any(
        not prefixes.search(record.text[:match.start()]) and not alternatives.match(record.text[match.end():])
        for record in speech for match in binding.finditer(record.text)
    ):
        return unknown
    return parsed


def ground_claims(
    draft: ModelDraft, refs: dict[str, EvidenceReference], records: list[SourceRecord],
) -> list[ExtractedClaim]:
    by_id = {claim.id: claim for claim in draft.claims}
    if len(by_id) != len(draft.claims):
        raise ValueError("Claim IDs must be unique")

    extracted = []
    for claim in draft.claims:
        if any(key not in refs for key in claim.evidence_ids):
            raise ValueError("A claim cited an unknown evidence ID")
        if any(key not in by_id for key in claim.related_claim_ids):
            raise ValueError("A claim linked to an unknown claim ID")
        targets = [by_id[key] for key in claim.related_claim_ids]
        kinds = tuple(target.kind for target in targets)
        if claim.kind in _LINKS and kinds != _LINKS[claim.kind]:
            raise ValueError("A claim linked to the wrong number or kind of claims")
        if claim.kind == "parallel" and (len(kinds) < 2 or any(kind != "action" for kind in kinds)):
            raise ValueError("A parallel claim must link at least two actions")
        if claim.kind == "state_transition" and targets[0].related_claim_ids != targets[1].related_claim_ids:
            raise ValueError("A transition must connect states of the same ingredient")

        ids = set(claim.evidence_ids)
        source_records = [record for record in records if any(ref.id in ids for ref in record.evidence)]
        if ids - {ref.id for record in source_records for ref in record.evidence}:
            raise ValueError("A claim cited evidence without a speech or visual source")
        quote = re.compile(rf"(?<!\w){re.escape(claim.source_text)}(?!\w)")
        matching = [record for record in source_records if record.supports(quote, ids)]
        speech = [record for record in matching if record.kind == "speech"]
        visible = [record for record in matching if record.kind == "visual" and not record.uncertain]
        if not matching or (claim.basis == "stated" and not speech) or (claim.basis == "observed" and not visible):
            raise ValueError("A claim's quote or basis is unsupported by its cited source")
        if (claim.kind == "action" and claim.basis == "observed"
                and not any(record.observation_kind not in {"ingredient", "utensil"} for record in visible)):
            raise ValueError("A claim's quote or basis is unsupported by its cited source")
        if claim.kind == "gesture" and claim.basis == "observed" and not any(record.gesture for record in visible):
            raise ValueError("Observed gestures require a supported visual gesture event")
        if claim.kind == "verbal_cue" and not speech:
            raise ValueError("Verbal cues require a spoken quote")
        if claim.kind == "visual_cue" and not any(record.kind == "visual" for record in matching):
            raise ValueError("Visual cues require a visual quote")

        evidence = [refs[key].model_copy(deep=True) for key in claim.evidence_ids]
        fields = claim.model_dump()
        quantity = _quantity(claim, targets[0], speech) if claim.kind == "quantity" else None
        if quantity is not None and quantity.amount is None and _MEASUREMENT.fullmatch(claim.source_text):
            fields["basis"] = "unresolved"
        extracted.append(ExtractedClaim(
            **fields, evidence=evidence,
            source_event_ids=list(dict.fromkeys(record.id for record in source_records)),
            start_seconds=min((ref.start_seconds for ref in evidence if ref.start_seconds is not None), default=None),
            end_seconds=max((ref.end_seconds for ref in evidence if ref.end_seconds is not None), default=None),
            quantity=quantity,
        ))
    return extracted


def recover_independent_claims(
    draft: ModelDraft, refs: dict[str, EvidenceReference], records: list[SourceRecord],
) -> list[ExtractedClaim]:
    """Keep the maximal dependency-closed subset that passes the original grounder.

    Links point from a claim to its prerequisites, not the other way around.
    A broken quantity must not invalidate an independently supported ingredient
    or action. Never delete links, edit text, or promote an incomplete draft.
    """
    claims = {item.id: item for item in draft.claims}
    if len(claims) != len(draft.claims):
        return []

    accepted = set()
    for item in draft.claims:
        pending = [item.id]
        closure = set()
        while pending:
            key = pending.pop()
            if key in closure:
                continue
            closure.add(key)
            if key in claims:
                pending.extend(claims[key].related_claim_ids)
        if not closure <= claims.keys():
            continue
        subset = ModelDraft(claims=[claim for claim in draft.claims if claim.id in closure])
        try:
            ground_claims(subset, refs, records)
        except ValueError:
            continue
        accepted.update(closure)
    if not accepted or len(accepted) == len(claims):
        return []
    retained = ModelDraft(claims=[item for item in draft.claims if item.id in accepted])
    return ground_claims(retained, refs, records)


def restore_source_spelling(draft: ModelDraft, records: list[SourceRecord]) -> ModelDraft:
    """Restore unique source casing and spacing only within explicitly cited records."""
    restored = []
    for claim in draft.claims:
        ids = set(claim.evidence_ids)
        words = claim.source_text.split()
        if not words or claim.kind == "quantity" or any(c.isdigit() for c in claim.source_text):
            restored.append(claim)
            continue
        pattern = re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)", re.I)
        literals = {
            match.group() for record in records
            if any(ref.id in ids for ref in record.evidence)
            for match in pattern.finditer(record.text)
            if " ".join(match.group().split()).casefold() == " ".join(words).casefold()
        }
        if len(literals) == 1:
            literal = next(iter(literals))
            if len(literal) <= 600:
                claim = claim.model_copy(update={"source_text": literal})
        restored.append(claim)
    return ModelDraft(claims=restored)


def record_selectors(records: list[SourceRecord], refs: dict[str, EvidenceReference]) -> dict[str, SourceRecord]:
    """Request-local handles. Never collide with authoritative evidence IDs."""
    selected = {}
    for index, record in enumerate(records):
        if record.include_in_prompt:
            key = f"record:{index + 1}"
            while key in refs:
                key += "_"
            selected[key] = record
    return selected


def resolve_record_citations(
    draft: ModelDraft, selectors: dict[str, SourceRecord],
) -> ModelDraft:
    """Resolve literal source selections to real evidence IDs, with no global quote search.

    Unsupported selections remain invalid and are handled by the existing grounding
    and partial-draft path. The original draft and source records are never edited.
    """
    converted = []
    for claim in draft.claims:
        keys = claim.evidence_ids
        if not any(key in selectors for key in keys):
            converted.append(claim)
            continue
        if len(keys) != 1 or keys[0] not in selectors:
            converted.append(claim)
            continue
        record = selectors[keys[0]]
        if (claim.basis == "stated" and record.kind != "speech") or (
            claim.basis == "observed" and (record.kind != "visual" or record.uncertain)
        ):
            converted.append(claim)
            continue
        words = claim.source_text.split()
        if not words:
            converted.append(claim)
            continue
        # A selected record bounds the search. Recover literal spelling only;
        # numbers, words and scripts cannot be substituted or translated.
        flags = 0 if claim.kind == "quantity" or any(c.isdigit() for c in claim.source_text) else re.I
        pattern = re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, words)) + r"(?!\w)", flags)
        matches = [
            match for match in pattern.finditer(record.text)
            if not (match.end() < len(record.text)
                    and unicodedata.category(record.text[match.end()]).startswith("M"))
        ]
        # A repeated quote has ambiguous timing. Keep it unresolved rather than
        # choosing an arbitrary occurrence (the model may use precise legacy IDs).
        if len(matches) != 1:
            converted.append(claim)
            continue
        literal = matches[0].group()
        if len(literal) > 600 or " ".join(literal.split()).casefold() != " ".join(words).casefold():
            converted.append(claim)
            continue
        quote = re.compile(rf"(?<!\w){re.escape(literal)}(?!\w)")
        if record.kind == "visual" or not any(ref.excerpt for ref in record.evidence):
            ids = [ref.id for ref in record.evidence]
        else:
            # Keep only the shortest contiguous evidence span supporting the
            # literal. No search beyond the chosen speech record.
            spans = []
            for start in range(len(record.evidence)):
                excerpts = []
                for end in range(start, min(start + 24, len(record.evidence))):
                    ref = record.evidence[end]
                    if not ref.excerpt:
                        break
                    excerpts.append(ref.excerpt)
                    joined = " ".join(excerpts)
                    if quote.search(joined):
                        spans.append([item.id for item in record.evidence[start:end + 1]])
                        break
                    if len(joined) > len(literal) + 600:
                        break
            if not spans:
                converted.append(claim)
                continue
            ids = min(spans, key=len)
        if len(ids) > 24 or not record.supports(quote, set(ids)):
            converted.append(claim)
            continue
        converted.append(ClaimDraft.model_validate({
            **claim.model_dump(), "source_text": literal, "evidence_ids": ids,
        }))
    return ModelDraft(claims=converted)
