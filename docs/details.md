# Retail Forecast: details

## Dashboard demo

[Open the interactive dashboard](https://htmlpreview.github.io/?https://github.com/ByronLi0207/retail-forecast/blob/main/docs/index.html) or read the [runbook](runbook.md).

![Buyer dashboard screenshot from the public data run, showing actual weekly sales, a forecast interval and an inventory-based order suggestion](dashboard.png)

A buying team can look up a SKU, see its recent sales and next-week prediction interval, and enter on-hand and inbound units to test an order. For offline use, open `docs/index.html` from your local copy of this repository. The analyst can run the same workflow on the public benchmark or a retailer's weekly sales file.

In the public demo, open SKU 21212, then try 200 on hand and 100 eligible inbound. The indicative order becomes 1,313 units and stays on hold as a what-if. Use Reset to return to the saved snapshot, then open SKU 37410 to see an activity hold and the item's last sale week.

### Reproduce the dated pilot

Build the [sample purchase plan](../README.md#build-a-sample-purchase-plan) and check `build-pilot/scenario_queue.csv`. The synthetic inputs produce a 187-unit suggestion for PANTRY-LG on 2024-12-30 and an empty live approval queue. The runbook covers [receipt attestation](runbook.md#supply-inventory-and-availability-inputs) and [serving the same snapshot](runbook.md#serve-the-buying-snapshot).

## Results from the public data run

The table shows how five order settings would have performed on past sales. Forecast Q85 is the demo default. Q85 sets a nominal 85% coverage target for total sales over the supplier lead time plus one week between reviews. At that level, the forecast cost about GBP 1,660 more in the simulation than the four-week average with extra stock to cover forecast errors.

| Replenishment replay | Simulated unmet sales units | SKU-weeks with a stockout | Holding cost | Total modeled cost |
| --- | ---: | ---: | ---: | ---: |
| Four-week mean, unbuffered | 27.8% | 21.8% | GBP 21,347 | GBP 192,471 |
| Four-week mean, buffered Q85 | 12.6% | 10.5% | GBP 52,039 | GBP 129,494 |
| Forecast Q85 (default) | 13.3% | 10.9% | GBP 49,365 | GBP 131,154 |
| Four-week mean, buffered Q90 | 8.6% | 7.1% | GBP 69,190 | GBP 122,447 |
| Forecast Q90 | 9.2% | 7.5% | GBP 65,778 | GBP 122,375 |

Forecast Q85 cost about GBP 61,300 (31.9%) less in the replay than the unbuffered four-week mean. That comparison changes both the forecast and the buffer. At GBP 0.75 per simulated unmet sales unit, Forecast Q85 had the lowest modeled cost. At the example rate of GBP 1.50, Forecast Q90 had the lowest modeled cost and left 9.2% of simulated sales units unmet. Both scenarios charge GBP 0.08 per ending unit-week. See the [policy table](../results/policy-frontier.csv) and [calibration and cost sensitivity audit](../results/run-audit.json).

A hit means the order target met or exceeded the recorded sales total for the two-week window. These observed rates use 3,600 held-out totals overall, including 1,200 for high-volume items. The windows overlap, and hit rates can vary for individual items and future weeks. Replay service also depends on receipts and available stock.

| Held-out hit rate | Q50 | Q65 | Q75 | Q85 | Q90 | Q95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Forecast, all items | 64.6% | 69.8% | 76.0% | 82.9% | 88.5% | 94.2% |
| Forecast, high-volume items | 51.0% | 62.5% | 72.5% | 81.5% | 87.9% | 93.5% |
| Buffered four-week mean, all items | 65.2% | 69.6% | 75.7% | 83.1% | 88.6% | 94.5% |
| Buffered four-week mean, high-volume items | 51.2% | 62.9% | 71.9% | 81.6% | 87.9% | 93.5% |

For a trial, enter your own holding and shortage costs. Decide what share of sales you can afford to miss. Of the settings with a buffer, choose the cheapest one that met your limit on earlier weeks. If costs tie, choose the setting that misses fewer sales. Fix that setting, the forecast at the same ordering level and your current buying rules before testing on newer weeks you set aside.

The default run evaluates 240 of 4,675 cleaned SKUs over 16 weekly origins, from the week starting August 15 through the week starting November 28, 2011. Exponential smoothing won the earlier calibration comparison with 61.3% WAPE, versus 61.6% for gradient boosting and 102.3% for seasonal naive. The trailing four-week mean benchmark scored 63.3%. On the held-out weeks, exponential smoothing scored 55.7% WAPE and 0.83 MASE. The four-week mean scored 57.8% WAPE. The nominal 90% intervals covered 89.6% of the 3,840 forecasts with valid bounds. Actuals exceeded the upper bound 8.5% of the time and fell below the lower bound 1.8% of the time. WAPE is total absolute forecast error divided by total observed units. The [generated metrics](../results/forecast-metrics.csv) cover all four methods and demand segments.

| Held-out segment | Observed units | Valid intervals | WAPE | MASE | Coverage | Above upper | Mean width |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| High volume | 380,414 | 1,280 | 53.5% | 0.69 | 89.7% | 9.4% | 616 units |
| Long tail | 22,240 | 1,280 | 87.2% | 0.75 | 90.1% | 9.1% | 47 units |
| Intermittent | 8,266 | 1,280 | 71.6% | 1.04 | 89.1% | 7.1% | 8 units |

High-volume items account for 92.6% of the 410,920 units in aggregate WAPE. On the same 1,280 intermittent SKU-weeks, exponential smoothing scored 71.6% WAPE and 1.044 MASE versus 71.7% WAPE and 1.034 MASE for the four-week mean.

A purchase plan shows dated receipts, projected shortages before arrivals, the last sale week, suggested order quantities and holds. Historical runs write eligible test quantities to `scenario_queue.csv`. For live approval, you need to confirm the item was available for sale in each of the last four completed weeks. Use the offline dashboard to review the plan. To prepare the approval list, run `export-approval` on the current live build. The batch ID (`run_id`) in each exported row identifies which build it came from.

Both policies update from the same recorded weekly sales even after a simulated stockout. This replay cannot estimate how an actual stockout would change the sales used for future forecasts.

## Run it

Follow the runbook to [build the public benchmark](runbook.md#build-a-snapshot) and [read the output files](runbook.md#read-the-output-files). Pass `--pdf` for a two-page summary.

### Serve the public benchmark

```sh
uv run --locked retail-forecast serve --snapshot build/snapshot.json
# In another terminal:
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS 'http://127.0.0.1:8000/v1/skus/21212?on_hand=200&on_order=100'
```

Enter both `on_hand` and `on_order` as of the review date. The API recalculates the suggested order for that request and puts the what-if order on hold. It still shows where the saved stock count came from and its date if recorded. Count only receipts due after the review date and before the cutoff shown. Visit `http://127.0.0.1:8000/docs` for the OpenAPI interface. To serve the static demo, point GitHub Pages at the `docs/` folder or open its `index.html` locally. The API, batch run and dashboard use CPU and require no account or API key.

## Data and license

Chen, D. (2012). *Online Retail II* [Dataset]. UCI Machine Learning Repository. [DOI and official dataset page](https://doi.org/10.24432/C5CG6D). UCI releases it under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), which permits redistribution and adaptation with attribution. Published demo artifacts adapt the data by filtering transactions, aggregating SKU-weeks, and modeling and replaying the resulting sales. The workbook is downloaded separately, and the pipeline reads only the columns needed for sales and product labels. The code and documentation are [MIT-licensed](../LICENSE).

The cleaner checks the sheet overlap, removes one identical copy of the overlapping transactions, excludes returns, cancellations, administrative codes and implausible prices, and keeps full Monday-Sunday periods. Cohort membership and sales segments come from the earlier training window. The [methodology](../METHODOLOGY.md) gives exact rules, forecast timing, metric denominators, calibration and replay equations.

## Limitations

- Invoice sales describe completed purchases. The dataset supplies neither verified inventory availability nor lost demand. Zero-sales runs are flagged, and a separately supplied verified availability CSV screens affected items from the modeled cohort. Older items with enough recorded history define the benchmark.
- The backtest and recommendations are historical. Static demo inventory is assumed. Real ordering also needs current inventory, supplier timings, pack sizes, and purchasing constraints.
- The forecast ranges use past errors from groups of similar items. Errors can move together across weeks or items, so a range may cover weekly sales more or less often than 90% for a single item. The table by item group shows how often weekly sales exceeded the range and how wide the ranges were. The overall rate can hide these differences.
- Modeled savings depend on scenario assumptions, including illustrative cost rates, fixed lead time, lost sales, and treatment of ending inventory. The model omits procurement costs, capacity constraints and order fees. Real accounting savings require validation with the retailer's own inputs.
