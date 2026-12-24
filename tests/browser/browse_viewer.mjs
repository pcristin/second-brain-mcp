// Driven by browse_viewer.py against two disposable, loopback-only vaults.
import assert from "node:assert/strict";
import fs from "node:fs";
import { chromium } from "playwright-core";

async function exercise(browser, { url, code, edit }) {
  const context = await browser.newContext({ viewport: { width: 1360, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const origin = new URL(url).origin;
  let unexpected = false;
  await context.route("**/*", route => {
    const target = new URL(route.request().url());
    if (target.origin !== origin || target.href.includes(code)
        || (target.search && !/^\?v=[a-f0-9]{32}$/.test(target.search))) {
      unexpected = true;
      return route.abort();
    }
    return route.continue();
  });
  const title = async name => assert.equal(await page.locator("h1").innerText(), name);
  const results = page.locator(".results h2 a");
  const result = name => results.filter({ hasText: name });
  const link = name => page.getByRole("link", { name, exact: true });
  const form = page.locator('form[role="search"]');
  const query = form.locator("[name=query]");
  const scope = form.locator("[name=scope]");
  const kind = form.locator("[name=kind]");
  async function search(text, selectedScope = "", selectedKind = "") {
    await query.fill(text);
    await scope.selectOption(selectedScope);
    await kind.selectOption(selectedKind);
    await form.getByRole("button", { name: "Search" }).click();
    await title("Search the wiki");
  }
  async function layouts(name) {
    await page.mouse.move(0, 0);
    for (const [width, height] of [[320, 740], [390, 844], [1360, 900]]) {
      await page.setViewportSize({ width, height });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      if (process.env.VIEWER_SCREENSHOTS && width !== 320) {
        const file = name + (width === 390 ? "-mobile.png" : ".png");
        await page.screenshot({ path: process.env.VIEWER_SCREENSHOTS + "/" + file, fullPage: true });
      }
    }
  }
  await page.goto(url);
  assert.equal(await page.locator("script").count(), 0);
  await page.locator("#code").fill(code);
  await page.locator('form button[type=submit]').click();
  await title("Search the wiki");

  if (edit) {
    // Simulate a separate editor revising a file after results were issued.
    fs.appendFileSync(edit.path, edit.update);
    await result("Seed trays").click();
    await title("Page changed");
    assert.ok(!(await page.content()).includes(edit.update.trim()));
    await link("Back to results").click();
    await result("Seed trays").click();
    assert.ok((await page.locator("article").innerText()).includes(edit.update.trim()));
    const earlier = edit.path.replace("seed-trays.md", "early-rows.md");
    const sample = fs.readFileSync(edit.path, "utf8").replace("Seed trays", "Early rows");
    fs.writeFileSync(earlier, sample, { flag: "wx" });
    await page.goBack();
    assert.deepEqual(await results.allInnerTexts(), ["Early rows", "Seed trays"]);
    assert.ok(await results.first().evaluate(anchor => document.activeElement !== anchor));
  } else {
    assert.equal(await results.count(), 6);
    await layouts("browse-index");
    const other = await context.newPage();
    other.setDefaultTimeout(5000);
    await other.goto(page.url());
    await results.nth(2).click();
    await other.locator(".results h2 a").nth(4).click();
    assert.equal(await page.locator("script").count(), 0);
    await page.goBack();
    await other.goBack();
    assert.equal(await page.evaluate(() => history.state.index), 2);
    assert.equal(await other.evaluate(() => history.state.index), 4);
    assert.ok(await results.nth(2).evaluate(anchor => document.activeElement === anchor));
    assert.ok(await other.locator(".results h2 a").nth(4).evaluate(anchor => document.activeElement === anchor));
    await other.close();
    const plain = await browser.newContext({ javaScriptEnabled: false });
    await plain.addCookies(await context.cookies());
    const fallback = await plain.newPage();
    fallback.setDefaultTimeout(5000);
    await fallback.goto(page.url());
    const selected = fallback.locator(".results h2 a").nth(1);
    await selected.click();
    await fallback.getByRole("link", { name: "Back to results" }).click();
    assert.ok(await selected.evaluate(anchor => document.activeElement === anchor));
    await plain.close();
    // One click to the decision, a second to its evidence and a third to return.
    await result("Moon garden markers").click();
    await title("Moon garden markers");
    assert.match(await page.locator("article").innerText(), /three corners of a triangle/);
    await layouts("browse-decision");
    await page.locator("article a").filter({ hasText: "Field notes from the dusk trial" }).click();
    await title("Field notes from the dusk trial");
    assert.match(await page.locator("article").innerText(), /All six could tell the triangle/);
    await page.locator(".backlinks a").filter({ hasText: "Moon garden markers" }).click();
    await title("Moon garden markers");
    await link("Back to results").click();

    await search("one triangular marker");
    assert.deepEqual(await results.allInnerTexts(), ["Moon garden markers"]);
    assert.equal(await page.locator(".summary p mark").innerText(), "one triangular marker");

    await search("", "garden");
    await link("Next").click();
    assert.ok(await page.getByText("Page 2 of 2", { exact: true }).isVisible());
    assert.equal(await results.count(), 1);
    await form.getByRole("button", { name: "Search" }).focus();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    assert.ok(await results.evaluate(anchor => document.activeElement === anchor));
    await page.keyboard.press("Enter");
    await title("Moths at the west trellis");
    await page.goBack();
    assert.equal(await scope.inputValue(), "garden");
    assert.ok(await page.getByText("Page 2 of 2", { exact: true }).isVisible());
    assert.ok(await results.evaluate(anchor => document.activeElement === anchor));
    await link("Previous").click();

    await result("The lantern walk").click();
    assert.match(await page.locator("article").innerText(), /Unavailable link/);
    assert.equal(await page.getByRole("link", { name: /Unavailable link|Seed library ledger/ }).count(), 0);
    const choices = page.locator(".choices a");
    assert.equal(await choices.count(), 2);
    await link("Planting map (2 matches)").click();
    assert.ok(await page.locator(".choices").evaluate(section => document.activeElement === section));
    await choices.filter({ hasText: "north-bed.md" }).click();
    await title("Planting map");
    assert.match(await page.locator("article").innerText(), /north bed runs from the gate/);
    await link("Back to results").click();
    assert.ok(await result("The lantern walk").evaluate(anchor => document.activeElement === anchor));

    await search("gloves", "global", "source");
    assert.deepEqual(await results.allInnerTexts(), ["Field notes from the dusk trial"]);
    await results.click();
    await page.goBack();
    assert.equal(await query.inputValue(), "gloves");
    assert.equal(await scope.inputValue(), "global");
    assert.equal(await kind.inputValue(), "source");
    await search("ABRIÓ", "garden");
    assert.deepEqual(await results.allInnerTexts(), ["Flores de noche"]);
    await search("noon sunflowers");
    assert.ok(await page.getByRole("heading", { name: "No pages found" }).isVisible());
    await link("Clear filters").click();
    assert.equal(await query.inputValue(), "");
    assert.equal(await results.count(), 6);
  }
  assert.equal(unexpected, false);
}

async function main() {
  const input = JSON.parse(fs.readFileSync(0, "utf8"));
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    await exercise(browser, input);
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  // Avoid printing browser traces containing the credential or temporary paths.
  console.error(error.name, error.stack.split("\n").find(line => line.includes("browse_viewer.mjs:")));
  process.exitCode = 1;
});
