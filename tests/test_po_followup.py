import csv

import pytest

from retail_forecast.cli import main
from retail_forecast.po_followup import write_po_followup


PLAN_HEADER = (
    "SKU,Store,Item number,Review week,First shortage week,Short in first shortage week (units),Next open receipt\n"
)


def read_table(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        return reader.fieldnames, list(reader)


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
        ' Store Code , ITEM NO , PO Number , Vendor Code , Expected Date , Open EA \n\n , , , , , \n'
        'Shop1,000120,0000802,DEMO-Z,2026/12/21,"1,250.0"\n'
        'Shop1,000120,0000801,DEMO-A,12/27/2026,12\n'
        'Shop1,000120,0000800,DEMO-A,2026-12-20,8\n'
        'Shop1,000120,0000803,DEMO-A,2026-12-28,9\n'
        'Shop3,000120,0000810,DEMO-A,2026-12-21,0\n',
        encoding="utf-8-sig",
    )
    output = tmp_path / "followup.csv"
    note = tmp_path / "followup.batch.txt"

    main(["export-po-followup", "--shortages", str(plan), "--open-pos", str(ledger), "--output", str(output)])
    assert capsys.readouterr().out.splitlines() == [
        "2 PO lines to chase. 2 shortages without a matching PO.", f"Wrote {output}.", f"Wrote {note}.",
    ]
    assert output.read_bytes().startswith(b"\xef\xbb\xbf")
    headers, rows = read_table(output)
    assert headers == ["Supplier", "Store", "Item number", "Action", "First shortage week", "Shortage (EA)",
                       "PO number", "Expected arrival", "Open (EA)"]
    assert note.read_text(encoding="utf-8").splitlines()[:4] == [
        "Lead time plan: lead_time_plan.csv", "Open PO ledger: open-pos.csv", "Review week: 2026-12-07",
        "Units: Each (EA)",
    ]
    assert [(row["Supplier"], row["Store"], row["Item number"], row["PO number"], row["Expected arrival"],
             row["Open (EA)"], row["Shortage (EA)"], row["Action"]) for row in rows] == [
        ("DEMO-A", "Shop1", "000120", "0000801", "2026-12-27", "12", str(first_gap), "Chase PO"),
        ("DEMO-Z", "Shop1", "000120", "0000802", "2026-12-21", "1250", "", "Chase PO"),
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
    headers, rows = read_table(output)
    assert set(headers).isdisjoint({"Supplier", "PO number", "Expected arrival", "Open (EA)"})
    assert rows[0]["Action"] == "No open PO"

    markdown = tmp_path / "notes.md"
    assert write_po_followup(plan, ledger, markdown) == (0, 1)
    text = markdown.read_text(encoding="utf-8")
    assert text.startswith("- **Lead time plan** lead_time_plan.csv\n")
    assert "| Shop1 | 000120 | No open PO |" in text
    assert not (tmp_path / "notes.batch.txt").exists()


def test_empty_shortage_result_accepts_omitted_source_columns(tmp_path):
    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text("SKU,Review week\nSHOP1-000120,2026-12-07\n", encoding="utf-8")
    ledger = tmp_path / "open-pos.csv"
    ledger.write_text("StoreCode,ItemNo,PONumber,VendorCode,ExpectedWeek,OpenEA\n", encoding="utf-8")
    output = tmp_path / "followup.csv"
    assert write_po_followup(plan, ledger, output) == (0, 0)
    headers, rows = read_table(output)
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
    _, rows = read_table(output)
    assert [row["Item number"] for row in rows] == ["000120"]


def test_dated_gaps_match_only_the_next_arrival_day_even_in_the_same_week(tmp_path):
    # 14 EA on Monday minus 10 EA per day leaves a 6 EA gap by Tuesday evening.
    gap = 2 * (70 // 7) - 14
    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text(
        PLAN_HEADER.rstrip() + ", First Shortage Date ,New order due\n"
        f"SHOP1-000120,Shop1,000120,2026-12-07,2026-12-07,{gap},12/9/2026,2026/12/08,2026-12-14\n"
        "SHOP2-000120,Shop2,000120,2026-12-07,2026-12-07,6,,2026-12-08,2026-12-14\n",
        encoding="utf-8-sig",
    )
    ledger = tmp_path / "open-pos.csv"
    ledger.write_text(
        "StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA\n"
        "Shop1,000120,0000900,DEMO-PACK,2026-12-08,12\n"
        "Shop1,000120,0000901,DEMO-PACK,2026-12-09,48\n"
        "Shop1,000120,0000902,DEMO-PACK,2026-12-09,24\n"
        "Shop1,000120,0000903,DEMO-PACK,2026-12-10,12\n"
        "Shop2,000120,0000904,DEMO-PACK,2026-12-09,24\n",
        encoding="utf-8",
    )
    output = tmp_path / "followup.csv"
    assert write_po_followup(plan, ledger, output) == (2, 1)
    _, rows = read_table(output)
    assert [(row["Store"], row["PO number"], row["Expected arrival"], row["Action"], row["Shortage (EA)"])
            for row in rows] == [
        ("Shop1", "0000901", "2026-12-09", "Chase PO", str(gap)),
        ("Shop1", "0000902", "2026-12-09", "Chase PO", ""),
        ("Shop2", "", "", "Check PO ledger", "6"),
    ]
    assert "Next booked receipt date" in output.with_suffix(".batch.txt").read_text(encoding="utf-8")


def test_dated_gap_rejects_a_next_receipt_on_the_day_of_the_gap(tmp_path):
    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text(
        PLAN_HEADER.rstrip() + ",First shortage date\n"
        "SHOP1-000120,Shop1,000120,2026-12-07,2026-12-07,6,2026-12-08,2026-12-08\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="line 2, column 'next open receipt':.*receipt date after"):
        write_po_followup(plan, tmp_path / "open-pos.csv", tmp_path / "followup.csv")


def test_batch_note_preserves_inputs_and_rolls_back_if_the_csv_cannot_be_replaced(tmp_path):
    plan = tmp_path / "lead_time_plan.csv"
    plan.write_text("SKU,Review week\nSHOP1-000120,2026-12-07\n", encoding="utf-8")
    ledger = tmp_path / "followup.batch.txt"
    ledger_text = "StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA\n"
    ledger.write_text(ledger_text, encoding="utf-8")
    output = tmp_path / "followup.csv"
    with pytest.raises(ValueError, match=r"followup\.batch\.txt: Choose an output outside"):
        write_po_followup(plan, ledger, output)
    assert ledger.read_text(encoding="utf-8") == ledger_text
    assert not output.exists()

    ledger.rename(tmp_path / "open-pos.csv")
    ledger.write_text("previous batch\n", encoding="utf-8")
    output.mkdir()
    with pytest.raises(OSError):
        write_po_followup(plan, tmp_path / "open-pos.csv", output)
    assert ledger.read_text(encoding="utf-8") == "previous batch\n"


@pytest.mark.parametrize(("expected", "units", "column", "message"), [
    ("12/32/2026", "14", "expectedweek", "Use YYYY-MM-DD"),
    ("2026-12-21", '"12,34"', "openea", "nonnegative whole units"),
    ("2026-12-21", "1.5", "openea", "nonnegative whole units"),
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
