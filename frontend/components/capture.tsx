"use client";

import { useEffect, useRef, useState } from "react";
import { Notice } from "./ui";

function release(stream: MediaStream | null) {
  stream?.getTracks().forEach((track) => track.stop());
}

export function Capture({ disabled, onFile, onBusy }: {
  disabled: boolean; onFile: (file: File) => void; onBusy: (busy: boolean) => void;
}) {
  const [supported, setSupported] = useState(false);
  const [status, setStatus] = useState<"idle" | "opening" | "recording" | "finishing">("idle");
  const [error, setError] = useState("");
  const live = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const lifetime = useRef<AbortController | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    setSupported(typeof MediaRecorder !== "undefined" && !!navigator.mediaDevices?.getUserMedia);
    return () => {
      controller.abort();
      const current = recorder.current;
      if (current && current.state !== "inactive") current.stop();
      release(stream.current);
    };
  }, []);
  useEffect(() => onBusy(status !== "idle"), [status, onBusy]);

  async function record() {
    const signal = lifetime.current?.signal;
    setStatus("opening");
    setError("");
    try {
      const input = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } }, audio: true });
      if (signal?.aborted) { release(input); return; }
      stream.current = input;
      if (live.current) live.current.srcObject = input;
      const mimeType = ["video/webm;codecs=vp8,opus", "video/webm", "video/mp4"]
        .find((type) => MediaRecorder.isTypeSupported(type));
      if (!mimeType) throw new Error("No supported recording format");
      const current = new MediaRecorder(input, { mimeType });
      recorder.current = current;
      const chunks: Blob[] = [];
      let failed = false;
      current.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
      current.onerror = () => {
        failed = true;
        release(input);
        if (!signal?.aborted) {
          setStatus("idle");
          setError("Recording stopped unexpectedly. Try again or select a video.");
        }
      };
      current.onstop = () => {
        release(input);
        if (recorder.current === current) recorder.current = null;
        if (stream.current === input) stream.current = null;
        if (signal?.aborted || failed) return;
        setStatus("idle");
        const type = current.mimeType.split(";")[0] || mimeType.split(";")[0];
        if (chunks.length) onFile(new File(chunks, "family-recording." + (type === "video/mp4" ? "mp4" : "webm"), { type }));
        else setError("The recording was empty. Try again or select a video.");
      };
      current.start();
      setStatus("recording");
    } catch {
      release(stream.current);
      stream.current = null;
      if (!signal?.aborted) {
        setStatus("idle");
        setError("The camera or microphone could not be started. Check permissions or select a video.");
      }
    }
  }

  return <div className="stack">
    {!supported && <p className="muted">Browser recording requires a compatible browser and secure connection.</p>}
    {supported && status === "idle" && <button type="button" disabled={disabled} onClick={record}>Record a video</button>}
    <video ref={live} className="video" autoPlay playsInline muted hidden={status === "idle"} aria-label="Live camera preview" />
    {status === "opening" && <Notice>Waiting for camera and microphone access…</Notice>}
    {status === "recording" && <button type="button" onClick={() => {
      const current = recorder.current;
      if (current && current.state !== "inactive") {
        setStatus("finishing");
        current.stop();
      }
    }}>Stop recording</button>}
    {status === "finishing" && <Notice>Preparing your recording…</Notice>}
    {error && <Notice error>{error}</Notice>}
  </div>;
}
