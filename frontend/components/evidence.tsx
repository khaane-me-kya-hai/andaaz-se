"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { errorMessage } from "../lib/api";
import type { Evidence } from "../lib/contracts";
import { boundedPlayback, needsPlaybackRefresh, restorePlayback, type PlaybackPosition } from "../lib/video";
import { evidenceTime } from "../lib/workflow";
import { useApi } from "./session";
import { Empty, Notice } from "./ui";

export type SeekRequest = { seconds: number; play?: boolean; endSeconds?: number };

export function EvidenceList({ evidence, onSeek }: {
  evidence: Evidence[];
  onSeek: (seconds: number) => void;
}) {
  const [limit, setLimit] = useState(20);
  if (!evidence.length) return <Empty>No source evidence was attached.</Empty>;
  return <><ul className="evidence-list">{evidence.slice(0, limit).map((reference) => {
    const time = evidenceTime(reference.start_seconds);
    const original = reference.source_kind !== "human" && reference.source_kind !== "external";
    return <li key={reference.id}>
      {original && reference.start_seconds !== null ? <button type="button" className="timestamp"
        aria-label={"Seek to " + time + " in original video"}
        onClick={() => onSeek(reference.start_seconds!)}>▶ Play</button> :
        <span className="eyebrow">{reference.source_kind === "human" ? "Expert confirmation" : reference.source_kind}</span>}
      <span>{reference.excerpt ?? (original ? reference.source_kind + " evidence" : "")}</span>
    </li>;
  })}</ul>
    {limit < evidence.length && <button onClick={() => setLimit(limit + 20)}>More sources ({evidence.length - limit} remaining)</button>}
  </>;
}

export function SourceNotes(props: Parameters<typeof EvidenceList>[0]) {
  const [open, setOpen] = useState(false);
  if (!props.evidence.length) return null;
  return <details className="source-notes" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>View source</summary>
    {open && <EvidenceList {...props} />}
  </details>;
}

export function OriginalVideo({ recipeId, revision, seek, compact = false, paused = false, follow = false }: {
  recipeId: string; revision: string; seek: SeekRequest | null; compact?: boolean; paused?: boolean; follow?: boolean;
}) {
  const api = useApi();
  const element = useRef<HTMLVideoElement>(null);
  const lifetime = useRef<AbortController | null>(null);
  const pending = useRef<PlaybackPosition | null>(null);
  const lastPosition = useRef<PlaybackPosition>({ seconds: 0, resume: false });
  const refreshing = useRef(false);
  const automaticRetry = useRef(false);
  const handledSeek = useRef<SeekRequest | null>(null);
  const clip = useRef<{ start: number; end: number } | null>(null);
  const [media, setMedia] = useState<{ url: string; expiresAt: number; version: number }>();
  const [local, setLocal] = useState<string>();
  useEffect(() => () => { if (local) URL.revokeObjectURL(local); }, [local]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    const signal = lifetime.current?.signal;
    if (!signal || signal.aborted || refreshing.current) return;
    setLocal(undefined);
    setMedia(previous => previous?.url.startsWith("blob:") ? undefined : previous);
    refreshing.current = true;
    setError("");
    setBusy(true);
    try {
      const playback = await api.playback(recipeId, revision, signal);
      if (!signal.aborted) setMedia((previous) => ({
        url: playback.url, expiresAt: Date.now() + playback.expires_in_seconds * 1000,
        version: (previous?.version ?? 0) + 1,
      }));
    } catch (failure) {
      if (!signal.aborted) setError(errorMessage(failure));
    } finally {
      if (!signal.aborted) { refreshing.current = false; setBusy(false); }
    }
  }, [api, recipeId, revision]);

  useEffect(() => {
    const controller = new AbortController();
    lifetime.current = controller;
    refreshing.current = false;
    void refresh();
    return () => controller.abort();
  }, [refresh]);

  useEffect(() => {
    if (handledSeek.current === seek) return;
    if (!seek) {
      handledSeek.current = null;
      clip.current = null;
      pending.current = null;
      lastPosition.current.resume = false;
      element.current?.pause();
      return;
    }
    handledSeek.current = seek;
    const video = element.current;
    if (seek.play === false) video?.pause();
    const position = { seconds: seek.seconds, resume: seek.play ?? (!!video && !video.paused) };
    clip.current = boundedPlayback(seek.seconds, seek.endSeconds, video?.duration);
    if (media && needsPlaybackRefresh(media.expiresAt, Date.now())) {
      automaticRetry.current = false;
      pending.current = position;
      void refresh();
    } else if (video && video.readyState >= 1 && !refreshing.current) {
      restorePlayback(video, position);
    } else {
      pending.current = position;
    }
  }, [seek, media, refresh]);

  useEffect(() => {
    const video = element.current;
    if (paused) {
      if (pending.current) pending.current.resume = false;
      video?.pause();
    } else if (follow && video && clip.current && video.currentTime < clip.current.end) {
      void video.play().catch(() => {});
    }
    // Only lifecycle transitions resume/pause here; focus/replay uses the seek request.
  }, [paused]);

  function renewPosition(video: HTMLVideoElement) {
    if (!media || !needsPlaybackRefresh(media.expiresAt, Date.now()) || refreshing.current) return;
    pending.current = { seconds: video.currentTime, resume: !video.paused };
    automaticRetry.current = false;
    void refresh();
  }

  return <section className="stack reference" aria-label="Original reference video">
    {(!compact || local) && <h2>{local ? "Local video · unverified" : "Original recording"}</h2>}
    {local && <p className="muted">Playing your selected file on this device. Step links assume the same recording and edit.</p>}
    {media && <video key={media.version} ref={element} className="video" controls playsInline preload="metadata"
      aria-label="Original cooking video"
      src={media.url}
      onLoadedMetadata={(event) => {
        if (clip.current && Number.isFinite(event.currentTarget.duration)) {
          clip.current = boundedPlayback(clip.current.start, clip.current.end, event.currentTarget.duration);
        }
        if (pending.current) {
          const position = pending.current;
          pending.current = null;
          restorePlayback(event.currentTarget, position);
        }
      }}
      onTimeUpdate={(event) => {
        const video = event.currentTarget;
        if (video.readyState >= 1) lastPosition.current.seconds = video.currentTime;
        if (clip.current && video.currentTime >= clip.current.end) {
          clip.current = null;
          video.pause();
        }
      }}
      onEnded={() => { clip.current = null; lastPosition.current.resume = false; }}
      onPlay={(event) => { lastPosition.current.resume = true; renewPosition(event.currentTarget); }}
      onPause={(event) => { if (!event.currentTarget.error) lastPosition.current.resume = false; }}
      onSeeking={(event) => {
        const position = event.currentTarget.currentTime;
        if (clip.current && (position < clip.current.start - 0.05 || position > clip.current.end)) clip.current = null;
        renewPosition(event.currentTarget);
      }}
      onPlaying={() => { automaticRetry.current = false; }}
      onError={() => {
        if (refreshing.current) return;
        pending.current ??= { ...lastPosition.current };
        if (local || automaticRetry.current) {
          setError("The original recording could not be played. Refresh its private link or try a browser that supports the video format.");
        } else {
          automaticRetry.current = true;
          void refresh();
        }
      }}
    />}
    {busy && <Notice>{media ? "Refreshing the private video link…" : "Opening the original recording…"}</Notice>}
    {error && <>
      <Notice error>Video unavailable. You can still follow the written steps.</Notice>
      <details><summary>Video help</summary><p>{error}</p></details>
      <label>Open a local copy of the recording
        <input type="file" accept="video/*" onChange={event => {
          const file = event.target.files?.[0];
          if (!file) return;
          const url = URL.createObjectURL(file);
          setLocal(url);
          setError("");
          setMedia(previous => ({ url, version: (previous?.version ?? 0) + 1, expiresAt: Infinity }));
        }} />
      </label>
      <small>For playback only. Nothing is uploaded or saved.</small>
    </>}
    {(error || local) && <button onClick={() => {
      automaticRetry.current = false;
      void refresh();
    }}>{local ? "Retry private recording" : "Refresh video link"}</button>}
  </section>;
}
