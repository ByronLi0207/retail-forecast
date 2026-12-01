from pathlib import Path
from datetime import date
import csv
import hashlib
import json

from fastapi.testclient import TestClient
import pytest

from retail_forecast.api import create_app
from retail_forecast.pipeline import RunSettings, run_pipeline


def test_weekly_csv_replays_and_publishes_without_public_archive(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    inactive = tmp_path / "weekly.csv"
    rows = example.read_text().splitlines()
    with inactive.open("w") as output:
        output.write(rows[0] + "\n")
        for row in rows[1:]:
            sku, week, units = row.split(",")
            if sku == "PANTRY-LG" and week >= "2024-11-04":
                units = "0"
            output.write(f"{sku},{week},{units}\n")

    def forbid_download(_):
        raise AssertionError("Custom sales must be processed offline")

    monkeypatch.setattr("retail_forecast.pipeline.get_archive", forbid_download)
    inventory = tmp_path / "inventory.csv"
    inventory.write_text("sku,as_of,on_hand\npantry-lg,2024-12-30,12\n")
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\npantry-lg,2025-01-06,5\npantry-lg,2025-01-13,90\n")
    output = tmp_path / "build"
    payload = run_pipeline(
        output, tmp_path / "cache", RunSettings(planning_policy="buffered_baseline"),
        weekly_sales_path=inactive, inventory_path=inventory, inbound_path=inbound,
    )
    assert len(payload["skus"]) == 4
    assert payload["summary"]["forecast_week"] == "2024-12-30"
    assert payload["summary"]["dataset_url"] is None
    sku = next(row for row in payload["skus"] if row["sku"] == "PANTRY-LG")
    assert sku["inventory_source"] == "provided"
    assert sku["inventory_as_of"] == "2024-12-30"
    assert sku["inbound_after_protection"] == 90
    assert sku["on_order"] == 5
    assert sku["model"] == payload["summary"]["planning_model"] == "trailing_mean"
    assert sku["order_quantity"] == max(0, sku["target_stock"] - 17)
    assert sku["zero_sales_weeks"] == 8 and sku["last_sale_week"] == "2024-10-28"
    assert sku["review_required"] is True and payload["summary"]["review_skus"] == 1
    assert sku["order_status"] == "hold" and sku["hold_reasons"] == ["activity_review"]
    assert sku["order_ready_quantity"] is None
    assert payload["summary"]["protection_end_exclusive"] == "2025-01-13"
    with TestClient(create_app(output / "snapshot.json")) as client:
        response = client.get("/v1/skus/PANTRY-LG", params={"on_hand": 0, "on_order": 1})
        assert response.status_code == 200
        plan = response.json()
        assert plan["review_required"] and plan["last_sale_week"] == "2024-10-28"
        assert plan["planning_policy"] == "buffered_baseline"
        assert plan["inventory_as_of"] == "2024-12-30" and plan["inbound_after_protection"] is None
        assert plan["protection_end_exclusive"] == "2025-01-13"
        assert plan["order_status"] == "hold" and "what_if" in plan["hold_reasons"]
        assert plan["order_ready_quantity"] is None
    assert (output / "index.html").resolve().parent == (output / "current").resolve()
    assert (output / "order_ready.csv").read_text().splitlines() == ["sku,review_week,order_ready_quantity"]
    input_hashes = json.loads((output / "run_audit.json").read_text())["pilot_input_sha256"]
    assert input_hashes["sales"] == hashlib.sha256(inactive.read_bytes()).hexdigest()
    assert input_hashes["inventory"] == hashlib.sha256(inventory.read_bytes()).hexdigest()
    assert input_hashes["inbound"] == hashlib.sha256(inbound.read_bytes()).hexdigest()


def test_settings_rejected_before_public_download(tmp_path, monkeypatch):
    def forbid_download(_):
        pytest.fail("An invalid run must not attempt a download")

    monkeypatch.setattr("retail_forecast.pipeline.get_archive", forbid_download)
    for settings, message in [
        (RunSettings(test_weeks=3), "four"),
        (RunSettings(calibration_weeks=4, lead_weeks=4), "protection"),
    ]:
        with pytest.raises(ValueError, match=message):
            run_pipeline(tmp_path / "build", tmp_path / "cache", settings)


def test_wrong_inventory_date_and_pre_review_arrivals_are_rejected(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    stock = tmp_path / "stock.csv"
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-23,12\n")
    with pytest.raises(ValueError, match="2024-12-30"):
        run_pipeline(tmp_path / "build", tmp_path / "cache", weekly_sales_path=example, inventory_path=stock)
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,12\n")
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\nPANTRY-LG,2024-12-30,5\n")
    with pytest.raises(ValueError, match="after the forecast review"):
        run_pipeline(
            tmp_path / "build", tmp_path / "cache",
            weekly_sales_path=example, inventory_path=stock, inbound_path=inbound,
        )


def test_positive_approval_queue_excludes_assumed_and_unmatched_rows(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    stock = tmp_path / "stock.csv"
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,0\nOUTSIDE,2024-12-30,12\n")
    availability = tmp_path / "availability.csv"
    availability.write_text("sku,week\n")
    output = tmp_path / "build"
    payload = run_pipeline(
        output, tmp_path / "cache", weekly_sales_path=example,
        inventory_path=stock, availability_path=availability, no_open_receipts=True,
    )
    plan = next(row for row in payload["skus"] if row["sku"] == "PANTRY-LG")
    assert plan["order_status"] == "scenario_ready" and plan["scenario_quantity"] > 0
    assert plan["order_ready_quantity"] is None
    assert all("assumed_stock" in row["hold_reasons"] for row in payload["skus"] if row["sku"] != "PANTRY-LG")
    assert list(csv.DictReader((output / "order_ready.csv").open())) == []
    assert list(csv.DictReader((output / "scenario_queue.csv").open())) == [{
        "sku": "PANTRY-LG", "review_week": "2024-12-30", "scenario_quantity": str(plan["order_quantity"]),
    }]
    assert list(csv.DictReader((output / "stock_exclusions.csv").open())) == [{
        "sku": "OUTSIDE", "source": "inventory", "week": "2024-12-30", "reason": "not_in_sales",
    }]
    audit = json.loads((output / "run_audit.json").read_text())
    assert audit["pilot_input_sha256"]["availability"] == hashlib.sha256(availability.read_bytes()).hexdigest()


def test_one_sku_q95_is_indicative_when_the_residual_count_is_thin(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    sales = tmp_path / "weekly.csv"
    sales.write_text("\n".join(row for row in example.read_text().splitlines()
                               if row.startswith(("sku,", "PANTRY-LG,"))) + "\n")
    stock = tmp_path / "inventory.csv"
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,0\n")
    payload = run_pipeline(
        tmp_path / "build", tmp_path / "cache", RunSettings(service_quantile=0.95),
        weekly_sales_path=sales, inventory_path=stock, no_open_receipts=True,
    )
    plan = payload["skus"][0]
    assert plan["protection_calibration_weeks"] == 16
    assert plan["protection_calibration_n"] == 16
    assert plan["order_quantity"] > 0 and plan["order_ready_quantity"] is None
    assert plan["hold_reasons"] == ["thin_calibration"]


def test_large_valid_receipts_round_trip_through_batch_and_api(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    stock = tmp_path / "inventory.csv"
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,0\n")
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\nPANTRY-LG,2025-01-06,900000000\nPANTRY-LG,2025-01-13,900000000\n")
    output = tmp_path / "build"
    run_pipeline(
        output, tmp_path / "cache", RunSettings(lead_weeks=2), weekly_sales_path=example,
        inventory_path=stock, inbound_path=inbound,
    )
    with TestClient(create_app(output / "snapshot.json")) as client:
        stored = client.get("/v1/skus/PANTRY-LG").json()
        assert stored["on_order"] == 1_800_000_000 and stored["order_ready_quantity"] is None
        assert stored["order_status"] == "no_order"
        trial = client.get("/v1/skus/PANTRY-LG", params={"on_hand": 0, "on_order": stored["on_order"]})
        assert trial.status_code == 200 and trial.json()["order_ready_quantity"] is None


def test_missing_receipt_ledger_holds_and_live_requires_current_review(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    inventory = Path(__file__).resolve().parents[1] / "examples" / "inventory.csv"
    output = tmp_path / "build"
    payload = run_pipeline(output, tmp_path / "cache", weekly_sales_path=example, inventory_path=inventory)
    item = next(item for item in payload["skus"] if item["sku"] == "PANTRY-LG")
    assert item["hold_reasons"] == ["unverified_receipts"]
    assert item["order_ready_quantity"] is None and item["scenario_quantity"] is None

    monkeypatch.setattr("retail_forecast.pipeline.current_review_week", lambda: date(2025, 1, 6))
    with pytest.raises(ValueError, match="2025-01-06"):
        run_pipeline(
            output, tmp_path / "cache", RunSettings(run_mode="live"),
            weekly_sales_path=example, inventory_path=inventory, no_open_receipts=True,
        )
    assert list(csv.DictReader((output / "order_ready.csv").open())) == []


def test_fresh_live_date_uses_shared_approval_and_stale_snapshot_holds(tmp_path, monkeypatch):
    examples = Path(__file__).resolve().parents[1] / "examples"
    output = tmp_path / "build"
    monkeypatch.setattr("retail_forecast.pipeline.current_review_week", lambda: date(2024, 12, 30))
    monkeypatch.setattr("retail_forecast.api.current_review_week", lambda: date(2024, 12, 30))
    run_pipeline(
        output, tmp_path / "cache", RunSettings(run_mode="live"),
        weekly_sales_path=examples / "weekly_sales.csv", inventory_path=examples / "inventory.csv",
        inbound_path=examples / "inbound.csv",
    )
    row = next(csv.DictReader((output / "order_ready.csv").open()))
    assert row["sku"] == "PANTRY-LG" and int(row["order_ready_quantity"]) > 0
    assert list(csv.DictReader((output / "scenario_queue.csv").open())) == []
    with TestClient(create_app(output / "snapshot.json")) as client:
        saved = client.get("/v1/skus/PANTRY-LG").json()
        assert saved["order_status"] == "ready_for_approval"
        assert saved["order_ready_quantity"] == int(row["order_ready_quantity"])
        trial = client.get("/v1/skus/PANTRY-LG", params={"on_hand": 0, "on_order": 0}).json()
        assert trial["inventory_source"] == "scenario" and trial["saved_inventory_source"] == "provided"
        assert trial["receipt_source"] == "scenario" and trial["saved_receipt_source"] == "provided"
        assert trial["saved_inventory_as_of"] == "2024-12-30" and trial["order_ready_quantity"] is None
        monkeypatch.setattr("retail_forecast.api.current_review_week", lambda: date(2025, 1, 6))
        expired = client.get("/v1/skus/PANTRY-LG").json()
        assert expired["hold_reasons"] == ["stale_snapshot"] and expired["order_ready_quantity"] is None

    snapshot = output / "snapshot.json"
    modified = json.loads(snapshot.read_text())
    next(item for item in modified["skus"] if item["sku"] == "PANTRY-LG")["protection_calibration_weeks"] = 1
    snapshot.write_text(json.dumps(modified))
    with TestClient(create_app(snapshot)) as client:
        assert client.get("/v1/skus/PANTRY-LG").status_code == 503
