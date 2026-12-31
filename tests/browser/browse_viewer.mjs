// Driven by browse_viewer.py against two disposable, loopback-only vaults.
import assert from "node:assert/strict";
import fs from "node:fs";
import { chromium } from "playwright-core";

async function screenshot(page, name) {
  if (process.env.VIEWER_SCREENSHOTS) {
    await page.mouse.move(0, 0);
    await page.screenshot({ path: process.env.VIEWER_SCREENSHOTS + "/" + name + ".png", fullPage: true });
  }
}

async function checkArrow(select) {
  await select.scrollIntoViewIfNeeded();
  const metrics = await select.evaluate(field => {
    const arrow = field.closest(".select-control").querySelector("svg.chevron-down");
    const box = field.getBoundingClientRect();
    const icon = arrow.getBoundingClientRect();
    const style = getComputedStyle(field);
    const x = icon.left + icon.width / 2, y = icon.top + icon.height / 2;
    return {
      oneArrow: style.appearance === "none" && icon.width > 0 && icon.height > 0,
      inset: box.right - icon.right, offset: y - (box.top + box.height / 2),
      textGap: parseFloat(style.paddingRight) - (box.right - icon.left),
      nativeTarget: document.elementFromPoint(x, y) === field,
    };
  });
  assert.ok(metrics.oneArrow);
  assert.ok(Math.abs(metrics.inset - 12) < 1 && Math.abs(metrics.offset) < 1);
  assert.ok(metrics.textGap > 0 && metrics.nativeTarget);
}

async function exercise(browser, { url, code, edit }) {
  const context = await browser.newContext({ viewport: { width: 1360, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const origin = new URL(url).origin;
  let unexpected = false;
  const guard = route => {
    const target = new URL(route.request().url());
    if (target.origin !== origin || target.href.includes(code)
        || (target.search && !/^\?v=[a-f0-9]{32}$/.test(target.search))) {
      unexpected = true;
      return route.abort();
    }
    return route.continue();
  };
  await context.route("**/*", guard);
  const title = name => page.getByRole("heading", { name, level: 1, exact: true }).waitFor();
  const results = page.locator(".results h2 a");
  const mapTitles = ["Planting map", "Planting map"];
  const result = name => results.filter({ hasText: name });
  const link = name => page.getByRole("link", { name, exact: true });
  const form = page.locator('form[role="search"]');
  const query = form.locator("[name=query]");
  const scope = form.getByRole("combobox", { name: "Scope", exact: true });
  const kind = form.getByRole("combobox", { name: "Type", exact: true });
  async function search(text, selectedScope = "", selectedKind = "") {
    await query.fill(text);
    await scope.selectOption(selectedScope);
    await kind.selectOption(selectedKind);
    await form.getByRole("button", { name: "Search" }).click();
    await title("Explore the wiki");
  }
  async function layouts(name) {
    const sizes = [[320, 740], [390, 844, "-mobile"], [880, 900, "-880"], [1360, 900, ""]];
    for (const [width, height, suffix] of sizes) {
      await page.setViewportSize({ width, height });
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      if (suffix !== undefined) await screenshot(page, name + suffix);
      if (name === "browse-index") {
        await checkArrow(scope);
        await checkArrow(kind);
      }
    }
  }
  async function decisions() {
    const panel = page.getByRole("region", { name: "Decision history" });
    const asOf = panel.getByLabel("As of (UTC)");
    const source = link("Read source paragraph");
    const cited = page.locator("aside code").last();
    const excerpt = panel.locator(".passage");
    const status = page.locator(".status");
    const clips = "Ribbed clips for moonflowers";
    const old = "Moon garden markers";
    const original = await cited.innerText();
    const replacement = (await panel.locator("code").getAttribute("title")).split(" ")[1];
    assert.match(replacement, /^[a-f0-9]{64}$/);
    assert.notEqual(replacement, original);
    assert.equal(await status.innerText(), "Superseded");
    assert.match(await excerpt.innerText(), /Use ribbed clips/);
    assert.equal(await panel.locator(".version").innerText(), clips);
    async function check(day) {
      await asOf.fill(day);
      await panel.getByRole("button", { name: "Check date" }).press("Enter");
      await panel.locator('time[datetime="' + day + '"]').waitFor();
      assert.ok(!page.url().includes(day));
      assert.equal(await page.locator("script").count(), 0);
      assert.equal(await cited.innerText(), original);
    }
    await check("2026-04-17");
    assert.match(await panel.innerText(), /No visible version/);
    assert.equal(await source.count(), 0);
    await check("2026-05-31");
    assert.match(await excerpt.innerText(), /Use triangular markers/);
    assert.equal(await panel.locator("code").getAttribute("title"), "SHA-256 " + original);
    await layouts("browse-historical");
    await check("2026-06-01");
    assert.match(await excerpt.innerText(), /Use ribbed clips/);
    const expected = await excerpt.innerText();
    await source.press("Enter");
    await title(clips);
    assert.equal(await status.innerText(), "Current");
    assert.equal(await asOf.inputValue(), "2026-06-01");
    assert.equal(await cited.innerText(), replacement);
    assert.equal(await page.locator("article #passage:target").innerText(), expected);
    assert.ok(await page.locator("#passage").evaluate(el => document.activeElement === el));
    await screenshot(page, "browse-passage");
    await link(old).click();
    await title(old);
    await page.setViewportSize({ width: 320, height: 720 });
    await link("Show current").click();
    await panel.getByRole("heading", { name: "Current decision" }).waitFor();
    assert.equal(await asOf.inputValue(), "");
    await page.setViewportSize({ width: 1360, height: 900 });
  }
  async function explore() {
    const home = page.url();
    await page.emulateMedia({ forcedColors: "active" });
    for (const select of [scope, kind]) {
      assert.notEqual(await select.evaluate(field => getComputedStyle(field).appearance), "none");
    }
    assert.equal(await form.locator(".chevron-down:visible").count(), 0);
    await page.emulateMedia({ forcedColors: "none" });
    await scope.press("End");
    assert.notEqual(await scope.inputValue(), "");
    await scope.press("Home");
    assert.equal(await scope.inputValue(), "");

    const folders = page.getByRole("navigation", { name: "Folders", exact: true });
    const branch = name => folders.locator("a.branch").filter({ has: page.getByText(name, { exact: true }) });
    const maps = branch("maps");
    assert.equal(await branch("projects").locator("span").innerText(), "4");
    assert.equal(await maps.locator("span").innerText(), "2");
    const expand = folders.getByLabel("Subfolders of projects");
    await expand.press("Space");
    assert.ok(await maps.isHidden());
    await expand.press("Enter");
    assert.ok(await maps.isVisible());
    await page.keyboard.press("Tab");
    assert.ok(await maps.evaluate(anchor => document.activeElement === anchor));
    await page.keyboard.press("Enter");
    const crumbs = page.getByRole("navigation", { name: "Breadcrumb" });
    await crumbs.getByText("maps", { exact: true }).waitFor();
    assert.deepEqual(await results.allInnerTexts(), mapTitles);
    const descriptions = await results.evaluateAll(links =>
      links.map(link => document.getElementById(link.getAttribute("aria-describedby")).textContent));
    assert.deepEqual(descriptions, ["wiki/projects/maps/north-bed.md", "wiki/projects/maps/south-bed.md"]);
    assert.equal(await maps.getAttribute("aria-current"), "page");
    assert.equal(await crumbs.locator('[aria-current="page"]').innerText(), "maps");
    await screenshot(page, "browse-maps");
    await crumbs.getByRole("link", { name: "projects" }).click();
    assert.equal(await results.count(), 4);
    await page.goto(home);
    const dates = page.getByRole("navigation", { name: "Created" });
    assert.ok(await dates.getByText("2026", { exact: true }).isVisible());
    assert.ok(await dates.getByRole("link", { name: /April/ }).isVisible());
    await dates.getByRole("link", { name: /March/ }).click();
    assert.deepEqual(await results.allInnerTexts(), mapTitles);
    await link("Remove March 2026 filter").click();
    assert.equal(await results.count(), 6);
  }
  async function mobile(javaScriptEnabled) {
    const phone = await browser.newContext({ javaScriptEnabled, hasTouch: true, viewport: { width: 390, height: 844 } });
    await phone.route("**/*", guard);
    await phone.addCookies(await context.cookies());
    const tab = await phone.newPage();
    tab.setDefaultTimeout(5000);
    await tab.goto(page.url());
    const toggle = tab.getByRole("button", { name: "Folders & dates" });
    const library = tab.locator(".library");
    if (javaScriptEnabled) {
      assert.ok(await library.isHidden());
      assert.equal(await toggle.getAttribute("aria-expanded"), "false");
      await toggle.click();
      assert.equal(await toggle.getAttribute("aria-expanded"), "true");
      await screenshot(tab, "browse-folders-mobile");
      await tab.setViewportSize({ width: 390, height: 480 });
      const tree = library.locator(".folders > ul");
      const currentVisible = () => tree.evaluate(group => {
        const row = group.querySelector("[aria-current]").getBoundingClientRect();
        const box = group.getBoundingClientRect();
        return row.top >= box.top && row.bottom <= box.bottom;
      });
      await tree.evaluate(group => { group.scrollTop = group.scrollHeight; });
      assert.equal(await currentVisible(), false);
      await toggle.tap();
      assert.ok(await library.isHidden());
      await toggle.press("Enter");
      assert.equal(await currentVisible(), true);
      await tab.setViewportSize({ width: 390, height: 844 });
    } else {
      assert.ok(await toggle.isHidden());
    }
    assert.ok(await library.isVisible());
    assert.ok(await tab.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    const disclosure = await library.getByLabel("Subfolders of projects").boundingBox();
    assert.ok(disclosure.width >= 44 && disclosure.height >= 44);
    await library.locator("nav.folders").getByText("maps", { exact: true }).tap();
    await tab.locator(".crumbs").getByText("maps", { exact: true }).waitFor();
    assert.deepEqual(await tab.locator(".results h2 a").allInnerTexts(), mapTitles);
    const selected = tab.locator(".results h2 a").nth(1);
    await selected.tap();
    await tab.getByRole("link", { name: "Back to results" }).tap();
    assert.ok(await selected.evaluate(anchor => document.activeElement === anchor));
    await phone.close();
  }
  await page.goto(url);
  assert.equal(await page.locator("script").count(), 0);
  await page.locator("#code").fill(code);
  await page.locator('form button[type=submit]').click();
  await title("Explore the wiki");

  if (edit) {
    // Simulate a separate editor revising a file after results were issued.
    fs.appendFileSync(edit.path, edit.update);
    await result("Seed trays").click();
    await title("Page changed");
    assert.ok(!(await page.content()).includes(edit.update.trim()));
    await link("Refresh citation").click();
    await title("Seed trays");
    assert.ok((await page.locator("article").innerText()).includes(edit.update.trim()));
    await page.goBack();
    await title("Page changed");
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
    await explore();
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
    await mobile(true);
    await mobile(false);
    // One click to the decision, a second to its evidence and a third to return.
    await result("Moon garden markers").click();
    await title("Moon garden markers");
    assert.match(await page.locator("article").innerText(), /three corners of a triangle/);
    await layouts("browse-decision");
    await decisions();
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
    assert.ok(await link("Skip to results").evaluate(anchor => document.activeElement === anchor));
    await page.keyboard.press("Enter");
    assert.ok(await page.locator("#results").evaluate(list => document.activeElement === list));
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
