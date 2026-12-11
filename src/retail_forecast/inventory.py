"""Weekly periodic replenishment and a matched lost-sales replay."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from numbers import Integral

import numpy as np
import pandas as pd

from .forecast import DEFAULT_POLICY_QUANTILES, TRAILING_MEAN_MODEL, TRAILING_MEAN_WEEKS, ForecastResult


SERVICE_QUANTILES = DEFAULT_POLICY_QUANTILES
BASELINE_LOOKBACK = TRAILING_MEAN_WEEKS
PLANNING_POLICIES = ("forecast", "buffered_baseline")


@dataclass
class InventoryResult:
    policies: pd.DataFrame
    recommendations: pd.DataFrame
    settings: dict[str, object]
    weekly: dict[tuple[str, float | None], list[dict]] = field(default_factory=dict)


@dataclass(frozen=True)
class _OpeningReceipts:
    arrivals: np.ndarray
    outstanding: np.ndarray
    eligible_future_arrivals: np.ndarray


def order_quantity(target_stock: int, on_hand: int, on_order: int) -> int:
    """Bring inventory position up to the target, using whole units."""
    amounts = (target_stock, on_hand, on_order)
    if any(isinstance(value, bool) or not isinstance(value, Integral) or value < 0 for value in amounts):
        raise ValueError("Target stock, on-hand and on-order quantities must be nonnegative whole units")
    return max(0, int(target_stock) - int(on_hand) - int(on_order))


def apply_order_constraints(raw_quantity: int, pack_size: int, minimum_order_quantity: int) -> int:
    """Round a positive shortfall up to the smallest supplier-accepted quantity."""
    amounts = (raw_quantity, pack_size, minimum_order_quantity)
    if any(isinstance(value, bool) or not isinstance(value, Integral) or value < 0 for value in amounts):
        raise ValueError("Raw order quantity, pack size and minimum order quantity must be nonnegative whole units.")
    if pack_size == 0:
        raise ValueError("Pack size must be positive.")
    raw_quantity, pack_size, minimum_order_quantity = map(int, amounts)
    if raw_quantity == 0:
        return 0
    required = max(raw_quantity, minimum_order_quantity)
    return ((required + pack_size - 1) // pack_size) * pack_size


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
    lead_weeks: np.ndarray,
    holding_cost: float,
    shortage_cost: float,
    fixed: _OpeningReceipts | None = None,
    weekly: list[dict] | None = None,
) -> dict[str, int | float | None]:
    on_hand = opening.copy()
    on_order = np.zeros_like(opening)
    inbound = np.zeros((demand.shape[0] + int(lead_weeks.max()), demand.shape[1]), dtype=np.int64)
    sku_columns = np.arange(demand.shape[1])
    units = int(demand.sum())
    lost_units = stockout_weeks = unit_weeks = ordered_units = 0
    remaining = fixed.outstanding.copy() if fixed is not None else None

    for week, (actual, target) in enumerate(zip(demand, targets)):
        on_hand += inbound[week]
        on_order -= inbound[week]
        position = on_hand + on_order
        if remaining is not None:
            arrived = fixed.arrivals[week]
            on_hand += arrived
            remaining -= arrived
            position += arrived + fixed.eligible_future_arrivals[week]
        order = np.maximum(target - position, 0)
        inbound[week + lead_weeks, sku_columns] = order
        on_order += order
        lost = np.maximum(actual - on_hand, 0)
        on_hand = np.maximum(on_hand - actual, 0)
        week_lost, week_held = int(lost.sum()), int(on_hand.sum())
        lost_units += week_lost
        stockout_weeks += int(np.count_nonzero(lost))
        unit_weeks += week_held
        ordered_units += int(order.sum())
        if weekly is not None:
            weekly.append({"unmet_units": week_lost, "total_cost": week_lost * shortage_cost + week_held * holding_cost})

    holding = unit_weeks * holding_cost
    shortage = lost_units * shortage_cost
    total_cost = holding + shortage
    if not math.isfinite(total_cost):
        raise ValueError("Replay cost exceeds the numeric range. Use smaller --holding-cost or --shortage-cost rates.")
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
        "total_cost": total_cost,
        "ordered_units": ordered_units,
        "ending_on_hand_units": int(on_hand.sum()),
        "ending_on_order_units": int(on_order.sum()) + (int(remaining.sum()) if remaining is not None else 0),
    }


def _replay_targets(demand, targets, opening, lead_weeks, holding_cost, shortage_cost, *, fixed=None, weekly=None):
    return {
        policy: _replay(
            demand, levels, opening, lead_weeks, holding_cost, shortage_cost, fixed,
            weekly.setdefault(policy, []) if weekly is not None else None,
        )
        for policy, levels in targets.items()
    }


def _dated_receipts(receipts, weeks, skus, lead_weeks):
    if receipts.empty:
        return None
    due = pd.to_datetime(receipts["due_week"])
    if due.isna().any() or due.dt.normalize().ne(due).any() or due.dt.dayofweek.ne(0).any() or due.le(weeks[0]).any():
        raise ValueError("Opening receipts need Monday due dates after the opening stock review")
    if receipts["sku"].isna().any() or not set(receipts["sku"]).issubset(skus):
        raise ValueError("Opening receipts must belong to replay SKUs")
    units = _unit_array(receipts["units"], "Opening receipts")
    schedule = receipts.assign(due_week=due, units=units)
    if schedule.duplicated(["sku", "due_week"]).any():
        raise ValueError("Opening receipts must be unique for each SKU and due week")
    outstanding = schedule.groupby("sku")["units"].sum().reindex(skus, fill_value=0).to_numpy(dtype=np.int64)
    calendar = pd.date_range(weeks[0], periods=len(weeks) + int(lead_weeks.max()), freq="W-MON")
    arrivals = schedule.pivot(index="due_week", columns="sku", values="units")
    arrivals = arrivals.reindex(index=calendar, columns=skus).fillna(0).to_numpy(dtype=np.int64)
    # Exclude today's arrivals, which the replay already counts as on hand.
    cumulative = arrivals.cumsum(axis=0)
    reviews = np.arange(len(weeks))[:, None]
    closing_weeks = reviews + lead_weeks
    eligible_future_arrivals = cumulative[closing_weeks, np.arange(len(skus))] - cumulative[:len(weeks)]
    return _OpeningReceipts(arrivals, outstanding, eligible_future_arrivals)


def _cost_sensitivity(
    demand, targets, opening, lead_weeks, holding_cost, shortage_cost, service_quantile, primary, fixed,
):
    scenarios = (
        ("low_shortage_cost", 0.5, 0, 100),
        ("high_shortage_cost", 2.0, 0, 100),
        ("terminal_holding_week", 1.0, 1, 100),
        ("lower_opening_stock", 1.0, 0, 80),
        ("higher_opening_stock", 1.0, 0, 120),
    )
    results = []
    for name, shortage_multiplier, terminal_weeks, opening_percent in scenarios:
        scenario_opening = opening
        replays = primary
        if opening_percent != 100:
            # Round each SKU to the nearest whole unit within the replay's integer range.
            scenario_opening = np.array([
                min((int(units) * opening_percent + 50) // 100, np.iinfo(np.int64).max)
                for units in opening
            ], dtype=np.int64)
            replays = _replay_targets(
                demand, targets, scenario_opening, lead_weeks, holding_cost, shortage_cost, fixed=fixed,
            )
        shortage_rate = float(shortage_cost * shortage_multiplier)
        costs = {
            policy: (
                (replay["holding_unit_weeks"] + terminal_weeks * replay["ending_on_hand_units"])
                * holding_cost
                + replay["lost_units"] * shortage_rate
            )
            for policy, replay in replays.items()
        }
        if any(not math.isfinite(cost) for cost in costs.values()):
            raise ValueError(
                f"Replay cost exceeds the numeric range in {name}. Use smaller --holding-cost or --shortage-cost rates."
            )
        # Keep the first policy in published replay order if modeled costs tie.
        lowest_policy, lowest_quantile = min(costs, key=costs.get)
        results.append({
            "scenario": name,
            "opening_on_hand_units": sum(map(int, scenario_opening)),
            "opening_on_hand_multiplier": opening_percent / 100,
            "shortage_cost_per_unit": shortage_rate,
            "terminal_holding_weeks": terminal_weeks,
            "lowest_cost_policy": lowest_policy,
            "lowest_cost_quantile": lowest_quantile,
            "lowest_total_cost": float(costs[(lowest_policy, lowest_quantile)]),
            "forecast_total_cost": float(costs[("forecast", service_quantile)]),
            "buffered_baseline_total_cost": float(costs[("buffered_baseline", service_quantile)]),
        })
    return results


def _recommend(
    current: pd.DataFrame,
    prior_mean: pd.DataFrame,
    quantile: float,
    inventory: pd.DataFrame | None,
    ordering_constraints: pd.DataFrame | None,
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
    if ordering_constraints is not None:
        constraints = ordering_constraints.set_index("sku", verify_integrity=True)
        recommendations = recommendations.rename(columns={"order_quantity": "raw_order_quantity"})
        recommendations["pack_size"] = constraints["pack_size"].reindex(recommendations.index, fill_value=1)
        recommendations["minimum_order_quantity"] = constraints["minimum_order_quantity"].reindex(
            recommendations.index, fill_value=0,
        )
        fields = ["raw_order_quantity", "pack_size", "minimum_order_quantity"]
        recommendations["order_quantity"] = [
            apply_order_constraints(*row) for row in recommendations[fields].itertuples(index=False, name=None)
        ]
    return recommendations.reset_index()


def run_inventory(
    panel: pd.DataFrame,
    forecast: ForecastResult,
    *,
    lead_weeks: int = 1,
    lead_weeks_by_sku: dict[str, int] | None = None,
    service_quantile: float = 0.85,
    holding_cost: float = 0.08,
    shortage_cost: float = 1.50,
    inventory: pd.DataFrame | None = None,
    planning_policy: str = "forecast",
    ordering_constraints: pd.DataFrame | None = None,
    opening_inventory: pd.DataFrame | None = None,
    opening_receipts: pd.DataFrame | None = None,
    capture_weekly: bool = False,
) -> InventoryResult:
    """Replay all policies over the same weeks and recommend current buy quantities.

    Both calibrated policies use quantiles of demand over the entire protection
    window (supplier lead time plus one week between reviews). The unbuffered
    baseline uses the trailing mean times that window length. Orders arrive
    before demand in the due week. Unfilled units count as lost sales.
    When supplied, per-SKU lead times must cover every modeled SKU and match
    the protection horizons used to build the forecast.
    The planning policy controls current recommendations and leaves the replay unchanged.
    Supplier pack sizes and minimums apply to current recommendations.
    Opening inventory overrides the replay's assumed on-hand stock for every SKU.
    Frozen receipts arrive on their scheduled Mondays. Only receipts inside each
    review's protection window reduce new orders before they arrive.
    """
    if isinstance(lead_weeks, bool) or not isinstance(lead_weeks, Integral) or lead_weeks < 1:
        raise ValueError("lead_weeks must be a positive whole number")
    if service_quantile not in SERVICE_QUANTILES:
        raise ValueError(f"service_quantile must be one of {SERVICE_QUANTILES}")
    if planning_policy not in PLANNING_POLICIES:
        raise ValueError(f"planning_policy must be one of {PLANNING_POLICIES}")
    if any(not math.isfinite(cost) or cost < 0 for cost in (holding_cost, shortage_cost)):
        raise ValueError("Holding and shortage cost rates must be finite and nonnegative")
    protection_weeks = int(lead_weeks) + 1
    diagnostics = getattr(forecast, "diagnostics", {})
    forecast_horizon = diagnostics.get("protection_weeks")
    if lead_weeks_by_sku is None and "protection_weeks_by_sku" in diagnostics:
        raise ValueError("Supply per-SKU lead times for a forecast with per-SKU protection horizons")
    if lead_weeks_by_sku is None and forecast_horizon is not None and forecast_horizon != protection_weeks:
        raise ValueError("The forecast protection horizon must equal supplier lead time plus one review week")

    replay = forecast.backtest.loc[forecast.backtest["model"].eq(forecast.model)]
    buffered = forecast.backtest.loc[forecast.backtest["model"].eq(TRAILING_MEAN_MODEL)]
    planning_model = TRAILING_MEAN_MODEL
    if planning_policy == "forecast":
        planning_model = getattr(forecast, "planning_model", None) or forecast.model
    current = forecast.current.loc[forecast.current["model"].eq(planning_model)]
    if replay.empty or current["week"].nunique() != 1:
        raise ValueError("The selected forecast needs historical rows and the planning model needs one current origin")
    target_columns = {_target_column(quantile) for quantile in SERVICE_QUANTILES}
    if not target_columns.issubset(replay.columns) or not target_columns.issubset(current.columns):
        raise ValueError("Forecasts must include protection targets for all inventory policy quantiles")

    observed = replay.pivot(index="week", columns="sku", values="actual").sort_index()
    benchmark_observed = buffered.pivot(index="week", columns="sku", values="actual").sort_index()
    if not benchmark_observed.equals(observed):
        raise ValueError("The trailing mean benchmark must match the selected model's replay actuals")
    if lead_weeks_by_sku is None:
        replay_lead_weeks = np.full(len(observed.columns), lead_weeks, dtype=np.intp)
    else:
        if set(lead_weeks_by_sku) != set(observed.columns) or set(lead_weeks_by_sku) != set(current["sku"]):
            raise ValueError("Lead times must cover exactly the modeled SKU set")
        lead_times = [lead_weeks_by_sku[sku] for sku in observed.columns]
        if any(isinstance(lead, bool) or not isinstance(lead, Integral) or lead < 1 for lead in lead_times):
            raise ValueError("Per-SKU lead times must be positive whole numbers")
        lead_weeks_by_sku = dict(zip(observed.columns, map(int, lead_times)))
        expected_horizons = {sku: lead + 1 for sku, lead in lead_weeks_by_sku.items()}
        if diagnostics.get("protection_weeks_by_sku") != expected_horizons:
            raise ValueError("Each forecast protection horizon must equal that SKU's lead time plus one review week")
        replay_lead_weeks = np.array(lead_times, dtype=np.intp)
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
        baseline_weekly_mean * (replay_lead_weeks + 1), "Baseline four-week sales history", round_up=True
    )
    opening = baseline_targets[0]
    fixed = None
    if opening_receipts is not None and opening_inventory is None:
        raise ValueError("Opening receipts require a dated opening inventory snapshot")
    if opening_inventory is not None:
        provided = opening_inventory.set_index("sku", verify_integrity=True)["on_hand"]
        if set(provided.index) != set(observed.columns):
            raise ValueError("Opening inventory must cover exactly the replay SKU set")
        opening = _unit_array(provided.reindex(observed.columns), "Opening inventory")
        if opening_receipts is not None:
            fixed = _dated_receipts(opening_receipts, weeks, observed.columns, replay_lead_weeks)
    targets_by_policy = {("baseline", None): baseline_targets}
    for policy, history in (("forecast", replay), ("buffered_baseline", buffered)):
        for quantile in SERVICE_QUANTILES:
            targets = history.pivot(index="week", columns="sku", values=_target_column(quantile))
            targets_by_policy[(policy, quantile)] = _unit_array(
                targets.reindex_like(observed), f"{policy} protection targets at {quantile:.0%}", round_up=True
            )

    weekly = {} if capture_weekly else None
    primary = _replay_targets(
        demand, targets_by_policy, opening, replay_lead_weeks, holding_cost, shortage_cost, fixed=fixed, weekly=weekly,
    )
    rows = [
        {"policy": policy, "quantile": quantile, **metrics}
        for (policy, quantile), metrics in primary.items()
    ]
    policies = pd.DataFrame(rows)
    # Compare exact counts. Holding costs tie across all policies when the rate is zero.
    holdings = policies["holding_unit_weeks"].to_numpy()
    if holding_cost == 0:
        holdings = np.zeros_like(holdings)
    losses = policies["lost_units"].to_numpy()
    policies["pareto"] = [
        not np.any((holdings <= held) & (losses <= loss) & ((holdings < held) | (losses < loss)))
        for held, loss in zip(holdings, losses)
    ]
    recommendations = _recommend(current, prior_mean, service_quantile, inventory, ordering_constraints)
    settings = {
        "lead_weeks": int(lead_weeks),
        "review_weeks": 1,
        "protection_weeks": protection_weeks,
        "baseline_lookback_weeks": BASELINE_LOOKBACK,
        "service_quantile": float(service_quantile),
        "planning_policy": planning_policy,
        "planning_model": planning_model,
        "holding_cost_per_unit_week": float(holding_cost),
        "shortage_cost_per_unit": float(shortage_cost),
        "currency": "GBP",
        "start_week": weeks[0].date().isoformat(),
        "end_week": weeks[-1].date().isoformat(),
        "current_week": current_week.date().isoformat(),
        "opening_on_hand_units": int(opening.sum()),
        "opening_on_order_units": int(fixed.outstanding.sum()) if fixed is not None else 0,
        "cost_sensitivity": _cost_sensitivity(
            demand, targets_by_policy, opening, replay_lead_weeks, holding_cost, shortage_cost,
            service_quantile, primary, fixed,
        ),
    }
    if lead_weeks_by_sku is not None:
        settings.update(lead_weeks=None, protection_weeks=None, lead_weeks_by_sku=lead_weeks_by_sku)
    return InventoryResult(policies, recommendations, settings, weekly or {})
