import csv
from datetime import date
from pathlib import Path

import pytest

from retail_forecast.cli import main
from retail_forecast.po_followup import write_po_followup
from retail_forecast.weekly_inputs import prepare_weekly_inputs


@pytest.fixture
def exports(tmp_path):
    sources = {
        "pos.csv": (
            "\n store code , Item No , WEEK START , Net Sales EA \n"
            'North-01,000418,11/23/2026,"1,250.00"\n'
            "  , , ,  \nNorth-01,000418,2026-11-30,1200\n"
            "North-02,000577,2026/11/23,0\n"
            "North-02,000577,2026-11-30,20\n"
        ),
        "stock.csv": (
            "StoreCode,ItemNo,AsOf,OnHandEA\n"
            'North-01,000418,2026-12-07,"1,250"\n'
            "North-02,000577,12/7/2026,2\n"
        ),
        "open-pos.csv": (
            "StoreCode,ItemNo,PONumber,VendorCode,Expected Date,Open EA\n"
            'North-01,000418,001781,V-Dry,12/9/2026,"1,250.0"\n'
            "North-01,000418,001780,V-Dry,2026/12/09,10\n"
            "North-01,000418,001802,V-Dry,2026-12-11,36\n"
            "North-01,000418,001803,V-Dry,2026-12-07,0\n"
        ),
        "items.csv": (
            "StoreCode,ItemNo,VendorCode,UnitsPerCase,MinimumOrderEA,LeadWeeks,SKU\n"
            "North-01,000418,V-Dry,12,24,2,Item.000418\n"
            "North-02,000577,V-Beverage,6,6,1,Item.000577\n"
            "North-02,000811,V-Dry,12,12,3,Item.000811\n"
        ),
        "availability.csv": (
            "StoreCode,ItemNo,WeekStart,Status\n"
            "North-01,000418,2026-11-23, AVAILABLE \n"
            "North-01,000418,2026-11-30, unavailable \n"
        ),
    }
    paths = []
    for name, content in sources.items():
        path = tmp_path / name
        path.write_text(content, encoding="utf-8-sig")
        paths.append(path)
    return paths


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.reader(stream))


def test_prepare_reads_day_first_dates_in_all_exports(exports, tmp_path):
    for index, header, rows in (
        (0, "StoreCode,ItemNo,WeekStart,NetSalesEA", "North-01,000418,30/11/2026,35\n"),
        (1, "StoreCode,ItemNo,AsOf,OnHandEA", "North-01,000418,07/12/2026,6\n"),
        (2, "StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA",
         "North-01,000418,001781,V-Dry,09/12/2026,24\nNorth-01,000418,001782,V-Dry,12/01/2027,18\n"),
        (4, "StoreCode,ItemNo,WeekStart,Status", "North-01,000418,30/11/2026,available\n"),
    ):
        exports[index].write_text(f"{header}\n{rows}", encoding="utf-8")
    output = tmp_path / "prepared"
    main(["prepare-weekly-inputs", "--pos", str(exports[0]), "--stock", str(exports[1]),
          "--open-pos", str(exports[2]), "--item-master", str(exports[3]), "--availability", str(exports[4]),
          "--date-order", "dmy", "--output", str(output)])

    assert read_csv(output / "sales.csv")[1:] == [["Item.000418", "2026-11-30", "35"]]
    assert read_csv(output / "stock.csv")[1][:3] == ["Item.000418", "2026-12-07", "6"]
    assert read_csv(output / "availability.csv")[1:] == [["Item.000418", "2026-11-30", "available"]]
    assert read_csv(output / "receipts.csv")[1:] == [
        ["Item.000418", "2026-12-09", "24"], ["Item.000418", "2027-01-12", "18"],
    ]


def test_prepare_sums_opening_stock_from_distinct_bins(exports, tmp_path, capsys):
    exports[1].write_text(
        "StoreCode,ItemNo,AsOf,OnHandEA,Bin Code\n"
        "North-01,000418,2026-12-07,3,001\nNorth-01,000418,2026-12-07,8,1\n"
        "North-02,000577,2026-12-07,40,001\nNorth-02,000577,2026-12-07,2,PICK-12\n",
        encoding="utf-8",
    )
    output = tmp_path / "prepared"
    main(["prepare-weekly-inputs", "--pos", str(exports[0]), "--stock", str(exports[1]),
          "--open-pos", str(exports[2]), "--item-master", str(exports[3]), "--availability", str(exports[4]),
          "--stock-by-bin", "--output", str(output)])

    assert read_csv(output / "stock.csv") == [
        ["sku", "as_of", "on_hand", "StoreCode", "ItemNo"],
        ["Item.000418", "2026-12-07", "11", "North-01", "000418"],
        ["Item.000577", "2026-12-07", "42", "North-02", "000577"],
    ]
    assert "Coverage: 2 with stock counts." in capsys.readouterr().out


def test_prepare_seven_inputs_and_reconcile_original_pos_and_po(exports, tmp_path):
    output = tmp_path / "prepared"
    raw_po = exports[2].read_bytes()
    result = prepare_weekly_inputs(*exports, output)

    assert result.review_week == date(2026, 12, 7)
    assert (result.store_count, result.item_count, result.stock_count, result.availability_count) == (2, 2, 2, 1)
    assert (result.po_line_count, result.receipt_row_count) == (3, 2)
    # The two Wednesday lines add to 1,260 EA. Friday's 36 EA is separate.
    assert result.open_units == result.receipt_units == 1_250 + 10 + 36
    assert exports[2].read_bytes() == raw_po

    assert {path.name for path in output.iterdir()} == {
        "sales.csv", "stock.csv", "receipts.csv", "availability.csv", "items.csv", "lead-times.csv", "packs.csv",
    }
    assert (output / "receipts.csv").read_bytes().startswith(b"\xef\xbb\xbfsku,expected_date,units")
    assert read_csv(output / "receipts.csv") == [
        ["sku", "expected_date", "units"],
        ["Item.000418", "2026-12-09", "1260"],
        ["Item.000418", "2026-12-11", "36"],
    ]
    assert read_csv(output / "items.csv") == [
        ["SKU", "StoreCode", "ItemNo", "VendorCode", "UnitsPerCase"],
        ["Item.000418", "North-01", "000418", "V-Dry", "12"],
        ["Item.000577", "North-02", "000577", "V-Beverage", "6"],
    ]
    assert read_csv(output / "stock.csv")[1] == ["Item.000418", "2026-12-07", "1250", "North-01", "000418"]
    assert read_csv(output / "sales.csv")[1] == ["Item.000418", "2026-11-23", "1250"]
    assert read_csv(output / "availability.csv")[1] == ["Item.000418", "2026-11-23", "available"]
    assert read_csv(output / "lead-times.csv")[1] == ["Item.000418", "2", "North-01", "000418", "V-Dry"]
    assert read_csv(output / "packs.csv")[1] == ["Item.000418", "12", "24"]


@pytest.mark.parametrize("canonical_headers", [False, True], ids=["export", "canonical-precedence"])
def test_business_central_ledger_works_for_planning_and_followup(exports, tmp_path, canonical_headers):
    ledger = exports[2]
    header = ("Location Code,No.,Document No.,Buy-from Vendor No.,Expected Receipt Date,"
              "Outstanding Qty. (Base),Outstanding Quantity")
    row = 'North-01,000418,001781,00018,12/9/2026,"1,248.00",104'
    if canonical_headers:
        header += ",StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA"
        row = "Ignore,Ignore,Ignore,Ignore,Ignore,Ignore,104,North-01,000418,001781,00018,12/9/2026,1248"
    ledger.write_text(header + "\n" + row + "\n", encoding="utf-8-sig")

    output = tmp_path / "prepared"
    result = prepare_weekly_inputs(*exports, output)
    assert result.open_units == result.receipt_units == 1248
    assert read_csv(output / "receipts.csv")[1:] == [["Item.000418", "2026-12-09", "1248"]]

    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text(
        "SKU,Store,Item number,Review week,First shortage week,First shortage date,"
        "Short in first shortage week (units),Next open receipt\n"
        "Item.000418,North-01,000418,2026-12-07,2026-12-07,2026-12-08,8,2026-12-09\n",
        encoding="utf-8",
    )
    followup = tmp_path / "followup.csv"
    assert write_po_followup(plan, ledger, followup) == (1, 0)
    assert read_csv(followup)[1:] == [
        ["00018", "North-01", "000418", "Chase PO", "2026-12-08", "8", "001781", "2026-12-09", "1248"],
    ]


@pytest.mark.parametrize(
    ("index", "before", "after", "message"),
    [
        (0, "1,250.00", "12,50.00", r"pos\.csv\), line 3, column 'netsalesea':.*correctly grouped"),
        (0, "1200", "12.5", r"pos\.csv\), line 5, column 'netsalesea':.*whole units"),
        (0, "North-01,000418,2026-11-30,1200\n", "",
         r"pos\.csv\), line 3, column 'weekstart': Add a sales row for Item\.000418 for Monday 2026-11-30"),
        (1, "12/7/2026", "11/30/2026", r"stock\.csv\), line 3, column 'asof': Supply opening stock for Monday"),
        (2, "12/9/2026", "12/6/2026", r"open-pos\.csv\), line 2, column 'expecteddate': Reconcile open receipts"),
        (2, ",001781,", ",=001781,", r"open-pos\.csv\), line 2, column 'ponumber': Use an original PO number"),
        (2, '1,250.0', '999,999,999', r"open-pos\.csv\), line 2, column 'openea': Confirm the open quantities"),
        (3, "Item.000577", "item.000418", r"items\.csv\), line 3, column 'sku': Use a different SKU"),
        (4, " AVAILABLE ", "unknown", r"availability\.csv\), line 2, column 'status': Use available or unavailable"),
    ],
)
def test_prepare_bad_exports_report_original_file_line_and_column(exports, tmp_path, index, before, after, message):
    source = exports[index]
    source.write_text(source.read_text(encoding="utf-8-sig").replace(before, after), encoding="utf-8-sig")
    output = tmp_path / "prepared"
    with pytest.raises(ValueError, match=message):
        prepare_weekly_inputs(*exports, output)
    assert not output.exists()


@pytest.mark.parametrize(
    ("header", "issue"),
    [
        ("StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate", "missing required columns: OpenEA"),
        ("StoreCode,ItemNo,PONumber,VendorCode", "missing required columns: ExpectedDate, OpenEA"),
        ("", "missing CSV header"),
    ],
    ids=("one-missing", "two-missing", "no-header"),
)
def test_prepare_po_header_error_names_documented_columns(exports, tmp_path, header, issue):
    exports[2].write_text(header + "\n", encoding="utf-8-sig")
    output = tmp_path / "prepared"

    with pytest.raises(ValueError, match=r"open-pos\.csv\), line 1") as error:
        prepare_weekly_inputs(*exports, output)

    message = str(error.value)
    assert issue in message
    assert "Expected columns: StoreCode, ItemNo, PONumber, VendorCode, ExpectedDate, OpenEA." in message
    assert not output.exists()


@pytest.mark.parametrize(
    ("index", "before", "day_first", "message"),
    [
        pytest.param(1, "12/7/2026", "07/12/2026", r"stock\.csv\), line 3, column 'asof': Use a Monday",
                     id="monday-stock"),
        pytest.param(2, "12/9/2026", "15/12/2026", r"open-pos\.csv\), line 2, column 'expecteddate':",
                     id="unparseable-eta"),
        pytest.param(2, "12/9/2026", "09/12/2026",
                     r"open-pos\.csv\), line 2, column 'expecteddate': Reconcile.*ETA was read as 2026-09-12",
                     id="overdue-eta"),
    ],
)
def test_prepare_explains_day_first_dates(exports, tmp_path, index, before, day_first, message):
    source = exports[index]
    source.write_text(source.read_text(encoding="utf-8-sig").replace(before, day_first), encoding="utf-8-sig")
    output = tmp_path / "prepared"
    with pytest.raises(ValueError, match=message) as error:
        prepare_weekly_inputs(*exports, output)
    assert "US MM/DD/YYYY" in str(error.value)
    assert "Convert day-first dates to YYYY-MM-DD." in str(error.value)
    assert not output.exists()


def test_prepare_can_refresh_and_keeps_previous_files_when_replacement_fails(exports, tmp_path, monkeypatch):
    output = tmp_path / "prepared"
    prepare_weekly_inputs(*exports, output)
    previous = {path.name: path.read_bytes() for path in output.iterdir()}
    sales = exports[0]
    sales.write_text(sales.read_text(encoding="utf-8-sig").replace("1200", "1251"), encoding="utf-8")
    replace = Path.replace

    def fail_stock_replacement(path, target):
        if path.name == "stock.csv":
            raise OSError("Stock file is open in another app.")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_stock_replacement)
        with pytest.raises(OSError, match="Stock file is open"):
            prepare_weekly_inputs(*exports, output)
    assert {path.name: path.read_bytes() for path in output.iterdir()} == previous
    prepare_weekly_inputs(*exports, output)
    assert "1251" == read_csv(output / "sales.csv")[2][2]
    assert (output / "stock.csv").read_bytes() == previous["stock.csv"]


def test_prepare_header_only_po_ledger_still_writes_receipts_schema(exports, tmp_path):
    po = exports[2]
    header = po.read_text(encoding="utf-8-sig").splitlines()[0]
    po.write_text(header + "\n", encoding="utf-8")
    output = tmp_path / "prepared"
    result = prepare_weekly_inputs(*exports, output)
    assert result.po_line_count == result.receipt_row_count == result.open_units == result.receipt_units == 0
    assert read_csv(output / "receipts.csv") == [["sku", "expected_date", "units"]]


def test_prepare_keeps_open_po_due_on_review_monday(exports, tmp_path):
    po = exports[2]
    po.write_text(po.read_text(encoding="utf-8-sig").replace("001803,V-Dry,2026-12-07,0", "001803,V-Dry,2026-12-07,48"),
                  encoding="utf-8-sig")
    output = tmp_path / "prepared"
    result = prepare_weekly_inputs(*exports, output)
    assert (result.po_line_count, result.receipt_row_count, result.receipt_units) == (4, 3, 1_250 + 10 + 36 + 48)
    assert read_csv(output / "receipts.csv")[1] == ["Item.000418", "2026-12-07", "48"]


def test_prepare_cli_prints_coverage_and_reconciliation_before_the_path(exports, tmp_path, capsys):
    output = tmp_path / "prepared"
    arguments = ["prepare-weekly-inputs"]
    for flag, path in zip(("--pos", "--stock", "--open-pos", "--item-master", "--availability"), exports):
        arguments.extend((flag, str(path)))
    main([*arguments, "--output", str(output)])

    assert capsys.readouterr().out.splitlines() == [
        "Prepared 2 store-item pairs across 2 stores for 2026-12-07.",
        "Coverage: 2 with stock counts. 1 with availability records.",
        "Open POs: 3 lines and 1296 EA in, 2 receipt rows and 1296 EA out.",
        f"Wrote 7 planning CSVs to {output}.",
    ]


def test_prepare_accepts_sunday_labels_in_pos_and_availability(exports, tmp_path, capsys):
    pos, stock, ledger, items, availability = exports
    pos.write_text(
        "StoreCode,ItemNo,Week Ending,NetSalesEA\n"
        "North-01,000418,11/29/2026,28\n"
        "North-01,000418,12/6/2026,35\n",
    )
    stock.write_text("StoreCode,ItemNo,AsOf,OnHandEA\nNorth-01,000418,2026-12-07,8\n")
    availability.write_text("StoreCode,ItemNo,Week Ending,Status\nNorth-01,000418,12/6/2026,available\n")
    output = tmp_path / "prepared"

    main([
        "prepare-weekly-inputs", "--pos", str(pos), "--stock", str(stock), "--open-pos", str(ledger),
        "--item-master", str(items), "--availability", str(availability), "--output", str(output),
        "--week-anchor", "sun",
    ])

    assert "for 2026-12-07." in capsys.readouterr().out
    assert read_csv(output / "sales.csv")[1:] == [
        ["Item.000418", "2026-11-23", "28"],
        ["Item.000418", "2026-11-30", "35"],
    ]
    assert read_csv(output / "availability.csv")[1:] == [["Item.000418", "2026-11-30", "available"]]
    assert read_csv(output / "stock.csv")[1][1] == "2026-12-07"
    assert read_csv(output / "receipts.csv")[1][1] == "2026-12-09"


@pytest.fixture
def sunday_single_pair(exports):
    pos, stock, ledger, _, availability = exports
    pos.write_bytes(
        ('StoreCode,ItemNo,WeekStart,Week Ending,NetSalesEA,Description\r\n'
         'North-01,000418,2027-01-03,2026-12-28,"1,200.00",Caf\u00e9\r\n').encode("utf-8-sig")
    )
    stock.write_text("StoreCode,ItemNo,AsOf,OnHandEA\nNorth-01,000418,2027-01-04,8\n")
    ledger.write_text(
        "StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA\nNorth-01,000418,001781,V-Dry,2027-01-07,12\n",
    )
    availability.write_bytes(
        ("StoreCode,ItemNo,WeekStart,Week Ending,Status\r\n"
         "North-01,000418,2027-01-03,2026-12-28,available\r\n").encode("utf-8-sig")
    )
    return exports


def test_sunday_labels_keep_exact_columns_across_year_boundary(sunday_single_pair, tmp_path):
    output = tmp_path / "prepared"
    result = prepare_weekly_inputs(*sunday_single_pair, output, week_anchor="sun")

    assert result.review_week == date(2027, 1, 4)
    assert read_csv(output / "sales.csv")[1:] == [["Item.000418", "2026-12-28", "1200"]]
    assert read_csv(output / "availability.csv")[1:] == [["Item.000418", "2026-12-28", "available"]]
    assert read_csv(output / "receipts.csv")[1:] == [["Item.000418", "2027-01-07", "12"]]


def test_prepare_aligns_sunday_pos_with_monday_availability(sunday_single_pair, tmp_path, capsys):
    pos, stock, ledger, items, availability = sunday_single_pair
    availability.write_bytes(
        ("StoreCode,ItemNo,WeekStart,Week Ending,Status\r\n"
         "North-01,000418,2026-12-28,2027-01-04,available\r\n").encode("utf-8-sig")
    )
    output = tmp_path / "prepared"

    main([
        "prepare-weekly-inputs", "--pos", str(pos), "--stock", str(stock),
        "--open-pos", str(ledger), "--item-master", str(items), "--availability", str(availability),
        "--week-anchor", "sun", "--availability-week-anchor", "mon", "--output", str(output),
    ])

    assert "for 2027-01-04." in capsys.readouterr().out
    assert read_csv(output / "sales.csv")[1:] == [["Item.000418", "2026-12-28", "1200"]]
    assert read_csv(output / "availability.csv")[1:] == [["Item.000418", "2026-12-28", "available"]]
    assert read_csv(output / "stock.csv")[1][:3] == ["Item.000418", "2027-01-04", "8"]
    assert read_csv(output / "receipts.csv")[1:] == [["Item.000418", "2027-01-07", "12"]]


@pytest.mark.parametrize(("index", "old", "new", "error"), [
    (0, "1,200.00", "1\u202f200,00", r"pos\.csv\), line 2, column 'netsalesea':.*whole units"),
    (4, "2027-01-03,2026-12-28", ",2027-01-03",
     r"availability\.csv\), line 2, column 'weekstart': Use a Sunday"),
    (4, "2027-01-03,2026-12-28", "2026-12-28,2027-01-03",
     r"availability\.csv\), line 2, column 'weekstart': Use a Sunday"),
], ids=("invalid-units", "blank-exact-label", "mixed-weekdays"))
def test_sunday_exports_reject_ambiguous_inputs(sunday_single_pair, tmp_path, index, old, new, error):
    source = sunday_single_pair[index]
    source.write_bytes(source.read_bytes().replace(old.encode("utf-8"), new.encode("utf-8")))
    output = tmp_path / "prepared"

    with pytest.raises(ValueError, match=error):
        prepare_weekly_inputs(*sunday_single_pair, output, week_anchor="sun")
    assert not output.exists()


@pytest.mark.parametrize(("extra_date", "hint"), [
    ("2027-01-03", r"one sales count per store, item and Sunday label"),
    ("2027-01-17", r"with Sunday label 2027-01-10"),
], ids=("duplicate", "missing-week"))
def test_sunday_grid_errors_name_source_labels(sunday_single_pair, tmp_path, extra_date, hint):
    pos = sunday_single_pair[0]
    with pos.open("ab") as source:
        source.write(f"North-01,000418,{extra_date},unused,12,Notebook\r\n".encode("utf-8"))

    with pytest.raises(ValueError, match=hint):
        prepare_weekly_inputs(*sunday_single_pair, tmp_path / "prepared", week_anchor="sun")


def test_day_first_keeps_exact_dates_with_bom_crlf_and_sunday_labels(sunday_single_pair, tmp_path):
    pos, stock, ledger, _, availability = sunday_single_pair
    pos.write_bytes(pos.read_bytes().replace(b"2027-01-03", b"3/1/2027"))
    availability.write_bytes(availability.read_bytes().replace(b"2027-01-03", b"3/1/2027"))
    stock.write_bytes(stock.read_bytes().replace(b"2027-01-04", b"2027/1/4"))
    ledger.write_bytes(
        ('StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,Expected Receipt Date,OpenEA,Description\r\n'
         'North-01,000418,000021,V-Dry,7/1/2027,2027-05-06,"1,250.00",Caf\u00e9\r\n').encode("utf-8-sig")
    )
    output = tmp_path / "prepared"

    result = prepare_weekly_inputs(*sunday_single_pair, output, week_anchor="sun", day_first=True)

    assert result.review_week == date(2027, 1, 4)
    assert read_csv(output / "sales.csv")[1:] == [["Item.000418", "2026-12-28", "1200"]]
    assert read_csv(output / "availability.csv")[1:] == [["Item.000418", "2026-12-28", "available"]]
    assert read_csv(output / "receipts.csv")[1:] == [["Item.000418", "2027-01-07", "1250"]]


@pytest.mark.parametrize(("source_date", "hint"), [
    ("", "Use YYYY-MM-DD"),
    ("12/31/2027", "Use YYYY-MM-DD"),
    ("29/02/2027", "Use YYYY-MM-DD"),
    ("12/01/2026", "The ETA was read as 2026-01-12"),
], ids=("blank-exact", "month-first", "nonleap", "parsed-but-overdue"))
def test_day_first_rejects_bad_receipt_without_falling_back(sunday_single_pair, tmp_path, source_date, hint):
    sunday_single_pair[2].write_bytes(
        ("StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,Expected Receipt Date,OpenEA\r\n\r\n"
         f"North-01,000418,000021,V-Dry,{source_date},2027-01-07,12\r\n").encode("utf-8-sig")
    )
    output = tmp_path / "prepared"

    with pytest.raises(ValueError, match=rf"open-pos\.csv\), line 3, column 'expecteddate':.*{hint}.*DD/MM/YYYY"):
        prepare_weekly_inputs(*sunday_single_pair, output, week_anchor="sun", day_first=True)
    assert not output.exists()


def test_bin_stock_accepts_one_unicode_bin_with_bom_crlf_and_grouped_count(sunday_single_pair, tmp_path):
    sunday_single_pair[1].write_bytes(
        ('StoreCode,ItemNo,AsOf,OnHandEA,BinCode\r\n'
         'North-01,000418,4/1/2027,"1,250.00",R\u00e9serve-01\r\n').encode("utf-8-sig")
    )
    output = tmp_path / "prepared"

    result = prepare_weekly_inputs(*sunday_single_pair, output, week_anchor="sun", day_first=True, stock_by_bin=True)

    assert result.stock_count == 1
    assert read_csv(output / "stock.csv")[1:] == [["Item.000418", "2027-01-04", "1250", "North-01", "000418"]]


@pytest.mark.parametrize(("rows", "error"), [
    ('North-01,000418,2027-01-04,12,\r\n', r"line 3, column 'bincode': Use a nonblank"),
    ('North-01,000418,2027-01-04,12,Pick-A\r\nNorth-01,000418,2027-01-04,3, pick-a \r\n',
     r"line 4, column 'bincode': Use one stock count"),
    ('North-01,000418,2027-01-04,"1\u202f250,00",001\r\n', r"line 3, column 'onhandea':.*whole units"),
    ('North-01,000418,2027-01-04,999999999,001\r\nNorth-01,000418,2027-01-04,1,1\r\n',
     r"line 3, column 'onhandea': The total opening stock.*nine digits"),
], ids=("blank-bin", "duplicate-bin", "localized-count", "overflow"))
def test_bin_stock_rejects_bad_records_without_replacing_stock(sunday_single_pair, tmp_path, rows, error):
    sunday_single_pair[1].write_bytes(("StoreCode,ItemNo,AsOf,OnHandEA,BinCode\r\n\r\n" + rows).encode("utf-8-sig"))
    output = tmp_path / "prepared"
    output.mkdir()
    previous = output / "stock.csv"
    previous.write_bytes(b"previous stock")

    with pytest.raises(ValueError, match=rf"stock\.csv\), {error}"):
        prepare_weekly_inputs(*sunday_single_pair, output, week_anchor="sun", stock_by_bin=True)
    assert previous.read_bytes() == b"previous stock"


def test_bin_stock_needs_a_bin_header(exports, tmp_path):
    with pytest.raises(ValueError, match="missing required columns: BinCode"):
        prepare_weekly_inputs(*exports, tmp_path / "prepared", stock_by_bin=True)
