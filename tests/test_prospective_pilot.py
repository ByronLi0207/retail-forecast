import csv
import json
from pathlib import Path
import subprocess
import sys

import pandas as pd
import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "prospective_pilot.py"
EXAMPLE = SCRIPT.parents[1] / "examples" / "prospective"
WEEKS = pd.date_range("2025-01-06", periods=28, freq="W-MON")


def _write(path, columns, rows):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def _pilot(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True)


def _write_block(tmp_path, name, weeks, sales, statuses=None):
    sales_file = tmp_path / f"{name}.csv"
    availability_file = tmp_path / f"{name}-availability.csv"
    dates = [week.date().isoformat() for week in weeks]
    _write(sales_file, ("sku", "week", "units"), [("A", week, value) for week, value in zip(dates, sales)])
    statuses = ["available"] * len(dates) if statuses is None else statuses
    _write(availability_file, ("sku", "week", "status"), [
        ("A", week, status) for week, status in zip(dates, statuses)
    ])
    return sales_file, availability_file


@pytest.fixture
def frozen(tmp_path):
    history, availability = _write_block(tmp_path, "history", WEEKS[:24], [10] * 24)
    manifest = tmp_path / "pilot.json"
    result = _pilot(
        "freeze", "--history", history, "--history-availability", availability, "--manifest", manifest,
        "--calibration-weeks", 8, "--test-weeks", 4,
        "--minimum-cost-improvement", 0.05, "--maximum-unmet-unit-rate", 0.10,
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "holdout.csv").exists()
    return manifest, result.stdout.strip(), history, availability


def _evaluate(frozen, holdout, availability):
    manifest, fingerprint, history, history_availability = frozen
    return _pilot(
        "evaluate", "--manifest", manifest, "--fingerprint", fingerprint, "--history", history,
        "--history-availability", history_availability, "--holdout", holdout,
        "--holdout-availability", availability,
    )


def test_freeze_and_evaluate_the_same_two_policies_on_an_unseen_block(tmp_path, frozen):
    holdout, availability = _write_block(tmp_path, "holdout", WEEKS[24:], [12, 8, 11, 9])
    result = _evaluate(frozen, holdout, availability)
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["cohort_size"] == 1
    assert report["availability"]["fully_available_sku_weeks"] == 4
    assert report["decision"] == {
        "status": "fail",
        "cost_improvement": {"minimum": 0.05, "observed": 0.0, "passed": False},
        "unmet_unit_rate": {"maximum": 0.10, "observed": 0.0, "passed": True},
    }
    assert {row["policy"] for row in report["policies"]} == {"forecast", "buffered_baseline"}
    for row in report["policies"]:
        assert row["weekly_wape"] == pytest.approx(0.16875)
        assert row["protection_pinball_loss"] == pytest.approx(0.1)
        assert row["settled_protection_sku_weeks"] == 3
        assert row["unmet_units"] == 0
        assert row["modeled_total_cost"] == pytest.approx(0.8)


@pytest.mark.parametrize(("candidate", "shortage_cost", "status", "improvement", "unmet_rate", "service_passed"), [
    ("buffered_baseline", 1.5, "pass", 0.6631376323387873, 0.0, True),
    ("forecast", 0, "fail", 0.38857142857142857, 22 / 120, False),
])
def test_shipped_synthetic_csvs_are_scored_against_both_criteria(
    tmp_path, candidate, shortage_cost, status, improvement, unmet_rate, service_passed,
):
    history = EXAMPLE / "history.csv"
    availability = EXAMPLE / "history-availability.csv"
    manifest = tmp_path / "pilot.json"
    freeze = _pilot(
        "freeze", "--history", history, "--history-availability", availability, "--manifest", manifest,
        "--calibration-weeks", 8, "--test-weeks", 4, "--policy", candidate, "--shortage-cost", shortage_cost,
        "--minimum-cost-improvement", 0.05, "--maximum-unmet-unit-rate", 0.10,
    )
    assert freeze.returncode == 0, freeze.stderr
    assert json.loads(manifest.read_text())["success_thresholds"] == {
        "minimum_cost_improvement": 0.05, "maximum_unmet_unit_rate": 0.10,
    }
    result = _evaluate(
        (manifest, freeze.stdout.strip(), history, availability), EXAMPLE / "holdout.csv",
        EXAMPLE / "holdout-availability.csv",
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["decision"] == {
        "status": status,
        "cost_improvement": {"minimum": 0.05, "observed": pytest.approx(improvement), "passed": True},
        "unmet_unit_rate": {"maximum": 0.10, "observed": unmet_rate, "passed": service_passed},
    }


def test_zero_cost_and_no_sales_make_the_decision_inconclusive(tmp_path):
    history, availability = _write_block(tmp_path, "history", WEEKS[:24], [10] * 24)
    manifest = tmp_path / "pilot.json"
    freeze = _pilot(
        "freeze", "--history", history, "--history-availability", availability, "--manifest", manifest,
        "--calibration-weeks", 8, "--test-weeks", 4, "--holding-cost", 0, "--shortage-cost", 0,
        "--minimum-cost-improvement", 0.05, "--maximum-unmet-unit-rate", 0.10,
    )
    assert freeze.returncode == 0, freeze.stderr
    holdout, holdout_availability = _write_block(tmp_path, "holdout", WEEKS[24:], [0] * 4)
    result = _evaluate((manifest, freeze.stdout.strip(), history, availability), holdout, holdout_availability)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["decision"] == {
        "status": "inconclusive",
        "cost_improvement": {"minimum": 0.05, "observed": None, "passed": None},
        "unmet_unit_rate": {"maximum": 0.10, "observed": None, "passed": None},
    }


@pytest.mark.parametrize(("minimum", "maximum"), [("nan", "0.1"), ("0.05", "1.1"), ("-0.1", "0.1")])
def test_freeze_rejects_thresholds_outside_the_fraction_range(tmp_path, minimum, maximum):
    manifest = tmp_path / "pilot.json"
    result = _pilot(
        "freeze", "--history", tmp_path / "missing.csv", "--history-availability", tmp_path / "missing-availability.csv",
        "--manifest", manifest, "--minimum-cost-improvement", minimum, "--maximum-unmet-unit-rate", maximum,
    )
    assert result.returncode == 2
    assert "must be between 0 and 1" in result.stderr
    assert not manifest.exists()


def test_evaluate_rejects_tampered_manifest_before_opening_holdout(tmp_path, frozen):
    manifest, *_ = frozen
    manifest.write_text(manifest.read_text() + "\n")
    result = _evaluate(frozen, tmp_path / "missing.csv", tmp_path / "missing-availability.csv")
    assert result.returncode == 1
    assert "fingerprint" in result.stderr


def test_evaluate_rejects_changed_history_before_opening_holdout(tmp_path, frozen):
    _, _, history, _ = frozen
    history.write_text(history.read_text().replace(",10", ",11", 1))
    result = _evaluate(frozen, tmp_path / "missing.csv", tmp_path / "missing-availability.csv")
    assert result.returncode == 1
    assert "History differs" in result.stderr


@pytest.mark.parametrize("statuses", [
    ["available", "unavailable", "available", "available"],
    ["available", "available", "available"],
])
def test_evaluate_rejects_unavailable_or_unverified_holdout_pairs(tmp_path, frozen, statuses):
    holdout, availability = _write_block(tmp_path, "holdout", WEEKS[24:], [12, 8, 11, 9], statuses)
    result = _evaluate(frozen, holdout, availability)
    assert result.returncode == 1
    assert "availability" in result.stderr.lower()
    assert not result.stdout
