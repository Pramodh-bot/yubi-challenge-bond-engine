from __future__ import annotations

from decimal import Decimal, localcontext

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.elasticity import analyse_issue, demand_points, fit_demand
from bondengine.errors import DegenerateDemandError, InputValidationError
from bondengine.numeric import CTX

D = Decimal


def book_from_curve(a: Decimal, e: Decimal, prices: list[Decimal]) -> list[tuple[Decimal, Decimal]]:
    """Bids whose cumulative demand lies exactly on ln Q = a - e ln P."""
    with localcontext(CTX):
        ps = sorted(prices, reverse=True)
        bids, prev = [], D(0)
        for p in ps:
            q = (a - e * p.ln()).exp()
            bids.append((p, q - prev))
            prev = q
        return bids


PRICES = [D("98.5"), D("99"), D("99.5"), D("100"), D("100.5"), D("101")]


def test_cumulative_demand_points() -> None:
    pts = demand_points([(D(100), D(10)), (D(99), D(5)), (D(100), D(2)), (D(101), D(1))])
    assert pts == [(D(99), D(18)), (D(100), D(13)), (D(101), D(1))]


@given(
    st.decimals(min_value=D("0.2"), max_value=D("80"), places=3),
    st.decimals(min_value=D("5"), max_value=D("400"), places=2),
)
def test_recovers_known_elasticity(e, a) -> None:
    fit = fit_demand(book_from_curve(a, e, PRICES))
    assert abs(fit.elasticity - e) < D("1e-20")
    assert abs(fit.a - a) < D("1e-17")
    assert fit.r_squared > D("0.999999999999")


def test_elastic_issue_clears_and_revenue_max_at_clearing() -> None:
    e, a = D(40), D(40) * D(100).ln(CTX) + D(1000).ln(CTX)  # Q(100) = 1000
    an = analyse_issue(book_from_curve(a, e, PRICES), D(1000))
    # ln/exp amplify the last-digit error by roughly a (~190): relative 1e-27.
    assert abs(an.clearing_price - 100) < D("1e-22")
    assert an.regime == "elastic"
    assert an.revenue_max_price == an.clearing_price
    assert not an.clearing_extrapolated
    assert an.empirical_clearing_price == D(100)


def test_inelastic_book_is_boundary_solution() -> None:
    e, a = D("0.5"), D(8)
    an = analyse_issue(book_from_curve(a, e, PRICES), D(100))
    assert an.regime == "inelastic (boundary)"
    assert an.revenue_max_price >= an.clearing_price
    assert an.revenue_max_price >= max(PRICES) or an.revenue_max_price == an.clearing_price


def test_noisy_book_has_diagnostics() -> None:
    bids = [(D("99.0"), D(400)), (D("99.25"), D(250)), (D("99.5"), D(300)), (D("99.75"), D(120)),
            (D("100.0"), D(90)), (D("100.25"), D(35))]
    fit = fit_demand(bids)
    assert fit.elasticity > 0 and fit.elasticity_stderr > 0 and fit.t_stat is not None
    assert D(0) < fit.r_squared < 1


def test_issue_too_large_for_book() -> None:
    an = analyse_issue(book_from_curve(D(10), D(2), PRICES), D("1e9"))
    assert an.empirical_clearing_price is None
    assert an.clearing_extrapolated


@pytest.mark.parametrize(
    "bids",
    [
        [],
        [(D(100), D(5))],
        [(D(100), D(5)), (D(100), D(7)), (D(100), D(9))],  # all same price
        [(D(100), D(5)), (D(99), D(7))],  # only two prices
    ],
)
def test_degenerate_books(bids) -> None:
    with pytest.raises(DegenerateDemandError):
        fit_demand(bids)


@pytest.mark.parametrize("bad", [[(D(0), D(5))], [(D(100), D(-1))]])
def test_invalid_bids(bad) -> None:
    with pytest.raises(InputValidationError):
        fit_demand(bad)
    with pytest.raises(InputValidationError):
        analyse_issue(book_from_curve(D(10), D(2), PRICES), D(0))
