"""Checks for the figures the buyer sees in the generated handover."""

from pypdf import PdfReader
import pytest

from retail_forecast.report import write_report


def policy(method, quantile, cost):
    return {
        "policy": method,
        "quantile": quantile,
        "stockout_rate": 0.1,
        "lost_units": 4,
        "lost_unit_rate": 0.05,
        "holding_cost": cost - 100,
        "shortage_cost": 100,
        "total_cost": cost,
        "ending_on_hand_units": 50,
        "pareto": False,
    }


@pytest.mark.parametrize("run_mode", ["historical", "live"])
def test_buffered_purchase_plan_uses_its_own_replay_and_coverage(tmp_path, run_mode):
    summary = {
        "dataset": "UCI Online Retail II",
        "dataset_url": "https://doi.org/10.24432/C5CG6D",
        "model": "exponential_smoothing",
        "planning_policy": "buffered_baseline",
        "planning_model": "trailing_mean",
        "training_skus": 3,
        "clean_skus": 8,
        "review_skus": 2,
        "review_zero_weeks": 8,
        "test_start": "2024-07-01",
        "test_end": "2024-07-22",
        "forecast_week": "2024-07-29",
        "protection_end_exclusive": "2024-08-12",
        "lead_weeks": 1,
        "review_weeks": 1,
        "service_quantile": 0.90,
        "interval_level": 0.90,
        "holding_cost": 0.08,
        "shortage_cost": 1.5,
        "run_mode": run_mode,
        "pre_arrival_risk_skus": 1,
        "cost_sensitivity": [
            {
                "scenario": "low_shortage_cost",
                "shortage_cost_per_unit": 0.75,
                "lowest_cost_policy": "forecast",
                "lowest_cost_quantile": 0.85,
                "lowest_total_cost": 620,
            },
        ],
    }
    winner = {
        "model": "exponential_smoothing",
        "segment": "all",
        "n": 12,
        "wape": 0.24,
        "mase": 0.8,
        "coverage": 7 / 9,
        "above_upper": 1 / 9,
        "n_intervals": 9,
        "mean_width": 16,
    }
    coverage = {"segment": "all", "quantile": 0.90, "n": 8, "coverage": 0.50}
    payload = {
        "summary": summary,
        "metrics": [
            winner,
            {
                **winner,
                "model": "trailing_mean",
                "wape": 0.4,
                "mase": 0.9,
                "coverage": 0.8,
                "above_upper": 0.1,
                "n_intervals": 10,
                "mean_width": 20,
            },
        ],
        "policies": [
            policy("baseline", None, 1_450),
            policy("forecast", 0.85, 1_200),
            policy("buffered_baseline", 0.85, 1_000),
            policy("forecast", 0.90, 950),
            policy("buffered_baseline", 0.90, 900),
        ],
        "calibration": {
            "protection_quantile_metrics": [coverage],
            "buffered_baseline_quantile_metrics": [{**coverage, "coverage": 0.75}],
        },
    }
    path = tmp_path / "summary.pdf"
    write_report(path, payload, {"clean_sales_rows": 50, "full_weeks": 16})

    reader = PdfReader(path)
    assert len(reader.pages) == 2
    buyer, diagnostics = [" ".join(page.extract_text().split()) for page in reader.pages]
    assert "BUFFERED Q90 / CONFIGURED GBP 900" in buyer
    assert "FORECAST Q90 GBP 950" in buyer
    assert buyer.index("BUFFERED Q90 / CONFIGURED GBP") < buyer.index("FORECAST Q90 GBP") < buyer.index("CHEAPEST TESTED GBP")
    assert "CHEAPEST TESTED GBP 900 Buffered Q90" in buyer
    assert "At matched Q90, forecast minus buffered cost is +50 GBP." in buyer
    assert "Buffered Q90 is configured" in buyer
    assert "DEMO DEFAULT" not in buyer
    assert "GBP 0.75 per unit favors Forecast Q85 (GBP 620)" in buyer
    assert "GBP 1.50 favors Buffered Q90 (GBP 900)" in buyer
    assert "Simulated unmet sales units" in buyer
    assert "3 of 8 cleaned SKUs" in buyer
    assert "UCI Online Retail II" in buyer
    assert "Trailing four-week mean | Configured planning model" in diagnostics
    assert "12 40.0% 0.90 80.0% 10.0% 10 20.00" in diagnostics
    assert "Exponential smoothing scored 24.0% WAPE on these weeks." in diagnostics
    assert "WAPE is total absolute error divided by total observed units." in diagnostics
    assert "The configured 2-week Buffered Q90 target covered 75.0% of 8 settled held-out outcomes." in diagnostics
    assert "strictly after the 2024-07-29 review and before 2024-08-12" in diagnostics
    if run_mode == "live":
        assert "2 SKUs triggered activity review after at least 8 trailing zero-sales weeks." in diagnostics
        assert "Offline quantities are advisory." in diagnostics
        assert "Export approval from the latest live snapshot" in diagnostics
    else:
        assert "2 SKU proposals require review for at least 8 trailing zero-sales weeks." in diagnostics
        assert "Historical scenario quantities are for analysis." in diagnostics
    assert "1 SKU shows a projected shortage before a dated receipt." in diagnostics
