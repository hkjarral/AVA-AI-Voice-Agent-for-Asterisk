"""The builder's verified source is exposed for review without a word gate."""

import pytest

from assistant.draft_grounding import verified_quotes


@pytest.mark.parametrize(
    "quote",
    [
        "yes",
        "ok",
        "no",
        "sí",
        "alright",
        "sounds good",
        "yup",
        "dale",
        "adelante",
        "👍",
        "k",
        "What should this do?",
    ],
)
def test_typed_boolean_source_is_checked_for_provenance_not_acknowledgment_words(quote):
    quotes = {"section": quote, "changes.enabled": quote}
    args = {
        "section": "barge_in",
        "changes": {"enabled": False},
        "reason": "Builder interpretation",
        "operator_quotes": quotes,
    }
    assert (
        verified_quotes("propose_setting_change", args, (quote,), directory=[])
        == quotes
    )


def test_fabricated_source_remains_unresolved_without_a_word_gate():
    args = {
        "section": "barge_in",
        "changes": {"enabled": False},
        "reason": "Builder interpretation",
        "operator_quotes": {"section": "not typed", "changes.enabled": "not typed"},
    }
    assert (
        verified_quotes("propose_setting_change", args, ("yes",), directory=[]) is None
    )
