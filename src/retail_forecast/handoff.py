"""Write a buyer table with batch details alongside CSV or above Markdown."""

import csv
from hashlib import sha256
from html import escape
from os import fsencode
from pathlib import Path
from shutil import copy2
from tempfile import TemporaryDirectory, gettempdir

from filelock import FileLock


def handoff_format(output: Path) -> str:
    suffix = output.suffix.lower()
    if suffix == ".csv":
        return "csv"
    if suffix == ".md":
        return "markdown"
    raise ValueError(f"{output}: Use a .csv or .md output file.")


def batch_note_path(output: Path) -> Path:
    return output.with_suffix(".batch.txt")


def _markdown_cell(value) -> str:
    if value is None:
        return ""
    return escape(" ".join(str(value).splitlines())).replace("|", "&#124;")


def write_handoff(stream, format_name, metadata, headers, rows) -> None:
    if format_name == "csv":
        writer = csv.writer(stream, lineterminator="\n")
        for label, value in metadata:
            # A file name may start with a spreadsheet formula character.
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value
            writer.writerow((label, value))
        if metadata:
            stream.write("\n")
        writer.writerow(headers)
        writer.writerows(rows)
        return

    for label, value in metadata:
        stream.write(f"- **{label}** {_markdown_cell(value)}\n")
    stream.write("\n")
    for row in (headers, ("---",) * len(headers), *rows):
        stream.write("| " + " | ".join(_markdown_cell(value) for value in row) + " |\n")


def replace_handoff_and_note(staged, output, staged_note, note) -> None:
    # Leave the previous CSV in place if the note cannot be replaced.
    previous_note = staged_note.with_name("previous-batch.txt")
    if note.is_symlink() or note.exists():
        copy2(note, previous_note, follow_symlinks=False)
    staged_note.replace(note)
    try:
        staged.replace(output)
    except OSError:
        if previous_note.is_symlink() or previous_note.exists():
            previous_note.replace(note)
        else:
            note.unlink()
        raise


def write_handoff_file(output: Path, metadata, headers, rows, *, input_paths=(), batch_note=True) -> None:
    format_name = handoff_format(output)
    note = batch_note_path(output) if format_name == "csv" and batch_note else None
    destinations = (output, note) if note is not None else (output,)
    inputs = {path.resolve() for path in input_paths}
    resolved = tuple(path.resolve() for path in destinations)
    if len(set(resolved)) != len(resolved):
        raise ValueError(f"{output}: Choose separate paths for the CSV and batch note.")
    for path, destination in zip(destinations, resolved):
        if destination in inputs or ".runs" in destination.parent.parts:
            raise ValueError(f"{path}: Choose an output outside the batch generation and input files.")

    with TemporaryDirectory(prefix=".handoff-", dir=output.parent) as stage:
        staged = Path(stage) / "table"
        encoding = "utf-8-sig" if format_name == "csv" else "utf-8"
        with staged.open("w", encoding=encoding, newline="") as stream:
            write_handoff(stream, format_name, metadata if format_name == "markdown" else (), headers, rows)
        if note is None:
            staged.replace(output)
            return

        staged_note = Path(stage) / "batch.txt"
        with staged_note.open("w", encoding="utf-8", newline="\n") as stream:
            for label, value in metadata:
                stream.write(f"{label}: {value}\n")
        # Keep lock files outside exports watched by spreadsheet import jobs.
        lock_key = sha256(fsencode(str(note.parent.resolve() / note.name).casefold())).hexdigest()
        lock = Path(gettempdir()) / f"retail-forecast-handoff-{lock_key}.lock"
        with FileLock(lock, timeout=240):
            replace_handoff_and_note(staged, output, staged_note, note)
