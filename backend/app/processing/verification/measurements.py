"""Literal quantity, unit, duration, and temperature checks."""

import re
from collections import defaultdict
from decimal import Decimal
from itertools import combinations

from app.agents.contracts import ExtractedClaim
from app.agents.grounding import parse_quantity_expression
from app.processing.measurement_literals import literal_measure, qualitative_measure
from app.schemas import Quantity, ValidationIssueKind as Kind, ValidationSeverity as Severity

from .context import ValidationContext, normalized

_TRADITIONAL = re.compile(
    r"(?<!\w)(?:andaaz\s+se|andaz\s+se|thoda\s+sa|thodi\s+si|mutthi|muthi|handful|katori|chutki|"
    r"pinch|jab\s+tak\s+ho\s+jaye|अंदाज से|थोड़ा सा|मुट्ठी|चुटकी)(?!\w)", re.IGNORECASE,
)
_VAGUE = re.compile(r"(?<!\w)(?:andaaz\s+se|andaz\s+se|thoda\s+sa|thodi\s+si|jab\s+tak\s+ho\s+jaye|अंदाज से|थोड़ा सा)(?!\w)", re.IGNORECASE)
_CUSTOMARY_COUNT = re.compile(r"(?P<count>\d+|one|ek|a)\s+(?P<unit>mutthi|muthi|handfuls?)", re.IGNORECASE)
_NUMBER = r"(?:\d+(?:\.\d+)?|(?:a\s+)?(?:half|quarter)|one|two|three|four|five|six|seven|eight|nine|ten|ek|do|teen|aadha)"
_DURATION = re.compile(rf"(?<!\w){_NUMBER}\s*(?:(?:an?|एक)\s+)?(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|घंटे|मिनट)\b", re.IGNORECASE)
_TEMPERATURE = re.compile(
    rf"(?<!\w){_NUMBER}\s*(?:°\s*[CF]?|degrees?\b(?:\s+(?:celsius|fahrenheit|[CF]\b))?|"
    r"(?:celsius|fahrenheit|[CF])\b)", re.IGNORECASE,
)
_COUNTS = {"onion", "onions", "egg", "eggs", "clove", "cloves", "chili", "chilies", "chilli", "chillies",
           "tomato", "tomatoes", "potato", "potatoes", "cardamom pods"}

# Convert only within known dimensions. Customary utensils and handfuls have no fixed conversion here.
_KNOWN_UNITS = {
    "g": ("mass", "1"), "gram": ("mass", "1"), "grams": ("mass", "1"),
    "kg": ("mass", "1000"), "kilo": ("mass", "1000"), "kilos": ("mass", "1000"),
    "ml": ("volume", "1"), "milliliter": ("volume", "1"), "milliliters": ("volume", "1"),
    "millilitre": ("volume", "1"), "millilitres": ("volume", "1"), "l": ("volume", "1000"),
    "liter": ("volume", "1000"), "liters": ("volume", "1000"), "litre": ("volume", "1000"),
    "litres": ("volume", "1000"),
    "tsp": ("teaspoon", "1"), "teaspoon": ("teaspoon", "1"), "teaspoons": ("teaspoon", "1"),
    "tbsp": ("tablespoon", "1"), "tablespoon": ("tablespoon", "1"), "tablespoons": ("tablespoon", "1"),
    "mutthi": ("handful", "1"), "muthi": ("handful", "1"), "handful": ("handful", "1"),
    "handfuls": ("handful", "1"),
}


def literal_cues(text: str, kind: str) -> list[str]:
    """Return recognized numeric duration or temperature phrases."""
    pattern = {"duration": _DURATION, "temperature": _TEMPERATURE}[kind]
    return [match.group() for match in pattern.finditer(text)]


def traditional(text: str) -> bool:
    return bool(_TRADITIONAL.search(text))


def measurement(text: str) -> Quantity | None:
    quantity = parse_quantity_expression(text)
    if quantity is not None:
        return quantity
    match = _CUSTOMARY_COUNT.fullmatch(text)
    if match:
        numeral = match["count"].casefold()
        return Quantity(amount=Decimal(1 if numeral in {"ek", "one", "a"} else numeral),
                        unit=match["unit"], qualifier="exact", source_text=text)
    return None


def _scaled(quantity: Quantity) -> tuple[str, Decimal]:
    unit = normalized(quantity.unit or "")
    dimension, scale = _KNOWN_UNITS.get(unit, (unit, "1"))
    assert quantity.amount is not None
    return dimension, quantity.amount * Decimal(scale)


def _linked_ingredients(ctx: ValidationContext) -> set[str]:
    return {edge.target.removeprefix("claim:") for edge in ctx.doc.edges
            if edge.relation in {"uses_ingredient", "transforms_ingredient"}}


def _usage_groups(ctx: ValidationContext, claim: ExtractedClaim) -> set[str]:
    ids = {ref.id for ref in ctx.citations[claim.id]}
    return {event.id for event in ctx.doc.aligned_events if ids.intersection(ref.id for ref in event.evidence)}


def _same_usage(
    ctx: ValidationContext, ingredient: str, left: ExtractedClaim, right: ExtractedClaim,
) -> str | None:
    groups = _usage_groups(ctx, left) & _usage_groups(ctx, right)
    if not groups or left.start_seconds is None or right.start_seconds is None or (
        left.end_seconds is None or right.end_seconds is None
    ):
        return None
    if max(left.start_seconds, right.start_seconds) < min(left.end_seconds, right.end_seconds):
        return min(groups)
    # Sequential mentions can still share a usage if one explicit use spans both,
    # and no other use can account for either mention.
    action_ids = {edge.source.removeprefix("claim:") for edge in ctx.doc.edges
                  if edge.relation in {"uses_ingredient", "transforms_ingredient"} and edge.target == f"claim:{ingredient}"}
    matches = []
    for claim in (left, right):
        matches.append({
            key for key in action_ids
            if ctx.actions[key].start_seconds is not None and ctx.actions[key].end_seconds is not None
            and ctx.actions[key].start_seconds <= claim.start_seconds <= ctx.actions[key].end_seconds
        })
    if len(matches[0]) == 1 and matches[0] == matches[1]:
        return next(iter(matches[0]))
    return None


def check_measurements(ctx: ValidationContext) -> None:
    used = _linked_ingredients(ctx)
    comparable: dict[str, list[ExtractedClaim]] = defaultdict(list)
    quantity_subjects = {}
    for edge in ctx.doc.edges:
        if edge.relation == "has_quantity":
            quantity_subjects[edge.target.removeprefix("claim:")] = edge.source.removeprefix("claim:")

    for key, claim in sorted(ctx.claims.items()):
        refs = ctx.citations[key]
        if claim.kind != "quantity":
            for name in ("duration", "temperature"):
                if any(not ctx.spoken_quote(phrase, refs, positive_literal=True)
                       for phrase in literal_cues(claim.source_text, name)):
                    ctx.issue(f"measurement.unsupported_{name}", "measurement", Kind.UNSUPPORTED_QUANTITY, Severity.ERROR,
                              f"The numerical {name} is absent from the cited statements. Frame times and appearance do not establish it.", [key])
            continue

        quantity = claim.quantity
        ingredient_id = quantity_subjects.get(key)
        utterance = measurement(claim.source_text)
        if quantity is None or quantity.amount is None:
            if traditional(claim.source_text):
                ctx.issue("measurement.traditional_expression", "measurement", Kind.OTHER, Severity.INFO,
                          "The original customary instruction is usable as a qualitative cue.", [key])
            elif utterance is not None and ctx.spoken_quote(claim.source_text, refs, positive_literal=True):
                ctx.issue("measurement.literal_available", "measurement", Kind.OTHER, Severity.WARNING,
                          "A literal amount is available in the source but is not stored as a number.", [key])
            elif ingredient_id in used:
                # A reviewed literal range or named measure can be retained verbatim.
                # Personal capacities are resolved separately when the recipe is approved.
                if (claim.basis == "stated"
                        and any(ref.source_kind == "human" and ref.excerpt == claim.source_text for ref in refs)
                        and (literal_measure(claim.source_text) is not None or qualitative_measure(claim.source_text))):
                    continue
                ctx.ask(claim, "quantity", "How much of this ingredient should be used, and with which measure?",
                        "A used ingredient has an unresolved amount.", subject=ingredient_id, category="measurement")
            continue

        if quantity.source_text is not None and quantity.source_text != claim.source_text:
            ctx.issue("measurement.changed_expression", "measurement", Kind.UNSUPPORTED_QUANTITY, Severity.ERROR,
                      "The stored measurement wording differs from the original claim.", [key])
        if _VAGUE.search(claim.source_text) or (traditional(claim.source_text) and utterance is None):
            ctx.issue("measurement.traditional_exactification", "measurement", Kind.UNSUPPORTED_QUANTITY, Severity.ERROR,
                      "The customary phrase cannot be replaced with an invented numerical amount.", [key])
            continue
        if utterance is None or not ctx.spoken_quote(claim.source_text, refs, positive_literal=True):
            ctx.issue("measurement.unsupported_quantity", "measurement", Kind.UNSUPPORTED_QUANTITY, Severity.ERROR,
                      "The numeric amount lacks a matching literal spoken or expert measurement.", [key])
            continue
        if not quantity.unit and utterance.unit:
            ctx.issue("measurement.missing_unit", "measurement", Kind.UNSUPPORTED_QUANTITY, Severity.ERROR,
                      "The recorded number has lost the unit stated in the source.", [key])
            continue
        if _scaled(quantity) != _scaled(utterance) or (utterance.qualifier == "approximate" and quantity.qualifier == "exact"):
            ctx.issue("measurement.invalid_conversion", "measurement", Kind.UNSUPPORTED_QUANTITY, Severity.ERROR,
                      "The stored amount, unit, or precision does not match the source measurement.", [key])
            continue
        ingredient = ctx.claims.get(ingredient_id or "")
        if not quantity.unit and (ingredient is None or normalized(ingredient.source_text) not in _COUNTS):
            ctx.ask(claim, "quantity", "What unit or utensil goes with this amount?",
                    "The source gives a bare number and a countable ingredient is not established.",
                    subject=ingredient_id, category="measurement", rule_id="measurement.missing_unit",
                    kind=Kind.UNSUPPORTED_QUANTITY)
        if ingredient_id and quantity.qualifier == "exact":
            comparable[ingredient_id].append(claim)

    for ingredient_id, claims in sorted(comparable.items()):
        for left, right in combinations(claims, 2):
            a, b = _scaled(left.quantity), _scaled(right.quantity)
            shared_usage = _same_usage(ctx, ingredient_id, left, right)
            if a[0] == b[0] and a[1] != b[1] and shared_usage:
                ctx.ask(left, "quantity", "Which amount applies to this use of the ingredient?",
                        "Two exact amounts disagree in the same aligned use of the ingredient.",
                        subject=f"{ingredient_id}:{shared_usage}", category="measurement",
                        rule_id="measurement.conflicting_quantities", kind=Kind.CONTRADICTION, related_ids=[right.id], identity_text="amount")
