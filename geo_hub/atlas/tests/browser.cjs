const assert = require("node:assert/strict");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const base = process.env.ATLAS_URL;
const token = process.env.ATLAS_SESSION;
assert.equal(new URL(base).hostname, "127.0.0.1");
const atlas = base + "/workspace/atlas/?field=plot";
const unselected = "Select a point inside the field to inspect its history.";

async function verifyPin(page, click) {
  // Only the third raster cell has these values. Swapping lat/lon would
  // put the pin outside this narrow field, and centering would sample cell 2.
  await page.goto(atlas + "#point=0.000050%2C0.000250");
  await page.getByText("0.00005, 0.00025", { exact: true }).waitFor();
  await page.locator(".details svg circle").first().waitFor();
  const readings = page.locator(".row .observed b");
  const expected = ["0.333", "0.333", "0.333", "0.338", "0.338", "0.338"];
  assert.deepEqual((await readings.allTextContents()).sort(), expected);
  await page.getByText("Comparison evidence", { exact: true }).click();
  await page.getByText(/2025-09-01 · 0 days · Insufficient data/).waitFor();
  await page
    .getByText("Weather and soil correlations", { exact: true })
    .click();
  await page.getByText(/Soil moisture .*2 days/).waitFor();
  await page.getByText(/Forecast air temperature .*2 days/).waitFor();
  await click("Fused trend");
  await page.getByText("Fused NDVI · 3 days").waitFor();
  await page.getByText("Daily values", { exact: true }).click();
  assert.deepEqual(await page.locator(".daily button b").allTextContents(), [
    "0.338",
    "0.338",
    "0.338",
  ]);
  assert.deepEqual((await readings.allTextContents()).sort(), expected);
  await click("Raw trend");
  await click("Clear");
  await page.getByText(unselected).waitFor();
  assert.equal(page.url(), atlas, "Clearing should discard only the pin");
  await page
    .locator(".details svg circle")
    .first()
    .waitFor({ state: "detached" });
}

async function verifyRejectedPin(page, outside) {
  const fragment = outside ? "0.001,0.001" : ",0.00015";
  await page.goto(atlas + "#point=" + fragment);
  const prompt = page.getByText(unselected);
  const clear = page.getByRole("button", { name: "Clear", exact: true });
  if (outside) {
    const alert = page.locator(".details [role=alert]");
    assert.match(await alert.innerText(), /inside the field/i);
    await clear.click();
  }
  await prompt.waitFor();
  // Clear starts a fresh catalog request after a rejected point. Before
  // any product arrives the canvas is idle but has no interactive polygon.
  await page.locator(".row").first().waitFor();
  await page.locator('.map[aria-busy="false"]').waitFor();
  assert.equal(await page.locator(".details svg circle").count(), 0);
  await page.locator(".maplibregl-canvas").click();
  await page.locator(".details svg circle").first().waitFor();
  const url = new URL(page.url());
  assert.equal(url.search, "?field=plot");
  assert.ok(new URLSearchParams(url.hash.slice(1)).has("point"));
  assert.deepEqual(
    (await page.locator(".row .observed b").allTextContents()).sort(),
    ["0.400", "0.400", "0.400", "0.405", "0.405", "0.405"],
  );
}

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
    for (const id of ["scout", "plot"]) {
      const response = await fetch(
        base + "/api/portal/fields/" + id + "/zones",
        {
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
        },
      );
      assert.ok(response.ok, await response.text());
    }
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
      await page.goto(
        base + "/workspace/atlas/?field=scout#point=0.00005,0.00015",
      );
      await page
        .getByText("Weather and soil correlations", { exact: true })
        .click();
      await page.getByText(/Soil moisture .*5 days .*r = 1.00/).waitFor();
      await click("Compare zone health");
      await page.getByText(/Scout first/).waitFor();
      await click("Inspect Central");
      await page.getByText("Zone inspector", { exact: true }).waitFor();
      await verifyPin(page, click);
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
      const metadata = {
        version: 1,
        frame: "local-enu-yaw",
        field_id: "plot",
        acquired_at: "2026-09-01T10:00:00Z",
        origin: [0.00015, 0.00005],
        ellipsoid_height_m: 120,
        yaw_deg: 0,
        pcd_sha256: require("node:crypto")
          .createHash("sha256")
          .update(pcd)
          .digest("hex"),
      };
      await page.getByLabel("Scan georeference JSON").setInputFiles({
        name: "geo.json",
        mimeType: "application/json",
        buffer: Buffer.from(JSON.stringify(metadata)),
      });
      await page.getByText(/120.00 m above the WGS84 ellipsoid/).waitFor();
      await page.getByText(/Drone NDVI at pin · 0.400/).waitFor();
      await click("Locate scan origin");
      await page.getByText("0.00005, 0.00015", { exact: true }).waitFor();
      await click("Compare zone health");
      await click("Inspect Central");
      await page.getByText("Zone inspector", { exact: true }).waitFor();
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
      // Force a fresh load instead of navigating within the current document.
      await page.goto(base + "/health");
      await verifyRejectedPin(page, width === 390);
      assert.deepEqual(errors, []);
      await page.close();
      console.log(
        width,
        "Atlas pin handoff, recovery, fusion, playback, comparison, overlays, sampling, local LiDAR and layout passed",
      );
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
