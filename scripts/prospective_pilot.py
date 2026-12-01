"""Freeze a retailer pilot on known weeks, then evaluate a separate held-out CSV."""

import argparse
from datetime import UTC, datetime
import hashlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from retail_forecast import data, forecast, inventory
from retail_forecast.source import sha256_file


SCHEMA_VERSION = 3


def _code_fingerprints():
    components = {"pilot": __file__, "data": data.__file__, "forecast": forecast.__file__, "inventory": inventory.__file__}
    return {name: sha256_file(Path(path)) for name, path in components.items()}


def _dependency_versions():
    return {name: version(name) for name in ("numpy", "pandas", "scikit-learn", "scipy", "threadpoolctl")}


def _encode(payload):
    return (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _write_new(path, content):
    with TemporaryDirectory(prefix=".pilot-", dir=path.parent) as temporary:
        staged = Path(temporary) / "complete.json"
        staged.write_bytes(content)
        os.link(staged, path)


def _validate_availability(path, sales, skus, label, expected_hash=None):
    name = f"{label} availability"
    frame = data.read_csv_fields(path, ("sku", "week", "status"), name)
    digest = frame.attrs["sha256"]
    if expected_hash is not None and digest != expected_hash:
        raise ValueError(f"{name} differs from the frozen file.")
    frame["week"] = data._monday_dates(frame["week"])
    status = frame["status"].str.strip().str.lower()
    if not status.isin(("available", "unavailable")).all():
        raise ValueError(f"{name} status must be available or unavailable.")
    if frame.duplicated(["sku", "week"]).any():
        raise ValueError(f"{name} needs a unique status for each SKU and week.")

    pairs = pd.MultiIndex.from_frame(frame[["sku", "week"]])
    all_sales = pd.MultiIndex.from_frame(sales[["sku", "week"]])
    if not pairs.difference(all_sales).empty:
        raise ValueError(f"{name} contains SKU-weeks outside its sales file.")
    modeled = pd.MultiIndex.from_frame(sales.loc[sales["sku"].isin(skus), ["sku", "week"]])
    missing = modeled.difference(pairs)
    if len(missing):
        raise ValueError(f"{name} has {len(missing)} frozen-cohort SKU-weeks without verified coverage.")
    unavailable = status.eq("unavailable") & frame["sku"].isin(skus)
    if unavailable.any():
        count = int(unavailable.sum())
        raise ValueError(f"{name} identifies {count} censored frozen-cohort SKU-weeks. The comparison is unavailable.")
    return digest


def _cohort(history, weeks, calibration_weeks, limit):
    training = weeks[:-calibration_weeks]
    if len(training) < 16:
        raise ValueError("History needs at least 16 training weeks before the calibration window.")
    initial = history.loc[history["week"].isin(training) & history["units"].gt(0)]
    ranked, _, _ = data._pick_cohort(initial, training, limit)
    if ranked.empty:
        raise ValueError("No SKUs qualify from the pre-calibration training weeks.")
    cohort = ranked[["sku", "segment"]].sort_values("sku").to_dict("records")
    return cohort, training[-1].date().isoformat()


def _with_segments(sales, cohort):
    catalog = pd.DataFrame(cohort)
    return sales.merge(catalog, on="sku", how="inner", validate="many_to_one")


def _monday_index(sales):
    return pd.DatetimeIndex(sales["week"].unique()).sort_values()


def _opening_state(args, panel, skus, review):
    if args.opening_stock is None:
        weekly = panel.pivot(index="week", columns="sku", values="units").sort_index()
        balances = weekly.tail(4).mean().mul(args.lead_weeks + 1)
        return {
            "source": "historical_sales_estimate",
            "as_of": review.date().isoformat(),
            "stock": [{"sku": sku, "on_hand": math.ceil(balances[sku])} for sku in skus],
            "receipts": [],
            "inputs_sha256": {},
        }

    stock = data.read_inventory(args.opening_stock)
    inbound = data.read_inbound(args.opening_inbound)
    if set(stock["sku"]) != set(skus):
        raise ValueError("Opening stock must cover exactly the frozen cohort.")
    if not stock["as_of"].eq(review).all():
        raise ValueError(f"Opening stock as_of must be the first holdout Monday, {review.date().isoformat()}.")
    if not set(inbound["sku"]).issubset(skus):
        raise ValueError("Opening inbound contains SKU codes outside the frozen cohort.")
    if not inbound["due_week"].gt(review).all():
        raise ValueError("Opening inbound must arrive after the first holdout Monday; reconcile receipts already due.")
    receipts = inbound.sort_values(["due_week", "sku"]).copy()
    receipts["due_week"] = receipts["due_week"].dt.strftime("%Y-%m-%d")
    return {
        "source": "provided",
        "as_of": review.date().isoformat(),
        "stock": stock.sort_values("sku")[["sku", "on_hand"]].to_dict("records"),
        "receipts": receipts[["sku", "due_week", "units"]].to_dict("records"),
        "inputs_sha256": {"stock": stock.attrs["sha256"], "inbound": inbound.attrs["sha256"]},
    }


def _freeze(args):
    protection_weeks = args.lead_weeks + 1
    if args.calibration_weeks < max(4, protection_weeks) or args.test_weeks < max(4, protection_weeks):
        raise ValueError("Calibration and test weeks must each be at least four and cover lead time plus review.")
    if args.skus_per_segment < 1:
        raise ValueError("Select a positive number of SKUs per segment.")
    if any(not math.isfinite(value) or value < 0 for value in (args.holding_cost, args.shortage_cost)):
        raise ValueError("Holding and shortage costs must be finite and nonnegative.")
    if (args.opening_stock is None) != (args.opening_inbound is None):
        raise ValueError("Provide both --opening-stock and --opening-inbound, including a header-only ledger if empty.")
    if (args.incumbent_policy is None) != (args.incumbent_quantile is None) or (
        args.opening_stock is not None and args.incumbent_policy is None
    ):
        raise ValueError("Set both --incumbent-policy and --incumbent-quantile for the retailer opening state.")

    history = data.read_weekly_sales(args.history)
    history_hash = history.attrs["sha256"]
    weeks = _monday_index(history)
    cohort, training_end = _cohort(history, weeks, args.calibration_weeks, args.skus_per_segment)
    skus = [record["sku"] for record in cohort]
    availability_hash = _validate_availability(args.history_availability, history, skus, "History")
    panel = _with_segments(history, cohort)
    holdout_start = weeks[-1] + pd.Timedelta(weeks=1)
    holdout_end = weeks[-1] + pd.Timedelta(weeks=args.test_weeks)
    opening = _opening_state(args, panel, skus, holdout_start)
    frozen = forecast.run_forecast(
        panel, calibration_weeks=args.calibration_weeks, test_weeks=0, lead_weeks=args.lead_weeks,
    )
    candidate = args.policy
    comparator = "buffered_baseline" if candidate == "forecast" else "forecast"
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "frozen_at_utc": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "code_sha256": _code_fingerprints(),
        "dependency_versions": _dependency_versions(),
        "history_sha256": history_hash,
        "history_availability_sha256": availability_hash,
        "training_end": training_end,
        "history_start": weeks[0].date().isoformat(),
        "history_end": weeks[-1].date().isoformat(),
        "holdout_start": holdout_start.date().isoformat(),
        "holdout_end": holdout_end.date().isoformat(),
        "cohort": cohort,
        "candidate_policy": candidate,
        "comparator_policy": comparator,
        "incumbent_policy": args.incumbent_policy or "forecast",
        "incumbent_quantile": args.incumbent_quantile if args.incumbent_quantile is not None else 0.85,
        "success_thresholds": {
            "minimum_cost_improvement": args.minimum_cost_improvement,
            "maximum_unmet_unit_rate": args.maximum_unmet_unit_rate,
        },
        "forecast_model": frozen.model,
        "model_selection": frozen.diagnostics["selection"],
        "opening": opening,
        "opening_on_hand_units": sum(row["on_hand"] for row in opening["stock"]),
        "opening_on_order_units": sum(row["units"] for row in opening["receipts"]),
        "settings": {
            "calibration_weeks": args.calibration_weeks,
            "test_weeks": args.test_weeks,
            "skus_per_segment": args.skus_per_segment,
            "lead_weeks": args.lead_weeks,
            "review_weeks": 1,
            "service_quantile": args.service_quantile,
            "holding_cost": args.holding_cost,
            "shortage_cost": args.shortage_cost,
        },
    }
    content = _encode(manifest)
    _write_new(args.manifest, content)
    print(hashlib.sha256(content).hexdigest())


def _read_manifest(path, expected_hash):
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_hash.lower():
        raise ValueError("Manifest fingerprint does not match the independently retained freeze value.")
    manifest = json.loads(content)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported pilot manifest schema.")
    if manifest["code_sha256"] != _code_fingerprints() or manifest["dependency_versions"] != _dependency_versions():
        raise ValueError("Code or dependency versions differ from the frozen pilot.")
    return manifest


def _protection_score(result, model, quantile):
    settled = result.backtest.loc[result.backtest["model"].eq(model)].dropna(subset=["protection_actual"])
    residual = settled["protection_actual"] - settled[forecast._policy_column(quantile)]
    loss = residual.clip(lower=0) * quantile + (-residual.clip(upper=0)) * (1 - quantile)
    return len(settled), float(loss.mean())


def _policy_reports(result, replay, manifest):
    scores = result.metrics.loc[result.metrics["segment"].eq("all")].set_index("model")
    policies = replay.policies.set_index(["policy", "quantile"])
    rows = []
    for role in ("candidate", "comparator", "incumbent"):
        policy = manifest[f"{role}_policy"]
        quantile = manifest["incumbent_quantile"] if role == "incumbent" else manifest["settings"]["service_quantile"]
        model = result.model if policy == "forecast" else forecast.TRAILING_MEAN_MODEL
        row = policies.loc[(policy, quantile)]
        wape = float(scores.loc[model, "wape"])
        count, pinball = _protection_score(result, model, quantile)
        units = int(row["units"])
        lost = int(row["lost_units"])
        rows.append({
            "role": role,
            "policy": policy,
            "model": model,
            "quantile": quantile,
            "weekly_wape": wape if math.isfinite(wape) else None,
            "weekly_sku_weeks": int(scores.loc[model, "n"]),
            "protection_pinball_loss": pinball,
            "settled_protection_sku_weeks": count,
            "observed_units": units,
            "unmet_units": lost,
            "unmet_unit_rate": lost / units if units else None,
            "modeled_holding_cost": float(row["holding_cost"]),
            "modeled_shortage_cost": float(row["shortage_cost"]),
            "modeled_total_cost": float(row["total_cost"]),
        })
    return rows


def _pilot_decision(candidate, comparator, thresholds):
    minimum = thresholds["minimum_cost_improvement"]
    maximum = thresholds["maximum_unmet_unit_rate"]
    comparator_cost = comparator["modeled_total_cost"]
    improvement = None
    cost_passed = None
    if comparator_cost > 0:
        improvement = (comparator_cost - candidate["modeled_total_cost"]) / comparator_cost
        cost_passed = improvement >= minimum or math.isclose(improvement, minimum, rel_tol=1e-12)
    unmet_rate = candidate["unmet_unit_rate"]
    service_passed = unmet_rate <= maximum if unmet_rate is not None else None
    status = "pass"
    if False in (cost_passed, service_passed):
        status = "fail"
    elif None in (cost_passed, service_passed):
        status = "inconclusive"
    return {
        "status": status,
        "cost_improvement": {"minimum": minimum, "observed": improvement, "passed": cost_passed},
        "unmet_unit_rate": {"maximum": maximum, "observed": unmet_rate, "passed": service_passed},
    }


def _paired_weekly_differences(replay, candidate, references):
    def series(row):
        return pd.DataFrame(replay.weekly[row["policy"], row["quantile"]])

    def describe(values):
        return {"mean": float(values.mean()), "min": float(values.min()), "max": float(values.max())}

    selected = series(candidate)
    comparisons = []
    for reference in references:
        difference = selected - series(reference)
        comparisons.append({
            "reference": reference["role"],
            "weeks": len(difference),
            "cost_gbp": describe(difference["total_cost"]),
            "unmet_units": describe(difference["unmet_units"]),
        })
    return comparisons


def _evaluate(args):
    manifest = _read_manifest(args.manifest, args.fingerprint)
    history = data.read_weekly_sales(args.history)
    if history.attrs["sha256"] != manifest["history_sha256"]:
        raise ValueError("History differs from the frozen file.")
    cohort = manifest["cohort"]
    skus = [record["sku"] for record in cohort]
    _validate_availability(
        args.history_availability, history, skus, "History", manifest["history_availability_sha256"],
    )

    holdout = data.read_weekly_sales(args.holdout)
    expected_dates = pd.date_range(manifest["holdout_start"], manifest["holdout_end"], freq="W-MON")
    if not _monday_index(holdout).equals(expected_dates) or not set(skus).issubset(holdout["sku"]):
        raise ValueError("Holdout sales must include all frozen SKUs over exactly the frozen holdout weeks.")
    availability_hash = _validate_availability(args.holdout_availability, holdout, skus, "Holdout")
    panel = pd.concat([_with_segments(history, cohort), _with_segments(holdout, cohort)], ignore_index=True)
    settings = manifest["settings"]
    result = forecast.run_forecast(
        panel, calibration_weeks=settings["calibration_weeks"], test_weeks=settings["test_weeks"],
        lead_weeks=settings["lead_weeks"],
    )
    if result.diagnostics["selection"] != manifest["model_selection"]:
        raise ValueError("Model selection did not reproduce the frozen history-only result.")
    opening = manifest["opening"]
    if opening["as_of"] != manifest["holdout_start"]:
        raise ValueError("Opening inventory must be dated to the first holdout Monday.")
    replay = inventory.run_inventory(
        panel, result, lead_weeks=settings["lead_weeks"], service_quantile=settings["service_quantile"],
        holding_cost=settings["holding_cost"], shortage_cost=settings["shortage_cost"],
        planning_policy=manifest["candidate_policy"],
        opening_inventory=pd.DataFrame(opening["stock"], columns=["sku", "on_hand"]),
        opening_receipts=pd.DataFrame(opening["receipts"], columns=["sku", "due_week", "units"]),
        capture_weekly=True,
    )
    for key in ("opening_on_hand_units", "opening_on_order_units"):
        if replay.settings[key] != manifest[key]:
            raise ValueError("Replay opening inventory did not reproduce the frozen balances.")
    policies = _policy_reports(result, replay, manifest)
    candidate, comparator, incumbent = policies
    report = {
        "schema_version": SCHEMA_VERSION,
        "status": "frozen_holdout_replay",
        "manifest_sha256": args.fingerprint.lower(),
        "frozen_at_utc": manifest["frozen_at_utc"],
        "holdout_sha256": holdout.attrs["sha256"],
        "holdout_availability_sha256": availability_hash,
        "holdout_start": manifest["holdout_start"],
        "holdout_end": manifest["holdout_end"],
        "cohort_size": len(cohort),
        "availability": {"fully_available_sku_weeks": len(cohort) * len(expected_dates)},
        "opening_on_hand_units": manifest["opening_on_hand_units"],
        "opening_on_order_units": manifest["opening_on_order_units"],
        "opening_source": opening["source"],
        "opening_inputs_sha256": opening["inputs_sha256"],
        "currency": replay.settings["currency"],
        "settings": settings,
        "policies": policies,
        "decision": _pilot_decision(candidate, comparator, manifest["success_thresholds"]),
        "decision_reference": "comparator",
        "incumbent_decision": _pilot_decision(candidate, incumbent, manifest["success_thresholds"]),
        "paired_weekly_definition": "Candidate minus reference; descriptive simulated weekly differences.",
        "paired_weekly_differences": _paired_weekly_differences(replay, candidate, [comparator, incumbent]),
    }
    content = _encode(report)
    if args.output is None:
        print(content.decode("utf-8"), end="")
    else:
        _write_new(args.output, content)


def _fraction(value):
    fraction = float(value)
    if not 0 <= fraction <= 1:
        raise argparse.ArgumentTypeError("A fraction must be between 0 and 1 inclusive.")
    return fraction


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser("freeze", help="Write a new manifest using known history only.")
    evaluate = commands.add_parser("evaluate", help="Score verified later weeks against the frozen plan.")
    for command in (freeze, evaluate):
        command.add_argument("--history", type=Path, required=True)
        command.add_argument("--history-availability", type=Path, required=True)
        command.add_argument("--manifest", type=Path, required=True)
    freeze.add_argument("--calibration-weeks", type=int, default=16)
    freeze.add_argument("--test-weeks", type=int, default=16)
    freeze.add_argument("--skus-per-segment", type=int, default=80)
    freeze.add_argument("--lead-weeks", type=int, choices=range(1, 5), default=1)
    freeze.add_argument("--policy", choices=inventory.PLANNING_POLICIES, default="forecast")
    freeze.add_argument("--service-quantile", type=float, choices=inventory.SERVICE_QUANTILES, default=0.85)
    freeze.add_argument("--incumbent-policy", choices=inventory.PLANNING_POLICIES, help="Current calibrated buying policy.")
    freeze.add_argument("--incumbent-quantile", type=float, choices=inventory.SERVICE_QUANTILES)
    freeze.add_argument("--opening-stock", type=Path, help="Opening inventory CSV (sku,as_of,on_hand).")
    freeze.add_argument("--opening-inbound", type=Path, help="Frozen outstanding receipts CSV (sku,due_week,units).")
    freeze.add_argument("--holding-cost", type=float, default=0.08)
    freeze.add_argument("--shortage-cost", type=float, default=1.50)
    freeze.add_argument(
        "--minimum-cost-improvement", type=_fraction, required=True,
        help="Minimum relative modeled cost reduction from the comparator, as a fraction from 0 to 1.",
    )
    freeze.add_argument(
        "--maximum-unmet-unit-rate", type=_fraction, required=True,
        help="Maximum candidate units unmet per observed unit, as a fraction from 0 to 1.",
    )
    evaluate.add_argument("--fingerprint", required=True, help="SHA-256 retained independently from freeze.")
    evaluate.add_argument("--holdout", type=Path, required=True)
    evaluate.add_argument("--holdout-availability", type=Path, required=True)
    evaluate.add_argument("--output", type=Path, help="Write the report to a new file instead of standard output.")
    args = parser.parse_args(argv)
    try:
        if args.command == "freeze":
            _freeze(args)
        else:
            _evaluate(args)
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(1, f"Pilot {args.command} failed: {exc}\n")


if __name__ == "__main__":
    main()
