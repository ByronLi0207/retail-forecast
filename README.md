# retail-forecast

Use weekly sales, stock on hand and open receipts to plan next week's retail orders.

![The dashboard for one SKU: weekly sales with next week's forecast and interval, the suggested order quantity, and a table comparing ordering policies.](docs/dashboard.png)

## Try it

Install [uv](https://docs.astral.sh/uv/getting-started/installation/). The project defaults to Python 3.12 and also supports 3.11.

```sh
git clone https://github.com/ByronLi0207/retail-forecast.git
cd retail-forecast
```

### Build a sample purchase plan

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --output build-pilot \
  --planning-method buffered-mean --service-quantile 0.90
```

```text
Historical run for the week of 2024-12-30.
1 test order to review in build-pilot/scenario_queue.csv.
3 SKUs need a check. See build-pilot/purchase_plan.csv for hold reasons.
1 SKU may run short before a receipt arrives. See build-pilot/purchase_plan.csv for receipt risk.
Open build-pilot/index.html for the dashboard.
```

`scenario_queue.csv` contains one order you can review for the historical week. Check `purchase_plan.csv` for hold reasons and shortages before receipts, including SKUs with zero units to order. Open `index.html` to compare forecasts and buying policies.

The example files are small and synthetic. See how to [show diagnostics or make a PDF](docs/runbook.md#show-diagnostics-or-make-a-pdf).

## More commands

Run these commands from the cloned repository root.

| Task | Command or options | How to use it |
| --- | --- | --- |
| Plan from weekly sales only | `uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv --output build-sales-only` | [Pilot on retailer weekly sales](docs/runbook.md#pilot-on-retailer-weekly-sales) |
| Forecast drink sales from public transactions | `uv run --locked retail-forecast run --weekly-sales examples/coffee-weekly.csv --output build-coffee --details` | [Coffee vending case](docs/case-coffee.md#run-the-forecast) |
| Confirm there are no open receipts | `uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv --inventory examples/inventory.csv --no-open-receipts --receipts-complete-as-of 2024-12-30 --output build-no-receipts --planning-method buffered-mean --service-quantile 0.90` | [Supply inventory and availability inputs](docs/runbook.md#supply-inventory-and-availability-inputs) |
| Use supplier packs and minimums | `uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv --inventory examples/inventory.csv --inbound examples/inbound.csv --receipts-complete-as-of 2024-12-30 --ordering-constraints examples/ordering_constraints.csv --planning-method buffered-mean --service-quantile 0.90 --output build-packs` | [Round orders to supplier packs and minimums](docs/runbook.md#round-orders-to-supplier-packs-and-minimums) |
| Find shortages before receipts arrive | `uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv --inventory examples/approval_inventory.csv --inbound examples/inbound.csv --receipts-complete-as-of 2024-12-30 --planning-method buffered-mean --service-quantile 0.90 --output build-approval` | [See shortage risk in the approval queue](docs/runbook.md#see-shortage-risk-in-the-approval-queue) |
| Try a two-week lead time | `uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv --inventory examples/inventory.csv --inbound examples/inbound.csv --receipts-complete-as-of 2024-12-30 --output build-two-week --lead-weeks 2 --planning-method buffered-mean --service-quantile 0.90` | [Test lead time and cost assumptions](docs/runbook.md#test-lead-time-and-cost-assumptions) |
| Plan one batch with different SKU lead times | `uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv --inventory examples/approval_inventory.csv --inbound examples/inbound.csv --receipts-complete-as-of 2024-12-30 --sku-lead-times examples/sku_lead_times.csv --planning-method buffered-mean --service-quantile 0.90 --output build-mixed-demo` | [Use a different lead time for each SKU](docs/runbook.md#use-a-different-lead-time-for-each-sku) |
| Exclude SKUs with known stockouts | `uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv --availability inputs/availability.csv --output build-screened` | [Create the availability CSV first](docs/runbook.md#screen-verified-stockouts) |
| Build and export this week's approval queue | [Run the live build and export](docs/runbook.md#build-and-export-the-live-plan) | [Review dates and availability requirements](docs/runbook.md#run-the-current-weeks-approval-queue) |
| Make a buyer worksheet by supplier | `uv run --locked retail-forecast export-approval --snapshot build-buyer/snapshot.json --active-output build-buyer --item-master examples/buyer_items.csv --output build-buyer/buyer-worksheet.csv` | [Build the sample batch first](docs/runbook.md#make-a-buyer-worksheet-by-supplier) |

See how to [serve and check the local API](docs/runbook.md#serve-the-buying-snapshot). See also the [public dashboard and benchmark results](docs/details.md) and the [forecast and replay methodology](METHODOLOGY.md).

## Input files

- Sales CSV uses `sku,week,units`. Include every SKU and Monday, with `0` for weeks without sales.
- Inventory CSV uses `sku,as_of,on_hand`. Match `as_of` to the review Monday after the last complete sales week.
- Open receipts CSV uses `sku,due_week,units`. Use later Mondays and confirm completeness as of the review date.
- Use UTF-8, dates in `YYYY-MM-DD` and quoted comma-grouped counts such as `"1,200"`. See [input formats](docs/runbook.md#format-the-input-files).

## Limits

- Sales are not demand. Weeks with no stock look like weeks with no interest unless you supply availability data.
- The costs in the replay are illustrative rates. Savings in your accounts depend on your own costs, lead times and pack sizes.
- Interval coverage is an average over SKUs and weeks. Individual SKUs can do worse.
- `export-approval` checks that `--snapshot` belongs to the current batch in the buyer's `--active-output` directory.
- Default settings need 48 complete weeks and keep up to 80 eligible SKUs per demand segment. See [cohort rules](docs/runbook.md#format-the-input-files).
- Historical runs write test orders. A checked live export requires current stock and verified availability.

## Tests

```sh
uv sync --locked
uv run --locked pytest -q
```

MIT license for the code. The public dataset is Chen, D. (2012), Online Retail II, UCI Machine Learning Repository, licensed CC BY 4.0.

Developed with AI coding assistants under the author's direction.
