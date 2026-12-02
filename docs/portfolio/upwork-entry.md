# Retail Demand Forecasting and Replenishment Dashboard

## Project description

Retail buyers need to know how much to reorder when weekly sales are uncertain and some inbound stock may arrive too late. I built a Python workflow that turns sales, inventory, and receipt records into weekly forecasts, prediction intervals, and purchase quantities for buyer review. An offline dashboard lets buyers look up a SKU, adjust available stock and incoming receipts, and see why an order is held. A historical replay compares replenishment policies on simulated stockouts and modeled costs. On the public benchmark, the nominal 90% prediction intervals contained 90.0% of 3,840 held-out weekly sales observations. [Forecast metrics CSV, exponential smoothing across all segments](../../deliverables/forecast-metrics.csv#L6)

## My role

I built the data pipeline, evaluated the forecasts and replenishment policies, and delivered the offline dashboard, API, and analyst runbook.

## Skills

- Python
- Demand Forecasting
- Time Series Analysis
- Inventory Management
- Data Visualization
- FastAPI
