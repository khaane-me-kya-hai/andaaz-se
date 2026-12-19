"""Adapt published measurements without changing claims, evidence or recipes."""

from fractions import Fraction
from typing import Annotated, Literal

from pydantic import AfterValidator

from app.agents.contracts import ExtractedClaim
from app.processing.graph.contracts import ClaimNode, CookGraphDocument
from app.processing.measurement_literals import METRIC_UNITS, LiteralMeasure, literal_measure, normalize_measure, qualitative_measure
from app.schemas import ContractId, ContractModel, EvidenceReference
from app.schemas.calibration import Calibration, CalibrationBasis, SourceBinding


def _batch_scale(value: float) -> int | float:
    if value not in (0.5, 1, 2, 3, 4):
        raise ValueError("Choose half a batch or a whole number between 1 and 4.")
    return int(value) if value >= 1 else value


BatchScale = Annotated[float, AfterValidator(_batch_scale)]


Precision = Literal["exact", "range", "estimate", "estimated_range"]


class Measurement(ContractModel):
    low: str
    high: str | None
    unit: str
    precision: Precision
    rounded: bool


class MeasurementAdaptation(ContractModel):
    claim_id: ContractId
    ingredient_id: ContractId
    original: str
    original_quantity: Measurement | None
    source: Literal["expert", "recording", "unconfirmed"]
    evidence: list[EvidenceReference]
    standard: Measurement | None
    adapted: Measurement | None
    source_calibration: CalibrationBasis | None
    reason: Literal["qualitative", "unconfirmed", "unsupported_expression", "source_calibration_required",
                    "incompatible_units"] | None


class Translation(ContractModel):
    revision_id: ContractId
    target: CalibrationBasis | None
    scale_factor: BatchScale = 1
    measurements: list[MeasurementAdaptation]


def expert_measurement(claim: ExtractedClaim) -> bool:
    return claim.basis == "stated" and any(
        ref.source_kind == "human" and ref.excerpt == claim.source_text for ref in claim.evidence
    )


def confirmed_measurement(claim: ExtractedClaim, measure: LiteralMeasure) -> bool:
    if expert_measurement(claim):
        return True
    # TacitVerify already verifies that a stored numeric amount is supported by the recording.
    quantity = claim.quantity
    return bool(
        claim.basis == "stated" and quantity and quantity.amount is not None
        and any(ref.source_kind == "speech" for ref in claim.evidence)
        and measure.high is None and Fraction(quantity.amount) == measure.low
        and normalize_measure(quantity.unit or "") == measure.unit
        and (quantity.qualifier == "approximate") == measure.estimated
    )


def matches_source(claim: ExtractedClaim, calibration: Calibration) -> bool:
    measure = literal_measure(claim.source_text)
    return bool(
        measure and measure.unit not in METRIC_UNITS and confirmed_measurement(claim, measure)
        and measure.unit in {normalize_measure(name) for name in [calibration.name, *calibration.aliases]}
    )


def _decimal(value: Fraction) -> tuple[str, bool]:
    # Round the displayed result only, after all arithmetic. Keep the precision flag explicit.
    scale = 1_000_000
    scaled, remainder = divmod(value.numerator * scale, value.denominator)
    if remainder * 2 >= value.denominator:
        scaled += 1
    if value and scaled == 0:
        return f"{value.numerator}/{value.denominator}", False
    integer, digits = divmod(scaled, scale)
    rendered = f"{integer}.{digits:06d}".rstrip("0").rstrip(".")
    return rendered, bool(remainder)


def _measurement(measure: LiteralMeasure, unit: str, scale: Fraction = Fraction(1)) -> Measurement:
    low, rounded = _decimal(measure.low * scale)
    high, rounded_high = _decimal(measure.high * scale) if measure.high is not None else (None, False)
    precision = ("estimated_range" if measure.estimated else "range") if high is not None else (
        "estimate" if measure.estimated else "exact"
    )
    return Measurement(low=low, high=high, unit=unit, precision=precision, rounded=rounded or rounded_high)


def _capacity_ml(basis: CalibrationBasis) -> Fraction:
    return Fraction(basis.capacity) * METRIC_UNITS[basis.unit][1]


def _adapt(
    claim: ExtractedClaim, ingredient_id: str, source: CalibrationBasis | None, target: CalibrationBasis | None,
    quantity_scale: BatchScale = 1,
) -> MeasurementAdaptation:
    measure = literal_measure(claim.source_text)
    expert = expert_measurement(claim)
    confirmed = measure is not None and confirmed_measurement(claim, measure)
    origin = "expert" if expert else "recording" if confirmed else "unconfirmed"
    result = MeasurementAdaptation(
        claim_id=claim.id, ingredient_id=ingredient_id, original=claim.source_text,
        original_quantity=None, source=origin, evidence=claim.evidence, standard=None, adapted=None,
        source_calibration=source, reason=None,
    )
    if qualitative_measure(claim.source_text):
        result.reason = "qualitative"
    elif measure is None:
        result.reason = "unsupported_expression" if expert else "unconfirmed"
    elif not confirmed:
        result.reason = "unconfirmed"
    else:
        result.original_quantity = _measurement(measure, measure.unit)
        metric = METRIC_UNITS.get(measure.unit)
        if metric:
            unit, scale = metric
        elif source is not None:
            unit, scale = "ml", _capacity_ml(source)
        else:
            result.reason = "source_calibration_required"
            return result
        result.standard = _measurement(measure, unit, scale * Fraction(quantity_scale))
        if target is not None:
            if unit == "ml":
                result.adapted = _measurement(measure, target.name, scale / _capacity_ml(target) * Fraction(quantity_scale))
            else:
                result.reason = "incompatible_units"
    return result


def translate_recipe(
    revision_id: str, graph: CookGraphDocument, bindings: list[SourceBinding], target: CalibrationBasis | None,
    *, quantity_scale: BatchScale = 1,
) -> Translation:
    quantity_scale = _batch_scale(quantity_scale)
    claims = {node.id: node.claim for node in graph.nodes if isinstance(node, ClaimNode)}
    sources = {binding.claim_id: binding.calibration for binding in bindings}
    measurements = [
        _adapt(claims[edge.target], claims[edge.source].id, sources.get(claims[edge.target].id), target, quantity_scale)
        for edge in graph.edges if edge.relation == "has_quantity"
    ]
    return Translation(revision_id=revision_id, target=target, scale_factor=quantity_scale, measurements=measurements)
