"""Build the reproducible analysis, planning snapshot, and buyer deliverables."""

from csv import DictWriter
from dataclasses import dataclass
from datetime import date, timedelta
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional
from uuid import uuid4

from filelock import FileLock
import pandas as pd

from . import __version__
from .approval import (
    APPROVAL_COLUMNS, LIVE_AVAILABILITY_WEEKS, MIN_PROTECTION_ORIGINS, RECEIPT_RISK_COLUMNS, SCENARIO_COLUMNS,
    approval_window, assess_order, business_zone, current_review_week,
)
from .dashboard import write_dashboard
from .data import (
    MAX_INBOUND_UNITS, _finish_csv, _validate_csv_column,
    prepare_data, prepare_weekly_sales, read_activity_dispositions, read_availability, read_inbound, read_inventory,
    read_ordering_constraints, read_sku_lead_times, read_weekly_availability, read_weekly_sales, read_workbook,
)
from .forecast import NOMINAL_COVERAGE, run_forecast
from .inventory import PLANNING_POLICIES, SERVICE_QUANTILES, run_inventory
from .lead_time_plan import write_lead_time_plan
from .publish import BUYER_PLAN_CSV, REPORT_FILENAME, publish_run
from .source import SOURCE_SHA256, SOURCE_URL, extract_workbook, get_archive


@dataclass(frozen=True)
class RunSettings:
    calibration_weeks: int = 16
    test_weeks: int = 16
    skus_per_segment: int = 80
    lead_weeks: int = 1
    service_quantile: float = 0.85
    holding_cost: float = 0.08
    shortage_cost: float = 1.50
    planning_policy: str = "forecast"
    run_mode: str = "historical"
    business_timezone: Optional[str] = None


REVIEW_ZERO_WEEKS = 8
STOCK_EXCLUSION_COLUMNS = ["sku", "source", "week", "reason", "units"]
BUYER_COLUMNS = ("sku", "on_hand", "on_order", "forecast", "target_stock", "order_qty", "status", "reason")
BUYER_STATUSES = {
    "hold": "On hold",
    "no_order": "No order needed",
    "scenario_ready": "Historical scenario",
    "ready_for_approval": "Ready for approval",
}
BUYER_HOLDS = {
    "assumed_stock": "Stock count was assumed.",
    "unverified_snapshot": "Check the stock snapshot.",
    "unverified_receipts": "Verify open receipts.",
    "unreconciled_receipts": "Reconcile receipts for unmatched items.",
    "unverified_availability": "Verify recent availability.",
    "activity_review": "Confirm item activity and availability.",
    "thin_calibration": "Too little history to validate the stock target.",
}
BUYER_RECEIPT_RISKS = {
    "shortage_before_receipt": "Stock may run short before the next receipt.",
    "shortage_no_receipt": "Stock may run short with no receipt due in time.",
}


def _validate_settings(settings: RunSettings) -> None:
    if settings.run_mode not in {"historical", "live"}:
        raise ValueError("Choose historical or live run mode.")
    if settings.calibration_weeks < 4 or settings.test_weeks < 4 or settings.skus_per_segment < 1:
        raise ValueError("Use at least four calibration and test weeks and one SKU per segment.")
    if not 1 <= settings.lead_weeks <= 4:
        raise ValueError("Use a lead time of one to four weeks.")
    if settings.calibration_weeks < settings.lead_weeks + 1:
        raise ValueError("Calibration must span at least the protection window (lead time plus one review week).")
    if settings.test_weeks < settings.lead_weeks + 1:
        raise ValueError("Test weeks must span at least the protection window (lead time plus one review week).")
    if settings.planning_policy not in PLANNING_POLICIES or settings.service_quantile not in SERVICE_QUANTILES:
        raise ValueError("Choose a supported planning policy and service quantile.")
    if any(not math.isfinite(rate) or rate < 0 for rate in (settings.holding_cost, settings.shortage_cost)):
        raise ValueError("Holding and shortage costs must be finite and nonnegative.")


def _resolve_lead_times(lead_times, prepared, settings):
    modeled = set(prepared.catalog["sku"])
    known = modeled | set(prepared.exclusions["sku"])
    _validate_csv_column(
        lead_times["sku"], ~lead_times["sku"].isin(known),
        "Use a SKU from the sales CSV, including leading zeros. Correct or remove the unmatched row.",
    )
    missing = sorted(modeled - set(lead_times["sku"]))
    if missing:
        location, _ = lead_times.attrs["_csv_context"]
        line = lead_times.attrs["_csv_header_line"]
        raise ValueError(
            f"{location}, line {line}, column 'sku': add one lead time row for each missing modeled SKU, "
            f"including {', '.join(missing[:10])}."
        )
    _validate_csv_column(
        lead_times["lead_weeks"],
        lead_times["sku"].isin(modeled) & lead_times["lead_weeks"].ge(min(settings.calibration_weeks, settings.test_weeks)),
        "Use calibration and test windows at least as long as the lead time plus one review week.",
    )
    selected = lead_times.loc[lead_times["sku"].isin(modeled)]
    return selected.set_index("sku")["lead_weeks"].to_dict()


def _stock_inputs(prepared, stock, inbound, lead_weeks, no_open_receipts, receipts_complete_as_of, protection_ends=None):
    origin = prepared.panel["week"].max() + pd.Timedelta(weeks=1)
    close = (origin.date() + timedelta(weeks=lead_weeks + 1)).isoformat() if protection_ends is None else None
    receipts_source = "unverified"
    if receipts_complete_as_of is not None:
        if receipts_complete_as_of != origin.date():
            raise ValueError(f"Receipt completeness as-of must match the forecast review week, {origin.date().isoformat()}.")
        if no_open_receipts:
            receipts_source = "confirmed_zero"
        elif not inbound["units"].gt(0).any():
            raise ValueError("The attested ledger contains no positive receipts. Use --no-open-receipts to confirm zero.")
        else:
            receipts_source = "provided"
    audit = {
        "inventory_as_of": None,
        "protection_end_exclusive": close,
        "inventory_rows": 0,
        "inbound_rows": 0,
        "eligible_inbound_units": 0,
        "inbound_units_after_protection": 0,
        "receipt_source": receipts_source,
        "receipt_attested_as_of": receipts_complete_as_of.isoformat() if receipts_complete_as_of else None,
        "unmatched_rows": 0,
        "unreconciled_receipt_count": 0,
        "unreconciled_receipt_units": 0,
    }
    if protection_ends is not None:
        audit["protection_end_exclusive_by_sku"] = protection_ends
    schedules = {}
    if stock is None:
        return None, audit, pd.DataFrame(columns=STOCK_EXCLUSION_COLUMNS), schedules
    _validate_csv_column(
        stock["as_of"], stock["as_of"].ne(origin),
        f"Supply stock measured for the forecast review week, {origin.date().isoformat()}.",
    )
    _finish_csv(stock)
    modeled = set(prepared.catalog["sku"])
    reasons = prepared.exclusions.set_index("sku")["reason"]
    excluded = [_unmatched_stock(stock, modeled, reasons, "inventory", "as_of")]
    audit["inventory_rows"] = len(stock)
    stock = stock.loc[stock["sku"].isin(modeled)].copy()
    stock = stock.assign(on_order=0, inbound_after_protection=0)
    if inbound is not None:
        if "expected_date" in inbound:
            column = "expected_date"
            _validate_csv_column(
                inbound[column], inbound[column].lt(origin),
                f"Reconcile past-due open receipts before the Monday stock review, {origin.date().isoformat()}. "
                "Supply the confirmed future date for any PO still open.",
            )
        else:
            column = "due_week"
            _validate_csv_column(
                inbound[column], inbound[column].le(origin),
                f"Open receipts must be due after the forecast review on {origin.date().isoformat()}. "
                "Reconcile arrivals due on or before that Monday.",
            )
        excluded.append(_unmatched_stock(inbound, modeled, reasons, "inbound", column))
        audit["inbound_rows"] = len(inbound)
        inbound = inbound.loc[inbound["sku"].isin(modeled)]
        no_stock = sorted(set(inbound["sku"]) - set(stock["sku"]))
        if no_stock:
            raise ValueError(f"Inbound requires dated inventory for these SKUs: {', '.join(no_stock[:10])}.")
        # Both values are ISO calendar dates. A protection end can extend past the timestamp range.
        cutoff = inbound["sku"].map(protection_ends) if protection_ends is not None else close
        qualifies = inbound[column].dt.strftime("%Y-%m-%d").lt(cutoff)
        eligible = inbound.loc[qualifies].groupby("sku", observed=True)["units"].sum()
        if column == "expected_date":
            over_limit = eligible.index[eligible.gt(MAX_INBOUND_UNITS)]
            _validate_csv_column(
                inbound["units"], qualifies & inbound["sku"].isin(over_limit),
                f"Open units inside the protection window exceed {MAX_INBOUND_UNITS:,} for this SKU. Check the ledger.",
            )
        later = inbound.loc[~qualifies].groupby("sku", observed=True)["units"].sum()
        stock["on_order"] = stock["sku"].map(eligible).fillna(0).astype(int)
        stock["inbound_after_protection"] = stock["sku"].map(later).fillna(0).astype(int)
        audit.update(
            eligible_inbound_units=int(eligible.sum()),
            inbound_units_after_protection=int(later.sum()),
        )
        dated = inbound.loc[inbound["units"].gt(0), ["sku", column, "units"]].sort_values(column)
        dated = dated.rename(columns={column: "due_week"})
        dated["due_week"] = dated["due_week"].dt.strftime("%Y-%m-%d")
        schedules = {
            sku: group[["due_week", "units"]].to_dict("records")
            for sku, group in dated.groupby("sku", observed=True)
        }
    unmatched = pd.concat(excluded, ignore_index=True).sort_values(["source", "sku", "week"])
    unresolved = unmatched.loc[
        unmatched["source"].eq("inbound") & unmatched["reason"].eq("not_in_sales") & unmatched["units"].gt(0), "units"
    ]
    audit.update(
        inventory_as_of=origin.date().isoformat() if len(stock) else None,
        unmatched_rows=len(unmatched),
        unreconciled_receipt_count=len(unresolved),
        unreconciled_receipt_units=int(unresolved.sum()),
    )
    return stock, audit, unmatched, schedules


def _unmatched_stock(frame, modeled, reasons, source, date_column):
    outside = frame.loc[~frame["sku"].isin(modeled)]
    return pd.DataFrame({
        "sku": outside["sku"],
        "source": source,
        "week": outside[date_column].dt.strftime("%Y-%m-%d"),
        "reason": outside["sku"].map(reasons).fillna("not_in_sales"),
        "units": outside["units" if source == "inbound" else "on_hand"],
    }, columns=STOCK_EXCLUSION_COLUMNS)


def _recent_availability(sales, evidence):
    if evidence is None:
        return {}
    pairs = pd.MultiIndex.from_frame(evidence[["sku", "week"]])
    if not pairs.difference(pd.MultiIndex.from_frame(sales[["sku", "week"]])).empty:
        raise ValueError("Live availability includes SKU-weeks outside the weekly sales CSV.")
    last_week = sales["week"].max()
    first_week = last_week - pd.Timedelta(weeks=LIVE_AVAILABILITY_WEEKS - 1)
    available = evidence.loc[evidence["week"].between(first_week, last_week) & evidence["status"].eq("available")]
    return available.groupby("sku", observed=True).size().to_dict()


def _receipt_timing(receipts, review_week, protection_end, on_hand, point, new_order_due=None, *, calendar_dates=False):
    qualifying = [receipt for receipt in receipts if receipt["due_week"] < protection_end]
    later = [receipt for receipt in receipts if receipt["due_week"] >= protection_end]
    shortage_weeks = []
    first_shortage_date = first_shortage_week = next_receipt_week = shortage_units = receipt_risk = None
    short_before_new_order = None
    if on_hand is not None:
        days = 1 if calendar_dates else 7
        # On the daily grid, work in sevenths of a unit so adding a receipt
        # and subtracting seven equal daily demands uses the full weekly point.
        scale = 7 if calendar_dates else 1
        available_units = on_hand * scale
        short_before_new_order = 0
        arrivals = {receipt["due_week"]: receipt["units"] for receipt in qualifying}
        day = date.fromisoformat(review_week)
        last_arrival = receipts[-1]["due_week"] if receipts else None
        first_gap = 0
        while (day_iso := day.isoformat()) < protection_end:
            available_units += arrivals.get(day_iso, 0) * scale
            if available_units < point:
                gap = point - available_units
                week = (day - timedelta(days=day.weekday())).isoformat()
                if new_order_due is not None and day_iso < new_order_due:
                    short_before_new_order += gap
                if last_arrival is not None and day_iso < last_arrival and (
                    not shortage_weeks or shortage_weeks[-1] != week
                ):
                    shortage_weeks.append(week)
                if first_shortage_week is None:
                    first_shortage_date = day_iso
                    first_shortage_week = week
                    next_receipt_week = next(
                        (receipt["due_week"] for receipt in receipts if receipt["due_week"] > day_iso), None,
                    )
                    receipt_risk = "shortage_before_receipt" if next_receipt_week else "shortage_no_receipt"
                if week == first_shortage_week and (next_receipt_week is None or day_iso < next_receipt_week):
                    first_gap += gap
            available_units = max(0, available_units - point)
            day += timedelta(days=days)
        if first_shortage_week is not None:
            shortage_units = math.ceil(first_gap / scale)
    timing = {
        "qualifying_receipts": qualifying,
        "later_receipts": later,
        "pre_arrival_shortage_weeks": shortage_weeks,
        "first_shortage_week": first_shortage_week,
        "next_receipt_week": next_receipt_week,
        "shortage_units": shortage_units,
        "receipt_risk": receipt_risk,
    }
    if new_order_due is not None:
        timing["short_before_new_order_units"] = (
            math.ceil(short_before_new_order / scale) if short_before_new_order is not None else None
        )
    if calendar_dates:
        timing["first_shortage_date"] = first_shortage_date
    return timing


def _attach_review(
    prepared, forecast, inventory, stock, stock_audit, schedules, run_mode, recent_availability, dispositions,
    protection_ends=None, *, calendar_dates=False,
):
    panel = prepared.panel
    trailing = panel.groupby("sku", sort=False)["zero_sales_run_weeks"].last()
    last_sale = panel.loc[panel["units"].gt(0)].groupby("sku")["week"].max().dt.strftime("%Y-%m-%d")
    plan = inventory.recommendations.copy()
    by_sku_lead = inventory.settings.get("lead_weeks_by_sku")
    if protection_ends is not None:
        plan["lead_weeks"] = plan["sku"].map(by_sku_lead)
        plan["protection_weeks"] = plan["lead_weeks"] + inventory.settings["review_weeks"]
        plan["protection_end_exclusive"] = plan["sku"].map(protection_ends)
        origin = date.fromisoformat(inventory.settings["current_week"])
        plan["new_order_due_week"] = [(origin + timedelta(weeks=weeks)).isoformat() for weeks in plan["lead_weeks"]]
    plan["inventory_as_of"] = None
    plan["inbound_after_protection"] = 0
    if stock is not None:
        by_sku = stock.set_index("sku")
        plan["inventory_as_of"] = plan["sku"].map(by_sku["as_of"].dt.strftime("%Y-%m-%d"))
        plan["inbound_after_protection"] = plan["sku"].map(by_sku["inbound_after_protection"]).fillna(0).astype(int)
    plan["planning_policy"] = inventory.settings["planning_policy"]
    plan["planning_model"] = inventory.settings["planning_model"]
    plan["zero_sales_weeks"] = plan["sku"].map(trailing)
    plan["last_sale_week"] = plan["sku"].map(last_sale)
    plan["review_required"] = plan["zero_sales_weeks"].ge(REVIEW_ZERO_WEEKS)
    plan["review_reason"] = None
    plan.loc[plan["review_required"], "review_reason"] = "Confirm item activity and availability before ordering."
    plan["activity_disposition"] = None
    if dispositions is not None:
        review_week = inventory.settings["current_week"]
        if dispositions["as_of"].ne(review_week).any():
            raise ValueError(f"Activity disposition dates must match the forecast review Monday, {review_week}.")
        flagged = set(plan.loc[plan["review_required"], "sku"])
        if not set(dispositions["sku"]).issubset(flagged):
            raise ValueError("Activity dispositions apply only to modeled SKUs flagged for activity review.")
        decision_by_sku = dispositions.set_index("sku").to_dict("index")
        plan["activity_disposition"] = [decision_by_sku.get(sku) for sku in plan["sku"]]
    policy_forecasts = forecast.current.loc[forecast.current["model"].eq(inventory.settings["planning_model"])]
    evidence = policy_forecasts.set_index("sku")
    counts = plan["sku"].map(evidence["protection_calibration_n"]).fillna(0).astype(int)
    origins = plan["sku"].map(evidence["protection_calibration_weeks"]).fillna(0).astype(int)
    plan["receipt_source"] = "unverified"
    plan.loc[plan["inventory_source"].eq("provided"), "receipt_source"] = stock_audit["receipt_source"]
    plan["receipt_attested_as_of"] = None
    plan.loc[plan["inventory_source"].eq("provided"), "receipt_attested_as_of"] = stock_audit["receipt_attested_as_of"]
    plan["verified_available_weeks"] = plan["sku"].map(recent_availability).fillna(0).astype(int)
    timing = pd.DataFrame(
        [
            _receipt_timing(
                schedules.get(row.sku, []), inventory.settings["current_week"],
                getattr(row, "protection_end_exclusive", stock_audit["protection_end_exclusive"]),
                row.on_hand if row.inventory_source == "provided" else None, evidence.at[row.sku, "point"],
                getattr(row, "new_order_due_week", None),
                calendar_dates=calendar_dates,
            )
            for row in plan.itertuples(index=False)
        ],
        index=plan.index,
    )
    timing["shortage_units"] = pd.array(timing["shortage_units"], dtype="Int64")
    if protection_ends is not None:
        timing["short_before_new_order_units"] = pd.array(timing["short_before_new_order_units"], dtype="Int64")
    decisions = [
        assess_order(
            run_mode=run_mode, review_week=inventory.settings["current_week"], quantity=row.order_quantity,
            inventory_source=row.inventory_source, inventory_as_of=row.inventory_as_of,
            receipt_source=row.receipt_source, receipt_attested_as_of=row.receipt_attested_as_of,
            verified_available_weeks=row.verified_available_weeks, activity_review=bool(row.review_required),
            calibration_n=count, calibration_weeks=weeks, quantile=inventory.settings["service_quantile"],
            unreconciled_receipt_count=stock_audit["unreconciled_receipt_count"],
            activity_disposition=row.activity_disposition,
        )
        for row, count, weeks in zip(plan.itertuples(index=False), counts, origins)
    ]
    decision_frame = pd.DataFrame(decisions, index=plan.index)
    for field in ("order_ready_quantity", "scenario_quantity"):
        decision_frame[field] = pd.array([decision[field] for decision in decisions], dtype="Int64")
    return plan.join([timing, decision_frame])


def _records(frame: pd.DataFrame) -> list:
    return json.loads(frame.to_json(orient="records", date_format="iso", double_precision=12))


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _write_buyer_plan(path: Path, skus: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = DictWriter(stream, fieldnames=BUYER_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for item in skus:
            reasons = [BUYER_HOLDS[reason] for reason in item["hold_reasons"]]
            if not reasons:
                reasons.append(
                    "Stock and due receipts are below target." if item["order_quantity"]
                    else "Stock and due receipts meet target."
                )
            if risk := item["receipt_risk"]:
                reasons.append(BUYER_RECEIPT_RISKS[risk])
            writer.writerow({
                "sku": item["sku"],
                "on_hand": item["on_hand"],
                "on_order": item["on_order"],
                "forecast": f"{item['point']:.10g}",
                "target_stock": item["target_stock"],
                "order_qty": item["order_quantity"],
                "status": BUYER_STATUSES[item["order_status"]],
                "reason": " ".join(reasons),
            })


def _make_payload(prepared, forecast, inventory, plan, stock_audit, run_mode, timing, *, custom_sales: bool) -> dict:
    settings = inventory.settings
    summary = {
        "run_mode": run_mode,
        **timing,
        "availability_window_weeks": LIVE_AVAILABILITY_WEEKS,
        "dataset": "Retailer weekly sales" if custom_sales else "UCI Online Retail II",
        "dataset_url": None if custom_sales else "https://doi.org/10.24432/C5CG6D",
        "training_skus": len(prepared.catalog),
        "clean_skus": prepared.audit["clean_merchandise_skus"],
        "excluded_skus": len(prepared.exclusions),
        "review_skus": int(plan["review_required"].sum()),
        "review_zero_weeks": REVIEW_ZERO_WEEKS,
        "minimum_protection_origins": MIN_PROTECTION_ORIGINS,
        "held_skus": int(plan["order_status"].eq("hold").sum()),
        "unmatched_stock_rows": stock_audit["unmatched_rows"],
        "unreconciled_receipt_count": stock_audit["unreconciled_receipt_count"],
        "pre_arrival_risk_skus": int(plan["pre_arrival_shortage_weeks"].map(bool).sum()),
        "test_start": settings["start_week"],
        "test_end": settings["end_week"],
        "forecast_week": settings["current_week"],
        "protection_end_exclusive": stock_audit["protection_end_exclusive"],
        "selection_end": prepared.audit["selection_end"],
        "model": forecast.model,
        "planning_policy": settings["planning_policy"],
        "planning_model": settings["planning_model"],
        "interval_level": NOMINAL_COVERAGE,
        "holding_cost": settings["holding_cost_per_unit_week"],
        "shortage_cost": settings["shortage_cost_per_unit"],
        "lead_weeks": settings["lead_weeks"],
        "review_weeks": settings["review_weeks"],
        "service_quantile": settings["service_quantile"],
        "currency": settings["currency"],
    }
    if "lead_weeks_by_sku" in settings:
        summary["sku_lead_times"] = True
    plan_forecasts = forecast.current.loc[forecast.current["model"].eq(settings["planning_model"])].drop(columns="segment")
    skus = prepared.catalog[["sku", "description", "segment", "units_in_selection"]].merge(
        plan_forecasts, on="sku", validate="one_to_one"
    ).merge(plan.drop(columns=["planning_policy", "planning_model"]), on="sku", validate="one_to_one")
    history = prepared.panel[["sku", "week", "units"]].copy()
    history["week"] = history["week"].dt.strftime("%Y-%m-%d")
    by_sku = {
        key: _records(group[["week", "units"]].tail(26)) for key, group in history.groupby("sku", sort=False)
    }
    sku_records = _records(skus.drop(columns="week"))
    for item in sku_records:
        item["history"] = by_sku[item["sku"]]
    return {
        "schema_version": 1,
        "summary": summary,
        "metrics": _records(forecast.metrics),
        "policies": _records(inventory.policies),
        "calibration": forecast.diagnostics,
        "cost_sensitivity": settings["cost_sensitivity"],
        "skus": sku_records,
    }


def run_pipeline(
    output: Path,
    cache: Path,
    settings: RunSettings = RunSettings(),
    *,
    inventory_path: Optional[Path] = None,
    availability_path: Optional[Path] = None,
    weekly_sales_path: Optional[Path] = None,
    week_anchor: Optional[str] = None,
    inbound_path: Optional[Path] = None,
    no_open_receipts: bool = False,
    receipts_complete_as_of: Optional[date] = None,
    live_availability_path: Optional[Path] = None,
    activity_dispositions_path: Optional[Path] = None,
    ordering_constraints_path: Optional[Path] = None,
    sku_lead_times_path: Optional[Path] = None,
    include_pdf: bool = False,
) -> dict:
    """Create all artifacts before publishing finished files into the output directory."""
    _validate_settings(settings)
    if settings.run_mode == "live" and weekly_sales_path is None:
        raise ValueError("Live mode requires current retailer weekly sales with --weekly-sales.")
    if week_anchor is not None and weekly_sales_path is None:
        raise ValueError("--week-anchor requires --weekly-sales.")
    mixed_leads = sku_lead_times_path is not None
    if mixed_leads and (weekly_sales_path is None or inventory_path is None):
        raise ValueError("--sku-lead-times requires --weekly-sales and dated stock with --inventory.")
    if settings.run_mode != "live" and live_availability_path is not None:
        raise ValueError("Use --live with --live-availability.")
    if settings.run_mode != "live" and activity_dispositions_path is not None:
        raise ValueError("Use --live with --activity-dispositions.")
    zone = business_zone(settings.business_timezone) if settings.run_mode == "live" else None
    if (inbound_path is not None or no_open_receipts) and inventory_path is None:
        raise ValueError("Supply dated inventory with --inventory when confirming open receipts.")
    if inbound_path is not None and no_open_receipts:
        raise ValueError("Supply either an inbound ledger or --no-open-receipts.")
    if receipts_complete_as_of is not None and inbound_path is None and not no_open_receipts:
        raise ValueError("Receipt completeness as-of requires --inbound or --no-open-receipts.")
    inbound = read_inbound(inbound_path, retain_locations=True, common_dates=mixed_leads) if inbound_path else None
    calendar_dates = inbound is not None and "expected_date" in inbound
    common_dates = mixed_leads or calendar_dates
    provided = read_inventory(inventory_path, retain_locations=True, common_dates=common_dates) if inventory_path else None
    availability = read_availability(availability_path, common_dates=common_dates) if availability_path else None
    live_availability = (
        read_weekly_availability(live_availability_path, common_dates=common_dates) if live_availability_path else None
    )
    dispositions = (
        read_activity_dispositions(activity_dispositions_path, common_dates=common_dates) if activity_dispositions_path else None
    )
    lead_times = read_sku_lead_times(sku_lead_times_path) if mixed_leads else None
    constraints = (
        read_ordering_constraints(ordering_constraints_path, retain_locations=True) if ordering_constraints_path else None
    )
    csv_inputs = {
        "inventory": provided, "inbound": inbound, "availability": availability, "live_availability": live_availability,
        "activity_dispositions": dispositions,
        "ordering_constraints": constraints,
    }
    recent_availability = {}
    lead_weeks_by_sku = protection_ends = None
    sales_input = None
    options = {
        "calibration_weeks": settings.calibration_weeks,
        "test_weeks": settings.test_weeks,
        "skus_per_segment": settings.skus_per_segment,
        "availability": availability,
    }
    if weekly_sales_path is not None:
        anchor = "mon" if week_anchor is None else week_anchor
        weekly = read_weekly_sales(weekly_sales_path, common_dates=True, week_anchor=anchor, require_forecast_week=True)
        sales_input = {"columns": weekly.attrs["source_columns"], "week_anchor": anchor}
        recent_availability = _recent_availability(weekly, live_availability)
        prepared = prepare_weekly_sales(weekly, **options)
        source = {"dataset_url": None}
        csv_inputs["sales"] = weekly
        if mixed_leads:
            lead_weeks_by_sku = _resolve_lead_times(lead_times, prepared, settings)
            origin = prepared.panel["week"].max().date() + timedelta(weeks=1)
            protection_ends = {
                sku: (origin + timedelta(weeks=weeks + 1)).isoformat() for sku, weeks in lead_weeks_by_sku.items()
            }
            csv_inputs["sku_lead_times"] = lead_times
    else:
        archive = get_archive(cache)
        prepared = None
        source = {"dataset_url": SOURCE_URL, "archive_sha256": SOURCE_SHA256}
    output.mkdir(parents=True, exist_ok=True)
    with FileLock(str(output / ".build.lock"), timeout=240):
        with TemporaryDirectory(prefix=".run-", dir=output) as staging:
            stage = Path(staging)
            if prepared is None:
                workbook = extract_workbook(archive, stage)
                prepared = prepare_data(read_workbook(workbook), **options)
                workbook.unlink()
            forecast_week = (prepared.panel["week"].max() + pd.Timedelta(weeks=1)).date()
            window = None
            timing = {"business_timezone": None, "approval_starts_at": None, "approval_expires_at": None, "run_id": None}
            if zone is not None:
                expected_review = current_review_week(zone)
                if forecast_week != expected_review:
                    raise ValueError(f"Live mode requires sales through the completed week before {expected_review.isoformat()}.")
                window = approval_window(forecast_week, zone)
                timing.update(business_timezone=zone.key, run_id=uuid4().hex, **window.fields())
            unmatched_rules = []
            ordering_warning = None
            if constraints is not None:
                known_skus = set(prepared.catalog["sku"]) | set(prepared.exclusions["sku"])
                unknown = constraints.loc[~constraints["sku"].isin(known_skus), "sku"]
                if not unknown.empty:
                    location, lines = constraints.attrs["_csv_context"]
                    first = unknown.index[0]
                    ordering_warning = (
                        f"{location}, line {lines[first]}, column 'sku': SKU {unknown[first]!r} is missing from sales. "
                        "Match sales SKU codes, including leading zeros."
                    )
                    if window is not None:
                        raise ValueError(ordering_warning)
                    unmatched_rules = sorted(unknown)
                _finish_csv(constraints)
            stock, stock_audit, unmatched, schedules = _stock_inputs(
                prepared, provided, inbound, settings.lead_weeks, no_open_receipts, receipts_complete_as_of,
                protection_ends,
            )
            forecast = run_forecast(
                prepared.panel,
                calibration_weeks=settings.calibration_weeks,
                test_weeks=settings.test_weeks,
                lead_weeks=settings.lead_weeks,
                lead_weeks_by_sku=lead_weeks_by_sku,
                use_holdout_winner=settings.planning_policy == "forecast",
            )
            inventory = run_inventory(
                prepared.panel, forecast,
                lead_weeks=settings.lead_weeks,
                lead_weeks_by_sku=lead_weeks_by_sku,
                service_quantile=settings.service_quantile,
                holding_cost=settings.holding_cost,
                shortage_cost=settings.shortage_cost,
                inventory=stock,
                planning_policy=settings.planning_policy,
                ordering_constraints=constraints,
            )
            plan = _attach_review(
                prepared, forecast, inventory, stock, stock_audit, schedules,
                settings.run_mode, recent_availability, dispositions,
                protection_ends, calendar_dates=calendar_dates,
            )
            payload = _make_payload(
                prepared, forecast, inventory, plan, stock_audit, settings.run_mode, timing,
                custom_sales=weekly_sales_path is not None,
            )
            if calendar_dates:
                next_monday = (forecast_week + timedelta(weeks=1)).isoformat()
                other_arrivals = unmatched.loc[
                    unmatched["source"].eq("inbound") & unmatched["week"].lt(next_monday) & unmatched["units"].gt(0)
                ]
                payload["summary"].update(
                    calendar_receipts=True, receipt_input=inbound_path.name,
                    unmodeled_receipts_this_week={
                        sku: dict(zip(rows["week"], rows["units"].map(int)))
                        for sku, rows in other_arrivals.groupby("sku", observed=True)
                    },
                )
            ready = _queue(plan, "order_ready_quantity", forecast_week.isoformat())
            ready["approval_expires_at"] = timing["approval_expires_at"]
            ready["run_id"] = timing["run_id"]
            scenario = _queue(plan, "scenario_quantity", forecast_week.isoformat())
            audit = {
                "software_version": __version__,
                **source,
                "preparation": prepared.audit,
                "forecast": forecast.diagnostics,
                "replenishment": inventory.settings,
                "stock_inputs": stock_audit,
                "pilot_input_sha256": {key: frame.attrs["sha256"] for key, frame in csv_inputs.items() if frame is not None},
                "order_review": {
                    "run_mode": settings.run_mode,
                    **timing,
                    "availability_window_weeks": LIVE_AVAILABILITY_WEEKS,
                    "skus_with_verified_recent_availability": int(plan["verified_available_weeks"].eq(LIVE_AVAILABILITY_WEEKS).sum()),
                    "zero_sales_weeks_threshold": REVIEW_ZERO_WEEKS,
                    "skus_requiring_review": payload["summary"]["review_skus"],
                    "minimum_protection_origins": MIN_PROTECTION_ORIGINS,
                    "skus_held": payload["summary"]["held_skus"],
                    "pre_arrival_risk_skus": payload["summary"]["pre_arrival_risk_skus"],
                    "activity_dispositions": _records(dispositions) if dispositions is not None else [],
                    "rows_ready_for_approval": len(ready),
                    "scenario_queue_rows": len(scenario),
                },
            }
            if sales_input is not None:
                audit["weekly_sales_input"] = sales_input
                if week_anchor is not None or any(field != name.lower() for field, name in sales_input["columns"].items()):
                    payload["summary"]["weekly_sales_input"] = sales_input
            if constraints is not None:
                audit["ordering_constraints"] = {
                    "adjusted_skus": int(plan["order_quantity"].ne(plan["raw_order_quantity"]).sum()),
                    "unused_skus": sorted(set(constraints["sku"]) - set(plan["sku"])),
                }
                if unmatched_rules:
                    audit["ordering_constraints"]["unmatched_skus"] = unmatched_rules
                    payload["summary"]["ordering_constraints_warning"] = ordering_warning
            if window is not None:
                audit["order_review"]["buyer_settings"] = {
                    "planning_policy": settings.planning_policy,
                    "service_quantile": settings.service_quantile,
                    "holding_cost_per_unit_week": settings.holding_cost,
                    "shortage_cost_per_unit": settings.shortage_cost,
                }
            prepared.panel.to_parquet(stage / "weekly_sales.parquet", index=False)
            forecast.backtest.to_parquet(stage / "backtest.parquet", index=False)
            forecast.current.to_csv(stage / "forecasts.csv", index=False, float_format="%.10g")
            forecast.metrics.to_csv(stage / "metrics.csv", index=False, float_format="%.10g")
            inventory.policies.to_csv(stage / "policy_frontier.csv", index=False, float_format="%.10g")
            json_columns = (
                "hold_reasons", "qualifying_receipts", "later_receipts", "pre_arrival_shortage_weeks", "activity_disposition",
            )
            plan.assign(**{column: plan[column].map(json.dumps) for column in json_columns}).to_csv(
                stage / "purchase_plan.csv", index=False,
            )
            _write_buyer_plan(stage / BUYER_PLAN_CSV, payload["skus"])
            ready.to_csv(stage / "order_ready.csv", columns=APPROVAL_COLUMNS, index=False)
            scenario.to_csv(stage / "scenario_queue.csv", columns=SCENARIO_COLUMNS, index=False)
            unmatched.to_csv(stage / "stock_exclusions.csv", index=False)
            prepared.exclusions.to_csv(stage / "cohort_exclusions.csv", index=False)
            _write_json(stage / "run_audit.json", audit)
            _write_json(stage / "snapshot.json", payload)
            write_dashboard(stage / "index.html", payload)
            if mixed_leads:
                write_lead_time_plan(stage, plan, lead_times, payload["summary"])
            if include_pdf:
                from .report import write_report

                write_report(stage / REPORT_FILENAME, payload, prepared.audit)
            if window is not None and not window.is_current():
                raise ValueError("The business review week changed during the build. Rerun with current sales and stock.")
            publish_run(stage, output, run_id=timing["run_id"])
    return payload


def _queue(plan: pd.DataFrame, column: str, review_week: str) -> pd.DataFrame:
    result = plan.loc[plan[column].gt(0), ["sku", column, *RECEIPT_RISK_COLUMNS]].copy()
    result.insert(1, "review_week", review_week)
    return result
