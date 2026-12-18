"use client";

import { useState, type FormEvent } from "react";
import { answerKinds, readExpertAnswer } from "../lib/answers";
import type { Claim, Clarification, ExpertAnswer } from "../lib/contracts";
import { EvidenceList } from "./evidence";
import { label } from "./ui";

type Props = {
  item: Clarification;
  claims: Claim[];
  reason?: string;
  active: boolean;
  disabled: boolean;
  onSeek: (seconds: number) => void;
  onAnswer: (answer: ExpertAnswer, reason: string) => void;
  onReview: (approved: boolean, reason: string) => void;
};

function ClaimSelect({ claims, name, title, placeholder, required, onChange }: {
  claims: Claim[]; name: string; title: string; placeholder: string; required?: boolean; onChange?: (id: string) => void;
}) {
  return <label>{title}<select name={name} required={required} onChange={(event) => onChange?.(event.target.value)}>
    <option value="">{placeholder}</option>
    {claims.map((claim) => <option key={claim.id} value={claim.id}>{claim.source_text}</option>)}
  </select></label>;
}

function AnswerForm({ item, claims, disabled, onAnswer }: Props) {
  const { request } = item;
  const kinds = answerKinds[request.expected_answer_type];
  const [kind, setKind] = useState<ExpertAnswer["kind"]>(kinds[0]);
  const [related, setRelated] = useState("");
  const typed = (type: Claim["kind"]) => claims.filter((claim) => claim.kind === type);
  const scoped = claims.filter((claim) => request.related_entity_ids.includes(claim.id));
  const condition = kind === "prerequisite" || kind === "conditional";
  const usesUtensil = kind === "utensil_usage";
  const action = condition || usesUtensil || kind === "action_order";

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const reason = String(data.get("reason") ?? "").trim();
    const answer = readExpertAnswer(data, kind);
    if (reason && (answer.kind === "unknown" || answer.text)) onAnswer(answer, reason);
  }

  return <form className="form-stack" onSubmit={submit}><fieldset disabled={disabled}>
    <label>Answer type<select value={kind} onChange={(event) => {
      setKind(event.target.value as ExpertAnswer["kind"]);
      setRelated("");
    }}>
      {[...kinds, "unknown"].map((item) => <option key={item} value={item}>{label(item)}</option>)}
    </select></label>
    {kind !== "unknown" && <>
      <label>{kind === "quantity" ? "Quantity in the cook’s own words" : "Corrected wording"}
        <input name="text" required maxLength={600} placeholder={kind === "quantity" ? "e.g. one katori" : undefined} />
      </label>
      {!!scoped.length && <ClaimSelect name="target" title="Claim to correct" claims={scoped} placeholder="Claim in the question" />}
      {action && <ClaimSelect name="action" title="Cooking action" claims={typed("action")} placeholder="Choose an action" required />}
      {kind === "action_order" && <ClaimSelect name="prerequisite" title="Action that must happen first" claims={typed("action")}
        placeholder="Choose an earlier action" required />}
      {kind === "ingredient_state" && <ClaimSelect name="ingredient" title="Ingredient" claims={typed("ingredient")}
        placeholder="Choose an ingredient" required />}
      {condition && <>
        <ClaimSelect name="condition" title="Condition" claims={typed("condition")} placeholder="Describe a new condition" onChange={setRelated} />
        {!related && <label>New condition<input name="newCondition" required maxLength={600} /></label>}
      </>}
      {usesUtensil && <>
        <ClaimSelect name="utensil" title="Utensil" claims={typed("utensil")} placeholder="Name a new utensil" onChange={setRelated} />
        {!related && <label>New utensil<input name="newUtensil" required maxLength={600} /></label>}
      </>}
    </>}
    <label>{kind === "unknown" ? "Why is the answer unknown?" : "Reason for the answer"}
      <input name="reason" required maxLength={600} />
    </label>
    <button className="primary">Submit expert answer</button>
  </fieldset></form>;
}

export function ClarificationCard(props: Props) {
  const { item, active, onSeek, onReview, disabled } = props;
  return <article className="panel stack">
    <div><p className="eyebrow">{label(item.status)} · Attempt {item.attempt}</p><h3>{item.request.question}</h3></div>
    <p><strong>Claim under review</strong> · {item.request.source_text}</p>
    {(item.request.context || props.reason) && <p><strong>Why this needs clarification</strong> · {item.request.context ?? props.reason}</p>}
    <p className="muted">Expected answer · {label(item.request.expected_answer_type)}</p>
    <EvidenceList evidence={item.request.evidence} onSeek={onSeek} />
    {item.submission && <div className="inset">
      <strong>Expert answer · {item.submission.expert_id}</strong>
      <p>{item.submission.answer.kind === "unknown" ? "Unknown · " + item.submission.answer.reason : item.submission.answer.text}</p>
      {item.submission.answer.kind !== "unknown" && <p className="muted">{item.submission.reason}</p>}
      {item.review && <p><strong>{item.review.approved ? "Approved" : "Rejected"} by {item.review.reviewer_id}</strong> · {item.review.reason}</p>}
      {item.resolved_after_revalidation !== null &&
        <p>{item.resolved_after_revalidation ? "Resolved after revalidation." : "Still unresolved after revalidation."}</p>}
    </div>}
    {active && item.status === "pending" && <AnswerForm {...props} />}
    {active && item.status === "answered" && <form className="form-stack" onSubmit={(event) => {
      event.preventDefault();
      const data = new FormData(event.currentTarget, (event.nativeEvent as SubmitEvent).submitter);
      const reason = String(data.get("reviewReason") ?? "").trim();
      if (reason) onReview(data.get("decision") === "approve", reason);
    }}><fieldset disabled={disabled}>
      <label>Reason for review<input name="reviewReason" required maxLength={600} /></label>
      {item.submission?.answer.kind === "unknown" && <p className="muted">An approved unknown answer records uncertainty. Reject it to reopen the question for a new answer.</p>}
      <div className="button-row">
        <button name="decision" value="approve">Approve answer</button>
        <button name="decision" value="reject">Reject answer</button>
      </div>
    </fieldset></form>}
  </article>;
}
