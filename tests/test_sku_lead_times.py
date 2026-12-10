import csv
from datetime import UTC, date, datetime, timedelta
from io import StringIO
import json

from fastapi.testclient import TestClient
import pytest

from retail_forecast.api import create_app
from retail_forecast.cli import main


@pytest.fixture
def mixed_inputs(tmp_path):
    review = date(2026, 12, 7)
    skus = ("W01-000120", "W02-000120")
    sales = tmp_path / "pos.csv"
    sales.write_text(
        " SKU , WEEK , Units\n\n" + "".join(
            f"{sku},{(review - timedelta(weeks=weeks)):%m/%d/%Y},20\n"
            for weeks in range(60, 0, -1) for sku in skus
        ), encoding="utf-8",
    )
    stock = tmp_path / "stock.csv"
    stock.write_text("sku,as_of,on_hand\nW01-000120,2026/12/07,25\nW02-000120,2026-12-07,25\n")
    inbound = tmp_path / "receipts.csv"
    inbound.write_text("sku,Due_Week,Units\nW01-000120,12/21/2026,8\nW02-000120,2026-12-21,8\n")
    terms = tmp_path / "packs.csv"
    terms.write_text('sku,pack_size,minimum_order_quantity\nW01-000120,6,0\nW02-000120,6,0\n')
    leads = tmp_path / "lead-times.csv"
    leads.write_text(
        "\ufeff SKU , LEAD_WEEKS ,StoreCode,ItemNo\n"
        "w01-000120,1,W01,000120\n\nW02-000120,2,W02,000120\n", encoding="utf-8",
    )
    evidence = tmp_path / "availability.csv"
    evidence.write_text(
        "sku,week,status\n" + "".join(
            f"{sku},{(review - timedelta(weeks=weeks)):%m/%d/%Y},available\n"
            for weeks in range(1, 5) for sku in skus
        ),
    )
    output = tmp_path / "build"
    args = [
        "run", "--weekly-sales", str(sales), "--inventory", str(stock), "--inbound", str(inbound),
        "--receipts-complete-as-of", review.isoformat(), "--sku-lead-times", str(leads),
        "--ordering-constraints", str(terms), "--planning-method", "buffered-mean",
        "--service-quantile", "0.90", "--output", str(output),
    ]
    return args, output, leads, evidence, inbound


def test_mixed_leads_flow_through_one_live_batch(mixed_inputs, monkeypatch, tmp_path, capsys):
    args, output, _, evidence, _ = mixed_inputs
    monkeypatch.setattr(
        "retail_forecast.approval.current_time", lambda: datetime(2026, 12, 10, 18, tzinfo=UTC),
    )
    main(args + [
        "--live", "--business-timezone", "America/Vancouver", "--live-availability", str(evidence),
        "--holding-cost", "0.08", "--shortage-cost", "1.50",
    ])
    message = capsys.readouterr().out
    assert message.splitlines()[0] == "Live run for the week of 2026-12-07."
    assert "2 orders ready for approval" in message
    assert "lead_time_plan.csv" in message

    with (output / "lead_time_plan.csv").open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        assert set(reader.fieldnames).isdisjoint({
            "Review interval (weeks)", "Planning method", "Service quantile", "Hold reason",
        })
        rows = {row["SKU"]: row for row in reader}
    a, b = rows["w01-000120"], rows["W02-000120"]
    assert (a["Store"], b["Store"], b["Item number"]) == ("W01", "W02", "000120")
    # Constant demand of 20 per week gives zero calibration errors and targets 40 and 60.
    # The 8 units due on Dec 21 miss A's cutoff and count for B. Round 15 and 27 to packs of 6.
    for row, target, stock_due, order, cutoff, before_new in (
        (a, "40", "0", "18", "2026-12-21", "0"),
        (b, "60", "8", "30", "2026-12-28", "15"),
    ):
        assert row["Stock target (units)"] == target
        assert row["Open receipts counted (units)"] == stock_due
        assert row["Suggested order (units)"] == order
        assert row["Protection ends before"] == cutoff
        assert row["Cumulative shortage before new order arrives (units)"] == before_new
        assert row["First shortage week"] == "2026-12-14"
        assert row["Short in first shortage week (units)"] == "15"
        assert row["Next open receipt"] == "2026-12-21"
    assert (a["Lead time (weeks)"], b["Lead time (weeks)"]) == ("1", "2")
    assert (a["Protection (weeks)"], b["Protection (weeks)"]) == ("2", "3")
    assert a["Batch ID"] == b["Batch ID"] and len(a["Batch ID"]) == 32
    assert a["Approval expires (UTC)"] == b["Approval expires (UTC)"]

    snapshot = output / "snapshot.json"
    with TestClient(create_app(snapshot)) as client:
        item = client.get("/v1/skus/W02-000120").json()
    assert (item["lead_weeks"], item["protection_weeks"], item["protection_end_exclusive"]) == (
        2, 3, "2026-12-28",
    )
    checked = tmp_path / "approval.csv"
    main(["export-approval", "--snapshot", str(snapshot), "--active-output", str(output), "--output", str(checked)])
    approved = list(csv.DictReader(StringIO(checked.read_text())))
    assert {row["sku"]: row["order_ready_quantity"] for row in approved} == {"W01-000120": "18", "W02-000120": "30"}
    assert {row["run_id"] for row in approved} == {b["Batch ID"]}
    audit = json.loads((output / "run_audit.json").read_text())
    assert len(audit["pilot_input_sha256"]["sku_lead_times"]) == 64
    assert audit["replenishment"]["lead_weeks"] is None
    assert audit["replenishment"]["review_weeks"] == 1
    assert audit["replenishment"]["planning_policy"] == "buffered_baseline"
    assert audit["replenishment"]["service_quantile"] == 0.90
    assert audit["order_review"]["approval_expires_at"] == b["Approval expires (UTC)"]
    assert audit["stock_inputs"]["protection_end_exclusive_by_sku"]["W02-000120"] == "2026-12-28"

    master = tmp_path / "items.csv"
    master.write_text(
        " SKU ,Store Code , ITEMNO, VendorCode, Units Per Case\n"
        'w01-000120,W01,000120,DEMO-Z,6\n\nW02-000120,W02,000120,DEMO-A,6\n'
        'unused,001,000001,DEMO-A,"1,250"\n',
        encoding="utf-8-sig",
    )
    worksheet = tmp_path / "buyer.csv"
    batch_note = tmp_path / "buyer.batch.txt"
    arguments = [
        "export-approval", "--snapshot", str(snapshot), "--active-output", str(output),
        "--item-master", str(master), "--output",
    ]
    main([*arguments, str(worksheet)])
    assert capsys.readouterr().out.splitlines() == [
        "2 orders ready for buyer review.", f"Wrote {worksheet}.", f"Wrote {batch_note}.",
    ]
    assert worksheet.read_bytes().startswith(b"\xef\xbb\xbf")
    assert batch_note.read_text(encoding="utf-8").splitlines() == [
        f"Batch ID: {b['Batch ID']}",
        "Review week: 2026-12-07",
        f"Approval expires (UTC): {b['Approval expires (UTC)']}",
    ]
    # B needs 27 units and A needs 15. Whole cases of 6 give 5 and 3.
    with worksheet.open(encoding="utf-8-sig", newline="") as stream:
        assert list(csv.reader(stream)) == [
            ["Supplier", "Store", "Item number", "Units per case", "Suggested cases", "Actual cases", "Notes"],
            ["DEMO-A", "W02", "000120", "6", "5", "", ""],
            ["DEMO-Z", "W01", "000120", "6", "3", "", ""],
        ]
    markdown = worksheet.with_suffix(".md")
    main([*arguments, str(markdown)])
    rendered = markdown.read_text(encoding="utf-8")
    assert "| DEMO-A | W02 | 000120 | 6 | 5 |  |  |" in rendered
    assert rendered.count(b["Batch ID"]) == 1
    assert len([line for line in rendered.splitlines() if line.startswith("- ")]) == 3
    assert worksheet.read_text(encoding="utf-8-sig").endswith("DEMO-Z,W01,000120,6,3,,\n")


def test_pre_order_shortage_adds_losses_across_weeks_and_counts_open_receipts(mixed_inputs):
    args, output, leads, _, _ = mixed_inputs
    leads.write_text(leads.read_text(encoding="utf-8").replace("W02-000120,2,", "W02-000120,4,"), encoding="utf-8")
    main(args)
    with (output / "lead_time_plan.csv").open(encoding="utf-8-sig", newline="") as stream:
        row = next(row for row in csv.DictReader(stream) if row["SKU"] == "W02-000120")
    # Starting with 25, week one leaves 5. The next three weeks lose 15, 12 (after the receipt of 8), and 20.
    assert row["Cumulative shortage before new order arrives (units)"] == "47"
    assert row["New order due"] == "2027-01-04"


def test_historical_review_csv_omits_empty_columns(mixed_inputs):
    args, output, leads, _, _ = mixed_inputs
    leads.write_text("sku,lead_weeks,ItemNo\nW01-000120,1,\nW02-000120,2,000120\n", encoding="utf-8-sig")
    main(args)
    with (output / "lead_time_plan.csv").open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        assert set(reader.fieldnames).isdisjoint({"Store", "Batch ID", "Approval expires (UTC)"})
        rows = {row["SKU"]: row for row in reader}
    assert rows["W01-000120"]["Item number"] == ""
    assert rows["W02-000120"]["Item number"] == "000120"
    assert rows["W02-000120"]["Status"] == "Historical scenario"


@pytest.mark.parametrize(("records", "line", "column", "hint"), [
    ("W01-000120,1\n\nw01-000120,2\n", "4", "sku", "one lead time"),
    ("W01-000120,2.5\n", "2", "lead_weeks", "one to four"),
    ("W01-000120,5\n", "2", "lead_weeks", "one to four"),
    ("W01-000120,\n", "2", "lead_weeks", "one to four"),
    ("W01-000120,1\nW02-00120,2\n", "3", "sku", "leading zeros"),
    ("W01-000120,1\n", "1", "sku", "W02-000120"),
])
def test_lead_csv_errors_locate_rows_and_explain_the_fix(mixed_inputs, records, line, column, hint, capsys):
    args, output, leads, _, _ = mixed_inputs
    leads.write_text("sku,lead_weeks\n" + records)
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 1
    message = capsys.readouterr().err
    assert leads.name in message and f"line {line}, column '{column}'" in message
    assert hint in message
    assert not output.exists()


def test_mixed_receipt_date_errors_name_the_physical_row(mixed_inputs, capsys):
    args, _, _, _, inbound = mixed_inputs
    inbound.write_text("sku,Due_Week,Units\n\nW01-000120,12/22/2026,8\n")
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 1
    assert "receipts.csv), line 3, column 'due_week': Use a Monday" in capsys.readouterr().err
