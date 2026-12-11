"""Command-line entry points for the batch pipeline and the local API."""

import argparse
from datetime import date
from pathlib import Path
import sys
from urllib.error import URLError


def _console_text(message: str, stream) -> str:
    encoding = getattr(stream, "encoding", None)
    if encoding is None:
        return message
    return message.encode(encoding, errors="backslashreplace").decode(encoding)


def _print_run_status(message: str) -> None:
    print(_console_text(message, sys.stdout))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="retail-forecast", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Build artifacts from the public benchmark or a weekly sales CSV.")
    run.add_argument("--output", type=Path, default=Path("build"))
    run.add_argument("--details", action="store_true", help="Show model and replay diagnostics.")
    run.add_argument("--pdf", action="store_true", help="Include a two-page PDF summary.")
    run.add_argument("--cache", type=Path, default=Path(".cache/data"))
    run.add_argument("--calibration-weeks", type=int, default=16)
    run.add_argument("--test-weeks", type=int, default=16)
    run.add_argument("--skus-per-segment", type=int, default=80)
    leads = run.add_mutually_exclusive_group()
    leads.add_argument("--lead-weeks", type=int, choices=range(1, 5), default=1)
    leads.add_argument("--sku-lead-times", type=Path, help="Lead times CSV with sku,lead_weeks for each modeled SKU.")
    run.add_argument("--service-quantile", type=float, choices=(0.50, 0.65, 0.75, 0.85, 0.90, 0.95))
    run.add_argument("--holding-cost", type=float, help="GBP per unit held for one week.")
    run.add_argument("--shortage-cost", type=float, help="GBP per unit of simulated unmet sales.")
    run.add_argument("--inventory", type=Path, help="Dated stock CSV with sku,as_of,on_hand columns.")
    run.add_argument("--ordering-constraints", type=Path,
                     help="Supplier CSV with sku,pack_size,minimum_order_quantity columns.")
    receipts = run.add_mutually_exclusive_group()
    receipts.add_argument("--inbound", type=Path, help="Open receipts with sku,due_week,units or sku,expected_date,units.")
    receipts.add_argument("--no-open-receipts", action="store_true", help="Confirm the dated stock has zero open receipts.")
    run.add_argument("--receipts-complete-as-of", type=date.fromisoformat, metavar="YYYY-MM-DD",
                     help="Attest to the open receipt ledger, or zero receipts, at this review date.")
    run.add_argument("--live", action="store_true", help="Allow approval exports for the current business review week.")
    run.add_argument("--business-timezone", help="IANA timezone for live review, for example Europe/London.")
    run.add_argument("--planning-method", choices=("forecast", "buffered-mean"))
    run.add_argument("--weekly-sales", type=Path, help="Retailer CSV with sku,week,units columns and a complete weekly grid.")
    run.add_argument("--week-anchor", metavar="DAY",
                     help="Weekday used to label weekly sales, from mon through sun. Defaults to mon.")
    run.add_argument("--availability", type=Path, help="CSV of verified unavailable SKU-weeks (sku,week).")
    run.add_argument("--live-availability", type=Path, help="Weekly live availability evidence CSV (sku,week,status).")
    run.add_argument("--activity-dispositions", type=Path,
                     help="Dated buying decisions for live activity holds (sku,as_of,decision,reason).")
    export = commands.add_parser("export-approval", help="Write a freshness-checked approval CSV or buyer worksheet.")
    export.add_argument("--snapshot", type=Path, default=Path("build/snapshot.json"),
                        help="The current build's snapshot.json.")
    export.add_argument("--active-output", type=Path,
                        help="Output directory used for the active live build. Required for approvals.")
    export.add_argument("--item-master", type=Path,
                        help="Write a buyer worksheet using SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase.")
    export.add_argument("--output", type=Path,
                        help="Replace this file on success. Defaults to stdout without --item-master.")
    draft = commands.add_parser("export-order-draft", help="Price a buyer's confirmed cases and check supplier minimums.")
    draft.add_argument("--worksheet", type=Path, required=True, help="The buyer worksheet CSV with Actual cases filled in.")
    draft.add_argument("--batch-note", type=Path, help="The original .batch.txt. Defaults to the worksheet's .batch.txt.")
    draft.add_argument("--item-master", type=Path, required=True, help="Item master with case sizes and CaseCostCAD.")
    draft.add_argument("--supplier-minimums", type=Path, required=True, help="CSV with VendorCode and MinimumOrderCAD.")
    draft.add_argument("--money-locale", choices=("en-CA", "fr-CA"), default="en-CA",
                       help="Number format in both CAD input columns. Defaults to en-CA.")
    draft.add_argument("--include-notes", action="store_true",
                       help="Carry the buyer worksheet's Notes column into the draft.")
    draft.add_argument("--output", type=Path, required=True, help="Write one .csv or .md order draft.")
    followup = commands.add_parser("export-po-followup", help="List the open POs to chase for projected shortages.")
    followup.add_argument("--shortages", type=Path, required=True, help="The batch's lead_time_plan.csv.")
    followup.add_argument("--open-pos", type=Path, required=True, help="The original open PO ledger CSV.")
    followup.add_argument("--item-master", type=Path, help="Fill in suppliers for gaps without a matching PO.")
    followup.add_argument("--output", type=Path, required=True, help="Write a .csv or .md follow-up list.")
    prepare = commands.add_parser("prepare-weekly-inputs", help="Turn five store exports into seven planning CSVs.")
    prepare.add_argument("--pos", type=Path, required=True, help="Weekly POS sales CSV.")
    prepare.add_argument("--stock", type=Path, required=True, help="Monday stock on hand CSV.")
    prepare.add_argument("--open-pos", type=Path, required=True, help="Original dated open PO ledger CSV.")
    prepare.add_argument("--item-master", type=Path, required=True, help="Supplier, case and lead time CSV.")
    prepare.add_argument("--availability", type=Path, required=True, help="Weekly availability evidence CSV.")
    prepare.add_argument("--week-anchor", default="mon", metavar="DAY",
                         help="Weekday labeling POS and, by default, availability. Use mon through sun (default mon).")
    prepare.add_argument("--availability-week-anchor", metavar="DAY",
                         help="Weekday labeling availability, from mon through sun. Defaults to --week-anchor.")
    prepare.add_argument("--date-order", choices=("mdy", "dmy"), default="mdy",
                         help="Order for slash dates ending in the year. Defaults to mdy (month/day/year).")
    prepare.add_argument("--stock-by-bin", action="store_true",
                         help="Sum opening stock from one count per store, item and BinCode.")
    prepare.add_argument("--output", type=Path, required=True, help="Directory for the seven planning CSVs.")
    weekly = commands.add_parser("export-weekly-plan", help="Write one review table for the whole replenishment batch.")
    weekly.add_argument("--snapshot", type=Path, default=Path("build/snapshot.json"), help="A completed build's snapshot.")
    weekly.add_argument("--item-master", type=Path, required=True, help="The batch item master with original buying keys.")
    weekly.add_argument("--store", help="Export only this exact StoreCode from the batch item master.")
    weekly.add_argument("--include-eaches", action="store_true",
                        help="Show suggested order units in eaches alongside cases.")
    weekly.add_argument("--output", type=Path, required=True, help="Write a .csv or .md plan.")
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
    if arguments.command == "export-approval":
        from .api import write_approval_export

        try:
            count = write_approval_export(
                arguments.snapshot, sys.stdout, active_output=arguments.active_output, output=arguments.output,
                item_master=arguments.item_master,
            )
        except (ValueError, OSError, KeyError, TypeError) as exc:
            parser.exit(1, f"Approval export failed: {exc}\n")
        if count is not None:
            order = "order" if count == 1 else "orders"
            print(f"{count} {order} ready for buyer review.")
            print(f"Wrote {arguments.output}.")
            if arguments.output.suffix.lower() == ".csv":
                from .buyer_worksheet import batch_note_path

                print(f"Wrote {batch_note_path(arguments.output)}.")
        return
    if arguments.command == "export-order-draft":
        from .handoff import batch_note_path
        from .order_draft import write_order_draft

        try:
            count, amount, below = write_order_draft(
                arguments.worksheet, arguments.batch_note or batch_note_path(arguments.worksheet),
                arguments.item_master, arguments.supplier_minimums, arguments.output,
                french_cad=arguments.money_locale == "fr-CA", include_notes=arguments.include_notes,
            )
        except (ValueError, OSError) as exc:
            parser.exit(1, f"Order draft export failed: {exc}\n")
        lines = "line" if count == 1 else "lines"
        if below == 1:
            review = "1 total below its supplier minimum."
        else:
            review = f"{below} totals below their supplier minimums."
        print(f"{count} {lines} to order for CAD {amount}. {review}")
        print(f"Wrote {arguments.output}.")
        return
    if arguments.command == "export-po-followup":
        from .handoff import batch_note_path
        from .po_followup import write_po_followup

        try:
            matched, unmatched = write_po_followup(
                arguments.shortages, arguments.open_pos, arguments.output, item_master=arguments.item_master,
            )
        except (ValueError, OSError) as exc:
            parser.exit(1, f"PO follow-up export failed: {exc}\n")
        po = "PO line" if matched == 1 else "PO lines"
        gap = "shortage" if unmatched == 1 else "shortages"
        print(f"{matched} {po} to chase. {unmatched} {gap} without a matching PO.")
        print(f"Wrote {arguments.output}.")
        if arguments.output.suffix.lower() == ".csv":
            print(f"Wrote {batch_note_path(arguments.output)}.")
        return
    if arguments.command == "prepare-weekly-inputs":
        from .weekly_inputs import prepare_weekly_inputs

        try:
            inputs = prepare_weekly_inputs(
                arguments.pos, arguments.stock, arguments.open_pos, arguments.item_master,
                arguments.availability, arguments.output, week_anchor=arguments.week_anchor,
                availability_week_anchor=arguments.availability_week_anchor,
                day_first=arguments.date_order == "dmy", stock_by_bin=arguments.stock_by_bin,
            )
        except (ValueError, OSError) as exc:
            parser.exit(1, f"Weekly input preparation failed: {exc}\n")
        pairs = "pair" if inputs.item_count == 1 else "pairs"
        stores = "store" if inputs.store_count == 1 else "stores"
        lines = "line" if inputs.po_line_count == 1 else "lines"
        rows = "receipt row" if inputs.receipt_row_count == 1 else "receipt rows"
        print(f"Prepared {inputs.item_count} store-item {pairs} across "
              f"{inputs.store_count} {stores} for {inputs.review_week}.")
        print(f"Coverage: {inputs.stock_count} with stock counts. {inputs.availability_count} with availability records.")
        print(f"Open POs: {inputs.po_line_count} {lines} and {inputs.open_units} EA in, "
              f"{inputs.receipt_row_count} {rows} and {inputs.receipt_units} EA out.")
        print(f"Wrote 7 planning CSVs to {arguments.output}.")
        return
    if arguments.command == "export-weekly-plan":
        from .handoff import batch_note_path
        from .weekly_plan import write_weekly_plan

        try:
            count, open_units, gaps = write_weekly_plan(
                arguments.snapshot, arguments.item_master, arguments.output, store=arguments.store,
                include_eaches=arguments.include_eaches,
            )
        except (ValueError, OSError, KeyError, TypeError) as exc:
            parser.exit(1, f"Weekly plan export failed: {exc}\n")
        print(f"{count} store-item rows. {open_units} EA due this week. "
              f"Projected shortages during the protection window affect {gaps} of those rows.")
        print(f"Wrote {arguments.output}.")
        if arguments.output.suffix.lower() == ".csv":
            print(f"Wrote {batch_note_path(arguments.output)}.")
        return
    if arguments.live:
        fields = ("planning_method", "service_quantile", "holding_cost", "shortage_cost", "business_timezone")
        missing = [f"--{field.replace('_', '-')}" for field in fields if getattr(arguments, field) is None]
        if missing:
            run.error(f"--live requires explicit values for {', '.join(missing)}.")
    elif arguments.business_timezone is not None:
        run.error("--business-timezone requires --live.")
    from .pipeline import RunSettings, run_pipeline
    from .publish import BUYER_PLAN_CSV, LEAD_TIME_PLAN_CSV, REPORT_FILENAME

    defaults = RunSettings()
    settings = RunSettings(
        calibration_weeks=arguments.calibration_weeks,
        test_weeks=arguments.test_weeks,
        skus_per_segment=arguments.skus_per_segment,
        lead_weeks=arguments.lead_weeks,
        service_quantile=arguments.service_quantile if arguments.service_quantile is not None else defaults.service_quantile,
        holding_cost=arguments.holding_cost if arguments.holding_cost is not None else defaults.holding_cost,
        shortage_cost=arguments.shortage_cost if arguments.shortage_cost is not None else defaults.shortage_cost,
        planning_policy="buffered_baseline" if arguments.planning_method == "buffered-mean" else "forecast",
        run_mode="live" if arguments.live else "historical",
        business_timezone=arguments.business_timezone,
    )
    try:
        payload = run_pipeline(
            arguments.output, arguments.cache, settings,
            inventory_path=arguments.inventory,
            availability_path=arguments.availability,
            weekly_sales_path=arguments.weekly_sales,
            week_anchor=arguments.week_anchor,
            inbound_path=arguments.inbound,
            no_open_receipts=arguments.no_open_receipts,
            receipts_complete_as_of=arguments.receipts_complete_as_of,
            live_availability_path=arguments.live_availability,
            activity_dispositions_path=arguments.activity_dispositions,
            ordering_constraints_path=arguments.ordering_constraints,
            sku_lead_times_path=arguments.sku_lead_times,
            include_pdf=arguments.pdf,
        )
    except (ValueError, OSError, URLError) as exc:
        parser.exit(1, _console_text(f"Forecast run failed: {exc}\n", sys.stderr))
    summary = payload["summary"]
    output = arguments.output
    live = summary["run_mode"] == "live"
    quantity_field = "order_ready_quantity" if live else "scenario_quantity"
    eligible = sum((sku[quantity_field] or 0) > 0 for sku in payload["skus"])
    order = "order" if eligible == 1 else "orders"
    print(f"{summary['run_mode'].title()} run for the week of {summary['forecast_week']}.")
    if sales_input := summary.get("weekly_sales_input"):
        columns = sales_input["columns"]
        _print_run_status(
            f"Weekly sales used {columns['sku']!r} for sku, {columns['week']!r} for week, "
            f"and {columns['units']!r} for units "
            f"({sales_input['week_anchor']} labels mapped to Monday)."
        )
    if warning := summary.get("ordering_constraints_warning"):
        _print_run_status(f"{warning} See {output / 'run_audit.json'} for unmatched supplier SKUs.")
    if live:
        _print_run_status(f"{eligible} {order} ready for approval in {output / 'order_ready.csv'}.")
    else:
        _print_run_status(f"{eligible} test {order} to review in {output / 'scenario_queue.csv'}.")
    held = summary["held_skus"]
    if held:
        if arguments.weekly_sales is not None and arguments.inventory is None:
            subject = "SKU is" if held == 1 else "SKUs are"
            _print_run_status(
                f"{held} {subject} on hold because no stock counts were supplied. "
                f"See {output / 'forecasts.csv'} for unit forecasts."
            )
        else:
            subject = "SKU needs" if held == 1 else "SKUs need"
            _print_run_status(f"{held} {subject} a check. See {output / 'purchase_plan.csv'} for hold reasons.")
    pre_arrival_risks = summary["pre_arrival_risk_skus"]
    if pre_arrival_risks:
        label = "SKU" if pre_arrival_risks == 1 else "SKUs"
        _print_run_status(
            f"{pre_arrival_risks} {label} may run short before a receipt arrives. "
            f"See {output / 'purchase_plan.csv'} for receipt risk."
        )
    receipts = summary["unreconciled_receipt_count"]
    if live and receipts:
        label = "receipt" if receipts == 1 else "receipts"
        _print_run_status(f"Approvals paused. Review {receipts} unmatched {label} in {output / 'stock_exclusions.csv'}.")
    unmatched = summary["unmatched_stock_rows"] - (receipts if live else 0)
    if unmatched:
        label = "row" if unmatched == 1 else "rows"
        _print_run_status(f"Review {unmatched} unmatched stock {label} in {output / 'stock_exclusions.csv'}.")
    excluded = summary["excluded_skus"]
    if excluded:
        label = "SKU was" if excluded == 1 else "SKUs were"
        _print_run_status(f"{excluded} {label} left out. See {output / 'cohort_exclusions.csv'}.")
    if arguments.sku_lead_times is not None:
        _print_run_status(f"Review per-SKU lead times, shortages and quantities in {output / LEAD_TIME_PLAN_CSV}.")
    _print_run_status(f"Review the buyer plan in {output / BUYER_PLAN_CSV}.")
    _print_run_status(f"Open {output / 'index.html'} for the dashboard.")
    if arguments.pdf:
        _print_run_status(f"Open {output / REPORT_FILENAME} for the PDF summary.")
    if arguments.details:
        champion = next(row for row in payload["metrics"] if row["model"] == summary["model"] and row["segment"] == "all")
        coverage = champion["coverage"]
        coverage_label = f"{coverage:.1%}" if coverage is not None else "unavailable"
        print(f"Modeled {summary['training_skus']} SKUs. Rolling test from {summary['test_start']} to {summary['test_end']}.")
        print(f"Observed coverage of the nominal {summary['interval_level']:.0%} weekly interval "
              f"for {summary['model']} was {coverage_label}.")
        print(f"The purchase plan uses {summary['planning_model']} at the {summary['service_quantile']:.0%} ordering quantile.")
        _print_run_status(f"See {output / 'run_audit.json'} for input checks and run settings.")


if __name__ == "__main__":
    main()
