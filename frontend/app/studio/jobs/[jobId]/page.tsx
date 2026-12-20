"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../../../../components/session";
import { Empty, JobFailure, Notice, PageHeading, stageName, label } from "../../../../components/ui";
import { ApiError, errorMessage } from "../../../../lib/api";
import type { JobDetail } from "../../../../lib/contracts";
import { useLoad } from "../../../../lib/use-load";
import { isActive, watchJob } from "../../../../lib/workflow";

export default function JobPage() {
  const { jobId } = useParams<{ jobId: string }>();
  return <JobView key={jobId} jobId={jobId} />;
}

function JobView({ jobId }: { jobId: string }) {
  const api = useApi();
  const [job, setJob] = useState<JobDetail>();
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [busy, setBusy] = useState(false);
  const health = useLoad(useCallback((signal: AbortSignal) => api.health(signal), [api]));
  const ai = health.data;
  const [externalAiConsent, setExternalAiConsent] = useState(false);
  const action = useRef<AbortController | null>(null);

  useEffect(() => {
    if (busy) return;
    return watchJob((signal) => api.job(jobId, signal), setJob, (failure) => setError(errorMessage(failure)));
  }, [api, jobId, refresh, busy]);
  useEffect(() => () => action.current?.abort(), []);

  const [inspect, setInspect] = useState(false);
  const extractionReady = inspect && !!job?.extraction_available && !isActive(job);
  const loadExtraction = useCallback((signal: AbortSignal) =>
    extractionReady ? api.extraction(jobId, signal) : Promise.resolve(null),
  [api, jobId, extractionReady]);

  const extraction = useLoad(loadExtraction);
  async function start(retry: boolean) {
    if (action.current || !ai || (ai.ai_provider === "gemini" && !externalAiConsent)) return;
    const controller = new AbortController();
    action.current = controller;
    setBusy(true);
    setError("");
    setActionError("");
    try {
      const result = await api.start(jobId, retry, controller.signal, externalAiConsent);
      if (!controller.signal.aborted) setJob(result);
    } catch (failure) {
      if (!controller.signal.aborted) setActionError(errorMessage(failure) +
        (failure instanceof ApiError && failure.retryAfter ? " Try again in " + failure.retryAfter + " seconds." : ""));
    } finally {
      action.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <div className="page-stack">
    <PageHeading eyebrow="Recipe Studio" title={job && !isActive(job) ? "Video review" : "Processing your video"} />
    {error && <div className="stack"><Notice error>{error}</Notice>
      <button onClick={() => { setError(""); setRefresh((value) => value + 1); }}>Check status again</button></div>}
    {actionError && <Notice error>{actionError}</Notice>}
    {!job && !error && <Notice>Loading processing status…</Notice>}
    {job && <section className="panel stack">
      <div aria-live="polite"><p className="eyebrow">Attempt {job.attempt}</p><h2>{stageName(job.stage)}</h2></div>
      {job.status === "failed" && <JobFailure job={job} />}
      {(job.status === "queued" || job.retryable) && health.error !== undefined && <><Notice error>Unable to check processing settings. Please retry before uploading.</Notice>
          <button onClick={health.reload}>Retry settings</button></>}
        {(job.status === "queued" || job.retryable) && ai?.ai_provider === "gemini" && <label className="consent-box">
        <input type="checkbox" checked={externalAiConsent} onChange={(event) => setExternalAiConsent(event.target.checked)} />
        I authorize Google Gemini ({ai.ai_model}) to process selected video frames and recipe transcript for this job. I understand Google’s unpaid service may use prompts and responses to improve its products and may have human review. I confirm I am authorized to share this content and it contains no sensitive, confidential, or personal information.
      </label>}
      {job.retryable && ["partial", "invalid_output", "validation_blocked"].includes(job.error_code ?? "") &&
        <Notice>Retry uses the saved evidence and only repeats knowledge extraction and validation. The previous draft is preserved until a replacement passes validation or needs expert clarification.</Notice>}
      {(job.status === "queued" || job.retryable) &&
        <button className="primary" disabled={busy || !ai || (ai?.ai_provider === "gemini" && !externalAiConsent)} onClick={() => start(job.status === "failed")}>
          {busy ? "Starting…" : job.retryable ? (["partial", "invalid_output", "validation_blocked"].includes(job.error_code ?? "") ? "Retry extraction only" : "Retry processing") : "Start processing"}
        </button>}
      {isActive(job) && <progress aria-label="Processing video" />}
      <details><summary>Stage history</summary>
        <ol className="timeline">{job.stages.map((stage, index) => <li key={stage + index}>
          {stageName(stage)}{stage === "failed" && index < job.stages.length - 1 && <small> · Previous attempt</small>}
        </li>)}</ol>
      </details>
      {job.draft_available &&
        <Link className="primary" href={"/studio/recipes/" + encodeURIComponent(job.id)}>Open extraction draft</Link>}
    </section>}
    {job?.extraction_available && !isActive(job) && <section className="panel stack">
      <details onToggle={event => setInspect(event.currentTarget.open)}><summary>Processing details</summary>
      <h2>Extraction checkpoint</h2>
      {extraction.loading && <Notice>Loading extraction…</Notice>}
      {extraction.error !== undefined && <><Notice error>{errorMessage(extraction.error)}</Notice><button onClick={extraction.reload}>Retry loading extraction</button></>}
      {extraction.data && <>
        <p className="muted">Status · {label(extraction.data.status)}</p>
        {extraction.data.issue && <p>{extraction.data.issue}</p>}
        {extraction.data.claims.length ? <ul className="text-list">{extraction.data.claims.map((claim) =>
          <li key={claim.id}>{claim.source_text}</li>)}</ul> : <Empty>No extracted claims are available.</Empty>}
      </>}
      </details>
    </section>}
  </div>;
}
