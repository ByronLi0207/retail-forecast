# Methodology and data contract

## Weekly panel

Online Retail II covers transactions from December 2009 to December 2011. The batch
checks that the two sheets contain the same multiset of rows in their overlapping
timestamp range across the six columns it reads, then retains the later sheet's
copy. Same-sheet repeated rows are preserved. Customer IDs and countries are
never read into the analysis. The ZIP is pinned by SHA-256.

Invoice IDs must be six digits and merchandise codes five digits with up to
four letters. The ordered rejection rules remove invalid timestamps, cancellation
invoices and negative units, administrative codes, invalid or fractional
quantities, and nonfinite prices or prices outside (GBP 0, GBP 1,000]. The cutoff
is a data-screening assumption. Large positive orders can represent wholesale
demand and are retained. Sales aggregate across all recorded countries and use
the invoice's local timestamp. The first and last incomplete calendar weeks
are left out. Data collection beginning or ending midweek does not establish a
whole-week target.

A retailer pilot can supply a complete weekly CSV instead of the workbook. Its
Monday date identifies a full week and every SKU has a value, including explicit
zeros, on every consecutive Monday. The pilot uses the same training-only cohort
and availability screen. Positive weeks determine eligibility and segment even
when zeros are explicit. The CSV checksum records the input used for the run.

The calendar is split into an initial training window, 16 calibration weeks
and 16 held-out weeks by default. A SKU qualifies if it appears in the first
eight full weeks and has at least six positive-sales weeks by the end of initial
training. The three disjoint segments use the initial window only.

- **Intermittent** has sales in at most half of training weeks.
- **High volume** covers the top fifth by units among the remaining SKUs.
- **Long tail** covers the remaining regular sellers.

The default retains the highest-volume 80 high-volume items and uses equally
spaced ranks along the training-volume distribution for the other two groups
if there are more than 80 candidates. The same cap applies to a pilot unless
`--skus-per-segment` is supplied. A deterministic SKU sort resolves ties. The
batch writes exclusion reason, early sale-week count, and assigned segment when
available to `cohort_exclusions.csv`.
The panel then uses a common weekly grid with absent positive sales recorded
as zero. `zero_sales_run_weeks` gives the trailing run length, including the
current row. Two or more causes can coexist in a long zero-sales spell. The
source offers no way to distinguish stockouts, closures, discontinuation, or
zero demand from those spell lengths. A supplied confirmed-unavailability CSV
quarantines the entire affected SKU after cohort selection, so censored periods
do not train or score the model. Conditioning on that availability screen
can change the benchmark population and comparisons. The audit labels this
whole-calendar screen as retrospective. Unknown SKU codes and dates outside
the complete sales calendar are rejected. A prospective validation should
fix cohort eligibility and availability handling before the holdout starts.

## Forecast and uncertainty

A Monday-dated forecast is issued before demand in that week. Models refit or
update from completed weeks. The seasonal naive benchmark copies the sale 52
weeks earlier with a trailing-four-week mean for insufficient seasonal history.
Simple exponential smoothing uses a fixed smoothing weight of 0.30. The pooled
histogram gradient booster estimates a nonnegative Poisson mean from recent
lags, rolling summaries, and cyclical calendar position. The candidate with
lowest weekly calibration WAPE is used for orders and the API by default.
If calibration has zero observed sales, mean absolute error determines
the ranking. The held-out
weeks are used for evaluation, with each observed week subsequently available
to later origins. The trailing-four-week mean is scored on the same observations
as a separate benchmark. Its WAPE and MAE are also evaluated in the same
calibration window. The three-model selector stays fixed, and operators can
configure the calibrated trailing mean as the plan's forecast instead.
See the [rolling-origin and forecast accuracy methods in
Forecasting: Principles and Practice](https://otexts.com/fpp3/toolbox.html)
and the [scikit-learn estimator reference](https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.HistGradientBoostingRegressor.html).

For each candidate, calculate each available earlier out-of-sample absolute
weekly forecast error and divide it by the associated SKU's trailing 13-week
mean, floored at one unit. At a new origin, pool these normalized errors from
the most recent calibration-length window of completed origins within the demand
segment. Use the all-SKU pool if the segment has fewer than 20 values.
The nominal 90% interval uses the sorted score at rank
`ceil(0.90 * (n + 1))` times the current SKU scale, added to and subtracted from the
point forecast with a lower bound of zero. If that rank exceeds the pool size,
the interval is unavailable. The finite-sample rank follows split conformal
calibration. Here the forecast errors are dependent across time and SKUs and the
models update between origins, so coverage is assessed empirically.
See [A Gentle Introduction to Conformal Prediction](https://arxiv.org/abs/2107.07511)
for the standard rank and exchangeability assumptions.

For replenishment, the target is the **sum** of sales over `lead_weeks + 1` weeks.
The selected method supplies a cumulative point forecast. Exponential smoothing
projects its level over the horizon, seasonal naive sums the aligned historical
weeks, and the booster can fit the cumulative target directly with eligible
historical labels. Signed cumulative residuals use the same segment pooling
and rescale by horizon times the recent weekly mean (floored at one).
An origin contributes a residual only once the **last** week in its cumulative
window has finished. Each policy takes the empirical residual quantile at
rank `ceil(q * n)`, adds it back to the cumulative point forecast, and floors at
zero. The procedure calibrates a cumulative sales target directly and can retain
the impact of dependence within the horizon. Calibration counts and pool names
are available on forecast rows. The audit reports hit rates and pinball loss
for each quantile by segment and overall on fully observed test windows.
The buffered four-week mean projects the prior-four-week average over the
same protection horizon, and uses the same calibration window, segment pooling,
scale, residual rank and maturity rules as the selected forecast. Each method
calibrates using its own errors.

| Metric | Definition |
| --- | --- |
| WAPE | Sum of absolute errors divided by sum of observed units. |
| MASE | Mean absolute error after scaling each observation by its SKU's mean absolute lag-one change in initial training. |
| Coverage | Share of eligible realized values within the reported inclusive bounds. |
| Mean width | Arithmetic mean of upper minus lower, in units. |
| Below / above | Share of eligible values below or above the corresponding endpoint. |

WAPE is undefined when summed actuals are zero. Constant training series have
no MASE scale. `n_mase` and `n_intervals` are the effective denominators for MASE
and interval evaluation. A null represents an unavailable metric. See [Hyndman
and Koehler (2006)](https://doi.org/10.1016/j.ijforecast.2006.03.001) for MASE.

## Weekly buying replay

All thirteen policies share the same observed SKU-weeks, opening on-hand, empty
pipeline and whole-week supplier lead time. The common opening stock equals
the baseline's first protection target. A review receives due orders, counts
the remaining eligible pipeline in the inventory position, places the new
order, then realizes the week's sales. Excess demand becomes lost sales. Ending
inventory incurs one week of holding cost. Future orders and residual inventory
are reported at the end without a terminal charge or salvage credit.

The unbuffered baseline target is the previous four weeks' average times the
protection horizon, rounded up. Each buffered policy targets a cumulative
demand quantile rounded up. The six target probabilities are the same for
both forecast methods. This periodic order-up-to rule sets both the reorder threshold and target
stock to that quantity. The order is `max(0, target - on_hand - on_order)`.
For the current snapshot, an assumed on-hand value is the rounded-up prior
four-week mean with zero inbound units. A provided inventory CSV or both API
query counts replaces that assumption for the selected item.

Stockout rate is stockout SKU-weeks divided by all replay SKU-weeks. Unmet
unit rate is unmet units divided by total observed sales replayed. Every
policy updates against the same recorded weekly sales, including after its
own simulated stockouts. The replay cannot estimate how actual stockouts
would censor future forecast inputs. The policy
frontier flags any tested point with no other point having both less or equal
holding cost and less or equal unmet units, with at least one strictly lower.
Q85 is the configured default, and both method and quantile can be set for a
run. Choose a proposed policy using an earlier run, fix its method, quantile
and cost rules, then evaluate it on a later, previously unseen sales period
before rollout. The tested grid supports scenario comparisons. The audit also reports the lowest modeled
cost and the matched configured-quantile comparison when the shortage cost is
halved or doubled, when ending on-hand is charged one additional holding week,
and when opening on-hand is changed by plus or minus 20% and rerun. The
terminal-cost scenario excludes inbound inventory. Lowest-cost ties preserve
the reported policy order. A retailer can use its own costs, supplier
constraints, and a fresh observation period to choose a policy.

For the historical public benchmark, two additional 16-week test blocks
precede the main evaluation and do not overlap each other. Each refits the
cohort on its earlier training period and selects the candidate on its own
calibration window. Both policy families use Q85 and the same simulation
cost rates. WAPE differences pair identical SKU-weeks within each block and
segment. The blocks were added after the main run was inspected and SKU sets
can differ between blocks. The second block is the main run's calibration
period. The exploratory development grid pools costs and unmet units
over the two earlier blocks. It holds both cost rates fixed and
ranks the two policy families and six quantiles by total cost, then unmet
units, lower quantile and policy code. Freeze the selected development
candidate, comparator and decision rules before a genuinely unseen later
block. The [calendar comparison](deliverables/calendar-block-validation.json)
can be regenerated with `uv run --locked python scripts/validate_calendar_blocks.py`.

The prospective script freezes the cohort, model selection and evaluation dates
before the holdout sales are read. It records dated opening stock and receipt
inputs, their fingerprints, the candidate and same-quantile comparator, the
incumbent's independently chosen family and quantile, supplier lead, cost rates
and thresholds for minimum relative modeled cost improvement and maximum unmet
unit rate. Every policy starts from the same recorded inventory. Frozen receipts
arrive at the beginning of their scheduled week and reduce planned orders only
while inside their protection window. The synthetic fallback uses stock
estimated from sales with zero open receipts.
Evaluation verifies the independently retained digest, reads the later CSV
and scores the fixed policies on the frozen dates. All modeled SKU-weeks need
explicit verified availability. A censored block is rejected, retaining the
original cohort. The report includes weekly WAPE, cumulative-horizon pinball
loss using settled windows, simulated unmet sales units, modeled cost and
decisions against the frozen thresholds. Paired weekly cost and unmet-unit
differences describe the evaluated weeks. The checked-in exercise uses
synthetic sales, availability, opening stock and receipts.
Use the procedure in the [analyst runbook](deliverables/RUNBOOK.md#freeze-and-evaluate-an-unseen-retailer-block).

For a dated inventory input, usable stock is recorded after receipts already
due at the forecast Monday review. Outstanding receipts count as position
only if their due Monday is strictly after review and before the end of the
protection window. The plan keeps the qualifying and later dates. Repeating
the weekly point forecast against saved stock and receipt dates gives a
separate shortage warning before a future receipt.
Items with eight or more consecutive zero-sales weeks carry an activity and
availability review flag. An eligible live disposition records its date and
reason and can clear the activity hold. The raw flag, order calculation and
historical replay are retained for inspection. Approval eligibility needs
dated actual stock, a complete inbound ledger or confirmation of zero open
receipts attested at review, no unresolved activity hold, at least four
distinct settled calibration origins and a
feasible rank `ceil((n + 1) * q)` among the `n` residuals used for the protection
target. The batch and API use the same approval rule. Historical runs export
eligible positive quantities to the scenario queue. The live approval queue
requires the next forecast to be the current review Monday in the buyer's
business timezone. Each SKU also needs verified availability for the latest
four completed weeks. Any positive receipt for an unknown sales SKU holds
the live queue until reconciled. The batch, API, dashboard and checked export
use the same approval window, which ends at the next business Monday at
00:00. Each new live generation supersedes the prior one. The dashboard is
advisory and the checked export validates the active generation. A buyer
must approve the final quantity.
