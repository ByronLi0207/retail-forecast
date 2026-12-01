from types import SimpleNamespace

import pandas as pd
import pytest

from retail_forecast.inventory import order_quantity, run_inventory


def sample_run(history, actual, quantiles, *, forecast_horizon=None, **options):
    weeks = pd.date_range("2011-01-03", periods=len(history) + len(actual) + 1, freq="W-MON")
    panel = pd.DataFrame({"sku": "A", "week": weeks[:-1], "units": history + actual})
    forecasts = {"sku": "A", "model": "gradient_boosting", "segment": "high_volume"}
    forecasts.update({f"protection_q{q}": target for q, target in quantiles.items()})
    backtest = pd.DataFrame({**forecasts, "week": weeks[len(history):-1], "actual": actual})
    current = pd.DataFrame([{**forecasts, "week": weeks[-1]}])
    horizon = options.get("lead_weeks", 1) + 1 if forecast_horizon is None else forecast_horizon
    forecast = SimpleNamespace(
        backtest=backtest, current=current, model="gradient_boosting", diagnostics={"protection_weeks": horizon}
    )
    return run_inventory(panel, forecast, **options)


def test_weekly_replay_uses_same_opening_stock_and_strictly_prior_sales():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    result = sample_run([4, 4, 4, 4], [7, 9, 2], quantiles)
    baseline = result.policies.query("policy == 'baseline'").iloc[0]
    forecast = result.policies.query("quantile == 0.85").iloc[0]
    assert baseline.units == forecast.units == 18
    assert baseline.lost_units == 8
    assert baseline.stockout_rate == pytest.approx(1 / 3)
    assert baseline.lost_unit_rate == pytest.approx(8 / 18)
    assert baseline.holding_cost == pytest.approx(0.64)
    assert baseline.total_cost == pytest.approx(12.64)
    assert forecast.lost_units == 4
    assert forecast.holding_cost == pytest.approx(0.48)
    assert forecast.total_cost == pytest.approx(6.48)


def test_two_week_lead_time_keeps_outstanding_units_in_inventory_position():
    result = sample_run(
        [0, 0, 0, 0], [1, 1, 5, 0], {50: 0, 65: 1, 75: 3, 85: 5, 90: 7, 95: 9}, lead_weeks=2
    )
    forecast = result.policies.query("quantile == 0.85").iloc[0]
    assert forecast.lost_units == 2
    assert forecast.holding_cost == 0
    assert forecast.pareto
    assert not result.policies.query("quantile == 0.95").iloc[0].pareto


def test_current_recommendation_uses_provided_inventory_position_when_available():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    provided = pd.DataFrame({"sku": ["A"], "on_hand": [3], "on_order": [4]})
    result = sample_run([4, 4, 4, 4], [7, 9, 2], quantiles, inventory=provided)
    recommendation = result.recommendations.iloc[0]
    assert recommendation.inventory_source == "provided"
    assert recommendation.reorder_point == recommendation.target_stock == 12
    assert recommendation.order_quantity == 5


def test_current_default_uses_four_completed_weeks_for_illustrative_stock():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    result = sample_run([4, 4, 4, 4], [7, 9, 2], quantiles)
    recommendation = result.recommendations.iloc[0]
    assert recommendation.inventory_source == "assumed"
    assert recommendation.on_hand == 6
    assert recommendation.on_order == 0
    assert recommendation.order_quantity == 6


@pytest.mark.parametrize("on_hand, on_order", [(10, 2), (11, 3)])
def test_order_quantity_is_zero_at_or_over_target(on_hand, on_order):
    assert order_quantity(12, on_hand, on_order) == 0


def test_inventory_quantities_must_be_nonnegative_whole_units():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    provided = pd.DataFrame({"sku": ["A"], "on_hand": [1.5], "on_order": [0]})
    with pytest.raises(ValueError, match="whole units"):
        sample_run([4, 4, 4, 4], [7, 9, 2], quantiles, inventory=provided)


def test_protection_quantiles_must_match_the_supplier_lead_time():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    with pytest.raises(ValueError, match="protection horizon"):
        sample_run([4, 4, 4, 4], [7, 9, 2], quantiles, forecast_horizon=2, lead_weeks=2)
