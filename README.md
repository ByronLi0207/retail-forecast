# Retail Forecast

Weekly SKU forecasts with measured uncertainty, purchase-order suggestions, and a replay of the cost and availability trade-off.

[Download the offline dashboard HTML](docs/index.html?raw=1) · [Executive summary](deliverables/executive-summary.pdf) · [Analyst runbook](deliverables/RUNBOOK.md) · [Acceptance checklist](deliverables/ACCEPTANCE.md)

![Buyer dashboard screenshot from the public data run, showing actual weekly sales, a forecast interval and an inventory-based order suggestion](docs/dashboard.png)

A buying team can look up a SKU, see its recent sales and next-week prediction interval, and enter on-hand and inbound units to test an order. Open the downloaded HTML in a browser to explore the demo offline. The analyst can run the same workflow on the public benchmark or a retailer's weekly sales file.

## Results from the public data run

The default run evaluates **240 SKUs** over **16 weekly origins**, from the week starting August 15 through the week starting November 28, 2011. Exponential smoothing won the earlier calibration-period model comparison. It scored **55.7% WAPE** versus **57.8%** for the trailing four-week mean, with **0.83 MASE** and **90.0% empirical coverage** across 3,840 held-out forecasts. The weekly intervals missed above the upper bound **7.7%** of the time and below the lower bound **2.2%**. See [the generated metrics](deliverables/forecast-metrics.csv) for all four methods and demand segments.

| Held-out segment | SKU-weeks | WAPE | MASE | 90% interval coverage |
| --- | ---: | ---: | ---: | ---: |
| High volume | 1,280 | 53.5% | 0.69 | 89.7% |
| Long tail | 1,280 | 87.2% | 0.75 | 91.0% |
| Intermittent | 1,280 | 71.6% | 1.04 | 89.4% |

| Replenishment replay | Unmet units | SKU-weeks with a stockout | Holding cost | Total modeled cost |
| --- | ---: | ---: | ---: | ---: |
| Four-week mean, unbuffered | 27.8% | 21.8% | GBP 21,347 | GBP 192,471 |
| Four-week mean, buffered Q85 | 11.7% | 9.7% | GBP 49,668 | GBP 121,746 |
| Forecast Q85 (default) | 12.6% | 10.6% | GBP 46,627 | GBP 124,232 |
| Four-week mean, buffered Q90 | 8.2% | 6.6% | GBP 67,058 | GBP 117,317 |
| Forecast Q90 | 9.2% | 7.1% | GBP 61,977 | GBP 118,604 |

With the same quantile calibration, Forecast Q85 incurred **GBP 2,486 more** modeled cost than the buffered mean at Q85. Relative to the unbuffered mean, it lowered modeled cost by **GBP 68,239 (35.5%)**, combining the forecast change and the safety buffer. Buffered Q90 achieved the lowest cost on this tested grid under GBP 0.08 per ending unit-week and GBP 1.50 per unmet unit. The forecast's Q85 target covered **83.2%** of 3,600 settled two-week sales totals. Actual replay service depends on arrivals and available stock. See the [policy table](deliverables/policy-frontier.csv) and [calibration and cost sensitivity audit](deliverables/run-audit.json).

## Run it

Use [uv](https://docs.astral.sh/uv/getting-started/installation/) with Python 3.11 or 3.12 on macOS or Linux. The project defaults to 3.12 and uses its own environment. Run from the repository root.

```sh
uv run --locked retail-forecast run
```

This command installs the locked environment if needed, fetches the 43.5 MiB public archive, and creates `build/index.html`, the PDF, the Parquet audit tables, and the forecast and order CSVs. Subsequent runs reuse the verified `.cache/data/` archive. The [analyst runbook](deliverables/RUNBOOK.md) documents the output files, input CSVs, cost settings, Docker commands, and scenario checks.

For a private pilot, pass a weekly sales CSV. This synthetic example exercises the same pipeline and needs no public dataset download.

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv --output build-pilot
uv run --locked pytest
```

Start the read-only API from the same generated snapshot.

```sh
uv run --locked retail-forecast serve
# In another terminal:
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS 'http://127.0.0.1:8000/v1/skus/21212?on_hand=200&on_order=100'
```

The override supplies both inventory counts and recalculates the order without editing the snapshot. Visit `http://127.0.0.1:8000/docs` for the OpenAPI interface. To serve the static demo, point GitHub Pages at the `docs/` folder or open its `index.html` locally. The API, batch run and dashboard use CPU and require no account or API key.

## Data and license

Chen, D. (2012). *Online Retail II* [Dataset]. UCI Machine Learning Repository. [DOI and official dataset page](https://doi.org/10.24432/C5CG6D). UCI releases it under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), which permits redistribution and adaptation with attribution. Published demo artifacts adapt the data by filtering transactions, aggregating SKU-weeks, and modeling and replaying the resulting sales. The workbook is downloaded separately, and the pipeline reads only the columns needed for sales and product labels. The code and documentation are [MIT-licensed](LICENSE).

The cleaner checks the sheet overlap, removes one identical copy of the overlapping transactions, excludes returns, cancellations, administrative codes and implausible prices, and keeps full Monday-Sunday periods. Cohort membership and sales segments come from the earlier training window. The [methodology](METHODOLOGY.md) gives exact rules, forecast timing, metric denominators, calibration and replay equations.

## Limitations

- Invoice sales describe completed purchases. The dataset supplies neither verified inventory availability nor lost demand. Zero-sales runs are flagged, and a separately supplied verified availability CSV screens affected items from the modeled cohort. Older items with enough recorded history define the benchmark.
- The backtest and recommendations are historical. Static demo inventory is assumed. Real ordering also needs current inventory, supplier timings, pack sizes, and purchasing constraints.
- Rolling out-of-sample residuals are pooled by demand segment. Serial and cross-SKU dependence can affect coverage. The reported figures are empirical, and the aggregate rate can obscure tail misses and width differences across segments.
- Modeled savings depend on scenario assumptions, including illustrative cost rates, fixed lead time, lost sales, and treatment of ending inventory. The model omits procurement costs, capacity constraints and order fees. Real accounting savings require validation with the retailer's own inputs.

## Citation

Cite **{{AUTHOR}} (2026), Retail Forecast, version 0.1.0** using [CITATION.cff](CITATION.cff). The release repository slug is `{{GITHUB_USER}}/retail-forecast`. When using the demo data or results, also cite and attribute Chen (2012) as above.

## Development note

This project was developed with AI coding assistants under the author's direction; the author reviewed the code, tests and documentation.
