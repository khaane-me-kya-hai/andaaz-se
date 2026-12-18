"""Literal syntax for adapting measurements, independent of evidence and storage."""

import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction

# Base units are millilitres and grams. A cup or spoon has no default capacity.
_METRIC = {
    "ml": ("ml", 1, "ml milliliter milliliters millilitre millilitres"),
    "l": ("ml", 1000, "l liter liters litre litres"),
    "mg": ("g", Fraction(1, 1000), "mg milligram milligrams"),
    "g": ("g", 1, "g gram grams ग्राम"),
    "kg": ("g", 1000, "kg kilogram kilograms kilo kilos"),
}
METRIC_UNITS = {
    alias: (base, Fraction(scale)) for base, scale, aliases in _METRIC.values() for alias in aliases.split()
}

_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
    "seven": "7", "eight": "8", "nine": "9", "ten": "10", "half": "1/2", "quarter": "1/4",
    "ek": "1", "do": "2", "teen": "3", "char": "4", "aadha": "1/2",
    "एक": "1", "दो": "2", "तीन": "3", "चार": "4", "आधा": "1/2", "आधी": "1/2",
}
_NUMBER = rf"(?:\d{{1,9}} ?[1-9]\d{{0,2}}/[1-9]\d{{0,2}}|\d{{1,9}}/[1-9]\d{{0,2}}|\d{{1,9}}(?:\.\d{{1,6}})?|{'|'.join(_WORDS)})"
_COUNT = re.compile(rf"^(?P<count>{_NUMBER})(?![\d./])(?:\s*(?:of\s+|an?\s+)?(?P<unit>[^0-9/]+))?$")
_RANGE = re.compile(r"\s+to\s+|\s*[-–—]\s*(?=\d)")
_ESTIMATE = re.compile(r"^(?:about|around|roughly|approximately|lagbhag|करीब|लगभग)\s+")
_QUALITATIVE = re.compile(
    r"(?<!\w)(?:andaaz\s+se|andaz\s+se|thoda\s+sa|thodi\s+si|as\s+needed|to\s+taste|"
    r"jitna\s+chahiye|jab\s+tak|अंदाज से|थोड़ा सा)(?!\w)"
)
_AMBIGUOUS_UNIT = re.compile(
    r"(?<!\w)(?:or|and|about|between|plus|minus|depending|until|more|less|up to|at least|"
    r"seconds?|minutes?|hours?|degrees?)(?!\w)"
)


@dataclass(frozen=True)
class LiteralMeasure:
    low: Fraction
    high: Fraction | None
    unit: str
    estimated: bool


def normalize_measure(text: str) -> str:
    for glyph, fraction in {"½": "1/2", "¼": "1/4", "¾": "3/4", "⅓": "1/3", "⅔": "2/3"}.items():
        text = re.sub(r"(?<=\d)" + glyph, " " + fraction, text)
        text = text.replace(glyph, fraction)
    return " ".join(unicodedata.normalize("NFKC", text).replace("’", "'").casefold().split())


def qualitative_measure(text: str) -> bool:
    return bool(_QUALITATIVE.search(normalize_measure(text)))


def _part(text: str) -> tuple[Fraction, str] | None:
    match = _COUNT.fullmatch(text)
    if not match:
        return None
    count = _WORDS.get(match["count"], match["count"])
    tokens = count.split()
    unit = (match["unit"] or "").strip()
    if unit and (
        len(unit) > 80 or not unit[0].isalpha() or _AMBIGUOUS_UNIT.search(unit)
        or any(not (character.isalpha() or unicodedata.category(character).startswith("M") or character in " '-")
               for character in unit)
    ):
        return None
    return sum((Fraction(token) for token in tokens), Fraction()), unit


def literal_measure(text: str) -> LiteralMeasure | None:
    """Read a full amount or range. Evidence and personal-unit binding are checked by callers."""
    text = normalize_measure(text)
    if _QUALITATIVE.search(text):
        return None
    estimate = _ESTIMATE.match(text)
    if estimate:
        text = text[estimate.end():]
    if text.startswith("between "):
        terms = text.removeprefix("between ").split(" and ")
        if len(terms) != 2:
            return None
    else:
        terms = _RANGE.split(text, maxsplit=1)
    first = _part(terms[0])
    if first is None:
        return None
    low, unit = first
    if len(terms) == 1:
        return LiteralMeasure(low, None, unit, bool(estimate)) if unit else None
    second = _part(terms[1])
    if second is None:
        return None
    high, end_unit = second
    if high <= low or not (unit or end_unit):
        return None
    if unit and end_unit and unit != end_unit and (
        unit not in METRIC_UNITS or METRIC_UNITS[unit] != METRIC_UNITS.get(end_unit)
    ):
        return None
    return LiteralMeasure(low, high, unit or end_unit, bool(estimate))
