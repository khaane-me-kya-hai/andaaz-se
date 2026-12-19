"use client";

import { useState } from "react";
import { errorMessage } from "../lib/api";
import { useApi } from "./session";
import { Notice } from "./ui";

type Answer = {
  status: "answered" | "insufficient_evidence" | "clarification_required";
  answer: string;
  revision_id: string;
  citations: { claim_id: string; attribution: string; evidence: {
    id: string; source_kind: string; start_seconds: number | null; end_seconds: number | null; excerpt: string | null;
  } }[];
};
export function RecipeQuestion({ recipeId, revisionId, sessionId, onSeek }: {
  recipeId: string; revisionId: string; sessionId?: string; onSeek: (seconds: number) => void;
}) {
  const api = useApi();
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<Answer>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function ask(event: React.FormEvent) {
    event.preventDefault();
    if (busy || !question.trim()) return;
    setBusy(true); setError(""); setAnswer(undefined);
    try { setAnswer(await api.askRecipe(recipeId, {
      question: question.trim(), revision_id: revisionId, ...(sessionId ? { session_id: sessionId } : {}),
    })); } catch (failure) { setError(errorMessage(failure)); }
    finally { setBusy(false); }
  }
  return <section className="panel stack" aria-label="Ask about this recipe">
    <h2>Ask about this recipe</h2>
    <form className="stack" onSubmit={ask}>
      <label htmlFor={"recipe-question-" + recipeId}>Ask in English, Hindi, or Hinglish</label>
      <input id={"recipe-question-" + recipeId} value={question} maxLength={500}
        onChange={event => setQuestion(event.target.value)} placeholder="How much salt did she add?" />
      <button type="submit" disabled={busy || !question.trim()}>{busy ? "Checking recipe evidence…" : "Ask"}</button>
    </form>
    {error && <Notice error>{error}</Notice>}
    {answer && <div aria-live="polite" className="stack">
      <p>{answer.answer}</p>
      {!!answer.citations.length && <ul className="evidence-list">{answer.citations.map(item => <li key={item.claim_id + item.evidence.id}>
        {item.evidence.start_seconds !== null && item.evidence.source_kind !== "human" && item.evidence.source_kind !== "external"
          ? <button type="button" className="timestamp" onClick={() => onSeek(item.evidence.start_seconds!)}>Watch source</button>
          : <span className="eyebrow">{item.attribution}</span>}
        <span>{item.evidence.excerpt ?? item.attribution}</span>
      </li>)}</ul>}
    </div>}
  </section>;
}
