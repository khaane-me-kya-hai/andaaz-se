"use client";

import Link from "next/link";
import { useCallback } from "react";
import { useApi } from "./session";
import { Empty, JobFailure, Notice, dateLabel, label, stageName } from "./ui";
import { errorMessage } from "../lib/api";
import type { Recipe } from "../lib/contracts";
import { useLoad } from "../lib/use-load";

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

export function StudioActivity() {
  const api = useApi();
  const loadRecipes = useCallback((signal: AbortSignal) => api.recipes(signal), [api]);
  const loadJobs = useCallback((signal: AbortSignal) => api.jobs(signal), [api]);
  const recipes = useLoad(loadRecipes);
  const jobs = useLoad(loadJobs);
  const drafts = (recipes.data ?? []).filter((recipe) => recipe.published?.revision_id !== recipe.current_revision_id);
  const failures = jobs.data?.filter((job) => job.status === "failed") ?? [];
  const recent = jobs.data?.filter((job) => job.status !== "failed") ?? [];

  return <div className="stack">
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
