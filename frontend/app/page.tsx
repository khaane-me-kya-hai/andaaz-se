"use client";

import Link from "next/link";
import { useCallback, useState } from "react";
import { useApi } from "../components/session";
import { Empty, Notice, dateLabel } from "../components/ui";
import { errorMessage } from "../lib/api";
import type { Published } from "../lib/contracts";
import { displayTitle } from "../lib/workflow";
import { useLoad } from "../lib/use-load";

function RecipeCard({ recipe }: { recipe: Published }) {
  const api = useApi();
  const load = useCallback(async (signal: AbortSignal) => {
    const evidence = await api.evidence(recipe.recipe_id, recipe.revision_id, signal);
    const frames = evidence.filter(({ reference, has_media }) => has_media && reference.source_kind === "visual");
    const frame = frames.at(-1);
    return frame ? (await api.playback(recipe.recipe_id, recipe.revision_id, signal, frame.reference.id)).url : null;
  }, [api, recipe.recipe_id, recipe.revision_id]);
  const { data: thumbnail } = useLoad(load);
  return <article className="recipe-card">
    <div className="card-cover" aria-hidden="true">
      <i className="bowl" />
      {thumbnail && <img src={thumbnail} alt="" onError={(event) => { event.currentTarget.hidden = true; }} />}
    </div>
    <div className="card-body">
      <p className="eyebrow">Published · Private</p>
      <h3><Link href={"/recipes/" + encodeURIComponent(recipe.recipe_id)}>{displayTitle(recipe.title)}</Link></h3>
      <p className="muted">Added {dateLabel(recipe.published_at)}</p>
      <Link className="primary" href={"/cooksync/start/" + encodeURIComponent(recipe.recipe_id)}>CookSync · Camera guidance</Link>
    </div>
  </article>;
}

export default function Home() {
  const api = useApi();
  const loadRecipes = useCallback((signal: AbortSignal) => api.recipes(signal), [api]);
  const [search, setSearch] = useState("");
  const recipes = useLoad(loadRecipes);
  const published = (recipes.data ?? []).flatMap((recipe) => recipe.published ? [recipe.published] : [])
    .sort((a, b) => b.published_at.localeCompare(a.published_at));
  const matches = published.filter(item => item.title.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));

  return <div className="page-stack">
    <section className="welcome">
      <div>
        <span className="eyebrow">Private family cookbook</span>
        <h1>Recipes worth <em>keeping.</em></h1>
        <p>Keep the recipes, voices, and little cues that make your family’s cooking yours.</p>
        <div className="button-row">
          <Link className="primary" href="/studio">Preserve a family recipe</Link>
          <Link className="primary" href="#cooksync">Cook with CookSync</Link>
        </div>
      </div>
    </section>
    <section id="cooksync" className="stack">
      <div className="method-head"><h2>Family recipes</h2>
        {!!published.length && <input type="search" aria-label="Search recipes" placeholder="Search recipes"
          value={search} onChange={event => setSearch(event.target.value)} />}
      </div>
      <p>Choose a recipe and select CookSync for step-by-step cooking and optional camera guidance.</p>
      {!!published.length && !matches.length && <Empty>No recipes match this search.</Empty>}
      {recipes.loading && <Notice>Opening your cookbook…</Notice>}
      {recipes.error !== undefined && <><Notice error>{errorMessage(recipes.error)}</Notice><button onClick={recipes.reload}>Try again</button></>}
      {recipes.data && !published.length && <Empty>Your published recipes will appear here.</Empty>}
      <div className="recipe-grid">{matches.map((recipe) => <RecipeCard key={recipe.recipe_id + recipe.revision_id} recipe={recipe} />)}</div>
    </section>
    <Link href="/studio#activity">Review drafts and processing history →</Link>
  </div>;
}
