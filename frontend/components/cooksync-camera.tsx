"use client";

import { useEffect, useRef, useState } from "react";
import type { Api } from "../lib/api";
import type { CookingSession } from "../lib/cooksync";
import { errorMessage } from "../lib/api";
import { downsampleGrayscale, frameDifferenceFraction, shouldSendFrame } from "../lib/frame-sampling";
import { Notice } from "./ui";

export function CookSyncCamera({ api, session, onUpdate, onShowReference }: { api: Api; session: CookingSession; onUpdate: (value: CookingSession) => void; onShowReference: (seconds: number) => void }) {
  const video = useRef<HTMLVideoElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const mounted = useRef(false);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);
  const sending = useRef(false);
  const prior = useRef<Uint8Array | null>(null);
  const lastSent = useRef(0);
  const [active, setActive] = useState(false);
  const [paused, setPaused] = useState(false);
  const [working, setWorking] = useState(false);
  const [consent, setConsent] = useState(false);
  const [message, setMessage] = useState("");
  const [failure, setFailure] = useState("");
  const allowed = session.camera_perception_enabled && consent && session.status === "cooking" &&
    session.camera_usage.frames_used < session.camera_max_frames &&
    session.camera_usage.requests_used < session.camera_max_requests &&
    session.camera_usage.output_tokens_reserved < session.camera_max_tokens;

  function stop() {
    if (timer.current) clearInterval(timer.current);
    timer.current = null;
    stream.current?.getTracks().forEach((track) => track.stop());
    stream.current = null;
    if (video.current) video.current.srcObject = null;
    setActive(false);
    setPaused(false);
  }
  function togglePause() {
    const next = !paused;
    stream.current?.getVideoTracks().forEach((track) => { track.enabled = !next; });
    setPaused(next);
  }
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; stop(); };
  }, []);

  async function start() {
    setFailure("");
    try {
      const input = await navigator.mediaDevices.getUserMedia({ audio: false, video: {
        facingMode: { ideal: "environment" }, width: { ideal: session.camera_max_width }, height: { ideal: session.camera_max_height },
      } });
      if (!mounted.current) { input.getTracks().forEach((track) => track.stop()); return; }
      stream.current = input;
      if (video.current) video.current.srcObject = input;
      setActive(true);
      setMessage("Camera is on. Use Check current frame for a progress check now.");
    } catch {
      if (mounted.current) setFailure("Camera access is unavailable or was denied. No microphone access is requested.");
    }
  }

  async function capture(force = false) {
    if (!allowed || !active || sending.current || !video.current || !canvas.current) return;
    const v = video.current, c = canvas.current;
    if (v.readyState < 2 || !v.videoWidth) return;
    c.width = Math.min(v.videoWidth, session.camera_max_width);
    c.height = Math.round(v.videoHeight * c.width / v.videoWidth);
    const ctx = c.getContext("2d", { willReadFrequently: true });
    if (!ctx) return;
    ctx.drawImage(v, 0, 0, c.width, c.height);
    const pixels = ctx.getImageData(0, 0, c.width, c.height).data;
    const sample = downsampleGrayscale(pixels, c.width, c.height);
    const diff = frameDifferenceFraction(sample, prior.current);
    const now = Date.now();
    prior.current = sample;
    if (!force && !shouldSendFrame(diff, lastSent.current, now)) return;
    sending.current = true;
    setWorking(true);
    setFailure("");
    try {
      const blob = await new Promise<Blob | null>((resolve) => c.toBlob(resolve, "image/jpeg", 0.62));
      if (!blob || blob.size > session.camera_max_image_bytes) throw new Error("The selected frame exceeds the configured size limit.");
      const imageBase64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader(); reader.onerror = () => reject(new Error("Could not encode camera frame."));
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? ""); reader.readAsDataURL(blob);
      });
      const result = await api.observeCamera(session.id, {
        request_id: crypto.randomUUID(), version: session.version, image_base64: imageBase64,
        content_type: "image/jpeg", camera_processing_consent: true, provider_consent: true,
      });
      onUpdate(result);
      lastSent.current = now;
      const observation = [...result.events].reverse().find(event => event.observation.source === "camera")?.observation;
      setMessage(observation?.source === "camera" && !observation.value.findings.length
        ? "Frame checked. Reposition the camera to show the cooking area."
        : "Frame checked. Review the camera feedback and confirm your progress.");
    } catch (error) { setFailure(errorMessage(error)); }
    finally { sending.current = false; setWorking(false); }
  }
  useEffect(() => {
    if (!active || paused || !allowed) return;
    timer.current = setInterval(() => { void capture(); }, session.camera_interval_seconds * 1000);
    return () => { if (timer.current) clearInterval(timer.current); timer.current = null; };
  }, [active, paused, allowed, session.version]);

  const latest = [...session.events].reverse().find((event) => event.observation.source === "camera");
  return <section id="camera-guidance" className="panel stack camera-guidance" aria-labelledby="camera-guidance-title">
    <h2 id="camera-guidance-title">Camera guidance</h2>
    <p>Keep the pan and your hands in view. With your permission, CookSync sends selected frames to check your progress against the recipe.</p>
    <p><strong>Current step:</strong> {session.actions.find((item) => item.phase === "active")?.text ?? session.actions.find((item) => item.phase === "available")?.text ?? "No active step"}</p>
    {!!session.actions.find((item) => item.phase === "active")?.checkpoints.length && <p><strong>Expected checkpoint:</strong> {session.actions.find((item) => item.phase === "active")?.checkpoints.filter((item) => item.required).map((item) => item.text).join(" · ") || "Follow the recipe cue and confirm manually."}</p>}
    <p className="muted">{session.camera_provider} · {session.camera_model_id}. Current use {session.camera_usage.frames_used}/{session.camera_max_frames} frames, {session.camera_usage.requests_used}/{session.camera_max_requests} requests, {session.camera_usage.output_tokens_reserved}/{session.camera_max_tokens} output tokens.</p>
    {!session.camera_perception_enabled && <Notice>Camera perception is disabled for this deployment.</Notice>}
    <label className="check"><input type="checkbox" checked={consent} onChange={(event) => setConsent(event.target.checked)} /> I consent to selected camera images being sent to {session.camera_provider} for this cooking session.</label>
    <video ref={video} autoPlay playsInline muted hidden={!active} className="video" aria-label="CookSync camera preview" />
    <canvas ref={canvas} hidden />
    <div className="button-row">
      {!active ? <button className="primary" disabled={!session.camera_perception_enabled || !consent} onClick={() => void start()}>Start camera preview</button> : <button onClick={stop}>Stop camera</button>}
      {active && <button onClick={togglePause}>{paused ? "Resume observation" : "Pause observation"}</button>}
      <button disabled={!allowed || !active || paused || working} onClick={() => void capture(true)}>Check current frame</button>
    </div>
    <p role="status">{working ? "Analyzing one selected frame…" : message}</p>
    {failure && <Notice error>{failure}</Notice>}
    {latest?.observation.source === "camera" && <div className="inset stack"><h3>Camera feedback</h3>
      {latest.observation.value.findings.map((finding, index) => <p key={index}>{finding.description} · {finding.certainty}, confidence {finding.confidence.toFixed(2)}</p>)}
      {!latest.observation.value.findings.length ? <div className="stack">
        <p><strong>Show the pan and ingredients</strong></p>
        <p>This frame did not provide enough visible cooking detail to assess your progress. Point the camera down at the cooking area, keep the pan contents and your hands in view, then select Check current frame.</p>
        <p>Follow the current recipe step above while you reposition the camera.</p>
      </div> : !!latest.observation.value.uncertainty && <p>{latest.observation.value.uncertainty}</p>}
      <p className="muted">Camera findings never advance the tracker. Confirm each checkpoint using the manual controls.</p>
    </div>}
    {!!session.camera_assessments.length && <div className="inset stack" aria-label="Camera checkpoint assessments">
      <h3>Checkpoint review</h3>
      {session.camera_assessments.slice(-8).map((assessment, index) => <article className="stack" key={`${assessment.source_event_id}-${index}`}>
        <p><strong>{assessment.status.replaceAll("_", " ")}</strong>{assessment.expected_state ? ` · Expected ${assessment.expected_state}` : ""}</p>
        {!!assessment.related_action_ids.length && <p>Related steps · {assessment.related_action_ids.map((id) => session.actions.find((item) => item.id === id)?.text ?? id).join(" · ")}</p>}
        {assessment.observed_state && <p>Observed · {assessment.observed_state}</p>}
        <p>{assessment.reason}</p>
        {assessment.uncertainty && <p className="muted">Uncertainty · {assessment.uncertainty}</p>}
        {assessment.original_evidence[0]?.start_seconds != null && <button type="button" onClick={() => onShowReference(assessment.original_evidence[0].start_seconds!)}>Show original step</button>}
      </article>)}
      <p className="muted">These are proposals. Confirm or correct progress with the manual controls. Camera assessment never changes cooking state.</p>
    </div>}
  </section>;
}
