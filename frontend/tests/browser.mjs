import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { createRequire } from "node:module";
import { basename, join } from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.ANDAAZ_PLAYWRIGHT_MODULE ?? "playwright-core");
const [, , videoFile, screenshotDir] = process.argv;
assert.ok(videoFile, "Pass the path to a synthetic MP4");
const origin = "http://127.0.0.1:3108";
const browser = await chromium.launch({
  executablePath: process.env.ANDAAZ_BROWSER_EXE,
  args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
});
const owner = "owner".repeat(12);
const outsider = "outsider".repeat(12);
const errors = [];
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
  async function fixtureProxy(target) {
    if (process.argv.includes("--fixture-proxy")) await target.route("**/api/**", async route => {
      const url = new URL(route.request().url()); url.host = "127.0.0.1:8108";
      try { await route.fulfill({ response: await route.fetch({ url: url.href }) }); }
      catch (error) { if (!/Route is already handled|Target.*closed|Request context disposed/.test(String(error))) throw error; }
    });
  }
  await fixtureProxy(context);
  const page = await context.newPage();
  page.setDefaultTimeout(20000);
  page.on("pageerror", (error) => errors.push(error.message));

  async function screenshot(name, target = page) {
    if (!screenshotDir) return;
    await mkdir(screenshotDir, { recursive: true });
    await target.screenshot({ path: join(screenshotDir, name + ".png"), fullPage: true });
  }

  async function signIn(target, token) {
    await target.getByLabel("Family access key").fill(token);
    await target.getByRole("button", { name: "Sign in" }).click();
  }

  async function answer(target, text) {
    await target.getByLabel("Quantity in the cook’s own words").fill(text);
    await target.getByLabel("Reason for the answer").fill("Family cook confirmed");
    await target.getByRole("button", { name: "Submit expert answer" }).click();
  }

  await page.goto(origin);
  await signIn(page, "invalid-test-key");
  await page.getByRole("alert").waitFor();
  let releaseJobs;
  const jobsGate = new Promise((resolve) => { releaseJobs = resolve; });
  await page.route("**/api/jobs?limit=20", async (route) => {
    await jobsGate;
    if (process.argv.includes("--fixture-proxy")) {
      const url = new URL(route.request().url()); url.host = "127.0.0.1:8108";
      await route.fulfill({ response: await route.fetch({ url: url.href }) });
    } else await route.continue();
  }, { times: 1 });
  await signIn(page, owner);
  await page.getByText("Your published recipes will appear here.").waitFor();
  assert.equal(await page.getByText("Recent processing").count(), 0);

  await page.getByRole("link", { name: "Preserve a family recipe" }).click();
  await page.getByText("Checking processing jobs…").waitFor();
  releaseJobs();
  await page.getByText("No recent processing jobs.").waitFor().catch(async error => { await screenshot("studio-opening-failure"); throw error; });
  await page.getByRole("button", { name: "Record a video" }).click();
  await page.getByRole("button", { name: "Stop recording" }).waitFor();
  await page.waitForFunction(() => document.querySelector('video[aria-label="Live camera preview"]').readyState >= 2);
  const tracks = await page.locator('video[aria-label="Live camera preview"]').evaluateHandle((video) => video.srcObject.getTracks());
  await page.getByRole("button", { name: "Stop recording" }).click();
  await page.getByText(/family-recording\.(mp4|webm)/).waitFor();
  assert.equal(await tracks.evaluate((items) => items.every((track) => track.readyState === "ended")), true);

  await page.getByLabel("Choose a video").setInputFiles(videoFile);
  await page.getByText(basename(videoFile), { exact: true }).waitFor();
  const transfer = page.waitForResponse((response) =>
    response.url().includes(":8108/fixture/upload") && response.request().method() === "POST");
  await page.getByRole("button", { name: "Upload and start processing" }).click();
  assert.equal((await transfer).status(), 204);
  await page.getByRole("heading", { name: "Awaiting expert clarification" }).waitFor({ timeout: 60000 });
  await page.getByText("Stage history", { exact: true }).click();
  await page.getByText("Adaptive evidence retrieval", { exact: true }).waitFor();
  await page.getByText("CookGraph construction and TacitVerify validation", { exact: true }).waitFor();
  await page.getByText("Processing details", { exact: true }).click();
  await page.getByRole("heading", { name: "Extraction checkpoint" }).waitFor();
  await screenshot("studio-processing");

  await page.getByRole("link", { name: "Open extraction draft" }).click();
  await page.waitForURL("**/studio/recipes/*");
  await page.getByRole("heading", { name: "Expert clarification" }).waitFor();
  const draftUrl = page.url();
  await page.getByText("Expected answer · quantity").waitFor();
  await page.getByText(/This revision is blocked/).waitFor();
  assert.equal(await page.getByRole("button", { name: "Publish to family cookbook" }).count(), 0);
  await page.getByRole("button", { name: /Seek to .* in original video/ }).first().click();
  await screenshot("studio-clarification");
  await page.getByLabel("Answer type").selectOption("unknown");
  await page.getByLabel("Why is the answer unknown?").fill("I need to check with the cook.");
  await page.getByRole("button", { name: "Submit expert answer" }).click();
  await page.getByLabel("Reason for review").fill("Check the wording with the cook");
  await page.getByRole("button", { name: "Reject answer" }).click();
  await page.getByText("Answer rejected. The question has reopened.").waitFor();
  await page.getByLabel("Quantity in the cook’s own words").waitFor();

  const stale = await context.newPage();
  await stale.goto(draftUrl);
  await signIn(stale, owner);
  await stale.getByLabel("Quantity in the cook’s own words").waitFor();

  await answer(page, "one katori");
  await page.getByLabel("Reason for review").fill("Verified with the cook");
  await page.getByRole("button", { name: "Approve answer" }).click();
  await page.getByRole("button", { name: "Apply approved corrections and revalidate" }).click();
  await page.getByRole("heading", { name: "Revalidation · passed" }).waitFor({ timeout: 60000 });
  await answer(stale, "2 cups");
  await stale.getByRole("alert").filter({ hasText: "latest draft and clarification history" }).waitFor();
  await stale.getByRole("heading", { name: "Revalidation · passed" }).waitFor();
  await stale.close();

  await page.getByLabel("Recipe title").fill("Family onion recipe");
  assert.equal(await page.getByRole("button", { name: "Publish to family cookbook" }).isDisabled(), true);
  await page.getByRole("button", { name: "Approve revision" }).click();
  await page.getByRole("button", { name: "Publish to family cookbook" }).click();
  await page.waitForURL("**/recipes/*");
  await page.getByRole("heading", { level: 1, name: "Family onion recipe" }).waitFor();
  await page.getByRole("heading", { name: "Confirmed by an expert" }).waitFor();
  assert.ok(await page.getByText("one katori", { exact: true }).count() > 0);
  await page.getByRole("link", { name: "Start cooking" }).waitFor();
  assert.equal(await page.locator(".steps .evidence-list").count(), 0);
  assert.equal(await page.getByText("Unavailable", { exact: true }).count(), 0);
  await page.getByText("Recording sources", { exact: true }).click();
  await page.locator("details .evidence-list li").first().waitFor();
  await page.getByText("Recording sources", { exact: true }).click();
  const questionPanel = page.locator('section[aria-label="Ask about this recipe"]');
  const citationResponse = page.waitForResponse(r => r.url().endsWith("/ask") && r.request().method() === "POST");
  await questionPanel.getByLabel("Ask in English, Hindi, or Hinglish").fill("Show me where she stirred onion in the video");
  await questionPanel.getByRole("button", { name: "Ask", exact: true }).click();
  const answerBody = await (await citationResponse).json();
  const cited = answerBody.citations.find(c => c.evidence.start_seconds !== null &&
    !["human", "external"].includes(c.evidence.source_kind));
  assert.ok(cited);
  const originalPlayer = page.getByLabel("Original cooking video");
  await page.waitForFunction(() => document.querySelector('video[aria-label="Original cooking video"]')?.readyState >= 1);
  await originalPlayer.evaluate((v, seconds) => { v.currentTime = seconds > 1 ? 0 : 2; }, cited.evidence.start_seconds);
  await questionPanel.getByRole("button", { name: "Watch source" }).first().click();
  await page.waitForFunction(expected => {
    const v = document.querySelector('video[aria-label="Original cooking video"]');
    return !v.seeking && Math.abs(v.currentTime - expected) < 0.15;
  }, cited.evidence.start_seconds);
  await questionPanel.getByLabel("Ask in English, Hindi, or Hinglish").fill("How much onion?");
  await questionPanel.getByRole("button", { name: "Ask", exact: true }).click();
  const questionAnswer = questionPanel.locator('div[aria-live="polite"] p').first();
  await questionAnswer.waitFor();
  assert.ok((await questionAnswer.textContent())?.trim());
  await questionPanel.locator("ul.evidence-list li").first().waitFor();
  const recipeUrl = page.url();
  const video = page.getByLabel("Original cooking video");
  await page.waitForFunction(() => document.querySelector('video[aria-label="Original cooking video"]')?.readyState >= 1);
  const original = await video.getAttribute("src");
  const step = page.getByRole("button", { name: /Watch step/ }).first();
  await step.click();
  await page.waitForFunction(() => document.querySelector('video[aria-label="Original cooking video"]').currentTime > 0);
  const time = await video.evaluate((element) => element.currentTime);
  assert.equal(await video.evaluate((element) => element.muted), false);

  const signature = new URL(original).pathname.split("/").pop();
  assert.equal((await fetch("http://127.0.0.1:8108/fixture/expire/" + signature, { method: "POST" })).status, 204);
  // Force a fresh request for the same signature instead of replaying buffered bytes.
  await video.evaluate((element) => {
    const url = new URL(element.src);
    url.searchParams.set("cache-bypass", "1");
    element.src = url.href;
    element.load();
  });
  await page.waitForFunction((src) => {
    const element = document.querySelector('video[aria-label="Original cooking video"]');
    return element?.src && new URL(element.src).pathname !== new URL(src).pathname && element.readyState >= 1;
  }, original);
  assert.ok(Math.abs(await video.evaluate((element) => element.currentTime) - time) < 0.15);
  await video.evaluate((element) => element.play());
  await page.waitForFunction((start) => document.querySelector('video[aria-label="Original cooking video"]').currentTime > start + 0.2, time);
  await video.evaluate((element) => element.pause());
  await screenshot("recipe-overview");

  await page.getByRole("link", { name: "Cookbook", exact: true }).click();
  await page.getByRole("link", { name: "Family onion recipe" }).waitFor();
  await screenshot("family-cookbook");

  const phone = await context.newPage();
  await phone.setViewportSize({ width: 390, height: 844 });
  await phone.route("**/api/media/download-url", route => route.fulfill({
    status: 503, json: { detail: "Private storage is unavailable." },
  }));
  await phone.goto(recipeUrl);
  await signIn(phone, owner);
  await phone.getByRole("heading", { name: "Cooking instructions" }).waitFor();
  assert.equal(await phone.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await phone.getByRole("button", {name: /Switch recipe controls/}).click();
  await phone.getByRole("heading", {name: "बनाने की विधि"}).waitFor();
  await phone.getByRole("button", {name: /Switch recipe controls/}).click();
  await phone.getByLabel("Open a local copy of the recording").setInputFiles(videoFile);
  await phone.getByText("Local video · unverified").waitFor();
  await phone.waitForFunction(() => document.querySelector("video")?.readyState >= 1);
  assert.ok((await phone.locator("video").getAttribute("src")).startsWith("blob:"));
  await phone.getByRole("button", {name: /Watch step/}).first().click();
  await phone.waitForFunction(() => document.querySelector("video").currentTime > 0);
  await phone.evaluate(() => window.scrollTo(0,0));
  await screenshot("recipe-overview-mobile", phone);
  // Simulate the published Hindi steps without touching stored recipes or calling a model.
  let batches = 0;
  const suggestionState = {
    status: "failed", provider: "bedrock", model_id: "default", batch: null,
    failure: "Bedrock denied this request.", gemini_retry_model: "fixture",
    missing: [
      { name: "मावा", action_id: "demo2", aliases: ["mawa", "khoya"] },
      { name: "गाजर", action_id: "demo1", aliases: ["carrot"] },
    ],
  };
  await phone.route("**/quantity-suggestions", async route => {
    assert.equal(route.request().postDataJSON().consent, true);
    assert.equal(route.request().postDataJSON().provider, "gemini");
    assert.equal(route.request().postDataJSON().model_id, "fixture");
    Object.assign(suggestionState, {provider: "gemini", model_id: "fixture", failure: null, gemini_retry_model: null});
    batches++;
    suggestionState.status = "ready";
    suggestionState.batch = { servings: 4, estimates: [
      {index: 0, unit: "g", amount: 95}, {index: 1, unit: "kg", amount: 1},
    ] };
    await route.fulfill({json: suggestionState});
  });
  await phone.route("**/instructions?include_reader=true", async route => {
    const target = new URL(route.request().url());
    if (process.argv.includes("--fixture-proxy")) target.host = "127.0.0.1:8108";
    const response = await route.fetch({ url: target.href });
    const body = await response.json();
    body.reader.recipe.title = "Family dessert";
    body.reader.suggestions = suggestionState;
    const texts = ["घी डालें", "गाजर भूनें", "मावा को क्रम्बल करके पैन में डालें", "एक कप दूध डालें", "मावा मिलाएँगे।"];
    body.actions = texts.map((source_text, index) => ({
      ...body.actions[0], claim: { ...body.actions[0].claim, id: "demo" + index, source_text, evidence: [] },
    }));
    body.step_ingredients = suggestionState.missing.map(({name, action_id}) => ({name, action_id, wording: null}));
    body.reader.nodes = [];
    body.reader.edges = [];
    await route.fulfill({ response, json: body });
  });
  await phone.route("**/ask", route => route.fulfill({ json: {
    status: "insufficient_evidence", language: "hinglish", answer: "Recording mein maatra nahin mili.",
    citations: [], session_event_ids: [], related_claim_ids: [],
  }}));
  await phone.reload();
  await signIn(phone, owner);
  await phone.getByText("Bedrock denied this request.").waitFor();
  await phone.getByLabel("Retry with").selectOption("gemini");
  assert.equal(batches, 0);
  const generate = phone.getByRole("button", { name: /Suggest missing amounts|Retry estimates/ });
  await generate.waitFor();
  assert.equal(await generate.isDisabled(), true);
  await phone.getByLabel(/I authorize Google Gemini/).check();
  await generate.click();
  const suggested = phone.locator("#step-demo2 .amount-tip");
  await suggested.getByText(/AI suggestion/).waitFor();
  assert.match(await suggested.locator("mark").innerText(), /95 g · मावा/);
  assert.equal(await phone.locator(".steps .amount-tip").count(), 2);
  assert.equal(await phone.locator("#step-demo4 .amount-tip").count(), 0);
  assert.equal(await phone.locator(".ingredient-list .amount-tip").count(), 2);
  await phone.getByRole("button", { name: "Cook’s words" }).click();
  assert.equal(await phone.locator(".steps .amount-tip").count(), 0);
  await phone.getByRole("button", { name: "Show short steps" }).click();
  await phone.getByLabel("Ask in English, Hindi, or Hinglish").fill("kitna mawa dale?");
  await phone.getByRole("button", { name: "Ask", exact: true }).click();
  await phone.locator("#ask .amount-tip").getByText(/95 g · मावा/).waitFor();
  assert.equal(await phone.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await suggested.screenshot({path: screenshotDir ? join(screenshotDir, "mawa-tip.png") : undefined});
  await phone.reload();
  await signIn(phone, owner);
  await suggested.waitFor();
  assert.equal(await generate.count(), 0);
  assert.equal(batches, 1);
  await phone.close();

  const stranger = await browser.newPage();
  await fixtureProxy(stranger);
  await stranger.goto(recipeUrl);
  await signIn(stranger, outsider);
  await stranger.getByRole("alert").filter({ hasText: "private resource was not found" }).waitFor();
  assert.equal(await stranger.getByRole("heading", { name: "Family onion recipe" }).count(), 0);
  assert.deepEqual(errors, []);
  console.log("Passed browser journey: access gating, recording, direct multipart upload, processing, rejection and approval, stale revision refresh, revalidation, publication, timestamp seeking, expired video recovery, and mobile layout.");
} finally {
  await browser.close();
}
