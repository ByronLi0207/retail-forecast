"""Trace projected stock gaps to the original open purchase order lines."""

from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from . import __version__
from .data import _calendar_dates, _monday_dates, _unit_counts, _validate_csv_column, read_csv_fields
from .handoff import write_handoff_file
from .weekly_inputs import BUSINESS_CENTRAL_PO_ALIASES, BUSINESS_CENTRAL_RECEIPT_DATE


STORE = "store"
ITEM = "item number"
REVIEW = "review week"
FIRST_GAP = "first shortage week"
FIRST_DATE_HEADER = "First shortage date"
FIRST_DATE = FIRST_DATE_HEADER.lower()
GAP_UNITS = "short in first shortage week (units)"
NEXT_RECEIPT = "next open receipt"
NEW_ORDER_DUE = "new order due"
PLAN_METADATA = {
    "batch id": "Batch ID",
    "approval expires (utc)": "Approval expires (UTC)",
}
HEADERS = (
    "Supplier", "Store", "Item number", "Action", "First shortage week", "Shortage (EA)",
    "PO number", "PO line", "Expected arrival", "Open (EA)",
)
SOURCE_KEY = r"[^\W_][^\r\n]*"


def _header_error(frame, column, message):
    location, _ = frame.attrs["_csv_context"]
    line = frame.attrs["_csv_header_line"]
    raise ValueError(f"{location}, line {line}, column {column!r}: {message}")


def _arrival_dates(values):
    dates = _calendar_dates(values, common_dates=True)
    _validate_csv_column(values, dates.isna(), "Use YYYY-MM-DD, YYYY/MM/DD or MM/DD/YYYY.")
    return dates


def _read_shortages(path):
    optional = (STORE, ITEM, FIRST_GAP, FIRST_DATE, GAP_UNITS, NEXT_RECEIPT, NEW_ORDER_DUE, *PLAN_METADATA)
    try:
        frame = read_csv_fields(path, ("sku", REVIEW), "Lead time plan", optional_fields=optional,
                                skip_empty_records=True)
    except FileNotFoundError as exc:
        raise ValueError(
            f"Lead time plan CSV ({path.name}) is missing. Check the --shortages path or rerun with "
            "--sku-lead-times and include StoreCode and ItemNo in that input."
        ) from exc
    dated = FIRST_DATE in frame
    if frame.empty:
        return [], [], dated

    reviews = _monday_dates(frame[REVIEW], common_dates=True)
    review = reviews.iloc[0].date().isoformat()
    _validate_csv_column(frame[REVIEW], reviews.ne(reviews.iloc[0]), "Use the lead time plan from a single review week.")
    metadata = [("Review week", review)]
    for column, label in PLAN_METADATA.items():
        if column in frame:
            values = frame[column].str.strip()
            _validate_csv_column(frame[column], values.ne(values.iloc[0]), "Use a lead time plan from one batch.")
            if values.iloc[0]:
                metadata.append((label, values.iloc[0]))
    if FIRST_GAP not in frame and GAP_UNITS not in frame:
        return metadata, [], dated
    for column in (FIRST_GAP, GAP_UNITS):
        if column not in frame:
            _header_error(frame, column, "Use the first shortage week and its unit count from the same lead time plan.")

    first_weeks = frame[FIRST_GAP].str.strip()
    have_gap = first_weeks.ne("")
    weeks = _monday_dates(frame[FIRST_GAP].where(have_gap, review), common_dates=True)
    _validate_csv_column(frame[FIRST_GAP], weeks.lt(reviews), "Use a shortage week on or after the review week.")
    first_dates = weeks
    if dated:
        first_dates = _arrival_dates(frame[FIRST_DATE].where(have_gap, review))
        _validate_csv_column(frame[FIRST_DATE], first_dates.lt(weeks) | first_dates.ge(weeks + timedelta(days=7)),
                             "Use a shortage date within its first shortage week.")
    counts = _unit_counts(frame[GAP_UNITS].where(frame[GAP_UNITS].str.strip().ne(""), "0"))
    _validate_csv_column(frame[GAP_UNITS], counts.gt(0).ne(have_gap),
                         "Fill in a first shortage week and positive units together, or leave both blank.")
    actionable = have_gap
    if NEW_ORDER_DUE in frame:
        arrivals = _monday_dates(frame[NEW_ORDER_DUE].where(have_gap, review), common_dates=True)
        actionable = have_gap & first_dates.lt(arrivals)
    if not actionable.any():
        return metadata, [], dated
    for key in (STORE, ITEM):
        if key not in frame:
            _header_error(frame, key, "Add StoreCode and ItemNo to the lead time input and rerun the forecast.")
        invalid_key = ~frame[key].str.strip().str.fullmatch(SOURCE_KEY)
        _validate_csv_column(frame[key], actionable & invalid_key,
                             "Use the original key from the lead time input, beginning with a letter or digit.")
    keys = frame[[STORE, ITEM]].apply(lambda column: column.str.strip())
    repeated = keys.loc[actionable].duplicated().reindex(frame.index, fill_value=False)
    _validate_csv_column(frame[ITEM], repeated,
                         "Use one shortage per original store and item in the lead time plan.")

    next_receipts = [""] * int(actionable.sum())
    if NEXT_RECEIPT in frame:
        have_receipt = frame[NEXT_RECEIPT].str.strip().ne("")
        receipt_values = frame[NEXT_RECEIPT].where(have_receipt, review)
        receipts = _arrival_dates(receipt_values) if dated else _monday_dates(receipt_values, common_dates=True)
        timing = "date" if dated else "week"
        _validate_csv_column(frame[NEXT_RECEIPT], actionable & have_receipt & receipts.le(first_dates),
                             f"Use the next booked receipt {timing} after the first shortage.")
        next_receipts = receipts.dt.strftime("%Y-%m-%d").where(have_receipt, "").loc[actionable]
    shortages = list(zip(keys.loc[actionable, STORE], keys.loc[actionable, ITEM],
                         first_dates.loc[actionable].dt.strftime("%Y-%m-%d"),
                         counts.loc[actionable], next_receipts))
    return metadata, shortages, dated


def _read_open_pos(path, dated):
    keys = ("storecode", "itemno", "ponumber", "vendorcode")
    frame = read_csv_fields(
        path, (*keys, "openea"), "Open PO ledger",
        optional_fields=("expectedweek", "expecteddate", BUSINESS_CENTRAL_RECEIPT_DATE, "poline"),
        compact_headers=True, skip_empty_records=True,
        header_aliases={**BUSINESS_CENTRAL_PO_ALIASES, "branchcode": "storecode", "openqty": "openea",
                        "lineno.": "poline"},
        expected_columns="StoreCode, ItemNo, PONumber, VendorCode, ExpectedDate or ExpectedWeek, OpenEA",
    )
    date_columns = [name for name in ("expectedweek", "expecteddate") if name in frame]
    if not date_columns and BUSINESS_CENTRAL_RECEIPT_DATE in frame:
        date_columns = [BUSINESS_CENTRAL_RECEIPT_DATE]
    if len(date_columns) != 1:
        _header_error(frame, "expectedweek", "Supply one arrival column named ExpectedWeek or ExpectedDate.")
    for column in keys:
        key = frame[column].str.strip()
        _validate_csv_column(frame[column], ~key.str.fullmatch(SOURCE_KEY),
                             "Use a nonblank identifier on one line, beginning with a letter or digit.")
        frame[column] = key
    if "poline" not in frame:
        frame["poline"] = ""
    line_numbers = frame["poline"].str.strip()
    _validate_csv_column(frame["poline"], line_numbers.ne("") & ~line_numbers.str.fullmatch(SOURCE_KEY),
                         "Use an original PO line identifier on one line, beginning with a letter or digit.")
    arrival = frame[date_columns[0]]
    _validate_csv_column(arrival, arrival.str.strip().eq(""),
                         "Fill in the expected arrival from the source PO before exporting.")
    dates = _arrival_dates(arrival)
    counts = _unit_counts(frame["openea"].str.strip().str.replace(r"\.0+$", "", regex=True))
    by_receipt = defaultdict(list)
    latest_receipt = {}
    source_keys = frame[list(keys)].itertuples(index=False, name=None)
    for (store, item, po, supplier), expected, units, line in zip(source_keys, dates, counts, line_numbers):
        if units:
            day = expected.date()
            period = day if dated else day - timedelta(days=day.weekday())
            key = period.isoformat()
            by_receipt[store, item, key].append((supplier, po, line, day.isoformat(), units))
            latest_receipt[store, item] = max(key, latest_receipt.get((store, item), ""))
    return by_receipt, latest_receipt


def _read_suppliers(path):
    fields = ("storecode", "itemno", "vendorcode")
    frame = read_csv_fields(path, fields, "Item master", compact_headers=True, skip_empty_records=True)
    for field in fields:
        code = frame[field].str.strip()
        _validate_csv_column(frame[field], ~code.str.fullmatch(SOURCE_KEY),
                             "Use a nonblank identifier on one line, beginning with a letter or digit.")
        frame[field] = code
    keys = frame[list(fields[:2])].apply(lambda column: column.str.upper())
    _validate_csv_column(frame["itemno"], keys.duplicated(), "Use one item master row per store and item.")
    return frame


def write_po_followup(
    shortages_path: Path, open_pos_path: Path, output: Path, *, item_master: Path | None = None,
) -> tuple[int, int]:
    """Write a buyer's supplier follow-up list and count matched lines and unmatched gaps."""
    batch, shortages, dated = _read_shortages(shortages_path)
    open_pos, latest_receipt = _read_open_pos(open_pos_path, dated)
    metadata = [("Lead time plan", shortages_path.name), ("Open PO ledger", open_pos_path.name)]
    inputs = (shortages_path, open_pos_path)
    suppliers = {}
    if item_master is not None:
        master = _read_suppliers(item_master)
        suppliers = master.set_index(["storecode", "itemno"])["vendorcode"].to_dict()
        metadata.append(("Item master", item_master.name))
        inputs = (*inputs, item_master)
    matched = []
    unmatched = []
    for store, item, first_date, shortage, next_receipt in shortages:
        receipts = open_pos.get((store, item, next_receipt), ())
        if receipts:
            matched.extend((supplier, store, item, "Chase PO", first_date, shortage, po, line, date, units)
                           for supplier, po, line, date, units in receipts)
        else:
            unexplained = next_receipt or latest_receipt.get((store, item), "") > first_date
            action = "Check PO ledger" if unexplained else "No open PO"
            supplier = suppliers.get((store, item), "")
            if item_master is not None and not supplier:
                _header_error(master, "itemno", f"Add a VendorCode for StoreCode {store} and ItemNo {item}.")
            unmatched.append((supplier, store, item, action, first_date, shortage, "", "", "", ""))
    ordered = sorted(matched) + sorted(unmatched)
    if item_master is not None:
        ordered.sort(key=lambda row: (row[0].casefold(), row[4], row[1].casefold(), row[2].casefold()))
    rows = []
    shown_shortages = set()
    for supplier, store, item, action, first_date, shortage, po, line, date, units in ordered:
        key = (store, item)
        quantity = "" if key in shown_shortages else shortage
        rows.append((supplier, store, item, action, first_date, quantity, po, line, date, units))
        shown_shortages.add(key)
    headers = tuple(FIRST_DATE_HEADER if dated and header == "First shortage week" else header for header in HEADERS)
    if rows:
        keep = [i for i, column in enumerate(zip(*rows)) if any(value != "" for value in column)]
        headers = tuple(headers[i] for i in keep)
        rows = [tuple(row[i] for i in keep) for row in rows]
    else:
        headers = tuple(header for header in headers if header != "PO line")
    metadata.extend([
        *batch,
        ("Units", "Each (EA)"),
        ("Shortages shown", "First gap before the new order is due, when its date is supplied. "
         "Shortage (EA) covers the first affected week and stops before the next receipt."),
        ("Match rule", f"Next booked receipt {'date' if dated else 'week'} for the same store and item. "
         "Show the shortage quantity on the first row."),
        ("Retail forecast version", __version__),
    ])
    write_handoff_file(output, metadata, headers, rows, input_paths=inputs)
    return len(matched), len(unmatched)
