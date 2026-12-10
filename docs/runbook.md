# Analyst runbook

Rebuild the historical demand forecasts, evaluate buying policies, and hand the buying team a dated purchase plan. Run these commands from the repository root with `uv` and Python 3.11 or 3.12.

## Build a snapshot

```bash
uv sync --locked
uv run --locked retail-forecast run
```

The first run downloads the public UCI Online Retail II archive into `.cache/data/` and verifies its SHA-256 digest. Later runs reuse the verified archive. Each Monday label denotes one complete Monday-to-Sunday sales week. The purchase plan applies to the next Monday in that historical series. Find the date and run settings in `build/run_audit.json` under `replenishment`.

## Pilot on retailer weekly sales

```bash
uv run --locked retail-forecast run \
  --weekly-sales examples/weekly_sales.csv \
  --output build-pilot
```

The four-SKU example is synthetic. Replace its path with a private CSV for a pilot. Include `sku,week,units`. CSV readers match required headers without regard to case or surrounding spaces and ignore extra named columns. A SKU starts with a letter or digit and may contain up to 40 ASCII letters, digits, dots, underscores or hyphens in total. Codes are normalized to uppercase. Each week must be a Monday in `YYYY-MM-DD`, and units are nonnegative whole counts of at most nine digits. Include a row for every SKU on every consecutive Monday. Fill in missing counts and write zero for observed weeks without sales. Always end with the last fully observed week. The next Monday is the forecast date.

Default settings require at least 48 full weeks, including 16 before calibration, 16 for calibration and 16 for the test. Both evaluation windows have a four-week minimum. Calibration must also cover lead time plus one review week, so a four-week lead needs at least five calibration weeks. SKU selection requires at least one sale in the first eight training weeks and at least six positive training weeks. By default the pilot retains up to 80 eligible SKUs per segment. Set `--skus-per-segment` to change the cap. Check the retained cohort in `purchase_plan.csv` and every excluded SKU with its reason in `cohort_exclusions.csv`. For steadier annual comparisons, supply at least 52 weeks before calibration and test.

The pilot reads the CSV without contacting UCI and includes its checksum in the audit. Use a separate output directory for each private scenario and keep it out of published demo assets.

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
| `executive-summary.pdf` | Share the two-page client readout and its simulation assumptions. |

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

The historical example writes `PANTRY-LG,2024-12-30,361` to `scenario_queue.csv`. The eligibility rule requires dated stock, verified receipts, no activity hold and sufficient protection calibration. The selected policy needs at least four distinct settled origins. For `n` residuals at target probability `q`, the rank `ceil((n + 1) * q)` must fit within the pool. The advisory calculation remains visible when a check fails. An eligible zero calculation is labeled No order needed and is absent from both exports.

The source records observed transactions. A zero-sales week has unknown availability unless it is independently verified. Enter confirmed unavailable SKU-weeks in a separate CSV with the `sku,week` columns. Use known sales SKUs and Mondays within the full sales calendar. The batch names unrecognized codes or dates outside that calendar. The whole-calendar exclusion is recorded as retrospective in the audit. Check `preparation.quarantined_skus` and compare scenarios with the same cohort.

```bash
uv run --locked retail-forecast run \
  --output build-screened \
  --availability inputs/availability.csv
```

Keep inventory files, internal availability files, and derived custom snapshots in the buyer's approved workspace. Publish the source-only demo dashboard.

## Run the current week's approval queue

Use `--live` with retailer sales through the latest completed Monday-to-Sunday week. The next forecast and dated stock must be for the review Monday in the business timezone. Supply the buyer's IANA timezone, planning method, quantile and holding and shortage rates explicitly. The audit saves those choices. The batch calculates when the week starts and expires, both as UTC timestamps. The API, dashboard and approval export use the same timestamps. The dashboard updates at expiration, on focus or when it becomes visible.

Supply `--live-availability` with the `sku,week,status` columns. For each modeled SKU, use `available` for each of the last four completed weeks only when you have verified the item was available for sale throughout that week. Use `unavailable` for a known interruption. Missing or unavailable weeks hold approval for that SKU under `unverified_availability`. These records preserve the SKU and its indicative quantity for investigation. The separate `--availability` file excludes entire SKUs with confirmed unavailable periods from the modeling cohort.

Use `--activity-dispositions inputs/activity.csv` to record a buyer decision on a modeled SKU flagged after eight weeks without sales. The CSV uses `sku,as_of,decision,reason`. Set `as_of` to this run's review Monday, use `confirm_active` or `keep_on_hold`, and record the reason. Confirming an item active clears its activity hold for that review. Each other approval condition still applies. The plan, API and audit retain the original activity flag and the decision.

```bash
REVIEW_MONDAY=YYYY-MM-DD  # Replace with the same review date as the inventory file.
uv run --locked retail-forecast run --live --business-timezone Europe/London \
  --weekly-sales inputs/current-sales.csv --output build-live \
  --inventory inputs/current-stock.csv --inbound inputs/open-receipts.csv \
  --receipts-complete-as-of "$REVIEW_MONDAY" --live-availability inputs/current-availability.csv \
  --planning-method buffered-mean --service-quantile 0.90 --holding-cost 0.08 --shortage-cost 1.50

uv run --locked retail-forecast export-approval --snapshot build-live/snapshot.json \
  --output build-live/current-buyer-approval.csv
```

Run the export just before buyer review and always use the active build's `snapshot.json` alias. Each successful live build has a unique `run_id` and supersedes the previous build even during the same review week. Use a checked file only while its run is active and before its `approval_expires_at` time. The dashboard status is advisory because its offline copy cannot detect later builds. An archived, stale, future-dated or historical snapshot, or a live ledger still needing reconciliation, fails the export. With `--output`, the CLI stages the CSV next to its destination and replaces the prior file only after validation succeeds. An older file left after a failed export is a record of its original run. Confirm supplier timing, pack sizes and minimums before placing an order.

## Freeze and evaluate an unseen retailer block

Prepare a historical sales file with the usual `sku,week,units` schema. For this protocol, prepare separate availability ledgers with `sku,week,status` and an explicit `available` or `unavailable` status. Every modeled SKU-week needs verified coverage. A censored frozen-cohort block stops evaluation so results keep the original cohort.

Before opening the later sales file, set costs, the candidate, the incumbent and both success thresholds. Preserve the printed manifest fingerprint in a separate, independently dated validation record. Supply opening stock on the first holdout Monday for every frozen SKU and the complete outstanding receipt ledger with each due Monday. These files use the same columns as the batch's inventory and inbound files. Here a header-only opening receipt file declares zero outstanding receipts. The freeze records both input fingerprints and the balances and arrival weeks used for replay. This synthetic exercise uses 60 units of opening stock and 35 dated receipt units. Its Buffered Q85 candidate is paired with Forecast Q85 and with the separate Forecast Q90 incumbent. The thresholds are 5% minimum relative modeled cost improvement and a 10% maximum simulated unmet-sales rate. On a repeat run use a new output directory.

```bash
mkdir -p build-validation
uv run --locked python scripts/prospective_pilot.py freeze \
  --history examples/prospective/history.csv \
  --history-availability examples/prospective/history-availability.csv \
  --manifest build-validation/pilot.json --calibration-weeks 8 --test-weeks 4 \
  --policy buffered_baseline --service-quantile 0.85 \
  --opening-stock examples/prospective/opening-stock.csv \
  --opening-inbound examples/prospective/opening-inbound.csv \
  --incumbent-policy forecast --incumbent-quantile 0.90 \
  --minimum-cost-improvement 0.05 --maximum-unmet-unit-rate 0.10
```

After the frozen block has closed, set `PILOT_FINGERPRINT` to the retained digest and evaluate the separate sales and availability files.

```bash
uv run --locked python scripts/prospective_pilot.py evaluate \
  --manifest build-validation/pilot.json --fingerprint "$PILOT_FINGERPRINT" \
  --history examples/prospective/history.csv \
  --history-availability examples/prospective/history-availability.csv \
  --holdout examples/prospective/holdout.csv \
  --holdout-availability examples/prospective/holdout-availability.csv \
  --output build-validation/results.json
```

Evaluation checks the frozen code, dependency versions and history hashes. The JSON reports paired WAPE, protection-window pinball loss, simulated unmet sales units, modeled cost and paired weekly difference ranges. These ranges describe the evaluated weeks. Read `decision.status` for the threshold outcome against the same-quantile comparator and `incumbent_decision.status` for the outcome against the incumbent. Both pass in the synthetic example. Buffered Q85 costs GBP 14.00 with zero simulated unmet units out of 120 observed. Forecast Q85 costs GBP 41.96 with 22 unmet and Forecast Q90 costs GBP 32.02 with 15 unmet. Thirty of the 35 opening receipt units are due after the trial. For a retailer trial, supply retailer CSVs, independently verify availability and keep the simulation and the recorded operational service outcome with the pilot record.

Keep retailer manifests in the buyer's private workspace because they contain SKU-level balances and receipt dates. The manifest includes the machine's UTC freeze timestamp. For evidence that the freeze predates opening the holdout, retain the printed digest in the independently dated validation record.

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

## Recover a failed run

- For an interrupted first download, rerun with the same `--cache` directory to reuse the verified cache or continue the partial download. A checksum mismatch calls for checking the published source and the recorded digest.
- For an inventory upload error, check the header, SKU membership in the modeled catalog, duplicate rows, and whole-unit quantities. For availability input, check the Monday date labels.
- Release artifacts are written as a complete generation under `build/.runs/`. The atomic `build/current` symlink switches readers to the new run after generation finishes. Familiar paths such as `build/index.html` follow that pointer. Use a macOS or Linux output filesystem that supports symbolic links.
- When copying several outputs together while the batch may run again, resolve `build/current` once and read each file from that specific run directory. Previous runs are kept for inspection and can be removed once readers have finished with them. A failed rerun leaves the active generation in place.
- Run `uv run --locked pytest -q` to check the local installation. After rebuilding the default public demo, run `uv run --locked python scripts/check_outputs.py build --compare-release` to compare its metrics, replay, audit JSON, PDF text and embedded dashboard data with this release.
