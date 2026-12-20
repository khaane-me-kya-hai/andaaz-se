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

export interface CameraPerception {
  request_id: string; session_id: string; recipe_revision_id: string; frame_id: string; frame_sha256: string;
  findings: { kind: string; description: string; confidence: number; certainty: "visible" | "uncertain";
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
  prerequisites: { action_ids: string[]; precondition_ids: string[]; conditional_ids: string[]; input_state_ids: string[] };
  parallel_action_ids: string[];
  ingredient_ids: string[];
  checkpoints: (Cue & { required: boolean; confirmed: boolean; evidence: Evidence[] })[];
  transition_groups: Record<string, { claim_id: string; prior_state_id: string; resulting_state_id: string }[]>;
  reference: { start_seconds: number; end_seconds: number | null; evidence: Evidence[] } | null;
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
