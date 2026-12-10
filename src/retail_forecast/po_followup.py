"""Trace projected stock gaps to the original open purchase order lines."""

from collections import defaultdict
from datetime import timedelta
from pathlib import Path

from . import __version__
from .data import _calendar_dates, _monday_dates, _unit_counts, _validate_csv_column, read_csv_fields
from .handoff import write_handoff_file


STORE = "store"
ITEM = "item number"
REVIEW = "review week"
FIRST_GAP = "first shortage week"
GAP_UNITS = "short in first shortage week (units)"
NEXT_RECEIPT = "next open receipt"
NEW_ORDER_DUE = "new order due"
PLAN_METADATA = {
    "batch id": "Batch ID",
    "approval expires (utc)": "Approval expires (UTC)",
}
HEADERS = (
    "Supplier", "Store", "Item number", "Action", "First shortage week", "Shortage (EA)",
    "PO number", "Expected arrival", "Open (EA)",
)
SOURCE_KEY = r"[^\W_][^\r\n]*"


def _header_error(frame, column, message):
    location, _ = frame.attrs["_csv_context"]
    line = frame.attrs["_csv_header_line"]
    raise ValueError(f"{location}, line {line}, column {column!r}: {message}")


def _read_shortages(path):
    optional = (STORE, ITEM, FIRST_GAP, GAP_UNITS, NEXT_RECEIPT, NEW_ORDER_DUE, *PLAN_METADATA)
    frame = read_csv_fields(path, ("sku", REVIEW), "Lead time plan", optional_fields=optional)
    if frame.empty:
        return [], []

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
        return metadata, []
    for column in (FIRST_GAP, GAP_UNITS):
        if column not in frame:
            _header_error(frame, column, "Use the first shortage week and its unit count from the same lead time plan.")

    first_weeks = frame[FIRST_GAP].str.strip()
    have_gap = first_weeks.ne("")
    weeks = _monday_dates(frame[FIRST_GAP].where(have_gap, review), common_dates=True)
    _validate_csv_column(frame[FIRST_GAP], weeks.lt(reviews), "Use a shortage week on or after the review week.")
    counts = _unit_counts(frame[GAP_UNITS].where(frame[GAP_UNITS].str.strip().ne(""), "0"))
    _validate_csv_column(frame[GAP_UNITS], counts.gt(0).ne(have_gap),
                         "Fill in a first shortage week and positive units together, or leave both blank.")
    actionable = have_gap
    if NEW_ORDER_DUE in frame:
        arrivals = _monday_dates(frame[NEW_ORDER_DUE].where(have_gap, review), common_dates=True)
        actionable = have_gap & weeks.lt(arrivals)
    if not actionable.any():
        return metadata, []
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
        receipts = _monday_dates(frame[NEXT_RECEIPT].where(have_receipt, review), common_dates=True)
        _validate_csv_column(frame[NEXT_RECEIPT], actionable & have_receipt & receipts.le(weeks),
                             "Use the next booked receipt week after the first shortage.")
        next_receipts = receipts.dt.strftime("%Y-%m-%d").where(have_receipt, "").loc[actionable]
    return metadata, list(zip(keys.loc[actionable, STORE], keys.loc[actionable, ITEM],
                              weeks.loc[actionable].dt.strftime("%Y-%m-%d"), counts.loc[actionable], next_receipts))


def _read_open_pos(path):
    keys = ("storecode", "itemno", "ponumber", "vendorcode")
    frame = read_csv_fields(path, (*keys, "openea"), "Open PO ledger",
                            optional_fields=("expectedweek", "expecteddate"), compact_headers=True)
    date_columns = [name for name in ("expectedweek", "expecteddate") if name in frame]
    if len(date_columns) != 1:
        _header_error(frame, "expectedweek", "Supply one arrival column named ExpectedWeek or ExpectedDate.")
    for column in keys:
        key = frame[column].str.strip()
        _validate_csv_column(frame[column], ~key.str.fullmatch(SOURCE_KEY),
                             "Use a nonblank identifier on one line, beginning with a letter or digit.")
        frame[column] = key
    original_dates = frame[date_columns[0]]
    dates = _calendar_dates(original_dates, common_dates=True)
    _validate_csv_column(original_dates, dates.isna(), "Use YYYY-MM-DD, YYYY/MM/DD or MM/DD/YYYY for the arrival date.")
    counts = _unit_counts(frame["openea"])
    by_receipt = defaultdict(list)
    latest_week = {}
    source_keys = frame[list(keys)].itertuples(index=False, name=None)
    for (store, item, po, supplier), expected, units in zip(source_keys, dates, counts):
        if units:
            day = expected.date()
            week = (day - timedelta(days=day.weekday())).isoformat()
            by_receipt[store, item, week].append((supplier, po, day.isoformat(), units))
            latest_week[store, item] = max(week, latest_week.get((store, item), ""))
    return by_receipt, latest_week


def write_po_followup(shortages_path: Path, open_pos_path: Path, output: Path) -> tuple[int, int]:
    """Write a buyer's supplier follow-up list and count matched lines and unmatched gaps."""
    destination = output.resolve()
    if destination in (shortages_path.resolve(), open_pos_path.resolve()) or ".runs" in destination.parent.parts:
        raise ValueError("Choose a follow-up output outside the batch generation and input files.")
    batch, shortages = _read_shortages(shortages_path)
    open_pos, latest_week = _read_open_pos(open_pos_path)
    matched = []
    unmatched = []
    for store, item, first_week, shortage, next_week in shortages:
        receipts = open_pos.get((store, item, next_week), ())
        if receipts:
            matched.extend((supplier, store, item, "Chase PO", first_week, shortage, po, date, units)
                           for supplier, po, date, units in receipts)
        else:
            unexplained = next_week or latest_week.get((store, item), "") > first_week
            action = "Check PO ledger" if unexplained else "No open PO"
            unmatched.append(("", store, item, action, first_week, shortage, "", "", ""))
    rows = []
    shown_shortages = set()
    for supplier, store, item, action, first_week, shortage, po, date, units in sorted(matched):
        key = (store, item)
        quantity = "" if key in shown_shortages else shortage
        rows.append((supplier, store, item, action, first_week, quantity, po, date, units))
        shown_shortages.add(key)
    rows.extend(sorted(unmatched))
    headers = HEADERS
    if rows:
        keep = [i for i, column in enumerate(zip(*rows)) if any(value != "" for value in column)]
        headers = tuple(headers[i] for i in keep)
        rows = [tuple(row[i] for i in keep) for row in rows]
    metadata = [
        ("Lead time plan", shortages_path.name),
        ("Open PO ledger", open_pos_path.name),
        *batch,
        ("Units", "Each (EA)"),
        ("Shortages shown", "Before the new order is due, when its date is supplied."),
        ("Match rule", "Next booked receipt week for the same store and item. Show the shortage quantity on the first row."),
        ("Retail forecast version", __version__),
    ]
    write_handoff_file(output, metadata, headers, rows)
    return len(matched), len(unmatched)
