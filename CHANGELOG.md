# Changelog

## Unreleased

- Added an offline retailer CSV pilot, a synthetic example, and strict field-count and calendar validation.
- Added a trailing-four-week forecast benchmark and a matched safety-buffer replay across the six quantiles.
- Added sensitivity checks for shortage costs, terminal on-hand charges, and opening stock.
- Published complete output generations through one atomic pointer while preserving existing dashboard and API paths.
- Added buyer stock what-if inputs, surfaced the Q85 and Q90 trade-offs, and refreshed the public artifacts.
- Added release drift checks, Chromium smoke coverage, and a privacy scan of reachable Git objects.

## 0.1.0

- Added a checksum-pinned, resumable UCI data pipeline, overlap accounting and a weekly Parquet panel.
- Added three chronological forecast benchmarks, 90% weekly intervals, and calibration diagnostics for cumulative-demand quantiles.
- Added a matched replenishment replay with a four-week baseline and a six-quantile cost and availability comparison.
- Shipped the static buyer dashboard, a FastAPI snapshot service, a Docker image recipe, and an analyst handover with an executive PDF.
- Added offline tests, a real-data output check, an automated release scan and a Linux GitHub Actions workflow.
