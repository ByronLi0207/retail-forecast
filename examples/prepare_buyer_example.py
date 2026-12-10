"""Make an invented weekly replenishment example for three cafe stores."""

import argparse
from collections import Counter
import csv
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from retail_forecast.approval import current_review_week


WEEKLY_SALES_EA = (48, 20, 28, 36, 32, 16, 24, 12)
PO_LINES = (
    # SKU, PO number, arrival weeks from review, open units
    ("CAFE01-001200", "PO00081", 1, 24),
    ("CAFE01-001200", "PO00082", 1, 24),
    ("CAFE01-001202", "PO00083", 1, 8),
    ("CAFE01-001203", "PO00084", 2, 12),
    ("CAFE02-001204", "PO00085", 2, 16),
    ("CAFE02-001205", "PO00086", 1, 6),
    ("CAFE03-001200", "PO00087", 2, 24),
    ("CAFE03-001202", "PO00088", 1, 8),
    ("CAFE03-001203", "PO00089", 2, 12),
)


def write_csv(path, headers, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def prepare(output):
    review = current_review_week(ZoneInfo("America/Vancouver"))
    with Path(__file__).with_name("buyer_items.csv").open(encoding="utf-8-sig", newline="") as stream:
        items = {row["SKU"]: row for row in csv.DictReader(stream)}
    output.mkdir(parents=True, exist_ok=True)
    pos_sales, stock, availability = [], [], []
    for sku, item in items.items():
        store, number = item["StoreCode"], item["ItemNo"]
        weekly_units = WEEKLY_SALES_EA[int(number) - 1200] + 4 * (int(store[-1]) - 1)
        lead = int(item["LeadWeeks"])
        stock_units = lead * weekly_units
        if number == "001206":
            stock_units = "1,250"
        if sku == "CAFE01-001200":
            stock_units = 8
        if sku == "CAFE02-001201":
            stock_units = 12
        stock.append((sku, review, stock_units, store, number))
        for weeks_ago in range(72, 0, -1):
            week = review - timedelta(weeks=weeks_ago)
            pos_sales.append((store, number, week, weekly_units))
            if weeks_ago <= 4:
                status = "available"
                if sku == "CAFE03-001207" and weeks_ago == 1:
                    status = "unavailable"
                availability.append((sku, week, status))

    open_pos = []
    open_units = Counter()
    for sku, po, weeks, units in PO_LINES:
        item = items[sku]
        due = review + timedelta(weeks=weeks)
        open_pos.append((sku, item["StoreCode"], item["ItemNo"], po, item["VendorCode"], due, units))
        open_units[sku, due] += units

    write_csv(output / "pos-sales.csv", ("StoreCode", "ItemNo", "WeekStart", "NetSalesEA"), pos_sales)
    write_csv(output / "sales.csv", ("sku", "week", "units"), (
        (f"{store}-{number}", week, units) for store, number, week, units in pos_sales
    ))
    write_csv(output / "stock.csv", ("sku", "as_of", "on_hand", "StoreCode", "ItemNo"), stock)
    write_csv(output / "open-pos.csv", ("SKU", "StoreCode", "ItemNo", "PONumber", "VendorCode", "ExpectedWeek", "OpenEA"), open_pos)
    write_csv(output / "receipts.csv", ("sku", "due_week", "units"), (
        (sku, week, units) for (sku, week), units in sorted(open_units.items())
    ))
    write_csv(output / "availability.csv", ("sku", "week", "status"), availability)
    write_csv(output / "lead-times.csv", ("sku", "lead_weeks", "StoreCode", "ItemNo"), (
        (sku, row["LeadWeeks"], row["StoreCode"], row["ItemNo"]) for sku, row in items.items()
    ))
    write_csv(output / "packs.csv", ("sku", "pack_size", "minimum_order_quantity"), (
        (sku, row["UnitsPerCase"], row["MinimumOrderEA"]) for sku, row in items.items()
    ))
    return review


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Write the synthetic input CSVs here.")
    print(prepare(parser.parse_args().directory))
