"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { StudioActivity } from "../../components/studio-activity";
import { Capture } from "../../components/capture";
import { useApi } from "../../components/session";
import { Empty, Notice, PageHeading } from "../../components/ui";
import { errorMessage } from "../../lib/api";

export default function Studio() {
  const api = useApi();
  const router = useRouter();
  const [file, setFile] = useState<File>();
  const [preview, setPreview] = useState("");
  const [phase, setPhase] = useState("");
  const [error, setError] = useState("");
  const [captureBusy, setCaptureBusy] = useState(false);
  const [stored, setStored] = useState<string>();
  const [ai, setAi] = useState<{ ai_provider: "bedrock" | "gemini"; ai_model: string }>();
  const [externalAiConsent, setExternalAiConsent] = useState(false);
  const action = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!file) return;
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  useEffect(() => () => action.current?.abort(), []);
  useEffect(() => {
    const controller = new AbortController();
    api.health(controller.signal).then(setAi).catch((failure) => setError(errorMessage(failure)));
    return () => controller.abort();
  }, [api]);

  function select(video: File) {
    setFile(video);
    setPreview("");
    setStored(undefined);
    setExternalAiConsent(false);
    setError("");
  }

  async function upload() {
    if (!file || action.current) return;
    const controller = new AbortController();
    action.current = controller;
    setError("");
    try {
      setPhase(stored ? "Confirming the uploaded video…" : "Preparing your video…");
      const job = stored ? await api.confirm(stored, controller.signal)
        : await api.upload(file, controller.signal, setPhase, setStored);
      setPhase("Starting processing…");
      try {
        await api.start(job.id, false, controller.signal, externalAiConsent);
      } catch (failure) {
        if (!controller.signal.aborted) {
          setError("Your upload is confirmed. " + errorMessage(failure));
          return;
        }
      }
      if (!controller.signal.aborted) router.push("/studio/jobs/" + encodeURIComponent(job.id));
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorMessage(failure));
    } finally {
      if (!controller.signal.aborted) setPhase("");
      action.current = null;
    }
  }

  return <div className="page-stack">
    <PageHeading eyebrow="Recipe Studio" title="Preserve a family recipe">
      <p>Choose a cooking video or record the cook. Keep the original voice and footage with the recipe.</p>
    </PageHeading>
    <div className="editor-grid">
      <section className="panel stack">
        <h2>Add a cooking video</h2>
        <label>Choose a video<input type="file" accept=".mp4,.m4v,.mov,.webm,.mkv"
          disabled={!!phase || captureBusy} onChange={(event) => { const video = event.target.files?.[0]; if (video) select(video); }} /></label>
        <Capture disabled={!!phase} onBusy={setCaptureBusy} onFile={(recording) => { if (!action.current) select(recording); }} />
        <p className="muted">Videos are stored privately with your cookbook.</p>
        {ai?.ai_provider === "gemini" && <label className="consent-box">
          <input type="checkbox" checked={externalAiConsent} onChange={(event) => setExternalAiConsent(event.target.checked)} />
          I authorize Google Gemini ({ai.ai_model}) to process selected video frames and recipe transcript for this job. I understand Google’s unpaid service may use prompts and responses to improve its products and may have human review. I confirm I am authorized to share this content and it contains no sensitive, confidential, or personal information.
        </label>}
        <button className="primary" onClick={upload} disabled={!file || !!phase || captureBusy}>
          {stored ? "Resume processing setup" : "Upload and start processing"}
        </button>
        {phase && <Notice>{phase}</Notice>}
        {error && <Notice error>{error}</Notice>}
      </section>
      <section className="stack">
        <h2>Video preview</h2>
        {preview ? <>
          <video className="video" src={preview} controls playsInline preload="metadata" aria-label="Selected video preview" />
          <p className="muted">{file?.name}</p>
        </> : <Empty>Choose or record a video to preview it here.</Empty>}
      </section>
    </div>
    <div id="activity"><StudioActivity /></div>
  </div>;
}
