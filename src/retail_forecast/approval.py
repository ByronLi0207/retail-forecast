"""Shared eligibility rules for batch exports and read-only purchase snapshots."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from math import ceil
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MIN_PROTECTION_ORIGINS = 4
LIVE_AVAILABILITY_WEEKS = 4
RECEIPT_RISK_COLUMNS = ("first_shortage_week", "next_receipt_week", "shortage_units", "receipt_risk")
APPROVAL_COLUMNS = ("sku", "review_week", "order_ready_quantity", "approval_expires_at", "run_id", *RECEIPT_RISK_COLUMNS)
SCENARIO_COLUMNS = ("sku", "review_week", "scenario_quantity", *RECEIPT_RISK_COLUMNS)


def current_time() -> datetime:
    return datetime.now(UTC)


def business_zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name) if name else ZoneInfo("UTC")
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("Use an IANA business timezone such as America/Denver or UTC.") from exc


def current_review_week(zone: ZoneInfo) -> date:
    """Return the Monday in the configured ordering team's timezone."""
    today = current_time().astimezone(zone).date()
    return today - timedelta(days=today.weekday())


@dataclass(frozen=True)
class ApprovalWindow:
    start: datetime
    end: datetime

    def fields(self) -> dict[str, str]:
        return {
            "approval_starts_at": self.start.isoformat().replace("+00:00", "Z"),
            "approval_expires_at": self.end.isoformat().replace("+00:00", "Z"),
        }

    def is_current(self) -> bool:
        return self.start <= current_time() < self.end


def approval_window(review_week: date, zone: ZoneInfo) -> ApprovalWindow:
    if review_week.weekday() != 0:
        raise ValueError("Approval must start on the business review Monday.")
    return ApprovalWindow(
        datetime.combine(review_week, time.min, zone).astimezone(UTC),
        datetime.combine(review_week + timedelta(days=7), time.min, zone).astimezone(UTC),
    )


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
    receipt_attested_as_of: str | None,
    verified_available_weeks: int,
    activity_review: bool | None,
    calibration_n: int,
    calibration_weeks: int,
    quantile: float,
    unreconciled_receipt_count: int = 0,
    activity_disposition: dict | None = None,
) -> dict:
    """Classify a computed quantity using recorded inventory and forecast evidence."""
    if run_mode not in {"historical", "live"} or quantity < 0:
        raise ValueError("Unsupported plan mode or negative indicative quantity.")
    reasons = []
    if inventory_source == "assumed":
        reasons.append("assumed_stock")
    elif inventory_source != "provided" or inventory_as_of != review_week:
        reasons.append("unverified_snapshot")
    if receipt_source not in {"provided", "confirmed_zero"} or receipt_attested_as_of != review_week:
        reasons.append("unverified_receipts")
    if run_mode == "live" and unreconciled_receipt_count > 0:
        reasons.append("unreconciled_receipts")
    if run_mode == "live" and verified_available_weeks != LIVE_AVAILABILITY_WEEKS:
        reasons.append("unverified_availability")
    active_confirmed = (
        run_mode == "live"
        and activity_disposition is not None
        and activity_disposition.get("as_of") == review_week
        and activity_disposition.get("decision") == "confirm_active"
        and bool(activity_disposition.get("reason", "").strip())
    )
    if activity_review is True and not active_confirmed:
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
