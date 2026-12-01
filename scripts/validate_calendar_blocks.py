"""Replay and compare replenishment policies on two earlier, disjoint UCI blocks."""

import argparse
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from retail_forecast.data import prepare_data, read_workbook
from retail_forecast.forecast import SEGMENTS, TRAILING_MEAN_MODEL, run_forecast
from retail_forecast.inventory import PLANNING_POLICIES, SERVICE_QUANTILES, run_inventory
from retail_forecast.source import SOURCE_SHA256, SOURCE_URL, extract_workbook, get_archive


PREFIX_ENDS = ("2011-04-18", "2011-08-15")
MAIN_TEST_START = "2011-08-15"
CALIBRATION_WEEKS = TEST_WEEKS = 16
SKUS_PER_SEGMENT = 80
LEAD_WEEKS = 1
SERVICE_QUANTILE = 0.85
HOLDING_COST = 0.08
SHORTAGE_COST = 1.50


def _rate(value):
    return round(float(value), 8) if value is not None and math.isfinite(value) else None


def _paired_point_metrics(forecast):
    rows = []
    benchmark = forecast.backtest.loc[forecast.backtest["model"].eq(TRAILING_MEAN_MODEL)]
    scores = forecast.metrics.set_index(["model", "segment"])
    for segment in ("all", *SEGMENTS):
        observations = benchmark if segment == "all" else benchmark.loc[benchmark["segment"].eq(segment)]
        if observations.empty:
            continue
        forecast_wape = scores.loc[(forecast.model, segment), "wape"]
        benchmark_wape = scores.loc[(TRAILING_MEAN_MODEL, segment), "wape"]
        rows.append({
            "segment": segment,
            "skus": int(observations["sku"].nunique()),
            "sku_weeks": len(observations),
            "observed_units": int(observations["actual"].sum()),
            "forecast_wape": _rate(forecast_wape),
            "trailing_mean_wape": _rate(benchmark_wape),
            "wape_difference_forecast_minus_trailing_mean": _rate(forecast_wape - benchmark_wape),
        })
    return rows


def _evaluate_block(raw, first_excluded_date):
    prefix = raw.loc[raw["date"].lt(pd.Timestamp(first_excluded_date))]
    prepared = prepare_data(
        prefix,
        calibration_weeks=CALIBRATION_WEEKS,
        test_weeks=TEST_WEEKS,
        skus_per_segment=SKUS_PER_SEGMENT,
    )
    forecast = run_forecast(
        prepared.panel,
        calibration_weeks=CALIBRATION_WEEKS,
        test_weeks=TEST_WEEKS,
        lead_weeks=LEAD_WEEKS,
    )
    replay = run_inventory(
        prepared.panel,
        forecast,
        lead_weeks=LEAD_WEEKS,
        service_quantile=SERVICE_QUANTILE,
        holding_cost=HOLDING_COST,
        shortage_cost=SHORTAGE_COST,
    )
    calibrated = replay.policies.loc[replay.policies["policy"].isin(PLANNING_POLICIES)]
    policy_grid = [
        {
            "policy": row.policy,
            "quantile": row.quantile,
            "lost_units": row.lost_units,
            "lost_unit_rate": _rate(row.lost_unit_rate),
            "holding_cost_gbp": round(row.holding_cost, 2),
            "total_cost_gbp": round(row.total_cost, 2),
        }
        for row in calibrated.itertuples(index=False)
    ]
    matched = calibrated.loc[calibrated["quantile"].eq(SERVICE_QUANTILE)].set_index("policy")
    costs = {}
    for policy in ("forecast", "buffered_baseline"):
        row = matched.loc[policy]
        costs[policy] = {
            "lost_unit_rate": _rate(row["lost_unit_rate"]),
            "holding_cost_gbp": round(float(row["holding_cost"]), 2),
            "total_cost_gbp": round(float(row["total_cost"]), 2),
        }
    return {
        "first_excluded_source_date": first_excluded_date,
        "training_end": prepared.audit["selection_end"],
        "calibration_start": forecast.diagnostics["selection"]["start"],
        "calibration_end": forecast.diagnostics["selection"]["end"],
        "test_start": replay.settings["start_week"],
        "test_end": replay.settings["end_week"],
        "forecast_model": forecast.model,
        "paired_point_metrics": _paired_point_metrics(forecast),
        "opening_on_hand_units": replay.settings["opening_on_hand_units"],
        "matched_q85_policy_costs": costs,
        "policy_grid": policy_grid,
        "q85_cost_difference_forecast_minus_buffered_gbp": round(
            costs["forecast"]["total_cost_gbp"] - costs["buffered_baseline"]["total_cost_gbp"], 2
        ),
    }


def _policy_development(blocks):
    observed_units = sum(block["paired_point_metrics"][0]["observed_units"] for block in blocks)
    grouped = {}
    for block in blocks:
        for row in block["policy_grid"]:
            grouped.setdefault((row["policy"], row["quantile"]), []).append(row)

    ranked = []
    for policy in PLANNING_POLICIES:
        for quantile in SERVICE_QUANTILES:
            rows = grouped[(policy, quantile)]
            if len(rows) != len(blocks):
                raise ValueError("Every development block needs the same complete policy grid.")
            lost_units = sum(row["lost_units"] for row in rows)
            holding_cents = sum(round(row["holding_cost_gbp"] * 100) for row in rows)
            total_cents = sum(round(row["total_cost_gbp"] * 100) for row in rows)
            ranked.append({
                "policy": policy,
                "quantile": quantile,
                "blocks": len(rows),
                "observed_units": observed_units,
                "lost_units": lost_units,
                "lost_unit_rate": _rate(lost_units / observed_units) if observed_units else None,
                "holding_cost_gbp": holding_cents / 100,
                "total_cost_gbp": total_cents / 100,
            })
    ranked.sort(key=lambda row: (
        row["total_cost_gbp"], row["lost_units"], row["quantile"], row["policy"],
    ))
    candidate = ranked[0]
    return {
        "status": "retrospective_development",
        "ranking_rule": (
            "Rank by total modeled cost summed across the two development blocks. Break ties "
            "by fewer unmet units, then lower quantile, then alphabetical policy code."
        ),
        "ranked_candidates": ranked,
        "candidate_for_later_validation": {
            "policy": candidate["policy"], "quantile": candidate["quantile"],
        },
        "configured_default": {"policy": "forecast", "quantile": SERVICE_QUANTILE},
        "prospective_validation_protocol": [
            "Before viewing an unseen 16-week sales block, record its dates, the code version, "
            "the candidate family and quantile above, and the fixed comparison policies.",
            "Freeze cohort eligibility, calibration settings, lead time, costs and opening-stock "
            "rules using information available before the block. For the forecast family, freeze "
            "the calibration-only model selector and allow only chronological updates.",
            "Replay the frozen candidate, configured default and other family at the candidate "
            "quantile on identical sales and opening stock. Publish holding cost, unmet-unit "
            "rate and total cost together. Keep the chosen policies fixed for that report.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=Path(".cache/data"))
    parser.add_argument("--output", type=Path, help="Write JSON here instead of standard output.")
    arguments = parser.parse_args()
    archive = get_archive(arguments.cache)
    with TemporaryDirectory(prefix=".calendar-", dir=arguments.cache) as temporary:
        raw = read_workbook(extract_workbook(archive, Path(temporary)))

    blocks = [_evaluate_block(raw, end) for end in PREFIX_ENDS]
    if not blocks[0]["test_end"] < blocks[1]["test_start"] <= blocks[1]["test_end"] < MAIN_TEST_START:
        raise ValueError("The exploratory evaluation blocks must be disjoint and precede the main holdout.")
    payload = {
        "dataset": "UCI Online Retail II",
        "source_archive_url": SOURCE_URL,
        "source_archive_sha256": SOURCE_SHA256,
        "status": "retrospective",
        "interpretation": (
            "Two earlier blocks added after the main benchmark was inspected. Each cohort and model "
            "are selected using only data available before its test period. The Q85 comparison and "
            "cost rates are fixed across blocks. These blocks provide retrospective evidence."
        ),
        "calibration_weeks": CALIBRATION_WEEKS,
        "test_weeks_per_block": TEST_WEEKS,
        "sku_limit_per_segment": SKUS_PER_SEGMENT,
        "lead_weeks": LEAD_WEEKS,
        "review_weeks": 1,
        "service_quantile": SERVICE_QUANTILE,
        "holding_cost_gbp_per_unit_week": HOLDING_COST,
        "shortage_cost_gbp_per_unit": SHORTAGE_COST,
        "main_test_start": MAIN_TEST_START,
        "blocks": blocks,
        "policy_development": _policy_development(blocks),
    }
    content = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    if arguments.output is None:
        print(content, end="")
    else:
        arguments.output.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main()
