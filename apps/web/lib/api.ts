// Typed client for the ConnectPlus gateway.
// Phase 0 keeps the refresh token in sessionStorage. Before launch, move it to an
// httpOnly cookie set by a small backend-for-frontend so page scripts can't read it.

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type TokenPair = {
  access_token: string;
  refresh_token: string;
  token_type: "bearer";
  expires_in: number;
  device_id: string;
};

export type User = { id: string; email: string; display_name: string; created_at: string };

export type Device = {
  id: string;
  name: string;
  platform: string;
  created_at: string;
  last_seen_at: string;
  current: boolean;
};

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
    public retryAfter?: number,
  ) {
    super(detail);
  }
}

const REFRESH_KEY = "cp.refresh";
let accessToken: string | null = null;
let refreshing: Promise<boolean> | null = null;

function saveTokens(t: TokenPair) {
  accessToken = t.access_token;
  sessionStorage.setItem(REFRESH_KEY, t.refresh_token);
}

export function clearTokens() {
  accessToken = null;
  sessionStorage.removeItem(REFRESH_KEY);
}

export function hasSession(): boolean {
  return typeof window !== "undefined" && !!sessionStorage.getItem(REFRESH_KEY);
}

async function call<T>(path: string, init: RequestInit = {}, auth = false): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body) headers.set("Content-Type", "application/json");
  if (auth && accessToken) headers.set("Authorization", `Bearer ${accessToken}`);

  const res = await fetch(`${API_URL}${path}`, { ...init, headers });
  if (res.status === 204) return undefined as T;

  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof body.detail === "string" ? body.detail : "request_failed";
    const retry = res.headers.get("Retry-After");
    throw new ApiError(res.status, detail, retry ? Number(retry) : undefined);
  }
  return body as T;
}

/** Swap the refresh token for a new pair. Concurrent callers share one request,
 *  because the server rejects a refresh token presented twice (reuse detection). */
export function refreshSession(): Promise<boolean> {
  if (!refreshing) {
    refreshing = (async () => {
      const rt = sessionStorage.getItem(REFRESH_KEY);
      if (!rt) return false;
      try {
        saveTokens(
          await call<TokenPair>("/auth/refresh", {
            method: "POST",
            body: JSON.stringify({ refresh_token: rt }),
          }),
        );
        return true;
      } catch {
        clearTokens();
        return false;
      }
    })().finally(() => {
      refreshing = null;
    });
  }
  return refreshing;
}

/** Authenticated call; on an expired access token, refresh once and retry. */
async function authed<T>(path: string, init: RequestInit = {}): Promise<T> {
  if (!accessToken && !(await refreshSession())) throw new ApiError(401, "signed_out");
  try {
    return await call<T>(path, init, true);
  } catch (e) {
    if (e instanceof ApiError && e.status === 401 && (await refreshSession())) {
      return call<T>(path, init, true);
    }
    throw e;
  }
}

function deviceInfo() {
  const ua = navigator.userAgent;
  const browser = /Edg\//.test(ua)
    ? "Edge"
    : /Chrome\//.test(ua)
      ? "Chrome"
      : /Firefox\//.test(ua)
        ? "Firefox"
        : /Safari\//.test(ua)
          ? "Safari"
          : "Browser";
  const os = /Mac OS/.test(ua)
    ? "macOS"
    : /Windows/.test(ua)
      ? "Windows"
      : /Android/.test(ua)
        ? "Android"
        : /iPhone|iPad/.test(ua)
          ? "iOS"
          : /Linux/.test(ua)
            ? "Linux"
            : "web";
  return { device_name: `${browser} on ${os}`, platform: "web" as const };
}

export const api = {
  async register(email: string, password: string, display_name: string) {
    saveTokens(
      await call<TokenPair>("/auth/register", {
        method: "POST",
        body: JSON.stringify({ email, password, display_name, ...deviceInfo() }),
      }),
    );
  },
  async login(email: string, password: string) {
    saveTokens(
      await call<TokenPair>("/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password, ...deviceInfo() }),
      }),
    );
  },
  async logout() {
    const rt = sessionStorage.getItem(REFRESH_KEY);
    clearTokens();
    if (rt) {
      await call("/auth/logout", {
        method: "POST",
        body: JSON.stringify({ refresh_token: rt }),
      }).catch(() => undefined);
    }
  },
  me: () => authed<User>("/auth/me"),
  devices: () => authed<Device[]>("/auth/devices"),
  revokeDevice: (id: string) => authed<void>(`/auth/devices/${id}`, { method: "DELETE" }),
};

const MESSAGES: Record<string, string> = {
  email_taken: "That email already has an account. Try logging in.",
  invalid_credentials: "Email or password doesn't match.",
  rate_limited: "Too many tries.",
  signed_out: "You're signed out.",
};

export function friendlyError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 422) return "Check your details: passwords need at least 10 characters.";
    const msg = MESSAGES[e.detail] ?? "Something went wrong. Try again.";
    return e.retryAfter ? `${msg} Try again in ${e.retryAfter}s.` : msg;
  }
  return "Can't reach ConnectPlus. Is the gateway running on port 8000?";
}
