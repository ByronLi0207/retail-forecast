import runpy
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def test_artifact_comparison_tolerates_roundoff_and_rejects_different_counts():
    compare = runpy.run_path(str(SCRIPTS / "check_outputs.py"))["compare_payloads"]
    compare({"wape": 0.55668209231, "sku_count": 10000000}, {"wape": 0.5566820923, "sku_count": 10000000})
    with pytest.raises(AssertionError, match="sku_count"):
        compare({"sku_count": 10000000}, {"sku_count": 10000001})
    with pytest.raises(AssertionError, match="model"):
        compare({"model": "seasonal_naive"}, {"model": "exponential_smoothing"})


@pytest.mark.parametrize("run_mode", ["historical", "live"])
def test_approval_check_matches_only_positive_rows_to_the_correct_queue(run_mode):
    approval_rows = runpy.run_path(str(SCRIPTS / "check_outputs.py"))["approval_rows"]
    historical = run_mode == "historical"
    snapshot = {
        "summary": {
            "run_mode": run_mode, "forecast_week": "2024-12-30", "service_quantile": 0.85,
            "minimum_protection_origins": 6, "availability_window_weeks": 4,
            "approval_expires_at": None if historical else "2025-01-06T00:00:00Z",
            "run_id": None if historical else "a" * 32, "unreconciled_receipt_count": 0,
        },
        "skus": [
            {
                "sku": "A", "inventory_source": "provided", "inventory_as_of": "2024-12-30",
                "receipt_source": "provided", "review_required": False, "protection_calibration_n": 10,
                "receipt_attested_as_of": "2024-12-30", "verified_available_weeks": 0 if historical else 4,
                "activity_disposition": None,
                "protection_calibration_weeks": 8, "hold_reasons": [], "order_quantity": 7,
                "order_status": "scenario_ready" if historical else "ready_for_approval",
                "order_ready_quantity": None if historical else 7, "scenario_quantity": 7 if historical else None,
                "first_shortage_week": "2024-12-30", "next_receipt_week": "2025-01-06",
                "shortage_units": 3, "receipt_risk": "shortage_before_receipt",
            },
        ],
    }
    positive = snapshot["skus"][0]
    snapshot["skus"].append({
        **positive, "sku": "B", "order_quantity": 0, "order_status": "no_order", "order_ready_quantity": None,
        "scenario_quantity": None,
    })
    ready, scenarios = approval_rows(snapshot)
    record = {
        "sku": "A", "review_week": "2024-12-30",
        "first_shortage_week": "2024-12-30", "next_receipt_week": "2025-01-06",
        "shortage_units": "3", "receipt_risk": "shortage_before_receipt",
    }
    assert ready == ([] if historical else [{
        **record, "order_ready_quantity": 7, "approval_expires_at": "2025-01-06T00:00:00Z", "run_id": "a" * 32,
    }])
    assert scenarios == ([{**record, "scenario_quantity": 7}] if historical else [])
    positive["order_quantity"] = 0
    with pytest.raises(AssertionError):
        approval_rows(snapshot)
