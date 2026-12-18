"""Clarification regressions expressed against the selected PKS contracts."""

from datetime import timedelta, timezone

import pytest

from app.processing.clarification import ClarificationLifecycle as Status, InvalidClarificationTransition
from test_clarification_service import NOW, PERMISSIONS, apply, create, review, submit
from app.processing.clarification import ClarificationService, InMemoryClarificationRepository


@pytest.fixture
def service():
    now = iter(NOW + timedelta(seconds=i) for i in range(100))
    return ClarificationService(
        InMemoryClarificationRepository(), clock=lambda: next(now),
        authorize=lambda actor, draft, operation: draft in {"recipe", "other"}
        and operation in PERMISSIONS.get(actor, set()),
    )


def test_unresolved_quantity_needs_answer_review_and_revalidation(service):
    draft = create(service)
    case, = draft.cases
    assert case.status == Status.PENDING
    assert case.request.expected_answer_type == "quantity"
    submitted = submit(service, case, {"kind": "quantity", "text": "2 cups"})
    assert submitted.status == Status.ANSWERED
    with pytest.raises(InvalidClarificationTransition):
        apply(service, case)
    reviewed = review(service, case)
    assert reviewed.status == Status.APPROVED
    revised = apply(service, case)
    assert revised.parent_id == draft.current_revision_id
    assert revised.validation.status == "passed"
    assert revised.corrections[0].changes[0].after.quantity.amount == 2


def test_unknown_quantity_is_preserved_as_a_qualitative_answer(service):
    draft = create(service)
    case, = draft.cases
    submit(service, case, {"kind": "quantity", "text": "Andaaz se"})
    review(service, case)
    revised = apply(service, case)
    quantity = revised.corrections[0].changes[0].after.quantity
    assert quantity.amount is None
    assert quantity.unit is None
    assert quantity.source_text == "Andaaz se"
