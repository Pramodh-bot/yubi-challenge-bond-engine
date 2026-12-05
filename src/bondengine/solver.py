"""Safeguarded Newton root-finder for strictly decreasing functions (Decimal).

Algorithm (Numerical Recipes ``rtsafe``): keep a bracket [lo, hi] with g(lo) >= target >= g(hi).
Take a Newton step when it stays inside the bracket and at least halves the previous step;
otherwise bisect. Every iteration shrinks the bracket, so convergence is guaranteed whenever the
target is bracketed; Newton gives quadratic convergence near the root.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, localcontext

from bondengine.errors import ConvergenceError, YieldNotBracketedError
from bondengine.numeric import CTX

TWO = Decimal(2)

#: g(x) -> (value, first derivative)
ValueAndSlope = Callable[[Decimal], tuple[Decimal, Decimal]]


def solve_decreasing(
    g: ValueAndSlope,
    target: Decimal,
    lo: Decimal,
    hi: Decimal,
    x0: Decimal,
    tol: Decimal = Decimal("1e-24"),
    max_iter: int = 400,
    what: str = "root",
) -> tuple[Decimal, int]:
    """Solve ``g(x) = target`` for strictly decreasing ``g`` on ``[lo, hi]``.

    Returns ``(x, iterations)``. Raises ``YieldNotBracketedError`` if the target lies outside
    ``[g(hi), g(lo)]``.
    """
    with localcontext(CTX):
        g_lo, _ = g(lo)
        g_hi, _ = g(hi)
        if not (g_hi <= target <= g_lo):
            raise YieldNotBracketedError(
                f"{what}: target {target} outside attainable range [{g_hi}, {g_lo}] "
                f"for {what} in [{lo}, {hi}]"
            )
        if target == g_lo:
            return lo, 0
        if target == g_hi:
            return hi, 0
        x = x0 if lo < x0 < hi else (lo + hi) / TWO
        dx_old = hi - lo
        dx = dx_old
        for it in range(1, max_iter + 1):
            gx, slope = g(x)
            r = gx - target
            if r == 0:
                return x, it
            if r > 0:
                lo = x  # g too high -> root is to the right
            else:
                hi = x
            newton_ok = slope < 0
            if newton_ok:
                x_new = x - r / slope
                newton_ok = lo < x_new < hi and abs(TWO * r) <= abs(dx_old * slope)
            dx_old = dx
            if newton_ok:
                dx = x_new - x
                x = x_new
            else:
                x_new = (lo + hi) / TWO
                dx = x_new - x
                x = x_new
            if abs(dx) < tol or hi - lo < tol:
                return x, it
        raise ConvergenceError(f"{what}: no convergence in {max_iter} iterations")
