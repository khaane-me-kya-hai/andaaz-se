"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { createContext, useContext, useRef, useState, type FormEvent, type ReactNode } from "react";
import { createApi, errorMessage, type Api } from "../lib/api";
import { Notice } from "./ui";

const Session = createContext<Api | null>(null);
export function useApi() {
  const api = useContext(Session);
  if (!api) throw new Error("A cookbook session is required");
  return api;
}

export function SessionShell({ children }: { children: ReactNode }) {
  const router = useRouter();
  const pathname = usePathname();
  const [api, setApi] = useState<Api | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const active = useRef<Api | null>(null);
  const submitting = useRef(false);

  function clearSession(message = "") {
    active.current = null;
    setApi(null);
    setError(message);
  }

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current) return;
    const form = event.currentTarget;
    const token = String(new FormData(form).get("token") ?? "").trim();
    if (!token) return;
    const client = createApi(token, () => {
      if (active.current === client) clearSession("Your access key is no longer valid. Sign in again.");
    });
    submitting.current = true;
    setBusy(true);
    setError("");
    try {
      await client.recipes(AbortSignal.timeout(15000));
      form.reset();
      active.current = client;
      setApi(client);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return (
    <>
      <header className="masthead">
        <div className="frame masthead-inner">
          <Link href="/" className="wordmark"><i className="bowl" aria-hidden="true" /><strong>Andaaz Se<span>Family cookbook</span></strong></Link>
          {api && <nav aria-label="Main navigation">
            <Link href="/" aria-current={pathname === "/" ? "page" : undefined}>Cookbook</Link>
            <Link href="/studio" aria-current={pathname.startsWith("/studio") ? "page" : undefined}>Recipe Studio</Link>
            <Link href="/#cooksync" aria-current={pathname.startsWith("/cooksync/") ? "page" : undefined}>CookSync</Link>
            <Link href="/utensils" aria-current={pathname === "/utensils" ? "page" : undefined}>My utensils</Link>
            <button type="button" className="quiet" onClick={() => { clearSession(); router.replace("/"); }}>Sign out</button>
          </nav>}
        </div>
      </header>
      <main className="frame main" id="main">
        {api ? <Session.Provider value={api}>{children}</Session.Provider> :
          <section className="welcome sign-in">
            <div>
              <span className="eyebrow">Your private family cookbook</span>
              <h1>Recipes worth <em>keeping.</em></h1>
              <p>Preserve the cooking you grew up with, in the cook’s own words.</p>
            </div>
            <form className="panel stack" onSubmit={signIn}>
              <i className="bowl" aria-hidden="true" /><h2>Open your cookbook</h2>
              <label>Family access key<input name="token" placeholder="Enter your access key" type="password" autoComplete="off" required /></label>
              {error && <Notice error>{error}</Notice>}
              <button className="primary" disabled={busy}>{busy ? "Checking access…" : "Sign in"}</button>
            </form>
          </section>}
      </main>
    </>
  );
}
