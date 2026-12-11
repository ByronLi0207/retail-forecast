# retail-forecast

Use weekly sales, stock on hand and open receipts to plan next week's retail orders.

[Open the sample dashboard](https://byronli0207.github.io/retail-forecast/).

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

The example files are small and synthetic. See how to [read the output files](docs/runbook.md#read-the-output-files).

## More commands

Run these commands from the cloned repository root with `uv` installed.
Both forecast commands write to `build/`.

| Task | Command |
| --- | --- |
| [Forecast from weekly sales](docs/runbook.md#pilot-on-retailer-weekly-sales) | `uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv` |
| [Forecast public coffee sales](docs/case-coffee.md#run-the-forecast) | `uv run --locked retail-forecast run --weekly-sales examples/coffee-weekly.csv --details` |
| [Build this week's approval queue](docs/runbook.md#build-and-export-the-live-plan) | `REVIEW_MONDAY=$(uv run --locked python examples/prepare_buyer_example.py build-readme-buyer-inputs) && uv run --locked retail-forecast run --live --business-timezone America/Vancouver --weekly-sales build-readme-buyer-inputs/sales.csv --inventory build-readme-buyer-inputs/stock.csv --inbound build-readme-buyer-inputs/receipts.csv --receipts-complete-as-of "$REVIEW_MONDAY" --live-availability build-readme-buyer-inputs/availability.csv --sku-lead-times build-readme-buyer-inputs/lead-times.csv --ordering-constraints build-readme-buyer-inputs/packs.csv --planning-method buffered-mean --service-quantile 0.90 --holding-cost 0.08 --shortage-cost 1.50 --output build-readme-buyer && uv run --locked retail-forecast export-approval --snapshot build-readme-buyer/snapshot.json --active-output build-readme-buyer --output build-readme-buyer/current-buyer-approval.csv` |
| [Make a buyer worksheet](docs/runbook.md#make-a-buyer-worksheet-by-supplier) | `uv run --locked retail-forecast export-approval --snapshot build-readme-buyer/snapshot.json --active-output build-readme-buyer --item-master examples/buyer_items.csv --output build-readme-buyer/buyer-worksheet.csv` |

Run the approval queue command before making the buyer worksheet.

The [usage guide](docs/runbook.md) has full commands and sample outputs.

See how to [serve and check the local API](docs/runbook.md#serve-the-buying-snapshot). See also the [public dashboard and benchmark results](docs/details.md) and the [forecast and replay methodology](METHODOLOGY.md).

See the [input formats](docs/runbook.md#format-the-input-files) and [planning limits](docs/runbook.md#planning-limits).

## Tests

```sh
uv sync --locked
uv run --locked pytest -q
```

MIT license for the code. The public dataset is Chen, D. (2012), Online Retail II, UCI Machine Learning Repository, licensed CC BY 4.0.

Developed with AI coding assistants under the author's direction.
