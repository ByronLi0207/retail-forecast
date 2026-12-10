import os

import pytest

from retail_forecast.publish import ARTIFACTS, publish_run


def _stage(directory, value):
    directory.mkdir()
    for filename in ARTIFACTS:
        (directory / filename).write_text(value)
    return directory


def test_interrupted_publication_preserves_one_visible_generation(tmp_path, monkeypatch):
    output = tmp_path / "outputs"
    first = _stage(output, "legacy")  # Existing regular files from the prior release.
    stage = _stage(tmp_path / "staging", "next")
    replace = os.replace

    def interrupt_switch(src, dest):
        if dest == output / "current" and (output / "current").is_symlink():
            raise OSError("Interrupted just before promotion")
        replace(src, dest)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt_switch)
        with pytest.raises(OSError, match="Interrupted"):
            publish_run(stage, output)
    old_run = (output / "current").resolve(strict=True)
    assert all((first / name).read_text() == "legacy" for name in ARTIFACTS)
    publish_run(_stage(tmp_path / "retry", "next"), output)
    assert all((output / name).read_text() == "next" for name in ARTIFACTS)
    assert all((old_run / name).read_text() == "legacy" for name in ARTIFACTS)


def test_publish_rejects_incomplete_stage_before_switch(tmp_path):
    output = tmp_path / "outputs"
    output.mkdir()
    publish_run(_stage(tmp_path / "complete", "one"), output)
    stage = _stage(tmp_path / "incomplete", "two")
    (stage / "snapshot.json").unlink()
    with pytest.raises(ValueError, match="Missing"):
        publish_run(stage, output)
    assert (output / "snapshot.json").read_text() == "one"


def test_optional_report_follows_the_active_generation(tmp_path):
    output = tmp_path / "outputs"
    output.mkdir()
    name = "executive-summary.pdf"
    publish_run(_stage(tmp_path / "default", "one"), output)
    assert not (output / name).exists()

    with_report = _stage(tmp_path / "report", "two")
    (with_report / name).write_text("report for run two")
    report_run = publish_run(with_report, output)
    assert (output / name).read_text() == "report for run two"
    assert (output / name).resolve() == report_run / name

    publish_run(_stage(tmp_path / "new", "three"), output)
    assert (output / "snapshot.json").read_text() == "three"
    assert not (output / name).exists()
    assert (report_run / name).read_text() == "report for run two"
