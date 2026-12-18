"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useApi } from "../../components/session";
import { Empty, Notice, PageHeading, dateLabel } from "../../components/ui";
import { ApiError, errorMessage } from "../../lib/api";
import { readCalibration, type Calibration } from "../../lib/translation";
import { useLoad } from "../../lib/use-load";

export default function UtensilCalibration() {
  const api = useApi();
  const load = useCallback((signal: AbortSignal) => api.utensils(signal), [api]);
  const { data, loading, error: loadError, reload } = useLoad(load);
  const [editing, setEditing] = useState<Calibration>();
  const [formKey, setFormKey] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const operation = useRef<AbortController | null>(null);
  const form = useRef<HTMLFormElement>(null);

  useEffect(() => () => operation.current?.abort(), []);

  function choose(item?: Calibration) {
    setEditing(item);
    setFormKey((key) => key + 1);
    if (item) form.current?.scrollIntoView({ block: "nearest" });
  }

  async function mutate(run: (signal: AbortSignal) => Promise<unknown>, success: string) {
    if (operation.current) return;
    const controller = new AbortController();
    operation.current = controller;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await run(controller.signal);
      if (!controller.signal.aborted) {
        choose();
        setMessage(success);
        reload();
      }
    } catch (failure) {
      if (!controller.signal.aborted) {
        setError(errorMessage(failure));
        if (failure instanceof ApiError && [404, 409].includes(failure.status)) {
          choose();
          reload();
        }
      }
    } finally {
      operation.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return <div className="page-stack">
    <PageHeading eyebrow="Andaaz Translator" title="My utensils">
      <p>Measure how much your own katori, glass, cup, or spoon holds. Confirm the capacity before using it in a recipe.</p>
    </PageHeading>
    {message && <Notice>{message}</Notice>}
    {error && <Notice error>{error}</Notice>}
    <div className="two-columns">
      <form ref={form} className="panel form-stack stack" onSubmit={(event) => {
        event.preventDefault();
        const fields = readCalibration(new FormData(event.currentTarget));
        void mutate((signal) => editing
          ? api.updateUtensil(editing.id, editing.version, fields, signal)
          : api.createUtensil(fields, signal), editing ? "Calibration updated." : "Utensil saved.");
      }}>
        <h2>{editing ? "Edit utensil" : "Add a utensil"}</h2>
        <fieldset key={formKey} disabled={busy}>
          <label>Utensil name<input name="name" required maxLength={80} defaultValue={editing?.name} placeholder="e.g. My steel katori" /></label>
          <label>Aliases, separated by commas<input name="aliases" maxLength={980} defaultValue={editing?.aliases.join(", ")} /></label>
          <div className="capacity-fields">
            <label>Capacity<input name="capacity" type="number" required step="0.001" min="0.001" max="100000" defaultValue={editing?.capacity} /></label>
            <label>Unit<select name="unit" defaultValue={editing?.unit ?? "ml"}>
              <option value="ml">Millilitres (ml)</option><option value="l">Litres (L)</option>
            </select></label>
          </div>
          <label>How did you establish the capacity?
            <input name="method" required maxLength={240} defaultValue={editing?.method} placeholder="e.g. Filled and poured into a measuring jug" />
          </label>
          <label className="checkbox-row"><input name="confirmed" type="checkbox" defaultChecked={editing?.confirmed} />
            I confirm this capacity for this utensil
          </label>
          <div className="button-row">
            <button className="primary">{busy ? "Saving…" : editing ? "Save changes" : "Save utensil"}</button>
            {editing && <button type="button" onClick={() => choose()}>Cancel edit</button>}
          </div>
        </fieldset>
      </form>
      <section className="stack">
        <h2>Saved utensils</h2>
        {loading && <Notice>Loading your calibrations…</Notice>}
        {loadError !== undefined && <><Notice error>{errorMessage(loadError)}</Notice><button onClick={reload}>Retry utensils</button></>}
        {data?.length === 0 && <Empty>You have no saved utensils.</Empty>}
        {data?.map((item) => <article className="panel stack" key={item.id}>
          <div><p className="eyebrow">{item.confirmed ? "Confirmed" : "Awaiting confirmation"}</p><h3>{item.name}</h3></div>
          <p><strong>{item.capacity} {item.unit}</strong> · {item.method}</p>
          {!!item.aliases.length && <p>Aliases · {item.aliases.join(", ")}</p>}
          <p className="muted">Updated {dateLabel(item.updated_at)} · Version {item.version}</p>
          <div className="button-row">
            <button disabled={busy} aria-label={"Edit " + item.name} onClick={() => choose(item)}>Edit</button>
            <button disabled={busy} aria-label={"Delete " + item.name} onClick={() => {
              void mutate((signal) => api.deleteUtensil(item.id, item.version, signal), "Utensil deleted.");
            }}>Delete</button>
          </div>
        </article>)}
      </section>
    </div>
  </div>;
}
