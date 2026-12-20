export type Stage =
  | "queued" | "preprocessing" | "transcribing" | "analyzing_visuals" | "aligning"
  | "retrieving_evidence" | "extracting" | "validating" | "awaiting_clarification" | "completed" | "failed";

export interface Job {
  id: string;
  source_video_id: string;
  status: "queued" | "running" | "awaiting_clarification" | "completed" | "failed";
  stage: Stage;
  attempt: number;
  retryable: boolean;
  error_code: string | null;
  error_message: string | null;
  updated_at: string;
  draft_available: boolean;
}

export interface JobDetail extends Job {
  stages: Stage[];
  extraction_available: boolean;
}

export interface Published {
  recipe_id: string;
  revision_id: string;
  source_video_id: string;
  title: string;
  visibility: "private";
  published_at: string;
}

export interface Recipe {
  recipe_id: string;
  current_revision_id: string;
  can_manage: boolean;
  published: Published | null;
}

export interface Evidence {
  id: string;
  source_kind: "speech" | "visual" | "video" | "human" | "external";
  source_id: string;
  start_seconds: number | null;
  end_seconds: number | null;
  excerpt: string | null;
}

export interface Quantity {
  amount: string | null;
  unit: string | null;
  qualifier: "exact" | "approximate" | "unknown";
  source_text: string | null;
}

export interface Claim {
  id: string;
  kind: "ingredient" | "quantity" | "action" | "utensil" | "utensil_use" | "ingredient_state"
    | "state_transition" | "checkpoint" | "visual_cue" | "verbal_cue" | "gesture" | "technique"
    | "action_dependency" | "precondition" | "conditional" | "parallel" | "condition" | "knowledge_gap";
  basis: "observed" | "stated" | "inferred" | "unresolved" | "unobservable";
  source_text: string;
  evidence: Evidence[];
  start_seconds: number | null;
  quantity: Quantity | null;
}

export interface Graph {
  nodes: ({ id: string; type: "claim"; claim: Claim } | { id: string; type: "evidence"; reference: Evidence })[];
  edges: { source: string; target: string; relation: string }[];
  unresolved_candidates: { aligned_event_id: string; reason: string; evidence: Evidence[] }[];
}

export interface Extraction {
  status: string;
  claims: Claim[];
  issue: string | null;
}

export interface StepIngredient { name: string; action_id: string; wording: string | null }

export interface Draft {
  step_ingredients?: StepIngredient[];
  id: string;
  parent_id: string | null;
  extraction: Extraction;
  validation: {
    status: "passed" | "requires_clarification" | "failed";
    issues: { id: string; message: string; severity: "info" | "warning" | "error"; requires_human_clarification: boolean; evidence: Evidence[] }[];
    processing_failures: { error_type: string; message: string }[];
  };
  corrections: { case_id: string; reason: string; changes: { after: Claim }[] }[];
  ready_for_publication_review: boolean;
}

export type AnswerType = "quantity" | "duration" | "temperature" | "observable_cue" | "procedure";
type WordingKind = "ingredient" | "action" | "observable_cue" | "duration" | "temperature";
export type ExpertAnswer = { kind: "unknown"; reason: string } | ({ text: string; target_claim_id?: string } & (
  | { kind: WordingKind | "quantity" }
  | { kind: "ingredient_state"; ingredient_id: string }
  | { kind: "action_order"; action_id: string; prerequisite_action_id: string }
  | ({ kind: "prerequisite" | "conditional"; action_id: string } & ({ condition_id: string } | { condition_text: string }))
  | ({ kind: "utensil_usage"; action_id: string } & ({ utensil_id: string } | { utensil_name: string }))
));

export interface Clarification {
  id: string;
  revision_id: string;
  attempt: number;
  status: "pending" | "answered" | "approved" | "rejected" | "applied" | "superseded";
  request: {
    claim_id: string;
    related_entity_ids: string[];
    source_text: string;
    question: string;
    context: string | null;
    issue_ids: string[];
    expected_answer_type: AnswerType;
    evidence: Evidence[];
  };
  submission: { answer: ExpertAnswer; reason: string; expert_id: string } | null;
  review: { approved: boolean; reason: string; reviewer_id: string } | null;
  resolved_after_revalidation: boolean | null;
}

export interface Approval { id: string; revision_id: string }
export interface Playback { url: string; expires_in_seconds: number }
export interface UploadIntent { source_video_id: string; url: string; fields: Record<string, string> }
export interface EvidenceItem { reference: Evidence; has_media: boolean }
export interface SuggestionState {
  failure?: string | null;
  gemini_retry_model?: string | null;
  status: "available" | "pending" | "ready" | "failed" | "unavailable";
  provider: string;
  model_id: string;
  missing: { name: string; aliases: string[]; action_id: string | null }[];
  batch: { servings: number; estimates: { index: number; amount: number; unit: string }[] } | null;
}

export interface Instructions {
  reader?: (Graph & { recipe: Published; suggestions?: SuggestionState | null }) | null;
  step_ingredients?: StepIngredient[];
  revision_id: string;
  actions: {
    claim: Claim;
    checkpoint_ids: string[];
    parallel_action_ids: string[];
    prerequisites: { action_ids: string[]; precondition_ids: string[]; conditional_ids: string[] };
  }[];
}
