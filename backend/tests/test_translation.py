"""Literal adaptation, private calibration, and publication snapshots."""

from datetime import datetime, timezone
from decimal import Decimal
from fractions import Fraction
from uuid import UUID, uuid4

import pytest

from app.agents.contracts import ExtractedClaim, ExtractionOutcome
from app.processing.graph import build_cookgraph
from app.processing.measurement_literals import literal_measure
from app.processing.translation import translate_recipe
from app.schemas import EvidenceReference, Quantity
from app.schemas.calibration import CalibrationBasis, CalibrationInput, SourceBinding
from app.storage.calibrations import CalibrationRepository
from test_pipeline_api import api, video_bytes  # noqa: F401


def basis(name, capacity, unit="ml"):
    return CalibrationBasis(utensil_id=uuid4(), version=1, name=name, capacity=Decimal(capacity), unit=unit,
                            method="Measured in a marked jug", confirmed_by="cook",
                            confirmed_at=datetime.now(timezone.utc))


def adapt(text, *, human=True, quantity=None, source=None, target=None, quantity_scale=1):
    ref = EvidenceReference(id="source-evidence", source_kind="human" if human else "speech",
                            source_id="video", excerpt=text, start_seconds=None if human else 4.25)
    claims = [
        ExtractedClaim(id="onion", kind="ingredient", basis="stated", source_text="onion", evidence_ids=[ref.id],
                       evidence=[ref], source_event_ids=[]),
        ExtractedClaim(id="qty", kind="quantity", basis="stated", source_text=text, evidence_ids=[ref.id],
                       evidence=[ref], source_event_ids=[], related_claim_ids=["onion"], quantity=quantity),
    ]
    graph = build_cookgraph(ExtractionOutcome(job_id="job", source_video_id="video", status="draft",
                                              claims=claims, evidence=[ref])).document
    bindings = [SourceBinding(claim_id="qty", calibration=source)] if source else []
    result, = translate_recipe("revision", graph, bindings, target, quantity_scale=quantity_scale).measurements
    assert result.original == text and result.evidence == [ref]
    return result


@pytest.mark.parametrize(("text", "low", "high", "unit", "precision"), [
    ("0.36 l", "360", None, "ml", "exact"),
    ("500 mg", "0.5", None, "g", "exact"),
    ("1.5 kg", "1500", None, "g", "exact"),
    ("about 1–2 l", "1000", "2000", "ml", "estimated_range"),
    ("between 1/4 and 1/2 L", "250", "500", "ml", "range"),
    ("about ½ L", "500", None, "ml", "estimate"),
])
def test_metric_conversion_preserves_range_and_uncertainty(text, low, high, unit, precision):
    result = adapt(text)
    assert result.source == "expert" and result.reason is None
    assert result.standard.model_dump() == {
        "low": low, "high": high, "unit": unit, "precision": precision, "rounded": False,
    }


@pytest.mark.parametrize(("text", "ml", "cups", "rounded"), [
    ("2 of Mum’s katoris", "360", "1.5", False),
    ("Half a source katori", "90", "0.375", False),
    ("1 1/2 source katoris", "270", "1.125", False),
])
def test_personal_conversion_preserves_source_method_and_target_capacity(text, ml, cups, rounded):
    source = basis("Mum’s katori", "180")
    result = adapt(text, source=source, target=basis("My cup", "0.24", "l"))
    assert result.source_calibration == source
    assert result.standard.low == ml and result.adapted.low == cups and result.adapted.rounded is rounded


def test_range_and_repeating_ratio_round_only_for_display():
    result = adapt("1 to 2 source katoris", source=basis("Mum’s katori", "180"), target=basis("My cup", "270"))
    assert (result.standard.low, result.standard.high) == ("180", "360")
    assert (result.adapted.low, result.adapted.high, result.adapted.precision) == ("0.666667", "1.333333", "range")
    assert result.adapted.rounded
    assert literal_measure("⅓ source katori").low == Fraction(1, 3)
    tiny = adapt("0.000001 ml", target=basis("Large vessel", "1000"))
    assert tiny.adapted.low == "1/1000000000" and not tiny.adapted.rounded


@pytest.mark.parametrize(("text", "human", "reason"), [
    ("one katori", True, "source_calibration_required"),
    ("2 glasses", False, "unconfirmed"),
    ("360 ml", False, "unconfirmed"),
    ("thoda sa", True, "qualitative"),
    ("andaaz se", True, "qualitative"),
    ("2 cups as needed", True, "qualitative"),
    ("1 cup or 2 cups", True, "unsupported_expression"),
    ("1 g to 2 ml", True, "unsupported_expression"),
    ("2 to 1 g", True, "unsupported_expression"),
    ("up to 2 cups", True, "unsupported_expression"),
    ("2 1/0 cups", True, "unsupported_expression"),
])
def test_missing_and_ambiguous_values_stay_unconverted(text, human, reason):
    result = adapt(text, human=human)
    assert result.reason == reason
    assert result.standard is None and result.adapted is None


def test_scaling_changes_only_confirmed_numeric_values_and_preserves_source_wording():
    source = basis("Mum’s katori", "180")
    target = basis("My cup", "240")
    scaled = adapt("2 of Mum’s katoris", source=source, target=target, quantity_scale=3)
    assert scaled.original == "2 of Mum’s katoris"
    assert scaled.original_quantity.low == "2"
    assert scaled.standard.low == "1080"
    assert scaled.adapted.low == "4.5"

    unresolved = adapt("2 glasses", human=False, quantity_scale=3)
    assert unresolved.original == "2 glasses"
    assert unresolved.source == "unconfirmed"
    assert unresolved.standard is None and unresolved.adapted is None
    assert unresolved.reason == "unconfirmed"


def test_quantity_scale_is_bounded():
    with pytest.raises(ValueError, match="between 1 and 4"):
        translate_recipe("revision", None, [], None, quantity_scale=5)


def test_grounded_standard_mass_is_not_converted_to_volume():
    result = adapt("200 g", human=False, quantity=Quantity(amount=Decimal(200), unit="g", qualifier="exact"),
                   target=basis("My cup", "240"))
    assert result.source == "recording" and result.standard.low == "200"
    assert result.adapted is None and result.reason == "incompatible_units"


def calibration(name, capacity, *, aliases=None, confirmed=True):
    return {"name": name, "aliases": aliases or [], "capacity": capacity, "unit": "ml",
            "method": "Measured with a marked jug", "confirmed": confirmed}


def test_calibration_crud_applies_owner_scope_and_optimistic_versions(api):
    route = "/utensils"
    body = calibration("My cup", "240", aliases=["steel cup"])
    assert api.request("GET", route, actor=None).status_code == 401
    for invalid in [
        {**body, "capacity": "0"}, {**body, "capacity": "-1"}, {**body, "capacity": "NaN"},
        {**body, "unit": "g"}, {**body, "aliases": ["my CUP"]}, {**body, "owner_id": "expert"},
    ]:
        assert api.request("POST", route, json=invalid).status_code == 422, invalid
    created = api.request("POST", route, json=body)
    assert created.status_code == 201 and created.headers["cache-control"] == "no-store"
    first = created.json()
    url = route + "/" + first["id"]
    assert api.request("GET", route, actor="expert").json() == []
    assert api.request("GET", url, actor="expert").status_code == 404
    assert api.request("PUT", url, actor="expert", json={**body, "version": 1}).status_code == 404
    assert api.request("DELETE", url + "?version=1", actor="expert").status_code == 404
    second = api.request("PUT", url, json={**body, "version": 1, "capacity": "250", "confirmed": False}).json()
    assert second["version"] == 2 and not second["confirmed"]
    assert api.request("GET", url).json() == second
    assert api.request("PUT", url, json={**body, "version": 1}).status_code == 409
    assert api.request("DELETE", url + "?version=1").status_code == 409
    assert api.request("DELETE", url + "?version=2").status_code == 204
    assert api.request("GET", url).status_code == 404
    assert api.request("GET", route).json() == []


def test_family_adaptation_uses_the_approved_source_snapshot(api, video_bytes):
    api.extra_quantity = True
    source = api.upload(video_bytes)
    api.config.api_reviewer_grants = {"expert": {source: "owner"}}
    recipe = f"/recipes/{source}"
    assert api.request("POST", f"/jobs/{source}/start").status_code == 202
    assert api.job(source)["status"] == "awaiting_clarification"
    initial = api.request("GET", recipe + "/draft").json()
    current = recipe + "/revisions/" + initial["id"]
    cases = api.request("GET", recipe + "/clarifications").json()
    assert len(cases) == 2
    for case in cases:
        text = "2 of Mum’s katoris" if case["request"]["claim_id"] == "qty" else "thoda sa"
        path = current + "/clarifications/" + case["id"]
        answer = api.request("POST", path + "/answer", actor="expert", json={
            "answer": {"kind": "quantity", "text": text}, "reason": "Family cook confirmed the wording",
        })
        assert answer.status_code == 200, answer.text
        assert api.request("POST", path + "/review", json={"approved": True, "reason": "Confirmed"}).status_code == 200

    fixed = api.request("POST", current + "/corrections", json={"case_ids": [item["id"] for item in cases]})
    assert fixed.status_code == 200, fixed.text
    draft = fixed.json()
    assert draft["validation"]["status"] == "passed", draft["validation"]
    current = recipe + "/revisions/" + draft["id"]
    path = recipe + "/adapt-measurements"
    assert api.request("POST", path, json={"revision_id": draft["id"]}).status_code == 404

    source_body = calibration("Mum’s katori", "180", aliases=["Mum’s katoris"])
    local = api.request("POST", "/utensils", json={**source_body, "confirmed": False}).json()
    local_path = "/utensils/" + local["id"]
    target_body = calibration("My cups", "240")
    target = api.request("POST", "/utensils", actor="expert", json={**target_body, "confirmed": False}).json()
    target_path = "/utensils/" + target["id"]
    binding = {"claim_id": "qty", "utensil_id": local["id"], "version": local["version"]}
    approval = {"title": "Family onions", "source_utensils": [binding]}
    assert api.request("POST", current + "/publication-approval", json=approval).status_code == 409
    local = api.request("PUT", local_path, json={**source_body, "version": 1}).json()
    assert api.request("POST", current + "/publication-approval", json=approval).status_code == 409
    binding["version"] = local["version"]
    foreign = {**approval, "source_utensils": [{**binding, "utensil_id": target["id"], "version": target["version"]}]}
    assert api.request("POST", current + "/publication-approval", json=foreign).status_code == 404
    assert api.request("POST", current + "/publication-approval", actor="expert", json=approval).status_code == 403
    competing = {**approval, "source_utensils": [{**binding, "claim_id": "extra-qty"}]}
    assert api.request("POST", current + "/publication-approval", json=competing).status_code == 409

    # Simulate an edit after approval read the mapping but before its transaction committed.
    repository = CalibrationRepository(api.pipeline.owner("owner"))
    api.dynamo.before_commit = lambda: repository.update(
        UUID(local["id"]), local["version"], CalibrationInput.model_validate(source_body),
    )
    assert api.request("POST", current + "/publication-approval", json=approval).status_code == 409
    binding["version"] = api.request("GET", local_path).json()["version"]
    approved = api.request("POST", current + "/publication-approval", json=approval)
    assert approved.status_code == 200, approved.text
    # The publication must use 180 ml even if the personal mapping changes between approval and publish.
    updated = api.request("PUT", local_path, json={**source_body, "version": binding["version"], "capacity": "200"})
    assert updated.status_code == 200
    published = api.request("POST", current + "/publish", json={"approval_id": approved.json()["id"]})
    assert published.status_code == 200, published.text
    graph_before = api.request("GET", recipe + "/graph", actor="expert").json()
    evidence_before = api.request("GET", recipe + "/evidence", actor="expert").json()
    assert api.request("DELETE", local_path + f"?version={updated.json()['version']}").status_code == 204

    request = {"revision_id": draft["id"], "target": {"utensil_id": target["id"], "version": 1}}
    assert api.request("POST", path, actor="expert", json=request).status_code == 422
    assert api.request("POST", path, actor="outsider", json=request).status_code == 404
    assert api.request("POST", path, actor=None, json=request).status_code == 401
    assert api.request("POST", path, actor="owner", json=request).status_code == 404
    target = api.request("PUT", target_path, actor="expert", json={**target_body, "version": 1}).json()
    assert api.request("POST", path, actor="expert", json=request).status_code == 409
    request["target"]["version"] = target["version"]
    wrong_revision = {**request, "revision_id": initial["id"]}
    assert api.request("POST", path, actor="expert", json=wrong_revision).status_code == 409

    response = api.request("POST", path, actor="expert", json=request)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store", response.text
    values = {item["claim_id"]: item for item in response.json()["measurements"]}
    measured, unresolved = values["qty"], values["extra-qty"]
    assert measured["original"] == "2 of Mum’s katoris"
    assert measured["source_calibration"]["capacity"] == "180"
    assert measured["source_calibration"]["version"] == binding["version"]
    assert measured["standard"]["low"] == "360" and measured["adapted"]["low"] == "1.5"
    assert any(ref["start_seconds"] is not None for ref in measured["evidence"])
    assert all(ref["uri"] is None for ref in measured["evidence"])
    assert unresolved["original"] == "thoda sa" and unresolved["reason"] == "qualitative"
    assert unresolved["standard"] is None and unresolved["adapted"] is None
    assert api.request("GET", recipe + "/graph", actor="expert").json() == graph_before
    assert api.request("GET", recipe + "/evidence", actor="expert").json() == evidence_before
    assert api.request("GET", recipe + "/published", actor="expert").json() == published.json()


def test_half_batch_preserves_range_and_unsupported_amounts():
    item = adapt("about 1–2 l", quantity_scale=.5)
    assert (item.standard.low, item.standard.high) == ("500", "1000")
    assert item.original_quantity.low == "1"
    assert adapt("2 glasses", human=False, quantity_scale=.5).standard is None
    for invalid in [0, .25, 1.5, 4.1]:
        with pytest.raises(ValueError):
            adapt("1 l", quantity_scale=invalid)
