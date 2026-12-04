"""Tests for output locators and reading the produced value."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from necromancer_worker.verifier.locators import figure_file, read_value
from necromancer_worker.verifier.numbers import format_number
from necromancer_worker.verifier.ports import CellOutput
from necromancer_worker.verifier.types import Locator


def _out(*texts: str, files: tuple[str, ...] = ()) -> CellOutput:
    return CellOutput(texts=tuple(texts), figure_files=files)


def _labeled(label: str) -> Locator:
    return Locator(kind="labeled_value", label=label)


def _ordinal(n: int) -> Locator:
    return Locator(kind="ordinal_value", ordinal=n)


def test_labeled_value_takes_first_number_after_label_on_same_line() -> None:
    """Covers verifier R6.1."""
    output = _out("Score: 1.5 then 2.5\nOther: 9\n")
    assert read_value(_labeled("Score:"), output) == Decimal("1.5")


def test_labeled_value_ignores_numbers_before_label_and_other_lines() -> None:
    """Covers verifier R6.1."""
    output = _out("7 Alpha\nAlpha = 3.25\n")
    assert read_value(_labeled("Alpha"), output) == Decimal("3.25")


def test_labeled_value_skips_a_label_line_without_number() -> None:
    """Covers verifier R6.2."""
    output = _out("Alpha: n/a\nAlpha: 4\n")
    assert read_value(_labeled("Alpha"), output) == Decimal("4")


def test_labeled_value_reads_percent_thousands_and_scientific() -> None:
    """Covers verifier R6.4."""
    assert read_value(_labeled("p"), _out("p 12.5%")) == Decimal("12.5")
    assert read_value(_labeled("n"), _out("n = 1,234,567")) == Decimal("1234567")
    assert read_value(_labeled("e"), _out("e: -1.2e-3")) == Decimal("-0.0012")


def test_labeled_value_searches_every_text_output_in_order() -> None:
    """Covers verifier R6.1."""
    output = _out("no value here", "Beta: 8")
    assert read_value(_labeled("Beta"), output) == Decimal("8")


def test_labeled_value_without_number_or_label_is_none() -> None:
    """Covers verifier R6.2."""
    assert read_value(_labeled("Alpha"), _out("Alpha: none")) is None
    assert read_value(_labeled("Alpha"), _out("Beta: 3")) is None
    assert read_value(_labeled("Alpha"), _out()) is None
    assert read_value(_labeled("  "), _out("Alpha: 3")) is None


def test_ordinal_value_counts_numbers_across_text_outputs() -> None:
    """Covers verifier R6.1."""
    output = _out("a 1 b 2\n", "c 3")
    assert read_value(_ordinal(1), output) == Decimal("1")
    assert read_value(_ordinal(2), output) == Decimal("2")
    assert read_value(_ordinal(3), output) == Decimal("3")
    assert read_value(_ordinal(4), output) is None


def test_ordinal_value_rejects_non_positive_ordinal() -> None:
    """Covers verifier R6.2."""
    assert read_value(_ordinal(0), _out("1 2")) is None
    assert read_value(_ordinal(-1), _out("1 2")) is None


def test_identifier_digits_are_not_numbers() -> None:
    """Covers verifier R6.1."""
    assert read_value(_ordinal(1), _out("layer2 fold_3 value 4")) == Decimal("4")


def test_locator_without_its_field_or_of_other_kind_gives_none() -> None:
    """Covers verifier R6.2."""
    output = _out("1 2 3", files=("fig.png",))
    assert read_value(Locator(kind="labeled_value"), output) is None
    assert read_value(Locator(kind="ordinal_value"), output) is None
    assert read_value(Locator(kind="figure_file", file_name="fig.png"), output) is None


def test_figure_file_returns_name_only_when_cell_produced_it() -> None:
    """Covers verifier R6.1."""
    locator = Locator(kind="figure_file", file_name="fig3.png")
    assert figure_file(locator, _out(files=("fig3.png", "fig4.png"))) == "fig3.png"
    assert figure_file(locator, _out(files=("fig4.png",))) is None
    assert figure_file(locator, _out()) is None


def test_figure_file_matches_base_name_of_a_path() -> None:
    """Covers verifier R6.1."""
    locator = Locator(kind="figure_file", file_name="out/figs/fig3.png")
    assert figure_file(locator, _out(files=("fig3.png",))) == "fig3.png"
    other = Locator(kind="figure_file", file_name="out\\fig3.png")
    assert figure_file(other, _out(files=("fig3.png",))) == "fig3.png"


def test_figure_file_of_other_kind_or_empty_name_is_none() -> None:
    """Covers verifier R6.2."""
    output = _out(files=("fig3.png",))
    assert figure_file(_ordinal(1), output) is None
    assert figure_file(Locator(kind="figure_file"), output) is None
    assert figure_file(Locator(kind="figure_file", file_name=""), output) is None


_values = st.builds(
    lambda n, p: Decimal(n).scaleb(-p),
    st.integers(min_value=-(10**9), max_value=10**9),
    st.integers(min_value=0, max_value=6),
)


@given(located=_values, claimed=_values)
def test_located_number_wins_over_a_number_equal_to_the_claim(
    located: Decimal, claimed: Decimal
) -> None:
    """Covers verifier R6.1, R6.3."""
    # Only the non-located number equals the claim value; the located one is returned.
    output = _out(f"claimed {format_number(claimed)}\nresult: {format_number(located)}\n")
    assert read_value(_labeled("result:"), output) == located
    ordered = _out(f"{format_number(claimed)} {format_number(located)}")
    assert read_value(_ordinal(2), ordered) == located
    assert read_value(_ordinal(1), ordered) == claimed


@given(value=_values)
def test_format_then_read_round_trips_through_a_label(value: Decimal) -> None:
    """Covers verifier R6.4."""
    assert read_value(_labeled("v ="), _out(f"v = {format_number(value)}")) == value
