"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { ApiError, errorMessage } from "../lib/api";
import type { Claim, Published, StepIngredient } from "../lib/contracts";
import {
  adaptationReasons, calibrationRef, formatMeasurement,
  type Calibration, type CalibrationBasis, type CalibrationRef, type MeasurementAdaptation,
} from "../lib/translation";
import { useLoad } from "../lib/use-load";
import { EvidenceList } from "./evidence";
import { useApi } from "./session";
import { matchesIngredient, type QuantityTip } from "../lib/workflow";
import { Empty, Notice, SuggestedAmount, dateLabel } from "./ui";

type Ingredient = { claim: Claim; quantities: Claim[] };

function QuantityText({ claim }: { claim: Claim }) {
  const quantity = claim.quantity;
  if (!quantity?.amount) return <span>{quantity?.source_text ?? claim.source_text}</span>;
  const amount = [quantity.amount, quantity.unit].filter(Boolean).join(" ");
  const original = quantity.source_text ?? claim.source_text;
  return <span>{quantity.qualifier === "approximate" && "About "}{amount}{amount !== original && <> · “{original}”</>}</span>;
}

function CapacityBasis({ item, prefix }: { item: CalibrationBasis; prefix: string }) {
  return <li><strong>{prefix}{item.name} = {item.capacity} {item.unit}</strong>
    <div>{item.method} · Confirmed by {item.confirmed_by} on {dateLabel(item.confirmed_at)}</div>
  </li>;
}

function AdaptedQuantity({ result, target, onSeek }: {
  result: MeasurementAdaptation; target: CalibrationBasis | null; onSeek: (seconds: number) => void;
}) {
  return <div className="inset stack">
    <p><strong>Original</strong> · {result.original}</p>
    {result.adapted ? <p><strong>Adapted</strong> · {formatMeasurement(result.adapted, true)}{result.standard &&
      <> ({formatMeasurement(result.standard)})</>}</p> : result.standard &&
      <p><strong>Standard</strong> · {formatMeasurement(result.standard)}</p>}
    {result.reason && <p className="muted">{adaptationReasons[result.reason]}</p>}
    {result.standard && <details>
      <summary>Conversion basis</summary>
      <ul className="text-list">
        <li>{result.source === "expert" ? "Expert-confirmed measurement" : "Validated recording measurement"}</li>
        {result.source_calibration ? <CapacityBasis item={result.source_calibration} prefix="Source · " /> :
          <li>Standard metric unit conversion</li>}
        {target && result.adapted && <CapacityBasis item={target} prefix="Your utensil · " />}
        {(result.adapted?.rounded || result.standard.rounded) && <li>Display rounded to six decimal places.</li>}
      </ul>
    </details>}
    {!!result.evidence.length && <EvidenceList evidence={result.evidence} onSeek={onSeek} />}
  </div>;
}

export function RecipeMeasurements({ recipe, ingredients, hindi = false, tips = [], mentions = [], utensils, onSeek, onReloadRecipe }: {
  recipe: Published; ingredients: Ingredient[]; mentions?: StepIngredient[]; tips?: QuantityTip[]; hindi?: boolean; utensils: Claim[];
  onSeek: (seconds: number) => void; onReloadRecipe: () => void;
}) {
  const api = useApi();
  const [adapted, setAdapted] = useState(false);
  const [target, setTarget] = useState<Calibration | null>(null);
  const loadUtensils = useCallback((signal: AbortSignal) => adapted ? api.utensils(signal) : Promise.resolve([]), [api, adapted]);
  const adaptation = useCallback((signal: AbortSignal) => adapted
    ? api.adapt(recipe.recipe_id, recipe.revision_id, target ? calibrationRef(target) : null, signal)
    : Promise.resolve(null), [api, recipe.recipe_id, recipe.revision_id, adapted, target]);
  const saved = useLoad(loadUtensils);
  const result = useLoad(adaptation);
  const byClaim = new Map(result.data?.measurements.map((item) => [item.claim_id, item]));
  const choices = saved.data?.filter((item) => item.confirmed) ?? [];

  function missing(name: string, fallback: string) {
    const tip = tips.find(item => matchesIngredient(item, name));
    return tip ? <SuggestedAmount tip={tip} language={hindi ? "hi" : "en"} /> : <span className="muted">{fallback}</span>;
  }
  const extra = tips.filter(tip => !ingredients.some(row => matchesIngredient(tip, row.claim.source_text)) &&
    !mentions.some(item => matchesIngredient(tip, item.name)));

  return <section className="panel stack">
    <h2>{hindi ? "सामग्री" : "Ingredients"}</h2>
    <div className="button-row" role="group" aria-label="Andaaz Translator">
      <button type="button" aria-pressed={!adapted} onClick={() => setAdapted(false)}>{hindi ? "मूल माप" : "Original measurements"}</button>
      <button type="button" aria-pressed={adapted} onClick={() => setAdapted(true)}>{hindi ? "अपने बर्तन से मापें" : "Adapted measurements"}</button>
    </div>
    {adapted && <div className="stack">
      <label>Adapt to<select disabled={saved.loading} value={target?.id ?? ""}
        onChange={(event) => setTarget(choices.find((item) => item.id === event.target.value) ?? null)}>
        <option value="">Standard units (ml or g)</option>
        {choices.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.capacity} {item.unit}</option>)}
      </select></label>
      <Link href="/utensils">Manage my utensils</Link>
      {saved.loading && <Notice>Loading your calibrations…</Notice>}
      {saved.error !== undefined && <><Notice error>{errorMessage(saved.error)}</Notice><button onClick={saved.reload}>Retry utensils</button></>}
      {result.loading && <Notice>Loading adapted measurements…</Notice>}
      {result.error !== undefined && <>
        <Notice error>{errorMessage(result.error)}</Notice>
        <div className="button-row">
          <button onClick={result.reload}>Retry adaptation</button>
          {target && <button onClick={() => { setTarget(null); saved.reload(); }}>Refresh utensils and use standard units</button>}
          {result.error instanceof ApiError && result.error.status === 409 &&
            <button onClick={onReloadRecipe}>Reload published recipe</button>}
        </div>
      </>}
    </div>}
    {ingredients.length ? <ul className={"ingredient-list" + (adapted ? " ingredient-adapted" : "")}>
      {ingredients.map(({ claim, quantities }) => <li key={claim.id}>
        <strong>{claim.source_text}</strong>
        <div className="stack">
          {quantities.length ? quantities.map((quantity) => {
            const translation = adapted ? byClaim.get(quantity.id) : undefined;
            return translation ? <AdaptedQuantity key={quantity.id} result={translation}
              target={result.data?.target ?? null} onSeek={onSeek} /> :
              <p key={quantity.id}><QuantityText claim={quantity} /></p>;
          }) : missing(claim.source_text, "Quantity unspecified")}
          {!!quantities.length && tips.some(tip => matchesIngredient(tip, claim.source_text)) &&
            missing(claim.source_text, "Quantity unspecified")}
        </div>
      </li>)}
    </ul> : !mentions.length && !extra.length && <Empty>No ingredients were documented.</Empty>}
    {!!mentions.length && <div>
      <p className="eyebrow">{hindi ? "विधि में बताई गई सामग्री · पहले जाँच लें" : "From the steps · check before cooking"}</p>
      <ul className="ingredient-list">{mentions.map(item => <li key={item.name}>
        <a href={"#step-" + item.action_id}>{item.name}</a>
        {item.wording ? <span>“{item.wording}”</span> : missing(item.name, hindi ? "मात्रा पूछ लें" : "Check amount with the cook")}
      </li>)}</ul>
      {adapted && <small>Only confirmed quantities can be converted.</small>}
    </div>}
    {extra.map(tip => <SuggestedAmount key={tip.name} tip={tip} language={hindi ? "hi" : "en"} />)}
    {!!tips.length && <small className="muted">{hindi ? "AI के सुझाव वीडियो में बताई गई मात्रा नहीं हैं।" :
      "Highlighted amounts are AI estimates for the stated servings. They are excluded from measurement conversions."}</small>}
    {!!utensils.length && <><h3>Utensils</h3><ul className="text-list">{utensils.map((claim) => <li key={claim.id}>{claim.source_text}</li>)}</ul></>}
  </section>;
}

export function SourceUtensilFields({ claims, values, onChange }: {
  claims: Claim[];
  values: Record<string, CalibrationRef>;
  onChange: (values: Record<string, CalibrationRef>) => void;
}) {
  const api = useApi();
  const load = useCallback((signal: AbortSignal) => api.utensils(signal), [api]);
  const { data, loading, error, reload } = useLoad(load);
  const confirmed = data?.filter((item) => item.confirmed) ?? [];
  return <details>
    <summary>Source utensil calibrations</summary>
    <div className="stack compact">
      <p>Choose a calibrated utensil whose name or alias matches the confirmed wording. Its capacity and calibration details will be saved with this recipe revision.</p>
      <Link href="/utensils">Manage my utensils</Link>
      {loading && <Notice>Loading source calibrations…</Notice>}
      {error !== undefined && <><Notice error>{errorMessage(error)}</Notice><button type="button" onClick={reload}>Retry utensils</button></>}
      {data && !confirmed.length && <Empty>No confirmed utensils are available.</Empty>}
      {!!confirmed.length && claims.map((claim) => <label key={claim.id}>Source utensil for “{claim.source_text}”
        <select value={values[claim.id]?.utensil_id ?? ""} onChange={(event) => {
          const item = confirmed.find(({ id }) => id === event.target.value);
          const next = { ...values };
          if (item) next[claim.id] = calibrationRef(item);
          else delete next[claim.id];
          onChange(next);
        }}>
          <option value="">Leave without a personal calibration</option>
          {confirmed.map((item) => <option key={item.id} value={item.id}>
            {item.name} · {item.capacity} {item.unit}{item.aliases.length ? " (" + item.aliases.join(", ") + ")" : ""}
          </option>)}
        </select>
      </label>)}
    </div>
  </details>;
}
