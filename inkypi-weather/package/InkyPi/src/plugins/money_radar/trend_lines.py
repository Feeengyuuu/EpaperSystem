"""Comparing two readings: finite numbers only, and which way a change points."""

import math


def finite(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    return float(value) if math.isfinite(value) else None


def delta(current, previous):
    current, previous = finite(current), finite(previous)
    return current - previous if current is not None and previous is not None else None


def direction(change):
    """(arrow, colour) of a change: ("up", "up"), ("down", "down") or ("flat", "muted")."""
    change = finite(change)
    if change is None or abs(change) < 1e-9:
        return "flat", "muted"
    return ("up", "up") if change > 0 else ("down", "down")
