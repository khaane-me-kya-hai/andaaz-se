"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { errorMessage } from "../lib/api";
import { calibrationRef } from "../lib/translation";
import type { Calibration } from "../lib/translation";
import { useApi } from "./session";
import { tipForQuestion, type QuantityTip } from "../lib/workflow";
import { Notice, SuggestedAmount } from "./ui";

type Answer = {
  status: "answered" | "insufficient_evidence" | "clarification_required";
  answer: string;
  revision_id: string;
  language: "en" | "hi" | "hinglish";
  related_claim_ids: string[];
  session_event_ids: string[];
  citations: { claim_id: string; attribution: string; evidence: {
    id: string; source_kind: string; start_seconds: number | null; end_seconds: number | null; excerpt: string | null;
  } }[];
};
export function RecipeQuestion({ recipeId, revisionId, sessionId, quantityScale = 1, ingredient, tips = [], onSeek, compact = false }: {
  recipeId: string; revisionId: string; sessionId?: string; quantityScale?: number; ingredient?: string; tips?: QuantityTip[];
  onSeek: (seconds: number) => void; compact?: boolean;
}) {
  const api = useApi();
  const [submitted, setSubmitted] = useState("");
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<Answer>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [language, setLanguage] = useState<"auto" | "en" | "hi" | "hinglish">("auto");
  const [calibrations, setCalibrations] = useState<Calibration[]>([]);
  const [targetId, setTargetId] = useState("");
  const [relatedClaimId, setRelatedClaimId] = useState<string>();
  const active = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    active.current?.abort();
    setAnswer(undefined); setError(""); setRelatedClaimId(undefined); setBusy(false);
    void api.utensils(controller.signal).then(items => {
      if (!controller.signal.aborted) setCalibrations(items.filter(item => item.confirmed));
    }).catch(() => { if (!controller.signal.aborted) setCalibrations([]); });
    return () => { controller.abort(); active.current?.abort(); };
  }, [api, recipeId, revisionId, sessionId, quantityScale, targetId]);

  async function ask(event: FormEvent) {
    event.preventDefault();
    if (!question.trim()) return;
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    setSubmitted(question);
    setBusy(true); setError(""); setAnswer(undefined);
    try {
      const result = await api.askRecipe(recipeId, {
        question: question.trim(), revision_id: revisionId, ...(sessionId ? { session_id: sessionId } : {}),
        language, quantity_scale: quantityScale, ...(relatedClaimId ? { related_claim_id: relatedClaimId } : {}),
        ...(targetId ? { target_utensil: calibrationRef(calibrations.find(item => item.id === targetId)!) } : {}),
      }, controller.signal);
      if (!controller.signal.aborted) {
        setAnswer(result);
        setRelatedClaimId(result.related_claim_ids[0]);
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }
  const tip = answer && answer.status !== "answered" ? tipForQuestion(submitted, tips) : undefined;
  const suggestions = relatedClaimId
    ? ["Show me that part.", "And after that?", "What about double?"]
    : sessionId
      ? ["What should I do next?", "Have I missed anything?", "Show me that part."]
      : ingredient ? ["How much " + ingredient + "?", "When do I add " + ingredient + "?"]
      : [];
  const answerPreferences = <>
      <label htmlFor={"recipe-question-language-" + recipeId}>Answer language</label>
      <select id={"recipe-question-language-" + recipeId} value={language}
        onChange={event => setLanguage(event.target.value as typeof language)}>
        <option value="auto">Automatic</option><option value="en">English</option>
        <option value="hi">हिन्दी</option><option value="hinglish">Hinglish</option>
      </select>
      {!sessionId && !!calibrations.length && <label htmlFor={"recipe-question-utensil-" + recipeId}>
        Personal utensil for a supported volume conversion
        <select id={"recipe-question-utensil-" + recipeId} value={targetId} onChange={event => setTargetId(event.target.value)}>
          <option value="">No personal utensil</option>
          {calibrations.map(item => <option key={item.id} value={item.id}>{item.name} · {item.capacity} {item.unit}</option>)}
        </select>
      </label>}
  </>;
  return <section className={compact ? "panel stack cook-question" : "panel stack"} aria-label="Ask about this recipe">
    <h2>Ask about this recipe</h2>
    <form className="stack" onSubmit={ask}>
      <label htmlFor={"recipe-question-" + recipeId}>Ask in English, Hindi, or Hinglish</label>
      <input id={"recipe-question-" + recipeId} value={question} maxLength={500}
        onChange={event => setQuestion(event.target.value)} placeholder={ingredient ? "How much " + ingredient + "?" : "Ask about an ingredient or step"} />
      {compact ? <details><summary>Answer preferences</summary>{answerPreferences}</details> : answerPreferences}
      {!!suggestions.length && <div className="button-row" aria-label="Suggested recipe questions">{suggestions.map(item =>
        <button key={item} type="button" className="secondary" disabled={busy}
          onClick={() => setQuestion(item)}>{item}</button>)}</div>}
      <button type="submit" disabled={!question.trim()}>{busy ? "Checking recipe evidence…" : "Ask"}</button>
    </form>
    {error && <Notice error>{error}</Notice>}
    {answer && <div aria-live="polite" className="stack">
      {tip && <SuggestedAmount tip={tip} language={answer.language} />}
      <p>{answer.answer}</p>
      {!!answer.session_event_ids.length && <p className="muted">This answer uses {answer.session_event_ids.length} valid recorded session confirmation(s).</p>}
      {!!answer.citations.length && <ul className="evidence-list">{answer.citations.map(item => <li key={item.claim_id + item.evidence.id}>
        {item.evidence.start_seconds !== null && item.evidence.source_kind !== "human" && item.evidence.source_kind !== "external"
          ? <button type="button" className="timestamp" onClick={() => onSeek(item.evidence.start_seconds!)}>Watch source</button>
          : <span className="eyebrow">{item.attribution.replaceAll("_", " ")}</span>}
        <span>{item.evidence.excerpt ?? item.attribution}</span>
      </li>)}</ul>}
    </div>}
  </section>;
}
