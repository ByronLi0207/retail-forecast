# Analyst runbook

Rebuild the historical demand forecasts, evaluate buying policies, and hand the buying team a dated purchase plan. Run these commands from the repository root with `uv` and Python 3.11 or 3.12.

## Buying terms

- **Review week** is the Monday immediately after the last complete sales week. Use it for the stock count and open-receipt check.
- **Protection window** runs until an order placed at the following review could arrive. It covers the supplier lead time plus one week between reviews. Receipts due on the first day after that window do not reduce this order.
- **Protection target** is the share of comparable sales totals the target stock is meant to cover across that window. Enter `0.90` for a 90% target. **Target stock** is the resulting number of units to cover with stock on hand, eligible receipts and the suggested order.
- **Calibration** checks forecasts against earlier sales to pick a model and set the stock buffer. To set the buffer, the tool uses only review dates with sales recorded across the full protection window.
- **Receipt confirmation** means checking that the open purchase order list is complete as of the stock count, including when there are no open orders.
- **On hold** means a saved suggestion needs checks before it can go into an approval queue. Historical builds can produce test orders. Current buys use the [checked live export](#build-and-export-the-live-plan).

## Pilot on retailer weekly sales

The README purchase plan writes to `build-pilot/`. The sales-only command below writes to `build-sales-only/`.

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

For an example with public transactions, see the [coffee vending case](case-coffee.md#run-the-forecast). For public weekly fuel demand from a government source, see the [US fuel case](case-fuel.md#run-the-forecast). For weekly quantities of a product catalogue, see the [product catalogue case](case-products.md#run-the-forecast).

## Build a snapshot

```bash
uv sync --locked
uv run --locked retail-forecast run
```

With no input files, the first run downloads the public UCI Online Retail II archive (43.5 MiB, CC BY 4.0) to `.cache/data/` and verifies its SHA-256 digest. Later runs reuse the verified archive. Pass `--cache .cache/retail-data` to use another directory. The benchmark covers 240 SKUs over 16 test weeks. Its nominal 90% intervals contained 89.6% of 3,840 held-out weekly observations.

Each Monday label denotes a complete sales week. The purchase plan is for the Monday after the last sales week. Find its date and settings under `replenishment` in `build/run_audit.json`. Try the [interactive dashboard](https://htmlpreview.github.io/?https://github.com/ByronLi0207/retail-forecast/blob/main/docs/index.html) and see the [benchmark tables and caveats](details.md).

## Format the input files

| File | Columns | Meaning |
| --- | --- | --- |
| weekly sales | `sku,week,units` | units sold per SKU per week, labeled by Monday |
| inventory | `sku,as_of,on_hand` | stock on hand on the review date |
| inbound | `sku,due_week,units` | open receipts and the week they are due |
| inbound with actual dates | `sku,expected_date,units` | open receipts and their expected arrival dates |

Use UTF-8 CSVs. Required headers are matched without regard to case or surrounding spaces. Extra named columns are ignored. A column with no header may contain only blank cells. A SKU starts with a letter or digit and may contain up to 40 ASCII letters, digits, dots, underscores or hyphens in total. Codes are normalized to uppercase. Sales, on-hand and receipt counts are nonnegative whole units of at most nine digits. Quote comma-grouped counts such as `"1,200"`.

Supply one sales row per SKU for every consecutive Monday. Fill in missing counts and write `0` for observed weeks with no sales. End with the last fully observed week.

Default settings need 48 complete weeks, with at least 16 for initial training, 16 for calibration and 16 for testing. Use `--calibration-weeks` and `--test-weeks` to change how many weeks to use. Each period needs at least four weeks, or the supplier lead time plus one week if that is longer. That gives the tool enough recorded sales to check the first test week's stock target over its full protection window. For steadier annual comparisons, supply at least 52 weeks before calibration and testing.

A modeled SKU needs a sale in the first eight training weeks and at least six training weeks with sales. The default cap is 80 SKUs per demand segment. Set `--skus-per-segment` to change it.

Use `YYYY-MM-DD` for stock and receipt dates. The review date is the Monday after the last complete sales week. Use that date for inventory `as_of` and `--receipts-complete-as-of`. Inbound `due_week` must be a later Monday. For `expected_date`, use one row per SKU and actual arrival date. Monday receipts still open at the stock count can use that Monday's date. Reconcile earlier receipts before running the plan.

Weekly sales accept `YYYY-MM-DD`, `YYYY/MM/DD` and US `M/D/YYYY`, with `sku,week,units` taking precedence over supported aliases such as `Item #,Week Ending,Qty Sold`. Use `--week-anchor sun` for Sunday exports or another weekday from `mon` through `sun` (default `mon`) to map the declared weekday to the Monday of the same week and see which columns `run` used.

```sh
export_csv="$(mktemp)"
uv run --locked python - "$export_csv" <<'PY'
import sys
import pandas as pd

sales = pd.read_csv("examples/weekly_sales.csv", parse_dates=["week"])
sales["week"] = (sales["week"] + pd.Timedelta(days=6)).dt.strftime("%m/%d/%Y")
sales.to_csv(sys.argv[1], header=["Item #", "Week Ending", "Qty Sold"], index=False)
PY
uv run --locked retail-forecast run --weekly-sales "$export_csv" --week-anchor sun \
  --inventory examples/inventory.csv --inbound examples/inbound.csv \
  --receipts-complete-as-of 2024-12-30 --output build-week-ending
head -n 2 build-week-ending/buyer_plan.csv
```

```text
Historical run for the week of 2024-12-30.
Weekly sales used 'Item #' for sku, 'Week Ending' for week, and 'Qty Sold' for units (sun labels mapped to Monday).
1 test order to review in build-week-ending/scenario_queue.csv.
3 SKUs need a check. See build-week-ending/purchase_plan.csv for hold reasons.
1 SKU may run short before a receipt arrives. See build-week-ending/purchase_plan.csv for receipt risk.
Review the buyer plan in build-week-ending/buyer_plan.csv.
Open build-week-ending/index.html for the dashboard.
sku,on_hand,on_order,forecast,target_stock,order_qty,status,reason
PANTRY-LG,12,5,82.46084068,164,147,Historical scenario,Stock and due receipts are below target. Stock may run short before the next receipt.
```

## Prepare a weekly buying batch

The [weekly buying example](../examples/weekly-buy/) is synthetic. It covers 64 weeks of POS sales for 18 store-item pairs across three shops. It uses EA for eaches and whole weeks for supplier lead times. Use the same five exports for each Monday review.

| Export | Columns |
| --- | --- |
| Weekly POS | `StoreCode,ItemNo,WeekStart,NetSalesEA` |
| Monday stock | `StoreCode,ItemNo,AsOf,OnHandEA` |
| Open POs | `StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA` |
| Item master | `StoreCode,ItemNo,VendorCode,UnitsPerCase,MinimumOrderEA,LeadWeeks` |
| On-shelf checks | `StoreCode,ItemNo,WeekStart,Status` |

Use the original store and item codes, including leading zeros. An optional `SKU` in the master supplies an existing unique code for each store-item pair. Otherwise the preparer joins the codes with a hyphen. Give each pair one POS row per complete Monday-starting week. Verify blank sales counts against the source and enter `0` for confirmed zero sales. Use `available` or `unavailable` for confirmed on-shelf status. Leave out rows with unknown status.

Use the headers above when renaming columns. CSVs accept UTF-8 with or without BOM, mixed header case and spaces, blank rows and empty trailing columns. Quote correctly grouped numbers such as `"1,250"`. Dates accept `YYYY-MM-DD`, `YYYY/MM/DD` and, by default, `MM/DD/YYYY`.

Both PO commands accept the headers in the [Business Central purchase-line example](../examples/weekly-buy/business-central-open-pos.csv) when the corresponding columns above are absent. Export open item lines with actual expected receipt dates and use `Outstanding Qty. (Base)` with eaches as the base unit.

```sh
uv run --locked retail-forecast prepare-weekly-inputs \
  --pos examples/weekly-buy/pos-weekly.csv --stock examples/weekly-buy/stock.csv \
  --open-pos examples/weekly-buy/open-pos.csv --item-master examples/weekly-buy/items.csv \
  --availability examples/weekly-buy/availability.csv --output build-weekly-inputs
```

```text
Prepared 18 store-item pairs across 3 stores for 2026-12-07.
Coverage: 18 with stock counts. 18 with availability records.
Open POs: 10 lines and 236 EA in, 9 receipt rows and 236 EA out.
Wrote 7 planning CSVs to build-weekly-inputs.
```

The seven files are `sales.csv`, `stock.csv`, `receipts.csv`, `availability.csv`, `lead-times.csv`, `packs.csv` and `items.csv`. Receipts are summed only for the same item, store and actual ETA. Keep the original PO ledger for [follow-up](#find-open-pos-to-chase). For a review with no open POs, supply a header-only PO ledger to the preparer. Use `--no-open-receipts` in the plan in place of `--inbound`.

Use `--date-order dmy` to read `DD/MM/YYYY` in POS, stock, availability and PO files. Use year-first dates for any sources that use a different date order in the same batch.

```sh
day_first="$(mktemp -d)"
printf 'StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA\nW02,000577,001799,V-BEV,09/12/2026,48\n' > "$day_first/open-pos.csv"
sed 's|,12/7/2026,|,2026-12-07,|' examples/weekly-buy/stock.csv > "$day_first/stock.csv"
uv run --locked retail-forecast prepare-weekly-inputs --date-order dmy \
  --pos examples/weekly-buy/pos-weekly.csv --stock "$day_first/stock.csv" \
  --open-pos "$day_first/open-pos.csv" --item-master examples/weekly-buy/items.csv \
  --availability examples/weekly-buy/availability.csv --output "$day_first/prepared"
tail -n 1 "$day_first/prepared/receipts.csv"
```

```text
W02-000577,2026-12-09,48
```

Pass `--stock-by-bin` with a `BinCode` column and one opening count per store, item and saleable bin. Bin codes are compared without regard to case, and each store-item total is written to `stock.csv`.

```sh
bin_stock="$(mktemp -d)"
awk -F, 'NR == 1 { print $0 ",BinCode"; next }
  $1 == "W02" && $2 == "000577" { print "W02,000577,2026-12-07,3,001\nW02,000577,2026-12-07,8,1"; next }
  { print $0 ",PICK-01" }' examples/weekly-buy/stock.csv > "$bin_stock/stock.csv"
uv run --locked retail-forecast prepare-weekly-inputs --stock-by-bin \
  --pos examples/weekly-buy/pos-weekly.csv --stock "$bin_stock/stock.csv" \
  --open-pos examples/weekly-buy/open-pos.csv --item-master examples/weekly-buy/items.csv \
  --availability examples/weekly-buy/availability.csv --output "$bin_stock/prepared"
grep '^W02-000577,' "$bin_stock/prepared/stock.csv"
```

```text
W02-000577,2026-12-07,11,W02,000577
```

When POS and on-shelf exports both label Monday-to-Sunday totals by Sunday, pass `--week-anchor sun` to the preparer. It reads `Week Ending` when `WeekStart` is absent, saves both weekly inputs with Monday labels, and keeps stock and receipt dates as supplied.

```sh
week_end="$(mktemp -d)"
uv run --locked python - "$week_end" <<'PY'
import csv
from datetime import date, timedelta
from pathlib import Path
import sys

for name in ("pos-weekly.csv", "availability.csv"):
    with Path("examples/weekly-buy", name).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        with Path(sys.argv[1], name).open("w", newline="", encoding="utf-8") as target:
            writer = csv.DictWriter(target, ["Week Ending" if key == "WeekStart" else key for key in reader.fieldnames])
            writer.writeheader()
            for row in reader:
                row["Week Ending"] = (date.fromisoformat(row.pop("WeekStart")) + timedelta(days=6)).isoformat()
                writer.writerow(row)
PY
uv run --locked retail-forecast prepare-weekly-inputs --week-anchor sun \
  --pos "$week_end/pos-weekly.csv" --availability "$week_end/availability.csv" \
  --stock examples/weekly-buy/stock.csv --open-pos examples/weekly-buy/open-pos.csv \
  --item-master examples/weekly-buy/items.csv --output build-sunday-inputs
```

If POS and on-shelf checks label the same Monday-to-Sunday week with different days, set `--availability-week-anchor` for the checks. The example pairs Sunday POS labels with the original Monday `WeekStart` labels and writes both as Mondays.

```sh
uv run --locked retail-forecast prepare-weekly-inputs --week-anchor sun --availability-week-anchor mon \
  --pos "$week_end/pos-weekly.csv" --availability examples/weekly-buy/availability.csv \
  --stock examples/weekly-buy/stock.csv --open-pos examples/weekly-buy/open-pos.csv \
  --item-master examples/weekly-buy/items.csv --output "$week_end/mixed"
grep '^W02-000577,2026-11-30,' "$week_end/mixed/sales.csv"
grep '^W02-000577,2026-11-30,' "$week_end/mixed/availability.csv"
```

```text
W02-000577,2026-11-30,20
W02-000577,2026-11-30,available
```

### Plan with actual arrival dates

The dated example can be replayed any time in historical mode. For a current batch, confirm the stock count excludes all still-open receipts. Run the same command with `--live --business-timezone America/Vancouver --live-availability build-weekly-inputs/availability.csv`, using your business timezone and actual review date.

```sh
uv run --locked retail-forecast run \
  --weekly-sales build-weekly-inputs/sales.csv --inventory build-weekly-inputs/stock.csv \
  --inbound build-weekly-inputs/receipts.csv --receipts-complete-as-of 2026-12-07 \
  --sku-lead-times build-weekly-inputs/lead-times.csv --ordering-constraints build-weekly-inputs/packs.csv \
  --planning-method buffered-mean --service-quantile 0.90 --holding-cost 0.08 --shortage-cost 1.50 \
  --output build-weekly-review
uv run --locked retail-forecast export-weekly-plan --snapshot build-weekly-review/snapshot.json \
  --item-master build-weekly-inputs/items.csv --output build-weekly-review/weekly-plan.md
```

```text
Historical run for the week of 2026-12-07.
16 test orders to review in build-weekly-review/scenario_queue.csv.
5 SKUs may run short before a receipt arrives. See build-weekly-review/purchase_plan.csv for receipt risk.
Review per-SKU lead times, shortages and quantities in build-weekly-review/lead_time_plan.csv.
Open build-weekly-review/index.html for the dashboard.
18 store-item rows. 66 EA due this week. Projected shortages during the protection window affect 16 of those rows.
Wrote build-weekly-review/weekly-plan.md.
```

The `run` warning counts store-item pairs projected to run short before an open receipt arrives. The weekly export counts each pair with a projected shortage over its lead time plus one review week, including shortages after the last receipt and for items with no open receipts.

| Supplier | Store | Item number | Decision | Suggested cases | This week due (EA by date) | First gap date | First gap (EA) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| V-BEV | W02 | 000577 | Test order | 2 | 2026-12-09 (48) | 2026-12-07 | 4 |

The handoff includes zero-order rows and holds. The dated projection spreads the weekly sales forecast evenly across seven days and credits receipts before sales on the due date. The first gap counts projected unmet sales in the first affected week, stopping at the next scheduled receipt if it arrives earlier. The projection uses current stock and open receipts. It leaves out the proposed order. Review gaps with the buyer and use the [live approval export](#build-and-export-the-live-plan) before ordering.

The Markdown file includes the batch settings above the table and leaves out empty columns. Choose a `.csv` filename for Excel and send the adjacent `.batch.txt` with it. The default CSV has the eight columns shown above. Import supplier, store and item identifiers as Text to retain leading zeros.

For a store handoff, pass `--store` with the exact `StoreCode` and keep the full batch item master. The table and console totals cover only that store, and the batch note or Markdown names it.

```sh
uv run --locked retail-forecast export-weekly-plan --snapshot build-weekly-review/snapshot.json \
  --item-master build-weekly-inputs/items.csv --store W02 --output build-weekly-review/W02.csv
```

```text
6 store-item rows. 48 EA due this week. Projected shortages during the protection window affect 6 of those rows.
Wrote build-weekly-review/W02.csv.
Wrote build-weekly-review/W02.batch.txt.
```

Pass `--include-eaches` when handing off the case-rounded order quantities to a team that works in eaches. `Suggested (EA)` shows `0` when no order is needed and is blank for holds or items outside the forecast.

```sh
uv run --locked retail-forecast export-weekly-plan --snapshot build-weekly-review/snapshot.json \
  --item-master build-weekly-inputs/items.csv --store W02 --include-eaches --output build-weekly-review/W02-eaches.csv
sed -n '1p; /,W02,000577,/p' build-weekly-review/W02-eaches.csv
```

```text
Supplier,Store,Item number,Decision,Suggested cases,Suggested (EA),This week due (EA by date),First gap date,First gap (EA)
V-BEV,W02,000577,Test order,2,12,2026-12-09 (48),2026-12-07,4
```

## Test lead time and cost assumptions

For a scenario, give the run its own output directory so the original remains available for comparison. You can use supplier lead times of one to four weeks and choose from the six ordering targets in `policy_frontier.csv`.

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

Compare PANTRY-LG in the [one-week lead example](../README.md#build-a-sample-purchase-plan) and this two-week lead example. The January 13 receipt brings 90 units and counts only when the protection window extends to three weeks.

| Supplier lead time | Protection window | Target stock | Open receipts counted | Suggested order |
| --- | --- | ---: | ---: | ---: |
| 1 week | 2 weeks | 204 | 5 | 187 |
| 2 weeks | 3 weeks | 294 | 95 | 187 |

Both runs start with 12 units on hand. The longer lead adds 90 units to the target and brings 90 more units of open receipts into the plan, so both runs suggest 187 units. If the extra receipts exceed the rise in target stock, a longer lead can reduce the suggested order.

Use `--holding-cost` for the cost in GBP to carry one unit of leftover stock for a week. Use `--shortage-cost` for the cost in GBP per unit of unmet sales.

`--service-quantile` sets the ordering target. `--planning-method buffered-mean` estimates sales over the protection window using the average weekly sales from the last four weeks. It adjusts that estimate using past forecast errors. The default, `forecast`, keeps the calibration winner for the current plan unless another model has a strictly lower all-SKU holdout WAPE. The historical replay compares the calibration winner and buffered mean at all six ordering targets, alongside the plain four-week average.

In `run_audit.json`, find the cheapest tested setting for each scenario under `replenishment.cost_sensitivity`. The scenarios change shortage costs, charge one more week for leftover stock, or change how much stock you start with.

## Use a different lead time for each SKU

Pass `--sku-lead-times` with the dated inventory and weekly sales files. Use `sku,lead_weeks` with one row per modeled SKU and a lead time of 1 to 4 whole weeks. Optional `StoreCode` and `ItemNo` columns carry the original store and item keys into the review file. The keys keep their leading zeros. In Excel, import identifier columns as Text to keep the zeros on numeric-only codes.

For a multi-store export, combine the store and item into a unique SKU such as `DEMO01-001200` in every planning input. Sum receipts for the same SKU and due week. The per-SKU lead time run accepts ISO dates, year/month/day and US month/day/year in input CSVs. Use Monday dates for weekly records and pass `--receipts-complete-as-of` in `YYYY-MM-DD` format.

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
| DEMO01 | 001200 | 2 | 79 | 164 | 187 |
| DEMO01 | 001201 | 1 | 15 | 15 | 57 |

Protection lasts through the lead time plus one review week. Each SKU counts open receipts before its own cutoff. In the CSV, `Short in first shortage week (units)` is the first weekly gap in the full protection period. With actual receipt dates, it stops at the next receipt if it arrives during that week and `First shortage date` shows the first affected day. `Cumulative shortage before new order arrives (units)` adds the projected gaps up to the day before the new order is due. Both use the weekly point forecast and saved receipts.

Find `review_weeks`, `planning_policy` and `service_quantile` under `replenishment` in `run_audit.json`. Blank stock or shortage cells indicate an unavailable count or projection. The review CSV omits columns with no values and includes the batch ID and expiry for live runs. Filter out `On hold` rows when reviewing orders. Use the [checked approval export](#build-and-export-the-live-plan) for the final approval queue.

## Read the output files

| File in the output directory | What to check |
| --- | --- |
| `index.html` | Open the offline dashboard for forecasts, order suggestions and policy comparisons. Download a CSV of the saved order plan from **SKU planning**. |
| `buyer_plan.csv` | Review one row per modeled SKU with stock on hand, receipts counted within the protection window, the next-week forecast, target stock, suggested order, status and a plain-language reason. Orders on hold are indicative. |
| `purchase_plan.csv` | Check target stock, suggested quantities, hold reasons and projected shortages, even for SKUs with zero units to order. |
| `order_ready.csv` | See eligible positive live orders with the run ID and UTC expiration. Generate a fresh CSV from the active run with `export-approval` before ordering. |
| `scenario_queue.csv` | See eligible positive quantities for historical or synthetic exercises. |
| `stock_exclusions.csv` | Reconcile inventory and inbound rows outside the modeled cohort. Each row records SKU, source, week, reason and units. |
| `cohort_exclusions.csv` | Check why each SKU was skipped, such as too few sales weeks, confirmed unavailability or the segment cap. |
| `policy_frontier.csv` | Compare the plain four-week mean and six buffered quantiles for each method. `pareto` marks a policy when improving one measure among the tested alternatives requires worsening another. |
| `metrics.csv` | Compare MASE, WAPE and realized interval coverage by model and segment. A blank metric indicates an undefined denominator. |
| `forecasts.csv` | Inspect the next-week point forecast and 90% interval for each model. Protection quantiles cover lead time plus one review week. |
| `backtest.parquet` | Check rolling test predictions against observed sales and identify the cases used to compute coverage. |
| `weekly_sales.parquet` | Trace the cleaned SKU-by-week sales panel. |
| `run_audit.json` | Check which input files the run used, screening counts, evaluation settings, forecast selection and calibration diagnostics. |
| `snapshot.json` | Start the API with the same inventory and forecast data as the dashboard. |
| `executive-summary.pdf` | Share a two-page plan and replay summary. Pass `--pdf` to generate it. |

`purchase_plan.csv` lists projected shortages before dated receipts in `pre_arrival_shortage_weeks`. Review these rows alongside the approval queue. Check the saved receipt dates and available stock to decide whether to follow up.

In `policy_frontier.csv`, compare lost-unit rate and holding cost across the tested settings. Lost-unit rate is the number of units the replay could not supply divided by the number of units sold in the original sales records. Stockout rate is the share of weeks with a shortage in the replay, counting each item separately. The 90% range in `forecasts.csv` covers one week of sales. The ordering target covers total sales over the supplier lead time plus one week between reviews.

The weekly range and stock buffer use past forecast errors. The tool compares each miss with how much that item's sales varied in the previous 13 weeks, then converts the result back to units for the item being planned. It starts with the item's demand segment and looks for at least 20 past errors. With the default 16-week window, this means a one-item segment needs a wider group for the weekly range. A shorter window or fewer completed protection windows can also affect larger groups.

The tool next tries items with similar sales frequency, combining the two regular-selling segments and keeping intermittent sellers together. If there are still fewer than 20 errors, it uses the entire catalog. With fewer than nine errors across the catalog, the weekly range uses the largest available scaled miss. Check the number of errors and the group used in `calibration_n` and `calibration_pool` in `forecasts.csv`. Ranges based on so few errors can cover weekly sales more or less often than the 90% target.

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
Observed coverage of the nominal 90% weekly interval for gradient_boosting was 93.8%.
The purchase plan uses trailing_mean at the 90% ordering quantile.
See build-summary/run_audit.json for input checks and run settings.
```

## Supply inventory and availability inputs

Prepare [dated stock and receipt files](#format-the-input-files). Use one stock row per SKU and one receipt row per SKU and due Monday. Sum multiple receipts for the same SKU and week. Reconcile receipts already due before measuring usable stock. Each modeled SKU with inbound needs a dated stock row.

Pass the stock file with `--inventory` and the complete list of open receipts with `--inbound`. Use `--receipts-complete-as-of` to confirm the list includes all outstanding receipts at review. Without confirmation, the order stays on hold. If no receipts have a positive quantity, replace `--inbound` and its file path with `--no-open-receipts` and keep `--receipts-complete-as-of`. Reconcile extra rows in `stock_exclusions.csv`.

Inbound due within the [protection window](#buying-terms) reduces the suggested order. A `due_week` receipt must be due after the review Monday. An `expected_date` receipt may still be open on the review Monday. Both dates appear in the dashboard and API. The plan lists later receipts in `inbound_after_protection`. Items omitted from the inventory file use the rounded-up prior four-week sales average as assumed on-hand, with zero inbound.

`run_audit.json` records a checksum for each submitted CSV. A checksum is a code based on the file's contents. Use it to check which files the run used.

The plan keeps `qualifying_receipts` and `later_receipts` as dated lists. Inside the protection window it repeats the current weekly point forecast and flags shortages before a future arrival. Weekly receipts are applied at the start of the due Monday. [Actual arrival dates](#plan-with-actual-arrival-dates) use a daily estimate. The projection uses saved stock and receives no new proposed order. It can warn even when the aggregate position produces zero units to order. In a live run, any positive receipt for a SKU absent from the sales file holds the whole approval queue. Correct the code or reconcile and refresh the sales and receipt ledgers, then rerun. Receipts for known sales SKUs excluded from modeling are listed separately and do not cause that hold.

Run the [sample purchase plan](../README.md#build-a-sample-purchase-plan) to try dated stock and receipts. The review is December 30, 2024. With the default one-week lead, the January 6 receipt counts. January 13 is the first day after the protection window. The suggested quantity is target stock minus on-hand stock and eligible inbound, with a minimum of zero. The review flag appears after eight consecutive weeks without recorded sales and includes the last week with a sale.

The historical example writes a 187-unit suggestion for PANTRY-LG to `scenario_queue.csv`. To enter that queue, an item needs a dated stock count and confirmed receipts. Resolve any sales activity hold first. The tool needs at least four past review dates with sales recorded for the full protection window. A higher ordering target can require more sales history. If a check fails, the order goes on hold and the suggestion stays visible. An eligible item with a zero quantity shows **No order needed** and stays out of both queues. See the [approval rules](../METHODOLOGY.md#weekly-buying-replay).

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
PANTRY-LG,187,24,150,192
PANTRY-SM,42,12,53,60
STORAGE-A,16,1,0,16
STORAGE-B,12,1,0,12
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
PANTRY-LG,2024-12-30,187,2024-12-30,2025-01-06,79,shortage_before_receipt
PANTRY-SM,2024-12-30,57,2024-12-30,,15,shortage_no_receipt
```

## Run the current week's approval queue

Use `--live` with retailer sales through the latest completed Monday-to-Sunday week. The next forecast and dated stock must be for the review Monday in the business timezone. Supply the buyer's IANA timezone, planning method, quantile and holding and shortage rates explicitly. The audit saves those choices. The batch calculates when the week starts and expires, both as UTC timestamps. The API, dashboard and approval export use the same timestamps. The dashboard puts orders on hold when the approval window ends.

Supply `--live-availability` with the `sku,week,status` columns. For each modeled SKU, use `available` for each of the last four completed weeks only when you have verified the item was available for sale throughout that week. Use `unavailable` for a known interruption. Missing or unavailable weeks hold approval for that SKU under `unverified_availability`. These records preserve the SKU and its indicative quantity for investigation. The separate `--availability` file excludes entire SKUs with confirmed unavailable periods from the modeling cohort.

Use `--activity-dispositions inputs/activity.csv` to record a buyer decision on a modeled SKU flagged after eight weeks without sales. The CSV uses `sku,as_of,decision,reason`. Set `as_of` to this run's review Monday, use `confirm_active` or `keep_on_hold`, and record the reason. Confirming an item active clears its activity hold for that review. Each other approval condition still applies. The plan, API and audit retain the original activity flag and the decision.

### Build and export the live plan

The preparation script creates the input CSVs in `build-buyer-inputs` and prints the current Vancouver review Monday. Save that date for `--receipts-complete-as-of`. The example makes 72 weeks of synthetic sales for eight items at three cafes. It also sets stock and availability for the review week and rolls nine open PO lines into eight inbound rows.

```bash
mkdir -p build-buyer-inputs
uv run --locked python examples/prepare_buyer_example.py build-buyer-inputs > build-buyer-inputs/review-week.txt
read -r REVIEW_MONDAY < build-buyer-inputs/review-week.txt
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

Run the export just before buyer review. Pass the buyer's current output directory with `--active-output` and use the `snapshot.json` in that directory. Each successful live build gets a unique `run_id` and replaces the previous build as the one to review, even during the same week. Use a checked file only while its run is active and before its `approval_expires_at` time. The dashboard status is advisory because its offline copy cannot detect later builds. The export exits with code 1 for a copied or superseded batch, a stale or future-dated snapshot, a historical snapshot, or a live ledger still needing reconciliation. If an export with `--output` fails, the previous CSV stays in place. Wait for a successful export before ordering. Confirm supplier timing, pack sizes and minimums before placing an order.

### Make a buyer worksheet by supplier

Run the [sample live build](#build-and-export-the-live-plan) to create `build-buyer/snapshot.json` and use the [bundled item master](../examples/buyer_items.csv) for the export. Case sizes are eaches (EA) per case.

For a batch made with `prepare-weekly-inputs`, pass its `items.csv` to `--item-master`. If you make this file yourself, use a UTF-8 CSV with `SKU,StoreCode,ItemNo,VendorCode,UnitsPerCase`. Use the batch key in `SKU` and your original store, item and supplier codes in the other columns. Each ready SKU needs one row and a case size that matches the batch's ordering constraints. A batch without pack constraints uses one unit per case.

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

### Price a buyer worksheet

Fill in **Actual cases** on the checked buyer worksheet. Use `0` to cancel a line. Keep the worksheet's original `.batch.txt` beside it. If you rename the worksheet, pass the original note with `--batch-note`. Keep supplier, store and item codes as Text when importing or saving in Excel.

Use the item master with `StoreCode,ItemNo,VendorCode,UnitsPerCase,CaseCostCAD`. Supply `VendorCode,MinimumOrderCAD` with one row per supplier. Use `0` for a supplier with no minimum. The draft prices the confirmed cases in CAD before tax and freight. It checks the supplier minimum separately at each store with cases to order.

These [example files](../examples/order-draft/) are synthetic. The buyer cuts the oat drink from five cases to four and cancels the rolled oats.

```sh
uv run --locked retail-forecast export-order-draft --worksheet examples/order-draft/buyer-edits.csv \
  --item-master examples/order-draft/items.csv --supplier-minimums examples/order-draft/supplier-minimums.csv \
  --output order-draft.csv
```

```text
3 lines to order for CAD 358.20. 1 total below its supplier minimum.
Wrote order-draft.csv.
```

```csv
Batch ID,Supplier,Store,Item number,Actual cases,Actual (EA),Amount (CAD),Minimum (CAD),Below minimum (CAD),Subtotal (CAD)
DEMO-2026-12-07,00018,001,002410,4,48,98.40,,,
DEMO-2026-12-07,00018,001,002411,2,12,152.10,,,
DEMO-2026-12-07,00018,001,,,,,250.00,0.00,250.50
DEMO-2026-12-07,00018,004,002412,3,72,107.70,,,
DEMO-2026-12-07,00018,004,002413,0,0,0.00,,,
DEMO-2026-12-07,00018,004,,,,,250.00,142.30,107.70
```

Sum **Amount (CAD)** to get the full order value. **Subtotal (CAD)** shows the total for that supplier and store on the row with a blank item number. Choose a `.md` output for a meeting table with the batch note details above it. Use the draft for budget review and follow the live approval steps before placing orders.

Use `--include-notes` to include the worksheet's notes on ordered and cancelled items, with blank notes on subtotals. Quote input notes with intentional leading spaces, and expect a leading apostrophe in the CSV for notes that could be read as spreadsheet formulas.

```sh
uv run --locked retail-forecast export-order-draft --include-notes \
  --worksheet examples/order-draft/buyer-edits.csv --item-master examples/order-draft/items.csv \
  --supplier-minimums examples/order-draft/supplier-minimums.csv --output order-draft.csv
grep ',002413,' order-draft.csv
```

```text
3 lines to order for CAD 358.20. 1 total below its supplier minimum.
Wrote order-draft.csv.
DEMO-2026-12-07,00018,004,002413,0,0,0.00,,,,Cancelled
```

For French Canadian prices, use `--money-locale fr-CA` for both CAD input columns. Keep the CSV comma-delimited, quote values with a decimal comma, and use consistent three-digit space groups when grouping amounts. The draft still writes decimal points.

```sh
prices="$(mktemp -d)"
cat > "$prices/items.csv" <<'CSV'
StoreCode,ItemNo,VendorCode,UnitsPerCase,CaseCostCAD
001,002410,00018,12,"24,60"
001,002411,00018,6,"76,05"
004,002412,00018,24,"35,90"
004,002413,00018,12,"61,20"
CSV
printf 'VendorCode,MinimumOrderCAD\n00018,"250,00"\n' > "$prices/minimums.csv"
uv run --locked retail-forecast export-order-draft --money-locale fr-CA \
  --worksheet examples/order-draft/buyer-edits.csv --item-master "$prices/items.csv" \
  --supplier-minimums "$prices/minimums.csv" --output "$prices/order-draft.csv"
```

### Find open POs to chase

Run the [sample live build](#build-and-export-the-live-plan) to create `build-buyer/lead_time_plan.csv` and `build-buyer-inputs/open-pos.csv`. For your own batch, run [with `--sku-lead-times`](#use-a-different-lead-time-for-each-sku) and include `StoreCode` and `ItemNo` in the lead time input. Use the resulting `lead_time_plan.csv` and the original, line-level PO ledger from the same review date.

The ledger uses `StoreCode,ItemNo,PONumber,VendorCode,ExpectedDate,OpenEA`. This export also accepts `Branch Code` for `StoreCode`, `Open Qty` for `OpenEA` in eaches, and `ExpectedWeek` for `ExpectedDate`. Confirm missing arrival dates in the source PO. Use ISO dates, `YYYY/MM/DD` or `MM/DD/YYYY`. A weekly plan matches the next receipt week. A plan with actual receipt dates matches the next receipt day and shows the first day of the gap. Both show the original ETA from the PO ledger.

Include `POLine` or its alias `Line No.` to carry the source identifier into `PO line` for the matched purchases. In Excel, import that column as Text along with the other identifiers.

```sh
uv run --locked retail-forecast export-po-followup --shortages build-buyer/lead_time_plan.csv \
  --open-pos build-buyer-inputs/open-pos.csv --output build-buyer/po-followup.csv
```

```text
2 PO lines to chase. 1 shortage without a matching PO.
Wrote build-buyer/po-followup.csv.
Wrote build-buyer/po-followup.batch.txt.
```

The list shows the first gap before a new order is due. Keep the `.batch.txt` next to the CSV for the review date, units and source files. In Excel, import supplier, store, item and PO identifiers as Text to keep leading zeros. In the December 7, 2026 example, the table contains these rows.

```csv
Supplier,Store,Item number,Action,First shortage week,Shortage (EA),PO number,Expected arrival,Open (EA)
DEMO-PACK,CAFE01,001200,Chase PO,2026-12-07,40,PO00081,2026-12-14,24
DEMO-PACK,CAFE01,001200,Chase PO,2026-12-07,,PO00082,2026-12-14,24
,CAFE02,001201,No open PO,2026-12-07,12,,,
```

The shortage quantity covers the first affected week and stops before the next receipt. It appears on the first row for each store and item. Each matching PO keeps its own open quantity. **Check PO ledger** means the plan and the supplied ledger need to be checked together. The same export with a `.md` suffix writes the table for review notes.

Add `--item-master examples/buyer_items.csv` to the command above to fill in the supplier for the `CAFE02/001201` gap from the item master. For your own exports, use a master with `StoreCode,ItemNo,VendorCode`. A matched line keeps the supplier from the PO. With the master supplied, the table groups by supplier and puts earlier gaps first within each group.

After building the [dated example](#plan-with-actual-arrival-dates), run this command to list all four PO lines to chase, including the Wednesday receipt.

```sh
uv run --locked retail-forecast export-po-followup --shortages build-weekly-review/lead_time_plan.csv \
  --open-pos examples/weekly-buy/open-pos.csv --item-master examples/weekly-buy/items.csv \
  --output build-weekly-review/po-followup.csv
```

```text
4 PO lines to chase. 0 shortages without a matching PO.
Wrote build-weekly-review/po-followup.csv.
Wrote build-weekly-review/po-followup.batch.txt.
```

```csv
Supplier,Store,Item number,Action,First shortage date,Shortage (EA),PO number,Expected arrival,Open (EA)
V-BEV,W02,000577,Chase PO,2026-12-07,4,001799,2026-12-09,48
V-DRY,W01,000418,Chase PO,2026-12-09,16,001780,2026-12-16,6
V-DRY,W01,000418,Chase PO,2026-12-09,,001781,2026-12-16,24
V-PACK,W02,000702,Chase PO,2026-12-08,30,001795,2026-12-14,36
```

To reproduce the split PO, use `--open-pos examples/weekly-buy/business-central-open-pos.csv` in the [preparation command](#prepare-a-weekly-buying-batch), repeat the [dated forecast](#plan-with-actual-arrival-dates), then use that same `--open-pos` file in the follow-up command above. The preparer reports `Open POs: 2 lines and 24 EA in, 1 receipt row and 24 EA out.` The follow-up keeps both lines for the supplier call.

```csv
Supplier,Store,Item number,Action,First shortage date,Shortage (EA),PO number,PO line,Expected arrival,Open (EA)
V-DRY,W01,000418,Chase PO,2026-12-09,16,001781,10000,2026-12-16,12
V-DRY,W01,000418,Chase PO,2026-12-09,,001781,20000,2026-12-16,12
```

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

Start the API with the output directory's `snapshot.json` to see new data after each successful build in that directory. If you start it directly from a saved live run's own directory, the API keeps serving that run. Its orders go on hold when a newer build replaces it. The static dashboard opens directly from the output directory's `index.html`. The published-demo entry point is `docs/index.html` and can be hosted on GitHub Pages as static content.

In the dashboard, enter on-hand and eligible inbound counts at the displayed review date to try an order. Use **Reset** to restore saved values. When you switch items, the item starts with its saved values. The API marks overrides as scenario inventory and retains the saved source, stock date and activity review information. What-if quantities are for review only. **Download saved order plan (CSV)** includes all items with their saved quantities and statuses. For buyer approval, use the [checked live export](#build-and-export-the-live-plan).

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

See how the [rolling test and calibration](../METHODOLOGY.md#forecast-and-uncertainty) score each model and how the [buying replay](../METHODOLOGY.md#weekly-buying-replay) measures holding cost and unmet sales. The [public benchmark tables](details.md#results-from-the-public-data-run) show how the models and policies compare on the same data.

## Planning limits

An out-of-stock week can look like a quiet week in the sales data. Use [verified availability](#screen-verified-stockouts) to screen affected SKUs. Coverage is measured across SKUs and weeks and can vary by SKU.

Replay costs are examples. Actual savings depend on your costs, lead times and pack sizes. Historical runs write test orders. Use current stock and verified availability for a [checked live export](#build-and-export-the-live-plan).

## Recover a failed run

- For an interrupted first download, rerun with the same `--cache` directory to reuse the verified cache or continue the partial download. A checksum mismatch calls for checking the published source and the recorded digest.
- For an inventory upload error, check the header, SKU membership in the modeled catalog, duplicate rows, and whole-unit quantities. For availability input, check the Monday date labels.
- If a build fails, the previous results stay in place. Use macOS or Linux.
- Run `uv run --locked pytest -q` to check the local installation. After building the [sample purchase plan](../README.md#build-a-sample-purchase-plan), run `uv run --locked python scripts/check_outputs.py build-pilot` to check that the plan, queues, dashboard and API agree.

## For maintainers

Each build saves a complete batch under `build/.runs/`. When the build finishes, it atomically replaces the `build/current` symbolic link. Paths such as `build/index.html` follow that link. The output filesystem must support symbolic links.

When copying multiple outputs while a build may run again, resolve `build/current` once and copy each file from that run directory. Keep the active and previous successful batches until you have checked the replacement. Archive older runs for as long as your buying records require. Once readers and builds have stopped, remove superseded directories outside the retention period. Keep the directory that `build/current` points to.
