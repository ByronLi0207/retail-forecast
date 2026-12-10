# retail-forecast

For retail buyers and replenishment analysts deciding how many units to order next week. Give it weekly sales by SKU and, if available, stock on hand and open receipts. You get a purchase plan, a dashboard and a comparison of how different ordering rules would have performed in past weeks.

![The dashboard for one SKU: weekly sales with next week's forecast and interval, the suggested order quantity, and a table comparing ordering policies.](docs/dashboard.png)

## Try it

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). The project defaults to Python 3.12 and also supports 3.11.

```sh
git clone https://github.com/ByronLi0207/retail-forecast.git
cd retail-forecast
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --output build-pilot \
  --planning-method buffered-mean --service-quantile 0.90
```

```text
Historical run for the week of 2024-12-30.
1 test order to review in build-pilot/scenario_queue.csv.
3 SKUs need a check. See build-pilot/purchase_plan.csv for hold reasons.
Open build-pilot/index.html for the dashboard.
```

The example files are small and synthetic. Add `--details` to see the forecast model, measured interval coverage and ordering quantile. Add `--pdf` to include a two-page summary.

## Supplier ordering constraints

Pass `--ordering-constraints` with a CSV containing `sku,pack_size,minimum_order_quantity`. Both quantities are whole units. Quote comma-grouped numbers such as `"1,200"`. SKUs without a rule use a pack size of 1 and a minimum of 0.

The purchase plan shows the raw shortfall and the smallest pack multiple that covers both the shortfall and the supplier minimum. Zero shortfalls stay at zero. Unused rules are listed in `run_audit.json`. The historical replay compares policies before supplier rounding.

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --ordering-constraints examples/ordering_constraints.csv \
  --planning-method buffered-mean --service-quantile 0.90 --output plan
cut -d, -f1,7-10 plan/purchase_plan.csv
```

The `cut` command prints these columns.

```text
sku,raw_order_quantity,pack_size,minimum_order_quantity,order_quantity
PANTRY-LG,361,24,150,384
PANTRY-SM,45,12,53,60
STORAGE-A,15,1,0,15
STORAGE-B,11,1,0,11
```

## Input files

| File | Columns | Meaning |
| --- | --- | --- |
| weekly sales | `sku,week,units` | units sold per SKU per week; `week` is the Monday |
| inventory | `sku,as_of,on_hand` | stock on hand on the review date |
| inbound | `sku,due_week,units` | open receipts and the week they are due |

Use UTF-8 CSVs. Required headers are matched without regard to case or surrounding spaces. Extra named columns are ignored. Quote comma-grouped counts such as `"1,200"`.

Supply one sales row per SKU for every consecutive Monday, including a `0` for a week with no sales. Fill in missing counts before running. Default settings need 48 complete weeks. To enter the modeled cohort, a SKU needs at least six weeks with sales in the training period, with its first sale in the first eight training weeks. The default cap is 80 SKUs per demand segment. Set `--skus-per-segment` to change it. See `cohort_exclusions.csv` for skipped SKUs.

Use `YYYY-MM-DD` for dates. The review date is the Monday after the last complete sales week. Inventory `as_of` and `--receipts-complete-as-of` must match that Monday. Inbound `due_week` must be a later Monday. Use `--no-open-receipts` with the same attestation date if there are no open receipts.

## Output files

| File | Contents |
| --- | --- |
| `index.html` | the dashboard; it works offline |
| `forecasts.csv` | point forecast and interval for each SKU |
| `purchase_plan.csv` | target stock, suggested quantity and hold reasons |
| `order_ready.csv` | eligible positive orders from a live run |
| `scenario_queue.csv` | eligible positive orders from a historical run |
| `cohort_exclusions.csv` | why a SKU was left out of the forecast |
| `stock_exclusions.csv` | inventory and receipt rows to reconcile |
| `metrics.csv` | forecast accuracy of each model in the rolling test |
| `policy_frontier.csv` | holding cost against unmet sales for each ordering policy |
| `executive-summary.pdf` | a two-page summary when you pass `--pdf` |

Check `hold_reasons` in `purchase_plan.csv` when a SKU is held. `pre_arrival_shortage_weeks` lists projected shortages before dated receipts arrive.

## Shortage risk in approval CSVs

Run from the root of the cloned repository. This example uses synthetic stock and receipts. The risk columns match `purchase_plan.csv` in both queues and the checked live export.

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/approval_inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --planning-method buffered-mean \
  --service-quantile 0.90 --output build-approval
```

```text
Historical run for the week of 2024-12-30.
2 test orders to review in build-approval/scenario_queue.csv.
2 SKUs need a check. See build-approval/purchase_plan.csv for hold reasons.
Open build-approval/index.html for the dashboard.
```

The gap is rounded up to whole units. The receipt is the first one due after the shortage week, even if it falls outside the protection window. The four cells are blank when no shortage is projected.

```csv
sku,review_week,scenario_quantity,first_shortage_week,next_receipt_week,shortage_units,receipt_risk
PANTRY-LG,2024-12-30,361,2024-12-30,2025-01-06,79,shortage_before_receipt
PANTRY-SM,2024-12-30,60,2024-12-30,,15,shortage_no_receipt
```

## How it works

Four forecasting models (seasonal naive, a trailing four-week mean, exponential smoothing and gradient boosting) are scored on a rolling test over the most recent weeks. Prediction intervals come from the errors made in that test, pooled by demand segment. The order quantity covers the lead time and review period at the chosen service quantile, less stock on hand and receipts that arrive in time. The replay then runs each policy over the test weeks and counts holding cost and unmet sales. The exact rules are in [METHODOLOGY.md](METHODOLOGY.md).

## A larger run

`uv run --locked retail-forecast run` with no files downloads the public Online Retail II dataset (43.5 MiB, UCI, CC BY 4.0) and runs 240 SKUs over 16 test weeks. In that run the nominal 90% intervals contained 90.0% of 3,840 held-out weekly observations. Try changing stock on hand in the [interactive dashboard](https://htmlpreview.github.io/?https://github.com/ByronLi0207/retail-forecast/blob/main/docs/index.html). The tables and their caveats are in [docs/details.md](docs/details.md).

## Limits

- Sales are not demand. Weeks with no stock look like weeks with no interest unless you supply availability data.
- The costs in the replay are illustrative rates. Savings in your accounts depend on your own costs, lead times and pack sizes.
- Interval coverage is an average over SKUs and weeks. Individual SKUs can do worse.
- `export-approval` exits with code 1 for a standalone snapshot copy or a superseded batch. Use the active build's `snapshot.json`.

```text
Approval export failed: Use the current build's snapshot.json. A standalone copy cannot be checked.
```

## More

- [docs/runbook.md](docs/runbook.md): running it week by week, the approval export and the local API.
- [docs/details.md](docs/details.md): results on the public data, Docker and data sources.

## Tests

```sh
uv sync --locked
uv run --locked pytest -q
```

MIT license for the code. The public dataset is Chen, D. (2012), Online Retail II, UCI Machine Learning Repository.

Developed with AI coding assistants under the author's direction.
