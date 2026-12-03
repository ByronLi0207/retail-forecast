import runpy
import json
from pathlib import Path
import subprocess
import sys

import pytest
from reportlab.pdfgen.canvas import Canvas


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
RELEASE = SCRIPTS.parent


def test_artifact_comparison_tolerates_roundoff_and_rejects_different_counts():
    compare = runpy.run_path(str(SCRIPTS / "check_outputs.py"))["compare_payloads"]
    compare({"wape": 0.55668209231, "sku_count": 10000000}, {"wape": 0.5566820923, "sku_count": 10000000})
    with pytest.raises(AssertionError, match="sku_count"):
        compare({"sku_count": 10000000}, {"sku_count": 10000001})
    with pytest.raises(AssertionError, match="model"):
        compare({"model": "seasonal_naive"}, {"model": "exponential_smoothing"})


def test_pdf_comparison_ignores_document_metadata_and_detects_changed_figures(tmp_path):
    release_checks = runpy.run_path(str(SCRIPTS / "check_outputs.py"))

    def make_pdf(name, units, author):
        path = tmp_path / name
        canvas = Canvas(str(path))
        canvas.setAuthor(author)
        canvas.drawString(40, 750, f"Ending stock: {units} units")
        canvas.save()
        return path

    expected = make_pdf("expected.pdf", 123, "Original author")
    same_text = make_pdf("same-text.pdf", 123, "Other metadata")
    changed = make_pdf("changed.pdf", 124, "Other metadata")
    assert expected.read_bytes() != same_text.read_bytes()
    payload = release_checks["pdf_payload"]
    compare = release_checks["compare_payloads"]
    compare(payload(same_text), payload(expected), "executive-summary.pdf")
    with pytest.raises(AssertionError, match=r"executive-summary\.pdf\[0\]"):
        compare(payload(changed), payload(expected), "executive-summary.pdf")


def test_readme_comparison_rejects_stale_headline_wape():
    checks = runpy.run_path(str(SCRIPTS / "check_outputs.py"))
    data = checks["dashboard_data"]((RELEASE / "docs/index.html").read_text(encoding="utf-8"))
    calendar = json.loads((RELEASE / "deliverables/calendar-block-validation.json").read_text(encoding="utf-8"))
    readme = (RELEASE / "README.md").read_text(encoding="utf-8")
    compare = checks["check_readme_headlines"]
    compare(readme, data, calendar)
    selected = next(row for row in data["metrics"] if row["segment"] == "all" and row["model"] == data["summary"]["model"])
    stale = readme.replace(f"**{selected['wape']:.1%} WAPE**", "**0.0% WAPE**", 1)
    assert stale != readme
    with pytest.raises(AssertionError, match="selected WAPE"):
        compare(stale, data, calendar)


@pytest.mark.parametrize("run_mode", ["historical", "live"])
def test_approval_check_matches_only_positive_rows_to_the_correct_queue(run_mode):
    approval_rows = runpy.run_path(str(SCRIPTS / "check_outputs.py"))["approval_rows"]
    historical = run_mode == "historical"
    snapshot = {
        "summary": {
            "run_mode": run_mode, "forecast_week": "2024-12-30", "service_quantile": 0.85,
            "minimum_protection_origins": 6, "availability_window_weeks": 4,
            "approval_expires_at": None if historical else "2025-01-06T00:00:00Z",
            "run_id": None if historical else "a" * 32, "unreconciled_receipt_count": 0,
        },
        "skus": [
            {
                "sku": "A", "inventory_source": "provided", "inventory_as_of": "2024-12-30",
                "receipt_source": "provided", "review_required": False, "protection_calibration_n": 10,
                "receipt_attested_as_of": "2024-12-30", "verified_available_weeks": 0 if historical else 4,
                "activity_disposition": None,
                "protection_calibration_weeks": 8, "hold_reasons": [], "order_quantity": 7,
                "order_status": "scenario_ready" if historical else "ready_for_approval",
                "order_ready_quantity": None if historical else 7, "scenario_quantity": 7 if historical else None,
            },
        ],
    }
    positive = snapshot["skus"][0]
    snapshot["skus"].append({
        **positive, "sku": "B", "order_quantity": 0, "order_status": "no_order", "order_ready_quantity": None,
        "scenario_quantity": None,
    })
    ready, scenarios = approval_rows(snapshot)
    record = {"sku": "A", "review_week": "2024-12-30"}
    assert ready == ([] if historical else [{
        **record, "order_ready_quantity": 7, "approval_expires_at": "2025-01-06T00:00:00Z", "run_id": "a" * 32,
    }])
    assert scenarios == ([{**record, "scenario_quantity": 7}] if historical else [])
    positive["order_quantity"] = 0
    with pytest.raises(AssertionError):
        approval_rows(snapshot)


def test_workstation_paths_and_credentials_in_other_reachable_branch_are_redacted(tmp_path):
    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=Example", "-c", "user.email=noreply" + "@example.com", *args],
            cwd=tmp_path, check=True, capture_output=True,
        )

    git("init", "-b", "main")
    git("commit", "--allow-empty", "-m", "Initial snapshot")
    git("switch", "-c", "retained-branch")
    fake_credential = "gh" + "p_" + "1234567890abcd" * 3
    generic_credential = "API_" + "KEY='" + "AB123" * 6 + "'"
    workstation_path = "/" + "home/analyst/files"
    windows_path = "C:" + "\\Users\\analyst\\Desktop"
    (tmp_path / "old.txt").write_text(
        f"{fake_credential}\n{generic_credential}\n{workstation_path}\n{windows_path}\n", encoding="utf-8",
    )
    git("add", "old.txt")
    git("commit", "-m", "Prior snapshot")
    git("switch", "main")
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "release_audit.py")], cwd=tmp_path, capture_output=True, text=True,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert "local paths: 2" in output and "credential patterns: 2" in output
    assert "history blob" in result.stderr
    assert all(value not in output for value in (fake_credential, generic_credential, workstation_path, windows_path))


def test_audit_scans_generated_artifact_behind_current_pointer(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".gitignore").write_text("build/\n")
    audit_module = runpy.run_path(str(SCRIPTS / "release_audit.py"))
    output = tmp_path / "build"
    generation = output / ".runs" / "example"
    generation.mkdir(parents=True)
    (generation / "snapshot.json").write_text('{"review": "confidential marker"}')
    (output / "current").symlink_to(generation.relative_to(output), target_is_directory=True)
    (output / "snapshot.json").symlink_to("current/snapshot.json")
    _, totals = audit_module["audit"](audit_module["worktree_records"](output), ["confidential marker"])
    assert totals["private terms"] == 1


def test_audit_decodes_escaped_dashboard_data_before_scanning(capsys):
    audit = runpy.run_path(str(SCRIPTS / "release_audit.py"))["audit"]
    private_term = "confidential marker"
    escaped = "".join(f"\\u{ord(character):04x}" for character in chr(0x4E00) + private_term)
    script = '<script ' + 'id="run-data" type="application/json">'
    html = f'<!doctype html><html>{script}{{"item":"{escaped}"}}</script></html>'
    assert html.isascii() and private_term not in html
    _, totals = audit([("history blob placeholder", "", html.encode("ascii"))], [private_term])
    assert totals["CJK characters"] == 1 and totals["private terms"] == 1
    assert private_term not in capsys.readouterr().err


def test_system_font_directory_is_not_a_workstation_path():
    audit = runpy.run_path(str(SCRIPTS / "release_audit.py"))["audit"]
    font_dirs = ["C:" + "/Windows/Fonts", "C:" + "\\Windows\\Fonts\\arial.ttf"]
    workstation = "C:" + "\\Users\\analyst\\Desktop"
    _, totals = audit([("font list", "", "\n".join(font_dirs).encode("utf-8"))], [])
    assert totals["local paths"] == 0
    _, totals = audit([("mixed list", "", "\n".join([*font_dirs, workstation]).encode("utf-8"))], [])
    assert totals["local paths"] == 1
