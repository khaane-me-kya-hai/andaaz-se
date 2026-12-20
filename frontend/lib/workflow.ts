import type { Clarification, Draft, Job, JobDetail, Recipe } from "./contracts";

export function isActive(job: Job) {
  return job.status === "running" || job.status === "queued";
}

export function watchJob(
  read: (signal: AbortSignal) => Promise<JobDetail>,
  update: (job: JobDetail) => void,
  fail: (error: unknown) => void,
  interval = 1800,
) {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  async function poll() {
    try {
      const job = await read(controller.signal);
      if (controller.signal.aborted) return;
      update(job);
      if (isActive(job)) timer = setTimeout(poll, interval);
    } catch (error) {
      if (!controller.signal.aborted) fail(error);
    }
  }
  void poll();
  return () => {
    controller.abort();
    clearTimeout(timer);
  };
}

export function canRequestPublication(recipe: Recipe, draft: Draft, cases: Clarification[]) {
  return recipe.can_manage && recipe.current_revision_id === draft.id &&
    recipe.published?.revision_id !== draft.id && draft.ready_for_publication_review &&
    !draft.validation.processing_failures.length &&
    !draft.validation.issues.some((issue) => issue.severity === "error" || issue.requires_human_clarification) &&
    !cases.some((item) => item.revision_id === draft.id &&
      ["pending", "answered", "approved"].includes(item.status));
}

export function evidenceTime(seconds: number | null) {
  if (seconds === null) return null;
  const milliseconds = Math.round(seconds * 1000);
  const wholeSeconds = Math.floor(milliseconds / 1000);
  const fraction = String(milliseconds % 1000).padStart(3, "0").replace(/0+$/, "");
  return Math.floor(wholeSeconds / 60) + ":" + String(wholeSeconds % 60).padStart(2, "0") +
    (fraction ? "." + fraction : "");
}

// Keep the original claim available. Only trim narration with known verb endings.
export function stepText(source: string) {
  return source.trim().replace(/^हम\s+/, "").replace(/ में हम /g, " में ")
    .replace(/मिन्यूट/g, "मिनट")
    .replace(/मेल्ट कर लेते हैं(?=[।.!]?$)/, "पिघला लें")
    .replace(/डाल देंगे और /, "डालें और ")
    .replace(/डाल देते हैं(?=[।.!]?$)/, "डालें")
    .replace(/भून लेंगे(?=[।.!]?$)/, "भूनें")
    .replace(/पकने देंगे(?=[।.!]?$)/, "पकने दें");
}

export function needsObject(source: string) {
  return /^(?:डालेंगे|डालें|डाल देते हैं|add)(?: और मिला देंगे| और मिलाएँ| and mix)?[।.!]?$/i.test(source.trim());
}

export function displayTitle(title: string) {
  return title.charAt(0).toUpperCase() + title.slice(1);
}
