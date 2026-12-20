"use client";

import { useEffect, useRef, useState } from "react";
import type { Api } from "../lib/api";
import type { ActionState, CameraAssessment, CookingSession } from "../lib/cooksync";
import { createPortal } from "react-dom";
import { kitchenCoach, currentCameraFeedback } from "../lib/cooksync";
import { errorMessage } from "../lib/api";
import { downsampleGrayscale, fitFrameDimensions, frameDifferenceFraction, shouldSendFrame } from "../lib/frame-sampling";
import { Notice } from "./ui";

const MANUAL_CAPTURE_DELAY_MS = 9_000;

const labels: Record<CameraAssessment["status"], string> = {
  checkpoint_met: "Appears consistent", checkpoint_not_yet_met: "May need more progress",
  possible_deviation: "Possible difference", uncertain: "Cannot determine yet",
  not_observable: "Manual check required", irrelevant_observation: "Adjust camera position",
};
const suggestions: Record<CameraAssessment["status"], string> = {
  checkpoint_met: "Compare with the original step, then confirm manually when you are ready.",
  checkpoint_not_yet_met: "Review the original cue and check again after following the current instruction.",
  possible_deviation: "Review the original step and check the visible difference before continuing.",
  uncertain: "Point the camera down at the pan contents with good lighting, or check manually.",
  not_observable: "Follow the current instruction and use the manual controls to confirm progress.",
  irrelevant_observation: "Show the pan and ingredients clearly, then check again.",
};

export function CookSyncCamera({ api, session, onUpdate, onShowReference, focus: selectedFocus, feedbackTarget }: { focus?: ActionState; feedbackTarget?: Element | null; api: Api; session: CookingSession; onUpdate: (value: CookingSession) => void; onShowReference: (seconds: number) => void }) {
  const focus = selectedFocus ?? session.actions.find(item => item.phase === "active") ?? session.actions.find(item => item.phase === "available");
  const focusKey = `${focus?.id ?? ""}:${focus?.run_id ?? ""}`;
  const video = useRef<HTMLVideoElement>(null);
  const canvas = useRef<HTMLCanvasElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const mounted = useRef(false);
  const generation = useRef(0);
  const sending = useRef(false);
  const opening = useRef(false);
  const prior = useRef<Uint8Array | null>(null);
  const lastSent = useRef(0);
  const pendingManual = useRef<{ timeout: ReturnType<typeof setTimeout>; ticker: ReturnType<typeof setInterval> } | null>(null);
  const [active, setActive] = useState(false);
  const [paused, setPaused] = useState(false);
  const [working, setWorking] = useState(false);
  const [countdown, setCountdown] = useState<number | null>(null);
  const [starting, setStarting] = useState(false);
  const [consent, setConsent] = useState(false);
  const [automatic, setAutomatic] = useState(false);
  const [message, setMessage] = useState("");
  const [failure, setFailure] = useState("");
  const closed = session.status === "completed" || session.status === "abandoned";
  const remaining = Math.max(0, Math.min(session.camera_max_requests - session.camera_usage.requests_used,
    session.camera_max_frames - session.camera_usage.frames_used));
  const allowed = session.camera_perception_enabled && consent && session.status === "cooking" && remaining > 0 &&
    session.camera_usage.output_tokens_reserved < session.camera_max_tokens;
  const live = useRef({ allowed, paused, active, session, focusKey });
  live.current = { allowed, paused, active, session, focusKey };

  function clearManualCheck() {
    if (pendingManual.current) {
      clearTimeout(pendingManual.current.timeout);
      clearInterval(pendingManual.current.ticker);
      pendingManual.current = null;
      if (mounted.current) setCountdown(null);
    }
  }
  function stop() {
    clearManualCheck();
    generation.current++;
    stream.current?.getTracks().forEach((track) => track.stop());
    stream.current = null;
    if (video.current) video.current.srcObject = null;
    live.current.active = false;
    setActive(false);
    setPaused(false);
  }
  function togglePause() {
    const next = !paused;
    clearManualCheck();
    live.current.paused = next;
    stream.current?.getVideoTracks().forEach((track) => { track.enabled = !next; });
    setPaused(next);
  }
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; stop(); };
  }, []);
  useEffect(() => { if (closed) stop(); }, [closed]);
  useEffect(() => { clearManualCheck(); }, [allowed, active, paused, session.id, session.version, focusKey]);

  async function start() {
    if (opening.current || stream.current || closed) return;
    opening.current = true;
    setStarting(true);
    const attempt = ++generation.current;
    setFailure("");
    try {
      const input = await navigator.mediaDevices.getUserMedia({ audio: false, video: {
        facingMode: { ideal: "environment" }, width: { ideal: session.camera_max_width }, height: { ideal: session.camera_max_height },
      } });
      if (!mounted.current || attempt !== generation.current || ["completed", "abandoned"].includes(live.current.session.status)) {
        input.getTracks().forEach((track) => track.stop()); return;
      }
      stream.current = input;
      if (video.current) video.current.srcObject = input;
      prior.current = null;
      setActive(true);
      setMessage("Local preview only · Select Check Progress when ready.");
    } catch {
      if (mounted.current) setFailure("Camera access is unavailable or was denied. No microphone access is requested. You can continue cooking manually.");
    } finally { opening.current = false; if (mounted.current) setStarting(false); }
  }

  async function refresh() {
    const result = await api.cookingSession(session.id);
    if (mounted.current) onUpdate(result);
  }
  async function capture(force = false) {
    if (!live.current.allowed || live.current.paused || !live.current.active || sending.current || pendingManual.current || !video.current || !canvas.current) return;
    const snapshot = live.current.session;
    const selectedKey = live.current.focusKey;
    const attempt = generation.current;
    const v = video.current, c = canvas.current;
    if (v.readyState < 2 || !v.videoWidth) return;
    const size = fitFrameDimensions(v.videoWidth, v.videoHeight, snapshot.camera_max_width, snapshot.camera_max_height);
    c.width = size.width; c.height = size.height;
    const ctx = c.getContext("2d", { willReadFrequently: true });
    if (!ctx) return;
    ctx.drawImage(v, 0, 0, c.width, c.height);
    const sample = downsampleGrayscale(ctx.getImageData(0, 0, c.width, c.height).data, c.width, c.height);
    const diff = frameDifferenceFraction(sample, prior.current);
    const now = Date.now();
    prior.current = sample;
    const relevant = focus?.phase === "active" && focus.checkpoints.some(cp => !cp.confirmed);
    if (!force && (!relevant || !shouldSendFrame(diff, lastSent.current, now))) return;
    sending.current = true;
    setWorking(true);
    setFailure("");
    try {
      const blob = await new Promise<Blob | null>((resolve) => c.toBlob(resolve, "image/jpeg", 0.62));
      if (!blob || blob.size > snapshot.camera_max_image_bytes) throw new Error("The selected frame exceeds the configured size limit.");
      const imageBase64 = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader(); reader.onerror = () => reject(new Error("Could not encode camera frame."));
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1] ?? ""); reader.readAsDataURL(blob);
      });
      // Encoding yields: recheck consent, lifecycle, pause and action/version immediately before transmission.
      if (!mounted.current || attempt !== generation.current || !live.current.allowed || live.current.paused ||
          !live.current.active || snapshot.version !== live.current.session.version || selectedKey !== live.current.focusKey) return;
      const result = await api.observeCamera(snapshot.id, {
        ...(focus && ["active", "available"].includes(focus.phase) ? { focus_action_id: focus.id } : {}),
        request_id: crypto.randomUUID(), version: snapshot.version, image_base64: imageBase64,
        content_type: "image/jpeg", camera_processing_consent: true, provider_consent: true,
      });
      if (!mounted.current) return;
      onUpdate(result);
      lastSent.current = now;
      setMessage("Frame checked · Feedback is below the current step.");
    } catch (error) {
      if (!mounted.current) return;
      setFailure(errorMessage(error) + " Manual cooking remains available.");
      // Failed inference and conflicts may still consume usage and increment session version.
      try { await refresh(); } catch { if (mounted.current) setFailure("Could not refresh the session. Select Refresh session before another check. Manual cooking remains available after refresh."); }
    } finally { sending.current = false; if (mounted.current) setWorking(false); }
  }
  function scheduleManualCheck() {
    const snapshot = live.current;
    if (!mounted.current || !snapshot.allowed || snapshot.paused || !snapshot.active ||
        sending.current || pendingManual.current) return;
    const attempt = generation.current;
    const deadline = Date.now() + MANUAL_CAPTURE_DELAY_MS;
    setFailure("");
    setMessage("");
    setCountdown(MANUAL_CAPTURE_DELAY_MS / 1000);
    const ticker = setInterval(() => {
      if (mounted.current) setCountdown(Math.max(1, Math.ceil((deadline - Date.now()) / 1000)));
    }, 250);
    const timeout = setTimeout(() => {
      if (pendingManual.current?.timeout !== timeout) return;
      clearManualCheck();
      const current = live.current;
      if (!mounted.current || generation.current !== attempt || !current.allowed || current.paused ||
          !current.active || current.session.id !== snapshot.session.id ||
          current.session.version !== snapshot.session.version || current.focusKey !== snapshot.focusKey) return;
      // Sample the live preview only now, after the positioning window.
      if (!video.current || video.current.readyState < 2 || !video.current.videoWidth) {
        setFailure("Camera preview is not ready. Adjust the camera and check again.");
        return;
      }
      void capture(true);
    }, MANUAL_CAPTURE_DELAY_MS);
    pendingManual.current = { timeout, ticker };
  }
  useEffect(() => {
    if (!automatic || !active || paused || !allowed) return;
    const timer = setInterval(() => { void capture(); }, session.camera_interval_seconds * 1000);
    return () => clearInterval(timer);
  }, [automatic, active, paused, allowed, session.version, focusKey]);

  const { perception, assessments: eventAssessments, stale, primary: assessment } = currentCameraFeedback(session, focus);
  const [voice, setVoice] = useState(false);
  const [speechError, setSpeechError] = useState("");
  const speaking = useRef<SpeechSynthesisUtterance | null>(null);
  const lastCheck = useRef(perception?.request_id);
  const lastStep = useRef(focus?.id);
  const coach = focus ? kitchenCoach(session.actions.map(item => item.text), session.actions.findIndex(item => item.id === focus.id), perception?.findings[0], assessment?.status) : null;
  const canSpeak = active && consent && !paused && session.status === "cooking";
  function silence() {
    if (speaking.current) {
      speaking.current = null;
      window.speechSynthesis.cancel();
    }
  }
  function say(text: string, lang: string) {
    silence();
    setSpeechError("");
    try {
      const line = new SpeechSynthesisUtterance(text);
      line.lang = lang;
      const voices = window.speechSynthesis.getVoices();
      const voice = voices.find(v => v.lang === lang) ?? voices.find(v => v.lang.startsWith(lang.slice(0, 2)));
      if (voice) line.voice = voice;
      speaking.current = line;
      line.onend = () => { if (speaking.current === line) speaking.current = null; };
      line.onerror = () => {
        if (speaking.current !== line) return;
        speaking.current = null;
        setSpeechError("Voice unavailable. Read the guidance below or enable a matching browser voice.");
      };
      window.speechSynthesis.speak(line);
    } catch {
      speaking.current = null;
      setSpeechError("Speech is unavailable in this browser. Text guidance is still available.");
    }
  }
  useEffect(() => () => silence(), [session.id, focusKey, canSpeak, session.status]);
  useEffect(() => {
    if (lastStep.current !== focus?.id && voice && coach && session.status === "cooking") say(coach.current, coach.lang);
    lastStep.current = focus?.id;
  }, [focus?.id, voice, session.status]);
  useEffect(() => {
    if (lastCheck.current === perception?.request_id) return;
    lastCheck.current = perception?.request_id;
    if (voice && canSpeak && !stale && coach && perception &&
        session.events[session.events.length - 1]?.id === perception.request_id) say(coach.message, coach.lang);
  }, [perception?.request_id, stale, voice, canSpeak, focusKey, session.version]);
  const expected = assessment?.expected_state ?? (focus?.checkpoints.map(cp => cp.text).join(" · ") || focus?.text);
  const reference = assessment?.original_evidence.find(ref => ref.start_seconds != null)?.start_seconds ?? focus?.reference?.start_seconds;
  const feedback = <>    {perception && !stale && <article className={"stack camera-feedback feedback-" + (assessment?.status ?? "uncertain")} aria-label="Camera feedback">
      <div className="feedback-heading"><p className="eyebrow">Camera feedback · advisory</p><strong>{assessment ? labels[assessment.status] : perception.findings.length && !focus?.checkpoints.length ? labels.not_observable : labels.uncertain}</strong></div>
      {coach && <div className="inset stack" lang={coach.lang}>
        <strong>{coach.lang === "hi-IN" ? "कुकसिंक का सुझाव" : "CookSync tip"}</strong>
        <p>{coach.message}</p>
        <button type="button" onClick={() => say(coach.message, coach.lang)}>Read tip aloud</button>
      </div>}
      <div className="feedback-observation"><strong>What I can see</strong>
        {perception.findings.length ? <p>{assessment?.observed_state ?? perception.findings[0].description}</p> : <p>Not enough cooking detail is visible. Show the pan and ingredients in good light.</p>}
      </div>
      <p className="feedback-expected"><strong>Expected from the recipe</strong><br />{expected ?? "No current instruction is available."}</p>
      {!focus?.checkpoints.length && <p>No visual checkpoint was recorded for this instruction. Visual comparison is unavailable; observations do not confirm progress.</p>}
      <p className="feedback-next"><strong>Suggested next action</strong><br />{assessment ? suggestions[assessment.status] : perception.findings.length && !focus?.checkpoints.length ? suggestions.not_observable : suggestions.uncertain}</p>
      {assessment?.reason && <p>{assessment.reason}</p>}
      <p className="muted">{assessment?.uncertainty ?? perception.uncertainty ?? perception.findings.find(item => item.uncertainty)?.uncertainty ?? "One frame cannot establish completion or cooking safety."}</p>
      <div className="button-row">
        <button disabled={!allowed || !active || paused || working || countdown !== null} onClick={scheduleManualCheck}>Check Again</button>
        {reference != null && <button onClick={() => onShowReference(reference)}>View Original Step</button>}
      </div>
      <details><summary>Camera details</summary>
        <p>{session.camera_provider} · {session.camera_model_id}</p>
        {perception.findings.map((finding, index) => <p key={"description-" + index}>{finding.description}</p>)}
        {eventAssessments.map((item, index) => <p key={"assessment-" + index}>{labels[item.status]} · {item.observed_state} · {item.reason}</p>)}
        {perception.findings.map((finding, index) => <p key={index}>{finding.certainty} · confidence {finding.confidence.toFixed(2)}{finding.camera_comparison ? ` · advisory comparison confidence ${finding.camera_comparison.confidence.toFixed(2)}` : ""}</p>)}
        <p>Use: {session.camera_usage.frames_used}/{session.camera_max_frames} frames, {session.camera_usage.requests_used}/{session.camera_max_requests} requests, {session.camera_usage.output_tokens_reserved}/{session.camera_max_tokens} output tokens.</p>
      </details>
    </article>}
    {stale && <Notice>Previous camera feedback belongs to earlier progress. Check the current frame for this step. Earlier observations remain in Session history.</Notice>}</>;
  return <section id="camera-guidance" className="cook-media-panel camera-panel stack camera-guidance" aria-labelledby="camera-guidance-title">
    <div className="media-heading"><h2 id="camera-guidance-title" className="eyebrow">Your kitchen</h2><span className="muted">{remaining} camera checks remaining</span></div>

    {(remaining === 0 || session.camera_usage.output_tokens_reserved >= session.camera_max_tokens) && <Notice>Camera check budget exhausted. Continue with the original step and manual controls.</Notice>}
    {!session.camera_perception_enabled && <Notice>Camera perception is disabled for this deployment. Local preview and manual cooking are available.</Notice>}

    <video ref={video} autoPlay playsInline muted hidden={!active} className="video" aria-label="CookSync camera preview" />
    {!active && <div className="camera-placeholder" aria-label="Local camera preview is off"><svg width="44" height="44" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.3" aria-hidden="true"><path d="M4 6h4l2-2h4l2 2h4v14H4z"/><circle cx="12" cy="12" r="4"/></svg><strong>A little window into your kitchen</strong><span>Preview stays on this device until you give consent and check progress.</span></div>}

    <canvas ref={canvas} hidden />
    {coach && !closed && <div className="stack">
      <label className="check"><input type="checkbox" checked={voice} onChange={event => {
        setVoice(event.target.checked);
        if (event.target.checked) say(coach.current, coach.lang);
        else silence();
      }} /> Speak the current step and new camera tips</label>
      <div className="button-row">
        <button type="button" onClick={() => say(coach.current, coach.lang)}>Read step aloud</button>
        <button type="button" onClick={silence}>Stop voice</button>
      </div>
      {speechError && <Notice>{speechError}</Notice>}
    </div>}
    <label className="check"><input type="checkbox" checked={consent} onChange={event => {
      clearManualCheck(); live.current.allowed = false; generation.current++; setConsent(event.target.checked);
    }} /> I consent to selected camera images being sent to {session.camera_provider} for this cooking session.</label>
    <div className="button-row">
      {!active ? <button disabled={closed || starting} onClick={() => void start()}>Start camera preview</button> : <button onClick={stop}>Stop camera</button>}
      {active && <button onClick={togglePause}>{paused ? "Resume observation" : "Pause observation"}</button>}
      <button className="primary" disabled={!allowed || !active || paused || working || countdown !== null} onClick={scheduleManualCheck}>Check Progress</button>
    </div>
    <details className="camera-options"><summary>Camera options & privacy</summary><p className="muted">Only selected frames go to {session.camera_provider}. No microphone, streaming or automatic progress confirmation.</p>
    <label className="check"><input type="checkbox" checked={automatic} disabled={!allowed} onChange={event => setAutomatic(event.target.checked)} /> Optional automatic checks at active checkpoints (uses the same budget)</label></details>
    {countdown !== null && <button onClick={clearManualCheck}>Cancel check</button>}
    <p role="status">{countdown !== null ? `Position the camera · Capturing in ${countdown}s` : working ? "Analyzing one selected frame…" : message}</p>
    {failure && <><Notice error>{failure}</Notice><button onClick={() => void refresh().catch(error => setFailure(errorMessage(error)))}>Refresh session</button></>}
    {feedbackTarget ? createPortal(feedback, feedbackTarget) : feedback}
  </section>;
}
