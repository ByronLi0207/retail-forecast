"""Shared eligibility rules for batch exports and read-only purchase snapshots."""

from datetime import date, timedelta
from math import ceil

MIN_PROTECTION_ORIGINS = 4


def current_review_week() -> date:
    """Return the Monday of the host's current local business week."""
    today = date.today()
    return today - timedelta(days=today.weekday())


def held_order(*reasons: str) -> dict:
    return {
        "order_status": "hold",
        "hold_reasons": list(dict.fromkeys(reasons)),
        "order_ready_quantity": None,
        "scenario_quantity": None,
    }


def assess_order(
    *,
    run_mode: str,
    review_week: str,
    quantity: int,
    inventory_source: str,
    inventory_as_of: str | None,
    receipt_source: str,
    activity_review: bool | None,
    calibration_n: int,
    calibration_weeks: int,
    quantile: float,
) -> dict:
    """Classify a computed quantity using recorded inventory and forecast evidence."""
    if run_mode not in {"historical", "live"} or quantity < 0:
        raise ValueError("Unsupported plan mode or negative indicative quantity.")
    reasons = []
    if inventory_source == "assumed":
        reasons.append("assumed_stock")
    elif inventory_source != "provided" or inventory_as_of != review_week:
        reasons.append("unverified_snapshot")
    if receipt_source not in {"provided", "confirmed_zero"}:
        reasons.append("unverified_receipts")
    if activity_review is True:
        reasons.append("activity_review")
    elif activity_review is None:
        reasons.append("unverified_snapshot")
    if calibration_weeks < MIN_PROTECTION_ORIGINS or ceil((calibration_n + 1) * quantile) > calibration_n:
        reasons.append("thin_calibration")
    if reasons:
        return held_order(*reasons)

    status = "no_order"
    if quantity > 0:
        status = "ready_for_approval" if run_mode == "live" else "scenario_ready"
    return {
        "order_status": status,
        "hold_reasons": [],
        "order_ready_quantity": quantity if status == "ready_for_approval" else None,
        "scenario_quantity": quantity if status == "scenario_ready" else None,
    }
