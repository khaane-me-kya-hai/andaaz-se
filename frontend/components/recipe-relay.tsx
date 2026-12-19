"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import type { CookingSession } from "../lib/cooksync";
import { useLoad } from "../lib/use-load";
import { errorMessage } from "../lib/api";
import { useApi } from "./session";
import { Notice } from "./ui";

export function ReproductionSummary({ session }: { session: CookingSession }) {
  const completed = session.actions.filter(a => a.phase === "completed");
  const pending = session.actions.filter(a => session.pending_required_action_ids.includes(a.id));
  const checks = session.actions.flatMap(a => a.checkpoints);
  const unknown = checks.filter(c => !c.confirmed && c.required);
  const corrections = session.events.filter(e => e.observation.source === "manual_correction");
  const camera = session.events.filter(e => e.observation.source === "camera");
  const deviations = session.camera_assessments.filter(a => a.status === "possible_deviation");
  return <section className="panel stack" aria-label="Reproduction summary">
    <p className="eyebrow">Private cooking record</p>
    <h2>How this cook went</h2>
    <p>{completed.length} actions confirmed · {checks.filter(c => c.confirmed).length} of {checks.length} checkpoints confirmed</p>
    {completed.length > 0 && <p>{completed.map(a => a.text).join(" · ")}</p>}
    {pending.length > 0 && <p>Required actions still unconfirmed · {pending.map(a => a.text).join(" · ")}</p>}
    {unknown.length > 0 && <p>Open checks · {unknown.map(c => c.text).join(" · ")}</p>}
    <p>{corrections.length} manual corrections · {Object.keys(session.invalidated).length} records excluded from progress</p>
    <p>{camera.length} camera observations · {deviations.length} possible deviations</p>
    {deviations.map((a, i) => <p key={i}>{a.reason}</p>)}
    <p className="muted">Camera suggestions alone never confirm a step. Unconfirmed steps may still have happened.</p>
    {session.translation.target && <p>Selected utensil · {session.translation.target.name}</p>}
    <RecipeRelay recipeId={session.recipe_id} revision={session.revision_id} session={session} />
  </section>;
}

export function RecipeRelay({ recipeId, revision, session }: {
  recipeId: string; revision: string; session?: CookingSession;
}) {
  const api = useApi();
  const load = useCallback((signal: AbortSignal) => api.relay(recipeId, signal), [api, recipeId, revision]);
  const { data, error, reload } = useLoad(load);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const [sent, setSent] = useState(false);
  async function save(work: () => Promise<unknown>, proposal = false) {
    if (busy) return;
    setBusy(true); setFailure("");
    try {
      await work();
      if (proposal) setSent(true);
      reload();
    } catch (reason) { setFailure(errorMessage(reason)); }
    finally { setBusy(false); }
  }
  const current = data?.current && data.revision_id === revision && (!session || data.publication_id === session.publication_id);
  return <details className="panel stack">
    <summary>Recipe Relay</summary>
    {error !== undefined && <Notice error>{errorMessage(error)}</Notice>}
    {failure && <Notice error>{failure}</Notice>}
    {data && <>
      <p>Suggestions are {data.enabled ? "open" : "closed"} for this publication. Only the owner and existing invited reviewers can see proposals.</p>
      {data.owner && data.revision_id === revision && <button type="button" disabled={busy || (!current && !data.enabled)}
        onClick={() => save(() => api.inviteRelay(recipeId, data.publication_id, data.version, !data.enabled))}>
        {data.enabled ? "Close suggestions" : "Allow suggestions from invited reviewers"}
      </button>}
      <p className="muted">Closing stops new proposals. Existing reviews stay in Recipe Studio. This does not change video access.</p>
      {!current && <p>This revision is no longer accepting changes.</p>}
      {sent && <Notice>Suggestion sent for independent review. The published recipe is unchanged.</Notice>}
      {current && data.enabled && !sent && (session ? <form className="stack" onSubmit={event => {
        event.preventDefault();
        const fields = new FormData(event.currentTarget);
        if (fields.get("consent") !== "on") return;
        void save(() => api.proposeRelay(recipeId, {
          session_id: session.id, publication_id: data.publication_id, claim_id: String(fields.get("claim")),
          text: String(fields.get("text")).trim(), reason: String(fields.get("reason")).trim(), consent: true,
        }), true);
      }}>
        <label>Original detail<select name="claim" required defaultValue="">
          <option value="" disabled>Choose a detail</option>
          {data.choices.map(c => <option key={c.id} value={c.id}>{c.kind} · {c.text}</option>)}
        </select></label>
        <label>Proposed replacement<input name="text" required maxLength={600} /></label>
        <label>What did you observe?<textarea name="reason" required maxLength={600} /></label>
        <label><input type="checkbox" name="consent" required /> Share my identity, session outcome, proposal and reason with this recipe’s review team.</label>
        <button className="primary" disabled={busy}>Send suggestion for review</button>
      </form> : <p>Finish a CookSync session to suggest a change.</p>)}
    </>}
    <Link href={"/studio/recipes/" + encodeURIComponent(recipeId)}>Review changes in Recipe Studio</Link>
    <button type="button" disabled={busy} onClick={reload}>Refresh Relay</button>
  </details>;
}
