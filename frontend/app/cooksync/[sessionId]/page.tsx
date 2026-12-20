"use client";

import { ReproductionSummary } from "../../../components/recipe-relay";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { CookAction } from "../../../components/cook-action";
import { CookSyncCamera } from "../../../components/cooksync-camera";
import { OriginalVideo, type SeekRequest } from "../../../components/evidence";
import { RecipeQuestion } from "../../../components/recipe-question";
import { useApi } from "../../../components/session";
import { Empty, Notice } from "../../../components/ui";
import { ApiError, errorMessage } from "../../../lib/api";
import {
  conditionLabels, eventDescription, selectCookingAction, type ActionState, type CookingSession,
  type ObservationRequest, type SessionObservation,
} from "../../../lib/cooksync";
import { formatMeasurement, adaptationReasons } from "../../../lib/translation";
import { actionPlayback } from "../../../lib/video";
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

  const [feedbackTarget, setFeedbackTarget] = useState<HTMLDivElement | null>(null);
  const [mediaView, setMediaView] = useState<"original" | "camera">("original");
  const [wholeRecording, setWholeRecording] = useState(false);
  const [ending, setEnding] = useState(false);
  const actions = session?.actions ?? [];
  const active = actions.filter(item => item.phase === "active");
  const available = actions.filter(item => item.phase === "available");
  const focused = session?.can_complete ? undefined : selectCookingAction(actions, selected, session?.status);
  const reference = focused?.reference;
  const playback = actionPlayback(reference);
  const start = playback?.seconds;
  const end = playback?.endSeconds;
  const bounded = start != null && end != null && end > start;
  const cooking = session?.status === "cooking";
  useEffect(() => {
    setWholeRecording(false);
    setSeek(start == null ? null : { seconds: start, endSeconds: end, play: !!cooking && follow && bounded });
  }, [focused?.id, focused?.run_id, start, end, follow, bounded]);

  function playReference(item: ActionState, play = false) {
    setSelected(item.id);
    setWholeRecording(false);
    const clip = actionPlayback(item.reference);
    if (clip) setSeek({ ...clip, play });
    setMediaView("original");
    referencePanel.current?.scrollIntoView({ block: "nearest" });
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
    setWholeRecording(true);
    setMediaView("original");
    setSeek({ seconds, play: true });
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

  const currentNumber = focused ? actions.findIndex(item => item.id === focused.id) + 1 : null;
  const alternatives = available.filter(item => item.id !== focused?.id);
  const requiredConditions = new Set(focused ? [...focused.prerequisites.precondition_ids, ...focused.prerequisites.conditional_ids] : []);
  const requiredStates = new Set(focused?.prerequisites.input_state_ids ?? []);
  const conditionControls = (items: typeof session.conditions) => items.map(condition => <div className="stack" key={condition.id}>
    <p><strong>{condition.text}</strong> · {conditionLabels[condition.value]}</p>
    <div className="button-row">{(["met", "not_met", "unknown"] as const).map(value => <button type="button" key={value}
      disabled={!editable} onClick={() => submit({ source: "manual_confirmation", value: { kind: "condition", condition_id: condition.id, value } })}>
      Mark {conditionLabels[value].toLowerCase()}</button>)}</div>
  </div>);
  const stateControls = (items: typeof session.ingredients) => items.map(item => <div className="stack" key={item.id}>
    <p><strong>{item.text}</strong> · {item.confirmed_state_id ? names.get(item.confirmed_state_id) : "State unknown"}</p>
    {!item.confirmed_state_id && <div className="button-row">{item.states.map(state => <button key={state.id} disabled={!editable}
      onClick={() => submit({ source: "manual_confirmation", value: { kind: "ingredient_state", state_id: state.id } })}>Confirm {state.text}</button>)}</div>}
  </div>);
  const stepIngredients = session.ingredients.filter(item => focused?.ingredient_ids.includes(item.id));
  const amounts = (id: string) => session.translation.measurements.filter(item => item.ingredient_id === id);

  return <div className="page-stack cook cook-companion">
    <header className="cook-header stack">
      <div className="cook-topline">
        <Link href={"/recipes/" + encodeURIComponent(session.recipe_id)}>← Recipe Overview</Link>
        <span className="eyebrow">CookSync · Family cooking, together</span>
        {open && <div className="button-row">
          <button disabled={busy} onClick={() => control(session.status === "paused" ? "resume" : "pause")}>{session.status === "paused" ? "Resume cooking" : "Pause cooking"}</button>
          {!session.can_complete && <button className="quiet" disabled>Finish session</button>}
          <button className="quiet" disabled={busy} onClick={() => setEnding(true)}>End cooking</button>
        </div>}
      </div>
      <div className="cook-title-row"><h1>{session.title}</h1>
        <div className="cook-count"><strong>{currentNumber ? `Step ${currentNumber} of ${actions.length}` : statuses[session.status]}</strong>
          <span>{finished.length} of {actions.length} steps confirmed</span></div>
      </div>
      {!!actions.length && <progress aria-label="Completed steps" value={finished.length} max={actions.length} />}
      <span className="cook-session-status" role="status">{statuses[session.status]} · Progress changes only when you confirm</span>
      <h2 className="sr-only">{statuses[session.status]}</h2>
      {actions.some(item => item.prerequisites.conditional_ids.length > 0) && <small className="muted">Step numbers show the recorded order. Conditional branches apply only when their conditions are confirmed.</small>}
      {busy && <Notice>Saving cooking progress…</Notice>}
      {failure && <Notice error>{failure}</Notice>}
      {ending && <div className="inset stack" role="group" aria-label="End cooking confirmation">
        <p>End this cooking session? Your confirmed progress will be saved in the summary.</p>
        <div className="button-row"><button disabled={busy} onClick={() => { setEnding(false); void control("abandon"); }}>End session early</button><button onClick={() => setEnding(false)}>Keep cooking</button></div>
      </div>}
    </header>
    {!open && <ReproductionSummary key={session.id} session={session} />}
    {focused && open && <a className="cook-current-glance" href="#current-cooking-step"><span className="eyebrow">Step {currentNumber} · {focused.phase === "active" ? "Cooking now" : "Up next"}</span><strong>{focused.text}</strong><span aria-hidden="true">↓</span></a>}
    <nav className="cook-media-tabs button-row" aria-label="Kitchen views">
      <button aria-pressed={mediaView === "original"} onClick={() => setMediaView("original")}>Original</button>
      <button aria-pressed={mediaView === "camera"} onClick={() => setMediaView("camera")}>Camera</button>
    </nav>
    <div className={"cook-media-grid media-" + mediaView} ref={referencePanel}>
      <div className="cook-media-panel original-panel stack">
        <div className="media-heading"><span className="eyebrow">Original recipe</span><span className="muted">The family recording · original voice</span></div>
        <OriginalVideo recipeId={session.recipe_id} revision={session.revision_id} seek={seek} compact paused={!cooking} follow={follow && bounded && !wholeRecording} />
        <div className="button-row">
          <button disabled={!reference} onClick={() => focused && playReference(focused, true)}>Replay current step</button>
          <button aria-pressed={wholeRecording} onClick={() => { setWholeRecording(true); setSeek({ seconds: 0, play: false }); }}>View complete recording</button>
          {wholeRecording && <button disabled={!reference} onClick={() => focused && playReference(focused, false)}>Return to current step</button>}
        </div>
        <label className="check"><input type="checkbox" checked={follow} disabled={!cooking} onChange={event => setFollow(event.target.checked)} /> Follow steps with original audio</label>
        <p className="muted playback-hint">{!reference ? "No timestamp for this step. Use the full recording or follow the written instruction."
          : !bounded ? "Only a start timestamp is recorded. Play and pause manually; no bounded clip is available."
          : wholeRecording ? "Browsing the complete recording. Cooking progress stays unchanged."
          : "Playback pauses at the step boundary. Press Play if your browser asks; cook at your own pace."}</p>
      </div>
      <CookSyncCamera api={api} session={session} focus={focused} feedbackTarget={feedbackTarget} onUpdate={updateCameraSession} onShowReference={seekTo} />
    </div>
    {open && <section id="current-cooking-step" className="stack current-step-region" aria-label="Current cooking step">
      {active.length > 1 && <div className="button-row" aria-label="Cooking in parallel">{active.map(item => <button key={item.id}
        aria-pressed={focused?.id === item.id} onClick={() => setSelected(item.id)}>{item.text}</button>)}</div>}
      {focused ? (active.length ? active : [focused]).map(item => <div className="cook-current-action" key={item.run_id ?? item.id} hidden={item.id !== focused.id}>
        <CookAction action={item} names={names} editable={editable}
        stepLabel={`Step ${actions.findIndex(action => action.id === item.id) + 1} · ${item.phase === "active" ? "Cooking now" : item.phase === "available" ? "Ready to begin" : "Complete these first"}`}
        onObserve={submit} onReference={playReference} onSeek={seekTo}>
        {item.id === focused.id && <>
        {!!stepIngredients.length && <ul className="current-ingredients" aria-label="Ingredients for this step">{stepIngredients.map(item => <li key={item.id}>
          <strong>{item.text}</strong><span>{amounts(item.id).map(quantity => quantity.adapted ? formatMeasurement(quantity.adapted, true) : quantity.original).join(" · ") || "Quantity unspecified"}</span>
        </li>)}</ul>}
        <div ref={setFeedbackTarget} className="step-camera-feedback" />
        {focused.blockers.length > 0 && <div className="prerequisite-controls stack" aria-label="Required checks">
          {conditionControls(session.conditions.filter(item => requiredConditions.has(item.id)))}
          {stateControls(session.ingredients.filter(item => item.states.some(state => requiredStates.has(state.id))))}
          {focused.prerequisites.action_ids.filter(id => !actions.some(item => item.id === id && item.completed_count > 0)).map(id => <p key={id}>Complete {names.get(id)} first.</p>)}
        </div>}
        </>}
      </CookAction></div>) : <Notice>All required steps are confirmed. Finish your session when you are ready.</Notice>}
      {!focused && <div ref={setFeedbackTarget} />}
      {session.can_complete && <div className="cook-finish inset stack"><p>Your required steps are confirmed. Ready to save this cook?</p>
        <button className="primary" disabled={busy} onClick={() => control("complete")}>Finish session</button></div>}
      {!session.can_complete && <p className="muted">Finish is available after required steps are confirmed.</p>}
      {!!alternatives.length && <details className="cook-secondary"><summary>Other available steps ({alternatives.length})</summary>
        <p className="muted">These can be started separately. Changing focus never confirms progress.</p>
        {alternatives.map(item => <div className="stack" key={item.id}><button disabled={!!active.length} onClick={() => setSelected(item.id)}>Focus · {item.text}</button>{card(item)}</div>)}
      </details>}
    </section>}
    <RecipeQuestion recipeId={session.recipe_id} revisionId={session.revision_id} sessionId={sessionId} quantityScale={quantityScale} onSeek={seekTo} compact />
    <div className="cook-secondary-list stack">
      <details className="cook-secondary"><summary>All recipe steps ({actions.length})</summary><ol className="cook-step-list">{actions.map((item, index) => <li key={item.id}>
        <span className="step-num">{index + 1}</span><div><strong>{item.text}</strong><p>{item.phase === "active" ? "Cooking now" : item.phase === "completed" ? "Confirmed by you" : item.phase === "blocked" ? "Complete prerequisites first" : "Available"}</p></div>
        {item.phase === "active" || (!active.length && item.phase === "available") ? <button onClick={() => setSelected(item.id)}>Focus step</button> : null}
        {item.can_repeat && <button disabled={!editable} onClick={() => submit({ source: "manual_confirmation", value: { kind: "start_action", action_id: item.id } })}>Repeat this step</button>}
      </li>)}</ol></details>
      <details className="cook-secondary"><summary>Ingredients and quantities</summary>
        <div className="stack">
          {session.translation.target && <p>Using {session.translation.target.name} · {session.translation.target.capacity} {session.translation.target.unit}</p>}
          <label>Scale confirmed quantities<select aria-label="Scale confirmed quantities" value={quantityScale} disabled={scaleBusy || busy}
            onChange={event => void changeQuantityScale(Number(event.target.value))}>{[0.5, 1, 2, 3, 4].map(value => <option key={value} value={value}>{value}×</option>)}</select></label>
          <p className="muted">Only confirmed amounts are scaled. Qualitative and unresolved amounts stay as recorded.</p>
          {scaleBusy && <Notice>Updating confirmed quantities…</Notice>}{scaleFailure && <Notice error>{scaleFailure}</Notice>}
          {quantityScale !== 1 && <p>Confirmed quantities · {quantityScale}×</p>}
          {session.ingredients.map(item => <div className="stack" key={item.id}><h3>{item.text}</h3>{!amounts(item.id).length && <p>Quantity unspecified</p>}
            {amounts(item.id).map(quantity => <div key={quantity.claim_id}><p>Original · {quantity.original}</p>{quantity.standard && <p>Standard · {formatMeasurement(quantity.standard)}</p>}
              {quantity.adapted && <p>Adapted · {formatMeasurement(quantity.adapted, true)}</p>}{quantity.reason && <p className="muted">{adaptationReasons[quantity.reason]}</p>}</div>)}</div>)}
        </div>
      </details>
      <details className="cook-secondary"><summary>Conditions and ingredient states</summary><div className="stack">
        {conditionControls(session.conditions)}{stateControls(session.ingredients.filter(item => item.states.length))}
      </div></details>
      {!!blocked.length && <details className="cook-secondary"><summary>Blocked steps ({blocked.length})</summary>{blocked.map(card)}</details>}
      {!!finished.length && <details className="cook-secondary"><summary>Completed steps ({finished.length})</summary>{finished.map(card)}</details>}
      <details className="cook-secondary"><summary>Cooking history</summary><div className="stack">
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
          {canCorrect && <details><summary>Correct progress</summary>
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
      </div></details>
    </div>
  </div>;
}
