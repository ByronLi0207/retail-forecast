# Retail Forecast

Weekly SKU forecasts with measured uncertainty, purchase-order suggestions, and a replay of the cost and availability trade-off.

[Open the static buyer dashboard](docs/index.html) · [Executive summary](deliverables/executive-summary.pdf) · [Analyst runbook](deliverables/RUNBOOK.md) · [Acceptance checklist](deliverables/ACCEPTANCE.md)

![Buyer dashboard screenshot from the public data run, showing actual weekly sales, a forecast interval and an inventory-based order suggestion](docs/dashboard.png)

A buying team can look up an item, see its recent sales and next-week prediction interval, and calculate a proposed order from on-hand and inbound stock. The analyst can trace those outputs to weekly data, chronological forecasts and a matched comparison with a four-week sales baseline. The dashboard is a single HTML file with embedded data and runs offline.

## Results from the public data run

The default run evaluates **240 SKUs** over **16 weekly origins**, from the week starting August 15 through the week starting November 28, 2011. Exponential smoothing won the earlier calibration-period model comparison and scored **55.7% WAPE**, **0.83 MASE** and **90.0% empirical coverage** for its nominal 90% weekly interval across 3,840 held-out forecasts. See [the generated metrics](deliverables/forecast-metrics.csv) for all three models and demand segments.

| Held-out segment | SKU-weeks | WAPE | MASE | 90% interval coverage |
| --- | ---: | ---: | ---: | ---: |
| High volume | 1,280 | 53.5% | 0.69 | 89.7% |
| Long tail | 1,280 | 87.2% | 0.75 | 91.0% |
| Intermittent | 1,280 | 71.6% | 1.04 | 89.4% |

| Replenishment replay | Unmet units | SKU-weeks with a stockout | Holding cost | Total modeled cost |
| --- | ---: | ---: | ---: | ---: |
| Prior four weeks of sales | 27.8% | 21.8% | GBP 21,347 | GBP 192,471 |
| Forecast Q85 (default) | 12.6% | 10.6% | GBP 46,627 | GBP 124,232 |

The Q85 policy lowered modeled cost by **GBP 68,239 (35.5%)** and the share of unmet units by **15.2 percentage points**, with **GBP 25,280** more holding cost. The replay charges GBP 0.08 per ending unit-week and GBP 1.50 per unmet unit. Q85 covered **83.2%** of 3,600 settled two-week sales totals. That coverage measures sales against an order-up-to target. The inventory replay separately measures realized service with deliveries, existing stock and lost sales. Compare all six settings in the [generated policy table](deliverables/policy-frontier.csv) and [calibration audit](deliverables/run-audit.json).

## Run it

Use [uv](https://docs.astral.sh/uv/getting-started/installation/) with Python 3.11 or 3.12. The project defaults to 3.12 and uses its own environment. Run from the repository root.

```sh
uv run --locked retail-forecast run
```

This command installs the locked environment if needed, fetches the 43.5 MiB public archive, and creates `build/index.html`, the PDF, the Parquet audit tables, and the forecast and order CSVs. Subsequent runs reuse the verified `.cache/data/` archive. The [analyst runbook](deliverables/RUNBOOK.md) documents the output files, input CSVs, cost settings, Docker commands, and scenario checks.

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

Cite **{{AUTHOR}} (2026), Retail Forecast, version 0.1.0** using [CITATION.cff](CITATION.cff). The release repository slug is `{{GITHUB_USER}}/upwork-forecast`. When using the demo data or results, also cite and attribute Chen (2012) as above.

## Development note

This project was developed with AI coding assistants under the author's direction; the author reviewed the code, tests and documentation.
