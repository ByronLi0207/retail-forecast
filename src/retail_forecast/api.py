"""Read-only FastAPI service over a complete, atomically replaced forecast snapshot."""

from functools import lru_cache
import json
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

from . import __version__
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
    service_quantile: float
    reorder_point: int
    target_stock: int
    on_hand: int
    on_order: int
    order_quantity: int
    inventory_source: str
    planning_policy: str = "forecast"
    inventory_as_of: Optional[str] = None
    inbound_after_protection: Optional[int] = 0
    last_sale_week: Optional[str] = None
    zero_sales_weeks: Optional[int] = None
    review_required: Optional[bool] = None
    review_reason: Optional[str] = None


def create_app(snapshot_path: Path) -> FastAPI:
    """Create an application that can reload after a newly completed batch run."""
    app = FastAPI(
        title="Retail Forecast",
        description="Weekly SKU forecasts and periodic order proposals from an offline batch snapshot.",
        version=__version__,
    )

    @lru_cache(maxsize=1)
    def snapshot_for_revision(_revision):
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
        fields["protection_weeks"] = summary.lead_weeks + summary.review_weeks
        products = [Plan.model_validate({**item, **fields}) for item in payload["skus"]]
        index = {product.sku: product for product in products}
        if len(index) != len(payload["skus"]):
            raise ValueError("Duplicate SKUs in snapshot.")
        return summary, index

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
        on_hand: Optional[int] = Query(None, ge=0, le=999_999_999, description="Usable units at the forecast Monday review."),
        on_order: Optional[int] = Query(None, ge=0, le=999_999_999, description="Units due after the review and within protection."),
    ):
        _, products = snapshot()
        product = products.get(sku.strip().upper())
        if product is None:
            raise HTTPException(404, "SKU is outside the modeled cohort.")
        if (on_hand is None) != (on_order is None):
            raise HTTPException(422, "Supply both on_hand and on_order together.")
        result = product.model_dump()
        if on_hand is not None and on_order is not None:
            result.update(
                on_hand=on_hand,
                on_order=on_order,
                order_quantity=order_quantity(product.target_stock, on_hand, on_order),
                inventory_source="provided",
                inventory_as_of=product.forecast_week,
                inbound_after_protection=None,
            )
        return result

    return app
