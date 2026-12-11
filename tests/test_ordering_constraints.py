import csv
from datetime import UTC, datetime
import hashlib
from itertools import product
import json
from pathlib import Path
import runpy

from fastapi.testclient import TestClient
import pytest

from retail_forecast.api import create_app
from retail_forecast.cli import main
from retail_forecast.data import read_ordering_constraints
from retail_forecast.inventory import apply_order_constraints


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _enumerated_quantity(raw, pack, minimum):
    if raw == 0:
        return 0
    return next(
        quantity for quantity in range(1, raw + minimum + pack + 1)
        if quantity >= raw and quantity >= minimum and quantity % pack == 0
    )


def test_supplier_quantity_matches_smallest_feasible_quantity_by_enumeration():
    for raw, pack, minimum in product(range(41), range(1, 13), range(0, 41, 2)):
        assert apply_order_constraints(raw, pack, minimum) == _enumerated_quantity(raw, pack, minimum), (
            raw, pack, minimum
        )


@pytest.mark.parametrize(("contents", "line", "column"), [
    ("sku,pack_size\n", 1, "minimum_order_quantity"),
    ("sku,pack_size,PACK_SIZE,minimum_order_quantity\n", 1, "pack_size"),
    ("sku,pack_size,minimum_order_quantity\n\nSKU-A,0,2\n", 3, "pack_size"),
    ('sku,pack_size,minimum_order_quantity\n\nSKU-A,12,"1,20"\n', 3, "minimum_order_quantity"),
    ("sku,pack_size,minimum_order_quantity\nSKU-A,12,-1\n", 2, "minimum_order_quantity"),
    ("sku,pack_size,minimum_order_quantity\nSKU-A,1000000000,0\n", 2, "pack_size"),
    ("sku,pack_size,minimum_order_quantity\nSKU-A,12,\n", 2, "minimum_order_quantity"),
    ("sku,pack_size,minimum_order_quantity\nSKU-A,12,0\n\nsku-a,24,0\n", 4, "sku"),
])
def test_supplier_csv_errors_locate_the_physical_row_and_column(tmp_path, contents, line, column):
    source = tmp_path / "supplier-terms.csv"
    source.write_text(contents, encoding="utf-8")
    with pytest.raises(ValueError) as error:
        read_ordering_constraints(source)
    message = str(error.value).lower()
    assert source.name in message
    assert f"line {line}" in message
    assert "column" in message and column in message


def test_historical_run_reports_unmatched_supplier_sku(tmp_path, capsys):
    terms = tmp_path / "packs.csv"
    terms.write_text((EXAMPLES / "ordering_constraints.csv").read_text().replace("PANTRY-LG,", "\nPANTRY-L6,"))
    output = tmp_path / "build"
    main([
        "run", "--weekly-sales", str(EXAMPLES / "weekly_sales.csv"), "--inventory", str(EXAMPLES / "inventory.csv"),
        "--inbound", str(EXAMPLES / "inbound.csv"), "--receipts-complete-as-of", "2024-12-30",
        "--planning-method", "buffered-mean", "--service-quantile", "0.90",
        "--ordering-constraints", str(terms), "--output", str(output),
    ])
    message = capsys.readouterr().out
    assert "packs.csv), line 3, column 'sku': SKU 'PANTRY-L6' is missing from sales." in message
    assert "including leading zeros" in message
    audit = json.loads((output / "run_audit.json").read_text())
    assert audit["ordering_constraints"]["unmatched_skus"] == ["PANTRY-L6"]


def test_live_run_rejects_supplier_sku_that_lost_leading_zeros(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("retail_forecast.approval.current_time", lambda: datetime(2024, 12, 30, 12, tzinfo=UTC))
    sales = tmp_path / "sales.csv"
    stock = tmp_path / "stock.csv"
    inbound = tmp_path / "inbound.csv"
    for source, target in zip(("weekly_sales.csv", "inventory.csv", "inbound.csv"), (sales, stock, inbound)):
        target.write_text((EXAMPLES / source).read_text().replace("PANTRY-LG,", "000731,"))
    availability = tmp_path / "availability.csv"
    availability.write_text(
        "sku,week,status\n" + "".join(f"000731,2024-12-{day:02d},available\n" for day in (2, 9, 16, 23))
    )
    terms = tmp_path / "packs.csv"
    terms.write_text("sku,pack_size,minimum_order_quantity\n\n000731,24,150\n")
    output = tmp_path / "build"
    arguments = [
        "run", "--live", "--business-timezone", "UTC", "--weekly-sales", str(sales), "--inventory", str(stock),
        "--inbound", str(inbound), "--receipts-complete-as-of", "2024-12-30", "--live-availability", str(availability),
        "--planning-method", "buffered-mean", "--service-quantile", "0.90", "--holding-cost", "0.08",
        "--shortage-cost", "1.50", "--ordering-constraints", str(terms), "--output", str(output),
    ]
    main(arguments)
    queue = output / "order_ready.csv"
    assert next(csv.DictReader(queue.read_text(encoding="utf-8-sig").splitlines()))["order_ready_quantity"] == "192"
    published = queue.resolve()
    capsys.readouterr()

    terms.write_text(terms.read_text().replace("000731,", "731,"))
    with pytest.raises(SystemExit) as error:
        main(arguments)
    assert error.value.code == 1
    message = capsys.readouterr().err
    assert "packs.csv), line 3, column 'sku': SKU '731' is missing from sales." in message
    assert "including leading zeros" in message
    assert queue.resolve() == published


def test_supplier_quantities_flow_through_the_cli_queue_and_api(tmp_path):
    terms = tmp_path / "supplier-terms.csv"
    terms.write_bytes(
        '\ufeff SKU ,PACK_SIZE,minimum_order_quantity\r\n'
        'pantry-lg,24,150\r\n\r\n'
        'pantry-sm,12,53\r\n'
        'old-sku,20,"1,200"\r\n'.encode("utf-8")
    )
    stock = tmp_path / "stock.csv"
    stock.write_bytes(
        '\ufeffSKU,as_of,ON_HAND\r\npantry-lg,2024-12-30,12\r\n \t\r\n'
        'pantry-sm,2024-12-30,"1,200"\r\n'.encode("utf-8")
    )
    inbound = tmp_path / "inbound.csv"
    inbound.write_bytes(
        '\ufeffSKU,Due_Week,UNITS\r\npantry-lg,2025-01-06,5\r\n\r\n'
        'pantry-lg,2025-01-13,"1,200"\r\n'.encode("utf-8")
    )
    output = tmp_path / "build"
    main([
        "run", "--weekly-sales", str(EXAMPLES / "weekly_sales.csv"), "--inventory", str(stock),
        "--inbound", str(inbound), "--receipts-complete-as-of", "2024-12-30",
        "--planning-method", "buffered-mean", "--service-quantile", "0.90",
        "--ordering-constraints", str(terms), "--output", str(output),
    ])
    with (output / "purchase_plan.csv").open(newline="", encoding="utf-8") as stream:
        plan = {row["sku"]: row for row in csv.DictReader(stream)}
    pantry = plan["PANTRY-LG"]
    assert (int(pantry["on_hand"]), int(pantry["on_order"]), int(pantry["inbound_after_protection"])) == (12, 5, 1200)
    raw = max(0, int(pantry["target_stock"]) - 17)
    quantity = _enumerated_quantity(raw, 24, 150)
    assert quantity > raw > 0
    assert (int(pantry["raw_order_quantity"]), int(pantry["order_quantity"])) == (raw, quantity)
    assert (int(pantry["pack_size"]), int(pantry["minimum_order_quantity"])) == (24, 150)
    assert int(plan["PANTRY-SM"]["order_quantity"]) == int(plan["PANTRY-SM"]["raw_order_quantity"]) == 0
    unchanged = plan["STORAGE-A"]
    assert (int(unchanged["pack_size"]), int(unchanged["minimum_order_quantity"])) == (1, 0)
    assert int(unchanged["order_quantity"]) == int(unchanged["raw_order_quantity"])
    assert "OLD-SKU" not in plan
    with (output / "scenario_queue.csv").open(newline="", encoding="utf-8") as stream:
        assert list(csv.DictReader(stream)) == [{
            "sku": "PANTRY-LG", "review_week": "2024-12-30", "scenario_quantity": str(quantity),
            "first_shortage_week": "2024-12-30", "next_receipt_week": "2025-01-06",
            "shortage_units": "79", "receipt_risk": "shortage_before_receipt",
        }]
    audit = json.loads((output / "run_audit.json").read_text(encoding="utf-8"))
    assert audit["pilot_input_sha256"]["ordering_constraints"] == hashlib.sha256(terms.read_bytes()).hexdigest()
    assert audit["ordering_constraints"] == {
        "adjusted_skus": 1, "unused_skus": ["OLD-SKU"], "unmatched_skus": ["OLD-SKU"],
    }

    check_outputs = runpy.run_path(str(EXAMPLES.parent / "scripts" / "check_outputs.py"))["main"]
    check_outputs(output)

    with TestClient(create_app(output / "snapshot.json")) as client:
        url = "/v1/skus/PANTRY-LG"
        response = client.get(url)
        assert response.status_code == 200
        saved = response.json()
        assert (saved["raw_order_quantity"], saved["order_quantity"]) == (raw, quantity)
        adjusted = client.get(url, params={"on_hand": saved["target_stock"] - 1, "on_order": 0})
        assert adjusted.status_code == 200
        assert adjusted.json()["raw_order_quantity"] == 1
        assert adjusted.json()["order_quantity"] == _enumerated_quantity(1, 24, 150)
        sufficient = client.get(url, params={"on_hand": saved["target_stock"], "on_order": 0})
        assert sufficient.status_code == 200
        assert sufficient.json()["raw_order_quantity"] == sufficient.json()["order_quantity"] == 0
