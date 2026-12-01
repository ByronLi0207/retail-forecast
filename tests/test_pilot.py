from pathlib import Path

from retail_forecast.pipeline import run_pipeline


def test_weekly_csv_replays_and_publishes_without_public_archive(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"

    def forbid_download(_):
        raise AssertionError("Custom sales must be processed offline")

    monkeypatch.setattr("retail_forecast.pipeline.get_archive", forbid_download)
    inventory = tmp_path / "inventory.csv"
    inventory.write_text("sku,on_hand,on_order\npantry-lg,12,5\n")
    output = tmp_path / "build"
    payload = run_pipeline(output, tmp_path / "cache", weekly_sales_path=example, inventory_path=inventory)
    assert len(payload["skus"]) == 4
    assert payload["summary"]["forecast_week"] == "2024-12-30"
    assert payload["summary"]["dataset_url"] is None
    sku = next(row for row in payload["skus"] if row["sku"] == "PANTRY-LG")
    assert sku["inventory_source"] == "provided"
    assert sku["order_quantity"] == max(0, sku["target_stock"] - 17)
    assert (output / "index.html").resolve().parent == (output / "current").resolve()
