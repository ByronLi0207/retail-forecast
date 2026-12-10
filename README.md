# retail-forecast

For retail buyers and replenishment analysts deciding how many units to order next week. Give it weekly sales by SKU and, if available, stock on hand and open receipts. You get a purchase plan, a dashboard and a comparison of how different ordering rules would have performed in past weeks.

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
Open build-pilot/index.html for the dashboard.
```

`scenario_queue.csv` contains one order you can review for the historical week. Check `hold_reasons` in `purchase_plan.csv` to see why the other SKUs are on hold. Open `index.html` to compare forecasts and buying policies.

The example files are small and synthetic. Add `--details` to see the forecast model, measured interval coverage and ordering quantile. Add `--pdf` to include a two-page summary.

## More commands

For `run`, `serve` and `export-approval`, start with `uv run --locked retail-forecast`. Rows that start with flags show what to add or change in the pilot command. Follow the linked steps for required inputs.

| Task | Command or options | How to use it |
| --- | --- | --- |
| Plan from weekly sales only | `run --weekly-sales examples/weekly_sales.csv --output build-pilot` | [Pilot on retailer weekly sales](docs/runbook.md#pilot-on-retailer-weekly-sales) |
| Include stock and open receipts | `--inventory examples/inventory.csv --inbound examples/inbound.csv --receipts-complete-as-of 2024-12-30` | [Supply inventory and availability inputs](docs/runbook.md#supply-inventory-and-availability-inputs) |
| Confirm there are no open receipts | `--no-open-receipts --receipts-complete-as-of 2024-12-30` | [Supply inventory and availability inputs](docs/runbook.md#supply-inventory-and-availability-inputs) |
| Use supplier packs and minimums | `--ordering-constraints examples/ordering_constraints.csv --output plan` | [Round orders to supplier packs and minimums](docs/runbook.md#round-orders-to-supplier-packs-and-minimums) |
| Find shortages before receipts arrive | `--inventory examples/approval_inventory.csv --output build-approval` | [See shortage risk in the approval queue](docs/runbook.md#see-shortage-risk-in-the-approval-queue) |
| Show model and coverage details | `--details` | [Show diagnostics or make a PDF](docs/runbook.md#show-diagnostics-or-make-a-pdf) |
| Write a two-page summary | `--pdf` | [Show diagnostics or make a PDF](docs/runbook.md#show-diagnostics-or-make-a-pdf) |
| Resize the modeled cohort or test windows | `--skus-per-segment 2 --calibration-weeks 12 --test-weeks 12` | [Pilot on retailer weekly sales](docs/runbook.md#pilot-on-retailer-weekly-sales) |
| Try a different lead time and ordering rule | `--lead-weeks 2 --planning-method buffered-mean --service-quantile 0.90` | [Test lead time and cost assumptions](docs/runbook.md#test-lead-time-and-cost-assumptions) |
| Try different costs | `--holding-cost 0.08 --shortage-cost 1.50` | [Test lead time and cost assumptions](docs/runbook.md#test-lead-time-and-cost-assumptions) |
| Exclude SKUs with known stockouts | `--availability inputs/availability.csv` | [Supply inventory and availability inputs](docs/runbook.md#supply-inventory-and-availability-inputs) |
| Build this week's approval queue | `run --live --business-timezone Europe/London --live-availability inputs/current-availability.csv` | [Run the current week's approval queue](docs/runbook.md#run-the-current-weeks-approval-queue) |
| Record a buyer decision on an activity hold | `--activity-dispositions inputs/activity.csv` | [Run the current week's approval queue](docs/runbook.md#run-the-current-weeks-approval-queue) |
| Export the active approval queue | `export-approval --snapshot build-live/snapshot.json --output build-live/current-buyer-approval.csv` | [Run the current week's approval queue](docs/runbook.md#run-the-current-weeks-approval-queue) |
| Serve the sample plan locally | `serve --snapshot build-pilot/snapshot.json --host 127.0.0.1 --port 8001` | [Reproduce the dated pilot](docs/details.md#reproduce-the-dated-pilot) |
| Check the API and list its SKUs | `curl -fsS http://127.0.0.1:8000/healthz` or `curl -fsS http://127.0.0.1:8000/v1/skus` | [Serve the buying snapshot](docs/runbook.md#serve-the-buying-snapshot) |
| Try a different stock position | `curl -fsS 'http://127.0.0.1:8000/v1/skus/21212?on_hand=200&on_order=100'` | [Serve the public benchmark](docs/details.md#serve-the-public-benchmark) |
| Run the public benchmark | `run` | [Build a snapshot](docs/runbook.md#build-a-snapshot) |
| Keep the public dataset in a different directory | `run --cache .cache/retail-data` | [Build a snapshot](docs/runbook.md#build-a-snapshot) |
| Run or serve the public benchmark in Docker | `docker build -t retail-forecast .` and `docker run` | [Run the same snapshot in Docker](docs/runbook.md#run-the-same-snapshot-in-docker) |
| Check the generated files and API | `uv run --locked python scripts/check_outputs.py build-inventory` | [Recover a failed run](docs/runbook.md#recover-a-failed-run) |

See the [public dashboard and benchmark results](docs/details.md) and the [forecast and replay methodology](METHODOLOGY.md).

## Input files

- Sales CSV uses `sku,week,units`. Include every SKU and Monday, with `0` for weeks without sales.
- Inventory CSV uses `sku,as_of,on_hand`. Match `as_of` to the review Monday after the last complete sales week.
- Open receipts CSV uses `sku,due_week,units`. Use later Mondays and confirm completeness as of the review date.
- Use UTF-8, dates in `YYYY-MM-DD` and quoted comma-grouped counts such as `"1,200"`. See [input formats](docs/runbook.md#format-the-input-files).

## Limits

- Sales are not demand. Weeks with no stock look like weeks with no interest unless you supply availability data.
- The costs in the replay are illustrative rates. Savings in your accounts depend on your own costs, lead times and pack sizes.
- Interval coverage is an average over SKUs and weeks. Individual SKUs can do worse.
- `export-approval` exits with code 1 for a standalone snapshot copy or a superseded batch. Use the active build's `snapshot.json`.
- Default settings need 48 complete weeks and keep up to 80 eligible SKUs per demand segment. See [cohort rules](docs/runbook.md#pilot-on-retailer-weekly-sales).
- Historical runs write test orders. A checked live export requires current stock and verified availability.

## Tests

```sh
uv sync --locked
uv run --locked pytest -q
```

MIT license for the code. The public dataset is Chen, D. (2012), Online Retail II, UCI Machine Learning Repository, licensed CC BY 4.0.

Developed with AI coding assistants under the author's direction.
