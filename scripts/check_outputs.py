"""Check the public-data handover and serve its results through the API in process."""

import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pandas as pd
from pypdf import PdfReader

from retail_forecast.api import create_app


def main(directory: Path) -> None:
    snapshot_path = directory / "snapshot.json"
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    summary = snapshot["summary"]
    audit = json.loads((directory / "run_audit.json").read_text(encoding="utf-8"))
    panel = pd.read_parquet(directory / "weekly_sales.parquet")
    backtest = pd.read_parquet(directory / "backtest.parquet")
    plan = pd.read_csv(directory / "purchase_plan.csv")
    forecasts = pd.read_csv(directory / "forecasts.csv")
    metrics = pd.read_csv(directory / "metrics.csv")
    policies = pd.read_csv(directory / "policy_frontier.csv")
    pdf = PdfReader(str(directory / "executive-summary.pdf"))
    html = (directory / "index.html").read_text(encoding="utf-8")

    assert len(pdf.pages) == 2
    assert "Replenishment results" in pdf.pages[0].extract_text()
    assert "Forecast reliability" in pdf.pages[1].extract_text()
    assert "<html lang=\"en\">" in html and "Retail replenishment" in html
    assert audit["preparation"]["modeled_skus"] == len(plan) == summary["training_skus"]
    assert audit["forecast"]["selection"]["end"] < summary["test_start"]
    assert not panel[["sku", "week"]].duplicated().any()
    assert len(forecasts) == 3 * len(plan)
    assert len(backtest) == 3 * int(metrics.loc[metrics["segment"].eq("all"), "n"].iloc[0])
    assert len(policies) == 7 and policies["units"].nunique() == 1
    assert (plan["order_quantity"] == (plan["target_stock"] - plan["on_hand"] - plan["on_order"]).clip(lower=0)).all()

    with TestClient(create_app(snapshot_path)) as client:
        sku = snapshot["skus"][0]
        response = client.get("/healthz")
        assert response.status_code == 200 and response.json()["sku_count"] == len(plan)
        response = client.get(f"/v1/skus/{sku['sku']}")
        assert response.status_code == 200 and response.json()["order_quantity"] == sku["order_quantity"]
        updated = client.get(f"/v1/skus/{sku['sku']}", params={"on_hand": sku["target_stock"], "on_order": 1})
        assert updated.status_code == 200 and updated.json()["order_quantity"] == 0
    print(f"Verified {len(plan)} SKU plans, {len(backtest)} backtest rows, {len(policies)} policies, 2 PDF pages and 3 API calls.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python scripts/check_outputs.py BUILD_DIRECTORY")
    main(Path(sys.argv[1]))
