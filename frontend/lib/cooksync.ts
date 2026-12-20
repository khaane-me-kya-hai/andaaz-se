import type { Evidence } from "./contracts";
import type { CalibrationRef, Translation } from "./translation";

export type ConditionValue = "met" | "not_met" | "unknown";
type Lifecycle = "pause" | "resume" | "complete" | "abandon";
type ManualValue =
  | { kind: "start_action"; action_id: string }
  | { kind: "complete_action"; action_id: string; run_id: string; transition_ids: string[] }
  | { kind: "checkpoint"; action_id: string; run_id: string; checkpoint_id: string }
  | { kind: "condition"; condition_id: string; value: ConditionValue }
  | { kind: "ingredient_state"; state_id: string }
  | { kind: Lifecycle };

export type SessionObservation =
  | { source: "manual_confirmation"; value: ManualValue; evidence_id?: string }
  | { source: "manual_correction"; value: { kind: "correct"; event_id: string; reason: string } }
  | { source: "camera"; value: CameraPerception; request_fingerprint?: string; uncertainty?: string };

export type CameraHint = "grate" | "slice" | "chop" | "peel" | "other_step" | "unrelated" | "unclear" | "show_step";

export interface CameraPerception {
  focus_action_id?: string | null; focus_run_id?: string | null;
  request_id: string; session_id: string; recipe_revision_id: string; frame_id: string; frame_sha256: string;
  findings: { camera_hint?: CameraHint | null; kind: string; description: string; confidence: number; certainty: "visible" | "uncertain";
    frame_id: string; candidate_checkpoint_ids: string[]; uncertainty: string | null;
    camera_comparison?: { checkpoint_id: string; status: CameraAssessment["status"]; confidence: number; reason: string } | null }[];
  provider: string; model_id: string; processed_at: string; request_count: number; input_tokens: number | null;
  output_tokens: number | null; cache_hit: boolean; uncertainty: string | null;
}
export interface CameraAssessment {
  status: "checkpoint_met" | "checkpoint_not_yet_met" | "possible_deviation" | "uncertain" | "not_observable" | "irrelevant_observation";
  source_event_id: string; frame_id: string; action_id: string | null; checkpoint_id: string | null;
  related_action_ids: string[]; related_checkpoint_ids: string[];
  expected_state: string | null; observed_state: string | null; reason: string; uncertainty: string | null;
  original_evidence: Evidence[]; requires_user_confirmation: boolean;
}
export interface CameraRequest {
  focus_action_id?: string;
  request_id: string; version: number; image_base64: string; content_type: "image/jpeg";
  camera_processing_consent: true; provider_consent: true;
}

export interface StartCooking {
  session_id: string;
  recipe_id: string;
  revision_id: string;
  target: CalibrationRef | null;
}

export interface ObservationRequest {
  event_id: string;
  version: number;
  observation: SessionObservation;
}

export interface Cue { id: string; text: string }
export interface SessionEvent {
  id: string;
  session_id: string;
  observed_at: string;
  observation: SessionObservation;
}
export interface ActionState extends Cue {
  phase: "available" | "active" | "blocked" | "completed";
  run_id: string | null;
  completed_count: number;
  can_repeat: boolean;
  blockers: string[];
  prerequisites: { action_ids: string[]; precondition_ids: string[]; conditional_ids: string[]; input_state_ids: string[]; input_state_groups?: Record<string, string[]> };
  parallel_action_ids: string[];
  ingredient_ids: string[];
  checkpoints: (Cue & { required: boolean; confirmed: boolean; evidence: Evidence[] })[];
  transition_groups: Record<string, { claim_id: string; prior_state_id: string; resulting_state_id: string }[]>;
  reference: { start_seconds: number; end_seconds: number | null; playback_start_seconds?: number | null; playback_end_seconds?: number | null; evidence: Evidence[] } | null;
  evidence: Evidence[];
}

export interface CookingSession {
  id: string;
  recipe_id: string;
  publication_id: string;
  revision_id: string;
  title: string;
  created_at: string;
  version: number;
  status: "cooking" | "paused" | "completed" | "abandoned";
  can_complete: boolean;
  pending_required_action_ids: string[];
  actions: ActionState[];
  conditions: (Cue & { value: ConditionValue })[];
  ingredients: (Cue & { states: Cue[]; confirmed_state_id: string | null })[];
  translation: Translation;
  events: SessionEvent[];
  invalidated: Record<string, string>;
  camera_perception_enabled: boolean; camera_provider: string; camera_model_id: string;
  camera_usage: { frames_used: number; requests_used: number; output_tokens_reserved: number };
  camera_max_frames: number; camera_max_requests: number; camera_max_tokens: number;
  camera_max_image_bytes: number; camera_max_width: number; camera_max_height: number; camera_interval_seconds: number;
  camera_assessments: CameraAssessment[];
  confirmed_progress_version: number;
}

export function eventDescription(event: SessionEvent, names: Map<string, string>) {
  if (event.observation.source === "camera") return "Unconfirmed camera observation · " + event.observation.value.findings.length + " candidate findings";
  const value = event.observation.value;
  const name = (id: string) => names.get(id) ?? id;
  switch (value.kind) {
    case "start_action": return "Started · " + name(value.action_id);
    case "complete_action": return "Completed · " + name(value.action_id);
    case "checkpoint": return "Confirmed checkpoint · " + name(value.checkpoint_id);
    case "ingredient_state": return "Confirmed input · " + name(value.state_id);
    case "condition": return name(value.condition_id) + " · " + conditionLabels[value.value];
    case "correct": return "Correction · " + value.reason;
    case "pause": return "Paused cooking";
    case "resume": return "Resumed cooking";
    case "complete": return "Finished session";
    case "abandon": return "Ended session early";
  }
}

export const conditionLabels: Record<ConditionValue, string> = {
  unknown: "Unknown", met: "Met", not_met: "Not met",
};


/** The API already orders actions by dependency and source chronology. Focus never writes progress. */
export function selectCookingAction(actions: ActionState[], selected?: string, status: CookingSession["status"] = "cooking"): ActionState | undefined {
  if (status === "completed" || status === "abandoned") return undefined;
  return actions.find(item => item.id === selected && item.phase === "active")
    ?? actions.find(item => item.phase === "active")
    ?? actions.find(item => item.id === selected && item.phase === "available")
    ?? actions.find(item => item.phase === "available")
    ?? actions.find(item => item.phase === "blocked");
}

/** Choose a relevant, graph-owned advisory result. Equal-rank contradictions require a manual check. */
export function primaryCameraAssessment(assessments: CameraAssessment[], focus?: ActionState): CameraAssessment | undefined {
  if (!focus) return undefined;
  const relevant = assessments.filter(item => item.action_id === focus.id || item.related_action_ids.includes(focus.id));
  const rank = (item: CameraAssessment) => [
    item.action_id === focus.id ? 1 : 0,
    item.checkpoint_id && focus.checkpoints.some(cp => cp.id === item.checkpoint_id) ? 1 : 0,
    item.original_evidence.length && !["uncertain", "not_observable", "irrelevant_observation"].includes(item.status) ? 1 : 0,
  ].join("");
  relevant.sort((a, b) => rank(b).localeCompare(rank(a)));
  if (!relevant.length) return undefined;
  const top = relevant.filter(item => rank(item) === rank(relevant[0]));
  const conflicts = top.some(a => a.checkpoint_id != null && a.status === "checkpoint_met" && top.some(b =>
    b.checkpoint_id === a.checkpoint_id && ["checkpoint_not_yet_met", "possible_deviation"].includes(b.status)));
  if (conflicts) return { ...top[0], status: "uncertain", reason: "The camera findings disagree. Compare the original cue and confirm manually.",
    uncertainty: "One frame gives conflicting comparisons for this checkpoint." };
  const priority = { possible_deviation: 0, checkpoint_not_yet_met: 1, checkpoint_met: 2, not_observable: 3, uncertain: 4, irrelevant_observation: 5 };
  return [...top].sort((a, b) => priority[a.status] - priority[b.status])[0];
}


export function currentCameraFeedback(session: CookingSession, focus?: ActionState) {
  const indexes = session.events.flatMap((event, index) => event.observation.source === "camera" ? [index] : []);
  const relevant = indexes.filter(index => {
    const event = session.events[index];
    if (event.observation.source !== "camera" || !focus) return false;
    const value = event.observation.value;
    return value.focus_action_id != null ? value.focus_action_id === focus.id && value.focus_run_id === focus.run_id
      : session.camera_assessments.some(item => item.source_event_id === event.id && item.action_id === focus.id);
  });
  const index = relevant[relevant.length - 1] ?? indexes[indexes.length - 1] ?? -1;
  const event = session.events[index];
  const perception = event?.observation.source === "camera" ? event.observation.value : null;
  const assessments = session.camera_assessments.filter(item => item.source_event_id === event?.id);
  const stale = index >= 0 && (session.events.slice(index + 1).some(item => item.observation.source !== "camera") ||
    (perception?.focus_action_id != null && (perception.focus_action_id !== focus?.id || perception.focus_run_id !== focus?.run_id)) ||
    (perception?.focus_action_id == null && assessments.some(item => item.action_id) && !assessments.some(item => item.action_id === focus?.id)));
  return { perception, assessments, stale, primary: stale ? undefined : primaryCameraAssessment(assessments, focus) };
}

export function cameraCoach(step: string, finding?: Pick<CameraPerception["findings"][number], "description" | "camera_hint">,
                            status?: CameraAssessment["status"]) {
  const hindi = /[\u0900-\u097f]/.test(step);
  const hint = finding?.camera_hint;
  const tips: Record<CameraHint, [string, string]> = {
    grate: ["Prep tip: if it’s still whole, you could grate it first.", "तैयारी का सुझाव। अगर यह अभी साबुत है, तो पहले इसे कद्दूकस कर सकते हैं।"],
    slice: ["Prep tip: if it’s still whole, you could slice it first.", "तैयारी का सुझाव। अगर यह साबुत है, तो पहले इसे पतले टुकड़ों में काट सकते हैं।"],
    chop: ["Prep tip: if it’s still whole, you could chop it first.", "तैयारी का सुझाव। अगर यह साबुत है, तो पहले इसे छोटे टुकड़ों में काट सकते हैं।"],
    peel: ["Prep tip: if the skin is still on, you could peel it first.", "तैयारी का सुझाव। अगर छिलका है, तो पहले इसे छील सकते हैं।"],
    other_step: ["This may be a different step. Compare it with the original clip.", "यह कोई दूसरा चरण लग रहा है। मूल वीडियो से मिलाकर देखिए।"],
    unrelated: ["I can’t see the current step. Show the pan or the ingredients.", "अभी का चरण दिखाई नहीं दे रहा। बर्तन या सामग्री दिखाइए।"],
    unclear: ["I can’t tell yet. Show the ingredients in good light.", "साफ़ नहीं दिख रहा। थोड़ी रोशनी में सामग्री दिखाइए।"],
    show_step: ["Compare the appearance with the original before confirming.", "पुष्टि करने से पहले मूल वीडियो से मिलाकर देखिए।"],
  };
  const advice = !finding || hint === "unclear" ? "unclear" : hint === "unrelated" ? hint :
    hint && ["grate", "slice", "chop", "peel"].includes(hint) ? hint :
    status === "possible_deviation" ? "other_step" : status === "irrelevant_observation" ? "unrelated" :
    hint ?? (status === "uncertain" ? "unclear" : "show_step");
  const observed = advice === "unclear" ? "" : finding?.description.trim().slice(0, 160);
  const current = (hindi ? "अभी रेसिपी में। " : "Current recipe step. ") + step;
  return { lang: hindi ? "hi-IN" : "en-IN", current,
    message: [observed, tips[advice][hindi ? 1 : 0], current].filter(Boolean).join(" ") };
}

/** Narration only. Never changes the recipe, evidence or completion state. */
export function kitchenCoach(steps: string[], index: number,
  finding?: Pick<CameraPerception["findings"][number], "description" | "camera_hint">,
  status?: CameraAssessment["status"]) {
  const base = cameraCoach(steps[index] ?? "", finding, status);
  if (index < 0 || steps.length !== 10 || !steps[0].includes("घी") || !steps[1].includes("गाजर") ||
      !steps[6].includes("मावा") || !steps[7].includes("दूध") || !steps[8].includes("मावा")) return base;

  const instruction = steps[index].trim().replace(/4 टेबल स्पून/g, "चार बड़े चम्मच")
    .replace(/मेल्ट कर लेते हैं/g, "पिघला लेते हैं").replace(/5 मिनट/g, "पाँच मिनट")
    .replace(/[।.!]+$/, "");
  const current = index === 0 && /4 टेबल स्पून घी/.test(steps[0])
    ? "पहला कदम है, कढ़ाई में चार बड़े चम्मच घी डालकर पिघला लीजिए।"
    : "अभी का कदम है। " + instruction + "।";
  const hint = finding?.camera_hint;
  const seen = finding?.description.trim().slice(0, 145) ?? "";
  const carrot = /गाजर|carrots?/i.test(seen);
  const prepared = /कद्?दू?कस|घिसी|कटी|टुकड़|grated|shredded|chopped|sliced/i.test(seen);
  const whole = /साबुत|साबूत|पूरी गाजर|whole|intact/i.test(seen);
  let tip: string;
  if (!seen || !hint || hint === "unclear" || /नहीं|शायद|\b(?:not|possibly|unclear)\b/i.test(seen)) {
    tip = "मुझे साफ़ दिखाई नहीं दे रहा। ज़रा कढ़ाई या सामग्री कैमरे के सामने दिखाइए।";
  } else if (carrot && !prepared && (whole || hint === "grate") && index <= 1) {
    tip = "मुझे साबुत गाजर दिख रही है। पहले इसे धोकर इसके सिरे काट लीजिए, फिर कद्दूकस कर लीजिए। " +
      (index === 0 ? "गाजर अभी मत डालिए।" : "घी पिघल गया हो तो कद्दूकस की हुई गाजर डालिए।");
  } else if (carrot && prepared && index === 0) {
    tip = "गाजर तैयार दिख रही है। इसे अभी अलग रखिए।";
  } else {
    const view = /[\u0900-\u097f]/.test(seen) ? seen.replace(/[।.!]+$/, "") + "। " : "";
    if (hint === "unrelated" || status === "irrelevant_observation") {
      tip = view + "इससे अभी का काम समझ नहीं आ रहा। ज़रा कढ़ाई दिखाइए।";
    } else if (hint === "other_step" || status === "possible_deviation" ||
        (index < 6 && /दूध|मावा|milk|mawa/i.test(seen)) || (carrot && whole && index > 1)) {
      tip = view + "यह अभी वाले चरण से अलग लग रहा है। एक बार वीडियो से मिला लीजिए।";
    } else {
      tip = view + "वीडियो से मिलाकर ही अगला चरण चुनिए।";
    }
  }
  return { lang: "hi-IN", current, message: tip + " " + current };
}
