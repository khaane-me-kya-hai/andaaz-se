"""Unit tests for graph-grounded deterministic answer behavior."""
from app.processing.graphrag import answer_question, interpret


def test_supported_question_categories_are_bounded_and_deterministic():
    assert interpret("How much salt did she add?") == "quantity"
    assert interpret("How much salt?") == interpret("How much salt?")
