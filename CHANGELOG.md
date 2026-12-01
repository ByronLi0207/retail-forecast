# Changelog

## Unreleased

### Review round 6

- Held live approvals on positive receipts for unknown SKU codes and exported their units for reconciliation.
- Kept dated receipts in purchase plans, surfaced shortages before arrivals, and recorded dated buyer activity decisions.
- Identified live generations and added a checked CSV export that replaces an existing file only after validation.
- Froze dated opening balances, receipt arrivals and an independent incumbent in prospective comparisons, with paired weekly differences and runnable fixtures.
- Labeled offline order readiness advisory and clarified pilot selection and test-window requirements.

### Review round 5

- Attested receipt completeness at the review date, required recent SKU availability and explicit buyer policy settings for live approval, and rejected replay windows shorter than the protection horizon.
- Used one business timezone to publish UTC approval boundaries, expiring open dashboards and rejecting expired CSV exports.
- Added frozen cost and unmet-sales thresholds and a runnable synthetic prospective example.
- Led buyer views with the configured matched comparison, reported observed sales denominators and paired intermittent scores, and moved the dated pilot ahead of the benchmark.

### Review round 4

- Shared approval eligibility between batch and API, required verified receipts, and added distinct no-order and historical scenario states.
- Gated live approval export on the current review week and labeled overrides as scenario stock with saved provenance.
- Added a reproducible frozen-cohort comparison on separate, verified later sales weeks.
- Led the buyer views with matched Q85 results, clarified the simulated-sales measure, and added a dated quick start and policy-frontier image.

### Review round 3

- Separated indicative quantities from the buyer approval queue and held assumed stock, activity flags, thin calibration, and what-if overrides.
- Published exact review and receipt cutoff dates and aligned aggregate inbound limits across the batch, API, and dashboard.
- Validated availability uploads against the sales panel, exported unmatched stock records, and fingerprinted all pilot CSV inputs.
- Showed the configured planning model's interval reliability and compared development policy costs and service across two historical blocks.
- Added CI checks for the calendar comparison and README headline figures, plus decoded dashboard JSON privacy checks.

### Review round 2

- Added dated inventory and receipt-week inputs, protection-window filtering, and activity review flags across purchase plans, the API, and the dashboard.
- Added a configurable buffered-mean purchase plan and a matching calibration benchmark, plus two earlier retrospective calendar checks.
- Exported cohort exclusions and rejected invalid calendar, policy, and cost settings before downloading the dataset.
- Highlighted the configured plan, cheapest tested alternative, and Forecast Q90 in buyer views. Added interval widths, valid-bound counts, and upper-tail misses.
- Limited the Docker context to build inputs and added writable bind-mount, regenerated dashboard, audit JSON, and PDF checks.

### Review round 1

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
