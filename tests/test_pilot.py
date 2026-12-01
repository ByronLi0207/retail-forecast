from pathlib import Path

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
    with TestClient(create_app(output / "snapshot.json")) as client:
        response = client.get("/v1/skus/PANTRY-LG", params={"on_hand": 0, "on_order": 1})
        assert response.status_code == 200
        plan = response.json()
        assert plan["review_required"] and plan["last_sale_week"] == "2024-10-28"
        assert plan["planning_policy"] == "buffered_baseline"
        assert plan["inventory_as_of"] == "2024-12-30" and plan["inbound_after_protection"] is None
    assert (output / "index.html").resolve().parent == (output / "current").resolve()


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
    stock.write_text("sku,as_of,on_hand\nOUTSIDE,2024-12-30,12\n")
    with pytest.raises(ValueError, match=r"OUTSIDE \(not_in_sales\)"):
        run_pipeline(tmp_path / "build", tmp_path / "cache", weekly_sales_path=example, inventory_path=stock)
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,12\n")
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\nPANTRY-LG,2024-12-30,5\n")
    with pytest.raises(ValueError, match="after the forecast review"):
        run_pipeline(
            tmp_path / "build", tmp_path / "cache",
            weekly_sales_path=example, inventory_path=stock, inbound_path=inbound,
        )
