"""Build the reproducible analysis, planning snapshot, and buyer deliverables."""

from dataclasses import dataclass
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from filelock import FileLock
import pandas as pd

from . import __version__
from .dashboard import write_dashboard
from .data import (
    prepare_data, prepare_weekly_sales, read_availability, read_inbound, read_inventory, read_weekly_sales, read_workbook,
)
from .forecast import NOMINAL_COVERAGE, run_forecast
from .inventory import PLANNING_POLICIES, SERVICE_QUANTILES, run_inventory
from .publish import publish_run
from .report import write_report
from .source import SOURCE_SHA256, SOURCE_URL, extract_workbook, get_archive, sha256_file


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


REVIEW_ZERO_WEEKS = 8


def _validate_settings(settings: RunSettings) -> None:
    if settings.calibration_weeks < 4 or settings.test_weeks < 4 or settings.skus_per_segment < 1:
        raise ValueError("Use at least four calibration and test weeks and one SKU per segment.")
    if not 1 <= settings.lead_weeks <= 4:
        raise ValueError("Use a lead time of one to four weeks.")
    if settings.calibration_weeks < settings.lead_weeks + 1:
        raise ValueError("Calibration must span at least the protection window (lead time plus one review week).")
    if settings.planning_policy not in PLANNING_POLICIES or settings.service_quantile not in SERVICE_QUANTILES:
        raise ValueError("Choose a supported planning policy and service quantile.")
    if any(not math.isfinite(rate) or rate < 0 for rate in (settings.holding_cost, settings.shortage_cost)):
        raise ValueError("Holding and shortage costs must be finite and nonnegative.")


def _stock_inputs(prepared, stock, inbound, lead_weeks):
    origin = prepared.panel["week"].max() + pd.Timedelta(weeks=1)
    close = origin + pd.Timedelta(weeks=lead_weeks + 1)
    audit = {
        "inventory_as_of": None,
        "protection_end_exclusive": close.date().isoformat(),
        "inventory_rows": 0,
        "inbound_rows": 0,
        "eligible_inbound_units": 0,
        "inbound_units_after_protection": 0,
    }
    if stock is None:
        return None, audit
    outside = sorted(set(stock["sku"]) - set(prepared.catalog["sku"]))
    if outside:
        reasons = prepared.exclusions.set_index("sku")["reason"]
        details = ", ".join(f"{sku} ({reasons.get(sku, 'not_in_sales')})" for sku in outside[:10])
        raise ValueError(f"Inventory contains {len(outside)} SKUs outside the modeled cohort. First entries: {details}.")
    if stock["as_of"].ne(origin).any():
        raise ValueError(f"Inventory as_of dates must match the forecast review week, {origin.date().isoformat()}.")
    stock = stock.assign(on_order=0, inbound_after_protection=0)
    if inbound is not None:
        no_stock = sorted(set(inbound["sku"]) - set(stock["sku"]))
        if no_stock:
            raise ValueError(f"Inbound requires dated inventory for these SKUs: {', '.join(no_stock[:10])}.")
        if inbound["due_week"].le(origin).any():
            raise ValueError("Inbound is due after the forecast review. Reconcile arrivals due on or before that Monday.")
        qualifies = inbound["due_week"].lt(close)
        eligible = inbound.loc[qualifies].groupby("sku", observed=True)["units"].sum()
        later = inbound.loc[~qualifies].groupby("sku", observed=True)["units"].sum()
        stock["on_order"] = stock["sku"].map(eligible).fillna(0).astype(int)
        stock["inbound_after_protection"] = stock["sku"].map(later).fillna(0).astype(int)
        audit.update(
            inbound_rows=len(inbound),
            eligible_inbound_units=int(eligible.sum()),
            inbound_units_after_protection=int(later.sum()),
        )
    audit.update(inventory_as_of=origin.date().isoformat() if len(stock) else None, inventory_rows=len(stock))
    return stock, audit


def _attach_review(prepared, inventory, stock):
    panel = prepared.panel
    trailing = panel.groupby("sku", sort=False)["zero_sales_run_weeks"].last()
    last_sale = panel.loc[panel["units"].gt(0)].groupby("sku")["week"].max().dt.strftime("%Y-%m-%d")
    plan = inventory.recommendations.copy()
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
    return plan


def _records(frame: pd.DataFrame) -> list:
    return json.loads(frame.to_json(orient="records", date_format="iso", double_precision=12))


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _make_payload(prepared, forecast, inventory, plan, *, custom_sales: bool) -> dict:
    settings = inventory.settings
    summary = {
        "dataset": "Retailer weekly sales" if custom_sales else "UCI Online Retail II",
        "dataset_url": None if custom_sales else "https://doi.org/10.24432/C5CG6D",
        "training_skus": len(prepared.catalog),
        "clean_skus": prepared.audit["clean_merchandise_skus"],
        "review_skus": int(plan["review_required"].sum()),
        "review_zero_weeks": REVIEW_ZERO_WEEKS,
        "test_start": settings["start_week"],
        "test_end": settings["end_week"],
        "forecast_week": settings["current_week"],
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
    inbound_path: Optional[Path] = None,
) -> dict:
    """Create all artifacts before publishing finished files into the output directory."""
    _validate_settings(settings)
    if inbound_path is not None and inventory_path is None:
        raise ValueError("Supply dated inventory with --inventory when using --inbound.")
    provided = read_inventory(inventory_path) if inventory_path else None
    inbound = read_inbound(inbound_path) if inbound_path else None
    availability = read_availability(availability_path) if availability_path else None
    options = {
        "calibration_weeks": settings.calibration_weeks,
        "test_weeks": settings.test_weeks,
        "skus_per_segment": settings.skus_per_segment,
        "availability": availability,
    }
    if weekly_sales_path is not None:
        weekly = read_weekly_sales(weekly_sales_path)
        prepared = prepare_weekly_sales(weekly, **options)
        source = {"dataset_url": None, "weekly_csv_sha256": sha256_file(weekly_sales_path)}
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
            stock, stock_audit = _stock_inputs(prepared, provided, inbound, settings.lead_weeks)
            forecast = run_forecast(
                prepared.panel,
                calibration_weeks=settings.calibration_weeks,
                test_weeks=settings.test_weeks,
                lead_weeks=settings.lead_weeks,
            )
            inventory = run_inventory(
                prepared.panel, forecast,
                lead_weeks=settings.lead_weeks,
                service_quantile=settings.service_quantile,
                holding_cost=settings.holding_cost,
                shortage_cost=settings.shortage_cost,
                inventory=stock,
                planning_policy=settings.planning_policy,
            )
            plan = _attach_review(prepared, inventory, stock)
            payload = _make_payload(prepared, forecast, inventory, plan, custom_sales=weekly_sales_path is not None)
            audit = {
                "software_version": __version__,
                **source,
                "preparation": prepared.audit,
                "forecast": forecast.diagnostics,
                "replenishment": inventory.settings,
                "stock_inputs": stock_audit,
                "order_review": {
                    "zero_sales_weeks_threshold": REVIEW_ZERO_WEEKS,
                    "skus_requiring_review": payload["summary"]["review_skus"],
                },
            }
            prepared.panel.to_parquet(stage / "weekly_sales.parquet", index=False)
            forecast.backtest.to_parquet(stage / "backtest.parquet", index=False)
            forecast.current.to_csv(stage / "forecasts.csv", index=False, float_format="%.10g")
            forecast.metrics.to_csv(stage / "metrics.csv", index=False, float_format="%.10g")
            inventory.policies.to_csv(stage / "policy_frontier.csv", index=False, float_format="%.10g")
            plan.to_csv(stage / "purchase_plan.csv", index=False)
            prepared.exclusions.to_csv(stage / "cohort_exclusions.csv", index=False)
            _write_json(stage / "run_audit.json", audit)
            _write_json(stage / "snapshot.json", payload)
            write_dashboard(stage / "index.html", payload)
            write_report(stage / "executive-summary.pdf", payload, prepared.audit)
            publish_run(stage, output)
    return payload
