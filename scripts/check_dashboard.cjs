const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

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
    const readyCandidate = snapshot.skus.find(item => item.order_status === "ready_for_approval" && item.order_ready_quantity > 0);
    const sku = readyCandidate?.sku ?? await products.last().getAttribute("value");
    await search.fill(sku);
    const filteredCount = await products.count();
    assert.ok(filteredCount > 0 && filteredCount < initialCount, "Search narrows the catalog");
    await picker.selectOption(sku);
    assert.equal(await page.locator("#product-id").textContent(), `SKU ${sku}`);
    assert.equal(await page.locator("#demand-chart svg").count(), 1);

    const selected = snapshot.skus.find(item => item.sku === sku);
    const order = page.locator("#order-quantity");
    const ready = page.locator("#order-ready-quantity");
    const status = page.locator("#order-status");
    const reasons = page.locator("#hold-reasons");
    const snapshotOrder = await order.textContent();
    const snapshotReady = await ready.textContent();
    const snapshotReasons = await reasons.textContent();
    assert.equal(await status.getAttribute("data-status"), selected.order_status);
    const readyQuantity = selected.order_ready_quantity;
    assert.equal(snapshotReady, readyQuantity === null ? "\u2014" : readyQuantity.toLocaleString("en-GB"));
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
    assert.equal(await ready.textContent(), "\u2014");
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
    assert.equal(await status.getAttribute("data-status"), selected.order_status);
    assert.equal(await reasons.textContent(), snapshotReasons);

    await search.fill("zzz-no-such-stock-code-zzz");
    assert.equal(await products.count(), 0);
    assert.ok(await page.getByText("No products match your search.").isVisible());
    await search.clear();
    assert.equal(await products.count(), initialCount);

    const segment = page.getByRole("combobox", { name: "Demand segment" });
    const metrics = page.locator("#evaluation-table tr");
    const defaultRows = await metrics.allTextContents();
    await segment.selectOption("high_volume");
    assert.equal(await metrics.count(), snapshot.metrics.filter(item => item.segment === "high_volume").length);
    assert.notDeepEqual(await metrics.allTextContents(), defaultRows);
    assert.equal(await page.locator("#policy-table tr").count(), snapshot.policies.length);
    assert.deepEqual(errors, []);
    assert.deepEqual(externalRequests, []);
    console.log(`${file}: verified ${initialCount} offline SKU options, search, approval holds, inventory bounds and segments.`);
  } finally {
    await page.close();
  }
}

async function main(files) {
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROME_EXECUTABLE });
  try {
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
