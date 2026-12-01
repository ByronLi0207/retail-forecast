"""Weekly periodic replenishment and a matched lost-sales replay."""

from __future__ import annotations

import math
from dataclasses import dataclass
from numbers import Integral

import numpy as np
import pandas as pd

from .forecast import DEFAULT_POLICY_QUANTILES, ForecastResult


SERVICE_QUANTILES = DEFAULT_POLICY_QUANTILES
BASELINE_LOOKBACK = 4


@dataclass
class InventoryResult:
    policies: pd.DataFrame
    recommendations: pd.DataFrame
    settings: dict[str, object]


def order_quantity(target_stock: int, on_hand: int, on_order: int) -> int:
    """Bring inventory position up to the target, using whole units."""
    amounts = (target_stock, on_hand, on_order)
    if any(isinstance(value, bool) or not isinstance(value, Integral) or value < 0 for value in amounts):
        raise ValueError("Target stock, on-hand and on-order quantities must be nonnegative whole units")
    return max(0, int(target_stock) - int(on_hand) - int(on_order))


def _target_column(quantile: float) -> str:
    return f"protection_q{round(100 * quantile)}"


def _unit_array(values: pd.DataFrame | pd.Series, label: str, *, round_up: bool = False) -> np.ndarray:
    try:
        units = values.to_numpy(dtype=float)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must contain numeric units") from exc
    if np.any(~np.isfinite(units)) or np.any(units < 0) or np.any(units >= 2**63):
        raise ValueError(f"{label} must contain finite, nonnegative units in the supported range")
    if not round_up and np.any(units != np.floor(units)):
        raise ValueError(f"{label} must contain whole units")
    return np.ceil(units).astype(np.int64)


def _replay(
    demand: np.ndarray,
    targets: np.ndarray,
    opening: np.ndarray,
    lead_weeks: int,
    holding_cost: float,
    shortage_cost: float,
) -> dict[str, int | float | None]:
    on_hand = opening.copy()
    on_order = np.zeros_like(opening)
    inbound = np.zeros((demand.shape[0] + lead_weeks, demand.shape[1]), dtype=np.int64)
    units = int(demand.sum())
    lost_units = stockout_weeks = unit_weeks = ordered_units = 0

    for week, (actual, target) in enumerate(zip(demand, targets)):
        on_hand += inbound[week]
        on_order -= inbound[week]
        order = np.maximum(target - on_hand - on_order, 0)
        inbound[week + lead_weeks] = order
        on_order += order
        lost = np.maximum(actual - on_hand, 0)
        on_hand = np.maximum(on_hand - actual, 0)
        lost_units += int(lost.sum())
        stockout_weeks += int(np.count_nonzero(lost))
        unit_weeks += int(on_hand.sum())
        ordered_units += int(order.sum())

    holding = unit_weeks * holding_cost
    shortage = lost_units * shortage_cost
    return {
        "units": units,
        "lost_units": lost_units,
        "sku_weeks": int(demand.size),
        "stockout_sku_weeks": stockout_weeks,
        "stockout_rate": stockout_weeks / demand.size,
        "lost_unit_rate": lost_units / units if units else None,
        "holding_unit_weeks": unit_weeks,
        "holding_cost": holding,
        "shortage_cost": shortage,
        "total_cost": holding + shortage,
        "ordered_units": ordered_units,
        "ending_on_hand_units": int(on_hand.sum()),
        "ending_on_order_units": int(on_order.sum()),
    }


def _recommend(
    current: pd.DataFrame,
    prior_mean: pd.DataFrame,
    quantile: float,
    inventory: pd.DataFrame | None,
) -> pd.DataFrame:
    snapshot = current.set_index("sku", verify_integrity=True).sort_index()
    targets = _unit_array(snapshot[_target_column(quantile)], "Current protection targets", round_up=True)
    assumed = prior_mean.loc[snapshot["week"].iloc[0]].reindex(snapshot.index)
    recommendations = pd.DataFrame(
        {
            "reorder_point": targets,
            "target_stock": targets,
            "on_hand": _unit_array(assumed, "Current four-week sales history", round_up=True),
            "on_order": 0,
            "inventory_source": "assumed",
        },
        index=snapshot.index,
    )
    if inventory is not None:
        provided = inventory.set_index("sku", verify_integrity=True)[["on_hand", "on_order"]]
        provided = pd.DataFrame(_unit_array(provided, "Inventory input"), index=provided.index, columns=provided.columns)
        matched = recommendations.index.intersection(provided.index)
        recommendations.loc[matched, ["on_hand", "on_order"]] = provided.loc[matched]
        recommendations.loc[matched, "inventory_source"] = "provided"
    recommendations["order_quantity"] = [
        order_quantity(target, on_hand, on_order)
        for target, on_hand, on_order in recommendations[["target_stock", "on_hand", "on_order"]].itertuples(
            index=False, name=None
        )
    ]
    return recommendations.reset_index()


def run_inventory(
    panel: pd.DataFrame,
    forecast: ForecastResult,
    *,
    lead_weeks: int = 1,
    service_quantile: float = 0.85,
    holding_cost: float = 0.08,
    shortage_cost: float = 1.50,
    inventory: pd.DataFrame | None = None,
) -> InventoryResult:
    """Replay all policies over the same weeks and recommend current buy quantities.

    Forecast targets are quantiles of demand over the entire protection window
    (supplier lead time plus one week between reviews). Orders arrive before
    demand in the due week. Unfilled units leave the system as lost sales.
    """
    if isinstance(lead_weeks, bool) or not isinstance(lead_weeks, Integral) or lead_weeks < 1:
        raise ValueError("lead_weeks must be a positive whole number")
    if service_quantile not in SERVICE_QUANTILES:
        raise ValueError(f"service_quantile must be one of {SERVICE_QUANTILES}")
    if any(not math.isfinite(cost) or cost < 0 for cost in (holding_cost, shortage_cost)):
        raise ValueError("Holding and shortage cost rates must be finite and nonnegative")
    protection_weeks = int(lead_weeks) + 1
    forecast_horizon = getattr(forecast, "diagnostics", {}).get("protection_weeks")
    if forecast_horizon is not None and forecast_horizon != protection_weeks:
        raise ValueError("The forecast protection horizon must equal supplier lead time plus one review week")

    replay = forecast.backtest.loc[forecast.backtest["model"].eq(forecast.model)]
    current = forecast.current.loc[forecast.current["model"].eq(forecast.model)]
    if replay.empty or current["week"].nunique() != 1:
        raise ValueError("The selected forecast model needs historical rows and one current origin")
    target_columns = {_target_column(quantile) for quantile in SERVICE_QUANTILES}
    if not target_columns.issubset(replay.columns) or not target_columns.issubset(current.columns):
        raise ValueError("Forecasts must include protection targets for all inventory policy quantiles")

    observed = replay.pivot(index="week", columns="sku", values="actual").sort_index()
    weeks = observed.index
    if not weeks.equals(pd.date_range(weeks[0], weeks[-1], freq="W-MON", name="week")):
        raise ValueError("Replay weeks must be contiguous Mondays")
    current_week = current["week"].iloc[0]
    if current_week <= weeks[-1] or current_week.dayofweek != 0:
        raise ValueError("The current origin must be a Monday after the replay")

    weekly_sales = panel.pivot(index="week", columns="sku", values="units").sort_index()
    demand = _unit_array(observed, "Observed replay demand")
    panel_demand = weekly_sales.reindex(index=weeks, columns=observed.columns)
    if not np.array_equal(demand, _unit_array(panel_demand, "Sales in the replay panel")):
        raise ValueError("Forecast actuals must match sales in the replay panel")

    calendar = pd.date_range(weekly_sales.index[0], current_week, freq="W-MON")
    prior_mean = weekly_sales.reindex(calendar).rolling(BASELINE_LOOKBACK).mean().shift(1)
    baseline_weekly_mean = prior_mean.reindex(index=weeks, columns=observed.columns)
    baseline_targets = _unit_array(
        baseline_weekly_mean * protection_weeks, "Baseline four-week sales history", round_up=True
    )
    opening = baseline_targets[0]
    baseline = _replay(demand, baseline_targets, opening, lead_weeks, holding_cost, shortage_cost)
    rows = [{"policy": "baseline", "quantile": None, **baseline}]
    for quantile in SERVICE_QUANTILES:
        targets = replay.pivot(index="week", columns="sku", values=_target_column(quantile))
        targets = targets.reindex_like(observed)
        target_units = _unit_array(targets, f"Protection targets at {quantile:.0%}", round_up=True)
        metrics = _replay(demand, target_units, opening, lead_weeks, holding_cost, shortage_cost)
        rows.append({"policy": "forecast", "quantile": quantile, **metrics})

    policies = pd.DataFrame(rows)
    # All rows face identical demand, so comparing lost counts also compares lost-unit rates.
    costs = policies["holding_cost"].to_numpy()
    losses = policies["lost_units"].to_numpy()
    policies["pareto"] = [
        not np.any((costs <= cost) & (losses <= loss) & ((costs < cost) | (losses < loss)))
        for cost, loss in zip(costs, losses)
    ]
    recommendations = _recommend(current, prior_mean, service_quantile, inventory)
    settings = {
        "lead_weeks": int(lead_weeks),
        "review_weeks": 1,
        "protection_weeks": protection_weeks,
        "baseline_lookback_weeks": BASELINE_LOOKBACK,
        "service_quantile": float(service_quantile),
        "holding_cost_per_unit_week": float(holding_cost),
        "shortage_cost_per_unit": float(shortage_cost),
        "currency": "GBP",
        "start_week": weeks[0].date().isoformat(),
        "end_week": weeks[-1].date().isoformat(),
        "current_week": current_week.date().isoformat(),
        "opening_on_hand_units": int(opening.sum()),
        "opening_on_order_units": 0,
    }
    return InventoryResult(policies, recommendations, settings)
