"use client";

import { ReproductionSummary } from "../../../components/recipe-relay";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { CookAction } from "../../../components/cook-action";
import { CookSyncCamera } from "../../../components/cooksync-camera";
import { SourceNotes, OriginalVideo, type SeekRequest } from "../../../components/evidence";
import { RecipeQuestion } from "../../../components/recipe-question";
import { useApi } from "../../../components/session";
import { Empty, Notice, PageHeading } from "../../../components/ui";
import { ApiError, errorMessage } from "../../../lib/api";
import {
  conditionLabels, eventDescription, type ActionState, type ConditionValue, type CookingSession,
  type ObservationRequest, type SessionObservation,
} from "../../../lib/cooksync";
import { formatMeasurement, adaptationReasons } from "../../../lib/translation";
import { useLoad } from "../../../lib/use-load";

export default function CookingPage() {
  const { sessionId } = useParams<{ sessionId: string }>();
  return <Session key={sessionId} sessionId={sessionId} />;
}

const statuses: Record<CookingSession["status"], string> = {
  cooking: "Cooking", paused: "Paused", completed: "Session completed", abandoned: "Session ended early",
};

function Session({ sessionId }: { sessionId: string }) {
  const api = useApi();
  const load = useCallback((signal: AbortSignal) => api.cookingSession(sessionId, signal), [api, sessionId]);
  const query = useLoad(load);
  const [updated, setUpdated] = useState<CookingSession>();
  const { data, error, loading } = query;
  const session = updated && (!data || updated.version >= data.version) ? updated : data;
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const [seek, setSeek] = useState<SeekRequest | null>(null);
  const [selected, setSelected] = useState<string>();
  const quantityScale = session?.translation.scale_factor ?? 1;
  const [follow, setFollow] = useState(false);
  const scaleRequest = useRef(0);
  const accept = useCallback((next: CookingSession) => {
    setUpdated(previous => previous && previous.version > next.version ? previous : next);
  }, []);
  const [scaleBusy, setScaleBusy] = useState(false);
  const [scaleFailure, setScaleFailure] = useState("");
  const referencePanel = useRef<HTMLDivElement>(null);
  const action = useRef<AbortController | null>(null);
  const retry = useRef<ObservationRequest | null>(null);
  useEffect(() => () => action.current?.abort(), []);

  const actions = session?.actions ?? [];
  const active = actions.filter((item) => item.phase === "active");
  const available = actions.filter((item) => item.phase === "available");
  const choices = follow && active.length ? active : [...active, ...available];
  const referenceAction = choices.find(item => item.id === selected && item.reference)
    ?? choices.find(item => item.reference);
  const reference = referenceAction?.reference;
  const start = reference?.start_seconds;
  const end = reference?.end_seconds;
  const bounded = start != null && end != null && end > start;
  const cooking = session?.status === "cooking";
  const explicitPlay = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!cooking || start == null) {
      setSeek(null);
      return;
    }
    const requested = explicitPlay.current === referenceAction?.id && explicitPlay.current != null;
    explicitPlay.current = undefined;
    setSeek({ seconds: start, endSeconds: end ?? undefined, play: requested || (follow && bounded) });
  }, [referenceAction?.id, referenceAction?.run_id, start, end, follow, bounded, cooking]);

  function playReference(action: ActionState, play = false) {
    explicitPlay.current = play && action.id !== referenceAction?.id ? action.id : undefined;
    setSelected(action.id);
    if (!play) setFollow(false);
    if (action.reference?.start_seconds != null) {
      setSeek({
        seconds: action.reference.start_seconds,
        endSeconds: action.reference.end_seconds ?? undefined,
        play,
      });
      referencePanel.current?.scrollIntoView({ block: "nearest" });
    }
  }

  async function changeQuantityScale(next: number) {
    if (!session || busy || scaleBusy) return;
    const request = ++scaleRequest.current;
    setScaleBusy(true);
    setScaleFailure("");
    try {
      const value = await api.cookingSession(sessionId, undefined, next);
      if (request === scaleRequest.current) accept(value);
    } catch (problem) {
      setScaleFailure(errorMessage(problem));
    } finally {
      setScaleBusy(false);
    }
  }

  function seekTo(seconds: number) {
    setSeek({ seconds });
    referencePanel.current?.scrollIntoView({ block: "nearest" });
  }

  async function submit(observation: SessionObservation) {
    if (!session || action.current || scaleBusy) return;
    const command = retry.current && JSON.stringify(retry.current.observation) === JSON.stringify(observation)
      ? retry.current : { event_id: crypto.randomUUID(), version: session.version, observation };
    retry.current = command;
    const controller = new AbortController();
    action.current = controller;
    setFailure("");
    setBusy(true);
    try {
      const result = await api.observeCooking(sessionId, command, controller.signal);
      if (!controller.signal.aborted) {
        retry.current = null;
        if (quantityScale === 1) accept(result);
        else {
          try { accept(await api.cookingSession(sessionId, controller.signal, quantityScale)); }
          catch { accept(result); setScaleFailure("Progress saved. Showing original amounts because scaling failed."); }
        }
      }
    } catch (problem) {
      if (!controller.signal.aborted) {
        setFailure(errorMessage(problem));
        if (problem instanceof ApiError && [404, 409].includes(problem.status)) {
          retry.current = null;
          setUpdated(undefined);
          query.reload();
        }
      }
    } finally {
      action.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  if (!session) return <div className="stack">
    {failure && <Notice error>{failure}</Notice>}
    {loading && <Notice>Restoring your cooking session…</Notice>}
    {error !== undefined && <><Notice error>{errorMessage(error)}</Notice><button onClick={query.reload}>Retry session</button></>}
    <Link href="/">Family cookbook</Link>
  </div>;

  const editable = session.status === "cooking" && !busy;
  const open = session.status === "cooking" || session.status === "paused";
  const blocked = actions.filter((item) => item.phase === "blocked");
  const finished = actions.filter((item) => item.phase === "completed");
  const focus = active.length ? active : available;
  const focusIngredients = new Set(focus.flatMap((item) => item.ingredient_ids));
  const ingredients = session.ingredients.filter((item) => !focusIngredients.size || focusIngredients.has(item.id));
  const names = new Map([
    ...actions, ...actions.flatMap((item) => item.checkpoints), ...session.conditions,
    ...session.ingredients, ...session.ingredients.flatMap((item) => item.states),
  ].map(({ id, text }) => [id, text]));
  const control = (kind: "pause" | "resume" | "complete" | "abandon") =>
    submit({ source: "manual_confirmation", value: { kind } });
  const card = (item: ActionState) => <CookAction key={item.run_id ?? item.id} action={item} names={names}
    editable={editable} onObserve={submit} onReference={playReference} onSeek={seekTo} />;
  const updateCameraSession = (value: CookingSession) => {
    const request = scaleRequest.current;
    if (quantityScale === 1 || scaleBusy) accept(value);
    else void api.cookingSession(sessionId, undefined, quantityScale).then(next => {
      if (request === scaleRequest.current) accept(next);
    }).catch(() => {
      if (request === scaleRequest.current) {
        accept(value);
        setScaleFailure("Camera update saved. Showing original amounts because scaling failed.");
      }
    });
  };

  return <div className="page-stack cook">
    <Link href={"/recipes/" + encodeURIComponent(session.recipe_id)}>← Recipe Overview</Link>
    <PageHeading eyebrow="CookSync" title={session.title}>
      <p>{finished.length} of {actions.length} steps completed</p>
      {!!actions.length && <progress aria-label="Completed steps" value={finished.length} max={actions.length} />}
    </PageHeading>
    <div className="panel stack">
      <h2 aria-live="polite">{statuses[session.status]}</h2>
      {open && <div className="button-row">
        {session.camera_perception_enabled && <a className="primary" href="#camera-guidance">Camera guidance</a>}
        {session.status === "paused" ? <button disabled={busy} onClick={() => control("resume")}>Resume cooking</button> :
          <button disabled={busy} onClick={() => control("pause")}>Pause cooking</button>}
        <button className="primary" disabled={busy || !session.can_complete} onClick={() => control("complete")}>Finish session</button>
        <button disabled={busy} onClick={() => control("abandon")}>End session early</button>
      </div>}
      {open && !session.can_complete && <p className="muted">Finish your active and required actions to complete this session.</p>}
      {busy && <Notice>Saving cooking progress…</Notice>}
      {failure && <Notice error>{failure}</Notice>}
    </div>
    {!open && <ReproductionSummary key={session.id} session={session} />}
    <div className="editor-grid">
      <div className="stack">
        {!!active.length && <section className="stack">
          <h2>Cooking now</h2>
          {active.map(card)}
        </section>}
        {!!available.length && <section className="stack">
          <h2>{active.length ? "Also ready" : "Next step"}</h2>
          {available.map(card)}
        </section>}
        {!active.length && !available.length && open && !session.can_complete &&
          <Notice>Check the conditions and ingredient states below to continue.</Notice>}
        {!!session.conditions.length && <section className="panel stack">
          <h2>Conditions and branches</h2>
          {session.conditions.map((condition) => {
            const branches = actions.filter((item) => item.prerequisites.conditional_ids.includes(condition.id));
            return <div key={condition.id} className="inset stack">
              <h3>{condition.text}</h3>
              <p>Current status · {conditionLabels[condition.value]}</p>
              {!!branches.length && <p>When met · {branches.map((item) => item.text).join(" · ")}</p>}
              <div className="button-row">{(["met", "not_met", "unknown"] as const).map((value: ConditionValue) =>
                <button type="button" key={value} disabled={!editable} onClick={() => submit({
                  source: "manual_confirmation", value: { kind: "condition", condition_id: condition.id, value },
                })}>{value === "met" && branches.length ? "Confirm and enable branch" : "Mark " + conditionLabels[value].toLowerCase()}</button>)}</div>
            </div>;
          })}
        </section>}
        {session.ingredients.some((item) => item.states.length > 0) && <section className="panel stack">
          <h2>Ingredient states</h2>
          {session.ingredients.filter((item) => item.states.length).map((item) => <div className="stack" key={item.id}>
            <h3>{item.text}</h3>
            {item.confirmed_state_id ? <p>Confirmed · {names.get(item.confirmed_state_id)}</p> : <>
              <p>State unknown</p>
              <div className="button-row">{item.states.map((state) =>
                <button type="button" key={state.id} disabled={!editable} onClick={() => submit({
                  source: "manual_confirmation", value: { kind: "ingredient_state", state_id: state.id },
                })}>Confirm {state.text}</button>)}</div>
            </>}
          </div>)}
        </section>}
        {!!blocked.length && <details className="stack"><summary>Blocked actions ({blocked.length})</summary>{blocked.map(card)}</details>}
        {!!finished.length && <details className="stack"><summary>Completed actions ({finished.length})</summary>{finished.map(card)}</details>}
      </div>
      <div className="stack editor-aside" ref={referencePanel}>
        <div className="camera-reference-grid">
          <CookSyncCamera api={api} session={session} onUpdate={updateCameraSession} onShowReference={seekTo} />
          <div className="stack">
            <h2>Family reference</h2>
            {open && <label><input type="checkbox" checked={follow} disabled={!cooking}
              onChange={event => setFollow(event.target.checked)} /> Follow steps with original audio</label>}
            {follow && cooking && <p role="status">{bounded
              ? "Playback stops at the end of this step. Confirm progress when you’re ready."
              : "No timed clip for this step. Use the video controls to review it."}</p>}
            <OriginalVideo recipeId={session.recipe_id} revision={session.revision_id} seek={seek} />
          </div>
        </div>
        {reference?.start_seconds != null && <div className="panel stack">
          <button onClick={() => setSeek({
            seconds: reference.start_seconds!,
            endSeconds: reference.end_seconds ?? undefined,
            play: true,
          })}>Replay action reference</button>
          <SourceNotes evidence={reference.evidence} onSeek={seekTo} />
        </div>}
        <section className="panel stack">
          <h2>{focusIngredients.size ? "Ingredients for these actions" : "Recipe ingredients"}</h2>
          {session.translation.target && <p>Using {session.translation.target.name} · {session.translation.target.capacity} {session.translation.target.unit}</p>}
          <label>Scale confirmed quantities
            <select aria-label="Scale confirmed quantities" value={quantityScale} disabled={scaleBusy || busy}
              onChange={(event) => void changeQuantityScale(Number(event.target.value))}>
              {[0.5, 1, 2, 3, 4].map((value) => <option key={value} value={value}>{value}×</option>)}
            </select>
          </label>
          <p className="muted">Only confirmed numeric amounts are scaled. Source wording stays unchanged, and unconfirmed or qualitative amounts remain as recorded.</p>
          {scaleBusy && <Notice>Updating confirmed quantities…</Notice>}
          {scaleFailure && <Notice error>{scaleFailure}</Notice>}
          {session.translation.scale_factor !== 1 && <p>Confirmed quantities · {session.translation.scale_factor}×</p>}
          {!ingredients.length && <Empty>No ingredients were documented.</Empty>}
          {ingredients.map((item) => {
            const quantities = session.translation.measurements.filter((quantity) => quantity.ingredient_id === item.id);
            return <div key={item.id} className="stack">
              <h3>{item.text}</h3>
              {!quantities.length && <p className="muted">Quantity unspecified</p>}
              {quantities.map((quantity) => <div key={quantity.claim_id}>
                <p>Original · {quantity.original}</p>
                {quantity.standard && <p>Standard · {formatMeasurement(quantity.standard)}</p>}
                {quantity.adapted && <p>Adapted · {formatMeasurement(quantity.adapted, true)}</p>}
                {quantity.reason && <p className="muted">{adaptationReasons[quantity.reason]}</p>}
              </div>)}
            </div>;
          })}
        </section>
      </div>
    </div>
    <RecipeQuestion recipeId={session.recipe_id} revisionId={session.revision_id} sessionId={sessionId} quantityScale={quantityScale} onSeek={seekTo} />
    <section className="panel stack">
      <h2>Session history</h2>
      {!session.events.length && <Empty>Confirmed progress will appear here.</Empty>}
      {[...session.events].reverse().map((event) => {
        if (event.observation.source === "camera") return <article className="inset stack" key={event.id}>
          <p>{eventDescription(event, names)}</p>
          {event.observation.value.findings.map((finding, index) => <p key={index}>{finding.description} · unconfirmed</p>)}
          <time className="muted" dateTime={event.observed_at}>{new Date(event.observed_at).toLocaleTimeString()}</time>
        </article>;
        const value = event.observation.value;
        const canCorrect = open && event.observation.source === "manual_confirmation" &&
          !["pause", "resume", "complete", "abandon"].includes(value.kind) && !session.invalidated[event.id];
        return <article className="inset stack" key={event.id}>
          <p>{eventDescription(event, names)}</p>
          <time className="muted" dateTime={event.observed_at}>{new Date(event.observed_at).toLocaleTimeString()}</time>
          {session.invalidated[event.id] && <p>Removed from current progress · {session.invalidated[event.id]}</p>}
          {canCorrect && <details><summary>Correct observation</summary>
            <form className="stack" onSubmit={(form) => {
              form.preventDefault();
              const reason = String(new FormData(form.currentTarget).get("reason") ?? "").trim();
              if (reason) void submit({ source: "manual_correction", value: { kind: "correct", event_id: event.id, reason } });
            }}>
              <p>Retract this observation and record the corrected progress. Dependent observations are reevaluated.</p>
              <label>Reason for correction<input name="reason" required maxLength={240} /></label>
              <button disabled={busy}>Retract observation</button>
            </form>
          </details>}
        </article>;
      })}
    </section>
  </div>;
}
