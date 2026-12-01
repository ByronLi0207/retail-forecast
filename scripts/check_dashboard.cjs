const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

const statusLabels = {
  hold: "On hold",
  no_order: "No order needed",
  scenario_ready: "Historical scenario",
  ready_for_approval: "Ready for approval",
};

function displayQuantity(quantity) {
  return quantity === null ? "\u2014" : quantity.toLocaleString("en-GB");
}

async function checkLiveRollover(browser, file) {
  const page = await browser.newPage({ locale: "en-GB", timezoneId: "Pacific/Honolulu" });
  try {
    const html = await fs.readFile(file, "utf8");
    const runData = /(<script[^>]+id="run-data"[^>]*>)([^]*?)(<\/script>)/;
    const snapshot = JSON.parse(html.match(runData)[2]);
    snapshot.summary.run_mode = "live";
    snapshot.summary.forecast_week = "2026-11-30";
    snapshot.summary.approval_starts_at = "2026-11-30T05:00:00Z";
    snapshot.summary.approval_expires_at = "2026-12-07T05:00:00Z";
    snapshot.summary.service_quantile = 0.90;
    snapshot.summary.planning_policy = "buffered_baseline";
    Object.assign(snapshot.skus[0], { order_status: "ready_for_approval", order_quantity: 123, order_ready_quantity: 123,
      scenario_quantity: null, hold_reasons: [] });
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
    const quantity = page.locator("#order-ready-quantity");
    const reasons = page.locator("#hold-reasons");
    assert.equal(await status.getAttribute("data-status"), "ready_for_approval");
    assert.equal(await quantity.textContent(), "123");
    await page.clock.fastForward(60_000);
    assert.equal(await status.getAttribute("data-status"), "hold", "Open tab expires without a UI event");
    assert.equal(await quantity.textContent(), displayQuantity(null));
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
    ]) {
      const saved = snapshot.summary[field];
      snapshot.summary[field] = invalid;
      await render();
      assert.equal(await status.getAttribute("data-status"), "hold");
      assert.equal(await quantity.textContent(), displayQuantity(null));
      assert.match(await reasons.textContent(), /unverified snapshot/i);
      snapshot.summary[field] = saved;
    }
    console.log(`${file}: verified live expiry in an open tab, invalid expiry holds, and matched Q90 policy views.`);
  } finally {
    await page.close();
  }
}

async function checkDashboard(browser, file) {
  const page = await browser.newPage({ locale: "en-GB" });
  try {
    const errors = [];
    const externalRequests = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route(/^https?:/, route => {
      externalRequests.push(route.request().url());
      return route.abort();
    });
    await page.goto(pathToFileURL(path.resolve(file)).href);
    const snapshot = JSON.parse(await page.locator("#run-data").textContent());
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
    const order = page.locator("#order-quantity");
    const ready = page.locator("#order-ready-quantity");
    const scenario = page.locator("#scenario-quantity");
    const status = page.locator("#order-status");
    const reasons = page.locator("#hold-reasons");
    const savedSource = page.locator("#inventory-source");
    const inputSource = page.locator("#inventory-input-source");
    const snapshotOrder = await order.textContent();
    const snapshotReady = await ready.textContent();
    const snapshotScenario = await scenario.textContent();
    const snapshotReasons = await reasons.textContent();
    assert.equal(await status.getAttribute("data-status"), selected.order_status);
    assert.equal(await status.textContent(), statusLabels[selected.order_status]);
    assert.equal(snapshotReady, displayQuantity(selected.order_ready_quantity));
    assert.equal(snapshotScenario, displayQuantity(selected.scenario_quantity));
    assert.equal(await savedSource.getAttribute("data-source"), selected.inventory_source);
    assert.equal(await inputSource.getAttribute("data-source"), selected.inventory_source);
    const cutoff = await page.locator("#inbound-rule").textContent();
    assert.ok(cutoff.includes(snapshot.summary.forecast_week));
    assert.ok(cutoff.includes(snapshot.summary.protection_end_exclusive));

    const onHand = page.getByRole("textbox", { name: "On hand (units)" });
    const inbound = page.getByRole("textbox", { name: "Inbound (units)" });
    const snapshotOnHand = await onHand.inputValue();
    const snapshotInbound = await inbound.inputValue();
    await onHand.fill("0");
    await inbound.fill("0");
    assert.equal(await order.textContent(), await page.locator("#target-stock").textContent());
    assert.equal(await status.getAttribute("data-status"), "hold");
    assert.match(await reasons.textContent(), /what-if inventory/i);
    assert.equal(await ready.textContent(), displayQuantity(null));
    assert.equal(await scenario.textContent(), displayQuantity(null));
    assert.equal(await savedSource.getAttribute("data-source"), selected.inventory_source);
    assert.equal(await inputSource.getAttribute("data-source"), "scenario");
    await inbound.fill("3999999996");
    assert.notEqual(await inbound.getAttribute("aria-invalid"), "true");
    assert.equal(await order.textContent(), "0");
    await inbound.fill("3999999997");
    assert.equal(await inbound.getAttribute("aria-invalid"), "true");
    await inbound.fill(snapshotInbound);
    await onHand.fill("999999999");
    assert.equal(await order.textContent(), "0");
    await onHand.fill("-1");
    assert.equal(await onHand.getAttribute("aria-invalid"), "true");
    await onHand.fill(snapshotOnHand);
    assert.match(await reasons.textContent(), /what-if inventory/i);
    await page.getByRole("button", { name: "Reset inventory to snapshot" }).click();
    assert.equal(await order.textContent(), snapshotOrder);
    assert.equal(await ready.textContent(), snapshotReady);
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
      assert.equal(await ready.textContent(), displayQuantity(null));
      assert.equal(await scenario.textContent(), displayQuantity(null));
    }

    const segment = page.getByRole("combobox", { name: "Demand segment" });
    const metrics = page.locator("#evaluation-table tr");
    const defaultRows = await metrics.allTextContents();
    await segment.selectOption("high_volume");
    assert.equal(await metrics.count(), snapshot.metrics.filter(item => item.segment === "high_volume").length);
    assert.notDeepEqual(await metrics.allTextContents(), defaultRows);
    assert.equal(await page.locator("#policy-table tr").count(), snapshot.policies.length);
    assert.deepEqual(errors, []);
    assert.deepEqual(externalRequests, []);
    console.log(`${file}: verified ${initialCount} offline SKU options, search, order states, stock provenance and segments.`);
  } finally {
    await page.close();
  }
}

async function main(files) {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROME_EXECUTABLE });
  try {
    await checkLiveRollover(browser, files[0]);
    for (const file of files) await checkDashboard(browser, file);
  } finally {
    await browser.close();
  }
}

const files = process.argv.slice(2);
main(files.length ? files : ["docs/index.html"]).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
