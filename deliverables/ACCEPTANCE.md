# Statement of work acceptance checklist

Review the release from a clean checkout and record the commit, completed run date, and test output in the client's acceptance copy. The evaluated product is a historical retail planning demonstration using UCI Online Retail II.

| Delivery item | Acceptance check | Evidence |
| --- | --- | --- |
| Reproducible CPU batch | Install with `uv sync --locked`. Run `uv run --locked retail-forecast run` using the public source. Confirm successful exit and the files listed in the analyst runbook. | CLI output and `build/run_audit.json` |
| Retailer pilot | Run the dated synthetic example from the runbook. Verify its next-Monday forecast, configured buffered-mean plan, and audit of any SKUs excluded by eligibility, availability or the segment cap. | Example CSVs, cohort exclusions and pilot tests |
| Audited sales panel | Confirm that the audit records cancellation and return filtering, invalid-price rejection, full week boundaries, and selected SKU counts. Inspect `sku`, `week`, and `units` in Parquet. | `build/run_audit.json`, `build/weekly_sales.parquet` |
| Availability screening | Run with a confirmed unavailable Monday for a modeled SKU. Verify that the SKU is absent from the new catalog and that `quarantined_skus` increases. | Scenario audit and `purchase_plan.csv` |
| Forecast benchmark | Verify seasonal naive, exponential smoothing, and gradient boosting rows. Inspect observed units, WAPE and MASE for the full sample and each demand segment. Check that model selection ends before the rolling test begins. | `build/metrics.csv`, `build/backtest.parquet`, `build/run_audit.json` |
| Probability calibration | Inspect weekly prediction interval endpoints and realized coverage. Check that direct protection quantiles cover the lead time plus one review week and have diagnostics on fully settled test horizons. | `build/backtest.parquet`, `build/forecasts.csv`, `build/metrics.csv`, `build/run_audit.json` |
| Matched replenishment replay | Confirm the same replay demand and opening stock across the unbuffered mean and both forecasts at the six quantiles. Check whether holding cost, stockout rate or the cheapest policy changes under the audited cost and opening-stock scenarios. | `build/policy_frontier.csv`, `build/run_audit.json`, inventory tests |
| Buying output | Verify one current recommendation per modeled SKU. Check that a partial inventory upload changes the matched rows to `provided` and that the order quantity follows the order-up-to formula. | Default and scenario `purchase_plan.csv` files |
| FastAPI | Start `retail-forecast serve`. Check `/healthz` and `/v1/skus`, then retrieve one SKU forecast and reproduce an inventory override using both query counts. | Route responses and API tests |
| Container recipe | Build the included `Dockerfile` and serve a generated snapshot. Query the container's `/healthz` and compare one SKU response with the locally served snapshot. | Container build output and route responses |
| Static dashboard | Open `build/index.html`, filter by segment, search for a SKU, and verify that editing stock counts recalculates the order and reset restores the saved order. Serve `docs/` statically and confirm that its dashboard works without fetching data from an API. | Generated HTML, Chromium smoke test and checked-in demo page |
| Buyer review | Verify dated receipt schedules, shortage warnings and activity dispositions. Check that positive receipts with unknown codes hold the live queue. Verify that the checked export refuses stale or superseded approvals and preserves the previous file when validation fails. | Purchase plan, audit, approval CSV with run ID, SKU endpoint and dated pilot |
| Prospective validation | Freeze the cohort, candidate, comparator, incumbent, dated opening balances, arrivals, costs and decision thresholds before receiving later sales. Inspect the two paired decisions and weekly differences. Confirm missing or censored availability stops scoring. | Frozen manifest, verified later CSV inputs and paired score report |
| Client handover | Confirm that the executive summary has two pages and shows measured replay results and assumptions. Confirm that an analyst can rerun a scenario and locate its outputs using the runbook. | `build/executive-summary.pdf`, `deliverables/RUNBOOK.md` |
| Tests and workflow | Run `uv run --locked pytest -q`. Check that `.github/workflows/ci.yml` defines the Linux test job. Record the GitHub job result when the repository is hosted. | Terminal output and CI workflow |

Submit the following evidence for sign-off.

- [ ] Default batch reproduced and outputs inspected.
- [ ] Availability and inventory scenarios reviewed.
- [ ] API, dashboard, and container checks recorded.
- [ ] Executive summary and runbook accepted.
- [ ] Automated test output and CI status recorded.

The modeled scope is weekly SKU-level planning with a fixed supplier lead time, lost sales, and illustrative holding and shortage costs. Invoice units are observed sales. The acceptance results establish performance for the recorded historical replay and stated assumptions. A live ordering decision also requires current inventory, current demand signals, and supplier constraints.
