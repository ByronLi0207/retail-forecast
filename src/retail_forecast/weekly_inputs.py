"""Turn five retail exports into the inputs for one weekly buying run."""

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory

from filelock import SoftFileLock
import pandas as pd

from .data import (
    COMMON_DATE_HINT,
    DAY_FIRST_DATE_HINT,
    MAX_ON_HAND_UNITS,
    WEEK_ANCHORS,
    WEEKDAYS,
    _calendar_dates,
    _monday_dates,
    _unit_counts,
    _validate_csv_column,
    read_csv_fields,
)


KEYS = ["storecode", "itemno"]
KEY_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}"
KEY_HINT = "Use 1 to 40 ASCII letters, digits, dots, underscores or hyphens, starting with a letter or digit."
WEEK_LABEL_ALIASES = {"weekending": "weekstart"}
BUSINESS_CENTRAL_PO_ALIASES = {
    "locationcode": "storecode",
    "no.": "itemno",
    "documentno.": "ponumber",
    "buy-fromvendorno.": "vendorcode",
    "outstandingqty.(base)": "openea",
}
BUSINESS_CENTRAL_RECEIPT_DATE = "expectedreceiptdate"


@dataclass(frozen=True)
class WeeklyInputs:
    review_week: date
    store_count: int
    item_count: int
    stock_count: int
    availability_count: int
    po_line_count: int
    receipt_row_count: int
    open_units: int
    receipt_units: int


def _read_export(path, fields, label, *, extra_keys=(), optional_fields=(), header_aliases=None):
    keys = ("StoreCode", "ItemNo", *extra_keys)
    frame = read_csv_fields(
        path, (*keys, *fields), label, optional_fields=optional_fields,
        preserve_sku=True, compact_headers=True, skip_empty_records=True, header_aliases=header_aliases,
    )
    if header_aliases:
        # Keep normalized names in existing diagnostics and show original labels for aliases.
        frame.attrs["source_columns"] = {
            field: label for field, label in frame.attrs["source_columns"].items()
            if "".join(label.lower().split()) in header_aliases
        }
    for field in map(str.lower, keys):
        values = frame[field].str.strip()
        hint = KEY_HINT
        pattern = KEY_PATTERN
        if field == "ponumber":
            pattern = r"[^\W_][^\r\n]*"
            hint = "Use an original PO number on one line, beginning with a letter or digit."
        _validate_csv_column(frame[field], ~values.str.fullmatch(pattern), hint)
        frame[field] = values
    return frame


def _export_counts(values):
    return _unit_counts(values.str.strip().str.replace(r"\.0+$", "", regex=True))


def _missing_rows(frame, column, message):
    location, _ = frame.attrs["_csv_context"]
    line = frame.attrs["_csv_header_line"]
    raise ValueError(f"{location}, line {line}, column {column!r}: {message}")


def _attach_sku(frame, items, message):
    wanted = pd.MultiIndex.from_frame(frame[KEYS])
    values = items.reindex(wanted)
    _validate_csv_column(frame["itemno"], pd.Series(values.isna().to_numpy(), index=frame.index), message)
    frame["sku"] = values.to_numpy()


def _read_master(path):
    master = _read_export(path, ("UnitsPerCase", "MinimumOrderEA", "LeadWeeks"), "Item master",
                          extra_keys=("VendorCode",), optional_fields=("sku",))
    duplicate = master[KEYS].apply(lambda column: column.str.upper()).duplicated()
    _validate_csv_column(master["itemno"], duplicate, "Use one item master row per store and item.")
    if "source_sku" in master:
        sku = master["source_sku"]
        _validate_csv_column(master["sku"], sku.str.upper().duplicated(), "Use a different SKU for each store and item.")
    else:
        sku = master["storecode"] + "-" + master["itemno"]
        _validate_csv_column(master["itemno"], ~sku.str.fullmatch(KEY_PATTERN) | sku.str.upper().duplicated(),
                             "Add a SKU column with a unique code of up to 40 characters for each store and item.")
    master["sku"] = sku
    pack = _export_counts(master["unitspercase"])
    _validate_csv_column(master["unitspercase"], pack.eq(0), "Use at least one EA per case.")
    lead = _export_counts(master["leadweeks"])
    _validate_csv_column(master["leadweeks"], ~lead.between(1, 4), "Use a whole lead time from one to four weeks.")
    return master.assign(unitspercase=pack, leadweeks=lead, minimumorderea=_export_counts(master["minimumorderea"]))


def _read_pos(path, items, week_anchor, day_first):
    sales = _read_export(path, ("WeekStart", "NetSalesEA"), "POS weekly sales", header_aliases=WEEK_LABEL_ALIASES)
    if sales.empty:
        _missing_rows(sales, "weekstart", "Add weekly POS records.")
    _attach_sku(sales, items, "Add this StoreCode and ItemNo to the item master or correct the POS keys.")
    sales["weekstart"] = _monday_dates(
        sales["weekstart"], common_dates=True, week_anchor=week_anchor, day_first=day_first,
    )
    sales["netsalesea"] = _export_counts(sales["netsalesea"])
    weekday = WEEK_ANCHORS.index(week_anchor)
    label = f"{WEEKDAYS[weekday]} label" if weekday else "Monday"
    _validate_csv_column(sales["weekstart"], sales.duplicated(["sku", "weekstart"]),
                         f"Combine POS lines to one sales count per store, item and {label}.")
    weeks = pd.date_range(sales["weekstart"].min(), sales["weekstart"].max(), freq="W-MON")
    counts = sales.groupby("sku")["weekstart"].size()
    missing = counts[counts.lt(len(weeks))]
    if not missing.empty:
        sku = missing.index[0]
        rows = sales["sku"].eq(sku)
        week = weeks.difference(sales.loc[rows, "weekstart"])[0].date()
        missing_label = f"with {label} {week + timedelta(days=weekday)}" if weekday else f"for Monday {week}"
        _validate_csv_column(sales["weekstart"], rows,
                             f"Add a sales row for {sku} {missing_label}. Use 0 only for a week with no sales.")
    return sales, weeks[-1].date() + timedelta(weeks=1)


def _read_stock(path, sold, review, day_first, stock_by_bin):
    fields = ("AsOf", "OnHandEA", "BinCode") if stock_by_bin else ("AsOf", "OnHandEA")
    stock = _read_export(path, fields, "Stock on hand")
    _attach_sku(stock, sold, "Use a store and item present in the weekly POS export.")
    dates = _monday_dates(stock["asof"], common_dates=True, day_first=day_first)
    _validate_csv_column(stock["asof"], dates.ne(pd.Timestamp(review)), f"Supply opening stock for Monday {review}.")
    if not stock_by_bin:
        _validate_csv_column(stock["itemno"], stock.duplicated(KEYS), "Use one stock count per store and item.")
        return stock.assign(asof=dates, onhandea=_export_counts(stock["onhandea"]))

    bin_codes = stock["bincode"].str.strip()
    _validate_csv_column(stock["bincode"], ~bin_codes.str.fullmatch(r"[^\r\n\t]+"),
                         "Use a nonblank bin code on one line.")
    repeated = stock.assign(bincode=bin_codes.str.casefold()).duplicated([*KEYS, "bincode"])
    _validate_csv_column(stock["bincode"], repeated, "Use one stock count per store, item and bin.")
    counts = _export_counts(stock["onhandea"])
    totals = stock.assign(onhandea=counts).groupby(KEYS, sort=False)["onhandea"].transform("sum")
    _validate_csv_column(stock["onhandea"], totals.gt(MAX_ON_HAND_UNITS),
                         "The total opening stock for one store and item must fit in nine digits.")
    return stock.assign(asof=dates, onhandea=totals).drop_duplicates(KEYS)


def _read_availability(path, sold, sales, week_anchor, day_first):
    availability = _read_export(
        path, ("WeekStart", "Status"), "On-shelf availability", header_aliases=WEEK_LABEL_ALIASES,
    )
    _attach_sku(availability, sold, "Use a store and item present in the weekly POS export.")
    dates = _monday_dates(
        availability["weekstart"], common_dates=True, week_anchor=week_anchor, day_first=day_first,
    )
    _validate_csv_column(availability["weekstart"], ~dates.between(sales["weekstart"].min(), sales["weekstart"].max()),
                         "Use a Monday covered by the weekly POS export.")
    statuses = availability["status"].str.strip().str.lower()
    _validate_csv_column(availability["status"], ~statuses.isin(("available", "unavailable")),
                         "Use available or unavailable, or omit the row if the status is unknown.")
    availability["weekstart"] = dates
    _validate_csv_column(availability["weekstart"], availability.duplicated(["sku", "weekstart"]),
                         "Use one status per store, item and Monday.")
    return availability.assign(status=statuses)


def _read_receipts(path, sold, stock, review, day_first):
    source = _read_export(
        path, ("ExpectedDate", "OpenEA"), "Open PO ledger", extra_keys=("PONumber", "VendorCode"),
        header_aliases={**BUSINESS_CENTRAL_PO_ALIASES, BUSINESS_CENTRAL_RECEIPT_DATE: "expecteddate"},
    )
    counts = _export_counts(source["openea"])
    eta = source["expecteddate"]
    dates = _calendar_dates(eta, common_dates=True, day_first=day_first)
    date_hint = DAY_FIRST_DATE_HINT if day_first else COMMON_DATE_HINT
    _validate_csv_column(eta, dates.isna(), date_hint)
    open_lines = counts.gt(0)
    overdue = open_lines & dates.lt(pd.Timestamp(review))
    if overdue.any():
        first_overdue = overdue.idxmax()
        hint = (
            f"Reconcile open receipts already due before {review} with Monday opening stock. "
            f"The ETA was read as {dates.loc[first_overdue].date()}."
        )
        if "/" in eta.loc[first_overdue]:
            hint = f"{hint} {date_hint}"
        _validate_csv_column(eta, overdue, hint)
    keys = pd.MultiIndex.from_frame(source[KEYS])
    skus = sold.reindex(keys)
    with_stock = skus.isin(stock["sku"]).to_numpy()
    _validate_csv_column(source["itemno"], open_lines & ~with_stock,
                         "Add this store and item to weekly POS, the item master and Monday stock before planning its PO.")
    lines = pd.DataFrame({
        "sku": skus.to_numpy(), "expected_date": dates, "units": counts,
    }).loc[open_lines]
    aggregated_units = lines.groupby(["sku", "expected_date"])["units"]
    too_large = aggregated_units.transform("sum").gt(MAX_ON_HAND_UNITS).reindex(source.index, fill_value=False)
    _validate_csv_column(source["openea"], too_large,
                         "Confirm the open quantities. The total for one item and ETA must fit in nine digits.")
    return lines, aggregated_units.sum().reset_index()


def _publish_inputs(output, files, source_paths):
    output = output.resolve()
    sources = {path.resolve() for path in source_paths}
    output.parent.mkdir(parents=True, exist_ok=True)
    lock = output.parent / f".{output.name}.prepare.lock"
    with SoftFileLock(lock, timeout=240):
        for name in files:
            destination = output / name
            if destination.resolve() in sources or destination.is_dir():
                raise ValueError(f"{destination}: Choose an output folder separate from the raw exports.")
        with TemporaryDirectory(prefix=".weekly-inputs-", dir=output.parent) as temporary:
            staged = Path(temporary)
            for name, frame in files.items():
                frame.to_csv(staged / name, index=False, encoding="utf-8-sig", date_format="%Y-%m-%d")

            if not output.exists():
                staged.replace(output)
                return
            previous = staged / "previous"
            previous.mkdir()
            for name in files:
                target = output / name
                if target.exists() or target.is_symlink():
                    copy2(target, previous / name, follow_symlinks=False)
            replaced = []
            try:
                for name in files:
                    (staged / name).replace(output / name)
                    replaced.append(name)
            except OSError:
                for name in replaced:
                    backup = previous / name
                    if backup.exists() or backup.is_symlink():
                        backup.replace(output / name)
                    else:
                        (output / name).unlink()
                raise


def prepare_weekly_inputs(
    pos_path: Path, stock_path: Path, po_path: Path, item_path: Path, availability_path: Path, output: Path,
    *, week_anchor: str = "mon", availability_week_anchor: str | None = None,
    day_first: bool = False, stock_by_bin: bool = False,
) -> WeeklyInputs:
    """Prepare the planning batch and reconcile positive open purchase order lines."""
    if availability_week_anchor is None:
        availability_week_anchor = week_anchor
    elif availability_week_anchor not in WEEK_ANCHORS:
        raise ValueError(f"Choose an availability week anchor from {', '.join(WEEK_ANCHORS)}.")
    master = _read_master(item_path)
    sales, review = _read_pos(pos_path, master.set_index(KEYS)["sku"], week_anchor, day_first)
    master = master.loc[master["sku"].isin(sales["sku"])]
    sold = master.set_index(KEYS)["sku"]
    stock = _read_stock(stock_path, sold, review, day_first, stock_by_bin)
    availability = _read_availability(availability_path, sold, sales, availability_week_anchor, day_first)
    lines, receipts = _read_receipts(po_path, sold, stock, review, day_first)
    identifiers = {"storecode": "StoreCode", "itemno": "ItemNo", "vendorcode": "VendorCode"}
    files = {
        "sales.csv": sales[["sku", "weekstart", "netsalesea"]].rename(columns={"weekstart": "week", "netsalesea": "units"}),
        "stock.csv": stock[["sku", "asof", "onhandea", *KEYS]].rename(columns={
            "asof": "as_of", "onhandea": "on_hand", **identifiers,
        }),
        "receipts.csv": receipts,
        "availability.csv": availability[["sku", "weekstart", "status"]].rename(columns={"weekstart": "week"}),
        "lead-times.csv": master[["sku", "leadweeks", *KEYS, "vendorcode"]].rename(columns={
            "leadweeks": "lead_weeks", **identifiers,
        }),
        "packs.csv": master[["sku", "unitspercase", "minimumorderea"]].rename(columns={
            "unitspercase": "pack_size", "minimumorderea": "minimum_order_quantity",
        }),
        "items.csv": master[["sku", *KEYS, "vendorcode", "unitspercase"]].rename(columns={
            "sku": "SKU", "unitspercase": "UnitsPerCase", **identifiers,
        }),
    }
    _publish_inputs(output, files, (pos_path, stock_path, po_path, item_path, availability_path))
    return WeeklyInputs(
        review, int(master["storecode"].nunique()), len(master), len(stock), int(availability["sku"].nunique()),
        len(lines), len(receipts), int(lines["units"].sum()), int(receipts["units"].sum()),
    )
