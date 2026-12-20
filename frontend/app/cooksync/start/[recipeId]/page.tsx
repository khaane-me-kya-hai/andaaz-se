"use client";

import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../../../../components/session";
import { Notice, PageHeading } from "../../../../components/ui";
import { ApiError, errorMessage } from "../../../../lib/api";
import type { StartCooking } from "../../../../lib/cooksync";
import { calibrationRef } from "../../../../lib/translation";
import { useLoad } from "../../../../lib/use-load";

export default function CookingSetup() {
  const { recipeId } = useParams<{ recipeId: string }>();
  return <Setup key={recipeId} recipeId={recipeId} />;
}

function Setup({ recipeId }: { recipeId: string }) {
  const api = useApi();
  const router = useRouter();
  const load = useCallback((signal: AbortSignal) => Promise.all([
    api.published(recipeId, signal), api.utensils(signal),
  ]), [api, recipeId]);
  const { data, loading, error, reload } = useLoad(load);
  const [utensil, setUtensil] = useState("");
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const action = useRef<AbortController | null>(null);
  const request = useRef<StartCooking | undefined>(undefined);
  useEffect(() => () => action.current?.abort(), []);

  async function start() {
    if (action.current || !data) return;
    const [recipe, saved] = data;
    const selected = saved.find((item) => item.id === utensil && item.confirmed);
    const target = selected ? calibrationRef(selected) : null;
    const command = request.current ?? {
      session_id: crypto.randomUUID(), recipe_id: recipeId, revision_id: recipe.revision_id, target,
    };
    request.current = command;
    const controller = new AbortController();
    action.current = controller;
    setBusy(true);
    setFailure("");
    try {
      const destination = "/cooksync/" + command.session_id;
      router.prefetch(destination);
      const session = await api.startCooking(command, AbortSignal.any([controller.signal, AbortSignal.timeout(25000)]));
      if (!controller.signal.aborted) router.push("/cooksync/" + encodeURIComponent(session.id));
    } catch (problem) {
      if (!controller.signal.aborted) {
        setFailure(problem instanceof Error && problem.name === "TimeoutError"
          ? "Starting took too long. Retry to open the same session without creating a duplicate."
          : errorMessage(problem));
        if (problem instanceof ApiError && [404, 409, 422].includes(problem.status)) {
          request.current = undefined;
          setUtensil("");
          reload();
        }
      }
    } finally {
      action.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <div className="page-stack cook">
    <Link href={"/recipes/" + encodeURIComponent(recipeId)}>← Recipe Overview</Link>
    <PageHeading eyebrow="CookSync" title={data?.[0].title ?? "Start cooking"} />
    {loading && <Notice>Opening cooking setup…</Notice>}
    {error !== undefined && <div className="stack"><Notice error>{errorMessage(error)}</Notice><button onClick={reload}>Retry setup</button></div>}
    {failure && <Notice error>{failure}</Notice>}
    {data && <form className="panel stack" onSubmit={(event) => { event.preventDefault(); void start(); }}>
      <h2>Set up your session</h2>
      <p>Follow the recipe and confirm each step. Where camera guidance is available, you can turn it on in your session to check selected frames as you cook.</p>
      <label>Cook with<select value={utensil} disabled={busy || !!request.current} onChange={(event) => setUtensil(event.target.value)}>
        <option value="">Standard measurements (ml or g)</option>
        {data[1].filter((item) => item.confirmed).map((item) =>
          <option key={item.id} value={item.id}>{item.name} · {item.capacity} {item.unit}</option>)}
      </select></label>
      <Link href="/utensils">Manage my utensils</Link>
      <button className="primary" disabled={busy}>{busy ? "Starting…" : "Start cooking session"}</button>
    </form>}
  </div>;
}
