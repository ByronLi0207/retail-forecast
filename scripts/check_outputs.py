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
EXCLUSION_REASONS = {"insufficient_positive_history", "late_first_sale", "segment_cap", "confirmed_unavailability"}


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


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def pdf_payload(path):
    return [" ".join((page.extract_text() or "").split()) for page in PdfReader(str(path)).pages]


def compare_release(directory, data, release):
    handover = release / "deliverables"
    for generated, committed in (
        ("metrics.csv", "forecast-metrics.csv"), ("policy_frontier.csv", "policy-frontier.csv")
    ):
        compare_payloads(csv_payload(directory / generated), csv_payload(handover / committed), committed)
    audit = "run-audit.json"
    compare_payloads(read_json(directory / "run_audit.json"), read_json(handover / audit), audit)
    report = "executive-summary.pdf"
    compare_payloads(pdf_payload(directory / report), pdf_payload(handover / report), report)
    published = dashboard_data((release / "docs/index.html").read_text(encoding="utf-8"))
    compare_payloads(data, published, "docs/index.html")
    print("Regenerated metrics, policy frontier, audit JSON, report text and dashboard data match the release.")


def main(directory: Path) -> dict:
    snapshot_path = directory / "snapshot.json"
    snapshot = read_json(snapshot_path)
    summary = snapshot["summary"]
    audit = read_json(directory / "run_audit.json")
    panel = pd.read_parquet(directory / "weekly_sales.parquet")
    backtest = pd.read_parquet(directory / "backtest.parquet")
    plan = pd.read_csv(directory / "purchase_plan.csv", dtype={"sku": "string"}, keep_default_na=False)
    exclusions = pd.read_csv(directory / "cohort_exclusions.csv", dtype={"sku": "string"}, keep_default_na=False)
    forecasts = pd.read_csv(directory / "forecasts.csv")
    metrics = pd.read_csv(directory / "metrics.csv")
    policies = pd.read_csv(directory / "policy_frontier.csv")
    report_pages = pdf_payload(directory / "executive-summary.pdf")
    html = (directory / "index.html").read_text(encoding="utf-8")

    assert len(report_pages) == 2
    assert "Replenishment results" in report_pages[0]
    assert "Forecast reliability" in report_pages[1]
    assert "<html lang=\"en\">" in html and "Retail replenishment" in html
    preparation = audit["preparation"]
    assert preparation["modeled_skus"] == len(plan) == summary["training_skus"]
    assert set(exclusions.columns) == {"sku", "reason", "training_sale_weeks", "segment"}
    assert preparation["excluded_skus"] == len(exclusions)
    assert len(plan) + len(exclusions) == preparation["clean_merchandise_skus"] == summary["clean_skus"]
    assert plan["sku"].is_unique and exclusions["sku"].is_unique
    assert set(plan["sku"]).isdisjoint(exclusions["sku"])
    assert exclusions["reason"].isin(EXCLUSION_REASONS).all()
    assert sum(item["review_required"] for item in snapshot["skus"]) == summary["review_skus"]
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
    print(
        f"Verified {len(plan)} SKU plans, {len(exclusions)} cohort exclusions, {len(backtest)} backtest rows, "
        f"{len(policies)} policies, 2 PDF pages and 3 API calls."
    )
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
