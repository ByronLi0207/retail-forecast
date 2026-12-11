"""Read-only FastAPI service over a complete, atomically replaced forecast snapshot."""

import csv
from datetime import date, timedelta
from functools import lru_cache
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import List, Literal, Optional, TextIO

from fastapi import FastAPI, HTTPException, Query
from filelock import FileLock
from pydantic import BaseModel, Field, field_validator, model_validator

from . import __version__
from .approval import (
    APPROVAL_COLUMNS, LIVE_AVAILABILITY_WEEKS, RECEIPT_RISK_COLUMNS, approval_window, assess_order, business_zone,
    held_order,
)
from .data import MAX_INBOUND_UNITS, MAX_ON_HAND_UNITS
from .inventory import apply_order_constraints, order_quantity


class Product(BaseModel):
    sku: str
    description: str
    segment: str


class SnapshotMetadata(BaseModel):
    forecast_week: str
    interval_level: float
    lead_weeks: Optional[int]
    review_weeks: int
    service_quantile: float
    planning_policy: str = "forecast"
    protection_end_exclusive: Optional[str] = None
    run_mode: Optional[Literal["historical", "live"]] = None
    business_timezone: Optional[str] = None
    approval_starts_at: Optional[str] = None
    approval_expires_at: Optional[str] = None
    run_id: Optional[str] = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    unreconciled_receipt_count: int = Field(default=0, ge=0)
    sku_lead_times: bool = Field(default=False, exclude_if=lambda value: not value)
    calendar_receipts: bool = Field(default=False, exclude_if=lambda value: not value)
    receipt_input: Optional[str] = Field(default=None, exclude=True)
    unmodeled_receipts_this_week: dict[str, dict[str, int]] = Field(default_factory=dict, exclude=True)
    holding_cost: Optional[float] = Field(default=None, exclude=True)
    shortage_cost: Optional[float] = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def validate_protection_end(self):
        if self.run_id is not None and self.run_mode != "live":
            raise ValueError("Only a live approval snapshot has a buying run ID.")
        if self.sku_lead_times:
            if self.lead_weeks is not None or self.protection_end_exclusive is not None:
                raise ValueError("A mixed-lead snapshot keeps lead times and protection cutoffs on the SKU rows.")
        else:
            if self.lead_weeks is None:
                raise ValueError("Supply the snapshot lead time or record a lead time for each SKU.")
            horizon = self.lead_weeks + self.review_weeks
            expected = (date.fromisoformat(self.forecast_week) + timedelta(weeks=horizon)).isoformat()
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


class DatedReceipt(BaseModel):
    due_week: str
    units: int = Field(gt=0)

    @field_validator("due_week")
    @classmethod
    def validate_due_week(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError("Receipt dates must use YYYY-MM-DD format.")
        return value


class ActivityDisposition(BaseModel):
    as_of: str
    decision: Literal["confirm_active", "keep_on_hold"]
    reason: str

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, reason):
        if not reason.strip():
            raise ValueError("Activity review reason cannot be blank.")
        return reason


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
    new_order_due_week: Optional[str] = Field(default=None, exclude_if=lambda value: value is None)
    short_before_new_order_units: Optional[int] = Field(default=None, ge=0, exclude_if=lambda value: value is None)
    service_quantile: float
    reorder_point: int
    target_stock: int
    on_hand: int
    on_order: int
    order_quantity: int = Field(ge=0)
    raw_order_quantity: Optional[int] = Field(default=None, ge=0, strict=True, exclude_if=lambda value: value is None)
    pack_size: Optional[int] = Field(default=None, ge=1, strict=True, exclude_if=lambda value: value is None)
    minimum_order_quantity: Optional[int] = Field(
        default=None, ge=0, strict=True, exclude_if=lambda value: value is None,
    )
    inventory_source: str
    saved_inventory_source: str
    saved_inventory_as_of: Optional[str] = None
    receipt_source: str = "unverified"
    saved_receipt_source: str
    receipt_attested_as_of: Optional[str] = None
    saved_receipt_attested_as_of: Optional[str] = None
    verified_available_weeks: int = Field(default=0, ge=0, le=LIVE_AVAILABILITY_WEEKS)
    unreconciled_receipt_count: int = Field(default=0, ge=0)
    planning_policy: str = "forecast"
    inventory_as_of: Optional[str] = None
    inbound_after_protection: Optional[int] = 0
    qualifying_receipts: list[DatedReceipt] = Field(default_factory=list)
    later_receipts: list[DatedReceipt] = Field(default_factory=list)
    pre_arrival_shortage_weeks: list[str] = Field(default_factory=list)
    # The stored fields are for the approval CSV.
    first_shortage_week: Optional[str] = Field(default=None, exclude=True)
    first_shortage_date: Optional[str] = Field(default=None, exclude_if=lambda value: value is None)
    next_receipt_week: Optional[str] = Field(default=None, exclude=True)
    shortage_units: Optional[int] = Field(default=None, gt=0, exclude=True)
    receipt_risk: Optional[Literal["shortage_before_receipt", "shortage_no_receipt"]] = Field(default=None, exclude=True)
    last_sale_week: Optional[str] = None
    zero_sales_weeks: Optional[int] = None
    review_required: Optional[bool] = None
    review_reason: Optional[str] = None
    activity_disposition: Optional[ActivityDisposition] = None
    protection_calibration_n: Optional[int] = None
    protection_calibration_weeks: Optional[int] = None
    run_mode: Literal["historical", "live"]
    business_timezone: Optional[str] = None
    approval_starts_at: Optional[str] = None
    approval_expires_at: Optional[str] = None
    run_id: Optional[str] = None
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
    if fields.get("sku_lead_times"):
        lead = item.get("lead_weeks")
        if type(lead) is not int or not 1 <= lead <= 4:
            raise ValueError("Each SKU in a mixed-lead snapshot needs a whole lead time from one to four weeks.")
        origin = date.fromisoformat(fields["forecast_week"])
        protection = lead + fields["review_weeks"]
        expected = {
            "lead_weeks": lead,
            "protection_weeks": protection,
            "protection_end_exclusive": (origin + timedelta(weeks=protection)).isoformat(),
            "new_order_due_week": (origin + timedelta(weeks=lead)).isoformat(),
        }
        if any(item.get(key) != value for key, value in expected.items()):
            raise ValueError("The SKU protection and arrival dates must match its review and lead time.")
        record.update(expected)
    if legacy:
        record.update(held_order("unverified_snapshot"))
    plan = Plan.model_validate(record)
    constraints = (plan.raw_order_quantity, plan.pack_size, plan.minimum_order_quantity)
    if any(value is not None for value in constraints) and not all(value is not None for value in constraints):
        raise ValueError("Snapshot supplier constraints require raw quantity, pack size and minimum order quantity.")
    if not legacy:
        raw_quantity = order_quantity(plan.target_stock, plan.on_hand, plan.on_order)
        if plan.raw_order_quantity is not None and plan.raw_order_quantity != raw_quantity:
            raise ValueError("Snapshot raw quantity disagrees with its inventory position.")
        if plan.order_quantity != apply_order_constraints(raw_quantity, plan.pack_size or 1, plan.minimum_order_quantity or 0):
            raise ValueError("Snapshot indicative quantity disagrees with its inventory position.")
        if plan.receipt_source == "confirmed_zero" and (plan.on_order or plan.inbound_after_protection):
            raise ValueError("Snapshot confirms zero receipts but contains inbound stock.")
        if plan.run_mode == "live" or "qualifying_receipts" in item or "later_receipts" in item:
            dates = [receipt.due_week for receipt in [*plan.qualifying_receipts, *plan.later_receipts]]
            calendar_receipts = fields.get("calendar_receipts", False)
            if (
                dates != sorted(set(dates))
                or (not calendar_receipts and any(date.fromisoformat(due).weekday() for due in dates))
                or sum(receipt.units for receipt in plan.qualifying_receipts) != plan.on_order
                or sum(receipt.units for receipt in plan.later_receipts) != plan.inbound_after_protection
                or any(not plan.forecast_week <= receipt.due_week < plan.protection_end_exclusive
                       or (not calendar_receipts and receipt.due_week == plan.forecast_week)
                       for receipt in plan.qualifying_receipts)
                or any(receipt.due_week < plan.protection_end_exclusive for receipt in plan.later_receipts)
            ):
                raise ValueError("Snapshot receipt schedule disagrees with the dates or totals in the plan.")
        expected = assess_order(
            run_mode=plan.run_mode, review_week=plan.forecast_week, quantity=plan.order_quantity,
            inventory_source=plan.inventory_source, inventory_as_of=plan.inventory_as_of,
            receipt_source=plan.receipt_source, receipt_attested_as_of=plan.receipt_attested_as_of,
            verified_available_weeks=plan.verified_available_weeks, activity_review=plan.review_required,
            unreconciled_receipt_count=plan.unreconciled_receipt_count,
            activity_disposition=plan.activity_disposition.model_dump() if plan.activity_disposition else None,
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
    if summary.lead_weeks is not None:
        fields["protection_weeks"] = summary.lead_weeks + summary.review_weeks
    legacy = (
        summary.run_mode is None
        or "approval_expires_at" not in payload["summary"]
        or (summary.run_mode == "live" and (summary.approval_window() is None or summary.run_id is None))
    )
    products = [_validate_stored_plan(item, fields, legacy=legacy) for item in payload["skus"]]
    index = {product.sku: product for product in products}
    if len(index) != len(payload["skus"]):
        raise ValueError("Duplicate SKUs in snapshot.")
    return summary, index


def _snapshot_revision(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size


def _current_generation(build_root: Path) -> Path | None:
    current = build_root / "current"
    if not current.is_symlink():
        return None
    try:
        generation = current.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if generation.parent == build_root / ".runs" and generation.is_dir():
        return generation
    return None


def _write_approval_rows(stream, summary, products):
    writer = csv.writer(stream, lineterminator="\n")
    writer.writerow(APPROVAL_COLUMNS)
    writer.writerows(
        (
            product.sku, summary.forecast_week, product.order_ready_quantity,
            summary.approval_expires_at, summary.run_id,
            *(getattr(product, column) for column in RECEIPT_RISK_COLUMNS),
        )
        for product in products.values() if product.order_status == "ready_for_approval"
    )


def write_approval_export(
    snapshot_path: Path, stream: TextIO, *, active_output: Path | None = None, output: Path | None = None,
    item_master: Path | None = None,
) -> int | None:
    """Validate a live generation and optionally publish a buyer worksheet."""
    if item_master is not None and output is None:
        raise ValueError("Pass --output with a .csv or .md file for the buyer worksheet.")
    try:
        source = snapshot_path.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValueError(
            f"{snapshot_path}: Snapshot file missing. Run the live build first, then pass its snapshot.json "
            "with --snapshot and its output directory with --active-output."
        ) from exc
    if source.name != "snapshot.json" or source.parent.parent.name != ".runs":
        raise ValueError("Use the current build's snapshot.json. A standalone copy cannot be checked.")
    if active_output is None:
        raise ValueError(f"{snapshot_path}: Pass --active-output with the output directory used for the live run.")
    build_root = active_output.resolve()
    producer_lock = build_root / ".build.lock"

    revision = _snapshot_revision(source)
    summary, products = _read_snapshot(source)
    window = summary.approval_window()
    if window is None or summary.run_id is None:
        raise ValueError("An identified live approval snapshot is required. Rerun with current sales and stock.")
    if summary.unreconciled_receipt_count:
        raise ValueError("Reconcile positive receipts for unknown SKUs before exporting approvals.")

    if source.parent.name != f"run-{summary.run_id}":
        raise ValueError("Snapshot run ID disagrees with the published generation.")

    def verify_current():
        if not window.is_current():
            raise ValueError("A current live approval snapshot is required. Rerun with current sales and stock.")
        current = _current_generation(build_root)
        if current is None:
            raise ValueError(f"{active_output / 'current'}: Active batch unavailable. Check --active-output.")
        if current != source.parent or _snapshot_revision(source) != revision:
            raise ValueError(
                f"{snapshot_path}: The approval snapshot was superseded. "
                f"Export from {active_output / 'snapshot.json'}."
            )

    verify_current()
    if output is None:
        buffer = StringIO()
        _write_approval_rows(buffer, summary, products)
        with FileLock(producer_lock, timeout=240):
            verify_current()
            stream.write(buffer.getvalue())
        return

    destination = output.resolve()
    if destination in (source, producer_lock) or ".runs" in destination.parent.parts:
        raise ValueError("Choose an approval export path outside the batch generation.")
    encoding = "utf-8"
    note = None
    if item_master is not None:
        from .buyer_worksheet import batch_note_path, write_buyer_batch_note, write_buyer_worksheet
        from .handoff import handoff_format, replace_handoff_and_note

        master_path = item_master.resolve()
        if destination == master_path:
            raise ValueError("Choose a buyer worksheet output path separate from the item master.")
        format_name = handoff_format(output)
        if format_name == "csv":
            encoding = "utf-8-sig"
            note = batch_note_path(output)
            note_destination = note.resolve()
            if (note_destination in (destination, source, producer_lock, master_path)
                    or ".runs" in note_destination.parent.parts):
                raise ValueError("Choose an output whose batch note is separate from the inputs and batch generation.")
    count = None
    with TemporaryDirectory(prefix=".approval-", dir=output.parent) as stage:
        staged = Path(stage) / "approval.csv"
        staged.touch(mode=0o600)
        with staged.open("w", encoding=encoding, newline="") as temporary:
            if item_master is None:
                _write_approval_rows(temporary, summary, products)
            else:
                count = write_buyer_worksheet(temporary, format_name, summary, products, item_master)
            temporary.flush()
            os.fsync(temporary.fileno())
        if note is not None:
            staged_note = Path(stage) / "batch.txt"
            staged_note.touch(mode=0o600)
            with staged_note.open("w", encoding="utf-8", newline="\n") as temporary:
                write_buyer_batch_note(temporary, summary)
                temporary.flush()
                os.fsync(temporary.fileno())
        with FileLock(producer_lock, timeout=240):
            verify_current()
            if note is None:
                staged.replace(output)
            else:
                replace_handoff_and_note(staged, output, staged_note, note)
    return count


def create_app(snapshot_path: Path) -> FastAPI:
    """Create an application that can reload after a newly completed batch run."""
    app = FastAPI(
        title="Retail Forecast",
        description="Weekly SKU forecasts and periodic order proposals from an offline batch snapshot.",
        version=__version__,
    )

    @lru_cache(maxsize=1)
    def snapshot_for_revision(source, _revision):
        return _read_snapshot(source)

    def snapshot():
        try:
            source = snapshot_path.resolve(strict=True)
            return source, *snapshot_for_revision(source, _snapshot_revision(source))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            raise HTTPException(503, "Forecast snapshot unavailable. Run a complete batch build.") from exc

    @app.get("/healthz")
    def health():
        _, summary, products = snapshot()
        return {"status": "ready", "forecast_week": summary.forecast_week, "sku_count": len(products),
                "run_id": summary.run_id}

    @app.get("/v1/skus", response_model=List[Product])
    def list_skus():
        _, _, products = snapshot()
        return list(products.values())

    @app.get("/v1/skus/{sku}", response_model=Plan)
    def get_sku(
        sku: str,
        on_hand: Optional[int] = Query(None, ge=0, le=MAX_ON_HAND_UNITS, description="Usable units at the forecast Monday review."),
        on_order: Optional[int] = Query(None, ge=0, le=MAX_INBOUND_UNITS, description="Units due after review and before the exclusive protection cutoff."),
    ):
        source, summary, products = snapshot()
        product = products.get(sku.strip().upper())
        if product is None:
            raise HTTPException(404, "SKU is outside the modeled cohort.")
        if (on_hand is None) != (on_order is None):
            raise HTTPException(422, "Supply both on_hand and on_order together.")
        result = product.model_dump()
        window = summary.approval_window()
        if window is not None and not window.is_current():
            result.update(held_order(*product.hold_reasons, "stale_snapshot"))
        elif summary.run_id is not None:
            generation = source.parent
            if (
                source.name != "snapshot.json"
                or generation.name != f"run-{summary.run_id}"
                or generation.parent.name != ".runs"
            ):
                result.update(held_order(*product.hold_reasons, "unverified_snapshot"))
            elif _current_generation(generation.parent.parent) != generation:
                result.update(held_order(*product.hold_reasons, "superseded_snapshot"))
        if on_hand is not None and on_order is not None:
            result.pop("first_shortage_date", None)
            raw_quantity = order_quantity(product.target_stock, on_hand, on_order)
            if product.raw_order_quantity is not None:
                result["raw_order_quantity"] = raw_quantity
            result.update(
                on_hand=on_hand,
                on_order=on_order,
                order_quantity=apply_order_constraints(raw_quantity, product.pack_size or 1, product.minimum_order_quantity or 0),
                inventory_source="scenario",
                receipt_source="scenario",
                receipt_attested_as_of=None,
                inventory_as_of=product.forecast_week,
                inbound_after_protection=None,
                qualifying_receipts=[],
                later_receipts=[],
                pre_arrival_shortage_weeks=[],
                short_before_new_order_units=None,
                **held_order(*result["hold_reasons"], "what_if"),
            )
        return result

    return app
