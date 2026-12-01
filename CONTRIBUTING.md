# Contributing

Use Python 3.11 or 3.12 and install the pinned environment with `uv sync --locked`.
Run `uv run --locked pytest` and `uv run --locked python scripts/release_audit.py`
before proposing a change. The test suite uses local fixtures.

For changes to data, models, or the buyer interface, run
`uv run --locked retail-forecast run` and
`uv run --locked python scripts/check_outputs.py build`.
Update the dashboard, handover and README figures from the same default run if
any published numbers change. Record the intended compatibility and evidence in
`CHANGELOG.md`. Keep model features and selection data strictly chronological and
add a regression case when fixing a timing error.

The MIT license covers the code and prose. Derived public data artifacts retain
the dataset attribution in [README.md](README.md). Keep raw invoices, private
inventory files, and account credentials out of repository history.
