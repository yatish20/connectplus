"use client";

// Chats: conversation list on the left, the open conversation on the right.
//
// Where data comes from
//   REST (chat-svc)       the conversation list, history pages, sending, receipts
//   WebSocket (gateway)   live events: new messages, receipts, new conversations
// After any reconnect the socket says "ready" again and we re-fetch what we missed,
// so a dropped connection never loses messages; it only delays them.
//
// Ticks on my messages (from the other person's receipt watermarks)
//   🕓  still sending          ✓  stored on the server (has a seq)
//   ✓✓ grey  delivered_seq >= seq      ✓✓ lime  read_seq >= seq

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ErrorNote } from "@/components/ui";
import {
  api,
  friendlyError,
  hasSession,
  refreshSession,
  type Conversation,
  type Message,
  type Receipt,
  type User,
} from "@/lib/api";
import { connectLive, type LiveEvent, type SocketStatus } from "@/lib/socket";

type Pending = { client_msg_id: string; body: string; failed?: boolean };

export default function ChatPage() {
  const [me, setMe] = useState<User | null>(null);
  const [booting, setBooting] = useState(true);

  useEffect(() => {
    (async () => {
      if (hasSession() && (await refreshSession())) {
        try {
          setMe(await api.me());
        } catch {
          /* signed out */
        }
      }
      setBooting(false);
    })();
  }, []);

  if (booting) {
    return (
      <main className="grid min-h-dvh place-items-center">
        <div className="size-10 animate-spin rounded-full border-2 border-line border-t-violet" />
      </main>
    );
  }
  if (!me) {
    return (
      <main className="grid min-h-dvh place-items-center text-center">
        <div>
          <p className="mb-4 text-muted">You&apos;re signed out.</p>
          <Link href="/" className="rounded-full bg-violet px-6 py-3 font-bold text-white">
            Sign in
          </Link>
        </div>
      </main>
    );
  }
  return <Chats me={me} />;
}

function Chats({ me }: { me: User }) {
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [names, setNames] = useState<Record<string, string>>({ [me.id]: me.display_name });
  const [openId, setOpenId] = useState<string | null>(null);
  const [history, setHistory] = useState<Record<string, Message[]>>({}); // oldest first
  const [hasMore, setHasMore] = useState<Record<string, boolean>>({});
  const [pending, setPending] = useState<Record<string, Pending[]>>({});
  const [status, setStatus] = useState<SocketStatus>("connecting");

  // The socket handler is created once; refs let it see the latest state.
  const openRef = useRef<string | null>(null);
  openRef.current = openId;
  const historyRef = useRef(history);
  historyRef.current = history;

  const peerOf = useCallback((c: Conversation) => c.members.find((m) => m !== me.id) ?? me.id, [me.id]);

  const learnNames = useCallback(async (ids: string[]) => {
    const missing = ids.filter((id) => !(id in namesRef.current));
    if (!missing.length) return;
    const people = await api.usersById(missing);
    setNames((n) => ({ ...n, ...Object.fromEntries(people.map((p) => [p.id, p.display_name])) }));
  }, []);
  const namesRef = useRef(names);
  namesRef.current = names;

  const mine = (c: Conversation) => c.receipts.find((r) => r.user_id === me.id);

  /** Tell senders where we are: "reached my device" or "I've seen it". */
  const acknowledge = useCallback(
    (c: Conversation) => {
      const r = c.receipts.find((x) => x.user_id === me.id);
      const looking = openRef.current === c.id && document.visibilityState === "visible";
      if (looking && (r?.read_seq ?? 0) < c.last_seq) {
        api.mark(c.id, "read", c.last_seq).catch(() => undefined);
      } else if (!looking && (r?.delivered_seq ?? 0) < c.last_seq) {
        api.mark(c.id, "delivered", c.last_seq).catch(() => undefined);
      }
    },
    [me.id],
  );

  const loadConvs = useCallback(async () => {
    const list = await api.conversations();
    setConvs(list);
    learnNames(list.flatMap((c) => c.members));
    list.forEach(acknowledge);
  }, [acknowledge, learnNames]);

  const mergeMessages = useCallback((cid: string, incoming: Message[]) => {
    setHistory((h) => {
      const bySeq = new Map((h[cid] ?? []).map((m) => [m.seq, m]));
      incoming.forEach((m) => bySeq.set(m.seq, m));
      return { ...h, [cid]: [...bySeq.values()].sort((a, b) => a.seq - b.seq) };
    });
    const ids = new Set(incoming.map((m) => m.client_msg_id));
    setPending((p) => ({ ...p, [cid]: (p[cid] ?? []).filter((x) => !ids.has(x.client_msg_id)) }));
  }, []);

  /** Catch up on a conversation: the latest page, or just what came after what we have. */
  const sync = useCallback(
    async (cid: string) => {
      const have = historyRef.current[cid];
      if (have?.length) {
        const page = await api.messages(cid, { after: have[have.length - 1].seq, limit: 100 });
        mergeMessages(cid, page.messages);
      } else {
        const page = await api.messages(cid, { limit: 50 });
        mergeMessages(cid, page.messages);
        setHasMore((m) => ({ ...m, [cid]: page.has_more }));
      }
    },
    [mergeMessages],
  );

  // ---- live events ----
  useEffect(() => {
    const onEvent = (e: LiveEvent) => {
      if (e.type === "ready") {
        // (Re)connected: fetch anything that happened while we were away.
        loadConvs().catch(() => undefined);
        if (openRef.current) sync(openRef.current).catch(() => undefined);
      } else if (e.type === "conversation.created") {
        loadConvs().catch(() => undefined);
      } else if (e.type === "message.created") {
        const m = e.message;
        if (historyRef.current[m.conversation_id]) mergeMessages(m.conversation_id, [m]);
        setConvs((list) => {
          const known = list.some((c) => c.id === m.conversation_id);
          if (!known) {
            loadConvs().catch(() => undefined);
            return list;
          }
          const next = list.map((c) => {
            if (c.id !== m.conversation_id || m.seq <= c.last_seq) return c;
            const fromOther = m.sender_id !== me.id;
            const updated = {
              ...c,
              last_seq: m.seq,
              last_message: m,
              unread: fromOther ? c.unread + 1 : c.unread,
            };
            if (fromOther) acknowledge(updated);
            return updated;
          });
          // Most recent conversation first.
          return next.sort((a, b) =>
            (b.last_message?.created_at ?? b.created_at).localeCompare(
              a.last_message?.created_at ?? a.created_at,
            ),
          );
        });
      } else if (e.type === "receipt.updated") {
        setConvs((list) =>
          list.map((c) => {
            if (c.id !== e.conversation_id) return c;
            const receipts = c.receipts.filter((r) => r.user_id !== e.receipt.user_id);
            receipts.push(e.receipt);
            const unread = e.receipt.user_id === me.id ? Math.max(0, c.last_seq - e.receipt.read_seq) : c.unread;
            return { ...c, receipts, unread };
          }),
        );
      }
    };
    return connectLive(onEvent, setStatus);
  }, [acknowledge, loadConvs, me.id, mergeMessages, sync]);

  // ---- opening a conversation marks it read ----
  const open = useMemo(() => convs.find((c) => c.id === openId) ?? null, [convs, openId]);
  useEffect(() => {
    if (!openId) return;
    sync(openId).catch(() => undefined);
  }, [openId, sync]);
  useEffect(() => {
    if (!open) return;
    acknowledge(open);
    const onVisible = () => document.visibilityState === "visible" && acknowledge(open);
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [open, acknowledge]);

  async function send(body: string) {
    if (!open) return;
    const client_msg_id = crypto.randomUUID();
    const cid = open.id;
    setPending((p) => ({ ...p, [cid]: [...(p[cid] ?? []), { client_msg_id, body }] }));
    try {
      mergeMessages(cid, [await api.send(cid, client_msg_id, body)]);
    } catch {
      setPending((p) => ({
        ...p,
        [cid]: (p[cid] ?? []).map((x) => (x.client_msg_id === client_msg_id ? { ...x, failed: true } : x)),
      }));
    }
  }

  async function retry(cid: string, item: Pending) {
    setPending((p) => ({
      ...p,
      [cid]: (p[cid] ?? []).map((x) => (x.client_msg_id === item.client_msg_id ? { ...x, failed: false } : x)),
    }));
    try {
      // Same client_msg_id: if the first try actually landed, the server returns it
      // instead of storing a duplicate.
      mergeMessages(cid, [await api.send(cid, item.client_msg_id, item.body)]);
    } catch {
      setPending((p) => ({
        ...p,
        [cid]: (p[cid] ?? []).map((x) => (x.client_msg_id === item.client_msg_id ? { ...x, failed: true } : x)),
      }));
    }
  }

  async function loadOlder(cid: string) {
    const first = historyRef.current[cid]?.[0];
    if (!first) return;
    const page = await api.messages(cid, { before: first.seq, limit: 50 });
    mergeMessages(cid, page.messages);
    setHasMore((m) => ({ ...m, [cid]: page.has_more }));
  }

  return (
    <main className="flex h-dvh">
      <div className="aurora" aria-hidden />
      <aside
        className={`flex w-full flex-col border-r border-line bg-surface/80 backdrop-blur-xl md:w-80 ${openId ? "hidden md:flex" : "flex"}`}
      >
        <header className="flex items-center justify-between px-5 pt-5 pb-3">
          <Link href="/" className="font-display text-2xl font-extrabold tracking-tight">
            Chats
          </Link>
          <StatusDot status={status} />
        </header>
        <NewChat
          onStarted={(c) => {
            setConvs((list) => (list.some((x) => x.id === c.id) ? list : [c, ...list]));
            learnNames(c.members);
            setOpenId(c.id);
          }}
        />
        <ul className="flex-1 overflow-y-auto px-2 pb-4">
          {convs.length === 0 && (
            <li className="px-4 py-8 text-center text-sm text-muted">
              No chats yet. Start one with someone&apos;s email.
            </li>
          )}
          {convs.map((c) => {
            const peer = peerOf(c);
            const last = c.last_message;
            return (
              <li key={c.id}>
                <button
                  onClick={() => setOpenId(c.id)}
                  className={`flex w-full items-center gap-3 rounded-2xl px-3 py-3 text-left transition hover:bg-raised ${c.id === openId ? "bg-raised" : ""}`}
                >
                  <Avatar name={names[peer] ?? "?"} />
                  <div className="min-w-0 flex-1">
                    <div className="flex items-baseline justify-between gap-2">
                      <p className="truncate font-semibold">{names[peer] ?? "…"}</p>
                      {last && <time className="shrink-0 text-[11px] text-muted">{clock(last.created_at)}</time>}
                    </div>
                    <div className="flex items-center justify-between gap-2">
                      <p className="truncate text-sm text-muted">
                        {last ? `${last.sender_id === me.id ? "You: " : ""}${last.body}` : "Say hi 👋"}
                      </p>
                      {c.unread > 0 && c.id !== openId && (
                        <span className="grid min-w-5 shrink-0 place-items-center rounded-full bg-lime px-1.5 text-[11px] font-bold text-ink">
                          {c.unread > 99 ? "99+" : c.unread}
                        </span>
                      )}
                    </div>
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
        <p className="px-5 pb-4 text-xs text-muted">Signed in as {me.display_name}</p>
      </aside>

      <section className={`flex-1 flex-col ${openId ? "flex" : "hidden md:flex"}`}>
        {open ? (
          <Thread
            key={open.id}
            me={me.id}
            peerName={names[peerOf(open)] ?? "…"}
            peerReceipt={open.receipts.find((r) => r.user_id === peerOf(open))}
            messages={history[open.id] ?? []}
            pending={pending[open.id] ?? []}
            hasMore={hasMore[open.id] ?? false}
            myRead={mine(open)?.read_seq ?? 0}
            onBack={() => setOpenId(null)}
            onSend={send}
            onRetry={(p) => retry(open.id, p)}
            onOlder={() => loadOlder(open.id)}
          />
        ) : (
          <div className="grid flex-1 place-items-center text-muted">Pick a chat, or start a new one.</div>
        )}
      </section>
    </main>
  );
}

function NewChat({ onStarted }: { onStarted: (c: Conversation) => void }) {
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function start(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const peer = await api.findByEmail(email.trim());
      onStarted(await api.startChat(peer.id));
      setEmail("");
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={start} className="space-y-2 px-4 pb-3">
      <div className="flex gap-2">
        <input
          type="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="Start a chat: their email"
          aria-label="Email of the person to chat with"
          className="min-w-0 flex-1 rounded-full border border-line bg-raised px-4 py-2.5 text-sm outline-none placeholder:text-muted focus:border-violet"
        />
        <button
          disabled={busy}
          className="rounded-full bg-violet px-4 text-sm font-bold text-white transition hover:brightness-110 disabled:opacity-60"
        >
          Chat
        </button>
      </div>
      {error && <ErrorNote>{error}</ErrorNote>}
    </form>
  );
}

function Thread(props: {
  me: string;
  peerName: string;
  peerReceipt?: Receipt;
  messages: Message[];
  pending: Pending[];
  hasMore: boolean;
  myRead: number;
  onBack: () => void;
  onSend: (body: string) => void;
  onRetry: (p: Pending) => void;
  onOlder: () => void;
}) {
  const { me, peerName, peerReceipt, messages, pending } = props;
  const [draft, setDraft] = useState("");
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [messages.length, pending.length]);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const body = draft.trim();
    if (!body) return;
    props.onSend(body);
    setDraft("");
  }

  const tick = (m: Message) => {
    if ((peerReceipt?.read_seq ?? 0) >= m.seq) return <span className="font-bold text-lime" title="Read">✓✓</span>;
    if ((peerReceipt?.delivered_seq ?? 0) >= m.seq) return <span title="Delivered">✓✓</span>;
    return <span title="Sent">✓</span>;
  };

  return (
    <>
      <header className="flex items-center gap-3 border-b border-line bg-surface/80 px-4 py-3 backdrop-blur-xl">
        <button onClick={props.onBack} className="rounded-full px-2 py-1 text-muted hover:bg-raised md:hidden" aria-label="Back">
          ←
        </button>
        <Avatar name={peerName} />
        <h2 className="font-display text-lg font-bold">{peerName}</h2>
      </header>

      <div className="flex-1 overflow-y-auto px-4 py-4">
        {props.hasMore && (
          <button onClick={props.onOlder} className="mx-auto mb-4 block rounded-full px-4 py-1.5 text-sm text-muted hover:bg-raised">
            Load older messages
          </button>
        )}
        <ol className="mx-auto flex max-w-2xl flex-col gap-1.5">
          {messages.map((m) => {
            const out = m.sender_id === me;
            return (
              <li key={m.seq} className={`flex ${out ? "justify-end" : "justify-start"}`} data-seq={m.seq}>
                <div
                  className={`max-w-[75%] rounded-bubble px-4 py-2 ${out ? "rounded-br-md bg-violet text-white" : "rounded-bl-md bg-raised"}`}
                >
                  <p className="break-words whitespace-pre-wrap">{m.body}</p>
                  <p className={`mt-0.5 text-right text-[11px] ${out ? "text-white/70" : "text-muted"}`}>
                    {clock(m.created_at)} {out && tick(m)}
                  </p>
                </div>
              </li>
            );
          })}
          {pending.map((p) => (
            <li key={p.client_msg_id} className="flex justify-end">
              <div className="max-w-[75%] rounded-bubble rounded-br-md bg-violet/60 px-4 py-2 text-white">
                <p className="break-words whitespace-pre-wrap">{p.body}</p>
                <p className="mt-0.5 text-right text-[11px] text-white/70">
                  {p.failed ? (
                    <button onClick={() => props.onRetry(p)} className="font-semibold text-coral underline">
                      Not sent. Tap to retry
                    </button>
                  ) : (
                    <span title="Sending">🕓</span>
                  )}
                </p>
              </div>
            </li>
          ))}
        </ol>
        <div ref={bottom} />
      </div>

      <form onSubmit={submit} className="flex gap-2 border-t border-line bg-surface/80 p-3 backdrop-blur-xl">
        <input
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder={`Message ${peerName}`}
          aria-label="Message"
          maxLength={4000}
          autoFocus
          className="min-w-0 flex-1 rounded-full border border-line bg-raised px-5 py-3 outline-none placeholder:text-muted focus:border-violet"
        />
        <button className="rounded-full bg-violet px-6 font-bold text-white transition hover:brightness-110">Send</button>
      </form>
    </>
  );
}

function Avatar({ name }: { name: string }) {
  return (
    <div className="grid size-11 shrink-0 place-items-center rounded-full bg-gradient-to-br from-violet to-coral font-display text-lg font-black">
      {name.slice(0, 1).toUpperCase()}
    </div>
  );
}

function StatusDot({ status }: { status: SocketStatus }) {
  const look: Record<SocketStatus, [string, string]> = {
    live: ["bg-lime", "Live"],
    connecting: ["bg-muted animate-pulse", "Connecting…"],
    offline: ["bg-coral animate-pulse", "Reconnecting…"],
    signed_out: ["bg-coral", "Signed out"],
  };
  const [dot, label] = look[status];
  return (
    <span className="flex items-center gap-2 text-xs text-muted" role="status">
      <span className={`size-2 rounded-full ${dot}`} />
      {label}
    </span>
  );
}

function clock(iso: string): string {
  return new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}
