"""Command-line entry points for the batch pipeline and the local API."""

import argparse
from pathlib import Path
from urllib.error import URLError


def main(argv=None):
    parser = argparse.ArgumentParser(prog="retail-forecast", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Build artifacts from the public benchmark or a weekly sales CSV.")
    run.add_argument("--output", type=Path, default=Path("build"))
    run.add_argument("--cache", type=Path, default=Path(".cache/data"))
    run.add_argument("--calibration-weeks", type=int, default=16)
    run.add_argument("--test-weeks", type=int, default=16)
    run.add_argument("--skus-per-segment", type=int, default=80)
    run.add_argument("--lead-weeks", type=int, choices=range(1, 5), default=1)
    run.add_argument("--service-quantile", type=float, choices=(0.50, 0.65, 0.75, 0.85, 0.90, 0.95), default=0.85)
    run.add_argument("--holding-cost", type=float, default=0.08, help="GBP per unit held for one week.")
    run.add_argument("--shortage-cost", type=float, default=1.50, help="GBP per unit of simulated unmet sales.")
    run.add_argument("--inventory", type=Path, help="Dated stock CSV with sku,as_of,on_hand columns.")
    receipts = run.add_mutually_exclusive_group()
    receipts.add_argument("--inbound", type=Path, help="Complete open receipt CSV with sku,due_week,units columns.")
    receipts.add_argument("--no-open-receipts", action="store_true", help="Confirm the dated stock has zero open receipts.")
    run.add_argument("--live", action="store_true", help="Allow approval exports for the current local review week.")
    run.add_argument("--planning-method", choices=("forecast", "buffered-mean"), default="forecast")
    run.add_argument("--weekly-sales", type=Path, help="Retailer CSV with sku,week,units columns and a complete weekly grid.")
    run.add_argument("--availability", type=Path, help="CSV of verified unavailable SKU-weeks (sku,week).")
    serve = commands.add_parser("serve", help="Serve a completed forecast snapshot.")
    serve.add_argument("--snapshot", type=Path, default=Path("build/snapshot.json"))
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    arguments = parser.parse_args(argv)
    if arguments.command == "serve":
        import uvicorn

        from .api import create_app

        uvicorn.run(create_app(arguments.snapshot), host=arguments.host, port=arguments.port)
        return
    from .pipeline import RunSettings, run_pipeline

    settings = RunSettings(
        calibration_weeks=arguments.calibration_weeks,
        test_weeks=arguments.test_weeks,
        skus_per_segment=arguments.skus_per_segment,
        lead_weeks=arguments.lead_weeks,
        service_quantile=arguments.service_quantile,
        holding_cost=arguments.holding_cost,
        shortage_cost=arguments.shortage_cost,
        planning_policy="buffered_baseline" if arguments.planning_method == "buffered-mean" else "forecast",
        run_mode="live" if arguments.live else "historical",
    )
    try:
        payload = run_pipeline(
            arguments.output, arguments.cache, settings,
            inventory_path=arguments.inventory,
            availability_path=arguments.availability,
            weekly_sales_path=arguments.weekly_sales,
            inbound_path=arguments.inbound,
            no_open_receipts=arguments.no_open_receipts,
        )
    except (ValueError, OSError, URLError) as exc:
        parser.exit(1, f"Forecast run failed: {exc}\n")
    summary = payload["summary"]
    champion = next(row for row in payload["metrics"] if row["model"] == summary["model"] and row["segment"] == "all")
    coverage = champion["coverage"]
    coverage_label = f"{coverage:.1%}" if coverage is not None else "unavailable"
    print(f"Modeled {summary['training_skus']} SKUs. Rolling test: {summary['test_start']} to {summary['test_end']}.")
    print(f"Selected {summary['model']}; empirical 90% interval coverage: {coverage_label}.")
    print(f"Purchase plan: {summary['planning_model']}, Q{100 * summary['service_quantile']:.0f}. "
          f"{summary['review_skus']} activity flags, {summary['held_skus']} SKUs held from approval.")
    if summary["unmatched_stock_rows"]:
        print(f"Reconcile {summary['unmatched_stock_rows']} unmatched stock rows in stock_exclusions.csv.")
    print(f"Forecast week {summary['forecast_week']}. Dashboard and handover available in {arguments.output}.")


if __name__ == "__main__":
    main()
