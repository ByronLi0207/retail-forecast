# Forecast weekly US fuel demand

A fuel distributor's planner wants a first look at next week's national demand for each fuel.
The US Energy Information Administration (EIA) publishes weekly "product supplied" for petroleum products. Product supplied measures fuel leaving primary supply, so it stands in for consumption.
The figures come from the [Weekly Supply Estimates](https://www.eia.gov/dnav/pet/pet_sum_sndw_dcus_nus_w.htm), table "Product Supplied". EIA data are US government works in the public domain; EIA asks users to cite it as the source ([copyright and reuse](https://www.eia.gov/about/copyrights_reuse.php)). The file was downloaded on 2026-12-11. The [prepared input](../examples/fuel-weekly.csv) has 6 fuels across 157 weeks, from the week of 2023-12-04 to the week of 2026-11-30.

## Prepare the input

Run this from the cloned repository. The download is a 2.3 MB Excel file. EIA weeks end on Friday. The script labels each week with the Monday four days earlier. Units are thousand barrels per day, already whole numbers. The total for all products is left out. EIA revises recent weeks, so a later download may differ slightly from the bundled file.

```sh
curl -fL https://www.eia.gov/dnav/pet/xls/PET_SUM_SNDW_DCUS_NUS_W.xls -o sndw.xls
uv run --locked python - <<'PY'
import pandas as pd
names = {'Gasoline': 'GASOLINE', 'Jet Fuel': 'JET-FUEL', 'Distillate': 'DISTILLATE',
         'Residual': 'RESIDUAL', 'Propane': 'PROPANE', 'Other Oils': 'OTHER-OILS'}
data = pd.read_excel('sndw.xls', sheet_name='Data 11', header=2, engine='calamine')
data = data[data.Date.between('2023-12-08', '2026-12-04')]
long = data.melt(id_vars='Date', var_name='series', value_name='units')
long['sku'] = long.series.map(lambda s: next((v for k, v in names.items() if k in s), None))
long['week'] = (long.Date - pd.Timedelta(days=4)).dt.date
long.dropna(subset=['sku'])[['sku', 'week', 'units']].astype({'units': int}).to_csv('fuel-weekly.csv', index=False)
PY
```

## Run the forecast

```sh
uv run --locked retail-forecast run --weekly-sales examples/fuel-weekly.csv --output build-fuel --details
awk -F, 'NR==1 || ($1=="GASOLINE" && $4=="gradient_boosting")' build-fuel/forecasts.csv | cut -d, -f1-2,4-7
awk -F, 'NR==1 || $2=="all"' build-fuel/metrics.csv | cut -d, -f1-5
```

```text
Historical run for the week of 2026-12-07.
0 test orders to review in build-fuel/scenario_queue.csv.
6 SKUs are on hold because no stock counts were supplied. See build-fuel/forecasts.csv for unit forecasts.
Open build-fuel/index.html for the dashboard.
Modeled 6 SKUs. Rolling test from 2026-08-17 to 2026-11-30.
Observed coverage of the nominal 90% weekly interval for gradient_boosting was 89.6%.
The purchase plan uses gradient_boosting at the 85% ordering quantile.
See build-fuel/run_audit.json for input checks and run settings.
sku,week,model,point,lower,upper
GASOLINE,2026-12-07,gradient_boosting,8673.39344,7392.472989,9954.313891
model,segment,n,observed_units,wape
seasonal_naive,all,96,332504,0.07855845343
exponential_smoothing,all,96,332504,0.06259871153
gradient_boosting,all,96,332504,0.06402730298
trailing_mean,all,96,332504,0.06051806896
```

## How to read it

Read `point` as thousand barrels per day. For gasoline the forecast is about 8,670, with a 90% interval of roughly 7,390 to 9,950.
Coverage pools all six fuels over 16 test weeks, 96 forecasts in all. The tool picked gradient boosting on earlier weeks. On the test weeks, the plain four-week average had the lowest WAPE, 6.1% against 6.4%. We recomputed the four-week average WAPE in R from the CSV alone and got the same 0.06051807 over 332,504 units.

## What it cannot answer

These are national totals, not one distributor's sales. Product supplied also moves with stock changes and reporting timing, not only with consumption.
The data have no stock counts, receipts or lead times, so every fuel is on hold and no order is suggested. Units are rates, not countable items, so any order quantity would need converting before use.
