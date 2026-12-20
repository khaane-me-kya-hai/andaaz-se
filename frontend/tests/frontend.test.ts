import assert from "node:assert/strict";
import { test } from "node:test";
import { ApiError, createApi } from "../lib/api";
import { readExpertAnswer } from "../lib/answers";
import type { SuggestionState, Clarification, Draft, JobDetail, Recipe } from "../lib/contracts";
import { eventDescription } from "../lib/cooksync";
import { fitFrameDimensions, downsampleGrayscale, frameDifferenceFraction, shouldSendFrame } from "../lib/frame-sampling";
import { formatMeasurement, readCalibration } from "../lib/translation";
import { needsPlaybackRefresh, restorePlayback, seekVideo } from "../lib/video";
import { canRequestPublication, evidenceTime, watchJob, needsObject, stepText, quantityTips, tipForQuestion } from "../lib/workflow";

test("CookSync binds observation retries and corrections to a private session and its version", async () => {
  const calls: unknown[] = [];
  const api = createApi("family-key", undefined, async (path, request) => {
    assert.equal(new Headers(request?.headers).get("Authorization"), "Bearer family-key");
    calls.push([path, request?.method, request?.body ? JSON.parse(String(request.body)) : null]);
    return Response.json({ id: "cook-session" });
  });
  const start = { session_id: "cook-session", recipe_id: "family-recipe", revision_id: "rev:1", target: null };
  const observation = { source: "manual_correction" as const, value: { kind: "correct" as const, event_id: "old", reason: "Still stirring" } };
  const body = { event_id: "retry-id", version: 3, observation };
  await api.startCooking(start);
  await api.cookingSession(start.session_id);
  await api.observeCooking(start.session_id, body);
  await api.observeCooking(start.session_id, body);
  assert.deepEqual(calls, [
    ["/api/cooking-sessions", "POST", start],
    ["/api/cooking-sessions/cook-session", "GET", null],
    ["/api/cooking-sessions/cook-session/observations", "POST", body],
    ["/api/cooking-sessions/cook-session/observations", "POST", body],
  ]);
  assert.equal(eventDescription({ id: "retry-id", session_id: start.session_id, observation, observed_at: "" }, new Map()),
    "Correction · Still stirring");
});

const signal = new AbortController().signal;

test("CookSync local frame sampling is deterministic and suppresses near-identical images", () => {
  const pixels = new Uint8ClampedArray([
    255, 0, 0, 255, 0, 255, 0, 255,
    0, 0, 255, 255, 255, 255, 255, 255,
  ]);
  const first = downsampleGrayscale(pixels, 2, 2, 2, 2);
  assert.deepEqual(first, downsampleGrayscale(pixels, 2, 2, 2, 2));
  assert.equal(frameDifferenceFraction(first, first.slice()), 0);
  assert.equal(shouldSendFrame(0.01, 1000, 5000), false);
  assert.equal(shouldSendFrame(0.2, 1000, 5000), true);
  assert.equal(shouldSendFrame(0.01, 1000, 16_000), true);
  assert.throws(() => downsampleGrayscale(new Uint8ClampedArray(4), 2, 2), RangeError);
});

test("a 401 invalidates the session and a 403 preserves it", async () => {
  let rejected = 0;
  let status = 401;
  const api = createApi("private-key", () => rejected++, async (path, request) => {
    assert.equal(path, "/api/recipes");
    assert.equal(new Headers(request?.headers).get("Authorization"), "Bearer private-key");
    assert.equal(request?.cache, "no-store");
    return Response.json({ detail: "That operation is unavailable." }, { status });
  });
  await assert.rejects(api.recipes(signal), { status: 401, message: "That operation is unavailable." });
  status = 403;
  await assert.rejects(api.recipes(signal), { status: 403 });
  assert.equal(rejected, 1);
});

test("validation and capacity errors retain server messages and retry timing", async () => {
  const validation = createApi("token", undefined, async () =>
    Response.json({ detail: [{ msg: "Field required" }] }, { status: 422 }));
  await assert.rejects(validation.recipes(), { status: 422, message: "Field required" });
  const busy = createApi("token", undefined, async () =>
    Response.json({ detail: "Worker busy" }, { status: 503, headers: { "Retry-After": "5" } }));
  await assert.rejects(busy.start("test", false), { status: 503, retryAfter: "5" });
});

test("presigned multipart POST goes directly to storage before authenticated confirmation and start", async () => {
  const requests: string[] = [];
  const file = new File(["test file"], "family.webm", { type: "video/webm;codecs=vp8" });
  const fields = { key: "staging/key", policy: "test-policy", "Content-Type": "video/webm" };
  const api = createApi("token", undefined, async (path, request) => {
    const location = String(path);
    requests.push(location);
    assert.equal(request?.method, "POST");
    assert.equal(request?.signal, signal);
    if (location === "https://storage.example.test") {
      assert.equal(request?.headers, undefined);
      assert.equal(request?.credentials, "omit");
      const form = request?.body as FormData;
      assert.deepEqual([...form.keys()], [...Object.keys(fields), "file"]);
      assert.equal(form.get("policy"), fields.policy);
      assert.equal((form.get("file") as File).name, file.name);
      return new Response(null, { status: 204 });
    }
    assert.equal(new Headers(request?.headers).get("authorization"), "Bearer token");
    if (location.endsWith("upload-url")) {
      assert.deepEqual(JSON.parse(String(request?.body)), {
        filename: file.name, content_type: "video/webm", file_size_bytes: file.size,
      });
      return Response.json({ url: "https://storage.example.test", fields, source_video_id: "video-id" });
    }
    return Response.json({ id: "job-id", status: location.endsWith("start") ? "running" : "queued" });
  });
  let stored = "";
  const job = await api.upload(file, signal, () => {}, (id) => { stored = id; });
  assert.equal(stored, "video-id");
  await api.start(job.id, false, signal);
  assert.deepEqual(requests, [
    "/api/videos/upload-url", "https://storage.example.test", "/api/videos/video-id/confirm", "/api/jobs/job-id/start",
  ]);
});

test("a declined storage POST never confirms or starts the job", async () => {
  let calls = 0;
  const api = createApi("token", undefined, async () => ++calls === 1
    ? Response.json({ url: "https://storage.example.test", fields: {} })
    : new Response(null, { status: 403 }));
  await assert.rejects(api.upload(new File(["v"], "v.mp4"), signal, () => {}, () => assert.fail()), ApiError);
  assert.equal(calls, 2);
});

test("poller handles running and terminal stages, aborts in-flight reads and clears scheduled ticks", async () => {
  const job = (status: JobDetail["status"]) => ({ status } as JobDetail);
  for (const terminal of ["failed", "completed", "awaiting_clarification"] as const) {
    const updates: string[] = [];
    let reads = 0;
    let stop = () => {};
    await new Promise<void>((resolve, reject) => {
      stop = watchJob(async () => job(++reads === 1 ? "running" : terminal), (value) => {
        updates.push(value.status);
        if (value.status === terminal) resolve();
      }, reject, 1);
    });
    await new Promise((resolve) => setTimeout(resolve, 12));
    assert.deepEqual(updates, ["running", terminal]);
    assert.equal(reads, 2);
    stop();
  }
  let finish: (job: JobDetail) => void = () => assert.fail();
  let received: AbortSignal | undefined;
  const dispose = watchJob((input) => {
    received = input;
    return new Promise((resolve) => { finish = resolve; });
  }, () => assert.fail(), () => assert.fail(), 1);
  dispose();
  assert.equal(received?.aborted, true);
  finish(job("failed"));
  await Promise.resolve();
  let reads = 0;
  const cancelTimer = watchJob(async () => { reads++; return job("running"); }, () => {}, () => assert.fail(), 10);
  await Promise.resolve();
  cancelTimer();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(reads, 1);
});

test("expert answers, both review decisions, corrections and publication use the exact revision", async () => {
  const sent: [string, object][] = [];
  const api = createApi("token", undefined, async (path, request) => {
    sent.push([String(path), JSON.parse(String(request?.body))]);
    return Response.json({ id: "approval" });
  });
  const form = new FormData();
  form.set("text", "one katori");
  form.set("reason", "Cook confirmed");
  const answer = readExpertAnswer(form, "quantity");
  assert.deepEqual(answer, { kind: "quantity", text: "one katori" });
  assert.deepEqual(readExpertAnswer(form, "unknown"), { kind: "unknown", reason: "Cook confirmed" });
  await api.answer("recipe", "rev:1", "case", answer, "Cook confirmed");
  await api.review("recipe", "rev:1", "case", false, "Check wording");
  await api.review("recipe", "rev:1", "case-2", true, "Confirmed");
  await api.apply("recipe", "rev:1", ["case-2"]);
  const approval = await api.approve("recipe", "rev:2", "Family onion recipe");
  await api.publish("recipe", "rev:2", approval.id);
  const root = "/api/recipes/recipe/revisions/rev%3A";
  assert.deepEqual(sent, [
    [root + "1/clarifications/case/answer", { answer, reason: "Cook confirmed" }],
    [root + "1/clarifications/case/review", { approved: false, reason: "Check wording" }],
    [root + "1/clarifications/case-2/review", { approved: true, reason: "Confirmed" }],
    [root + "1/corrections", { case_ids: ["case-2"] }],
    [root + "2/publication-approval", { title: "Family onion recipe" }],
    [root + "2/publish", { approval_id: "approval" }],
  ]);
});

test("publication controls respect backend eligibility, current revision, role, and outstanding work", () => {
  const draft = { id: "rev", ready_for_publication_review: true, validation: { issues: [], processing_failures: [] } } as unknown as Draft;
  const recipe = { can_manage: true, current_revision_id: "rev", published: null } as Recipe;
  assert.equal(canRequestPublication(recipe, draft, []), true);
  assert.equal(canRequestPublication(recipe, { ...draft, ready_for_publication_review: false }, []), false);
  assert.equal(canRequestPublication({ ...recipe, can_manage: false }, draft, []), false);
  assert.equal(canRequestPublication({ ...recipe, current_revision_id: "newer" }, draft, []), false);
  assert.equal(canRequestPublication(recipe, draft, [{ revision_id: "rev", status: "approved" } as Clarification]), false);
});

test("CookSync quantity scaling uses the authenticated session read", async () => {
  const sent: string[] = [];
  const api = createApi("session-key", undefined, async (path, request) => {
    sent.push(String(path));
    assert.equal(new Headers(request?.headers).get("Authorization"), "Bearer session-key");
    return Response.json({});
  });
  await api.cookingSession("session / id", signal, 3);
  assert.deepEqual(sent, ["/api/cooking-sessions/session%20%2F%20id?quantity_scale=3"]);
});

test("timestamp seeking preserves fractional times and renewal restores position and playback intent", () => {
  assert.equal(evidenceTime(62.65), "1:02.65");
  assert.equal(evidenceTime(null), null);
  let played = 0;
  const video = { currentTime: 0, duration: 12, play: async () => { played++; } } as unknown as HTMLVideoElement;
  seekVideo(video, 2.65);
  assert.equal(video.currentTime, 2.65);
  assert.equal(needsPlaybackRefresh(30000, 0), false);
  assert.equal(needsPlaybackRefresh(30000, 26000), true);
  assert.equal(needsPlaybackRefresh(30000, 0, true), true);
  restorePlayback(video, { seconds: 14, resume: true });
  assert.equal(video.currentTime, 12);
  assert.equal(played, 1);
});

test("calibration forms retain decimal input and adaptations preserve uncertainty", () => {
  const form = new FormData();
  form.set("name", "  Mum's katori  ");
  form.set("aliases", " katori, , Mum's katoris ");
  form.set("capacity", "0.180");
  form.set("unit", "l");
  form.set("method", " Measured in jug ");
  form.set("confirmed", "on");
  assert.deepEqual(readCalibration(form), {
    name: "Mum's katori", aliases: ["katori", "Mum's katoris"],
    capacity: "0.180", unit: "l", method: "Measured in jug", confirmed: true,
  });
  assert.equal(formatMeasurement({ low: "90", high: "360", unit: "ml", precision: "range", rounded: false }), "90–360 ml");
  assert.equal(formatMeasurement({ low: "0.333333", high: null, unit: "my cup", precision: "exact", rounded: true }, true),
    "About 0.333333 of my cup");
});

test("personal mappings and published adaptations send authenticated, version-bound requests", async () => {
  const sent: { path: string; method?: string; body: object | null }[] = [];
  const api = createApi("session-key", undefined, async (path, request) => {
    assert.equal(new Headers(request?.headers).get("Authorization"), "Bearer session-key");
    sent.push({ path: String(path), method: request?.method, body: request?.body ? JSON.parse(String(request.body)) : null });
    return request?.method === "DELETE" ? new Response(null, { status: 204 }) : Response.json({});
  });
  const input = { name: "My glass", aliases: [], capacity: "250", unit: "ml" as const, method: "Read from jug", confirmed: true };
  await api.createUtensil(input, signal);
  await api.updateUtensil("personal-id", 1, input, signal);
  const target = { utensil_id: "personal-id", version: 2 };
  await api.approve("family-id", "rev:1", "Onions", signal, [{ ...target, claim_id: "quantity" }]);
  await api.adapt("family-id", "rev:1", target, signal);
  await api.deleteUtensil("personal-id", 2, signal);
  assert.deepEqual(sent, [
    { path: "/api/utensils", method: "POST", body: input },
    { path: "/api/utensils/personal-id", method: "PUT", body: { ...input, version: 1 } },
    { path: "/api/recipes/family-id/revisions/rev%3A1/publication-approval", method: "POST",
      body: { title: "Onions", source_utensils: [{ ...target, claim_id: "quantity" }] } },
    { path: "/api/recipes/family-id/adapt-measurements", method: "POST", body: { revision_id: "rev:1", target } },
    { path: "/api/utensils/personal-id?version=2", method: "DELETE", body: null },
  ]);
});

test("step copy retains amounts and flags missing objects instead of guessing", () => {
  assert.equal(stepText("कढ़ाई में हम 4 टेबल स्पून घी डाल देंगे और घी को मेल्ट कर लेते हैं।"),
    "कढ़ाई में 4 टेबल स्पून घी डालें और घी को पिघला लें।");
  assert.equal(stepText("Do not add more than ½ cup."), "Do not add more than ½ cup.");
  assert.ok(needsObject("डालेंगे और मिला देंगे"));
  assert.ok(!needsObject("नमक डालें"));
});

test("only returned estimates appear and multilingual questions use recipe aliases", () => {
  const state: SuggestionState = {
    provider: "gemini", model_id: "test", status: "ready",
    missing: [
      {name: "मावा", aliases: ["khoya", "mawa"], action_id: "2"},
      {name: "sumac", aliases: [], action_id: "3"},
      {name: "milk", aliases: [], action_id: null},
    ],
    batch: {servings: 3, estimates: [{index: 0, amount: 80, unit: "g"}, {index: 1, amount: 0.5, unit: "tsp"}]},
  };
  const tips = quantityTips(state);
  assert.equal(tips.length, 2);
  assert.equal(tips[0].actionId, "2");
  assert.equal(tips[0].amount, 80);
  assert.equal(tips[1].servings, 3);
  for (const question of ["kitna mawa dale?", "How much khoya?", "कितना मावा डालें?"]) {
    assert.equal(tipForQuestion(question, tips), tips[0]);
  }
  assert.equal(tipForQuestion("How much sumac?", tips), tips[1]);
  assert.equal(tipForQuestion("how much milk?", tips), undefined);
  assert.equal(tipForQuestion("when do I add mawa?", tips), undefined);
  assert.equal(tipForQuestion("how much sumacs?", tips), undefined);
  assert.deepEqual(quantityTips({...state, status: "failed"}), []);
  assert.deepEqual(quantityTips(undefined), []);
});

test("one opt-in API call requests a revision batch without client-provided ingredients", async () => {
  const calls: unknown[] = [];
  const api = createApi("token", undefined, async (path, init) => {
    calls.push([path, init?.method, JSON.parse(String(init?.body))]);
    return Response.json(null);
  });
  await api.suggestQuantities("recipe", "rev", "gemini", "test");
  assert.deepEqual(calls, [["/api/recipes/recipe/quantity-suggestions", "POST",
    {revision_id: "rev", provider: "gemini", model_id: "test", consent: true}]]);
});


test("Camera frames fit both portrait and landscape bounds proportionally", () => {
  assert.deepEqual(fitFrameDimensions(1080, 1920, 1280, 720), { width: 405, height: 720 });
  assert.deepEqual(fitFrameDimensions(1920, 1080, 1280, 720), { width: 1280, height: 720 });
  assert.deepEqual(fitFrameDimensions(640, 360, 1280, 720), { width: 640, height: 360 });
});
