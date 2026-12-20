"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ClarificationCard } from "../../../../components/clarification";
import { needsObject, stepText } from "../../../../lib/workflow";
import { EvidenceList, OriginalVideo, type SeekRequest } from "../../../../components/evidence";
import { useApi } from "../../../../components/session";
import { SourceUtensilFields } from "../../../../components/translator";
import { Empty, Notice, PageHeading, label } from "../../../../components/ui";
import { ApiError, errorMessage } from "../../../../lib/api";
import type { Approval } from "../../../../lib/contracts";
import type { CalibrationRef } from "../../../../lib/translation";
import { useLoad } from "../../../../lib/use-load";
import { canRequestPublication } from "../../../../lib/workflow";

export default function DraftPage() {
  const { recipeId } = useParams<{ recipeId: string }>();
  return <DraftView key={recipeId} recipeId={recipeId} />;
}

function DraftView({ recipeId }: { recipeId: string }) {
  const api = useApi();
  const router = useRouter();
  const [seek, setSeek] = useState<SeekRequest | null>(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [title, setTitle] = useState("");
  const [approval, setApproval] = useState<Approval>();
  const [sources, setSources] = useState<{ revision: string; values: Record<string, CalibrationRef> }>();
  const operation = useRef<AbortController | null>(null);
  const reference = useRef<HTMLDivElement>(null);
  const load = useCallback(async (signal: AbortSignal) => {
    for (let attempt = 0; attempt < 2; attempt++) {
      const draft = await api.draft(recipeId, signal);
      const [recipes, cases] = await Promise.all([api.recipes(signal), api.cases(recipeId, signal)]);
      const recipe = recipes.find((item) => item.recipe_id === recipeId);
      if (recipe?.current_revision_id === draft.id) return { draft, recipe, cases };
    }
    throw new ApiError(409, "The draft changed while loading. Refresh to open the latest revision.");
  }, [api, recipeId]);

  const { data, error: loadError, loading, reload } = useLoad(load);
  useEffect(() => () => operation.current?.abort(), []);

  async function mutate(run: (signal: AbortSignal) => Promise<void>, refresh: boolean) {
    if (operation.current) return;
    const controller = new AbortController();
    operation.current = controller;
    setError("");
    setMessage("");
    setBusy(true);
    try {
      await run(controller.signal);
      if (!controller.signal.aborted && refresh) reload();
    } catch (failure) {
      if (!controller.signal.aborted) {
        if (failure instanceof ApiError && failure.status === 409) {
          setApproval(undefined);
          setSources(undefined);
          setError(errorMessage(failure) + " The latest draft and clarification history have been requested.");
          reload();
        } else setError(errorMessage(failure));
      }
    } finally {
      operation.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  function selectEvidence(seconds: number) {
    setSeek({ seconds });
    reference.current?.scrollIntoView({ block: "nearest" });
  }
  const overview = "/recipes/" + encodeURIComponent(recipeId);

  return <div className="page-stack">
    <PageHeading eyebrow="Recipe Studio · Draft" title="Review the recipe">
      <p>Compare the steps with the recording and ask the cook about missing details.</p>
    </PageHeading>
    {error && <Notice error>{error}</Notice>}
    {message && <Notice>{message}</Notice>}
    {loading && <Notice>Loading the latest draft and clarification history…</Notice>}
    {loadError !== undefined && <div className="stack"><Notice error>{errorMessage(loadError)}</Notice>
      <button onClick={reload}>Refresh draft</button></div>}
    {data && (() => {
      const { draft, recipe, cases } = data;
      const current = cases.filter((item) => item.revision_id === draft.id && ["pending", "answered", "approved"].includes(item.status));
      const historical = cases.filter((item) => !current.includes(item));
      const applicable = current.filter((item) => item.status === "approved" && item.submission?.answer.kind !== "unknown");
      const steps = draft.extraction.claims.filter(item => item.kind === "action")
        .sort((a,b) => (a.start_seconds ?? Infinity) - (b.start_seconds ?? Infinity));
      const eligible = canRequestPublication(recipe, draft, cases);
      const checked = approval?.revision_id === draft.id && eligible ? approval : undefined;
      const selectedSources = sources?.revision === draft.id ? sources.values : {};
      const sourceClaims = draft.extraction.claims.filter((claim) => claim.kind === "quantity" &&
        (claim.quantity?.amount !== null && claim.quantity?.amount !== undefined ||
          claim.evidence.some((ref) => ref.source_kind === "human" && ref.excerpt === claim.source_text)));
      return <div className="editor-grid">
        <div className="stack">
          <section className="panel stack">
            <p className="eyebrow">Recipe checks</p>
            <h2>{draft.parent_id ? "Revalidation" : "Validation"} · {label(draft.validation.status)}</h2>
            {!!steps.length && <details open>
              <summary>Preview {steps.length} cooking steps</summary>
              <ol className="draft-steps">{steps.map(item => <li key={item.id}>
                {stepText(item.source_text)}
                {needsObject(item.source_text) && <Notice>Check what should be added here.</Notice>}
              </li>)}</ol>
            </details>}
            {!!draft.step_ingredients?.length && <div className="inset">
              <h3>Check the ingredient list</h3>
              <p>These appear in the steps but have no separate ingredient entry.</p>
              <ul>{draft.step_ingredients.map(item => <li key={item.name}>{item.name} · {item.wording ?? "Ask the cook how much"}</li>)}</ul>
            </div>}
            <details><summary>Revision details</summary><code>{draft.id}</code></details>
            {draft.validation.processing_failures.map((failure, index) =>
              <Notice key={failure.error_type + index} error>{failure.message}</Notice>)}
            {draft.validation.issues.length ? <ul className="text-list">{draft.validation.issues.map((issue) =>
              <li key={issue.id}>
                <strong>{issue.severity === "error" || issue.requires_human_clarification ? "Blocking" : label(issue.severity)}</strong> · {issue.message}
                {issue.evidence.length > 0 && <EvidenceList evidence={issue.evidence} onSeek={selectEvidence} />}
              </li>)}</ul> : <p>No validation findings for this revision.</p>}
            {!!draft.corrections.length && <ul className="text-list">{draft.corrections.map((correction) =>
              <li key={correction.case_id}>Applied expert correction · {correction.changes.map(({ after }) => after.source_text).join(" · ")}</li>)}</ul>}
          </section>

          <section className="stack">
            <h2>Expert clarification</h2>
            {!current.length && <Empty>No open clarification cases on this revision.</Empty>}
            {current.map((item) => <ClarificationCard key={item.id + item.status} item={item} active disabled={busy}
              claims={draft.extraction.claims} onSeek={selectEvidence}
              reason={draft.validation.issues.filter((issue) => item.request.issue_ids.includes(issue.id)).map((issue) => issue.message).join(" ")}
              onAnswer={(answer, reason) => mutate(async (signal) => {
                await api.answer(recipeId, item.revision_id, item.id, answer, reason, signal);
                if (!signal.aborted) setMessage("Expert answer submitted for review.");
              }, true)}
              onReview={(approved, reason) => mutate(async (signal) => {
                await api.review(recipeId, item.revision_id, item.id, approved, reason, signal);
                if (!signal.aborted) setMessage(approved ? "Answer approved." : "Answer rejected. The question has reopened.");
              }, true)} />)}
            {applicable.length > 0 && (recipe.can_manage ? <button className="primary" disabled={busy} onClick={() => mutate(async (signal) => {
              const revised = await api.apply(recipeId, draft.id, applicable.slice(0, 100).map(({ id }) => id), signal);
              if (!signal.aborted) {
                setApproval(undefined);
                setMessage("Corrections applied. Revalidation " + label(revised.validation.status) + ".");
              }
            }, true)}>Apply approved corrections and revalidate</button> : <Notice>The recipe owner can apply the approved corrections.</Notice>)}
            {!!historical.length && <details className="stack">
              <summary>Clarification history ({historical.length})</summary>
              {historical.map((item) => <ClarificationCard key={item.id} item={item} active={false} disabled
                claims={[]} onSeek={selectEvidence} onAnswer={() => {}} onReview={() => {}} />)}
            </details>}
          </section>

          <section className="panel stack">
            <h2>Private publication</h2>
            <p>Publishing adds this revision to the private family cookbook.</p>
            {recipe.published?.revision_id === draft.id ? <Link href={overview}>Open the published recipe</Link> :
              !recipe.can_manage ? <p className="muted">Only the recipe owner can approve and publish this revision.</p> :
              !eligible && !current.length && draft.validation.status === "failed" ?
                <Notice>This revision is blocked. <Link href={"/studio/jobs/" + encodeURIComponent(recipeId)}>Check processing and retry options</Link></Notice> :
              !eligible ? <Notice>This revision is blocked. Complete expert review, apply any approved corrections, and resolve validation findings.</Notice> :
              <>
                <p>Check the ingredients and steps, then give the dish its full name before approving.</p>
                <form className="form-stack" onSubmit={(event) => {
                  event.preventDefault();
                  const name = title.trim() || recipe.published?.title;
                  if (!name) return;
                  void mutate(async (signal) => {
                    const receipt = await api.approve(recipeId, draft.id, name, signal,
                      Object.entries(selectedSources).map(([claim_id, calibration]) => ({ claim_id, ...calibration })));
                    if (!signal.aborted) {
                      setApproval(receipt);
                      setMessage("Publication approval recorded for this revision.");
                    }
                  }, false);
                }}><fieldset disabled={busy}>
                  <label>Recipe title<input value={title}
                    placeholder={recipe.published?.title ?? "Name of the finished dish"} onChange={(event) => { setTitle(event.target.value); setApproval(undefined); }}
                    maxLength={600} required={!recipe.published?.title} /></label>
                  {!!sourceClaims.length && <SourceUtensilFields claims={sourceClaims} values={selectedSources}
                    onChange={(values) => { setSources({ revision: draft.id, values }); setApproval(undefined); }} />}
                  <button disabled={!!checked}>{checked ? "Revision approved" : "Approve revision"}</button>
                </fieldset></form>
                <button className="primary" disabled={!checked || busy} onClick={() => {
                  if (!checked) return;
                  void mutate(async (signal) => {
                    await api.publish(recipeId, draft.id, checked.id, signal);
                    if (!signal.aborted) router.push(overview);
                  }, false);
                }}>Publish to family cookbook</button>
              </>}
          </section>
        </div>
        <div className="stack editor-aside" ref={reference}>
          <OriginalVideo key={draft.id} recipeId={recipeId} revision={draft.id} seek={seek} />
          <details className="panel compact">
            <summary>Extracted claims ({draft.extraction.claims.length})</summary>
            {draft.extraction.claims.length ? <ul className="text-list">
              {draft.extraction.claims.map((claim) => <li key={claim.id}>{claim.source_text} <small>· {label(claim.kind)}</small></li>)}
            </ul> : <Empty>No claims were extracted.</Empty>}
          </details>
        </div>
      </div>;
    })()}
  </div>;
}
