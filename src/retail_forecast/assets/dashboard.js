"use strict";

const run = JSON.parse(document.getElementById("run-data").content.textContent);
const {summary = {}, skus = [], policies = [], metrics = []} = run;
const hasUciCredit = summary.dataset_url === "https://doi.org/10.24432/C5CG6D" ||
  (!Object.hasOwn(summary, "dataset_url") && ["Online Retail II", "UCI Online Retail II"].includes(summary.dataset));
const runMode = summary.run_mode || (hasUciCredit ? "historical" : null);
const $ = id => document.getElementById(id);
const write = (id, value) => { $(id).textContent = value; };
const dash = "\u2014";
const number = new Intl.NumberFormat("en-GB", {maximumFractionDigits: 1});
const integer = new Intl.NumberFormat("en-GB", {maximumFractionDigits: 0});
const percent = new Intl.NumberFormat("en-GB", {style: "percent", maximumFractionDigits: 1});
const oneDecimal = new Intl.NumberFormat("en-GB", {minimumFractionDigits: 1, maximumFractionDigits: 1});
const twoDecimals = new Intl.NumberFormat("en-GB", {minimumFractionDigits: 2, maximumFractionDigits: 2});
const oneDecimalPercent = new Intl.NumberFormat("en-GB", {
  style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1
});
const list = new Intl.ListFormat("en-GB");
const monthDay = new Intl.DateTimeFormat("en-GB", {day: "numeric", month: "short", timeZone: "UTC"});
const fullDate = new Intl.DateTimeFormat("en-GB", {day: "numeric", month: "short", year: "numeric", timeZone: "UTC"});
const utcDateTime = new Intl.DateTimeFormat("en-GB", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "UTC"
});
const currency = new Intl.NumberFormat("en-GB", {
  style: "currency", currency: summary.currency || "GBP", maximumFractionDigits: 0
});
const costRate = new Intl.NumberFormat("en-GB", {
  style: "currency", currency: summary.currency || "GBP", maximumFractionDigits: 2
});
const segmentNames = {
  all: "All segments", high_volume: "High volume", long_tail: "Long tail", intermittent: "Intermittent"
};
const modelNames = {
  seasonal_naive: "Seasonal naive",
  trailing_mean: "Trailing 4-week mean",
  exponential_smoothing: "Exponential smoothing",
  gradient_boosting: "Gradient boosting",
  pooled_boosting: "Pooled gradient boosting",
  ets: "Exponential smoothing", ses: "Simple exponential smoothing", hgb: "Gradient boosting"
};
const policyNames = {
  baseline: "Unbuffered 4-week baseline",
  buffered_baseline: "Buffered 4-week baseline",
  forecast: "Forecast policy"
};
const holdNames = {
  assumed_stock: "Assumed stock",
  activity_review: "Activity review required",
  thin_calibration: "Thin calibration history",
  unverified_receipts: "Unverified receipts",
  unreconciled_receipts: "Unknown receipt SKU needs reconciliation",
  unverified_availability: "Recent availability unverified",
  stale_snapshot: "Stale snapshot",
  what_if: "What-if inventory",
  unverified_snapshot: "Unverified snapshot"
};
const orderLabels = {
  hold: ["On hold", "Indicative order quantity"],
  no_order: ["No order needed", "Snapshot order quantity"],
  scenario_ready: ["Historical scenario", "Scenario order quantity"],
  ready_for_approval: ["Ready for review (advisory)", "Advisory order quantity"]
};

function format(value, formatter = number) {
  return Number.isFinite(value) ? formatter.format(value) : dash;
}

function formatUnitRange(lower, upper) {
  return `${format(lower, integer)} to ${format(upper, integer)}`;
}

function date(value, formatter = fullDate) {
  const parsed = new Date(value);
  return value && Number.isFinite(parsed.getTime()) ? formatter.format(parsed) : dash;
}

function receiptCutoff(end) {
  const start = summary.calendar_receipts
    ? `from the ${summary.forecast_week} review onward`
    : `strictly after the ${summary.forecast_week} review`;
  return `Count receipts due ${start} and before ${end}.`;
}

function utcInstant(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{3})?(?:Z|\+00:00)$/.test(value)) return NaN;
  const utc = value.replace("+00:00", "Z");
  const iso = utc.includes(".") ? utc : utc.replace("Z", ".000Z");
  const instant = Date.parse(utc);
  return Number.isFinite(instant) && new Date(instant).toISOString() === iso ? instant : NaN;
}

const approvalStart = utcInstant(summary.approval_starts_at);
const approvalExpiry = utcInstant(summary.approval_expires_at);
const validApprovalWindow = approvalStart < approvalExpiry;
const validLiveRunId = typeof summary.run_id === "string" && /^[0-9a-f]{32}$/.test(summary.run_id);
let approvalTimer;

function name(value, names) {
  return names[value] || String(value || dash).replaceAll("_", " ");
}

function row(parent, values, highlighted = false) {
  const tr = document.createElement("tr");
  if (highlighted) tr.className = "current-row";
  values.forEach((value, index) => {
    const cell = document.createElement(index ? "td" : "th");
    if (!index) cell.scope = "row";
    cell.textContent = value;
    tr.append(cell);
  });
  parent.append(tr);
}

function savedOrderPlanUrl() {
  const columns = ["sku", "review_week", "run_mode", "run_id", "on_hand", "eligible_inbound", "target_stock",
    "order_quantity", "saved_order_status", "hold_reasons", "receipt_risk"];
  const rows = skus.map(product => [
    product.sku, summary.forecast_week, runMode, summary.run_id, product.on_hand, product.on_order, product.target_stock,
    product.order_quantity, product.order_status, (product.hold_reasons || []).join("; "), product.receipt_risk
  ]);
  const csv = [columns, ...rows].map(values => values.map(value => {
    const cell = String(value ?? "");
    return /[,"\r\n]/.test(cell) ? `"${cell.replaceAll('"', '""')}"` : cell;
  }).join(",")).join("\r\n");
  return URL.createObjectURL(new Blob(["\uFEFF", csv, "\r\n"], {type: "text/csv;charset=utf-8"}));
}

function addSvg(parent, tag, attributes, text) {
  const elem = document.createElementNS("http://www.w3.org/2000/svg", tag);
  Object.entries(attributes).forEach(([key, value]) => elem.setAttribute(key, value));
  if (text !== undefined) elem.textContent = text;
  parent.append(elem);
  return elem;
}

function chart(host, width, height, label) {
  host.replaceChildren();
  return addSvg(host, "svg", {viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": label});
}

function axisTicks(maximum, count = 4) {
  if (!(maximum > 0)) maximum = 1;
  const rawStep = maximum / count;
  const base = 10 ** Math.floor(Math.log10(rawStep));
  const step = [1, 2, 2.5, 5, 10].map(factor => factor * base).find(value => value >= rawStep);
  return Array.from({length: Math.ceil(maximum / step) + 1}, (_, index) => index * step);
}

function horizontalGrid(svg, ticks, x1, x2, y, labels) {
  ticks.forEach(value => {
    addSvg(svg, "line", {x1, x2, y1: y(value), y2: y(value), class: "gridline"});
    addSvg(svg, "text", {x: x1 - 7, y: y(value) + 4, "text-anchor": "end", class: "chart-label"}, labels(value));
  });
}

function demandChart(product) {
  const host = $("demand-chart");
  const width = Math.max(260, host.clientWidth);
  const height = 250;
  const observed = product.history || [];
  const forecast = [product.lower, product.point, product.upper];
  const maximum = Math.max(1, ...observed.map(item => item.units), ...forecast.filter(Number.isFinite));
  const ticks = axisTicks(maximum);
  const left = 50;
  const top = 25;
  const bottom = height - 27;
  const right = width - 10;
  const predictionZone = Math.min(120, width / 4);
  const predictionX = right - predictionZone / 2;
  const historyRight = right - predictionZone - 9;
  const x = index => left + (historyRight - left) * index / Math.max(1, observed.length - 1);
  const y = value => bottom - (bottom - top) * value / ticks.at(-1);

  const svg = chart(host, width, height, `Weekly observed sales and forecast for SKU ${product.sku}. Data below the chart.`);
  addSvg(svg, "rect", {x: right - predictionZone, y: top, width: predictionZone, height: bottom - top, rx: 3, class: "forecast-zone"});
  horizontalGrid(svg, ticks, left, right, y, value => format(value));
  addSvg(svg, "text", {x: left, y: 15, class: "chart-label axis-name"}, "Units");

  if (observed.length) {
    const line = observed.map(({units}, index) => `${x(index)},${y(units)}`).join(" ");
    addSvg(svg, "polyline", {points: line, class: "history-line"});
    const last = observed.at(-1);
    addSvg(svg, "circle", {cx: x(observed.length - 1), cy: y(last.units), r: 3.5, class: "forecast-point"});
    const dates = width > 430 && observed.length > 2 ? [0, Math.floor(observed.length / 2)] : [0];
    dates.forEach(index => {
      addSvg(svg, "text", {x: x(index), y: bottom + 19, class: "chart-label"}, date(observed[index].week, monthDay));
    });
  }
  const [lower, point, upper] = forecast;
  if (Number.isFinite(lower) && Number.isFinite(upper)) {
    addSvg(svg, "rect", {
      x: predictionX - 10, y: y(upper), width: 20, height: Math.max(1, y(lower) - y(upper)), rx: 3, class: "interval-fill"
    });
    addSvg(svg, "line", {x1: predictionX, x2: predictionX, y1: y(lower), y2: y(upper), class: "interval-line"});
    [lower, upper].forEach(bound => addSvg(svg, "line", {
      x1: predictionX - 7, x2: predictionX + 7, y1: y(bound), y2: y(bound), class: "interval-line"
    }));
  }
  if (Number.isFinite(point)) {
    const marker = addSvg(svg, "circle", {cx: predictionX, cy: y(point), r: 6, class: "forecast-point"});
    addSvg(marker, "title", {}, `${format(point, integer)} units (${formatUnitRange(lower, upper)})`);
  }
  addSvg(svg, "text", {x: predictionX, y: bottom + 19, "text-anchor": "middle", class: "chart-label"}, date(summary.forecast_week, monthDay));
}

function policyChart() {
  const host = $("policy-chart");
  const width = Math.max(260, host.clientWidth);
  const height = 275;
  const left = 54;
  const top = 26;
  const bottom = height - 47;
  const right = width - 29;
  const plotted = policies.filter(item => Number.isFinite(item.holding_cost) && Number.isFinite(item.lost_unit_rate));
  const costTicks = axisTicks(Math.max(...plotted.map(item => item.holding_cost)), width > 520 ? 4 : 3);
  const lostTicks = axisTicks(Math.max(0.01, ...plotted.map(item => item.lost_unit_rate)));
  const x = value => left + (right - left) * value / costTicks.at(-1);
  const y = value => bottom - (bottom - top) * value / lostTicks.at(-1);

  const svg = chart(host, width, height, "Holding cost and simulated unmet sales units by policy. Data below the chart.");
  horizontalGrid(svg, lostTicks, left, right, y, value => format(value, percent));
  addSvg(svg, "text", {x: left, y: 15, class: "chart-label axis-name"}, "Simulated unmet sales units (%)");
  for (const cost of costTicks) {
    addSvg(svg, "line", {x1: x(cost), x2: x(cost), y1: bottom, y2: bottom + 4, class: "gridline"});
    addSvg(svg, "text", {x: x(cost), y: bottom + 18, "text-anchor": "middle", class: "chart-label"}, format(cost, currency));
  }
  addSvg(svg, "text", {x: (left + right) / 2, y: height - 5, "text-anchor": "middle", class: "chart-label axis-name"}, "Total holding cost");

  const efficient = plotted.filter(item => item.pareto).sort((a, b) => a.holding_cost - b.holding_cost);
  $("frontier-legend").hidden = efficient.length < 2;
  if (efficient.length >= 2) {
    const frontier = efficient.map(item => `${x(item.holding_cost)},${y(item.lost_unit_rate)}`).join(" ");
    addSvg(svg, "polyline", {points: frontier, class: "frontier"});
  }
  // Paint the unbuffered baseline last so nearby markers cannot cover it.
  const markers = plotted.slice().sort((a, b) => Number(a.policy === "baseline") - Number(b.policy === "baseline"));
  for (const item of markers) {
    const cx = x(item.holding_cost);
    const cy = y(item.lost_unit_rate);
    if (isMatchedPolicy(item)) {
      addSvg(svg, "circle", {cx, cy, r: 10, class: "selected-halo", "data-quantile": item.quantile});
    }
    let point;
    if (item.policy === "baseline") {
      point = addSvg(svg, "rect", {x: cx - 5, y: cy - 5, width: 10, height: 10, transform: `rotate(45 ${cx} ${cy})`, class: "baseline-point"});
    } else if (item.policy === "buffered_baseline") {
      point = addSvg(svg, "rect", {x: cx - 6, y: cy - 6, width: 12, height: 12, rx: 2, class: "buffered-point"});
    } else {
      point = addSvg(svg, "circle", {cx, cy, r: 5.5, class: "forecast-point"});
    }
    const label = Number.isFinite(item.quantile)
      ? `${policyNames[item.policy]}, ${format(item.quantile, percent)} target`
      : policyNames[item.policy];
    addSvg(point, "title", {}, `${label}: ${format(item.holding_cost, currency)} holding, ${format(item.lost_unit_rate, percent)} simulated unmet sales units`);
  }
}

function matchesSnapshotTarget(item) {
  return Number.isFinite(item.quantile) && Math.abs(item.quantile - summary.service_quantile) < 1e-8;
}

function isSelectedPolicy(item) {
  return item.policy === (summary.planning_policy || "forecast") && matchesSnapshotTarget(item);
}

function isMatchedPolicy(item) {
  return matchesSnapshotTarget(item) && ["forecast", "buffered_baseline"].includes(item.policy);
}

function policyLabel(item) {
  if (!Number.isFinite(item.quantile)) return "Unbuffered four-week mean";
  const method = item.policy === "forecast" ? "Forecast" : "Buffered";
  return `${method} Q${format(item.quantile * 100)}`;
}

const select = $("sku-select");
const search = $("sku-search");
const catalog = new Map(skus.map(product => [String(product.sku), product]));
const inventoryFields = [
  {input: $("on-hand"), label: "On hand", limit: 999_999_999},
  {input: $("on-order"), label: "Inbound", limit: 3_999_999_996}
];
let inventorySku = null;
let inventoryIsTrial = false;

function approvalHold(now) {
  if (runMode !== "live") return null;
  if (!validApprovalWindow || !validLiveRunId) return "unverified_snapshot";
  return now < approvalStart || now >= approvalExpiry ? "stale_snapshot" : null;
}

function refreshApproval() {
  window.clearTimeout(approvalTimer);
  updateOrder();
  const now = Date.now();
  if (validApprovalWindow && validLiveRunId && now < approvalExpiry) {
    const nextBoundary = now < approvalStart ? approvalStart : approvalExpiry;
    approvalTimer = window.setTimeout(refreshApproval, Math.min(nextBoundary - now, 2_147_483_647));
  }
}

function snapshotOrderStatus(product, order) {
  const status = product.order_status;
  if (status === "no_order" && order === 0) return status;
  if (!Number.isSafeInteger(order) || order <= 0) return "hold";
  if (status === "scenario_ready" && runMode === "historical" && product.scenario_quantity === order) return status;
  if (status === "ready_for_approval" && runMode === "live" && product.order_ready_quantity === order) return status;
  return "hold";
}

function renderReceiptTiming(product) {
  let hasTiming = false;
  for (const [id, entries, label] of [
    ["qualifying-receipts", product.qualifying_receipts, "Eligible receipts due"],
    ["later-receipts", product.later_receipts, "Receipts outside the protection window due"]
  ]) {
    const receipts = (entries || []).filter(receipt => receipt.units > 0);
    hasTiming ||= receipts.length > 0;
    $(id).hidden = inventoryIsTrial || !receipts.length;
    write(id, receipts.length
      ? `${label} ${list.format(receipts.map(({due_week, units}) =>
        `${date(due_week)} (${format(units, integer)} ${units === 1 ? "unit" : "units"})`))}.`
      : "");
  }
  const shortageWeeks = product.pre_arrival_shortage_weeks || [];
  $("pre-arrival-shortage").hidden = inventoryIsTrial || !shortageWeeks.length;
  write("pre-arrival-shortage", shortageWeeks.length
    ? `Projected shortage before a dated receipt in ${shortageWeeks.length === 1 ? "the week" : "weeks"} starting ${list.format(shortageWeeks.map(week => date(week)))}.`
    : "");
  return hasTiming || shortageWeeks.length > 0;
}

function updateOrder() {
  const product = catalog.get(select.value);
  if (!product) return;
  const errors = [];
  const [onHand, inbound] = inventoryFields.map(({input, label, limit}) => {
    const amount = Number(input.value);
    const invalid = !input.validity.valid || amount > limit;
    input.setAttribute("aria-invalid", String(invalid));
    if (invalid) errors.push(`${label} must be a whole number from 0 to ${format(limit, integer)}.`);
    return amount;
  });
  const valid = errors.length === 0;
  const rawOrder = Math.max(0, product.target_stock - onHand - inbound);
  const packSize = product.pack_size ?? 1;
  const minimumOrder = product.minimum_order_quantity ?? 0;
  const trialOrder = rawOrder > 0 ? Math.ceil(Math.max(rawOrder, minimumOrder) / packSize) * packSize : 0;
  const order = !inventoryIsTrial && Number.isSafeInteger(product.order_quantity)
    ? product.order_quantity
    : trialOrder;
  const unavailableApproval = approvalHold(Date.now());
  let state = "hold";
  if (valid && inventoryIsTrial && order === 0) {
    state = "no_order";
  } else if (valid && !inventoryIsTrial && !unavailableApproval) {
    state = snapshotOrderStatus(product, order);
  }
  const reasons = new Set(Array.isArray(product.hold_reasons) ? product.hold_reasons : []);
  if (unavailableApproval) reasons.add(unavailableApproval);
  if (state === "hold" && !inventoryIsTrial && !reasons.size) reasons.add("unverified_snapshot");
  if (inventoryIsTrial) reasons.add("what_if");
  const status = $("order-status");
  status.dataset.status = state;
  const [label, heading] = orderLabels[state];
  status.textContent = label;
  write("order-heading", inventoryIsTrial ? orderLabels.hold[1] : heading);
  $("hold-reasons").hidden = state !== "hold";
  write("hold-reasons", [...reasons].map(reason => name(reason, holdNames)).join(" / "));
  const scenario = state === "scenario_ready";
  $("scenario-quantity-group").hidden = !scenario;
  write("scenario-quantity", format(scenario ? product.scenario_quantity : null, integer));
  write("order-quantity", format(valid ? order : null, integer));
  $("order-units").hidden = !valid;
  write("inventory-error", errors.join(" "));
  const inputSource = $("inventory-input-source");
  const hasReceiptTiming = renderReceiptTiming(product);
  inputSource.dataset.source = inventoryIsTrial ? "scenario" : product.inventory_source || "unknown";
  inputSource.hidden = !inventoryIsTrial;
  inputSource.textContent = inventoryIsTrial
    ? `Using what-if balances.${hasReceiptTiming ? " Receipt timing applies to saved balances only." : ""}`
    : "";
}

function resetInventory() {
  const product = catalog.get(select.value);
  if (!product) return;
  inventoryIsTrial = false;
  $("on-hand").value = product.on_hand;
  $("on-order").value = product.on_order;
  updateOrder();
}

function renderProduct() {
  const product = catalog.get(select.value);
  $("sku-detail").hidden = !product;
  if (inventorySku !== select.value) {
    inventorySku = select.value;
    resetInventory();
  }
  if (!product) return;
  if (summary.sku_lead_times) {
    write("inbound-rule", `Lead time ${format(product.lead_weeks)} wk, protection ${format(product.protection_weeks)} wk. ${receiptCutoff(product.protection_end_exclusive)}`);
  }
  write("product-id", `SKU ${product.sku}`);
  write("product-name", product.description || product.sku);
  write("product-segment", name(product.segment, segmentNames));
  $("product-activity").hidden = !Number.isFinite(product.zero_sales_weeks);
  const lastSale = product.last_sale_week ? `Last sale week ${date(product.last_sale_week)}` : "No recorded sale";
  const inactive = format(product.zero_sales_weeks, integer);
  write("product-activity", `${lastSale} | ${inactive} trailing zero-sales ${product.zero_sales_weeks === 1 ? "week" : "weeks"}`);
  $("order-review").hidden = !product.review_required;
  const disposition = product.activity_disposition;
  const decision = runMode === "live" && disposition && disposition.as_of === summary.forecast_week
    ? disposition.decision : null;
  $("order-review").dataset.decision = decision || "";
  const dispositionHeading = decision === "confirm_active" ? "Activity confirmed"
    : decision === "keep_on_hold" ? "Activity hold retained" : null;
  write("review-heading", dispositionHeading || "Manual review required");
  write("review-reason", dispositionHeading
    ? `Buyer decision on ${date(disposition.as_of)}. ${disposition.reason}`
    : product.review_reason || "Confirm the SKU is active and available before ordering.");
  const interval = formatUnitRange(product.lower, product.upper);
  write("point-value", `${format(product.point, integer)} units`);
  write("interval-label", `${format(summary.interval_level, percent)} prediction interval`);
  write("interval-value", `${interval} units`);
  write("target-stock", format(product.target_stock, integer));
  let source = product.inventory_source === "provided"
    ? "Saved inventory was supplied for this SKU."
    : "Snapshot inventory is assumed. Confirm balances before ordering.";
  if (product.inventory_source === "provided" && product.inventory_as_of) {
    source += ` Inventory as of ${date(product.inventory_as_of)}.`;
  }
  if (product.inventory_source === "provided" && product.inbound_after_protection > 0 && !product.later_receipts?.length) {
    source += ` Excludes ${format(product.inbound_after_protection, integer)} later inbound units.`;
  }
  const savedSource = $("inventory-source");
  savedSource.dataset.source = product.inventory_source || "unknown";
  savedSource.textContent = source;
  const history = product.history || [];
  write("history-range", history.length
    ? `${date(history[0].week)} to ${date(history.at(-1).week)} observed`
    : "No historical weeks included in this export.");
  const records = $("history-table");
  records.replaceChildren();
  history.forEach(item => row(records, [date(item.week), format(item.units), dash, dash]));
  row(records, [date(summary.forecast_week), dash, format(product.point, integer), interval], true);
  demandChart(product);
}

function filterCatalog() {
  const previous = select.value;
  const query = search.value.trim().toLowerCase();
  const products = skus.filter(product => `${product.sku} ${product.description || ""}`.toLowerCase().includes(query));
  select.replaceChildren();
  for (const product of products) {
    select.append(new Option([product.sku, product.description].filter(Boolean).join("  /  "), String(product.sku)));
  }
  if (products.some(product => String(product.sku) === previous)) select.value = previous;
  select.disabled = !products.length;
  $("no-matches").hidden = Boolean(products.length);
  write("search-status", `${products.length} matching products`);
  renderProduct();
}

function updatePolicyTableScroll() {
  const scroll = $("policy-table-scroll");
  const overflow = scroll.scrollWidth > scroll.clientWidth;
  $("policy-scroll-hint").hidden = !overflow;
  scroll.tabIndex = overflow ? 0 : -1;
}

function renderPolicies() {
  const table = $("policy-table");
  const forecast = policies.find(item => item.policy === "forecast" && isMatchedPolicy(item));
  const buffered = policies.find(item => item.policy === "buffered_baseline" && isMatchedPolicy(item));
  const chosen = policies.find(isSelectedPolicy);
  const comparator = chosen === buffered ? forecast : buffered;
  const demo = hasUciCredit && runMode === "historical" && chosen === forecast && summary.service_quantile === 0.85;
  const chosenHeading = chosen ? `${policyLabel(chosen)} (${demo ? "demo default" : "configured"})` : "";
  const leading = [chosen, comparator].filter(Boolean);
  [...leading, ...policies.filter(item => !leading.includes(item))].forEach(item => {
    const selected = isSelectedPolicy(item);
    const label = selected ? chosenHeading : item === comparator ? policyLabel(item) : policyNames[item.policy];
    row(table, [
      label, format(item.quantile, percent), format(item.stockout_rate, percent),
      format(item.lost_unit_rate, percent), format(item.holding_cost, currency), format(item.total_cost, currency)
    ], selected);
  });
  $("buffered-legend").hidden = !policies.some(item => item.policy === "buffered_baseline");
  $("matched-legend").hidden = leading.length !== 2;
  write("matched-quantile", `Matched Q${format(summary.service_quantile * 100)}`);
  const costed = policies.filter(item => Number.isFinite(item.total_cost));
  const cheapest = costed.reduce((best, item) => best && best.total_cost <= item.total_cost ? best : item, null);
  for (const [heading, item] of [[chosenHeading, chosen], [comparator && policyLabel(comparator), comparator], ["Cheapest tested", cheapest]]) {
    if (!item) continue;
    const card = document.createElement("div");
    card.className = "panel";
    const rate = `${format(item.lost_unit_rate, percent)} simulated unmet sales units`;
    for (const [tag, text] of [
      ["dt", heading], ["dd", format(item.total_cost, currency)],
      ["dd", heading === "Cheapest tested" ? `${policyLabel(item)} | ${rate}` : rate]
    ]) {
      const field = document.createElement(tag);
      field.textContent = text;
      card.append(field);
    }
    $("policy-decisions").append(card);
  }
  const comparison = [];
  if (forecast && buffered) {
    const delta = format(forecast.total_cost - buffered.total_cost, currency);
    comparison.push(`At matched Q${format(summary.service_quantile * 100)}, forecast minus buffered cost is ${delta}.`);
  }
  if (chosen) comparison.push(`${policyLabel(chosen)} is configured for this snapshot.`);
  write("policy-highlight", comparison.join(" "));
  const sensitivity = run.cost_sensitivity || summary.cost_sensitivity || [];
  const low = sensitivity.find(scenario => scenario.scenario === "low_shortage_cost");
  if (low && cheapest) {
    const lowPolicy = policyLabel({policy: low.lowest_cost_policy, quantile: low.lowest_cost_quantile});
    write("policy-sensitivity",
      `At ${format(low.shortage_cost_per_unit, costRate)} shortage cost per unit, ${lowPolicy} is cheapest (${format(low.lowest_total_cost, currency)}). ` +
      `At ${format(summary.shortage_cost, costRate)}, ${policyLabel(cheapest)} is cheapest (${format(cheapest.total_cost, currency)}).`
    );
  }
  policyChart();
  updatePolicyTableScroll();
}

function renderMetrics() {
  const table = $("evaluation-table");
  table.replaceChildren();
  const segment = $("evaluation-segment").value;
  for (const item of metrics.filter(item => item.segment === segment)) {
    row(table, [
      name(item.model, modelNames), format(item.n, integer), format(item.wape, oneDecimalPercent),
      format(item.mase, twoDecimals), format(item.coverage, oneDecimalPercent),
      format(item.above_upper, oneDecimalPercent), format(item.n_intervals, integer), format(item.mean_width, oneDecimal)
    ], item.model === (summary.planning_model || summary.model));
  }
}

write("forecast-week", date(summary.forecast_week));
if (runMode) {
  $("run-mode-group").hidden = false;
  write("run-mode", runMode === "live" ? "Live" : "Historical");
}
const modeled = format(summary.training_skus ?? skus.length, integer);
write("sku-count", Number.isFinite(summary.clean_skus) ? `${modeled} of ${format(summary.clean_skus, integer)} cleaned` : modeled);
$("missing-data").hidden = Boolean(skus.length);
if (skus.length) {
  $("planning").hidden = false;
  $("saved-order-plan").href = savedOrderPlanUrl();
  const model = name(summary.planning_model || summary.model, modelNames);
  const {review_skus: reviews, review_zero_weeks: weeks, held_skus: holds} = summary;
  const noSales = Number.isFinite(weeks) ? `${format(weeks, integer)}+ consecutive weeks without sales` : "no recorded sales";
  const flagged = Number.isFinite(reviews)
    ? ` ${format(reviews, integer)} ${reviews === 1 ? "SKU" : "SKUs"} flagged for ${noSales}.` : "";
  const assumedBalances = runMode === "historical" && holds === skus.length && skus.every(item =>
    item.hold_reasons?.includes("assumed_stock") && item.hold_reasons.includes("unverified_receipts"));
  const holdContext = assumedBalances ? " because stock is assumed and receipts are unverified" : "";
  const held = Number.isFinite(holds)
    ? ` ${format(holds, integer)} ${holds === 1 ? "SKU" : "SKUs"} on hold${holdContext}.` : "";
  const expiry = runMode === "live" && validApprovalWindow
    ? ` Approval window ends ${utcDateTime.format(approvalExpiry)} UTC.` : "";
  write("planning-notice", `${model} snapshot. ${format(summary.service_quantile, percent)} protection target.${flagged}${held}${expiry}`);
  $("approval-export-note").hidden = runMode !== "live";
  $("approval-run-id").hidden = !validLiveRunId || runMode !== "live";
  if (validLiveRunId && runMode === "live") write("approval-run-value", summary.run_id);
  if (!summary.sku_lead_times) {
    const protection = summary.lead_weeks + summary.review_weeks;
    const cutoff = summary.forecast_week && summary.protection_end_exclusive
      ? receiptCutoff(summary.protection_end_exclusive)
      : Number.isFinite(protection) ? `Count only inbound due within ${protection} weeks.` : "Count only eligible inbound.";
    write("inbound-rule", cutoff);
  }
  search.addEventListener("input", filterCatalog);
  select.addEventListener("change", renderProduct);
  for (const {input} of inventoryFields) {
    input.addEventListener("input", () => {
      inventoryIsTrial = true;
      updateOrder();
    });
  }
  $("inventory-reset").addEventListener("click", resetInventory);
  filterCatalog();
  if (runMode === "live") {
    window.addEventListener("focus", refreshApproval);
    document.addEventListener("visibilitychange", refreshApproval);
    refreshApproval();
  }
}
const period = `Weeks starting ${date(summary.test_start)} through ${date(summary.test_end)}.`;
if (policies.length) {
  $("policies").hidden = false;
  const switchedModel = summary.planning_policy === "forecast" && summary.planning_model && summary.planning_model !== summary.model;
  const replayModel = switchedModel ? ` The forecast replay uses ${name(summary.model, modelNames)}.` : "";
  write("policy-period", period + replayModel);
  const leadTime = summary.sku_lead_times ? "Lead times vary by SKU" : `Lead time ${format(summary.lead_weeks)} wk`;
  write("policy-assumptions", `${leadTime}, review every ${format(summary.review_weeks)} wk. Holding ${format(summary.holding_cost, costRate)}/unit-week, shortage ${format(summary.shortage_cost, costRate)}/lost unit.`);
  renderPolicies();
}
if (metrics.length) {
  $("evaluation").hidden = false;
  write("evaluation-period", `Rolling backtest. ${period} The configured planning model is highlighted.`);
  write("metric-note", `WAPE is total absolute error divided by total observed units. MASE scales absolute error by each SKU's historical naive error. Coverage and upper misses use SKU-weeks with valid ${format(summary.interval_level, percent)} interval bounds. Mean interval width is in units.`);
  const dropdown = $("evaluation-segment");
  for (const segment of new Set(metrics.map(item => item.segment))) {
    dropdown.append(new Option(name(segment, segmentNames), segment));
  }
  if (Array.from(dropdown.options).some(option => option.value === "all")) dropdown.value = "all";
  dropdown.addEventListener("change", renderMetrics);
  renderMetrics();
}
if (hasUciCredit) {
  $("data-credit").hidden = false;
} else if (summary.dataset) {
  $("data-source").hidden = false;
  write("data-source", `Dataset: ${summary.dataset}`);
}
if (typeof ResizeObserver !== "undefined") {
  const responsive = new ResizeObserver(entries => {
    for (const entry of entries) {
      if (entry.target.id === "policy-chart" && policies.length) policyChart();
      if (entry.target.id === "policy-table-scroll") updatePolicyTableScroll();
      if (entry.target.id === "demand-chart") {
        const product = catalog.get(select.value);
        if (product) demandChart(product);
      }
    }
  });
  if (skus.length) responsive.observe($("demand-chart"));
  if (policies.length) {
    responsive.observe($("policy-chart"));
    responsive.observe($("policy-table-scroll"));
  }
}
