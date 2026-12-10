"""Publish a complete batch by atomically replacing one relative directory link."""

import os
from pathlib import Path
import stat
from uuid import uuid4

REPORT_FILENAME = "executive-summary.pdf"
LEAD_TIME_PLAN_CSV = "lead_time_plan.csv"
LEAD_TIME_PLAN_MARKDOWN = "lead_time_plan.md"
ARTIFACTS = (
    "backtest.parquet",
    "cohort_exclusions.csv",
    "forecasts.csv",
    "index.html",
    "metrics.csv",
    "order_ready.csv",
    "policy_frontier.csv",
    "purchase_plan.csv",
    "run_audit.json",
    "scenario_queue.csv",
    "snapshot.json",
    "stock_exclusions.csv",
    "weekly_sales.parquet",
)


def _replace_link(link: Path, target: Path, *, directory: bool = False) -> None:
    temporary = link.parent / f".link-{uuid4().hex}"
    try:
        temporary.symlink_to(target, target_is_directory=directory)
        os.replace(temporary, link)
    finally:
        temporary.unlink(missing_ok=True)


def publish_run(stage: Path, output: Path, *, run_id: str | None = None) -> Path:
    """Keep the old generation visible until all paths can resolve to the new one.

    The caller holds the output lock. Readers can resolve current once to pin
    all their reads to one run. The plain output paths alias the same pointer.
    """
    missing = [name for name in ARTIFACTS if not (stage / name).is_file()]
    if missing:
        raise ValueError(f"Missing batch artifacts: {', '.join(missing)}.")
    runs = output / ".runs"
    runs.mkdir(exist_ok=True)
    current = output / "current"
    paths = [output / name for name in ARTIFACTS]
    for name in (REPORT_FILENAME, LEAD_TIME_PLAN_CSV, LEAD_TIME_PLAN_MARKDOWN):
        optional = output / name
        if (stage / name).is_file() or optional.is_symlink() or optional.exists():
            # Keep a previously installed alias on the same atomic pointer.
            paths.append(optional)
    for path in paths:
        target = Path("current") / path.name
        if path.is_symlink() and path.readlink() != target:
            raise ValueError(f"Existing artifact link points elsewhere: {path.name}.")
        if not path.is_symlink() and path.exists() and not path.is_file():
            raise ValueError(f"Existing artifact path is not a file: {path.name}.")
    if current.exists() or current.is_symlink():
        if not current.is_symlink() or current.resolve().parent != runs.resolve() or not current.is_dir():
            raise ValueError("Output current pointer must resolve to an existing run inside .runs.")
    else:
        # Retain existing files from releases that predate the shared pointer.
        legacy_files = [path for path in paths if path.is_file() and not path.is_symlink()]
        if legacy_files:
            legacy = runs / f"legacy-{uuid4().hex}"
            legacy.mkdir()
            for path in legacy_files:
                os.link(path, legacy / path.name)
            _replace_link(current, legacy.relative_to(output), directory=True)

    for path in paths:
        target = Path("current") / path.name
        if path.is_symlink():
            continue
        if path.exists() and not path.samefile(output / target):
            raise ValueError(f"Existing artifact differs from the active run: {path.name}.")
        _replace_link(path, target)

    run = runs / f"run-{run_id or uuid4().hex}"
    stage.chmod(stat.S_IMODE(runs.stat().st_mode))
    os.replace(stage, run)
    _replace_link(current, run.relative_to(output), directory=True)
    return run
