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

The four-SKU example is synthetic. Replace its path with a private CSV for a pilot. Use exactly `sku,week,units`. A SKU starts with a letter or digit and may contain up to 40 ASCII letters, digits, dots, underscores or hyphens in total. Codes are normalized to uppercase. Each week must be a Monday in `YYYY-MM-DD`, and units are nonnegative whole counts of at most nine digits. Include a row for every SKU on every consecutive Monday and write explicit zeros. Always end with the last fully observed week. The next Monday is the forecast date.

Default settings require at least 48 full weeks, including 16 before calibration, 16 for calibration and 16 for the test. Shorter pilots can change both evaluation windows with `--calibration-weeks` and `--test-weeks`. SKU selection uses the initial training weeks. A SKU needs sales in the first eight training weeks and at least six positive training weeks. Check the retained cohort in `purchase_plan.csv`. For more history and steadier annual comparisons, supply at least 52 weeks before calibration and test.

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

Cost flags use GBP per ending unit-week of inventory and GBP per unmet unit of sales, respectively. These values change the replay cost totals. `--service-quantile` selects the purchase plan policy. Each run evaluates the plain four-week mean and all six quantiles for both forecast methods. Under `replenishment.cost_sensitivity`, compare the cheapest tested settings after repricing shortages, charging one additional week for ending on-hand, or replaying from changed opening stock.

## Review and export

| File in `build/` | What to check |
| --- | --- |
| `index.html` | Open in a browser for model comparisons, the holding cost versus lost-units frontier, dated SKU history, and order recommendations. |
| `purchase_plan.csv` | Check `inventory_source`, `on_hand`, `on_order`, `target_stock`, and `order_quantity` for each SKU before using the quantity. |
| `policy_frontier.csv` | Compare the plain four-week mean with its six buffered quantiles and the selected forecasting model's six buffered quantiles. `pareto` marks a policy when improving one measure among the tested alternatives requires worsening the other. |
| `metrics.csv` | Compare MASE, WAPE, and realized prediction interval coverage by model and demand segment. A blank metric indicates an undefined denominator. |
| `forecasts.csv` | Inspect the next-week point estimate and 90% prediction interval for each model. Protection quantiles for the selected model cover supplier lead time plus one review week. |
| `backtest.parquet` | Audit the rolling test predictions against matched observed sales and identify the cases used to compute coverage. |
| `weekly_sales.parquet` | Trace the cleaned, dense SKU-by-week sales panel used by forecasts and the replay. |
| `run_audit.json` | Check source checksum, screening counts, training and test settings, forecast selection, and protection-quantile calibration diagnostics. |
| `snapshot.json` | Start the API with the same snapshot consumed by the dashboard. It includes inventory inputs for the recommendations. |
| `executive-summary.pdf` | Share the two-page client readout and its simulation assumptions. |

Start the frontier review with both lost-unit rate and holding cost. The lost-unit rate divides unmet units by observed sales units. The stockout rate counts the fraction of SKU-weeks with any unmet units. A model's 90% interval coverage reflects weekly forecasts in this replay. The buying quantile is a separate setting for cumulative protection demand. Use the empirical results to assess service under each setting.

## Supply inventory and availability inputs

For an inventory scenario, use a CSV with exactly `sku,on_hand,on_order`. Use a unique modeled SKU per row and nonnegative whole quantities with up to nine digits. Record on-hand units available at the Monday review and outstanding units expected in the ordering pipeline. Match the inventory date to the forecast origin printed by the run. A row in the file is labeled `provided`. For each omitted SKU, the demo assumes on-hand stock equal to the prior four weeks' average observed sales rounded up, with zero on order. Such rows are labeled `assumed`.

```bash
uv run --locked retail-forecast run \
  --output build-inventory \
  --inventory inputs/inventory.csv
```

For the weekly order-up-to policy, the reorder threshold and target stock have the same value. Order when inventory position falls below the target. The recommended quantity is `max(0, target_stock - on_hand - on_order)`. Confirm supplier lead times, pending arrivals, and any pack-size or minimum-quantity constraints with the buying team before converting the resulting CSV into purchase orders.

The source records observed transactions. A zero-sales week has unknown availability unless it is independently verified. Enter confirmed unavailable SKU-weeks in a separate CSV with exactly `sku,week`. Week values are Mondays in `YYYY-MM-DD` format. The run quarantines a selected SKU if any of its modeled weeks is listed. Check `preparation.quarantined_skus` in the audit and compare scenarios with the same cohort.

```bash
uv run --locked retail-forecast run \
  --output build-screened \
  --availability inputs/availability.csv
```

Keep inventory files, internal availability files, and derived custom snapshots in the buyer's approved workspace. Publish the source-only demo dashboard.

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

In the dashboard, enter on-hand and inbound counts to try an order and use **Reset to snapshot** to restore the saved values. When you switch items, the new item starts with its snapshot values. The API supports the same what-if calculation through the two query counts.

## Run the same snapshot in Docker

Build the image and mount separate host directories for results and the verified source cache.

```bash
mkdir -p build .cache/data
docker build -t retail-forecast .
docker run --rm \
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

On systems where the mounted directories require your host identity, add `-u "$(id -u):$(id -g)"` to the `docker run` arguments. Use the health and SKU checks above against the container.

## Recover a failed run

- For an interrupted first download, rerun with the same `--cache` directory to reuse the verified cache or continue the partial download. A checksum mismatch calls for checking the published source and the recorded digest.
- For an inventory upload error, check the header, SKU membership in the modeled catalog, duplicate rows, and whole-unit quantities. For availability input, check the Monday date labels.
- Release artifacts are written as a complete generation under `build/.runs/`. The atomic `build/current` symlink switches readers to the new run after generation finishes. Familiar paths such as `build/index.html` follow that pointer. Use a macOS or Linux output filesystem that supports symbolic links.
- When copying several outputs together while the batch may run again, resolve `build/current` once and read each file from that specific run directory. Previous runs are kept for inspection and can be removed once readers have finished with them. A failed rerun leaves the active generation in place.
- Run `uv run --locked pytest -q` to check the local installation. After rebuilding the default public demo, run `uv run --locked python scripts/check_outputs.py build --compare-release` to compare its metrics, replay and embedded dashboard data with this release.
