# Forecast weekly orders for a product catalogue

A buyer at a wholesaler or shop wants next week's quantity for its fastest-moving products.
The [Sales Transactions Dataset Weekly](https://archive.ics.uci.edu/dataset/396/sales+transactions+dataset+weekly) (UCI Machine Learning Repository, DOI 10.24432/C5XS4Q) gives weekly purchased quantities for 811 products over 52 weeks. It is licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) and was downloaded on 2026-12-11. The [prepared input](../examples/products-weekly.csv) keeps the 20 products with the largest 52-week totals.

## Prepare the input

Run this from the cloned repository. The download is a 0.3 MB zip. The source gives week numbers W0 to W51, not dates. The script labels W0 as the week of Monday 2024-01-01 so the tool has Monday dates. The calendar dates are placeholders.

```sh
curl -fL 'https://archive.ics.uci.edu/static/public/396/sales+transactions+dataset+weekly.zip' -o sales-weekly.zip
unzip -o sales-weekly.zip
uv run --locked python - <<'PY'
import pandas as pd
wide = pd.read_csv('Sales_Transactions_Dataset_Weekly.csv', index_col='Product_Code').filter(regex=r'^W\d+$')
top = wide.loc[wide.sum(axis=1).nlargest(20).index]
long = top.reset_index().melt(id_vars='Product_Code', var_name='w', value_name='units')
long['week'] = pd.Timestamp('2024-01-01') + pd.to_timedelta(long.w.str[1:].astype(int) * 7, unit='D')
long = long.rename(columns={'Product_Code': 'sku'}).sort_values(['sku', 'week'])
long[['sku', 'week', 'units']].to_csv('products-weekly.csv', index=False, date_format='%Y-%m-%d')
PY
```

## Run the forecast

```sh
uv run --locked retail-forecast run --weekly-sales examples/products-weekly.csv --output build-products --details
awk -F, 'NR==1 || ($1=="P135" && $4=="gradient_boosting")' build-products/forecasts.csv | cut -d, -f1-2,4-7
awk -F, 'NR==1 || $2=="all"' build-products/metrics.csv | cut -d, -f1-5
```

```text
Historical run for the week of 2024-12-30.
0 test orders to review in build-products/scenario_queue.csv.
20 SKUs are on hold because no stock counts were supplied. See build-products/forecasts.csv for unit forecasts.
Open build-products/index.html for the dashboard.
Modeled 20 SKUs. Rolling test from 2024-09-09 to 2024-12-23.
Observed coverage of the nominal 90% weekly interval for gradient_boosting was 85.0%.
The purchase plan uses gradient_boosting at the 85% ordering quantile.
See build-products/run_audit.json for input checks and run settings.
sku,week,model,point,lower,upper
P135,2024-12-30,gradient_boosting,24.84079085,10.30457558,39.37700612
model,segment,n,observed_units,wape
seasonal_naive,all,320,10991,0.1785096897
exponential_smoothing,all,320,10991,0.1733350607
gradient_boosting,all,320,10991,0.1666533612
trailing_mean,all,320,10991,0.1785096897
```

## How to read it

Read `point` as units for the next week. For P135 the forecast is about 25, with a nominal 90% interval of roughly 10 to 39.
Coverage pools 20 products over 16 test weeks, 320 forecasts in all. Actual sales fell within the interval in 85.0% of those forecasts. Here gradient boosting had the lowest WAPE on the test weeks, 16.7% against 17.9% for the four-week average. In the coffee and fuel cases the four-week average won.
Seasonal naive and the four-week average match because one year of data has no sales from the same week a year earlier, so seasonal naive falls back to the four-week average.
We recomputed the four-week average WAPE in R from the CSV alone and got the same 0.1785096897 over 10,991 units.

## What it cannot answer

The source does not say what the products are, who bought them, the unit of measure or the real dates, so holidays cannot be checked. With only 52 weeks, the tool cannot learn a yearly pattern.
The data have no stock counts, receipts or lead times, so every product is on hold and no order is suggested.
