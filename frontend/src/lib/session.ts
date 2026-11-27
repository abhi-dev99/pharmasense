"use client";

import { useEffect, useState } from "react";

export type SessionUser = { email: string; facility: string; hospital_id: string; role: string };
type Session = { token: string; user: SessionUser };

const KEY = "ps_session";
const EVENT = "ps-session";

export function getSession(): Session | null {
  try {
    const raw = typeof window === "undefined" ? null : window.localStorage.getItem(KEY);
    return raw ? (JSON.parse(raw) as Session) : null;
  } catch {
    return null;
  }
}

export function setSession(s: Session) {
  window.localStorage.setItem(KEY, JSON.stringify(s));
  window.dispatchEvent(new Event(EVENT));
}

export function clearSession() {
  try { window.localStorage.removeItem(KEY); } catch { /* private mode */ }
  window.dispatchEvent(new Event(EVENT));
}

/** fetch() that attaches the bearer token and signs the user out if the server says the token is no longer valid. */
export async function authFetch(url: string, init: RequestInit = {}): Promise<Response> {
  const s = getSession();
  const headers = new Headers(init.headers);
  if (s) headers.set("Authorization", `Bearer ${s.token}`);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const res = await fetch(url, { ...init, headers });
  if (res.status === 401 && s) {
    clearSession();
    if (typeof window !== "undefined") window.location.href = "/login/";
  }
  return res;
}

export class HttpError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

/** SWR fetcher: throws on non-2xx so SWR's `error` is set (the old fetchers returned error bodies as data). */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export async function fetcher(url: string): Promise<any> {
  const res = await authFetch(url);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail ?? detail; } catch { /* not json */ }
    throw new HttpError(res.status, String(detail));
  }
  return res.json();
}

export function useSession(): { user: SessionUser | null; ready: boolean } {
  const [state, setState] = useState<{ user: SessionUser | null; ready: boolean }>({ user: null, ready: false });
  useEffect(() => {
    const read = () => setState({ user: getSession()?.user ?? null, ready: true });
    read();
    window.addEventListener(EVENT, read);
    window.addEventListener("storage", read);
    return () => {
      window.removeEventListener(EVENT, read);
      window.removeEventListener("storage", read);
    };
  }, []);
  return state;
}
