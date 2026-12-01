"""Replay fixed Q85 policies on two earlier, disjoint UCI calendar blocks."""

import argparse
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from retail_forecast.data import prepare_data, read_workbook
from retail_forecast.forecast import SEGMENTS, TRAILING_MEAN_MODEL, run_forecast
from retail_forecast.inventory import run_inventory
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
    return round(float(value), 8) if math.isfinite(value) else None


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
    matched = replay.policies.loc[replay.policies["quantile"].eq(SERVICE_QUANTILE)].set_index("policy")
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
        "q85_cost_difference_forecast_minus_buffered_gbp": round(
            costs["forecast"]["total_cost_gbp"] - costs["buffered_baseline"]["total_cost_gbp"], 2
        ),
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
    }
    content = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    if arguments.output is None:
        print(content, end="")
    else:
        arguments.output.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main()
