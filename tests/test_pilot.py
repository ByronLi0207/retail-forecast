from pathlib import Path
from datetime import UTC, date, datetime, timedelta
import csv
import hashlib
import io
import json
import sys

from fastapi.testclient import TestClient
import pytest

from retail_forecast.api import create_app
from retail_forecast.approval import approval_window, business_zone
from retail_forecast.cli import main
from retail_forecast.pipeline import RunSettings, _receipt_timing, run_pipeline


RISK_COLUMNS = ("first_shortage_week", "next_receipt_week", "shortage_units", "receipt_risk")


@pytest.fixture
def sample_buffered_plan(tmp_path):
    examples = Path(__file__).resolve().parents[1] / "examples"

    def build(name, lead_weeks=1, sales=None):
        output = tmp_path / name
        snapshot = run_pipeline(
            output, tmp_path / "cache",
            RunSettings(lead_weeks=lead_weeks, planning_policy="buffered_baseline", service_quantile=0.90),
            weekly_sales_path=sales or examples / "weekly_sales.csv",
            inventory_path=examples / "inventory.csv", inbound_path=examples / "inbound.csv",
            receipts_complete_as_of=date(2024, 12, 30),
        )
        return next(item for item in snapshot["skus"] if item["sku"] == "PANTRY-LG")

    return build


def test_sample_regular_sku_ignores_intermittent_errors(tmp_path, sample_buffered_plan):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    regular_sales = tmp_path / "regular-sales.csv"
    with example.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        with regular_sales.open("w", encoding="utf-8", newline="") as destination:
            writer = csv.DictWriter(destination, fieldnames=reader.fieldnames)
            writer.writeheader()
            writer.writerows(row for row in reader if row["sku"] != "STORAGE-B")

    full_plan = sample_buffered_plan("full")
    regular_plan = sample_buffered_plan("regular", sales=regular_sales)
    assert full_plan["calibration_pool"] == full_plan["protection_calibration_pool"] == "demand_class"
    for column in ("point", "lower", "upper", "protection_q90"):
        assert full_plan[column] == pytest.approx(regular_plan[column])
    assert full_plan["lower"] > 0
    assert full_plan["target_stock"] == regular_plan["target_stock"]
    assert full_plan["order_quantity"] == full_plan["target_stock"] - 12 - 5


def test_sample_extra_lead_week_counts_sales_and_a_later_receipt(sample_buffered_plan):
    short = sample_buffered_plan("one-week", lead_weeks=1)
    long = sample_buffered_plan("two-weeks", lead_weeks=2)

    # The added week of demand is roughly one week's observed sales (75 to 105 units).
    stock_increase = long["target_stock"] - short["target_stock"]
    assert 75 <= stock_increase <= 105
    assert (short["on_order"], long["on_order"]) == (5, 95)
    assert short["later_receipts"] == [{"due_week": "2025-01-13", "units": 90}]
    assert long["later_receipts"] == []
    assert long["order_quantity"] - short["order_quantity"] == stock_increase - 90


def test_weekly_csv_replays_and_publishes_without_public_archive(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    inactive = tmp_path / "weekly.csv"
    rows = example.read_text().splitlines()
    with inactive.open("w") as output:
        output.write(rows[0] + "\n")
        for row in rows[1:]:
            sku, week, units = row.split(",")
            if sku == "PANTRY-LG" and week >= "2024-11-04":
                units = "0"
            output.write(f"{sku},{week},{units}\n")

    def forbid_download(_):
        raise AssertionError("Custom sales must be processed offline")

    monkeypatch.setattr("retail_forecast.pipeline.get_archive", forbid_download)
    inventory = tmp_path / "inventory.csv"
    inventory.write_text("sku,as_of,on_hand\npantry-lg,2024-12-30,12\n")
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\npantry-lg,2025-01-06,5\npantry-lg,2025-01-13,90\n")
    output = tmp_path / "build"
    payload = run_pipeline(
        output, tmp_path / "cache", RunSettings(planning_policy="buffered_baseline"),
        weekly_sales_path=inactive, inventory_path=inventory, inbound_path=inbound,
        receipts_complete_as_of=date(2024, 12, 30),
    )
    assert len(payload["skus"]) == 4
    assert payload["summary"]["forecast_week"] == "2024-12-30"
    assert payload["summary"]["dataset_url"] is None
    sku = next(row for row in payload["skus"] if row["sku"] == "PANTRY-LG")
    assert sku["inventory_source"] == "provided"
    assert sku["inventory_as_of"] == "2024-12-30"
    assert sku["inbound_after_protection"] == 90
    assert sku["on_order"] == 5
    assert sku["model"] == payload["summary"]["planning_model"] == "trailing_mean"
    assert sku["order_quantity"] == max(0, sku["target_stock"] - 17)
    assert sku["zero_sales_weeks"] == 8 and sku["last_sale_week"] == "2024-10-28"
    assert sku["review_required"] is True and payload["summary"]["review_skus"] == 1
    assert sku["order_status"] == "hold" and sku["hold_reasons"] == ["activity_review"]
    assert sku["order_ready_quantity"] is None
    assert payload["summary"]["protection_end_exclusive"] == "2025-01-13"
    with TestClient(create_app(output / "snapshot.json")) as client:
        response = client.get("/v1/skus/PANTRY-LG", params={"on_hand": 0, "on_order": 1})
        assert response.status_code == 200
        plan = response.json()
        assert plan["review_required"] and plan["last_sale_week"] == "2024-10-28"
        assert plan["planning_policy"] == "buffered_baseline"
        assert plan["inventory_as_of"] == "2024-12-30" and plan["inbound_after_protection"] is None
        assert plan["protection_end_exclusive"] == "2025-01-13"
        assert plan["order_status"] == "hold" and "what_if" in plan["hold_reasons"]
        assert plan["order_ready_quantity"] is None
    assert (output / "index.html").resolve().parent == (output / "current").resolve()
    assert not (output / "executive-summary.pdf").exists()
    assert (output / "order_ready.csv").read_text().splitlines() == [
        "sku,review_week,order_ready_quantity,approval_expires_at,run_id," + ",".join(RISK_COLUMNS)
    ]
    audit = json.loads((output / "run_audit.json").read_text())
    assert "weekly_csv_sha256" not in audit
    input_hashes = audit["pilot_input_sha256"]
    assert input_hashes["sales"] == hashlib.sha256(inactive.read_bytes()).hexdigest()
    assert input_hashes["inventory"] == hashlib.sha256(inventory.read_bytes()).hexdigest()
    assert input_hashes["inbound"] == hashlib.sha256(inbound.read_bytes()).hexdigest()


def test_sales_only_cli_explains_stock_hold_and_points_to_forecasts(tmp_path, capsys):
    sales = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    output = tmp_path / "build"

    main(["run", "--weekly-sales", str(sales), "--output", str(output)])

    messages = capsys.readouterr().out.splitlines()
    assert f"0 test orders to review in {output / 'scenario_queue.csv'}." in messages
    assert (
        f"4 SKUs are on hold because no stock counts were supplied. "
        f"See {output / 'forecasts.csv'} for unit forecasts."
    ) in messages
    assert (output / "forecasts.csv").is_file()


@pytest.mark.parametrize(("encoding", "display_name"), [
    ("cp1252", "build-caf\u00e9-\\u7cae"),
    ("utf-8", "build-caf\u00e9-\u7cae"),
])
def test_run_reports_published_artifacts_in_the_console_encoding(tmp_path, monkeypatch, encoding, display_name):
    sales = tmp_path / "sales.csv"
    first_saturday = date(2024, 1, 6)
    rows = [
        f"00712,{first_saturday + timedelta(weeks=week):%Y/%m/%d},42\n"
        for week in range(24)
    ]
    sales.write_text("Item Number,Week Ending,Qty Sold\n" + "".join(rows), encoding="utf-8")
    output = tmp_path / "build-caf\u00e9-\u7cae"

    with io.TextIOWrapper(io.BytesIO(), encoding=encoding, errors="strict", write_through=True) as stdout:
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", stdout)
            main([
                "run", "--weekly-sales", str(sales), "--week-anchor", "sat", "--output", str(output),
                "--calibration-weeks", "4", "--test-weeks", "4",
            ])
        messages = stdout.buffer.getvalue().decode(encoding)

    assert (output / "buyer_plan.csv").is_file()
    assert f"{Path(display_name) / 'buyer_plan.csv'}." in messages


def test_run_reports_input_error_in_a_legacy_console_encoding(tmp_path, monkeypatch):
    sales = tmp_path / "sales-caf\u00e9-\u7cae.csv"
    sales.write_text("Item Number,Week Ending,Qty Sold\n00712,2024/01/06,unknown\n", encoding="utf-8")
    output = tmp_path / "build"

    with io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict", write_through=True) as stderr:
        with monkeypatch.context() as patch, pytest.raises(SystemExit) as exit_info:
            patch.setattr(sys, "stderr", stderr)
            main(["run", "--weekly-sales", str(sales), "--week-anchor", "sat", "--output", str(output)])
        message = stderr.buffer.getvalue().decode("cp1252")

    assert exit_info.value.code == 1
    assert "Forecast run failed: Weekly sales CSV (sales-caf\u00e9-\\u7cae.csv), line 2, column " in message
    assert "Use nonnegative whole units" in message


@pytest.mark.parametrize(("anchor", "weekday", "has_canonical"), [("sun", 6, False), ("fri", 4, True)])
def test_run_normalizes_anchored_sales_export_with_exact_header_priority(tmp_path, capsys, anchor, weekday, has_canonical):
    sales = tmp_path / "sales.csv"
    stock = tmp_path / "stock.csv"
    inbound = tmp_path / "inbound.csv"
    output = tmp_path / "build"
    first_monday = date(2024, 1, 1)
    review = first_monday + timedelta(weeks=28)
    sku = "00123"
    aliases = ("Item #", "Week Ending", "Qty Sold")
    canonical = ("sku", "week", "units")
    selected = canonical if has_canonical else aliases

    with sales.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow((*aliases, "Warehouse", *(canonical if has_canonical else ())))
        for week in range(28):
            label = first_monday + timedelta(weeks=week, days=weekday)
            values = (sku, label.strftime("%m/%d/%Y"), 40 + week % 3)
            if has_canonical:
                writer.writerow(("bad sku", "not a date", "not a quantity", "North", *values))
            else:
                writer.writerow((*values, "North"))
    stock.write_text(f"sku,as_of,on_hand\n{sku},{review},18\n")
    inbound.write_text(f"sku,due_week,units\n{sku},{review + timedelta(weeks=1)},20\n")

    main([
        "run", "--weekly-sales", str(sales), "--week-anchor", anchor, "--inventory", str(stock),
        "--inbound", str(inbound), "--output", str(output), "--calibration-weeks", "4", "--test-weeks", "4",
    ])

    payload = json.loads((output / "snapshot.json").read_text())
    assert payload["summary"]["forecast_week"] == review.isoformat()
    assert payload["skus"][0]["sku"] == sku
    assert payload["skus"][0]["history"][-1] == {"week": "2024-07-08", "units": 40}
    assert payload["skus"][0]["qualifying_receipts"] == [{"due_week": "2024-07-22", "units": 20}]
    audit = json.loads((output / "run_audit.json").read_text())["weekly_sales_input"]
    assert audit == {"columns": dict(zip(canonical, selected)), "week_anchor": anchor}
    assert (
        f"Weekly sales used '{selected[0]}' for sku, '{selected[1]}' for week, and '{selected[2]}' for units "
        f"({anchor} labels mapped to Monday)."
    ) in capsys.readouterr().out.splitlines()


def test_weekly_preparation_cli_uses_singular_counts_for_one_store_and_item(tmp_path, capsys):
    exports = {
        "pos": "StoreCode,ItemNo,WeekStart,NetSalesEA\n007,001204,2026-11-30,14\n",
        "stock": "StoreCode,ItemNo,AsOf,OnHandEA\n007,001204,2026-12-07,5\n",
        "open-pos": "StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA\n"
                    "007,001204,PO-018,BEV-LOCAL,2026-12-09,12\n",
        "item-master": "StoreCode,ItemNo,VendorCode,UnitsPerCase,MinimumOrderEA,LeadWeeks\n"
                       "007,001204,BEV-LOCAL,6,12,1\n",
        "availability": "StoreCode,ItemNo,WeekStart,Status\n007,001204,2026-11-30,available\n",
    }
    arguments = ["prepare-weekly-inputs", "--output", str(tmp_path / "prepared")]
    for name, content in exports.items():
        path = tmp_path / f"{name}.csv"
        path.write_text(content, encoding="utf-8-sig")
        arguments.extend((f"--{name}", str(path)))

    main(arguments)

    messages = capsys.readouterr().out.splitlines()
    assert "Prepared 1 store-item pair across 1 store for 2026-12-07." in messages
    assert "Open POs: 1 line and 12 EA in, 1 receipt row and 12 EA out." in messages


def test_settings_rejected_before_public_download(tmp_path, monkeypatch):
    def forbid_download(_):
        pytest.fail("An invalid run must not attempt a download")

    monkeypatch.setattr("retail_forecast.pipeline.get_archive", forbid_download)
    for settings, message in [
        (RunSettings(test_weeks=3), "four"),
        (RunSettings(calibration_weeks=4, lead_weeks=4), "protection"),
        (RunSettings(test_weeks=4, lead_weeks=4), "Test.*protection"),
    ]:
        with pytest.raises(ValueError, match=message):
            run_pipeline(tmp_path / "build", tmp_path / "cache", settings)


@pytest.mark.parametrize(
    ("weeks", "units", "availability", "guidance"),
    [
        (23, 40, None, ("23 full weeks", "at least 24", "Add earlier complete weeks")),
        (24, 0, None, ("first eight training weeks", "six weeks with positive sales")),
        (24, 40, "BULK-A,2024-12-09", ("excluded every selected SKU", "Check the unavailable SKU-weeks")),
    ],
    ids=("short-history", "all-zero", "all-quarantined"),
)
def test_one_sku_cli_explains_unusable_training_history(tmp_path, capsys, weeks, units, availability, guidance):
    sales = tmp_path / "sales.csv"
    first = date(2024, 7, 15)
    with sales.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("sku", "week", "units"))
        for index in range(weeks):
            writer.writerow(("BULK-A", first + timedelta(weeks=index), units))

    output = tmp_path / "build"
    arguments = [
        "run", "--weekly-sales", str(sales), "--output", str(output),
        "--calibration-weeks", "4", "--test-weeks", "4",
    ]
    if availability is not None:
        unavailable = tmp_path / "unavailable.csv"
        unavailable.write_text(f"sku,week\n{availability}\n")
        arguments.extend(["--availability", str(unavailable)])
    with pytest.raises(SystemExit) as error:
        main(arguments)
    assert error.value.code == 1
    message = capsys.readouterr().err
    for detail in guidance:
        assert detail in message
    assert not output.exists()


def test_wrong_inventory_date_and_pre_review_arrivals_are_rejected(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    stock = tmp_path / "stock.csv"
    stock.write_text("sku,as_of,on_hand\n\nPANTRY-LG,2024-12-23,12\n")
    with pytest.raises(ValueError, match=r"stock\.csv\), line 3, column 'as_of':.*2024-12-30"):
        run_pipeline(tmp_path / "build", tmp_path / "cache", weekly_sales_path=example, inventory_path=stock)
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,12\n")
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\n\nPANTRY-LG,2024-12-30,5\n")
    with pytest.raises(ValueError, match=r"inbound\.csv\), line 3, column 'due_week':.*after the forecast review.*2024-12-30"):
        run_pipeline(
            tmp_path / "build", tmp_path / "cache",
            weekly_sales_path=example, inventory_path=stock, inbound_path=inbound,
        )


def test_positive_approval_queue_excludes_assumed_and_unmatched_rows(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    stock = tmp_path / "stock.csv"
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,0\nOUTSIDE,2024-12-30,12\n")
    availability = tmp_path / "availability.csv"
    availability.write_text("sku,week\n")
    output = tmp_path / "build"
    payload = run_pipeline(
        output, tmp_path / "cache", weekly_sales_path=example,
        inventory_path=stock, availability_path=availability, no_open_receipts=True,
        receipts_complete_as_of=date(2024, 12, 30),
    )
    plan = next(row for row in payload["skus"] if row["sku"] == "PANTRY-LG")
    assert plan["order_status"] == "scenario_ready" and plan["scenario_quantity"] > 0
    assert plan["order_ready_quantity"] is None
    assert all("assumed_stock" in row["hold_reasons"] for row in payload["skus"] if row["sku"] != "PANTRY-LG")
    assert list(csv.DictReader((output / "order_ready.csv").open())) == []
    assert list(csv.DictReader((output / "scenario_queue.csv").open())) == [{
        "sku": "PANTRY-LG", "review_week": "2024-12-30", "scenario_quantity": str(plan["order_quantity"]),
        "first_shortage_week": "2024-12-30", "next_receipt_week": "",
        "shortage_units": str(plan["shortage_units"]), "receipt_risk": "shortage_no_receipt",
    }]
    assert list(csv.DictReader((output / "stock_exclusions.csv").open())) == [{
        "sku": "OUTSIDE", "source": "inventory", "week": "2024-12-30", "reason": "not_in_sales", "units": "12",
    }]
    audit = json.loads((output / "run_audit.json").read_text())
    assert audit["pilot_input_sha256"]["availability"] == hashlib.sha256(availability.read_bytes()).hexdigest()


def test_q90_scenario_uses_the_rank_required_by_the_approval_gate(tmp_path):
    start = date(2024, 1, 1)
    review_week = start + timedelta(weeks=52)
    sales = tmp_path / "weekly.csv"
    sales.write_text("sku,week,units\n" + "".join(
        f"A,{start + timedelta(weeks=index)},{20 if index == 51 else 10}\n"
        for index in range(52)
    ), encoding="utf-8")
    stock = tmp_path / "inventory.csv"
    stock.write_text(f"sku,as_of,on_hand\nA,{review_week},0\n", encoding="utf-8")
    payload = run_pipeline(
        tmp_path / "build", tmp_path / "cache",
        RunSettings(calibration_weeks=12, planning_policy="buffered_baseline", service_quantile=0.90),
        weekly_sales_path=sales, inventory_path=stock, no_open_receipts=True,
        receipts_complete_as_of=review_week,
    )
    plan = payload["skus"][0]
    assert plan["protection_calibration_n"] == 12
    assert plan["order_status"] == "scenario_ready"
    # Rank 12 includes the latest settled two-week miss of 10 units, adjusted for current variability.
    assert plan["protection_q90"] == pytest.approx(25 + 100 * (12 ** 0.5) / 13)
    assert plan["scenario_quantity"] == 52


def test_one_sku_q95_is_indicative_when_the_residual_count_is_thin(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    sales = tmp_path / "weekly.csv"
    sales.write_text("\n".join(row for row in example.read_text().splitlines()
                               if row.startswith(("sku,", "PANTRY-LG,"))) + "\n")
    stock = tmp_path / "inventory.csv"
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,0\n")
    payload = run_pipeline(
        tmp_path / "build", tmp_path / "cache", RunSettings(service_quantile=0.95),
        weekly_sales_path=sales, inventory_path=stock, no_open_receipts=True,
        receipts_complete_as_of=date(2024, 12, 30),
    )
    plan = payload["skus"][0]
    assert plan["protection_calibration_weeks"] == 16
    assert plan["protection_calibration_n"] == 16
    assert plan["order_quantity"] > 0 and plan["order_ready_quantity"] is None
    assert plan["hold_reasons"] == ["thin_calibration"]


def test_large_valid_receipts_round_trip_through_batch_and_api(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    stock = tmp_path / "inventory.csv"
    stock.write_text("sku,as_of,on_hand\nPANTRY-LG,2024-12-30,0\n")
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\nPANTRY-LG,2025-01-06,900000000\nPANTRY-LG,2025-01-13,900000000\n")
    output = tmp_path / "build"
    run_pipeline(
        output, tmp_path / "cache", RunSettings(lead_weeks=2), weekly_sales_path=example,
        inventory_path=stock, inbound_path=inbound,
        receipts_complete_as_of=date(2024, 12, 30),
    )
    with TestClient(create_app(output / "snapshot.json")) as client:
        stored = client.get("/v1/skus/PANTRY-LG").json()
        assert stored["on_order"] == 1_800_000_000 and stored["order_ready_quantity"] is None
        assert stored["order_status"] == "no_order"
        trial = client.get("/v1/skus/PANTRY-LG", params={"on_hand": 0, "on_order": stored["on_order"]})
        assert trial.status_code == 200 and trial.json()["order_ready_quantity"] is None


def test_missing_receipt_ledger_holds_and_live_requires_current_review(tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[1] / "examples" / "weekly_sales.csv"
    inventory = Path(__file__).resolve().parents[1] / "examples" / "inventory.csv"
    output = tmp_path / "build"
    payload = run_pipeline(output, tmp_path / "cache", weekly_sales_path=example, inventory_path=inventory)
    item = next(item for item in payload["skus"] if item["sku"] == "PANTRY-LG")
    assert item["hold_reasons"] == ["unverified_receipts"]
    assert item["order_ready_quantity"] is None and item["scenario_quantity"] is None

    monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2025, 1, 6, 12, tzinfo=UTC))
    with pytest.raises(ValueError, match="2025-01-06"):
        run_pipeline(
            output, tmp_path / "cache", RunSettings(run_mode="live"),
            weekly_sales_path=example, inventory_path=inventory, no_open_receipts=True,
        )
    assert list(csv.DictReader((output / "order_ready.csv").open())) == []


def test_unattested_receipts_cannot_enter_the_scenario_queue(tmp_path):
    examples = Path(__file__).resolve().parents[1] / "examples"
    empty_ledger = tmp_path / "inbound.csv"
    empty_ledger.write_text("sku,due_week,units\n")
    output = tmp_path / "build"
    payload = run_pipeline(
        output, tmp_path / "cache", weekly_sales_path=examples / "weekly_sales.csv",
        inventory_path=examples / "inventory.csv", inbound_path=empty_ledger,
    )
    item = next(item for item in payload["skus"] if item["sku"] == "PANTRY-LG")
    assert item["receipt_source"] == "unverified"
    assert item["hold_reasons"] == ["unverified_receipts"]
    assert list(csv.DictReader((output / "scenario_queue.csv").open())) == []
    with pytest.raises(ValueError, match="--no-open-receipts"):
        run_pipeline(
            output, tmp_path / "cache", weekly_sales_path=examples / "weekly_sales.csv",
            inventory_path=examples / "inventory.csv", inbound_path=empty_ledger,
            receipts_complete_as_of=date(2024, 12, 30),
        )
    with pytest.raises(ValueError, match="Receipt completeness as-of must match"):
        run_pipeline(
            output, tmp_path / "cache", weekly_sales_path=examples / "weekly_sales.csv",
            inventory_path=examples / "inventory.csv", inbound_path=examples / "inbound.csv",
            receipts_complete_as_of=date(2024, 12, 23),
        )


def test_live_cli_demands_an_explicit_buying_policy_and_costs(capsys):
    with pytest.raises(SystemExit) as error:
        main(["run", "--live", "--business-timezone", "America/Denver", "--weekly-sales", "unused.csv"])
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert all(field in message for field in ("--planning-method", "--service-quantile", "--holding-cost", "--shortage-cost"))


def test_business_approval_uses_local_midnight_across_daylight_saving_change():
    window = approval_window(date(2025, 3, 3), business_zone("America/Denver"))
    assert window.fields() == {
        "approval_starts_at": "2025-03-03T07:00:00Z",
        "approval_expires_at": "2025-03-10T06:00:00Z",
    }


def test_fresh_live_date_uses_shared_approval_and_stale_snapshot_holds(tmp_path, monkeypatch, capsys):
    examples = Path(__file__).resolve().parents[1] / "examples"
    output = tmp_path / "build"
    monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2025, 1, 6, 6, 59, tzinfo=UTC))
    availability = tmp_path / "live-availability.csv"
    availability.write_text(
        "sku,week,status\n" + "".join(f"PANTRY-LG,2024-12-{day:02d},available\n" for day in (2, 9, 16, 23))
    )
    options = {
        "weekly_sales_path": examples / "weekly_sales.csv",
        "inventory_path": examples / "inventory.csv",
        "inbound_path": examples / "inbound.csv",
        "receipts_complete_as_of": date(2024, 12, 30),
    }
    settings = RunSettings(run_mode="live", business_timezone="America/Denver")
    held = run_pipeline(output, tmp_path / "cache", settings, **options)
    item = next(item for item in held["skus"] if item["sku"] == "PANTRY-LG")
    assert item["hold_reasons"] == ["unverified_availability"]
    assert list(csv.DictReader((output / "order_ready.csv").open())) == []
    original_availability = availability.read_text()
    availability.write_text(original_availability.replace("2024-12-23,available", "2024-12-23,unavailable"))
    held = run_pipeline(output, tmp_path / "cache", settings, live_availability_path=availability, **options)
    item = next(item for item in held["skus"] if item["sku"] == "PANTRY-LG")
    assert item["verified_available_weeks"] == 3 and item["hold_reasons"] == ["unverified_availability"]
    availability.write_text(original_availability)
    payload = run_pipeline(
        output, tmp_path / "cache", settings, live_availability_path=availability, **options,
    )
    assert payload["summary"]["approval_expires_at"] == "2025-01-06T07:00:00Z"
    row = next(csv.DictReader((output / "order_ready.csv").open()))
    assert row["sku"] == "PANTRY-LG" and int(row["order_ready_quantity"]) > 0
    assert row["approval_expires_at"] == "2025-01-06T07:00:00Z"
    with (output / "purchase_plan.csv").open(newline="") as stream:
        purchase = next(item for item in csv.DictReader(stream) if item["sku"] == row["sku"])
    assert {column: row[column] for column in RISK_COLUMNS} == {column: purchase[column] for column in RISK_COLUMNS}
    assert row["first_shortage_week"] == json.loads(purchase["pre_arrival_shortage_weeks"])[0] == "2024-12-30"
    assert row["next_receipt_week"] == "2025-01-06"
    assert int(row["shortage_units"]) > 0 and row["receipt_risk"] == "shortage_before_receipt"
    assert list(csv.DictReader((output / "scenario_queue.csv").open())) == []
    with TestClient(create_app(output / "snapshot.json")) as client:
        saved = client.get("/v1/skus/PANTRY-LG").json()
        assert saved["order_status"] == "ready_for_approval"
        assert saved["order_ready_quantity"] == int(row["order_ready_quantity"])
        assert saved["approval_expires_at"] == "2025-01-06T07:00:00Z"
        assert saved["verified_available_weeks"] == 4
        trial = client.get("/v1/skus/PANTRY-LG", params={"on_hand": 0, "on_order": 0}).json()
        assert trial["inventory_source"] == "scenario" and trial["saved_inventory_source"] == "provided"
        assert trial["receipt_source"] == "scenario" and trial["saved_receipt_source"] == "provided"
        assert trial["receipt_attested_as_of"] is None and trial["saved_receipt_attested_as_of"] == "2024-12-30"
        assert trial["saved_inventory_as_of"] == "2024-12-30" and trial["order_ready_quantity"] is None
        export = ["export-approval", "--snapshot", str(output / "snapshot.json"), "--active-output", str(output)]
        main(export)
        assert list(csv.DictReader(capsys.readouterr().out.splitlines())) == [row]
        monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2025, 1, 6, 7, tzinfo=UTC))
        with pytest.raises(SystemExit) as error:
            main(export)
        assert error.value.code == 1
        assert capsys.readouterr().out == ""
        expired = client.get("/v1/skus/PANTRY-LG").json()
        assert expired["hold_reasons"] == ["stale_snapshot"] and expired["order_ready_quantity"] is None

    snapshot = output / "snapshot.json"
    modified = json.loads(snapshot.read_text())
    next(item for item in modified["skus"] if item["sku"] == "PANTRY-LG")["protection_calibration_weeks"] = 1
    snapshot.write_text(json.dumps(modified))
    with TestClient(create_app(snapshot)) as client:
        assert client.get("/v1/skus/PANTRY-LG").status_code == 503


def test_live_receipt_typo_holds_the_queue_until_reconciled(tmp_path, monkeypatch, capsys):
    examples = Path(__file__).resolve().parents[1] / "examples"
    output = tmp_path / "build"
    monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2024, 12, 30, 12, tzinfo=UTC))
    availability = tmp_path / "availability.csv"
    availability.write_text(
        "sku,week,status\n" + "".join(f"PANTRY-LG,2024-12-{day:02d},available\n" for day in (2, 9, 16, 23))
    )
    inbound = tmp_path / "inbound.csv"
    original = (examples / "inbound.csv").read_text()
    inbound.write_text(original.replace("PANTRY-LG,2025-01-06", "PANTY-LG,2025-01-06"))
    options = {
        "weekly_sales_path": examples / "weekly_sales.csv",
        "inventory_path": examples / "inventory.csv",
        "inbound_path": inbound,
        "receipts_complete_as_of": date(2024, 12, 30),
        "live_availability_path": availability,
    }
    settings = RunSettings(run_mode="live", planning_policy="buffered_baseline", service_quantile=0.90)
    main([
        "run", "--live", "--business-timezone", "UTC", "--output", str(output),
        "--weekly-sales", str(options["weekly_sales_path"]), "--inventory", str(options["inventory_path"]),
        "--inbound", str(inbound), "--receipts-complete-as-of", "2024-12-30",
        "--live-availability", str(availability), "--planning-method", "buffered-mean",
        "--service-quantile", "0.90", "--holding-cost", "0.08", "--shortage-cost", "1.50",
    ])
    summary = capsys.readouterr().out.splitlines()
    assert summary[0] == "Live run for the week of 2024-12-30."
    assert f"0 orders ready for approval in {output / 'order_ready.csv'}." in summary
    assert f"Approvals paused. Review 1 unmatched receipt in {output / 'stock_exclusions.csv'}." in summary
    assert all("coverage" not in line for line in summary)
    first = json.loads((output / "snapshot.json").read_text())
    pantry = next(row for row in first["skus"] if row["sku"] == "PANTRY-LG")
    assert pantry["order_quantity"] == pantry["target_stock"] - 12
    assert pantry["order_ready_quantity"] is None
    assert pantry["hold_reasons"] == ["unreconciled_receipts"]
    assert all("unreconciled_receipts" in row["hold_reasons"] for row in first["skus"])
    assert first["summary"]["unreconciled_receipt_count"] == 1
    assert list(csv.DictReader((output / "order_ready.csv").open())) == []
    assert list(csv.DictReader((output / "stock_exclusions.csv").open())) == [{
        "sku": "PANTY-LG", "source": "inbound", "week": "2025-01-06", "reason": "not_in_sales", "units": "5",
    }]
    with TestClient(create_app(output / "snapshot.json")) as client:
        assert client.get("/v1/skus/PANTRY-LG").json()["hold_reasons"] == ["unreconciled_receipts"]

    sales = tmp_path / "sales.csv"
    original_sales = (examples / "weekly_sales.csv").read_text()
    known_outside = [
        f"OUTSIDE-COHORT,{row.split(',')[1]},0\n"
        for row in original_sales.splitlines() if row.startswith("PANTRY-LG,")
    ]
    sales.write_text(original_sales + "".join(known_outside))
    inbound.write_text(original + "OUTSIDE-COHORT,2025-01-06,3\nMISSING-ZERO,2025-01-06,0\n")
    next_run = run_pipeline(output, tmp_path / "cache", settings, **{**options, "weekly_sales_path": sales})
    assert next_run["summary"]["unreconciled_receipt_count"] == 0
    order = next(csv.DictReader((output / "order_ready.csv").open()))
    assert order["sku"] == "PANTRY-LG"
    assert int(order["order_ready_quantity"]) == pantry["order_quantity"] - 5
    assert order["run_id"] == next_run["summary"]["run_id"] != first["summary"]["run_id"]
    assert (output / "current").resolve().name == f'run-{order["run_id"]}'


def test_dated_receipts_flag_projected_shortage_even_with_no_order_needed(tmp_path):
    examples = Path(__file__).resolve().parents[1] / "examples"
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\nPANTRY-LG,2025-01-06,1000\nPANTRY-LG,2025-01-13,5\n")
    output = tmp_path / "build"
    snapshot = run_pipeline(
        output, tmp_path / "cache", weekly_sales_path=examples / "weekly_sales.csv",
        inventory_path=examples / "inventory.csv", inbound_path=inbound, receipts_complete_as_of=date(2024, 12, 30),
    )
    item = next(row for row in snapshot["skus"] if row["sku"] == "PANTRY-LG")
    assert item["order_status"] == "no_order" and item["order_quantity"] == 0
    assert item["qualifying_receipts"] == [{"due_week": "2025-01-06", "units": 1000}]
    assert item["later_receipts"] == [{"due_week": "2025-01-13", "units": 5}]
    assert item["pre_arrival_shortage_weeks"] == ["2024-12-30"]


@pytest.mark.parametrize("mode", ["historical", "live"])
def test_cli_reports_pre_arrival_shortage_when_no_order_is_needed(tmp_path, monkeypatch, capsys, mode):
    examples = Path(__file__).resolve().parents[1] / "examples"
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\nPANTRY-LG,2025-01-06,500\nPANTRY-LG,2025-01-13,90\n")
    output = tmp_path / "build"
    args = [
        "run", "--weekly-sales", str(examples / "weekly_sales.csv"),
        "--inventory", str(examples / "inventory.csv"), "--inbound", str(inbound),
        "--receipts-complete-as-of", "2024-12-30", "--output", str(output),
        "--planning-method", "buffered-mean", "--service-quantile", "0.90",
    ]
    queue = output / "scenario_queue.csv"
    if mode == "live":
        monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2024, 12, 30, 12, tzinfo=UTC))
        availability = tmp_path / "availability.csv"
        availability.write_text(
            "sku,week,status\n" + "".join(f"PANTRY-LG,2024-12-{day:02d},available\n" for day in (2, 9, 16, 23))
        )
        args += [
            "--live", "--business-timezone", "UTC", "--live-availability", str(availability),
            "--holding-cost", "0.08", "--shortage-cost", "1.50",
        ]
        queue = output / "order_ready.csv"

    main(args)

    plan = output / "purchase_plan.csv"
    with plan.open(newline="") as stream:
        row = next(row for row in csv.DictReader(stream) if row["sku"] == "PANTRY-LG")
    assert row["order_quantity"] == "0" and row["order_status"] == "no_order"
    assert tuple(row[column] for column in RISK_COLUMNS) == (
        "2024-12-30", "2025-01-06", "79", "shortage_before_receipt",
    )
    with queue.open(newline="") as stream:
        assert list(csv.DictReader(stream)) == []
    assert (
        f"1 SKU may run short before a receipt arrives. See {plan} for receipt risk."
        in capsys.readouterr().out.splitlines()
    )


def test_approval_example_uses_weekly_forecast_gap_and_next_dated_receipt(tmp_path):
    examples = Path(__file__).resolve().parents[1] / "examples"
    output = tmp_path / "build"
    run_pipeline(
        output, tmp_path / "cache", RunSettings(planning_policy="buffered_baseline", service_quantile=0.90),
        weekly_sales_path=examples / "weekly_sales.csv", inventory_path=examples / "approval_inventory.csv",
        inbound_path=examples / "inbound.csv", receipts_complete_as_of=date(2024, 12, 30),
    )
    # The last four weeks of PANTRY-LG sold 94, 80, 97 and 91 units.
    # Their mean is 90.5. Twelve on hand leave 78.5 unmet, or 79 whole units.
    # PANTRY-SM averaged (34 + 32 + 30 + 28) / 4 = 31 with 16 on hand.
    expected = {
        "PANTRY-LG": ("2024-12-30", "2025-01-06", "79", "shortage_before_receipt"),
        "PANTRY-SM": ("2024-12-30", "", "15", "shortage_no_receipt"),
    }
    with (output / "scenario_queue.csv").open(newline="") as stream:
        assert {row["sku"]: tuple(row[column] for column in RISK_COLUMNS) for row in csv.DictReader(stream)} == expected
    with (output / "purchase_plan.csv").open(newline="") as stream:
        purchase = {row["sku"]: row for row in csv.DictReader(stream)}
    for sku, risk in expected.items():
        assert tuple(purchase[sku][column] for column in RISK_COLUMNS) == risk
    assert json.loads(purchase["PANTRY-LG"]["pre_arrival_shortage_weeks"])[0] == expected["PANTRY-LG"][0]
    assert json.loads(purchase["PANTRY-SM"]["pre_arrival_shortage_weeks"]) == []


def test_buyer_plan_uses_the_holdout_winner_for_the_next_review(tmp_path):
    examples = Path(__file__).resolve().parents[1] / "examples"
    output = tmp_path / "build"
    inventory = tmp_path / "inventory.csv"
    inventory.write_text("sku,as_of,on_hand\nAMERICANO,2025-03-24,5\n")
    inbound = tmp_path / "inbound.csv"
    inbound.write_text("sku,due_week,units\nAMERICANO,2025-03-31,10\n")

    main([
        "run", "--weekly-sales", str(examples / "coffee-weekly.csv"), "--output", str(output),
        "--inventory", str(inventory), "--inbound", str(inbound), "--receipts-complete-as-of", "2025-03-24",
    ])

    snapshot = json.loads((output / "snapshot.json").read_text())
    scores = {row["model"]: row["wape"] for row in snapshot["metrics"] if row["segment"] == "all"}
    assert snapshot["summary"]["model"] == "gradient_boosting"
    assert min(scores, key=scores.get) == snapshot["summary"]["planning_model"] == "trailing_mean"
    assert scores["trailing_mean"] < scores["gradient_boosting"]
    buyer = output / "buyer_plan.csv"
    assert buyer.resolve().parent == (output / "current").resolve()
    with buyer.open(newline="", encoding="utf-8") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == [
            "sku", "on_hand", "on_order", "forecast", "target_stock", "order_qty", "status", "reason",
        ]
        rows = {row["sku"]: row for row in reader}
    assert len(rows) == len(snapshot["skus"]) == 8
    americano = rows["AMERICANO"]
    assert (americano["on_hand"], americano["on_order"], americano["forecast"]) == ("5", "10", "31.75")
    assert int(americano["order_qty"]) == int(americano["target_stock"]) - 5 - 10
    assert americano["status"] == "Historical scenario"
    assert "before the next receipt" in americano["reason"]
    assert rows["LATTE"]["status"] == "On hold"
    assert "Stock count was assumed" in rows["LATTE"]["reason"]


def test_shortage_uses_same_week_receipts_then_looks_for_the_next_receipt():
    receipts = [
        {"due_week": "2025-01-06", "units": 2},
        {"due_week": "2025-01-20", "units": 8},
        {"due_week": "2025-01-27", "units": 9},
    ]
    result = _receipt_timing(receipts, "2024-12-30", "2025-01-13", 16, 10.5)
    # Week one leaves 5.5 units. The 2-unit receipt leaves 7.5 available in week two.
    assert tuple(result[column] for column in RISK_COLUMNS) == (
        "2025-01-06", "2025-01-20", 3, "shortage_before_receipt",
    )
    assert result["pre_arrival_shortage_weeks"] == ["2025-01-06"]

    result = _receipt_timing(receipts[:1], "2024-12-30", "2025-01-13", 16, 10.5)
    assert tuple(result[column] for column in RISK_COLUMNS) == ("2025-01-06", None, 3, "shortage_no_receipt")
    assert result["pre_arrival_shortage_weeks"] == []

    result = _receipt_timing(receipts, "2024-12-30", "2025-01-13", 19, 10.5)
    assert tuple(result[column] for column in RISK_COLUMNS) == (None, None, None, None)


def test_dated_activity_disposition_preserves_the_flag_and_other_holds(tmp_path, monkeypatch):
    examples = Path(__file__).resolve().parents[1] / "examples"
    monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2024, 12, 30, 12, tzinfo=UTC))
    sales = tmp_path / "sales.csv"
    rows = list(csv.DictReader((examples / "weekly_sales.csv").open()))
    with sales.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=("sku", "week", "units"))
        writer.writeheader()
        for row in rows:
            if row["sku"] == "PANTRY-LG" and row["week"] >= "2024-11-04":
                row["units"] = "0"
            writer.writerow(row)
    dispositions = tmp_path / "activity.csv"
    dispositions.write_text(
        "sku,as_of,decision,reason\nPANTRY-LG,2024-12-30,confirm_active,Buyer confirmed active listing\n"
    )
    output = tmp_path / "build"
    settings = RunSettings(run_mode="live")
    inputs = {
        "weekly_sales_path": sales,
        "inventory_path": examples / "inventory.csv",
        "activity_dispositions_path": dispositions,
        "no_open_receipts": True,
        "receipts_complete_as_of": date(2024, 12, 30),
    }
    snapshot = run_pipeline(output, tmp_path / "cache", settings, **inputs)
    item = next(row for row in snapshot["skus"] if row["sku"] == "PANTRY-LG")
    record = {"as_of": "2024-12-30", "decision": "confirm_active", "reason": "Buyer confirmed active listing"}
    assert item["review_required"] is True
    assert item["activity_disposition"] == record
    assert item["hold_reasons"] == ["unverified_availability"]
    audit = json.loads((output / "run_audit.json").read_text())
    assert audit["order_review"]["activity_dispositions"] == [{"sku": "PANTRY-LG", **record}]
    with TestClient(create_app(output / "snapshot.json")) as client:
        assert client.get("/v1/skus/PANTRY-LG").json()["activity_disposition"] == record
    dispositions.write_text(dispositions.read_text().replace("confirm_active", "keep_on_hold"))
    snapshot = run_pipeline(output, tmp_path / "cache", settings, **inputs)
    item = next(row for row in snapshot["skus"] if row["sku"] == "PANTRY-LG")
    assert item["hold_reasons"] == ["unverified_availability", "activity_review"]
    dispositions.write_text(dispositions.read_text().replace("2024-12-30", "2024-12-23"))
    with pytest.raises(ValueError, match="Activity disposition dates must match"):
        run_pipeline(output, tmp_path / "cache", settings, **inputs)
