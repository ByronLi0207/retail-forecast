from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from retail_forecast.cli import main
from retail_forecast.inventory import order_quantity, run_inventory


def sample_run(history, actual, quantiles, *, forecast_horizon=None, buffered_quantiles=None, **options):
    weeks = pd.date_range("2011-01-03", periods=len(history) + len(actual) + 1, freq="W-MON")
    panel = pd.DataFrame({"sku": "A", "week": weeks[:-1], "units": history + actual})
    forecasts = {"sku": "A", "model": "gradient_boosting", "segment": "high_volume"}
    forecasts.update({f"protection_q{q}": target for q, target in quantiles.items()})
    backtest = pd.DataFrame({**forecasts, "week": weeks[len(history):-1], "actual": actual})
    buffered = backtest.assign(model="trailing_mean")
    for quantile, target in (quantiles if buffered_quantiles is None else buffered_quantiles).items():
        buffered[f"protection_q{quantile}"] = target
    backtest = pd.concat([backtest, buffered], ignore_index=True)
    current = pd.concat([
        pd.DataFrame([{**forecasts, "week": weeks[-1]}]),
        buffered.drop(columns="actual").tail(1).assign(week=weeks[-1]),
    ], ignore_index=True)
    horizon = options.get("lead_weeks", 1) + 1 if forecast_horizon is None else forecast_horizon
    forecast = SimpleNamespace(
        backtest=backtest, current=current, model="gradient_boosting", diagnostics={"protection_weeks": horizon}
    )
    return run_inventory(panel, forecast, **options)


@pytest.fixture
def mixed_lead_inputs():
    weeks = pd.date_range("2011-01-03", periods=9, freq="W-MON")
    histories = []
    panels = []
    for sku, target in (("B", 18), ("A", 12)):
        panels.append(pd.DataFrame({"sku": sku, "week": weeks[:-1], "units": [4] * 4 + [7, 6, 5, 8]}))
        for model in ("gradient_boosting", "trailing_mean"):
            histories.append(pd.DataFrame({
                "sku": sku, "model": model, "week": weeks[4:], "actual": [7, 6, 5, 8, None],
                **{f"protection_q{quantile}": target for quantile in (50, 65, 75, 85, 90, 95)},
            }))
    forecasts = pd.concat(histories, ignore_index=True)
    forecast = SimpleNamespace(
        backtest=forecasts.loc[forecasts["week"].lt(weeks[-1])],
        current=forecasts.loc[forecasts["week"].eq(weeks[-1])].drop(columns="actual"),
        model="gradient_boosting",
        diagnostics={"protection_weeks_by_sku": {"B": 3, "A": 2}},
    )
    return pd.concat(panels, ignore_index=True), forecast


def test_mixed_lead_replay_uses_each_skus_arrival_and_protection_window(mixed_lead_inputs):
    opening = pd.DataFrame({"sku": ["A", "B"], "on_hand": [4, 4]})
    receipts = pd.DataFrame({
        "sku": ["A", "B", "A", "B"],
        "due_week": pd.to_datetime(["2011-02-14", "2011-02-14", "2011-02-28", "2011-02-28"]),
        "units": [5, 5, 100, 100],
    })
    result = run_inventory(
        *mixed_lead_inputs, lead_weeks_by_sku={"B": 2, "A": 1}, opening_inventory=opening,
        opening_receipts=receipts, capture_weekly=True,
    )
    assert result.settings["lead_weeks_by_sku"] == {"A": 1, "B": 2}
    assert result.settings["opening_on_order_units"] == 210
    for family in ("forecast", "buffered_baseline"):
        row = result.policies.query("policy == @family and quantile == 0.85").iloc[0]
        assert row.ordered_units == 26
        assert row.ending_on_order_units == 200
        assert row.ending_on_hand_units == 5
        assert row.lost_units == 13
        assert row.holding_unit_weeks == 18
        weekly = result.weekly[(family, 0.85)]
        assert [week["unmet_units"] for week in weekly] == [6, 6, 0, 1]

    baseline = result.policies.query("policy == 'baseline'").iloc[0]
    assert (baseline.lost_units, baseline.holding_unit_weeks, baseline.ordered_units) == (16, 6, 20)
    sensitivity = {row["scenario"]: row for row in result.settings["cost_sensitivity"]}
    assert sensitivity["lower_opening_stock"]["forecast_total_cost"] == pytest.approx(24.18)
    assert sensitivity["higher_opening_stock"]["forecast_total_cost"] == pytest.approx(17.70)


def test_mixed_lead_uses_sku_targets_for_recommendations_and_assumed_opening(mixed_lead_inputs):
    result = run_inventory(*mixed_lead_inputs, lead_weeks_by_sku={"B": 2, "A": 1})
    assert result.settings["opening_on_hand_units"] == 20
    assert result.recommendations.set_index("sku")[["target_stock", "order_quantity"]].to_dict("index") == {
        "A": {"target_stock": 12, "order_quantity": 5},
        "B": {"target_stock": 18, "order_quantity": 11},
    }


@pytest.mark.parametrize(
    "lead_times, error", [({"A": 1}, "SKU set"), ({"A": 2, "B": 1}, "protection horizon")],
)
def test_mixed_lead_requires_forecast_horizons_for_each_sku(mixed_lead_inputs, lead_times, error):
    with pytest.raises(ValueError, match=error):
        run_inventory(*mixed_lead_inputs, lead_weeks_by_sku=lead_times)


def test_weekly_replay_uses_same_opening_stock_and_strictly_prior_sales():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    result = sample_run([4, 4, 4, 4], [7, 9, 2], quantiles)
    baseline = result.policies.query("policy == 'baseline'").iloc[0]
    forecast = result.policies.query("policy == 'forecast' and quantile == 0.85").iloc[0]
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
    forecast = result.policies.query("policy == 'forecast' and quantile == 0.85").iloc[0]
    assert forecast.lost_units == 2
    assert forecast.holding_cost == 0
    assert forecast.pareto
    assert not result.policies.query("policy == 'forecast' and quantile == 0.95").iloc[0].pareto


def test_pareto_uses_exact_holding_units_and_ties_when_holding_is_free():
    target = 2**53 - 8
    quantiles = dict.fromkeys((50, 65, 75, 85, 90), target)
    quantiles[95] = target + 1
    for rate, q95_pareto in ((0.08, False), (0, True)):
        result = sample_run([0] * 4, [0, 1, 1, 1, 1, 1], quantiles, holding_cost=rate)
        q90, q95 = result.policies.query("policy == 'forecast' and quantile >= 0.90").itertuples(index=False)
        assert q90.lost_units == q95.lost_units == 0
        assert q90.holding_unit_weeks == 45_035_996_273_704_911
        assert q95.holding_unit_weeks == 45_035_996_273_704_916
        assert q90.holding_cost == q95.holding_cost
        assert q90.pareto and q95.pareto is q95_pareto


def test_overflowing_replay_cost_stops_publication(tmp_path, capsys):
    examples = Path(__file__).resolve().parents[1] / "examples"
    output = tmp_path / "build"
    with pytest.raises(SystemExit) as error:
        main([
            "run", "--weekly-sales", str(examples / "weekly_sales.csv"),
            "--inventory", str(examples / "inventory.csv"), "--inbound", str(examples / "inbound.csv"),
            "--receipts-complete-as-of", "2024-12-30", "--output", str(output),
            "--planning-method", "buffered-mean", "--service-quantile", "0.50", "--holding-cost", "1e305",
        ])
    assert error.value.code == 1
    assert "Use smaller --holding-cost or --shortage-cost rates" in capsys.readouterr().err
    assert not (output / "policy_frontier.csv").exists()
    assert not (output / "snapshot.json").exists()


def test_overflowing_sensitivity_cost_is_rejected_even_when_replay_costs_fit():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 0)
    with pytest.raises(ValueError, match="high_shortage_cost.*Use smaller --holding-cost or --shortage-cost rates"):
        sample_run([0] * 4, [0, 1, 1], quantiles, shortage_cost=8e307)


def test_current_recommendation_uses_provided_inventory_position_when_available():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    provided = pd.DataFrame({"sku": ["A"], "on_hand": [3], "on_order": [4]})
    result = sample_run([4, 4, 4, 4], [7, 9, 2], quantiles, inventory=provided)
    recommendation = result.recommendations.iloc[0]
    assert recommendation.inventory_source == "provided"
    assert recommendation.reorder_point == recommendation.target_stock == 12
    assert recommendation.order_quantity == 5


def test_replay_shares_dated_opening_receipts_without_counting_them_early():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    opening = pd.DataFrame({"sku": ["A"], "on_hand": [4]})
    receipts = pd.DataFrame({
        "sku": ["A", "A", "A"],
        "due_week": pd.to_datetime(["2011-02-07", "2011-02-14", "2011-02-21"]),
        "units": [5, 7, 100],
    })
    result = sample_run(
        [4, 4, 4, 4], [7, 4, 5], quantiles,
        opening_inventory=opening, opening_receipts=receipts, capture_weekly=True,
    )
    assert result.settings["opening_on_hand_units"] == 4
    assert result.settings["opening_on_order_units"] == 112
    for family in ("forecast", "buffered_baseline"):
        row = result.policies.loc[result.policies["policy"].eq(family) & result.policies["quantile"].eq(0.85)].iloc[0]
        assert row.ordered_units == 3
        assert row.ending_on_order_units == 100
        assert row.lost_units == 3
        assert row.total_cost == pytest.approx(5.3)
        weekly = result.weekly[(family, 0.85)]
        assert [week["unmet_units"] for week in weekly] == [3, 0, 0]
        assert [week["total_cost"] for week in weekly] == pytest.approx([4.5, 0.32, 0.48])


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



def test_buffered_baseline_uses_matched_quantiles_and_the_shared_opening_stock():
    forecast_grid = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    buffered_grid = dict.fromkeys(forecast_grid, 8)
    result = sample_run([4, 4, 4, 4], [7, 9, 2], forecast_grid, buffered_quantiles=buffered_grid)
    forecast = result.policies.query("policy == 'forecast'")
    buffered = result.policies.query("policy == 'buffered_baseline'")
    assert len(result.policies) == 13
    assert forecast["quantile"].tolist() == buffered["quantile"].tolist()
    assert buffered["lost_units"].eq(8).all()
    assert buffered["holding_cost"].eq(0.48).all()
    assert buffered["units"].eq(18).all()
    assert result.settings["opening_on_hand_units"] == 8


def test_cost_sensitivity_reprices_scenarios_and_replays_opening_changes():
    forecast_grid = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    buffered_grid = dict.fromkeys(forecast_grid, 8)
    result = sample_run([4, 4, 4, 4], [7, 9, 2], forecast_grid, buffered_quantiles=buffered_grid)
    scenarios = {row["scenario"]: row for row in result.settings["cost_sensitivity"]}
    values = {
        "low_shortage_cost": (8, 3.48, 6.48),
        "high_shortage_cost": (8, 12.48, 24.48),
        "terminal_holding_week": (8, 6.88, 12.88),
        "lower_opening_stock": (6, 6.32, 12.32),
        "higher_opening_stock": (10, 6.64, 9.48),
    }
    assert set(scenarios) == set(values)
    for scenario, (opening, forecast_cost, buffered_cost) in values.items():
        row = scenarios[scenario]
        assert row["opening_on_hand_units"] == opening
        assert row["forecast_total_cost"] == pytest.approx(forecast_cost)
        assert row["buffered_baseline_total_cost"] == pytest.approx(buffered_cost)
        assert row["lowest_cost_policy"] == "forecast"
        assert row["lowest_cost_quantile"] == 0.50
        assert row["lowest_total_cost"] == pytest.approx(forecast_cost)
    assert result.settings["opening_on_hand_units"] == 8
    assert len(result.policies) == 13



def test_buffered_planning_uses_its_own_current_quantile_and_keeps_the_replay():
    forecast_grid = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    buffered_grid = {50: 10, 65: 11, 75: 12, 85: 13, 90: 14, 95: 15}
    provided = pd.DataFrame({"sku": ["A"], "on_hand": [3], "on_order": [4]})
    options = {"buffered_quantiles": buffered_grid, "inventory": provided, "service_quantile": 0.90}
    default = sample_run([4, 4, 4, 4], [7, 9, 2], forecast_grid, **options)
    buffered = sample_run(
        [4, 4, 4, 4], [7, 9, 2], forecast_grid, planning_policy="buffered_baseline", **options
    )
    assert default.recommendations.iloc[0].target_stock == 12
    assert default.settings["planning_policy"] == "forecast"
    assert default.settings["planning_model"] == "gradient_boosting"
    recommendation = buffered.recommendations.iloc[0]
    assert recommendation.target_stock == 14
    assert recommendation.order_quantity == 7
    assert buffered.settings["planning_policy"] == "buffered_baseline"
    assert buffered.settings["planning_model"] == "trailing_mean"
    assert buffered.settings["service_quantile"] == 0.90
    pd.testing.assert_frame_equal(default.policies, buffered.policies)


def test_unbuffered_policy_is_unavailable_for_purchase_planning():
    quantiles = dict.fromkeys((50, 65, 75, 85, 90, 95), 12)
    with pytest.raises(ValueError, match="planning_policy"):
        sample_run([4, 4, 4, 4], [7, 9, 2], quantiles, planning_policy="baseline")
