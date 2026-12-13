// Typed client for the ConnectPlus gateway.
//
// Where the tokens live
//   access token  (15 min)  -> a JS variable in memory only. Gone on reload; that's fine.
//   refresh token (30 days) -> an httpOnly cookie the server sets. Page scripts can't
//                              read it, so an XSS bug can't steal a long-lived session.
// On load (or when the access token expires) we call /auth/refresh; the browser
// attaches the cookie by itself and we get a fresh access token back.

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type TokenPair = {
  access_token: string;
  refresh_token: string | null; // null: it went into the cookie instead
  token_type: "bearer";
  expires_in: number;
  device_id: string;
};

export type User = {
  id: string;
  email: string;
  display_name: string;
  email_verified_at: string | null;
  created_at: string;
};

export type Device = {
  id: string;
  name: string;
  platform: string;
  created_at: string;
  last_seen_at: string;
  current: boolean;
};

export type PublicUser = { id: string; display_name: string };

export type Message = {
  conversation_id: string;
  seq: number; // 1, 2, 3 ... per conversation, no gaps
  sender_id: string;
  client_msg_id: string;
  body: string;
  created_at: string;
};

export type Receipt = { user_id: string; delivered_seq: number; read_seq: number };

export type Conversation = {
  id: string;
  kind: "direct";
  members: string[];
  created_at: string;
  last_seq: number;
  last_message: Message | null;
  unread: number;
  receipts: Receipt[];
};

export type MessagePage = { messages: Message[]; has_more: boolean };

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
    public retryAfter?: number,
  ) {
    super(detail);
  }
}

// Not a secret: only a hint that a refresh cookie probably exists, so a first-time
// visitor doesn't fire a pointless /auth/refresh on every page load.
const HINT_KEY = "cp.signedIn";
let accessToken: string | null = null;
let refreshing: Promise<boolean> | null = null;

function saveTokens(t: TokenPair) {
  accessToken = t.access_token;
  localStorage.setItem(HINT_KEY, "1");
}

export function clearTokens() {
  accessToken = null;
  localStorage.removeItem(HINT_KEY);
}

/** A valid access token for the WebSocket's auth message (refreshing if needed). */
export async function freshAccessToken(): Promise<string | null> {
  if (!accessToken) await refreshSession();
  return accessToken;
}

export function hasSession(): boolean {
  return typeof window !== "undefined" && localStorage.getItem(HINT_KEY) === "1";
}

async function call<T>(path: string, init: RequestInit = {}, auth = false): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body) headers.set("Content-Type", "application/json");
  // Ask the server to keep the refresh token in the httpOnly cookie.
  headers.set("X-Token-Transport", "cookie");
  if (auth && accessToken) headers.set("Authorization", `Bearer ${accessToken}`);

  // credentials: "include" lets the browser send and store the cookie cross-origin
  // (web on :3000, API on :8000). Kong must answer with Allow-Credentials for this.
  const res = await fetch(`${API_URL}${path}`, { ...init, headers, credentials: "include" });
  if (res.status === 204) return undefined as T;

  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = typeof body.detail === "string" ? body.detail : "request_failed";
    const retry = res.headers.get("Retry-After");
    throw new ApiError(res.status, detail, retry ? Number(retry) : undefined);
  }
  return body as T;
}

async function doRefresh(): Promise<boolean> {
  try {
    saveTokens(await call<TokenPair>("/auth/refresh", { method: "POST" }));
    return true;
  } catch {
    clearTokens();
    return false;
  }
}

/** Swap the refresh cookie for a new access token.
 *
 *  The server treats a refresh token shown twice as stolen and kills the session.
 *  Two refreshes at once would do exactly that, so we make sure only one runs:
 *  - in this tab, callers share one promise;
 *  - across tabs (they share the cookie), a Web Lock queues them, so the second tab
 *    sends the cookie only after the first tab's response has replaced it. */
export function refreshSession(): Promise<boolean> {
  if (!refreshing) {
    const locked =
      typeof navigator !== "undefined" && navigator.locks
        ? navigator.locks.request("cp-refresh", doRefresh)
        : doRefresh();
    refreshing = locked.finally(() => {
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
  // iPhone/iPad first: their user agents also say "like Mac OS X". Android before
  // Linux for the same reason.
  const os = /iPhone|iPad/.test(ua)
    ? "iOS"
    : /Mac OS/.test(ua)
      ? "macOS"
      : /Windows/.test(ua)
        ? "Windows"
        : /Android/.test(ua)
          ? "Android"
          : /Linux/.test(ua)
            ? "Linux"
            : "web";
  return { device_name: `${browser} on ${os}`, platform: "web" as const };
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export const api = {
  async register(email: string, password: string, display_name: string) {
    saveTokens(
      await call<TokenPair>("/auth/register", post({ email, password, display_name, ...deviceInfo() })),
    );
  },
  async login(email: string, password: string) {
    saveTokens(await call<TokenPair>("/auth/login", post({ email, password, ...deviceInfo() })));
  },
  async logout() {
    clearTokens();
    // The cookie goes along by itself; the server revokes it and clears it.
    await call("/auth/logout", { method: "POST" }).catch(() => undefined);
  },
  me: () => authed<User>("/auth/me"),
  devices: () => authed<Device[]>("/auth/devices"),
  revokeDevice: (id: string) => authed<void>(`/auth/devices/${id}`, { method: "DELETE" }),
  resendVerification: () => authed<void>("/auth/email/verify/resend", { method: "POST" }),
  verifyEmail: (token: string) => call<void>("/auth/email/verify", post({ token })),
  forgotPassword: (email: string) => call<void>("/auth/password/forgot", post({ email })),
  resetPassword: (token: string, new_password: string) =>
    call<void>("/auth/password/reset", post({ token, new_password })),

  // ---- people ----
  findByEmail: (email: string) =>
    authed<PublicUser>(`/auth/users/lookup?email=${encodeURIComponent(email)}`),
  usersById: (ids: string[]) =>
    authed<PublicUser[]>(`/auth/users?${ids.map((id) => `ids=${id}`).join("&")}`),

  // ---- chat ----
  conversations: () => authed<Conversation[]>("/chat/conversations"),
  startChat: (peer_id: string) => authed<Conversation>("/chat/conversations", post({ peer_id })),
  messages: (cid: string, q: { before?: number; after?: number; limit?: number } = {}) => {
    const qs = new URLSearchParams(
      Object.entries(q).flatMap(([k, v]) => (v === undefined ? [] : [[k, String(v)]])),
    );
    return authed<MessagePage>(`/chat/conversations/${cid}/messages?${qs}`);
  },
  send: (cid: string, client_msg_id: string, body: string) =>
    authed<Message>(`/chat/conversations/${cid}/messages`, post({ client_msg_id, body })),
  mark: (cid: string, status: "delivered" | "read", up_to: number) =>
    authed<Receipt>(`/chat/conversations/${cid}/receipts`, post({ status, up_to })),
};

const MESSAGES: Record<string, string> = {
  email_taken: "That email already has an account. Try logging in.",
  invalid_credentials: "Email or password doesn't match.",
  invalid_link: "This link has expired or was already used. Ask for a new one.",
  rate_limited: "Too many tries.",
  signed_out: "You're signed out.",
  user_not_found: "No one has signed up with that email yet.",
  cannot_chat_with_self: "That's you! Pick someone else.",
};

export function friendlyError(e: unknown): string {
  if (e instanceof ApiError) {
    if (e.status === 422) return "Check your details: passwords need at least 10 characters.";
    const msg = MESSAGES[e.detail] ?? "Something went wrong. Try again.";
    return e.retryAfter ? `${msg} Try again in ${e.retryAfter}s.` : msg;
  }
  return `Can't reach ConnectPlus. Is the gateway running at ${API_URL}?`;
}

/** The ?token=… from an emailed link. */
export function tokenFromUrl(): string {
  return new URLSearchParams(window.location.search).get("token") ?? "";
}
