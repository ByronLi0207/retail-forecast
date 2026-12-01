"""Build the reproducible analysis, planning snapshot, and buyer deliverables."""

from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from filelock import FileLock
import pandas as pd

from . import __version__
from .dashboard import write_dashboard
from .data import prepare_data, prepare_weekly_sales, read_availability, read_inventory, read_weekly_sales, read_workbook
from .forecast import NOMINAL_COVERAGE, run_forecast
from .inventory import run_inventory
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


def _records(frame: pd.DataFrame) -> list:
    return json.loads(frame.to_json(orient="records", date_format="iso", double_precision=12))


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _make_payload(prepared, forecast, inventory, *, custom_sales: bool) -> dict:
    settings = inventory.settings
    summary = {
        "dataset": "Retailer weekly sales" if custom_sales else "UCI Online Retail II",
        "dataset_url": None if custom_sales else "https://doi.org/10.24432/C5CG6D",
        "training_skus": len(prepared.catalog),
        "test_start": settings["start_week"],
        "test_end": settings["end_week"],
        "forecast_week": settings["current_week"],
        "selection_end": prepared.audit["selection_end"],
        "model": forecast.model,
        "interval_level": NOMINAL_COVERAGE,
        "holding_cost": settings["holding_cost_per_unit_week"],
        "shortage_cost": settings["shortage_cost_per_unit"],
        "lead_weeks": settings["lead_weeks"],
        "review_weeks": settings["review_weeks"],
        "service_quantile": settings["service_quantile"],
        "currency": settings["currency"],
    }
    winner = forecast.current.loc[forecast.current["model"].eq(forecast.model)].drop(columns="segment")
    skus = prepared.catalog[["sku", "description", "segment", "units_in_selection"]].merge(
        winner, on="sku", validate="one_to_one"
    ).merge(inventory.recommendations, on="sku", validate="one_to_one")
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
) -> dict:
    """Create all artifacts before publishing finished files into the output directory."""
    counts = (settings.calibration_weeks, settings.test_weeks, settings.skus_per_segment)
    if any(value < 1 for value in counts) or not 1 <= settings.lead_weeks <= 4:
        raise ValueError("Use positive run counts and a lead time of one to four weeks.")
    provided = read_inventory(inventory_path) if inventory_path else None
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
            if provided is not None and not set(provided["sku"]) <= set(prepared.catalog["sku"]):
                raise ValueError("Inventory contains SKUs outside the modeled cohort. Check sales and availability inputs.")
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
                inventory=provided,
            )
            payload = _make_payload(prepared, forecast, inventory, custom_sales=weekly_sales_path is not None)
            audit = {
                "software_version": __version__,
                **source,
                "preparation": prepared.audit,
                "forecast": forecast.diagnostics,
                "replenishment": inventory.settings,
            }
            prepared.panel.to_parquet(stage / "weekly_sales.parquet", index=False)
            forecast.backtest.to_parquet(stage / "backtest.parquet", index=False)
            forecast.current.to_csv(stage / "forecasts.csv", index=False, float_format="%.10g")
            forecast.metrics.to_csv(stage / "metrics.csv", index=False, float_format="%.10g")
            inventory.policies.to_csv(stage / "policy_frontier.csv", index=False, float_format="%.10g")
            inventory.recommendations.to_csv(stage / "purchase_plan.csv", index=False)
            _write_json(stage / "run_audit.json", audit)
            _write_json(stage / "snapshot.json", payload)
            write_dashboard(stage / "index.html", payload)
            write_report(stage / "executive-summary.pdf", payload, prepared.audit)
            publish_run(stage, output)
    return payload
