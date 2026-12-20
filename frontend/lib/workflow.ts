import type { Claim, Instructions, Clarification, Draft, Job, JobDetail, Recipe } from "./contracts";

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

// AI-selected reference ratios are editorial guidance, never graph measurements.
// Keep the reference batch explicit even if this family's batch size is unknown.
export type QuantityTip = {
  matches: RegExp; actionId: string; name: string;
  en: string; hi: string; hinglish: string; source: string;
};

const mawa = /(?<![\p{L}\p{M}])(?:मावा|खोया|mawa|khoya|khoa)(?![\p{L}\p{M}])/iu;
const carrot = /(?<![\p{L}\p{M}])(?:गाजर|gaajar|gajar|carrots?)(?![\p{L}\p{M}])/iu;
const measurement = /(?:\p{N}|[¼½¾]|एक|दो|तीन|चार|आधा|आधी|one|two|half|quarter)\s*(?:kg|g(?:ram)?s?|ml|cups?|tbsp|tsp|tablespoons?|spoons?|katoris?|कप|ग्राम|किलो|चम्मच|कटोरी|स्पून)/iu;

export function quantityTips(title: string, instructions: Instructions, ingredients: { claim: Claim; quantities: Claim[] }[]): QuantityTip[] {
  const actions = instructions.actions.map(item => item.claim);
  const texts = actions.map(item => item.source_text);
  const halwa = /halwa|halva|हलवा/iu.test(title) ||
    (/^(?:gajar|gaajar|carrots?|गाजर)$/iu.test(title.trim()) && texts.some(t => /घी|ghee/iu.test(t)) &&
      texts.some(t => /दूध|milk|doodh/iu.test(t)));
  if (!halwa || ![title, ...texts].some(t => carrot.test(t))) return [];

  const matching = actions.filter(item => mawa.test(item.source_text));
  const first = matching[0];
  const declared = ingredients.filter(item => mawa.test(item.claim.source_text));
  const mention = instructions.step_ingredients?.find(item => mawa.test(item.name));
  if (!first || mention?.wording || declared.some(item => item.quantities.length || measurement.test(item.claim.source_text)) ||
      matching.some(item => measurement.test(item.source_text) || /नहीं|बिना|मत डाल|without|do not|don't|skip/iu.test(item.source_text))) return [];

  return [{
    matches: mawa, actionId: first.id, name: mention?.name ?? first.source_text.match(mawa)![0],
    en: "½ cup mawa per 1 kg of carrots", hi: "हर 1 किलो गाजर के लिए ½ कप मावा",
    hinglish: "1 kg gajar ke liye ½ cup mawa",
    source: "https://hebbarskitchen.com/carrot-halwa-recipe-gajar-halwa-recipe/",
  }];
}

export function tipForQuestion(question: string, tips: QuantityTip[]) {
  if (!/how much|how many|amount|quantity|kitn[aiye]|कितन|मात्रा/iu.test(question)) return;
  return tips.find(tip => tip.matches.test(question));
}
