from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import UTC, datetime
from io import StringIO
import json
from shutil import copytree
from time import monotonic, sleep

from fastapi.testclient import TestClient
from filelock import FileLock
import pytest

from retail_forecast.api import create_app, write_approval_export
from retail_forecast.cli import main


RUN_ID = "00000000000040008000000000000001"
NEXT_RUN_ID = "00000000000040008000000000000002"


def _payload():
    return {
        "schema_version": 1,
        "summary": {
            "forecast_week": "2011-12-05", "interval_level": 0.9,
            "lead_weeks": 1, "review_weeks": 1, "service_quantile": 0.85,
        },
        "skus": [{
            "sku": "11111A", "description": "Canvas bag", "segment": "high_volume",
            "model": "exponential_smoothing", "point": 50, "lower": 12, "upper": 92,
            "calibration_n": 256, "calibration_pool": "segment", "reorder_point": 120,
            "target_stock": 120, "on_hand": 30, "on_order": 0, "order_quantity": 90,
            "inventory_source": "assumed",
        }],
    }


def _live_payload(run_id=RUN_ID):
    payload = _payload()
    payload["summary"].update(
        forecast_week="2024-12-30", run_mode="live", business_timezone="UTC",
        approval_starts_at="2024-12-30T00:00:00Z", approval_expires_at="2025-01-06T00:00:00Z",
        run_id=run_id,
    )
    payload["skus"][0].update(
        inventory_source="provided", inventory_as_of="2024-12-30",
        receipt_source="confirmed_zero", receipt_attested_as_of="2024-12-30",
        verified_available_weeks=4, review_required=False, protection_calibration_n=16,
        protection_calibration_weeks=8, order_status="ready_for_approval", order_ready_quantity=90,
        hold_reasons=[],
    )
    return payload


@pytest.fixture
def current_time(monkeypatch):
    monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2025, 1, 1, tzinfo=UTC))


def test_inventory_override_validates_and_preserves_the_saved_snapshot(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps(_payload()))
    with TestClient(create_app(snapshot)) as client:
        assert client.get("/healthz").json()["sku_count"] == 1
        assert client.get("/v1/skus").json()[0]["sku"] == "11111A"
        item_url = "/v1/skus/11111a"
        assert client.get(item_url).json()["order_quantity"] == 90
        assert client.get(item_url).json()["order_ready_quantity"] is None
        assert client.get(item_url).json()["hold_reasons"] == ["unverified_snapshot"]
        override = client.get(item_url, params={"on_hand": 30, "on_order": 50})
        assert override.json()["order_quantity"] == 40
        assert override.json()["inventory_source"] == "scenario"
        assert override.json()["saved_inventory_source"] == "assumed"
        assert override.json()["saved_inventory_as_of"] is None
        assert override.json()["order_status"] == "hold" and "what_if" in override.json()["hold_reasons"]
        assert override.json()["order_ready_quantity"] is None
        assert client.get(item_url, params={"on_hand": 0, "on_order": 1_800_000_000}).status_code == 200
        assert client.get(item_url, params={"on_hand": 0, "on_order": 4_000_000_000}).status_code == 422
        assert client.get(item_url).json()["inventory_source"] == "assumed"
        assert client.get(item_url, params={"on_hand": 20}).status_code == 422
        assert client.get(item_url, params={"on_hand": -1, "on_order": 20}).status_code == 422
        assert client.get("/v1/skus/99999").status_code == 404


def test_missing_and_replaced_snapshots(tmp_path):
    snapshot = tmp_path / "snapshot.json"
    with TestClient(create_app(snapshot)) as client:
        assert client.get("/healthz").status_code == 503
        snapshot.write_text("not JSON")
        assert client.get("/healthz").status_code == 503
        payload = _payload()
        snapshot.write_text(json.dumps(payload))
        assert client.get("/healthz").json()["forecast_week"] == "2011-12-05"
        payload["summary"]["forecast_week"] = "2011-12-12"
        next_snapshot = tmp_path / "next.json"
        next_snapshot.write_text(json.dumps(payload))
        next_snapshot.replace(snapshot)
        assert client.get("/healthz").json()["forecast_week"] == "2011-12-12"


def test_live_generation_identity_is_reported_and_legacy_approvals_are_held(current_time, published_build):
    current, _, _ = published_build
    snapshot = current / "snapshot.json"
    with TestClient(create_app(snapshot)) as client:
        assert client.get("/healthz").json()["run_id"] == RUN_ID
        row = client.get("/v1/skus/11111a").json()
        assert row["run_id"] == RUN_ID and row["order_ready_quantity"] == 90
        legacy = _live_payload()
        legacy["summary"].pop("run_id")
        snapshot.write_text(json.dumps(legacy))
        row = client.get("/v1/skus/11111a").json()
        assert row["run_id"] is None and row["order_ready_quantity"] is None
        assert row["hold_reasons"] == ["unverified_snapshot"]
    stream = StringIO()
    with pytest.raises(ValueError, match="identified live approval"):
        write_approval_export(snapshot, stream, active_output=current.parent)
    assert not stream.getvalue()


def test_dated_receipt_schedule_must_match_saved_order_and_cutoff(tmp_path, current_time):
    snapshot = tmp_path / "snapshot.json"
    payload = _live_payload()
    row = payload["skus"][0]
    row.update(
        receipt_source="provided", on_order=5, inbound_after_protection=90,
        order_quantity=85, order_ready_quantity=85,
        qualifying_receipts=[{"due_week": "2025-01-06", "units": 5}],
        later_receipts=[{"due_week": "2025-01-13", "units": 90}],
        pre_arrival_shortage_weeks=["2024-12-30"],
    )
    snapshot.write_text(json.dumps(payload))
    with TestClient(create_app(snapshot)) as client:
        saved = client.get("/v1/skus/11111a").json()
        assert saved["qualifying_receipts"] == row["qualifying_receipts"]
        assert saved["later_receipts"] == row["later_receipts"]
        trial = client.get("/v1/skus/11111a", params={"on_order": 1, "on_hand": 0}).json()
        assert not trial["qualifying_receipts"] and not trial["later_receipts"]
        assert not trial["pre_arrival_shortage_weeks"] and trial["saved_receipt_source"] == "provided"

        row["qualifying_receipts"][0]["units"] = 6
        snapshot.write_text(json.dumps(payload))
        assert client.get("/v1/skus/11111a").status_code == 503

        row["qualifying_receipts"] = [{"due_week": "2025-01-13", "units": 5}]
        snapshot.write_text(json.dumps(payload))
        assert client.get("/v1/skus/11111a").status_code == 503

        del row["qualifying_receipts"], row["later_receipts"]
        snapshot.write_text(json.dumps(payload))
        assert client.get("/v1/skus/11111a").status_code == 503


@pytest.mark.parametrize("invalid", ["expired", "corrupt", "unreconciled"])
def test_failed_file_export_preserves_the_preceding_csv(
    tmp_path, monkeypatch, capsys, current_time, published_build, invalid,
):
    current, previous, _ = published_build
    snapshot = previous / "snapshot.json"
    output = tmp_path / "buyer-approval.csv"
    output.write_text("previous contents\n")
    arguments = [
        "export-approval", "--snapshot", str(current / "snapshot.json"),
        "--active-output", str(current.parent), "--output", str(output),
    ]
    main(arguments)
    assert list(csv.DictReader(output.read_text().splitlines())) == [{
        "sku": "11111A", "review_week": "2024-12-30", "order_ready_quantity": "90",
        "approval_expires_at": "2025-01-06T00:00:00Z", "run_id": RUN_ID,
        "first_shortage_week": "", "next_receipt_week": "", "shortage_units": "", "receipt_risk": "",
    }]
    assert not capsys.readouterr().out
    original = output.read_bytes()

    if invalid == "expired":
        monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2025, 1, 6, tzinfo=UTC))
    elif invalid == "corrupt":
        snapshot.write_text("incomplete")
    else:
        payload = _live_payload()
        payload["summary"]["unreconciled_receipt_count"] = 1
        payload["skus"][0].update(
            order_status="hold", order_ready_quantity=None, hold_reasons=["unreconciled_receipts"],
        )
        snapshot.write_text(json.dumps(payload))
    with pytest.raises(SystemExit) as failure:
        main(arguments)
    assert failure.value.code == 1
    result = capsys.readouterr()
    assert not result.out and "Approval export failed" in result.err
    if invalid == "unreconciled":
        assert "Reconcile positive receipts" in result.err
    assert output.read_bytes() == original
    assert not list(tmp_path.glob(".approval-*"))


@pytest.fixture
def published_build(tmp_path):
    runs = tmp_path / ".runs"
    previous = runs / f"run-{RUN_ID}"
    active = runs / f"run-{NEXT_RUN_ID}"
    for directory, run_id in [(previous, RUN_ID), (active, NEXT_RUN_ID)]:
        directory.mkdir(parents=True)
        (directory / "snapshot.json").write_text(json.dumps(_live_payload(run_id)))
    current = tmp_path / "current"
    current.symlink_to(previous.relative_to(tmp_path))
    return current, previous, active


def test_same_week_exports_reject_a_superseded_published_generation(tmp_path, current_time, published_build):
    current, previous, active = published_build
    current.unlink()
    current.symlink_to(active.relative_to(tmp_path))
    stream = StringIO()
    with pytest.raises(ValueError, match="superseded"):
        write_approval_export(previous / "snapshot.json", stream, active_output=tmp_path)
    assert not stream.getvalue()

    write_approval_export(tmp_path / "current" / "snapshot.json", stream, active_output=tmp_path)
    assert next(csv.DictReader(stream.getvalue().splitlines()))["run_id"] == NEXT_RUN_ID


def test_same_week_export_rejects_a_detached_copy_of_the_superseded_snapshot(
    tmp_path, current_time, published_build, capsys,
):
    current, previous, active = published_build
    detached = tmp_path / "copied-snapshot.json"
    detached.write_bytes((previous / "snapshot.json").read_bytes())
    replacement = tmp_path / ".next"
    replacement.symlink_to(active.relative_to(tmp_path))
    replacement.replace(current)

    with pytest.raises(SystemExit) as failure:
        main(["export-approval", "--snapshot", str(detached)])
    assert failure.value.code == 1
    result = capsys.readouterr()
    assert not result.out
    assert "Use the current build's snapshot.json." in result.err


def test_same_week_export_rejects_a_complete_archived_build(tmp_path, current_time, published_build, capsys):
    current, previous, active = published_build
    archive = tmp_path / "archive"
    copytree(previous.parent, archive / ".runs")
    (archive / "current").symlink_to(current.readlink())
    archived_snapshot = archive / "snapshot.json"
    archived_snapshot.symlink_to("current/snapshot.json")
    assert archived_snapshot.is_file()
    replacement = tmp_path / ".next"
    replacement.symlink_to(active.relative_to(tmp_path))
    replacement.replace(current)

    arguments = ["export-approval", "--snapshot", str(archived_snapshot)]
    with pytest.raises(SystemExit) as failure:
        main(arguments)
    assert failure.value.code == 1
    result = capsys.readouterr()
    assert not result.out and "--active-output" in result.err

    with pytest.raises(SystemExit) as failure:
        main([*arguments, "--active-output", str(tmp_path)])
    assert failure.value.code == 1
    result = capsys.readouterr()
    assert not result.out and "superseded" in result.err


def test_api_holds_a_pinned_generation_when_replaced_same_week(tmp_path, current_time, published_build):
    current, previous, active = published_build
    item_url = "/v1/skus/11111a"
    with TestClient(create_app(previous / "snapshot.json")) as client:
        assert client.get(item_url).json()["order_ready_quantity"] == 90
        replacement = tmp_path / ".next"
        replacement.symlink_to(active.relative_to(tmp_path))
        replacement.replace(current)

        response = client.get(item_url)
        assert response.status_code == 200
        row = response.json()
        assert row["order_status"] == "hold"
        assert row["hold_reasons"] == ["superseded_snapshot"]
        assert row["order_ready_quantity"] is None and row["order_quantity"] == 90
        assert row["run_id"] == RUN_ID

    with TestClient(create_app(current / "snapshot.json")) as client:
        row = client.get(item_url).json()
        assert row["run_id"] == NEXT_RUN_ID and row["order_ready_quantity"] == 90


def test_export_cannot_replace_the_producer_lock(tmp_path, current_time, published_build):
    current, _, _ = published_build
    lock = tmp_path / ".build.lock"
    with pytest.raises(ValueError, match="outside the batch generation"):
        write_approval_export(current / "snapshot.json", StringIO(), active_output=tmp_path, output=lock)
    assert not lock.exists()


def test_buyer_worksheet_guides_missing_live_build(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    master = tmp_path / "items.csv"
    master.write_text("SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase\n", encoding="utf-8")

    with pytest.raises(SystemExit) as failure:
        main([
            "export-approval", "--snapshot", "build-buyer/snapshot.json", "--active-output", "build-buyer",
            "--item-master", master.name, "--output", "build-buyer/buyer-worksheet.csv",
        ])

    assert failure.value.code == 1
    result = capsys.readouterr()
    assert not result.out
    assert "build-buyer/snapshot.json" in result.err.replace("\\", "/")
    assert "Run the live build first" in result.err
    assert not (tmp_path / "build-buyer").exists()


@pytest.mark.parametrize(("records", "message"), [
    ("OTHER,0001,0002,SUP-1,1\n", "line 1, column 'sku': Add a row for 11111A"),
    ("11111A,0001,0002,SUP-1,2\n", "line 2, column 'unitspercase': Batch used 1"),
    ("11111A,0001,0002,,1\n", "line 2, column 'vendorcode'"),
    ("11111A,0001,0002,SUP-1,1\n\n11111a,0002,0002,SUP-1,1\n", "line 4, column 'sku'"),
    ("11111A,0001,0002,SUP-1,1\nOTHER,0001,0002,SUP-1,1\n", "line 3, column 'itemno'"),
])
def test_invalid_buyer_master_preserves_worksheet(tmp_path, current_time, published_build, records, message):
    current, _, _ = published_build
    master = tmp_path / "items.csv"
    master.write_text("SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase\n" + records, encoding="utf-8")
    output = tmp_path / "worksheet.csv"
    output.write_text("Previous review\n", encoding="utf-8")
    batch_note = tmp_path / "worksheet.batch.txt"
    batch_note.write_text("Previous batch\n", encoding="utf-8")
    with pytest.raises(ValueError) as failure:
        write_approval_export(
            current / "snapshot.json", StringIO(), active_output=tmp_path, output=output, item_master=master,
        )
    assert master.name in str(failure.value) and message in str(failure.value)
    assert output.read_text(encoding="utf-8") == "Previous review\n"
    assert batch_note.read_text(encoding="utf-8") == "Previous batch\n"


def test_buyer_worksheet_rechecks_generation_at_publish(tmp_path, current_time, published_build, monkeypatch):
    from retail_forecast import buyer_worksheet

    current, previous, active = published_build
    master = tmp_path / "items.csv"
    master.write_text("SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase\n11111A,0001,0002,SUP-1,1\n", encoding="utf-8")
    output = tmp_path / "worksheet.csv"
    write = buyer_worksheet.write_buyer_worksheet

    def write_then_publish(*args):
        result = write(*args)
        replacement = tmp_path / ".next"
        replacement.symlink_to(active.relative_to(tmp_path))
        replacement.replace(current)
        return result

    monkeypatch.setattr(buyer_worksheet, "write_buyer_worksheet", write_then_publish)
    with pytest.raises(ValueError, match="superseded"):
        write_approval_export(
            previous / "snapshot.json", StringIO(), active_output=tmp_path, output=output, item_master=master,
        )
    assert not output.exists()
    assert not (tmp_path / "worksheet.batch.txt").exists()


def test_buyer_worksheet_skips_holds_and_preserves_empty_table(tmp_path, current_time, published_build, capsys):
    current, previous, _ = published_build
    payload = _live_payload()
    payload["skus"][0].update(
        verified_available_weeks=3, order_status="hold", order_ready_quantity=None,
        hold_reasons=["unverified_availability"],
    )
    (previous / "snapshot.json").write_text(json.dumps(payload), encoding="utf-8")
    master = tmp_path / "items.csv"
    master.write_text("SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase\n", encoding="utf-8")
    output = tmp_path / "worksheet.csv"
    main([
        "export-approval", "--snapshot", str(current / "snapshot.json"),
        "--active-output", str(tmp_path), "--item-master", str(master), "--output", str(output),
    ])
    assert capsys.readouterr().out.splitlines()[0] == "0 orders ready for buyer review."
    with output.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == [
            "Supplier", "Store", "Item number", "Units per case", "Suggested cases", "Actual cases", "Notes",
        ]
        assert list(reader) == []


def test_failed_worksheet_replace_restores_previous_batch_note(tmp_path, current_time, published_build):
    current, _, _ = published_build
    master = tmp_path / "items.csv"
    master.write_text("SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase\n11111A,0001,0002,SUP-1,1\n", encoding="utf-8")
    output = tmp_path / "worksheet.csv"
    output.mkdir()
    batch_note = tmp_path / "worksheet.batch.txt"
    batch_note.write_text("Previous batch\n", encoding="utf-8")

    with pytest.raises(OSError):
        write_approval_export(
            current / "snapshot.json", StringIO(), active_output=tmp_path, output=output, item_master=master,
        )
    assert batch_note.read_text(encoding="utf-8") == "Previous batch\n"
    assert output.is_dir()


def test_generation_superseded_during_csv_staging_preserves_previous_export(tmp_path, current_time, published_build):
    current, _, active = published_build
    output = tmp_path / "buyer-approval.csv"
    output.write_text("previous contents\n")
    with ThreadPoolExecutor(max_workers=1) as executor:
        with FileLock(tmp_path / ".build.lock"):
            pending = executor.submit(
                write_approval_export, current / "snapshot.json", StringIO(), active_output=tmp_path, output=output,
            )
            deadline = monotonic() + 5
            while not any(tmp_path.glob(".approval-*/approval.csv")) and not pending.done() and monotonic() < deadline:
                sleep(0.01)
            assert any(tmp_path.glob(".approval-*/approval.csv"))
            replacement = tmp_path / ".next"
            replacement.symlink_to(active.relative_to(tmp_path))
            replacement.replace(current)
        with pytest.raises(ValueError, match="superseded"):
            pending.result(timeout=5)
    assert output.read_text() == "previous contents\n"
    assert not list(tmp_path.glob(".approval-*"))
