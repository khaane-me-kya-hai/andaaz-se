import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { createRequire } from "node:module";
import { join } from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.ANDAAZ_PLAYWRIGHT_MODULE ?? "playwright-core");
const [, , video, screenshots] = process.argv;
assert.ok(video, "Pass the path to a synthetic MP4");
const origin = "http://127.0.0.1:3108";
const browser = await chromium.launch({ executablePath: process.env.ANDAAZ_BROWSER_EXE,
  args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"] });
const errors = [];
const source = "Mum's katori";
const expression = "2 of Mum's katoris";

try {
  async function open(identity) {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    page.setDefaultTimeout(20000);
    // Local-only fallback when setting the test server's origin is unavailable.
    // CI continues exercising the real Next API proxy unless explicitly opted in.
    if (process.argv.includes("--fixture-proxy")) await page.route("**/api/**", async route => {
      const target = new URL(route.request().url());
      target.host = "127.0.0.1:8108";
      try { await route.fulfill({ response: await route.fetch({ url: target.href }) }); }
      catch (error) { if (!/Route is already handled|Target.*closed|Request context disposed/.test(String(error))) throw error; }
    });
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
    await page.getByRole("button", { name: "Add a utensil" }).click();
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

  await owner.getByText("Recipe Relay", { exact: true }).click();
  await owner.getByRole("button", { name: "Allow suggestions from invited reviewers" }).click();
  await owner.getByRole("button", { name: "Close suggestions" }).waitFor();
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
  await family.getByRole("link", { name: "Start cooking" }).click();
  await family.getByLabel("Cook with").selectOption({ label: "My cups · 240 ml" });
  const initialReads = [];
  const watchStart = request => {
    if (request.method() === "GET" && /\/api\/cooking-sessions\/[^/?]+$/.test(request.url())) initialReads.push(request.url());
  };
  family.on("request", watchStart);
  const createdSession = family.waitForResponse(response => response.url().endsWith("/cooking-sessions") && response.request().method() === "POST");
  await family.getByRole("button", { name: "Start cooking session" }).click();
  const initialSession = await (await createdSession).json();
  assert.deepEqual(initialSession.actions.map(item => item.id), ["stir", "action-2"]);
  const firstClipEnd = initialSession.actions[0].reference.playback_end_seconds;
  await family.waitForURL(/\/cooksync\/[^/]+$/);
  const sessionUrl = family.url();
  await family.getByRole("heading", { name: "Cooking", exact: true }).waitFor();
  family.off("request", watchStart);
  assert.equal(initialReads.length, 0, "Starting CookSync should render the POST response without a second session read");
  await family.getByText("Ingredients and quantities", { exact: true }).click();
  await family.getByLabel("Scale confirmed quantities").selectOption("0.5");
  await family.getByText("Adapted · 0.75 of My cups", { exact: true }).waitFor();
  await family.getByText("Original · 2 of Mum's katoris", { exact: true }).waitFor();
  await family.getByLabel("Scale confirmed quantities").selectOption("2");
  await family.getByText("Confirmed quantities · 2×", { exact: true }).waitFor();
  await family.getByText("Adapted · 3 of My cups", { exact: true }).waitFor();
  await family.getByText("Original · 2 of Mum's katoris", { exact: true }).waitFor();
  await family.getByLabel("Scale confirmed quantities").selectOption("1");
  await family.getByText("Adapted · 1.5 of My cups", { exact: true }).waitFor();
  await family.getByRole("button", { name: "Preview step reference" }).first().click();
  await family.waitForFunction(() => {
    const reference = document.querySelector('video[aria-label="Original cooking video"]');
    return reference && reference.currentTime >= 0 && reference.paused && !reference.muted;
  });
  await family.evaluate(() => {
    const original = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    window.__denyCamera = true;
    navigator.mediaDevices.getUserMedia = async (constraints) => {
      if (constraints.audio !== false) throw new Error("CookSync must not request microphone access");
      if (window.__denyCamera) throw new DOMException("Permission denied by synthetic browser test", "NotAllowedError");
      const stream = await original(constraints);
      window.__cameraTrack = stream.getVideoTracks()[0];
      return stream;
    };
  });
  const guidance = family.getByRole("region", { name: "Your kitchen" });
  await family.getByRole("button", { name: "Camera", exact: true }).click();
  assert.equal(await guidance.getByRole("button", { name: "Start camera preview" }).isEnabled(), true);
  await family.getByRole("button", { name: "Start camera preview" }).click();
  await family.getByText("Camera access is unavailable or was denied.", { exact: false }).waitFor();
  await family.evaluate(() => { window.__denyCamera = false; });
  await family.getByRole("button", { name: "Start camera preview" }).click();
  await family.getByRole("button", { name: "Check Progress" }).waitFor();
  await family.waitForFunction(() => document.querySelector('#camera-guidance video')?.videoWidth > 0);
  let checks = 0;
  let lastCameraRequestAt = 0;
  family.on("request", request => { if (request.url().includes("camera-observations")) { checks++; lastCameraRequestAt = Date.now(); } });
  assert.equal(await guidance.getByRole("button", { name: "Check Progress", exact: true }).isDisabled(), true);
  await family.waitForTimeout(1200);
  assert.equal(checks, 0, "Local preview must not transmit frames");
  await guidance.getByLabel(/I consent to selected camera images/).check();
  await family.getByRole("button", { name: "Pause observation" }).click();
  assert.equal(await guidance.getByRole("button", { name: "Check Progress", exact: true }).isDisabled(), true);
  await family.getByRole("button", { name: "Resume observation" }).click();
  await family.getByLabel("Original cooking video").evaluate(video => { video.pause(); video.currentTime = 0.8; window.__referenceBeforeCamera = video; });
  await family.evaluate(() => {
    window.__tips = [];
    Object.defineProperty(window, "speechSynthesis", { configurable: true, value: {
      cancel() {}, getVoices() { return []; }, speak(line) { window.__tips.push(line.text); }
    } });
    Object.defineProperty(window, "SpeechSynthesisUtterance", { configurable: true, value: class {
      constructor(text) { this.text = text; }
    } });
  });
  await guidance.getByLabel(/Speak the current step/).check();
  await family.waitForFunction(() => window.__tips.length === 1);
  const manualCheck = guidance.getByRole("button", { name: "Check Progress", exact: true });
  await manualCheck.click();
  await guidance.getByRole("status").filter({ hasText: /Capturing in/ }).waitFor();
  assert.equal(await manualCheck.isDisabled(), true);
  await guidance.getByRole("button", { name: "Cancel check" }).click();
  await family.waitForTimeout(9200);
  assert.equal(checks, 0, "Cancelled countdown must not send a frame");
  const requestedAt = Date.now();
  await manualCheck.click();
  await guidance.getByRole("status").filter({ hasText: /Capturing in/ }).waitFor();
  await family.waitForTimeout(1000);
  assert.equal(checks, 0, "Manual countdown must not transmit immediately");
  await family.getByRole("alert").filter({ hasText: /temporarily unavailable/ }).waitFor();
  assert.ok(lastCameraRequestAt - requestedAt >= 9000, "Manual capture must wait at least nine seconds");
  await guidance.getByText(/3 camera checks remaining/).waitFor();
  await guidance.getByRole("button", { name: "Check Progress", exact: true }).click();
  const feedback = family.getByRole("article", { name: "Camera feedback" });
  await feedback.waitFor();
  await feedback.getByText("Pale onion pieces are visible in the pan.", { exact: true }).first().waitFor();
  await guidance.getByText(/2 camera checks remaining/).waitFor();
  assert.equal(checks, 2, "Exactly two explicit checks including failed inference");
  await family.waitForFunction(() => window.__tips.length === 2);
  await feedback.getByRole("button", { name: "Read tip aloud" }).click();
  assert.equal(await family.evaluate(() => window.__tips.length), 3);
  await guidance.getByLabel(/Speak the current step/).uncheck();
  assert.equal(await family.getByLabel("Original cooking video").evaluate(video => video === window.__referenceBeforeCamera && Math.abs(video.currentTime - 0.8) < 0.1 && !video.muted), true,
    "Camera observations must preserve the original player, position and voice");
  assert.equal(await guidance.getByLabel(/Optional automatic checks/).isChecked(), false);
  await feedback.getByRole("button", { name: "View Original Step" }).click();
  await family.waitForFunction(() => window.__cameraTrack?.readyState === "live");
  await family.getByRole("button", { name: "Camera", exact: true }).click();
  await family.waitForFunction(() => window.__cameraTrack?.readyState === "live");
  await snapshot(family, "cooksync-camera-mobile");
  await family.setViewportSize({ width: 768, height: 1024 });
  assert.equal(await family.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await snapshot(family, "cooksync-tablet");
  await family.setViewportSize({ width: 1440, height: 900 });
  assert.equal(await family.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await snapshot(family, "cooksync-camera-desktop");
  await family.setViewportSize({ width: 390, height: 844 });
  assert.ok(await family.getByRole("button", { name: "Start this step" }).count() > 0);
  assert.equal(await family.getByRole("button", { name: "Confirm & Continue" }).count(), 0);
  await family.getByRole("button", { name: "Stop camera" }).click();
  await family.waitForFunction(() => window.__cameraTrack?.readyState === "ended");
  await family.getByText("Adapted · 1.5 of My cups", { exact: true }).waitFor();
  assert.equal(await family.getByRole("button", { name: "Finish session" }).isDisabled(), true);
  await family.getByRole("button", { name: "Start this step" }).click();
  await family.getByText(/Previous camera feedback belongs to earlier progress/).waitFor();
  await family.getByText("Ingredients and quantities", { exact: true }).click();
  await family.getByText("Timer", { exact: true }).click();
  await family.getByLabel("Timer minutes").fill("2");
  await family.getByRole("button", { name: "Start timer" }).click();
  await family.getByRole("timer").waitFor();
  await family.getByRole("button", { name: "Clear timer" }).click();
  await family.getByLabel("Original cooking video").evaluate((video) => {
    video.addEventListener("playing", () => { video.dataset.referencePlayed = "true"; }, { once: true });
  });
  await family.getByRole("button", { name: "Original", exact: true }).click();
  await family.getByRole("button", { name: "Replay current step" }).click();
  await family.waitForFunction(() => {
    const clip = document.querySelector('video[aria-label="Original cooking video"]');
    return clip && clip.currentTime > 0 && clip.muted === false && clip.dataset.referencePlayed === "true";
  });
  await family.getByLabel("Follow steps with original audio").check();
  await family.waitForFunction(end => {
    const clip = document.querySelector('video[aria-label="Original cooking video"]');
    return clip && clip.paused && clip.currentTime >= end - 0.1 && clip.currentTime < end + 0.5;
  }, firstClipEnd);
  assert.equal(await family.getByRole("button", { name: "Confirm & Continue" }).isEnabled(), true,
    "Reference playback never completes the cooking step");
  const question = family.getByRole("region", { name: "Ask about this recipe" });
  await question.getByRole("button", { name: "What should I do next?", exact: true }).click();
  const answerResponse = family.waitForResponse(response => response.url().endsWith("/ask") && response.request().method() === "POST");
  await question.getByRole("button", { name: "Ask", exact: true }).click();
  const answer = await answerResponse;
  assert.equal(answer.status(), 200);
  assert.equal(answer.request().postDataJSON().session_id, sessionUrl.split("/").pop());
  await question.locator('div[aria-live="polite"]').waitFor();
  await question.getByLabel("Ask in English, Hindi, or Hinglish").fill("Show me where she stirred onion in the video");
  await question.getByRole("button", { name: "Ask", exact: true }).click();
  await question.getByRole("button", { name: "Watch source" }).first().click();
  await family.waitForFunction(() => document.querySelector('video[aria-label="Original cooking video"]')?.currentTime > 0);
  await family.getByRole("button", { name: "Pause cooking" }).click();
  await family.getByRole("heading", { name: "Paused", exact: true }).waitFor();
  await family.waitForFunction(() => document.querySelector('video[aria-label="Original cooking video"]')?.paused);
  await family.reload();
  await family.getByLabel("Family access key").fill("expert".repeat(12));
  await family.getByRole("button", { name: "Sign in" }).click();
  await family.getByRole("heading", { name: "Paused", exact: true }).waitFor();
  assert.equal(await family.getByRole("button", { name: "Confirm & Continue" }).isDisabled(), true);
  await family.getByRole("button", { name: "Resume cooking" }).click();
  await family.getByRole("heading", { name: "Cooking", exact: true }).waitFor();
  assert.equal(await family.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await snapshot(family, "cooksync-mobile");
  await family.setViewportSize({ width: 1440, height: 1000 });
  await family.evaluate(() => window.scrollTo(0, 0));
  await snapshot(family, "cooksync-active");
  await family.getByLabel("Follow steps with original audio").check();
  await family.getByRole("button", { name: "Confirm & Continue" }).click();
  await family.getByRole("region", { name: "Current cooking step" }).getByText("Then lower heat", { exact: true }).waitFor();
  await family.waitForFunction(start => {
    const clip = document.querySelector('video[aria-label="Original cooking video"]');
    return clip && clip.currentTime >= start && !clip.muted;
  }, initialSession.actions[1].reference.playback_start_seconds);
  assert.equal(await family.getByRole("button", { name: "Start this step" }).isEnabled(), true, "Following video never starts the next action");
  await snapshot(family, "cooksync-next-step-desktop");
  await family.getByText("Cooking history", { exact: true }).click();
  const completed = family.locator("article").filter({ hasText: "Completed · Stir some onion" });
  await completed.getByText("Correct progress").click();
  await completed.getByLabel("Reason for correction").fill("Still stirring");
  await completed.getByRole("button", { name: "Retract observation" }).click();
  await family.getByText("Removed from current progress · Retracted by a correction.").waitFor();
  await family.getByRole("button", { name: "Confirm & Continue" }).click();
  await family.getByRole("button", { name: "Start this step" }).click();
  await family.getByRole("button", { name: "Confirm & Continue" }).click();
  await family.getByRole("button", { name: "Start camera preview" }).click();
  await family.waitForFunction(() => document.querySelector('#camera-guidance video')?.srcObject?.getVideoTracks()[0]?.readyState === "live");
  await family.evaluate(() => { window.__cameraTrack = document.querySelector('#camera-guidance video').srcObject.getVideoTracks()[0]; });
  await family.getByRole("button", { name: "Finish session" }).click();
  await family.waitForFunction(() => window.__cameraTrack?.readyState === "ended");
  await family.getByRole("heading", { name: "Session completed", exact: true }).waitFor();
  await snapshot(family, "cooksync-completed");
  await family.getByRole("heading", { name: "How this cook went" }).waitFor();
  await family.getByText("Recipe Relay", { exact: true }).click();
  await family.getByLabel("Original detail").selectOption("stir");
  await family.getByLabel("Proposed replacement").fill("Stir the onions gently");
  await family.getByLabel("What did you observe?").fill("Gentle stirring helped");
  await family.getByRole("checkbox", { name: /Share my identity/ }).check();
  await family.getByRole("button", { name: "Send suggestion for review" }).click();
  await family.getByText(/Suggestion sent for independent review/).waitFor();
  await owner.goto(sessionUrl);
  await owner.getByLabel("Family access key").fill("owner".repeat(12));
  await owner.getByRole("button", { name: "Sign in" }).click();
  await owner.getByRole("alert").filter({ hasText: "private resource was not found" }).waitFor();
  assert.deepEqual(errors, []);
  console.log("Passed Translator and CookSync browser journeys, including session privacy, recovery, correction, completion, original video, and mobile layout.");
} finally {
  await browser.close();
}
