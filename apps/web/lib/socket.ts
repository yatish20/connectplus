// One live WebSocket to ws-gateway, kept open for as long as the page is.
//
//   open -> send {type:"auth", token} -> "ready" -> events arrive
//   every 25s       send "ping"     (keeps presence alive; the server checks revocation)
//   every 10 min    send a fresh token, so the socket outlives the 15-minute access token
//   dropped?        reconnect with backoff (1s, 2s, 4s ... 30s), then "ready" again,
//                   and the page re-syncs whatever it missed over REST
//
// Close codes from the server: 4001 bad/expired token (refresh, retry),
// 4003 device signed out (stop: go to the login screen).

import { API_URL, freshAccessToken, refreshSession } from "./api";

export type LiveEvent =
  | { type: "ready"; user_id: string }
  | { type: "message.created"; conversation_id: string; message: import("./api").Message }
  | { type: "receipt.updated"; conversation_id: string; receipt: import("./api").Receipt }
  | { type: "conversation.created"; conversation_id: string };

export type SocketStatus = "connecting" | "live" | "offline" | "signed_out";

const PING_MS = 25_000;
const REAUTH_MS = 10 * 60_000;

export function connectLive(
  onEvent: (e: LiveEvent) => void,
  onStatus: (s: SocketStatus) => void,
): () => void {
  let ws: WebSocket | null = null;
  let stopped = false;
  let attempt = 0;
  let timers: number[] = [];
  let retry: number | undefined;

  const clearTimers = () => {
    timers.forEach((t) => window.clearInterval(t));
    timers = [];
  };

  async function open() {
    if (stopped) return;
    onStatus("connecting");
    const token = await freshAccessToken();
    if (!token) return onStatus("signed_out");
    const socket = new WebSocket(API_URL.replace(/^http/, "ws") + "/ws");
    ws = socket;

    socket.onopen = () => socket.send(JSON.stringify({ type: "auth", token }));
    socket.onmessage = (m) => {
      const event = JSON.parse(m.data);
      if (event.type === "ready") {
        attempt = 0;
        onStatus("live");
        timers.push(
          window.setInterval(() => socket.send(JSON.stringify({ type: "ping" })), PING_MS),
          window.setInterval(async () => {
            if (await refreshSession()) {
              socket.send(JSON.stringify({ type: "auth", token: await freshAccessToken() }));
            }
          }, REAUTH_MS),
        );
      }
      if (event.type !== "pong" && event.type !== "reauthed") onEvent(event);
    };
    socket.onclose = async (e) => {
      clearTimers();
      if (stopped || ws !== socket) return;
      if (e.code === 4003) return onStatus("signed_out");
      if (e.code === 4001 && !(await refreshSession())) return onStatus("signed_out");
      onStatus("offline");
      const delay = Math.min(30_000, 1000 * 2 ** attempt++);
      retry = window.setTimeout(open, delay);
    };
  }

  // Come back immediately when the network or the tab does.
  const wake = () => {
    if (!stopped && (!ws || ws.readyState === WebSocket.CLOSED)) {
      window.clearTimeout(retry);
      attempt = 0;
      open();
    }
  };
  window.addEventListener("online", wake);
  document.addEventListener("visibilitychange", wake);
  open();

  return () => {
    stopped = true;
    clearTimers();
    window.clearTimeout(retry);
    window.removeEventListener("online", wake);
    document.removeEventListener("visibilitychange", wake);
    ws?.close(1000);
  };
}
