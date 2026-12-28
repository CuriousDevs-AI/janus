"""What a model writes around a record it names, and the script it is asked to answer in."""

import pytest

from janus_api.crm.ai_agent import _script_note, _tidy


@pytest.mark.parametrize(
    ("written", "shown"),
    [
        ("3 lakh in November.【lead 12560](/leads/12560)", "[lead 12560](/leads/12560)"),
        ("in November【QA Rao](/leads/12560).", "[QA Rao](/leads/12560)."),
        ("Done 【deal 7】(/deals/7) now", "[deal 7](/deals/7) now"),
    ],
)
def test_a_link_opened_with_the_wrong_bracket_is_a_link(written: str, shown: str) -> None:
    text = _tidy(written)
    assert text.endswith(" " + shown) and "【" not in text


def test_other_marks_go_and_right_links_stay() -> None:
    assert _tidy("Yes【4†L1】, see [Asha](/leads/5).") == "Yes, see [Asha](/leads/5)."


def test_roman_hinglish_is_answered_in_roman_letters() -> None:
    assert "Roman letters" in _script_note("Iska stage kya hai?")
    assert _script_note("What is the stage?") == ""
    assert _script_note("इसका स्टेज क्या है?") == ""
