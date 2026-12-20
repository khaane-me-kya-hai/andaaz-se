"use client";

import { useEffect, useState, type ReactNode } from "react";
import type { ActionState, SessionObservation } from "../lib/cooksync";
import { stepText } from "../lib/workflow";
import { SourceNotes } from "./evidence";

function StepTimer() {
  const [minutes, setMinutes] = useState("");
  const [deadline, setDeadline] = useState<number>();
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    if (!deadline) return;
    const tick = () => {
      const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
      setSeconds(remaining);
      if (!remaining) clearInterval(interval);
    };
    const interval = setInterval(tick, 500);
    tick();
    return () => clearInterval(interval);
  }, [deadline]);
  return <div className="button-row step-timer">
    {deadline ? <>
      {seconds ? <span role="timer">{Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}</span> :
        <strong role="status">Time’s up. Check the food.</strong>}
      <button onClick={() => setDeadline(undefined)}>Clear timer</button>
    </> : <>
      <input aria-label="Timer minutes" placeholder="Minutes" type="number" min="0.1" max="1440"
        value={minutes} onChange={event => setMinutes(event.target.value)} />
      <button disabled={!(Number(minutes) >= 0.1 && Number(minutes) <= 1440)} onClick={() => {
        setSeconds(Math.ceil(Number(minutes) * 60));
        setDeadline(Date.now() + Number(minutes) * 60000);
      }}>Start timer</button>
    </>}
  </div>;
}

export function CookAction({ action, names, editable, onObserve, onReference, onSeek, children, stepLabel }: {
  action: ActionState;
  children?: ReactNode;
  stepLabel?: string;
  names: Map<string, string>;
  editable: boolean;
  onObserve: (observation: SessionObservation) => void;
  onReference: (action: ActionState, play?: boolean) => void;
  onSeek: (seconds: number) => void;
}) {
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const groups = Object.entries(action.transition_groups);
  const transitionIds = groups.flatMap(([ingredient, options]) =>
    options.some((item) => item.claim_id === chosen[ingredient]) ? [chosen[ingredient]] : []);
  const missing = action.checkpoints.some((cue) => cue.required && !cue.confirmed);
  const confirm = (value: Extract<SessionObservation, { source: "manual_confirmation" }>["value"]) =>
    onObserve({ source: "manual_confirmation", value });

  return <article className={stepLabel ? "panel stack current-cooking-step" : "panel stack"}>
    {stepLabel && <p className="eyebrow">{stepLabel}</p>}
    <h3>{stepText(action.text)}</h3>
    {action.completed_count > 0 && <p className="muted">Completed {action.completed_count} {action.completed_count === 1 ? "time" : "times"}</p>}
    {!!action.parallel_action_ids.length &&
      <p>Can run alongside · {action.parallel_action_ids.map((id) => names.get(id)).join(" · ")}</p>}
    {!!action.prerequisites.conditional_ids.length &&
      <p>Branch · {action.prerequisites.conditional_ids.map((id) => names.get(id)).join(" · ")}</p>}
    {!!action.blockers.length && <ul className="text-list">{action.blockers.map((text, index) => <li key={index}>{text}</li>)}</ul>}
    {children}
    {action.phase === "active" && <>
      {!!action.checkpoints.length && <section className="stack">
        <h4>What to look for</h4>
        {action.checkpoints.map((cue) => <div className="inset stack" key={cue.id}>
          <p>{cue.text}</p>
          {cue.confirmed ? <p>Confirmed by you</p> : cue.required ?
            <button type="button" disabled={!editable} onClick={() => confirm({
              kind: "checkpoint", checkpoint_id: cue.id, action_id: action.id, run_id: action.run_id!,
            })}>Confirm checkpoint</button> :
            <p className="muted">Unresolved reference guidance</p>}
          {!!cue.evidence.length && <SourceNotes evidence={cue.evidence} onSeek={onSeek} />}
        </div>)}
      </section>}
      {groups.map(([ingredient, options]) => <label key={ingredient}>What does it look like now? · {names.get(ingredient)}
        <select disabled={!editable} value={chosen[ingredient] ?? ""} onChange={(event) =>
          setChosen({ ...chosen, [ingredient]: event.target.value })}>
          <option value="">Choose the observed outcome</option>
          {options.map((item) => <option key={item.claim_id} value={item.claim_id}>{names.get(item.resulting_state_id)}</option>)}
        </select>
      </label>)}
      <div className="button-row step-controls">
      <button type="button" disabled={!action.reference} onClick={() => onReference(action, true)}>Replay Step</button>
      <details><summary>Timer</summary><StepTimer /></details>
      <button type="button" className="primary" disabled={!editable || !!action.blockers.length || missing || transitionIds.length !== groups.length}
        onClick={() => confirm({ kind: "complete_action", action_id: action.id, run_id: action.run_id!, transition_ids: transitionIds })}>
        Confirm & Continue
      </button>
      </div>
      {(missing || transitionIds.length !== groups.length) && <p className="muted">Confirm the required checkpoints and choose the resulting ingredient state before continuing.</p>}
    </>}
    {action.phase === "available" && action.reference && <button type="button" onClick={() => onReference(action, false)}>
      Preview step reference
    </button>}
    {(action.phase === "available" || action.can_repeat) &&
      <button type="button" className="primary" disabled={!editable}
        onClick={() => confirm({ kind: "start_action", action_id: action.id })}>
        {action.can_repeat ? "Repeat this step" : "Start this step"}
      </button>}
  </article>;
}
