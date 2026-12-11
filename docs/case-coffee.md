# Forecast drinks for a coffee vending machine

A vending operator wants to know how many drinks of each type may sell next week.
[Coffee Sales, release 21](https://www.kaggle.com/datasets/ihelon/coffee-sales) records purchases from a vending machine. It was downloaded on 2026-12-10 under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
The [prepared input](../examples/coffee-weekly.csv) counts 3,608 drinks across 55 Monday–Sunday weeks.

## Prepare the input

Run this from the cloned repository. Use `index_1.csv` for the full date range.
Each row counts as one drink. Drop the partial first week. A zero means no purchase was recorded for that drink that week.

```sh
curl -fL 'https://www.kaggle.com/api/v1/datasets/download/ihelon/coffee-sales?datasetVersionNumber=21' -o coffee.zip
unzip -p coffee.zip index_1.csv > coffee-daily.csv
uv run --locked python - <<'PY'
import pandas as pd
sales = pd.read_csv('coffee-daily.csv', usecols=['date', 'coffee_name'], parse_dates=['date'])
weeks = pd.date_range('2024-03-04', '2025-03-17', freq='W-MON')
sales['week'] = sales.date.dt.to_period('W-SUN').dt.start_time
sales['sku'] = sales.coffee_name.str.upper().str.replace(' ', '-', regex=False)
counts = sales[sales.week.isin(weeks)].groupby(['sku', 'week']).size()
grid = pd.MultiIndex.from_product([sorted(counts.index.unique('sku')), weeks], names=['sku', 'week'])
counts.reindex(grid, fill_value=0).rename('units').to_csv('coffee-weekly.csv')
PY
```

## Run the forecast

Run the forecast using the bundled `examples/coffee-weekly.csv`. To use your own prepared copy, use `coffee-weekly.csv` from the steps above.

The README command writes to `build/`. This example uses `--output build-coffee` to save the coffee forecast separately.

```sh
uv run --locked retail-forecast run --weekly-sales examples/coffee-weekly.csv --output build-coffee --details
awk -F, 'NR==1 || ($1=="AMERICANO" && $4=="trailing_mean")' build-coffee/forecasts.csv | cut -d, -f1-2,4-7
awk -F, 'NR==1 || ($2=="all" && ($1=="gradient_boosting" || $1=="trailing_mean"))' build-coffee/metrics.csv | cut -d, -f1-5
```

```text
Historical run for the week of 2025-03-24.
0 test orders to review in build-coffee/scenario_queue.csv.
8 SKUs are on hold because no stock counts were supplied. See build-coffee/forecasts.csv for unit forecasts.
Review the buyer plan in build-coffee/buyer_plan.csv.
Open build-coffee/index.html for the dashboard.
Modeled 8 SKUs. Rolling test from 2024-12-02 to 2025-03-17.
Observed coverage of the nominal 90% weekly interval for gradient_boosting was 88.3%.
The purchase plan uses trailing_mean at the 85% ordering quantile.
See build-coffee/run_audit.json for input checks and run settings.
sku,week,model,point,lower,upper
AMERICANO,2025-03-24,trailing_mean,31.75,4.672414839,58.82758516
model,segment,n,observed_units,wape
gradient_boosting,all,128,1188,0.3872950951
trailing_mean,all,128,1188,0.3648989899
```

Read `point` as the forecast in drinks. The coverage line reports gradient boosting, which won the earlier calibration comparison. The purchase plan uses the four-week average because it had the lowest WAPE across the later test weeks.
WAPE is total absolute error divided by total drinks sold.
The data give no stock counts, receipts, recipes or machine uptime. They cannot establish how many drinks were lost to stockouts or how much to buy.
