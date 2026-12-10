"""Join checked orders to original buying keys and show cases."""

from pathlib import Path

from .data import _unit_counts, _validate_csv_column, read_csv_fields
from .handoff import write_handoff


MASTER_FIELDS = ("sku", "storecode", "itemno", "vendorcode", "unitspercase")
WORKSHEET_COLUMNS = ("Supplier", "Store", "Item number", "Units per case", "Suggested cases", "Actual cases", "Notes")


def _read_item_master(path):
    frame = read_csv_fields(path, MASTER_FIELDS, "Item master", compact_headers=True)
    _validate_csv_column(frame["sku"], frame["sku"].duplicated(), "Use one item master row per batch SKU.")
    for name in ("storecode", "itemno", "vendorcode"):
        codes = frame[name].str.strip()
        _validate_csv_column(
            frame[name], ~codes.str.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}"),
            "Use 1 to 40 ASCII letters, digits, dots, underscores or hyphens, starting with a letter or digit.",
        )
        frame[name] = codes
    original_keys = frame[["storecode", "itemno"]].apply(lambda column: column.str.upper())
    _validate_csv_column(
        frame["itemno"], original_keys.duplicated(), "Use one batch SKU per store and item number.",
    )
    packs = _unit_counts(frame["unitspercase"])
    _validate_csv_column(frame["unitspercase"], packs.eq(0), "Use at least one unit per case.")
    frame["unitspercase"] = packs
    return frame


def batch_note_path(worksheet: Path) -> Path:
    return worksheet.with_suffix(".batch.txt")


def _batch_details(summary):
    return (
        ("Batch ID", summary.run_id),
        ("Review week", summary.forecast_week),
        ("Approval expires (UTC)", summary.approval_expires_at),
    )


def write_buyer_batch_note(stream, summary) -> None:
    for label, value in _batch_details(summary):
        stream.write(f"{label}: {value}\n")


def write_buyer_worksheet(stream, format_name, summary, products, item_master) -> int:
    master = _read_item_master(item_master)
    checked = {
        sku: product for sku, product in products.items() if product.order_status == "ready_for_approval"
    }
    missing = sorted(checked.keys() - set(master["sku"]))
    if missing:
        location, _ = master.attrs["_csv_context"]
        line = master.attrs["_csv_header_line"]
        raise ValueError(f"{location}, line {line}, column 'sku': Add a row for {', '.join(missing)}.")

    rows = []
    for position, item in enumerate(master.itertuples(index=False)):
        product = checked.get(item.sku)
        if product is None:
            continue
        batch_pack = product.pack_size or 1
        if item.unitspercase != batch_pack:
            location, lines = master.attrs["_csv_context"]
            raise ValueError(
                f"{location}, line {lines[position]}, column 'unitspercase': Batch used {batch_pack} for {item.sku}. "
                "Correct the master or rebuild the current batch with matching --ordering-constraints."
            )
        cases = product.order_ready_quantity // batch_pack
        rows.append((item.vendorcode, item.storecode, item.itemno, batch_pack, cases, "", ""))

    metadata = _batch_details(summary) if format_name == "markdown" else ()
    rows.sort(key=lambda row: tuple(key.casefold() for key in row[:3]))
    write_handoff(stream, format_name, metadata, WORKSHEET_COLUMNS, rows)
    return len(rows)
