"""Write the whole replenishment batch with buyer keys and dated arrivals."""

from datetime import date, timedelta

from . import __version__
from .api import _read_snapshot
from .buyer_worksheet import _read_item_master
from .handoff import write_handoff_file
from .lead_time_plan import HOLD_LABELS


COLUMNS = (
    "Supplier", "Store", "Item number", "Decision", "Suggested cases",
    "This week due (EA by date)", "First gap date", "First gap (EA)",
)
DECISIONS = {
    "no_order": "No order needed",
    "scenario_ready": "Test order",
    "ready_for_approval": "Review order",
}


def write_weekly_plan(snapshot, item_master, output, *, store: str | None = None, include_eaches: bool = False):
    summary, products = _read_snapshot(snapshot)
    master = _read_item_master(item_master)
    missing = sorted(products.keys() - set(master["sku"]))
    location, lines = master.attrs["_csv_context"]
    if missing:
        line = master.attrs["_csv_header_line"]
        raise ValueError(f"{location}, line {line}, column 'sku': Add a row for {', '.join(missing[:10])}.")
    if store is not None and not master["storecode"].eq(store).any():
        raise ValueError(f"{location}: No store with code {store!r}. Use the exact StoreCode from the batch item master.")
    next_monday = (date.fromisoformat(summary.forecast_week) + timedelta(weeks=1)).isoformat()
    rows = []
    open_units = gaps = 0
    for position, item in enumerate(master.itertuples(index=False)):
        keys = (item.vendorcode, item.storecode, item.itemno)
        product = products.get(item.sku)
        decision, cases, gap_date, gap_units = "Check item outside forecast", None, None, None
        order_units = None
        arrivals = summary.unmodeled_receipts_this_week.get(item.sku, {})
        if product is not None:
            pack = product.pack_size or 1
            if item.unitspercase != pack:
                raise ValueError(
                    f"{location}, line {lines[position]}, column 'unitspercase': Batch used {pack} for {item.sku}. "
                    "Correct the master or rebuild with matching --ordering-constraints."
                )
            if product.order_status == "hold":
                reason = ", ".join(HOLD_LABELS.get(code, code) for code in product.hold_reasons)
                decision = f"On hold: {reason}"
            else:
                order_units = product.order_quantity
                decision, cases = DECISIONS[product.order_status], order_units // pack
            arrivals = {receipt.due_week: receipt.units for receipt in product.qualifying_receipts
                        if receipt.due_week < next_monday}
            gap_date = product.first_shortage_date or product.first_shortage_week
            gap_units = product.shortage_units
        if store is not None and item.storecode != store:
            continue
        open_units += sum(arrivals.values())
        due = ", ".join(f"{day} ({units})" for day, units in sorted(arrivals.items()))
        gaps += gap_date is not None
        quantities = (cases, order_units) if include_eaches else (cases,)
        rows.append((*keys, decision, *quantities, due, gap_date, gap_units))

    rows.sort(key=lambda row: tuple(key.casefold() for key in row[:3]))
    columns = (*COLUMNS[:5], "Suggested (EA)", *COLUMNS[5:]) if include_eaches else COLUMNS
    if output.suffix.lower() == ".md":
        populated = [index for index in range(len(columns)) if any(row[index] not in (None, "") for row in rows)]
        columns = tuple(columns[index] for index in populated)
        rows = [tuple(row[index] for index in populated) for row in rows]
    metadata = [
        ("Review week", summary.forecast_week),
        ("Run mode", summary.run_mode or "historical"),
        ("Units", "EA = eaches. Cases use the item master pack sizes."),
        ("Planning method", "buffered-mean" if summary.planning_policy == "buffered_baseline" else "forecast"),
        ("Service quantile", f"{summary.service_quantile:.0%}"),
    ]
    if store is not None:
        metadata.insert(1, ("Store", store))
    if summary.holding_cost is not None and summary.shortage_cost is not None:
        metadata.extend([
            ("Holding cost", f"GBP {summary.holding_cost:g} per EA per week"),
            ("Shortage cost", f"GBP {summary.shortage_cost:g} per EA"),
        ])
    if summary.lead_weeks is not None:
        metadata.append(("Lead time", f"{summary.lead_weeks} weeks"))
    else:
        metadata.append(("Lead time", "Set per item in the batch."))
    if summary.calendar_receipts:
        metadata.extend([
            ("Open receipts file", summary.receipt_input),
            ("Gap estimate", "Even sales across seven days. Receipts arrive before sales on their due date."),
        ])
    metadata.extend([
        ("Snapshot", snapshot.name),
        ("Item master", item_master.name),
        ("Export version", __version__),
        ("Use", "For review. Check live approvals separately before ordering."),
    ])
    if summary.run_id is not None:
        metadata.append(("Batch ID", summary.run_id))
    if summary.approval_expires_at is not None:
        metadata.append(("Approval expires (UTC)", summary.approval_expires_at))
    write_handoff_file(output, metadata, columns, rows, input_paths=(snapshot, item_master))
    return len(rows), open_units, gaps
