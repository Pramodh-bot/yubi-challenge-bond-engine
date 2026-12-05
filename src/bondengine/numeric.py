"""Decimal arithmetic context shared by every exact (Decimal) code path.

34 significant digits (IEEE 754 decimal128 precision) with banker's rounding. Invalid operations,
division by zero and overflow are trapped, so a bad computation raises instead of yielding NaN/Inf.
"""

from __future__ import annotations

from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
)

CTX = Context(
    prec=34,
    rounding=ROUND_HALF_EVEN,
    traps=[InvalidOperation, DivisionByZero, Overflow],
)

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)

#: Quantum applied to every price/amount the public API returns.
OUTPUT_QUANTUM = Decimal("1E-10")


def to_decimal(x: object) -> Decimal:
    """Convert int/str/Decimal to Decimal exactly. Floats go through repr() so 0.1 -> '0.1'."""
    if isinstance(x, Decimal):
        if not x.is_finite():
            raise InvalidOperation(f"non-finite Decimal: {x}")
        return x
    if isinstance(x, bool):
        raise TypeError("bool is not a number")
    if isinstance(x, int):
        return Decimal(x)
    if isinstance(x, float):
        if x != x or x in (float("inf"), float("-inf")):
            raise InvalidOperation(f"non-finite float: {x}")
        return Decimal(repr(x))
    if isinstance(x, str):
        d = Decimal(x)
        if not d.is_finite():
            raise InvalidOperation(f"non-finite value: {x}")
        return d
    raise TypeError(f"cannot convert {type(x).__name__} to Decimal")


def q(x: Decimal) -> Decimal:
    """Quantize an output value to OUTPUT_QUANTUM with banker's rounding."""
    return x.quantize(OUTPUT_QUANTUM, rounding=ROUND_HALF_EVEN, context=CTX)
