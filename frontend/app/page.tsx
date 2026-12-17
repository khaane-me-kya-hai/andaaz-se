export default function Home() {
  return (
    <main className="mx-auto flex min-h-screen max-w-5xl flex-col justify-center px-6 py-20">
      <p className="mb-5 text-sm font-semibold uppercase tracking-[0.25em] text-orange-800">
        Andaaz Se
      </p>
      <h1 className="max-w-3xl text-5xl font-semibold leading-tight tracking-tight sm:text-6xl">
        Recipes that keep the little things that matter.
      </h1>
      <p className="mt-6 max-w-2xl text-lg leading-8 text-stone-600">
        We are building a way to turn traditional cooking videos into recipes grounded
        in the moments, gestures, and cues that make them work.
      </p>
      <div className="mt-10">
        <span className="rounded-full border border-orange-900/20 bg-orange-100 px-4 py-2 text-sm text-orange-950">
          Early foundation · Recipe tools are coming soon
        </span>
      </div>
    </main>
  );
}
