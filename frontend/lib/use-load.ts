"use client";

import { useCallback, useEffect, useState } from "react";

export function useLoad<T>(load: (signal: AbortSignal) => Promise<T>) {
  const [attempt, setAttempt] = useState(0);
  const reload = useCallback(() => setAttempt((value) => value + 1), []);
  const [result, setResult] = useState<{ load: typeof load; attempt: number; data?: T; error?: unknown }>();
  useEffect(() => {
    const controller = new AbortController();
    load(controller.signal).then(
      (data) => { if (!controller.signal.aborted) setResult({ load, attempt, data }); },
      (error: unknown) => { if (!controller.signal.aborted) setResult({ load, attempt, error }); },
    );
    return () => controller.abort();
  }, [load, attempt]);
  const current = result?.load === load && result.attempt === attempt ? result : undefined;
  return { data: current?.data, error: current?.error, loading: !current, reload };
}
