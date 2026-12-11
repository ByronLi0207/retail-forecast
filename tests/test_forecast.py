import numpy as np
import pandas as pd
import pytest

from retail_forecast.forecast import run_forecast


def sample_panel(weeks=38):
    dates = pd.date_range("2019-01-07", periods=weeks, freq="W-MON")
    rows = []
    for index, week in enumerate(dates):
        rows.extend([
            ("A", week, 30 + index % 7, "high_volume"),
            ("B", week, 3 + index % 5, "long_tail"),
            ("C", week, 11 * (index % 4 == 0), "intermittent"),
        ])
    return pd.DataFrame(rows, columns=["sku", "week", "units", "segment"])


def predict(panel):
    return run_forecast(panel, calibration_weeks=10, test_weeks=4, lead_weeks=2)


def synthetic_demand_panel(seed, *, steady, low_volume, intermittent):
    rng = np.random.default_rng(seed)
    weeks = pd.date_range("2024-01-01", periods=52, freq="W-MON")
    skus = {
        "steady": steady,
        "low_volume": low_volume,
        "intermittent": intermittent,
    }
    sales = np.hstack([
        rng.poisson(90, (len(weeks), steady)),
        rng.poisson(3, (len(weeks), low_volume)),
        rng.binomial(1, 0.3, (len(weeks), intermittent))
        * (1 + rng.poisson(5, (len(weeks), intermittent))),
    ])
    names = [f"{group}:{index}" for group, count in skus.items() for index in range(count)]
    return (
        pd.DataFrame(sales, index=weeks, columns=names)
        .rename_axis("week")
        .reset_index()
        .melt(id_vars="week", var_name="sku", value_name="units")
    )


def winning_backtest(panel):
    result = run_forecast(panel)
    return result.backtest.loc[result.backtest["model"].eq(result.model)]


def test_weekly_interval_coverage_by_demand_pattern():
    backtest = pd.concat([
        winning_backtest(synthetic_demand_panel(seed, steady=5, low_volume=3, intermittent=5))
        for seed in range(1000, 1004)
    ])
    patterns = backtest["sku"].str.split(":").str[0]
    assert np.isfinite(backtest[["lower", "upper"]].to_numpy()).all()
    covered = backtest["actual"].between(backtest["lower"], backtest["upper"])
    coverage = covered.groupby(patterns).mean()
    assert coverage.between(0.80, 0.97).all(), coverage.to_dict()
    # Aggregate steady coverage can hide overly wide intervals in the mixed-volume segment.
    steady = backtest.loc[patterns.eq("steady")]
    by_segment = covered.loc[patterns.eq("steady")].groupby(steady["segment"]).mean()
    assert by_segment.between(0.80, 0.97).all(), by_segment.to_dict()


def test_steady_sku_coverage_and_stock_target_with_low_volume_neighbors():
    backtest = pd.concat([
        winning_backtest(synthetic_demand_panel(seed, steady=1, low_volume=4, intermittent=3))
        for seed in range(1000, 1004)
    ])
    steady = backtest.loc[backtest["sku"].eq("steady:0")]
    coverage = steady["actual"].between(steady["lower"], steady["upper"]).mean()
    settled = steady.dropna(subset=["protection_actual"])
    assert np.isfinite(settled["protection_q90"]).all()
    excess = settled["protection_q90"].sum() / settled["protection_actual"].sum() - 1
    assert 0.80 <= coverage <= 0.97 and 0 <= excess <= 0.25, (coverage, excess)


def test_isolated_intermittent_sku_has_intervals_after_eight_calibration_weeks():
    panel = synthetic_demand_panel(1000, steady=5, low_volume=0, intermittent=1)
    result = run_forecast(panel, calibration_weeks=8)
    backtest = result.backtest.loc[result.backtest["sku"].eq("intermittent:0")]
    current = result.current.loc[result.current["sku"].eq("intermittent:0")]
    assert backtest["segment"].eq("intermittent").all()
    assert np.isfinite(backtest[["lower", "upper"]].to_numpy()).all()
    assert np.isfinite(current[["lower", "upper"]].to_numpy()).all()
    assert backtest["calibration_pool"].eq("global").all()
    assert backtest["calibration_n"].eq(48).all()


def test_target_week_actuals_and_operational_quantiles():
    panel = sample_panel()
    result = predict(panel)
    backtest = result.backtest
    assert set(backtest["model"]) == {
        "seasonal_naive", "exponential_smoothing", "gradient_boosting", "trailing_mean",
    }
    assert set(backtest["week"]) == set(panel["week"].unique()[-4:])
    assert len(backtest) == 48
    expected_actual = panel.set_index(["sku", "week"])["units"]
    observed = backtest.set_index(["sku", "week"])["actual"]
    assert observed.eq(expected_actual.reindex(observed.index)).all()
    assert result.current["week"].nunique() == 1
    assert result.current["week"].iloc[0] == panel["week"].max() + pd.Timedelta(weeks=1)
    operational = result.current.loc[result.current["model"].eq(result.model)]
    quantiles = operational[[f"protection_q{q}" for q in (50, 65, 75, 85, 90, 95)]]
    assert len(operational) == 3
    assert np.isfinite(quantiles.to_numpy()).all()
    assert (quantiles.to_numpy() >= 0).all()
    assert (np.diff(quantiles.to_numpy(), axis=1) >= 0).all()


def test_future_observations_cannot_change_earlier_forecasts():
    panel = sample_panel()
    first_test_week = panel["week"].unique()[-4]
    altered = panel.copy()
    altered.loc[altered["week"].ge(first_test_week), "units"] += 10_000
    original, perturbed = predict(panel), predict(altered)
    assert original.model == perturbed.model
    assert original.diagnostics["selection"] == perturbed.diagnostics["selection"]
    columns = ["sku", "model", "point", "lower", "upper", "protection_q85"]
    pd.testing.assert_frame_equal(
        original.backtest.loc[original.backtest["week"].eq(first_test_week), columns],
        perturbed.backtest.loc[perturbed.backtest["week"].eq(first_test_week), columns],
    )


def test_cumulative_errors_only_enter_pool_after_full_horizon_is_observed():
    panel = sample_panel()
    first_test_week = panel["week"].unique()[-4]
    result = predict(panel)
    operational = result.backtest.query("model == @result.model")
    rows = operational.loc[operational["week"].eq(first_test_week)].set_index("sku")
    assert rows.loc["A", "protection_actual"] == 97
    assert rows.loc["B", "protection_actual"] == 14
    assert rows.loc["C", "protection_actual"] == 11
    # Two of the ten origins are still open. All three SKUs contribute eight settled errors each.
    assert rows["protection_calibration_n"].eq(24).all()
    assert (rows["protection_calibration_weeks"] == 8).all()
    assert rows["protection_calibration_pool"].eq("global").all()
    assert rows["calibration_n"].to_dict() == {"A": 20, "B": 20, "C": 30}
    assert operational.groupby("week")["protection_actual"].count().tolist() == [3, 3, 0, 0]


def test_mixed_leads_score_each_sku_on_its_own_settled_horizon():
    panel = sample_panel()
    result = run_forecast(
        panel, calibration_weeks=10, test_weeks=4,
        lead_weeks_by_sku={"A": 2, "B": 0, "C": 1},
    )
    first_test_week = panel["week"].unique()[-4]
    benchmark = result.backtest.query("model == 'trailing_mean'")
    first = benchmark.loc[benchmark["week"].eq(first_test_week)].set_index("sku")
    assert first.index.tolist() == ["A", "B", "C"]
    assert first["protection_point"].to_dict() == {"A": 100.5, "B": 4.5, "C": 5.5}
    assert first["protection_actual"].to_dict() == {"A": 97, "B": 7, "C": 0}
    assert first["protection_calibration_weeks"].to_dict() == {"A": 8, "B": 10, "C": 9}
    assert first["protection_calibration_n"].to_dict() == {"A": 24, "B": 20, "C": 27}
    assert first["protection_calibration_pool"].to_dict() == {
        "A": "global", "B": "demand_class", "C": "global",
    }
    assert benchmark.groupby("week")["protection_actual"].count().tolist() == [3, 3, 2, 1]
    assert result.diagnostics["protection_weeks_by_sku"] == {"A": 3, "B": 1, "C": 2}
    assert "protection_weeks" not in result.diagnostics
    diagnostics = result.diagnostics["buffered_baseline_quantile_metrics"]
    assert {row["n"] for row in diagnostics if row["segment"] == "all"} == {9}

    uniform = predict(panel)
    assert result.diagnostics["selection"] == uniform.diagnostics["selection"]
    pd.testing.assert_frame_equal(result.metrics, uniform.metrics)


def test_seasonal_naive_uses_exact_52_week_lag():
    panel = sample_panel(weeks=66)
    result = predict(panel)
    snapshot = result.current.query("model == 'seasonal_naive'").set_index("sku")
    lagged = panel.loc[panel["week"].eq(snapshot["week"].iloc[0] - pd.Timedelta(weeks=52))]
    assert snapshot["point"].eq(lagged.set_index("sku")["units"]).all()


def test_reports_undefined_mase_for_constant_skus():
    panel = sample_panel()
    panel.loc[panel["sku"].eq("C"), "units"] = 0
    result = predict(panel)
    segment = result.metrics.query("segment == 'intermittent'")
    assert segment["mase"].isna().all()
    assert segment["wape"].isna().all()
    assert segment["observed_units"].eq(0).all()
    assert segment["coverage"].notna().all()


def test_reports_observed_sales_denominator_for_each_model_and_segment():
    metrics = predict(sample_panel()).metrics
    held_out_units = {"all": 159, "high_volume": 129, "long_tail": 19, "intermittent": 11}
    assert len(metrics) == 16
    assert metrics["observed_units"].eq(metrics["segment"].map(held_out_units)).all()


def test_incomplete_weekly_grid_is_rejected():
    with pytest.raises(ValueError, match="dense weekly grid"):
        predict(sample_panel().iloc[1:])


def test_one_sku_has_finite_intervals_with_too_few_residuals_for_the_nominal_rank():
    panel = sample_panel().query("sku == 'A'")
    result = run_forecast(panel, calibration_weeks=3, test_weeks=4)
    assert np.isfinite(result.backtest[["lower", "upper"]].to_numpy()).all()
    assert np.isfinite(result.current[["lower", "upper"]].to_numpy()).all()
    assert result.metrics["n_intervals"].eq(4).all()
    assert result.metrics["coverage"].notna().all()
    operational = result.backtest.query("model == @result.model")
    assert np.isfinite(operational["protection_q95"]).all()



def test_trailing_mean_benchmarks_four_prior_weeks_and_remains_outside_model_selection():
    result = predict(sample_panel())
    benchmark = result.backtest.query("model == 'trailing_mean' and sku == 'B'").iloc[0]
    assert benchmark.point == 4.5
    assert benchmark.protection_point == 13.5
    assert benchmark.protection_calibration_n == 24
    assert benchmark.protection_calibration_pool == "global"
    assert benchmark.protection_q85 > benchmark.protection_q50
    assert len(result.current.query("model == 'trailing_mean'")) == 3
    scores = result.metrics.query("model == 'trailing_mean'")
    assert set(scores["segment"]) == {"all", "high_volume", "long_tail", "intermittent"}
    assert scores["wape"].notna().all()
    assert result.model != "trailing_mean"
    assert "trailing_mean" not in result.diagnostics["selection"]["candidate_wape"]


def test_benchmark_reports_calibration_error_outside_candidate_scores():
    panel = sample_panel().query("sku == 'A'").copy()
    panel["units"] = range(len(panel))
    result = predict(panel)
    selection = result.diagnostics["selection"]
    benchmark = selection["benchmark"]
    assert benchmark["model"] == "trailing_mean"
    # Weeks numbered 24 through 33 sum to 285; the trailing mean misses by 2.5 each week.
    assert benchmark["wape"] == pytest.approx(25 / 285)
    assert benchmark["mae"] == pytest.approx(2.5)
    assert "trailing_mean" not in selection["candidate_wape"]
    assert "trailing_mean" not in selection["candidate_mae"]



def test_one_sku_minimum_origin_counts_track_settlement_and_window():
    panel = sample_panel().query("sku == 'A'")
    result = run_forecast(panel, calibration_weeks=4, test_weeks=4, lead_weeks=3)
    for model in (result.model, "trailing_mean"):
        history = result.backtest.loc[result.backtest["model"].eq(model)]
        current = result.current.loc[result.current["model"].eq(model)].iloc[0]
        assert history["protection_calibration_weeks"].tolist() == [1, 2, 3, 4]
        assert history["protection_calibration_n"].tolist() == [1, 2, 3, 4]
        assert history["protection_calibration_pool"].eq("global").all()
        assert current["protection_calibration_weeks"] == 4
        assert np.isfinite(history["protection_q95"]).all()

    no_protection = result.current.loc[~result.current["model"].isin((result.model, "trailing_mean"))]
    assert no_protection["protection_calibration_weeks"].isna().all()


def test_direct_forecast_segments_high_volume_at_top_fifth():
    panel = pd.DataFrame([
        (f"SKU{number}", week, number + 1)
        for week in pd.date_range("2025-01-06", periods=32, freq="W-MON")
        for number in range(5)
    ], columns=["sku", "week", "units"])
    result = run_forecast(panel, calibration_weeks=8, test_weeks=4)
    high_volume = result.current.query("model == 'trailing_mean' and segment == 'high_volume'")
    assert high_volume["sku"].tolist() == ["SKU4"]
