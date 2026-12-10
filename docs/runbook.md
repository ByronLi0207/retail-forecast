# Analyst runbook

Rebuild the historical demand forecasts, evaluate buying policies, and hand the buying team a dated purchase plan. Run these commands from the repository root with `uv` and Python 3.11 or 3.12.

## Pilot on retailer weekly sales

The README command writes to `build/`. Use `--output` to save this forecast separately.

```bash
uv run --locked retail-forecast run \
  --weekly-sales examples/weekly_sales.csv \
  --output build-sales-only
```

```text
Historical run for the week of 2024-12-30.
0 test orders to review in build-sales-only/scenario_queue.csv.
4 SKUs are on hold because no stock counts were supplied. See build-sales-only/forecasts.csv for unit forecasts.
Open build-sales-only/index.html for the dashboard.
```

The four-SKU example is synthetic. For a private pilot, [prepare a sales CSV](#format-the-input-files) and replace the example path. Use a separate output directory for each scenario and keep it out of published demo assets.

The pilot reads the CSV without contacting UCI. After it finishes, [review the plan and cohort exclusions](#read-the-output-files).

For an example with public transactions, see the [coffee vending case](case-coffee.md#run-the-forecast).

## Build a snapshot

```bash
uv sync --locked
uv run --locked retail-forecast run
```

With no input files, the first run downloads the public UCI Online Retail II archive (43.5 MiB, CC BY 4.0) to `.cache/data/` and verifies its SHA-256 digest. Later runs reuse the verified archive. Pass `--cache .cache/retail-data` to use another directory. The benchmark covers 240 SKUs over 16 test weeks. Its nominal 90% intervals contained 90.0% of 3,840 held-out weekly observations.

Each Monday label denotes a complete sales week. The purchase plan is for the Monday after the last sales week. Find its date and settings under `replenishment` in `build/run_audit.json`. Try the [interactive dashboard](https://htmlpreview.github.io/?https://github.com/ByronLi0207/retail-forecast/blob/main/docs/index.html) and see the [benchmark tables and caveats](details.md).

## Format the input files

| File | Columns | Meaning |
| --- | --- | --- |
| weekly sales | `sku,week,units` | units sold per SKU per week, labeled by Monday |
| inventory | `sku,as_of,on_hand` | stock on hand on the review date |
| inbound | `sku,due_week,units` | open receipts and the week they are due |

Use UTF-8 CSVs. Required headers are matched without regard to case or surrounding spaces. Extra named columns are ignored. A column with no header may contain only blank cells. A SKU starts with a letter or digit and may contain up to 40 ASCII letters, digits, dots, underscores or hyphens in total. Codes are normalized to uppercase. Sales, on-hand and receipt counts are nonnegative whole units of at most nine digits. Quote comma-grouped counts such as `"1,200"`.

Supply one sales row per SKU for every consecutive Monday. Fill in missing counts and write `0` for observed weeks with no sales. End with the last fully observed week.

Default settings need 48 complete weeks, with at least 16 for initial training, 16 for calibration and 16 for testing. Set `--calibration-weeks` and `--test-weeks` to change the evaluation windows. Each needs at least `max(4, lead_weeks + 1)` weeks, where the extra week is the review period. At least one test origin needs observed sales across the full protection window. For steadier annual comparisons, supply at least 52 weeks before calibration and testing.

A modeled SKU needs a sale in the first eight training weeks and at least six training weeks with sales. The default cap is 80 SKUs per demand segment. Set `--skus-per-segment` to change it.

Use `YYYY-MM-DD` for dates. The review date is the Monday after the last complete sales week. Use that date for inventory `as_of` and `--receipts-complete-as-of`. Inbound `due_week` must be a later Monday.

## Test lead time and cost assumptions

For a scenario, give the run its own output directory so the original remains available for comparison. The CLI supports supplier leads of one to four weeks and the six protection quantiles shown in the default frontier.

```bash
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --output build-two-week --lead-weeks 2 \
  --planning-method buffered-mean --service-quantile 0.90
```

```text
Historical run for the week of 2024-12-30.
1 test order to review in build-two-week/scenario_queue.csv.
3 SKUs need a check. See build-two-week/purchase_plan.csv for hold reasons.
1 SKU may run short before a receipt arrives. See build-two-week/purchase_plan.csv for receipt risk.
Open build-two-week/index.html for the dashboard.
```

Cost flags use GBP per ending unit-week of inventory and GBP per unmet unit of sales, respectively. `--service-quantile` sets the plan's quantile. `--planning-method buffered-mean` uses calibrated trailing-four-week forecasts for the plan and its SKU endpoints. The default `forecast` method uses the candidate selected on calibration WAPE. Each run evaluates the plain four-week mean and all six quantiles for both methods. Under `replenishment.cost_sensitivity`, compare the cheapest tested settings after repricing shortages, charging one additional week for ending on-hand, or replaying from changed opening stock.

## Use a different lead time for each SKU

Pass `--sku-lead-times` with the dated inventory and weekly sales files. Use `sku,lead_weeks` with one row per modeled SKU and a lead time of 1 to 4 whole weeks. Optional `StoreCode` and `ItemNo` columns carry the original store and item keys into the review file. The keys keep their leading zeros. In Excel, import identifier columns as Text to keep the zeros on numeric-only codes.

For a multi-store export, combine the store and item into a unique SKU such as `DEMO01-001200` in every planning input. Sum receipts for the same SKU and due week. The mixed-lead run accepts ISO dates, year/month/day and US month/day/year in input CSVs. Use Monday dates and keep the command's receipt attestation date in ISO format.

Run this example with the bundled synthetic data.

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/approval_inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --sku-lead-times examples/sku_lead_times.csv \
  --planning-method buffered-mean --service-quantile 0.90 --output build-mixed-demo
```

```text
Historical run for the week of 2024-12-30.
2 test orders to review in build-mixed-demo/scenario_queue.csv.
2 SKUs need a check. See build-mixed-demo/purchase_plan.csv for hold reasons.
1 SKU may run short before a receipt arrives. See build-mixed-demo/purchase_plan.csv for receipt risk.
Review per-SKU lead times, shortages and quantities in build-mixed-demo/lead_time_plan.csv.
Open build-mixed-demo/index.html for the dashboard.
```

Two historical orders from the review CSV. Lead times are in weeks and quantities are in units. This batch uses a one-week review interval, buffered mean and a 90% ordering quantile.

| Store | Item number | Lead time | First shortage | Shortage before new order arrives | Suggested order |
| --- | --- | ---: | ---: | ---: | ---: |
| DEMO01 | 001200 | 2 | 79 | 164 | 278 |
| DEMO01 | 001201 | 1 | 15 | 15 | 60 |

Protection lasts through the lead time plus one review week. Each SKU counts open receipts before its own cutoff. In the CSV, `Short in first shortage week (units)` is the first weekly gap in the full protection period. `Cumulative shortage before new order arrives (units)` adds the projected gaps through the week before the new order is due. Both use the weekly point forecast and saved receipts.

Find `review_weeks`, `planning_policy` and `service_quantile` under `replenishment` in `run_audit.json`. Blank stock or shortage cells indicate an unavailable count or projection. The review CSV omits columns with no values and includes the batch ID and expiry for live runs. Filter out `On hold` rows when reviewing orders. Use the [checked approval export](#build-and-export-the-live-plan) for the final approval queue.

## Read the output files

| File in the output directory | What to check |
| --- | --- |
| `index.html` | Open the offline dashboard for forecasts, order suggestions and policy comparisons. |
| `purchase_plan.csv` | Check target stock, suggested quantities, hold reasons and projected shortages, even for SKUs with zero units to order. |
| `order_ready.csv` | See eligible positive live orders with the run ID and UTC expiration. Generate a fresh CSV from the active run with `export-approval` before ordering. |
| `scenario_queue.csv` | See eligible positive quantities for historical or synthetic exercises. |
| `stock_exclusions.csv` | Reconcile inventory and inbound rows outside the modeled cohort. Each row records SKU, source, week, reason and units. |
| `cohort_exclusions.csv` | Check why each SKU was skipped, such as too few sales weeks, confirmed unavailability or the segment cap. |
| `policy_frontier.csv` | Compare the plain four-week mean and six buffered quantiles for each method. `pareto` marks a policy when improving one measure among the tested alternatives requires worsening another. |
| `metrics.csv` | Compare MASE, WAPE and realized interval coverage by model and segment. A blank metric indicates an undefined denominator. |
| `forecasts.csv` | Inspect the next-week point forecast and 90% interval for each model. The selected model's protection quantiles cover lead time plus one review week. |
| `backtest.parquet` | Check rolling test predictions against observed sales and identify the cases used to compute coverage. |
| `weekly_sales.parquet` | Trace the cleaned SKU-by-week sales panel. |
| `run_audit.json` | Check input checksums, screening counts, evaluation settings, forecast selection and calibration diagnostics. |
| `snapshot.json` | Start the API with the same inventory and forecast data as the dashboard. |
| `executive-summary.pdf` | Share a two-page plan and replay summary. Pass `--pdf` to generate it. |

`purchase_plan.csv` lists projected shortages before dated receipts in `pre_arrival_shortage_weeks`. Review these rows alongside the approval queue. Check the saved receipt dates and available stock to decide whether to follow up.

Compare both lost-unit rate and holding cost in the frontier. Lost-unit rate divides unmet units by observed sales units. Stockout rate counts the fraction of SKU-weeks with unmet units. The 90% forecast interval is for weekly sales. The buying quantile applies to cumulative protection demand. Use the replay results to assess service under each setting.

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
1 SKU may run short before a receipt arrives. See build-summary/purchase_plan.csv for receipt risk.
Open build-summary/index.html for the dashboard.
Open build-summary/executive-summary.pdf for the PDF summary.
Modeled 4 SKUs. Rolling test from 2024-09-09 to 2024-12-23.
Observed coverage of the nominal 90% weekly interval for gradient_boosting was 87.5%.
The purchase plan uses trailing_mean at the 90% ordering quantile.
See build-summary/run_audit.json for input checks and run settings.
```

## Supply inventory and availability inputs

Prepare [dated stock and receipt files](#format-the-input-files). Use one stock row per SKU and one receipt row per SKU and due Monday. Sum multiple receipts for the same SKU and week. Reconcile receipts already due before measuring usable stock. Each modeled SKU with inbound needs a dated stock row.

Pass the stock file with `--inventory` and the complete open ledger with `--inbound`. Use `--receipts-complete-as-of` to confirm the ledger includes all outstanding receipts at review. For zero outstanding receipts, replace `--inbound` and its file path with `--no-open-receipts` and keep `--receipts-complete-as-of`. An unattested ledger holds the order. An attested ledger needs a positive receipt row or the explicit zero confirmation. Reconcile extra rows in `stock_exclusions.csv`.

Only inbound due strictly after review and strictly before the exclusive protection end reduces the suggested order. Both dates appear in the dashboard and API. The plan exposes later receipts in `inbound_after_protection`. Items omitted from the inventory file use the rounded-up prior four-week sales average as assumed on-hand, with zero inbound. The audit fingerprints the exact submitted sales, inventory, inbound and availability CSV bytes without storing their file paths.

The plan keeps `qualifying_receipts` and `later_receipts` as dated lists. Inside the protection window, it repeats the current weekly point forecast, applies each saved receipt at the start of its due Monday, and flags shortages in weeks before a future arrival. The projection uses saved stock and receives no new proposed order. It can warn even when the aggregate position produces zero units to order. In a live run, any positive receipt for a SKU absent from the sales file holds the whole approval queue. Correct the code or reconcile and refresh the sales and receipt ledgers, then rerun. Receipts for known sales SKUs excluded from modeling are listed separately and do not cause that hold.

Run the [sample purchase plan](../README.md#build-a-sample-purchase-plan) to try dated stock and receipts. The review is December 30, 2024. With the default one-week lead, the January 6 receipt counts and the January 13 receipt falls at the exclusive cutoff. The indicative quantity is `max(0, target_stock - on_hand - on_order)`. The review flag appears after eight consecutive weeks without recorded sales and includes the last observed sale week.

The historical example writes a 361-unit suggestion for PANTRY-LG to `scenario_queue.csv`. The eligibility rule requires dated stock, verified receipts, no activity hold and sufficient protection calibration. The selected policy needs at least four distinct settled origins. For `n` residuals at target probability `q`, the rank `ceil((n + 1) * q)` must fit within the pool. The advisory calculation remains visible when a check fails. An eligible zero calculation is labeled No order needed and is absent from both exports.

### Confirm there are no open receipts

Use `--no-open-receipts` after checking the ledger for the inventory review date.

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/inventory.csv --no-open-receipts \
  --receipts-complete-as-of 2024-12-30 --output build-no-receipts \
  --planning-method buffered-mean --service-quantile 0.90
```

```text
Historical run for the week of 2024-12-30.
1 test order to review in build-no-receipts/scenario_queue.csv.
3 SKUs need a check. See build-no-receipts/purchase_plan.csv for hold reasons.
Open build-no-receipts/index.html for the dashboard.
```

### Screen verified stockouts

For the bundled sales example, create `inputs/availability.csv` with the first two commands below. The file treats `STORAGE-B` as unavailable in one sample week.

```bash
mkdir -p inputs
printf '%s\n' sku,week STORAGE-B,2024-01-08 > inputs/availability.csv
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --availability inputs/availability.csv --output build-screened
```

```text
Historical run for the week of 2024-12-30.
0 test orders to review in build-screened/scenario_queue.csv.
3 SKUs are on hold because no stock counts were supplied. See build-screened/forecasts.csv for unit forecasts.
1 SKU was left out. See build-screened/cohort_exclusions.csv.
Open build-screened/index.html for the dashboard.
```

For your own sales, record only verified stockouts. Use known SKUs and Mondays within the sales calendar. A zero-sales week alone gives no evidence of a stockout. The run excludes each listed SKU and records it under `preparation.quarantined_skus` in `run_audit.json`. Compare scenarios with the same cohort. Keep private inventory, availability and dashboard files in the buyer's approved workspace.

## Round orders to supplier packs and minimums

Pass `--ordering-constraints` with a CSV containing `sku,pack_size,minimum_order_quantity`. Both quantities are whole units. Quote comma-grouped numbers such as `"1,200"`. SKUs without a rule use a pack size of 1 and a minimum of 0.

The purchase plan shows the raw shortfall and the smallest pack multiple that covers both the shortfall and the supplier minimum. Zero shortfalls stay at zero. The historical replay compares policies before supplier rounding.

Check `ordering_constraints.unused_skus` in `run_audit.json` for rules outside the modeled cohort. A historical run warns about rules whose SKUs are absent from sales and lists them under `ordering_constraints.unmatched_skus`. A live run stops before publishing if any supplier SKU is absent from sales. Check the SKU codes in both files, including leading zeros.

```sh
uv run --locked retail-forecast run --weekly-sales examples/weekly_sales.csv \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --ordering-constraints examples/ordering_constraints.csv \
  --planning-method buffered-mean --service-quantile 0.90 --output build-packs
cut -d, -f1,7-10 build-packs/purchase_plan.csv
```

The forecast prints this summary.

```text
Historical run for the week of 2024-12-30.
1 test order to review in build-packs/scenario_queue.csv.
3 SKUs need a check. See build-packs/purchase_plan.csv for hold reasons.
1 SKU may run short before a receipt arrives. See build-packs/purchase_plan.csv for receipt risk.
Open build-packs/index.html for the dashboard.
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

This example uses synthetic stock and receipts. The risk columns in both queues and the checked live export match `purchase_plan.csv`. Use the full plan to check shortages for SKUs with zero units to order.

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
1 SKU may run short before a receipt arrives. See build-approval/purchase_plan.csv for receipt risk.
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

### Build and export the live plan

Run `uv run --locked retail-forecast run --help` to see the available options. The help includes this entry.

```text
  --live                Allow approval exports for the current business review
                        week.
```

Run `examples/prepare_buyer_example.py` as shown below to create the input CSVs in `build-buyer-inputs` and get the current Vancouver review Monday. The example makes 72 weeks of synthetic sales for eight items at three cafes. It also sets stock and availability for the review week and rolls nine open PO lines into eight inbound rows.

```bash
REVIEW_MONDAY=$(uv run --locked python examples/prepare_buyer_example.py build-buyer-inputs)
uv run --locked retail-forecast run --live --business-timezone America/Vancouver \
  --weekly-sales build-buyer-inputs/sales.csv --inventory build-buyer-inputs/stock.csv \
  --inbound build-buyer-inputs/receipts.csv --receipts-complete-as-of "$REVIEW_MONDAY" \
  --live-availability build-buyer-inputs/availability.csv --sku-lead-times build-buyer-inputs/lead-times.csv \
  --ordering-constraints build-buyer-inputs/packs.csv --planning-method buffered-mean --service-quantile 0.90 \
  --holding-cost 0.08 --shortage-cost 1.50 --output build-buyer

uv run --locked retail-forecast export-approval --snapshot build-buyer/snapshot.json \
  --active-output build-buyer --output build-buyer/current-buyer-approval.csv
head -n 3 build-buyer/current-buyer-approval.csv | cut -d, -f1-4
```

Here is the output for the week of December 7, 2026. The last command shows the first four columns of the export header and two order rows.

```text
Live run for the week of 2026-12-07.
20 orders ready for approval in build-buyer/order_ready.csv.
1 SKU needs a check. See build-buyer/purchase_plan.csv for hold reasons.
1 SKU may run short before a receipt arrives. See build-buyer/purchase_plan.csv for receipt risk.
Review per-SKU lead times, shortages and quantities in build-buyer/lead_time_plan.csv.
Open build-buyer/index.html for the dashboard.
sku,review_week,order_ready_quantity,approval_expires_at
CAFE03-001200,2026-12-07,120,2026-12-14T07:00:00Z
CAFE02-001200,2026-12-07,120,2026-12-14T07:00:00Z
```

For a retailer batch, use your own [sales, dated stock and open receipts](#format-the-input-files) and [verified availability](#run-the-current-weeks-approval-queue). Set `--receipts-complete-as-of` to the current review Monday in your business timezone. Include lead times and pack rules if you have them.

Run the export just before buyer review. Pass the buyer's current output directory with `--active-output` and use its `snapshot.json` alias. Each successful live build has a unique `run_id` and supersedes the previous build even during the same review week. Use a checked file only while its run is active and before its `approval_expires_at` time. The dashboard status is advisory because its offline copy cannot detect later builds. The export exits with code 1 for a copied or superseded batch, a stale or future-dated snapshot, a historical snapshot, or a live ledger still needing reconciliation. With `--output`, the CLI stages the CSV next to its destination and replaces the prior file only after validation succeeds. An older file left after a failed export is a record of its original run. Confirm supplier timing, pack sizes and minimums before placing an order.

### Make a buyer worksheet by supplier

Run `uv run --locked retail-forecast export-approval --help` to see the export options. The help includes this entry.

```text
  --item-master ITEM_MASTER
                        Write a buyer worksheet using
                        SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase.
```

Run the [sample live build](#build-and-export-the-live-plan) to create `build-buyer/snapshot.json` and use the [bundled item master](../examples/buyer_items.csv) for the export. Case sizes are eaches (EA) per case.

For your own batch, pass `--item-master` with a UTF-8 CSV using `SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase`. Use the batch key in `SKU` and your original store, item and supplier codes in the other columns. Each ready SKU needs one row and a case size that matches the batch's ordering constraints. A batch without pack constraints uses one unit per case.

```sh
uv run --locked retail-forecast export-approval --snapshot build-buyer/snapshot.json \
  --active-output build-buyer --item-master examples/buyer_items.csv --output build-buyer/buyer-worksheet.csv
```

```text
20 orders ready for buyer review.
Wrote build-buyer/buyer-worksheet.csv.
Wrote build-buyer/buyer-worksheet.batch.txt.
```

The worksheet starts with its column headers. Send `buyer-worksheet.batch.txt` with the CSV. It records the batch ID, review week and approval expiration in UTC. The batch ID changes on each new build. Check `run_audit.json` for planning settings.

```csv
Supplier,Store,Item number,Units per case,Suggested cases,Actual cases,Notes
DEMO-PACK,CAFE01,001200,24,5,,
DEMO-PACK,CAFE01,001201,12,2,,
```

In Excel, import the store, item and supplier columns as Text to keep leading zeros. Fill in **Actual cases** and **Notes** and confirm supplier minimums before ordering. Keep buyer edits in a separate working file if you plan to export again. The same export with a `.md` suffix puts the batch details above the table for review notes. Only ready orders appear in the sheet. Check `purchase_plan.csv` for holds.

### Find open POs to chase

Run the [sample live build](#build-and-export-the-live-plan) to create `build-buyer/lead_time_plan.csv` and `build-buyer-inputs/open-pos.csv`. For your own batch, use its plan and original open PO ledger from the same review date. The lead time input must carry `StoreCode` and `ItemNo`. The ledger uses `StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA`. You can also name the date column `ExpectedWeek`. Use ISO dates, `YYYY/MM/DD` or `MM/DD/YYYY`. The dates are matched by Monday-starting week and shown as actual expected arrival dates.

```sh
uv run --locked retail-forecast export-po-followup --shortages build-buyer/lead_time_plan.csv \
  --open-pos build-buyer-inputs/open-pos.csv --output build-buyer/po-followup.csv
```

```text
2 PO lines to chase. 1 shortage without a matching PO.
Wrote build-buyer/po-followup.csv.
```

The list shows the first gap before a new order is due. It links the next booked receipt week to open PO lines for the exact store and item. The December 7, 2026 example has these rows.

```csv
Supplier,Store,Item number,Action,First shortage week,Shortage (EA),PO number,Expected arrival,Open (EA)
DEMO-PACK,CAFE01,001200,Chase PO,2026-12-07,40,PO00081,2026-12-14,24
DEMO-PACK,CAFE01,001200,Chase PO,2026-12-07,,PO00082,2026-12-14,24
,CAFE02,001201,No open PO,2026-12-07,12,,,
```

The shortage quantity appears on the first row for each store and item. Each matching PO keeps its own open quantity. **Check PO ledger** means the plan and the supplied ledger need to be checked together. The same export with a `.md` suffix writes the table for review notes.

### Why a copied snapshot cannot be exported

After building the README pilot, try exporting a separate copy of its snapshot. The export exits with code 1 and prints the message below.

```sh
cp build-pilot/snapshot.json copied-snapshot.json
uv run --locked retail-forecast export-approval --snapshot copied-snapshot.json --active-output build-pilot
```

```text
Approval export failed: Use the current build's snapshot.json. A standalone copy cannot be checked.
```

## Serve the buying snapshot

After building the [sample purchase plan](../README.md#build-a-sample-purchase-plan), start its API on port 8001.

```bash
uv run --locked retail-forecast serve --snapshot build-pilot/snapshot.json --host 127.0.0.1 --port 8001
```

Leave the server running and check it from another terminal. The last call uses a sample SKU and overrides both stock counts.

```bash
curl -fsS http://127.0.0.1:8001/healthz
curl -fsS http://127.0.0.1:8001/v1/skus
curl -fsS http://127.0.0.1:8001/v1/skus/PANTRY-LG
curl -fsS 'http://127.0.0.1:8001/v1/skus/PANTRY-LG?on_hand=24&on_order=12'
```

The API reloads a successfully replaced snapshot at the same alias. A server pinned to a replaced live run keeps serving its saved data and puts its approvals on hold. The static dashboard opens directly from the output directory's `index.html`. The published-demo entry point is `docs/index.html` and can be hosted on GitHub Pages as static content.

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

The batch uses the host UID and GID so it can write to host-owned Linux mounts. The service opens the finished snapshot read-only. Use the [public benchmark API checks](details.md#serve-the-public-benchmark) on port 8000.

## Compare forecasts and buying policies

Four forecasting models (seasonal naive, a trailing four-week mean, exponential smoothing and gradient boosting) are scored on a rolling test over the most recent weeks. At each forecast origin, a rolling calibration window uses errors from weeks with sales already observed. The first test week uses only pre-test errors. Later origins can include errors from earlier test weeks. The errors are pooled by demand segment, or across all SKUs when a segment has too few. The order quantity covers the lead time and review period at the chosen service quantile, less stock on hand and receipts that arrive in time. The replay then runs each policy over the test weeks and counts holding cost and unmet sales. The exact rules are in [METHODOLOGY.md](../METHODOLOGY.md).

## Planning limits

An out-of-stock week can look like a quiet week in the sales data. Use [verified availability](#screen-verified-stockouts) to screen affected SKUs. Coverage is measured across SKUs and weeks and can vary by SKU.

Replay costs are examples. Actual savings depend on your costs, lead times and pack sizes. Historical runs write test orders. Use current stock and verified availability for a [checked live export](#run-the-current-weeks-approval-queue).

## Recover a failed run

- For an interrupted first download, rerun with the same `--cache` directory to reuse the verified cache or continue the partial download. A checksum mismatch calls for checking the published source and the recorded digest.
- For an inventory upload error, check the header, SKU membership in the modeled catalog, duplicate rows, and whole-unit quantities. For availability input, check the Monday date labels.
- Each build saves a complete batch under `build/.runs/`. The atomic `build/current` symlink switches readers to the new run after generation finishes. Familiar paths such as `build/index.html` follow that pointer. Use a macOS or Linux output filesystem that supports symbolic links.
- When copying several outputs together while the batch may run again, resolve `build/current` once and read each file from that specific run directory. Keep the active batch and the previous successful batch until you have checked the replacement. Archive older runs for as long as your buying records require. After readers and builds have stopped, remove superseded directories that are out of retention, keeping the directory pointed to by `build/current`. A failed rerun leaves the active generation in place.
- Run `uv run --locked pytest -q` to check the local installation. After building the [sample purchase plan](../README.md#build-a-sample-purchase-plan), run `uv run --locked python scripts/check_outputs.py build-pilot` to check that the plan, queues, dashboard and API agree.
