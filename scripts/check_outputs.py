"""Check the public-data handover and serve its results through the API in process."""

import argparse
import csv
import json
import math
from pathlib import Path
import re

from fastapi.testclient import TestClient
import pandas as pd
from pypdf import PdfReader

from retail_forecast.api import create_app


INTEGER_COLUMNS = {
    "n", "n_mase", "n_intervals", "units", "lost_units", "sku_weeks", "stockout_sku_weeks",
    "holding_unit_weeks", "ordered_units", "ending_on_hand_units", "ending_on_order_units",
}
LABEL_COLUMNS = {"model", "segment", "policy", "pareto"}


def compare_payloads(actual, expected, path="artifact"):
    """Check exact structure and discrete fields, allowing numeric export roundoff."""
    if type(actual) is not type(expected):
        raise AssertionError(f"Release drift at {path}: value type changed")
    if isinstance(actual, dict):
        if actual.keys() != expected.keys():
            raise AssertionError(f"Release drift at {path}: fields changed")
        for key in sorted(actual):
            compare_payloads(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(actual, list):
        if len(actual) != len(expected):
            raise AssertionError(f"Release drift at {path}: record count changed")
        for index, (item, reference) in enumerate(zip(actual, expected)):
            compare_payloads(item, reference, f"{path}[{index}]")
    elif isinstance(actual, float):
        if not math.isclose(actual, expected, rel_tol=1e-8, abs_tol=1e-9):
            raise AssertionError(f"Release drift at {path}: numeric value changed beyond roundoff")
    elif actual != expected:
        raise AssertionError(f"Release drift at {path}: value changed")


def dashboard_data(html):
    matches = re.findall(r'<script\b[^>]*\bid="run-data"[^>]*>(.*?)</script>', html, flags=re.DOTALL)
    if len(matches) != 1:
        raise AssertionError("Dashboard must contain exactly one run-data payload")
    return json.loads(matches[0])


def csv_payload(path):
    def parse(column, value):
        if column in LABEL_COLUMNS or value == "":
            return value
        return (int if column in INTEGER_COLUMNS else float)(value)

    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        rows = [{key: parse(key, value) for key, value in row.items()} for row in reader]
        return {"columns": reader.fieldnames, "rows": rows}


def compare_release(directory, data, release):
    for generated, committed in (
        ("metrics.csv", "forecast-metrics.csv"), ("policy_frontier.csv", "policy-frontier.csv")
    ):
        compare_payloads(csv_payload(directory / generated), csv_payload(release / "deliverables" / committed), committed)
    published = dashboard_data((release / "docs/index.html").read_text(encoding="utf-8"))
    compare_payloads(data, published, "docs/index.html")
    print("Regenerated forecast metrics, policy frontier and embedded dashboard data match the release.")


def main(directory: Path) -> dict:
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
    assert len(forecasts) == 4 * len(plan)
    assert len(backtest) == 4 * int(metrics.loc[metrics["segment"].eq("all"), "n"].iloc[0])
    assert policies.groupby("policy").size().to_dict() == {"baseline": 1, "forecast": 6, "buffered_baseline": 6}
    assert policies["units"].nunique() == 1
    assert (plan["order_quantity"] == (plan["target_stock"] - plan["on_hand"] - plan["on_order"]).clip(lower=0)).all()
    embedded = dashboard_data(html)
    compare_payloads(embedded, snapshot, "generated dashboard/snapshot")

    with TestClient(create_app(snapshot_path)) as client:
        sku = snapshot["skus"][0]
        response = client.get("/healthz")
        assert response.status_code == 200 and response.json()["sku_count"] == len(plan)
        response = client.get(f"/v1/skus/{sku['sku']}")
        assert response.status_code == 200 and response.json()["order_quantity"] == sku["order_quantity"]
        updated = client.get(f"/v1/skus/{sku['sku']}", params={"on_hand": sku["target_stock"], "on_order": 1})
        assert updated.status_code == 200 and updated.json()["order_quantity"] == 0
    print(f"Verified {len(plan)} SKU plans, {len(backtest)} backtest rows, {len(policies)} policies, 2 PDF pages and 3 API calls.")
    return embedded


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--compare-release", action="store_true", help="Compare results to the checked-in default release.")
    args = parser.parse_args()
    current = args.directory / "current"
    directory = current.resolve(strict=True) if current.is_symlink() else args.directory
    data = main(directory)
    if args.compare_release:
        compare_release(directory, data, Path(__file__).resolve().parents[1])
