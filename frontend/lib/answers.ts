import type { AnswerType, ExpertAnswer } from "./contracts";

export const answerKinds: Record<AnswerType, readonly ExpertAnswer["kind"][]> = {
  quantity: ["quantity"],
  duration: ["duration", "observable_cue"],
  temperature: ["temperature", "observable_cue"],
  observable_cue: ["observable_cue", "ingredient_state"],
  procedure: ["ingredient", "action", "action_order", "prerequisite", "ingredient_state", "observable_cue", "conditional", "utensil_usage"],
};

export function readExpertAnswer(form: FormData, kind: ExpertAnswer["kind"]): ExpertAnswer {
  const read = (name: string) => String(form.get(name) ?? "").trim();
  if (kind === "unknown") return { kind, reason: read("reason") };
  const target = read("target");
  const base = { text: read("text"), ...(target ? { target_claim_id: target } : {}) };
  const action_id = read("action");
  switch (kind) {
    case "ingredient_state":
      return { ...base, kind, ingredient_id: read("ingredient") };
    case "action_order":
      return { ...base, kind, action_id, prerequisite_action_id: read("prerequisite") };
    case "prerequisite":
    case "conditional": {
      const id = read("condition");
      return { ...base, kind, action_id, ...(id ? { condition_id: id } : { condition_text: read("newCondition") }) };
    }
    case "utensil_usage": {
      const id = read("utensil");
      return { ...base, kind, action_id, ...(id ? { utensil_id: id } : { utensil_name: read("newUtensil") }) };
    }
    default:
      return { ...base, kind };
  }
}
