/** Small deterministic frame-change helpers for local-only camera sampling. */
export function downsampleGrayscale(
  pixels: Uint8ClampedArray, width: number, height: number, sampleWidth = 80, sampleHeight = 45,
): Uint8Array {
  if (width < 1 || height < 1 || pixels.length < width * height * 4) throw new RangeError("Invalid RGBA image dimensions");
  const sample = new Uint8Array(sampleWidth * sampleHeight);
  for (let y = 0; y < sampleHeight; y++) for (let x = 0; x < sampleWidth; x++) {
    const index = (Math.floor(y * height / sampleHeight) * width + Math.floor(x * width / sampleWidth)) * 4;
    sample[y * sampleWidth + x] = Math.round((pixels[index] * 3 + pixels[index + 1] * 6 + pixels[index + 2]) / 10);
  }
  return sample;
}

export function frameDifferenceFraction(current: Uint8Array, previous: Uint8Array | null): number {
  if (!previous || previous.length !== current.length) return 1;
  let total = 0;
  for (let index = 0; index < current.length; index++) total += Math.abs(current[index] - previous[index]);
  return current.length ? total / current.length / 255 : 0;
}

export function shouldSendFrame(
  difference: number, previousSentAt: number, now: number, threshold = 0.08, maxQuietMs = 15_000,
): boolean {
  return previousSentAt === 0 || difference >= threshold || now - previousSentAt >= maxQuietMs;
}
