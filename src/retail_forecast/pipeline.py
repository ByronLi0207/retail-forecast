"""Build the reproducible analysis, planning snapshot, and buyer deliverables."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional

from filelock import FileLock
import pandas as pd

from . import __version__
from .dashboard import write_dashboard
from .data import prepare_data, read_availability, read_workbook
from .forecast import NOMINAL_COVERAGE, run_forecast
from .inventory import run_inventory
from .report import write_report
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


def read_inventory(path: Path) -> pd.DataFrame:
    inventory = pd.read_csv(path, dtype=str, keep_default_na=False)
    if set(inventory.columns) != {"sku", "on_hand", "on_order"}:
        raise ValueError("Inventory CSV must have exactly the columns sku,on_hand,on_order.")
    inventory["sku"] = inventory["sku"].str.strip().str.upper()
    if not inventory["sku"].str.fullmatch(r"[0-9]{5}[A-Z]{0,4}").all() or inventory["sku"].duplicated().any():
        raise ValueError("Inventory CSV needs valid, unique merchandise SKUs.")
    for column in ("on_hand", "on_order"):
        if not inventory[column].str.fullmatch(r"[0-9]{1,9}").all():
            raise ValueError(f"{column} must contain nonnegative whole units of at most nine digits.")
        inventory[column] = inventory[column].astype(int)
    return inventory


def _records(frame: pd.DataFrame) -> list:
    return json.loads(frame.to_json(orient="records", date_format="iso", double_precision=12))


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _make_payload(prepared, forecast, inventory) -> dict:
    settings = inventory.settings
    summary = {
        "dataset": "UCI Online Retail II",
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
) -> dict:
    """Create all artifacts before publishing finished files into the output directory."""
    counts = (settings.calibration_weeks, settings.test_weeks, settings.skus_per_segment)
    if any(value < 1 for value in counts) or not 1 <= settings.lead_weeks <= 4:
        raise ValueError("Use positive run counts and a lead time of one to four weeks.")
    output.mkdir(parents=True, exist_ok=True)
    archive = get_archive(cache)
    with FileLock(str(output / ".build.lock"), timeout=240):
        with TemporaryDirectory(prefix=".run-", dir=output) as staging:
            stage = Path(staging)
            workbook = extract_workbook(archive, stage)
            prepared = prepare_data(
                read_workbook(workbook),
                calibration_weeks=settings.calibration_weeks,
                test_weeks=settings.test_weeks,
                skus_per_segment=settings.skus_per_segment,
                availability=read_availability(availability_path) if availability_path else None,
            )
            workbook.unlink()
            forecast = run_forecast(
                prepared.panel,
                calibration_weeks=settings.calibration_weeks,
                test_weeks=settings.test_weeks,
                lead_weeks=settings.lead_weeks,
            )
            provided = read_inventory(inventory_path) if inventory_path else None
            if provided is not None:
                outside = sorted(set(provided["sku"]) - set(prepared.catalog["sku"]))
                if outside:
                    raise ValueError(f"Inventory contains SKUs outside the modeled cohort: {', '.join(outside[:5])}.")
            inventory = run_inventory(
                prepared.panel, forecast,
                lead_weeks=settings.lead_weeks,
                service_quantile=settings.service_quantile,
                holding_cost=settings.holding_cost,
                shortage_cost=settings.shortage_cost,
                inventory=provided,
            )
            payload = _make_payload(prepared, forecast, inventory)
            audit = {
                "software_version": __version__,
                "dataset_url": SOURCE_URL,
                "archive_sha256": SOURCE_SHA256,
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
            for finished in sorted(stage.iterdir()):
                os.replace(finished, output / finished.name)
    return payload
