import type {
  Approval, Clarification, Draft, EvidenceItem, ExpertAnswer, Extraction, Graph,
  Instructions, SuggestionState, Job, JobDetail, Playback, Published, Recipe, UploadIntent,
} from "./contracts";
import { uploadContentType } from "./video";
import type { Calibration, CalibrationInput, CalibrationRef, SourceSelection, Translation } from "./translation";
import type { CameraRequest, CookingSession, ObservationRequest, StartCooking } from "./cooksync";

export class ApiError extends Error {
  constructor(public status: number, message: string, public retryAfter: string | null = null) {
    super(message);
    this.name = "ApiError";
  }
}

function detailMessage(detail: unknown): string | undefined {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const messages = detail.flatMap((issue) => typeof issue?.msg === "string" ? [issue.msg] : []);
    return messages.join(". ") || undefined;
  }
}

const segment = encodeURIComponent;
const recipePath = (id: string) => "/recipes/" + segment(id);
const revisionPath = (id: string, revision: string) => recipePath(id) + "/revisions/" + segment(revision);
const revisionQuery = (id: string) => "?revision_id=" + segment(id);

export function createApi(token: string, onUnauthorized: () => void = () => {}, transport: typeof fetch = fetch) {
  // A single navigation handoff scoped to this authenticated client. Never
  // persist a private session in browser storage or reuse it for later reads.
  let started: { session: CookingSession; expires: number } | undefined;

  async function request<T>(path: string, signal?: AbortSignal, write?: { body?: object; method?: "PUT" | "DELETE" }): Promise<T> {
    const headers = new Headers({ Authorization: "Bearer " + token });
    if (write?.body) headers.set("Content-Type", "application/json");
    const response = await transport("/api" + path, {
      method: write ? write.method ?? "POST" : "GET",
      body: write?.body ? JSON.stringify(write.body) : undefined,
      signal, headers, cache: "no-store",
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => null);
      if (response.status === 401) onUnauthorized();
      throw new ApiError(response.status, detailMessage(payload?.detail) ?? "The API request could not be completed.",
        response.headers.get("retry-after"));
    }
    return response.status === 204 ? undefined as T : response.json() as Promise<T>;
  }

  return {
    recipes: (signal?: AbortSignal) => request<Recipe[]>("/recipes", signal),
    jobs: (signal?: AbortSignal) => request<Job[]>("/jobs?limit=20", signal),
    job: (id: string, signal?: AbortSignal) => request<JobDetail>("/jobs/" + segment(id), signal),
    extraction: (id: string, signal?: AbortSignal) => request<Extraction>("/jobs/" + segment(id) + "/extraction", signal),
    health: (signal?: AbortSignal) => request<{ status: string; ai_provider: "bedrock" | "gemini"; ai_model: string }>("/health", signal),
    start: (id: string, retry: boolean, signal?: AbortSignal, externalAiConsent = false) =>
      request<JobDetail>("/jobs/" + segment(id) + "/start", signal, { body: { retry, external_ai_consent: externalAiConsent } }),
    async upload(file: File, signal: AbortSignal, phase: (step: string) => void, onStored: (id: string) => void) {
      phase("Preparing a private upload…");
      const upload = await request<UploadIntent>("/videos/upload-url", signal, { body: {
        filename: file.name, content_type: uploadContentType(file), file_size_bytes: file.size,
      } });
      phase("Uploading your original video…");
      const form = new FormData();
      for (const [name, value] of Object.entries(upload.fields)) form.append(name, value);
      form.append("file", file);
      const response = await transport(upload.url, {
        method: "POST", body: form, credentials: "omit", redirect: "error", signal,
      });
      if (!response.ok) throw new ApiError(response.status, "The storage service declined the upload. Select the video and try again.");
      onStored(upload.source_video_id);
      phase("Confirming the uploaded video…");
      return request<JobDetail>("/videos/" + segment(upload.source_video_id) + "/confirm", signal, {});
    },
    confirm: (id: string, signal?: AbortSignal) =>
      request<JobDetail>("/videos/" + segment(id) + "/confirm", signal, {}),
    draft: (id: string, signal?: AbortSignal) => request<Draft>(recipePath(id) + "/draft", signal),
    validation: (id: string, revision: string, signal?: AbortSignal) =>
      request<Draft["validation"]>(recipePath(id) + "/validation" + revisionQuery(revision), signal),
    cases: (id: string, signal?: AbortSignal) =>
      request<Clarification[]>(recipePath(id) + "/clarifications?pending_only=false", signal),
    answer: (id: string, revision: string, item: string, answer: ExpertAnswer, reason: string, signal?: AbortSignal) =>
      request<Clarification>(revisionPath(id, revision) + "/clarifications/" + segment(item) + "/answer",
        signal, { body: { answer, reason } }),
    review: (id: string, revision: string, item: string, approved: boolean, reason: string, signal?: AbortSignal) =>
      request<Clarification>(revisionPath(id, revision) + "/clarifications/" + segment(item) + "/review",
        signal, { body: { approved, reason } }),
    apply: (id: string, revision: string, ids: string[], signal?: AbortSignal) =>
      request<Draft>(revisionPath(id, revision) + "/corrections", signal, { body: { case_ids: ids } }),
    approve: (id: string, revision: string, title: string, signal?: AbortSignal, sources?: SourceSelection[]) =>
      request<Approval>(revisionPath(id, revision) + "/publication-approval", signal, {
        body: { title, ...(sources?.length ? { source_utensils: sources } : {}) },
      }),
    publish: (id: string, revision: string, approval: string, signal?: AbortSignal) =>
      request<Published>(revisionPath(id, revision) + "/publish", signal, { body: { approval_id: approval } }),
    published: (id: string, signal?: AbortSignal) => request<Published>(recipePath(id) + "/published", signal),
    relay: (id: string, signal?: AbortSignal) =>
      request<{ publication_id: string; revision_id: string; version: number; owner: boolean; enabled: boolean;
        current: boolean; choices: { id: string; kind: string; text: string }[] }>(recipePath(id) + "/relay", signal),
    inviteRelay: (id: string, publication_id: string, version: number, enabled: boolean) =>
      request<{ version: number }>(recipePath(id) + "/relay/invitation", undefined, { body: { publication_id, version, enabled } }),
    proposeRelay: (id: string, body: { publication_id: string; session_id: string; claim_id: string;
        text: string; reason: string; consent: boolean }) =>
      request<{ id: string; status: string }>(recipePath(id) + "/relay/proposals", undefined, { body }),
    askRecipe: (id: string, body: {
      question: string; revision_id?: string; session_id?: string; language?: "en" | "hi" | "hinglish" | "auto";
      quantity_scale?: number; related_claim_id?: string; target_utensil?: { utensil_id: string; version: number };
    }, signal?: AbortSignal) =>
      request<{ status: "answered" | "insufficient_evidence" | "clarification_required"; intent: string; answer: string;
        recipe_id: string; revision_id: string; session_id: string | null; language: "en" | "hi" | "hinglish"; composition_mode: "deterministic";
        measurement_context: string | null;
        citations: { claim_id: string; attribution: string; evidence: {
          id: string; source_kind: string; source_id: string; start_seconds: number | null; end_seconds: number | null;
          uri: null; excerpt: string | null;
        } }[]; related_claim_ids: string[]; uncertainties: string[]; session_event_ids: string[] }>(recipePath(id) + "/ask", signal, { body }),
    graph: (id: string, revision: string, signal?: AbortSignal) =>
      request<Graph>(recipePath(id) + "/graph" + revisionQuery(revision), signal),
    suggestQuantities: (id: string, revision: string, provider: string, model: string, signal?: AbortSignal) =>
      request<SuggestionState | null>(recipePath(id) + "/quantity-suggestions", signal, {
        body: { revision_id: revision, provider, model_id: model, consent: true },
      }),
    instructions: (id: string, signal?: AbortSignal) => request<Instructions>(recipePath(id) + "/instructions?include_reader=true", signal),
    evidence: (id: string, revision: string, signal?: AbortSignal) =>
      request<EvidenceItem[]>(recipePath(id) + "/evidence" + revisionQuery(revision), signal),
    utensils: (signal?: AbortSignal) => request<Calibration[]>("/utensils", signal),
    createUtensil: (body: CalibrationInput, signal?: AbortSignal) =>
      request<Calibration>("/utensils", signal, { body }),
    updateUtensil: (id: string, version: number, body: CalibrationInput, signal?: AbortSignal) =>
      request<Calibration>("/utensils/" + segment(id), signal, { method: "PUT", body: { ...body, version } }),
    deleteUtensil: (id: string, version: number, signal?: AbortSignal) =>
      request<void>("/utensils/" + segment(id) + "?version=" + version, signal, { method: "DELETE" }),
    adapt: (id: string, revision: string, target: CalibrationRef | null, signal?: AbortSignal) =>
      request<Translation>(recipePath(id) + "/adapt-measurements", signal, { body: { revision_id: revision, target } }),
    startCooking: async (body: StartCooking, signal?: AbortSignal) => {
      started = undefined;
      const session = await request<CookingSession>("/cooking-sessions", signal, { body });
      if (!signal?.aborted && session.id === body.session_id && session.recipe_id === body.recipe_id &&
          session.revision_id === body.revision_id && Array.isArray(session.actions)) {
        started = { session, expires: Date.now() + 30000 };
      }
      return session;
    },
    openCooking: async (id: string, signal: AbortSignal) => {
      // Let React's discarded Strict Mode effect abort before consuming the handoff.
      await Promise.resolve();
      signal.throwIfAborted();
      const pending = started;
      started = undefined;
      if (pending && pending.session.id === id && pending.expires > Date.now()) return pending.session;
      return request<CookingSession>("/cooking-sessions/" + segment(id),
        AbortSignal.any([signal, AbortSignal.timeout(25000)]));
    },
    cookingSession: (id: string, signal?: AbortSignal, quantityScale = 1) =>
      request<CookingSession>("/cooking-sessions/" + segment(id) +
        (quantityScale === 1 ? "" : "?quantity_scale=" + quantityScale), signal),
    observeCooking: (id: string, body: ObservationRequest, signal?: AbortSignal) =>
      request<CookingSession>("/cooking-sessions/" + segment(id) + "/observations", signal, { body }),
    observeCamera: (id: string, body: CameraRequest, signal?: AbortSignal) =>
      request<CookingSession>("/cooking-sessions/" + segment(id) + "/camera-observations", signal, { body }),
    playback: (id: string, revision: string, signal?: AbortSignal, evidence?: string) =>
      request<Playback>("/media/download-url", signal, {
        body: { recipe_id: id, revision_id: revision, ...(evidence ? { evidence_id: evidence } : {}) },
      }),
  };
}

export type Api = ReturnType<typeof createApi>;

export function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : "Check your connection and try again.";
}
