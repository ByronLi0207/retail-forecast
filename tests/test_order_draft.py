import csv
from decimal import Decimal
from pathlib import Path
import re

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


@pytest.fixture
def french_cad_inputs(tmp_path):
    worksheet = tmp_path / "confirmed.csv"
    worksheet.write_text("Supplier,Store,Item number,Units per case,Actual cases\n00018,001,002410,12,2\n")
    master = tmp_path / "items.csv"
    master.write_text(
        'StoreCode,ItemNo,VendorCode,UnitsPerCase,CaseCostCAD\n001,002410,00018,12,"1\u202f250,01"\n',
        encoding="utf-8",
    )
    minimums = tmp_path / "minimums.csv"
    minimums.write_text('VendorCode,MinimumOrderCAD\n00018,"2\u00a0500,03"\n', encoding="utf-8")
    return dict(worksheet=worksheet, master=master, minimums=minimums, note=EXAMPLE / "buyer-edits.batch.txt")


def test_order_draft_prices_french_canadian_amounts(french_cad_inputs, tmp_path, capsys):
    output = tmp_path / "draft.csv"
    main([*draft_arguments(output, **french_cad_inputs), "--money-locale", "fr-CA"])

    assert "1 line to order for CAD 2500.02. 1 total below its supplier minimum." in capsys.readouterr().out
    _, rows = read_draft(output)
    assert (rows[0]["Supplier"], rows[0]["Store"], rows[0]["Item number"]) == ("00018", "001", "002410")
    assert rows[0]["Actual (EA)"] == "24"
    assert rows[0]["Amount (CAD)"] == rows[1]["Subtotal (CAD)"] == "2500.02"
    assert (rows[1]["Minimum (CAD)"], rows[1]["Below minimum (CAD)"]) == ("2500.03", "0.01")


def test_french_cad_reads_bom_crlf_and_multiple_groups(french_cad_inputs, tmp_path):
    french_cad_inputs["master"].write_bytes(
        ('StoreCode,ItemNo,VendorCode,UnitsPerCase,CaseCostCAD,Description\r\n'
         '001,002410,00018,12,"1\u202f234\u202f567,89",Caf\u00e9\r\n').encode("utf-8-sig")
    )
    french_cad_inputs["minimums"].write_bytes(
        'VendorCode,MinimumOrderCAD\r\n00018,"2 469 135,79"\r\n'.encode("utf-8-sig")
    )
    output = tmp_path / "draft.csv"
    main([*draft_arguments(output, **french_cad_inputs), "--money-locale", "fr-CA"])

    _, rows = read_draft(output)
    assert rows[0]["Amount (CAD)"] == "2469135.78"
    assert rows[1]["Below minimum (CAD)"] == "0.01"


@pytest.mark.parametrize(("file", "header", "prefix", "value"), [
    ("master", "StoreCode,ItemNo,VendorCode,UnitsPerCase,CaseCostCAD", "001,002410,00018,12", "1\u202f234\u00a0567,89"),
    ("minimums", "VendorCode,MinimumOrderCAD", "00018", ""),
    ("minimums", "VendorCode,MinimumOrderCAD", "00018", "1,250"),
    ("minimums", "VendorCode,MinimumOrderCAD", "00018", "12 50,03"),
], ids=("mixed-group-spaces", "blank-amount", "ambiguous-comma", "misgrouped"))
def test_french_cad_rejects_invalid_amounts_before_replacing_draft(
    french_cad_inputs, tmp_path, capsys, file, header, prefix, value,
):
    source = french_cad_inputs[file]
    source.write_bytes(f'{header}\r\n\r\n{prefix},"{value}"\r\n'.encode("utf-8-sig"))
    output = tmp_path / "draft.csv"
    output.write_bytes(b"approved for review")

    with pytest.raises(SystemExit) as error:
        main([*draft_arguments(output, **french_cad_inputs), "--money-locale", "fr-CA"])

    assert error.value.code == 1
    message = capsys.readouterr().err
    assert f"({source.name}), line 3, column {header.split(',')[-1].lower()!r}" in message
    assert "decimal comma" in message
    assert output.read_bytes() == b"approved for review"


def test_order_draft_csv_amount_column_sums_only_item_amounts(tmp_path):
    output = tmp_path / "draft.csv"
    main(draft_arguments(output))

    _, rows = read_draft(output)
    amount = sum(Decimal(row["Amount (CAD)"] or "0") for row in rows)
    assert amount == Decimal("358.20")


def test_order_draft_keeps_buyer_notes_on_order_and_cancelled_lines(tmp_path):
    output = tmp_path / "draft.csv"
    main([*draft_arguments(output), "--include-notes"])

    headers, rows = read_draft(output)
    assert headers[-1] == "Notes"
    assert [(row["Store"], row["Item number"], row["Amount (CAD)"], row["Notes"]) for row in rows] == [
        ("001", "002410", "98.40", "Reduced by one case"),
        ("001", "002411", "152.10", ""),
        ("001", "", "", ""),
        ("004", "002412", "107.70", ""),
        ("004", "002413", "0.00", "Cancelled"),
        ("004", "", "", ""),
    ]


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


def test_draft_notes_round_trip_quoted_unicode_from_one_crlf_record(tmp_path):
    worksheet = tmp_path / "edited.csv"
    note = 'Caf\u00e9, "lemon" | <check>\r\nSecond line'
    with worksheet.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["Supplier", "Store", "Item number", "Units per case", "Actual cases", "Notes", "Buyer Notes"])
        writer.writerow(["00018", "001", "002410", 12, 0, note, "Ignore this column"])
    input_paths = dict(worksheet=worksheet, note=EXAMPLE / "buyer-edits.batch.txt")

    output = tmp_path / "draft.csv"
    main([*draft_arguments(output, **input_paths), "--include-notes"])
    _, rows = read_draft(output)
    assert [row["Notes"] for row in rows] == [note, ""]
    assert rows[0]["Actual cases"] == "0"

    markdown = tmp_path / "draft.md"
    main([*draft_arguments(markdown, **input_paths), "--include-notes"])
    text = markdown.read_text(encoding="utf-8")
    assert 'Caf\u00e9, &quot;lemon&quot; &#124; &lt;check&gt; Second line' in text
    assert "Ignore this column" not in text


@pytest.mark.parametrize(("source", "note"), [
    ('=1+1', '=1+1'),
    (' \t=1+1', '\t=1+1'),
    ('" \t=1+1"', ' \t=1+1'),
    ('\ufeff \uff1d1+1', '\ufeff \uff1d1+1'),
    ('"\rCheck count"', '\rCheck count'),
])
def test_draft_csv_prefixes_formula_like_notes(tmp_path, source, note):
    worksheet = tmp_path / "edited.csv"
    worksheet.write_bytes(
        ("Supplier,Store,Item number,Units per case,Actual cases,Notes\r\n"
         f"00018,001,002410,12,1,{source}\r\n").encode("utf-8-sig")
    )
    output = tmp_path / "draft.csv"

    main([*draft_arguments(output, worksheet=worksheet, note=EXAMPLE / "buyer-edits.batch.txt"), "--include-notes"])

    _, rows = read_draft(output)
    assert [row["Notes"] for row in rows] == ["'" + note, ""]
    assert rows[0]["Amount (CAD)"] == "24.60"


@pytest.mark.parametrize(("columns", "value", "error"), [
    ("Buyer Notes", "Wrong column", "missing required columns: Notes"),
    ("Notes,Notes", "One,Two", "duplicate header"),
    ("Notes", "Check\x00stock", r"line 3, column 'notes':.*NUL"),
], ids=("missing", "duplicate", "nul"))
def test_bad_draft_notes_leave_existing_draft(tmp_path, capsys, columns, value, error):
    worksheet = tmp_path / "edited.csv"
    worksheet.write_bytes(
        (f"Supplier,Store,Item number,Units per case,Actual cases,{columns}\r\n\r\n"
         f"00018,001,002410,12,1,{value}\r\n").encode("utf-8-sig")
    )
    output = tmp_path / "draft.csv"
    output.write_bytes(b"previous draft")

    with pytest.raises(SystemExit) as exc:
        main([*draft_arguments(output, worksheet=worksheet, note=EXAMPLE / "buyer-edits.batch.txt"), "--include-notes"])

    assert exc.value.code == 1
    assert re.search(error, capsys.readouterr().err)
    assert output.read_bytes() == b"previous draft"
