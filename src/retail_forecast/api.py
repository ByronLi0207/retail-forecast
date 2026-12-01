"""Read-only FastAPI service over a complete, atomically replaced forecast snapshot."""

import csv
from datetime import date, timedelta
from functools import lru_cache
import json
from pathlib import Path
from typing import List, Literal, Optional, TextIO

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field, model_validator

from . import __version__
from .approval import APPROVAL_COLUMNS, LIVE_AVAILABILITY_WEEKS, approval_window, assess_order, business_zone, held_order
from .data import MAX_INBOUND_UNITS, MAX_ON_HAND_UNITS
from .inventory import order_quantity


class Product(BaseModel):
    sku: str
    description: str
    segment: str


class SnapshotMetadata(BaseModel):
    forecast_week: str
    interval_level: float
    lead_weeks: int
    review_weeks: int
    service_quantile: float
    planning_policy: str = "forecast"
    protection_end_exclusive: Optional[str] = None
    run_mode: Optional[Literal["historical", "live"]] = None
    business_timezone: Optional[str] = None
    approval_starts_at: Optional[str] = None
    approval_expires_at: Optional[str] = None

    @model_validator(mode="after")
    def validate_protection_end(self):
        expected = (date.fromisoformat(self.forecast_week) + timedelta(weeks=self.lead_weeks + self.review_weeks)).isoformat()
        if self.protection_end_exclusive is not None and self.protection_end_exclusive != expected:
            raise ValueError("Protection cutoff does not match the snapshot review and lead time.")
        self.protection_end_exclusive = expected
        fields = (self.business_timezone, self.approval_starts_at, self.approval_expires_at)
        if any(field is not None for field in fields):
            if self.run_mode != "live" or not all(fields):
                raise ValueError("The approval window requires a live snapshot with full business timing.")
            window = self.approval_window()
            if any(getattr(self, name) != value for name, value in window.fields().items()):
                raise ValueError("Snapshot approval window disagrees with its business review week.")
        return self

    def approval_window(self):
        if self.business_timezone is None:
            return None
        return approval_window(date.fromisoformat(self.forecast_week), business_zone(self.business_timezone))


class Plan(Product):
    forecast_week: str
    model: str
    point: float
    lower: Optional[float]
    upper: Optional[float]
    interval_level: float
    calibration_n: int
    calibration_pool: str
    lead_weeks: int
    protection_weeks: int
    protection_end_exclusive: str
    service_quantile: float
    reorder_point: int
    target_stock: int
    on_hand: int
    on_order: int
    order_quantity: int = Field(ge=0)
    inventory_source: str
    saved_inventory_source: str
    saved_inventory_as_of: Optional[str] = None
    receipt_source: str = "unverified"
    saved_receipt_source: str
    receipt_attested_as_of: Optional[str] = None
    saved_receipt_attested_as_of: Optional[str] = None
    verified_available_weeks: int = Field(default=0, ge=0, le=LIVE_AVAILABILITY_WEEKS)
    planning_policy: str = "forecast"
    inventory_as_of: Optional[str] = None
    inbound_after_protection: Optional[int] = 0
    last_sale_week: Optional[str] = None
    zero_sales_weeks: Optional[int] = None
    review_required: Optional[bool] = None
    review_reason: Optional[str] = None
    protection_calibration_n: Optional[int] = None
    protection_calibration_weeks: Optional[int] = None
    run_mode: Literal["historical", "live"]
    business_timezone: Optional[str] = None
    approval_starts_at: Optional[str] = None
    approval_expires_at: Optional[str] = None
    order_status: Literal["hold", "no_order", "scenario_ready", "ready_for_approval"]
    order_ready_quantity: Optional[int] = None
    scenario_quantity: Optional[int] = None
    hold_reasons: list[str]


def _validate_stored_plan(item, fields, *, legacy: bool) -> Plan:
    record = {
        **item,
        **fields,
        "saved_inventory_source": item["inventory_source"],
        "saved_inventory_as_of": item.get("inventory_as_of"),
        "saved_receipt_source": item.get("receipt_source", "unverified"),
        "saved_receipt_attested_as_of": item.get("receipt_attested_as_of"),
    }
    if legacy:
        record.update(held_order("unverified_snapshot"))
    plan = Plan.model_validate(record)
    if not legacy:
        if plan.order_quantity != order_quantity(plan.target_stock, plan.on_hand, plan.on_order):
            raise ValueError("Snapshot indicative quantity disagrees with its inventory position.")
        if plan.receipt_source == "confirmed_zero" and (plan.on_order or plan.inbound_after_protection):
            raise ValueError("Snapshot confirms zero receipts but contains inbound stock.")
        expected = assess_order(
            run_mode=plan.run_mode, review_week=plan.forecast_week, quantity=plan.order_quantity,
            inventory_source=plan.inventory_source, inventory_as_of=plan.inventory_as_of,
            receipt_source=plan.receipt_source, receipt_attested_as_of=plan.receipt_attested_as_of,
            verified_available_weeks=plan.verified_available_weeks, activity_review=plan.review_required,
            calibration_n=plan.protection_calibration_n or 0, calibration_weeks=plan.protection_calibration_weeks or 0,
            quantile=plan.service_quantile,
        )
        if any(getattr(plan, field) != value for field, value in expected.items()):
            raise ValueError("Snapshot approval fields disagree with the recorded evidence.")
    return plan


def _read_snapshot(snapshot_path: Path):
    with snapshot_path.open(encoding="utf-8") as stream:
        payload = json.load(stream)
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or not isinstance(payload.get("summary"), dict)
        or not isinstance(payload.get("skus"), list)
        or not payload["skus"]
    ):
        raise ValueError("Unrecognized snapshot schema.")
    summary = SnapshotMetadata.model_validate(payload["summary"])
    fields = summary.model_dump()
    fields["run_mode"] = summary.run_mode or "historical"
    fields["protection_weeks"] = summary.lead_weeks + summary.review_weeks
    legacy = (
        summary.run_mode is None
        or "approval_expires_at" not in payload["summary"]
        or (summary.run_mode == "live" and summary.approval_window() is None)
    )
    products = [_validate_stored_plan(item, fields, legacy=legacy) for item in payload["skus"]]
    index = {product.sku: product for product in products}
    if len(index) != len(payload["skus"]):
        raise ValueError("Duplicate SKUs in snapshot.")
    return summary, index


def write_approval_export(snapshot_path: Path, stream: TextIO) -> None:
    """Export only validated approvals in their recorded business window."""
    summary, products = _read_snapshot(snapshot_path)
    window = summary.approval_window()
    if window is None or not window.is_current():
        raise ValueError("A current live approval snapshot is required. Rerun with current sales and stock.")
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(APPROVAL_COLUMNS)
    writer.writerows(
        (product.sku, summary.forecast_week, product.order_ready_quantity, summary.approval_expires_at)
        for product in products.values() if product.order_status == "ready_for_approval"
    )


def create_app(snapshot_path: Path) -> FastAPI:
    """Create an application that can reload after a newly completed batch run."""
    app = FastAPI(
        title="Retail Forecast",
        description="Weekly SKU forecasts and periodic order proposals from an offline batch snapshot.",
        version=__version__,
    )

    @lru_cache(maxsize=1)
    def snapshot_for_revision(_revision):
        return _read_snapshot(snapshot_path)

    def snapshot():
        try:
            stat = snapshot_path.stat()
            return snapshot_for_revision((stat.st_ino, stat.st_mtime_ns, stat.st_size))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(503, "Forecast snapshot unavailable. Run a complete batch build.") from exc

    @app.get("/healthz")
    def health():
        summary, products = snapshot()
        return {"status": "ready", "forecast_week": summary.forecast_week, "sku_count": len(products)}

    @app.get("/v1/skus", response_model=List[Product])
    def list_skus():
        _, products = snapshot()
        return list(products.values())

    @app.get("/v1/skus/{sku}", response_model=Plan)
    def get_sku(
        sku: str,
        on_hand: Optional[int] = Query(None, ge=0, le=MAX_ON_HAND_UNITS, description="Usable units at the forecast Monday review."),
        on_order: Optional[int] = Query(None, ge=0, le=MAX_INBOUND_UNITS, description="Units due after review and before the exclusive protection cutoff."),
    ):
        summary, products = snapshot()
        product = products.get(sku.strip().upper())
        if product is None:
            raise HTTPException(404, "SKU is outside the modeled cohort.")
        if (on_hand is None) != (on_order is None):
            raise HTTPException(422, "Supply both on_hand and on_order together.")
        result = product.model_dump()
        window = summary.approval_window()
        if window is not None and not window.is_current():
            result.update(held_order(*product.hold_reasons, "stale_snapshot"))
        if on_hand is not None and on_order is not None:
            result.update(
                on_hand=on_hand,
                on_order=on_order,
                order_quantity=order_quantity(product.target_stock, on_hand, on_order),
                inventory_source="scenario",
                receipt_source="scenario",
                receipt_attested_as_of=None,
                inventory_as_of=product.forecast_week,
                inbound_after_protection=None,
                **held_order(*result["hold_reasons"], "what_if"),
            )
        return result

    return app
