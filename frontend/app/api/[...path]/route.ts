import type { NextRequest } from "next/server";

type Context = RouteContext<"/api/[...path]">;

async function proxy(request: NextRequest, context: Context) {
  const { path } = await context.params;
  const headers = new Headers();
  for (const key of ["authorization", "content-type"]) {
    const value = request.headers.get(key);
    if (value) headers.set(key, value);
  }
  if (path.some((part) => part === "." || part === ".." || /[/\\]/.test(part))) {
    return Response.json({ detail: "Invalid API path." }, { status: 400, headers: { "Cache-Control": "no-store" } });
  }
  try {
    const origin = new URL(process.env.ANDAAZ_API_ORIGIN ?? "http://127.0.0.1:8000");
    const url = new URL("/api/" + path.map(encodeURIComponent).join("/"), origin.origin);
    url.search = request.nextUrl.search;
    const response = await fetch(url, {
      method: request.method, headers,
      body: ["POST", "PUT"].includes(request.method) ? await request.text() : undefined,
      cache: "no-store", redirect: "error", signal: request.signal,
    });
    const outgoing = new Headers({ "Cache-Control": "private, no-store" });
    for (const key of ["content-type", "www-authenticate", "retry-after"]) {
      const value = response.headers.get(key);
      if (value) outgoing.set(key, value);
    }
    return new Response(response.body, { status: response.status, headers: outgoing });
  } catch {
    return Response.json({ detail: "The private recipe service is unavailable. Try again shortly." }, {
      status: 502, headers: { "Cache-Control": "no-store" },
    });
  }
}

export { proxy as GET, proxy as POST, proxy as PUT, proxy as DELETE };
