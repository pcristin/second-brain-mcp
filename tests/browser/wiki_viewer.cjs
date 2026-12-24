// Invoked by wiki_viewer.py. Browser tooling is a test dependency only.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const { chromium } = require("playwright-core");

async function exercise(browser, { url, code, previous, path, digest }) {
  const context = await browser.newContext({ viewport: { width: 1360, height: 900 } });
  const requests = [];
  await context.route("**/*", route => {
    const request = route.request();
    const gate = request.url() === url && request.method() === "GET";
    const open = request.url() === url + "open" && request.method() === "POST";
    requests.push(gate ? "gate" : open ? "open" : "unexpected");
    return gate || open ? route.continue() : route.abort();
  });
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const failures = [];
  page.on("pageerror", () => failures.push("script"));
  page.on("console", m => {
    if (m.text().includes("Content Security Policy")) failures.push("CSP");
  });
  const screenshot = async name => {
    if (!previous && process.env.VIEWER_SCREENSHOTS) {
      await page.screenshot({ path: process.env.VIEWER_SCREENSHOTS + "/" + name + ".png", fullPage: true });
    }
  };
  async function fits() {
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  const field = page.getByLabel("Access code");
  async function submit(value, status) {
    await field.fill(value);
    const [response] = await Promise.all([
      page.waitForNavigation({ waitUntil: "load" }),
      field.press("Enter"),
    ]);
    assert.equal(response.status(), status);
    assert.match(response.headers()["cache-control"], /no-store/);
    assert.ok(!page.url().includes(value));
    assert.ok(!(await response.text()).includes(value));
  }
  await page.goto(url);
  assert.equal(await field.getAttribute("type"), "password");
  assert.equal(await page.getByRole("button", { name: "Open citation" }).count(), 1);
  await screenshot("access");
  await page.setViewportSize({ width: 320, height: 740 });
  await fits();
  await submit(previous || "incorrect", 403);
  assert.equal(await field.getAttribute("aria-invalid"), "true");
  assert.ok(await page.getByRole("alert").isVisible());
  await fits();
  await submit(code, 200);
  const title = previous ? "Field notes" : "Moon garden markers";
  assert.ok(await page.getByRole("heading", { name: title, level: 1 }).isVisible());
  assert.equal(await page.locator(".status").innerText(), "Active");
  assert.equal(await page.locator("aside code").count(), 2);
  assert.deepEqual(await page.locator("aside code").allTextContents(), [path, digest]);
  assert.equal(await page.locator("a, img, script, iframe, link, form, button, input, [contenteditable]").count(), 0);
  if (previous) {
    assert.match(await page.locator("article").innerText(), /<script>document\.body\.remove/);
    assert.equal(await page.locator("pre").innerText(), "a".repeat(500));
  } else {
    assert.match(await page.locator("blockquote").innerText(), /identify them by touch after dark/);
    assert.match(await page.locator("article p").innerText(), /three corners of a triangle/);
    assert.equal(await page.locator("time").getAttribute("datetime"), "2026-04-18");
  }
  await fits();
  await page.setViewportSize({ width: 390, height: 844 });
  await screenshot("mobile");
  await page.setViewportSize({ width: 1360, height: 900 });
  await fits();
  await screenshot("decision");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  assert.ok(await page.locator("details p").isVisible());
  assert.deepEqual(await context.cookies(), []);
  assert.deepEqual(failures, []);
  assert.deepEqual(requests, ["gate", "open", "open"]);
  for (const route of ["save", "mcp"]) {
    const response = await context.request.post(url + route, {
      form: { code },
      headers: { Origin: new URL(url).origin },
      maxRedirects: 0,
    });
    assert.equal(response.status(), 404);
  }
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
  // Browser traces and action logs can contain the value passed to fill().
  console.error(error.name, error.stack.split("\n").find(line => line.includes("wiki_viewer.cjs:")));
  process.exitCode = 1;
});
