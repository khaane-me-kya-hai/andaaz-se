export const videoTypes: Record<string, string> = {
  mp4: "video/mp4", m4v: "video/x-m4v", mov: "video/quicktime",
  webm: "video/webm", mkv: "video/x-matroska",
};

export function uploadContentType(file: File) {
  const reported = file.type.split(";")[0];
  return (!reported || reported === "application/octet-stream")
    ? videoTypes[file.name.split(".").pop()?.toLowerCase() ?? ""] ?? "application/octet-stream"
    : reported;
}

export function seekVideo(video: HTMLVideoElement, seconds: number) {
  video.currentTime = Number.isFinite(video.duration) ? Math.min(seconds, video.duration) : seconds;
}

export interface PlaybackPosition { seconds: number; resume: boolean }
export function restorePlayback(video: HTMLVideoElement, position: PlaybackPosition) {
  seekVideo(video, position.seconds);
  if (position.resume) void video.play().catch(() => {});
}

export function needsPlaybackRefresh(expiresAt: number, now: number, mediaError = false) {
  // A revoked or already expired URL can fail even before the estimated expiry.
  return mediaError || now >= expiresAt - 5000;
}


/** Context affects playback only, never the original evidence timestamps. */
export function actionPlayback(reference: { start_seconds: number; end_seconds: number | null;
  playback_start_seconds?: number | null; playback_end_seconds?: number | null } | null | undefined) {
  if (!reference) return null;
  return { seconds: reference.playback_start_seconds ?? reference.start_seconds,
    endSeconds: reference.playback_end_seconds ?? reference.end_seconds ?? undefined };
}


export function boundedPlayback(start: number, end: number | undefined, duration = Infinity) {
  if (end === undefined || end <= start) return null;
  const boundary = Math.min(end, Number.isFinite(duration) ? duration : Infinity);
  return boundary > start ? { start, end: boundary } : null;
}
