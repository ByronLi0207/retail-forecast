import runpy
from pathlib import Path
import subprocess
import sys

import pytest
from reportlab.pdfgen.canvas import Canvas


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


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
