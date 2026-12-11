from hashlib import sha256

import numpy as np
import pandas as pd
import pytest

from retail_forecast.data import (
    FIELDS, clean_invoice_lines, prepare_data, read_availability, read_csv_fields, read_inbound, read_weekly_sales,
    read_workbook,
)
from retail_forecast.pipeline import read_inventory


def sales_line(date, invoice="123456", sku="11111", units=6, price=2, description="Canvas bag"):
    return dict(zip(("date", "invoice", "sku", "units", "price", "description"),
                    (date, invoice, sku, units, price, description)))


def test_rejects_returns_adjustments_and_invalid_prices():
    raw = pd.DataFrame([
        sales_line("2020-01-06"),
        sales_line("2020-01-06", invoice="C123456"),
        sales_line("2020-01-06", units=-1),
        sales_line("2020-01-06", sku="POST"),
        sales_line("2020-01-06", units=0.5),
        sales_line("2020-01-06", price=0),
        sales_line("2020-01-06", price=1_001),
        sales_line("2020-01-06", price=np.nan),
        sales_line("not a date"),
    ])
    sales, audit = clean_invoice_lines(raw)
    assert sales["units"].tolist() == [6]
    assert audit["cancellation_or_return"] == 2
    assert audit["non_merchandise_code"] == 1
    assert audit["invalid_quantity"] == 1
    assert audit["invalid_price"] == 3
    assert audit["invalid_date"] == 1
    assert audit["raw_rows"] == 9


def test_only_one_multiset_of_overlap_rows_is_retained(monkeypatch):
    def row(date, quantity):
        return [123456, "11111", "Canvas bag", quantity, pd.Timestamp(date), 2]
    first = pd.DataFrame([
        row("2010-11-30", 1), row("2010-12-01", 2), row("2010-12-01", 2),
    ], columns=FIELDS)
    second = pd.DataFrame([
        row("2010-12-01", 2), row("2010-12-01", 2), row("2010-12-02", 5),
    ], columns=FIELDS)
    monkeypatch.setattr(pd, "read_excel", lambda *args, **kwargs: {"Year 2009-2010": first, "Year 2010-2011": second})
    raw = read_workbook(None)
    assert raw["units"].tolist() == [1, 2, 2, 5]
    assert raw.attrs["overlap_rows_removed"] == 2


def test_cohort_freeze_and_confirmed_availability(tmp_path):
    weeks = pd.date_range("2020-01-06", periods=40, freq="W-MON")
    rows = [sales_line(week) for week in weeks]
    rows += [sales_line(week, sku="22222") for week in weeks[::3]]
    rows += [sales_line(week, sku="33333", units=20_000) for week in weeks[-8:]]
    rows.append(sales_line(weeks[-1] + pd.Timedelta(days=6), sku="11111", units=250))
    raw = pd.DataFrame(rows)
    result = prepare_data(raw, calibration_weeks=4, test_weeks=4)
    assert set(result.catalog["sku"]) == {"11111", "22222"}
    assert result.catalog.set_index("sku").loc["22222", "segment"] == "intermittent"
    intermittent = result.panel.loc[result.panel["sku"] == "22222"]
    assert intermittent["zero_sales_run_weeks"].max() == 2
    assert len(result.panel) == 80
    path = tmp_path / "availability.csv"
    path.write_text("sku,week\n11111,2020-02-03\n")
    known = read_availability(path)
    screened = prepare_data(raw, calibration_weeks=4, test_weeks=4, availability=known)
    assert set(screened.panel["sku"]) == {"22222"}
    assert screened.audit["quarantined_skus"] == 1
    assert screened.exclusions.set_index("sku")["reason"].to_dict() == {
        "11111": "confirmed_unavailability", "33333": "insufficient_positive_history",
    }


def test_inventory_is_integer_unique_and_normalized(tmp_path):
    path = tmp_path / "stock.csv"
    path.write_text("sku,as_of,on_hand\n12345b,2020-01-06,24\n")
    assert read_inventory(path).iloc[0].to_dict() == {"sku": "12345B", "as_of": pd.Timestamp("2020-01-06"), "on_hand": 24}
    path.write_text("sku,as_of,on_hand\n12345,2020-01-06,2.3\n")
    with pytest.raises(ValueError, match="whole units"):
        read_inventory(path)


@pytest.mark.parametrize(("reader", "date_column", "quantity_column"), [
    (read_inventory, "as_of", "on_hand"),
    (read_inbound, "due_week", "units"),
])
def test_stock_and_receipt_readers_accept_warehouse_exports(tmp_path, reader, date_column, quantity_column):
    path = tmp_path / "warehouse-export.csv"
    path.write_bytes((
        f" Warehouse , {quantity_column.upper()} , SKU , {date_column.upper()} \r\n"
        '\r\n  \r\n"North, loading dock","1,250", sku-a ,2024-12-30\r\n'
    ).encode("utf-8-sig"))

    assert reader(path).to_dict("records") == [
        {"sku": "SKU-A", date_column: pd.Timestamp("2024-12-30"), quantity_column: 1250},
    ]


@pytest.mark.parametrize(("reader", "filename", "header", "row", "match"), [
    (read_inventory, "dated-stock.csv", "sku,as_of,on_hand", "SKU-B,2024-12-30,",
     r"dated-stock\.csv\), line 5, column 'on_hand':.*Fill in blank counts"),
    (read_inbound, "open-receipts.csv", "sku,due_week,units", 'SKU-B,2024-12-30,"1,25"',
     r"open-receipts\.csv\), line 5, column 'units':.*correctly grouped thousands"),
    (read_inbound, "open-receipts.csv", "sku,due_week,units", "SKU-B,2024-12-31,0",
     r"open-receipts\.csv\), line 5, column 'due_week': Use a Monday in YYYY-MM-DD format"),
])
def test_stock_and_receipt_errors_locate_bad_cells(tmp_path, reader, filename, header, row, match):
    path = tmp_path / filename
    path.write_bytes((
        f'{header},warehouse\r\nSKU-A,2024-12-30,1250,"North\r\nloading dock"\r\n\r\n{row},North\r\n'
    ).encode("utf-8-sig"))

    with pytest.raises(ValueError, match=match):
        reader(path)


def test_inventory_rejects_values_under_an_unnamed_header(tmp_path):
    path = tmp_path / "stock.csv"
    path.write_text("sku,as_of,on_hand,\nPANTRY-LG,2024-12-30,1,200\n")
    with pytest.raises(ValueError, match=r"stock\.csv\), line 2, column 4:.*unnamed.*thousands"):
        read_inventory(path)

    path.write_text('sku,as_of,on_hand,\nPANTRY-LG,2024-12-30,"1,200",\n')
    assert read_inventory(path)["on_hand"].tolist() == [1200]


def test_inventory_accepts_multiple_blank_export_tail_columns(tmp_path):
    path = tmp_path / "stock.csv"
    path.write_bytes("sku,as_of,on_hand,,\r\nPANTRY-LG,2024-12-30,12,,\r\n".encode("utf-8-sig"))
    assert read_inventory(path)["on_hand"].tolist() == [12]

    path.write_text("sku,as_of,on_hand,,\nPANTRY-LG,2024-12-30,12,,stray\n")
    with pytest.raises(ValueError, match=r"stock\.csv\), line 2, column 5:.*unnamed header"):
        read_inventory(path)


@pytest.mark.parametrize(("contents", "issue"), [
    ("Store Code,Item Number,Week Start,Quantity Sold,\n007,001204,2026-11-30,14,\n",
     "missing required columns: ItemNo, NetSalesEA"),
    ("", "missing CSV header"),
])
def test_csv_header_error_lists_the_full_expected_schema(tmp_path, contents, issue):
    path = tmp_path / "pos.csv"
    path.write_bytes(contents.encode("utf-8-sig"))
    fields = ("StoreCode", "ItemNo", "WeekStart", "NetSalesEA")

    with pytest.raises(ValueError, match=rf"pos\.csv\), line 1: {issue}.*Expected columns: {', '.join(fields)}"):
        read_csv_fields(path, fields, "POS weekly sales", compact_headers=True)


def test_weekly_sales_round_trips_through_locked_parquet_engine(tmp_path):
    panel = pd.DataFrame({"sku": ["11111"], "week": [pd.Timestamp("2020-01-06")], "units": [6]})
    path = tmp_path / "weekly_sales.parquet"
    panel.to_parquet(path, index=False)
    pd.testing.assert_frame_equal(pd.read_parquet(path), panel)


@pytest.mark.parametrize(
    "reader,contents",
    [
        (read_inventory, "sku,as_of,on_hand\nEXTRA,21212,2020-01-06,2\n"),
        (read_inventory, "sku,as_of,on_hand\n21212,1\n"),
        (read_availability, "sku,week\nEXTRA,21212,2011-10-03\n"),
    ],
)
def test_csv_rejects_rows_with_wrong_field_count(tmp_path, reader, contents):
    path = tmp_path / "rows.csv"
    path.write_text(contents)
    with pytest.raises(ValueError, match="record 2.*fields"):
        reader(path)


def test_weekly_sales_reads_warehouse_export_without_retaining_extra_columns(tmp_path):
    path = tmp_path / "warehouse-export.csv"
    content = (
        ' Warehouse , SKU , Week , Units \r\n'
        '   \r\n'
        '"North, loading\r\ndock", sku-a ,2024-01-01,"1,200"\r\n'
        'North,sku-a,2024-01-08,0\r\n'
    ).encode("utf-8-sig")
    path.write_bytes(content)
    sales = read_weekly_sales(path)
    assert sales.to_dict("records") == [
        {"sku": "SKU-A", "week": pd.Timestamp("2024-01-01"), "units": 1200},
        {"sku": "SKU-A", "week": pd.Timestamp("2024-01-08"), "units": 0},
    ]
    assert sales.attrs["sha256"] == sha256(content).hexdigest()


def test_required_units_error_keeps_physical_line_after_multiline_extra_field(tmp_path):
    path = tmp_path / "warehouse-export.csv"
    path.write_bytes(
        b'SKU,Week,Units,Warehouse\r\n\r\n'
        b'sku-a,2024-01-01,"1,200","North\r\nloading dock"\r\n'
        b'sku-a,2024-01-08,,North\r\n'
    )
    with pytest.raises(ValueError, match=r"warehouse-export\.csv\), line 5, column 'units':.*Fill in blank"):
        read_weekly_sales(path)


def test_custom_weekly_csv_requires_a_dense_calendar(tmp_path):
    path = tmp_path / "weekly.csv"
    path.write_text("sku,week,units\nITEM-A,2024-01-01,10\nitem-b,2024-01-08,0\n")
    with pytest.raises(ValueError, match=r"weekly\.csv\), line 2, column 'week':.*ITEM-A.*2024-01-08.*0"):
        read_weekly_sales(path)
    path.write_text("sku,week,units\nITEM-A,2024-01-01,10\nitem-a,2024-01-15,0\n")
    with pytest.raises(ValueError, match=r"weekly\.csv\), line 3, column 'week':.*2024-01-08.*every SKU"):
        read_weekly_sales(path)
    path.write_text("sku,week,units\nITEM-A,2024-01-02,10\n")
    with pytest.raises(ValueError, match="Monday"):
        read_weekly_sales(path)


def test_custom_segment_frequencies_use_positive_weeks_only(tmp_path):
    from retail_forecast.data import prepare_weekly_sales, read_weekly_sales

    weeks = pd.date_range("2024-01-01", periods=48, freq="W-MON")
    rows = ["sku,week,units"]
    for i, monday in enumerate(weeks):
        rows.extend([f"SKU-1,{monday.date()},20", f"sku-2,{monday.date()},{3 if i % 2 else 0}"])
    path = tmp_path / "weekly.csv"
    path.write_text("\n".join(rows))
    prepared = prepare_weekly_sales(read_weekly_sales(path))
    assert prepared.audit["last_full_week"] == str(weeks[-1].date())
    assert prepared.panel.shape[0] == 96
    assert prepared.catalog.set_index("sku").loc["SKU-2", "segment"] == "intermittent"


@pytest.mark.parametrize(("row", "match"), [
    ("UNKNOWN,2024-02-05", "unknown SKU codes: UNKNOWN"),
    ("PANTRY-LG,2024-12-30", "weeks outside the full sales calendar: 2024-12-30"),
])
def test_availability_must_match_the_sales_calendar_and_catalog(tmp_path, row, match):
    from pathlib import Path
    from retail_forecast.data import prepare_weekly_sales, read_weekly_sales

    sales = read_weekly_sales(Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv")
    path = tmp_path / "availability.csv"
    path.write_text(f"sku,week\n{row}\n")
    with pytest.raises(ValueError, match=match):
        prepare_weekly_sales(sales, availability=read_availability(path))
