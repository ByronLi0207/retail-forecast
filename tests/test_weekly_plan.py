import csv
from datetime import UTC, datetime
from fractions import Fraction
import json
import math
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from retail_forecast.api import create_app
from retail_forecast.cli import main
from retail_forecast.data import read_inbound
from retail_forecast.pipeline import _receipt_timing


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "weekly-buy"


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.fixture
def two_store_batch(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    item = {
        "description": "Notebook", "segment": "high_volume", "model": "naive",
        "point": 21, "lower": 18, "upper": 24, "calibration_n": 20, "calibration_pool": "segment",
        "reorder_point": 42, "target_stock": 42, "on_hand": 3, "order_quantity": 0, "inventory_source": "provided",
    }
    snapshot.write_text(json.dumps({
        "schema_version": 1,
        "summary": {"forecast_week": "2026-12-07", "interval_level": 0.9, "lead_weeks": 1,
                    "review_weeks": 1, "service_quantile": 0.9, "calendar_receipts": True},
        "skus": [
            {**item, "sku": "NORTH-NOTEBOOK", "on_order": 18, "first_shortage_date": "2026-12-08",
             "shortage_units": 3, "qualifying_receipts": [{"due_week": "2026-12-09", "units": 18}]},
            {**item, "sku": "SOUTH-NOTEBOOK", "on_order": 25,
             "qualifying_receipts": [{"due_week": "2026-12-08", "units": 25}]},
        ],
    }), encoding="utf-8")
    master = tmp_path / "items.csv"
    master.write_text(
        "SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase\n"
        "NORTH-NOTEBOOK,001,000910,CAMPUS-SUP,1\n"
        "SOUTH-NOTEBOOK,1,000910,CAMPUS-SUP,1\n",
        encoding="utf-8",
    )
    return snapshot, master


def test_weekly_plan_exports_only_the_selected_store(two_store_batch, tmp_path, capsys):
    snapshot, master = two_store_batch
    output = tmp_path / "store-001.csv"
    main([
        "export-weekly-plan", "--snapshot", str(snapshot), "--item-master", str(master), "--store", "001",
        "--output", str(output),
    ])

    assert "18 EA due this week." in capsys.readouterr().out
    rows = read_rows(output)
    assert len(rows) == 1
    assert (rows[0]["Store"], rows[0]["Item number"], rows[0]["First gap (EA)"]) == ("001", "000910", "3")
    assert "Store: 001\n" in output.with_suffix(".batch.txt").read_text(encoding="utf-8")


def test_weekly_plan_option_exports_suggested_eaches(two_store_batch, tmp_path):
    snapshot, master = two_store_batch
    payload = json.loads(snapshot.read_text(encoding="utf-8"))
    review_week = payload["summary"]["forecast_week"]
    payload["summary"].update(run_mode="historical", approval_expires_at=None)
    north, south = payload["skus"]
    for product in (north, south):
        product.update(
            inventory_as_of=review_week, receipt_source="provided", receipt_attested_as_of=review_week,
            review_required=False, protection_calibration_n=20, protection_calibration_weeks=20,
            hold_reasons=[],
        )
    north.update(
        raw_order_quantity=21, pack_size=6, minimum_order_quantity=0, order_quantity=24,
        order_status="scenario_ready", scenario_quantity=24,
    )
    south.update(on_hand=30, order_status="no_order")
    payload["skus"].append({
        **north, "sku": "NORTH-FOLDER", "order_status": "hold", "scenario_quantity": None,
        "receipt_attested_as_of": None, "hold_reasons": ["unverified_receipts"],
    })
    snapshot.write_text(json.dumps(payload), encoding="utf-8")
    master.write_text(
        "SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase\n"
        "NORTH-NOTEBOOK,001,000910,CAMPUS-SUP,6\n"
        "SOUTH-NOTEBOOK,1,000910,CAMPUS-SUP,1\n"
        "NORTH-FOLDER,001,000911,CAMPUS-SUP,6\n"
        "NORTH-BINDER,001,000912,CAMPUS-SUP,6\n",
        encoding="utf-8",
    )
    args = ["export-weekly-plan", "--snapshot", str(snapshot), "--item-master", str(master)]
    standard, detailed, store = (tmp_path / name for name in ("standard.csv", "detailed.csv", "store.md"))
    main([*args, "--output", str(standard)])
    main([*args, "--include-eaches", "--output", str(detailed)])
    main([*args, "--include-eaches", "--store", "001", "--output", str(store)])

    rows = read_rows(detailed)
    assert list(rows[0])[4:7] == ["Suggested cases", "Suggested (EA)", "This week due (EA by date)"]
    assert {(row["Store"], row["Item number"]): row["Suggested (EA)"] for row in rows} == {
        ("001", "000910"): "24", ("1", "000910"): "0", ("001", "000911"): "", ("001", "000912"): "",
    }
    assert all("Suggested (EA)" not in row for row in read_rows(standard))
    for row in rows:
        del row["Suggested (EA)"]
    assert rows == read_rows(standard)
    report = store.read_text(encoding="utf-8")
    assert "| Suggested cases | Suggested (EA) |" in report
    assert "| CAMPUS-SUP | 001 | 000910 | Test order | 4 | 24 |" in report
    assert "| CAMPUS-SUP | 1 |" not in report


def test_store_handoff_matches_exact_case_in_a_bom_crlf_master(two_store_batch, tmp_path, capsys):
    snapshot, master = two_store_batch
    master.write_bytes(
        ("SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase,Description\r\n"
         "NORTH-NOTEBOOK,Campus01,000910,CAMPUS-SUP,1,Caf\u00e9\r\n"
         "SOUTH-NOTEBOOK,CAMPUS01,000911,CAMPUS-SUP,1,Notebook\r\n").encode("utf-8-sig")
    )
    output = tmp_path / "store.md"
    main([
        "export-weekly-plan", "--snapshot", str(snapshot), "--item-master", str(master), "--store", "CAMPUS01",
        "--output", str(output),
    ])

    assert "25 EA due this week." in capsys.readouterr().out
    report = output.read_text(encoding="utf-8")
    assert "- **Store** CAMPUS01\n" in report
    assert "| CAMPUS-SUP | CAMPUS01 | 000911 |" in report
    assert "Campus01" not in report
    assert "First gap" not in report


@pytest.mark.parametrize("store", ["", "01", "001 "], ids=("blank", "missing-leading-zero", "trailing-space"))
def test_wrong_store_leaves_csv_and_batch_note_intact(two_store_batch, tmp_path, capsys, store):
    snapshot, master = two_store_batch
    output = tmp_path / "store.csv"
    note = output.with_suffix(".batch.txt")
    output.write_bytes(b"prior store plan")
    note.write_bytes(b"prior store batch")

    with pytest.raises(SystemExit) as error:
        main([
            "export-weekly-plan", "--snapshot", str(snapshot), "--item-master", str(master), "--store", store,
            "--output", str(output),
        ])

    assert error.value.code == 1
    assert "Use the exact StoreCode from the batch item master." in capsys.readouterr().err
    assert output.read_bytes() == b"prior store plan"
    assert note.read_bytes() == b"prior store batch"


def test_scoped_plan_still_checks_pack_sizes_for_the_full_batch(two_store_batch, tmp_path, capsys):
    snapshot, master = two_store_batch
    master.write_text(master.read_text(encoding="utf-8").replace("CAMPUS-SUP,1\n", "CAMPUS-SUP,2\n", 1), encoding="utf-8")
    output = tmp_path / "store.csv"

    with pytest.raises(SystemExit) as error:
        main([
            "export-weekly-plan", "--snapshot", str(snapshot), "--item-master", str(master), "--store", "1",
            "--output", str(output),
        ])

    assert error.value.code == 1
    assert "line 2, column 'unitspercase': Batch used 1 for NORTH-NOTEBOOK" in capsys.readouterr().err
    assert not output.exists()
    assert not output.with_suffix(".batch.txt").exists()


def test_weekly_store_exports_keep_the_wednesday_delivery_in_the_live_plan(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2026, 12, 10, 18, tzinfo=UTC))
    inputs, build = tmp_path / "inputs", tmp_path / "build"
    original_pos = EXAMPLE / "open-pos.csv"
    main([
        "prepare-weekly-inputs", "--pos", str(EXAMPLE / "pos-weekly.csv"), "--stock", str(EXAMPLE / "stock.csv"),
        "--open-pos", str(original_pos), "--item-master", str(EXAMPLE / "items.csv"),
        "--availability", str(EXAMPLE / "availability.csv"), "--output", str(inputs),
    ])
    assert capsys.readouterr().out.splitlines()[:3] == [
        "Prepared 18 store-item pairs across 3 stores for 2026-12-07.",
        "Coverage: 18 with stock counts. 18 with availability records.",
        "Open POs: 10 lines and 236 EA in, 9 receipt rows and 236 EA out.",
    ]
    run = [
        "run", "--live", "--business-timezone", "America/Vancouver", "--weekly-sales", str(inputs / "sales.csv"),
        "--inventory", str(inputs / "stock.csv"), "--inbound", str(inputs / "receipts.csv"),
        "--receipts-complete-as-of", "2026-12-07", "--live-availability", str(inputs / "availability.csv"),
        "--sku-lead-times", str(inputs / "lead-times.csv"), "--ordering-constraints", str(inputs / "packs.csv"),
        "--planning-method", "buffered-mean", "--service-quantile", "0.90", "--holding-cost", "0.08",
        "--shortage-cost", "1.50", "--output", str(build),
    ]
    main(run)
    run_output = capsys.readouterr().out
    assert run_output.startswith("Live run for the week of 2026-12-07.\n15 orders ready for approval")
    assert (
        f"5 SKUs may run short before a receipt arrives. See {build / 'purchase_plan.csv'} for receipt risk."
        in run_output.splitlines()
    )

    # Every historical week for this item sold 20 EA. A Wednesday arrival leaves
    # two days of demand against 2 EA on hand. The constant history has no buffer.
    expected_gap = math.ceil(Fraction(2 * 20, 7) - 2)
    expected_cases = math.ceil(max(12, 3 * 20 - 2 - 48) / 6)
    snapshot = build / "snapshot.json"
    with TestClient(create_app(snapshot)) as client:
        response = client.get("/v1/skus/W02-000577")
        assert response.status_code == 200
        product = response.json()
        assert product["qualifying_receipts"] == [{"due_week": "2026-12-09", "units": 48}]
        assert product["first_shortage_date"] == "2026-12-07"
        assert product["order_ready_quantity"] == expected_cases * 6

    csv_path = tmp_path / "review.csv"
    markdown = tmp_path / "review.md"
    for output in (csv_path, markdown):
        main([
            "export-weekly-plan", "--snapshot", str(snapshot), "--item-master", str(inputs / "items.csv"),
            "--output", str(output),
        ])
        message = capsys.readouterr().out.splitlines()
        assert message[0] == (
            "18 store-item rows. 66 EA due this week. "
            "Projected shortages during the protection window affect 16 of those rows."
        )
        assert message[1] == f"Wrote {output}."
    rows = read_rows(csv_path)
    assert len(rows) == 18
    row = next(row for row in rows if (row["Store"], row["Item number"]) == ("W02", "000577"))
    assert row == {
        "Supplier": "V-BEV", "Store": "W02", "Item number": "000577", "Decision": "Review order",
        "Suggested cases": str(expected_cases), "This week due (EA by date)": "2026-12-09 (48)",
        "First gap date": "2026-12-07", "First gap (EA)": str(expected_gap),
    }
    assert any(row["Decision"].startswith("On hold") and not row["Suggested cases"] for row in rows)
    assert "Service quantile: 90%" in csv_path.with_suffix(".batch.txt").read_text(encoding="utf-8")
    assert f"| 2026-12-09 (48) | 2026-12-07 | {expected_gap} |" in markdown.read_text(encoding="utf-8")

    followup = tmp_path / "followup.csv"
    main([
        "export-po-followup", "--shortages", str(build / "lead_time_plan.csv"), "--open-pos", str(original_pos),
        "--output", str(followup),
    ])
    chase = next(row for row in read_rows(followup) if row["PO number"] == "001799")
    assert (chase["Expected arrival"], chase["Open (EA)"], chase["Shortage (EA)"]) == ("2026-12-09", "48", str(expected_gap))

    capped = tmp_path / "capped"
    main([*run, "--skus-per-segment", "1", "--output", str(capped)])
    capped_plan = tmp_path / "capped.csv"
    main([
        "export-weekly-plan", "--snapshot", str(capped / "snapshot.json"), "--item-master", str(inputs / "items.csv"),
        "--output", str(capped_plan),
    ])
    capped_rows = read_rows(capped_plan)
    assert len(capped_rows) == 18
    capped_drink = next(row for row in capped_rows if (row["Store"], row["Item number"]) == ("W02", "000577"))
    assert capped_drink["Decision"] == "Check item outside forecast"
    assert capped_drink["This week due (EA by date)"] == "2026-12-09 (48)"

    # Keep the active generation in place when the new ledger contains an overdue PO.
    receipts = inputs / "receipts.csv"
    receipts.write_text("sku,expected_date,units\n\nW02-000577,12/06/2026,48\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="1"):
        main(run)
    assert "receipts.csv), line 3, column 'expected_date': Reconcile past-due" in capsys.readouterr().err
    assert json.loads(snapshot.read_text(encoding="utf-8"))["summary"]["calendar_receipts"] is True


def test_monday_receipt_is_available_before_that_days_sales_and_cutoff_is_exclusive():
    receipts = [
        {"due_week": "2026-12-07", "units": 4},
        {"due_week": "2026-12-09", "units": 10},
        {"due_week": "2026-12-21", "units": 50},
    ]
    result = _receipt_timing(receipts, "2026-12-07", "2026-12-21", 0, 21, "2026-12-14", calendar_dates=True)
    assert result["qualifying_receipts"] == receipts[:2]
    assert result["later_receipts"] == receipts[2:]
    assert result["first_shortage_date"] == "2026-12-08"
    assert result["next_receipt_week"] == "2026-12-09"
    # Demand is 3 EA per day. Tuesday is short by 2 and the remaining five days have 10 EA.
    assert result["shortage_units"] == 2
    assert result["short_before_new_order_units"] == (2 + 5 * 3 - 10)


def test_weekly_csv_keeps_its_columns_without_open_receipts_or_gaps(tmp_path, capsys):
    stock, open_pos = tmp_path / "stock.csv", tmp_path / "open-pos.csv"
    with stock.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("StoreCode", "ItemNo", "AsOf", "OnHandEA"))
        for row in read_rows(EXAMPLE / "stock.csv"):
            writer.writerow((row["StoreCode"], row["ItemNo"], row["AsOf"], 300))
    open_pos.write_text("StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA\n", encoding="utf-8")

    inputs, build = tmp_path / "inputs", tmp_path / "build"
    main([
        "prepare-weekly-inputs", "--pos", str(EXAMPLE / "pos-weekly.csv"), "--stock", str(stock),
        "--open-pos", str(open_pos), "--item-master", str(EXAMPLE / "items.csv"),
        "--availability", str(EXAMPLE / "availability.csv"), "--output", str(inputs),
    ])
    main([
        "run", "--weekly-sales", str(inputs / "sales.csv"), "--inventory", str(inputs / "stock.csv"),
        "--no-open-receipts", "--receipts-complete-as-of", "2026-12-07",
        "--sku-lead-times", str(inputs / "lead-times.csv"), "--ordering-constraints", str(inputs / "packs.csv"),
        "--planning-method", "buffered-mean", "--service-quantile", "0.90", "--output", str(build),
    ])
    capsys.readouterr()
    export = [
        "export-weekly-plan", "--snapshot", str(build / "snapshot.json"),
        "--item-master", str(inputs / "items.csv"),
    ]
    csv_path, markdown = tmp_path / "weekly-plan.csv", tmp_path / "weekly-plan.md"
    main([*export, "--output", str(csv_path)])
    assert capsys.readouterr().out.splitlines()[0] == (
        "18 store-item rows. 0 EA due this week. "
        "Projected shortages during the protection window affect 0 of those rows."
    )
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        header, *rows = csv.reader(stream)
    assert header == [
        "Supplier", "Store", "Item number", "Decision", "Suggested cases",
        "This week due (EA by date)", "First gap date", "First gap (EA)",
    ]
    assert len(rows) == 18
    assert all(row[-3:] == ["", "", ""] for row in rows)

    main([*export, "--output", str(markdown)])
    table_header = next(line for line in markdown.read_text(encoding="utf-8").splitlines() if line.startswith("| "))
    assert table_header == "| Supplier | Store | Item number | Decision | Suggested cases |"


def test_dated_inbound_reads_grouped_counts_and_rejects_duplicate_actual_dates(tmp_path):
    source = tmp_path / "arrivals.csv"
    source.write_text('\ufeff SKU , Expected Date , Units\n,,\nA,12/09/2026,"1,250"\nA,2026/12/10,5\n', encoding="utf-8")
    inbound = read_inbound(source)
    assert inbound["expected_date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-12-09", "2026-12-10"]
    assert inbound["units"].tolist() == [1250, 5]
    with source.open("a", encoding="utf-8") as stream:
        stream.write("A,2026-12-10,3\n")
    with pytest.raises(ValueError, match=r"arrivals\.csv\), line 5, column 'expecteddate': Use one row per SKU"):
        read_inbound(source)
