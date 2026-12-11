"""Weekly forecasts and lead-time quantiles with chronological calibration."""

from dataclasses import dataclass
from math import ceil

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits


CANDIDATE_MODELS = ("seasonal_naive", "exponential_smoothing", "gradient_boosting")
TRAILING_MEAN_MODEL = "trailing_mean"
TRAILING_MEAN_WEEKS = 4
MODELS = (*CANDIDATE_MODELS, TRAILING_MEAN_MODEL)
SEGMENTS = ("high_volume", "long_tail", "intermittent")
DEFAULT_POLICY_QUANTILES = (0.50, 0.65, 0.75, 0.85, 0.90, 0.95)
NOMINAL_COVERAGE = 0.90
SEASON_LENGTH = 52
SCALE_WEEKS = 13
MIN_CALIBRATION_RESIDUALS = 20


@dataclass
class ForecastResult:
    backtest: pd.DataFrame
    current: pd.DataFrame
    metrics: pd.DataFrame
    model: str
    diagnostics: dict
    planning_model: str | None = None


def _weekly_panel(panel):
    required = {"sku", "week", "units"}
    if not required.issubset(panel.columns):
        raise ValueError("Panel must include sku, week and units columns")
    columns = ["sku", "week", "units"]
    if "segment" in panel:
        columns.append("segment")
    data = panel[columns].copy()
    if data.empty or data["sku"].isna().any():
        raise ValueError("Panel must contain at least one SKU and every SKU must be named")
    data["sku"] = data["sku"].astype(str)
    data["week"] = pd.to_datetime(data["week"])
    data["units"] = pd.to_numeric(data["units"])
    if not np.isfinite(data["units"].to_numpy(dtype=float)).all() or (data["units"] < 0).any():
        raise ValueError("Weekly units must be finite and nonnegative")
    if (
        data["week"].isna().any()
        or data["week"].dt.tz is not None
        or data["week"].dt.dayofweek.ne(0).any()
        or data["week"].ne(data["week"].dt.normalize()).any()
    ):
        raise ValueError("Weeks must be timezone-naive Monday dates")
    if data.duplicated(["sku", "week"]).any():
        raise ValueError("Panel must contain a single row per SKU and week")
    demand = data.pivot(index="week", columns="sku", values="units").sort_index()
    calendar = pd.date_range(demand.index[0], demand.index[-1], freq="W-MON")
    if len(calendar) != len(demand) or demand.isna().any().any():
        raise ValueError("Panel must be a dense weekly grid with all SKUs present in every week")
    return data, demand.astype(float)


def _sku_segments(data, history):
    if "segment" in data:
        if not data["segment"].isin(SEGMENTS).all():
            raise ValueError("SKU segments must be high_volume, long_tail or intermittent")
        if data.groupby("sku")["segment"].nunique().gt(1).any():
            raise ValueError("Each SKU must have a single preassigned segment")
        return data.drop_duplicates("sku").set_index("sku")["segment"].reindex(history.columns)
    intermittent = history.eq(0).mean().ge(0.5)
    regular_volume = history.sum().loc[~intermittent].sort_values(
        ascending=False, kind="stable"
    )
    high_volume = regular_volume.index[:ceil(len(regular_volume) / 5)]
    segments = pd.Series("long_tail", index=history.columns)
    segments.loc[intermittent] = "intermittent"
    segments.loc[high_volume] = "high_volume"
    return segments


def _forecast_inputs(demand, dates):
    indexed = demand.reindex(dates)
    previous = indexed.shift(1)
    features = [indexed.shift(lag).to_numpy() for lag in (1, 2, 3, 4, 8, 13, 26, 52)]
    for window in (4, 8, 13, 26):
        features.append(previous.rolling(window, min_periods=1).mean().to_numpy())
    for window in (4, 13):
        features.append(previous.rolling(window, min_periods=1).std(ddof=0).to_numpy())
    for window in (13, 26):
        features.append(previous.gt(0).rolling(window, min_periods=1).mean().to_numpy())
    angle = 2 * np.pi * dates.dayofyear.to_numpy() / 365.2425
    shape = indexed.shape
    features.extend(np.broadcast_to(signal[:, None], shape) for signal in (np.sin(angle), np.cos(angle)))
    return np.stack(features, axis=-1)


def _boost(design, target, origin, horizon):
    """Fit only labels ending strictly before the target week."""
    stop = origin - horizon + 1
    training = design[4:stop].reshape(-1, design.shape[-1])
    labels = target[4:stop].reshape(-1)
    if len(labels) == 0:
        return np.full(design.shape[1], target[0].mean())
    if not labels.any():
        return np.zeros(design.shape[1])
    model = HistGradientBoostingRegressor(
        loss="poisson",
        max_iter=55,
        max_leaf_nodes=15,
        min_samples_leaf=min(20, max(2, len(labels) // 10)),
        learning_rate=0.08,
        l2_regularization=1.0,
        early_stopping=False,
        random_state=0,
    )
    model.fit(training, labels)
    return model.predict(design[origin])


def _seasonal(demand, recent_mean, origin, horizon):
    offsets = np.arange(horizon)
    past = origin + offsets - SEASON_LENGTH * (offsets // SEASON_LENGTH + 1)
    values = np.broadcast_to(recent_mean[origin], (horizon, demand.shape[1])).copy()
    available = past >= 0
    values[available] = demand[past[available]]
    return values.sum(axis=0)


def _calibration_pool(errors, in_segment, in_demand_class):
    """Broaden the comparison group until it supplies enough settled errors."""
    group = errors[:, in_segment].ravel()
    if len(group) >= MIN_CALIBRATION_RESIDUALS:
        return np.sort(group), "segment"
    group = errors[:, in_demand_class].ravel()
    if len(group) >= MIN_CALIBRATION_RESIDUALS and not in_demand_class.all():
        return np.sort(group), "demand_class"
    return np.sort(errors.ravel()), "global"


def _interval(point, scale, errors):
    """Use the largest available score when the corrected rank is out of reach."""
    rank = min(len(errors), ceil((len(errors) + 1) * NOMINAL_COVERAGE))
    radius = errors[rank - 1] * scale
    return np.maximum(0.0, point - radius), point + radius


def _policy_column(level):
    return f"protection_q{100 * level:.8g}"


def _forecast_rows(
    start, first_test, dates, skus, segments, actual, points, scales, mase_scale,
    protection_points, protection_actual, policy_quantiles, calibration_weeks, horizon, current_only_model,
):
    weekly_errors = np.abs(actual[start:, :, None] - points[:-1]) / scales[start:-1, :, None]
    end = len(actual)
    protection_scales = horizon * scales
    cumulative_errors = {
        name: (protection_actual[start:] - estimates[:-1]) / protection_scales[start:-1]
        for name, estimates in protection_points.items()
    }
    intermittent = segments == "intermittent"
    groups = [
        (segments == name, intermittent if name == "intermittent" else ~intermittent)
        for name in SEGMENTS if (segments == name).any()
    ]
    frames = []

    for origin in range(first_test, end + 1):
        position = origin - start
        history_start = max(0, position - calibration_weeks)
        protection_stop = position - horizon + 1
        protection_start = max(0, protection_stop - calibration_weeks)
        for model_index, name in enumerate(MODELS):
            point = points[position, :, model_index]
            protection = None if name == current_only_model and origin < end else protection_points.get(name)
            settled_errors = (
                cumulative_errors[name][protection_start:protection_stop]
                if protection is not None else None
            )
            values = {
                "sku": skus,
                "week": dates[origin],
                "segment": segments,
                "model": name,
                "point": point,
                "lower": np.full(len(skus), np.nan),
                "upper": np.full(len(skus), np.nan),
                "calibration_n": np.zeros(len(skus), dtype=int),
                "calibration_pool": np.full(len(skus), "", dtype=object),
            }
            if origin < end:
                values.update({"actual": actual[origin], "mase_scale": mase_scale})
            if protection is not None:
                values.update({
                    "protection_point": protection[position],
                    "protection_calibration_n": np.zeros(len(skus), dtype=int),
                    "protection_calibration_weeks": len(settled_errors),
                    "protection_calibration_pool": np.full(len(skus), "", dtype=object),
                })
                for level in policy_quantiles:
                    values[_policy_column(level)] = np.full(len(skus), np.nan)
                if origin < end:
                    values["protection_actual"] = protection_actual[origin]
            for in_segment, in_demand_class in groups:
                errors, source = _calibration_pool(
                    weekly_errors[history_start:position, :, model_index], in_segment, in_demand_class,
                )
                values["lower"][in_segment], values["upper"][in_segment] = _interval(
                    point[in_segment], scales[origin, in_segment], errors
                )
                values["calibration_n"][in_segment] = len(errors)
                values["calibration_pool"][in_segment] = source
                if protection is None:
                    continue
                errors, source = _calibration_pool(settled_errors, in_segment, in_demand_class)
                values["protection_calibration_n"][in_segment] = len(errors)
                values["protection_calibration_pool"][in_segment] = source
                for level in policy_quantiles:
                    rank = min(len(errors), ceil((len(errors) + 1) * level))
                    offset = errors[rank - 1]
                    values[_policy_column(level)][in_segment] = np.maximum(
                        0.0,
                        protection[position, in_segment] + offset * protection_scales[origin, in_segment],
                    )
            frames.append(pd.DataFrame(values))

    results = pd.concat(frames, ignore_index=True)
    current = results.loc[results["week"].eq(dates[-1])].drop(
        columns=["actual", "mase_scale", "protection_actual"], errors="ignore"
    )
    backtest = results.loc[results["week"].ne(dates[-1])]
    return backtest.reset_index(drop=True), current.reset_index(drop=True)


def _metric_rows(backtest):
    rows = []
    for name in MODELS:
        all_skus = backtest.loc[backtest["model"].eq(name)]
        for segment in ("all", *SEGMENTS):
            group = all_skus if segment == "all" else all_skus.loc[all_skus["segment"].eq(segment)]
            if group.empty:
                continue
            errors = (group["actual"] - group["point"]).abs()
            demand = group["actual"].sum()
            scaled_errors = errors / group["mase_scale"]
            bounds = group.dropna(subset=["lower", "upper"])
            below = bounds["actual"].lt(bounds["lower"])
            above = bounds["actual"].gt(bounds["upper"])
            rows.append({
                "model": name,
                "segment": segment,
                "n": len(group),
                "observed_units": demand,
                "wape": errors.sum() / demand if demand else np.nan,
                "mase": scaled_errors.mean(),
                "coverage": (~below & ~above).mean(),
                "mean_width": (bounds["upper"] - bounds["lower"]).mean(),
                "n_mase": int(scaled_errors.notna().sum()),
                "n_intervals": len(bounds),
                "below_lower": below.mean(),
                "above_upper": above.mean(),
                "target_coverage": NOMINAL_COVERAGE,
            })
    return pd.DataFrame(rows)


def _protection_diagnostics(backtest, winner, levels):
    if backtest.empty:
        return []
    settled = backtest.loc[backtest["model"].eq(winner)].dropna(subset=["protection_actual"])
    rows = []
    for segment in ("all", *SEGMENTS):
        group = settled if segment == "all" else settled.loc[settled["segment"].eq(segment)]
        if group.empty:
            continue
        for level in levels:
            residual = group["protection_actual"] - group[_policy_column(level)]
            rows.append({
                "segment": segment,
                "quantile": level,
                "n": len(group),
                "coverage": float(residual.le(0).mean()),
                "pinball_loss": float(np.maximum(level * residual, (level - 1) * residual).mean()),
            })
    return rows


def run_forecast(
    panel: pd.DataFrame,
    *,
    calibration_weeks: int = 16,
    test_weeks: int = 16,
    lead_weeks: int = 1,
    lead_weeks_by_sku: dict[str, int] | None = None,
    policy_quantiles: tuple[float, ...] = DEFAULT_POLICY_QUANTILES,
    use_holdout_winner: bool = False,
) -> ForecastResult:
    """Fit expanding rolling origins, calibrate on settled residuals and score the test period.

    A row dated Monday is issued before that week's demand is known. WAPE selects the
    replay model from the three candidates using calibration weeks only. With
    use_holdout_winner, the current plan can use any model with strictly lower
    holdout WAPE, including the trailing four-week benchmark. MASE uses a fixed per-SKU
    one-week naive scale from the initial training window. A zero scale is undefined.

    Intervals scale absolute out-of-sample errors by each SKU's recent sales
    variability and cap the corrected conformal rank at the largest score.
    Protection quantiles apply the same rank correction and cap to signed direct-horizon
    errors, which become eligible only once the full horizon has passed.
    Protection calibration weeks count distinct settled origins in that dense panel pool.
    SKU lead times override the default lead time and add one week for review.
    Both use errors from the sales segment, then from items with similar sales
    frequency, then from all SKUs if smaller groups supply too few errors.
    Each protection horizon calibrates across the same panel of SKUs even when
    their own lead times differ.
    Reported coverage is empirical because panel errors may be serially and
    cross-sectionally dependent.

    Use zero test weeks to select a model from known history and forecast the next
    week without evaluating any test outcomes.
    """
    if calibration_weeks < 1 or test_weeks < 0 or lead_weeks < 0:
        raise ValueError("Calibration weeks must be positive; test and lead weeks must be nonnegative")
    columns = [_policy_column(q) for q in policy_quantiles]
    if not columns or len(set(columns)) != len(columns) or not all(0 < q < 1 for q in policy_quantiles):
        raise ValueError("Policy quantiles must be distinct probabilities strictly between 0 and 1")

    data, demand = _weekly_panel(panel)
    skus = demand.columns.to_numpy()
    lead_overrides = lead_weeks_by_sku or {}
    protection_weeks_by_sku = {sku: lead_overrides.get(sku, lead_weeks) + 1 for sku in skus}
    horizons = sorted(set(protection_weeks_by_sku.values()))
    if horizons[0] < 1:
        raise ValueError("SKU lead weeks must be nonnegative")
    if horizons[-1] > calibration_weeks:
        raise ValueError("Calibration weeks must be at least the lead-plus-review horizon")
    first_test = len(demand) - test_weeks
    start = first_test - calibration_weeks
    if start < max(8, horizons[-1] + 4):
        raise ValueError("More initial training weeks are needed before calibration and test")
    dates = pd.date_range(demand.index[0], periods=len(demand) + 1, freq="W-MON")
    segments = _sku_segments(data, demand.iloc[:start]).to_numpy()
    actual = demand.to_numpy()
    previous = demand.reindex(dates).shift(1)
    recent_mean = previous.rolling(TRAILING_MEAN_WEEKS).mean().to_numpy()
    scales = previous.rolling(SCALE_WEEKS, min_periods=1).std(ddof=0).clip(lower=1.0).to_numpy()
    ses = previous.ewm(alpha=0.3, adjust=False).mean().to_numpy()
    design = _forecast_inputs(demand, dates)
    mase_scale = np.abs(np.diff(actual[:start], axis=0)).mean(axis=0)
    mase_scale[mase_scale == 0.0] = np.nan

    # Each week's feature snapshot uses only information available at that origin.
    origins = range(start, len(demand) + 1)
    points = np.empty((len(origins), len(skus), len(MODELS)))
    points[:, :, -1] = recent_mean[start:]
    backtests = []
    current_forecasts = []
    with threadpool_limits(limits=1):
        for position, origin in enumerate(origins):
            points[position, :, 0] = _seasonal(actual, recent_mean, origin, 1)
            points[position, :, 1] = ses[origin]
            points[position, :, 2] = _boost(design, actual, origin, 1)

        known = actual[start:first_test]
        candidate_points = points[:calibration_weeks, :, :len(CANDIDATE_MODELS)]
        totals = np.abs(known[:, :, None] - candidate_points).sum(axis=(0, 1))
        winner_index = int(totals.argmin())
        winner = CANDIDATE_MODELS[winner_index]
        planning_index = winner_index
        holdout = actual[first_test:]
        if use_holdout_winner and holdout.sum() > 0:
            # All models share the WAPE denominator, so total absolute error ranks them.
            holdout_points = points[calibration_weeks:-1]
            holdout_errors = np.abs(holdout[:, :, None] - holdout_points).sum(axis=(0, 1))
            best = int(holdout_errors.argmin())
            if holdout_errors[best] < holdout_errors[winner_index]:
                planning_index = best
        planning_model = MODELS[planning_index]
        current_only_model = planning_model if planning_model not in (winner, TRAILING_MEAN_MODEL) else None
        protection_models = [winner_index]
        if current_only_model is not None:
            protection_models.append(planning_index)
        for horizon in horizons:
            protection_actual = pd.DataFrame(actual[::-1]).rolling(horizon).sum().to_numpy()[::-1]
            protection_points = {TRAILING_MEAN_MODEL: horizon * recent_mean[start:]}
            for model_index in protection_models:
                if horizon == 1:
                    protection = points[:, :, model_index]
                elif model_index == 0:
                    protection = np.stack([
                        _seasonal(actual, recent_mean, origin, horizon) for origin in origins
                    ])
                elif model_index == 1:
                    protection = horizon * ses[start:]
                else:
                    protection = np.stack([
                        _boost(design, protection_actual, origin, horizon) for origin in origins
                    ])
                protection_points[MODELS[model_index]] = protection
            backtest, current = _forecast_rows(
                start, first_test, dates, skus, segments, actual, points, scales, mase_scale,
                protection_points, protection_actual, policy_quantiles, calibration_weeks, horizon, current_only_model,
            )
            if len(horizons) > 1:
                # Keep the cohort for calibration and report only each SKU's own horizon.
                applicable_skus = [sku for sku in skus if protection_weeks_by_sku[sku] == horizon]
                backtests.append(backtest.loc[backtest["sku"].isin(applicable_skus)])
                current_forecasts.append(current.loc[current["sku"].isin(applicable_skus)])

    if len(horizons) > 1:
        backtest = pd.concat(backtests).sort_index()
        current = pd.concat(current_forecasts).sort_index()
    total_demand = known.sum()
    benchmark_error = np.abs(known - recent_mean[start:first_test]).sum()
    selection = {
        "criterion": "calibration_wape" if total_demand else "calibration_mae",
        "start": dates[start].date().isoformat(),
        "end": dates[first_test - 1].date().isoformat(),
        "model": winner,
        "candidate_wape": {
            name: float(error / total_demand) if total_demand else None
            for name, error in zip(CANDIDATE_MODELS, totals)
        },
        "candidate_mae": {
            name: float(error / known.size) for name, error in zip(CANDIDATE_MODELS, totals)
        },
        "benchmark": {
            "model": TRAILING_MEAN_MODEL,
            "wape": float(benchmark_error / total_demand) if total_demand else None,
            "mae": float(benchmark_error / known.size),
        },
    }
    horizon_diagnostics = (
        {"protection_weeks": horizons[0]} if lead_weeks_by_sku is None
        else {"protection_weeks_by_sku": protection_weeks_by_sku}
    )
    diagnostics = {
        "selection": selection,
        "nominal_coverage": NOMINAL_COVERAGE,
        "calibration_weeks": calibration_weeks,
        "minimum_segment_residuals": MIN_CALIBRATION_RESIDUALS,
        **horizon_diagnostics,
        "policy_quantiles": list(policy_quantiles),
        "protection_quantile_metrics": _protection_diagnostics(backtest, winner, policy_quantiles),
        "buffered_baseline_quantile_metrics": _protection_diagnostics(
            backtest, TRAILING_MEAN_MODEL, policy_quantiles
        ),
    }
    return ForecastResult(backtest, current, _metric_rows(backtest), winner, diagnostics, planning_model)
