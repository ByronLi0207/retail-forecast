const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const useChrome = process.env.PLAYWRIGHT_CHROME_CHANNEL === "chrome";
const { chromium } = require(useChrome ? "playwright-core" : "playwright");

const statusLabels = {
  hold: "On hold",
  no_order: "No order needed",
  scenario_ready: "Historical scenario",
  ready_for_approval: "Ready for review (advisory)",
};

function displayQuantity(quantity) {
  return quantity === null ? "\u2014" : quantity.toLocaleString("en-GB");
}

async function checkLiveRollover(browser, file) {
  const page = await browser.newPage({ locale: "en-GB", timezoneId: "Pacific/Honolulu" });
  try {
    const html = await fs.readFile(file, "utf8");
    const runData = /(<template id="run-data">)([^]*?)(<\/template>)/;
    const snapshot = JSON.parse(html.match(runData)[2]);
    snapshot.summary.run_mode = "live";
    snapshot.summary.forecast_week = "2026-11-30";
    snapshot.summary.approval_starts_at = "2026-11-30T05:00:00Z";
    snapshot.summary.approval_expires_at = "2026-12-07T05:00:00Z";
    snapshot.summary.run_id = "0123456789abcdef0123456789abcdef";
    snapshot.summary.service_quantile = 0.90;
    snapshot.summary.planning_policy = "buffered_baseline";
    Object.assign(snapshot.skus[0], { order_status: "ready_for_approval", order_quantity: 123, order_ready_quantity: 123,
      scenario_quantity: null, hold_reasons: [], point: 17.25, lower: 6.25, upper: 25.25 });
    Object.assign(snapshot.skus[1], { order_status: "no_order", order_quantity: 0, order_ready_quantity: null,
      scenario_quantity: null, hold_reasons: [],
      review_required: true, activity_disposition: { as_of: "2026-11-30", decision: "confirm_active",
        reason: "Buyer verified the <b>relisted</b> item." },
      qualifying_receipts: [{ due_week: "2026-12-07", units: 30 }, { due_week: "2026-12-14", units: 20 }],
      later_receipts: [{ due_week: "2026-12-21", units: 40 }],
      pre_arrival_shortage_weeks: ["2026-11-30", "2026-12-07"] });
    const testUrl = "https://dashboard.test/";
    await page.route(testUrl, route => route.fulfill({
      contentType: "text/html; charset=UTF-8",
      body: html.replace(runData, (_, open, data, close) =>
        `${open}${JSON.stringify(snapshot).replaceAll("<", "\\u003c")}${close}`),
    }));
    const render = () => page.goto(testUrl);
    await page.clock.install({ time: new Date("2026-12-07T04:59:00Z") });
    await render();
    const status = page.locator("#order-status");
    const quantity = page.locator("#order-quantity");
    const reasons = page.locator("#hold-reasons");
    assert.equal(await status.getAttribute("data-status"), "ready_for_approval");
    assert.equal(await status.textContent(), statusLabels.ready_for_approval);
    assert.equal(await quantity.textContent(), "123");
    assert.equal(await page.locator("#point-value").textContent(), "17 units",
      "Point forecasts display whole units");
    assert.equal(await page.locator("#interval-value").textContent(), "6 to 25 units",
      "Prediction intervals display whole units");
    assert.deepEqual((await page.locator("#history-table tr").last().locator("td").allTextContents()).slice(1),
      ["17", "6 to 25"], "Forecast detail values display the same whole units");
    assert.equal(await page.locator("#demand-chart .forecast-point title").textContent(), "17 units (6 to 25)",
      "Forecast chart tooltips display the same whole units");
    assert.equal(await page.locator(".order-panel").getByText("123", { exact: true }).count(), 1,
      "The approved quantity is shown once");
    const exportNote = page.locator("#approval-export-note");
    assert.match(await exportNote.textContent(), /retail-forecast export-approval.*latest live snapshot/i);
    assert.match(await exportNote.textContent(), new RegExp(snapshot.summary.run_id));

    const sku = page.getByRole("combobox", { name: "Select product" });
    await sku.selectOption(snapshot.skus[1].sku);
    assert.equal(await status.getAttribute("data-status"), "no_order");
    assert.equal(await page.locator("#order-quantity").textContent(), "0");
    assert.equal(await page.locator("#order-review strong").textContent(), "Activity confirmed");
    assert.match(await page.locator("#review-reason").textContent(), /30 Nov 2026.*Buyer verified the <b>relisted<\/b> item/);
    assert.equal(await page.locator("#review-reason b").count(), 0);
    assert.match(await page.locator("#qualifying-receipts").textContent(), /7 Dec 2026 \(30 units\).*14 Dec 2026 \(20 units\)/);
    assert.match(await page.locator("#later-receipts").textContent(), /21 Dec 2026 \(40 units\)/);
    const risk = page.locator("#pre-arrival-shortage");
    assert.match(await risk.textContent(), /projected shortage.*30 Nov 2026.*7 Dec 2026/i);
    await page.getByRole("textbox", { name: "On hand (units)" }).fill("0");
    assert.equal(await page.locator("#qualifying-receipts").isVisible(), false);
    assert.equal(await page.locator("#later-receipts").isVisible(), false);
    assert.equal(await risk.isVisible(), false);
    await page.getByRole("button", { name: "Reset inventory to snapshot" }).click();
    assert.equal(await risk.isVisible(), true);
    await sku.selectOption(snapshot.skus[0].sku);

    await page.clock.fastForward(60_000);
    assert.equal(await status.getAttribute("data-status"), "hold", "Open tab expires without a UI event");
    assert.equal(await quantity.textContent(), "123");
    assert.match(await reasons.textContent(), /stale snapshot/i);
    await page.getByRole("button", { name: "Reset inventory to snapshot" }).click();
    assert.equal(await status.getAttribute("data-status"), "hold");
    assert.deepEqual(await page.locator("#policy-decisions dt").allTextContents(),
      ["Buffered Q90 (configured)", "Forecast Q90", "Cheapest tested"]);
    assert.match(await page.locator("#policy-highlight").textContent(), /At matched Q90/);
    assert.match(await page.locator("#matched-legend").textContent(), /Matched Q90/);
    assert.equal(await page.locator('#policy-chart .selected-halo[data-quantile="0.9"]').count(), 2);

    for (const [field, invalid] of [
      ["approval_starts_at", undefined],
      ["approval_expires_at", undefined],
      ["approval_expires_at", "2027-02-30T05:00:00Z"],
      ["approval_expires_at", "2027-01-04T05:00:00"],
      ["run_id", undefined],
      ["run_id", "unknown"],
    ]) {
      const saved = snapshot.summary[field];
      snapshot.summary[field] = invalid;
      await render();
      assert.equal(await status.getAttribute("data-status"), "hold");
      assert.equal(await quantity.textContent(), "123");
      assert.match(await reasons.textContent(), /unverified snapshot/i);
      snapshot.summary[field] = saved;
    }
    Object.assign(snapshot.skus[1], {
      order_status: "hold",
      hold_reasons: ["unreconciled_receipts", "activity_review"],
      activity_disposition: { as_of: "2026-11-30", decision: "keep_on_hold", reason: "Listing remains paused." }
    });
    await render();
    await sku.selectOption(snapshot.skus[1].sku);
    assert.equal(await page.locator("#order-review strong").textContent(), "Activity hold retained");
    assert.match(await page.locator("#review-reason").textContent(), /Listing remains paused/);
    assert.match(await reasons.textContent(), /Unknown receipt SKU needs reconciliation/);
    console.log(`${file}: verified advisory readiness, saved arrival risk, live expiry, and matched Q90 policy views.`);
  } finally {
    await page.close();
  }
}

async function checkSavedOrderPlan(page, snapshot) {
  const link = page.getByRole("link", { name: "Download saved order plan (CSV)" });
  assert.ok(await link.isVisible(), "The dashboard offers a saved order plan download");
  const [download] = await Promise.all([page.waitForEvent("download"), link.click()]);
  assert.equal(download.suggestedFilename(), "saved-order-plan.csv");
  const csv = await fs.readFile(await download.path(), "utf8");
  const [header, ...rows] = csv.replace(/^\uFEFF/, "").trimEnd().split(/\r?\n/);
  const columns = header.split(",");
  assert.equal(rows.length, snapshot.skus.length, "The download includes held and unfiltered SKUs");
  for (const [index, line] of rows.entries()) {
    const row = Object.fromEntries(line.split(",").map((value, column) => [columns[column], value]));
    const saved = snapshot.skus[index];
    assert.equal(row.sku, saved.sku);
    assert.equal(row.review_week, snapshot.summary.forecast_week);
    assert.equal(row.order_quantity, String(saved.order_quantity ?? ""));
    assert.equal(row.saved_order_status, saved.order_status);
    assert.equal(row.hold_reasons, saved.hold_reasons.join("; "));
  }
}

async function checkEmbeddedFavicon(page) {
  const icon = page.locator('head link[rel~="icon"]');
  assert.equal(await icon.count(), 1, "Dashboard declares one favicon");
  assert.match(await icon.getAttribute("href"), /^data:image\//, "Favicon is embedded in the dashboard");
  await icon.evaluate(async link => {
    const image = new Image();
    image.src = link.href;
    await image.decode();
  });
}

async function checkDashboard(browser, file, width) {
  const page = await browser.newPage({ locale: "en-GB", viewport: { width, height: 900 } });
  try {
    const errors = [];
    const externalRequests = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route(/^https?:/, route => {
      externalRequests.push(route.request().url());
      return route.abort();
    });
    await page.goto(pathToFileURL(path.resolve(file)).href);
    await checkEmbeddedFavicon(page);
    const snapshot = JSON.parse(await page.locator("#run-data").evaluate(element => element.content.textContent));
    const notice = await page.locator("#planning-notice").textContent();
    const { review_skus: reviews, review_zero_weeks: weeks, held_skus: holds } = snapshot.summary;
    assert.ok(notice.includes(`${displayQuantity(reviews)} ${reviews === 1 ? "SKU" : "SKUs"} flagged`));
    assert.ok(notice.includes(`${weeks}+ consecutive weeks without sales`));
    assert.ok(notice.includes(`${displayQuantity(holds)} ${holds === 1 ? "SKU" : "SKUs"} on hold`));
    if (snapshot.summary.run_mode === "historical" && holds === snapshot.skus.length && snapshot.skus.every(item =>
      item.hold_reasons.includes("assumed_stock") && item.hold_reasons.includes("unverified_receipts"))) {
      assert.match(notice, /on hold because stock is assumed and receipts are unverified/i,
        "The dashboard explains why all orders are held when stock and receipts are unverified");
    }
    const search = page.getByRole("searchbox", { name: "Search catalog" });
    const picker = page.getByRole("combobox", { name: "Select product" });
    const products = picker.locator("option");
    const initialCount = await products.count();
    assert.equal(initialCount, snapshot.skus.length);
    assert.ok(initialCount > 1);
    const queueCandidate = snapshot.skus.find(item => ["scenario_ready", "ready_for_approval"].includes(item.order_status));
    const sku = queueCandidate?.sku ?? await products.last().getAttribute("value");
    await search.fill(sku);
    const filteredCount = await products.count();
    assert.ok(filteredCount > 0 && filteredCount < initialCount, "Search narrows the catalog");
    await picker.selectOption(sku);
    assert.equal(await page.locator("#product-id").textContent(), `SKU ${sku}`);
    assert.equal(await page.locator("#demand-chart svg").count(), 1);

    const selected = snapshot.skus.find(item => item.sku === sku);
    assert.equal(await page.locator("#reorder-point").count(), 0);
    assert.equal(await page.locator("#target-stock").textContent(), displayQuantity(selected.target_stock));
    const order = page.locator("#order-quantity");
    const scenario = page.locator("#scenario-quantity");
    const status = page.locator("#order-status");
    const reasons = page.locator("#hold-reasons");
    const savedSource = page.locator("#inventory-source");
    const inputSource = page.locator("#inventory-input-source");
    const snapshotOrder = await order.textContent();
    const snapshotScenario = await scenario.textContent();
    const snapshotReasons = await reasons.textContent();
    assert.equal(await status.getAttribute("data-status"), selected.order_status);
    assert.equal(await status.textContent(), statusLabels[selected.order_status]);
    assert.equal(await page.getByText("Snapshot eligible", { exact: true }).count(), 0);
    assert.equal(snapshotScenario, displayQuantity(selected.scenario_quantity));
    assert.equal(await savedSource.getAttribute("data-source"), selected.inventory_source);
    assert.equal(await inputSource.getAttribute("data-source"), selected.inventory_source);
    const cutoff = await page.locator("#inbound-rule").textContent();
    assert.ok(cutoff.includes(snapshot.summary.forecast_week));
    assert.ok(cutoff.includes(selected.protection_end_exclusive ?? snapshot.summary.protection_end_exclusive));
    if (snapshot.summary.sku_lead_times) {
      assert.match(await page.locator("#policy-assumptions").textContent(), /Lead times vary by SKU/);
      const other = snapshot.skus.find(item => item.protection_end_exclusive !== selected.protection_end_exclusive);
      if (other) {
        await search.clear();
        await picker.selectOption(other.sku);
        assert.match(await page.locator("#inbound-rule").textContent(), new RegExp(other.protection_end_exclusive));
        await picker.selectOption(sku);
        assert.equal(await page.locator("#inbound-rule").textContent(), cutoff);
      }
    }
    if (snapshot.summary.calendar_receipts) {
      assert.match(cutoff, /from the .* review onward/);
      const firstWeek = snapshot.skus.find(item => item.qualifying_receipts.some(receipt =>
        (new Date(receipt.due_week) - new Date(snapshot.summary.forecast_week)) / 86400000 < 7));
      if (firstWeek) {
        await search.clear();
        await picker.selectOption(firstWeek.sku);
        const formatter = new Intl.DateTimeFormat("en-GB", {
          day: "numeric", month: "short", year: "numeric", timeZone: "UTC",
        });
        const listed = await page.locator("#qualifying-receipts").textContent();
        for (const receipt of firstWeek.qualifying_receipts) {
          assert.ok(listed.includes(`${formatter.format(new Date(receipt.due_week))} (${displayQuantity(receipt.units)}`));
        }
        await picker.selectOption(sku);
      }
    }

    const onHand = page.getByRole("textbox", { name: "On hand (units)" });
    const inbound = page.getByRole("textbox", { name: "Inbound (units)" });
    const snapshotOnHand = await onHand.inputValue();
    const snapshotInbound = await inbound.inputValue();
    await onHand.fill("0");
    await inbound.fill("0");
    const packSize = selected.pack_size ?? 1;
    const required = Math.max(selected.target_stock, selected.minimum_order_quantity ?? 0);
    const emptyStockOrder = selected.target_stock > 0 ? Math.ceil(required / packSize) * packSize : 0;
    assert.equal(await order.textContent(), displayQuantity(emptyStockOrder));
    assert.equal(await status.getAttribute("data-status"), "hold");
    assert.match(await reasons.textContent(), /what-if inventory/i);
    assert.equal(await scenario.textContent(), displayQuantity(null));
    assert.equal(await savedSource.getAttribute("data-source"), selected.inventory_source);
    assert.equal(await inputSource.getAttribute("data-source"), "scenario");
    await inbound.fill("3999999996");
    assert.notEqual(await inbound.getAttribute("aria-invalid"), "true");
    assert.equal(await order.textContent(), "0");
    assert.equal(await status.textContent(), "No order needed", "A zero what-if quantity needs no order");
    assert.equal(await reasons.isVisible(), false, "A zero what-if quantity has no order hold badge or reasons");
    assert.equal(await inputSource.getAttribute("data-source"), "scenario");
    await checkSavedOrderPlan(page, snapshot);
    await inbound.fill("3999999997");
    assert.equal(await inbound.getAttribute("aria-invalid"), "true");
    await inbound.fill(snapshotInbound);
    await onHand.fill("999999999");
    assert.equal(await order.textContent(), "0");
    for (const invalid of ["abc", "-50"]) {
      await onHand.fill(invalid);
      assert.equal(await onHand.getAttribute("aria-invalid"), "true");
      assert.match(await page.locator("#inventory-error").textContent(), /On hand must be a whole number from 0 to 999,999,999/);
      assert.equal(await order.textContent(), displayQuantity(null));
    }
    await onHand.fill(snapshotOnHand);
    assert.match(await reasons.textContent(), /what-if inventory/i);
    await page.getByRole("button", { name: "Reset inventory to snapshot" }).click();
    assert.equal(await order.textContent(), snapshotOrder);
    assert.equal(await scenario.textContent(), snapshotScenario);
    assert.equal(await status.getAttribute("data-status"), selected.order_status);
    assert.equal(await reasons.textContent(), snapshotReasons);
    assert.equal(await inputSource.getAttribute("data-source"), selected.inventory_source);

    await search.fill("zzz-no-such-stock-code-zzz");
    assert.equal(await products.count(), 0);
    assert.ok(await page.getByText("No products match your search.").isVisible());
    await search.clear();
    assert.equal(await products.count(), initialCount);
    const noOrder = snapshot.skus.find(item => item.order_status === "no_order");
    if (noOrder) {
      await picker.selectOption(noOrder.sku);
      assert.equal(await status.getAttribute("data-status"), "no_order");
      assert.equal(await status.textContent(), statusLabels.no_order);
      assert.equal(await order.textContent(), "0");
      assert.equal(await scenario.textContent(), displayQuantity(null));
    }

    const segment = page.getByRole("combobox", { name: "Demand segment" });
    const metrics = page.locator("#evaluation-table tr");
    const defaultRows = await metrics.allTextContents();
    await segment.selectOption("high_volume");
    assert.equal(await metrics.count(), snapshot.metrics.filter(item => item.segment === "high_volume").length);
    assert.notDeepEqual(await metrics.allTextContents(), defaultRows);
    await checkForecastAccuracyPrecision(segment, metrics, snapshot.metrics);
    assert.equal(await page.locator("#policy-table tr").count(), snapshot.policies.length);
    assert.deepEqual(errors, []);
    assert.deepEqual(externalRequests, []);
    console.log(`${file} at ${width}px: verified ${initialCount} SKUs, order states, saved plan download and forecast views.`);
  } finally {
    await page.close();
  }
}

async function checkForecastAccuracyPrecision(segment, metrics, snapshotMetrics) {
  const columns = [
    [2, "wape", /^[\d,]+\.\d%$/],
    [3, "mase", /^[\d,]+\.\d{2}$/],
    [4, "coverage", /^[\d,]+\.\d%$/],
    [5, "above_upper", /^[\d,]+\.\d%$/],
    [7, "mean_width", /^[\d,]+\.\d$/],
  ];
  for (const value of new Set(snapshotMetrics.map(item => item.segment))) {
    await segment.selectOption(value);
    const expected = snapshotMetrics.filter(item => item.segment === value);
    const rows = await metrics.evaluateAll(elements =>
      elements.map(row => Array.from(row.cells, cell => cell.textContent)));
    assert.equal(rows.length, expected.length);
    for (const [index, cells] of rows.entries()) {
      for (const [column, field, pattern] of columns) {
        if (Number.isFinite(expected[index][field])) {
          assert.match(cells[column], pattern, `Forecast accuracy ${value} ${field} uses fixed precision`);
        } else {
          assert.equal(cells[column], "\u2014");
        }
      }
    }
  }
}

async function checkBaselineMarker(browser, file) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
  try {
    for (const width of [1280, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(pathToFileURL(path.resolve(file)).href);
      await page.locator("#policy-chart").scrollIntoViewIfNeeded();
      const baseline = page.locator("#policy-chart .baseline-point");
      const visibleMarker = await baseline.evaluate(marker => {
        const { x, y, width, height } = marker.getBoundingClientRect();
        return document.elementFromPoint(x + width / 2, y + height / 2) === marker;
      });
      assert.ok(visibleMarker, `Baseline marker is visible at ${width}px`);
    }
  } finally {
    await page.close();
  }
}

async function checkPolicyTableScrollHint(browser, file) {
  const page = await browser.newPage({ viewport: { width: 390, height: 900 } });
  try {
    await page.goto(pathToFileURL(path.resolve(file)).href);
    const table = page.locator(".table-scroll").filter({ has: page.locator("#policy-table") });
    const hint = page.getByText("Scroll horizontally to see holding and total costs.");
    assert.ok(await table.evaluate(element => element.scrollWidth > element.clientWidth));
    assert.ok(await hint.isVisible(), "Users can see how to reach the cost columns at 390px");
    await table.focus();
    await page.keyboard.press("ArrowRight");
    await page.waitForFunction(() => document.getElementById("policy-table-scroll").scrollLeft > 0, undefined,
      { timeout: 2000 });
    const totalCost = table.getByRole("columnheader", { name: "Total cost" });
    await totalCost.scrollIntoViewIfNeeded();
    assert.ok(await totalCost.evaluate(header => {
      const right = header.getBoundingClientRect().right;
      const scrollRight = header.closest(".table-scroll").getBoundingClientRect().right;
      return right <= scrollRight + 1;
    }), "The total cost column is reachable");
    await page.setViewportSize({ width: 1280, height: 900 });
    await hint.waitFor({ state: "hidden" });
  } finally {
    await page.close();
  }
}

async function main(files) {
  const browser = await chromium.launch(useChrome
    ? { channel: "chrome" } : { executablePath: process.env.PLAYWRIGHT_CHROME_EXECUTABLE });
  try {
    await checkLiveRollover(browser, files[0]);
    for (const file of files) {
      await checkPolicyTableScrollHint(browser, file);
      await checkBaselineMarker(browser, file);
      for (const width of [1280, 390]) await checkDashboard(browser, file, width);
    }
  } finally {
    await browser.close();
  }
}

const files = process.argv.slice(2);
main(files.length ? files : ["docs/index.html"]).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
