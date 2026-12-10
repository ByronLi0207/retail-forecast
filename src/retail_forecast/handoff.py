"""Write a buyer table and its batch details to one file."""

import csv
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory


def handoff_format(output: Path) -> str:
    suffix = output.suffix.lower()
    if suffix == ".csv":
        return "csv"
    if suffix == ".md":
        return "markdown"
    raise ValueError(f"{output}: Use a .csv or .md output file.")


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


def write_handoff_file(output: Path, metadata, headers, rows) -> None:
    format_name = handoff_format(output)
    encoding = "utf-8-sig" if format_name == "csv" else "utf-8"
    with TemporaryDirectory(prefix=".handoff-", dir=output.parent) as stage:
        staged = Path(stage) / output.name
        with staged.open("w", encoding=encoding, newline="") as stream:
            write_handoff(stream, format_name, metadata, headers, rows)
        staged.replace(output)
