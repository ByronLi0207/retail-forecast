# Analyst runbook

Rebuild the historical demand forecasts, evaluate buying policies, and hand the buying team a dated purchase plan. Run these commands from the repository root with `uv` and Python 3.11 or 3.12.

## Build a snapshot

```bash
uv sync --locked
uv run --locked retail-forecast run
```

The first run downloads the public UCI Online Retail II archive into `.cache/data/` and verifies its SHA-256 digest. Later runs reuse the verified archive. Each Monday label denotes one complete Monday-to-Sunday sales week. The purchase plan applies to the next Monday in that historical series. Find the date and run settings in `build/run_audit.json` under `replenishment`.

`uv run --locked retail-forecast run` with no files downloads the public Online Retail II dataset (43.5 MiB, UCI, CC BY 4.0) and runs 240 SKUs over 16 test weeks. In that run the nominal 90% intervals contained 90.0% of 3,840 held-out weekly observations. Try changing stock on hand in the [interactive dashboard](https://htmlpreview.github.io/?https://github.com/ByronLi0207/retail-forecast/blob/main/docs/index.html). The tables and their caveats are in [docs/details.md](details.md).

Pass `--cache .cache/retail-data` to use a different archive directory.

## Pilot on retailer weekly sales

```bash
uv run --locked retail-forecast run \
  --weekly-sales examples/weekly_sales.csv \
  --output build-pilot
```

The four-SKU example is synthetic. Replace its path with a private CSV for a pilot. Include `sku,week,units`. CSV readers match required headers without regard to case or surrounding spaces and ignore extra named columns. A SKU starts with a letter or digit and may contain up to 40 ASCII letters, digits, dots, underscores or hyphens in total. Codes are normalized to uppercase. Each week must be a Monday in `YYYY-MM-DD`, and units are nonnegative whole counts of at most nine digits. Include a row for every SKU on every consecutive Monday. Fill in missing counts and write zero for observed weeks without sales. Always end with the last fully observed week. The next Monday is the forecast date.

Default settings require at least 48 full weeks, including 16 before calibration, 16 for calibration and 16 for the test. Both evaluation windows have a four-week minimum. Calibration must also cover lead time plus one review week, so a four-week lead needs at least five calibration weeks. SKU selection requires at least one sale in the first eight training weeks and at least six positive training weeks. By default the pilot retains up to 80 eligible SKUs per segment. Set `--skus-per-segment` to change the cap. Check the retained cohort in `purchase_plan.csv` and every excluded SKU with its reason in `cohort_exclusions.csv`. For steadier annual comparisons, supply at least 52 weeks before calibration and test.

Set `--calibration-weeks` and `--test-weeks` to change the evaluation windows.

The pilot reads the CSV without contacting UCI and includes its checksum in the audit. Use a separate output directory for each private scenario and keep it out of published demo assets.

## Format the input files

| File | Columns | Meaning |
| --- | --- | --- |
| weekly sales | `sku,week,units` | units sold per SKU per week; `week` is the Monday |
| inventory | `sku,as_of,on_hand` | stock on hand on the review date |
| inbound | `sku,due_week,units` | open receipts and the week they are due |

Use UTF-8 CSVs. Required headers are matched without regard to case or surrounding spaces. Extra named columns are ignored. Quote comma-grouped counts such as `"1,200"`.

Supply one sales row per SKU for every consecutive Monday, including a `0` for a week with no sales. Fill in missing counts before running. Default settings need 48 complete weeks. To enter the modeled cohort, a SKU needs at least six weeks with sales in the training period, with its first sale in the first eight training weeks. The default cap is 80 SKUs per demand segment. Set `--skus-per-segment` to change it. See `cohort_exclusions.csv` for skipped SKUs.

Use `YYYY-MM-DD` for dates. The review date is the Monday after the last complete sales week. Inventory `as_of` and `--receipts-complete-as-of` must match that Monday. Inbound `due_week` must be a later Monday. Use `--no-open-receipts` with the same attestation date if there are no open receipts.

## Test lead time and cost assumptions

For a scenario, give the run its own output directory so the original remains available for comparison. The CLI supports supplier leads of one to four weeks and the six protection quantiles shown in the default frontier.

```bash
uv run --locked retail-forecast run \
  --output build-two-week \
  --lead-weeks 2 \
  --service-quantile 0.90 \
  --holding-cost 0.08 \
  --shortage-cost 1.50
```

Cost flags use GBP per ending unit-week of inventory and GBP per unmet unit of sales, respectively. `--service-quantile` sets the plan's quantile. `--planning-method buffered-mean` uses calibrated trailing-four-week forecasts for the plan and its SKU endpoints. The default `forecast` method uses the candidate selected on calibration WAPE. Each run evaluates the plain four-week mean and all six quantiles for both methods. Under `replenishment.cost_sensitivity`, compare the cheapest tested settings after repricing shortages, charging one additional week for ending on-hand, or replaying from changed opening stock.

## Read the output files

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

![The dashboard for one SKU: weekly sales with next week's forecast and interval, the suggested order quantity, and a table comparing ordering policies.](dashboard.png)

### Show diagnostics or make a PDF

Add `--details` for model and coverage diagnostics and `--pdf` for a two-page summary. The example uses a separate directory to keep the pilot results available.

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --output build-summary \
  --planning-method buffered-mean --service-quantile 0.90 --details --pdf
```

```text
Historical run for the week of 2024-12-30.
1 test order to review in build-summary/scenario_queue.csv.
3 SKUs need a check. See build-summary/purchase_plan.csv for hold reasons.
Open build-summary/index.html for the dashboard.
Open build-summary/executive-summary.pdf for the PDF summary.
Modeled 4 SKUs. Rolling test from 2024-09-09 to 2024-12-23.
Observed coverage of the nominal 90% weekly interval for gradient_boosting was 87.5%.
The purchase plan uses trailing_mean at the 90% ordering quantile.
See build-summary/run_audit.json for input checks and run settings.
```

## Review and export

| File in `build/` | What to check |
| --- | --- |
| `index.html` | Open in a browser for model comparisons, the holding cost versus lost-units frontier, dated SKU history, and order recommendations. |
| `purchase_plan.csv` | Check method, inventory date, receipt schedules, projected pre-arrival shortages, activity disposition, approval status and hold reasons. |
| `order_ready.csv` | Audit the approval queue as built, including run ID and UTC expiration. Before ordering, generate a fresh CSV from the active run with `export-approval`. |
| `scenario_queue.csv` | Inspect eligible positive quantities for historical or synthetic exercises. |
| `stock_exclusions.csv` | Reconcile inventory and inbound rows outside the modeled cohort. The record gives SKU, source, week, reason and units. |
| `cohort_exclusions.csv` | Check each excluded SKU and its reason. Reasons cover too few positive training weeks, first sales after the early training window, the segment cap and confirmed unavailability. |
| `policy_frontier.csv` | Compare the plain four-week mean with its six buffered quantiles and the selected forecasting model's six buffered quantiles. `pareto` marks a policy when improving one measure among the tested alternatives requires worsening the other. |
| `metrics.csv` | Compare MASE, WAPE, and realized prediction interval coverage by model and demand segment. A blank metric indicates an undefined denominator. |
| `forecasts.csv` | Inspect the next-week point estimate and 90% prediction interval for each model. Protection quantiles for the selected model cover supplier lead time plus one review week. |
| `backtest.parquet` | Audit the rolling test predictions against matched observed sales and identify the cases used to compute coverage. |
| `weekly_sales.parquet` | Trace the cleaned, dense SKU-by-week sales panel used by forecasts and the replay. |
| `run_audit.json` | Check source checksum, screening counts, training and test settings, forecast selection, and protection-quantile calibration diagnostics. |
| `snapshot.json` | Start the API with the same snapshot consumed by the dashboard. It includes inventory inputs for the recommendations. |
| `executive-summary.pdf` | Share a two-page summary of the plan and replay. Pass `--pdf` to generate it. |

Start the frontier review with both lost-unit rate and holding cost. The lost-unit rate divides unmet units by observed sales units. The stockout rate counts the fraction of SKU-weeks with any unmet units. A model's 90% interval coverage reflects weekly forecasts in this replay. The buying quantile is a separate setting for cumulative protection demand. Use the empirical results to assess service under each setting.

The calibration and test windows each need at least `max(4, lead_weeks + 1)` weeks. The extra week is the review period. At least one test origin must have observed sales across its whole protection window.

## Supply inventory and availability inputs

Supply `--inventory` with the `sku,as_of,on_hand` columns. Each SKU appears once and `as_of` must match the forecast Monday printed by the run. Measure usable stock at review after reconciling receipts already due. Supply the complete `--inbound` ledger with the `sku,due_week,units` columns for outstanding receipts. Use one row per SKU and due Monday, summing multiple receipts for the same SKU and week. Per-row quantities are nonnegative whole units of up to nine digits. Set `--receipts-complete-as-of` to the same Monday to attest that the ledger includes all outstanding receipts at review. If there are zero outstanding receipts, use `--no-open-receipts` with the same date flag. An unattested ledger holds the order. An attested ledger with no positive rows is rejected and directs the operator to the explicit zero confirmation. The batch rejects undated stock and receipts due on or before review. Reconcile extra rows in `stock_exclusions.csv`. Inbound for each modeled SKU needs a dated stock row.

Only inbound due strictly after review and strictly before the exclusive protection end reduces the suggested order. Both dates appear in the dashboard and API. The plan exposes later receipts in `inbound_after_protection`. Items omitted from the inventory file use the rounded-up prior four-week sales average as assumed on-hand, with zero inbound. The audit fingerprints the exact submitted sales, inventory, inbound and availability CSV bytes without storing their file paths.

The plan keeps `qualifying_receipts` and `later_receipts` as dated lists. Inside the protection window, it repeats the current weekly point forecast, applies each saved receipt at the start of its due Monday, and flags shortages in weeks before a future arrival. The projection uses saved stock and receives no new proposed order. It can warn even when the aggregate position produces zero units to order. In a live run, any positive receipt for a SKU absent from the sales file holds the whole approval queue. Correct the code or reconcile and refresh the sales and receipt ledgers, then rerun. Receipts for known sales SKUs excluded from modeling are listed separately and do not cause that hold.

```bash
uv run --locked retail-forecast run \
  --weekly-sales examples/weekly_sales.csv \
  --output build-inventory \
  --inventory examples/inventory.csv \
  --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 \
  --planning-method buffered-mean --service-quantile 0.90
```

For that example, the review is December 30, 2024. With the default one-week lead, the January 6 receipt counts and the January 13 receipt falls at the exclusive cutoff. The indicative quantity is `max(0, target_stock - on_hand - on_order)`. The review flag appears after eight consecutive weeks without recorded sales and includes the last observed sale week.

The historical example writes a 361-unit suggestion for PANTRY-LG to `scenario_queue.csv`. The eligibility rule requires dated stock, verified receipts, no activity hold and sufficient protection calibration. The selected policy needs at least four distinct settled origins. For `n` residuals at target probability `q`, the rank `ceil((n + 1) * q)` must fit within the pool. The advisory calculation remains visible when a check fails. An eligible zero calculation is labeled No order needed and is absent from both exports.

The source records observed transactions. A zero-sales week has unknown availability unless it is independently verified. Enter confirmed unavailable SKU-weeks in a separate CSV with the `sku,week` columns. Use known sales SKUs and Mondays within the full sales calendar. The batch names unrecognized codes or dates outside that calendar. The whole-calendar exclusion is recorded as retrospective in the audit. Check `preparation.quarantined_skus` and compare scenarios with the same cohort.

```bash
uv run --locked retail-forecast run \
  --output build-screened \
  --availability inputs/availability.csv
```

Keep inventory files, internal availability files, and derived custom snapshots in the buyer's approved workspace. Publish the source-only demo dashboard.

## Round orders to supplier packs and minimums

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

## See shortage risk in the approval queue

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

## Run the current week's approval queue

Use `--live` with retailer sales through the latest completed Monday-to-Sunday week. The next forecast and dated stock must be for the review Monday in the business timezone. Supply the buyer's IANA timezone, planning method, quantile and holding and shortage rates explicitly. The audit saves those choices. The batch calculates when the week starts and expires, both as UTC timestamps. The API, dashboard and approval export use the same timestamps. The dashboard updates at expiration, on focus or when it becomes visible.

Supply `--live-availability` with the `sku,week,status` columns. For each modeled SKU, use `available` for each of the last four completed weeks only when you have verified the item was available for sale throughout that week. Use `unavailable` for a known interruption. Missing or unavailable weeks hold approval for that SKU under `unverified_availability`. These records preserve the SKU and its indicative quantity for investigation. The separate `--availability` file excludes entire SKUs with confirmed unavailable periods from the modeling cohort.

Use `--activity-dispositions inputs/activity.csv` to record a buyer decision on a modeled SKU flagged after eight weeks without sales. The CSV uses `sku,as_of,decision,reason`. Set `as_of` to this run's review Monday, use `confirm_active` or `keep_on_hold`, and record the reason. Confirming an item active clears its activity hold for that review. Each other approval condition still applies. The plan, API and audit retain the original activity flag and the decision.

Put the current sales, stock, open receipts and availability CSVs at the paths below. The first line calculates the review Monday in the example's London timezone. Use the same timezone in both commands.

```bash
REVIEW_MONDAY=$(uv run --locked python -c 'from datetime import datetime, timedelta; from zoneinfo import ZoneInfo; day = datetime.now(ZoneInfo("Europe/London")).date(); print(day - timedelta(days=day.weekday()))')
uv run --locked retail-forecast run --live --business-timezone Europe/London \
  --weekly-sales inputs/current-sales.csv --output build-live \
  --inventory inputs/current-stock.csv --inbound inputs/open-receipts.csv \
  --receipts-complete-as-of "$REVIEW_MONDAY" --live-availability inputs/current-availability.csv \
  --planning-method buffered-mean --service-quantile 0.90 --holding-cost 0.08 --shortage-cost 1.50

uv run --locked retail-forecast export-approval --snapshot build-live/snapshot.json \
  --output build-live/current-buyer-approval.csv
```

Run the export just before buyer review and always use the active build's `snapshot.json` alias. Each successful live build has a unique `run_id` and supersedes the previous build even during the same review week. Use a checked file only while its run is active and before its `approval_expires_at` time. The dashboard status is advisory because its offline copy cannot detect later builds. The export exits with code 1 for a standalone copy, a superseded batch, a stale or future-dated snapshot, a historical snapshot, or a live ledger still needing reconciliation. With `--output`, the CLI stages the CSV next to its destination and replaces the prior file only after validation succeeds. An older file left after a failed export is a record of its original run. Confirm supplier timing, pack sizes and minimums before placing an order.

### Why a copied snapshot cannot be exported

- `export-approval` exits with code 1 for a standalone snapshot copy or a superseded batch. Use the active build's `snapshot.json`.

After building the README pilot, try exporting a separate copy of its snapshot. The export exits with code 1 and prints the message below.

```sh
cp build-pilot/snapshot.json copied-snapshot.json
uv run --locked retail-forecast export-approval --snapshot copied-snapshot.json
```

```text
Approval export failed: Use the current build's snapshot.json. A standalone copy cannot be checked.
```

## Serve the buying snapshot

```bash
uv run --locked retail-forecast serve --snapshot build/snapshot.json
```

From a second terminal in the same directory, query the health and SKU routes. The last call uses a SKU from the generated plan and illustrative inventory counts. Supply both query counts to override the snapshot stock position.

```bash
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/v1/skus
sku=$(uv run --locked python -c 'import csv; print(next(csv.DictReader(open("build/purchase_plan.csv")))["sku"])')
curl -fsS "http://127.0.0.1:8000/v1/skus/$sku"
curl -fsS "http://127.0.0.1:8000/v1/skus/$sku?on_hand=24&on_order=12"
```

The API reloads a successfully replaced snapshot at the same path. Start it with a different path to serve a separate scenario. The static dashboard opens directly from `build/index.html`. The published-demo entry point is `docs/index.html` and can be hosted on GitHub Pages as static content.

In the dashboard, enter on-hand and eligible inbound counts at the displayed review date to try an order. The on-hand limit is 999,999,999 and the inbound limit is 3,999,999,996, the maximum over four eligible receipt weeks. Use **Reset to snapshot** to restore saved values. When you switch items, the new item starts with its snapshot values. The API marks overrides as scenario inventory and retains the saved source, stock date and activity review information. Both interfaces hold what-if quantities.

## Run the same snapshot in Docker

Build the image and mount separate host directories for results and the verified source cache.

```bash
mkdir -p build .cache/data
docker build -t retail-forecast .
docker run --rm \
  --user "$(id -u):$(id -g)" \
  -v "$PWD/build:/app/build" \
  -v "$PWD/.cache/data:/app/.cache/data" \
  retail-forecast run
```

Stop the local API if it already uses port `8000`, or pick a different published host port. Mount the finished results read-only when serving.

```bash
docker run --rm -p 127.0.0.1:8000:8000 \
  -v "$PWD/build:/app/build:ro" \
  retail-forecast serve --host 0.0.0.0
```

The batch uses the host UID and GID so it can write to host-owned Linux mounts. The service opens the finished snapshot read-only. Use the health and SKU checks above against the container.

## Compare forecasts and buying policies

Four forecasting models (seasonal naive, a trailing four-week mean, exponential smoothing and gradient boosting) are scored on a rolling test over the most recent weeks. Prediction intervals come from the errors made in that test, pooled by demand segment. The order quantity covers the lead time and review period at the chosen service quantile, less stock on hand and receipts that arrive in time. The replay then runs each policy over the test weeks and counts holding cost and unmet sales. The exact rules are in [METHODOLOGY.md](../METHODOLOGY.md).

## Recover a failed run

- For an interrupted first download, rerun with the same `--cache` directory to reuse the verified cache or continue the partial download. A checksum mismatch calls for checking the published source and the recorded digest.
- For an inventory upload error, check the header, SKU membership in the modeled catalog, duplicate rows, and whole-unit quantities. For availability input, check the Monday date labels.
- Each build saves a complete batch under `build/.runs/`. The atomic `build/current` symlink switches readers to the new run after generation finishes. Familiar paths such as `build/index.html` follow that pointer. Use a macOS or Linux output filesystem that supports symbolic links.
- When copying several outputs together while the batch may run again, resolve `build/current` once and read each file from that specific run directory. Keep the active batch and the previous successful batch until you have checked the replacement. Archive older runs for as long as your buying records require. After readers and builds have stopped, remove superseded directories that are out of retention, keeping the directory pointed to by `build/current`. A failed rerun leaves the active generation in place.
- Run `uv run --locked pytest -q` to check the local installation. After the small example above, run `uv run --locked python scripts/check_outputs.py build-inventory` to check that the plan, queues, dashboard and API agree.
