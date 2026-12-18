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
