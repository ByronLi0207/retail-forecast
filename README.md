# Retail Forecast: Weekly SKU forecasts and replenishment planning

<img src="docs/portfolio/cover.png" width="480" alt="Exponential-smoothing interval coverage was 90.0% overall, 89.7% for high-volume items, 91.0% for long-tail items, and 89.4% for intermittent items against a nominal target of 90%.">

<sub>Prediction interval coverage by demand segment in the public benchmark backtest.</sub>

Retail Forecast helps buying teams decide what to reorder and which orders to hold for review. It combines weekly SKU forecasts with current stock and dated inbound receipts, and it compares replenishment policies in a historical replay. On the public benchmark, the nominal 90% prediction intervals contained **90.0% of 3,840 held-out weekly sales observations**. [Forecast metrics](deliverables/forecast-metrics.csv#L6-L9)

## Installation

From the repository root with uv and Python 3.11 or 3.12, run `uv sync --locked`.

## Quick start

Run the bundled synthetic pilot, then open `build-pilot/index.html` in a browser to explore its dashboard.

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --output build-pilot \
  --planning-method buffered-mean --service-quantile 0.90
cat build-pilot/scenario_queue.csv
```

[Method](METHODOLOGY.md) · [Validation](#results-from-the-public-data-run) · [Limitations](#limitations) · [Citation](#citation)

To redraw the chart from the committed metrics, run `uv run docs/portfolio/make_cover.py`.

## Dashboard demo

Weekly SKU forecasts with measured uncertainty, purchase-order suggestions, and a replay of the cost and availability trade-off.

[Download the offline dashboard HTML](docs/index.html?raw=1) · [Executive summary](deliverables/executive-summary.pdf) · [Analyst runbook](deliverables/RUNBOOK.md) · [Acceptance checklist](deliverables/ACCEPTANCE.md)

![Buyer dashboard screenshot from the public data run, showing actual weekly sales, a forecast interval and an inventory-based order suggestion](docs/dashboard.png)

A buying team can look up a SKU, see its recent sales and next-week prediction interval, and enter on-hand and inbound units to test an order. Open the downloaded HTML in a browser to explore the demo offline. The analyst can run the same workflow on the public benchmark or a retailer's weekly sales file.

In the public demo, open SKU **21212**, then try **200 on hand** and **100 eligible inbound**. The indicative order becomes **1,631 units** and stays on hold as a what-if. Use **Reset** to return to the saved snapshot, then open SKU **37410** to see an activity hold and the item's last sale week.

### Reproduce the dated pilot

With [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.11 or 3.12, run this example from the repository root. It uses the included synthetic CSVs and runs offline once dependencies are installed. The historical scenario queue contains `PANTRY-LG,2024-12-30,361`. The live approval queue is empty.

```sh
uv run --locked retail-forecast run \
  --weekly-sales examples/weekly_sales.csv --output build-pilot \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 \
  --planning-method buffered-mean --service-quantile 0.90
cat build-pilot/scenario_queue.csv
uv run --locked pytest -q
uv run --locked retail-forecast serve --snapshot build-pilot/snapshot.json --port 8001
# In another terminal:
curl -fsS http://127.0.0.1:8001/v1/skus/PANTRY-LG
```

The receipt date is the operator's attestation that the ledger includes all open receipts at that review. To attest that there were none, use `--no-open-receipts` and the same date flag. In a live run, any positive receipt for a SKU missing from the sales ledger holds the whole approval queue until reconciled. The [runbook](deliverables/RUNBOOK.md) covers the checked export and a prospective pilot with dated balances and buyer thresholds.

## Results from the public data run

With the same quantile calibration, Forecast Q85 incurred **GBP 2,486 more** modeled cost than the buffered mean at Q85. Forecast Q85 is the configured demo setting.

| Replenishment replay | Simulated unmet sales units | SKU-weeks with a stockout | Holding cost | Total modeled cost |
| --- | ---: | ---: | ---: | ---: |
| Four-week mean, unbuffered | 27.8% | 21.8% | GBP 21,347 | GBP 192,471 |
| Four-week mean, buffered Q85 | 11.7% | 9.7% | GBP 49,668 | GBP 121,746 |
| Forecast Q85 (default) | 12.6% | 10.6% | GBP 46,627 | GBP 124,232 |
| Four-week mean, buffered Q90 | 8.2% | 6.6% | GBP 67,058 | GBP 117,317 |
| Forecast Q90 | 9.2% | 7.1% | GBP 61,977 | GBP 118,604 |

Relative to the unbuffered mean, it lowered modeled cost by **GBP 68,239 (35.5%)**, combining the forecast change and the safety buffer. At GBP 0.75 per simulated unmet sales unit, Forecast Q85 was the cheapest tested choice. At GBP 1.50, buffered Q90 was cheapest. Both scenarios charge GBP 0.08 per ending unit-week. The forecast's Q85 target covered **83.2%** of 3,600 settled two-week sales totals. Actual replay service depends on arrivals and available stock. See the [policy table](deliverables/policy-frontier.csv) and [calibration and cost sensitivity audit](deliverables/run-audit.json).

The demo showcases Forecast Q85 so buyers can follow the selected forecasting model from weekly uncertainty through the calibrated purchase quantity. For a trial, price holding and shortages at the buyer's rates and set an acceptable unmet-sales rate. On development weeks, choose the lowest-cost buffered option that meets that rate, breaking ties by lower unmet sales. Freeze the candidate, the same-quantile forecast comparator and the current buying policy before evaluating unseen weeks. At the public replay rates, an illustrative 10% cap selects Buffered Q90 at 8.2% simulated unmet sales.

![Policy comparison from the public data run, showing matched Q85 options and shortage cost sensitivity](docs/policy-frontier.png)

The default run evaluates **240 of 4,675 cleaned SKUs** over **16 weekly origins**, from the week starting August 15 through the week starting November 28, 2011. Exponential smoothing won the earlier calibration-period candidate comparison. It scored **55.7% WAPE** versus **57.8%** for the trailing four-week mean, with **0.83 MASE**. The nominal 90% intervals covered **90.0%** of the 3,840 forecasts with valid bounds. Actuals exceeded the upper bound **7.7%** of the time and fell below the lower bound **2.2%** of the time. WAPE is total absolute forecast error divided by total observed units. The [generated metrics](deliverables/forecast-metrics.csv) cover all four methods and demand segments.

| Held-out segment | Observed units | Valid intervals | WAPE | MASE | Coverage | Above upper | Mean width |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| High volume | 380,414 | 1,280 | 53.5% | 0.69 | 89.7% | 8.8% | 636 units |
| Long tail | 22,240 | 1,280 | 87.2% | 0.75 | 91.0% | 7.7% | 52 units |
| Intermittent | 8,266 | 1,280 | 71.6% | 1.04 | 89.4% | 6.8% | 10 units |

High-volume items account for **92.6%** of the 410,920 units in aggregate WAPE. On the same 1,280 intermittent SKU-weeks, exponential smoothing scored **71.6% WAPE and 1.044 MASE** versus **71.7% WAPE and 1.034 MASE** for the four-week mean.

The WAPE edge varied across two earlier 16-week blocks added after inspecting the main run. Gradient boosting scored **72.6% versus 71.5%** for the four-week mean, and its Q85 replay cost **GBP 4,934 more** than the matched buffered mean. In the next block, exponential smoothing scored **62.3% versus 64.2%**, and its Q85 replay cost **GBP 893 less**. Each block refits its own training-only cohort and pairs the same SKU-weeks. The second block is the main run's calibration period. The pooled development ranking compares 12 calibrated policies. Across the two blocks, buffered Q85 had the lowest pooled modeled cost, **GBP 216,425.44** with **12.12%** of units unmet, compared with **GBP 220,466.22** and **13.29%** for the configured forecast Q85. The audit records buffered Q85 as a candidate for a later unseen block, with the operational default configured separately. See the [paired calendar-block results](deliverables/calendar-block-validation.json).

A purchase plan shows dated receipts, projected shortages before arrivals, last sale week, indicative quantity and holds. Historical runs write eligible test quantities to `scenario_queue.csv`. Live approvals require verified availability for the last four completed weeks. The offline view is advisory. For buyer review, use the checked `export-approval` command from the active build and use the recorded generation ID to identify current rows.

Both policies update from the same recorded weekly sales even after a simulated stockout. This replay cannot estimate how an actual stockout would change the sales used for future forecasts. The bundled prospective exercise uses synthetic data.

## Run it

Use [uv](https://docs.astral.sh/uv/getting-started/installation/) with Python 3.11 or 3.12 on macOS or Linux. The project defaults to 3.12 and uses its own environment. Run from the repository root.

```sh
uv run --locked retail-forecast run
```

This command installs the locked environment if needed, fetches the 43.5 MiB public archive, and creates `build/index.html`, the PDF, the Parquet audit tables, and the forecast and order CSVs. Subsequent runs reuse the verified `.cache/data/` archive. The [analyst runbook](deliverables/RUNBOOK.md) documents the output files, input CSVs, cost settings, Docker commands, and scenario checks.

### Serve the public benchmark

```sh
uv run --locked retail-forecast serve --snapshot build/snapshot.json
# In another terminal:
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS 'http://127.0.0.1:8000/v1/skus/21212?on_hand=200&on_order=100'
```

The override supplies both inventory counts at the forecast review date and recalculates the indicative order. The response labels overrides as scenario inventory, preserves saved stock provenance and holds the trial quantity. Use receipts due strictly after the displayed review date and before the displayed exclusive cutoff. Visit `http://127.0.0.1:8000/docs` for the OpenAPI interface. To serve the static demo, point GitHub Pages at the `docs/` folder or open its `index.html` locally. The API, batch run and dashboard use CPU and require no account or API key.

## Data and license

Chen, D. (2012). *Online Retail II* [Dataset]. UCI Machine Learning Repository. [DOI and official dataset page](https://doi.org/10.24432/C5CG6D). UCI releases it under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), which permits redistribution and adaptation with attribution. Published demo artifacts adapt the data by filtering transactions, aggregating SKU-weeks, and modeling and replaying the resulting sales. The workbook is downloaded separately, and the pipeline reads only the columns needed for sales and product labels. The code and documentation are [MIT-licensed](LICENSE).

The cleaner checks the sheet overlap, removes one identical copy of the overlapping transactions, excludes returns, cancellations, administrative codes and implausible prices, and keeps full Monday-Sunday periods. Cohort membership and sales segments come from the earlier training window. The [methodology](METHODOLOGY.md) gives exact rules, forecast timing, metric denominators, calibration and replay equations.

## Limitations

- Invoice sales describe completed purchases. The dataset supplies neither verified inventory availability nor lost demand. Zero-sales runs are flagged, and a separately supplied verified availability CSV screens affected items from the modeled cohort. Older items with enough recorded history define the benchmark.
- The backtest and recommendations are historical. Static demo inventory is assumed. Real ordering also needs current inventory, supplier timings, pack sizes, and purchasing constraints.
- Rolling out-of-sample residuals are pooled by demand segment. Serial and cross-SKU dependence can affect coverage. The reported figures are empirical, and the aggregate rate can obscure tail misses and width differences across segments.
- Modeled savings depend on scenario assumptions, including illustrative cost rates, fixed lead time, lost sales, and treatment of ending inventory. The model omits procurement costs, capacity constraints and order fees. Real accounting savings require validation with the retailer's own inputs.

## Citation

Cite **ByronLi0207 (2026), Retail Forecast, version 0.1.0** using [CITATION.cff](CITATION.cff). The release repository slug is `ByronLi0207/retail-forecast`. When using the demo data or results, also cite and attribute Chen (2012) as above.

## Development note

This project was developed with AI coding assistants under the author's direction; the author reviewed the code, tests and documentation.
