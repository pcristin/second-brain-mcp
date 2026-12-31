// The nginx and Caddy fixtures both supply a synthetic key over stdin.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const https = require("node:https");
const { chromium } = require("playwright-core");

async function exercise(browser, { url, key, previous, digest, browse, source_digest }) {
  // The test certificate is self-signed and only the fixture URL is allowed.
  const context = await browser.newContext({ ignoreHTTPSErrors: true });
  const allowed = new Set([
    "GET " + url.slice(0, -1), "GET " + url, "POST " + url + "open", "POST " + url + "logout",
  ]);
  if (browse) allowed.add("POST " + url + "search");
  const permitted = request => allowed.has(request.method() + " " + request.url())
    || (browse && request.method() === "GET" && request.url().startsWith(url)
        && /^\?v=[a-f0-9]{32}$/.test(request.url().slice(url.length)));
  let unexpected = false;
  context.on("request", request => { if (!permitted(request)) unexpected = true; });
  await context.route("**/*", route => permitted(route.request()) ? route.continue() : route.abort());
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  const field = page.getByLabel("Viewer key");
  const heading = page.getByRole("heading", { name: "Moon garden markers" });
  const logout = page.getByRole("button", { name: "Sign out" });
  async function gate() {
    assert.equal(await field.getAttribute("type"), "password");
    if (digest) assert.ok(!(await page.content()).includes(digest));
    assert.equal(await page.locator("article, form[role=search]").count(), 0);
    assert.equal(await heading.count(), 0);
  }
  async function redirect(action) {
    const [response] = await Promise.all([page.waitForNavigation(), action()]);
    const post = await response.request().redirectedFrom().response();
    assert.equal(post.status(), 303);
    assert.equal(response.status(), 200);
    assert.match(post.headers()["cache-control"], /no-store/);
    assert.match(response.headers()["cache-control"], /no-store/);
    assert.ok(page.url() === url && !(await page.content()).includes(key));
  }

  const initial = await page.goto(url.slice(0, -1));
  assert.ok(page.url() === url && (await initial.securityDetails()).protocol.includes("TLS"));
  await gate();
  await field.fill(previous || "0".repeat(64));
  const [wrong] = await Promise.all([page.waitForNavigation(), field.press("Enter")]);
  assert.equal(wrong.status(), 403);
  assert.ok(await page.getByRole("alert").isVisible());
  await gate();
  await field.fill(key);
  await redirect(() => field.press("Enter"));
  const [cookie] = await context.cookies(url);
  assert.equal(cookie.name, "__Secure-sb-viewer");
  assert.ok(cookie.secure && cookie.httpOnly && cookie.sameSite === "Strict");
  assert.equal(cookie.path, "/viewer/");
  assert.equal((await context.cookies(new URL("/mcp", url).href)).length, 0);

  let bookmark = url;
  let expectedTitle = "Moon garden markers";
  if (browse) {
    const folders = page.locator("nav.folders");
    await folders.getByText("maps", { exact: true }).click();
    assert.deepEqual(await page.locator(".results h2").allInnerTexts(), ["Planting map", "Planting map"]);
    await folders.getByText("All folders", { exact: true }).click();
    const query = page.locator("input[type=search]");
    await query.fill("夜".repeat(60));
    await query.press("Enter");
    await page.getByRole("heading", { name: "No pages found" }).waitFor();
    await query.fill("triangular markers");
    await query.press("Enter");
    const entry = page.getByRole("link", { name: "Moon garden markers" });
    await entry.click();
    await heading.waitFor();
    const date = page.getByLabel("As of (UTC)");
    await date.fill("2026-05-31");
    await page.getByRole("button", { name: "Check date" }).click();
    await page.locator('.timeline time[datetime="2026-05-31"]').waitFor();
    assert.match(await page.locator(".passage").innerText(), /triangular markers/);
    assert.match(new URL(page.url()).search, /^\?v=[a-f0-9]{32}$/);
    await page.getByRole("link", { name: "Show current" }).click();
    await page.getByRole("heading", { name: "Current decision" }).waitFor();
    const excerpt = await page.locator(".passage").innerText();
    assert.match(excerpt, /ribbed clips/);
    assert.equal(await page.locator(".timeline code").getAttribute("title"), "SHA-256 " + source_digest);
    await page.getByRole("link", { name: "Read source paragraph" }).click();
    assert.equal(await page.locator("article #passage:target").innerText(), excerpt);
    assert.equal(await page.locator("aside code").last().innerText(), source_digest);
    await page.getByRole("link", { name: "Moon garden markers", exact: true }).click();
    await heading.waitFor();
    await page.locator("article a").click();
    expectedTitle = "Field notes from the dusk trial";
    assert.equal(await page.locator("h1").textContent(), expectedTitle);
    bookmark = page.url();
    assert.match(new URL(bookmark).search, /^\?v=[a-f0-9]{32}$/);
    await page.getByRole("link", { name: "Back to results" }).click();
    assert.equal(await query.inputValue(), "triangular markers");
  } else {
    assert.ok(await heading.isVisible());
    assert.match(await page.locator("blockquote").innerText(), /identify them by touch after dark/);
    assert.equal(await page.locator("aside code").last().textContent(), digest);
    assert.equal(await page.locator("a, script, [contenteditable], input:not([type=hidden])").count(), 0);
    assert.equal(await page.locator("button").count(), 1);
  }
  await page.goto(bookmark);
  assert.equal(await page.locator("h1").textContent(), expectedTitle);
  // Send the browser session with deliberately invalid requests. Both test
  // proxies listen only on IPv4 loopback. Keep the URL hostname for TLS.
  function probe(method, suffix, origin = new URL(url).origin) {
    const headers = { Origin: origin, Cookie: cookie.name + "=" + cookie.value };
    return new Promise((resolve, reject) => {
      const request = https.request(url + suffix, {
        method, headers, family: 4, agent: false, rejectUnauthorized: false,
      }, response => {
        response.resume();
        response.on("end", () => resolve(response.statusCode));
      });
      request.on("error", reject);
      request.end();
    });
  }
  assert.equal(await probe("GET", new URL(bookmark).search, "https://example.invalid"), 403);
  assert.equal(await probe("POST", "logout", "https://example.invalid"), 403);
  assert.equal(await probe("GET", "?path=other"), 404);
  assert.equal(await probe("POST", "save"), 404);
  await redirect(() => logout.click());
  assert.equal((await context.cookies(url)).length, 0);
  await gate();
  if (browse) {
    await page.goto(bookmark);
    await gate();
  }
  // The same bookmark must also stay private when the revoked cookie is replayed.
  await context.addCookies([cookie]);
  await page.goto(bookmark);
  await gate();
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
  // Browser error messages can include form values and cookie contents.
  console.error(error.name, error.stack.split("\n").find(line => line.includes("hosted_viewer.cjs:")));
  process.exitCode = 1;
});
