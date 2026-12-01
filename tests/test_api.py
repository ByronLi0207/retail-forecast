import json

from fastapi.testclient import TestClient

from retail_forecast.api import create_app


def _payload():
    return {
        "schema_version": 1,
        "summary": {
            "forecast_week": "2011-12-05", "interval_level": 0.9,
            "lead_weeks": 1, "review_weeks": 1, "service_quantile": 0.85,
        },
        "skus": [{
            "sku": "11111A", "description": "Canvas bag", "segment": "high_volume",
            "model": "exponential_smoothing", "point": 50, "lower": 12, "upper": 92,
            "calibration_n": 256, "calibration_pool": "segment", "reorder_point": 120,
            "target_stock": 120, "on_hand": 30, "on_order": 0, "order_quantity": 90,
            "inventory_source": "assumed",
        }],
    }


def test_inventory_override_validates_and_preserves_the_saved_snapshot(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps(_payload()))
    with TestClient(create_app(snapshot)) as client:
        assert client.get("/healthz").json()["sku_count"] == 1
        assert client.get("/v1/skus").json()[0]["sku"] == "11111A"
        item_url = "/v1/skus/11111a"
        assert client.get(item_url).json()["order_quantity"] == 90
        assert client.get(item_url).json()["order_ready_quantity"] is None
        assert client.get(item_url).json()["hold_reasons"] == ["unverified_snapshot"]
        override = client.get(item_url, params={"on_hand": 30, "on_order": 50})
        assert override.json()["order_quantity"] == 40
        assert override.json()["inventory_source"] == "scenario"
        assert override.json()["saved_inventory_source"] == "assumed"
        assert override.json()["saved_inventory_as_of"] is None
        assert override.json()["order_status"] == "hold" and "what_if" in override.json()["hold_reasons"]
        assert override.json()["order_ready_quantity"] is None
        assert client.get(item_url, params={"on_hand": 0, "on_order": 1_800_000_000}).status_code == 200
        assert client.get(item_url, params={"on_hand": 0, "on_order": 4_000_000_000}).status_code == 422
        assert client.get(item_url).json()["inventory_source"] == "assumed"
        assert client.get(item_url, params={"on_hand": 20}).status_code == 422
        assert client.get(item_url, params={"on_hand": -1, "on_order": 20}).status_code == 422
        assert client.get("/v1/skus/99999").status_code == 404


def test_missing_and_replaced_snapshots(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    with TestClient(create_app(snapshot)) as client:
        assert client.get("/healthz").status_code == 503
        snapshot.write_text("not JSON")
        assert client.get("/healthz").status_code == 503
        payload = _payload()
        snapshot.write_text(json.dumps(payload))
        assert client.get("/healthz").json()["forecast_week"] == "2011-12-05"
        payload["summary"]["forecast_week"] = "2011-12-12"
        next_snapshot = tmp_path / "next.json"
        next_snapshot.write_text(json.dumps(payload))
        next_snapshot.replace(snapshot)
        assert client.get("/healthz").json()["forecast_week"] == "2011-12-12"
