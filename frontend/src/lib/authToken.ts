/**
 * Holds the current Supabase access token for api.ts to attach to requests.
 *
 * A standalone module rather than living on auth.svelte.ts: api.ts needs the
 * token, and auth.svelte.ts already imports api.ts's authApi — importing
 * auth.svelte.ts back from api.ts would be a cycle.
 */

import { isAuthConfigured, getSupabase } from "./authConfig";

let currentToken: string | null = null;
let currentOrgId: number | null = null;
let refreshPromise: Promise<string | null> | null = null;

/**
 * Resolves once the initial Supabase session lookup has settled (or auth
 * isn't configured at all), i.e. once `currentToken` reflects reality rather
 * than "not checked yet". Callers that need auth on their very first request
 * (api.ts's apiFetch, the IFC/BCF viewer) await this instead of firing
 * immediately: that lookup is async, and a request fired before it resolves
 * would race it into a guaranteed "missing bearer token" 401 with no token to
 * retry with.
 */
let markAuthReady: () => void;
export const authReady: Promise<void> = new Promise((resolve) => {
  markAuthReady = resolve;
});

export function setAuthReady(): void {
  markAuthReady();
}

export function setAuthToken(token: string | null): void {
  currentToken = token;
}

export function getAuthToken(): string | null {
  return currentToken;
}

export function setActiveOrgId(orgId: number | null): void {
  currentOrgId = orgId;
}

export function getActiveOrgId(): number | null {
  return currentOrgId;
}

/**
 * Attempts to refresh the current Supabase session token.
 * Deduplicates concurrent refresh attempts so only one network call hits Supabase.
 */
export async function refreshAuthToken(): Promise<string | null> {
  if (!isAuthConfigured) return null;
  if (refreshPromise) return refreshPromise;

  refreshPromise = (async () => {
    try {
      const supabase = await getSupabase();
      const { data, error } = await supabase.auth.refreshSession();
      if (!error && data?.session?.access_token) {
        setAuthToken(data.session.access_token);
        return data.session.access_token;
      }
      const { data: sessionData, error: sessionErr } = await supabase.auth.getSession();
      if (!sessionErr && sessionData?.session?.access_token) {
        setAuthToken(sessionData.session.access_token);
        return sessionData.session.access_token;
      }
      setAuthToken(null);
      return null;
    } catch (err) {
      console.warn("[Auth] Token refresh attempt failed:", err);
      setAuthToken(null);
      return null;
    } finally {
      refreshPromise = null;
    }
  })();

  return refreshPromise;
}

/**
 * Adds the token to an address the browser opens by itself (a download link,
 * an event stream), because those requests cannot carry our headers.
 */
export const withAuthToken = (address: string): string => {
  if (currentToken === null) return address;
  const joiner = address.includes("?") ? "&" : "?";
  return address + joiner + new URLSearchParams({ token: currentToken });
};

/** `Authorization` and tenant headers for an authenticated fetch. */
export function authHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  if (currentToken) {
    headers.Authorization = `Bearer ${currentToken}`;
  }
  if (currentOrgId != null) {
    headers["X-Organization-Id"] = String(currentOrgId);
  }
  return headers;
}
