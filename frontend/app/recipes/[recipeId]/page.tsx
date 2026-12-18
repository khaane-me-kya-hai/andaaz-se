"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useRef, useState } from "react";
import { EvidenceList, OriginalVideo, type SeekRequest } from "../../../components/evidence";
import { useApi } from "../../../components/session";
import { Empty, Notice, PageHeading, dateLabel, label } from "../../../components/ui";
import { ApiError, errorMessage } from "../../../lib/api";
import type { Claim } from "../../../lib/contracts";
import { useLoad } from "../../../lib/use-load";
import { evidenceTime } from "../../../lib/workflow";

function QuantityText({ claim }: { claim: Claim }) {
  const quantity = claim.quantity;
  if (!quantity?.amount) return <span>{quantity?.source_text ?? claim.source_text}</span>;
  const amount = [quantity.amount, quantity.unit].filter(Boolean).join(" ");
  const original = quantity.source_text ?? claim.source_text;
  return <span>{quantity.qualifier === "approximate" && "About "}{amount}{amount !== original && <> · “{original}”</>}</span>;
}

export default function RecipeOverview() {
  const { recipeId } = useParams<{ recipeId: string }>();
  const api = useApi();
  const [seek, setSeek] = useState<SeekRequest | null>(null);
  const reference = useRef<HTMLDivElement>(null);
  const load = useCallback(async (signal: AbortSignal) => {
    for (let attempt = 0; attempt < 2; attempt++) {
      const recipe = await api.published(recipeId, signal);
      const [instructions, graph, evidence] = await Promise.all([
        api.instructions(recipeId, signal), api.graph(recipeId, recipe.revision_id, signal),
        api.evidence(recipeId, recipe.revision_id, signal),
      ]);
      if (instructions.revision_id === recipe.revision_id) return { recipe, instructions, graph, evidence };
    }
    throw new ApiError(409, "The published recipe changed while loading. Refresh to open the current revision.");
  }, [api, recipeId]);
  const { data, error, loading, reload } = useLoad(load);

  function selectEvidence(seconds: number) {
    setSeek({ seconds });
    reference.current?.scrollIntoView({ block: "nearest" });
  }

  if (loading) return <Notice>Opening the published recipe…</Notice>;
  if (!data) return <div className="stack">
    <Notice error>{errorMessage(error)}</Notice><button onClick={reload}>Retry recipe</button><Link href="/">Family cookbook</Link>
  </div>;

  const { recipe, graph, instructions, evidence } = data;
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

  function claimList(ids: string[]) {
    return ids.flatMap((id) => { const claim = lookup.get(id); return claim ? [claim.source_text] : []; }).join(" · ");
  }

  return <div className="page-stack">
    <Link href="/">← Family cookbook</Link>
    <PageHeading eyebrow="Published · Private family recipe" title={recipe.title}>
      <p>Added {dateLabel(recipe.published_at)}</p>
    </PageHeading>
    <div className="editor-grid overview-grid">
      <div className="stack">
        <section className="panel stack">
          <h2>Ingredients</h2>
          {ingredients.length ? <ul className="ingredient-list">{ingredients.map((ingredient) => {
            const measures = quantities(ingredient.id);
            return <li key={ingredient.id}><strong>{ingredient.source_text}</strong>
              <div>{measures.length ? measures.map((claim) => <p key={claim.id}><QuantityText claim={claim} /></p>) :
                <span className="muted">Quantity unspecified</span>}</div></li>;
          })}</ul> : <Empty>No ingredients were documented.</Empty>}
          {!!utensils.length && <><h3>Utensils</h3><ul className="text-list">{utensils.map((claim) => <li key={claim.id}>{claim.source_text}</li>)}</ul></>}
        </section>
        <section className="stack">
          <h2>Cooking instructions</h2>
          {instructions.actions.length ? <ol className="steps">{instructions.actions.map(({ claim, checkpoint_ids, prerequisites, parallel_action_ids }, index) => {
            const seconds = claim.start_seconds ?? claim.evidence.find((item) => item.start_seconds !== null &&
              item.source_kind !== "human" && item.source_kind !== "external")?.start_seconds ?? null;
            const conditions = claimList([...prerequisites.precondition_ids, ...prerequisites.conditional_ids]);
            return <li key={claim.id} className="panel stack">
              <div><span className="eyebrow">Step {index + 1}</span><h3>{claim.source_text}</h3></div>
              {seconds !== null && <button className="timestamp" onClick={() => selectEvidence(seconds)}>Watch step · {evidenceTime(seconds)}</button>}
              {!!prerequisites.action_ids.length && <p><strong>After</strong> · {claimList(prerequisites.action_ids)}</p>}
              {conditions && <p><strong>Conditions</strong> · {conditions}</p>}
              {!!parallel_action_ids.length && <p><strong>Can run alongside</strong> · {claimList(parallel_action_ids)}</p>}
              {!!checkpoint_ids.length && <div className="inset"><strong>Cooking checkpoints</strong>
                {checkpoint_ids.map((id) => {
                  const cue = lookup.get(id);
                  return cue && <div key={id} className="stack compact">
                    <p>{cue.source_text}{["unobservable", "unresolved"].includes(cue.basis) && " · " + label(cue.basis)}</p>
                    {!!cue.evidence.length && <EvidenceList evidence={cue.evidence} onSeek={selectEvidence} />}
                  </div>;
                })}
              </div>}
              {!!claim.evidence.length && <EvidenceList evidence={claim.evidence} onSeek={selectEvidence} />}
            </li>;
          })}</ol> : <Empty>No cooking instructions were documented.</Empty>}
        </section>
        {checkpoints.some((claim) => !linkedCheckpoints.has(claim.id)) && <section className="panel stack">
          <h2>Cooking checkpoints</h2>
          <ul className="text-list">{checkpoints.filter((claim) => !linkedCheckpoints.has(claim.id)).map((claim) =>
            <li key={claim.id}>{claim.source_text}<EvidenceList evidence={claim.evidence} onSeek={selectEvidence} /></li>)}</ul>
        </section>}
        {!!confirmed.length && <section className="panel stack">
          <h2>Confirmed by an expert</h2>
          <ul className="text-list">{confirmed.map((claim) => <li key={claim.id}>{claim.source_text}
            <EvidenceList evidence={claim.evidence.filter((item) => item.source_kind === "human")} onSeek={selectEvidence} /></li>)}</ul>
        </section>}
        {(!!uncertain.length || !!graph.unresolved_candidates.length) && <section className="panel stack">
          <h2>Uncertain or unobservable details</h2>
          <ul className="text-list">{uncertain.map((claim) => <li key={claim.id}>{claim.source_text} · {label(claim.basis)}
            <EvidenceList evidence={claim.evidence} onSeek={selectEvidence} /></li>)}
            {graph.unresolved_candidates.map((candidate) => <li key={candidate.aligned_event_id}>{candidate.reason}
              {!!candidate.evidence.length && <EvidenceList evidence={candidate.evidence} onSeek={selectEvidence} />}</li>)}</ul>
        </section>}
      </div>
      <div className="stack editor-aside" ref={reference}>
        <OriginalVideo key={recipe.recipe_id + recipe.revision_id} recipeId={recipeId} revision={recipe.revision_id} seek={seek} />
        <details className="panel compact"><summary>Source evidence ({evidence.length})</summary>
          <EvidenceList evidence={evidence.map((item) => item.reference)} onSeek={selectEvidence} />
        </details>
        <nav className="panel stack" aria-label="Recipe tools">
          <h2>Recipe tools</h2>
          <div className="future-tools">{["Andaaz Translator", "CookSync", "Recipe Relay"].map((name) =>
            <button key={name} type="button" disabled>{name}<small>Unavailable</small></button>)}</div>
        </nav>
      </div>
    </div>
  </div>;
}
