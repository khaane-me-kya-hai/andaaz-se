import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.ANDAAZ_PLAYWRIGHT_MODULE ?? "playwright-core");
const [, , video, screenshots] = process.argv;
assert.ok(video, "Pass the path to a synthetic MP4");
const origin = "http://127.0.0.1:3108";
const browser = await chromium.launch({ executablePath: process.env.ANDAAZ_BROWSER_EXE });
const errors = [];
const source = "Mum's katori";
const expression = "2 of Mum's katoris";

try {
  async function open(identity) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    page.setDefaultTimeout(20000);
    page.on("pageerror", (error) => errors.push(error.message));
    await page.goto(origin);
    await page.getByLabel("Family access key").fill(identity.repeat(12));
    await page.getByRole("button", { name: "Sign in" }).click();
    await page.getByRole("link", { name: "My utensils" }).waitFor();
    return page;
  }

  async function snapshot(page, name) {
    if (!screenshots) return;
    await mkdir(screenshots, { recursive: true });
    await page.screenshot({ path: join(screenshots, name + ".png"), fullPage: true });
  }

  async function calibrate(page, name, capacity, aliases = "") {
    await page.getByRole("link", { name: "My utensils" }).click();
    await page.getByRole("heading", { level: 1, name: "My utensils" }).waitFor();
    await page.getByText("You have no saved utensils.").waitFor();
    await page.getByLabel("Utensil name").fill(name);
    await page.getByLabel("Aliases, separated by commas").fill(aliases);
    await page.getByLabel("Capacity", { exact: true }).fill(capacity);
    await page.getByLabel("How did you establish the capacity?").fill("Measured with a marked jug");
    await page.getByLabel("I confirm this capacity for this utensil").check();
    await page.getByRole("button", { name: "Save utensil" }).click();
    await page.getByRole("heading", { name, exact: true }).waitFor();
  }

  const owner = await open("owner");
  await calibrate(owner, source, "180", "Mum's katoris, source katori");
  await snapshot(owner, "translator-utensil-calibration");
  await owner.getByRole("link", { name: "Recipe Studio" }).click();
  await owner.getByLabel("Choose a video").setInputFiles(video);
  await owner.getByRole("button", { name: "Upload and start processing" }).click();
  await owner.getByRole("link", { name: "Open extraction draft" }).waitFor({ timeout: 60000 });
  await owner.getByRole("link", { name: "Open extraction draft" }).click();
  await owner.waitForURL("**/studio/recipes/*");

  for (const [claim, text] of [["some", expression], ["some onion", "thoda sa"]]) {
    const current = owner.locator("article").filter({
      has: owner.locator("p").filter({ hasText: new RegExp("^Claim under review · " + claim + "$") }),
    });
    await current.getByLabel("Quantity in the cook’s own words").fill(text);
    await current.getByLabel("Reason for the answer").fill("The family cook confirmed the wording");
    await current.getByRole("button", { name: "Submit expert answer" }).click();
    await current.getByLabel("Reason for review").fill("Reviewed with the cook");
    await current.getByRole("button", { name: "Approve answer" }).click();
    await current.getByText("Approved by owner").waitFor();
  }
  await owner.getByRole("button", { name: "Apply approved corrections and revalidate" }).click();
  await owner.getByRole("heading", { name: "Revalidation · passed" }).waitFor();
  await owner.getByText("Source utensil calibrations", { exact: true }).click();
  await owner.getByLabel("Source utensil for “" + expression + "”").selectOption({ label: source + " · 180 ml (Mum's katoris, source katori)" });
  await owner.getByLabel("Recipe title").fill("Family onions");
  await owner.getByRole("button", { name: "Approve revision" }).click();
  await owner.getByRole("button", { name: "Publish to family cookbook" }).click();
  await owner.waitForURL(origin + "/recipes/*");
  await owner.getByRole("heading", { level: 1, name: "Family onions" }).waitFor();

  // Change and delete the owner's mapping after publication.
  await owner.getByRole("link", { name: "My utensils" }).click();
  await owner.getByRole("button", { name: "Edit " + source }).click();
  await owner.getByLabel("Capacity", { exact: true }).fill("200");
  await owner.getByRole("button", { name: "Save changes" }).click();
  await owner.getByText("Calibration updated.").waitFor();
  await owner.getByRole("button", { name: "Delete " + source }).click();
  await owner.getByText("Utensil deleted.").waitFor();

  const family = await open("expert");
  await calibrate(family, "My cups", "240");
  await family.getByRole("link", { name: "Cookbook", exact: true }).click();
  await family.getByRole("link", { name: "Family onions" }).click();
  await family.getByRole("heading", { level: 1, name: "Family onions" }).waitFor();
  await family.getByRole("button", { name: "Original measurements" }).waitFor();

  let release;
  const wait = new Promise((resolve) => { release = resolve; });
  await family.route("**/api/recipes/*/adapt-measurements", async (route) => {
    await wait;
    await route.fulfill({ status: 503, json: { detail: "Adaptation is temporarily unavailable." } });
  }, { times: 1 });
  await family.getByRole("button", { name: "Adapted measurements" }).click();
  await family.getByText("Loading adapted measurements…").waitFor();
  release();
  await family.getByRole("alert").filter({ hasText: "Adaptation is temporarily unavailable." }).waitFor();
  await family.getByRole("button", { name: "Retry adaptation" }).click();
  await family.getByText("360 ml", { exact: false }).first().waitFor();

  await family.getByLabel("Adapt to").selectOption({ label: "My cups · 240 ml" });
  await family.getByText("1.5 of My cups (360 ml)", { exact: false }).waitFor();
  await family.getByText("Use the original wording and cooking cues.", { exact: false }).waitFor();
  await family.getByText("Conversion basis", { exact: true }).click();
  await family.getByText("Source · Mum's katori = 180 ml", { exact: true }).waitFor();
  await family.getByText("Your utensil · My cups = 240 ml", { exact: true }).waitFor();
  await family.getByRole("button", { name: /Seek to .* in original video/ }).first().click();
  await family.waitForFunction(() => {
    const replay = document.querySelector('video[aria-label="Original cooking video"]');
    return replay?.currentTime > 0 && !replay.seeking && replay.readyState >= 2;
  });
  await family.evaluate(() => window.scrollTo(0, 0));
  await snapshot(family, "translator-recipe-overview");

  await family.setViewportSize({ width: 390, height: 844 });
  assert.equal(await family.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await snapshot(family, "translator-mobile");
  await family.getByRole("button", { name: "Original measurements" }).click();
  assert.equal(await family.getByText("1.5 of My cups (360 ml)", { exact: false }).count(), 0);
  assert.deepEqual(errors, []);
  console.log("Passed browser Translator journey: calibration CRUD, two authorized cooks, reviewed quantities, private publication, pinned source provenance, unresolved wording, adaptation loading and errors, video evidence, and mobile layout.");
} finally {
  await browser.close();
}
