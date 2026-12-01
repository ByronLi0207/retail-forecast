"""Check the public-data handover and serve its results through the API in process."""

import argparse
import csv
from datetime import date
import json
import math
from pathlib import Path
import re

from fastapi.testclient import TestClient
import pandas as pd
from pypdf import PdfReader

from retail_forecast.api import create_app
from retail_forecast.approval import APPROVAL_COLUMNS, approval_window, business_zone


INTEGER_COLUMNS = {
    "n", "n_mase", "n_intervals", "units", "observed_units", "lost_units", "sku_weeks", "stockout_sku_weeks",
    "holding_unit_weeks", "ordered_units", "ending_on_hand_units", "ending_on_order_units",
}
LABEL_COLUMNS = {"model", "segment", "policy", "pareto"}
EXCLUSION_REASONS = {"insufficient_positive_history", "late_first_sale", "segment_cap", "confirmed_unavailability"}
HOLD_REASONS = {
    "assumed_stock", "activity_review", "thin_calibration", "unverified_receipts",
    "stale_snapshot", "what_if", "unverified_snapshot", "unverified_availability", "unreconciled_receipts",
}
MAX_ON_HAND = 999_999_999
MAX_ON_ORDER = 3_999_999_996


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


def check_readme_headlines(readme, data, calendar):
    """Check the labeled public benchmark headline figures and five replay rows."""
    _, heading, content = readme.partition("## Results from the public data run\n")
    if not heading:
        raise AssertionError("README is missing its public benchmark results section")
    results = content.split("\n## ", 1)[0]
    summary = data["summary"]
    metrics = {(row["model"], row["segment"]): row for row in data["metrics"]}
    selected = metrics[summary["model"], "all"]
    trailing = metrics["trailing_mean", "all"]
    intermittent = metrics[summary["model"], "intermittent"]
    intermittent_baseline = metrics["trailing_mean", "intermittent"]
    high_volume = metrics[summary["model"], "high_volume"]
    policies = {(row["policy"], row["quantile"]): row for row in data["policies"]}
    unbuffered = policies["baseline", None]
    forecast = policies["forecast", 0.85]
    buffered = policies["buffered_baseline", 0.85]
    protection = next(
        row for row in data["calibration"]["protection_quantile_metrics"]
        if row["segment"] == "all" and row["quantile"] == 0.85
    )
    savings = unbuffered["total_cost"] - forecast["total_cost"]
    delta = forecast["total_cost"] - buffered["total_cost"]
    direction = "more" if delta >= 0 else "less"

    expected = {
        "cohort size": f"**{summary['training_skus']:,} of {summary['clean_skus']:,} cleaned SKUs**",
        "selected WAPE": f"**{selected['wape']:.1%} WAPE**",
        "trailing mean WAPE": f"**{trailing['wape']:.1%}**",
        "selected MASE": f"**{selected['mase']:.2f} MASE**",
        "weekly coverage": f"**{selected['coverage']:.1%}** of the {selected['n_intervals']:,} forecasts",
        "matched Q85 cost difference": f"**GBP {abs(delta):,.0f} {direction}**",
        "unbuffered Q85 cost comparison": f"**GBP {savings:,.0f} ({savings / unbuffered['total_cost']:.1%})**",
        "Q85 protection coverage": f"**{protection['coverage']:.1%}** of {protection['n']:,} settled",
        "high-volume WAPE weight": f"**{high_volume['observed_units'] / selected['observed_units']:.1%}** of the {selected['observed_units']:,.0f} units",
        "selected intermittent accuracy": f"**{intermittent['wape']:.1%} WAPE and {intermittent['mase']:.3f} MASE**",
        "baseline intermittent accuracy": f"**{intermittent_baseline['wape']:.1%} WAPE and {intermittent_baseline['mase']:.3f} MASE**",
    }
    for index, block in enumerate(calendar["blocks"], start=1):
        combined = next(row for row in block["paired_point_metrics"] if row["segment"] == "all")
        expected[f"calendar block {index} WAPE"] = (
            f"**{combined['forecast_wape']:.1%} versus {combined['trailing_mean_wape']:.1%}**"
        )
    for label, value in expected.items():
        if value not in results:
            raise AssertionError(f"README headline drift: {label}")

    table = {}
    for line in results.splitlines():
        if line.startswith("|") and line.endswith("|"):
            label, *cells = (cell.strip() for cell in line[1:-1].split("|"))
            table[label] = cells
    for label, row in (
        ("Four-week mean, unbuffered", unbuffered),
        ("Four-week mean, buffered Q85", buffered),
        ("Forecast Q85 (default)", forecast),
        ("Four-week mean, buffered Q90", policies["buffered_baseline", 0.90]),
        ("Forecast Q90", policies["forecast", 0.90]),
    ):
        expected_cells = [
            f"{row['lost_unit_rate']:.1%}", f"{row['stockout_rate']:.1%}",
            f"GBP {row['holding_cost']:,.0f}", f"GBP {row['total_cost']:,.0f}",
        ]
        if table.get(label) != expected_cells:
            raise AssertionError(f"README replay table drift: {label}")
    for label, segment in (("High volume", "high_volume"), ("Long tail", "long_tail"), ("Intermittent", "intermittent")):
        row = metrics[summary["model"], segment]
        expected_cells = [
            f"{row['observed_units']:,.0f}", f"{row['n_intervals']:,}", f"{row['wape']:.1%}", f"{row['mase']:.2f}",
            f"{row['coverage']:.1%}", f"{row['above_upper']:.1%}", f"{row['mean_width']:,.0f} units",
        ]
        if table.get(label) != expected_cells:
            raise AssertionError(f"README segment table drift: {label}")


def compare_release(directory, data, release, calendar_blocks=None):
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
    calendar_file = "calendar-block-validation.json"
    calendar = read_json(handover / calendar_file)
    if calendar_blocks is not None:
        compare_payloads(read_json(calendar_blocks), calendar, calendar_file)
    check_readme_headlines((release / "README.md").read_text(encoding="utf-8"), data, calendar)
    print("Regenerated metrics, policy frontier, audit JSON, report text and dashboard data match the release.")
    if calendar_blocks is not None:
        print("Regenerated earlier calendar blocks match the release.")
    print("README headline figures and replay table match the benchmark artifacts.")


def approval_rows(snapshot):
    ready_rows = []
    scenario_rows = []
    summary = snapshot["summary"]
    mode = summary["run_mode"]
    assert mode in {"historical", "live"}
    assert bool(re.fullmatch(r"[0-9a-f]{32}", summary["run_id"] or "")) == (mode == "live")
    for item in snapshot["skus"]:
        reasons = item["hold_reasons"]
        ready = item["order_ready_quantity"]
        scenario = item["scenario_quantity"]
        status = item["order_status"]
        indicative = item["order_quantity"]
        assert isinstance(reasons, list) and set(reasons) <= HOLD_REASONS and len(reasons) == len(set(reasons))
        assert ("assumed_stock" in reasons) == (item["inventory_source"] == "assumed")
        disposition = item["activity_disposition"]
        if disposition is not None:
            assert mode == "live" and item["review_required"]
            assert disposition["as_of"] == summary["forecast_week"]
            assert disposition["decision"] in {"confirm_active", "keep_on_hold"} and disposition["reason"].strip()
        confirmed = disposition is not None and disposition["decision"] == "confirm_active"
        assert ("activity_review" in reasons) == (item["review_required"] and not confirmed)
        assert item["receipt_source"] in {"provided", "confirmed_zero", "unverified"}
        assert ("unverified_receipts" in reasons) == (item["receipt_source"] == "unverified")
        if item["receipt_source"] != "unverified":
            assert item["receipt_attested_as_of"] == summary["forecast_week"]
        evidence_required = mode == "live" and item["verified_available_weeks"] != summary["availability_window_weeks"]
        assert ("unverified_availability" in reasons) == evidence_required
        assert ("unreconciled_receipts" in reasons) == (mode == "live" and summary["unreconciled_receipt_count"] > 0)
        settled = item["protection_calibration_n"]
        rank = math.ceil((settled + 1) * summary["service_quantile"])
        enough = item["protection_calibration_weeks"] >= summary["minimum_protection_origins"] and rank <= settled
        assert ("thin_calibration" in reasons) == (not enough)
        if reasons:
            assert status == "hold" and ready is None and scenario is None
            continue
        assert item["inventory_source"] == "provided" and item["inventory_as_of"] == summary["forecast_week"]
        assert item["receipt_source"] != "unverified"
        if indicative == 0:
            assert status == "no_order" and ready is None and scenario is None
            continue
        assert indicative > 0
        record = {"sku": item["sku"], "review_week": summary["forecast_week"]}
        if mode == "historical":
            assert status == "scenario_ready" and ready is None and scenario == indicative
            scenario_rows.append({**record, "scenario_quantity": scenario})
        else:
            assert status == "ready_for_approval" and ready == indicative and scenario is None
            ready_rows.append({
                **record, "order_ready_quantity": ready, "approval_expires_at": summary["approval_expires_at"],
                "run_id": summary["run_id"],
            })
    return sorted(ready_rows, key=lambda row: row["sku"]), sorted(scenario_rows, key=lambda row: row["sku"])


def main(directory: Path) -> dict:
    snapshot_path = directory / "snapshot.json"
    snapshot = read_json(snapshot_path)
    summary = snapshot["summary"]
    audit = read_json(directory / "run_audit.json")
    panel = pd.read_parquet(directory / "weekly_sales.parquet")
    backtest = pd.read_parquet(directory / "backtest.parquet")
    plan = pd.read_csv(directory / "purchase_plan.csv", dtype={"sku": "string"}, keep_default_na=False)
    exclusions = pd.read_csv(directory / "cohort_exclusions.csv", dtype={"sku": "string"}, keep_default_na=False)
    stock_exclusions = pd.read_csv(directory / "stock_exclusions.csv", dtype={"sku": "string"}, keep_default_na=False)
    ready = pd.read_csv(directory / "order_ready.csv", dtype={"sku": "string"}, keep_default_na=False)
    scenarios = pd.read_csv(directory / "scenario_queue.csv", dtype={"sku": "string"}, keep_default_na=False)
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
    assert list(stock_exclusions.columns) == ["sku", "source", "week", "reason", "units"]
    assert len(stock_exclusions) == audit["stock_inputs"]["unmatched_rows"] == summary["unmatched_stock_rows"]
    assert stock_exclusions["source"].isin({"inventory", "inbound"}).all()
    unresolved = stock_exclusions.loc[
        stock_exclusions["source"].eq("inbound") & stock_exclusions["reason"].eq("not_in_sales"), "units"
    ].astype(int)
    assert (unresolved > 0).sum() == audit["stock_inputs"]["unreconciled_receipt_count"] == summary["unreconciled_receipt_count"]
    assert unresolved.sum() == audit["stock_inputs"]["unreconciled_receipt_units"]
    assert sum(item["review_required"] for item in snapshot["skus"]) == summary["review_skus"]
    assert audit["forecast"]["selection"]["end"] < summary["test_start"]
    assert not panel[["sku", "week"]].duplicated().any()
    assert len(forecasts) == 4 * len(plan)
    assert len(backtest) == 4 * int(metrics.loc[metrics["segment"].eq("all"), "n"].iloc[0])
    model_units = backtest.groupby("model", observed=True)["actual"].sum()
    segment_units = backtest.groupby(["model", "segment"], observed=True)["actual"].sum()
    for row in metrics.itertuples(index=False):
        expected = model_units[row.model] if row.segment == "all" else segment_units[row.model, row.segment]
        assert row.observed_units == expected
    assert policies.groupby("policy").size().to_dict() == {"baseline": 1, "forecast": 6, "buffered_baseline": 6}
    assert policies["units"].nunique() == 1
    assert (plan["order_quantity"] == (plan["target_stock"] - plan["on_hand"] - plan["on_order"]).clip(lower=0)).all()
    assert list(ready.columns) == list(APPROVAL_COLUMNS)
    assert list(scenarios.columns) == ["sku", "review_week", "scenario_quantity"]
    assert audit["order_review"]["run_mode"] == summary["run_mode"]
    for key in ("business_timezone", "approval_starts_at", "approval_expires_at", "availability_window_weeks",
                "run_id", "pre_arrival_risk_skus"):
        assert audit["order_review"][key] == summary[key]
    expire_live = False
    if summary["run_mode"] == "live":
        window = approval_window(date.fromisoformat(summary["forecast_week"]), business_zone(summary["business_timezone"]))
        assert window.fields() == {key: summary[key] for key in ("approval_starts_at", "approval_expires_at")}
        assert all(audit["replenishment"][key] == value for key, value in audit["order_review"]["buyer_settings"].items())
        expire_live = not window.is_current()
    else:
        assert summary["approval_expires_at"] is None
    assert len(ready) == audit["order_review"]["rows_ready_for_approval"]
    assert len(scenarios) == audit["order_review"]["scenario_queue_rows"]
    assert ({row["sku"]: row["order_status"] for row in snapshot["skus"]} == plan.set_index("sku")["order_status"].to_dict())
    assert sum(row["order_status"] == "hold" for row in snapshot["skus"]) == summary["held_skus"]
    assert sum(bool(row["pre_arrival_shortage_weeks"]) for row in snapshot["skus"]) == summary["pre_arrival_risk_skus"]
    dispositions = [
        {"sku": row["sku"], **row["activity_disposition"]}
        for row in snapshot["skus"] if row["activity_disposition"] is not None
    ]
    saved_dispositions = audit["order_review"]["activity_dispositions"]
    assert sorted(dispositions, key=lambda item: item["sku"]) == sorted(saved_dispositions, key=lambda item: item["sku"])
    purchase_details = plan.set_index("sku")
    review_week = summary["forecast_week"]
    cutoff = summary["protection_end_exclusive"]
    for item in snapshot["skus"]:
        eligible = item["qualifying_receipts"]
        later = item["later_receipts"]
        assert sum(row["units"] for row in eligible) == item["on_order"]
        assert sum(row["units"] for row in later) == item["inbound_after_protection"]
        assert all(review_week < row["due_week"] < cutoff and row["units"] > 0 for row in eligible)
        assert all(row["due_week"] >= cutoff and row["units"] > 0 for row in later)
        last_arrival = max((row["due_week"] for row in eligible + later), default=review_week)
        assert all(review_week <= week < min(cutoff, last_arrival) for week in item["pre_arrival_shortage_weeks"])
        for field in ("qualifying_receipts", "later_receipts", "pre_arrival_shortage_weeks", "activity_disposition"):
            assert json.loads(purchase_details.at[item["sku"], field]) == item[field]
    expected_ready, expected_scenarios = approval_rows(snapshot)
    compare_payloads(ready.sort_values("sku").to_dict(orient="records"), expected_ready, "order_ready.csv")
    compare_payloads(scenarios.sort_values("sku").to_dict(orient="records"), expected_scenarios, "scenario_queue.csv")
    embedded = dashboard_data(html)
    compare_payloads(embedded, snapshot, "generated dashboard/snapshot")

    with TestClient(create_app(snapshot_path)) as client:
        sku = next(
            (item for item in snapshot["skus"] if item["order_status"] in {"scenario_ready", "ready_for_approval"}),
            snapshot["skus"][0],
        )
        response = client.get("/healthz")
        assert response.status_code == 200 and response.json()["sku_count"] == len(plan)
        url = f"/v1/skus/{sku['sku']}"
        response = client.get(url)
        assert response.status_code == 200
        saved = response.json()
        if expire_live:
            sku = {**sku, "order_status": "hold", "hold_reasons": [*sku["hold_reasons"], "stale_snapshot"],
                   "order_ready_quantity": None, "scenario_quantity": None}
        for field in ("order_quantity", "order_status", "hold_reasons", "order_ready_quantity", "scenario_quantity",
                      "verified_available_weeks", "qualifying_receipts", "later_receipts", "pre_arrival_shortage_weeks",
                      "activity_disposition"):
            compare_payloads(saved[field], sku[field], f"SKU API {field}")
        assert saved["approval_expires_at"] == summary["approval_expires_at"]
        assert saved["run_id"] == summary["run_id"]
        assert saved["saved_inventory_source"] == saved["inventory_source"] == sku["inventory_source"]
        assert saved["saved_inventory_as_of"] == saved["inventory_as_of"] == sku["inventory_as_of"]
        assert saved["saved_receipt_source"] == saved["receipt_source"] == sku["receipt_source"]
        assert saved["saved_receipt_attested_as_of"] == saved["receipt_attested_as_of"] == sku["receipt_attested_as_of"]
        updated = client.get(url, params={"on_hand": MAX_ON_HAND, "on_order": MAX_ON_ORDER})
        assert updated.status_code == 200
        override = updated.json()
        assert override["order_quantity"] == max(0, sku["target_stock"] - MAX_ON_HAND - MAX_ON_ORDER)
        assert override["order_status"] == "hold" and "what_if" in override["hold_reasons"]
        assert override["order_ready_quantity"] is None and override["scenario_quantity"] is None
        assert override["inventory_source"] == override["receipt_source"] == "scenario"
        assert override["receipt_attested_as_of"] is None
        assert override["qualifying_receipts"] == override["later_receipts"] == override["pre_arrival_shortage_weeks"] == []
        for field in ("saved_inventory_source", "saved_inventory_as_of", "saved_receipt_source", "saved_receipt_attested_as_of"):
            assert override[field] == saved[field]
        restored = client.get(url)
        assert restored.status_code == 200
        compare_payloads(restored.json(), saved, "SKU API saved snapshot after override")
        assert client.get(url, params={"on_hand": MAX_ON_HAND + 1, "on_order": 0}).status_code == 422
        assert client.get(url, params={"on_hand": 0, "on_order": MAX_ON_ORDER + 1}).status_code == 422
    print(
        f"Verified {len(plan)} SKU plans, {len(exclusions)} cohort exclusions, {len(backtest)} backtest rows, "
        f"{len(ready)} order-ready rows, {len(scenarios)} scenario rows, {len(policies)} policies, "
        "2 PDF pages and 6 API calls."
    )
    return embedded


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--compare-release", action="store_true", help="Compare results to the checked-in default release.")
    parser.add_argument("--calendar-blocks", type=Path, help="Compare a regenerated calendar-block JSON in release mode.")
    args = parser.parse_args()
    if args.calendar_blocks and not args.compare_release:
        parser.error("--calendar-blocks requires --compare-release")
    current = args.directory / "current"
    directory = current.resolve(strict=True) if current.is_symlink() else args.directory
    data = main(directory)
    if args.compare_release:
        compare_release(directory, data, Path(__file__).resolve().parents[1], args.calendar_blocks)
