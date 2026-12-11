import csv
from decimal import Decimal
from pathlib import Path

import pytest

from retail_forecast.cli import main


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "order-draft"


def draft_arguments(output, *, worksheet=EXAMPLE / "buyer-edits.csv", master=EXAMPLE / "items.csv",
                    minimums=EXAMPLE / "supplier-minimums.csv", note=None):
    arguments = ["export-order-draft", "--worksheet", str(worksheet), "--item-master", str(master),
                 "--supplier-minimums", str(minimums), "--output", str(output)]
    if note is not None:
        arguments.extend(["--batch-note", str(note)])
    return arguments


def read_draft(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        return reader.fieldnames, list(reader)


def test_order_draft_csv_amount_column_sums_only_item_amounts(tmp_path):
    output = tmp_path / "draft.csv"
    main(draft_arguments(output))

    _, rows = read_draft(output)
    amount = sum(Decimal(row["Amount (CAD)"] or "0") for row in rows)
    assert amount == Decimal("358.20")


def test_order_draft_keeps_batch_keys_and_prices_confirmed_cases(tmp_path, capsys):
    output = tmp_path / "draft.csv"
    main(draft_arguments(output))

    # Store 001 clears the floor, and the cancelled line contributes nothing at store 004.
    store_001 = 4 * Decimal("24.60") + 2 * Decimal("76.05")
    store_004 = 3 * Decimal("35.90")
    assert capsys.readouterr().out.splitlines() == [
        f"3 lines to order for CAD {store_001 + store_004:.2f}. 1 total below its supplier minimum.",
        f"Wrote {output}.",
    ]
    assert sorted(tmp_path.iterdir()) == [output]
    assert output.read_bytes().startswith(b"\xef\xbb\xbf")
    headers, rows = read_draft(output)
    assert headers == ["Batch ID", "Supplier", "Store", "Item number", "Actual cases", "Actual (EA)",
                       "Amount (CAD)", "Minimum (CAD)", "Below minimum (CAD)", "Subtotal (CAD)"]
    assert {row["Batch ID"] for row in rows} == {"DEMO-2026-12-07"}
    assert {row["Supplier"] for row in rows} == {"00018"}
    items = {row["Item number"]: row for row in rows if row["Item number"]}
    assert items["002410"] == dict(zip(headers, ("DEMO-2026-12-07", "00018", "001", "002410", "4", "48",
                                                     "98.40", "", "", "")))
    assert items["002413"]["Actual cases"] == items["002413"]["Actual (EA)"] == "0"
    assert items["002413"]["Amount (CAD)"] == "0.00"
    totals = {row["Store"]: row for row in rows if not row["Item number"]}
    assert Decimal(totals["001"]["Subtotal (CAD)"]) == store_001
    assert totals["001"]["Below minimum (CAD)"] == "0.00"
    assert Decimal(totals["004"]["Subtotal (CAD)"]) == store_004
    assert Decimal(totals["004"]["Below minimum (CAD)"]) == Decimal(250) - store_004


def test_order_draft_reads_spreadsheet_exports_and_writes_markdown(tmp_path):
    worksheet = tmp_path / "edited.csv"
    worksheet.write_text(
        ' \n ITEM NUMBER , ACTUAL CASES , SUPPLIER , Units PER Case , STORE\n'
        '002410,"1,250.0",00018,12,001\n,,,,\n002413,0,00018,12,004\n002414,1,00029,6,001\n',
        encoding="utf-8-sig",
    )
    master = tmp_path / "items.csv"
    master.write_text(
        ' STORE CODE , Item No , Vendor Code , Units per Case , Case Cost CAD \n'
        '001,002410,00018,12,"1,250.01"\n004,002413,00018,12,61.20\n001,002414,00029,6,31.20\n',
        encoding="utf-8-sig",
    )
    minimums = tmp_path / "minimums.csv"
    minimums.write_text(' VENDOR CODE , Minimum Order CAD\n00018,"2,000.00"\n00029,40\n', encoding="utf-8-sig")
    note = tmp_path / "original.batch.txt"
    note.write_text("Batch ID: DEMO-002\nReview week: 2026/12/7\n", encoding="utf-8-sig")

    output = tmp_path / "draft.md"
    main(draft_arguments(output, worksheet=worksheet, master=master, minimums=minimums, note=note))
    report = output.read_text(encoding="utf-8")
    assert report.startswith("- **Batch ID** DEMO-002\n- **Review week** 2026/12/7\n")
    assert "| 00018 | 001 | 002410 | 1250 | 15000 | 1562512.50 |  |  |" in report
    assert "| 00018 | 004 | Total |  |  | 0.00 | 2000.00 | 0.00 |" in report
    assert "| 00029 | 001 | Total |  |  | 31.20 | 40.00 | 8.80 |" in report
    assert not output.with_suffix(".csv").exists()


@pytest.mark.parametrize(("line", "column", "hint"), [
    ("00018,001,002410,12,", "actualcases", "Use 0 to cancel"),
    ("00018,001,002410,12,-2", "actualcases", "Use nonnegative whole units"),
    ("00018,001,002410,6,4", "Units per case", "item master lists 12"),
    ("00018,1,002410,12,4", "Item number", "Restore the original store and item"),
    ("00019,001,002410,12,4", "Supplier", "It lists 00018"),
])
def test_invalid_worksheet_keeps_existing_draft(tmp_path, capsys, line, column, hint):
    worksheet = tmp_path / "edited.csv"
    worksheet.write_text(f"Supplier,Store,Item number,Units per case,Actual cases\n\n{line}\n", encoding="utf-8-sig")
    output = tmp_path / "draft.csv"
    output.write_text("previous draft", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        main(draft_arguments(output, worksheet=worksheet, note=EXAMPLE / "buyer-edits.batch.txt"))
    assert error.value.code == 1
    message = capsys.readouterr().err
    assert f"Buyer worksheet CSV (edited.csv), line 3, column {column!r}" in message
    assert hint in message
    assert output.read_text(encoding="utf-8") == "previous draft"


@pytest.mark.parametrize(("value", "column", "hint"), [
    ("00199,250.00", "Supplier", "Enter 0 if it has no minimum"),
    ('00018,"1,25.00"', "minimumordercad", 'such as "1,250.00"'),
])
def test_supplier_minimum_must_be_explicit_and_well_formed(tmp_path, capsys, value, column, hint):
    minimums = tmp_path / "minimums.csv"
    minimums.write_text(f"VendorCode,MinimumOrderCAD\n{value}\n", encoding="utf-8-sig")
    output = tmp_path / "draft.csv"

    with pytest.raises(SystemExit) as error:
        main(draft_arguments(output, minimums=minimums))
    assert error.value.code == 1
    message = capsys.readouterr().err
    assert f"line 2, column {column!r}" in message
    assert hint in message
    assert not output.exists()


def test_missing_batch_note_guides_renamed_worksheet(tmp_path, capsys):
    worksheet = tmp_path / "edited.csv"
    worksheet.write_bytes((EXAMPLE / "buyer-edits.csv").read_bytes())
    output = tmp_path / "draft.csv"

    with pytest.raises(SystemExit) as error:
        main(draft_arguments(output, worksheet=worksheet))
    assert error.value.code == 1
    assert "edited.batch.txt: Batch note missing. Pass the original .batch.txt with --batch-note." in capsys.readouterr().err
    assert not output.exists()
