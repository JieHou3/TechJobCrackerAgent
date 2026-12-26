import pytest

from tests.p5i_rehearsal import rehearse


def test_synthetic_stops_before_submit():
    result = rehearse()
    assert result["status"] == "awaiting_user"
    assert result["filled"] == 5
    assert result["manual"] == ["sponsor", "graduation", "consent"]
    assert result["submits"] == result["requests"] == 0


@pytest.mark.parametrize(
    "case",
    [
        "wrong_job",
        "stale",
        "prefilled",
        "captcha",
        "ssn",
        "payment",
        "arbitration",
        "ambiguous",
        "unknown_option",
        "different_label",
        "unnamed",
    ],
)
def test_stops_before_any_writes(case):
    result = rehearse(case)
    assert result["status"] == "blocked"
    assert result["filled"] == result["submits"] == result["requests"] == 0


@pytest.mark.parametrize("case", ["swapped", "changed_pdf", "reset", "changed_post", "silent_consent"])
def test_no_false_success_after_change(case):
    with pytest.raises(ValueError):
        rehearse(case)


def test_synthetic_click_is_observed_even_if_native_validation_would_block():
    result = rehearse("synthetic_click_guard")
    assert result["status"] == "blocked" and result["submits"] == 1 and result["requests"] == 0
