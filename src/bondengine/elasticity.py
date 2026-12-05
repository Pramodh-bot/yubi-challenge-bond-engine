"""Price elasticity of investor demand for a new bond issue, estimated from an order book.

Interpretation (the brief does not define this; see SUBMISSION.md, Assumptions)
--------------------------------------------------------------------------------
"Price elasticity of demand" is read in the primary-market (book-building) sense. Each bid
``(price, quantity)`` says the investor will buy ``quantity`` face at any price up to ``price``.
Aggregate demand at price P is therefore the cumulative quantity bid at or above P::

    Q(P) = sum(q_i  for p_i >= P)

which is non-increasing in P. We fit the constant-elasticity (log-linear) model::

    ln Q = a - e * ln P        (ordinary least squares over the distinct bid prices)

so ``e = -d ln Q / d ln P`` is the price elasticity of demand.

Outputs
-------
* ``e`` with standard error, t-statistic, R^2 and residual standard error.
* Market-clearing price for issue size S: ``Q(P*) = S  =>  P* = exp((a - ln S) / e)``, plus the
  empirical clearing price read directly off the book (no model) for comparison.
* Revenue-maximising price. With supply capped at S, revenue is ``R(P) = P * min(Q(P), S)``:
    - below P* every unit sells, so R = P*S rises with P;
    - above P*, R = P*Q(P) = exp(a) P^(1 - e), which falls if e > 1 and rises if e < 1.
  Hence e > 1 => R is maximised at P*. e < 1 => R keeps rising with price, so the model has no
  interior maximum; we cap at the highest observed bid price and flag the result as a boundary
  solution. e = 1 => R is flat above P*; we report P* (it also sells the full issue).

All arithmetic is Decimal (deterministic); prices are per 100 face.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, localcontext

from bondengine.errors import DegenerateDemandError, InputValidationError
from bondengine.numeric import CTX, ONE, ZERO

MIN_DISTINCT_PRICES = 3


@dataclass(frozen=True)
class DemandFit:
    a: Decimal
    elasticity: Decimal
    elasticity_stderr: Decimal
    t_stat: Decimal | None  # None for a perfect fit (zero standard error)
    r_squared: Decimal
    residual_stderr: Decimal
    n_points: int
    points: tuple[tuple[Decimal, Decimal], ...]  # (price, cumulative quantity)

    def demand(self, price: Decimal) -> Decimal:
        with localcontext(CTX):
            return (self.a - self.elasticity * price.ln()).exp()


@dataclass(frozen=True)
class IssueAnalysis:
    fit: DemandFit
    issue_size: Decimal
    clearing_price: Decimal
    clearing_extrapolated: bool
    empirical_clearing_price: Decimal | None  # None if the book cannot absorb the issue
    revenue_max_price: Decimal
    revenue_max_quantity: Decimal
    revenue_max: Decimal  # cash raised = price/100 x quantity (face)
    regime: str  # "elastic", "inelastic (boundary)", "unit-elastic"


def demand_points(bids: Sequence[tuple[Decimal, Decimal]]) -> list[tuple[Decimal, Decimal]]:
    """Cumulative demand at each distinct bid price, sorted by price ascending."""
    if not bids:
        raise DegenerateDemandError("order book is empty")
    for p, qty in bids:
        if p <= 0 or qty <= 0:
            raise InputValidationError(f"bid prices and quantities must be > 0, got ({p}, {qty})")
    by_price: dict[Decimal, Decimal] = {}
    with localcontext(CTX):
        for p, qty in bids:
            by_price[p] = by_price.get(p, ZERO) + qty
        prices = sorted(by_price, reverse=True)
        cum = ZERO
        pts = []
        for p in prices:
            cum += by_price[p]
            pts.append((p, cum))
    pts.reverse()
    return pts


def fit_demand(bids: Sequence[tuple[Decimal, Decimal]]) -> DemandFit:
    """OLS fit of ln Q = a - e ln P over the cumulative demand points."""
    pts = demand_points(bids)
    n = len(pts)
    if n < MIN_DISTINCT_PRICES:
        raise DegenerateDemandError(
            f"need at least {MIN_DISTINCT_PRICES} distinct bid prices to fit demand, got {n}"
            + (" (all bids at the same price: elasticity is undefined)" if n == 1 else "")
        )
    with localcontext(CTX):
        xs = [p.ln() for p, _ in pts]
        ys = [q.ln() for _, q in pts]
        nd = Decimal(n)
        mx = sum(xs, ZERO) / nd
        my = sum(ys, ZERO) / nd
        sxx = sum(((x - mx) ** 2 for x in xs), ZERO)
        sxy = sum(((x - mx) * (y - my) for x, y in zip(xs, ys)), ZERO)
        syy = sum(((y - my) ** 2 for y in ys), ZERO)
        if sxx == 0:
            raise DegenerateDemandError("bid prices have zero variance")
        slope = sxy / sxx
        a = my - slope * mx
        e = -slope
        if e <= 0:
            raise DegenerateDemandError(f"fitted demand does not slope down (e = {e})")
        sse = sum(((y - (a + slope * x)) ** 2 for x, y in zip(xs, ys)), ZERO)
        r2 = ONE - sse / syy if syy > 0 else ONE
        dof = nd - 2
        s2 = sse / dof
        se = (s2 / sxx).sqrt()
        t = e / se if se > 0 else None
        return DemandFit(a, e, se, t, r2, s2.sqrt(), n, tuple(pts))


def analyse_issue(bids: Sequence[tuple[Decimal, Decimal]], issue_size: Decimal) -> IssueAnalysis:
    """Fit demand, then derive clearing and revenue-maximising prices for ``issue_size``."""
    if issue_size <= 0:
        raise InputValidationError(f"issue size must be > 0, got {issue_size}")
    fit = fit_demand(bids)
    with localcontext(CTX):
        e, a = fit.elasticity, fit.a
        p_star = ((a - issue_size.ln()) / e).exp()
        lo, hi = fit.points[0][0], fit.points[-1][0]
        extrapolated = not (lo <= p_star <= hi)

        # Empirical clearing price: highest bid price at which cumulative demand covers the issue.
        empirical = None
        for p, q in reversed(fit.points):
            if q >= issue_size:
                empirical = p
                break

        if e > ONE:
            regime, p_rev = "elastic", p_star
        elif e < ONE:
            regime, p_rev = "inelastic (boundary)", max(hi, p_star)
        else:
            regime, p_rev = "unit-elastic", p_star
        q_rev = min(fit.demand(p_rev), issue_size)
        return IssueAnalysis(
            fit=fit,
            issue_size=issue_size,
            clearing_price=p_star,
            clearing_extrapolated=extrapolated,
            empirical_clearing_price=empirical,
            revenue_max_price=p_rev,
            revenue_max_quantity=q_rev,
            revenue_max=p_rev * q_rev / 100,
            regime=regime,
        )
