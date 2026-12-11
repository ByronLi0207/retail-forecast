"""Price confirmed case quantities and check supplier minimums for each store."""

from collections import defaultdict
from decimal import Decimal
from pathlib import Path
import re

from . import __version__
from .data import _validate_csv_column, read_csv_fields
from .handoff import handoff_format, write_handoff_file
from .weekly_inputs import KEY_HINT, KEY_PATTERN, _export_counts, _read_export


WORKSHEET_KEYS = ("supplier", "store", "itemnumber")
COLUMNS = (
    "Supplier", "Store", "Item number", "Actual cases", "Actual (EA)",
    "Amount (CAD)", "Minimum (CAD)", "Below minimum (CAD)",
)
CAD_PATTERN = r"(?:[0-9]{1,9}|[0-9]{1,3}(?:,[0-9]{3}){1,2})(?:\.[0-9]{1,2})?"
FRENCH_CAD_PATTERN = (
    r"(?:[0-9]{1,9}|[0-9]{1,3}(?P<space>[ \u00a0\u202f])[0-9]{3}(?:(?P=space)[0-9]{3})?)(?:,[0-9]{1,2})?"
)


def _batch_details(path):
    wanted = {
        "batch id": "Batch ID",
        "review week": "Review week",
        "approval expires (utc)": "Approval expires (UTC)",
    }
    details = {}
    try:
        note = path.open(encoding="utf-8-sig")
    except FileNotFoundError as exc:
        raise ValueError(f"{path}: Batch note missing. Pass the original .batch.txt with --batch-note.") from exc
    with note as stream:
        for line, record in enumerate(stream, 1):
            name, _, value = record.partition(":")
            label = wanted.get(name.strip().lower())
            if label is None:
                continue
            if label in details:
                raise ValueError(f"{path.name}, line {line}, column {label!r}: Use one value from the original batch note.")
            value = value.strip()
            if label == "Batch ID" and not re.fullmatch(KEY_PATTERN, value):
                raise ValueError(f"{path.name}, line {line}, column 'Batch ID': {KEY_HINT}")
            details[label] = value
    if "Batch ID" not in details:
        raise ValueError(f"{path.name}, line 1, column 'Batch ID': Use the batch note exported with this worksheet.")
    return details


def _read_worksheet(path, include_notes):
    fields = (*WORKSHEET_KEYS, "unitspercase", "actualcases")
    worksheet = read_csv_fields(
        path, (*fields, "Notes") if include_notes else fields, "Buyer worksheet",
        compact_headers=True, skip_empty_records=True,
    )
    for name in WORKSHEET_KEYS:
        values = worksheet[name].str.strip()
        _validate_csv_column(worksheet[name], ~values.str.fullmatch(KEY_PATTERN), KEY_HINT)
        worksheet[name] = values
    keys = worksheet[["store", "itemnumber"]].apply(lambda column: column.str.upper())
    _validate_csv_column(worksheet["itemnumber"], keys.duplicated(), "Keep one line per store and item.")
    _validate_csv_column(worksheet["actualcases"], worksheet["actualcases"].str.strip().eq(""),
                         "Enter the confirmed case count. Use 0 to cancel the line.")
    worksheet["notes"] = worksheet.get("notes", "")
    if include_notes:
        notes = worksheet["notes"]
        _validate_csv_column(notes, notes.str.contains("\x00", regex=False), "Remove the NUL character from the note.")
    return worksheet.assign(unitspercase=_export_counts(worksheet["unitspercase"]),
                            actualcases=_export_counts(worksheet["actualcases"]))[[*fields, "notes"]]


def _money_cents(values, french_cad):
    text = values.str.strip()
    if french_cad:
        _validate_csv_column(
            values, ~text.str.fullmatch(FRENCH_CAD_PATTERN),
            'Use a nonnegative CAD amount with a decimal comma and up to two cents digits. '
            'Quote amounts such as "1 250,00" and use the same kind of space between all groups.',
        )
        text = text.str.replace(r"[ \u00a0\u202f]", "", regex=True).str.replace(",", ".", regex=False)
    else:
        _validate_csv_column(values, ~text.str.fullmatch(CAD_PATTERN),
                             'Use a nonnegative CAD amount with a decimal point and up to two cents digits. '
                             'Quote grouped amounts such as "1,250.00".')
        text = text.str.replace(",", "", regex=False)
    return text.map(lambda value: int(Decimal(value) * 100))


def _format_cad(cents):
    dollars, cents = divmod(cents, 100)
    return f"{dollars}.{cents:02d}"


def _csv_note(note):
    if note.startswith(("\t", "\r", "\n")) or re.match(r"[\s\ufeff]*[=+\-@\uff1d\uff0b\uff0d\uff20]", note):
        return "'" + note
    return note


def write_order_draft(
    worksheet_path: Path, note_path: Path, master_path: Path, minimums_path: Path, output: Path,
    *, french_cad: bool = False, include_notes: bool = False,
) -> tuple[int, str, int]:
    """Write a single draft and return the order count, spend and number of totals below minimum."""
    format_name = handoff_format(output)
    batch = _batch_details(note_path)
    worksheet = _read_worksheet(worksheet_path, include_notes)
    master = _read_export(master_path, ("UnitsPerCase", "CaseCostCAD"), "Item master", extra_keys=("VendorCode",))
    keys = master[["storecode", "itemno"]].apply(lambda column: column.str.upper())
    _validate_csv_column(master["itemno"], keys.duplicated(), "Use one item master row per store and item.")
    packs = _export_counts(master["unitspercase"])
    _validate_csv_column(master["unitspercase"], packs.eq(0), "Use at least one EA per case.")
    item_keys = master[["storecode", "itemno"]].itertuples(index=False, name=None)
    costs = _money_cents(master["casecostcad"], french_cad)
    items = dict(zip(item_keys, zip(master["vendorcode"], packs, costs)))

    rules = read_csv_fields(minimums_path, ("vendorcode", "minimumordercad"), "Supplier minimums",
                            compact_headers=True, skip_empty_records=True)
    suppliers = rules["vendorcode"].str.strip()
    _validate_csv_column(rules["vendorcode"], ~suppliers.str.fullmatch(KEY_PATTERN), KEY_HINT)
    _validate_csv_column(rules["vendorcode"], suppliers.str.upper().duplicated(), "Use one minimum per supplier.")
    minimums = dict(zip(suppliers, _money_cents(rules["minimumordercad"], french_cad)))

    groups = defaultdict(list)
    location, lines = worksheet.attrs["_csv_context"]
    for position, row in enumerate(worksheet.itertuples(index=False, name=None)):
        supplier, store, item, units_per_case, cases, notes = row
        source = f"{location}, line {lines[position]}"
        if (store, item) not in items:
            raise ValueError(f"{source}, column 'Item number': Restore the original store and item "
                             f"or add {store}/{item} to the priced master.")
        vendor, pack, cost = items[store, item]
        if supplier != vendor:
            raise ValueError(f"{source}, column 'Supplier': Restore the original supplier or check the item master. "
                             f"It lists {vendor}.")
        if units_per_case != pack:
            raise ValueError(f"{source}, column 'Units per case': The item master lists {pack}. "
                             "Check the case size against the batch.")
        if supplier not in minimums:
            raise ValueError(f"{source}, column 'Supplier': Add {supplier} to {minimums_path.name}. Enter 0 if it has no minimum.")
        groups[supplier, store].append((item, cases, cases * pack, cases * cost, notes))

    rows = []
    order_count = total = below_count = 0
    for (supplier, store), details in sorted(groups.items()):
        subtotal = sum(amount for _, _, _, amount, _ in details)
        count = sum(cases > 0 for _, cases, _, _, _ in details)
        minimum = minimums[supplier]
        shortfall = max(0, minimum - subtotal) if count else 0
        order_count += count
        total += subtotal
        below_count += shortfall > 0
        rows.extend((supplier, store, item, cases, ea, _format_cad(amount), "", "", notes)
                    for item, cases, ea, amount, notes in sorted(details))
        item_label = "Total" if format_name == "markdown" else ""
        rows.append((supplier, store, item_label, "", "",
                     _format_cad(subtotal), _format_cad(minimum), _format_cad(shortfall), ""))

    headers = COLUMNS
    if format_name == "csv":
        headers = ("Batch ID", *headers, "Subtotal (CAD)")
        rows = [
            (batch["Batch ID"], supplier, store, item, cases, ea, amount if item else "",
             minimum, shortfall, "" if item else amount, _csv_note(notes))
            for supplier, store, item, cases, ea, amount, minimum, shortfall, notes in rows
        ]
    if include_notes:
        headers = (*headers, "Notes")
    else:
        rows = [row[:-1] for row in rows]
    metadata = [
        *batch.items(),
        ("Units", "EA = eaches. Amounts are in CAD before tax and freight."),
        ("Minimum rule", "Apply the supplier minimum to each store with cases to order."),
        ("Source files", f"{worksheet_path.name}, {note_path.name}, {master_path.name}, {minimums_path.name}"),
        ("Export version", __version__),
    ]
    write_handoff_file(output, metadata, headers, rows,
                       input_paths=(worksheet_path, note_path, master_path, minimums_path), batch_note=False)
    return order_count, _format_cad(total), below_count
