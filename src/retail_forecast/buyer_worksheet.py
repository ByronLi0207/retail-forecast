"""Join checked orders to original buying keys and show cases."""

from . import __version__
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


def write_buyer_worksheet(stream, format_name, summary, products, item_master, snapshot_name) -> int:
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

    metadata = (
        ("Batch ID", summary.run_id),
        ("Approval expires (UTC)", summary.approval_expires_at),
        ("Review week", summary.forecast_week),
        ("Business timezone", summary.business_timezone),
        ("Quantity units", "EA (each) and supplier cases"),
        ("Planning method", "Buffered mean" if summary.planning_policy == "buffered_baseline" else "Forecast"),
        ("Service quantile", f"{summary.service_quantile:.0%}"),
        ("Review interval (weeks)", summary.review_weeks),
        ("Lead time (weeks)", "Varies by SKU" if summary.sku_lead_times else summary.lead_weeks),
        ("Snapshot file", snapshot_name),
        ("Item master file", item_master.name),
        ("Export version", __version__),
    )
    rows.sort(key=lambda row: tuple(key.casefold() for key in row[:3]))
    write_handoff(stream, format_name, metadata, WORKSHEET_COLUMNS, rows)
    return len(rows)
