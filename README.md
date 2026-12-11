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
| [Build this week's approval queue](docs/runbook.md#build-and-export-the-live-plan) | Follow the runbook example. |
| [Make a buyer worksheet](docs/runbook.md#make-a-buyer-worksheet-by-supplier) | `uv run --locked retail-forecast export-approval --snapshot build-buyer/snapshot.json --active-output build-buyer --item-master examples/buyer_items.csv --output build-buyer/buyer-worksheet.csv` |

Build the approval queue before making the buyer worksheet. [Price the buyer's changes](docs/runbook.md#price-a-buyer-worksheet) before sign-off. Use the same build to [find open POs to chase](docs/runbook.md#find-open-pos-to-chase). To start with store exports, [prepare a weekly buying batch](docs/runbook.md#prepare-a-weekly-buying-batch).

The [usage guide](docs/runbook.md) has full commands and sample outputs.

- [Input formats](docs/runbook.md#format-the-input-files) and [planning limits](docs/runbook.md#planning-limits)
- [Public dashboard and benchmark results](docs/details.md) and [forecast and replay methodology](METHODOLOGY.md)
- [Local API setup and checks](docs/runbook.md#serve-the-buying-snapshot)

## Tests

```sh
uv sync --locked
uv run --locked pytest -q
```

MIT license for the code. The public dataset is Chen, D. (2012), Online Retail II, UCI Machine Learning Repository, licensed CC BY 4.0.

Developed with AI coding assistants under the author's direction.
