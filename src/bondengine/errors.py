"""Typed exceptions. The engine never returns NaN or a silent default: it raises one of these."""

from __future__ import annotations


class BondEngineError(Exception):
    """Base class for every error raised by the engine."""


class InputValidationError(BondEngineError, ValueError):
    """A term sheet, curve, order book or option is malformed or inconsistent."""


class ScheduleError(BondEngineError, ValueError):
    """A cash-flow schedule cannot be generated from the given dates and conventions."""


class SettlementError(BondEngineError, ValueError):
    """Settlement date is outside the bond's life (before issue, or on/after maturity)."""


class YieldNotBracketedError(BondEngineError, ArithmeticError):
    """No yield in the supported range reproduces the target price."""


class ConvergenceError(BondEngineError, ArithmeticError):
    """A root-finder exhausted its iteration budget (should be unreachable with bisection fallback)."""


class CurveError(BondEngineError, ValueError):
    """Zero-curve points are missing, unsorted, duplicated or non-positive."""


class DegenerateDemandError(BondEngineError, ValueError):
    """The order book cannot support a demand-curve fit (too few or identical prices)."""
