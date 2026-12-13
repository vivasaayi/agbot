const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = process.env.ATLAS_URL;
const token = process.env.ATLAS_SESSION;
assert.equal(new URL(base).hostname, "127.0.0.1");
const pcd = `VERSION 0.7
FIELDS x y z
SIZE 4 4 4
TYPE F F F
COUNT 1 1 1
WIDTH 2
HEIGHT 1
VIEWPOINT 0 0 0 1 0 0 0
POINTS 2
DATA ascii
0.000 0.000 0.000
1.000 1.000 0.000`;
(async () => {
  const browser = await chromium.launch({
    args: ["--enable-unsafe-swiftshader"],
  });
  try {
    const response = await fetch(base + "/api/portal/fields/plot/zones", {
      method: "POST",
      headers: {
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        name: "Central",
        ring: [
          [0.00005, 0.00002],
          [0.00025, 0.00002],
          [0.00025, 0.00008],
          [0.00005, 0.00008],
          [0.00005, 0.00002],
        ],
      }),
    });
    assert.ok(response.ok, await response.text());
    for (const width of [1280, 390]) {
      const page = await browser.newPage({ viewport: { width, height: 850 } });
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message));
      page.on("console", (m) => {
        if (m.type() === "error") console.error(m.text().slice(0, 200));
      });
      await page.addInitScript(
        (t) => localStorage.setItem("agbot_portal_token", t),
        token,
      );
      page.setDefaultTimeout(10000);
      const click = (name) =>
        page.getByRole("button", { name, exact: true }).click();
      await page.goto(base + "/workspace/atlas/?field=plot");
      await page.locator(".row").first().waitFor();
      await page.locator('.map[aria-busy="false"]').waitFor();
      assert.equal(
        await page.getByLabel("Acquisition", { exact: true }).inputValue(),
        "5",
      );
      await page.getByLabel("Time per acquisition").selectOption("600");
      await click("Play dates");
      await page.waitForFunction(
        () =>
          document.querySelector('[aria-label="Acquisition"]').value === "1",
      );
      await click("Pause");
      await click("Set reference");
      await click("Next date");
      await click("Swipe maps");
      await page.locator('.swipe-map .map[aria-busy="false"]').waitFor();
      const map = page.locator(".stage");
      const before = await map.screenshot();
      await page.getByLabel(/Active zones/).check();
      await page.waitForFunction(() =>
        performance
          .getEntriesByType("resource")
          .some((e) => e.name.includes("zoneOverlay")),
      );
      await page.waitForFunction(
        () => document.querySelectorAll(".maplibregl-canvas").length === 2,
      );
      let visible = false;
      for (let i = 0; i < 15; i++) {
        if (!before.equals(await map.screenshot())) {
          visible = true;
          break;
        }
      }
      assert.ok(visible, "Overlay did not change the map");
      await page.getByLabel("Field outline").uncheck();
      await click("Play dates");
      await page
        .getByRole("button", { name: "Play dates", exact: true })
        .waitFor();
      assert.equal(
        await page.getByLabel("Acquisition", { exact: true }).inputValue(),
        "5",
      );
      await click("Clear reference");
      await page.locator(".maplibregl-canvas").click();
      await page.locator(".details svg circle").first().waitFor();
      await page
        .getByText(/Sampling support.*3 observed days/)
        .first()
        .waitFor();
      await click("Inspect LiDAR");
      await page.getByLabel("Local PCD scan").setInputFiles({
        name: "point_cloud.pcd",
        mimeType: "text/plain",
        buffer: Buffer.from(pcd),
      });
      await page.getByText(/Planar scan/).waitFor();
      assert.equal(await page.locator(".scan canvas").count(), 1);
      await click("Close");
      await page.locator(".scan canvas").waitFor({ state: "detached" });
      assert.equal(
        await page.evaluate(
          () => document.documentElement.scrollWidth <= innerWidth,
        ),
        true,
      );
      assert.deepEqual(
        await page.locator("[role=alert]").allTextContents(),
        [],
      );
      assert.deepEqual(errors, []);
      await page.close();
      console.log(
        width,
        "Atlas playback, comparison, overlays, point sampling, local LiDAR and layout passed",
      );
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
