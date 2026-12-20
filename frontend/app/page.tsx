"use client";

import Link from "next/link";
import { useCallback } from "react";
import { useApi } from "../components/session";
import { Empty, JobFailure, Notice, dateLabel, label, stageName } from "../components/ui";
import { errorMessage } from "../lib/api";
import type { Published, Recipe } from "../lib/contracts";
import { useLoad } from "../lib/use-load";

function RecipeCard({ recipe }: { recipe: Published }) {
  const api = useApi();
  const load = useCallback(async (signal: AbortSignal) => {
    const evidence = await api.evidence(recipe.recipe_id, recipe.revision_id, signal);
    const frame = evidence.find(({ reference, has_media }) => has_media && reference.source_kind === "visual");
    return frame ? (await api.playback(recipe.recipe_id, recipe.revision_id, signal, frame.reference.id)).url : null;
  }, [api, recipe.recipe_id, recipe.revision_id]);
  const { data: thumbnail } = useLoad(load);
  return <article className="recipe-card">
    <div className="card-cover">
      {thumbnail && <img src={thumbnail} alt="" onError={(event) => { event.currentTarget.hidden = true; }} />}
    </div>
    <div className="card-body">
      <p className="eyebrow">Published · Private</p>
      <h3><Link href={"/recipes/" + encodeURIComponent(recipe.recipe_id)}>{recipe.title}</Link></h3>
      <p className="muted">Added {dateLabel(recipe.published_at)}</p>
    </div>
  </article>;
}

function DraftCard({ recipe }: { recipe: Recipe }) {
  const api = useApi();
  const load = useCallback((signal: AbortSignal) =>
    api.validation(recipe.recipe_id, recipe.current_revision_id, signal),
  [api, recipe.recipe_id, recipe.current_revision_id]);
  const { data, loading } = useLoad(load);
  return <article className="panel compact">
    <p className="eyebrow">Draft</p>
    <h3>{recipe.published?.title ?? "Family cooking video"}</h3>
    <p className="muted">{loading ? "Checking validation…" : data ? "Validation · " + label(data.status) : "Validation unavailable"}</p>
    <Link href={"/studio/recipes/" + encodeURIComponent(recipe.recipe_id)}>Review draft</Link>
  </article>;
}

export default function Home() {
  const api = useApi();
  const loadRecipes = useCallback((signal: AbortSignal) => api.recipes(signal), [api]);
  const loadJobs = useCallback((signal: AbortSignal) => api.jobs(signal), [api]);
  const recipes = useLoad(loadRecipes);
  const jobs = useLoad(loadJobs);
  const published = (recipes.data ?? []).flatMap((recipe) => recipe.published ? [recipe.published] : [])
    .sort((a, b) => b.published_at.localeCompare(a.published_at));
  const drafts = (recipes.data ?? []).filter((recipe) => recipe.published?.revision_id !== recipe.current_revision_id);
  const failures = jobs.data?.filter((job) => job.status === "failed") ?? [];
  const recent = jobs.data?.filter((job) => job.status !== "failed") ?? [];

  return <div className="page-stack">
    <section className="welcome">
      <div>
        <span className="eyebrow">Private family cookbook</span>
        <h1>Recipes worth <em>keeping.</em></h1>
        <p>Keep the recipes, voices, and little cues that make your family’s cooking yours.</p>
        <Link className="primary" href="/studio">Preserve a family recipe</Link>
      </div>
    </section>
    <section className="stack">
      <h2>Family recipes</h2>
      {recipes.loading && <Notice>Opening your cookbook…</Notice>}
      {recipes.error !== undefined && <><Notice error>{errorMessage(recipes.error)}</Notice><button onClick={recipes.reload}>Try again</button></>}
      {recipes.data && !published.length && <Empty>Your published recipes will appear here.</Empty>}
      <div className="recipe-grid">{published.map((recipe) => <RecipeCard key={recipe.recipe_id + recipe.revision_id} recipe={recipe} />)}</div>
    </section>
    <div className="two-columns">
      <section className="stack">
        <h2>Recipe drafts</h2>
        {recipes.loading && <Notice>Checking for drafts…</Notice>}
        {recipes.error !== undefined && <Notice error>Drafts could not be loaded.</Notice>}
        {recipes.data && !drafts.length && <Empty>There are no drafts to review.</Empty>}
        {drafts.map((recipe) => <DraftCard key={recipe.recipe_id} recipe={recipe} />)}
      </section>
      <section className="stack">
        <h2>Recent processing</h2>
        {jobs.loading && <Notice>Checking processing jobs…</Notice>}
        {jobs.error !== undefined && <><Notice error>{errorMessage(jobs.error)}</Notice><button onClick={jobs.reload}>Try again</button></>}
        {jobs.data && !recent.length && <Empty>No recent processing jobs.</Empty>}
        {recent.map((job) => <article key={job.id} className="panel compact">
          <h3><Link href={"/studio/jobs/" + encodeURIComponent(job.id)}>{stageName(job.stage)}</Link></h3>
          <p className="muted">{dateLabel(job.updated_at)} · Attempt {job.attempt}</p>
        </article>)}
      </section>
    </div>
    {failures.length > 0 && <section className="stack">
      <h2>Processing needs attention</h2>
      {failures.map((job) => <article className="panel compact" key={job.id}>
        <JobFailure job={job} />
        <Link href={"/studio/jobs/" + encodeURIComponent(job.id)}>Open failed job</Link>
      </article>)}
    </section>}
  </div>;
}
