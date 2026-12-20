"use client";

import { RecipeRelay } from "../../../components/recipe-relay";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useRef, useState } from "react";
import { EvidenceList, SourceNotes, OriginalVideo, type SeekRequest } from "../../../components/evidence";
import { RecipeQuestion } from "../../../components/recipe-question";
import { useApi } from "../../../components/session";
import { RecipeMeasurements } from "../../../components/translator";
import { Empty, Notice, PageHeading, SuggestedAmount, dateLabel, label } from "../../../components/ui";
import { ApiError, errorMessage } from "../../../lib/api";
import { displayTitle, needsObject, quantityTips, stepText } from "../../../lib/workflow";
import type { SuggestionState } from "../../../lib/contracts";
import { useLoad } from "../../../lib/use-load";


export default function RecipeOverview() {
  const { recipeId } = useParams<{ recipeId: string }>();
  const api = useApi();
  const [generated, setGenerated] = useState<{ revision: string; state: SuggestionState | null }>();
  const [hindi, setHindi] = useState(false);
  const [original, setOriginal] = useState(false);
  const [showReview, setShowReview] = useState(false);
  const [sources, setSources] = useState(false);
  const [seek, setSeek] = useState<SeekRequest | null>(null);
  const reference = useRef<HTMLDivElement>(null);
  const load = useCallback(async (signal: AbortSignal) => {
    for (let attempt = 0; attempt < 2; attempt++) {
      const instructions = await api.instructions(recipeId, signal);
      if (instructions.reader) return { instructions, recipe: instructions.reader.recipe, graph: instructions.reader };
      // Older API versions omit the compact reader projection.
      const recipe = await api.published(recipeId, signal);
      const graph = await api.graph(recipeId, recipe.revision_id, signal);
      if (instructions.revision_id === recipe.revision_id) return { recipe, instructions, graph };
    }
    throw new ApiError(409, "The published recipe changed while loading. Refresh to open the current revision.");
  }, [api, recipeId]);
  const { data, error, loading, reload } = useLoad(load);

  const revision = data?.recipe.revision_id;
  const sourcesQuery = useLoad(useCallback((signal: AbortSignal) =>
    sources && revision ? api.evidence(recipeId, revision, signal) : Promise.resolve([]),
  [api, recipeId, revision, sources]));

  function selectEvidence(seconds: number) {
    setSeek({ seconds });
    reference.current?.scrollIntoView({ block: "nearest" });
  }

  if (loading) return <Notice>Opening the published recipe…</Notice>;
  if (!data) return <div className="stack">
    <Notice error>{errorMessage(error)}</Notice><button onClick={reload}>Retry recipe</button><Link href="/">Family cookbook</Link>
  </div>;

  const { recipe, graph, instructions } = data;
  const claims = graph.nodes.flatMap((node) => node.type === "claim" ? [node.claim] : []);
  const lookup = new Map(claims.map((claim) => [claim.id, claim]));
  const ingredients = claims.filter((claim) => claim.kind === "ingredient");
  const utensils = claims.filter((claim) => claim.kind === "utensil");
  const uncertain = claims.filter((claim) => ["unresolved", "unobservable"].includes(claim.basis));
  const checkpoints = claims.filter((claim) => claim.kind === "checkpoint");
  const linkedCheckpoints = new Set(instructions.actions.flatMap((action) => action.checkpoint_ids));
  const confirmed = claims.filter((claim) => claim.evidence.some((item) => item.source_kind === "human"));
  const quantities = (id: string) => graph.edges.filter((edge) => edge.source === "claim:" + id && edge.relation === "has_quantity")
    .flatMap((edge) => { const claim = lookup.get(edge.target.slice("claim:".length)); return claim ? [claim] : []; });

  const rows = ingredients.map(claim => ({ claim, quantities: quantities(claim.id) }));
  const suggestions = generated?.revision === recipe.revision_id ? generated.state : instructions.reader?.suggestions;
  const tips = quantityTips(suggestions);

  function claimList(ids: string[]) {
    return ids.flatMap((id) => { const claim = lookup.get(id); return claim ? [claim.source_text] : []; }).join(" · ");
  }

  return <div className="page-stack recipe-reader">
    <div className="method-head">
      <Link href="/">← {hindi ? "परिवार की रसोई" : "Family cookbook"}</Link>
      <button aria-label="Switch recipe controls between Hindi and English" onClick={() => setHindi(!hindi)}>
        {hindi ? "English" : "हिन्दी"}
      </button>
    </div>
    <PageHeading eyebrow={hindi ? "परिवार की निजी रेसिपी" : "Published · Private family recipe"} title={displayTitle(recipe.title)}>
      <p>{instructions.actions.length} {hindi ? "चरण" : instructions.actions.length === 1 ? "step" : "steps"} · {hindi ? "जोड़ा गया" : "Added"} {dateLabel(recipe.published_at)}</p>
    </PageHeading>
    <nav className="reader-nav" aria-label="Recipe shortcuts">
      <Link className="primary" href={"/cooksync/start/" + encodeURIComponent(recipeId)}>{hindi ? "बनाना शुरू करें" : "Start cooking"}</Link>
      <a href="#method">{hindi ? "विधि" : "Steps"}</a><a href="#recording">{hindi ? "वीडियो" : "Video"}</a><a href="#ask">{hindi ? "पूछें" : "Ask"}</a>
    </nav>
    <div className="editor-grid overview-grid">
      <div className="stack">
        {suggestions && <QuantityRequest key={recipe.revision_id} state={suggestions}
          recipeId={recipeId} revision={recipe.revision_id} hindi={hindi}
          onResult={state => setGenerated({ revision: recipe.revision_id, state })}
          onRefresh={() => { setGenerated(undefined); reload(); }} />}
        <RecipeMeasurements key={recipe.recipe_id + recipe.revision_id} recipe={recipe}
          hindi={hindi} mentions={instructions.step_ingredients} ingredients={rows} tips={tips}
          utensils={utensils} onSeek={selectEvidence} onReloadRecipe={reload} />
        <section id="method" className="stack">
          <div className="method-head"><h2>{hindi ? "बनाने की विधि" : "Cooking instructions"}</h2>
            <button aria-pressed={original} onClick={() => setOriginal(!original)}>{original ? (hindi ? "संक्षिप्त विधि" : "Show short steps") : (hindi ? "मूल शब्द" : "Cook’s words")}</button>
          </div>
          {instructions.actions.length ? <ol className="steps">{instructions.actions.map(({ claim, checkpoint_ids, prerequisites, parallel_action_ids }, index) => {
            const seconds = claim.start_seconds ?? claim.evidence.find((item) => item.start_seconds !== null &&
              item.source_kind !== "human" && item.source_kind !== "external")?.start_seconds ?? null;
            const conditions = claimList([...prerequisites.precondition_ids, ...prerequisites.conditional_ids]);
            return <li key={claim.id} id={"step-" + claim.id} className="method-step">
              <span className="step-num" aria-label={"Step " + (index + 1)}>{index + 1}</span>
              <h3>{original ? claim.source_text : stepText(claim.source_text)}</h3>
              {seconds !== null && <button className="watch" aria-label={(hindi ? "चरण देखें " : "Watch step ") + (index + 1)}
                onClick={() => selectEvidence(seconds)}>▶ {hindi ? "वीडियो देखें" : "Watch step"}</button>}
              {!original && tips.filter(tip => tip.actionId === claim.id).map(tip =>
                <SuggestedAmount key={tip.name} tip={tip} language={hindi ? "hi" : "en"} />)}
              {(needsObject(claim.source_text) || ["unresolved", "unobservable"].includes(claim.basis)) &&
                <p className="notice">{needsObject(claim.source_text) ? "What goes in here? Check with the cook." : "Check this step with the cook."}</p>}
              {!!prerequisites.action_ids.length && <p><strong>After</strong> · {claimList(prerequisites.action_ids)}</p>}
              {conditions && <p><strong>Conditions</strong> · {conditions}</p>}
              {!!parallel_action_ids.length && <p><strong>Can run alongside</strong> · {claimList(parallel_action_ids)}</p>}
              {!!checkpoint_ids.length && <div className="inset"><strong>Cooking checkpoints</strong>
                {checkpoint_ids.map((id) => {
                  const cue = lookup.get(id);
                  return cue && <div key={id} className="stack compact">
                    <p>{cue.source_text}{["unobservable", "unresolved"].includes(cue.basis) && " · " + label(cue.basis)}</p>
                    {!!cue.evidence.length && <SourceNotes evidence={cue.evidence} onSeek={selectEvidence} />}
                  </div>;
                })}
              </div>}
              {!!claim.evidence.length && <SourceNotes evidence={claim.evidence} onSeek={selectEvidence} />}
            </li>;
          })}</ol> : <Empty>No cooking instructions were documented.</Empty>}
        </section>
        {checkpoints.some((claim) => !linkedCheckpoints.has(claim.id)) && <section className="panel stack">
          <h2>Cooking checkpoints</h2>
          <ul className="text-list">{checkpoints.filter((claim) => !linkedCheckpoints.has(claim.id)).map((claim) =>
            <li key={claim.id}>{claim.source_text}<SourceNotes evidence={claim.evidence} onSeek={selectEvidence} /></li>)}</ul>
        </section>}
        {!!confirmed.length && <section className="panel stack">
          <h2>Confirmed by an expert</h2>
          <ul className="text-list">{confirmed.map((claim) => <li key={claim.id}>{claim.source_text}
            <SourceNotes evidence={claim.evidence.filter((item) => item.source_kind === "human")} onSeek={selectEvidence} /></li>)}</ul>
        </section>}
        {(!!uncertain.length || !!graph.unresolved_candidates.length) && <details className="panel stack" onToggle={event => setShowReview(event.currentTarget.open)}>
          <summary>Details to check with the cook</summary>
          {showReview && <ul className="text-list">{uncertain.map((claim) => <li key={claim.id}>{claim.source_text} · {label(claim.basis)}
            <SourceNotes evidence={claim.evidence} onSeek={selectEvidence} /></li>)}
            {graph.unresolved_candidates.map((candidate) => <li key={candidate.aligned_event_id}>{candidate.reason}
              {!!candidate.evidence.length && <SourceNotes evidence={candidate.evidence} onSeek={selectEvidence} />}</li>)}</ul>}
        </details>}
      </div>
      <div className="stack editor-aside">
        <div ref={reference} id="recording">
          <OriginalVideo key={recipe.recipe_id + recipe.revision_id} recipeId={recipeId} revision={recipe.revision_id} seek={seek} />
        </div>
        <div id="ask"><RecipeQuestion tips={tips} ingredient={tips[0]?.name ?? ingredients[0]?.source_text} recipeId={recipeId} revisionId={recipe.revision_id} onSeek={selectEvidence} /></div>
        <RecipeRelay key={recipe.revision_id} recipeId={recipeId} revision={recipe.revision_id} />
        <details className="panel compact" onToggle={event => setSources(event.currentTarget.open)}>
          <summary>Recording sources</summary>
          {sources && sourcesQuery.loading && <Notice>Loading sources…</Notice>}
          {sources && sourcesQuery.error !== undefined && <button onClick={sourcesQuery.reload}>Retry loading sources</button>}
          {sources && sourcesQuery.data && <EvidenceList evidence={sourcesQuery.data.map(item => item.reference)} onSeek={selectEvidence} />}
        </details>
      </div>
    </div>
  </div>;
}

function QuantityRequest({ state, recipeId, revision, hindi, onResult, onRefresh }: {
  state: SuggestionState; recipeId: string; revision: string; hindi: boolean;
  onResult: (state: SuggestionState | null) => void; onRefresh: () => void;
}) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [consent, setConsent] = useState(false);
  const [useGemini, setUseGemini] = useState(false);
  const alternate = state.status === "failed" && state.provider === "bedrock" && state.gemini_retry_model;
  const model = useGemini && alternate ? alternate : state.model_id;
  const external = state.provider === "gemini" || Boolean(useGemini && alternate);
  if (state.status === "ready") return state.batch?.estimates.length ? null :
    <Notice>No reliable starting amounts were suggested. Please check with the cook.</Notice>;
  if (state.status === "pending" || state.status === "unavailable") return <div className="inset stack">
    <p>{state.status === "pending" ? "AI estimates are being prepared." : "Unable to load saved estimates."}</p>
    <button onClick={onRefresh}>Check again</button>
  </div>;
  async function request() {
    if (busy || (external && !consent)) return;
    setBusy(true);
    setError("");
    try {
      onResult(await api.suggestQuantities(recipeId, revision, external ? "gemini" : state.provider, model));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setBusy(false);
      setConsent(false);
      setUseGemini(false);
    }
  }
  return <div className="inset stack">
    <strong>{hindi ? "मात्रा की जानकारी अधूरी है" : "Missing amounts"} · {state.missing.map(item => item.name).join(", ")}</strong>
    {state.status === "failed" && !busy && <Notice error>{state.failure ??
      "The previous request failed before a reason was saved. Your original measurements are unchanged."}</Notice>}
    {alternate && <label>Retry with
      <select disabled={busy} value={useGemini ? "gemini" : "bedrock"} onChange={event => {
        setUseGemini(event.target.value === "gemini");
        setConsent(false);
      }}>
        <option value="bedrock">Amazon Bedrock · {state.model_id}</option>
        <option value="gemini">Google Gemini · {alternate}</option>
      </select>
    </label>}
    <small>One {external ? "Gemini" : "Bedrock"} request uses the recipe title, ingredients and steps. Estimates are saved separately for this version. Provider charges may apply.</small>
    {external && <label className="consent-box">
      <input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)} />
      I authorize Google Gemini ({model}) to process this recipe text. I can share it and it contains no sensitive or personal information. Unpaid requests may be reviewed and used to improve Google products.
    </label>}
    {error && <Notice error>{error}</Notice>}
    <button disabled={busy || (external && !consent)} onClick={request}>
      {busy ? "Estimating…" : hindi ? "AI से मात्रा सुझाएँ" : state.status === "failed" ? "Retry estimates" : "Suggest missing amounts"}
    </button>
  </div>;
}
