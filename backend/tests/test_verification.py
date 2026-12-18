"""Verification regression expressed against the selected PKS CookGraph."""

from test_tacitverify import check, item, rules


def test_visual_only_observation_remains_valid_without_invented_measurement():
    result = check(
        item("onion", "ingredient", "onions"),
        item("chop", "action", "Chop the onions", ["onion"]),
        item("soft", "ingredient_state", "onions look soft", ["onion"], basis="observed"),
        item("checkpoint", "checkpoint", "onions look soft", ["chop"], basis="observed"),
    )
    assert result.status in {"passed", "requires_clarification"}
    assert "measurement.unsupported_quantity" not in rules(result)
    assert not any("quantity" in request.expected_answer_type for request in result.clarification_requests)
