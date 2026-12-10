import csv

import pytest

from retail_forecast.cli import main
from retail_forecast.po_followup import write_po_followup


PLAN_HEADER = (
    "SKU,Store,Item number,Review week,First shortage week,Short in first shortage week (units),Next open receipt\n"
)


def read_table(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        metadata = {}
        for row in csv.reader(stream):
            if not row:
                break
            label, value, *_ = row
            metadata[label] = value
        reader = csv.DictReader(stream)
        return metadata, reader.fieldnames, list(reader)


def test_follows_raw_po_lines_for_the_next_booked_receipt(tmp_path, capsys):
    plan = tmp_path / "lead_time_plan.csv"
    # 25 EA in stock and 20 EA weekly demand leaves 5 EA after the first week.
    first_gap = 20 - (25 - 20)
    plan.write_text(
        PLAN_HEADER + f"SHOP1-000120,Shop1,000120,2026-12-07,2026-12-14,{first_gap},2026-12-21\n"
        "SHOP2-000120,Shop2,000120,2026-12-07,2026-12-07,7,\n"
        "SHOP3-000120,Shop3,000120,2026-12-07,2026-12-07,8,2026-12-21\n",
        encoding="utf-8-sig",
    )
    ledger = tmp_path / "open-pos.csv"
    ledger.write_text(
        ' Store Code , ITEM NO , PO Number , Vendor Code , Expected Date , Open EA \n\n'
        'Shop1,000120,0000802,DEMO-Z,2026/12/21,"1,250"\n'
        'Shop1,000120,0000801,DEMO-A,12/27/2026,12\n'
        'Shop1,000120,0000800,DEMO-A,2026-12-20,8\n'
        'Shop1,000120,0000803,DEMO-A,2026-12-28,9\n'
        'Shop3,000120,0000810,DEMO-A,2026-12-21,0\n',
        encoding="utf-8-sig",
    )
    output = tmp_path / "followup.csv"

    main(["export-po-followup", "--shortages", str(plan), "--open-pos", str(ledger), "--output", str(output)])
    assert capsys.readouterr().out.splitlines() == [
        "2 PO lines to chase. 2 shortages without a matching PO.", f"Wrote {output}.",
    ]
    assert output.read_bytes().startswith(b"\xef\xbb\xbf")
    metadata, _, rows = read_table(output)
    assert metadata["Review week"] == "2026-12-07"
    assert [(row["Supplier"], row["Store"], row["Item number"], row["PO number"], row["Expected arrival"],
             row["Open (EA)"], row["Shortage (EA)"], row["Action"]) for row in rows] == [
        ("DEMO-A", "Shop1", "000120", "0000801", "2026-12-27", "12", str(first_gap), "Chase PO"),
        ("DEMO-Z", "Shop1", "000120", "0000802", "2026-12-21", "1250", str(first_gap), "Chase PO"),
        ("", "Shop2", "000120", "", "", "", "7", "No open PO"),
        ("", "Shop3", "000120", "", "", "", "8", "Check PO ledger"),
    ]


def test_all_gaps_without_a_po_omit_empty_csv_columns_and_support_markdown(tmp_path):
    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text(
        PLAN_HEADER + "SHOP1-000120,Shop1,000120,2026-12-07,2026-12-07,5,\n",
        encoding="utf-8",
    )
    ledger = tmp_path / "open-pos.csv"
    ledger.write_text("StoreCode,ItemNo,PONumber,VendorCode,ExpectedWeek,OpenEA\n", encoding="utf-8")
    output = tmp_path / "followup.csv"
    assert write_po_followup(plan, ledger, output) == (0, 1)
    _, headers, rows = read_table(output)
    assert set(headers).isdisjoint({"Supplier", "PO number", "Expected arrival", "Open (EA)"})
    assert rows[0]["Action"] == "No open PO"

    markdown = tmp_path / "followup.md"
    assert write_po_followup(plan, ledger, markdown) == (0, 1)
    assert "| Shop1 | 000120 |" in markdown.read_text(encoding="utf-8")
    assert "No open PO" in markdown.read_text(encoding="utf-8")


def test_empty_shortage_result_accepts_omitted_source_columns(tmp_path):
    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text("SKU,Review week\nSHOP1-000120,2026-12-07\n", encoding="utf-8")
    ledger = tmp_path / "open-pos.csv"
    ledger.write_text("StoreCode,ItemNo,PONumber,VendorCode,ExpectedWeek,OpenEA\n", encoding="utf-8")
    output = tmp_path / "followup.csv"
    assert write_po_followup(plan, ledger, output) == (0, 0)
    _, headers, rows = read_table(output)
    assert "Action" in headers
    assert rows == []


def test_only_shortages_strictly_before_the_new_order_need_followup(tmp_path):
    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text(
        PLAN_HEADER.rstrip() + ",New order due\n"
        "SHOP1-000120,Shop1,000120,2026-12-07,2026-12-14,15,,2026-12-21\n"
        "SHOP1-000121,Shop1,000121,2026-12-07,2026-12-14,15,,2026-12-14\n"
        "SHOP1-000122,Shop1,000122,2026-12-07,2026-12-14,15,,2026-12-07\n",
        encoding="utf-8",
    )
    ledger = tmp_path / "open-pos.csv"
    ledger.write_text("StoreCode,ItemNo,PONumber,VendorCode,ExpectedWeek,OpenEA\n", encoding="utf-8")
    output = tmp_path / "followup.csv"
    assert write_po_followup(plan, ledger, output) == (0, 1)
    _, _, rows = read_table(output)
    assert [row["Item number"] for row in rows] == ["000120"]


@pytest.mark.parametrize(("expected", "units", "column", "message"), [
    ("12/32/2026", "14", "expectedweek", "Use YYYY-MM-DD"),
    ("2026-12-21", '"12,34"', "openea", "nonnegative whole units"),
])
def test_invalid_po_rows_report_physical_line_and_keep_previous_output(tmp_path, expected, units, column, message):
    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text(
        PLAN_HEADER + "SHOP1-000120,Shop1,000120,2026-12-07,2026-12-14,15,2026-12-21\n",
        encoding="utf-8",
    )
    ledger = tmp_path / "open-pos.csv"
    ledger.write_text(
        "StoreCode,ItemNo,PONumber,VendorCode,ExpectedWeek,OpenEA\n\n"
        f"Shop1,000120,0000802,DEMO-Z,{expected},{units}\n",
        encoding="utf-8-sig",
    )
    output = tmp_path / "followup.csv"
    output.write_text("previous result\n", encoding="utf-8")
    with pytest.raises(ValueError, match=rf"open-pos.csv\), line 3, column '{column}':.*{message}"):
        write_po_followup(plan, ledger, output)
    assert output.read_text(encoding="utf-8") == "previous result\n"
